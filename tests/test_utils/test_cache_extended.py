"""Extended tests for utils/cache.py — stampede locks, invalidation, edge cases."""

import json
import uuid
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from utils.cache import (
    RateLimitResult,
    acquire_compute_lock,
    cache_get,
    cache_set,
    check_rate_limit,
    check_rate_limit_with_headers,
    get_cache_stats,
    get_cached_cv_optimization,
    get_cached_interview_prep,
    clear_login_attempts,
    get_login_attempts,
    get_rate_limit_remaining,
    record_failed_login,
    invalidate_cv_optimization,
    invalidate_interview_prep,
    invalidate_user_llm_cache,
    release_compute_lock,
)


@asynccontextmanager
async def _null_get_session():
    """utils.database.get_session backed by the real test DB (commits on exit)."""
    from tests.test_api.conftest import _NullSessionLocal

    async with _NullSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise




@pytest.mark.asyncio
async def test_acquire_compute_lock_no_redis_fail_open() -> None:
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=None)):
        assert await acquire_compute_lock("job-key") is True


@pytest.mark.asyncio
async def test_acquire_compute_lock_already_locked(mock_redis) -> None:
    mock_redis.set = AsyncMock(return_value=None)
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=mock_redis)):
        assert await acquire_compute_lock("busy-key") is False


@pytest.mark.asyncio
async def test_acquire_compute_lock_redis_error_fail_open(mock_redis) -> None:
    mock_redis.set = AsyncMock(side_effect=RuntimeError("redis down"))
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=mock_redis)):
        assert await acquire_compute_lock("err-key") is True


@pytest.mark.asyncio
async def test_release_compute_lock_no_redis() -> None:
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=None)):
        assert await release_compute_lock("k") is False


@pytest.mark.asyncio
async def test_release_compute_lock_error(mock_redis) -> None:
    mock_redis.delete = AsyncMock(side_effect=RuntimeError("fail"))
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=mock_redis)):
        assert await release_compute_lock("k") is False


@pytest.mark.asyncio
async def test_cache_set_redis_error(mock_redis) -> None:
    mock_redis.set = AsyncMock(side_effect=RuntimeError("fail"))
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=mock_redis)):
        assert await cache_set("k", {"a": 1}, ttl=60) is False


@pytest.mark.asyncio
async def test_cache_get_invalid_json(mock_redis) -> None:
    mock_redis.get = AsyncMock(return_value="not-json{")
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=mock_redis)):
        assert await cache_get("k") is None


@pytest.mark.asyncio
async def test_get_cached_interview_prep_hit(mock_redis) -> None:
    wrapped = {"cached_at": "t", "data": {"questions": []}}
    mock_redis.get = AsyncMock(return_value=json.dumps(wrapped))
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=mock_redis)):
        result = await get_cached_interview_prep("sid-1")
        assert result["data"]["questions"] == []


@pytest.mark.asyncio
async def test_get_cached_interview_prep_miss(mock_redis) -> None:
    mock_redis.get = AsyncMock(return_value=None)
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=mock_redis)):
        assert await get_cached_interview_prep("sid-miss") is None


@pytest.mark.asyncio
async def test_interview_prep_cache_roundtrip(mock_redis) -> None:
    from utils.cache import cache_interview_prep

    mock_redis.set = AsyncMock(return_value=True)
    mock_redis.delete = AsyncMock(return_value=1)
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=mock_redis)):
        assert await cache_interview_prep("sid", {"q": 1}) is True
        assert await invalidate_interview_prep("sid") is True


@pytest.mark.asyncio
async def test_get_cached_cv_optimization_unwraps_data(mock_redis) -> None:
    wrapped = {"cached_at": "t", "data": {"score": 90}}
    mock_redis.get = AsyncMock(return_value=json.dumps(wrapped))
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=mock_redis)):
        assert await get_cached_cv_optimization("cv-sid") == {"score": 90}


@pytest.mark.asyncio
async def test_cv_optimization_cache_invalidate(mock_redis) -> None:
    from utils.cache import cache_cv_optimization

    mock_redis.set = AsyncMock(return_value=True)
    mock_redis.delete = AsyncMock(return_value=1)
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=mock_redis)):
        assert await cache_cv_optimization("cv-sid", {"iterations": []}) is True
        assert await invalidate_cv_optimization("cv-sid") is True


@pytest.mark.asyncio
async def test_invalidate_user_llm_cache_scans_and_deletes() -> None:
    mock_redis = AsyncMock()

    async def _scan_iter(match=None, count=100):
        yield "v1:llm_response:u1:abc"

    mock_redis.scan_iter = _scan_iter
    mock_redis.delete = AsyncMock(return_value=1)
    with patch("utils.local_kv.get_redis_client", AsyncMock(return_value=mock_redis)):
        deleted = await invalidate_user_llm_cache("u1")
        assert deleted == 1


@pytest.mark.asyncio
async def test_invalidate_user_llm_cache_no_redis() -> None:
    with patch("utils.cache.get_redis_client", AsyncMock(return_value=None)):
        assert await invalidate_user_llm_cache("u1") == 0


@pytest.mark.asyncio
async def test_check_rate_limit_redis_exception_fails_open() -> None:
    redis = AsyncMock()
    redis.get = AsyncMock(side_effect=RuntimeError("boom"))
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=redis)):
        allowed, remaining = await check_rate_limit("exc:1", limit=5, window_seconds=60)
        assert allowed is True
        assert remaining == 5


@pytest.mark.asyncio
async def test_check_rate_limit_with_headers_exceeded(mock_redis) -> None:
    mock_redis.incr = AsyncMock(return_value=11)
    mock_redis.expire = AsyncMock(return_value=True)
    mock_redis.ttl = AsyncMock(return_value=45)
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=mock_redis)):
        result = await check_rate_limit_with_headers("u:blocked", limit=5, window_seconds=60)
        assert result.allowed is False
        assert result.remaining == 0


@pytest.mark.asyncio
async def test_check_rate_limit_with_headers_exception_fallback() -> None:
    redis = AsyncMock()
    redis.incr = AsyncMock(side_effect=RuntimeError("incr fail"))
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=redis)):
        result = await check_rate_limit_with_headers("fb:hdr", limit=3, window_seconds=60)
        assert isinstance(result, RateLimitResult)
        assert result.allowed is True


@pytest.mark.asyncio
async def test_get_rate_limit_remaining_no_redis() -> None:
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=None)):
        assert await get_rate_limit_remaining("id", limit=10) == 10


@pytest.mark.asyncio
async def test_get_rate_limit_remaining_error() -> None:
    redis = AsyncMock()
    redis.get = AsyncMock(side_effect=RuntimeError("fail"))
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=redis)):
        assert await get_rate_limit_remaining("id", limit=10) == 10














@pytest.mark.asyncio
async def test_get_login_attempts() -> None:
    email = f"user-{uuid.uuid4().hex[:8]}@example.com"
    try:
        with patch("utils.database.get_session", _null_get_session):
            for _ in range(3):
                await record_failed_login(email)
            assert await get_login_attempts(email) == 3
    finally:
        with patch("utils.database.get_session", _null_get_session):
            await clear_login_attempts(email)


@pytest.mark.asyncio
async def test_get_login_attempts_db_down() -> None:
    with patch(
        "utils.database.get_session", MagicMock(side_effect=RuntimeError("db down"))
    ):
        assert await get_login_attempts("user@example.com") == 0


@pytest.mark.asyncio
async def test_get_cache_stats_connected(mock_redis) -> None:
    mock_redis.info = AsyncMock(
        side_effect=[
            {"used_memory_human": "1M", "used_memory_peak_human": "2M"},
            {"keyspace_hits": 10, "keyspace_misses": 5, "evicted_keys": 0},
        ]
    )

    async def _scan(*args, **kwargs):
        if False:
            yield None

    mock_redis.scan_iter = _scan
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=mock_redis)):
        stats = await get_cache_stats()
        assert stats["status"] == "connected"
        assert "key_counts" in stats


@pytest.mark.asyncio
async def test_get_cache_stats_error() -> None:
    redis = AsyncMock()
    redis.info = AsyncMock(side_effect=RuntimeError("stats fail"))
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=redis)):
        stats = await get_cache_stats()
        assert stats["status"] == "error"


@pytest.mark.asyncio
async def test_get_cached_tool_result_non_dict_evicted(mock_redis) -> None:
    from utils.cache import get_cached_tool_result

    mock_redis.get = AsyncMock(return_value=json.dumps(["not", "a", "dict"]))
    mock_redis.delete = AsyncMock(return_value=1)
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=mock_redis)):
        assert await get_cached_tool_result("thank_you", {"x": 1}) is None
        mock_redis.delete.assert_awaited()


@pytest.mark.asyncio
async def test_set_interview_prep_generating_lock_not_acquired(mock_redis) -> None:
    from utils.cache import set_interview_prep_generating

    mock_redis.set = AsyncMock(return_value=None)
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=mock_redis)):
        assert await set_interview_prep_generating("s-lock") is False
