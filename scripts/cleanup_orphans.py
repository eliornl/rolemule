#!/usr/bin/env python3
"""Delete child rows whose parent user no longer exists (orphan cleanup).

Schema migrations tolerate pre-existing FK orphans (they log and leave
them), so long-lived databases can accumulate rows in user-owned tables
whose ``users`` row was deleted in an era without FK enforcement.
This script reports them (dry-run by default) and, with ``--apply``,
deletes them inside one transaction after taking a standard pre-migration
backup (``models.schema_version.backup_database``).

Scope: DB rows only. Resume files referenced by deleted
``user_resume_assets`` rows are left on disk (see ``make backup`` /
data-dir housekeeping). ``login_lockouts`` is intentionally untouched —
it is keyed by email (including unknown accounts) by design.

Usage:
    python scripts/cleanup_orphans.py           # dry-run counts
    python scripts/cleanup_orphans.py --apply   # backup + delete
"""

from __future__ import annotations

import argparse
import logging
import sqlite3
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from models.schema_version import backup_database, database_path  # noqa: E402

logger = logging.getLogger("cleanup_orphans")

# Child tables carrying a user_id FK to users.id (keep in sync with
# models/database.py FK definitions).
CHILD_TABLES = (
    "user_profiles",
    "user_workflow_preferences",
    "job_applications",
    "workflow_sessions",
    "personal_access_tokens",
    "user_resume_assets",
)


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def find_orphans(db_path: Path) -> dict[str, int]:
    """Per-table counts of rows whose user_id has no users row."""
    counts: dict[str, int] = {}
    conn = sqlite3.connect(db_path)
    try:
        for table in CHILD_TABLES:
            if not _table_exists(conn, table):
                continue
            counts[table] = conn.execute(
                f"SELECT COUNT(*) FROM {table} "
                "WHERE user_id IS NULL "
                "OR user_id NOT IN (SELECT id FROM users)"
            ).fetchone()[0]
    finally:
        conn.close()
    return counts


def purge_orphans(db_path: Path, *, backup: bool = True) -> dict[str, int]:
    """Delete orphan rows in one transaction; return per-table counts."""
    counts = find_orphans(db_path)
    if backup:
        backup_database(db_path)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        for table, count in counts.items():
            if count:
                conn.execute(
                    f"DELETE FROM {table} "
                    "WHERE user_id IS NULL "
                    "OR user_id NOT IN (SELECT id FROM users)"
                )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Report (and optionally delete) rows orphaned from deleted users."
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually delete orphan rows (a backup is taken first). "
        "Without this flag the script only reports counts.",
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=None,
        help="Override the configured SQLite database path (default: from settings).",
    )
    args = parser.parse_args(argv)

    db_path: Path = args.db_path or database_path()
    counts = find_orphans(db_path)
    total = sum(counts.values())
    for table, count in sorted(counts.items()):
        print(f"{table}: {count} orphan row(s)")
    print(f"total: {total} orphan row(s) in {db_path}")

    if not args.apply:
        print("Dry-run only — re-run with --apply to delete.")
        return 0
    if total == 0:
        print("Nothing to delete.")
        return 0
    purge_orphans(db_path)
    remaining = sum(find_orphans(db_path).values())
    print(f"Deleted {total} orphan row(s); {remaining} remain.")
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    raise SystemExit(main())
