using FluentAssertions;
using MediatR;
using Microsoft.Extensions.Caching.Memory;
using Microsoft.Extensions.Logging;
using Moq;
using NTC.QoS.Application.Features.User.Requests;
using NTC.QoS.Application.Features.UserRegion.Requests;
using NTC.QoS.Application.Services;
using NTC.QoS.Domain.Constants;
using NTC.QoS.Domain.Interfaces;
using NTC.QoS.Domain.Models;
using NTC.QoS.Domain.Models.DTOs;
using NTC.QoS.Domain.Models.DTOs.User;
using NTC.QoS.Domain.Models.DTOs.UserRegion;
using Xunit;

namespace NTC.QoS.Tests.Application.Services;

public class UserProvisioningServiceTests
{
    private readonly Mock<IMediator> _mediatorMock;
    private readonly Mock<IClerkUserService> _clerkUserServiceMock;
    private readonly Mock<ILogger<UserProvisioningService>> _loggerMock;
    private readonly UserProvisioningService _service;

    public UserProvisioningServiceTests()
    {
        _mediatorMock = new Mock<IMediator>();
        _clerkUserServiceMock = new Mock<IClerkUserService>();
        _loggerMock = new Mock<ILogger<UserProvisioningService>>();
        _service = new UserProvisioningService(_mediatorMock.Object, _clerkUserServiceMock.Object, _loggerMock.Object);
    }

    [Theory]
    [InlineData("")]
    [InlineData("   ")]
    [InlineData(null)]
    public async Task EnsureUserExistsAsync_WhenAuthUserIdInvalid_ReturnsError(string? authUserId)
    {
        // Act
        var result = await _service.EnsureUserExistsAsync(authUserId!);

        // Assert
        result.Succeeded.Should().BeFalse();
        result.Message.Should().Contain("Invalid AuthUserId");
    }

    [Fact]
    public async Task EnsureUserExistsAsync_WhenUserAlreadyExistsInDb_ReturnsExistingUserWithoutCallingClerk()
    {
        // Arrange
        var authUserId = "user_existing_123";
        var existingUserDto = new UserDto
        {
            Id = Guid.NewGuid(),
            AuthUserId = authUserId,
            Email = "existing@example.com",
            Role = null,
            FirstName = "Existing",
            LastName = "User"
        };

        _mediatorMock.Setup(m => m.Send(It.Is<GetUserByAuthUserIdRequest>(r => r.AuthUserId == authUserId), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<UserDto>
            {
                Succeeded = true,
                Data = existingUserDto
            });

        // Act
        var result = await _service.EnsureUserExistsAsync(authUserId);

        // Assert
        result.Succeeded.Should().BeTrue();
        result.Data.Should().BeEquivalentTo(existingUserDto);
        _clerkUserServiceMock.Verify(c => c.GetUserByIdAsync(It.IsAny<string>()), Times.Never);
        _mediatorMock.Verify(m => m.Send(It.IsAny<CreateUserRequest>(), It.IsAny<CancellationToken>()), Times.Never);
    }

    [Fact]
    public async Task EnsureUserExistsAsync_WhenUserNotInDbAndFoundInClerk_CreatesUserSyncsSessionAndReturnsSuccess()
    {
        // Arrange
        var authUserId = "user_new_456";
        _mediatorMock.Setup(m => m.Send(It.Is<GetUserByAuthUserIdRequest>(r => r.AuthUserId == authUserId), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<UserDto>
            {
                Succeeded = false,
                Message = "User not found."
            });

        var clerkUserResponse = new ClerkUserResponse
        {
            Id = authUserId,
            FirstName = "New",
            LastName = "User",
            EmailAddresses = [new() { Id = "email_1", EmailAddress = "new@example.com" }]
        };
        _clerkUserServiceMock.Setup(c => c.GetUserByIdAsync(authUserId))
            .ReturnsAsync(clerkUserResponse);

        var createdUserDto = new UserDto
        {
            Id = Guid.NewGuid(),
            AuthUserId = authUserId,
            Email = "new@example.com",
            Role = null,
            FirstName = "New",
            LastName = "User"
        };

        _mediatorMock.Setup(m => m.Send(It.Is<CreateUserRequest>(r => r.User.AuthUserId == authUserId), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<UserDto>
            {
                Succeeded = true,
                Data = createdUserDto
            });

        _mediatorMock.Setup(m => m.Send(It.Is<CreateSessionRequest>(r => r.AuthUserId == authUserId), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<bool>
            {
                Succeeded = true,
                Data = true
            });

        // Act
        var result = await _service.EnsureUserExistsAsync(authUserId);

        // Assert
        result.Succeeded.Should().BeTrue();
        result.Data.Should().BeEquivalentTo(createdUserDto);
        _clerkUserServiceMock.Verify(c => c.GetUserByIdAsync(authUserId), Times.Once);
        _mediatorMock.Verify(m => m.Send(It.Is<CreateUserRequest>(r => r.User.AuthUserId == authUserId), It.IsAny<CancellationToken>()), Times.Once);
        _mediatorMock.Verify(m => m.Send(It.Is<CreateSessionRequest>(r => r.AuthUserId == authUserId), It.IsAny<CancellationToken>()), Times.Once);
    }

    [Fact]
    public async Task EnsureUserExistsAsync_WhenClerkUserHasNoMetadata_RecoversRoleAndRegionsFromInvitation()
    {
        // Arrange
        var authUserId = "user_invited_789";
        var userEmail = "invited@example.com";
        var roleId = Guid.NewGuid();
        var regionId = Guid.NewGuid();

        _mediatorMock.Setup(m => m.Send(It.Is<GetUserByAuthUserIdRequest>(r => r.AuthUserId == authUserId), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<UserDto>
            {
                Succeeded = false,
                Message = "User not found."
            });

        var clerkUserResponse = new ClerkUserResponse
        {
            Id = authUserId,
            FirstName = "Invited",
            LastName = "User",
            EmailAddresses = [new() { Id = "email_inv", EmailAddress = userEmail }],
            PublicMetadata = null
        };
        _clerkUserServiceMock.Setup(c => c.GetUserByIdAsync(authUserId))
            .ReturnsAsync(clerkUserResponse);

        var inviteJson = System.Text.Json.JsonDocument.Parse($"{{\"role_id\": \"{roleId}\", \"regions\": [{{\"region_id\": \"{regionId}\", \"status\": \"Active\"}}]}}").RootElement;
        var invitations = new List<ClerkInvitationResponse>
        {
            new()
            {
                Id = "inv_123",
                EmailAddress = userEmail,
                Status = "accepted",
                PublicMetadata = inviteJson
            }
        };
        _clerkUserServiceMock.Setup(c => c.GetInvitationsAsync(null))
            .ReturnsAsync(invitations);

        var createdUserDto = new UserDto
        {
            Id = Guid.NewGuid(),
            AuthUserId = authUserId,
            Email = userEmail,
            Role = null,
            FirstName = "Invited",
            LastName = "User"
        };

        _mediatorMock.Setup(m => m.Send(It.Is<CreateUserRequest>(r =>
                r.User.AuthUserId == authUserId &&
                r.User.RoleId == roleId &&
                r.User.Regions != null &&
                r.User.Regions.Any(reg => reg.RegionId == regionId)),
            It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<UserDto>
            {
                Succeeded = true,
                Data = createdUserDto
            });

        _mediatorMock.Setup(m => m.Send(It.Is<CreateSessionRequest>(r => r.AuthUserId == authUserId), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<bool>
            {
                Succeeded = true,
                Data = true
            });

        // Act
        var result = await _service.EnsureUserExistsAsync(authUserId);

        // Assert
        result.Succeeded.Should().BeTrue();
        _clerkUserServiceMock.Verify(c => c.GetInvitationsAsync(null), Times.Once);
        _mediatorMock.Verify(m => m.Send(It.Is<CreateUserRequest>(r =>
            r.User.RoleId == roleId &&
            r.User.Regions!.Count == 1 &&
            r.User.Regions[0].RegionId == regionId), It.IsAny<CancellationToken>()), Times.Once);
    }

    [Fact]
    public async Task EnsureUserExistsAsync_WhenInvitedUserAcceptsAndClerkReturnsAcceptedStatus_RecoversMetadataSuccessfully()
    {
        // Arrange
        var authUserId = "user_accepted_invite_001";
        var userEmail = "fieldofficer7@example.com";
        var roleId = Guid.NewGuid();
        var regionId = Guid.NewGuid();

        _mediatorMock.Setup(m => m.Send(It.Is<GetUserByAuthUserIdRequest>(r => r.AuthUserId == authUserId), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<UserDto>
            {
                Succeeded = false,
                Message = "User not found."
            });

        _clerkUserServiceMock.Setup(c => c.GetUserByIdAsync(authUserId))
            .ReturnsAsync(new ClerkUserResponse
            {
                Id = authUserId,
                EmailAddresses = [new() { Id = "email_inv_7", EmailAddress = userEmail }],
                PublicMetadata = null
            });

        _mediatorMock.Setup(m => m.Send(It.Is<GetAllUsersRequest>(r => r.Email == userEmail), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new PaginatedResponse<UserDto>(new List<UserDto>(), 0, 1, 1));

        // Default query returns empty because invitation is already accepted
        _clerkUserServiceMock.Setup(c => c.GetInvitationsAsync(null))
            .ReturnsAsync(new List<ClerkInvitationResponse>());

        // Querying "accepted" invitations returns the accepted invitation
        var inviteJson = System.Text.Json.JsonDocument.Parse($"{{\"role_id\": \"{roleId}\", \"regions\": [{{\"region_id\": \"{regionId}\", \"status\": \"Active\"}}]}}").RootElement;
        var acceptedInvitations = new List<ClerkInvitationResponse>
        {
            new()
            {
                Id = "inv_accepted_7",
                EmailAddress = userEmail,
                Status = "accepted",
                PublicMetadata = inviteJson
            }
        };
        _clerkUserServiceMock.Setup(c => c.GetInvitationsAsync("accepted"))
            .ReturnsAsync(acceptedInvitations);

        _mediatorMock.Setup(m => m.Send(It.Is<CreateUserRequest>(r =>
                r.User.AuthUserId == authUserId &&
                r.User.RoleId == roleId &&
                r.User.Regions != null &&
                r.User.Regions.Any(reg => reg.RegionId == regionId)),
            It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<UserDto>
            {
                Succeeded = true,
                Data = new UserDto
                {
                    Id = Guid.NewGuid(),
                    AuthUserId = authUserId,
                    Email = userEmail
                }
            });

        _mediatorMock.Setup(m => m.Send(It.Is<CreateSessionRequest>(r => r.AuthUserId == authUserId), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<bool> { Succeeded = true, Data = true });

        // Act
        var result = await _service.EnsureUserExistsAsync(authUserId);

        // Assert
        result.Succeeded.Should().BeTrue();
        _clerkUserServiceMock.Verify(c => c.GetInvitationsAsync(null), Times.Once);
        _clerkUserServiceMock.Verify(c => c.GetInvitationsAsync("accepted"), Times.Once);
        _mediatorMock.Verify(m => m.Send(It.Is<CreateUserRequest>(r =>
            r.User.RoleId == roleId &&
            r.User.Regions!.Count == 1 &&
            r.User.Regions[0].RegionId == regionId), It.IsAny<CancellationToken>()), Times.Once);
    }

    [Fact]
    public async Task EnsureUserExistsAsync_WhenUserNotFoundInClerk_ReturnsNotFound()
    {
        // Arrange
        var authUserId = "user_ghost";
        _mediatorMock.Setup(m => m.Send(It.Is<GetUserByAuthUserIdRequest>(r => r.AuthUserId == authUserId), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<UserDto>
            {
                Succeeded = false,
                Message = "User not found."
            });

        _clerkUserServiceMock.Setup(c => c.GetUserByIdAsync(authUserId))
            .ReturnsAsync((ClerkUserResponse?)null);

        // Act
        var result = await _service.EnsureUserExistsAsync(authUserId);

        // Assert
        result.Succeeded.Should().BeFalse();
        result.Message.Should().Contain("not found in Clerk");
        _mediatorMock.Verify(m => m.Send(It.IsAny<CreateUserRequest>(), It.IsAny<CancellationToken>()), Times.Never);
    }

    [Fact]
    public async Task UpsertUserFromWebhookAsync_WhenUserExistsInDb_UpdatesUser()
    {
        // Arrange
        var authUserId = "user_update_789";
        var existingUserId = Guid.NewGuid();
        var userData = new ClerkUserData
        {
            Id = authUserId,
            FirstName = "UpdatedFirst",
            LastName = "UpdatedLast",
            EmailAddresses = [new() { EmailAddress = "updated@example.com" }]
        };

        _mediatorMock.Setup(m => m.Send(It.Is<GetUserByAuthUserIdRequest>(r => r.AuthUserId == authUserId), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<UserDto>
            {
                Succeeded = true,
                Data = new UserDto
                {
                    Id = existingUserId,
                    AuthUserId = authUserId,
                    Email = "updated@example.com",
                    Role = null
                }
            });

        _mediatorMock.Setup(m => m.Send(It.Is<UpdateUserByIdRequest>(r => r.Id == existingUserId), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<UserDto>
            {
                Succeeded = true,
                Message = "User updated successfully."
            });

        // Act
        var result = await _service.UpsertUserFromWebhookAsync(userData);

        // Assert
        result.Succeeded.Should().BeTrue();
        _mediatorMock.Verify(m => m.Send(It.Is<UpdateUserByIdRequest>(r => r.Id == existingUserId && r.User.FirstName == "UpdatedFirst"), It.IsAny<CancellationToken>()), Times.Once);
        _mediatorMock.Verify(m => m.Send(It.IsAny<CreateUserRequest>(), It.IsAny<CancellationToken>()), Times.Never);
    }

    [Fact]
    public async Task UpsertUserFromWebhookAsync_WhenUserNotInDb_CreatesUser()
    {
        // Arrange
        var authUserId = "user_create_999";
        var userData = new ClerkUserData
        {
            Id = authUserId,
            FirstName = "BrandNew",
            LastName = "User",
            EmailAddresses = [new() { EmailAddress = "brandnew@example.com" }]
        };

        _mediatorMock.Setup(m => m.Send(It.Is<GetUserByAuthUserIdRequest>(r => r.AuthUserId == authUserId), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<UserDto>
            {
                Succeeded = false,
                Message = "User not found."
            });

        _mediatorMock.Setup(m => m.Send(It.Is<CreateUserRequest>(r => r.User.AuthUserId == authUserId), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<UserDto>
            {
                Succeeded = true,
                Message = "User created successfully."
            });

        // Act
        var result = await _service.UpsertUserFromWebhookAsync(userData);

        // Assert
        result.Succeeded.Should().BeTrue();
        _mediatorMock.Verify(m => m.Send(It.Is<CreateUserRequest>(r => r.User.AuthUserId == authUserId && r.User.FirstName == "BrandNew"), It.IsAny<CancellationToken>()), Times.Once);
        _mediatorMock.Verify(m => m.Send(It.IsAny<UpdateUserByIdRequest>(), It.IsAny<CancellationToken>()), Times.Never);
    }

    [Fact]
    public async Task EnsureUserExistsAsync_WhenClerkApiThrowsNetworkException_ReturnsErrorGracefully()
    {
        // Arrange
        var authUserId = "user_clerk_net_err";
        _mediatorMock.Setup(m => m.Send(It.Is<GetUserByAuthUserIdRequest>(r => r.AuthUserId == authUserId), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<UserDto>
            {
                Succeeded = false,
                Message = "User not found."
            });

        _clerkUserServiceMock.Setup(c => c.GetUserByIdAsync(authUserId))
            .ThrowsAsync(new HttpRequestException("Clerk service unavailable"));

        // Act
        var result = await _service.EnsureUserExistsAsync(authUserId);

        // Assert
        result.Succeeded.Should().BeFalse();
        result.Message.Should().Contain("Clerk service unavailable");
        _mediatorMock.Verify(m => m.Send(It.IsAny<CreateUserRequest>(), It.IsAny<CancellationToken>()), Times.Never);
    }

    [Fact]
    public async Task UpsertUserFromWebhookAsync_WhenUserDataIsNull_ReturnsErrorResponse()
    {
        // Act
        var result = await _service.UpsertUserFromWebhookAsync(null!);

        // Assert
        result.Succeeded.Should().BeFalse();
        result.Message.Should().Contain("Invalid user data in webhook payload: missing user ID.");
        _mediatorMock.Verify(m => m.Send(It.IsAny<CreateUserRequest>(), It.IsAny<CancellationToken>()), Times.Never);
    }

    [Theory]
    [InlineData("")]
    [InlineData("   ")]
    [InlineData(null)]
    public async Task UpsertUserFromWebhookAsync_WhenUserDataIdIsEmpty_ReturnsErrorResponse(string? invalidId)
    {
        // Arrange
        var userData = new ClerkUserData
        {
            Id = invalidId!,
            FirstName = "Test"
        };

        // Act
        var result = await _service.UpsertUserFromWebhookAsync(userData);

        // Assert
        result.Succeeded.Should().BeFalse();
        result.Message.Should().Contain("missing user ID");
        _mediatorMock.Verify(m => m.Send(It.IsAny<CreateUserRequest>(), It.IsAny<CancellationToken>()), Times.Never);
    }

    [Fact]
    public async Task UpsertUserFromWebhookAsync_WhenMetadataContainsStringifiedJson_DeserializesAndAppliesRoleAndRegions()
    {
        // Arrange
        var authUserId = "user_stringified_meta";
        var roleId = Guid.NewGuid();
        var regionId = Guid.NewGuid();
        var stringifiedJson = $"{{\"role_id\": \"{roleId}\", \"regions\": [{{\"region_id\": \"{regionId}\", \"status\": \"Active\"}}]}}";

        var userData = new ClerkUserData
        {
            Id = authUserId,
            FirstName = "Stringified",
            LastName = "Meta",
            EmailAddresses = [new() { EmailAddress = "stringified@example.com" }],
            PublicMetadata = System.Text.Json.JsonSerializer.SerializeToElement(stringifiedJson)
        };

        _mediatorMock.Setup(m => m.Send(It.Is<GetUserByAuthUserIdRequest>(r => r.AuthUserId == authUserId), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<UserDto>
            {
                Succeeded = false,
                Message = "User not found."
            });

        _mediatorMock.Setup(m => m.Send(It.Is<GetAllUsersRequest>(r => r.Email == "stringified@example.com"), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new PaginatedResponse<UserDto>([], 1, 1, 0));

        _mediatorMock.Setup(m => m.Send(It.Is<CreateUserRequest>(r =>
                r.User.AuthUserId == authUserId &&
                r.User.RoleId == roleId &&
                r.User.Regions != null &&
                r.User.Regions.Any(reg => reg.RegionId == regionId)),
            It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<UserDto>
            {
                Succeeded = true,
                Message = "User created successfully."
            });

        _mediatorMock.Setup(m => m.Send(It.Is<CreateSessionRequest>(r => r.AuthUserId == authUserId), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<bool> { Succeeded = true, Data = true });

        // Act
        var result = await _service.UpsertUserFromWebhookAsync(userData);

        // Assert
        result.Succeeded.Should().BeTrue();
        _mediatorMock.Verify(m => m.Send(It.Is<CreateUserRequest>(r =>
            r.User.RoleId == roleId &&
            r.User.Regions!.Count == 1 &&
            r.User.Regions[0].RegionId == regionId), It.IsAny<CancellationToken>()), Times.Once);
    }

    [Fact]
    public async Task EnsureUserExistsAsync_WhenConcurrentRequestCreatesUser_RecoversExistingUserIdempotently()
    {
        // Arrange
        var authUserId = "user_concurrent_race";
        var existingUserDto = new UserDto
        {
            Id = Guid.NewGuid(),
            AuthUserId = authUserId,
            Email = "concurrent@example.com",
            Role = null,
            FirstName = "Concurrent",
            LastName = "User"
        };

        // First query returns not found; retry query after create failure returns the created user
        _mediatorMock.SetupSequence(m => m.Send(It.Is<GetUserByAuthUserIdRequest>(r => r.AuthUserId == authUserId), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<UserDto> { Succeeded = false, Message = "User not found." })
            .ReturnsAsync(new ApiResponse<UserDto> { Succeeded = true, Data = existingUserDto });

        _clerkUserServiceMock.Setup(c => c.GetUserByIdAsync(authUserId))
            .ReturnsAsync(new ClerkUserResponse
            {
                Id = authUserId,
                FirstName = "Concurrent",
                LastName = "User",
                EmailAddresses = [new() { EmailAddress = "concurrent@example.com" }]
            });

        _clerkUserServiceMock.Setup(c => c.GetInvitationsAsync(null))
            .ReturnsAsync(new List<ClerkInvitationResponse>());

        // CreateUser fails because concurrent thread just created it
        _mediatorMock.Setup(m => m.Send(It.Is<CreateUserRequest>(r => r.User.AuthUserId == authUserId), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<UserDto> { Succeeded = false, Message = "User already exists." });

        // Act
        var result = await _service.EnsureUserExistsAsync(authUserId);

        // Assert
        result.Succeeded.Should().BeTrue();
        result.Data.Should().BeEquivalentTo(existingUserDto);
    }

    [Fact]
    public async Task UpsertUserFromWebhookAsync_WhenCreateFailsDueToRaceCondition_FetchesAndUpdatesExistingUserIdempotently()
    {
        // Arrange
        var authUserId = "user_webhook_race";
        var existingUserId = Guid.NewGuid();
        var existingUserDto = new UserDto
        {
            Id = existingUserId,
            AuthUserId = authUserId,
            Email = "race@example.com",
            Role = null,
            FirstName = "Initial",
            LastName = "Name"
        };

        var userData = new ClerkUserData
        {
            Id = authUserId,
            FirstName = "UpdatedFirst",
            LastName = "UpdatedLast",
            EmailAddresses = [new() { EmailAddress = "race@example.com" }]
        };

        // First user query returns not found, second query (after create failure) returns the existing user
        _mediatorMock.SetupSequence(m => m.Send(It.Is<GetUserByAuthUserIdRequest>(r => r.AuthUserId == authUserId), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<UserDto> { Succeeded = false, Message = "User not found." })
            .ReturnsAsync(new ApiResponse<UserDto> { Succeeded = true, Data = existingUserDto });

        _mediatorMock.Setup(m => m.Send(It.Is<GetAllUsersRequest>(r => r.Email == "race@example.com"), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new PaginatedResponse<UserDto>([], 1, 1, 0));

        _mediatorMock.Setup(m => m.Send(It.Is<CreateUserRequest>(r => r.User.AuthUserId == authUserId), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<UserDto> { Succeeded = false, Message = "User already exists." });

        _mediatorMock.Setup(m => m.Send(It.Is<UpdateUserByIdRequest>(r => r.Id == existingUserId), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<UserDto> { Succeeded = true, Message = "User updated." });

        // Act
        var result = await _service.UpsertUserFromWebhookAsync(userData);

        // Assert
        result.Succeeded.Should().BeTrue();
        _mediatorMock.Verify(m => m.Send(It.Is<UpdateUserByIdRequest>(r =>
            r.Id == existingUserId &&
            r.User.FirstName == "UpdatedFirst" &&
            r.User.LastName == "UpdatedLast"), It.IsAny<CancellationToken>()), Times.Once);
    }

    [Fact]
    public async Task EnsureUserExistsAsync_WhenExistingDefaultRoleUserCalledRepeatedly_ThrottlesClerkInvitationLookup()
    {
        // Arrange
        var authUserId = "user_throttle_test_001";
        var existingUserDto = new UserDto
        {
            Id = Guid.NewGuid(),
            AuthUserId = authUserId,
            Email = "throttle@example.com",
            Role = new() { Id = Guid.NewGuid(), Key = NTC.QoS.Domain.Authorization.Roles.User, Name = "User" },
            FirstName = "Throttle",
            LastName = "User"
        };

        using var memoryCache = new MemoryCache(new MemoryCacheOptions());
        var cachedService = new UserProvisioningService(
            _mediatorMock.Object,
            _clerkUserServiceMock.Object,
            _loggerMock.Object,
            memoryCache: memoryCache);

        _mediatorMock.Setup(m => m.Send(It.Is<GetUserByAuthUserIdRequest>(r => r.AuthUserId == authUserId), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<UserDto> { Succeeded = true, Data = existingUserDto });

        _mediatorMock.Setup(m => m.Send(It.IsAny<GetAllUserRegionsRequest>(), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new PaginatedResponse<UserRegionDto>([], 1, 10, 0));

        _clerkUserServiceMock.Setup(c => c.GetInvitationsAsync(It.IsAny<string?>()))
            .ReturnsAsync([]);

        // Act
        await cachedService.EnsureUserExistsAsync(authUserId);
        await cachedService.EnsureUserExistsAsync(authUserId);

        // Assert
        _clerkUserServiceMock.Verify(c => c.GetInvitationsAsync(null), Times.Once);
    }

    [Fact]
    public async Task EnsureUserExistsAsync_WhenConcurrentCallsForSameDefaultRoleUser_CoalescesClerkInvitationLookup()
    {
        // Arrange
        var authUserId = "user_coalesce_test_002";
        var existingUserDto = new UserDto
        {
            Id = Guid.NewGuid(),
            AuthUserId = authUserId,
            Email = "coalesce@example.com",
            Role = new() { Id = Guid.NewGuid(), Key = NTC.QoS.Domain.Authorization.Roles.User, Name = "User" },
            FirstName = "Coalesce",
            LastName = "User"
        };

        using var memoryCache = new MemoryCache(new MemoryCacheOptions());
        var cachedService = new UserProvisioningService(
            _mediatorMock.Object,
            _clerkUserServiceMock.Object,
            _loggerMock.Object,
            memoryCache: memoryCache);

        var tcs = new TaskCompletionSource<List<ClerkInvitationResponse>>(TaskCreationOptions.RunContinuationsAsynchronously);
        var enteredClerk = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);

        _mediatorMock.Setup(m => m.Send(It.Is<GetUserByAuthUserIdRequest>(r => r.AuthUserId == authUserId), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<UserDto> { Succeeded = true, Data = existingUserDto });

        _mediatorMock.Setup(m => m.Send(It.IsAny<GetAllUserRegionsRequest>(), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new PaginatedResponse<UserRegionDto>([], 1, 10, 0));

        _clerkUserServiceMock.Setup(c => c.GetInvitationsAsync(null))
            .Returns(() =>
            {
                enteredClerk.TrySetResult(true);
                return tcs.Task;
            });
        _clerkUserServiceMock.Setup(c => c.GetInvitationsAsync(ClerkInvitationStatus.Accepted))
            .ReturnsAsync([]);
        _clerkUserServiceMock.Setup(c => c.GetInvitationsAsync(ClerkInvitationStatus.Pending))
            .ReturnsAsync([]);

        // Act
        var firstCall = cachedService.EnsureUserExistsAsync(authUserId);
        await enteredClerk.Task;
        var secondCall = cachedService.EnsureUserExistsAsync(authUserId);
        await secondCall;
        tcs.SetResult([]);
        await firstCall;

        // Assert
        _clerkUserServiceMock.Verify(c => c.GetInvitationsAsync(null), Times.Once);
    }

    [Fact]
    public async Task UpsertUserFromWebhookAsync_InvalidatesReconciliationCooldown()
    {
        // Arrange
        var authUserId = "user_invalidate_test_003";
        var existingUserId = Guid.NewGuid();
        var existingUserDto = new UserDto
        {
            Id = existingUserId,
            AuthUserId = authUserId,
            Email = "invalidate@example.com",
            Role = new() { Id = Guid.NewGuid(), Key = NTC.QoS.Domain.Authorization.Roles.User, Name = "User" },
            FirstName = "Invalidate",
            LastName = "User"
        };

        using var memoryCache = new MemoryCache(new MemoryCacheOptions());
        var cachedService = new UserProvisioningService(
            _mediatorMock.Object,
            _clerkUserServiceMock.Object,
            _loggerMock.Object,
            memoryCache: memoryCache);

        _mediatorMock.Setup(m => m.Send(It.Is<GetUserByAuthUserIdRequest>(r => r.AuthUserId == authUserId), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<UserDto> { Succeeded = true, Data = existingUserDto });

        _mediatorMock.Setup(m => m.Send(It.IsAny<GetAllUserRegionsRequest>(), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new PaginatedResponse<UserRegionDto>([], 1, 10, 0));

        _mediatorMock.Setup(m => m.Send(It.Is<UpdateUserByIdRequest>(r => r.Id == existingUserId), It.IsAny<CancellationToken>()))
            .ReturnsAsync(new ApiResponse<UserDto> { Succeeded = true, Data = existingUserDto });

        _clerkUserServiceMock.Setup(c => c.GetInvitationsAsync(It.IsAny<string?>()))
            .ReturnsAsync([]);

        var webhookData = new ClerkUserData
        {
            Id = authUserId,
            FirstName = "Invalidate",
            LastName = "User",
            EmailAddresses = [new() { EmailAddress = "invalidate@example.com" }]
        };

        // Act
        await cachedService.EnsureUserExistsAsync(authUserId);
        await cachedService.UpsertUserFromWebhookAsync(webhookData);
        await cachedService.EnsureUserExistsAsync(authUserId);

        // Assert
        _clerkUserServiceMock.Verify(c => c.GetInvitationsAsync(null), Times.Exactly(2));
    }
}
