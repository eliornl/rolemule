"""Tests for scripts/restore_backup.py — safety-first tarball restore."""

from __future__ import annotations

import importlib.util
import io
import json
import sqlite3
import sys
import tarfile
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from config.settings import clear_settings_cache


def _load(name: str):
    path = Path(__file__).resolve().parent.parent.parent / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"{name}_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


backup = _load("backup")
restore = _load("restore_backup")

# Dummy but validator-shaped secrets: backup.create_backup() loads full
# Settings, which requires a >=32-char JWT secret and a Fernet-format
# ENCRYPTION_KEY. Both keys are present in the fixture file so loading
# settings never generates/rewrites secrets mid-test.
_JWT_SECRET = "Test-JWT-Secret-0123456789-abcdef!!"


@pytest.fixture
def _env(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    secrets = {"JWT_SECRET": _JWT_SECRET, "ENCRYPTION_KEY": Fernet.generate_key().decode()}
    (data_dir / "secrets.json").write_text(json.dumps(secrets))
    sub = data_dir / "user_resumes"
    sub.mkdir()
    (sub / "cv.pdf").write_bytes(b"%PDF-original")
    conn = sqlite3.connect(data_dir / "rolemule.db")
    try:
        conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
        conn.execute("INSERT INTO t (v) VALUES ('original')")
        conn.commit()
    finally:
        conn.close()
    monkeypatch.setenv("ROLEMULE_DATA_DIR", str(data_dir))
    monkeypatch.delenv("JWT_SECRET", raising=False)
    monkeypatch.delenv("ENCRYPTION_KEY", raising=False)
    clear_settings_cache()
    yield tmp_path, data_dir
    clear_settings_cache()


def test_restore_roundtrip_replaces_data_and_keeps_safety_copy(_env) -> None:
    _, data_dir = _env
    tarball = backup.create_backup()

    # Mutate live data after the backup.
    (data_dir / "secrets.json").write_text('{"JWT_SECRET": "changed"}')
    (data_dir / "extra.txt").write_text("should vanish")
    conn = sqlite3.connect(data_dir / "rolemule.db")
    try:
        conn.execute("UPDATE t SET v = 'changed'")
        conn.commit()
    finally:
        conn.close()

    summary = restore.restore_backup(tarball, data_dir, force=True)

    assert json.loads((data_dir / "secrets.json").read_text())["JWT_SECRET"] == _JWT_SECRET
    assert not (data_dir / "extra.txt").exists()
    assert (data_dir / "user_resumes" / "cv.pdf").read_bytes() == b"%PDF-original"
    conn = sqlite3.connect(data_dir / "rolemule.db")
    try:
        assert conn.execute("SELECT v FROM t").fetchone() == ("original",)
    finally:
        conn.close()
    safety = Path(summary["safety_backup"])
    assert safety.exists()
    assert json.loads((safety / "secrets.json").read_text())["JWT_SECRET"] == "changed"
    assert summary["restored_files"] >= 3


def test_restore_without_force_refuses(_env) -> None:
    _, data_dir = _env
    tarball = backup.create_backup()
    with pytest.raises(ValueError, match="force"):
        restore.restore_backup(tarball, data_dir, force=False)


def _write_tar(path: Path, members: dict[str, bytes]) -> None:
    with tarfile.open(path, "w:gz") as archive:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))


def test_restore_rejects_traversal_members(_env, tmp_path) -> None:
    _, data_dir = _env
    evil = tmp_path / "evil.tar.gz"
    _write_tar(evil, {"../evil.txt": b"pwned", "secrets.json": b"{}"})
    with pytest.raises(ValueError, match="Unsafe path"):
        restore.restore_backup(evil, data_dir, force=True)
    assert not (tmp_path / "evil.txt").exists()
    assert (data_dir / "secrets.json").exists()


def test_restore_rejects_corrupt_database(_env, tmp_path) -> None:
    _, data_dir = _env
    bad = tmp_path / "bad.tar.gz"
    _write_tar(
        bad,
        {
            "secrets.json": b'{"JWT_SECRET": "new"}',
            "rolemule.db": b"definitely not sqlite",
        },
    )
    with pytest.raises(ValueError, match="integrity_check"):
        restore.restore_backup(bad, data_dir, force=True)
    # Live data untouched.
    assert json.loads((data_dir / "secrets.json").read_text())["JWT_SECRET"] == _JWT_SECRET


def test_restore_main_requires_force(_env, monkeypatch, capsys) -> None:
    _, data_dir = _env
    tarball = backup.create_backup()
    monkeypatch.setattr(
        "sys.argv", ["restore_backup.py", str(tarball), "--data-dir", str(data_dir)]
    )
    with pytest.raises(SystemExit):
        restore.main()


def test_restore_missing_tarball_raises(_env, tmp_path) -> None:
    _, data_dir = _env
    with pytest.raises(FileNotFoundError, match="Backup not found"):
        restore.restore_backup(tmp_path / "nope.tar.gz", data_dir, force=True)


def test_restore_unreadable_manifest_refused(_env, tmp_path) -> None:
    _, data_dir = _env
    bad = tmp_path / "bad-manifest.tar.gz"
    _write_tar(bad, {"backup-manifest.json": b"not json", "secrets.json": b"{}"})
    with pytest.raises(ValueError, match="manifest is unreadable"):
        restore.restore_backup(bad, data_dir, force=True)
    assert (data_dir / "secrets.json").exists()


def test_restore_external_entry_warns_and_lands_under_data_dir(_env, tmp_path) -> None:
    _, data_dir = _env
    tar = tmp_path / "external.tar.gz"
    _write_tar(
        tar,
        {
            "__external__/my_resumes/cv.pdf": b"%PDF-ext",
            "secrets.json": b'{"JWT_SECRET": "restored"}',
        },
    )
    summary = restore.restore_backup(tar, data_dir, force=True)
    assert (data_dir / "my_resumes" / "cv.pdf").read_bytes() == b"%PDF-ext"
    assert any("__external__" in w for w in summary["warnings"])


def test_restore_main_success_via_runpy_without_root_on_path(_env, monkeypatch, capsys, tmp_path) -> None:
    """Exercise __main__ guard + sys.path bootstrap + main() success prints."""
    import runpy
    import sys
    from pathlib import Path as _P

    _, data_dir = _env
    tarball = backup.create_backup()
    # Mutate live data so restore observably replaces it.
    (data_dir / "secrets.json").write_text('{"JWT_SECRET": "changed"}')
    root = str(_P(__file__).resolve().parent.parent.parent)
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != root])
    monkeypatch.setattr(
        sys,
        "argv",
        ["restore_backup.py", str(tarball), "--force", "--data-dir", str(data_dir)],
    )
    runpy.run_path(
        str(_P(__file__).resolve().parent.parent.parent / "scripts" / "restore_backup.py"),
        run_name="__main__",
    )
    out = capsys.readouterr().out
    assert "Restored" in out
    assert "Safety copy" in out
    assert json.loads((data_dir / "secrets.json").read_text())["JWT_SECRET"] == _JWT_SECRET


def test_restore_main_default_data_dir_and_warnings(_env, monkeypatch, capsys, tmp_path) -> None:
    """main() without --data-dir resolves ROLEMULE_DATA_DIR and prints warnings."""
    _, data_dir = _env
    tar = tmp_path / "external.tar.gz"
    _write_tar(
        tar,
        {
            "__external__/my_resumes/cv.pdf": b"%PDF-ext",
            "secrets.json": b'{"JWT_SECRET": "restored"}',
        },
    )
    monkeypatch.setattr(sys, "argv", ["restore_backup.py", str(tar), "--force"])
    restore.main()
    out = capsys.readouterr().out
    assert "Restored" in out
    assert "WARNING:" in out
    assert (data_dir / "my_resumes" / "cv.pdf").read_bytes() == b"%PDF-ext"
