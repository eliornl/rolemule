#!/usr/bin/env python3
"""Create a timestamped tarball of the RoleMule data directory.

Includes the SQLite database, ``secrets.json``, resumes, and (optionally)
exports. Previous backups are excluded from the archive.

The database file is located via settings (``DATABASE_URL``), so a custom
database path outside the data directory is still backed up. The archive
contains ``secrets.json`` and is written with ``0600`` permissions.
"""

from __future__ import annotations

import os
import sqlite3
import sys
import tarfile
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy.engine import make_url

from config.settings import get_database_settings
from utils.runtime_secrets import get_data_dir


def _database_files() -> list[Path]:
    """Return the configured SQLite file plus its WAL/SHM siblings."""
    url = make_url(get_database_settings().async_database_url)
    if not url.database or url.database == ":memory:":
        return []
    db_path = Path(url.database)
    return [db_path, Path(f"{db_path}-wal"), Path(f"{db_path}-shm")]


def _checkpoint(db_path: Path) -> None:
    """Flush the WAL into the main DB file so the tarball copy is consistent."""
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

    backup_dir = data_dir / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    target = backup_dir / f"rolemule-backup-{stamp}.tar.gz"

    with tarfile.open(target, "w:gz") as archive:
        for arcname, path in entries.items():
            archive.add(path, arcname=arcname)
    os.chmod(target, 0o600)

    return target


def main() -> None:
    target = create_backup()
    print(f"Backup written to {target}")


if __name__ == "__main__":
    main()
