"""Tests for rolemule auth commands."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

from cli.config import load_credentials


def test_login_saves_credentials(invoke, rolemule_home) -> None:
    mock_client = MagicMock()
    mock_client.auth.login.return_value = {
        "access_token": "jwt.login.token",
        "token_type": "bearer",
        "expires_in": 3600,
        "user": {"email": "user@example.com"},
        "profile_completed": True,
    }

    with patch("cli.commands.auth.make_client", return_value=mock_client):
        with patch("cli.commands.auth.getpass.getpass", return_value="secret"):
            with patch("cli.commands.auth._require_tty_for_secret"):
                result = invoke(
                    "--format",
                    "json",
                    "auth",
                    "login",
                    "--email",
                    "user@example.com",
                )
    assert result.exit_code == 0, result.output
    creds = load_credentials()
    assert creds is not None
    assert creds.access_token == "jwt.login.token"


def test_login_output_omits_access_token(invoke, rolemule_home) -> None:
    mock_client = MagicMock()
    mock_client.auth.login.return_value = {
        "access_token": "jwt.login.token",
        "token_type": "bearer",
        "expires_in": 3600,
        "user": {"email": "user@example.com"},
        "profile_completed": True,
    }

    with patch("cli.commands.auth.make_client", return_value=mock_client):
        with patch("cli.commands.auth.getpass.getpass", return_value="secret"):
            with patch("cli.commands.auth._require_tty_for_secret"):
                result = invoke(
                    "--format",
                    "json",
                    "auth",
                    "login",
                    "--email",
                    "user@example.com",
                )
    assert result.exit_code == 0, result.output
    # Persisted to the 0600 file, never echoed to stdout.
    assert load_credentials().access_token == "jwt.login.token"
    assert "jwt.login.token" not in result.stdout
    assert "access_token" not in json.loads(result.stdout)


def test_change_password_persists_fresh_token(invoke, write_credentials) -> None:
    """Server invalidates all tokens and returns a fresh access_token —
    the CLI must store it (the old credential is revoked) and not echo it."""
    write_credentials("old.jwt.token")
    mock_client = MagicMock()
    mock_client.auth.change_password.return_value = {
        "access_token": "fresh.jwt.token",
        "token_type": "bearer",
        "expires_in": 3600,
        "message": "Password changed",
    }

    with patch("cli.commands.auth.make_client", return_value=mock_client):
        with patch(
            "cli.commands.auth.getpass.getpass",
            side_effect=["current-pw", "new-pw", "new-pw"],
        ):
            with patch("cli.commands.auth._require_tty_for_secret"):
                result = invoke("--format", "json", "auth", "change-password")
    assert result.exit_code == 0, result.output
    assert load_credentials().access_token == "fresh.jwt.token"
    assert "fresh.jwt.token" not in result.stdout
    assert json.loads(result.stdout)["message"] == "Password changed"


def test_register_does_not_save_token(invoke, rolemule_home) -> None:
    mock_client = MagicMock()
    mock_client.auth.register.return_value = {
        "access_token": "should-not-save",
        "user": {"email": "new@example.com"},
    }

    with patch("cli.commands.auth.make_client", return_value=mock_client):
        with patch("cli.commands.auth.getpass.getpass", side_effect=["pw", "pw"]):
            with patch("cli.commands.auth._require_tty_for_secret"):
                result = invoke(
                    "auth",
                    "register",
                    "--name",
                    "New User",
                    "--email",
                    "new@example.com",
                )
    assert result.exit_code == 0
    assert load_credentials() is None




def test_logout_clears_credentials(invoke, write_credentials) -> None:
    write_credentials()
    mock_client = MagicMock()

    with patch("cli.commands.auth.make_client", return_value=mock_client):
        result = invoke("auth", "logout")
    assert result.exit_code == 0
    assert load_credentials() is None


def test_whoami_without_token(invoke) -> None:
    result = invoke("--format", "json", "auth", "whoami")
    assert result.exit_code == 2
    assert json.loads(result.stdout)["authenticated"] is False


def test_token_set_from_stdin(invoke, rolemule_home) -> None:
    result = invoke("auth", "token", "set", "--from-stdin", input="my.jwt.token\n")
    assert result.exit_code == 0
    assert load_credentials().access_token == "my.jwt.token"


def test_token_show_masked(invoke, write_credentials) -> None:
    write_credentials(token="abcdefghijklmnop")
    result = invoke("auth", "token", "show")
    assert result.exit_code == 0
    assert "abcd...mnop" in result.stdout


def test_pat_create_shows_secret_once(invoke, write_credentials) -> None:
    write_credentials()
    mock_client = MagicMock()
    mock_client.auth.create_pat.return_value = {
        "id": "pat-1",
        "name": "Automation",
        "token_prefix": "rm_pat_ab",
        "token": "rm_pat_full_secret",
        "created_at": "2026-07-08T00:00:00Z",
    }

    with patch("cli.commands.auth.make_client", return_value=mock_client):
        result = invoke("auth", "token", "create", "--name", "Automation")
    assert result.exit_code == 0
    assert "rm_pat_full_secret" in result.output
    mock_client.auth.create_pat.assert_called_once_with("Automation", expires_days=90)


def test_pat_create_save_writes_credentials(invoke, write_credentials, rolemule_home) -> None:
    write_credentials(token="jwt.for.create", email="user@example.com")
    mock_client = MagicMock()
    mock_client.auth.create_pat.return_value = {
        "id": "pat-2",
        "name": "CI",
        "token_prefix": "rm_pat_cd",
        "token": "rm_pat_saved_secret",
        "created_at": "2026-07-08T00:00:00Z",
    }

    with patch("cli.commands.auth.make_client", return_value=mock_client):
        result = invoke("auth", "token", "create", "--name", "CI", "--save")
    assert result.exit_code == 0
    assert "saved" in result.output.lower()
    from cli.config import load_credentials

    creds = load_credentials()
    assert creds is not None
    assert creds.access_token == "rm_pat_saved_secret"
    assert creds.email == "user@example.com"


def test_pat_list(invoke, write_credentials) -> None:
    write_credentials()
    mock_client = MagicMock()
    mock_client.auth.list_pats.return_value = {
        "tokens": [{"id": "pat-1", "name": "CLI", "token_prefix": "rm_pat_ab", "active": True}],
    }

    with patch("cli.commands.auth.make_client", return_value=mock_client):
        result = invoke("auth", "token", "list")
    assert result.exit_code == 0
    assert "rm_pat_ab" in result.output


def test_pat_revoke(invoke, write_credentials) -> None:
    write_credentials()
    mock_client = MagicMock()
    mock_client.auth.revoke_pat.return_value = {"message": "Token revoked", "id": "pat-1"}

    with patch("cli.commands.auth.make_client", return_value=mock_client):
        result = invoke("auth", "token", "revoke", "pat-1")
    assert result.exit_code == 0
    mock_client.auth.revoke_pat.assert_called_once_with("pat-1")




