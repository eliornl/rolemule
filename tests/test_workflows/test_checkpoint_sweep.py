"""
Tests for sweep_stale_paused_checkpoints (paused checkpoint-thread TTL).

Integration: seeds workflow_sessions rows via the NullPool test session
(tests/test_api/conftest.py pattern) and creates real checkpoint threads
in a temporary checkpoints.db (AsyncSqliteSaver), then runs the sweep and
asserts thread deletion via aget_tuple. The DB rows must be untouched —
resume re-seeds a swept thread from the row (legacy-seeding path, covered
by tests/test_workflows/test_job_application_workflow.py).
"""

import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from sqlalchemy import delete, select

from models.database import User, WorkflowSession
from tests.test_api.conftest import _NullSessionLocal
from workflows.job_application_workflow import (
    delete_session_checkpoints,
    get_session_checkpoint,
    sweep_stale_paused_checkpoints,
)


def _checkpoint_config(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}


async def _create_thread(checkpoint_file, thread_id: str) -> None:
    checkpoint = empty_checkpoint()
    checkpoint["channel_values"] = {"session_id": thread_id}
    metadata = {"source": "loop", "step": 0, "writes": None, "parents": {}}
    async with AsyncSqliteSaver.from_conn_string(str(checkpoint_file)) as saver:
        await saver.setup()
        await saver.aput(_checkpoint_config(thread_id), checkpoint, metadata, {})


async def _thread_exists(checkpoint_file, thread_id: str) -> bool:
    async with AsyncSqliteSaver.from_conn_string(str(checkpoint_file)) as saver:
        tup = await saver.aget_tuple({"configurable": {"thread_id": thread_id}})
        return tup is not None


async def _seed_rows(user_id, rows) -> None:
    """rows: iterable of (session_id, workflow_status, updated_at)."""
    async with _NullSessionLocal() as db:
        db.add(
            User(
                id=user_id,
                email=f"sweep-{user_id.hex[:8]}@example.com",
                password_hash="$2b$12$placeholder",
                auth_method="local",
                full_name="Sweep Test",
                profile_completed=True,
            )
        )
        await db.flush()
        for session_id, status, updated_at in rows:
            db.add(
                WorkflowSession(
                    session_id=session_id,
                    user_id=user_id,
                    workflow_status=status,
                    created_at=updated_at,
                    updated_at=updated_at,
                )
            )
        await db.commit()


async def _cleanup_rows(user_id, session_ids) -> None:
    async with _NullSessionLocal() as db:
        await db.execute(
            delete(WorkflowSession).where(WorkflowSession.session_id.in_(list(session_ids)))
        )
        await db.execute(delete(User).where(User.id == user_id))
        await db.commit()


@asynccontextmanager
async def _real_session():
    async with _NullSessionLocal() as session:
        yield session


@pytest.mark.asyncio
async def test_sweep_deletes_only_stale_paused_threads(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("ROLEMULE_DATA_DIR", str(data_dir))
    checkpoint_file = data_dir / "checkpoints.db"

    now = datetime.now(timezone.utc)
    user_id = uuid.uuid4()
    old_gate = str(uuid.uuid4())  # awaiting_confirmation, 100d old -> swept
    old_docs = str(uuid.uuid4())  # analysis_complete, 100d old -> swept
    young_paused = str(uuid.uuid4())  # awaiting_confirmation, 1d old -> kept
    old_terminal = str(uuid.uuid4())  # completed, 100d old -> not this sweep

    rows = [
        (old_gate, "awaiting_confirmation", now - timedelta(days=100)),
        (old_docs, "analysis_complete", now - timedelta(days=100)),
        (young_paused, "awaiting_confirmation", now - timedelta(days=1)),
        (old_terminal, "completed", now - timedelta(days=100)),
    ]
    for session_id, _, _ in rows:
        await _create_thread(checkpoint_file, session_id)

    await _seed_rows(user_id, rows)
    try:
        with patch("utils.database.get_session", _real_session):
            deleted = await sweep_stale_paused_checkpoints()

        assert deleted == 2
        assert not await _thread_exists(checkpoint_file, old_gate)
        assert not await _thread_exists(checkpoint_file, old_docs)
        assert await _thread_exists(checkpoint_file, young_paused)
        assert await _thread_exists(checkpoint_file, old_terminal)

        # DB rows untouched: resume re-seeds a swept thread from the row.
        async with _NullSessionLocal() as db:
            result = await db.execute(
                select(WorkflowSession).where(
                    WorkflowSession.session_id.in_(
                        [old_gate, old_docs, young_paused, old_terminal]
                    )
                )
            )
            remaining = {
                row.session_id: row.workflow_status for row in result.scalars().all()
            }
        assert remaining == {
            old_gate: "awaiting_confirmation",
            old_docs: "analysis_complete",
            young_paused: "awaiting_confirmation",
            old_terminal: "completed",
        }
    finally:
        await _cleanup_rows(user_id, [r[0] for r in rows])


@pytest.mark.asyncio
async def test_sweep_respects_limit_and_max_age(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("ROLEMULE_DATA_DIR", str(data_dir))
    checkpoint_file = data_dir / "checkpoints.db"

    now = datetime.now(timezone.utc)
    user_id = uuid.uuid4()
    older = str(uuid.uuid4())  # 40d old
    newer_old = str(uuid.uuid4())  # 35d old
    rows = [
        (older, "awaiting_confirmation", now - timedelta(days=40)),
        (newer_old, "analysis_complete", now - timedelta(days=35)),
    ]
    for session_id, _, _ in rows:
        await _create_thread(checkpoint_file, session_id)

    await _seed_rows(user_id, rows)
    try:
        with patch("utils.database.get_session", _real_session):
            # 30-day TTL makes both stale; limit=1 sweeps only the oldest.
            deleted = await sweep_stale_paused_checkpoints(max_age_days=30, limit=1)

        assert deleted == 1
        assert not await _thread_exists(checkpoint_file, older)
        assert await _thread_exists(checkpoint_file, newer_old)
    finally:
        await _cleanup_rows(user_id, [r[0] for r in rows])


@pytest.mark.asyncio
async def test_sweep_skips_already_swept_rows_past_limit(tmp_path, monkeypatch):
    """Starvation regression: DB rows are untouched by a sweep, so the
    oldest stale rows are re-selected every cycle. With limit=1 and the
    oldest row's thread already gone, the sweep must move past it and
    delete the next stale thread instead of no-op'ing forever."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("ROLEMULE_DATA_DIR", str(data_dir))
    checkpoint_file = data_dir / "checkpoints.db"

    now = datetime.now(timezone.utc)
    user_id = uuid.uuid4()
    already_swept = str(uuid.uuid4())  # oldest, thread already deleted
    still_live = str(uuid.uuid4())  # newer, thread exists
    rows = [
        (already_swept, "awaiting_confirmation", now - timedelta(days=100)),
        (still_live, "awaiting_confirmation", now - timedelta(days=95)),
    ]
    await _create_thread(checkpoint_file, still_live)

    await _seed_rows(user_id, rows)
    try:
        with patch("utils.database.get_session", _real_session):
            deleted = await sweep_stale_paused_checkpoints(limit=1)

        assert deleted == 1
        assert not await _thread_exists(checkpoint_file, still_live)
    finally:
        await _cleanup_rows(user_id, [r[0] for r in rows])


@pytest.mark.asyncio
async def test_sweep_never_raises_on_db_error():
    def _boom():
        raise RuntimeError("db down")

    with patch("utils.database.get_session", _boom):
        assert await sweep_stale_paused_checkpoints() == 0


@pytest.mark.asyncio
async def test_cleanup_orphaned_sessions_calls_paused_sweep():
    """main._cleanup_orphaned_sessions wires in the paused-thread TTL."""
    import main as main_mod

    mock_result = MagicMock()
    mock_result.all.return_value = []
    mock_db = AsyncMock()
    mock_db.execute = AsyncMock(return_value=mock_result)

    @asynccontextmanager
    async def _fake_session():
        yield mock_db

    with (
        patch("utils.database.get_session", _fake_session),
        patch(
            "workflows.job_application_workflow.sweep_stale_paused_checkpoints",
            AsyncMock(return_value=0),
        ) as mock_sweep,
    ):
        await main_mod._cleanup_orphaned_sessions()

    mock_sweep.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_delete_session_checkpoints_empty_and_missing_file(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("ROLEMULE_DATA_DIR", str(data_dir))
    assert await delete_session_checkpoints([]) == 0
    assert await delete_session_checkpoints([None, ""]) == 0
    # No checkpoints.db exists yet -> nothing to delete.
    assert await delete_session_checkpoints(["some-session"]) == 0


@pytest.mark.asyncio
async def test_delete_session_checkpoints_saver_failure_swallowed(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("ROLEMULE_DATA_DIR", str(data_dir))
    (data_dir / "checkpoints.db").write_bytes(b"not-a-db")
    with patch(
        "workflows.job_application_workflow._open_checkpoint_saver",
        MagicMock(side_effect=RuntimeError("saver boom")),
    ):
        assert await delete_session_checkpoints(["some-session"]) == 0


@pytest.mark.asyncio
async def test_get_session_checkpoint_paths(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("ROLEMULE_DATA_DIR", str(data_dir))
    checkpoint_file = data_dir / "checkpoints.db"

    # No checkpoint file at all.
    assert await get_session_checkpoint("missing") is None

    sid = str(uuid.uuid4())
    await _create_thread(checkpoint_file, sid)
    # Unknown thread in an existing saver DB.
    assert await get_session_checkpoint(str(uuid.uuid4())) is None
    # Existing thread -> plain fields.
    got = await get_session_checkpoint(sid)
    assert got is not None
    assert got["channel_values"] == {"session_id": sid}
    assert got["checkpoint_id"]

    # Saver failure -> None (best-effort read).
    with patch(
        "workflows.job_application_workflow._open_checkpoint_saver",
        MagicMock(side_effect=RuntimeError("saver boom")),
    ):
        assert await get_session_checkpoint(sid) is None
