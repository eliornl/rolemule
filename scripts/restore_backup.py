#!/usr/bin/env python3
"""Restore a RoleMule backup tarball (see ``scripts/backup.py``).

Usage:
    # 1. Stop the server first (Docker: docker compose down).
    python scripts/restore_backup.py data/backups/rolemule-backup-YYYYMMDD-HHMMSS.tar.gz --force

Safety:
- Refuses to run without ``--force``.
- Rejects tar members with absolute paths or ``..`` traversal.
- Verifies every ``*.db`` in the archive with ``PRAGMA integrity_check``
  *before* touching the live data directory.
- Snapshots the current data directory to ``backups/pre-restore-<stamp>/``
  inside the data dir before replacing anything.
- Entries recorded under ``__external__/<name>/`` (custom resume/log dirs
  from another machine) restore to ``<data_dir>/<name>/`` with a warning.

The server must be stopped while restoring; start it afterwards and the
schema migrations (if any) run on boot.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

EXTERNAL_PREFIX = "__external__"


def _validate_members(members) -> None:
    for member in members:
        name = member.name
        parts = Path(name).parts
        if name.startswith("/") or ".." in parts:
            raise ValueError(f"Unsafe path in backup archive: {name!r}")


def _integrity_ok(db_path: Path) -> bool:
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return False
    return row is not None and row[0] == "ok"


def restore_backup(tarball: Path, data_dir: Path, *, force: bool = False) -> dict:
    """Restore ``tarball`` into ``data_dir``. Returns a summary dict."""
    if not force:
        raise ValueError(
            "Refusing to restore without force=True — stop the server first, "
            "then pass --force."
        )
    if not tarball.exists():
        raise FileNotFoundError(f"Backup not found: {tarball}")
    data_dir = data_dir.resolve()

    with tempfile.TemporaryDirectory(prefix="rolemule-restore-") as staging_name:
        staging = Path(staging_name)
        with tarfile.open(tarball) as archive:
            members = archive.getmembers()
            _validate_members(members)
            archive.extractall(staging, filter="data")

        warnings: list[str] = []
        for db_file in sorted(staging.rglob("*.db")):
            if not _integrity_ok(db_file):
                raise ValueError(
                    f"Backup database {db_file.relative_to(staging)} failed "
                    "integrity_check — refusing to restore."
                )

        manifest_path = staging / "backup-manifest.json"
        if manifest_path.exists():
            try:
                json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ValueError(f"Backup manifest is unreadable: {exc}") from exc

        # Safety snapshot of the current data dir (excluding backups/).
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        safety_dir = data_dir / "backups" / f"pre-restore-{stamp}"
        if data_dir.exists():
            safety_dir.mkdir(parents=True, exist_ok=True)
            for entry in sorted(data_dir.iterdir()):
                if entry.name == "backups":
                    continue
                dest = safety_dir / entry.name
                if entry.is_dir():
                    shutil.copytree(entry, dest, symlinks=True)
                else:
                    shutil.copy2(entry, dest)

        # Clear the data dir (keep backups/, which holds the safety copy)
        # and lay down the restored files.
        data_dir.mkdir(parents=True, exist_ok=True)
        for entry in sorted(data_dir.iterdir()):
            if entry.name == "backups":
                continue
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink(missing_ok=True)

        restored = 0
        for path in sorted(staging.rglob("*")):
            if not path.is_file():
                continue
            arcname = str(path.relative_to(staging))
            if arcname == "backup-manifest.json":
                continue
            parts = Path(arcname).parts
            if parts and parts[0] == EXTERNAL_PREFIX:
                warnings.append(
                    f"{arcname} restored under data dir; original location "
                    "was outside it — move it back manually if needed."
                )
                arcname = str(Path(*parts[1:])) if len(parts) > 1 else arcname
            dest = data_dir / arcname
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dest)
            restored += 1

        secrets = data_dir / "secrets.json"
        if secrets.exists():
            secrets.chmod(0o600)

    return {
        "restored_files": restored,
        "safety_backup": str(safety_dir),
        "warnings": warnings,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Restore a RoleMule backup tarball.")
    parser.add_argument("tarball", type=Path, help="Path to rolemule-backup-*.tar.gz")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Required. Confirm the server is stopped and data may be replaced.",
    )
    parser.add_argument("--data-dir", type=Path, default=None, help="Override data directory")
    args = parser.parse_args()
    if not args.force:
        parser.error("refusing to restore without --force (stop the server first)")

    if args.data_dir is not None:
        data_dir = args.data_dir
    else:
        from utils.runtime_secrets import get_data_dir

        data_dir = get_data_dir()

    summary = restore_backup(args.tarball, data_dir, force=True)
    print(f"Restored {summary['restored_files']} file(s) into {data_dir}")
    print(f"Safety copy of previous data: {summary['safety_backup']}")
    for warning in summary["warnings"]:
        print(f"WARNING: {warning}")


if __name__ == "__main__":
    main()
