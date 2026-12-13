"""Tests for scripts/backup.py — data-directory tarball backup."""

from __future__ import annotations

import importlib.util
import stat
import tarfile
from pathlib import Path

import pytest

from config.settings import clear_settings_cache


def _load_backup():
    path = Path(__file__).resolve().parent.parent.parent / "scripts" / "backup.py"
    spec = importlib.util.spec_from_file_location("backup_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


backup = _load_backup()


@pytest.fixture
def _env(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "secrets.json").write_text("{}")
    monkeypatch.setenv("ROLEMULE_DATA_DIR", str(data_dir))
    monkeypatch.delenv("JWT_SECRET", raising=False)
    monkeypatch.delenv("ENCRYPTION_KEY", raising=False)
    clear_settings_cache()
    yield tmp_path, data_dir
    clear_settings_cache()


def test_backup_includes_data_dir_and_is_owner_only(_env) -> None:
    _, data_dir = _env
    (data_dir / "user_resumes").mkdir()
    (data_dir / "user_resumes" / "cv.pdf").write_bytes(b"%PDF-fake")

    target = backup.create_backup()

    assert target.exists()
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    with tarfile.open(target) as archive:
        names = archive.getnames()
    assert "secrets.json" in names
    assert "user_resumes/cv.pdf" in names


def test_backup_includes_database_outside_data_dir(_env, monkeypatch) -> None:
    tmp_path, _ = _env
    db_path = tmp_path / "elsewhere" / "custom.db"
    db_path.parent.mkdir()
    db_path.write_bytes(b"fake-sqlite")
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
    clear_settings_cache()

    target = backup.create_backup()

    with tarfile.open(target) as archive:
        assert "custom.db" in archive.getnames()


def test_backup_memory_database_adds_no_db_entry(_env, monkeypatch) -> None:
    _, data_dir = _env
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    clear_settings_cache()

    target = backup.create_backup()

    with tarfile.open(target) as archive:
        names = archive.getnames()
    assert "secrets.json" in names
    assert not any(name.endswith(".db") for name in names)


def test_backup_missing_data_dir_exits(_env, monkeypatch) -> None:
    _, data_dir = _env
    monkeypatch.setenv("ROLEMULE_DATA_DIR", str(data_dir / "does-not-exist"))
    with pytest.raises(SystemExit, match="Data directory not found"):
        backup.create_backup()


def test_main_prints_target(_env, monkeypatch, capsys) -> None:
    calls = []
    fake = _env[1] / "backups" / "rolemule-backup-x.tar.gz"
    monkeypatch.setattr(backup, "create_backup", lambda: (calls.append(1), fake)[1])
    backup.main()
    assert calls == [1]
    assert "Backup written to" in capsys.readouterr().out


def test_backup_main_guard_and_syspath_bootstrap(_env, monkeypatch) -> None:
    import runpy
    import sys
    from pathlib import Path as _P

    tmp_path, data_dir = _env
    db_path = tmp_path / "main-guard.db"
    db_path.write_bytes(b"fake")
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
    clear_settings_cache()
    root = str(_P(__file__).resolve().parent.parent.parent)
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != root])
    runpy.run_path(str(_P(__file__).resolve().parent.parent.parent / "scripts" / "backup.py"), run_name="__main__")
    assert list((data_dir / "backups").glob("*.tar.gz"))


def test_checkpoint_missing_db_returns(_env) -> None:
    from pathlib import Path as _P

    assert backup._checkpoint(_P("/nonexistent/definitely-missing.db")) is None
