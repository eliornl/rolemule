"""Tests for utils/auth.py."""

import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import jwt
import pytest
from fastapi import Request

from config.settings import get_security_settings
from utils.auth import (
    create_access_token,
    extract_token_from_request,
    get_current_user,
    get_current_user_with_complete_profile,
    invalidate_all_user_tokens,
    revoke_token,
)
from utils.error_responses import APIError


@asynccontextmanager
async def _fake_get_session(session=None):
    """Stand-in for utils.auth.get_session yielding a mock session."""
    yield session if session is not None else AsyncMock()


@asynccontextmanager
async def _null_get_session():
    """get_session backed by the real test DB (NullPool), committing like
    utils.database.get_session does."""
    from tests.test_api.conftest import _NullSessionLocal

    async with _NullSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


def _make_request(path: str = "/api/v1/test", auth: str | None = None, token_qs: str | None = None) -> Request:
    headers = []
    if auth:
        headers.append((b"authorization", auth.encode()))
    qs = f"?token={token_qs}" if token_qs else ""
    scope = {
        "type": "http",
        "method": "GET",
        "path": path + ("" if not token_qs else ""),
        "headers": headers,
        "query_string": qs.encode().lstrip(b"?") if token_qs else b"",
        "client": ("127.0.0.1", 8000),
        "server": ("test", 80),
    }
    return Request(scope)


def test_extract_token_from_header() -> None:
    req = _make_request(auth="Bearer my.jwt.token")
    assert extract_token_from_request(req) == "my.jwt.token"


def test_extract_token_websocket_query_param() -> None:
    req = _make_request(path="/api/v1/ws/workflow", token_qs="ws-token")
    assert extract_token_from_request(req) == "ws-token"


def test_extract_token_rejects_query_on_http() -> None:
    req = _make_request(path="/api/v1/profile", token_qs="should-not-work")
    assert extract_token_from_request(req) is None


def test_create_access_token_has_jti_and_exp() -> None:
    sec = get_security_settings()
    token = create_access_token({"sub": str(uuid.uuid4()), "email": "a@b.com"})
    payload = jwt.decode(
        token,
        sec.jwt_config["secret_key"],
        algorithms=[sec.jwt_config["algorithm"]],
    )
    assert "jti" in payload
    assert "iat" in payload
    assert "exp" in payload


@pytest.mark.asyncio
async def test_revoke_token_success(mock_redis) -> None:
    get_security_settings()
    token = create_access_token({"sub": "u1", "email": "a@b.com"})
    with patch("utils.local_kv.get_redis_client", AsyncMock(return_value=mock_redis)), \
         patch("utils.auth.get_session", _fake_get_session):
        assert await revoke_token(token) is True
        mock_redis.setex.assert_awaited()


@pytest.mark.asyncio
async def test_revoke_token_no_redis() -> None:
    """No cache AND no DB: revocation is not durable, so False."""
    token = create_access_token({"sub": "u1", "email": "a@b.com"})
    with patch("utils.local_kv.get_redis_client", AsyncMock(return_value=None)), \
         patch("utils.auth.get_session", side_effect=RuntimeError("db down")):
        assert await revoke_token(token) is False


@pytest.mark.asyncio
async def test_revoke_token_db_only_no_cache_succeeds() -> None:
    """DB is authoritative: a durable row alone makes revocation succeed
    even when the cache fast path is unavailable."""
    token = create_access_token({"sub": "u1", "email": "a@b.com"})
    with patch("utils.local_kv.get_redis_client", AsyncMock(return_value=None)), \
         patch("utils.auth.get_session", _fake_get_session):
        assert await revoke_token(token) is True


@pytest.mark.asyncio
async def test_revoke_expired_token_noop() -> None:
    sec = get_security_settings()
    payload = {
        "sub": "u1",
        "jti": str(uuid.uuid4()),
        "exp": datetime.now(timezone.utc) - timedelta(hours=1),
        "iat": datetime.now(timezone.utc) - timedelta(hours=2),
    }
    token = jwt.encode(payload, sec.jwt_config["secret_key"], algorithm=sec.jwt_config["algorithm"])
    assert await revoke_token(token) is True


@pytest.mark.asyncio
async def test_invalidate_all_user_tokens(mock_redis) -> None:
    with patch("utils.local_kv.get_redis_client", AsyncMock(return_value=mock_redis)), \
         patch("utils.auth.get_session", _fake_get_session):
        assert await invalidate_all_user_tokens(str(uuid.uuid4())) is True


@pytest.mark.asyncio
async def test_get_current_user_no_token() -> None:
    req = _make_request()
    db = AsyncMock()
    with pytest.raises(APIError) as exc:
        await get_current_user(req, credentials=None, db=db)  # type: ignore[arg-type]
    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_get_current_user_expired_token() -> None:
    sec = get_security_settings()
    payload = {
        "sub": str(uuid.uuid4()),
        "email": "a@b.com",
        "type": "access",
        "exp": datetime.now(timezone.utc) - timedelta(minutes=5),
        "iat": datetime.now(timezone.utc) - timedelta(hours=1),
        "jti": str(uuid.uuid4()),
    }
    token = jwt.encode(payload, sec.jwt_config["secret_key"], algorithm=sec.jwt_config["algorithm"])
    req = _make_request(auth=f"Bearer {token}")
    creds = MagicMock(credentials=token)
    with pytest.raises(APIError):
        await get_current_user(req, credentials=creds, db=AsyncMock())






@pytest.mark.asyncio
async def test_get_current_user_with_complete_profile_forbidden() -> None:
    with pytest.raises(APIError) as exc:
        await get_current_user_with_complete_profile({"profile_completed": False})
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_get_current_user_uses_header_when_no_query_token(mock_redis) -> None:
    from models.database import User, AuthMethod
    from sqlalchemy.engine import Result

    uid = uuid.uuid4()
    user = User(
        id=uid,
        email="ok@example.com",
        password_hash="hash",
        auth_method=AuthMethod.LOCAL.value,
        full_name="Ok User",
        profile_completed=True,
    )
    mock_result = MagicMock(spec=Result)
    mock_result.scalar_one_or_none.return_value = user
    db = AsyncMock()
    db.execute = AsyncMock(return_value=mock_result)
    # _is_token_revoked now falls back through the caller session.
    db.get = AsyncMock(return_value=None)

    token = create_access_token({"sub": str(uid), "email": "ok@example.com"})
    req = _make_request()
    creds = MagicMock(credentials=token)

    blocklist_session = AsyncMock()
    blocklist_session.get = AsyncMock(return_value=None)
    with patch("utils.local_kv.get_redis_client", AsyncMock(return_value=mock_redis)), \
         patch("utils.auth.get_session", lambda: _fake_get_session(blocklist_session)):
        info = await get_current_user(req, credentials=creds, db=db)
    assert info["email"] == "ok@example.com"


@pytest.mark.asyncio
async def test_get_current_user_invalid_credentials() -> None:
    req = _make_request(auth="Bearer not.a.valid.jwt")
    creds = MagicMock(credentials="not.a.valid.jwt")
    with pytest.raises(APIError):
        await get_current_user(req, credentials=creds, db=AsyncMock())


@pytest.mark.asyncio
async def test_get_current_user_unexpected_error() -> None:
    token = create_access_token({"sub": str(uuid.uuid4()), "email": "a@b.com"})
    req = _make_request(auth=f"Bearer {token}")
    creds = MagicMock(credentials=token)
    db = AsyncMock()
    db.execute = AsyncMock(side_effect=RuntimeError("db down"))
    with patch("utils.auth._validate_jwt_token", AsyncMock(side_effect=RuntimeError("boom"))):
        with pytest.raises(APIError) as exc:
            await get_current_user(req, credentials=creds, db=db)
    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_revoke_token_missing_jti() -> None:
    sec = get_security_settings()
    payload = {"sub": "u1", "exp": datetime.now(timezone.utc) + timedelta(hours=1)}
    token = jwt.encode(payload, sec.jwt_config["secret_key"], algorithm=sec.jwt_config["algorithm"])
    assert await revoke_token(token) is False


@pytest.mark.asyncio
async def test_invalidate_all_user_tokens_no_redis() -> None:
    """No cache AND no DB: invalidation is not durable, so False."""
    with patch("utils.local_kv.get_redis_client", AsyncMock(return_value=None)), \
         patch("utils.auth.get_session", side_effect=RuntimeError("db down")):
        assert await invalidate_all_user_tokens(str(uuid.uuid4())) is False


@pytest.mark.asyncio
async def test_invalidate_all_user_tokens_redis_error() -> None:
    """Cache write failing alongside the DB write fails the call."""
    mock_redis = AsyncMock()
    mock_redis.set = AsyncMock(side_effect=RuntimeError("fail"))
    with patch("utils.local_kv.get_redis_client", AsyncMock(return_value=mock_redis)), \
         patch("utils.auth.get_session", side_effect=RuntimeError("db down")):
        assert await invalidate_all_user_tokens(str(uuid.uuid4())) is False


@pytest.mark.asyncio
async def test_invalidate_all_user_tokens_db_success_despite_cache_error() -> None:
    """DB is authoritative: a cache-marker failure alone does not fail
    the call when the durable write succeeded."""
    mock_redis = AsyncMock()
    mock_redis.set = AsyncMock(side_effect=RuntimeError("fail"))
    with patch("utils.local_kv.get_redis_client", AsyncMock(return_value=mock_redis)), \
         patch("utils.auth.get_session", _fake_get_session):
        assert await invalidate_all_user_tokens(str(uuid.uuid4())) is True


@pytest.mark.asyncio
async def test_get_current_user_invalid_token_payload() -> None:
    token = create_access_token({"sub": str(uuid.uuid4()), "email": "a@b.com"})
    req = _make_request(auth=f"Bearer {token}")
    creds = MagicMock(credentials=token)
    with patch("utils.auth._validate_jwt_token", AsyncMock(return_value=None)):
        with pytest.raises(APIError) as exc:
            await get_current_user(req, credentials=creds, db=AsyncMock())
    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_get_current_user_with_complete_profile_ok() -> None:
    user = await get_current_user_with_complete_profile({"profile_completed": True, "email": "ok@x.com"})
    assert user["profile_completed"] is True


@pytest.mark.asyncio
async def test_is_token_revoked_when_redis_unavailable() -> None:
    """Cache unavailable + DB unavailable: fail closed."""
    from utils.auth import _is_token_revoked

    with patch("utils.local_kv.get_redis_client", AsyncMock(return_value=None)), \
         patch("utils.auth.get_session", side_effect=RuntimeError("db down")):
        assert await _is_token_revoked("jti-123") is True


@pytest.mark.asyncio
async def test_is_token_revoked_db_fallback_when_cache_misses() -> None:
    """Cache miss falls through to the DB row; no row means not revoked."""
    from models.database import RevokedToken
    from utils.auth import _is_token_revoked

    row = RevokedToken(
        jti="jti-db",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    session = AsyncMock()
    session.get = AsyncMock(return_value=row)
    with patch("utils.local_kv.get_redis_client", AsyncMock(return_value=None)), \
         patch("utils.auth.get_session", lambda: _fake_get_session(session)):
        assert await _is_token_revoked("jti-db") is True

    expired = RevokedToken(
        jti="jti-old",
        expires_at=datetime.now(timezone.utc) - timedelta(hours=1),
    )
    session.get = AsyncMock(return_value=expired)
    with patch("utils.local_kv.get_redis_client", AsyncMock(return_value=None)), \
         patch("utils.auth.get_session", lambda: _fake_get_session(session)):
        assert await _is_token_revoked("jti-old") is False

    session.get = AsyncMock(return_value=None)
    with patch("utils.local_kv.get_redis_client", AsyncMock(return_value=None)), \
         patch("utils.auth.get_session", lambda: _fake_get_session(session)):
        assert await _is_token_revoked("jti-unknown") is False


@pytest.mark.asyncio
async def test_validate_jwt_rejects_wrong_token_type() -> None:
    from utils.auth import _validate_jwt_token

    sec = get_security_settings()
    payload = {
        "sub": str(uuid.uuid4()),
        "email": "a@b.com",
        "type": "password_reset",
        "exp": datetime.now(timezone.utc) + timedelta(hours=1),
        "iat": datetime.now(timezone.utc),
        "jti": str(uuid.uuid4()),
    }
    token = jwt.encode(payload, sec.jwt_config["secret_key"], algorithm=sec.jwt_config["algorithm"])
    with patch("utils.auth._is_token_revoked", AsyncMock(return_value=False)):
        assert await _validate_jwt_token(token, AsyncMock()) is None


@pytest.mark.asyncio
async def test_validate_jwt_rejects_revoked_token(mock_redis) -> None:
    from utils.auth import _validate_jwt_token

    uid = uuid.uuid4()
    token = create_access_token({"sub": str(uid), "email": "a@b.com"})
    with patch("utils.local_kv.get_redis_client", AsyncMock(return_value=mock_redis)):
        mock_redis.get = AsyncMock(return_value="1")
        assert await _validate_jwt_token(token, AsyncMock()) is None


@pytest.mark.asyncio
async def test_validate_jwt_rejects_pre_invalidation_token(mock_redis) -> None:
    from utils.auth import _validate_jwt_token

    uid = uuid.uuid4()
    token = create_access_token({"sub": str(uid), "email": "a@b.com"})
    blocklist_session = AsyncMock()
    blocklist_session.get = AsyncMock(return_value=None)
    with patch("utils.local_kv.get_redis_client", AsyncMock(return_value=mock_redis)), \
         patch("utils.auth.get_session", lambda: _fake_get_session(blocklist_session)):
        mock_redis.get = AsyncMock(side_effect=[None, str(int(datetime.now(timezone.utc).timestamp()) + 100)])
        assert await _validate_jwt_token(token, AsyncMock()) is None


@pytest.mark.asyncio
async def test_validate_jwt_rejects_on_invalidation_check_error() -> None:
    """Cache errors fail closed (like the blocklist check), never skip."""
    from models.database import User, AuthMethod
    from utils.auth import _validate_jwt_token

    uid = uuid.uuid4()
    user = User(
        id=uid,
        email="ok@example.com",
        password_hash="hash",
        auth_method=AuthMethod.LOCAL.value,
        full_name="Ok User",
        profile_completed=True,
    )
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = user
    db = AsyncMock()
    db.execute = AsyncMock(return_value=mock_result)

    token = create_access_token({"sub": str(uid), "email": "ok@example.com"})
    with patch("utils.auth._is_token_revoked", AsyncMock(return_value=False)), \
         patch("utils.local_kv.get_redis_client", AsyncMock(side_effect=RuntimeError("redis down"))):
        info = await _validate_jwt_token(token, db)
    assert info is None


@pytest.mark.asyncio
async def test_invalidate_all_user_tokens_ttl_covers_remember_me(mock_redis) -> None:
    """Marker TTL must outlive the longest (remember-me ×30) token lifetime."""
    sec = get_security_settings()
    with patch("utils.local_kv.get_redis_client", AsyncMock(return_value=mock_redis)), \
         patch("utils.auth.get_session", _fake_get_session):
        assert await invalidate_all_user_tokens(str(uuid.uuid4())) is True
    _key, _value, kwargs = mock_redis.set.await_args.args[0], mock_redis.set.await_args.args[1], mock_redis.set.await_args.kwargs
    expected = sec.jwt_config["expire_hours"] * 30 * 3600 + 60
    assert kwargs["ex"] == expected
    assert kwargs["ex"] > 8 * 24 * 3600  # the old fixed 8-day TTL was too short


@pytest.mark.asyncio
async def test_validate_jwt_accepts_local_user() -> None:
    """Local accounts have no verification step: register-issued tokens
    authenticate immediately (the email_verified gate was removed with
    the email system)."""
    from models.database import User, AuthMethod
    from utils.auth import _validate_jwt_token

    uid = uuid.uuid4()
    user = User(
        id=uid,
        email="local@example.com",
        password_hash="hash",
        auth_method=AuthMethod.LOCAL.value,
        full_name="Local User",
        profile_completed=True,
    )
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = user
    db = AsyncMock()
    db.execute = AsyncMock(return_value=mock_result)
    token = create_access_token({"sub": str(uid), "email": "local@example.com"})

    patches = [
        patch("utils.auth._is_token_revoked", AsyncMock(return_value=False)),
        patch("utils.local_kv.get_redis_client", AsyncMock(return_value=None)),
    ]
    for p in patches:
        p.start()
    try:
        info = await _validate_jwt_token(token, db)
        assert info is not None
        assert info["email"] == "local@example.com"
    finally:
        for p in patches:
            p.stop()


@pytest.mark.asyncio
async def test_validate_jwt_missing_user_id() -> None:
    from utils.auth import _validate_jwt_token

    sec = get_security_settings()
    payload = {
        "email": "a@b.com",
        "type": "access",
        "exp": datetime.now(timezone.utc) + timedelta(hours=1),
        "iat": datetime.now(timezone.utc),
    }
    token = jwt.encode(payload, sec.jwt_config["secret_key"], algorithm=sec.jwt_config["algorithm"])
    assert await _validate_jwt_token(token, AsyncMock()) is None


@pytest.mark.asyncio
async def test_validate_jwt_rejected_by_invalidation_marker() -> None:
    """LocalKV marker fast path rejects pre-invalidation tokens before DB load."""
    from utils.auth import _INVALIDATED_PREFIX, _validate_jwt_token
    from utils.local_kv import get_redis_client, reset_local_kv

    from tests.test_api.conftest import _NullSessionLocal

    sec = get_security_settings()
    uid = uuid.uuid4()
    now_ts = int(datetime.now(timezone.utc).timestamp())
    token = jwt.encode(
        {
            "sub": str(uid),
            "email": "a@b.com",
            "type": "access",
            "iat": now_ts - 100,
            "exp": datetime.now(timezone.utc) + timedelta(hours=1),
            "jti": str(uuid.uuid4()),
        },
        sec.jwt_config["secret_key"],
        algorithm=sec.jwt_config["algorithm"],
    )
    reset_local_kv()
    try:
        redis = await get_redis_client()
        await redis.set(f"{_INVALIDATED_PREFIX}{uid}", str(now_ts + 1000), ex=3600)
        async with _NullSessionLocal() as db:
            assert await _validate_jwt_token(token, db) is None
    finally:
        reset_local_kv()


@pytest.mark.asyncio
async def test_validate_jwt_invalid_uuid() -> None:
    from utils.auth import _validate_jwt_token

    sec = get_security_settings()
    payload = {
        "sub": "not-a-uuid",
        "email": "a@b.com",
        "type": "access",
        "exp": datetime.now(timezone.utc) + timedelta(hours=1),
        "iat": datetime.now(timezone.utc),
        "jti": str(uuid.uuid4()),
    }
    token = jwt.encode(payload, sec.jwt_config["secret_key"], algorithm=sec.jwt_config["algorithm"])
    with patch("utils.auth._is_token_revoked", AsyncMock(return_value=False)):
        assert await _validate_jwt_token(token, AsyncMock()) is None


@pytest.mark.asyncio
async def test_validate_jwt_user_not_found() -> None:
    from utils.auth import _validate_jwt_token

    uid = uuid.uuid4()
    token = create_access_token({"sub": str(uid), "email": "a@b.com"})
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = None
    db = AsyncMock()
    db.execute = AsyncMock(return_value=mock_result)
    with patch("utils.auth._is_token_revoked", AsyncMock(return_value=False)), \
         patch("utils.local_kv.get_redis_client", AsyncMock(return_value=None)):
        assert await _validate_jwt_token(token, db) is None


@pytest.mark.asyncio
async def test_revoke_token_generic_exception() -> None:
    with patch("utils.auth.jwt.decode", side_effect=RuntimeError("decode failed")):
        assert await revoke_token("not-a-real-token") is False


@pytest.mark.asyncio
async def test_is_token_revoked_on_redis_error() -> None:
    from utils.auth import _is_token_revoked

    with patch("utils.local_kv.get_redis_client", AsyncMock(side_effect=RuntimeError("redis fail"))):
        assert await _is_token_revoked("jti-abc") is True


@pytest.mark.asyncio
async def test_validate_jwt_unexpected_error() -> None:
    from utils.auth import _validate_jwt_token

    token = create_access_token({"sub": str(uuid.uuid4()), "email": "a@b.com"})
    db = AsyncMock()
    db.execute = AsyncMock(side_effect=RuntimeError("db down"))
    with patch("utils.auth._is_token_revoked", AsyncMock(return_value=False)), \
         patch("utils.local_kv.get_redis_client", AsyncMock(return_value=None)):
        assert await _validate_jwt_token(token, db) is None


# ---------------------------------------------------------------------------
# Durable (DB-backed) revocation — restart survival (schema v5)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_is_token_revoked_db_row_survives_cache_clear() -> None:
    """Seeded revoked_tokens row still revokes after LocalKV is cleared
    (simulated restart); an unknown jti does not."""
    from sqlalchemy import delete

    from models.database import RevokedToken
    from tests.test_api.conftest import _NullSessionLocal
    from utils.auth import _is_token_revoked
    from utils.local_kv import reset_local_kv

    jti = str(uuid.uuid4())
    async with _NullSessionLocal() as db:
        db.add(
            RevokedToken(
                jti=jti,
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            )
        )
        await db.commit()
    try:
        reset_local_kv()
        with patch("utils.auth.get_session", _null_get_session):
            assert await _is_token_revoked(jti) is True
            assert await _is_token_revoked(str(uuid.uuid4())) is False
    finally:
        async with _NullSessionLocal() as db:
            await db.execute(delete(RevokedToken).where(RevokedToken.jti == jti))
            await db.commit()
        reset_local_kv()


@pytest.mark.asyncio
async def test_revoke_token_persists_row_surviving_cache_clear() -> None:
    """revoke_token writes a durable row: after clearing LocalKV the jti
    is still reported revoked via the DB fallback."""
    import jwt as _jwt

    from sqlalchemy import delete

    from config.settings import get_security_settings as _sec_settings
    from models.database import RevokedToken
    from tests.test_api.conftest import _NullSessionLocal
    from utils.auth import _is_token_revoked
    from utils.local_kv import reset_local_kv

    sec = _sec_settings()
    token = create_access_token({"sub": str(uuid.uuid4()), "email": "a@b.com"})
    jti = _jwt.decode(
        token, sec.jwt_config["secret_key"], algorithms=[sec.jwt_config["algorithm"]]
    )["jti"]
    reset_local_kv()
    try:
        with patch("utils.auth.get_session", _null_get_session):
            assert await revoke_token(token) is True
        async with _NullSessionLocal() as db:
            assert await db.get(RevokedToken, jti) is not None
        reset_local_kv()
        with patch("utils.auth.get_session", _null_get_session):
            assert await _is_token_revoked(jti) is True
    finally:
        async with _NullSessionLocal() as db:
            await db.execute(delete(RevokedToken).where(RevokedToken.jti == jti))
            await db.commit()
        reset_local_kv()


@pytest.mark.asyncio
async def test_invalidate_all_user_tokens_durable_restart_and_same_second() -> None:
    """invalidate_all_user_tokens persists users.tokens_valid_after;
    after a simulated restart (LocalKV cleared) pre-invalidation tokens
    are rejected by the DB check, while same-second and fresh tokens
    still validate."""
    from sqlalchemy import delete, select

    from models.database import User
    from tests.test_api.conftest import _NullSessionLocal
    from utils.auth import _validate_jwt_token
    from utils.local_kv import reset_local_kv

    sec = get_security_settings()
    uid = uuid.uuid4()
    email = f"durable-{uid.hex[:8]}@example.com"

    def _encode(iat: int) -> str:
        return jwt.encode(
            {
                "sub": str(uid),
                "email": email,
                "type": "access",
                "iat": iat,
                "exp": datetime.now(timezone.utc) + timedelta(hours=1),
                "jti": str(uuid.uuid4()),
            },
            sec.jwt_config["secret_key"],
            algorithm=sec.jwt_config["algorithm"],
        )

    async with _NullSessionLocal() as db:
        db.add(
            User(
                id=uid,
                email=email,
                password_hash="hash",
                auth_method="local",
                full_name="Durable User",
                profile_completed=True,
            )
        )
        await db.commit()
    try:
        old_token = _encode(int(datetime.now(timezone.utc).timestamp()) - 10)
        reset_local_kv()
        with patch("utils.auth.get_session", _null_get_session):
            # Sanity: the old token validates before invalidation.
            async with _NullSessionLocal() as db:
                assert await _validate_jwt_token(old_token, db) is not None
            assert await invalidate_all_user_tokens(str(uid)) is True

        async with _NullSessionLocal() as db:
            user = (
                await db.execute(select(User).where(User.id == uid))
            ).scalar_one()
            assert user.tokens_valid_after is not None
            tva = user.tokens_valid_after
            if tva.tzinfo is None:
                tva = tva.replace(tzinfo=timezone.utc)
            tva_ts = int(tva.timestamp())

        # Simulate restart: LocalKV fast paths are gone, DB state remains.
        reset_local_kv()
        with patch("utils.auth.get_session", _null_get_session):
            async with _NullSessionLocal() as db:
                assert await _validate_jwt_token(old_token, db) is None
                same_second = _encode(tva_ts)
                assert await _validate_jwt_token(same_second, db) is not None
                fresh = create_access_token({"sub": str(uid), "email": email})
                assert await _validate_jwt_token(fresh, db) is not None
    finally:
        async with _NullSessionLocal() as db:
            await db.execute(delete(User).where(User.id == uid))
            await db.commit()
        reset_local_kv()


@pytest.mark.asyncio
async def test_db_user_tokens_valid_after_paths() -> None:
    """Invalid UUID short-circuits to None; a valid UUID reads the column."""
    from utils.auth import _db_user_tokens_valid_after

    with pytest.raises(LookupError):
        await _db_user_tokens_valid_after("not-a-uuid")

    expected = datetime.now(timezone.utc)
    session = MagicMock()
    session.execute = AsyncMock(
        return_value=MagicMock(first=MagicMock(return_value=(expected,)))
    )

    @asynccontextmanager
    async def _fake():
        yield session

    with patch("utils.auth.get_session", _fake):
        assert await _db_user_tokens_valid_after(str(uuid.uuid4())) is expected


@pytest.mark.asyncio
async def test_db_user_tokens_valid_after_real_db() -> None:
    """Unmocked: reads users.tokens_valid_after from the real test DB;
    a user row that exists with no invalidation returns None, a missing
    user raises LookupError (WS rejects those tokens)."""
    from sqlalchemy import delete

    from models.database import User
    from tests.test_api.conftest import _NullSessionLocal
    from utils.auth import _db_user_tokens_valid_after

    uid = uuid.uuid4()
    tva = datetime.now(timezone.utc) - timedelta(hours=1)
    async with _NullSessionLocal() as db:
        db.add(
            User(
                id=uid,
                email=f"tva-{uid.hex[:8]}@example.com",
                password_hash="$2b$12$placeholder",
                auth_method="local",
                full_name="TVA Test",
                profile_completed=True,
                tokens_valid_after=tva,
            )
        )
        await db.commit()
    try:
        with patch("utils.auth.get_session", _null_get_session):
            got = await _db_user_tokens_valid_after(str(uid))
            assert got is not None
            got_ts = int(
                (got if got.tzinfo else got.replace(tzinfo=timezone.utc)).timestamp()
            )
            assert got_ts == int(tva.timestamp())
            with pytest.raises(LookupError):
                await _db_user_tokens_valid_after(str(uuid.uuid4()))
    finally:
        async with _NullSessionLocal() as db:
            await db.execute(delete(User).where(User.id == uid))
            await db.commit()


def test_token_predates_valid_after_non_datetime() -> None:
    from utils.auth import _token_predates_valid_after

    # Fail closed: an existing-but-unparseable invalidation point rejects.
    assert _token_predates_valid_after(100, "2026-01-01") is True
    assert _token_predates_valid_after("abc", datetime.now(timezone.utc)) is True
    assert _token_predates_valid_after(100, None) is False
    assert _token_predates_valid_after(None, datetime.now(timezone.utc)) is False
    assert (
        _token_predates_valid_after(
            100, datetime.fromtimestamp(200, tz=timezone.utc)
        )
        is True
    )


@pytest.mark.asyncio
async def test_invalidate_all_user_tokens_invalid_user_id() -> None:
    assert await invalidate_all_user_tokens("not-a-uuid") is False


@pytest.mark.asyncio
async def test_revoke_token_cache_write_failure_still_durable() -> None:
    """A failing LocalKV write is logged but the DB row still revokes."""
    import jwt as _jwt

    from sqlalchemy import delete

    from config.settings import get_security_settings as _sec_settings
    from models.database import RevokedToken
    from tests.test_api.conftest import _NullSessionLocal
    from utils.local_kv import reset_local_kv

    sec = _sec_settings()
    token = create_access_token({"sub": str(uuid.uuid4()), "email": "a@b.com"})
    jti = _jwt.decode(
        token, sec.jwt_config["secret_key"], algorithms=[sec.jwt_config["algorithm"]]
    )["jti"]
    broken_cache = MagicMock()
    broken_cache.setex = AsyncMock(side_effect=RuntimeError("cache down"))
    try:
        with (
            patch("utils.auth.get_session", _null_get_session),
            patch(
                "utils.local_kv.get_redis_client",
                AsyncMock(return_value=broken_cache),
            ),
        ):
            assert await revoke_token(token) is True
        async with _NullSessionLocal() as db:
            assert await db.get(RevokedToken, jti) is not None
    finally:
        async with _NullSessionLocal() as db:
            await db.execute(delete(RevokedToken).where(RevokedToken.jti == jti))
            await db.commit()
        reset_local_kv()
