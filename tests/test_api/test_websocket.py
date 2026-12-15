"""
Tests for api/websocket.py — ConnectionManager, auth, endpoints, broadcasts.
"""

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import jwt
import pytest
from fastapi import WebSocketDisconnect
from starlette.websockets import WebSocketState

from api import websocket as ws_module
from api.websocket import (
    ConnectionManager,
    broadcast_agent_update,
    broadcast_cv_optimization_complete,
    broadcast_cv_optimization_error,
    broadcast_cv_optimization_iteration,
    broadcast_cv_optimization_started,
    broadcast_document_generation_started,
    broadcast_gate_decision,
    broadcast_hiring_outreach_complete,
    broadcast_hiring_outreach_error,
    broadcast_hiring_outreach_started,
    broadcast_interview_prep_complete,
    broadcast_interview_prep_error,
    broadcast_interview_prep_started,
    broadcast_phase_change,
    broadcast_workflow_complete,
    broadcast_workflow_error,
    broadcast_workflow_resumed,
    manager,
    verify_websocket_token,
)
from config.settings import get_security_settings


def _valid_token(user_id: str | None = None, *, jti: str | None = "ws-jti-123") -> str:
    uid = user_id or str(uuid.uuid4())
    sec = get_security_settings()
    payload = {
        "sub": uid,
        "email": f"ws_{uid[:8]}@example.com",
        "exp": datetime.now(timezone.utc) + timedelta(hours=1),
        "iat": datetime.now(timezone.utc).timestamp(),
        "jti": str(uuid.uuid4()),
    }
    if jti is not None:
        payload["jti"] = jti
    return jwt.encode(payload, sec.jwt_config["secret_key"], algorithm=sec.jwt_config["algorithm"])


# ---------------------------------------------------------------------------
# ConnectionManager unit tests
# ---------------------------------------------------------------------------


class TestConnectionManager:
    """ConnectionManager limits, connect/disconnect, send helpers."""

    @pytest.mark.asyncio
    async def test_check_user_connection_limit(self):
        cm = ConnectionManager()
        uid = "user-limit-test"
        for i in range(ws_module.MAX_CONNECTIONS_PER_USER):
            mock_ws = AsyncMock()
            mock_ws.accept = AsyncMock()
            await cm.connect(mock_ws, uid, None)
        allowed, reason = cm._check_connection_limits(uid, None)
        assert allowed is False
        assert "Maximum connections per user" in reason

    @pytest.mark.asyncio
    async def test_check_session_connection_limit(self):
        cm = ConnectionManager()
        uid = "session-limit-user"
        sid = "session-limit-id"
        for _ in range(ws_module.MAX_CONNECTIONS_PER_SESSION):
            mock_ws = AsyncMock()
            mock_ws.accept = AsyncMock()
            await cm.connect(mock_ws, uid, sid)
        allowed, reason = cm._check_connection_limits(uid, sid)
        assert allowed is False
        assert "Maximum connections per session" in reason

    @pytest.mark.asyncio
    async def test_connect_rejects_over_limit(self):
        cm = ConnectionManager()
        uid = "reject-user"
        websockets = []
        for _ in range(ws_module.MAX_CONNECTIONS_PER_USER):
            mock_ws = AsyncMock()
            mock_ws.accept = AsyncMock()
            mock_ws.close = AsyncMock()
            await cm.connect(mock_ws, uid, None)
            websockets.append(mock_ws)

        extra = AsyncMock()
        extra.close = AsyncMock()
        ok = await cm.connect(extra, uid, None)
        assert ok is False
        extra.close.assert_called_once()

    @pytest.mark.asyncio
    async def test_disconnect_unknown_socket_noop(self):
        cm = ConnectionManager()
        cm.disconnect(AsyncMock())  # should not raise

    @pytest.mark.asyncio
    async def test_send_to_user_cleans_dead_connections(self):
        cm = ConnectionManager()
        uid = "send-user"
        live = AsyncMock()
        live.client_state = WebSocketState.CONNECTED
        live.send_json = AsyncMock()
        dead = AsyncMock()
        dead.client_state = WebSocketState.CONNECTED
        dead.send_json = AsyncMock(side_effect=RuntimeError("broken pipe"))

        cm._user_connections[uid] = {(live, None), (dead, None)}
        cm._connection_info[live] = (uid, None)
        cm._connection_info[dead] = (uid, None)

        await cm.send_to_user(uid, {"type": "test"})
        live.send_json.assert_called_once()
        assert dead not in cm._connection_info

    @pytest.mark.asyncio
    async def test_send_to_session_cleans_dead_connections(self):
        cm = ConnectionManager()
        sid = "sess-send"
        live = AsyncMock()
        live.client_state = WebSocketState.CONNECTED
        live.send_json = AsyncMock()
        dead = AsyncMock()
        dead.client_state = WebSocketState.CONNECTED
        dead.send_json = AsyncMock(side_effect=RuntimeError("broken"))

        cm._session_connections[sid] = {live, dead}
        cm._connection_info[live] = ("u1", sid)
        cm._connection_info[dead] = ("u1", sid)

        await cm.send_to_session(sid, {"type": "test"})
        assert dead not in cm._connection_info

    def test_get_connection_count(self):
        stats = manager.get_connection_count()
        assert {"total_users", "total_connections", "total_sessions"} <= set(stats.keys())


# ---------------------------------------------------------------------------
# verify_websocket_token
# ---------------------------------------------------------------------------


class TestVerifyWebsocketToken:
    """JWT verification including revocation checks."""

    @pytest.mark.asyncio
    async def test_valid_token_returns_payload(self):
        uid = str(uuid.uuid4())
        token = _valid_token(uid)
        with (
            patch("utils.auth._is_token_revoked", AsyncMock(return_value=False)),
            patch("utils.local_kv.get_redis_client", AsyncMock(return_value=None)),
            patch("utils.auth._db_user_tokens_valid_after", AsyncMock(return_value=None)),
        ):
            payload = await verify_websocket_token(token)
        assert payload is not None
        assert payload["sub"] == uid

    @pytest.mark.asyncio
    async def test_expired_token_returns_none(self):
        sec = get_security_settings()
        expired = jwt.encode(
            {"sub": "u1", "exp": datetime.now(timezone.utc) - timedelta(hours=1)},
            sec.jwt_config["secret_key"],
            algorithm=sec.jwt_config["algorithm"],
        )
        assert await verify_websocket_token(expired) is None

    @pytest.mark.asyncio
    async def test_revoked_jti_returns_none(self):
        token = _valid_token()
        with patch("utils.auth._is_token_revoked", AsyncMock(return_value=True)):
            assert await verify_websocket_token(token) is None


    @pytest.mark.asyncio
    async def test_user_invalidation_timestamp_rejects_token(self):
        uid = str(uuid.uuid4())
        token = _valid_token(uid)
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value=str(datetime.now(timezone.utc).timestamp() + 100))
        with (
            patch("utils.auth._is_token_revoked", AsyncMock(return_value=False)),
            patch("utils.local_kv.get_redis_client", AsyncMock(return_value=mock_redis)),
        ):
            assert await verify_websocket_token(token) is None

    @pytest.mark.asyncio
    async def test_db_invalidation_timestamp_rejects_token_on_cache_miss(self):
        # LocalKV marker lost (e.g. restart): the durable
        # users.tokens_valid_after fallback must still reject.
        uid = str(uuid.uuid4())
        token = _valid_token(uid)
        future = datetime.now(timezone.utc) + timedelta(seconds=100)
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value=None)
        with (
            patch("utils.auth._is_token_revoked", AsyncMock(return_value=False)),
            patch("utils.local_kv.get_redis_client", AsyncMock(return_value=mock_redis)),
            patch(
                "utils.auth._db_user_tokens_valid_after",
                AsyncMock(return_value=future),
            ),
        ):
            assert await verify_websocket_token(token) is None

    @pytest.mark.asyncio
    async def test_db_invalidation_same_second_token_accepted(self):
        # iat in the same whole second as tokens_valid_after survives
        # (strict < on int seconds).
        uid = str(uuid.uuid4())
        token = _valid_token(uid)
        sec = get_security_settings()
        iat = jwt.decode(
            token,
            sec.jwt_config["secret_key"],
            algorithms=[sec.jwt_config["algorithm"]],
        )["iat"]
        # Pin the invalidation point to the token's exact iat second.
        same_second = datetime.fromtimestamp(int(iat), tz=timezone.utc)
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value=None)
        with (
            patch("utils.auth._is_token_revoked", AsyncMock(return_value=False)),
            patch("utils.local_kv.get_redis_client", AsyncMock(return_value=mock_redis)),
            patch(
                "utils.auth._db_user_tokens_valid_after",
                AsyncMock(return_value=same_second),
            ),
        ):
            payload = await verify_websocket_token(token)
        assert payload is not None

    @pytest.mark.asyncio
    async def test_db_missing_user_rejects_token(self):
        # Parity with HTTP: a validly-signed token whose user does not
        # exist (deleted account) must not hold a WS connection.
        uid = str(uuid.uuid4())
        token = _valid_token(uid)
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value=None)
        with (
            patch("utils.auth._is_token_revoked", AsyncMock(return_value=False)),
            patch("utils.local_kv.get_redis_client", AsyncMock(return_value=mock_redis)),
            patch(
                "utils.auth._db_user_tokens_valid_after",
                AsyncMock(side_effect=LookupError("user not found")),
            ),
        ):
            assert await verify_websocket_token(token) is None

    @pytest.mark.asyncio
    async def test_db_invalidation_check_fails_closed_on_error(self):
        uid = str(uuid.uuid4())
        token = _valid_token(uid)
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value=None)
        with (
            patch("utils.auth._is_token_revoked", AsyncMock(return_value=False)),
            patch("utils.local_kv.get_redis_client", AsyncMock(return_value=mock_redis)),
            patch(
                "utils.auth._db_user_tokens_valid_after",
                AsyncMock(side_effect=RuntimeError("db down")),
            ),
        ):
            assert await verify_websocket_token(token) is None


# ---------------------------------------------------------------------------
# WebSocket endpoints (httpx websocket_connect)
# ---------------------------------------------------------------------------


class TestWebSocketEndpoints:
    """WS handlers invoked directly with mock WebSocket objects."""

    @pytest.mark.asyncio
    async def test_user_updates_connect_and_ping_pong(self):
        mock_ws = AsyncMock()
        mock_ws.accept = AsyncMock()
        mock_ws.send_json = AsyncMock()
        mock_ws.receive_text = AsyncMock(
            side_effect=['{"type": "ping"}', WebSocketDisconnect()]
        )
        mock_ws.client_state = WebSocketState.CONNECTED
        mock_ws.close = AsyncMock()

        with (
            patch("api.websocket.verify_websocket_token", AsyncMock(return_value={"sub": "ws-user"})),
            patch.object(manager, "connect", AsyncMock(return_value=True)),
            patch.object(manager, "disconnect") as disconnect,
        ):
            await ws_module.user_updates(mock_ws, token="valid")

        assert mock_ws.send_json.await_count >= 2
        first_call = mock_ws.send_json.await_args_list[0].args[0]
        assert first_call["type"] == "connected"
        disconnect.assert_called_once_with(mock_ws)

    @pytest.mark.asyncio
    async def test_workflow_updates_oversized_message_closes(self):
        mock_ws = AsyncMock()
        mock_ws.accept = AsyncMock()
        mock_ws.send_json = AsyncMock()
        mock_ws.close = AsyncMock()
        oversized = "x" * (ws_module._WS_MAX_MESSAGE_BYTES + 1)
        mock_ws.receive_text = AsyncMock(return_value=oversized)

        with (
            patch("api.websocket.verify_websocket_token", AsyncMock(return_value={"sub": "ws-user"})),
            patch("api.websocket._user_owns_session", AsyncMock(return_value=True)),
            patch.object(manager, "connect", AsyncMock(return_value=True)),
            patch.object(manager, "disconnect"),
        ):
            await ws_module.workflow_updates(mock_ws, session_id=str(uuid.uuid4()), token="valid")

        mock_ws.close.assert_called()
        close_code = mock_ws.close.await_args.kwargs.get("code") or mock_ws.close.await_args[1].get("code")
        assert close_code == ws_module.status.WS_1009_MESSAGE_TOO_BIG

    @pytest.mark.asyncio
    async def test_workflow_updates_invalid_token_closes(self):
        mock_ws = AsyncMock()
        mock_ws.close = AsyncMock()
        with patch("api.websocket.verify_websocket_token", AsyncMock(return_value=None)):
            await ws_module.workflow_updates(mock_ws, session_id=str(uuid.uuid4()), token="bad")
        mock_ws.close.assert_called_once()

    @pytest.mark.asyncio
    async def test_workflow_updates_missing_user_id_closes(self):
        mock_ws = AsyncMock()
        mock_ws.close = AsyncMock()
        with patch("api.websocket.verify_websocket_token", AsyncMock(return_value={"email": "x@y.com"})):
            await ws_module.workflow_updates(mock_ws, session_id=str(uuid.uuid4()), token="valid")
        mock_ws.close.assert_called_once()

    @pytest.mark.asyncio
    async def test_ws_stats_requires_auth(self, api_client):
        resp = await api_client.get("/api/v1/ws/stats")
        assert resp.status_code in (401, 403)


    @pytest.mark.asyncio
    async def test_ws_stats_authenticated(self, api_client):
        from main import app
        from utils.auth import get_current_user

        uid = str(uuid.uuid4())
        admin_user = {
            "id": uid,
            "email": f"admin_{uid[:8]}@example.com",
            "full_name": "Admin",
            "auth_method": "local",
            "profile_completed": True,
            }

        async def _admin():
            return admin_user

        app.dependency_overrides[get_current_user] = _admin
        try:
            resp = await api_client.get("/api/v1/ws/stats")
        finally:
            app.dependency_overrides.pop(get_current_user, None)
        assert resp.status_code == 200
        assert "total_connections" in resp.json()

    @pytest.mark.asyncio
    async def test_workflow_updates_foreign_session_closes(self):
        # Regression: subscribing to another user's session must be refused
        # before connect, even with a valid token.
        mock_ws = AsyncMock()
        mock_ws.close = AsyncMock()
        connect_mock = AsyncMock(return_value=True)
        with (
            patch("api.websocket.verify_websocket_token", AsyncMock(return_value={"sub": str(uuid.uuid4())})),
            patch("api.websocket._user_owns_session", AsyncMock(return_value=False)),
            patch.object(manager, "connect", connect_mock),
        ):
            await ws_module.workflow_updates(mock_ws, session_id=str(uuid.uuid4()), token="valid")
        mock_ws.close.assert_called_once()
        close_code = mock_ws.close.await_args.kwargs.get("code") or mock_ws.close.await_args[1].get("code")
        assert close_code == ws_module.status.WS_1008_POLICY_VIOLATION
        connect_mock.assert_not_called()


# ---------------------------------------------------------------------------
# Broadcast helpers
# ---------------------------------------------------------------------------


class TestBroadcastHelpers:
    """All broadcast_* functions delegate to manager."""

    @pytest.mark.asyncio
    async def test_all_broadcast_functions(self):
        uid = str(uuid.uuid4())
        sid = str(uuid.uuid4())
        with (
            patch.object(manager, "send_to_user_and_session", AsyncMock()) as both,
        ):
            await broadcast_agent_update(uid, sid, "job_analyzer", "running", "Working")
            await broadcast_phase_change(uid, sid, "analysis", 25)
            await broadcast_workflow_complete(uid, sid, {"ok": True})
            await broadcast_workflow_error(uid, sid, "failed", "job_analyzer")
            await broadcast_gate_decision(uid, sid, 0.8, "Strong match")
            await broadcast_workflow_resumed(uid, sid)
            await broadcast_document_generation_started(uid, sid)
            await broadcast_interview_prep_started(uid, sid)
            await broadcast_interview_prep_complete(uid, sid)
            await broadcast_interview_prep_error(uid, sid, "oops")
            await broadcast_cv_optimization_started(uid, sid)
            await broadcast_cv_optimization_iteration(uid, sid, 1, 7.5, [], [], [])
            await broadcast_cv_optimization_complete(uid, sid, 8.0, "score_threshold", 3)
            await broadcast_cv_optimization_error(uid, sid, "quota")
            await broadcast_hiring_outreach_started(uid, sid)
            await broadcast_hiring_outreach_complete(uid, sid)
            await broadcast_hiring_outreach_error(uid, sid, "failed")

        assert both.await_count == 17
        first_payload = both.await_args_list[0].args[2]
        assert first_payload["type"] == "agent_update"

    @pytest.mark.asyncio
    async def test_send_to_user_and_session_dedupes_socket(self):
        # A session-scoped socket sits in both maps; it must receive each
        # broadcast exactly once.
        cm = ConnectionManager()
        mock_ws = AsyncMock()
        mock_ws.accept = AsyncMock()
        mock_ws.send_json = AsyncMock()
        mock_ws.client_state = WebSocketState.CONNECTED
        uid = "dedupe-user"
        sid = "dedupe-session"
        await cm.connect(mock_ws, uid, sid)
        await cm.send_to_user_and_session(uid, sid, {"type": "test"})
        assert mock_ws.send_json.await_count == 1


class TestConnectionManagerExtended:
    """Additional ConnectionManager branches."""

    @pytest.mark.asyncio
    async def test_disconnect_cleans_empty_user_and_session_buckets(self):
        cm = ConnectionManager()
        uid = "disconnect-cleanup-user"
        sid = "disconnect-cleanup-session"
        mock_ws = AsyncMock()
        mock_ws.accept = AsyncMock()
        await cm.connect(mock_ws, uid, sid)
        cm.disconnect(mock_ws)
        assert uid not in cm._user_connections
        assert sid not in cm._session_connections
        assert mock_ws not in cm._connection_info

    @pytest.mark.asyncio
    async def test_send_to_user_no_connections_is_noop(self):
        cm = ConnectionManager()
        await cm.send_to_user("nobody-here", {"type": "test"})

    @pytest.mark.asyncio
    async def test_send_to_session_no_connections_is_noop(self):
        cm = ConnectionManager()
        await cm.send_to_session("no-session", {"type": "test"})


class TestVerifyWebsocketTokenExtended:
    """Additional JWT verification branches."""

    @pytest.mark.asyncio
    async def test_invalid_token_signature_returns_none(self):
        bad = "not.a.valid.jwt.token"
        assert await verify_websocket_token(bad) is None

    @pytest.mark.asyncio
    async def test_redis_invalidation_check_fails_closed_on_error(self):
        # Cache errors must reject the token (fail closed), matching HTTP auth.
        uid = str(uuid.uuid4())
        token = _valid_token(uid)
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(side_effect=RuntimeError("redis down"))
        with (
            patch("utils.auth._is_token_revoked", AsyncMock(return_value=False)),
            patch("utils.local_kv.get_redis_client", AsyncMock(return_value=mock_redis)),
        ):
            payload = await verify_websocket_token(token)
        assert payload is None

    @pytest.mark.asyncio
    async def test_token_with_wrong_type_rejected(self):
        # Mirror of the HTTP validator: a password_reset token must not
        # authenticate a WebSocket even though its signature is valid.
        uid = str(uuid.uuid4())
        sec = get_security_settings()
        payload = {
            "sub": uid,
            "email": "reset@example.com",
            "type": "password_reset",
            "exp": datetime.now(timezone.utc) + timedelta(hours=1),
            "iat": datetime.now(timezone.utc).timestamp(),
            "jti": "ws-reset-jti",
        }
        token = jwt.encode(payload, sec.jwt_config["secret_key"], algorithm=sec.jwt_config["algorithm"])
        with patch("utils.auth._is_token_revoked", AsyncMock(return_value=False)):
            assert await verify_websocket_token(token) is None


class TestWebSocketHandlersExtended:
    """Workflow/user handler message loops."""

    @pytest.mark.asyncio
    async def test_workflow_updates_ping_pong_and_invalid_json(self):
        mock_ws = AsyncMock()
        mock_ws.accept = AsyncMock()
        mock_ws.send_json = AsyncMock()
        mock_ws.close = AsyncMock()
        mock_ws.receive_text = AsyncMock(
            side_effect=['{"type": "ping"}', "not-json", WebSocketDisconnect()]
        )
        mock_ws.client_state = WebSocketState.CONNECTED

        with (
            patch("api.websocket.verify_websocket_token", AsyncMock(return_value={"sub": "ws-user"})),
            patch("api.websocket._user_owns_session", AsyncMock(return_value=True)),
            patch.object(manager, "connect", AsyncMock(return_value=True)),
            patch.object(manager, "disconnect"),
        ):
            await ws_module.workflow_updates(mock_ws, session_id=str(uuid.uuid4()), token="valid")

        pong_calls = [
            c.args[0] for c in mock_ws.send_json.await_args_list if c.args[0].get("type") == "pong"
        ]
        assert pong_calls
        mock_ws.close.assert_called()

    @pytest.mark.asyncio
    async def test_user_updates_oversized_message_closes(self):
        mock_ws = AsyncMock()
        mock_ws.accept = AsyncMock()
        mock_ws.send_json = AsyncMock()
        mock_ws.close = AsyncMock()
        oversized = "x" * (ws_module._WS_MAX_MESSAGE_BYTES + 1)
        mock_ws.receive_text = AsyncMock(return_value=oversized)

        with (
            patch("api.websocket.verify_websocket_token", AsyncMock(return_value={"sub": "ws-user"})),
            patch.object(manager, "connect", AsyncMock(return_value=True)),
            patch.object(manager, "disconnect"),
        ):
            await ws_module.user_updates(mock_ws, token="valid")

        mock_ws.close.assert_called()

    @pytest.mark.asyncio
    async def test_workflow_updates_connection_limit_rejected(self):
        mock_ws = AsyncMock()
        mock_ws.close = AsyncMock()
        with (
            patch("api.websocket.verify_websocket_token", AsyncMock(return_value={"sub": "ws-user"})),
            patch("api.websocket._user_owns_session", AsyncMock(return_value=True)),
            patch.object(manager, "connect", AsyncMock(return_value=False)),
        ):
            await ws_module.workflow_updates(mock_ws, session_id=str(uuid.uuid4()), token="valid")
        mock_ws.close.assert_not_called()

    @pytest.mark.asyncio
    async def test_user_updates_missing_user_id_closes(self):
        mock_ws = AsyncMock()
        mock_ws.close = AsyncMock()
        with patch("api.websocket.verify_websocket_token", AsyncMock(return_value={"email": "x@y.com"})):
            await ws_module.user_updates(mock_ws, token="valid")
        mock_ws.close.assert_called_once()


class TestWebSocketExceptionHandling:
    """Unexpected errors inside message loops."""

    @pytest.mark.asyncio
    async def test_workflow_updates_reports_unexpected_exception(self):
        mock_ws = AsyncMock()
        mock_ws.accept = AsyncMock()
        mock_ws.send_json = AsyncMock()
        mock_ws.receive_text = AsyncMock(side_effect=RuntimeError("loop broke"))
        mock_ws.client_state = WebSocketState.CONNECTED

        with (
            patch("api.websocket.verify_websocket_token", AsyncMock(return_value={"sub": "ws-user"})),
            patch("api.websocket._user_owns_session", AsyncMock(return_value=True)),
            patch.object(manager, "connect", AsyncMock(return_value=True)),
            patch.object(manager, "disconnect") as disconnect,
        ):
            await ws_module.workflow_updates(mock_ws, session_id=str(uuid.uuid4()), token="valid")

        disconnect.assert_called_once_with(mock_ws)

    @pytest.mark.asyncio
    async def test_user_updates_ping_pong(self):
        mock_ws = AsyncMock()
        mock_ws.accept = AsyncMock()
        mock_ws.send_json = AsyncMock()
        mock_ws.receive_text = AsyncMock(
            side_effect=['{"type": "ping"}', WebSocketDisconnect()]
        )
        mock_ws.client_state = WebSocketState.CONNECTED

        with (
            patch("api.websocket.verify_websocket_token", AsyncMock(return_value={"sub": "ws-user"})),
            patch.object(manager, "connect", AsyncMock(return_value=True)),
            patch.object(manager, "disconnect"),
        ):
            await ws_module.user_updates(mock_ws, token="valid")

        pong = [c.args[0] for c in mock_ws.send_json.await_args_list if c.args[0].get("type") == "pong"]
        assert pong


# ---------------------------------------------------------------------------
# Broadcast helpers + remaining branches (coverage)
# ---------------------------------------------------------------------------


class TestMockInterviewBroadcasts:
    @pytest.mark.asyncio
    async def test_all_mock_interview_broadcasts(self):
        from api.websocket import (
            broadcast_mock_interview_complete,
            broadcast_mock_interview_error,
            broadcast_mock_interview_started,
            broadcast_mock_interview_speak_delta,
            broadcast_mock_interview_thinking,
            broadcast_mock_interview_turn_scored,
            broadcast_mock_interview_utterance,
        )

        with patch.object(
            manager, "send_to_user_and_session", AsyncMock()
        ) as send:
            await broadcast_mock_interview_started("u1", "s1")
            await broadcast_mock_interview_thinking("u1", "s1")
            await broadcast_mock_interview_speak_delta(
                "u1", "s1", delta="hel", run_id="r1"
            )
            await broadcast_mock_interview_utterance(
                "u1", "s1", speak="Hello there", turn_idx=2, run_id="r1"
            )
            await broadcast_mock_interview_turn_scored(
                "u1", "s1", turn_idx=2, scores={"clarity": 4}, run_id="r1", tip="Be specific"
            )
            await broadcast_mock_interview_complete(
                "u1", "s1", debrief={"score": 8}, run_id="r1"
            )
            await broadcast_mock_interview_error("u1", "s1", "boom")

        payloads = [c.args[2] for c in send.await_args_list]
        types = [p["type"] for p in payloads]
        assert types == [
            "mock_interview_started",
            "mock_interview_thinking",
            "mock_interview_speak_delta",
            "mock_interview_utterance",
            "mock_interview_turn_scored",
            "mock_interview_complete",
            "mock_interview_error",
        ]
        assert payloads[2]["data"] == {"delta": "hel", "run_id": "r1"}
        assert payloads[3]["data"]["turn_idx"] == 2
        assert payloads[4]["data"]["tip"] == "Be specific"
        assert payloads[5]["data"]["debrief"] == {"score": 8}
        assert payloads[6]["data"] == {"error": "boom"}
        assert all(p["session_id"] == "s1" for p in payloads)


class TestVerifyWebSocketTokenPat:
    @pytest.mark.asyncio
    async def test_pat_token_authenticated(self):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def _fake_session():
            yield AsyncMock()

        with (
            patch("utils.database.get_session", _fake_session),
            patch(
                "utils.personal_access_tokens.authenticate_pat",
                AsyncMock(return_value={"id": "pat-user", "email": "p@example.com"}),
            ),
        ):
            payload = await verify_websocket_token("rm_pat_whatever123")
        assert payload == {"sub": "pat-user", "email": "p@example.com"}

    @pytest.mark.asyncio
    async def test_pat_token_rejected(self):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def _fake_session():
            yield AsyncMock()

        with (
            patch("utils.database.get_session", _fake_session),
            patch(
                "utils.personal_access_tokens.authenticate_pat",
                AsyncMock(return_value=None),
            ),
        ):
            assert await verify_websocket_token("rm_pat_bad") is None


class TestUserOwnsSession:
    @pytest.mark.asyncio
    async def test_malformed_user_id_fails_closed(self):
        from api.websocket import _user_owns_session

        assert await _user_owns_session("not-a-uuid", "sess-1") is False

    @pytest.mark.asyncio
    async def test_owner_match_and_mismatch(self):
        from contextlib import asynccontextmanager

        from api.websocket import _user_owns_session

        uid = uuid.uuid4()

        def _session_factory(owner):
            @asynccontextmanager
            async def _fake():
                db = AsyncMock()
                result = AsyncMock()
                result.scalar_one_or_none = MagicMock(return_value=owner)
                db.execute = AsyncMock(return_value=result)
                yield db

            return _fake

        with patch("api.websocket.get_session", _session_factory(uid)):
            assert await _user_owns_session(str(uid), "sess-1") is True
        with patch("api.websocket.get_session", _session_factory(uuid.uuid4())):
            assert await _user_owns_session(str(uid), "sess-1") is False
        with patch("api.websocket.get_session", _session_factory(None)):
            assert await _user_owns_session(str(uid), "sess-1") is False

    @pytest.mark.asyncio
    async def test_db_error_fails_closed(self):
        from contextlib import asynccontextmanager

        from api.websocket import _user_owns_session

        @asynccontextmanager
        async def _boom():
            raise RuntimeError("db down")
            yield  # pragma: no cover

        with patch("api.websocket.get_session", _boom):
            assert await _user_owns_session(str(uuid.uuid4()), "sess-1") is False


class TestConnectionManagerBranches:
    @pytest.mark.asyncio
    async def test_send_to_user_and_session_cleans_dead_connections(self):
        cm = ConnectionManager()
        ok_ws = AsyncMock()
        ok_ws.client_state = WebSocketState.CONNECTED
        ok_ws.send_json = AsyncMock()
        dead_ws = AsyncMock()
        dead_ws.client_state = WebSocketState.CONNECTED
        dead_ws.send_json = AsyncMock(side_effect=RuntimeError("closed"))
        cm._user_connections["u1"] = {(ok_ws, None), (dead_ws, None)}
        cm._connection_info[ok_ws] = ("u1", None)
        cm._connection_info[dead_ws] = ("u1", None)

        await cm.send_to_user_and_session("u1", "no-such-session", {"type": "x"})

        ok_ws.send_json.assert_awaited_once()
        assert dead_ws not in cm._connection_info

    def test_get_connection_count(self):
        cm = ConnectionManager()
        cm._user_connections["u1"] = {(AsyncMock(), None)}
        cm._connection_info[AsyncMock()] = ("u1", None)
        cm._session_connections["s1"] = {AsyncMock()}
        counts = cm.get_connection_count()
        assert counts == {
            "total_users": 1,
            "total_connections": 1,
            "total_sessions": 1,
        }

    @pytest.mark.asyncio
    async def test_user_updates_unexpected_error_disconnects(self):
        mock_ws = AsyncMock()
        mock_ws.accept = AsyncMock()
        mock_ws.send_json = AsyncMock()
        mock_ws.receive_text = AsyncMock(side_effect=RuntimeError("socket exploded"))
        mock_ws.client_state = WebSocketState.CONNECTED
        mock_ws.close = AsyncMock()

        with (
            patch("api.websocket.verify_websocket_token", AsyncMock(return_value={"sub": "ws-user"})),
            patch.object(manager, "connect", AsyncMock(return_value=True)),
            patch.object(manager, "disconnect") as disconnect,
        ):
            await ws_module.user_updates(mock_ws, token="valid")

        disconnect.assert_called_once_with(mock_ws)


class TestTerminalReplay:
    """Late WS subscribers must receive the terminal event (no hang)."""

    async def _seed_session(self, status: str, **extra) -> str:
        from models.database import WorkflowSession, WorkflowStatusEnum
        from tests.test_api.conftest import _NullSessionLocal

        sid = str(uuid.uuid4())
        async with _NullSessionLocal() as db:
            db.add(
                WorkflowSession(
                    session_id=sid,
                    user_id=uuid.uuid4(),
                    workflow_status=WorkflowStatusEnum(status),
                    job_input_data={"job_text": "x" * 60},
                    user_data={},
                    **extra,
                )
            )
            await db.commit()
        return sid

    @pytest.mark.asyncio
    async def test_failed_session_replays_workflow_error(self) -> None:
        from contextlib import asynccontextmanager

        from tests.test_api.conftest import _NullSessionLocal

        sid = await self._seed_session(
            "failed",
            error_messages=["The Gemini API key was rejected."],
            agent_status={"job_analyzer": "failed"},
        )

        @asynccontextmanager
        async def _sess():
            async with _NullSessionLocal() as db:
                yield db

        with patch("api.websocket.get_session", _sess):
            payload = await ws_module._fetch_terminal_replay(sid)
        assert payload is not None
        assert payload["type"] == "workflow_error"
        assert "rejected" in payload["data"]["error"]
        assert payload["data"]["failed_agent"] == "job_analyzer"

    @pytest.mark.asyncio
    async def test_completed_session_replays_workflow_complete(self) -> None:
        from contextlib import asynccontextmanager

        from tests.test_api.conftest import _NullSessionLocal

        sid = await self._seed_session("completed")

        @asynccontextmanager
        async def _sess():
            async with _NullSessionLocal() as db:
                yield db

        with patch("api.websocket.get_session", _sess):
            payload = await ws_module._fetch_terminal_replay(sid)
        assert payload is not None
        assert payload["type"] == "workflow_complete"

    @pytest.mark.asyncio
    async def test_in_progress_session_has_no_replay(self) -> None:
        from contextlib import asynccontextmanager

        from tests.test_api.conftest import _NullSessionLocal

        sid = await self._seed_session("in_progress")

        @asynccontextmanager
        async def _sess():
            async with _NullSessionLocal() as db:
                yield db

        with patch("api.websocket.get_session", _sess):
            assert await ws_module._fetch_terminal_replay(sid) is None
