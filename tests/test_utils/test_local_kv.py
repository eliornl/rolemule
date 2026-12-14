"""Tests for the in-process Redis stand-in."""

import pytest

from utils.local_kv import LocalKV, get_local_kv, reset_local_kv


@pytest.fixture
def kv() -> LocalKV:
    return LocalKV()


@pytest.mark.asyncio
async def test_set_get_delete(kv: LocalKV) -> None:
    assert await kv.get("missing") is None
    await kv.set("a", "1")
    assert await kv.get("a") == "1"
    deleted = await kv.delete("a")
    assert deleted == 1
    assert await kv.get("a") is None


@pytest.mark.asyncio
async def test_set_nx_and_getdel(kv: LocalKV) -> None:
    assert await kv.set("lock", "1", nx=True, ex=30) is True
    assert await kv.set("lock", "2", nx=True) is None
    assert await kv.getdel("lock") == "1"
    assert await kv.get("lock") is None


@pytest.mark.asyncio
async def test_pipeline_ttl_and_set_nx(kv: LocalKV) -> None:
    await kv.setex("sess", 60, "token")
    pipe = kv.pipeline()
    pipe.ttl("sess")
    pipe.ttl("missing")
    pipe.set("sess", "other", nx=True)
    pipe.set("fresh", "v", nx=True)
    results = await pipe.execute()
    assert results[0] > 0
    assert results[1] == -2
    assert results[2] is None  # nx on existing key
    assert results[3] is True
    assert await kv.get("fresh") == "v"


@pytest.mark.asyncio
async def test_pipeline_execute_is_atomic(kv: LocalKV) -> None:
    """Queued ops observe each other's effects (single lock acquisition)."""
    pipe = kv.pipeline()
    pipe.set("k", "1")
    pipe.incr("k")
    pipe.get("k")
    results = await pipe.execute()
    assert results == [True, 2, "2"]


@pytest.mark.asyncio
async def test_incr_expire_ttl_pipeline(kv: LocalKV) -> None:
    pipe = kv.pipeline()
    pipe.incr("n")
    pipe.expire("n", 60)
    results = await pipe.execute()
    assert results[0] == 1
    assert results[1] is True
    ttl = await kv.ttl("n")
    assert ttl > 0
    assert await kv.incr("n") == 2


@pytest.mark.asyncio
async def test_scan_and_info(kv: LocalKV) -> None:
    await kv.set("v1:job:a", "x")
    await kv.set("other", "y")
    cursor, keys = await kv.scan(0, match="v1:job:*", count=10)
    assert cursor == 0
    assert keys == ["v1:job:a"]
    found = [k async for k in kv.scan_iter(match="v1:*")]
    assert found == ["v1:job:a"]
    mem = await kv.info("memory")
    assert "used_memory_human" in mem
    await kv.ping()
    await kv.close()


def test_get_local_kv_singleton() -> None:
    reset_local_kv()
    a = get_local_kv()
    b = get_local_kv()
    assert a is b
    reset_local_kv()


@pytest.mark.asyncio
async def test_purge_expired_removes_stale_entries(kv: LocalKV) -> None:
    kv._data["stale"] = ("x", 0.0)
    kv._data["live"] = ("y", None)
    assert await kv.purge_expired() == 1
    assert await kv.get("stale") is None
    assert await kv.get("live") == "y"


@pytest.mark.asyncio
async def test_overflow_eviction_keeps_store_bounded(monkeypatch) -> None:
    kv = LocalKV()
    monkeypatch.setattr(kv, "MAX_ENTRIES", 2)
    monkeypatch.setattr(kv, "SWEEP_EVERY", 1)
    for i in range(3):
        await kv.set(f"k{i}", "v")
    assert len(kv._data) == 2
    stats = await kv.info("stats")
    assert stats["evicted_keys"] >= 1


@pytest.mark.asyncio
async def test_pipeline_set_with_nx(kv: LocalKV) -> None:
    pipe = kv.pipeline()
    pipe.set("lock", "1", ex=30, nx=True)
    pipe.set("lock", "2", nx=True)
    pipe.get("lock")
    results = await pipe.execute()
    assert results == [True, None, "1"]
    assert await kv.get("lock") == "1"


@pytest.mark.asyncio
async def test_setex_sets_expiry(kv: LocalKV) -> None:
    assert await kv.setex("sess", 60, "token") is True
    assert await kv.get("sess") == "token"
    assert await kv.ttl("sess") > 0


@pytest.mark.asyncio
async def test_pipeline_setex(kv: LocalKV) -> None:
    # Regression: api/auth.py stores email verification codes via
    # pipeline().setex(...) — the pipeline must support it.
    pipe = kv.pipeline()
    pipe.setex("email_verification:tok", 900, "user@example.com")
    pipe.setex("email_verification_user:user@example.com", 900, "tok")
    results = await pipe.execute()
    assert results == [True, True]
    assert await kv.get("email_verification:tok") == "user@example.com"
    assert await kv.ttl("email_verification:tok") > 0


@pytest.mark.asyncio
async def test_scan_iter_snapshot_survives_deletion_during_iteration(kv: LocalKV) -> None:
    for i in range(250):
        await kv.set(f"a:{i}", "v")
    seen = 0
    async for key in kv.scan_iter(match="a:*", count=100):
        await kv.delete(key)
        seen += 1
    assert seen == 250
    assert await kv.scan(0, match="a:*") == (0, [])


@pytest.mark.asyncio
async def test_expire_missing_key_and_ttl_without_expiry(kv: LocalKV) -> None:
    assert await kv.expire("missing", 10) is False
    await kv.set("forever", "v")
    assert await kv.ttl("forever") == -1
    assert await kv.ttl("missing") == -2


@pytest.mark.asyncio
async def test_expired_entry_purged_on_access(kv: LocalKV) -> None:
    kv._data["stale"] = ("v", 0.0)
    assert await kv.get("stale") is None
    assert "stale" not in kv._data


@pytest.mark.asyncio
async def test_scan_purges_expired_and_pages(kv: LocalKV) -> None:
    kv._data["stale"] = ("v", 0.0)
    for name in ("a:1", "a:2", "a:3"):
        await kv.set(name, "v")
    cursor, keys = await kv.scan(0, match="a:*", count=2)
    assert cursor == 2
    assert keys == ["a:1", "a:2"]
    assert "stale" not in kv._data
    cursor, keys = await kv.scan(cursor, match="a:*", count=2)
    assert cursor == 0
    assert keys == ["a:3"]


@pytest.mark.asyncio
async def test_info_stats_and_default(kv: LocalKV) -> None:
    await kv.get("missing")
    await kv.set("a", "1")
    await kv.get("a")
    stats = await kv.info("stats")
    assert stats["keyspace_hits"] == 1
    assert stats["keyspace_misses"] == 1
    assert await kv.info("default") == {}
    assert await kv.info() == {}
