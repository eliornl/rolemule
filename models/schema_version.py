"""
SQLite schema versioning (replaces Alembic).

The schema shape version is SQLite's ``PRAGMA user_version``:

* **Fresh database** (no RoleMule tables): ``Base.metadata.create_all``
  builds the current model shape, then the DB is stamped ``CURRENT_VERSION``.
* **Existing database**: stamped versions upgrade stepwise
  ``MIGRATIONS[v]`` transforms shape ``v-1`` -> ``v``. Each version applies
  atomically (explicit transaction on a dedicated connection; the version
  stamp commits or rolls back with the DDL). Before the first pending
  version runs, the DB file is copied to ``<data>/backups`` (keeps 3).
* **Legacy database** (``user_version = 0`` with RoleMule tables present):
  created by pre-versioning ``create_all`` of the v1 model, so baseline=1
  and pending MIGRATIONS run. (A v0 file with *no* tables is just fresh.)
* **Newer database** (stamp > ``CURRENT_VERSION``): rejected before any
  ``create_all`` side effects.

To change the schema: edit ``models/database.py``, bump ``CURRENT_VERSION``
and add ``MIGRATIONS[new]`` rebuilding affected tables to the new shape
(fresh-install DDL is generated from the model, so migration SQL must match
it — ``tests/test_db_migrations.py`` asserts migrated == fresh shape).
Versions must be contiguous; a gap raises at import and at apply time.
"""

from __future__ import annotations

import logging
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import make_url

from utils.logging_config import sanitize_log_value

logger = logging.getLogger(__name__)

# Bump this and add MIGRATIONS entry when the schema changes.
CURRENT_VERSION = 7
LEGACY_BASELINE_VERSION = 1
BACKUP_KEEP = 3

# v2 changes vs v1 (see tests/fixtures/v1_schema.sql):
# - users: drop profile_completion_percentage (derived live; was write-on-GET)
# - user_profiles/user_resume_assets/user_workflow_preferences: user_id PK
#   (surrogate id dropped); resume sha256_hex dropped; prefs timestamps dropped
# - workflow_sessions: session_id is the PK (surrogate id dropped); drop
#   completed_agents/failed_agents (derived from agent_status),
#   warning_messages (always []), agent_start_times (write-only),
#   processing_start/end_time (derived from created_at/updated_at)
# - job_applications: drop match_score (derived from profile_matching);
#   composite indexes become partial (WHERE deleted_at IS NULL)
# - CHECK constraints: user auth_method, prefs enums/ranges, status enums;
#   server defaults on boolean/string columns; users.email COLLATE NOCASE
MIGRATIONS: dict[int, list[str]] = {
    2: [
        # ---- users (rebuild: drop column, NOCASE email, CHECK) ----
        """CREATE TABLE users_v2 (
	id CHAR(32) NOT NULL,
	email VARCHAR(255) COLLATE "NOCASE" NOT NULL,
	password_hash VARCHAR(255),
	auth_method VARCHAR(50) DEFAULT 'local' NOT NULL,
	full_name VARCHAR(255) NOT NULL,
	profile_completed BOOLEAN DEFAULT 0 NOT NULL,
	is_admin BOOLEAN DEFAULT 0 NOT NULL,
	email_verified BOOLEAN DEFAULT 0 NOT NULL,
	email_verified_at DATETIME,
	google_id VARCHAR(255),
	gemini_api_key_encrypted TEXT,
	openai_api_key_encrypted TEXT,
	anthropic_api_key_encrypted TEXT,
	deepseek_api_key_encrypted TEXT,
	glm_api_key_encrypted TEXT,
	last_login DATETIME,
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_users_local_auth_has_password CHECK ((auth_method IN ('local', 'google')) AND ((auth_method != 'local') OR (password_hash IS NOT NULL)))
)""",
        """INSERT INTO users_v2 (id, email, password_hash, auth_method, full_name,
	profile_completed, is_admin, email_verified, email_verified_at, google_id,
	gemini_api_key_encrypted, openai_api_key_encrypted, anthropic_api_key_encrypted,
	last_login, created_at, updated_at)
	SELECT id, email, password_hash, auth_method, full_name,
	profile_completed, is_admin, email_verified, email_verified_at, google_id,
	gemini_api_key_encrypted, openai_api_key_encrypted, anthropic_api_key_encrypted,
	last_login, created_at, updated_at FROM users""",
        "DROP TABLE users",
        "ALTER TABLE users_v2 RENAME TO users",
        "CREATE UNIQUE INDEX ix_users_email ON users (email)",
        "CREATE UNIQUE INDEX ix_users_google_id ON users (google_id)",
        # ---- user_profiles (rebuild: user_id PK) ----
        """CREATE TABLE user_profiles_v2 (
	user_id CHAR(32) NOT NULL,
	city VARCHAR(100),
	state VARCHAR(100),
	country VARCHAR(100),
	professional_title VARCHAR(200),
	years_experience INTEGER,
	summary TEXT,
	is_student BOOLEAN DEFAULT 0 NOT NULL,
	phone VARCHAR(40),
	linkedin_url VARCHAR(500),
	github_url VARCHAR(500),
	portfolio_url VARCHAR(500),
	work_experience JSON,
	education JSON,
	skills JSON,
	desired_salary_range JSON,
	desired_company_sizes JSON,
	job_types JSON,
	work_arrangements JSON,
	willing_to_relocate BOOLEAN DEFAULT 0 NOT NULL,
	requires_visa_sponsorship BOOLEAN DEFAULT 0 NOT NULL,
	work_authorization VARCHAR(40),
	has_security_clearance BOOLEAN DEFAULT 0 NOT NULL,
	max_travel_preference VARCHAR(50),
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	PRIMARY KEY (user_id),
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
)""",
        """INSERT INTO user_profiles_v2 (user_id, city, state, country, professional_title,
	years_experience, summary, is_student, phone, linkedin_url, github_url,
	portfolio_url, work_experience, education, skills, desired_salary_range,
	desired_company_sizes, job_types, work_arrangements, willing_to_relocate,
	requires_visa_sponsorship, work_authorization, has_security_clearance,
	max_travel_preference, created_at, updated_at)
	SELECT user_id, city, state, country, professional_title,
	years_experience, summary, is_student, phone, linkedin_url, github_url,
	portfolio_url, work_experience, education, skills, desired_salary_range,
	desired_company_sizes, job_types, work_arrangements, willing_to_relocate,
	requires_visa_sponsorship, work_authorization, has_security_clearance,
	max_travel_preference, created_at, updated_at FROM user_profiles""",
        "DROP TABLE user_profiles",
        "ALTER TABLE user_profiles_v2 RENAME TO user_profiles",
        # ---- user_resume_assets (rebuild: user_id PK, drop id/sha256_hex) ----
        """CREATE TABLE user_resume_assets_v2 (
	user_id CHAR(32) NOT NULL,
	storage_relative_path VARCHAR(512) NOT NULL,
	original_filename VARCHAR(255) NOT NULL,
	mime_type VARCHAR(100) NOT NULL,
	byte_size BIGINT NOT NULL,
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	PRIMARY KEY (user_id),
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
)""",
        """INSERT INTO user_resume_assets_v2 (user_id, storage_relative_path,
	original_filename, mime_type, byte_size, created_at, updated_at)
	SELECT user_id, storage_relative_path, original_filename, mime_type,
	byte_size, created_at, updated_at FROM user_resume_assets""",
        "DROP TABLE user_resume_assets",
        "ALTER TABLE user_resume_assets_v2 RENAME TO user_resume_assets",
        # ---- user_workflow_preferences (rebuild: user_id PK, drop id/timestamps, CHECKs) ----
        """CREATE TABLE user_workflow_preferences_v2 (
	user_id CHAR(32) NOT NULL,
	workflow_gate_threshold FLOAT DEFAULT (0.5) NOT NULL,
	auto_generate_documents BOOLEAN DEFAULT 0 NOT NULL,
	cover_letter_tone VARCHAR(32) DEFAULT 'professional' NOT NULL,
	resume_length VARCHAR(16) DEFAULT 'concise' NOT NULL,
	preferred_model VARCHAR(64),
	preferred_provider VARCHAR(32),
	PRIMARY KEY (user_id),
	CONSTRAINT ck_prefs_gate_threshold_range CHECK (workflow_gate_threshold BETWEEN 0.0 AND 1.0),
	CONSTRAINT ck_prefs_cover_letter_tone CHECK (cover_letter_tone IN ('professional', 'conversational', 'enthusiastic')),
	CONSTRAINT ck_prefs_resume_length CHECK (resume_length IN ('concise', 'detailed')),
	CONSTRAINT ck_prefs_preferred_provider CHECK (preferred_provider IS NULL OR preferred_provider IN ('gemini', 'openai', 'anthropic', 'ollama')),
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
)""",
        """INSERT INTO user_workflow_preferences_v2 (user_id, workflow_gate_threshold,
	auto_generate_documents, cover_letter_tone, resume_length, preferred_model,
	preferred_provider)
	SELECT user_id, workflow_gate_threshold, auto_generate_documents,
	cover_letter_tone, resume_length, preferred_model, preferred_provider
	FROM user_workflow_preferences""",
        "DROP TABLE user_workflow_preferences",
        "ALTER TABLE user_workflow_preferences_v2 RENAME TO user_workflow_preferences",
        # ---- workflow_sessions (rebuild: session_id PK, drop derived cols, CHECK, +updated index) ----
        """CREATE TABLE workflow_sessions_v2 (
	session_id VARCHAR(36) NOT NULL,
	user_id CHAR(32) NOT NULL,
	workflow_status VARCHAR(50) DEFAULT 'initialized' NOT NULL,
	current_phase VARCHAR(50) DEFAULT 'initialization' NOT NULL,
	current_agent VARCHAR(100),
	agent_status JSON,
	error_messages JSON,
	job_input_data JSON,
	user_data JSON,
	job_analysis JSON,
	company_research JSON,
	profile_matching JSON,
	resume_recommendations JSON,
	cover_letter JSON,
	interview_prep JSON,
	cv_optimization JSON,
	mock_interview JSON,
	hiring_outreach JSON,
	agent_durations JSON,
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	PRIMARY KEY (session_id),
	CONSTRAINT ck_workflow_status CHECK (workflow_status IN ('initialized', 'in_progress', 'awaiting_confirmation', 'analysis_complete', 'completed', 'failed')),
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
)""",
        """INSERT INTO workflow_sessions_v2 (session_id, user_id, workflow_status,
	current_phase, current_agent, agent_status, error_messages, job_input_data,
	user_data, job_analysis, company_research, profile_matching,
	resume_recommendations, cover_letter, interview_prep, cv_optimization,
	mock_interview, hiring_outreach, agent_durations, created_at, updated_at)
	SELECT session_id, user_id, workflow_status, current_phase, current_agent,
	agent_status, error_messages, job_input_data, user_data, job_analysis,
	company_research, profile_matching, resume_recommendations, cover_letter,
	interview_prep, cv_optimization, mock_interview, hiring_outreach,
	agent_durations, created_at, updated_at FROM workflow_sessions""",
        "DROP TABLE workflow_sessions",
        "ALTER TABLE workflow_sessions_v2 RENAME TO workflow_sessions",
        "CREATE INDEX ix_workflow_user_created ON workflow_sessions (user_id, created_at)",
        "CREATE INDEX ix_workflow_user_status ON workflow_sessions (user_id, workflow_status)",
        "CREATE INDEX ix_workflow_user_updated ON workflow_sessions (user_id, updated_at)",
        # ---- job_applications (rebuild: drop match_score, status CHECK, partial indexes) ----
        """CREATE TABLE job_applications_v2 (
	id CHAR(32) NOT NULL,
	user_id CHAR(32) NOT NULL,
	session_id VARCHAR(36),
	job_title VARCHAR(500),
	company_name VARCHAR(500),
	job_url TEXT,
	status VARCHAR(50) DEFAULT 'draft' NOT NULL,
	applied_date DATETIME,
	response_date DATETIME,
	notes TEXT,
	deleted_at DATETIME,
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_job_applications_status CHECK (status IN ('draft', 'processing', 'completed', 'failed', 'applied', 'interview', 'rejected', 'accepted')),
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE,
	FOREIGN KEY(session_id) REFERENCES workflow_sessions (session_id) ON DELETE SET NULL
)""",
        """INSERT INTO job_applications_v2 (id, user_id, session_id, job_title,
	company_name, job_url, status, applied_date, response_date, notes,
	deleted_at, created_at, updated_at)
	SELECT id, user_id, session_id, job_title, company_name, job_url, status,
	applied_date, response_date, notes, deleted_at, created_at, updated_at
	FROM job_applications""",
        "DROP TABLE job_applications",
        "ALTER TABLE job_applications_v2 RENAME TO job_applications",
        "CREATE INDEX ix_job_applications_session_id ON job_applications (session_id)",
        "CREATE INDEX ix_job_applications_user_created_active ON job_applications (user_id, created_at) WHERE deleted_at IS NULL",
        "CREATE INDEX ix_job_applications_user_status_active ON job_applications (user_id, status) WHERE deleted_at IS NULL",
        "CREATE UNIQUE INDEX uq_user_job_company_active ON job_applications (user_id, job_title, company_name) WHERE deleted_at IS NULL",
    ],
    # v3: BYOK key columns for meta/kimi/huggingface + widen prefs provider
    # CHECK to every provider in utils.llm.constants.VALID_LLM_PROVIDERS.
    3: [
        "ALTER TABLE users ADD COLUMN meta_api_key_encrypted TEXT",
        "ALTER TABLE users ADD COLUMN kimi_api_key_encrypted TEXT",
        "ALTER TABLE users ADD COLUMN huggingface_api_key_encrypted TEXT",
        # ---- user_workflow_preferences (rebuild: widen provider CHECK) ----
        """CREATE TABLE user_workflow_preferences_v3 (
	user_id CHAR(32) NOT NULL,
	workflow_gate_threshold FLOAT DEFAULT (0.5) NOT NULL,
	auto_generate_documents BOOLEAN DEFAULT 0 NOT NULL,
	cover_letter_tone VARCHAR(32) DEFAULT 'professional' NOT NULL,
	resume_length VARCHAR(16) DEFAULT 'concise' NOT NULL,
	preferred_model VARCHAR(64),
	preferred_provider VARCHAR(32),
	PRIMARY KEY (user_id),
	CONSTRAINT ck_prefs_gate_threshold_range CHECK (workflow_gate_threshold BETWEEN 0.0 AND 1.0),
	CONSTRAINT ck_prefs_cover_letter_tone CHECK (cover_letter_tone IN ('professional', 'conversational', 'enthusiastic')),
	CONSTRAINT ck_prefs_resume_length CHECK (resume_length IN ('concise', 'detailed')),
	CONSTRAINT ck_prefs_preferred_provider CHECK (preferred_provider IS NULL OR preferred_provider IN ('gemini', 'openai', 'anthropic', 'ollama', 'deepseek', 'glm', 'meta', 'kimi', 'huggingface')),
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
)""",
        """INSERT INTO user_workflow_preferences_v3 (user_id, workflow_gate_threshold,
	auto_generate_documents, cover_letter_tone, resume_length, preferred_model,
	preferred_provider)
	SELECT user_id, workflow_gate_threshold, auto_generate_documents,
	cover_letter_tone, resume_length, preferred_model, preferred_provider
	FROM user_workflow_preferences""",
        "DROP TABLE user_workflow_preferences",
        "ALTER TABLE user_workflow_preferences_v3 RENAME TO user_workflow_preferences",
    ],
    # v4: users rebuild for the local-accounts-only model — drop google_id,
    # is_admin, email_verified(_at); CHECK simplifies to password-required.
    # Legacy Google-only rows (password_hash NULL) get auth_method='local'
    # plus the unusable sentinel '!no-local-password' (login verify treats
    # non-bcrypt hashes as mismatch); the owner sets a real password via
    # scripts/reset_password.py. Fresh shape must match models/database.py.
    4: [
        """CREATE TABLE users_new (
	id CHAR(32) NOT NULL,
	email VARCHAR(255) COLLATE "NOCASE" NOT NULL,
	password_hash VARCHAR(255),
	auth_method VARCHAR(50) DEFAULT 'local' NOT NULL,
	full_name VARCHAR(255) NOT NULL,
	profile_completed BOOLEAN DEFAULT 0 NOT NULL,
	gemini_api_key_encrypted TEXT,
	openai_api_key_encrypted TEXT,
	anthropic_api_key_encrypted TEXT,
	deepseek_api_key_encrypted TEXT,
	glm_api_key_encrypted TEXT,
	meta_api_key_encrypted TEXT,
	kimi_api_key_encrypted TEXT,
	huggingface_api_key_encrypted TEXT,
	last_login DATETIME,
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_users_password_required CHECK (password_hash IS NOT NULL)
)""",
        """INSERT INTO users_new (id, email, password_hash, auth_method, full_name,
	profile_completed, gemini_api_key_encrypted, openai_api_key_encrypted,
	anthropic_api_key_encrypted, deepseek_api_key_encrypted, glm_api_key_encrypted,
	meta_api_key_encrypted, kimi_api_key_encrypted, huggingface_api_key_encrypted,
	last_login, created_at, updated_at)
	SELECT id, email, COALESCE(password_hash, '!no-local-password'), 'local', full_name,
	profile_completed, gemini_api_key_encrypted, openai_api_key_encrypted,
	anthropic_api_key_encrypted, deepseek_api_key_encrypted, glm_api_key_encrypted,
	meta_api_key_encrypted, kimi_api_key_encrypted, huggingface_api_key_encrypted,
	last_login, created_at, updated_at
	FROM users""",
        "DROP TABLE users",
        "ALTER TABLE users_new RENAME TO users",
        "CREATE UNIQUE INDEX ix_users_email ON users (email)",
    ],
    # v5: durable JWT revocation state (restart-safe auth) — per-user
    # invalidation point on users + a revoked-token blocklist table.
    # CREATE ... IF NOT EXISTS: ensure_schema() runs create_all before
    # migrations, which pre-creates revoked_tokens on pre-v5 DBs.
    5: [
        "ALTER TABLE users ADD COLUMN tokens_valid_after DATETIME",
        """CREATE TABLE IF NOT EXISTS revoked_tokens (
	jti VARCHAR(64) NOT NULL,
	expires_at DATETIME NOT NULL,
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	PRIMARY KEY (jti)
)""",
        "CREATE INDEX IF NOT EXISTS ix_revoked_tokens_expires_at ON revoked_tokens (expires_at)",
    ],

    # v6: durable login-lockout counters (restart-safe auth) keyed by
    # normalized email. CREATE TABLE IF NOT EXISTS per the v5 trap above.
    6: [
        """CREATE TABLE IF NOT EXISTS login_lockouts (
	email VARCHAR(255) NOT NULL,
	failed_count INTEGER NOT NULL DEFAULT 0,
	window_expires_at DATETIME NOT NULL,
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	PRIMARY KEY (email)
)""",
    ],
    # v7: BYOK key column for custom OpenAI-compatible API providers
    # and widen the preferred provider CHECK constraint.
    7: [
        "ALTER TABLE users ADD COLUMN custom_api_key_encrypted TEXT",
        """CREATE TABLE user_workflow_preferences_v7 (
	user_id CHAR(32) NOT NULL,
	workflow_gate_threshold FLOAT DEFAULT (0.5) NOT NULL,
	auto_generate_documents BOOLEAN DEFAULT 0 NOT NULL,
	cover_letter_tone VARCHAR(32) DEFAULT 'professional' NOT NULL,
	resume_length VARCHAR(16) DEFAULT 'concise' NOT NULL,
	preferred_model VARCHAR(64),
	preferred_provider VARCHAR(32),
	PRIMARY KEY (user_id),
	CONSTRAINT ck_prefs_gate_threshold_range CHECK (workflow_gate_threshold BETWEEN 0.0 AND 1.0),
	CONSTRAINT ck_prefs_cover_letter_tone CHECK (cover_letter_tone IN ('professional', 'conversational', 'enthusiastic')),
	CONSTRAINT ck_prefs_resume_length CHECK (resume_length IN ('concise', 'detailed')),
	CONSTRAINT ck_prefs_preferred_provider CHECK (preferred_provider IS NULL OR preferred_provider IN ('gemini', 'openai', 'anthropic', 'ollama', 'deepseek', 'glm', 'meta', 'kimi', 'huggingface', 'custom')),
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
)""",
        """INSERT INTO user_workflow_preferences_v7 (user_id, workflow_gate_threshold,
	auto_generate_documents, cover_letter_tone, resume_length,
	preferred_model, preferred_provider)
	SELECT user_id, workflow_gate_threshold, auto_generate_documents,
	cover_letter_tone, resume_length, preferred_model, preferred_provider
	FROM user_workflow_preferences""",
        "DROP TABLE user_workflow_preferences",
        "ALTER TABLE user_workflow_preferences_v7 RENAME TO user_workflow_preferences",
    ],
}



def _validate_migrations() -> None:
    """Raise if MIGRATIONS keys are not exactly 2..CURRENT_VERSION."""
    expected = set(range(LEGACY_BASELINE_VERSION + 1, CURRENT_VERSION + 1))
    if set(MIGRATIONS) != expected:
        raise RuntimeError(
            f"Schema MIGRATIONS must be contiguous {sorted(expected)} "
            f"for CURRENT_VERSION={CURRENT_VERSION}, got {sorted(MIGRATIONS)}"
        )


_validate_migrations()


def _is_memory_url(url: str) -> bool:
    return ":memory:" in url or url.endswith("://") or "mode=memory" in url


def database_path() -> Path:
    """Return the on-disk SQLite path from settings (raises for :memory:)."""
    from config.settings import get_database_settings

    url = make_url(get_database_settings().async_database_url)
    if not url.database or url.database == ":memory:" or _is_memory_url(url.render_as_string()):
        raise RuntimeError("Schema migration requires a file-backed SQLite DATABASE_URL")
    # Strip any query suffix make_url may have merged into the path.
    return Path(re.split(r"[?#]", url.database)[0])


def backup_database(db_path: Path) -> Path | None:
    """Copy the database file into ``<data>/backups`` (keeps BACKUP_KEEP)."""
    if not db_path.exists() or db_path.stat().st_size == 0:
        return None
    from utils.runtime_secrets import get_data_dir

    backup_dir = get_data_dir() / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    target = backup_dir / f"rolemule-{stamp}.db"
    shutil.copy2(db_path, target)
    # Pair the snapshot with the LangGraph checkpoint DB (paused threads
    # are captured against the pre-migration shape): a future migration
    # that reshapes workflow_sessions would otherwise leave threads with
    # no matching snapshot. Callers wal_checkpoint(FULL) before invoking.
    checkpoint_db = db_path.parent / "checkpoints.db"
    if checkpoint_db.exists() and checkpoint_db.stat().st_size > 0:
        shutil.copy2(
            checkpoint_db, backup_dir / f"rolemule-{stamp}-checkpoints.db"
        )
    # Prune by backup stamp (main + paired checkpoints file together),
    # not by raw file count — otherwise pairs get separated.
    _stamps = sorted(
        {
            p.name[len("rolemule-") : -len(".db")].removesuffix("-checkpoints")
            for p in backup_dir.glob("rolemule-*.db")
        }
    )
    for _stamp in _stamps[:-BACKUP_KEEP]:
        (backup_dir / f"rolemule-{_stamp}.db").unlink(missing_ok=True)
        (backup_dir / f"rolemule-{_stamp}-checkpoints.db").unlink(missing_ok=True)
    logger.info("Database backed up to %s", target)
    return target


async def _apply_migration(db_path: Path, statements: list[str], version: int) -> None:
    """Apply one schema version atomically on a dedicated connection.

    Explicit BEGIN IMMEDIATE ... COMMIT with the ``user_version`` stamp
    inside the transaction; any failure rolls back DDL and stamp together
    (SQLAlchemy/aiosqlite would otherwise autocommit DDL statements).

    FK guard: fails only on violations the migration itself introduces
    (per (child, parent) pair counts increasing) — pre-existing orphans
    from older versions are logged and left untouched, never a reason to
    permanently block an upgrade. Counts (not rowids) are compared
    because table-rebuild migrations reassign child rowids.
    """
    import aiosqlite
    from collections import Counter

    def _pair_counts(rows) -> Counter:
        return Counter((row[0], row[2]) for row in rows)

    async with aiosqlite.connect(str(db_path)) as conn:
        await conn.execute("PRAGMA foreign_keys=OFF")
        await conn.execute("PRAGMA busy_timeout=5000")
        try:
            await conn.execute("BEGIN IMMEDIATE")
            before = _pair_counts(
                await conn.execute_fetchall("PRAGMA foreign_key_check")
            )
            for statement in statements:
                await conn.execute(statement)
            after_rows = await conn.execute_fetchall("PRAGMA foreign_key_check")
            after = _pair_counts(after_rows)
            introduced = [
                (pair, after[pair] - before.get(pair, 0))
                for pair in after
                if after[pair] > before.get(pair, 0)
            ]
            if introduced:
                raise RuntimeError(
                    f"Migration to schema v{version} would break foreign keys: "
                    f"{introduced[:3]} (rows: {after_rows[:3]})"
                )
            if before:
                logger.warning(
                    "Migration to schema v%s proceeded with %d pre-existing "
                    "foreign key violation(s) left untouched: %s",
                    version,
                    sum(before.values()),
                    sanitize_log_value(dict(sorted(before.items()))),
                )
            await conn.execute(f"PRAGMA user_version = {int(version)}")
            await conn.execute("COMMIT")
        except Exception:
            try:
                await conn.execute("ROLLBACK")
            except Exception:
                logger.debug("Migration rollback failed (already closed?)", exc_info=True)
            raise
        finally:
            await conn.execute("PRAGMA foreign_keys=ON")


def _detect_shape_version(columns_by_table: dict[str, set[str]]) -> int:
    """Infer the schema shape of an unversioned (``user_version=0``) DB.

    ``create_all`` (test engines, ad-hoc scripts) builds current-shape
    tables without stamping ``user_version``; treating those as legacy v1
    would run the v1→v2 rebuild on a current-shape DB. Sentinel markers:
    v1 has ``workflow_sessions.completed_agents`` /
    ``users.profile_completion_percentage``; v3 added
    ``users.huggingface_api_key_encrypted``; v4 dropped ``users.google_id``;
    v5 added ``users.tokens_valid_after``; v6 added the ``login_lockouts``
    table.
    Extend when CURRENT_VERSION bumps.
    """
    ws_columns = columns_by_table.get("workflow_sessions", set())
    user_columns = columns_by_table.get("users", set())
    if "completed_agents" in ws_columns or "profile_completion_percentage" in user_columns:
        return LEGACY_BASELINE_VERSION
    if "custom_api_key_encrypted" in user_columns:
        # v7 shape built by create_all but never stamped.
        return LEGACY_BASELINE_VERSION + 6
    if "login_lockouts" in columns_by_table:
        # v6 shape built by create_all but never stamped. Pinned to the v6
        # sentinel (not CURRENT_VERSION) so a future schema bump does not
        # mis-stamp a v6-shaped DB as current and skip its migration.
        return LEGACY_BASELINE_VERSION + 5
    if "tokens_valid_after" in user_columns:
        # v5 shape (pre-dates login_lockouts).
        return LEGACY_BASELINE_VERSION + 4
    if "huggingface_api_key_encrypted" in user_columns:
        # v3 shape still carries google_id; v4 dropped it (and has no
        # tokens_valid_after yet, handled above).
        return LEGACY_BASELINE_VERSION + 2 if "google_id" in user_columns else LEGACY_BASELINE_VERSION + 3
    if ws_columns or user_columns:
        return LEGACY_BASELINE_VERSION + 1
    return LEGACY_BASELINE_VERSION


async def ensure_schema(engine) -> None:
    """Create/stamp/upgrade all tables on ``engine`` to CURRENT_VERSION.

    Called by ``utils.database.connect_to_database`` on every boot, so all
    entry paths (Docker, uvicorn, CLI scripts) share one code path.
    """
    from models.database import Base

    async with engine.connect() as conn:
        version = int(await conn.scalar(text("PRAGMA user_version")) or 0)
        existing = {
            row[0]
            for row in (
                await conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type='table'")
                )
            ).all()
        }
        sentinel_columns: dict[str, set[str]] = {}
        for sentinel in ("workflow_sessions", "users", "login_lockouts"):
            if sentinel in existing:
                rows = (
                    await conn.execute(text(f"PRAGMA table_info({sentinel})"))
                ).all()
                sentinel_columns[sentinel] = {row[1] for row in rows}
    if version > CURRENT_VERSION:
        raise RuntimeError(
            f"Database schema version {version} is newer than this build "
            f"({CURRENT_VERSION}). Update RoleMule before starting it."
        )

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    preexisting = bool(existing & set(Base.metadata.tables))
    if not preexisting:
        async with engine.begin() as conn:
            await conn.execute(text(f"PRAGMA user_version = {CURRENT_VERSION}"))
        logger.info("Schema ready at version %s (fresh database)", CURRENT_VERSION)
        return

    baseline = version if version > 0 else _detect_shape_version(sentinel_columns)
    if baseline == CURRENT_VERSION:
        if version != CURRENT_VERSION:
            # Current shape built by create_all but never stamped.
            async with engine.begin() as conn:
                await conn.execute(text(f"PRAGMA user_version = {CURRENT_VERSION}"))
        logger.info("Schema already at version %s", baseline)
        return

    pending = list(range(baseline + 1, CURRENT_VERSION + 1))
    for pending_version in pending:
        if pending_version not in MIGRATIONS:
            raise RuntimeError(
                f"Missing schema migration for version {pending_version} "
                f"(have {sorted(MIGRATIONS)}); refusing to stamp past it."
            )

    from config.settings import get_database_settings

    url = get_database_settings().async_database_url
    if _is_memory_url(url):
        # In-memory DBs are per-connection (NullPool) and only ever built by
        # create_all above at the current shape; stamping is best-effort.
        async with engine.begin() as conn:
            await conn.execute(text(f"PRAGMA user_version = {CURRENT_VERSION}"))
        logger.info("Schema stamped at version %s (in-memory database)", CURRENT_VERSION)
        return

    db_path = database_path()
    async with engine.connect() as conn:
        await conn.execute(text("PRAGMA wal_checkpoint(FULL)"))
    backup_database(db_path)

    for pending_version in pending:
        await _apply_migration(db_path, MIGRATIONS[pending_version], pending_version)
        logger.info("Applied schema version %s", pending_version)
