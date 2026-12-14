"""Tests for `rolemule serve` (local server launcher)."""

from __future__ import annotations

import os
import subprocess
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest


def _fake_server_modules(captured: dict) -> tuple[types.ModuleType, types.ModuleType]:
    """Fake `main` (server entry) and `uvicorn` modules recording run kwargs."""
    fake_main = types.ModuleType("main")
    fake_main.app = object()
    fake_main.settings = SimpleNamespace(host="127.0.0.1", port=8000, log_level="INFO")

    fake_uvicorn = types.ModuleType("uvicorn")

    def fake_run(app, **kwargs):
        captured["app"] = app
        captured["kwargs"] = kwargs

    fake_uvicorn.run = fake_run
    return fake_main, fake_uvicorn


@pytest.fixture
def fake_server(monkeypatch: pytest.MonkeyPatch):
    captured: dict = {}
    fake_main, fake_uvicorn = _fake_server_modules(captured)
    monkeypatch.setitem(sys.modules, "main", fake_main)
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    monkeypatch.delenv("ROLEMULE_DATA_DIR", raising=False)
    return captured


def test_serve_defaults(invoke, fake_server) -> None:
    result = invoke("serve")
    assert result.exit_code == 0, result.output
    assert fake_server["app"] is sys.modules["main"].app
    kwargs = fake_server["kwargs"]
    assert kwargs["host"] == "127.0.0.1"
    assert kwargs["port"] == 8000
    assert kwargs["workers"] == 1
    assert kwargs["access_log"] is False
    assert kwargs["log_config"] is None
    assert "ROLEMULE_DATA_DIR" not in os.environ


def test_serve_overrides(invoke, fake_server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    data_dir = tmp_path / "data"
    result = invoke("serve", "--host", "0.0.0.0", "--port", "18000", "--data-dir", str(data_dir))
    assert result.exit_code == 0, result.output
    kwargs = fake_server["kwargs"]
    assert kwargs["host"] == "0.0.0.0"
    assert kwargs["port"] == 18000
    assert os.environ["ROLEMULE_DATA_DIR"] == str(data_dir)
    # --data-dir must isolate the DB even when a .env pins DATABASE_URL:
    # run_server exports a process-env DATABASE_URL under the data dir.
    assert os.environ["DATABASE_URL"] == f"sqlite+aiosqlite:///{(data_dir.resolve() / 'rolemule.db').as_posix()}"
    os.environ.pop("ROLEMULE_DATA_DIR", None)
    os.environ.pop("DATABASE_URL", None)


def test_serve_data_dir_respects_explicit_database_url(
    invoke, fake_server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///./data/rolemule.db")
    result = invoke("serve", "--data-dir", str(tmp_path / "data"))
    assert result.exit_code == 0, result.output
    assert os.environ["DATABASE_URL"] == "sqlite+aiosqlite:///./data/rolemule.db"
    os.environ.pop("ROLEMULE_DATA_DIR", None)


def test_serve_help(invoke) -> None:
    result = invoke("serve", "--help")
    assert result.exit_code == 0
    assert "--data-dir" in result.output
    assert "--port" in result.output


def test_cli_import_does_not_load_server() -> None:
    """Importing the CLI must not pull in the server entry point or uvicorn."""
    code = (
        "import sys; import cli.main;"
        "assert 'main' not in sys.modules, 'server main imported at CLI import time';"
        "assert 'uvicorn' not in sys.modules, 'uvicorn imported at CLI import time'"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
