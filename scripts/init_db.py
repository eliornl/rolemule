#!/usr/bin/env python3
"""Create or upgrade the SQLite schema (CLI entry point).

Thin wrapper over ``models.schema_version.ensure_schema`` — the same code
path ``utils.database.connect_to_database`` runs on app boot. Safe and
idempotent; Docker entrypoint and ``make migrate`` call this first.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from models.schema_version import (  # noqa: E402
    BACKUP_KEEP,
    CURRENT_VERSION,
    MIGRATIONS,
    backup_database,
    database_path,
)

# Back-compat aliases for existing callers/tests.
_backup_database = backup_database
_database_path = database_path

__all__ = [
    "BACKUP_KEEP",
    "CURRENT_VERSION",
    "MIGRATIONS",
    "backup_database",
    "database_path",
    "initialize",
    "main",
]

logger = logging.getLogger("rolemule.init_db")


async def initialize() -> None:
    """Connect (which ensures the schema) and disconnect."""
    from utils.database import close_database_connection, connect_to_database

    await connect_to_database()
    await close_database_connection()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    asyncio.run(initialize())


if __name__ == "__main__":
    main()
