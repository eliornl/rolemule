"""Shared fixtures for CLI tests."""

from __future__ import annotations

import json
from pathlib import Path

import os

import pytest
from typer.testing import CliRunner

# Typer resolves FORCE_TERMINAL at import time (True when GITHUB_ACTIONS or
# FORCE_COLOR is present), forcing ANSI-coloured help output that splits
# option strings like "--data-dir". Disable before importing the app so
# help assertions are deterministic everywhere.
os.environ["_TYPER_FORCE_DISABLE_TERMINAL"] = "1"

from cli.main import app


@pytest.fixture
def cli_runner() -> CliRunner:
    return CliRunner()


@pytest.fixture
def rolemule_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect ~/.rolemule to a temp directory."""
    home = tmp_path / "rolemule_home"
    home.mkdir()
    monkeypatch.setenv("ROLEMULE_CONFIG_DIR", str(home))
    return home


@pytest.fixture
def invoke(cli_runner: CliRunner):
    def _invoke(*args: str, env: dict | None = None, input: str | None = None):
        # Plain-text help output: GitHub Actions sets FORCE_COLOR=3, which
        # makes Rich(/typer) interleave ANSI codes inside option strings
        # (e.g. "--data-dir" never appears verbatim). Rich treats any
        # FORCE_COLOR presence as forcing colour, so delete it (None) and
        # set NO_COLOR; caller env can still override.
        merged = {"FORCE_COLOR": None, "NO_COLOR": "1", **(env or {})}
        return cli_runner.invoke(app, list(args), env=merged, input=input)

    return _invoke


@pytest.fixture
def write_credentials(rolemule_home: Path):
    def _write(token: str = "test.jwt.token", email: str = "user@example.com") -> Path:
        path = rolemule_home / "credentials.json"
        path.write_text(
            json.dumps(
                {
                    "access_token": token,
                    "token_type": "bearer",
                    "email": email,
                    "saved_at": "2026-07-08T12:00:00Z",
                }
            ),
            encoding="utf-8",
        )
        path.chmod(0o600)
        return path

    return _write
