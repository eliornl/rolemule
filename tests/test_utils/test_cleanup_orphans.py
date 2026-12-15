"""Tests for scripts/cleanup_orphans.py (orphaned child-row purge)."""

from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "cleanup_orphans_under_test", ROOT / "scripts" / "cleanup_orphans.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cleanup = _load_module()


def _seed(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE users (id CHAR(32) PRIMARY KEY, email TEXT);
        CREATE TABLE user_profiles (user_id CHAR(32), city TEXT);
        CREATE TABLE user_workflow_preferences (user_id CHAR(32));
        CREATE TABLE job_applications (id CHAR(32), user_id CHAR(32));
        CREATE TABLE workflow_sessions (session_id TEXT, user_id CHAR(32));
        """
    )
    a, b, c, d, e, f, zero = ("a" * 32, "b" * 32, "c" * 32, "d" * 32, "e" * 32, "f" * 32, "0" * 32)
    conn.execute("INSERT INTO users VALUES (?, 'keep@example.com')", (a,))
    conn.execute("INSERT INTO user_profiles VALUES (?, 'Keepville')", (a,))
    conn.execute("INSERT INTO user_profiles VALUES (?, 'Ghosttown')", (b,))
    conn.execute("INSERT INTO user_workflow_preferences VALUES (?)", (c,))
    conn.execute("INSERT INTO job_applications VALUES (?, ?)", (d, a))
    conn.execute("INSERT INTO job_applications VALUES (?, ?)", (e, f))
    conn.execute("INSERT INTO workflow_sessions VALUES ('sess-keep', ?)", (a,))
    conn.execute("INSERT INTO workflow_sessions VALUES ('sess-orphan', ?)", (zero,))
    conn.commit()
    conn.close()


def test_find_orphans_counts(tmp_path) -> None:
    db_path = tmp_path / "test.db"
    _seed(db_path)
    counts = cleanup.find_orphans(db_path)
    assert counts["user_profiles"] == 1
    assert counts["user_workflow_preferences"] == 1
    assert counts["job_applications"] == 1
    assert counts["workflow_sessions"] == 1
    assert counts.get("personal_access_tokens", 0) == 0


def test_purge_orphans_keeps_valid_rows(tmp_path) -> None:
    db_path = tmp_path / "test.db"
    _seed(db_path)
    removed = cleanup.purge_orphans(db_path, backup=False)
    assert removed["user_profiles"] == 1
    assert removed["job_applications"] == 1
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1
        assert conn.execute("SELECT city FROM user_profiles").fetchone()[0] == "Keepville"
        assert conn.execute("SELECT COUNT(*) FROM job_applications").fetchone()[0] == 1
        assert conn.execute("SELECT session_id FROM workflow_sessions").fetchone()[0] == "sess-keep"
        assert conn.execute("SELECT COUNT(*) FROM user_workflow_preferences").fetchone()[0] == 0
    finally:
        conn.close()
    assert sum(cleanup.find_orphans(db_path).values()) == 0


def test_main_dry_run_does_not_delete(tmp_path, capsys) -> None:
    db_path = tmp_path / "test.db"
    _seed(db_path)
    assert cleanup.main(["--db-path", str(db_path)]) == 0
    assert "Dry-run only" in capsys.readouterr().out
    assert sum(cleanup.find_orphans(db_path).values()) == 4


def test_main_apply_deletes(tmp_path, capsys, monkeypatch) -> None:
    db_path = tmp_path / "test.db"
    _seed(db_path)
    # Skip the real backup (needs settings/data-dir); purge path is covered above.
    _orig_purge = cleanup.purge_orphans
    monkeypatch.setattr(cleanup, "purge_orphans", lambda p: _orig_purge(p, backup=False))
    assert cleanup.main(["--db-path", str(db_path), "--apply"]) == 0
    assert "Deleted 4 orphan row(s); 0 remain." in capsys.readouterr().out
