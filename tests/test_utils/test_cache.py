"""Tests for utils/cache.py."""

import json
import uuid
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

import pytest

import utils.cache as cache_mod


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




def test_generate_hash() -> None:
    assert len(cache_mod.generate_hash("hello")) == 64


def test_get_job_cache_key_includes_version() -> None:
    key = cache_mod._get_job_cache_key("https://jobs.example.com/123", "job body text")
    assert cache_mod.CACHE_VERSION in key
    assert "job_analysis" in key


def test_validate_cache_data() -> None:
    assert cache_mod._validate_cache_data("job_analysis", {"company_name": "A", "job_title": "B"})
    assert not cache_mod._validate_cache_data("job_analysis", {"company_name": "A"})


@pytest.mark.asyncio
async def test_cache_get_miss(mock_redis) -> None:
    mock_redis.get = AsyncMock(return_value=None)
    with patch.object(cache_mod, "get_redis_or_none", AsyncMock(return_value=mock_redis)):
        assert await cache_mod.cache_get("k") is None


@pytest.mark.asyncio
async def test_cache_get_hit(mock_redis) -> None:
    payload = {"cached_at": "now", "data": {"x": 1}}
    mock_redis.get = AsyncMock(return_value=json.dumps(payload))
    with patch.object(cache_mod, "get_redis_or_none", AsyncMock(return_value=mock_redis)):
        assert await cache_mod.cache_get("k") == payload


@pytest.mark.asyncio
async def test_cache_get_no_redis() -> None:
    with patch.object(cache_mod, "get_redis_or_none", AsyncMock(return_value=None)):
        assert await cache_mod.cache_get("k") is None


@pytest.mark.asyncio
async def test_cache_get_error() -> None:
    redis = AsyncMock()
    redis.get = AsyncMock(side_effect=RuntimeError("fail"))
    with patch.object(cache_mod, "get_redis_or_none", AsyncMock(return_value=redis)):
        assert await cache_mod.cache_get("k") is None


@pytest.mark.asyncio
async def test_cache_set_success(mock_redis) -> None:
    with patch.object(cache_mod, "get_redis_or_none", AsyncMock(return_value=mock_redis)):
        assert await cache_mod.cache_set("k", {"a": 1}, ttl=60) is True
        mock_redis.set.assert_awaited()


@pytest.mark.asyncio
async def test_cache_set_no_redis() -> None:
    with patch.object(cache_mod, "get_redis_or_none", AsyncMock(return_value=None)):
        assert await cache_mod.cache_set("k", {"a": 1}, ttl=60) is False


@pytest.mark.asyncio
async def test_cache_delete(mock_redis) -> None:
    with patch.object(cache_mod, "get_redis_or_none", AsyncMock(return_value=mock_redis)):
        assert await cache_mod.cache_delete("k") is True


@pytest.mark.asyncio
async def test_cache_delete_pattern(mock_redis) -> None:
    async def _scan(*args, **kwargs):
        for k in ["a:1", "a:2"]:
            yield k

    mock_redis.scan_iter = _scan
    with patch.object(cache_mod, "get_redis_or_none", AsyncMock(return_value=mock_redis)):
        count = await cache_mod.cache_delete_pattern("a:*")
        assert count == 2


@pytest.mark.asyncio
async def test_get_cached_job_analysis_hit(mock_redis) -> None:
    data = {"company_name": "Acme", "job_title": "Eng", "extra": "x"}
    wrapped = {"cached_at": "t", "data": data}
    mock_redis.get = AsyncMock(return_value=json.dumps(wrapped))
    with patch.object(cache_mod, "get_redis_or_none", AsyncMock(return_value=mock_redis)):
        result = await cache_mod.get_cached_job_analysis(job_url="https://x.com", job_content="body")
        assert result is not None
        assert result["company_name"] == "Acme"


@pytest.mark.asyncio
async def test_get_cached_job_analysis_invalid_schema_evicted(mock_redis) -> None:
    wrapped = {"cached_at": "t", "data": {"company_name": "only"}}
    mock_redis.get = AsyncMock(return_value=json.dumps(wrapped))
    mock_redis.delete = AsyncMock()
    with patch.object(cache_mod, "get_redis_or_none", AsyncMock(return_value=mock_redis)):
        assert await cache_mod.get_cached_job_analysis(job_content="x") is None
        mock_redis.delete.assert_awaited()


@pytest.mark.asyncio
async def test_acquire_and_release_compute_lock(mock_redis) -> None:
    mock_redis.set = AsyncMock(return_value=True)
    mock_redis.delete = AsyncMock(return_value=1)
    with patch.object(cache_mod, "get_redis_or_none", AsyncMock(return_value=mock_redis)):
        assert await cache_mod.acquire_compute_lock("hash123") is True
        assert await cache_mod.release_compute_lock("hash123") is True


@pytest.mark.asyncio
async def test_check_rate_limit_redis_allowed(mock_redis) -> None:
    mock_redis.incr = AsyncMock(return_value=1)
    mock_redis.expire = AsyncMock(return_value=True)
    with patch.object(cache_mod, "get_redis_or_none", AsyncMock(return_value=mock_redis)):
        allowed, remaining = await cache_mod.check_rate_limit("user:1", limit=5, window_seconds=60)
        assert allowed is True
        assert remaining == 4


@pytest.mark.asyncio
async def test_check_rate_limit_redis_exceeded(mock_redis) -> None:
    mock_redis.incr = AsyncMock(return_value=6)
    mock_redis.expire = AsyncMock(return_value=True)
    with patch.object(cache_mod, "get_redis_or_none", AsyncMock(return_value=mock_redis)):
        allowed, remaining = await cache_mod.check_rate_limit("user:1", limit=5, window_seconds=60)
        assert allowed is False
        assert remaining == 0




@pytest.mark.asyncio
async def test_check_rate_limit_fails_open_when_redis_down() -> None:
    """No cache -> not enforced (fail open); LocalKV cannot be down in prod."""
    with patch.object(cache_mod, "get_redis_or_none", AsyncMock(return_value=None)):
        for _ in range(3):
            allowed, remaining = await cache_mod.check_rate_limit("fb:1", limit=2, window_seconds=60)
            assert allowed is True
            assert remaining == 2


@pytest.mark.asyncio
async def test_check_rate_limit_with_headers(mock_redis) -> None:
    mock_redis.incr = AsyncMock(return_value=1)
    mock_redis.expire = AsyncMock(return_value=True)
    mock_redis.ttl = AsyncMock(return_value=30)
    with patch.object(cache_mod, "get_redis_or_none", AsyncMock(return_value=mock_redis)):
        result = await cache_mod.check_rate_limit_with_headers("u:ep", limit=10, window_seconds=60)
        assert isinstance(result, cache_mod.RateLimitResult)
        assert result.allowed is True
        assert result.get_headers()["X-RateLimit-Limit"] == "10"






@pytest.mark.asyncio
async def test_record_failed_login_and_lockout() -> None:
    email = f"lockout-{uuid.uuid4().hex[:8]}@example.com"
    try:
        with patch("utils.database.get_session", _null_get_session):
            for expected in (1, 2, 3, 4):
                attempts, locked = await cache_mod.record_failed_login(email)
                assert (attempts, locked) == (expected, False)
            # Case-insensitive: uppercased variant hits the same row.
            attempts, locked = await cache_mod.record_failed_login(email.upper())
            assert (attempts, locked) == (5, True)
            is_locked, remaining = await cache_mod.check_account_lockout(email)
            assert is_locked is True
            assert 0 < remaining <= cache_mod.LOCKOUT_DURATION
            assert await cache_mod.get_login_attempts(email) == 5
    finally:
        with patch("utils.database.get_session", _null_get_session):
            await cache_mod.clear_login_attempts(email)


@pytest.mark.asyncio
async def test_clear_login_attempts() -> None:
    email = f"clear-{uuid.uuid4().hex[:8]}@example.com"
    with patch("utils.database.get_session", _null_get_session):
        await cache_mod.record_failed_login(email)
        assert await cache_mod.get_login_attempts(email) == 1
        assert await cache_mod.clear_login_attempts(email) is True
        assert await cache_mod.get_login_attempts(email) == 0
        locked, _remaining = await cache_mod.check_account_lockout(email)
        assert locked is False


@pytest.mark.asyncio
async def test_lockout_window_expiry_resets_count() -> None:
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import update as sa_update

    from models.database import LoginLockout
    from tests.test_api.conftest import _NullSessionLocal

    email = f"expiry-{uuid.uuid4().hex[:8]}@example.com"
    try:
        with patch("utils.database.get_session", _null_get_session):
            for _ in range(5):
                await cache_mod.record_failed_login(email)
            locked, _remaining = await cache_mod.check_account_lockout(email)
            assert locked is True
        async with _NullSessionLocal() as db:
            await db.execute(
                sa_update(LoginLockout)
                .where(LoginLockout.email == email)
                .values(
                    window_expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)
                )
            )
            await db.commit()
        with patch("utils.database.get_session", _null_get_session):
            locked, remaining = await cache_mod.check_account_lockout(email)
            assert (locked, remaining) == (False, 0)
            assert await cache_mod.get_login_attempts(email) == 0
            attempts, locked2 = await cache_mod.record_failed_login(email)
            assert (attempts, locked2) == (1, False)
    finally:
        with patch("utils.database.get_session", _null_get_session):
            await cache_mod.clear_login_attempts(email)


@pytest.mark.asyncio
async def test_get_rate_limit_remaining(mock_redis) -> None:
    mock_redis.get = AsyncMock(return_value="3")
    with patch.object(cache_mod, "get_redis_or_none", AsyncMock(return_value=mock_redis)):
        assert await cache_mod.get_rate_limit_remaining("id", limit=10) == 7


@pytest.mark.asyncio
async def test_get_cache_stats_unavailable() -> None:
    with patch.object(cache_mod, "get_redis_or_none", AsyncMock(return_value=None)):
        stats = await cache_mod.get_cache_stats()
        assert stats["status"] == "unavailable"


@pytest.mark.asyncio
async def test_company_research_cache_roundtrip(mock_redis) -> None:
    data = {"company_overview": "A great company"}
    wrapped = {"cached_at": "t", "data": data}

    async def _get_side_effect(key):
        return json.dumps(wrapped)

    mock_redis.get = AsyncMock(side_effect=_get_side_effect)
    mock_redis.set = AsyncMock(return_value=True)
    mock_redis.delete = AsyncMock(return_value=1)

    with patch.object(cache_mod, "get_redis_or_none", AsyncMock(return_value=mock_redis)):
        hit = await cache_mod.get_cached_company_research("Acme Inc")
        assert hit["company_overview"] == "A great company"
        assert await cache_mod.cache_company_research("Acme Inc", data) is True
        assert await cache_mod.invalidate_company_research("Acme Inc") is True


@pytest.mark.asyncio
async def test_workflow_and_profile_cache(mock_redis) -> None:
    mock_redis.get = AsyncMock(return_value=json.dumps({"cached_at": "t", "data": {"x": 1}}))
    with patch.object(cache_mod, "get_redis_or_none", AsyncMock(return_value=mock_redis)):
        assert await cache_mod.get_cached_user_profile("uid") == {"x": 1}
        assert await cache_mod.get_cached_workflow_state("sid") == {"x": 1}
        assert await cache_mod.cache_user_profile("uid", {"name": "A"}) is True
        assert await cache_mod.cache_workflow_state("sid", {"step": 1}) is True
        assert await cache_mod.invalidate_user_profile("uid") is True
        assert await cache_mod.invalidate_workflow_state("sid") is True


@pytest.mark.asyncio
async def test_llm_and_tool_result_cache(mock_redis) -> None:
    llm_wrapped = {"cached_at": "t", "data": {"response": "hello", "model": "m"}}
    tool_data = {"result": "ok"}

    async def _get(key):
        if "llm_response" in key:
            return json.dumps(llm_wrapped)
        if "tool_result" in key:
            return json.dumps(tool_data)
        return None

    mock_redis.get = AsyncMock(side_effect=_get)
    with patch.object(cache_mod, "get_redis_or_none", AsyncMock(return_value=mock_redis)):
        llm = await cache_mod.get_cached_llm_response("prompt", user_id="u1")
        assert llm["response"] == "hello"
        tool = await cache_mod.get_cached_tool_result("thank_you", {"a": 1})
        assert tool["result"] == "ok"
        assert await cache_mod.cache_llm_response("prompt", {"response": "x", "model": "m"}) is True
        assert await cache_mod.cache_tool_result("thank_you", {"a": 1}, {"result": "x"}) is True


@pytest.mark.asyncio
async def test_interview_prep_and_cv_optimizer_locks(mock_redis) -> None:
    mock_redis.set = AsyncMock(return_value=True)
    mock_redis.get = AsyncMock(return_value="1")
    mock_redis.delete = AsyncMock(return_value=1)
    with patch.object(cache_mod, "get_redis_or_none", AsyncMock(return_value=mock_redis)):
        assert await cache_mod.set_interview_prep_generating("s1") is True
        assert await cache_mod.is_interview_prep_generating("s1") is True
        assert await cache_mod.clear_interview_prep_generating("s1") is True
        assert await cache_mod.set_cv_optimization_running("s2") is True
        assert await cache_mod.is_cv_optimization_running("s2") is True
        assert await cache_mod.clear_cv_optimization_running("s2") is True


@pytest.mark.asyncio
async def test_cache_job_analysis_no_key() -> None:
    assert await cache_mod.cache_job_analysis({"company_name": "A", "job_title": "B"}) is False


def test_tool_result_cache_key_scoped_by_user() -> None:
    k1 = cache_mod._get_tool_result_cache_key("thank_you", "abc123", "user-1")
    k2 = cache_mod._get_tool_result_cache_key("thank_you", "abc123", "user-2")
    assert k1 != k2
    assert "user-1" in k1 and "user-2" in k2
    # Back-compat: no user_id still produces a stable key.
    assert cache_mod._get_tool_result_cache_key("thank_you", "abc123") != k1


@pytest.mark.asyncio
async def test_check_account_lockout_fails_closed_on_error() -> None:
    async def _broken_get_session():
        raise RuntimeError("db down")

    with patch("utils.database.get_session", _broken_get_session):
        locked, remaining = await cache_mod.check_account_lockout("x@example.com")
    assert locked is True
    assert remaining == cache_mod.LOCKOUT_DURATION
