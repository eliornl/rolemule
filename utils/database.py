"""
Database utilities for RoleMule.

SQLite is the only supported backend. File-backed URLs use a bounded
``AsyncAdaptedQueuePool``; in-memory URLs keep ``NullPool``. WAL mode
lets a background workflow and the UI read/write concurrently without
"database is locked" errors on a single-user install.
"""

import logging
from typing import Optional, AsyncGenerator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    AsyncEngine,
    create_async_engine,
    async_sessionmaker,
)
from pathlib import Path

from sqlalchemy import event, text
from sqlalchemy.pool import AsyncAdaptedQueuePool

from config.settings import get_settings, get_database_settings
from utils.logging_config import sanitize_log_value

# =============================================================================
# CONFIGURATION
# =============================================================================

# Module logger
logger: logging.Logger = logging.getLogger(__name__)

# =============================================================================
# GLOBAL VARIABLES
# =============================================================================

# Global database connection instances
# Using singleton pattern for efficient resource management
_engine: Optional[AsyncEngine] = None
_async_session_factory: Optional[async_sessionmaker[AsyncSession]] = None

# =============================================================================
# CORE DATABASE FUNCTIONS
# =============================================================================


async def get_engine() -> AsyncEngine:
    """
    Get or create the SQLAlchemy async engine.

    Returns:
        AsyncEngine: SQLAlchemy async engine instance
    """
    global _engine

    if _engine is None:
        await connect_to_database()

    return _engine


async def get_database() -> AsyncSession:
    """
    Get database session dependency for FastAPI endpoints.

    This function provides a database session for use as a FastAPI
    dependency. It ensures efficient resource usage by using the
    session factory pattern.

    Returns:
        AsyncSession: Active SQLite database session

    Raises:
        Exception: If database connection fails
    """
    global _async_session_factory

    if _async_session_factory is None:
        await connect_to_database()

    async with _async_session_factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    """
    Alternative session getter that yields a session.
    Used for background tasks and non-FastAPI contexts.

    Yields:
        AsyncSession: Database session
    """
    global _async_session_factory

    if _async_session_factory is None:
        await connect_to_database()

    async with _async_session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


@asynccontextmanager
async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """
    Context manager for database sessions.
    Used in background tasks and standalone operations.

    Usage:
        async with get_session() as session:
            result = await session.execute(query)

    Yields:
        AsyncSession: Database session with auto-commit/rollback
    """
    global _async_session_factory

    if _async_session_factory is None:
        await connect_to_database()

    async with _async_session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


def _ensure_sqlite_dir(url: str) -> None:
    """Create the parent folder for a file-backed SQLite URL."""
    prefix = "sqlite+aiosqlite:///"
    if not url.startswith(prefix):
        return
    # sqlite+aiosqlite:///./data/rolemule.db → ./data/rolemule.db
    path = url[len(prefix) :]
    if path in (":memory:",) or path.startswith("file:"):
        return
    Path(path).parent.mkdir(parents=True, exist_ok=True)


def _set_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
    """Apply SQLite settings that matter for concurrent HTTP + workflow access."""
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.execute("PRAGMA temp_store=MEMORY")
    finally:
        cursor.close()


async def connect_to_database() -> None:
    """Connect to SQLite and create tables if they do not exist."""
    global _engine, _async_session_factory

    get_settings()
    db_settings = get_database_settings()

    try:
        _ensure_sqlite_dir(db_settings.async_database_url)
        # settings.py always reports NullPool; override here (without editing
        # settings) for file-backed DBs so connections are reused instead of
        # opened per checkout. In-memory URLs must keep NullPool — each new
        # connection there is a fresh empty database. AsyncAdaptedQueuePool is
        # the async-engine counterpart of QueuePool (the async engine rejects
        # a plain sync QueuePool).
        pool_params = dict(db_settings.connection_pool_params)
        if ":memory:" not in db_settings.async_database_url:
            pool_params.update(
                poolclass=AsyncAdaptedQueuePool,
                pool_size=5,
                max_overflow=5,
                pool_pre_ping=False,
            )
        _engine = create_async_engine(
            db_settings.async_database_url,
            echo=False,
            **pool_params,
        )
        event.listen(_engine.sync_engine, "connect", _set_sqlite_pragmas)

        _async_session_factory = async_sessionmaker(
            bind=_engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autocommit=False,
            autoflush=False,
        )

        async with _engine.begin() as conn:
            await conn.execute(text("SELECT 1"))

        logger.info("Successfully connected to SQLite database")

        # Create/stamp/upgrade schema (models.schema_version). Runs on
        # every boot so app, Docker entrypoint and CLI scripts agree.
        from models.schema_version import ensure_schema

        await ensure_schema(_engine)

        logger.info("Database tables created/verified successfully")

    except Exception as e:
        logger.error('Database connection failed: %s', sanitize_log_value(e), exc_info=True)
        raise


async def check_database_health() -> bool:
    """
    Perform database health check and connection validation.

    This function validates the current database connection by executing
    a simple query. It's useful for health check endpoints and monitoring
    systems to verify database connectivity.

    Returns:
        bool: True if database is healthy and responsive, False otherwise
    """
    try:
        if _engine is None:
            logger.warning("Database health check failed: No active connection")
            return False

        async with _engine.begin() as conn:
            await conn.execute(text("SELECT 1"))

        return True

    except Exception as e:
        logger.error('Database health check failed: %s', sanitize_log_value(e), exc_info=True)
        return False


async def close_database_connection() -> None:
    """
    Close database connection and clean up resources.

    This function properly closes the SQLite connection and resets global
    connection variables. It should be called during application shutdown
    to ensure graceful cleanup of database resources.
    """
    global _engine, _async_session_factory

    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _async_session_factory = None
        logger.info("Database connection closed successfully")


# =============================================================================
# TRANSACTION HELPERS
# =============================================================================


async def execute_in_transaction(func, *args, **kwargs):
    """
    Execute a function within a database transaction.

    Args:
        func: Async function that takes a session as first argument
        *args: Additional positional arguments for func
        **kwargs: Additional keyword arguments for func

    Returns:
        Result of the function execution
    """
    async with get_session() as session:
        return await func(session, *args, **kwargs)
