"""
Database models for RoleMule.
SQLite only (self-hosted build).
"""

import uuid
from datetime import datetime
from typing import Dict, List, Optional, Any
from enum import Enum

from sqlalchemy import (
    JSON,
    String,
    Boolean,
    Integer,
    BigInteger,
    Float,
    DateTime,
    Text,
    ForeignKey,
    Index,
    Uuid,
    CheckConstraint,
)
from sqlalchemy.ext.mutable import MutableDict, MutableList
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    mapped_column,
    relationship,
)
from sqlalchemy.sql import func, text

from utils.json_utils import isoformat_utc


def _json_list() -> MutableList:
    """Mutable JSON list column type (tracks in-place mutations; SQLite TEXT)."""
    return MutableList.as_mutable(JSON())


def _json_dict() -> MutableDict:
    """Mutable JSON dict column type (tracks top-level mutations; SQLite TEXT)."""
    return MutableDict.as_mutable(JSON())


# =============================================================================
# ENUMS
# =============================================================================


class AuthMethod(str, Enum):
    """Authentication method types (local password only — no OAuth)."""

    LOCAL = "local"


class ApplicationStatus(str, Enum):
    """Job application status types."""

    DRAFT = "draft"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    APPLIED = "applied"
    INTERVIEW = "interview"
    REJECTED = "rejected"
    ACCEPTED = "accepted"


class WorkflowStatusEnum(str, Enum):
    """Workflow status types for database."""

    INITIALIZED = "initialized"
    IN_PROGRESS = "in_progress"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    ANALYSIS_COMPLETE = "analysis_complete"
    COMPLETED = "completed"
    FAILED = "failed"


# =============================================================================
# BASE MODEL
# =============================================================================


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy models."""

    pass


# =============================================================================
# MODELS
# =============================================================================


class User(Base):
    """
    User account model - Authentication and basic identity only.

    Stores authentication credentials and basic user information.
    Extended profile data is stored in the UserProfile table.

    Indexes:
        - email (unique): Fast user lookup by email for authentication
    """

    __tablename__ = "users"

    # Primary Key
    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )

    # Authentication Fields
    email: Mapped[str] = mapped_column(
        String(255, collation="NOCASE"), unique=True, nullable=False, index=True
    )
    password_hash: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    auth_method: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default=AuthMethod.LOCAL.value,
        server_default=text("'local'"),
    )
    # Durable per-user JWT invalidation point (schema v5): tokens with
    # iat (whole seconds) strictly before this are rejected. Internal
    # auth state — deliberately absent from to_dict().
    tokens_valid_after: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )

    # User Information
    full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    profile_completed: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("0")
    )


    # API Keys (encrypted BYOK — one column per cloud provider)
    gemini_api_key_encrypted: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, default=None
    )
    openai_api_key_encrypted: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, default=None
    )
    anthropic_api_key_encrypted: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, default=None
    )
    deepseek_api_key_encrypted: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, default=None
    )
    glm_api_key_encrypted: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, default=None
    )
    meta_api_key_encrypted: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, default=None
    )
    kimi_api_key_encrypted: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, default=None
    )
    huggingface_api_key_encrypted: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, default=None
    )
    custom_api_key_encrypted: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, default=None
    )

    # Timestamps
    last_login: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "password_hash IS NOT NULL",
            name="ck_users_password_required",
        ),
    )

    # Relationships with proper cascade
    # Use lazy="noload" for collections to prevent N+1 queries - load explicitly when needed
    profile: Mapped[Optional["UserProfile"]] = relationship(
        "UserProfile",
        back_populates="user",
        uselist=False,
        lazy="selectin",
        cascade="all, delete-orphan",
    )
    applications: Mapped[List["JobApplication"]] = relationship(
        "JobApplication",
        back_populates="user",
        lazy="noload",
        cascade="all, delete-orphan",
    )
    workflow_sessions: Mapped[List["WorkflowSession"]] = relationship(
        "WorkflowSession",
        back_populates="user",
        lazy="noload",
        cascade="all, delete-orphan",
    )
    workflow_preferences: Mapped[Optional["UserWorkflowPreferences"]] = relationship(
        "UserWorkflowPreferences",
        back_populates="user",
        uselist=False,
        lazy="noload",
        cascade="all, delete-orphan",
    )
    resume_asset: Mapped[Optional["UserResumeAsset"]] = relationship(
        "UserResumeAsset",
        back_populates="user",
        uselist=False,
        lazy="noload",
        cascade="all, delete-orphan",
    )

    def to_dict(self) -> Dict[str, Any]:
        """Convert user to dictionary for API responses."""
        return {
            "id": str(self.id),
            "email": self.email,
            "auth_method": self.auth_method,
            "full_name": self.full_name,
            "profile_completed": self.profile_completed,
            "has_gemini_api_key": self.gemini_api_key_encrypted is not None,
            "has_openai_api_key": self.openai_api_key_encrypted is not None,
            "has_anthropic_api_key": self.anthropic_api_key_encrypted is not None,
            "has_deepseek_api_key": self.deepseek_api_key_encrypted is not None,
            "has_glm_api_key": self.glm_api_key_encrypted is not None,
            "has_meta_api_key": self.meta_api_key_encrypted is not None,
            "has_kimi_api_key": self.kimi_api_key_encrypted is not None,
            "has_huggingface_api_key": self.huggingface_api_key_encrypted is not None,
            "has_custom_api_key": self.custom_api_key_encrypted is not None,
            "last_login": isoformat_utc(self.last_login),
            "created_at": isoformat_utc(self.created_at),
            "updated_at": isoformat_utc(self.updated_at),
        }


class PersonalAccessToken(Base):
    """Long-lived personal access token for CLI and automation (hashed at rest)."""

    __tablename__ = "personal_access_tokens"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    token_prefix: Mapped[str] = mapped_column(String(20), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class RevokedToken(Base):
    """Durable JWT blocklist entry (schema v5).

    One row per revoked token ``jti``; ``expires_at`` mirrors the token's
    ``exp`` so rows past expiry no longer revoke anything. The LocalKV
    ``jwt_blocklist:{jti}`` key remains only as an in-process fast path —
    this table is authoritative and survives restarts.
    """

    __tablename__ = "revoked_tokens"

    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class LoginLockout(Base):
    """Durable login-lockout counters (schema v6).

    One row per normalized (lowercased) email — including emails with no
    account, so unknown-user attempts lock identically. ``failed_count``
    counts failures inside the sliding window ending at
    ``window_expires_at`` (refreshed on every failure); count >= threshold
    while the window is live means locked. Logic in ``utils/cache.py``;
    canonical invariants in ``auth-patterns.mdc``. Survives restarts
    (the previous LocalKV counters did not).
    """

    __tablename__ = "login_lockouts"

    email: Mapped[str] = mapped_column(String(255), primary_key=True)
    failed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    window_expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class UserProfile(Base):
    """
    Extended user profile information.

    Stores detailed profile data including work experience, skills,
    and job preferences. JSON sections use mutable JSON columns.

    One-to-one with User: ``user_id`` is both PK and FK (no surrogate id).
    """

    __tablename__ = "user_profiles"

    # Primary Key / Foreign Key to User (1-to-1)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )

    # Basic Information
    city: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    state: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    country: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    professional_title: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    years_experience: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_student: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("0")
    )

    # Contact & application links (autofill, employer forms)
    phone: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    linkedin_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    github_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    portfolio_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)

    # Profile Sections (mutable JSON) - use None as default, not mutable objects.
    # NULL vs [] is meaningful for completion logic (see database-patterns.mdc);
    # mutable types track in-place edits, flag_modified() still needed for
    # nested-dict mutations.
    work_experience: Mapped[Optional[List[Dict[str, Any]]]] = mapped_column(
        _json_list(), nullable=True, default=None
    )
    education: Mapped[Optional[List[Dict[str, Any]]]] = mapped_column(
        _json_list(), nullable=True, default=None
    )
    skills: Mapped[Optional[List[str]]] = mapped_column(
        _json_list(), nullable=True, default=None
    )

    # Job Preferences (mutable JSON)
    desired_salary_range: Mapped[Optional[Dict[str, Any]]] = mapped_column(
        _json_dict(), nullable=True, default=None
    )
    desired_company_sizes: Mapped[Optional[List[str]]] = mapped_column(
        _json_list(), nullable=True, default=None
    )
    job_types: Mapped[Optional[List[str]]] = mapped_column(
        _json_list(), nullable=True, default=None
    )
    work_arrangements: Mapped[Optional[List[str]]] = mapped_column(
        _json_list(), nullable=True, default=None
    )
    willing_to_relocate: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("0")
    )
    requires_visa_sponsorship: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("0")
    )
    work_authorization: Mapped[Optional[str]] = mapped_column(
        String(40), nullable=True, default=None
    )
    has_security_clearance: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("0")
    )
    max_travel_preference: Mapped[Optional[str]] = mapped_column(
        String(50), nullable=True
    )

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    user: Mapped["User"] = relationship("User", back_populates="profile")

    def to_dict(self) -> Dict[str, Any]:
        """Convert profile to dictionary for API responses."""
        return {
            "id": str(self.user_id),
            "user_id": str(self.user_id),
            "city": self.city,
            "state": self.state,
            "country": self.country,
            "professional_title": self.professional_title,
            "years_experience": self.years_experience,
            "summary": self.summary,
            "is_student": self.is_student,
            "phone": self.phone,
            "linkedin_url": self.linkedin_url,
            "github_url": self.github_url,
            "portfolio_url": self.portfolio_url,
            "work_experience": self.work_experience or [],
            "education": self.education or [],
            "skills": self.skills or [],
            "desired_salary_range": self.desired_salary_range or {},
            "desired_company_sizes": self.desired_company_sizes or [],
            "job_types": self.job_types or [],
            "work_arrangements": self.work_arrangements or [],
            "willing_to_relocate": self.willing_to_relocate,
            "requires_visa_sponsorship": self.requires_visa_sponsorship,
            "work_authorization": self.work_authorization,
            "has_security_clearance": self.has_security_clearance,
            "max_travel_preference": self.max_travel_preference,
            "created_at": isoformat_utc(self.created_at),
            "updated_at": isoformat_utc(self.updated_at),
        }


class UserResumeAsset(Base):
    """
    Stored resume file metadata (binary on disk or object storage path).

    One row per user (replaced on re-upload).
    """

    __tablename__ = "user_resume_assets"

    # PK/FK: one asset row per user (replaced on re-upload)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    storage_relative_path: Mapped[str] = mapped_column(String(512), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(100), nullable=False)
    byte_size: Mapped[int] = mapped_column(BigInteger, nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    user: Mapped["User"] = relationship("User", back_populates="resume_asset")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": str(self.user_id),
            "user_id": str(self.user_id),
            "original_filename": self.original_filename,
            "mime_type": self.mime_type,
            "byte_size": self.byte_size,
            "created_at": isoformat_utc(self.created_at),
            "updated_at": isoformat_utc(self.updated_at),
        }


class UserWorkflowPreferences(Base):
    """
    Per-user workflow behaviour preferences.

    1-to-1 with the User table (``user_id`` is PK/FK). Rows are created on
    first PATCH; if no row exists the application falls back to the API
    defaults (mirroring the server defaults below).
    """

    __tablename__ = "user_workflow_preferences"

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )

    # Match-score threshold (0.0–1.0) below which the workflow pauses for
    # user confirmation before continuing with document generation.
    workflow_gate_threshold: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.5, server_default=text("0.5")
    )

    # When True, resume advice + cover letter are generated automatically
    # after company research.  When False (default), they are generated
    # on demand via POST /workflow/{session_id}/generate-documents.
    auto_generate_documents: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )

    # Tone used by the cover letter writer agent.
    # Values: 'professional' | 'conversational' | 'enthusiastic'
    cover_letter_tone: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="professional",
        server_default=text("'professional'"),
    )

    # How detailed the resume advice should be.
    # Values: 'concise' | 'detailed'
    resume_length: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="concise",
        server_default=text("'concise'"),
    )

    # Preferred model for the user's chosen provider.
    # NULL means "use the system default for that provider".
    preferred_model: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True, default=None
    )

    # Required per-user LLM provider (see utils.llm.constants.VALID_LLM_PROVIDERS).
    # NULL means the user has not configured AI yet → CFG_6001.
    preferred_provider: Mapped[Optional[str]] = mapped_column(
        String(32), nullable=True, default=None
    )

    __table_args__ = (
        CheckConstraint(
            "workflow_gate_threshold BETWEEN 0.0 AND 1.0",
            name="ck_prefs_gate_threshold_range",
        ),
        CheckConstraint(
            "cover_letter_tone IN ('professional', 'conversational', 'enthusiastic')",
            name="ck_prefs_cover_letter_tone",
        ),
        CheckConstraint(
            "resume_length IN ('concise', 'detailed')",
            name="ck_prefs_resume_length",
        ),
        CheckConstraint(
            "preferred_provider IS NULL OR preferred_provider IN "
            "('gemini', 'openai', 'anthropic', 'ollama', 'deepseek', 'glm', "
            "'meta', 'kimi', 'huggingface', 'custom')",
            name="ck_prefs_preferred_provider",
        ),
    )

    # Relationship
    user: Mapped["User"] = relationship("User", back_populates="workflow_preferences")

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for API responses and workflow injection."""
        return {
            "workflow_gate_threshold": self.workflow_gate_threshold,
            "auto_generate_documents": self.auto_generate_documents,
            "cover_letter_tone": self.cover_letter_tone,
            "resume_length": self.resume_length,
            "preferred_model": self.preferred_model,
            "preferred_provider": self.preferred_provider,
        }


class WorkflowSession(Base):
    """
    Workflow processing session.

    Stores the state and results of a job application workflow,
    including all agent outputs. Result blobs use mutable JSON columns.

    ``session_id`` is the single identity (PK); completed/failed agent
    lists are derived from ``agent_status`` on read, processing times
    from ``created_at``/``updated_at`` — none of them are stored.

    Indexes:
        - ix_workflow_user_status: Composite for filtering user's sessions by status
        - ix_workflow_user_created: Composite for listing user's recent sessions
        - ix_workflow_user_updated: Composite for history sort by update time
    """

    __tablename__ = "workflow_sessions"

    # Primary Key — the only workflow identifier (also the FK target from
    # job_applications.session_id).
    session_id: Mapped[str] = mapped_column(
        String(36), primary_key=True
    )

    # Foreign Key to User
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )

    # Workflow Control and Status
    workflow_status: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default=WorkflowStatusEnum.INITIALIZED.value,
        server_default=text("'initialized'"),
    )
    current_phase: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default="initialization",
        server_default=text("'initialization'"),
    )
    current_agent: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)

    # Agent Status Tracking (mutable JSON) - use None as default
    agent_status: Mapped[Optional[Dict[str, str]]] = mapped_column(
        _json_dict(), nullable=True, default=None
    )

    # Error Handling (mutable JSON)
    error_messages: Mapped[Optional[List[str]]] = mapped_column(
        _json_list(), nullable=True, default=None
    )

    # Input Data (mutable JSON): job text/metadata + profile snapshot at run time
    job_input_data: Mapped[Optional[Dict[str, Any]]] = mapped_column(
        _json_dict(), nullable=True, default=None
    )
    user_data: Mapped[Optional[Dict[str, Any]]] = mapped_column(
        _json_dict(), nullable=True, default=None
    )

    # Agent Processing Results (mutable JSON for complex nested data)
    job_analysis: Mapped[Optional[Dict[str, Any]]] = mapped_column(
        _json_dict(), nullable=True, default=None
    )
    company_research: Mapped[Optional[Dict[str, Any]]] = mapped_column(
        _json_dict(), nullable=True, default=None
    )
    profile_matching: Mapped[Optional[Dict[str, Any]]] = mapped_column(
        _json_dict(), nullable=True, default=None
    )
    resume_recommendations: Mapped[Optional[Dict[str, Any]]] = mapped_column(
        _json_dict(), nullable=True, default=None
    )
    cover_letter: Mapped[Optional[Dict[str, Any]]] = mapped_column(
        _json_dict(), nullable=True, default=None
    )

    # Interview Prep (generated on-demand after workflow completion)
    interview_prep: Mapped[Optional[Dict[str, Any]]] = mapped_column(
        _json_dict(), nullable=True, default=None
    )

    # CV Optimization Loop (generated on-demand after workflow completion)
    cv_optimization: Mapped[Optional[Dict[str, Any]]] = mapped_column(
        _json_dict(), nullable=True, default=None
    )

    # Conversational mock interview practice (on-demand; HR / Pro / Manager)
    mock_interview: Mapped[Optional[Dict[str, Any]]] = mapped_column(
        _json_dict(), nullable=True, default=None
    )

    # Hiring outreach — public-web contact finder + drafts (on-demand; no LinkedIn)
    hiring_outreach: Mapped[Optional[Dict[str, Any]]] = mapped_column(
        _json_dict(), nullable=True, default=None
    )

    # Per-agent wall-clock durations (milliseconds, as written by the workflow) for status display/logging
    agent_durations: Mapped[Optional[Dict[str, float]]] = mapped_column(
        _json_dict(), nullable=True, default=None
    )

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    user: Mapped["User"] = relationship("User", back_populates="workflow_sessions")
    application: Mapped[Optional["JobApplication"]] = relationship(
        "JobApplication", back_populates="workflow_session", uselist=False
    )

    # Composite Indexes for common query patterns + status CHECK
    __table_args__ = (
        CheckConstraint(
            "workflow_status IN ('initialized', 'in_progress', "
            "'awaiting_confirmation', 'analysis_complete', 'completed', 'failed')",
            name="ck_workflow_status",
        ),
        # For filtering user's sessions by status (e.g., "show my in-progress workflows")
        Index("ix_workflow_user_status", "user_id", "workflow_status"),
        # For listing user's recent sessions ordered by time
        Index("ix_workflow_user_created", "user_id", "created_at"),
        # For history sort by last update
        Index("ix_workflow_user_updated", "user_id", "updated_at"),
    )

    def agents_with_status(self, status: str) -> List[str]:
        """Agent names whose ``agent_status`` value equals ``status``."""
        return [
            name
            for name, value in (self.agent_status or {}).items()
            if str(value) == status
        ]

    def to_dict(self) -> Dict[str, Any]:
        """Convert workflow session to dictionary for API responses."""
        terminal = self.workflow_status in ("completed", "failed")
        return {
            "id": self.session_id,
            "session_id": self.session_id,
            "user_id": str(self.user_id),
            "workflow_status": self.workflow_status,
            "current_phase": self.current_phase,
            "current_agent": self.current_agent,
            "agent_status": self.agent_status or {},
            "completed_agents": self.agents_with_status("completed"),
            "failed_agents": self.agents_with_status("failed"),
            "error_messages": self.error_messages or [],
            "warning_messages": [],
            "job_input_data": self.job_input_data or {},
            "user_data": self.user_data or {},
            "job_analysis": self.job_analysis or {},
            "company_research": self.company_research or {},
            "profile_matching": self.profile_matching or {},
            "resume_recommendations": self.resume_recommendations or {},
            "cover_letter": self.cover_letter or {},
            "interview_prep": self.interview_prep or {},
            "cv_optimization": self.cv_optimization or {},
            "mock_interview": self.mock_interview or {},
            "hiring_outreach": self.hiring_outreach or {},
            "processing_start_time": isoformat_utc(self.created_at),
            "processing_end_time": (
                isoformat_utc(self.updated_at) if terminal else None
            ),
            "created_at": isoformat_utc(self.created_at),
            "updated_at": isoformat_utc(self.updated_at),
        }


class JobApplication(Base):
    """
    Job application document.

    Stores essential job tracking information and references the workflow session
    for AI-generated content and analysis. This design reduces data duplication
    and ensures a single source of truth for workflow results.

    Indexes (all user-scoped composites are partial on ``deleted_at IS NULL``
    because every read path filters out soft-deleted rows):
        - session_id: Link to workflow session
        - ix_job_applications_user_status_active: user's applications by status
        - ix_job_applications_user_created_active: user's recent applications
        - uq_user_job_company_active: partial unique dedupe guard (app layer
          owns normalization; NULL title/company never conflict in SQLite)

    Note: there is deliberately no ``match_score`` column — the score lives
    in ``workflow_sessions.profile_matching`` and list responses already
    load the session, so a denormalized copy bought nothing.
    """

    __tablename__ = "job_applications"

    # Primary Key
    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )

    # Foreign Keys
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    session_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("workflow_sessions.session_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    # Job Information
    job_title: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    company_name: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    job_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Application Status Tracking
    status: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default=ApplicationStatus.DRAFT.value,
        server_default=text("'draft'"),
    )
    applied_date: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    response_date: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # User Notes - personal notes about this application
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Soft delete — set instead of hard DELETE to preserve audit history
    deleted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    user: Mapped["User"] = relationship("User", back_populates="applications")
    workflow_session: Mapped[Optional["WorkflowSession"]] = relationship(
        "WorkflowSession", back_populates="application"
    )

    # Constraints and Indexes
    __table_args__ = (
        CheckConstraint(
            "status IN ('draft', 'processing', 'completed', 'failed', "
            "'applied', 'interview', 'rejected', 'accepted')",
            name="ck_job_applications_status",
        ),
        # Partial unique index — only active (non-deleted) applications are
        # constrained, so a soft-deleted slot can be reused. Raw-value match:
        # case/whitespace variants and NULLs are deduped by the app layer.
        Index(
            "uq_user_job_company_active",
            "user_id",
            "job_title",
            "company_name",
            unique=True,
            sqlite_where=text("deleted_at IS NULL"),
        ),
        # For filtering user's active applications by status ("show my interviews")
        Index(
            "ix_job_applications_user_status_active",
            "user_id",
            "status",
            sqlite_where=text("deleted_at IS NULL"),
        ),
        # For listing user's recent active applications
        Index(
            "ix_job_applications_user_created_active",
            "user_id",
            "created_at",
            sqlite_where=text("deleted_at IS NULL"),
        ),
    )

    def to_dict(self) -> Dict[str, Any]:
        """Convert application to dictionary for API responses."""
        return {
            "id": str(self.id),
            "user_id": str(self.user_id),
            "session_id": self.session_id,
            "job_title": self.job_title,
            "company_name": self.company_name,
            "job_url": self.job_url,
            "status": self.status,
            "applied_date": isoformat_utc(self.applied_date),
            "response_date": (
                isoformat_utc(self.response_date)
            ),
            "notes": self.notes,
            "created_at": isoformat_utc(self.created_at),
            "updated_at": isoformat_utc(self.updated_at),
        }


# =============================================================================
# HELPER FUNCTIONS
# =============================================================================


def uuid_to_str(uid: uuid.UUID) -> Optional[str]:
    """Convert UUID to string safely."""
    return str(uid) if uid else None


def str_to_uuid(uid_str: str) -> Optional[uuid.UUID]:
    """Convert string to UUID safely."""
    if not uid_str:
        return None
    try:
        return uuid.UUID(uid_str)
    except (ValueError, TypeError):
        return None
