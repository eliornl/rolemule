#!/usr/bin/env python3
"""Create a timestamped tarball of the RoleMule data directory.

Includes the SQLite database, ``checkpoints.db``, ``secrets.json``, resumes,
and (optionally) exports. Previous backups are excluded from the archive.

Consistency: ``*.db`` files are copied with the SQLite backup API (a
transactionally consistent snapshot even while the server is running),
falling back to a raw file copy when a file is not a readable database.
The configured database is located via settings, so a custom database
path outside the data directory is still backed up; custom resume/log
directories outside the data directory are included under
``__external__/<name>/`` and recorded in ``backup-manifest.json``.
Only the newest ``BACKUP_KEEP`` archives are retained. The archive
contains ``secrets.json`` and is written with ``0600`` permissions.

Restore with ``scripts/restore_backup.py``.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy.engine import make_url

from config.settings import get_database_settings, get_settings
from utils.runtime_secrets import get_data_dir

BACKUP_KEEP = 10
EXTERNAL_PREFIX = "__external__"


def _database_files() -> list[Path]:
    """Return the configured SQLite file plus its WAL/SHM siblings."""
    url = make_url(get_database_settings().async_database_url)
    if not url.database or url.database == ":memory:":
        return []
    db_path = Path(url.database)
    return [db_path, Path(f"{db_path}-wal"), Path(f"{db_path}-shm")]


def _checkpoint(db_path: Path) -> None:
    """Flush the WAL into the main DB file so a raw copy is consistent."""
    if not db_path.exists():
        return
    try:
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("PRAGMA wal_checkpoint(FULL)")
        finally:
            conn.close()
    except sqlite3.Error:
        pass  # The -wal file is archived alongside the DB either way.


def _snapshot_sqlite(src: Path, dest: Path) -> bool:
    """Copy ``src`` to ``dest`` via the SQLite backup API.

    The backup API reads a consistent snapshot under WAL without
    copying -wal/-shm siblings. Returns False (and removes ``dest``)
    when ``src`` is not a readable SQLite database.
    """
    try:
        src_conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
        try:
            dest_conn = sqlite3.connect(dest)
            try:
                src_conn.backup(dest_conn)
            finally:
                dest_conn.close()
        finally:
            src_conn.close()
        return True
    except sqlite3.Error:
        dest.unlink(missing_ok=True)
        return False


def _external_dirs(data_dir: Path) -> list[Path]:
    """Configured resume/log dirs that live outside the data directory."""
    settings = get_settings()
    found: list[Path] = []
    for candidate in (settings.user_resume_storage_dir, settings.log_dir):
        try:
            resolved = Path(candidate).expanduser().resolve()
        except (OSError, RuntimeError):
            continue
        if not resolved.exists() or not resolved.is_dir():
            continue
        if resolved == data_dir or data_dir in resolved.parents:
            continue
        found.append(resolved)
    return found


def create_backup() -> Path:
    data_dir = get_data_dir().resolve()
    if not data_dir.exists():
        raise SystemExit(f"Data directory not found: {data_dir}")

    db_files = _database_files()
    if db_files:
        _checkpoint(db_files[0])

    entries: dict[str, Path] = {}
    for path in sorted(data_dir.rglob("*")):
        relative = path.relative_to(data_dir)
        if relative.parts[0] == "backups" or not path.is_file():
            continue
        entries[str(relative)] = path
    # The configured DB (which may live outside the data dir) wins on arcname.
    for db_file in db_files:
        if db_file.exists():
            entries[db_file.name] = db_file

    external_dirs = _external_dirs(data_dir)
    for directory in external_dirs:
        for path in sorted(directory.rglob("*")):
            if not path.is_file():
                continue
            arcname = f"{EXTERNAL_PREFIX}/{directory.name}/{path.relative_to(directory)}"
            entries[arcname] = path

    backup_dir = data_dir / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    target = backup_dir / f"rolemule-backup-{stamp}.tar.gz"

    with tempfile.TemporaryDirectory(prefix="rolemule-backup-") as staging_name:
        staging = Path(staging_name)
        snapshotted: set[str] = set()
        staged_entries: list[tuple[str, Path]] = []
        for arcname, path in entries.items():
            staged = path
            if path.suffix == ".db":
                dest = staging / arcname
                dest.parent.mkdir(parents=True, exist_ok=True)
                if _snapshot_sqlite(path, dest):
                    staged = dest
                    snapshotted.add(arcname)
            staged_entries.append((arcname, staged))
        # WAL/SHM siblings of successfully snapshotted DBs are redundant.
        staged_entries = [
            (arcname, staged)
            for arcname, staged in staged_entries
            if not (
                (arcname.endswith("-wal") or arcname.endswith("-shm"))
                and arcname[:-4] in snapshotted
            )
        ]

        manifest = {
            "format": 1,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "files": [
                {"arcname": arcname, "source": str(path)}
                for arcname, path in staged_entries
            ],
            "external_dirs": [str(d) for d in external_dirs],
        }
        manifest_path = staging / "backup-manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

        with tarfile.open(target, "w:gz") as archive:
            for arcname, staged in staged_entries:
                archive.add(staged, arcname=arcname)
            archive.add(manifest_path, arcname="backup-manifest.json")

    os.chmod(target, 0o600)

    for old in sorted(backup_dir.glob("rolemule-backup-*.tar.gz"))[:-BACKUP_KEEP]:
        old.unlink(missing_ok=True)

    return target


def main() -> None:
    target = create_backup()
    print(f"Backup written to {target}")


if __name__ == "__main__":
    main()
