"""Tests for scripts/reset_password.py (local password recovery without SMTP)."""

from __future__ import annotations

import importlib.util
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import bcrypt
import pytest
from sqlalchemy import delete, select

from models.database import User
from tests.test_api.conftest import _NullSessionLocal


def _load_reset_password():
    path = Path(__file__).resolve().parent.parent.parent / "scripts" / "reset_password.py"
    spec = importlib.util.spec_from_file_location("reset_password_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


reset_password = _load_reset_password()


@pytest.fixture
def _patched_session(monkeypatch):
    @asynccontextmanager
    async def _get_session():
        async with _NullSessionLocal() as session:
            yield session

    monkeypatch.setattr(reset_password, "get_session", _get_session)


@pytest.mark.asyncio
async def test_reset_local_user_password(_patched_session) -> None:
    uid = uuid.uuid4()
    email = f"reset-{uid.hex[:8]}@example.com"
    async with _NullSessionLocal() as db:
        db.add(
            User(
                id=uid,
                email=email,
                password_hash=bcrypt.hashpw(b"old-password", bcrypt.gensalt()).decode(),
                auth_method="local",
                full_name="Reset User",
            )
        )
        await db.commit()

    try:
        # A live PAT must be revoked by the reset.
        async with _NullSessionLocal() as db:
            from utils.personal_access_tokens import create_personal_access_token

            await create_personal_access_token(db, user_id=uid, name="cli")

        assert await reset_password._reset(email.upper(), "new-password-123") is True
        async with _NullSessionLocal() as db:
            user = (
                await db.execute(select(User).where(User.id == uid))
            ).scalar_one()
            assert user.auth_method == "local"
            assert bcrypt.checkpw(b"new-password-123", user.password_hash.encode())
            from models.database import PersonalAccessToken

            pat = (
                await db.execute(
                    select(PersonalAccessToken).where(
                        PersonalAccessToken.user_id == uid
                    )
                )
            ).scalar_one()
            assert pat.revoked_at is not None
    finally:
        async with _NullSessionLocal() as db:
            from models.database import PersonalAccessToken

            await db.execute(
                delete(PersonalAccessToken).where(PersonalAccessToken.user_id == uid)
            )
            await db.execute(delete(User).where(User.id == uid))
            await db.commit()


@pytest.mark.asyncio
async def test_reset_google_only_user_becomes_local(_patched_session) -> None:
    uid = uuid.uuid4()
    email = f"reset-g-{uid.hex[:8]}@example.com"
    async with _NullSessionLocal() as db:
        db.add(
            User(
                id=uid,
                email=email,
                password_hash=None,
                auth_method="google",
                google_id=f"g-{uid.hex[:12]}",
                full_name="Google User",
            )
        )
        await db.commit()

    try:
        assert await reset_password._reset(email, "brand-new-password") is True
        async with _NullSessionLocal() as db:
            user = (
                await db.execute(select(User).where(User.id == uid))
            ).scalar_one()
            assert user.auth_method == "local"
            assert user.google_id is not None
            assert user.email_verified is True
            assert bcrypt.checkpw(b"brand-new-password", user.password_hash.encode())
    finally:
        async with _NullSessionLocal() as db:
            await db.execute(delete(User).where(User.id == uid))
            await db.commit()


@pytest.mark.asyncio
async def test_reset_unknown_email_returns_false(_patched_session) -> None:
    assert await reset_password._reset("nobody@example.com", "whatever-123") is False


def test_hash_password_truncates_to_bcrypt_limit() -> None:
    hashed = reset_password._hash_password("x" * 500)
    assert bcrypt.checkpw(b"x" * 72, hashed.encode())


def _run_main(monkeypatch, passwords, reset_result=True):
    """Drive reset_password.main() with stubbed getpass/_reset/argv."""
    import sys
    from unittest.mock import AsyncMock

    monkeypatch.setattr(sys, "argv", ["reset_password.py", "user@example.com"])
    inputs = iter(passwords)
    monkeypatch.setattr(
        reset_password.getpass, "getpass", lambda prompt: next(inputs)
    )
    monkeypatch.setattr(
        reset_password, "_reset", AsyncMock(return_value=reset_result)
    )
    reset_password.main()


def test_main_rejects_short_password(monkeypatch) -> None:
    with pytest.raises(SystemExit, match="at least 8"):
        _run_main(monkeypatch, ["short"])


def test_main_rejects_mismatched_passwords(monkeypatch) -> None:
    with pytest.raises(SystemExit, match="do not match"):
        _run_main(monkeypatch, ["long-enough-1", "different-2"])


def test_main_unknown_account_exits(monkeypatch) -> None:
    with pytest.raises(SystemExit, match="No account found"):
        _run_main(monkeypatch, ["long-enough-1", "long-enough-1"], reset_result=False)


def test_main_success_prints_confirmation(monkeypatch, capsys) -> None:
    _run_main(monkeypatch, ["long-enough-1", "long-enough-1"])
    assert "Password updated for user@example.com" in capsys.readouterr().out


def test_reset_password_main_guard_and_syspath_bootstrap(monkeypatch) -> None:
    import runpy
    import sys
    from contextlib import asynccontextmanager
    from pathlib import Path as _P
    from unittest.mock import AsyncMock, MagicMock

    @asynccontextmanager
    async def _fake_get_session():
        db = AsyncMock()
        result = MagicMock()
        result.scalar_one_or_none = MagicMock(return_value=None)
        db.execute = AsyncMock(return_value=result)
        yield db

    inputs = iter(["long-enough-1", "long-enough-1"])
    monkeypatch.setattr("getpass.getpass", lambda prompt: next(inputs))
    monkeypatch.setattr("utils.database.get_session", _fake_get_session)
    monkeypatch.setattr(sys, "argv", ["reset_password.py", "user@example.com"])
    root = str(_P(__file__).resolve().parent.parent.parent)
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != root])
    with pytest.raises(SystemExit, match="No account found"):
        runpy.run_path(
            str(_P(__file__).resolve().parent.parent.parent / "scripts" / "reset_password.py"),
            run_name="__main__",
        )
