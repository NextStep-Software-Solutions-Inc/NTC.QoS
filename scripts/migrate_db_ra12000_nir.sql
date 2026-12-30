-- ==============================================================================
-- Republic Act No. 12000 (Negros Island Region Act) Database Migration
-- 
-- Non-destructive in-place migration for PostgreSQL / PostGIS:
-- 1. Inserts NIR (Negros Island Region) with code 'PH18'.
-- 2. Updates Province foreign keys: Negros Occidental, Negros Oriental, Siquijor -> NIR.
-- 3. Recalculates Region VII (Central Visayas) boundary = Cebu + Bohol.
-- 4. Recalculates Region VI (Western Visayas) boundary = excluding Negros Occidental.
--
-- Post-Migration Note:
-- Review and update UserRegion access assignments for NIR (PH18), as users
-- previously scoped to Region VI or Region VII will lose regional access to
-- Negros Occidental, Negros Oriental, and Siquijor until NIR access is granted.
--
-- Execution Note (Transaction Safety):
-- All mutating statements below are wrapped in an explicit BEGIN; ... COMMIT;
-- transaction block so partial failures roll back cleanly. When running via psql,
-- pass ON_ERROR_STOP=1 so any failure halts before the verification queries run:
--   psql -v ON_ERROR_STOP=1 -f scripts/migrate_db_ra12000_nir.sql
-- ==============================================================================

-- Ensure PostGIS extension is enabled before executing spatial operations
-- Note: Catches insufficient_privilege if executed by non-superuser deployment runners
DO $$
BEGIN
    CREATE EXTENSION IF NOT EXISTS postgis;
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'Non-superuser connection detected; skipping CREATE EXTENSION and verifying existing PostGIS installation.';
END $$;

BEGIN;

SET LOCAL search_path = public, extensions;

DO $$
DECLARE
    -- ==========================================================================
    -- Constants & PSA 2020 CPH Configuration
    -- Keep HUC baselines and adjustments in sync with CENSUS_CONFIG in
    -- scripts/transform_geojson_ra12000.py.
    -- ==========================================================================
    c_nir_id_candidate         CONSTANT UUID    := '018f7000-0000-7000-8000-000000000018'::uuid;
    c_system_user              CONSTANT TEXT    := 'System';
    c_expected_nir_prov_count  CONSTANT INTEGER := 3;
    c_expected_r7_prov_count   CONSTANT INTEGER := 2;
    c_expected_r6_prov_count   CONSTANT INTEGER := 5;

    -- PSA 2020 CPH provincial TotalPopulation baselines where HUCs are excluded
    c_baseline_neg_occ_pop     CONSTANT INTEGER := 2623172;  -- Negros Occidental (excludes Bacolod City)
    c_baseline_iloilo_pop      CONSTANT INTEGER := 2051899;  -- Iloilo (excludes Iloilo City)
    c_baseline_cebu_pop        CONSTANT INTEGER := 3325385;  -- Cebu (excludes Cebu, Lapu-Lapu, Mandaue Cities)

    -- Official PSA 2020 CPH Highly Urbanized City (HUC) population adjustments
    c_huc_nir_total_pop        CONSTANT INTEGER := 600783;   -- Bacolod City
    c_huc_nir_hhold_pop        CONSTANT INTEGER := 597615;
    c_huc_nir_hhold_cnt        CONSTANT INTEGER := 142936;
    c_huc_r6_total_pop         CONSTANT INTEGER := 457626;   -- Iloilo City
    c_huc_r6_hhold_pop         CONSTANT INTEGER := 455287;
    c_huc_r6_hhold_cnt         CONSTANT INTEGER := 104313;
    c_huc_r7_total_pop         CONSTANT INTEGER := 1825889;  -- Cebu + Lapu-Lapu + Mandaue Cities
    c_huc_r7_hhold_pop         CONSTANT INTEGER := 1814349;
    c_huc_r7_hhold_cnt         CONSTANT INTEGER := 471314;

    -- Working variables
    v_nir_id UUID;
    v_r7_id UUID;
    v_r6_id UUID;
    v_nir_prov_count INTEGER;
    v_r7_prov_count INTEGER;
    v_r6_prov_count INTEGER;
    v_updated_count INTEGER;
    v_now TIMESTAMPTZ := clock_timestamp();
    v_neg_occ_pop INTEGER;
    v_iloilo_pop INTEGER;
    v_cebu_pop INTEGER;
    v_nir_huc_pop INTEGER := 0;
    v_nir_huc_hhpop INTEGER := 0;
    v_nir_huc_hhcnt INTEGER := 0;
    v_r6_huc_pop INTEGER := 0;
    v_r6_huc_hhpop INTEGER := 0;
    v_r6_huc_hhcnt INTEGER := 0;
    v_r7_huc_pop INTEGER := 0;
    v_r7_huc_hhpop INTEGER := 0;
    v_r7_huc_hhcnt INTEGER := 0;
BEGIN
    -- Verify PostGIS extension is active
    IF NOT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'postgis') THEN
        RAISE EXCEPTION 'PostGIS extension is not installed or enabled in target database. Please ensure PostGIS is enabled before running spatial migrations.';
    END IF;
    SELECT "Id" INTO v_r7_id FROM "Regions" WHERE "Code" = 'PH07' AND NOT "IsDeleted" LIMIT 1;
    SELECT "Id" INTO v_r6_id FROM "Regions" WHERE "Code" = 'PH06' AND NOT "IsDeleted" LIMIT 1;

    IF v_r7_id IS NULL THEN
        RAISE EXCEPTION 'Region VII (Code PH07) not found in Regions table!';
    END IF;

    IF v_r6_id IS NULL THEN
        RAISE EXCEPTION 'Region VI (Code PH06) not found in Regions table!';
    END IF;

    -- Verify expected active provinces and non-null boundaries before mutating data
    SELECT COUNT(*) INTO v_nir_prov_count
    FROM "Provinces"
    WHERE "Code" IN ('PH06045', 'PH07046', 'PH07061')
      AND NOT "IsDeleted"
      AND "Boundaries" IS NOT NULL;
    IF v_nir_prov_count <> c_expected_nir_prov_count THEN
        RAISE EXCEPTION 'Expected % active NIR provinces with non-null boundaries (PH06045, PH07046, PH07061), found %.', c_expected_nir_prov_count, v_nir_prov_count;
    END IF;

    SELECT COUNT(*) INTO v_r7_prov_count
    FROM "Provinces"
    WHERE "Code" IN ('PH07012', 'PH07022')
      AND NOT "IsDeleted"
      AND "Boundaries" IS NOT NULL;
    IF v_r7_prov_count <> c_expected_r7_prov_count THEN
        RAISE EXCEPTION 'Expected % active Region VII provinces with non-null boundaries (PH07012, PH07022), found %.', c_expected_r7_prov_count, v_r7_prov_count;
    END IF;

    SELECT COUNT(*) INTO v_r6_prov_count
    FROM "Provinces"
    WHERE "RegionId" = v_r6_id
      AND "Code" NOT IN ('PH06045')
      AND NOT "IsDeleted"
      AND "Boundaries" IS NOT NULL;
    IF v_r6_prov_count <> c_expected_r6_prov_count THEN
        RAISE EXCEPTION 'Expected % remaining active Region VI provinces with non-null boundaries, found %.', c_expected_r6_prov_count, v_r6_prov_count;
    END IF;

    -- Detect PSA 2020 HUC-excluded province baselines to prevent dropping or double-counting HUCs
    SELECT "TotalPopulation" INTO v_neg_occ_pop FROM "Provinces" WHERE "Code" = 'PH06045' AND NOT "IsDeleted" LIMIT 1;
    SELECT "TotalPopulation" INTO v_iloilo_pop  FROM "Provinces" WHERE "Code" = 'PH06030' AND NOT "IsDeleted" LIMIT 1;
    SELECT "TotalPopulation" INTO v_cebu_pop    FROM "Provinces" WHERE "Code" = 'PH07022' AND NOT "IsDeleted" LIMIT 1;

    IF v_neg_occ_pop = c_baseline_neg_occ_pop THEN
        -- Bacolod City (HUC -> NIR / PH18)
        v_nir_huc_pop   := c_huc_nir_total_pop;
        v_nir_huc_hhpop := c_huc_nir_hhold_pop;
        v_nir_huc_hhcnt := c_huc_nir_hhold_cnt;
    END IF;

    IF v_iloilo_pop = c_baseline_iloilo_pop THEN
        -- Iloilo City (HUC -> Region VI / PH06)
        v_r6_huc_pop   := c_huc_r6_total_pop;
        v_r6_huc_hhpop := c_huc_r6_hhold_pop;
        v_r6_huc_hhcnt := c_huc_r6_hhold_cnt;
    END IF;

    IF v_cebu_pop = c_baseline_cebu_pop THEN
        -- Cebu City + Lapu-Lapu City + Mandaue City (HUCs -> Region VII / PH07)
        v_r7_huc_pop   := c_huc_r7_total_pop;
        v_r7_huc_hhpop := c_huc_r7_hhold_pop;
        v_r7_huc_hhcnt := c_huc_r7_hhold_cnt;
    END IF;

    RAISE NOTICE 'PSA 2020 HUC offsets applied -> NIR (Bacolod): pop=%, hhpop=%, hhcnt=% | R6 (Iloilo): pop=%, hhpop=%, hhcnt=% | R7 (Cebu/Lapu-Lapu/Mandaue): pop=%, hhpop=%, hhcnt=%',
        v_nir_huc_pop, v_nir_huc_hhpop, v_nir_huc_hhcnt,
        v_r6_huc_pop, v_r6_huc_hhpop, v_r6_huc_hhcnt,
        v_r7_huc_pop, v_r7_huc_hhpop, v_r7_huc_hhcnt;

    -- Check if NIR already exists by code
    SELECT "Id" INTO v_nir_id FROM "Regions" WHERE "Code" = 'PH18' AND NOT "IsDeleted" LIMIT 1;

    -- 1. Insert or update NIR in Regions table using PostGIS union of its constituent provinces
    IF v_nir_id IS NULL THEN
        -- Collision check: ensure candidate UUID does not collide with an existing row in Regions
        IF EXISTS (SELECT 1 FROM "Regions" WHERE "Id" = c_nir_id_candidate) THEN
            v_nir_id := gen_random_uuid();
            RAISE NOTICE 'Candidate UUID % already in use; generated dynamic UUID: %', c_nir_id_candidate, v_nir_id;
        ELSE
            v_nir_id := c_nir_id_candidate;
        END IF;

        INSERT INTO "Regions" (
            "Id", "Name", "Code", "Description", "Area",
            "TotalPopulation", "HouseholdPopulation", "HouseholdCount",
            "Boundaries", "Center", "IsDeleted",
            "CreatedAt", "CreatedBy", "UpdatedAt", "UpdatedBy"
        )
        SELECT 
            v_nir_id,
            'Negros Island Region (NIR)',
            'PH18',
            'Created under Republic Act No. 12000',
            COALESCE(SUM(p."Area"), 0),
            COALESCE(SUM(p."TotalPopulation"), 0) + v_nir_huc_pop,
            COALESCE(SUM(p."HouseholdPopulation"), 0) + v_nir_huc_hhpop,
            COALESCE(SUM(p."HouseholdCount"), 0) + v_nir_huc_hhcnt,
            ST_Multi(ST_Union(p."Boundaries")),
            ST_Centroid(ST_Union(p."Boundaries")),
            FALSE,
            v_now,
            c_system_user,
            v_now,
            c_system_user
        FROM "Provinces" p
        WHERE p."Code" IN ('PH06045', 'PH07046', 'PH07061')
          AND NOT p."IsDeleted";
        
        RAISE NOTICE 'Inserted NIR (PH18) with ID: %', v_nir_id;
    ELSE
        UPDATE "Regions" r
        SET
            "Area" = sub.total_area,
            "TotalPopulation" = sub.total_pop + v_nir_huc_pop,
            "HouseholdPopulation" = sub.hhold_pop + v_nir_huc_hhpop,
            "HouseholdCount" = sub.hhold_cnt + v_nir_huc_hhcnt,
            "Boundaries" = sub.new_geom,
            "Center" = ST_Centroid(sub.new_geom),
            "UpdatedAt" = v_now,
            "UpdatedBy" = c_system_user
        FROM (
            SELECT
                COALESCE(SUM(p."Area"), 0) AS total_area,
                COALESCE(SUM(p."TotalPopulation"), 0) AS total_pop,
                COALESCE(SUM(p."HouseholdPopulation"), 0) AS hhold_pop,
                COALESCE(SUM(p."HouseholdCount"), 0) AS hhold_cnt,
                ST_Multi(ST_Union(p."Boundaries")) AS new_geom
            FROM "Provinces" p
            WHERE p."Code" IN ('PH06045', 'PH07046', 'PH07061')
              AND NOT p."IsDeleted"
        ) sub
        WHERE r."Id" = v_nir_id;

        RAISE NOTICE 'Updated existing NIR (PH18) boundary and metrics (ID: %).', v_nir_id;
    END IF;

    -- 2. Update Provinces: Point Negros Occidental, Negros Oriental, and Siquijor to NIR
    UPDATE "Provinces"
    SET "RegionId" = v_nir_id,
        "UpdatedAt" = v_now,
        "UpdatedBy" = c_system_user
    WHERE "Code" IN ('PH06045', 'PH07046', 'PH07061')
      AND NOT "IsDeleted";

    GET DIAGNOSTICS v_updated_count = ROW_COUNT;
    IF v_updated_count <> c_expected_nir_prov_count THEN
        RAISE EXCEPTION 'Expected to update % provinces to NIR, updated %.', c_expected_nir_prov_count, v_updated_count;
    END IF;
    
    RAISE NOTICE 'Updated % provinces (Negros Occidental, Negros Oriental, Siquijor) to Region NIR.', c_expected_nir_prov_count;

    -- 3. Update Region VII (Central Visayas) - Now only Cebu and Bohol (+ HUCs if excluded from Cebu row)
    UPDATE "Regions" r
    SET 
        "Area" = sub.total_area,
        "TotalPopulation" = sub.total_pop + v_r7_huc_pop,
        "HouseholdPopulation" = sub.hhold_pop + v_r7_huc_hhpop,
        "HouseholdCount" = sub.hhold_cnt + v_r7_huc_hhcnt,
        "Boundaries" = sub.new_geom,
        "Center" = ST_Centroid(sub.new_geom),
        "UpdatedAt" = v_now,
        "UpdatedBy" = c_system_user
    FROM (
        SELECT 
            COALESCE(SUM(p."Area"), 0) AS total_area,
            COALESCE(SUM(p."TotalPopulation"), 0) AS total_pop,
            COALESCE(SUM(p."HouseholdPopulation"), 0) AS hhold_pop,
            COALESCE(SUM(p."HouseholdCount"), 0) AS hhold_cnt,
            ST_Multi(ST_Union(p."Boundaries")) AS new_geom
        FROM "Provinces" p
        WHERE p."Code" IN ('PH07012', 'PH07022') -- Bohol, Cebu
          AND NOT p."IsDeleted"
    ) sub
    WHERE r."Id" = v_r7_id;
    
    RAISE NOTICE 'Updated Region VII boundary and metrics (Bohol, Cebu).';

    -- 4. Update Region VI (Western Visayas) - Excluding Negros Occidental (+ Iloilo City HUC if excluded from Iloilo row)
    UPDATE "Regions" r
    SET 
        "Area" = sub.total_area,
        "TotalPopulation" = sub.total_pop + v_r6_huc_pop,
        "HouseholdPopulation" = sub.hhold_pop + v_r6_huc_hhpop,
        "HouseholdCount" = sub.hhold_cnt + v_r6_huc_hhcnt,
        "Boundaries" = sub.new_geom,
        "Center" = ST_Centroid(sub.new_geom),
        "UpdatedAt" = v_now,
        "UpdatedBy" = c_system_user
    FROM (
        SELECT 
            COALESCE(SUM(p."Area"), 0) AS total_area,
            COALESCE(SUM(p."TotalPopulation"), 0) AS total_pop,
            COALESCE(SUM(p."HouseholdPopulation"), 0) AS hhold_pop,
            COALESCE(SUM(p."HouseholdCount"), 0) AS hhold_cnt,
            ST_Multi(ST_Union(p."Boundaries")) AS new_geom
        FROM "Provinces" p
        WHERE p."RegionId" = v_r6_id AND p."Code" NOT IN ('PH06045')
          AND NOT p."IsDeleted"
    ) sub
    WHERE r."Id" = v_r6_id;

    RAISE NOTICE 'Updated Region VI boundary and metrics (Panay provinces + Guimaras).';

END $$;

COMMIT;

-- ==============================================================================
-- Verification Queries
-- ==============================================================================
-- 1. Province counts per region (Expected: PH06 = 5, PH07 = 2, PH18 = 3)
SELECT r."Code", r."Name", COUNT(p."Id") AS "ProvinceCount"
FROM "Regions" r
LEFT JOIN "Provinces" p ON p."RegionId" = r."Id" AND NOT p."IsDeleted"
WHERE r."Code" IN ('PH06', 'PH07', 'PH18')
GROUP BY r."Code", r."Name"
ORDER BY r."Code";

-- 2. Verify geometry validity
SELECT "Code", "Name", ST_IsValid("Boundaries") AS "GeometryIsValid", ST_GeometryType("Boundaries") AS "GeomType"
FROM "Regions"
WHERE "Code" IN ('PH06', 'PH07', 'PH18')
ORDER BY "Code";

-- 3. Post-migration RBAC audit: verify active user assignments across PH06, PH07, and PH18
--    Ensure users requiring access to Negros Occidental, Negros Oriental, or Siquijor are provisioned on PH18.
SELECT r."Code" AS "RegionCode", r."Name" AS "RegionName", COUNT(DISTINCT u."Id") AS "AssignedUserCount"
FROM "Regions" r
LEFT JOIN "UserRegions" ur ON ur."RegionId" = r."Id" AND NOT ur."IsDeleted"
LEFT JOIN "Users" u ON u."Id" = ur."UserId" AND NOT u."IsDeleted"
WHERE r."Code" IN ('PH06', 'PH07', 'PH18')
  AND NOT r."IsDeleted"
GROUP BY r."Code", r."Name"
ORDER BY r."Code";

-- 4. Verify PSA 2020 population totals including HUCs
--    Expected TotalPopulation: PH06 = 4,730,768 | PH07 = 6,545,603 | PH18 = 4,760,340 (Sum = 16,036,711)
SELECT "Code", "Name", "TotalPopulation", "HouseholdPopulation", "HouseholdCount"
FROM "Regions"
WHERE "Code" IN ('PH06', 'PH07', 'PH18')
  AND NOT "IsDeleted"
ORDER BY "Code";
