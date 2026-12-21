#!/usr/bin/env python3
"""
Applies staged GeoJSON boundary files to NTC.QoS.API with automatic backup.
Dynamically resolves paths relative to the repository root for cross-platform compatibility.
"""

import os
import sys
import shutil
import hashlib
import tempfile
import argparse
import datetime
from pathlib import Path


def sha256_file(path: Path) -> str:
    """Compute SHA-256 digest of a file using streaming reads."""
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def files_identical(path_a: Path, path_b: Path) -> bool:
    """Check whether two regular files have identical size and SHA-256 contents."""
    if not path_a.exists() or not path_b.exists():
        return False
    if path_a.stat().st_size != path_b.stat().st_size:
        return False
    return sha256_file(path_a) == sha256_file(path_b)


def reject_if_symlink(path: Path, label: str) -> None:
    """Refuse to operate on symbolic links."""
    if path.is_symlink():
        raise ValueError(f"Refusing to operate on symlink for {label}: {path}")


def atomic_copy2(src: Path, dst: Path) -> None:
    """Copy src to dst atomically via a temporary file in dst.parent, rejecting symlinks."""
    reject_if_symlink(src, "source file")
    reject_if_symlink(dst, "destination file")
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=dst.parent, prefix=f".{dst.name}.", suffix=".tmp", delete=False
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
            with open(src, "rb") as f_src:
                shutil.copyfileobj(f_src, tmp_file, length=1024 * 1024)
        shutil.copystat(src, tmp_path)
        os.replace(tmp_path, dst)
        tmp_path = None
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def is_already_migrated_or_staged(orig: Path, staged: Path) -> bool:
    """
    Check if the target file is already migrated or identical to staged.
    Prevents creating a pre-migration backup from an already-migrated file.
    """
    if not orig.exists():
        return False

    # Check 1: Full SHA-256 match against staged file
    try:
        if files_identical(orig, staged):
            return True
    except OSError:
        pass

    # Check 2: Full-file content scan for RA 12000 NIR markers (PH18 / Negros Island Region)
    try:
        with open(orig, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if '"PH18"' in line or "Negros Island Region" in line or '"ADM1_PCODE":"PH18"' in line:
                    return True
    except OSError:
        pass

    return False


def main():
    repo_root = Path(__file__).resolve().parent.parent
    default_api_dir = repo_root / "NTC.QoS.API"

    parser = argparse.ArgumentParser(description="Applies staged GeoJSON boundary files to NTC.QoS.API with backup.")
    parser.add_argument(
        "--api-dir",
        type=Path,
        default=default_api_dir,
        help="Path to NTC.QoS.API directory (defaults to <repo_root>/NTC.QoS.API)."
    )
    parser.add_argument(
        "--staging-dir",
        type=Path,
        default=None,
        help="Path to staging directory (defaults to <api-dir>/geojson_staging)."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate execution without modifying or copying any files."
    )
    parser.add_argument(
        "--log-file",
        type=Path,
        default=None,
        help="Optional path to write structured audit log output."
    )
    args = parser.parse_args()

    reject_if_symlink(args.api_dir, "API directory")
    if args.staging_dir is not None:
        reject_if_symlink(args.staging_dir, "staging directory")
    if args.log_file is not None:
        reject_if_symlink(args.log_file, "log file")

    root_api = args.api_dir.resolve()
    staging_dir = (args.staging_dir or (root_api / "geojson_staging")).resolve()
    log_handle = open(args.log_file, "a", encoding="utf-8") if args.log_file else None

    try:
        def audit_log(msg: str):
            timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            prefix = f"[{timestamp}] " if not msg.startswith("=") else ""
            formatted = f"{prefix}{msg}"
            print(formatted)
            if log_handle:
                log_handle.write(formatted + "\n")
                log_handle.flush()

        files = ["admin1.geojson", "admin2.geojson", "admin3.geojson", "admin4.geojson"]

        audit_log("=" * 60)
        audit_log("Applying Staged GeoJSON Boundary Files to NTC.QoS.API")
        audit_log(f"Execution Mode:    {'DRY-RUN (Simulated)' if args.dry_run else 'LIVE'}")
        audit_log(f"Target Directory:  {root_api}")
        audit_log(f"Staging Directory: {staging_dir}")
        if args.log_file:
            audit_log(f"Audit Log File:    {args.log_file.resolve()}")
        audit_log("=" * 60)

        # 1. Verify all staged files exist and are not symlinks
        for f in files:
            staged_file = staging_dir / f
            reject_if_symlink(staged_file, f"staged {f}")
            if not staged_file.exists():
                audit_log(f"Error: Staged file {staged_file} does not exist!")
                sys.exit(1)

        # 2. Backup existing originals
        for f in files:
            orig = root_api / f
            bak = root_api / f"{f}.bak_pre_ra12000"
            staged_file = staging_dir / f
            reject_if_symlink(orig, f"target {f}")
            reject_if_symlink(bak, f"backup {bak.name}")

            if bak.exists():
                audit_log(f"Backup {bak.name} already exists (skipping overwrite).")
            elif orig.exists():
                if is_already_migrated_or_staged(orig, staged_file):
                    audit_log(f"Notice: {orig.name} is already migrated or matches staged file. Skipping backup to protect pre-migration baseline.")
                else:
                    orig_size_mb = orig.stat().st_size / (1024 * 1024)
                    if args.dry_run:
                        audit_log(f"[DRY-RUN] Would backup: {orig.name} ({orig_size_mb:.2f} MB) -> {bak.name}")
                    else:
                        audit_log(f"Backing up: {orig.name} ({orig_size_mb:.2f} MB) -> {bak.name}...")
                        atomic_copy2(orig, bak)

        # 3. Copy staged into root_api
        for f in files:
            staged_file = staging_dir / f
            target_file = root_api / f
            reject_if_symlink(staged_file, f"staged {f}")
            reject_if_symlink(target_file, f"target {f}")
            staged_size_mb = staged_file.stat().st_size / (1024 * 1024)

            if files_identical(target_file, staged_file):
                audit_log(f"Skipping copy: {target_file.name} is already up to date with staged file.")
                continue

            if args.dry_run:
                audit_log(f"[DRY-RUN] Would copy: {staged_file.name} ({staged_size_mb:.2f} MB) -> {target_file.name}")
            else:
                audit_log(f"Copying: {staged_file.name} ({staged_size_mb:.2f} MB) -> {target_file}...")
                atomic_copy2(staged_file, target_file)

        if args.dry_run:
            audit_log("\n[SUCCESS] [DRY-RUN] Simulation completed successfully. No files were modified on disk.")
        else:
            audit_log("\n[SUCCESS] Successfully applied all staged GeoJSON files to NTC.QoS.API!")
            audit_log("Original files backed up with '.bak_pre_ra12000' suffix.")
    finally:
        if log_handle:
            log_handle.close()

if __name__ == "__main__":
    main()
