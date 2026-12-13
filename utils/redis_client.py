"""In-process cache backend.

The module name is kept as ``redis_client`` because 30 modules import these
helpers. RoleMule no longer talks to Redis: everything is served by
``utils.local_kv.LocalKV`` inside the single application process.
"""

from __future__ import annotations

import logging
from typing import Any

from utils.local_kv import get_local_kv
from utils.logging_config import sanitize_log_value

logger: logging.Logger = logging.getLogger(__name__)


async def get_redis_client() -> Any:
    """Return the process-wide in-memory KV store."""
    return get_local_kv()


async def connect_to_redis() -> Any:
    """Initialise the cache backend (no network connection)."""
    return get_local_kv()


async def check_redis_health() -> bool:
    """Ping the in-process store."""
    try:
        return bool(await get_local_kv().ping())
    except Exception as e:
        logger.error("Cache health check failed: %s", sanitize_log_value(e), exc_info=True)
        return False


async def close_redis_connection() -> None:
    """Release the in-process store.

    State is intentionally not cleared here: shutdown helpers may still read
    cached workflow state, and the process is exiting anyway.
    """
    return None
