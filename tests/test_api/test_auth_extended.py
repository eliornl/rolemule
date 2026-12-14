"""
Extended integration tests for api/auth.py — verify-code, password flows, OAuth,
refresh/logout revocation, account lockout, and registration edge cases.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import urlparse

import jwt
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession

from api.auth import _make_jwt, pwd_context, _SQLIntegrityError
from config.settings import get_security_settings
from main import app
from models.database import AuthMethod, User
from tests.test_api.conftest import _NullSessionLocal, _make_test_jwt

BASE = "/api/v1/auth"
pwd_ctx = pwd_context


def _make_client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost")


def _reg_payload(suffix: str = "") -> dict:
    uid = uuid.uuid4().hex[:8] + suffix
    return {
        "email": f"authext_{uid}@example.com",
        "password": "SecurePass123!",
        "confirm_password": "SecurePass123!",
        "full_name": "Auth Extended Tester",
    }


class FakeRedis:
    """Minimal in-memory Redis stand-in with getdel/pipeline support."""

    def __init__(self) -> None:
        self._store: Dict[str, str] = {}

    async def setex(self, key: str, ttl: int, value: str) -> bool:
        self._store[key] = value
        return True

    async def get(self, key: str) -> Optional[str]:
        return self._store.get(key)

    async def getdel(self, key: str) -> Optional[str]:
        return self._store.pop(key, None)

    async def delete(self, key: str) -> int:
        self._store.pop(key, None)
        return 1

    def pipeline(self) -> "_FakePipeline":
        return _FakePipeline(self)


class _FakePipeline:
    def __init__(self, redis: FakeRedis) -> None:
        self._redis = redis
        self._ops: list[tuple[str, str, int, str]] = []

    def setex(self, key: str, ttl: int, value: str) -> "_FakePipeline":
        self._ops.append(("setex", key, ttl, value))
        return self

    async def execute(self) -> list:
        for _, key, _ttl, value in self._ops:
            self._redis._store[key] = value
        return [True] * len(self._ops)


async def _create_user(
    *,
    email: Optional[str] = None,
    password: str = "SecurePass123!",
    profile_completed: bool = False,
    auth_method: str = AuthMethod.LOCAL.value,
) -> tuple[uuid.UUID, str]:
    uid = uuid.uuid4()
    email = email or f"user_{uid.hex[:10]}@example.com"
    password_hash = pwd_ctx.hash(password[:72])
    async with _NullSessionLocal() as session:
        session.add(
            User(
                id=uid,
                email=email,
                password_hash=password_hash,
                auth_method=auth_method,
                full_name="Test User",
                profile_completed=profile_completed,
            )
        )
        await session.commit()
    return uid, email


async def _delete_user(uid: uuid.UUID) -> None:
    async with _NullSessionLocal() as session:
        await session.execute(delete(User).where(User.id == uid))
        await session.commit()


async def _authed_client_for_user(uid: uuid.UUID, email: str, **extra: Any) -> AsyncClient:
    from utils.auth import get_current_user, get_current_user_with_complete_profile

    now = datetime.now(timezone.utc)
    user_dict = {
        "id": str(uid),
        "_id": str(uid),
        "email": email,
        "full_name": "Test User",
        "auth_method": "local",
        "profile_completed": extra.get("profile_completed", False),
        "profile_completion_percentage": extra.get("profile_completion_percentage", 0),
        "has_google_linked": bool(extra.get("google_id")),
        "has_password": True,
        "created_at": now,
        "updated_at": now,
        "last_login": now,
    }

    async def _mock():
        return user_dict

    app.dependency_overrides[get_current_user] = _mock
    app.dependency_overrides[get_current_user_with_complete_profile] = _mock
    token = _make_test_jwt(str(uid), email)
    return AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://localhost",
        headers={"Authorization": f"Bearer {token}"},
    )


@pytest.fixture
def fake_redis() -> FakeRedis:
    return FakeRedis()


@pytest.fixture
def patch_redis(fake_redis: FakeRedis):
    with patch("utils.local_kv.get_redis_client", AsyncMock(return_value=fake_redis)):
        yield fake_redis


# ---------------------------------------------------------------------------
# Registration edge cases
# ---------------------------------------------------------------------------


class TestRegistrationExtended:
    @pytest.mark.asyncio
    async def test_register_auto_verified_when_disabled(self):
        # Local accounts are always verified (no email system).
        payload = _reg_payload("_autoverify")
        async with _make_client() as client:
            resp = await client.post(f"{BASE}/register", json=payload)
        assert resp.status_code == 200, resp.text
        assert resp.json()["user"]["email_verified"] is True

    @pytest.mark.asyncio
    async def test_register_concurrent_integrity_error_returns_422(self):
        payload = _reg_payload("_race")
        with patch(
            "api.auth._SQLIntegrityError",
            _SQLIntegrityError,
        ), patch.object(
            AsyncSession,
            "commit",
            AsyncMock(side_effect=_SQLIntegrityError("", "", "")),
        ):
            async with _make_client() as client:
                resp = await client.post(f"{BASE}/register", json=payload)
        assert resp.status_code == 422


# ---------------------------------------------------------------------------
# Login / lockout
# ---------------------------------------------------------------------------


class TestLoginExtended:
    @pytest.mark.asyncio
    async def test_login_success_verified_user(self):
        uid, email = await _create_user()
        try:
            async with _make_client() as client:
                resp = await client.post(
                    f"{BASE}/login",
                    json={"email": email, "password": "SecurePass123!"},
                )
            assert resp.status_code == 200, resp.text
            assert "access_token" in resp.json()
        finally:
            await _delete_user(uid)

    @pytest.mark.asyncio
    async def test_login_account_locked_returns_423(self):
        uid, email = await _create_user()
        try:
            with patch(
                "api.auth.check_account_lockout",
                AsyncMock(return_value=(True, 600)),
            ):
                async with _make_client() as client:
                    resp = await client.post(
                        f"{BASE}/login",
                        json={"email": email, "password": "SecurePass123!"},
                    )
            assert resp.status_code == 423
        finally:
            await _delete_user(uid)

    @pytest.mark.asyncio
    async def test_login_remember_me_extends_expiry(self):
        uid, email = await _create_user()
        try:
            async with _make_client() as client:
                resp = await client.post(
                    f"{BASE}/login",
                    json={"email": email, "password": "SecurePass123!", "remember_me": True},
                )
            assert resp.status_code == 200
            sec = get_security_settings()
            token = resp.json()["access_token"]
            payload = jwt.decode(
                token,
                sec.jwt_config["secret_key"],
                algorithms=[sec.jwt_config["algorithm"]],
            )
            hours = (payload["exp"] - payload["iat"]) / 3600
            assert hours > sec.jwt_config["expire_hours"]
        finally:
            await _delete_user(uid)


# ---------------------------------------------------------------------------
# Logout / refresh
# ---------------------------------------------------------------------------


class TestLogoutRefresh:
    @pytest.mark.asyncio
    async def test_logout_revokes_token_jti(self, patch_redis):
        uid, email = await _create_user()
        token = _make_jwt({"sub": str(uid), "email": email}, expire_hours=24)
        try:
            with patch("utils.auth.revoke_token", AsyncMock(return_value=True)) as mock_revoke:
                async with _make_client() as client:
                    resp = await client.post(
                        f"{BASE}/logout",
                        headers={"Authorization": f"Bearer {token}"},
                    )
            assert resp.status_code == 200
            mock_revoke.assert_awaited_once()
        finally:
            await _delete_user(uid)

    @pytest.mark.asyncio
    async def test_refresh_returns_new_token(self):
        uid, email = await _create_user()
        client = await _authed_client_for_user(uid, email)
        try:
            with patch("api.auth.revoke_token", AsyncMock(return_value=True)):
                resp = await client.post(f"{BASE}/refresh")
            assert resp.status_code == 200, resp.text
            assert "access_token" in resp.json()
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user(uid)

    @pytest.mark.asyncio
    async def test_refresh_rate_limited_returns_429(self):
        uid, email = await _create_user()
        client = await _authed_client_for_user(uid, email)
        try:
            with patch("api.auth.check_rate_limit", AsyncMock(return_value=(False, 0))):
                resp = await client.post(f"{BASE}/refresh")
            assert resp.status_code == 429
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user(uid)

    @pytest.mark.asyncio
    async def test_verify_valid_token(self):
        uid, email = await _create_user()
        client = await _authed_client_for_user(uid, email)
        try:
            resp = await client.get(f"{BASE}/verify")
            assert resp.status_code == 200
            assert resp.json()["success"] is True
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user(uid)


# ---------------------------------------------------------------------------
# Email verification
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Password reset / change
# ---------------------------------------------------------------------------


class TestPasswordFlows:


    @pytest.mark.asyncio
    async def test_change_password_success(self):
        uid, email = await _create_user()
        client = await _authed_client_for_user(uid, email)
        try:
            with patch("api.auth.invalidate_all_user_tokens", AsyncMock(return_value=True)):
                resp = await client.put(
                    f"{BASE}/change-password",
                    json={
                        "current_password": "SecurePass123!",
                        "new_password": "ChangedPass99!",
                        "confirm_password": "ChangedPass99!",
                    },
                )
            assert resp.status_code == 200, resp.text
            assert "access_token" in resp.json()
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user(uid)

    @pytest.mark.asyncio
    async def test_change_password_wrong_current_returns_422(self):
        uid, email = await _create_user()
        client = await _authed_client_for_user(uid, email)
        try:
            resp = await client.put(
                f"{BASE}/change-password",
                json={
                    "current_password": "WrongPass99!",
                    "new_password": "ChangedPass99!",
                    "confirm_password": "ChangedPass99!",
                },
            )
            assert resp.status_code == 422
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user(uid)


# ---------------------------------------------------------------------------
# OAuth
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Misc authenticated endpoints
# ---------------------------------------------------------------------------


class TestMiscAuthEndpoints:
    @pytest.mark.asyncio
    async def test_extension_status(self):
        uid, email = await _create_user(profile_completed=True)
        client = await _authed_client_for_user(uid, email, profile_completed=True)
        try:
            resp = await client.get(f"{BASE}/extension-status")
            assert resp.status_code == 200
            assert resp.json()["authenticated"] is True
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user(uid)

