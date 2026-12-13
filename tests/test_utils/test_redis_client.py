"""Tests for the in-process cache shim (utils/redis_client.py)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import utils.redis_client as cache_mod
from utils.local_kv import LocalKV, reset_local_kv


@pytest.fixture(autouse=True)
def _reset_store():
    reset_local_kv()
    yield
    reset_local_kv()


@pytest.mark.asyncio
async def test_get_and_connect_return_local_kv() -> None:
    client = await cache_mod.get_redis_client()
    assert isinstance(client, LocalKV)
    assert await cache_mod.connect_to_redis() is client


@pytest.mark.asyncio
async def test_health_check_true_for_local_store() -> None:
    assert await cache_mod.check_redis_health() is True


@pytest.mark.asyncio
async def test_health_check_false_when_ping_fails() -> None:
    store = MagicMock()
    store.ping = AsyncMock(side_effect=RuntimeError("broken"))
    with patch.object(cache_mod, "get_local_kv", return_value=store):
        assert await cache_mod.check_redis_health() is False


@pytest.mark.asyncio
async def test_close_is_noop_and_keeps_data() -> None:
    client = await cache_mod.get_redis_client()
    await client.set("k", "v")
    await cache_mod.close_redis_connection()
    assert await cache_mod.get_redis_client() is client
    assert await client.get("k") == "v"
