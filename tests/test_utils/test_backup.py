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


def _make_real_db(data_dir):
    import sqlite3

    db_path = data_dir / "rolemule.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
        conn.execute("INSERT INTO t (v) VALUES ('hello')")
        conn.commit()
    finally:
        conn.close()
    return db_path


def test_backup_snapshots_real_sqlite_without_wal_siblings(_env) -> None:
    _, data_dir = _env
    _make_real_db(data_dir)

    target = backup.create_backup()

    with tarfile.open(target) as archive:
        names = archive.getnames()
        assert "rolemule.db" in names
        assert "rolemule.db-wal" not in names
        assert "rolemule.db-shm" not in names
        assert "backup-manifest.json" in names
        manifest = __import__("json").loads(
            archive.extractfile("backup-manifest.json").read()
        )
        assert manifest["format"] == 1
        assert "secrets.json" in {f["arcname"] for f in manifest["files"]}


def test_backup_retention_keeps_newest_ten(_env) -> None:
    _, data_dir = _env
    backups = data_dir / "backups"
    backups.mkdir()
    for i in range(12):
        (backups / f"rolemule-backup-20200101-0000{i:02d}.tar.gz").write_bytes(b"x")

    backup.create_backup()

    remaining = sorted(backups.glob("rolemule-backup-*.tar.gz"))
    assert len(remaining) == backup.BACKUP_KEEP


def test_backup_includes_external_resume_dir(_env, monkeypatch) -> None:
    tmp_path, _ = _env
    external = tmp_path / "my_resumes"
    external.mkdir()
    (external / "cv.pdf").write_bytes(b"%PDF-fake")
    monkeypatch.setenv("USER_RESUME_STORAGE_DIR", str(external))
    clear_settings_cache()

    target = backup.create_backup()

    with tarfile.open(target) as archive:
        assert "__external__/my_resumes/cv.pdf" in archive.getnames()


def test_backup_external_dir_with_subdirectory(_env, monkeypatch) -> None:
    tmp_path, _ = _env
    external = tmp_path / "my_resumes"
    (external / "nested").mkdir(parents=True)
    (external / "nested" / "cv2.pdf").write_bytes(b"%PDF-two")
    monkeypatch.setenv("USER_RESUME_STORAGE_DIR", str(external))
    clear_settings_cache()

    target = backup.create_backup()

    with tarfile.open(target) as archive:
        assert "__external__/my_resumes/nested/cv2.pdf" in archive.getnames()


def test_external_dirs_skips_unresolvable_candidate(_env, monkeypatch) -> None:
    _, data_dir = _env
    backup.get_settings()  # cache first: factory itself uses expanduser

    def _boom(self):
        raise RuntimeError("cannot resolve")

    monkeypatch.setattr(backup.Path, "expanduser", _boom)
    assert backup._external_dirs(data_dir) == []
