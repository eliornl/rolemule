"""Tests for models/schema_version.py + scripts/init_db.py (SQLite user_version).

Covers: fresh stamp, idempotency, v1->v2 upgrade (fixture DDL + seed rows,
asserting migrated shape == fresh shape), atomic rollback of a failing
migration, newer-version rejection, FK cascade, partial-unique semantics,
CHECK constraints, and a pinned schema inventory (drift guard).
"""

from __future__ import annotations

import importlib.util
import sqlite3
import uuid
from pathlib import Path

import pytest
from sqlalchemy import delete as sa_delete
from sqlalchemy.exc import IntegrityError

import models.schema_version as sv
import utils.database as udb
import config.settings as settings_mod

ROOT = Path(__file__).resolve().parent.parent
V1_DDL = ROOT / "tests" / "fixtures" / "v1_schema.sql"

EXPECTED_TABLES = {
    "users",
    "personal_access_tokens",
    "revoked_tokens",
    "login_lockouts",
    "user_profiles",
    "user_resume_assets",
    "user_workflow_preferences",
    "workflow_sessions",
    "job_applications",
}

# Pinned v6 column inventory — update deliberately when the schema changes.
EXPECTED_COLUMNS = {
    "users": {
        "id", "email", "password_hash", "auth_method", "full_name",
        "profile_completed", "tokens_valid_after",
        "gemini_api_key_encrypted", "openai_api_key_encrypted",
        "anthropic_api_key_encrypted", "deepseek_api_key_encrypted",
        "glm_api_key_encrypted", "meta_api_key_encrypted",
        "kimi_api_key_encrypted", "huggingface_api_key_encrypted", "custom_api_key_encrypted", "last_login",
        "created_at", "updated_at",
    },
    "revoked_tokens": {
        "jti", "expires_at", "created_at",
    },
    "login_lockouts": {
        "email", "failed_count", "window_expires_at", "created_at", "updated_at",
    },
    "personal_access_tokens": {
        "id", "user_id", "name", "token_prefix", "token_hash", "expires_at",
        "last_used_at", "revoked_at", "created_at",
    },
    "user_profiles": {
        "user_id", "city", "state", "country", "professional_title",
        "years_experience", "summary", "is_student", "phone", "linkedin_url",
        "github_url", "portfolio_url", "work_experience", "education",
        "skills", "desired_salary_range", "desired_company_sizes", "job_types",
        "work_arrangements", "willing_to_relocate", "requires_visa_sponsorship",
        "work_authorization", "has_security_clearance", "max_travel_preference",
        "created_at", "updated_at",
    },
    "user_resume_assets": {
        "user_id", "storage_relative_path", "original_filename", "mime_type",
        "byte_size", "created_at", "updated_at",
    },
    "user_workflow_preferences": {
        "user_id", "workflow_gate_threshold", "auto_generate_documents",
        "cover_letter_tone", "resume_length", "preferred_model",
        "preferred_provider",
    },
    "workflow_sessions": {
        "session_id", "user_id", "workflow_status", "current_phase",
        "current_agent", "agent_status", "error_messages", "job_input_data",
        "user_data", "job_analysis", "company_research", "profile_matching",
        "resume_recommendations", "cover_letter", "interview_prep",
        "cv_optimization", "mock_interview", "hiring_outreach",
        "agent_durations", "created_at", "updated_at",
    },
    "job_applications": {
        "id", "user_id", "session_id", "job_title", "company_name", "job_url",
        "status", "applied_date", "response_date", "notes", "deleted_at",
        "created_at", "updated_at",
    },
}


def _load_init_db():
    """Load scripts/init_db.py (scripts/ is not a package)."""
    spec = importlib.util.spec_from_file_location(
        "init_db_under_test", ROOT / "scripts" / "init_db.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


init_db = _load_init_db()


def _reset_engine_globals() -> None:
    udb._engine = None
    udb._async_session_factory = None


@pytest.fixture
def _isolated(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("ROLEMULE_DATA_DIR", str(data_dir))
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'rolemule.db'}"
    )
    monkeypatch.delenv("JWT_SECRET", raising=False)
    monkeypatch.delenv("ENCRYPTION_KEY", raising=False)
    settings_mod.clear_settings_cache()
    _reset_engine_globals()
    yield tmp_path
    _reset_engine_globals()
    settings_mod.clear_settings_cache()


def _db_path(base: Path) -> Path:
    return base / "rolemule.db"


def _user_version(db_path: Path) -> int:
    conn = sqlite3.connect(db_path)
    try:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()


def _table_names(db_path: Path) -> set[str]:
    conn = sqlite3.connect(db_path)
    try:
        return {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
    finally:
        conn.close()


def _shape(db_path: Path) -> dict:
    """{table: (cols[(name,type,notnull,pk)], indexes[(name,uniq,partial,cols)])}"""
    conn = sqlite3.connect(db_path)
    try:
        out = {}
        for (table,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall():
            # Sorted by name: column ORDER legitimately differs between a
            # fresh create_all and an ADD COLUMN migration history.
            cols = sorted(
                (r[1], r[2], r[3], r[5])
                for r in conn.execute(f"PRAGMA table_info('{table}')").fetchall()
            )
            idx = sorted(
                (
                    r[1],
                    r[2],
                    r[4],
                    tuple(
                        x[2]
                        for x in conn.execute(
                            f"PRAGMA index_info('{r[1]}')"
                        ).fetchall()
                    ),
                )
                for r in conn.execute(f"PRAGMA index_list('{table}')").fetchall()
            )
            out[table] = (cols, idx)
        return out
    finally:
        conn.close()


def _seed_v1(db_path: Path, *, version: int = 0) -> dict[str, str]:
    """Create a v1-shaped DB from the fixture DDL + seed rows."""
    ids = {
        "user": uuid.uuid4().hex,
        "session": str(uuid.uuid4()),
    }
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(V1_DDL.read_text())
    conn.execute(
        "INSERT INTO users (id, email, full_name, auth_method, password_hash,"
        " profile_completed, profile_completion_percentage, is_admin,"
        " email_verified) VALUES (?,?,?,?,?,?,?,?,?)",
        (ids["user"], "Seed@Example.com", "Seed", "local", "h", 0, 42, 0, 0),
    )
    conn.execute(
        "INSERT INTO user_profiles (id, user_id, skills, is_student,"
        " willing_to_relocate, requires_visa_sponsorship, has_security_clearance)"
        " VALUES (?,?,?,?,?,?,?)",
        ("p" * 32, ids["user"], '["py"]', 0, 0, 0, 0),
    )
    conn.execute(
        "INSERT INTO user_workflow_preferences (id, user_id,"
        " workflow_gate_threshold, auto_generate_documents, cover_letter_tone,"
        " resume_length) VALUES (?,?,?,?,?,?)",
        ("q" * 32, ids["user"], 0.7, 0, "professional", "concise"),
    )
    conn.execute(
        "INSERT INTO user_resume_assets (id, user_id, storage_relative_path,"
        " original_filename, mime_type, byte_size, sha256_hex)"
        " VALUES (?,?,?,?,?,?,?)",
        ("r" * 32, ids["user"], "resumes/a.pdf", "a.pdf", "application/pdf", 123, "abc"),
    )
    conn.execute(
        "INSERT INTO workflow_sessions (id, session_id, user_id,"
        " workflow_status, current_phase, agent_status, completed_agents,"
        " error_messages, warning_messages, job_analysis, processing_start_time)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            "w" * 32,
            ids["session"],
            ids["user"],
            "completed",
            "done",
            '{"job_analyzer": "completed"}',
            '["job_analyzer"]',
            "[]",
            "[]",
            '{"job_title": "Eng", "company_name": "Acme"}',
            "2026-01-01 00:00:00",
        ),
    )
    conn.execute(
        "INSERT INTO job_applications (id, user_id, session_id, job_title,"
        " company_name, match_score, status) VALUES (?,?,?,?,?,?,?)",
        ("j" * 32, ids["user"], ids["session"], "Eng", "Acme", 0.9, "completed"),
    )
    conn.execute(
        "INSERT INTO personal_access_tokens (id, user_id, name, token_prefix,"
        " token_hash) VALUES (?,?,?,?,?)",
        ("t" * 32, ids["user"], "cli", "pfx", "hash1"),
    )
    conn.commit()
    conn.execute(f"PRAGMA user_version = {int(version)}")
    conn.commit()
    conn.close()
    return ids


@pytest.mark.asyncio
async def test_fresh_database_is_created_and_stamped(_isolated) -> None:
    await init_db.initialize()
    db_path = _db_path(_isolated)
    assert db_path.exists()
    assert EXPECTED_TABLES <= _table_names(db_path)
    assert _user_version(db_path) == sv.CURRENT_VERSION


@pytest.mark.asyncio
async def test_connect_to_database_stamps_version(_isolated) -> None:
    """P0 regression: app boot (connect only, no init_db) must stamp."""
    await udb.connect_to_database()
    await udb.close_database_connection()
    assert _user_version(_db_path(_isolated)) == sv.CURRENT_VERSION


@pytest.mark.asyncio
async def test_schema_inventory_drift_guard(_isolated) -> None:
    """Pin exact v5 tables/columns so unreviewed schema drift fails here."""
    await init_db.initialize()
    shape = _shape(_db_path(_isolated))
    assert set(shape) == EXPECTED_TABLES
    for table, expected_cols in EXPECTED_COLUMNS.items():
        actual = {c[0] for c in shape[table][0]}
        assert actual == expected_cols, f"{table}: {actual ^ expected_cols}"
    # PK pinning: session_id / user_id identities, no surrogate ids on 1:1s.
    def pk_cols(table: str) -> tuple[str, ...]:
        return tuple(c[0] for c in shape[table][0] if c[3] > 0)

    assert pk_cols("workflow_sessions") == ("session_id",)
    assert pk_cols("revoked_tokens") == ("jti",)
    assert pk_cols("user_profiles") == ("user_id",)
    assert pk_cols("user_resume_assets") == ("user_id",)
    assert pk_cols("user_workflow_preferences") == ("user_id",)
    # Partial indexes on job_applications (deleted_at IS NULL).
    partials = {
        name for name, _u, p, _c in shape["job_applications"][1] if p
    }
    assert partials == {
        "uq_user_job_company_active",
        "ix_job_applications_user_status_active",
        "ix_job_applications_user_created_active",
    }


@pytest.mark.asyncio
async def test_v4_drops_google_admin_email_columns(_isolated, monkeypatch) -> None:
    """v3->v4: users rebuild drops google/is_admin/email_verified columns;
    Google-only rows become local with an unusable password sentinel."""
    db_path = _db_path(_isolated)
    _seed_v1(db_path, version=0)
    monkeypatch.setattr(sv, "CURRENT_VERSION", 3)
    await init_db.initialize()
    assert _user_version(db_path) == 3

    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO users (id, email, password_hash, auth_method, full_name,"
            " google_id) VALUES (?, ?, NULL, 'google', 'G User', 'g-123')",
            (uuid.uuid4().hex, "googleonly@example.com"),
        )
        conn.commit()
    finally:
        conn.close()

    monkeypatch.setattr(sv, "CURRENT_VERSION", 4)
    await init_db.initialize()

    assert _user_version(db_path) == 4
    conn = sqlite3.connect(db_path)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
        assert not ({"google_id", "is_admin", "email_verified", "email_verified_at"} & cols)
        row = conn.execute(
            "SELECT auth_method, password_hash FROM users WHERE email=?",
            ("googleonly@example.com",),
        ).fetchone()
        assert row == ("local", "!no-local-password")
        # Local seeded user survives with credentials intact.
        local = conn.execute(
            "SELECT auth_method, password_hash FROM users WHERE email=?",
            ("Seed@Example.com",),
        ).fetchone()
        assert local == ("local", "h")
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_v5_and_v6_migrations_apply_to_real_v4_db(_isolated, monkeypatch) -> None:
    """Stamped v4 -> v5 -> v6 on a real DB: MIGRATIONS[5] adds
    users.tokens_valid_after + revoked_tokens; MIGRATIONS[6] adds
    login_lockouts. (Ladder test only pins shape detection; this proves
    the migrations themselves run and stamp correctly.)"""
    db_path = _db_path(_isolated)
    _seed_v1(db_path, version=0)
    monkeypatch.setattr(sv, "CURRENT_VERSION", 4)
    await init_db.initialize()
    assert _user_version(db_path) == 4

    monkeypatch.setattr(sv, "CURRENT_VERSION", 5)
    await init_db.initialize()
    assert _user_version(db_path) == 5
    conn = sqlite3.connect(db_path)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
        assert "tokens_valid_after" in cols
        assert "revoked_tokens" in _table_names(db_path)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()

    monkeypatch.setattr(sv, "CURRENT_VERSION", 6)
    await init_db.initialize()
    assert _user_version(db_path) == 6
    assert "login_lockouts" in _table_names(db_path)


@pytest.mark.asyncio
async def test_v7_custom_provider_migration(_isolated, monkeypatch) -> None:
    """Upgrade v6 to v7 while preserving user data and preferences."""
    db_path = _db_path(_isolated)
    ids = _seed_v1(db_path, version=0)

    monkeypatch.setattr(sv, "CURRENT_VERSION", 6)
    await init_db.initialize()
    assert _user_version(db_path) == 6

    conn = sqlite3.connect(db_path)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
        assert "custom_api_key_encrypted" not in cols

        conn.execute(
            "UPDATE users SET openai_api_key_encrypted=? WHERE id=?",
            ("existing-encrypted-key", ids["user"]),
        )
        conn.execute(
            "UPDATE user_workflow_preferences "
            "SET preferred_provider=?, preferred_model=? WHERE user_id=?",
            ("openai", "gpt-4o", ids["user"]),
        )
        conn.commit()

        old_preferences = conn.execute(
            "SELECT * FROM user_workflow_preferences WHERE user_id=?",
            (ids["user"],),
        ).fetchone()
        assert old_preferences is not None
    finally:
        conn.close()

    monkeypatch.setattr(sv, "CURRENT_VERSION", 7)
    await init_db.initialize()
    assert _user_version(db_path) == 7

    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute(
            "SELECT openai_api_key_encrypted, custom_api_key_encrypted "
            "FROM users WHERE id=?",
            (ids["user"],),
        ).fetchone() == ("existing-encrypted-key", None)

        assert conn.execute(
            "SELECT * FROM user_workflow_preferences WHERE user_id=?",
            (ids["user"],),
        ).fetchone() == old_preferences

        conn.execute(
            "UPDATE users SET custom_api_key_encrypted=? WHERE id=?",
            ("custom-encrypted-key", ids["user"]),
        )

        conn.execute(
            "UPDATE user_workflow_preferences "
            "SET preferred_provider=? WHERE user_id=?",
            ("custom", ids["user"]),
        )

        assert conn.execute(
            "SELECT preferred_provider FROM user_workflow_preferences "
            "WHERE user_id=?",
            (ids["user"],),
        ).fetchone() == ("custom",)

        assert conn.execute(
            "SELECT custom_api_key_encrypted FROM users WHERE id=?",
            (ids["user"],),
        ).fetchone() == ("custom-encrypted-key",)

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "UPDATE user_workflow_preferences "
                "SET preferred_provider=? WHERE user_id=?",
                ("invalid-provider", ids["user"]),
            )

        conn.commit()
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_initialize_is_idempotent_and_preserves_data(_isolated) -> None:
    await init_db.initialize()
    db_path = _db_path(_isolated)
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE keep_me (id INTEGER)")
    conn.execute("INSERT INTO keep_me VALUES (1)")
    conn.commit()
    conn.close()

    await init_db.initialize()
    assert _user_version(db_path) == sv.CURRENT_VERSION
    assert "keep_me" in _table_names(db_path)


@pytest.mark.asyncio
async def test_v1_database_upgrades_preserving_data(_isolated) -> None:
    """Legacy user_version=0 v1 DB: baseline=1, MIGRATIONS[2] applies, data kept."""
    db_path = _db_path(_isolated)
    ids = _seed_v1(db_path, version=0)

    await init_db.initialize()

    assert _user_version(db_path) == sv.CURRENT_VERSION
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute(
            "SELECT email FROM users WHERE id=?", (ids["user"],)
        ).fetchone() == ("Seed@Example.com",)
        assert conn.execute(
            "SELECT skills FROM user_profiles WHERE user_id=?", (ids["user"],)
        ).fetchone() == ('["py"]',)
        assert conn.execute(
            "SELECT workflow_gate_threshold FROM user_workflow_preferences"
            " WHERE user_id=?",
            (ids["user"],),
        ).fetchone() == (0.7,)
        assert conn.execute(
            "SELECT job_analysis FROM workflow_sessions WHERE session_id=?",
            (ids["session"],),
        ).fetchone() == ('{"job_title": "Eng", "company_name": "Acme"}',)
        assert conn.execute(
            "SELECT company_name FROM job_applications WHERE user_id=?",
            (ids["user"],),
        ).fetchone() == ("Acme",)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()
    backups = list((_isolated / "data" / "backups").glob("rolemule-*.db"))
    assert len(backups) == 1

    # Migrated shape must equal fresh-install shape exactly.
    fresh_path = _isolated / "fresh" / "rolemule.db"
    fresh_path.parent.mkdir()
    import os

    os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{fresh_path}"
    settings_mod.clear_settings_cache()
    _reset_engine_globals()
    await init_db.initialize()
    assert _shape(db_path) == _shape(fresh_path)


@pytest.mark.asyncio
async def test_current_shape_unversioned_db_is_stamped_not_migrated(_isolated) -> None:
    """create_all-built DB (current shape, user_version=0) must be stamped,
    not treated as legacy v1 and rebuilt. Regression: test engines create
    tables via create_all without stamping, and the first real
    connect_to_database() then ran MIGRATIONS[2] on a v3-shaped DB."""
    db_path = _db_path(_isolated)
    from sqlalchemy import create_engine as _sync_engine

    from models.database import Base

    engine = _sync_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)
    engine.dispose()
    # Even a row that would fail the v1->v2 FK check must survive: no
    # migration runs at all on a current-shape DB.
    import uuid as _uuid

    orphan_id = _uuid.uuid4().hex
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO user_workflow_preferences (user_id) VALUES (?)",
            (orphan_id,),
        )
        conn.commit()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
    finally:
        conn.close()

    await init_db.initialize()

    assert _user_version(db_path) == sv.CURRENT_VERSION
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute(
            "SELECT user_id FROM user_workflow_preferences"
        ).fetchone() == (orphan_id,)
    finally:
        conn.close()


def test_detect_shape_version_ladder() -> None:
    """Unversioned-shape sentinels: v1 -> 1, v2 -> 2, v3 (google_id kept)
    -> 3, v4 (google_id dropped, no tokens_valid_after) -> 4, v5
    (tokens_valid_after present, no login_lockouts) -> 5, v6
    (login_lockouts present) -> CURRENT."""
    detect = sv._detect_shape_version
    assert detect({"workflow_sessions": {"completed_agents"}, "users": set()}) == 1
    assert detect({"users": {"profile_completion_percentage"}}) == 1
    assert detect({"workflow_sessions": {"session_id"}, "users": {"id"}}) == 2
    assert detect({"users": {"google_id", "huggingface_api_key_encrypted"}}) == 3
    assert detect({"users": {"huggingface_api_key_encrypted"}}) == 4
    assert detect(
        {"users": {"huggingface_api_key_encrypted", "tokens_valid_after"}}
    ) == 5
    assert detect(
        {"users": {"tokens_valid_after"}, "login_lockouts": {"email"}}
    ) == 6
    # No sentinel columns at all -> legacy baseline fallthrough.
    assert detect({}) == 1
    assert detect({"users": set(), "workflow_sessions": set()}) == 1


@pytest.mark.asyncio
async def test_failed_migration_rolls_back_atomically(_isolated, monkeypatch) -> None:
    """A failing 2nd statement must not leave the 1st applied or stamp bumped."""
    db_path = _db_path(_isolated)
    _seed_v1(db_path, version=1)
    monkeypatch.setattr(sv, "CURRENT_VERSION", 2)
    monkeypatch.setattr(
        sv,
        "MIGRATIONS",
        {
            2: [
                "ALTER TABLE users ADD COLUMN probe_col TEXT",
                "ALTER TABLE nope_missing ADD COLUMN x TEXT",
            ]
        },
    )
    with pytest.raises(Exception, match="nope_missing|no such table"):
        await init_db.initialize()
    assert _user_version(db_path) == 1
    conn = sqlite3.connect(db_path)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
        assert "probe_col" not in cols
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_newer_schema_version_is_rejected(_isolated) -> None:
    await init_db.initialize()
    db_path = _db_path(_isolated)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA user_version = 999")
    conn.commit()
    conn.close()

    with pytest.raises(RuntimeError, match="newer than this build"):
        await init_db.initialize()
    assert _user_version(db_path) == 999


@pytest.mark.asyncio
async def test_empty_file_is_treated_as_fresh(_isolated) -> None:
    db_path = _db_path(_isolated)
    db_path.touch()  # 0-byte file: no tables -> fresh path stamps CURRENT
    await init_db.initialize()
    assert _user_version(db_path) == sv.CURRENT_VERSION
    assert "users" in _table_names(db_path)


def test_backup_missing_database_returns_none(_isolated) -> None:
    assert sv.backup_database(_isolated / "missing.db") is None


def test_memory_database_url_rejected(_isolated, monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    settings_mod.clear_settings_cache()
    with pytest.raises(RuntimeError, match="file-backed"):
        sv.database_path()


def test_main_runs_initialize(monkeypatch) -> None:
    ran = []

    async def _fake_initialize() -> None:
        ran.append(True)

    monkeypatch.setattr(init_db, "initialize", _fake_initialize)
    init_db.main()
    assert ran == [True]


def test_backup_keeps_only_three(_isolated) -> None:
    db_path = _isolated / "rolemule.db"
    db_path.write_bytes(b"sqlite-bytes")
    backup_dir = _isolated / "data" / "backups"
    backup_dir.mkdir(parents=True)
    for name in (
        "rolemule-20200101-000001.db",
        "rolemule-20200101-000002.db",
        "rolemule-20200101-000003.db",
        "rolemule-20200101-000004.db",
    ):
        (backup_dir / name).write_bytes(b"old")

    target = sv.backup_database(db_path)

    assert target is not None and target.exists()
    remaining = sorted(backup_dir.glob("rolemule-*.db"))
    assert len(remaining) == sv.BACKUP_KEEP


def test_backup_pairs_checkpoint_db(_isolated) -> None:
    """backup_database also copies a sibling checkpoints.db (same stamp)."""
    db_path = _isolated / "rolemule.db"
    db_path.write_bytes(b"sqlite-bytes")
    (_isolated / "checkpoints.db").write_bytes(b"checkpoint-bytes")

    target = sv.backup_database(db_path)

    assert target is not None and target.exists()
    paired = list(target.parent.glob("rolemule-*-checkpoints.db"))
    assert len(paired) == 1
    assert paired[0].read_bytes() == b"checkpoint-bytes"
    assert paired[0].name.startswith(target.stem)


async def _make_user_tree(db) -> uuid.UUID:
    from models.database import (
        JobApplication,
        PersonalAccessToken,
        User,
        UserProfile,
        UserResumeAsset,
        UserWorkflowPreferences,
        WorkflowSession,
    )

    uid = uuid.uuid4()
    db.add(User(id=uid, email="tree@example.com", full_name="Tree",
                password_hash="h", auth_method="local"))
    await db.flush()
    db.add(UserProfile(user_id=uid, skills=["py"]))
    db.add(UserWorkflowPreferences(user_id=uid))
    db.add(UserResumeAsset(user_id=uid, storage_relative_path="r.pdf",
                           original_filename="r.pdf", mime_type="application/pdf",
                           byte_size=10))
    db.add(PersonalAccessToken(id=uuid.uuid4(), user_id=uid, name="cli",
                               token_prefix="pfx", token_hash="h" * 64))
    db.add(WorkflowSession(session_id="sess-tree", user_id=uid))
    await db.flush()
    db.add(JobApplication(id=uuid.uuid4(), user_id=uid, session_id="sess-tree",
                          status="draft"))
    await db.commit()
    return uid


@pytest.mark.asyncio
async def test_fk_cascade_deletes_all_children(_isolated) -> None:
    """Engine connections carry PRAGMA foreign_keys=ON: deleting a user must
    cascade to every child table (incl. PATs and resume assets)."""
    from sqlalchemy import func, select

    from models.database import (
        JobApplication,
        PersonalAccessToken,
        User,
        UserProfile,
        UserResumeAsset,
        UserWorkflowPreferences,
        WorkflowSession,
    )
    get_session = udb.get_session

    await init_db.initialize()
    async with get_session() as db:
        uid = await _make_user_tree(db)

    async with get_session() as db:
        await db.execute(sa_delete(User).where(User.id == uid))
        await db.commit()
        for model in (
            UserProfile,
            UserResumeAsset,
            UserWorkflowPreferences,
            PersonalAccessToken,
            WorkflowSession,
            JobApplication,
        ):
            count = (
                await db.execute(
                    select(func.count()).select_from(model).where(
                        model.user_id == uid
                    )
                )
            ).scalar_one()
            assert count == 0, f"{model.__tablename__} rows survived cascade"


@pytest.mark.asyncio
async def test_partial_unique_index_semantics(_isolated) -> None:
    """DB-level dedupe guard: exact active duplicates raise; a soft-deleted
    row frees the slot. (Case variants / NULLs are app-layer dedupe's job —
    pinned here so the boundary is explicit.)"""
    get_session = udb.get_session

    await init_db.initialize()
    async with get_session() as db:
        uid = await _make_user_tree(db)

    db_path = _db_path(_isolated)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        def _insert(row_id: str, title, deleted=None) -> None:
            conn.execute(
                "INSERT INTO job_applications (id, user_id, session_id,"
                " job_title, company_name, status, deleted_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (row_id, uid.hex, "sess-tree", title, "Acme", "draft", deleted),
            )
            conn.commit()

        _insert("a" * 32, "Eng")
        with pytest.raises(sqlite3.IntegrityError):
            _insert("b" * 32, "Eng")
        conn.rollback()
        # Soft-deleted same triple is allowed (slot reuse), exact active dup
        # of the live row still raises afterwards.
        _insert("c" * 32, "Eng", deleted="2026-01-01 00:00:00")
        with pytest.raises(sqlite3.IntegrityError):
            _insert("d" * 32, "Eng")
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_missing_migration_version_is_refused(_isolated, monkeypatch) -> None:
    """A gap in MIGRATIONS must abort before stamping past it (no silent skip)."""
    db_path = _db_path(_isolated)
    _seed_v1(db_path, version=1)
    monkeypatch.setattr(sv, "CURRENT_VERSION", 3)
    monkeypatch.setattr(
        sv, "MIGRATIONS", {2: ["ALTER TABLE users ADD COLUMN probe_col TEXT"]}
    )
    with pytest.raises(RuntimeError, match="Missing schema migration for version 3"):
        await init_db.initialize()
    assert _user_version(db_path) == 1


@pytest.mark.asyncio
async def test_migration_tolerates_preexisting_fk_orphans(_isolated) -> None:
    """Pre-existing orphans must not brick the upgrade (logged, untouched).

    Regression: a real v3 DB with historical orphans (rows whose parent
    user was deleted in an era without FK enforcement) could never
    upgrade — every boot raised and rolled back. The FK guard now fails
    only on violations the migration itself introduces.
    """
    db_path = _db_path(_isolated)
    _seed_v1(db_path, version=1)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute(
        "INSERT INTO job_applications (id, user_id, session_id, status)"
        " VALUES (?, ?, NULL, 'draft')",
        ("z" * 32, "f" * 32),
    )
    conn.commit()
    conn.close()

    await init_db.initialize()
    assert _user_version(db_path) == sv.CURRENT_VERSION
    conn = sqlite3.connect(db_path)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
        assert "profile_completion_percentage" not in cols  # migrated shape
        orphan = conn.execute(
            "SELECT COUNT(*) FROM job_applications WHERE id = ?", ("z" * 32,)
        ).fetchone()[0]
        assert orphan == 1  # pre-existing orphan left untouched
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_migration_aborts_on_fk_violations_it_introduces(
    _isolated, monkeypatch
) -> None:
    """A migration that CREATES an FK violation still aborts atomically."""
    db_path = _db_path(_isolated)
    _seed_v1(db_path, version=1)
    monkeypatch.setattr(sv, "CURRENT_VERSION", 2)
    monkeypatch.setattr(
        sv,
        "MIGRATIONS",
        {
            2: [
                "INSERT INTO job_applications (id, user_id, session_id, status)"
                f" VALUES ('{'z' * 32}', '{'f' * 32}', NULL, 'draft')"
            ]
        },
    )

    with pytest.raises(RuntimeError, match="would break foreign keys"):
        await init_db.initialize()
    assert _user_version(db_path) == 1
    conn = sqlite3.connect(db_path)
    try:
        inserted = conn.execute(
            "SELECT COUNT(*) FROM job_applications WHERE id = ?", ("z" * 32,)
        ).fetchone()[0]
        assert inserted == 0  # rolled back with the migration
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_memory_database_ensure_schema_does_not_raise() -> None:
    """In-memory engines (per-connection DBs) stamp best-effort, never migrate."""
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )
    try:
        await sv.ensure_schema(engine)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_memory_url_stamps_best_effort(_isolated, monkeypatch) -> None:
    """Preexisting DB + memory-configured URL: stamp only, never apply.

    (Unreachable in production — file-backed is required for migrations —
    but the branch must not crash if settings disagree with the engine.)
    """
    from types import SimpleNamespace

    from sqlalchemy.ext.asyncio import create_async_engine

    db_path = _db_path(_isolated)
    _seed_v1(db_path, version=1)

    def _fake_get_database_settings():
        return SimpleNamespace(async_database_url="sqlite+aiosqlite:///:memory:")

    _fake_get_database_settings.cache_clear = (
        settings_mod.get_database_settings.cache_clear
    )
    monkeypatch.setattr(
        "config.settings.get_database_settings", _fake_get_database_settings
    )
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}", connect_args={"check_same_thread": False}
    )
    try:
        await sv.ensure_schema(engine)
    finally:
        await engine.dispose()
    assert _user_version(db_path) == sv.CURRENT_VERSION


@pytest.mark.asyncio
async def test_failed_rollback_is_logged_not_raised(_isolated, monkeypatch) -> None:
    """If ROLLBACK itself fails, the original migration error still propagates."""
    import aiosqlite

    real_connect = aiosqlite.connect

    class _Conn:
        def __init__(self, path):
            self._real = real_connect(path)

        async def __aenter__(self):
            self._conn = await self._real.__aenter__()
            return self

        async def __aexit__(self, *exc):
            return await self._real.__aexit__(*exc)

        async def execute(self, sql, *args):
            if sql == "ROLLBACK":
                raise RuntimeError("rollback boom")
            return await self._conn.execute(sql, *args)

        async def execute_fetchall(self, sql, *args):
            return await self._conn.execute_fetchall(sql, *args)

    monkeypatch.setattr(aiosqlite, "connect", lambda path: _Conn(path))
    db_path = _db_path(_isolated)
    _seed_v1(db_path, version=1)
    with pytest.raises(Exception, match="nope_missing|no such table"):
        await sv._apply_migration(
            db_path, ["ALTER TABLE nope_missing ADD COLUMN x TEXT"], 2
        )


def test_validate_migrations_rejects_gap(monkeypatch) -> None:
    """Contiguity guard (also run at import): MIGRATIONS covers 2..CURRENT."""
    monkeypatch.setattr(sv, "MIGRATIONS", {})
    with pytest.raises(RuntimeError, match="contiguous"):
        sv._validate_migrations()


@pytest.mark.asyncio
async def test_check_constraints_enforced(_isolated) -> None:
    from models.database import User, UserWorkflowPreferences
    get_session = udb.get_session

    await init_db.initialize()
    async with get_session() as db:
        uid = uuid.uuid4()
        db.add(User(id=uid, email="ck@example.com", full_name="CK",
                    password_hash="h", auth_method="local"))
        await db.commit()

    # Invalid enum value at DB level.
    async with get_session() as db:
        db.add(UserWorkflowPreferences(user_id=uid, cover_letter_tone="shouty"))
        with pytest.raises(IntegrityError):
            await db.commit()
        await db.rollback()

    # Local-auth user without a password.
    async with get_session() as db:
        db.add(User(id=uuid.uuid4(), email="nopw@example.com", full_name="NoPW",
                    auth_method="local"))
        with pytest.raises(IntegrityError):
            await db.commit()
        await db.rollback()

    # Google user WITH a password is allowed by the actual constraint.
    async with get_session() as db:
        db.add(User(id=uuid.uuid4(), email="g@example.com", full_name="G",
                    password_hash="h", auth_method="google"))
        await db.commit()


def test_init_db_main_guard_and_syspath_bootstrap(_isolated, monkeypatch) -> None:
    import runpy
    import sys
    from pathlib import Path as _P

    root = str(_P(__file__).resolve().parent.parent)
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != root])
    runpy.run_path(
        str(_P(__file__).resolve().parent.parent / "scripts" / "init_db.py"),
        run_name="__main__",
    )
    db_path = _db_path(_isolated)
    assert db_path.exists()
    assert _user_version(db_path) == sv.CURRENT_VERSION
