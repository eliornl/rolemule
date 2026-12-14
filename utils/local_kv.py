"""
In-process key-value store with Redis-like methods.

The only cache backend in the self-hosted build — no Redis server needed.
Single process only — data is lost on restart. Pipeline execution is
atomic: queued ops run under one lock acquisition.
"""

from __future__ import annotations

import asyncio
import fnmatch
import time
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple


class _Pipeline:
    """Queued commands executed atomically by ``LocalKV.pipeline().execute()``."""

    def __init__(self, store: "LocalKV") -> None:
        self._store = store
        self._ops: List[Tuple[Any, ...]] = []

    def get(self, key: str) -> "_Pipeline":
        self._ops.append(("get", key))
        return self

    def ttl(self, key: str) -> "_Pipeline":
        self._ops.append(("ttl", key))
        return self

    def incr(self, key: str) -> "_Pipeline":
        self._ops.append(("incr", key))
        return self

    def expire(self, key: str, seconds: int) -> "_Pipeline":
        self._ops.append(("expire", key, seconds))
        return self

    def set(self, key: str, value: str, ex: Optional[int] = None, nx: bool = False) -> "_Pipeline":
        self._ops.append(("set", key, value, ex, nx))
        return self

    def setex(self, key: str, seconds: int, value: str) -> "_Pipeline":
        self._ops.append(("setex", key, seconds, value))
        return self

    async def execute(self) -> List[Any]:
        store = self._store
        results: List[Any] = []
        async with store._lock:
            for op in self._ops:
                name = op[0]
                if name == "get":
                    results.append(store._get_core(op[1]))
                elif name == "ttl":
                    results.append(store._ttl_core(op[1]))
                elif name == "incr":
                    results.append(store._incr_core(op[1]))
                elif name == "expire":
                    results.append(store._expire_core(op[1], op[2]))
                elif name == "set":
                    results.append(store._set_core(op[1], op[2], op[3], op[4]))
                elif name == "setex":
                    results.append(store._set_core(op[1], op[3], op[2], False))
        self._ops.clear()
        return results


class LocalKV:
    """Minimal Redis stand-in for cache, locks, rate limits, and auth tokens."""

    # Keep memory bounded on long-running installs. TTLs normally expire keys;
    # these limits protect against a bug or a very long cache-heavy session.
    MAX_ENTRIES = 10_000
    SWEEP_EVERY = 256

    def __init__(self) -> None:
        self._data: Dict[str, Tuple[str, Optional[float]]] = {}
        self._lock = asyncio.Lock()
        self._hits = 0
        self._misses = 0
        self._writes = 0
        self._evictions = 0

    def _expired(self, expires_at: Optional[float]) -> bool:
        return expires_at is not None and expires_at <= time.monotonic()

    # -- Lock-free cores: caller must hold ``self._lock``. -------------------

    def _purge_key(self, key: str) -> None:
        entry = self._data.get(key)
        if entry and self._expired(entry[1]):
            del self._data[key]

    def _purge_expired(self) -> int:
        """Drop expired entries. Caller must hold ``self._lock``."""
        expired = [key for key, (_, exp) in self._data.items() if self._expired(exp)]
        for key in expired:
            del self._data[key]
        return len(expired)

    def _evict_overflow(self) -> None:
        """Drop entries closest to expiry when the store exceeds its cap."""
        overflow = len(self._data) - self.MAX_ENTRIES
        if overflow <= 0:
            return
        ordered = sorted(
            self._data.items(),
            key=lambda item: item[1][1] if item[1][1] is not None else float("inf"),
        )
        for key, _ in ordered[:overflow]:
            del self._data[key]
        self._evictions += overflow

    def _after_write(self) -> None:
        """Periodic maintenance. Caller must hold ``self._lock``."""
        self._writes += 1
        if self._writes % self.SWEEP_EVERY == 0:
            self._purge_expired()
            self._evict_overflow()

    def _get_core(self, key: str) -> Optional[str]:
        self._purge_key(key)
        entry = self._data.get(key)
        if entry is None:
            self._misses += 1
            return None
        self._hits += 1
        return entry[0]

    def _set_core(
        self, key: str, value: Any, ex: Optional[int], nx: bool
    ) -> Optional[bool]:
        text = value if isinstance(value, str) else str(value)
        expires_at = time.monotonic() + ex if ex else None
        self._purge_key(key)
        if nx and key in self._data:
            return None
        self._data[key] = (text, expires_at)
        self._after_write()
        return True

    def _delete_core(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            self._purge_key(key)
            if self._data.pop(key, None) is not None:
                removed += 1
        return removed

    def _getdel_core(self, key: str) -> Optional[str]:
        self._purge_key(key)
        entry = self._data.pop(key, None)
        return entry[0] if entry else None

    def _incr_core(self, key: str) -> int:
        self._purge_key(key)
        entry = self._data.get(key)
        current = int(entry[0]) if entry else 0
        new_val = current + 1
        expires_at = entry[1] if entry else None
        self._data[key] = (str(new_val), expires_at)
        self._after_write()
        return new_val

    def _expire_core(self, key: str, seconds: int) -> bool:
        self._purge_key(key)
        entry = self._data.get(key)
        if entry is None:
            return False
        self._data[key] = (entry[0], time.monotonic() + seconds)
        return True

    def _ttl_core(self, key: str) -> int:
        self._purge_key(key)
        entry = self._data.get(key)
        if entry is None:
            return -2
        if entry[1] is None:
            return -1
        return max(0, int(entry[1] - time.monotonic()))

    # -- Public async API -----------------------------------------------------

    async def purge_expired(self) -> int:
        """Remove expired entries immediately (used by tests and maintenance)."""
        async with self._lock:
            return self._purge_expired()

    async def ping(self) -> bool:
        return True

    async def get(self, key: str) -> Optional[str]:
        async with self._lock:
            return self._get_core(key)

    async def set(
        self,
        key: str,
        value: Any,
        ex: Optional[int] = None,
        nx: bool = False,
        **_kwargs: Any,
    ) -> Optional[bool]:
        async with self._lock:
            return self._set_core(key, value, ex, nx)

    async def setex(self, key: str, seconds: int, value: Any) -> bool:
        await self.set(key, value, ex=seconds)
        return True

    async def delete(self, *keys: str) -> int:
        async with self._lock:
            return self._delete_core(*keys)

    async def getdel(self, key: str) -> Optional[str]:
        async with self._lock:
            return self._getdel_core(key)

    async def incr(self, key: str) -> int:
        async with self._lock:
            return self._incr_core(key)

    async def expire(self, key: str, seconds: int) -> bool:
        async with self._lock:
            return self._expire_core(key, seconds)

    async def ttl(self, key: str) -> int:
        async with self._lock:
            return self._ttl_core(key)

    async def scan(
        self,
        cursor: int = 0,
        match: str = "*",
        count: int = 100,
    ) -> Tuple[int, List[str]]:
        async with self._lock:
            expired = [k for k, (_, exp) in self._data.items() if self._expired(exp)]
            for key in expired:
                del self._data[key]
            keys = [k for k in self._data if fnmatch.fnmatch(k, match)]
        start = int(cursor) if cursor else 0
        chunk = keys[start : start + count]
        next_cursor = start + len(chunk)
        if next_cursor >= len(keys):
            return 0, chunk
        return next_cursor, chunk

    async def scan_iter(self, match: str = "*", count: int = 100) -> AsyncIterator[str]:
        # Snapshot the matching keys first: callers commonly delete keys while
        # iterating, and offset-based paging over a mutating store would skip
        # entries (the store is capped, so materializing keys is cheap).
        _, keys = await self.scan(0, match=match, count=max(count, len(self._data) + 1) if self._data else count)
        for key in keys:
            yield key

    async def info(self, section: str = "default") -> Dict[str, Any]:
        if section == "memory":
            return {"used_memory_human": "in-process"}
        if section == "stats":
            return {
                "keyspace_hits": self._hits,
                "keyspace_misses": self._misses,
                "evicted_keys": self._evictions,
            }
        return {}

    def pipeline(self) -> _Pipeline:
        return _Pipeline(self)

    async def close(self) -> None:
        return None


_local_kv: Optional[LocalKV] = None


def get_local_kv() -> LocalKV:
    """Return the process-wide in-memory store (singleton)."""
    global _local_kv
    if _local_kv is None:
        _local_kv = LocalKV()
    return _local_kv


def reset_local_kv() -> None:
    """Clear the singleton (tests)."""
    global _local_kv
    _local_kv = None


# -- Cache-client facade -----------------------------------------------------
# Historically these lived in utils/redis_client.py (kept name while 30
# modules imported them). The store is in-process LocalKV; the facade
# names are retained so callers read the same as with a Redis client.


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
        import logging

        from utils.logging_config import sanitize_log_value

        logging.getLogger(__name__).error(
            "Cache health check failed: %s", sanitize_log_value(e), exc_info=True
        )
        return False


async def close_redis_connection() -> None:
    """Release the in-process store.

    State is intentionally not cleared here: shutdown helpers may still read
    cached workflow state, and the process is exiting anyway.
    """
    return None
