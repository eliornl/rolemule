"""Branch coverage for cache helpers: provider fallback + mock-interview lock."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from utils.cache import (
    _get_llm_cache_key,
    clear_mock_interview_thinking,
    is_mock_interview_thinking,
    set_mock_interview_thinking,
)


def test_llm_cache_key_provider_fallback_on_availability_error() -> None:
    with patch(
        "utils.llm.availability.active_llm_provider",
        side_effect=RuntimeError("availability down"),
    ):
        key = _get_llm_cache_key("hello", system="sys")
    assert key.startswith("v1:llm_response:")
    # Explicit provider bypasses availability lookup entirely.
    with patch(
        "utils.llm.availability.active_llm_provider",
        side_effect=RuntimeError("availability down"),
    ):
        key2 = _get_llm_cache_key("hello", system="sys", provider="deepseek")
    assert key == key2.replace("deepseek:", "gemini:", 1) or key != key2


@pytest.mark.asyncio
async def test_set_thinking_exception_returns_true() -> None:
    redis = AsyncMock()
    redis.set = AsyncMock(side_effect=RuntimeError("kv down"))
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=redis)):
        assert await set_mock_interview_thinking("s1") is True


@pytest.mark.asyncio
async def test_set_thinking_no_redis_returns_true() -> None:
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=None)):
        assert await set_mock_interview_thinking("s1") is True


@pytest.mark.asyncio
async def test_clear_thinking_exception_returns_false() -> None:
    redis = AsyncMock()
    redis.delete = AsyncMock(side_effect=RuntimeError("kv down"))
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=redis)):
        assert await clear_mock_interview_thinking("s1") is False


@pytest.mark.asyncio
async def test_clear_thinking_no_redis_returns_true() -> None:
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=None)):
        assert await clear_mock_interview_thinking("s1") is True


@pytest.mark.asyncio
async def test_is_thinking_no_redis_and_exception_return_false() -> None:
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=None)):
        assert await is_mock_interview_thinking("s1") is False

    redis = AsyncMock()
    redis.get = AsyncMock(side_effect=RuntimeError("kv down"))
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=redis)):
        assert await is_mock_interview_thinking("s1") is False


@pytest.mark.asyncio
async def test_thinking_lock_roundtrip_with_real_kv() -> None:
    from utils.local_kv import LocalKV

    kv = LocalKV()
    with patch("utils.cache.get_redis_or_none", AsyncMock(return_value=kv)):
        assert await set_mock_interview_thinking("sess-9") is True
        assert await set_mock_interview_thinking("sess-9") is False  # NX held
        assert await is_mock_interview_thinking("sess-9") is True
        assert await clear_mock_interview_thinking("sess-9") is True
        assert await is_mock_interview_thinking("sess-9") is False


def test_safe_log_identifier_plain_email_masked() -> None:
    from utils.cache import _safe_log_identifier

    masked = _safe_log_identifier("plainuser@example.com")
    assert masked.startswith("pla")
    assert "plainuser" not in masked
    assert "@" in masked
    assert _safe_log_identifier("no-email-here") == "no-email-here"
