"""
Targeted coverage tests for api/auth.py — validators, helpers, error paths, OAuth branches.
"""

from __future__ import annotations

import uuid
from typing import Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import ValidationError
from sqlalchemy import update

from api.auth import (
    LoginRequest,
    RegisterRequest,
    PasswordChangeRequest,
    _bcrypt_safe,
    _make_jwt,
    _validate_email,
    _validate_password_confirmation,
    _validate_password_strength,
    change_password,
    login_user,
    logout_user,
    refresh_token,
    register_user,
    _SQLIntegrityError,
)
from models.database import User
from tests.test_api.conftest import _NullSessionLocal
from tests.test_api.test_auth_extended import (
    FakeRedis,
    _create_user,
    _delete_user,
    _reg_payload,
)

BASE = "/api/v1/auth"


@pytest.fixture
def fake_redis() -> FakeRedis:
    return FakeRedis()


@pytest.fixture
def patch_redis(fake_redis: FakeRedis):
    with patch("utils.local_kv.get_redis_client", AsyncMock(return_value=fake_redis)):
        yield fake_redis


def _mock_request(host: str = "127.0.0.1") -> MagicMock:
    req = MagicMock()
    req.client.host = host
    req.url_for.return_value = "http://localhost/api/v1/auth/google/callback"
    return req


# ---------------------------------------------------------------------------
# Validation helpers and models
# ---------------------------------------------------------------------------


class TestValidationHelpers:
    def test_validate_email_empty(self):
        with pytest.raises(ValueError, match="cannot be empty"):
            _validate_email("")

    def test_validate_email_too_long(self):
        with pytest.raises(ValueError, match="cannot exceed"):
            _validate_email("a" * 250 + "@x.com")

    def test_validate_email_invalid_format(self):
        with pytest.raises(ValueError, match="Invalid email format"):
            _validate_email("not-an-email")

    def test_validate_password_empty(self):
        with pytest.raises(ValueError, match="cannot be empty"):
            _validate_password_strength("")

    def test_validate_password_too_short(self):
        with pytest.raises(ValueError, match="at least"):
            _validate_password_strength("Ab1!")

    def test_validate_password_too_long(self):
        with pytest.raises(ValueError, match="cannot exceed"):
            _validate_password_strength("Aa1!" * 40)

    def test_validate_password_missing_requirements(self):
        with pytest.raises(ValueError, match="uppercase letter"):
            _validate_password_strength("lowercase1!")
        with pytest.raises(ValueError, match="lowercase letter"):
            _validate_password_strength("UPPERCASE1!")
        with pytest.raises(ValueError, match="digit"):
            _validate_password_strength("NoDigits!!")
        with pytest.raises(ValueError, match="special character"):
            _validate_password_strength("NoSpecial1")

    def test_validate_password_confirmation_empty(self):
        with pytest.raises(ValueError, match="confirmation cannot be empty"):
            _validate_password_confirmation("Password1!", "")

    def test_validate_password_confirmation_mismatch(self):
        with pytest.raises(ValueError, match="do not match"):
            _validate_password_confirmation("Password1!", "Password2!")

    def test_bcrypt_safe_truncates_long_password(self):
        long_pw = "x" * 100
        result = _bcrypt_safe(long_pw)
        assert len(result.encode("utf-8")) <= 72

    def test_register_request_full_name_validators(self):
        with pytest.raises(ValidationError):
            RegisterRequest(
                full_name="",
                email="ok@example.com",
                password="SecurePass123!",
                confirm_password="SecurePass123!",
            )
        with pytest.raises(ValidationError):
            RegisterRequest(
                full_name="A",
                email="ok@example.com",
                password="SecurePass123!",
                confirm_password="SecurePass123!",
            )
        with pytest.raises(ValidationError):
            RegisterRequest(
                full_name="A" * 101,
                email="ok@example.com",
                password="SecurePass123!",
                confirm_password="SecurePass123!",
            )
        with pytest.raises(ValidationError):
            RegisterRequest(
                full_name="Bad123",
                email="ok@example.com",
                password="SecurePass123!",
                confirm_password="SecurePass123!",
            )

    def test_login_request_empty_password(self):
        with pytest.raises(ValidationError):
            LoginRequest(email="ok@example.com", password="   ")


# ---------------------------------------------------------------------------
# Redis helper functions
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Registration / login direct handler tests
# ---------------------------------------------------------------------------


class TestRegisterLoginHandlers:
    @pytest.mark.asyncio
    async def test_register_user_success(self):
        payload = _reg_payload("_covreg")
        req = RegisterRequest(**payload)
        request = _mock_request()
        async with _NullSessionLocal() as db:
            result = await register_user(request, req, db)
        assert result.access_token
        assert result.user["email_verified"] is True

    @pytest.mark.asyncio
    async def test_register_user_duplicate_email(self):
        uid, email = await _create_user()
        try:
            req = RegisterRequest(
                email=email,
                password="SecurePass123!",
                confirm_password="SecurePass123!",
                full_name="Dup User",
            )
            async with _NullSessionLocal() as db:
                with pytest.raises(Exception) as exc:
                    await register_user(_mock_request(), req, db)
            assert exc.value.status_code in (400, 422)
        finally:
            await _delete_user(uid)


    @pytest.mark.asyncio
    async def test_register_user_internal_error(self):
        payload = _reg_payload("_regerr")
        req = RegisterRequest(**payload)
        async with _NullSessionLocal() as db:
            with patch.object(db, "execute", AsyncMock(side_effect=RuntimeError("db"))):
                with pytest.raises(Exception) as exc:
                    await register_user(_mock_request(), req, db)
        assert exc.value.status_code == 500

    @pytest.mark.asyncio
    async def test_login_user_not_found(self):
        with patch("api.auth.record_failed_login", AsyncMock(return_value=(1, False))):
            with pytest.raises(Exception) as exc:
                await login_user(
                    _mock_request(),
                    LoginRequest(email="missing@example.com", password="SecurePass123!"),
                    _NullSessionLocal(),
                )
        assert exc.value.status_code == 401

    @pytest.mark.asyncio
    async def test_login_user_not_found_lockout_matches_wrong_password(self):
        """Unknown accounts lock with the same 423 shape as wrong-password
        lockout, so attempt #5 does not reveal account existence."""
        with patch("api.auth.record_failed_login", AsyncMock(return_value=(5, True))):
            with pytest.raises(Exception) as exc:
                await login_user(
                    _mock_request(),
                    LoginRequest(email="missing@example.com", password="SecurePass123!"),
                    _NullSessionLocal(),
                )
        assert exc.value.status_code == 423

    @pytest.mark.asyncio
    async def test_login_wrong_password_then_lockout(self):
        uid, email = await _create_user()
        try:
            with patch(
                "api.auth.record_failed_login",
                AsyncMock(return_value=(5, True)),
            ):
                with pytest.raises(Exception) as exc:
                    await login_user(
                        _mock_request(),
                        LoginRequest(email=email, password="WrongPass99!"),
                        _NullSessionLocal(),
                    )
            assert exc.value.status_code == 423
        finally:
            await _delete_user(uid)

    @pytest.mark.asyncio
    async def test_login_wrong_password_remaining_attempts(self):
        uid, email = await _create_user()
        try:
            with patch(
                "api.auth.record_failed_login",
                AsyncMock(return_value=(2, False)),
            ):
                with pytest.raises(Exception) as exc:
                    await login_user(
                        _mock_request(),
                        LoginRequest(email=email, password="WrongPass99!"),
                        _NullSessionLocal(),
                    )
            assert exc.value.status_code == 401
        finally:
            await _delete_user(uid)


    @pytest.mark.asyncio
    async def test_login_jwt_encoding_error(self):
        uid, email = await _create_user()
        try:
            async with _NullSessionLocal() as db:
                with patch("api.auth._make_jwt", side_effect=RuntimeError("jwt")), patch(
                    "api.auth.check_account_lockout", AsyncMock(return_value=(False, 0))
                ), patch("api.auth.clear_login_attempts", AsyncMock()):
                    with pytest.raises(Exception) as exc:
                        await login_user(
                            _mock_request(),
                            LoginRequest(email=email, password="SecurePass123!"),
                            db,
                        )
            assert exc.value.status_code == 500
        finally:
            await _delete_user(uid)

    @pytest.mark.asyncio
    async def test_login_general_exception(self):
        async with _NullSessionLocal() as db:
            with patch.object(db, "execute", AsyncMock(side_effect=RuntimeError("db"))):
                with pytest.raises(Exception) as exc:
                    await login_user(
                        _mock_request(),
                        LoginRequest(email="a@b.com", password="SecurePass123!"),
                        db,
                    )
        assert exc.value.status_code == 500

    @pytest.mark.asyncio
    async def test_login_empty_credentials_guard(self):
        req = LoginRequest(email="ok@example.com", password="SecurePass123!")
        req.email = ""
        with pytest.raises(Exception) as exc:
            await login_user(_mock_request(), req, _NullSessionLocal())
        assert exc.value.status_code in (400, 422)


# ---------------------------------------------------------------------------
# Logout / refresh
# ---------------------------------------------------------------------------


class TestLogoutRefreshHandlers:
    @pytest.mark.asyncio
    async def test_logout_revoke_failure_warning(self):
        token = _make_jwt({"sub": "u", "email": "a@b.com"}, expire_hours=1)
        request = MagicMock()
        with patch("utils.auth.extract_token_from_request", return_value=token), patch(
            "utils.auth.revoke_token", AsyncMock(return_value=False)
        ):
            result = await logout_user(request)
        assert result["message"]

    @pytest.mark.asyncio
    async def test_refresh_missing_user_id(self):
        with pytest.raises(Exception) as exc:
            await refresh_token(MagicMock(), {})
        assert exc.value.status_code == 401

    @pytest.mark.asyncio
    async def test_refresh_revoke_old_token_failure(self):
        current = {"id": str(uuid.uuid4()), "email": "a@b.com"}
        with patch("utils.auth.extract_token_from_request", return_value="tok"), patch(
            "utils.auth.revoke_token", AsyncMock(return_value=False)
        ):
            result = await refresh_token(MagicMock(), current)
        assert result.access_token

    @pytest.mark.asyncio
    async def test_refresh_internal_error(self):
        current = {"id": str(uuid.uuid4()), "email": "a@b.com"}
        with patch("api.auth._make_jwt", side_effect=RuntimeError("jwt")):
            with pytest.raises(Exception) as exc:
                await refresh_token(MagicMock(), current)
        assert exc.value.status_code == 500


# ---------------------------------------------------------------------------
# OAuth
# ---------------------------------------------------------------------------


def _oauth_mock_settings(configured: bool = True) -> MagicMock:
    return MagicMock(
        is_google_oauth_configured=configured,
        google_client_id="cid.apps.googleusercontent.com",
        google_client_secret="secret",
    )


def _oauth_http_mocks(
    token_status: int = 200,
    token_body: Optional[dict] = None,
    userinfo_status: int = 200,
    userinfo_body: Optional[dict] = None,
):
    token_resp = MagicMock(status_code=token_status)
    token_resp.json.return_value = {"access_token": "g-token"} if token_body is None else token_body
    userinfo_resp = MagicMock(status_code=userinfo_status)
    userinfo_resp.json.return_value = (
        {"id": "gid-1", "email": f"oauth_{uuid.uuid4().hex[:8]}@example.com", "name": "OAuth"}
        if userinfo_body is None
        else userinfo_body
    )

    async def _post(*_a, **_k):
        return token_resp

    async def _get(*_a, **_k):
        return userinfo_resp

    mock_client = AsyncMock()
    mock_client.post = _post
    mock_client.get = _get
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)
    return mock_client


# ---------------------------------------------------------------------------
# Password reset / change
# ---------------------------------------------------------------------------


class TestPasswordCoverage:


    @pytest.mark.asyncio
    async def test_change_password_rate_limited(self):
        uid, email = await _create_user()
        response = MagicMock()
        response.headers = {}
        try:
            with patch(
                "api.auth.check_rate_limit_with_headers",
                AsyncMock(
                    return_value=type(
                        "R",
                        (),
                        {
                            "allowed": False,
                            "limit": 5,
                            "remaining": 0,
                            "reset_seconds": 3600,
                        },
                    )()
                ),
            ):
                with pytest.raises(Exception) as exc:
                    await change_password(
                        PasswordChangeRequest(
                            current_password="SecurePass123!",
                            new_password="ChangedPass99!",
                            confirm_password="ChangedPass99!",
                        ),
                        response,
                        {"id": str(uid)},
                        _NullSessionLocal(),
                    )
            assert exc.value.status_code == 429
        finally:
            await _delete_user(uid)

    @pytest.mark.asyncio
    async def test_change_password_unusable_password_hash(self):
        # Migrated Google-only rows carry the '!no-local-password' sentinel:
        # verification fails closed as a normal mismatch (422), not a 500.
        uid, email = await _create_user()
        response = MagicMock()
        response.headers = {}
        try:
            async with _NullSessionLocal() as db:
                await db.execute(
                    update(User).where(User.id == uid).values(password_hash="!no-local-password")
                )
                await db.commit()
                with pytest.raises(Exception) as exc:
                    await change_password(
                        PasswordChangeRequest(
                            current_password="x",
                            new_password="ChangedPass99!",
                            confirm_password="ChangedPass99!",
                        ),
                        response,
                        {"id": str(uid)},
                        db,
                    )
            assert exc.value.status_code == 422
        finally:
            await _delete_user(uid)

    @pytest.mark.asyncio
    async def test_change_password_no_password_hash(self):
        # Direct-handler branch: user row without any password hash (the DB
        # CHECK makes this unreachable via real rows; mock the session).
        from types import SimpleNamespace

        response = MagicMock()
        response.headers = {}
        mock_db = AsyncMock()
        mock_db.execute = AsyncMock(
            return_value=MagicMock(
                scalar_one_or_none=MagicMock(
                    return_value=SimpleNamespace(password_hash=None)
                )
            )
        )
        with pytest.raises(Exception) as exc:
            await change_password(
                PasswordChangeRequest(
                    current_password="x",
                    new_password="ChangedPass99!",
                    confirm_password="ChangedPass99!",
                ),
                response,
                {"id": str(uuid.uuid4())},
                mock_db,
            )
        assert exc.value.status_code == 422

    def test_verify_password_safe_sentinel_and_missing(self):
        from api.auth import _verify_password_safe

        assert _verify_password_safe("anything", "!no-local-password") is False
        assert _verify_password_safe("anything", None) is False
        assert _verify_password_safe("anything", "") is False

    @pytest.mark.asyncio
    async def test_change_password_same_as_current(self):
        uid, email = await _create_user()
        response = MagicMock()
        response.headers = {}
        try:
            with pytest.raises(Exception) as exc:
                await change_password(
                    PasswordChangeRequest(
                        current_password="SecurePass123!",
                        new_password="SecurePass123!",
                        confirm_password="SecurePass123!",
                    ),
                    response,
                    {"id": str(uid)},
                    _NullSessionLocal(),
                )
            assert exc.value.status_code == 422
        finally:
            await _delete_user(uid)

    @pytest.mark.asyncio
    async def test_change_password_internal_error(self):
        uid, email = await _create_user()
        response = MagicMock()
        response.headers = {}
        try:
            async with _NullSessionLocal() as db:
                with patch.object(db, "execute", AsyncMock(side_effect=RuntimeError("db"))):
                    with pytest.raises(Exception) as exc:
                        await change_password(
                            PasswordChangeRequest(
                                current_password="SecurePass123!",
                                new_password="ChangedPass99!",
                                confirm_password="ChangedPass99!",
                            ),
                            response,
                            {"id": str(uid)},
                            db,
                        )
            assert exc.value.status_code == 500
        finally:
            await _delete_user(uid)


# ---------------------------------------------------------------------------
# Email verification handlers
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Remaining line coverage (92% → 100%)
# ---------------------------------------------------------------------------


class TestAuthCoverageRemaining:
    def test_register_full_name_validators_direct(self):
        with pytest.raises(ValueError, match="cannot be empty"):
            RegisterRequest.validate_full_name("")
        with pytest.raises(ValueError, match="at least"):
            RegisterRequest.validate_full_name("A")
        with pytest.raises(ValueError, match="cannot exceed"):
            RegisterRequest.validate_full_name("A" * 101)
        with pytest.raises(ValueError, match="letters"):
            RegisterRequest.validate_full_name("Bad123")

    @pytest.mark.asyncio
    async def test_register_integrity_error_on_commit(self):
        payload = _reg_payload("_integ")
        req = RegisterRequest(**payload)
        async with _NullSessionLocal() as db:
            with patch.object(
                db,
                "commit",
                AsyncMock(side_effect=_SQLIntegrityError("", "", "")),
            ):
                with pytest.raises(Exception) as exc:
                    await register_user(_mock_request(), req, db)
        assert exc.value.status_code in (400, 422)


    @pytest.mark.asyncio
    async def test_login_success_returns_full_auth_response(self):
        uid, email = await _create_user()
        try:
            async with _NullSessionLocal() as db:
                with patch("api.auth.check_account_lockout", AsyncMock(return_value=(False, 0))), patch(
                    "api.auth.clear_login_attempts", AsyncMock()
                ):
                    result = await login_user(
                        _mock_request(),
                        LoginRequest(email=email, password="SecurePass123!"),
                        db,
                    )
            assert result.expires_in > 0
            assert result.access_token
            assert result.user["email"] == email
        finally:
            await _delete_user(uid)


    @pytest.mark.asyncio
    async def test_change_password_user_not_found(self):
        response = MagicMock()
        response.headers = {}
        async with _NullSessionLocal() as db:
            with pytest.raises(Exception) as exc:
                await change_password(
                    PasswordChangeRequest(
                        current_password="SecurePass123!",
                        new_password="ChangedPass99!",
                        confirm_password="ChangedPass99!",
                    ),
                    response,
                    {"id": str(uuid.uuid4())},
                    db,
                )
        assert exc.value.status_code == 404

    @pytest.mark.asyncio
    async def test_change_password_wrong_current(self):
        uid, email = await _create_user()
        response = MagicMock()
        response.headers = {}
        try:
            async with _NullSessionLocal() as db:
                with pytest.raises(Exception) as exc:
                    await change_password(
                        PasswordChangeRequest(
                            current_password="WrongPass99!",
                            new_password="ChangedPass99!",
                            confirm_password="ChangedPass99!",
                        ),
                        response,
                        {"id": str(uid)},
                        db,
                    )
            assert exc.value.status_code == 422
        finally:
            await _delete_user(uid)

    @pytest.mark.asyncio
    async def test_change_password_success_full_path(self):
        uid, email = await _create_user()
        response = MagicMock()
        response.headers = {}
        try:
            async with _NullSessionLocal() as db:
                with patch("api.auth.invalidate_all_user_tokens", AsyncMock()):
                    result = await change_password(
                        PasswordChangeRequest(
                            current_password="SecurePass123!",
                            new_password="ChangedPass99!",
                            confirm_password="ChangedPass99!",
                        ),
                        response,
                        {"id": str(uid)},
                        db,
                    )
            assert result["access_token"]
            assert result["message"]
        finally:
            await _delete_user(uid)


