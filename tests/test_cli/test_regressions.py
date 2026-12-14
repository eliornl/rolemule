"""Regression tests for CLI audit fixes (silent output, PAT refresh, 409-wait,
tool payload validation, TTY/scripting, corrupt-file tolerance, uploads).

Each test pins a bug found by auditing the CLI against the live API.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest

from cli.config import load_config
from rolemule_client.client import RoleMuleClient
from rolemule_client.errors import ApiClientError, ExitCode
from tests.test_cli.helpers import build_mock_client


def _real_client(handler, token: str = "jwt-token") -> RoleMuleClient:
    """RoleMuleClient whose httpx.Client is backed by a MockTransport."""
    client = RoleMuleClient("http://testserver", access_token=token)
    transport = httpx.MockTransport(handler)
    real = httpx.Client

    def _factory(**kwargs):
        kwargs.pop("timeout", None)
        return real(transport=transport, **kwargs)

    client._test_factory = _factory  # type: ignore[attr-defined]
    return client


def _run_with_client(client: RoleMuleClient, fn, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("rolemule_client.client.httpx.Client", client._test_factory)  # type: ignore[attr-defined]
    return fn()


# --- PAT tokens must never trigger a refresh -------------------------------


def test_pat_401_does_not_attempt_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return httpx.Response(401, json={"error_code": "AUTH_1001", "message": "expired"})

    client = _real_client(handler, token="rm_pat_secret")
    with pytest.raises(ApiClientError) as exc:
        _run_with_client(client, lambda: client.get_json("/api/v1/profile/status"), monkeypatch)
    assert exc.value.status_code == 401
    assert paths == ["/api/v1/profile/status"]  # no /auth/refresh call


def test_jwt_401_still_refreshes(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/auth/refresh"):
            return httpx.Response(200, json={"access_token": "jwt-new"})
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(401, json={"error_code": "AUTH_1002", "message": "expired"})
        return httpx.Response(200, json={"ok": True})

    client = _real_client(handler, token="jwt-old")
    result = _run_with_client(client, lambda: client.get_json("/x"), monkeypatch)
    assert result == {"ok": True}
    assert client.access_token == "jwt-new"


def test_refresh_token_rejects_pat_without_network() -> None:
    client = RoleMuleClient("http://testserver", access_token="rm_pat_secret")
    with pytest.raises(ApiClientError) as exc:
        client.refresh_token()
    assert exc.value.exit_code == int(ExitCode.AUTH_OR_PROFILE)


def test_invalid_base_url_is_clean_api_error() -> None:
    client = RoleMuleClient("not-a-url")
    with pytest.raises(ApiClientError) as exc:
        client.health()
    assert exc.value.status_code == 0


def test_multipart_body_replayed_after_refresh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    job = tmp_path / "job.txt"
    job.write_text("x" * 500, encoding="utf-8")
    bodies: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(request.content)
        if request.url.path.endswith("/auth/refresh"):
            return httpx.Response(200, json={"access_token": "jwt-new"})
        if len(bodies) == 1:
            return httpx.Response(401, json={"error_code": "AUTH_1002", "message": "expired"})
        return httpx.Response(200, json={"ok": True})

    client = _real_client(handler)
    result = _run_with_client(
        client, lambda: client.post_multipart("/api/v1/workflow/start", "job_file", str(job)), monkeypatch
    )
    assert result == {"ok": True}
    # Upload + retry carry identical payload (multipart boundaries are random).
    def _payload(body: bytes) -> bytes:
        lines = [ln for ln in body.split(b"\r\n") if not ln.startswith(b"--")]
        return b"\r\n".join(lines)

    assert _payload(bodies[0]) == _payload(bodies[2])


# --- Human mode must never be silent ----------------------------------------


def test_profile_status_human_mode_prints(invoke, write_credentials) -> None:
    write_credentials()
    mock_client = build_mock_client()
    with patch("cli.commands.profile.require_client", return_value=mock_client):
        result = invoke("profile", "status")
    assert result.exit_code == 0
    assert "profile_completed" in result.output


def test_workflow_status_human_mode_prints(invoke, write_credentials) -> None:
    write_credentials()
    mock_client = build_mock_client()
    with patch("cli.commands.workflow.require_client", return_value=mock_client):
        result = invoke("workflow", "status", "sess-1")
    assert result.exit_code == 0
    assert "completed" in result.output


# --- Corrupt local files must not crash every command -----------------------


def test_version_survives_corrupt_credentials(invoke, rolemule_home: Path) -> None:
    (rolemule_home / "credentials.json").write_text("{not json", encoding="utf-8")
    result = invoke("version")
    assert result.exit_code == 0


def test_version_survives_corrupt_config(invoke, rolemule_home: Path) -> None:
    (rolemule_home / "config.toml").write_text("invalid [[[", encoding="utf-8")
    result = invoke("version")
    assert result.exit_code == 0
    assert load_config().base_url == "http://localhost:8000"


# --- API-key commands: --api-key flag must work without a TTY ---------------


def test_api_key_set_with_flag_needs_no_tty(invoke, write_credentials) -> None:
    write_credentials()
    mock_client = build_mock_client()
    with patch("cli.commands.profile.require_client", return_value=mock_client):
        result = invoke("profile", "api-key", "set", "--provider", "gemini", "--api-key", "sk-test-key-value")
    assert result.exit_code == 0, result.output
    mock_client.profile.api_key_set.assert_called_once_with("sk-test-key-value", provider="gemini")


def test_api_key_validate_blank_rejected(invoke, write_credentials) -> None:
    write_credentials()
    mock_client = build_mock_client()
    with patch("cli.commands.profile.require_client", return_value=mock_client):
        result = invoke("profile", "api-key", "validate", "--api-key", "   ")
    assert result.exit_code == int(ExitCode.ERROR)
    mock_client.profile.api_key_validate.assert_not_called()


def test_api_key_bad_provider_rejected(invoke, write_credentials) -> None:
    write_credentials()
    result = invoke("profile", "api-key", "set", "--provider", "bogus", "--api-key", "sk-test-key-value")
    assert result.exit_code == int(ExitCode.ERROR)


# --- Tools: server-required fields cannot be skipped ------------------------


def test_thank_you_application_id_alone_rejected(invoke, write_credentials) -> None:
    write_credentials()
    mock_client = build_mock_client()
    with patch("cli.commands.tools.require_client", return_value=mock_client):
        result = invoke("tools", "thank-you", "--application-id", "app-1")
    assert result.exit_code != 0
    mock_client.tools.thank_you.assert_not_called()


def test_thank_you_application_id_with_interviewer_ok(invoke, write_credentials) -> None:
    write_credentials()
    mock_client = build_mock_client()
    with patch("cli.commands.tools.require_client", return_value=mock_client):
        result = invoke(
            "tools", "thank-you",
            "--application-id", "app-1",
            "--interviewer", "Jane", "--interview-type", "video",
        )
    assert result.exit_code == 0, result.output
    payload = mock_client.tools.thank_you.call_args.args[0]
    assert payload["application_id"] == "app-1"
    assert payload["interviewer_name"] == "Jane"


def test_followup_stages_human_uses_server_shape(invoke, write_credentials) -> None:
    # Server returns {id, name, description}; human output must use those.
    write_credentials()
    mock_client = build_mock_client()
    mock_client.tools.followup_stages.return_value = {
        "stages": [{"id": "after_interview", "name": "After Interview", "description": "Post-interview"}]
    }
    with patch("cli.commands.tools.require_client", return_value=mock_client):
        result = invoke("tools", "followup-stages")
    assert result.exit_code == 0, result.output
    assert "after_interview" in result.output
    assert "After Interview" in result.output
    assert "?:" not in result.output


def test_followup_missing_stage_rejected(invoke, write_credentials) -> None:
    write_credentials()
    mock_client = build_mock_client()
    with patch("cli.commands.tools.require_client", return_value=mock_client):
        result = invoke("tools", "followup", "--company", "Acme", "--title", "Eng")
    assert result.exit_code != 0
    mock_client.tools.followup.assert_not_called()


# --- Bad input files are clean CLI errors, not tracebacks -------------------


def test_bad_json_file_is_clean_error(invoke, write_credentials, tmp_path: Path) -> None:
    write_credentials()
    bad = tmp_path / "bad.json"
    bad.write_text("{oops", encoding="utf-8")
    mock_client = build_mock_client()
    with patch("cli.commands.tools.require_client", return_value=mock_client):
        result = invoke("tools", "salary-coach", "--file", str(bad))
    assert result.exit_code == 2  # Typer usage error
    assert "Invalid JSON" in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)


def test_workflow_analyze_missing_upload_rejected(invoke, write_credentials, tmp_path: Path) -> None:
    write_credentials()
    mock_client = build_mock_client()
    with patch("cli.commands.workflow.require_client", return_value=mock_client):
        result = invoke("workflow", "analyze", "--upload", str(tmp_path / "nope.pdf"))
    assert result.exit_code == 2
    mock_client.workflow.start.assert_not_called()


# --- --wait polls an already-running job instead of failing -----------------


def test_cv_wait_polls_on_409(invoke, write_credentials) -> None:
    write_credentials()
    mock_client = MagicMock()
    mock_client.cv_optimizer.start.side_effect = ApiClientError(
        message="CV optimization is already running for this session.",
        status_code=409,
        error_code="RES_3003",
        exit_code=ExitCode.ERROR,
    )
    mock_client.cv_optimizer.show.return_value = {
        "session_id": "sess-1", "has_result": True, "result": {"best_score": 8.0},
    }
    with patch("cli.commands.cv.require_client", return_value=mock_client):
        with patch("cli.commands.cv.wait_for_cv_optimization") as wait_mock:
            wait_mock.return_value = {"session_id": "sess-1", "has_result": True, "is_running": False}
            result = invoke("cv", "start", "sess-1", "--wait")
    assert result.exit_code == 0, result.output
    wait_mock.assert_called_once()


def test_interview_wait_polls_on_409(invoke, write_credentials) -> None:
    write_credentials()
    mock_client = build_mock_client()
    mock_client.interview_prep.generate.side_effect = ApiClientError(
        message="Interview prep generation is already in progress for this session.",
        status_code=409,
        error_code="RES_3003",
        exit_code=ExitCode.ERROR,
    )
    with patch("cli.commands.interview.require_client", return_value=mock_client):
        with patch("cli.commands.interview.wait_for_interview_prep") as wait_mock:
            wait_mock.return_value = {"session_id": "sess-1", "has_interview_prep": True, "is_generating": False}
            result = invoke("interview", "generate", "sess-1", "--wait")
    assert result.exit_code == 0, result.output
    wait_mock.assert_called_once()


# --- Auth: PAT refresh + password recovery ----------------------------------


def test_auth_refresh_rejects_pat(invoke, write_credentials) -> None:
    write_credentials(token="rm_pat_secret")
    result = invoke("auth", "refresh")
    assert result.exit_code == int(ExitCode.AUTH_OR_PROFILE)
    assert "do not refresh" in result.output


def test_forgot_password_command(invoke) -> None:
    mock_client = build_mock_client()
    with patch("cli.commands.auth.make_client", return_value=mock_client):
        result = invoke("auth", "forgot-password", "--email", "u@example.com")
    assert result.exit_code == 0, result.output
    mock_client.auth.forgot_password.assert_called_once_with("u@example.com")
    assert "reset link" in result.output


def test_reset_password_command(invoke) -> None:
    mock_client = build_mock_client()
    with patch("cli.commands.auth.make_client", return_value=mock_client):
        with patch("cli.commands.auth._require_tty_for_secret", lambda *_: None):
            with patch("cli.commands.auth.getpass.getpass", side_effect=["new-pw-value", "new-pw-value"]):
                result = invoke("auth", "reset-password", "--token", "tok123")
    assert result.exit_code == 0, result.output
    mock_client.auth.reset_password.assert_called_once_with("tok123", "new-pw-value", "new-pw-value")


# --- Doctor persists refreshed tokens (make_client) -------------------------


def test_doctor_uses_persisting_client(invoke, write_credentials) -> None:
    write_credentials()
    mock_client = build_mock_client()
    with patch("cli.commands.doctor.make_client", return_value=mock_client) as make_mock:
        result = invoke("doctor")
    assert result.exit_code == 0, result.output
    make_mock.assert_called_once()


# --- Pager: quiet mode never spawns a pager ---------------------------------


def test_pager_quiet_writes_directly(capsys) -> None:
    from cli.pager import maybe_page

    text = "\n".join(f"line {i}" for i in range(200))
    with patch("cli.pager.subprocess.run") as run_mock:
        maybe_page(text, quiet=True)
    run_mock.assert_not_called()
    assert "line 0" in capsys.readouterr().out


def test_notifications_command_removed(invoke, write_credentials) -> None:
    # Server endpoint is an unimplemented 501 stub — the CLI must not offer it.
    write_credentials()
    result = invoke("profile", "set", "notifications", "--email-notifications")
    assert result.exit_code != 0
    assert "No such command" in result.output


def test_emit_fallback_json_in_human_mode(capsys) -> None:
    from cli.context import CliContext
    from cli.output import emit

    emit(CliContext(base_url="http://x", output_format="human"), {"a": 1})
    assert json.loads(capsys.readouterr().out) == {"a": 1}
