"""
REST API endpoints for managing workflow processing.
Provides endpoints for starting, monitoring, and managing job application workflows.
"""

import hashlib
import re
import unicodedata
import uuid
from datetime import datetime, timezone
import logging
import asyncio
from typing import Dict, Any, List, Optional
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    status,
    BackgroundTasks,
    UploadFile,
    File,
    Form,
    Response,
)
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, and_, update, func
from sqlalchemy.orm import selectinload
from sqlalchemy.exc import IntegrityError

from utils.auth import get_current_user, get_current_user_with_complete_profile
from utils.database import get_database, get_session
from utils.json_utils import isoformat_utc
from utils.llm import (
    is_llm_quota_or_rate_limit_exception,
    user_facing_message_from_llm_exception,
)
from config.settings import get_settings
from utils.cache import (
    get_cached_workflow_state,
    cache_workflow_state,
    invalidate_workflow_state,
    check_rate_limit,
    check_rate_limit_with_headers,
)
from workflows.state_schema import (
    WorkflowPhase,
    WorkflowStatus,
    InputMethod,
)
from workflows.job_application_workflow import JobApplicationWorkflow
from api.websocket import (
    broadcast_workflow_resumed,
    broadcast_document_generation_started,
    broadcast_workflow_error,
)
from models.database import (
    ApplicationStatus,
    JobApplication,
    WorkflowSession,
    UserProfile,
    User,
)
from utils.error_responses import (
    APIError,
    ErrorCode,
    conflict_error,
    internal_error,
    not_found_error,
    rate_limit_error,
    validation_error,
)
from utils.security import sanitize_llm_output
from utils.application_dedupe import normalize_title_company_key as _normalize_title_company_key
from utils.resume_parser import extract_text_from_docx, extract_text_from_pdf
from utils.logging_config import mask_email as _mask_email, sanitize_log_value

# =============================================================================
# CONSTANTS AND CONFIGURATION
# =============================================================================

# URL validation
MIN_URL_LENGTH: int = 10
MAX_URL_LENGTH: int = 2000
MAX_TEXT_LENGTH: int = 50000


def _is_http_or_https_url(url: str) -> bool:
    """Return True when url uses http(s) and has a host (not substring-only checks)."""
    parsed = urlparse(url.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _validate_workflow_job_url(v: Optional[str]) -> Optional[str]:
    """Validate URL format and ensure it uses http:// or https://."""
    if v is None:
        return v
    trimmed = v.strip()
    if not _is_http_or_https_url(trimmed):
        raise ValueError("URL must start with http:// or https://")
    return trimmed

# File processing
MAX_FILE_SIZE: int = 5 * 1024 * 1024  # 5 MB
MIN_EXTRACTED_JOB_FILE_TEXT_LEN: int = 50
ALLOWED_FILE_TYPES: List[str] = [
    "application/pdf",
    "text/plain",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
]
ALLOWED_FILE_EXTENSIONS: List[str] = [".pdf", ".txt", ".docx"]

# Magic bytes for MIME-type validation (prevents extension spoofing)
_JOB_FILE_MAGIC: Dict[str, Optional[bytes]] = {
    ".pdf": b"%PDF",
    ".txt": None,  # UTF-8 text has no fixed signature
    ".docx": b"PK\x03\x04",  # Office Open XML (ZIP) — same signature as resume DOCX
}

# Status mapping
STATUS_DISPLAY_MAP: Dict[str, str] = {
    "initialized": "Starting",
    "in_progress": "In Progress",
    "completed": "Completed",
    "failed": "Failed",
    "awaiting_confirmation": "Awaiting Confirmation",
    "analysis_complete": "Analysis Complete",
}

# =============================================================================
# GLOBAL VARIABLES
# =============================================================================

logger: logging.Logger = logging.getLogger(__name__)
settings = get_settings()
router: APIRouter = APIRouter()


# =============================================================================
# HELPER FUNCTIONS
# =============================================================================


def _job_text_from_uploaded_file(file_content: bytes, matched_ext: str) -> str:
    """
    Turn uploaded job file bytes into plain text for the workflow.

    PDFs must be parsed with a PDF text extractor (pypdf) — raw UTF-8 decoding
    of PDF bytes does not expose the visible job text to the LLM.
    """
    if matched_ext == ".pdf":
        try:
            text = extract_text_from_pdf(file_content)
        except ValueError as e:
            logger.debug('PDF text extraction failed for job upload: %s', sanitize_log_value(e), exc_info=True)
            raise validation_error(
                "Could not read text from this PDF. If it is a scanned document, "
                "try pasting the job description as text instead."
            ) from e
        text = text.strip()
        if len(text) < MIN_EXTRACTED_JOB_FILE_TEXT_LEN:
            raise validation_error(
                "Could not extract enough text from this PDF. It may be image-only or "
                "protected. Try pasting the job description as text."
            )
        return text
    if matched_ext == ".txt":
        text = file_content.decode("utf-8").strip()
        if len(text) < MIN_EXTRACTED_JOB_FILE_TEXT_LEN:
            raise validation_error("Job description file is too short.")
        return text
    if matched_ext == ".docx":
        try:
            text = extract_text_from_docx(file_content)
        except ValueError as e:
            logger.debug('DOCX text extraction failed for job upload: %s', sanitize_log_value(e), exc_info=True)
            raise validation_error(
                "Could not read text from this Word file. Try pasting the job description as text "
                "or exporting as PDF."
            ) from e
        text = text.strip()
        if len(text) < MIN_EXTRACTED_JOB_FILE_TEXT_LEN:
            raise validation_error(
                "Could not extract enough text from this document. Try pasting the full job posting."
            )
        return text
    raise validation_error(f"Unsupported job file type: {matched_ext}")


def _job_text_from_uploaded_file_with_ext(
    file_content: bytes,
    matched_ext: Optional[str],
) -> str:
    """Extract job text from an uploaded file; ``matched_ext`` must match the upload."""
    if not matched_ext:
        raise validation_error("Invalid file upload state.")
    return _job_text_from_uploaded_file(file_content, matched_ext)


def _agent_error_message(exc: Exception, fallback: str, *, debug: bool = False) -> str:
    """
    User-safe agent failure text.

    The mapped friendly message passes through whenever the mapper
    transformed the error (quota / invalid-key / model guidance);
    unmapped errors fall back to the generic caller-supplied text.
    ``debug`` returns the raw exception text for LIVE responses only —
    callers that persist the message into error_messages must pass
    ``debug=False`` (persisted text is served later, possibly with
    debug off, so raw provider payloads must never be stored).
    """
    if debug:
        return str(exc)
    friendly = user_facing_message_from_llm_exception(exc)
    if friendly != str(exc):
        return friendly
    return fallback


def _raise_if_agent_soft_failure(payload: Dict[str, Any]) -> None:
    """
    Raise when an agent returned an error blob (quota, timeout, etc.) instead of real output.

    Prevents persisting fallback JSON that the dashboard would render as partial resume tips.
    """
    if not isinstance(payload, dict):
        return

    check: Dict[str, Any] = payload
    nested = payload.get("comprehensive_advice")
    if isinstance(nested, dict):
        check = nested

    if not (check.get("error") or check.get("parse_error")):
        return

    raw = str(check.get("error_message") or "Generation failed")
    exc = Exception(raw)
    message = user_facing_message_from_llm_exception(exc)
    if is_llm_quota_or_rate_limit_exception(exc):
        raise rate_limit_error(message)
    raise APIError(
        ErrorCode.EXTERNAL_SERVICE_ERROR,
        message,
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
    )


def _safe_error_msg(exc: Exception, debug: bool = False) -> str:
    """
    Return a client-safe error message from an exception.
    In debug mode returns the raw str(exc); in production returns Gemini quota
    guidance when applicable, otherwise a generic retry message.
    """
    return _agent_error_message(
        exc,
        "Workflow processing failed due to an internal error. Please try again.",
        debug=debug,
    )


async def _soft_delete_job_application_for_failed_workflow(
    db: AsyncSession,
    session_id: str,
) -> None:
    """
    Remove the dashboard card for a failed analysis (soft-delete).

    Workflow sessions keep error details for support; job_applications rows are
    hidden from list/stats like user-initiated deletes.
    """
    now = datetime.now(timezone.utc)
    await db.execute(
        update(JobApplication)
        .where(
            JobApplication.session_id == session_id,
            JobApplication.deleted_at.is_(None),
        )
        .values(
            deleted_at=now,
            status=ApplicationStatus.FAILED.value,
            updated_at=now,
        )
    )


_WORKFLOW_SESSION_AGENT_OUTPUT_COLUMNS = (
    "job_analysis",
    "company_research",
    "profile_matching",
    "resume_recommendations",
    "cover_letter",
)


def _strip_agent_outputs_on_session_model(workflow_session: WorkflowSession) -> None:
    """Clear persisted agent JSONB blobs when a workflow fails (no partial results)."""
    from sqlalchemy.orm.attributes import flag_modified

    for col in _WORKFLOW_SESSION_AGENT_OUTPUT_COLUMNS:
        setattr(workflow_session, col, None)
        flag_modified(workflow_session, col)


# Same user-facing copy as POST /workflow/start RES_3002 and analyzer-time dedupe.
_DUPLICATE_JOB_CONSTRAINT_MESSAGE = (
    "You already have an application for this job. Open it from your dashboard, "
    "or delete the old one first if you want to start over."
)


async def _revert_workflow_session_after_duplicate_job_constraint(
    db: AsyncSession,
    session_id: str,
) -> Optional[str]:
    """
    The workflow session row was already committed as COMPLETED with agent outputs, but
    the follow-up ``job_applications`` update hit ``uq_user_job_company``. Revert the
    session to failed and strip JSONB so we do not leave a duplicate visible via analysis
    fallbacks.
    """
    from sqlalchemy.orm.attributes import flag_modified

    result = await db.execute(
        select(WorkflowSession).where(WorkflowSession.session_id == session_id)
    )
    ws = result.scalar_one_or_none()
    if not ws:
        return None
    ws.workflow_status = WorkflowStatus.FAILED.value
    ws.current_phase = WorkflowPhase.ERROR.value
    msgs = list(ws.error_messages or [])
    if _DUPLICATE_JOB_CONSTRAINT_MESSAGE not in msgs:
        msgs.append(_DUPLICATE_JOB_CONSTRAINT_MESSAGE)
    ws.error_messages = msgs
    flag_modified(ws, "error_messages")
    _strip_agent_outputs_on_session_model(ws)
    return str(ws.user_id)


def get_user_uuid(current_user: Dict[str, Any]) -> uuid.UUID:
    """Extract and convert user ID to UUID."""
    user_id = current_user.get("id") or current_user.get("_id")
    if isinstance(user_id, str):
        return uuid.UUID(user_id)
    return user_id


def _canonical_job_url(url: str) -> str:
    """
    Normalize job posting URLs for duplicate detection.

    Lowercases scheme and host, trims trailing slashes on the path, drops URL
    fragments, and strips common tracking query parameters so two links to the
    same posting are more likely to match.
    """
    raw = (url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "https").lower()
    netloc = (parsed.netloc or "").lower()
    path = (parsed.path or "").rstrip("/")
    query_str = ""
    if parsed.query:
        qs = parse_qs(parsed.query, keep_blank_values=True)
        noise = frozenset(
            k.lower()
            for k in qs
            if k.lower().startswith("utm_")
            or k.lower()
            in {
                "gclid",
                "fbclid",
                "igshid",
                "mc_eid",
                "_ga",
                "ref",
            }
        )
        filtered: list[tuple[str, str]] = []
        for k in sorted(qs.keys()):
            if k.lower() in noise:
                continue
            for v in qs[k]:
                filtered.append((k, v))
        query_str = urlencode(filtered, doseq=True) if filtered else ""
    return urlunparse((scheme, netloc, path, "", query_str, ""))


# Minimum length before we trust a content hash for deduplication (avoids collisions on tiny inputs).
_MIN_JOB_CONTENT_FINGERPRINT_CHARS: int = 80


def _fingerprint_job_content(raw: Optional[str]) -> Optional[str]:
    """
    Stable SHA-256 hex digest of normalized job posting text (manual / file / extension).

    Used to block starting a second workflow when the user pastes the same posting twice
    without a URL or pre-detected title/company (cases the DB unique index does not catch
    until after analysis).

    Normalization aligns extension-extracted text with manual paste (Unicode NFKC,
    strip zero-width characters, collapse whitespace).
    """
    if not raw or not isinstance(raw, str):
        return None
    text = unicodedata.normalize("NFKC", raw)
    text = re.sub(r"[\u200b-\u200d\ufeff\u2060]", "", text)
    normalized = " ".join(text.strip().lower().split())
    if len(normalized) < _MIN_JOB_CONTENT_FINGERPRINT_CHARS:
        return None
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


_MAX_DETECTED_TITLE_LEN = 200
_MAX_DETECTED_COMPANY_LEN = 200
_PROSE_TITLE_PREFIXES = (
    "about ",
    "at ",
    "we ",
    "join ",
    "since ",
    "our ",
    "the ",
    "as a ",
)
_UI_CHROME_TITLE_LITERALS = frozenset({
    "show more",
    "show less",
    "see more",
    "easy apply",
    "apply now",
    "show more options",
})


def _sanitize_detected_job_title(raw: Optional[str]) -> Optional[str]:
    """Drop extension heuristics that are clearly job-body prose, not a title label."""
    if not raw:
        return None
    s = " ".join(str(raw).strip().split())
    if len(s) < 3 or len(s) > _MAX_DETECTED_TITLE_LEN:
        return None
    lower = s.lower()
    if lower in _UI_CHROME_TITLE_LITERALS:
        return None
    if any(lower.startswith(prefix) for prefix in _PROSE_TITLE_PREFIXES):
        return None
    if s.count(".") + s.count("!") > 1:
        return None
    return s[:500]


def _sanitize_detected_company_name(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    s = " ".join(str(raw).strip().split())
    if not s:
        return None
    return s[:_MAX_DETECTED_COMPANY_LEN]


async def _find_duplicate_active_application(
    db: AsyncSession,
    user_id: uuid.UUID,
    effective_job_url: Optional[str],
    detected_title: Optional[str],
    detected_company: Optional[str],
    content_fingerprint: Optional[str],
) -> Optional[JobApplication]:
    """
    If the user already has a non-deleted application for the same job URL, the same
    title+company pair, or the same normalized job text (fingerprint), return that row.
    """
    if effective_job_url:
        canon = _canonical_job_url(effective_job_url)
        if canon:
            res = await db.execute(
                select(JobApplication).where(
                    JobApplication.user_id == user_id,
                    JobApplication.deleted_at.is_(None),
                    JobApplication.job_url.isnot(None),
                )
            )
            for row in res.scalars().all():
                if _canonical_job_url(row.job_url or "") == canon:
                    return row

    key = _normalize_title_company_key(detected_title, detected_company)
    if key is not None:
        # Compare in Python (like the URL path above): SQLite's lower() is
        # ASCII-only and trim() does not collapse internal whitespace, while
        # _normalize_title_company_key does both (casefold + split/join).
        # The candidate set is one user's applications, so this stays cheap.
        res2 = await db.execute(
            select(JobApplication).where(
                JobApplication.user_id == user_id,
                JobApplication.deleted_at.is_(None),
                JobApplication.job_title.isnot(None),
                JobApplication.company_name.isnot(None),
            )
        )
        for row in res2.scalars().all():
            if _normalize_title_company_key(row.job_title, row.company_name) == key:
                return row

    if content_fingerprint:
        res3 = await db.execute(
            select(JobApplication)
            .join(
                WorkflowSession,
                JobApplication.session_id == WorkflowSession.session_id,
            )
            .where(
                JobApplication.user_id == user_id,
                JobApplication.deleted_at.is_(None),
                # JSON subscript compiles to json_extract() on SQLite
                # (contains() would degrade to a fragile LIKE on JSON text).
                WorkflowSession.job_input_data["content_fingerprint"].as_string()
                == content_fingerprint,
            )
            .limit(1)
        )
        return res3.scalar_one_or_none()

    return None


# =============================================================================
# REQUEST/RESPONSE MODELS
# =============================================================================


class WorkflowStartRequest(BaseModel):
    """Request model for starting a workflow."""

    job_url: Optional[str] = Field(
        None,
        min_length=MIN_URL_LENGTH,
        max_length=MAX_URL_LENGTH,
        description="Job posting URL from any job board or company careers page",
    )
    job_text: Optional[str] = Field(
        None,
        max_length=MAX_TEXT_LENGTH,
        description="Job posting text content",
    )
    # Extension-specific fields
    source: Optional[str] = Field(
        None,
        max_length=50,
        description="Source of the job data (e.g., 'extension', 'web')",
    )
    source_url: Optional[str] = Field(
        None,
        max_length=MAX_URL_LENGTH,
        description="URL where the job content was extracted from (for extension)",
    )
    detected_title: Optional[str] = Field(
        None,
        max_length=200,
        description="Job title detected by the extension",
    )
    detected_company: Optional[str] = Field(
        None,
        max_length=200,
        description="Company name detected by the extension",
    )

    validate_url = field_validator("job_url")(_validate_workflow_job_url)


class WorkflowStatusResponse(BaseModel):
    """Response model for workflow status."""

    session_id: str = Field(..., description="Workflow session ID")
    status: str = Field(
        ...,
        description="Current workflow status (initialized, running, completed, failed, awaiting_confirmation)",
    )
    status_display: str = Field(
        ..., description="Human-readable status for display"
    )
    current_phase: str = Field(..., description="Current workflow phase")
    current_agent: Optional[str] = Field(None, description="Currently executing agent")
    agent_status: Dict[str, str] = Field(
        default_factory=dict, description="Status of each agent"
    )
    completed_agents: List[str] = Field(
        default_factory=list, description="List of completed agents"
    )
    error_messages: List[str] = Field(
        default_factory=list, description="Any error messages"
    )
    progress_percentage: int = Field(
        ..., description="Overall progress percentage (0-100)"
    )
    started_at: Optional[str] = Field(None, description="Workflow start time")
    completed_at: Optional[str] = Field(None, description="Workflow completion time")
    agent_durations: Dict[str, float] = Field(
        default_factory=dict, description="Duration of each agent in milliseconds"
    )


class WorkflowStartResponse(BaseModel):
    """Response model for workflow start."""

    session_id: str = Field(..., description="Created workflow session ID")
    status: str = Field(..., description="Initial status (initialized)")
    message: str = Field(..., description="Status message")


class WorkflowResultsResponse(BaseModel):
    """Response model for workflow results."""

    session_id: str = Field(..., description="Workflow session ID")
    status: str = Field(..., description="Final workflow status")
    job_url: Optional[str] = Field(None, description="Original job posting URL")
    application_id: Optional[str] = Field(None, description="Associated application ID")
    job_analysis: Optional[Dict[str, Any]] = Field(
        None, description="Job analysis results"
    )
    company_research: Optional[Dict[str, Any]] = Field(
        None, description="Company research results"
    )
    profile_matching: Optional[Dict[str, Any]] = Field(
        None, description="Profile matching results"
    )
    resume_recommendations: Optional[Dict[str, Any]] = Field(
        None, description="Resume recommendations"
    )
    cover_letter: Optional[Dict[str, Any]] = Field(
        None, description="Generated cover letter"
    )
    notes: Optional[str] = Field(None, description="User's personal notes")
    application_company_name: Optional[str] = Field(
        None,
        description="Company name on the job_applications row (dashboard card label)",
    )
    detected_company: Optional[str] = Field(
        None,
        description="Company from optional submit header / extension metadata",
    )
    error_messages: List[str] = Field(
        default_factory=list, description="Any error messages from workflow"
    )


class WorkflowContinueResponse(BaseModel):
    """Response model for workflow continuation after gate decision."""

    session_id: str = Field(..., description="Workflow session ID")
    status: str = Field(..., description="Workflow status after continuation")
    message: str = Field(..., description="Status message")


class RegenerateCoverLetterResponse(BaseModel):
    """Response model for cover letter regeneration."""

    session_id: str = Field(..., description="Workflow session ID")
    cover_letter: Dict[str, Any] = Field(..., description="Regenerated cover letter")
    message: str = Field(..., description="Status message")


class RegenerateAgentResponse(BaseModel):
    """Generic response model for agent regeneration."""

    session_id: str = Field(..., description="Workflow session ID")
    result: Dict[str, Any] = Field(..., description="Regenerated agent output")
    message: str = Field(..., description="Status message")


# =============================================================================
# API ENDPOINTS
# =============================================================================


@router.post("/start", response_model=WorkflowStartResponse)
async def start_workflow(
    background_tasks: BackgroundTasks,
    response: Response,
    request: WorkflowStartRequest = None,
    job_file: UploadFile = File(None),
    job_url: Optional[str] = Form(None, max_length=MAX_URL_LENGTH),
    job_text: Optional[str] = Form(None, max_length=MAX_TEXT_LENGTH),
    detected_title_form: Optional[str] = Form(None, alias="detected_title", max_length=200),
    detected_company_form: Optional[str] = Form(None, alias="detected_company", max_length=200),
    source_form: Optional[str] = Form(None, alias="source", max_length=50),
    source_url_form: Optional[str] = Form(None, alias="source_url", max_length=MAX_URL_LENGTH),
    current_user: Dict[str, Any] = Depends(get_current_user_with_complete_profile),
    db: AsyncSession = Depends(get_database),
    http_request: Request = None,
) -> WorkflowStartResponse:
    """Start a new job application workflow with rate limiting."""
    # JSON-body fallback (before the try, so RequestValidationError keeps
    # its standard 422 shape): this endpoint mixes Form/File params, so
    # FastAPI parses requests as multipart and silently ignores
    # application/json bodies (request arrives as None). Clients that POST
    # JSON (extension service worker) get parsed manually here.
    if request is None and http_request is not None:
        _ctype = (http_request.headers.get("content-type") or "").lower()
        if _ctype.startswith("application/json"):
            try:
                _raw = await http_request.json()
                request = WorkflowStartRequest(**_raw) if isinstance(_raw, dict) else None
            except ValidationError as _ve:
                raise RequestValidationError(_ve.errors())
            except Exception:
                request = None

    user_id = None
    # Only the request that actually acquired the creation lock may delete
    # it — a concurrent request rejected by the lock must not release the
    # legitimate holder's lock from its error handler.
    _wf_lock_acquired = False
    try:
        user_id = get_user_uuid(current_user)
        
        # Rate limiting: 30 workflows per hour per user (with headers).
        # Identifier includes policy version so Redis counters reset when the limit changes.
        rate_result = await check_rate_limit_with_headers(
            identifier=f"{user_id}:workflow_start:30ph",
            limit=30,
            window_seconds=3600,  # 1 hour
        )
        
        # Add rate limit headers to response
        for header, value in rate_result.get_headers().items():
            response.headers[header] = value
        
        if not rate_result.allowed:
            raise rate_limit_error(f"Rate limit exceeded. Maximum 30 workflows per hour. Resets in {rate_result.reset_seconds} seconds.", retry_after=rate_result.reset_seconds)

        # Concurrency guard: prevent two simultaneous start_workflow calls for the
        # same user (would create duplicate sessions and consume double LLM credits).
        try:
            from utils.local_kv import get_redis_client as _get_wf_rc
            from utils.error_responses import APIError as _APIError
            _wf_rc = await _get_wf_rc()
            if _wf_rc:
                _lock_key = f"workflow_creating:{user_id}"
                _acquired = await _wf_rc.set(_lock_key, "1", nx=True, ex=10)
                _wf_lock_acquired = bool(_acquired)
                if not _acquired:
                    raise rate_limit_error("A workflow is already being created. Please wait a moment.", retry_after=10)
        except _APIError:
            raise
        except Exception as _lock_err:
            logger.warning(
                "Could not acquire workflow-creation lock for %s: %s",
                sanitize_log_value(user_id),
                sanitize_log_value(_lock_err),
            )
            # Fail open (best-effort) — proceed without the lock if Redis is unavailable

        # Resolve input from multiple sources
        resolved_url = job_url or (request.job_url if request else None)
        if resolved_url:
            # Form path bypasses the JSON model's URL validator — apply it here
            # so non-http(s) URLs are rejected instead of stored/sent onward.
            try:
                resolved_url = _validate_workflow_job_url(resolved_url)
            except ValueError as exc:
                raise validation_error(str(exc))
        resolved_text = job_text or (request.job_text if request else None)
        file_content = None
        matched_ext: Optional[str] = None

        # Process uploaded file
        if job_file and job_file.filename:
            matched_ext = next(
                (ext for ext in ALLOWED_FILE_EXTENSIONS if job_file.filename.lower().endswith(ext)),
                None,
            )
            if not matched_ext:
                raise validation_error(f"File type not allowed. Allowed: {ALLOWED_FILE_EXTENSIONS}")

            # Bounded read (limit+1) so an oversized upload is rejected
            # without materializing the whole body in memory first.
            file_content = await job_file.read(MAX_FILE_SIZE + 1)
            if len(file_content) > MAX_FILE_SIZE:
                raise validation_error(f"File too large. Maximum size: {MAX_FILE_SIZE // (1024 * 1024)} MB")

            # Validate file content matches the declared extension (prevents extension spoofing)
            expected_magic = _JOB_FILE_MAGIC.get(matched_ext)
            if expected_magic is not None and not file_content.startswith(expected_magic):
                raise validation_error("File content does not match the declared file type.")
            if matched_ext == ".txt":
                try:
                    file_content.decode("utf-8")
                except UnicodeDecodeError:
                    raise validation_error("TXT files must be UTF-8 encoded.")


        # Validate at least one input method
        if not resolved_url and not resolved_text and not file_content:
            raise validation_error("At least one input method is required: job_url, job_text, or job_file")

        # Get user + profile data in one query (profile via selectinload;
        # the user's API key is resolved by require_user_llm_context below)
        user_result = await db.execute(
            select(User)
            .options(selectinload(User.profile))
            .where(User.id == user_id)
        )
        user = user_result.scalar_one_or_none()
        user_profile = user.profile if user else None

        if not user_profile:
            raise validation_error("User profile not found. Please complete your profile setup.")

        from utils.llm_context import require_user_llm_context

        _user, llm_ctx, prefs_row = await require_user_llm_context(
            db, user_id, user=user
        )
        user_api_key = llm_ctx.user_api_key
        llm_provider = llm_ctx.provider

        # Prepare input data for workflow
        user_data = user_profile.to_dict()

        # Add user info
        user_data.update({
            "full_name": current_user.get("full_name", ""),
            "email": current_user.get("email", ""),
        })

        # Load workflow preferences and inject under the key the workflow reads
        user_data["application_preferences"] = (
            prefs_row.to_dict() if prefs_row else {}
        )
        user_data["llm_provider"] = llm_provider

        # Get extension-specific metadata (JSON body takes priority; Form fields are the
        # extension path where request is None)
        source = (request.source if request else None) or source_form
        source_url = (request.source_url if request else None) or source_url_form
        detected_title = _sanitize_detected_job_title(
            (request.detected_title if request else None) or detected_title_form
        )
        detected_company = _sanitize_detected_company_name(
            (request.detected_company if request else None) or detected_company_form
        )

        effective_job_url = resolved_url if resolved_url else source_url

        # Never persist a non-http(s) URL as job_url. Unlike WorkflowStartRequest.job_url,
        # the form job_url field and source_url (JSON body or Form) are not schema-validated,
        # so the extension or a manual submit could supply an arbitrary scheme.
        if effective_job_url and not _is_http_or_https_url(effective_job_url):
            logger.warning("Discarding job URL with unsupported scheme on workflow start")
            effective_job_url = None
            source_url = None

        # Resolve input method and job text before duplicate check so we can fingerprint
        # pasted job descriptions (manual / file / extension) even without a URL.
        # Actual content (file/text) wins over job_url: the URL is metadata
        # (dedupe + View-posting link), never a fetch source, so a request
        # carrying both must analyze the supplied text instead of failing
        # with "Unknown job input method: url". URL is the method only when
        # it is the sole input.
        if file_content:
            input_method = InputMethod.FILE.value
            job_input = await asyncio.to_thread(
                _job_text_from_uploaded_file_with_ext, file_content, matched_ext
            )
            content_fingerprint = _fingerprint_job_content(job_input)
        elif resolved_text and source == "extension":
            input_method = InputMethod.EXTENSION.value
            job_input = resolved_text
            content_fingerprint = _fingerprint_job_content(resolved_text)
        elif resolved_text:
            input_method = InputMethod.MANUAL.value
            job_input = resolved_text
            content_fingerprint = _fingerprint_job_content(resolved_text)
        elif resolved_url:
            input_method = InputMethod.URL.value
            job_input = resolved_url
            content_fingerprint = None
        else:  # pragma: no cover - guarded by the at-least-one-input check above
            input_method = InputMethod.MANUAL.value
            job_input = resolved_text
            content_fingerprint = _fingerprint_job_content(resolved_text)

        dup_row = await _find_duplicate_active_application(
            db,
            user_id,
            effective_job_url,
            detected_title,
            detected_company,
            content_fingerprint,
        )
        if dup_row:
            dup_details: List[Dict[str, Any]] = [
                {
                    "field": "application_id",
                    "message": str(dup_row.id),
                    "code": "DUPLICATE_APPLICATION",
                },
            ]
            if dup_row.session_id:
                dup_details.append(
                    {
                        "field": "session_id",
                        "message": dup_row.session_id,
                        "code": "DUPLICATE_APPLICATION",
                    }
                )
            # APIError subclasses HTTPException — outer handler re-raises HTTPException
            # without running the lock-release path; release workflow_creating here.
            try:
                from utils.local_kv import get_redis_client as _dup_wf_rc
                _dwrc = await _dup_wf_rc()
                if _dwrc and _wf_lock_acquired:
                    await _dwrc.delete(f"workflow_creating:{user_id}")
            except Exception:
                logger.debug(
                    "Failed to release workflow creation lock after duplicate hit",
                    exc_info=True,
                )
            raise APIError(
                error_code=ErrorCode.RESOURCE_ALREADY_EXISTS,
                message="You already have an application for this job. Open it from your dashboard, or delete the old one first if you want to start over.",
                status_code=status.HTTP_409_CONFLICT,
                details=dup_details,
            )

        session_id = str(uuid.uuid4())

        # Create workflow session
        workflow_session = WorkflowSession(
            session_id=session_id,
            user_id=user_id,
            workflow_status=WorkflowStatus.INITIALIZED.value,
            current_phase=WorkflowPhase.INITIALIZATION.value,
            agent_status={},
            error_messages=[],
            job_input_data={
                "input_method": input_method,
                "job_input": job_input if not file_content else "[file content]",
                "source_url": source_url,  # URL where content was extracted (for extension)
                "detected_title": detected_title,  # Pre-detected job title
                "detected_company": detected_company,  # Pre-detected company name
                "content_fingerprint": content_fingerprint,
            },
            user_data=user_data,
        )

        # Create job application entry with job_url if available
        # For extension, use source_url as job_url (effective_job_url set above)
        job_application = JobApplication(
            id=uuid.uuid4(),
            user_id=user_id,
            session_id=session_id,
            status=ApplicationStatus.PROCESSING.value,
            job_url=effective_job_url,
            # Seed with detected values so the dashboard card shows something real
            # immediately. The Job Analyzer will overwrite these with AI-extracted
            # values once it completes (~4 s into the workflow).
            job_title=detected_title or None,
            company_name=detected_company or None,
        )

        # Add both records and commit in a single transaction so a failure
        # cannot leave an orphaned WorkflowSession without a JobApplication.
        db.add(workflow_session)
        db.add(job_application)
        await db.commit()

        effective_job_input = job_input

        # Workflows run as in-process FastAPI background tasks. This is a
        # single-container, single-worker deployment; there is no external queue.
        background_tasks.add_task(
            _execute_workflow_background,
            session_id=session_id,
            user_id=str(user_id),
            input_method=input_method,
            job_input=effective_job_input,
            user_data=user_data,
            user_api_key=user_api_key,
        )

        masked_email = _mask_email(str(current_user.get("email", "")))
        logger.info('Started workflow %s for user %s', sanitize_log_value(session_id), sanitize_log_value(masked_email))

        # Release the concurrency lock — session is committed, background task is
        # queued.  The next request for this user is now safe to proceed.
        try:
            from utils.local_kv import get_redis_client as _get_wf_rc2
            _wf_rc2 = await _get_wf_rc2()
            if _wf_rc2 and _wf_lock_acquired:
                await _wf_rc2.delete(f"workflow_creating:{user_id}")
        except Exception:
            logger.debug("Failed to release workflow creation lock (will auto-expire in 10s)", exc_info=True)

        return WorkflowStartResponse(
            session_id=session_id,
            status=WorkflowStatus.INITIALIZED.value,
            message="Workflow started successfully",
        )

    except HTTPException:
        # Validation/rate-limit/duplicate raises happen after the creation
        # lock is taken — release it here too (duplicate path already
        # released it; deleting again is a no-op) so retries aren't blocked.
        try:
            from utils.local_kv import get_redis_client as _get_wf_rc4
            _wf_rc4 = await _get_wf_rc4()
            if _wf_rc4 and user_id and _wf_lock_acquired:
                await _wf_rc4.delete(f"workflow_creating:{user_id}")
        except Exception:
            logger.debug("Failed to release workflow creation lock on validation error (will auto-expire in 10s)", exc_info=True)
        raise
    except Exception as e:
        # Ensure lock is released on any failure path
        try:
            from utils.local_kv import get_redis_client as _get_wf_rc3
            _wf_rc3 = await _get_wf_rc3()
            if _wf_rc3 and user_id and _wf_lock_acquired:
                await _wf_rc3.delete(f"workflow_creating:{user_id}")
        except Exception:
            logger.debug("Failed to release workflow creation lock during error cleanup", exc_info=True)
        logger.error('Failed to start workflow: %s', sanitize_log_value(e), exc_info=True)
        raise internal_error("Failed to start workflow")


@router.get("/status/{session_id}", response_model=WorkflowStatusResponse)
async def get_workflow_status(
    session_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
) -> WorkflowStatusResponse:
    """Get current workflow status with caching for frequent polling."""
    try:
        user_id = get_user_uuid(current_user)

        # Try cache first for active workflows (frequently polled)
        cached_state = await get_cached_workflow_state(session_id)
        if cached_state:
            # Verify ownership from cached data
            if cached_state.get("user_id") == str(user_id):
                return WorkflowStatusResponse(**cached_state)

        # Query only the columns the status response uses
        result = await db.execute(
            select(
                WorkflowSession.workflow_status,
                WorkflowSession.current_phase,
                WorkflowSession.current_agent,
                WorkflowSession.agent_status,
                WorkflowSession.error_messages,
                WorkflowSession.agent_durations,
                WorkflowSession.created_at,
                WorkflowSession.updated_at,
            ).where(
                and_(
                    WorkflowSession.session_id == session_id,
                    WorkflowSession.user_id == user_id
                )
            )
        )
        row = result.one_or_none()

        if not row:
            raise not_found_error("Workflow session not found")

        (
            workflow_status,
            current_phase,
            current_agent,
            agent_status,
            error_messages,
            agent_durations,
            created_at,
            updated_at,
        ) = row
        agent_status = agent_status or {}
        completed_agents = [
            name for name, value in agent_status.items() if str(value) == "completed"
        ]

        # Calculate progress
        # analysis_complete means all 3 analysis agents ran successfully — show 100%
        if workflow_status == "analysis_complete":
            progress = 100
        else:
            total_agents = 5
            progress = int((len(completed_agents) / total_agents) * 100)

        status_display = STATUS_DISPLAY_MAP.get(workflow_status, workflow_status)

        response_data = {
            "session_id": session_id,
            "user_id": str(user_id),  # For cache ownership verification
            "status": workflow_status,
            "status_display": status_display,
            "current_phase": current_phase,
            "current_agent": current_agent,
            "agent_status": agent_status,
            "completed_agents": completed_agents,
            "error_messages": error_messages or [],
            "progress_percentage": progress,
            "started_at": isoformat_utc(created_at),
            "completed_at": (
                isoformat_utc(updated_at)
                if workflow_status in ("completed", "failed")
                else None
            ),
            "agent_durations": agent_durations or {},
        }

        # Cache if workflow is still in progress (frequently polled)
        if workflow_status in [WorkflowStatus.INITIALIZED.value, WorkflowStatus.IN_PROGRESS.value]:
            await cache_workflow_state(session_id, response_data)

        return WorkflowStatusResponse(**response_data)

    except HTTPException:
        raise
    except Exception as e:
        logger.error('Failed to get workflow status: %s', sanitize_log_value(e), exc_info=True)
        raise internal_error("Failed to get workflow status")


@router.get("/results/{session_id}", response_model=WorkflowResultsResponse)
async def get_workflow_results(
    session_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
) -> WorkflowResultsResponse:
    """Get workflow results after completion."""
    try:
        user_id = get_user_uuid(current_user)

        # Query for workflow session
        result = await db.execute(
            select(WorkflowSession).where(
                and_(
                    WorkflowSession.session_id == session_id,
                    WorkflowSession.user_id == user_id
                )
            )
        )
        workflow_session = result.scalar_one_or_none()

        if not workflow_session:
            raise not_found_error("Workflow session not found")

        workflow_status = workflow_session.workflow_status

        # Allow results for completed, failed, awaiting_confirmation, or analysis_complete
        if workflow_status not in [
            WorkflowStatus.COMPLETED.value,
            WorkflowStatus.FAILED.value,
            WorkflowStatus.AWAITING_CONFIRMATION.value,
            "analysis_complete",
        ]:
            raise validation_error(f"Workflow is still {workflow_status}. Results are not yet available.")

        # Look up the associated application for job_url and notes
        app_result = await db.execute(
            select(JobApplication).where(
                and_(
                    JobApplication.session_id == session_id,
                    JobApplication.user_id == user_id
                )
            )
        )
        application = app_result.scalar_one_or_none()

        detected_company: Optional[str] = None
        if workflow_session.job_input_data and isinstance(workflow_session.job_input_data, dict):
            raw_detected = workflow_session.job_input_data.get("detected_company")
            if isinstance(raw_detected, str) and raw_detected.strip():
                detected_company = raw_detected.strip()

        # Sanitization is CPU-bound recursive cleaning — offload from the loop.
        sanitized_job_analysis = (
            await asyncio.to_thread(sanitize_llm_output, workflow_session.job_analysis)
            if workflow_session.job_analysis else None
        )
        sanitized_company_research = (
            await asyncio.to_thread(sanitize_llm_output, workflow_session.company_research)
            if workflow_session.company_research else None
        )
        sanitized_profile_matching = (
            await asyncio.to_thread(sanitize_llm_output, workflow_session.profile_matching)
            if workflow_session.profile_matching else None
        )
        sanitized_resume_recommendations = (
            await asyncio.to_thread(sanitize_llm_output, workflow_session.resume_recommendations)
            if workflow_session.resume_recommendations else None
        )
        sanitized_cover_letter = (
            await asyncio.to_thread(sanitize_llm_output, workflow_session.cover_letter)
            if workflow_session.cover_letter else None
        )

        return WorkflowResultsResponse(
            session_id=session_id,
            status=workflow_status,
            job_url=application.job_url if application else None,
            application_id=str(application.id) if application else None,
            notes=application.notes if application else None,
            application_company_name=application.company_name if application else None,
            detected_company=detected_company,
            job_analysis=sanitized_job_analysis,
            company_research=sanitized_company_research,
            profile_matching=sanitized_profile_matching,
            resume_recommendations=sanitized_resume_recommendations,
            cover_letter=sanitized_cover_letter,
            error_messages=workflow_session.error_messages or [],
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error('Failed to get workflow results: %s', sanitize_log_value(e), exc_info=True)
        raise internal_error("Failed to get workflow results")


@router.post("/regenerate-cover-letter/{session_id}", response_model=RegenerateCoverLetterResponse)
async def regenerate_cover_letter(
    session_id: str,
    response: Response,
    current_user: Dict[str, Any] = Depends(get_current_user_with_complete_profile),
    db: AsyncSession = Depends(get_database),
) -> RegenerateCoverLetterResponse:
    """
    Regenerate the cover letter for a completed workflow session.

    Re-runs only the cover letter agent using the existing workflow state data.
    """
    try:
        user_id_raw = current_user.get("id") or current_user.get("_id")
        user_id = uuid.UUID(user_id_raw) if isinstance(user_id_raw, str) else user_id_raw

        # Rate limit: 5 regenerations per hour
        rate_result = await check_rate_limit_with_headers(
            identifier=f"{user_id}:regen_cover_letter",
            limit=5,
            window_seconds=3600,
        )
        response.headers["X-RateLimit-Limit"] = str(rate_result.limit)
        response.headers["X-RateLimit-Remaining"] = str(rate_result.remaining)
        response.headers["X-RateLimit-Reset"] = str(rate_result.reset_seconds)
        if not rate_result.allowed:
            raise rate_limit_error("Rate limit exceeded. Maximum 5 regenerations per hour.", retry_after=rate_result.reset_seconds)

        # Load workflow session
        result = await db.execute(
            select(WorkflowSession).where(
                and_(
                    WorkflowSession.session_id == session_id,
                    WorkflowSession.user_id == user_id
                )
            )
        )
        workflow_session = result.scalar_one_or_none()

        if not workflow_session:
            raise not_found_error("Workflow session not found")

        if workflow_session.workflow_status not in [
            WorkflowStatus.COMPLETED.value,
            WorkflowStatus.AWAITING_CONFIRMATION.value,
            WorkflowStatus.ANALYSIS_COMPLETE.value,
        ]:
            raise validation_error("Can only regenerate cover letter for completed workflows")

        # Load user profile for the agent
        profile_result = await db.execute(
            select(UserProfile).where(UserProfile.user_id == user_id)
        )
        user_profile = profile_result.scalar_one_or_none()
        if not user_profile:
            raise validation_error("User profile not found")

        # Get user's API key if they have one (BYOK)
        user_result = await db.execute(
            select(User).where(User.id == user_id)
        )
        user_record = user_result.scalar_one_or_none()
        from utils.llm_context import require_user_llm_context
        _u, llm_ctx, _prefs = await require_user_llm_context(
            db, user_record.id if user_record else workflow_session.user_id,
            user=user_record,
        )
        user_api_key = llm_ctx.user_api_key
        llm_provider = llm_ctx.provider
        from utils.llm_preferences import load_preferred_model

        preferred_model = await load_preferred_model(
            db, user_id, user_api_key, has_credentials=True
        )

        # Build minimal workflow state for the cover letter agent
        from agents.cover_letter_writer import CoverLetterWriterAgent
        from utils.llm import get_gemini_client

        gemini_client = await get_gemini_client()
        agent = CoverLetterWriterAgent(gemini_client)

        state = {
            "user_profile": user_profile.to_dict() if hasattr(user_profile, 'to_dict') else {},
            "job_analysis": workflow_session.job_analysis or {},
            "profile_matching": workflow_session.profile_matching,
            "company_research": workflow_session.company_research,
            "session_id": session_id,
            "user_api_key": user_api_key,
            "llm_provider": llm_provider,
            "workflow_preferences": {
                "preferred_model": preferred_model,
                "preferred_provider": llm_provider,
            },
            "cover_letter": None,
            "error_messages": [],
            "warning_messages": [],
        }

        # Run the cover letter agent
        updated_state = await agent.process(state)
        new_cover_letter = updated_state.get("cover_letter", {})

        # Sanitize before persisting and returning to prevent XSS from LLM output
        new_cover_letter = sanitize_llm_output(new_cover_letter)

        # Agent soft-failures (quota/timeout blobs) must not persist as a
        # successful regeneration — same guard as regenerate-resume.
        _raise_if_agent_soft_failure(new_cover_letter)

        from sqlalchemy.orm.attributes import flag_modified
        workflow_session.cover_letter = new_cover_letter
        flag_modified(workflow_session, "cover_letter")
        await db.commit()

        logger.info('Regenerated cover letter for session %s', sanitize_log_value(session_id))

        return RegenerateCoverLetterResponse(
            session_id=session_id,
            cover_letter=new_cover_letter,
            message="Cover letter regenerated successfully",
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error('Failed to regenerate cover letter: %s', sanitize_log_value(e), exc_info=True)
        raise internal_error(
            _agent_error_message(e, "Failed to regenerate cover letter", debug=settings.debug)
        )


@router.post("/regenerate-resume/{session_id}", response_model=RegenerateAgentResponse)
async def regenerate_resume(
    session_id: str,
    response: Response,
    current_user: Dict[str, Any] = Depends(get_current_user_with_complete_profile),
    db: AsyncSession = Depends(get_database),
) -> RegenerateAgentResponse:
    """
    Regenerate resume recommendations for a completed workflow session.

    Re-runs only the resume advisor agent using the existing workflow state data.
    """
    try:
        user_id_raw = current_user.get("id") or current_user.get("_id")
        user_id = uuid.UUID(user_id_raw) if isinstance(user_id_raw, str) else user_id_raw

        rate_result = await check_rate_limit_with_headers(
            identifier=f"{user_id}:regen_resume",
            limit=5,
            window_seconds=3600,
        )
        response.headers["X-RateLimit-Limit"] = str(rate_result.limit)
        response.headers["X-RateLimit-Remaining"] = str(rate_result.remaining)
        response.headers["X-RateLimit-Reset"] = str(rate_result.reset_seconds)
        if not rate_result.allowed:
            raise rate_limit_error("Rate limit exceeded. Maximum 5 regenerations per hour.", retry_after=rate_result.reset_seconds)

        result = await db.execute(
            select(WorkflowSession).where(
                and_(
                    WorkflowSession.session_id == session_id,
                    WorkflowSession.user_id == user_id
                )
            )
        )
        workflow_session = result.scalar_one_or_none()

        if not workflow_session:
            raise not_found_error("Workflow session not found")

        if workflow_session.workflow_status not in [
            WorkflowStatus.COMPLETED.value,
            WorkflowStatus.AWAITING_CONFIRMATION.value,
            WorkflowStatus.ANALYSIS_COMPLETE.value,
        ]:
            raise validation_error("Can only regenerate for completed workflows")

        profile_result = await db.execute(select(UserProfile).where(UserProfile.user_id == user_id))
        user_profile = profile_result.scalar_one_or_none()
        if not user_profile:
            raise validation_error("User profile not found")

        user_result = await db.execute(select(User).where(User.id == user_id))
        user_record = user_result.scalar_one_or_none()
        from utils.llm_context import require_user_llm_context
        _u, llm_ctx, _prefs = await require_user_llm_context(
            db, user_record.id if user_record else workflow_session.user_id,
            user=user_record,
        )
        user_api_key = llm_ctx.user_api_key
        llm_provider = llm_ctx.provider
        from utils.llm_preferences import load_preferred_model

        preferred_model = await load_preferred_model(
            db, user_id, user_api_key, has_credentials=True
        )

        from agents.resume_advisor import ResumeAdvisorAgent
        from utils.llm import get_gemini_client

        gemini_client = await get_gemini_client()
        agent = ResumeAdvisorAgent(gemini_client)

        state = {
            "user_profile": user_profile.to_dict() if hasattr(user_profile, 'to_dict') else {},
            "job_analysis": workflow_session.job_analysis or {},
            "profile_matching": workflow_session.profile_matching,
            "company_research": workflow_session.company_research,
            "session_id": session_id,
            "user_api_key": user_api_key,
            "llm_provider": llm_provider,
            "workflow_preferences": {
                "preferred_model": preferred_model,
                "preferred_provider": llm_provider,
            },
            "resume_recommendations": None,
            "error_messages": [],
            "warning_messages": [],
        }

        updated_state = await agent.process(state)
        new_resume = updated_state.get("resume_recommendations", {})

        # Sanitize before persisting and returning to prevent XSS from LLM output
        new_resume = sanitize_llm_output(new_resume)
        _raise_if_agent_soft_failure(new_resume)

        from sqlalchemy.orm.attributes import flag_modified
        workflow_session.resume_recommendations = new_resume
        flag_modified(workflow_session, "resume_recommendations")
        await db.commit()

        logger.info('Regenerated resume recommendations for session %s', sanitize_log_value(session_id))

        return RegenerateAgentResponse(
            session_id=session_id,
            result=new_resume,
            message="Resume recommendations regenerated successfully",
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error('Failed to regenerate resume: %s', sanitize_log_value(e), exc_info=True)
        raise internal_error(
            _agent_error_message(
                e, "Failed to regenerate resume recommendations", debug=settings.debug
            )
        )


@router.post("/generate-interview-prep/{session_id}", response_model=RegenerateAgentResponse)
async def generate_interview_prep(
    session_id: str,
    response: Response,
    current_user: Dict[str, Any] = Depends(get_current_user_with_complete_profile),
    db: AsyncSession = Depends(get_database),
    regenerate: bool = False,
) -> RegenerateAgentResponse:
    """
    Synchronous legacy facade over the canonical interview-prep agent.

    The application-detail page's generate buttons expect prep content in
    this response, so generation runs inline — but everything else is the
    canonical path (``POST /interview-prep/{id}/generate``): same
    ``InterviewPrepAgent``, preferred-model resolution, generating lock,
    rate-limit bucket, and storage (``interview_prep`` column, mirrored
    into ``company_research["interview_preparation"]`` for the legacy
    render source). Prefer the canonical async endpoint + polling/WS.
    """
    import copy

    from agents.interview_prep import InterviewPrepAgent
    from utils.cache import (
        cache_interview_prep,
        clear_interview_prep_generating,
        set_interview_prep_generating,
    )
    from utils.llm_context import require_user_llm_context
    from utils.llm_preferences import load_preferred_model

    try:
        user_id_raw = current_user.get("id") or current_user.get("_id")
        user_id = uuid.UUID(user_id_raw) if isinstance(user_id_raw, str) else user_id_raw

        result = await db.execute(
            select(WorkflowSession).where(
                and_(
                    WorkflowSession.session_id == session_id,
                    WorkflowSession.user_id == user_id
                )
            )
        )
        workflow_session = result.scalar_one_or_none()

        if not workflow_session:
            raise not_found_error("Workflow session not found")

        if workflow_session.workflow_status not in [
            WorkflowStatus.COMPLETED.value,
            WorkflowStatus.AWAITING_CONFIRMATION.value,
            WorkflowStatus.ANALYSIS_COMPLETE.value,
        ]:
            raise validation_error("Can only generate for completed workflows")

        # Already generated (either storage shape)? Return it with no LLM
        # call and no rate-limit spend, mirroring the canonical endpoint.
        _company_research = workflow_session.company_research
        mirrored_prep = (
            _company_research.get("interview_preparation")
            if isinstance(_company_research, dict)
            else None
        )
        stored_prep = workflow_session.interview_prep or mirrored_prep
        if stored_prep and not regenerate:
            response.headers["Deprecation"] = "true"
            return RegenerateAgentResponse(
                session_id=session_id,
                result=stored_prep,
                message="Interview prep already exists. Use regenerate=true to regenerate.",
            )

        # Same bucket as the canonical endpoint: one shared 5/hour budget.
        rate_result = await check_rate_limit_with_headers(
            identifier=f"{user_id}:interview_prep",
            limit=5,
            window_seconds=3600,
        )
        response.headers["X-RateLimit-Limit"] = str(rate_result.limit)
        response.headers["X-RateLimit-Remaining"] = str(rate_result.remaining)
        response.headers["X-RateLimit-Reset"] = str(rate_result.reset_seconds)
        response.headers["Deprecation"] = "true"
        if not rate_result.allowed:
            raise rate_limit_error("Rate limit exceeded. Maximum 5 generations per hour.", retry_after=rate_result.reset_seconds)

        _u, llm_ctx, _prefs = await require_user_llm_context(db, user_id)
        preferred_model = await load_preferred_model(
            db, user_id, llm_ctx.user_api_key, has_credentials=True
        )

        claimed = await set_interview_prep_generating(session_id)
        if not claimed:
            raise APIError(
                ErrorCode.RESOURCE_CONFLICT,
                "Interview prep generation is already in progress for this session.",
                status_code=409,
            )
        try:
            agent = InterviewPrepAgent()
            interview_prep = await agent.generate(
                job_analysis=copy.deepcopy(workflow_session.job_analysis or {}),
                company_research=copy.deepcopy(workflow_session.company_research or {}),
                profile_matching=copy.deepcopy(workflow_session.profile_matching or {}),
                user_profile=copy.deepcopy(workflow_session.user_data or {}),
                user_api_key=llm_ctx.user_api_key,
                model=preferred_model,
                llm_provider=llm_ctx.provider,
            )
            if isinstance(interview_prep, dict) and (
                interview_prep.get("filtered") or interview_prep.get("parse_error")
            ):
                raise internal_error(
                    "Interview prep generation failed (filtered or unparseable "
                    "response). Please try again."
                )
            _raise_if_agent_soft_failure(interview_prep)
            interview_prep = sanitize_llm_output(interview_prep)

            from sqlalchemy.orm.attributes import flag_modified

            workflow_session.interview_prep = interview_prep
            flag_modified(workflow_session, "interview_prep")
            if workflow_session.company_research is None:
                workflow_session.company_research = {}
            workflow_session.company_research["interview_preparation"] = interview_prep
            flag_modified(workflow_session, "company_research")
            await db.commit()
        finally:
            await clear_interview_prep_generating(session_id)

        await cache_interview_prep(session_id, interview_prep)

        logger.info('Generated interview prep for session %s', sanitize_log_value(session_id))

        return RegenerateAgentResponse(
            session_id=session_id,
            result=interview_prep,
            message="Interview preparation generated successfully",
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error('Failed to generate interview prep: %s', sanitize_log_value(e), exc_info=True)
        raise internal_error(
            _agent_error_message(e, "Failed to generate interview preparation", debug=settings.debug)
        )


@router.post("/continue/{session_id}", response_model=WorkflowContinueResponse)
async def continue_workflow_after_gate(
    session_id: str,
    background_tasks: BackgroundTasks,
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
) -> WorkflowContinueResponse:
    """
    Continue workflow after user confirms to proceed despite low match score.

    This endpoint is called when the gate decision stops the workflow due to
    low profile matching score, and the user chooses to continue anyway.
    """
    try:
        user_id = get_user_uuid(current_user)

        # Rate limit: 20 continue attempts per hour per user
        is_allowed, _remaining = await check_rate_limit(
            identifier=f"{user_id}:workflow_continue",
            limit=20,
            window_seconds=3600,
        )
        if not is_allowed:
            raise rate_limit_error("Too many workflow continuation attempts. Please try again later.", retry_after=3600)

        # Query for workflow session
        result = await db.execute(
            select(WorkflowSession).where(
                and_(
                    WorkflowSession.session_id == session_id,
                    WorkflowSession.user_id == user_id
                )
            )
        )
        workflow_session = result.scalar_one_or_none()

        if not workflow_session:
            raise not_found_error("Workflow session not found")

        # Verify workflow is in awaiting_confirmation state
        if workflow_session.workflow_status != WorkflowStatus.AWAITING_CONFIRMATION.value:
            raise conflict_error(f"Workflow is not awaiting confirmation. Current status: {workflow_session.workflow_status}")

        # Claim the dispatch with a compare-and-swap: the UPDATE only lands
        # if the row is still awaiting confirmation, so two simultaneous
        # continues cannot both dispatch onto the same graph thread.
        cas_result = await db.execute(
            update(WorkflowSession)
            .where(
                WorkflowSession.session_id == session_id,
                WorkflowSession.user_id == user_id,
                WorkflowSession.workflow_status == WorkflowStatus.AWAITING_CONFIRMATION.value,
            )
            .values(workflow_status=WorkflowStatus.IN_PROGRESS.value)
        )
        claimed = cas_result.rowcount
        await db.commit()
        if claimed != 1:
            raise conflict_error(
                "Workflow is not awaiting confirmation. Current status: "
                f"{workflow_session.workflow_status} (it may already be continuing)"
            )

        # Dispatch continuation as an in-process background task.
        background_tasks.add_task(
            _continue_workflow_background,
            session_id=session_id,
            user_id=str(user_id),
        )

        logger.info('Continuing workflow %s after user confirmation', sanitize_log_value(session_id))

        return WorkflowContinueResponse(
            session_id=session_id,
            status=WorkflowStatus.IN_PROGRESS.value,
            message="Workflow resumed. Processing remaining agents.",
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error('Failed to continue workflow: %s', sanitize_log_value(e), exc_info=True)
        raise internal_error("Failed to continue workflow")


@router.post("/resume-failed/{session_id}", response_model=WorkflowContinueResponse)
async def resume_failed_workflow(
    session_id: str,
    background_tasks: BackgroundTasks,
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
) -> WorkflowContinueResponse:
    """
    Resume a failed workflow from its last pre-failure checkpoint.

    Only sessions in ``failed`` status may be resumed; earlier agents that
    already completed in earlier super-steps are not re-run.
    """
    try:
        user_id = get_user_uuid(current_user)

        # Rate limit: 20 resume attempts per hour per user
        is_allowed, _remaining = await check_rate_limit(
            identifier=f"{user_id}:workflow_resume",
            limit=20,
            window_seconds=3600,
        )
        if not is_allowed:
            raise rate_limit_error("Too many workflow resume attempts. Please try again later.", retry_after=3600)

        # Query for workflow session
        result = await db.execute(
            select(WorkflowSession).where(
                and_(
                    WorkflowSession.session_id == session_id,
                    WorkflowSession.user_id == user_id
                )
            )
        )
        workflow_session = result.scalar_one_or_none()

        if not workflow_session:
            raise not_found_error("Workflow session not found")

        # Verify workflow is in failed state
        if workflow_session.workflow_status != WorkflowStatus.FAILED.value:
            raise conflict_error(f"Workflow is not failed. Current status: {workflow_session.workflow_status}")

        # Claim the dispatch with a compare-and-swap: the UPDATE only lands
        # if the row is still failed, so two simultaneous resumes cannot
        # both dispatch onto the same graph thread.
        cas_result = await db.execute(
            update(WorkflowSession)
            .where(
                WorkflowSession.session_id == session_id,
                WorkflowSession.user_id == user_id,
                WorkflowSession.workflow_status == WorkflowStatus.FAILED.value,
            )
            .values(workflow_status=WorkflowStatus.IN_PROGRESS.value)
        )
        claimed = cas_result.rowcount
        await db.commit()
        if claimed != 1:
            raise conflict_error(
                "Workflow is not failed. Current status: "
                f"{workflow_session.workflow_status} (it may already be resuming)"
            )

        # Dispatch resume as an in-process background task.
        background_tasks.add_task(
            _resume_failed_workflow_background,
            session_id=session_id,
            user_id=str(user_id),
        )

        logger.info('Resuming failed workflow %s from the failed step', sanitize_log_value(session_id))

        return WorkflowContinueResponse(
            session_id=session_id,
            status=WorkflowStatus.IN_PROGRESS.value,
            message="Workflow resumed from the failed step.",
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error('Failed to resume failed workflow: %s', sanitize_log_value(e), exc_info=True)
        raise internal_error("Failed to resume workflow")


@router.post("/generate-documents/{session_id}", response_model=WorkflowContinueResponse)
async def generate_documents(
    session_id: str,
    background_tasks: BackgroundTasks,
    response: Response,
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
) -> WorkflowContinueResponse:
    """
    Trigger document generation (resume advice + cover letter) for a session
    that stopped at ANALYSIS_COMPLETE.

    This endpoint is the on-demand counterpart to the auto_generate_documents
    preference.  Call it when the user decides they want documents after reviewing
    the analysis results.
    """
    try:
        user_id = get_user_uuid(current_user)

        rate_result = await check_rate_limit_with_headers(
            identifier=f"{user_id}:gen_documents",
            limit=5,
            window_seconds=3600,
        )
        response.headers["X-RateLimit-Limit"] = str(rate_result.limit)
        response.headers["X-RateLimit-Remaining"] = str(rate_result.remaining)
        response.headers["X-RateLimit-Reset"] = str(rate_result.reset_seconds)
        if not rate_result.allowed:
            raise rate_limit_error("Rate limit exceeded. Maximum 5 document generations per hour.", retry_after=rate_result.reset_seconds)

        result = await db.execute(
            select(WorkflowSession).where(
                and_(
                    WorkflowSession.session_id == session_id,
                    WorkflowSession.user_id == user_id,
                )
            )
        )
        workflow_session = result.scalar_one_or_none()

        if not workflow_session:
            raise not_found_error("Workflow session not found")

        if workflow_session.workflow_status != "analysis_complete":
            raise conflict_error(
                f"Documents can only be generated from 'analysis_complete' status. "
                f"Current status: {workflow_session.workflow_status}"
            )

        # Claim the dispatch with a CAS (see continue_workflow_after_gate):
        # only one of two simultaneous generate-documents calls proceeds.
        cas_result = await db.execute(
            update(WorkflowSession)
            .where(
                WorkflowSession.session_id == session_id,
                WorkflowSession.user_id == user_id,
                WorkflowSession.workflow_status == WorkflowStatus.ANALYSIS_COMPLETE.value,
            )
            .values(workflow_status=WorkflowStatus.IN_PROGRESS.value)
        )
        claimed = cas_result.rowcount
        await db.commit()
        if claimed != 1:
            raise conflict_error(
                "Documents can only be generated from 'analysis_complete' status. "
                f"Current status: {workflow_session.workflow_status} "
                "(generation may already be running)"
            )

        background_tasks.add_task(
            _generate_documents_background,
            session_id=session_id,
            user_id=str(user_id),
        )

        logger.info('Document generation started for session %s', sanitize_log_value(session_id))

        return WorkflowContinueResponse(
            session_id=session_id,
            status=WorkflowStatus.IN_PROGRESS.value,
            message="Document generation started.",
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error('Failed to start document generation: %s', sanitize_log_value(e), exc_info=True)
        raise internal_error("Failed to start document generation")


# =============================================================================
# BACKGROUND TASKS
# =============================================================================


async def _execute_workflow_background(
    session_id: str,
    user_id: str,
    input_method: str,
    job_input: str,
    user_data: Dict[str, Any],
    user_api_key: Optional[str] = None,
) -> None:
    """Execute workflow in background."""
    try:
        async with get_session() as db:
            # Get workflow session
            result = await db.execute(
                select(WorkflowSession).where(WorkflowSession.session_id == session_id)
            )
            workflow_session = result.scalar_one_or_none()

            if not workflow_session:
                logger.error('Workflow session %s not found', sanitize_log_value(session_id))
                return

            # Idempotency guard: if a Cloud Tasks retry fires after the workflow
            # already completed or started, skip the re-execution to prevent
            # data corruption.
            _idempotent_statuses = {
                WorkflowStatus.IN_PROGRESS.value,
                WorkflowStatus.COMPLETED.value,
                WorkflowStatus.AWAITING_CONFIRMATION.value,
                WorkflowStatus.ANALYSIS_COMPLETE.value,
            }
            if workflow_session.workflow_status in _idempotent_statuses:
                logger.warning("Workflow %s already in status '%s' — skipping retry execution", sanitize_log_value(session_id), sanitize_log_value(workflow_session.workflow_status))
                return

            # Update status to running
            workflow_session.workflow_status = WorkflowStatus.IN_PROGRESS.value
            await db.commit()

            # Initialize and run workflow
            workflow = JobApplicationWorkflow(db)

            try:
                final_state = await workflow.run_initial_workflow(
                    session_id=session_id,
                    user_id=user_id,
                    input_method=input_method,
                    job_input=job_input,
                    user_data=user_data,
                    user_api_key=user_api_key,
                )

                # Update workflow session with results
                try:
                    await _update_workflow_session_with_state(db, session_id, final_state)
                except Exception as session_err:
                    logger.error('Workflow %s: Failed to update workflow session: %s', sanitize_log_value(session_id), sanitize_log_value(session_err), exc_info=True)
                    # Continue to update job application even if session update fails
                    # (workflow's _save_workflow_state already saved the data)
                    try:
                        await db.rollback()
                    except Exception as rb_err:
                        logger.debug('Rollback failed (connection already closed or rolled back): %s', sanitize_log_value(rb_err))

                # Update job application (independent of workflow session update)
                duplicate_constraint_reverted = False
                try:
                    duplicate_constraint_reverted = await _update_job_application_with_final_state(
                        db, session_id, final_state
                    )
                except Exception as app_err:
                    logger.error('Workflow %s: Failed to update job application: %s', sanitize_log_value(session_id), sanitize_log_value(app_err), exc_info=True)
                    try:
                        await db.rollback()
                    except Exception as rb_err:
                        logger.debug('Rollback failed (connection already closed or rolled back): %s', sanitize_log_value(rb_err))

                if duplicate_constraint_reverted:
                    logger.warning('Workflow %s: duplicate job (uq_user_job_company_active) — session reverted and application hidden', sanitize_log_value(session_id))
                else:
                    logger.info('Workflow %s completed successfully', sanitize_log_value(session_id))
                # Clear stale in-progress cache so the next poll sees the terminal state immediately
                await invalidate_workflow_state(session_id)

            except Exception as e:
                logger.error('Workflow %s failed: %s', sanitize_log_value(session_id), sanitize_log_value(e), exc_info=True)
                try:
                    await db.rollback()
                except Exception as rb_err:
                    logger.debug('Rollback failed (connection already closed or rolled back): %s', sanitize_log_value(rb_err))

                try:
                    from sqlalchemy.orm.attributes import flag_modified
                    # Rollback expired the loaded instance (async lazy-load
                    # of expired attributes raises MissingGreenlet); re-fetch.
                    fresh = (
                        await db.execute(
                            select(WorkflowSession).where(
                                WorkflowSession.session_id == session_id
                            )
                        )
                    ).scalar_one_or_none()
                    if fresh is not None:
                        fresh.workflow_status = WorkflowStatus.FAILED.value
                        fresh.error_messages = (fresh.error_messages or []) + [_safe_error_msg(e, False)]  # persisted text must never be the debug/raw variant
                        flag_modified(fresh, "error_messages")
                        _strip_agent_outputs_on_session_model(fresh)
                        await db.commit()
                except Exception as rollback_err:
                    logger.error('Workflow %s: Failed to save error state: %s', sanitize_log_value(session_id), sanitize_log_value(rollback_err), exc_info=True)
                # Clear stale cache on failure too
                await invalidate_workflow_state(session_id)

                # Hide failed analysis from the applications list (soft-delete)
                try:
                    await _soft_delete_job_application_for_failed_workflow(db, session_id)
                    await db.commit()
                except Exception as app_err:
                    logger.error('Workflow %s: Failed to soft-delete application: %s', sanitize_log_value(session_id), sanitize_log_value(app_err), exc_info=True)

    except Exception as e:
        logger.error('Background workflow execution failed: %s', sanitize_log_value(e), exc_info=True)
        # Ensure session is marked FAILED even if the inner DB session was lost
        try:
            async with get_session() as _db:
                await _db.execute(
                    update(WorkflowSession)
                    .where(
                        WorkflowSession.session_id == session_id,
                        WorkflowSession.workflow_status == WorkflowStatus.IN_PROGRESS.value,
                    )
                    .values(
                        workflow_status=WorkflowStatus.FAILED.value,
                        job_analysis=None,
                        company_research=None,
                        profile_matching=None,
                        resume_recommendations=None,
                        cover_letter=None,
                    )
                )
                await _soft_delete_job_application_for_failed_workflow(_db, session_id)
                await _db.commit()
        except Exception as _update_err:
            logger.error('Workflow %s: failed to set FAILED status after top-level error: %s', sanitize_log_value(session_id), sanitize_log_value(_update_err), exc_info=True)


async def _continue_workflow_background(session_id: str, user_id: Optional[str] = None) -> None:
    """Continue workflow execution after user confirmation."""
    try:
        async with get_session() as db:
            # Get workflow session
            result = await db.execute(
                select(WorkflowSession).where(WorkflowSession.session_id == session_id)
            )
            workflow_session = result.scalar_one_or_none()

            if not workflow_session:
                logger.error('Workflow session %s not found for continuation', sanitize_log_value(session_id))
                return

            # Idempotency guard: only continue from AWAITING_CONFIRMATION or IN_PROGRESS.
            # Cloud Tasks may retry; skip if the session already completed.
            _continuation_idempotent_statuses = {
                WorkflowStatus.COMPLETED.value,
                WorkflowStatus.ANALYSIS_COMPLETE.value,
                WorkflowStatus.FAILED.value,
            }
            if workflow_session.workflow_status in _continuation_idempotent_statuses:
                logger.warning("Workflow %s already in status '%s' — skipping retry continuation", sanitize_log_value(session_id), sanitize_log_value(workflow_session.workflow_status))
                return

            ws_user_id = user_id or str(workflow_session.user_id)

            # Notify clients that the workflow is resuming
            await broadcast_workflow_resumed(ws_user_id, session_id)

            # Resolve per-user LLM credentials (BYOK / Ollama)
            user_api_key = None
            if user_id:
                try:
                    from utils.llm_context import require_user_llm_context
                    user_result = await db.execute(
                        select(User).where(User.id == uuid.UUID(user_id))
                    )
                    user = user_result.scalar_one_or_none()
                    _u, llm_ctx, _p = await require_user_llm_context(
                        db, uuid.UUID(user_id), user=user
                    )
                    user_api_key = llm_ctx.user_api_key
                    workflow_session.user_data = {
                        **(workflow_session.user_data or {}),
                        "llm_provider": llm_ctx.provider,
                    }
                except APIError:
                    # CFG_6001 etc. must fail the task loudly (outer handler
                    # marks FAILED + reports), not continue keyless into the
                    # agents and fail later with a confusing error.
                    raise
                except Exception as e:
                    logger.warning(
                        "Failed to resolve LLM context for continuation: %s",
                        sanitize_log_value(e),
                        exc_info=True,
                    )

            # Initialize workflow
            workflow = JobApplicationWorkflow(db)

            try:
                # Build and run continuation workflow
                final_state = await workflow.continue_workflow_after_gate(
                    session_id=session_id,
                    user_api_key=user_api_key,
                )

                # Update workflow session with results
                try:
                    await _update_workflow_session_with_state(db, session_id, final_state)
                except Exception as session_err:
                    logger.error('Workflow %s continuation: Failed to update session: %s', sanitize_log_value(session_id), sanitize_log_value(session_err), exc_info=True)
                    try:
                        await db.rollback()
                    except Exception as rb_err:
                        logger.debug('Rollback failed (connection already closed or rolled back): %s', sanitize_log_value(rb_err))

                # Update job application (independent of workflow session update)
                duplicate_constraint_reverted = False
                try:
                    duplicate_constraint_reverted = await _update_job_application_with_final_state(
                        db, session_id, final_state
                    )
                except Exception as app_err:
                    logger.error('Workflow %s continuation: Failed to update application: %s', sanitize_log_value(session_id), sanitize_log_value(app_err), exc_info=True)
                    try:
                        await db.rollback()
                    except Exception as rb_err:
                        logger.debug('Rollback failed (connection already closed or rolled back): %s', sanitize_log_value(rb_err))

                if duplicate_constraint_reverted:
                    logger.warning('Workflow %s continuation: duplicate job (uq_user_job_company_active) — session reverted and application hidden', sanitize_log_value(session_id))
                else:
                    logger.info('Workflow %s continuation completed successfully', sanitize_log_value(session_id))
                await invalidate_workflow_state(session_id)

            except Exception as e:
                logger.error('Workflow %s continuation failed: %s', sanitize_log_value(session_id), sanitize_log_value(e), exc_info=True)
                try:
                    await db.rollback()
                except Exception as rb_err:
                    logger.debug('Rollback failed (connection already closed or rolled back): %s', sanitize_log_value(rb_err))
                try:
                    # Only the dispatch owner may fail the session: never
                    # overwrite a status a concurrent path already finalized.
                    # Rollback expired the loaded instance; re-fetch so the
                    # check reads current DB state.
                    from sqlalchemy.orm.attributes import flag_modified
                    fresh = (
                        await db.execute(
                            select(WorkflowSession).where(
                                WorkflowSession.session_id == session_id
                            )
                        )
                    ).scalar_one_or_none()
                    if fresh is not None and fresh.workflow_status == WorkflowStatus.IN_PROGRESS.value:
                        fresh.workflow_status = WorkflowStatus.FAILED.value
                        fresh.error_messages = (fresh.error_messages or []) + [_safe_error_msg(e, False)]  # persisted text must never be the debug/raw variant
                        flag_modified(fresh, "error_messages")
                        _strip_agent_outputs_on_session_model(fresh)
                        await _soft_delete_job_application_for_failed_workflow(db, session_id)
                        await db.commit()
                    else:
                        logger.warning('Workflow %s continuation failed but status is %s — not overwriting', sanitize_log_value(session_id), sanitize_log_value(fresh.workflow_status if fresh else None))
                except Exception as rollback_err:
                    logger.error('Workflow %s: Failed to save continuation error state: %s', sanitize_log_value(session_id), sanitize_log_value(rollback_err), exc_info=True)
                await invalidate_workflow_state(session_id)

    except Exception as e:
        logger.error('Background workflow continuation failed: %s', sanitize_log_value(e), exc_info=True)
        try:
            # Top-level errors are pre-flight failures (load / LLM-context /
            # broadcast) — the graph never ran or its failure was already
            # handled inside. Revert to the pre-dispatch status so the user
            # can retry (e.g. after adding an API key) instead of destroying
            # a completed analysis.
            async with get_session() as _db:
                await _db.execute(
                    update(WorkflowSession)
                    .where(
                        WorkflowSession.session_id == session_id,
                        WorkflowSession.workflow_status == WorkflowStatus.IN_PROGRESS.value,
                    )
                    .values(
                        workflow_status=WorkflowStatus.AWAITING_CONFIRMATION.value,
                    )
                )
                await _db.commit()
        except Exception as _update_err:
            logger.error('Workflow %s: failed to revert status after top-level continuation error: %s', sanitize_log_value(session_id), sanitize_log_value(_update_err), exc_info=True)


async def _resume_failed_workflow_background(session_id: str, user_id: Optional[str] = None) -> None:
    """Resume a failed workflow from its last pre-failure checkpoint."""
    try:
        async with get_session() as db:
            # Get workflow session
            result = await db.execute(
                select(WorkflowSession).where(WorkflowSession.session_id == session_id)
            )
            workflow_session = result.scalar_one_or_none()

            if not workflow_session:
                logger.error('Workflow session %s not found for resume', sanitize_log_value(session_id))
                return

            # Idempotency guard: the endpoint CAS already claimed FAILED ->
            # IN_PROGRESS, so proceed regardless of FAILED here (a direct
            # dispatch with a still-failed row is also resumed). Only skip
            # statuses a concurrent path may already have finalized.
            _resume_idempotent_statuses = {
                WorkflowStatus.COMPLETED.value,
                WorkflowStatus.ANALYSIS_COMPLETE.value,
                WorkflowStatus.AWAITING_CONFIRMATION.value,
            }
            if workflow_session.workflow_status in _resume_idempotent_statuses:
                logger.warning("Workflow %s already in status '%s' — skipping retry resume", sanitize_log_value(session_id), sanitize_log_value(workflow_session.workflow_status))
                return

            ws_user_id = user_id or str(workflow_session.user_id)

            # Notify clients that the workflow is resuming
            await broadcast_workflow_resumed(ws_user_id, session_id)

            # Resolve per-user LLM credentials (BYOK / Ollama)
            user_api_key = None
            if user_id:
                try:
                    from utils.llm_context import require_user_llm_context
                    user_result = await db.execute(
                        select(User).where(User.id == uuid.UUID(user_id))
                    )
                    user = user_result.scalar_one_or_none()
                    _u, llm_ctx, _p = await require_user_llm_context(
                        db, uuid.UUID(user_id), user=user
                    )
                    user_api_key = llm_ctx.user_api_key
                    workflow_session.user_data = {
                        **(workflow_session.user_data or {}),
                        "llm_provider": llm_ctx.provider,
                    }
                except APIError:
                    # CFG_6001 etc. must fail the task loudly (outer handler
                    # reverts to FAILED + reports), not continue keyless into
                    # the agents and fail later with a confusing error.
                    raise
                except Exception as e:
                    logger.warning(
                        "Failed to resolve LLM context for resume: %s",
                        sanitize_log_value(e),
                        exc_info=True,
                    )

            # Initialize workflow
            workflow = JobApplicationWorkflow(db)

            try:
                final_state = await workflow.resume_failed_workflow(
                    session_id=session_id,
                    user_api_key=user_api_key,
                )

                # Update workflow session with results
                try:
                    await _update_workflow_session_with_state(db, session_id, final_state)
                except Exception as session_err:
                    logger.error('Workflow %s resume: Failed to update session: %s', sanitize_log_value(session_id), sanitize_log_value(session_err), exc_info=True)
                    try:
                        await db.rollback()
                    except Exception as rb_err:
                        logger.debug('Rollback failed (connection already closed or rolled back): %s', sanitize_log_value(rb_err))

                # Update job application (independent of workflow session update)
                duplicate_constraint_reverted = False
                app_update_completed = False
                try:
                    duplicate_constraint_reverted = await _update_job_application_with_final_state(
                        db, session_id, final_state
                    )
                    app_update_completed = True
                except Exception as app_err:
                    logger.error('Workflow %s resume: Failed to update application: %s', sanitize_log_value(session_id), sanitize_log_value(app_err), exc_info=True)
                    try:
                        await db.rollback()
                    except Exception as rb_err:
                        logger.debug('Rollback failed (connection already closed or rolled back): %s', sanitize_log_value(rb_err))

                # On failure the application row was soft-deleted; a
                # successful resume must make it visible again. The final-
                # state helper above sets status/title/company but never
                # clears deleted_at, so restore it here — unless it reverted
                # for a duplicate constraint (returns True) or the run is
                # failed again. The partial unique index
                # uq_user_job_company_active may conflict if the user
                # recreated the same application meanwhile; keep it hidden
                # in that case.
                if (
                    app_update_completed
                    and not duplicate_constraint_reverted
                    and _normalize_workflow_status_string(final_state.get("workflow_status")) != WorkflowStatus.FAILED.value
                ):
                    try:
                        await db.execute(
                            update(JobApplication)
                            .where(JobApplication.session_id == session_id)
                            .values(deleted_at=None)
                        )
                        await db.commit()
                    except IntegrityError as restore_err:
                        logger.warning('Workflow %s resume: could not restore soft-deleted application (duplicate active application?): %s', sanitize_log_value(session_id), sanitize_log_value(restore_err), exc_info=True)
                        try:
                            await db.rollback()
                        except Exception as rb_err:
                            logger.debug('Rollback failed (connection already closed or rolled back): %s', sanitize_log_value(rb_err))
                    except Exception as restore_err:
                        logger.warning('Workflow %s resume: failed to restore soft-deleted application: %s', sanitize_log_value(session_id), sanitize_log_value(restore_err), exc_info=True)
                        try:
                            await db.rollback()
                        except Exception as rb_err:
                            logger.debug('Rollback failed (connection already closed or rolled back): %s', sanitize_log_value(rb_err))

                if duplicate_constraint_reverted:
                    logger.warning('Workflow %s resume: duplicate job (uq_user_job_company_active) — session reverted and application hidden', sanitize_log_value(session_id))
                else:
                    logger.info('Workflow %s resume completed successfully', sanitize_log_value(session_id))
                await invalidate_workflow_state(session_id)

            except Exception as e:
                logger.error('Workflow %s resume failed: %s', sanitize_log_value(session_id), sanitize_log_value(e), exc_info=True)
                try:
                    await db.rollback()
                except Exception as rb_err:
                    logger.debug('Rollback failed (connection already closed or rolled back): %s', sanitize_log_value(rb_err))
                try:
                    # Only the dispatch owner may fail the session: never
                    # overwrite a status a concurrent path already finalized.
                    # Rollback expired the loaded instance; re-fetch so the
                    # check reads current DB state.
                    from sqlalchemy.orm.attributes import flag_modified
                    fresh = (
                        await db.execute(
                            select(WorkflowSession).where(
                                WorkflowSession.session_id == session_id
                            )
                        )
                    ).scalar_one_or_none()
                    if fresh is not None and fresh.workflow_status == WorkflowStatus.IN_PROGRESS.value:
                        fresh.workflow_status = WorkflowStatus.FAILED.value
                        fresh.error_messages = (fresh.error_messages or []) + [_safe_error_msg(e, False)]  # persisted text must never be the debug/raw variant
                        flag_modified(fresh, "error_messages")
                        _strip_agent_outputs_on_session_model(fresh)
                        await _soft_delete_job_application_for_failed_workflow(db, session_id)
                        await db.commit()
                    else:
                        logger.warning('Workflow %s resume failed but status is %s — not overwriting', sanitize_log_value(session_id), sanitize_log_value(fresh.workflow_status if fresh else None))
                except Exception as rollback_err:
                    logger.error('Workflow %s: Failed to save resume error state: %s', sanitize_log_value(session_id), sanitize_log_value(rollback_err), exc_info=True)
                await invalidate_workflow_state(session_id)

    except Exception as e:
        logger.error('Background workflow resume failed: %s', sanitize_log_value(e), exc_info=True)
        try:
            # Top-level errors are pre-flight failures (load / LLM-context /
            # broadcast) — the graph never ran or its failure was already
            # handled inside. Revert to the pre-dispatch status (FAILED) so
            # the user can retry the resume.
            async with get_session() as _db:
                await _db.execute(
                    update(WorkflowSession)
                    .where(
                        WorkflowSession.session_id == session_id,
                        WorkflowSession.workflow_status == WorkflowStatus.IN_PROGRESS.value,
                    )
                    .values(
                        workflow_status=WorkflowStatus.FAILED.value,
                    )
                )
                await _db.commit()
        except Exception as _update_err:
            logger.error('Workflow %s: failed to revert status after top-level resume error: %s', sanitize_log_value(session_id), sanitize_log_value(_update_err), exc_info=True)


async def _generate_documents_background(
    session_id: str, user_id: Optional[str] = None
) -> None:
    """Run resume advisor + cover letter writer for an ANALYSIS_COMPLETE session."""
    try:
        async with get_session() as db:
            result = await db.execute(
                select(WorkflowSession).where(WorkflowSession.session_id == session_id)
            )
            workflow_session = result.scalar_one_or_none()

            if not workflow_session:
                logger.error('Session %s not found for document generation', sanitize_log_value(session_id))
                return

            # Idempotency guard: skip if documents were already generated or if
            # the session failed.  Cloud Tasks retries should not overwrite results.
            _doc_gen_idempotent_statuses = {
                WorkflowStatus.COMPLETED.value,
                WorkflowStatus.FAILED.value,
            }
            if workflow_session.workflow_status in _doc_gen_idempotent_statuses:
                logger.warning('Document generation for %s already terminal (status: %s) — skipping retry', sanitize_log_value(session_id), sanitize_log_value(workflow_session.workflow_status))
                return

            ws_user_id = user_id or str(workflow_session.user_id)

            # Notify clients that document generation is starting
            await broadcast_document_generation_started(ws_user_id, session_id)

            user_api_key = None
            if user_id:
                user_result = await db.execute(
                    select(User).where(User.id == uuid.UUID(user_id))
                )
                user = user_result.scalar_one_or_none()
                if user:
                    try:
                        from utils.llm_context import require_user_llm_context
                        _u, llm_ctx, _p = await require_user_llm_context(
                            db, user.id, user=user
                        )
                        user_api_key = llm_ctx.user_api_key
                        workflow_session.user_data = {
                            **(workflow_session.user_data or {}),
                            "llm_provider": llm_ctx.provider,
                        }
                    except APIError:
                        raise
                    except Exception as e:
                        logger.warning(
                            "Failed to resolve LLM context for document generation: %s",
                            sanitize_log_value(e),
                            exc_info=True,
                        )

            workflow = JobApplicationWorkflow(db)

            try:
                final_state = await workflow.run_document_generation(
                    session_id=session_id,
                    user_api_key=user_api_key,
                )

                try:
                    await _update_workflow_session_with_state(db, session_id, final_state)
                except Exception as session_err:
                    logger.error('Session %s: failed to persist document results: %s', sanitize_log_value(session_id), sanitize_log_value(session_err), exc_info=True)
                    try:
                        await db.rollback()
                    except Exception as rb_err:
                        logger.debug('Rollback failed (connection already closed or rolled back): %s', sanitize_log_value(rb_err))

                duplicate_constraint_reverted = False
                try:
                    duplicate_constraint_reverted = await _update_job_application_with_final_state(
                        db, session_id, final_state
                    )
                except Exception as app_err:
                    logger.error('Session %s: failed to update application after documents: %s', sanitize_log_value(session_id), sanitize_log_value(app_err), exc_info=True)
                    try:
                        await db.rollback()
                    except Exception as rb_err:
                        logger.debug('Rollback failed (connection already closed or rolled back): %s', sanitize_log_value(rb_err))

                if duplicate_constraint_reverted:
                    logger.warning('Session %s: duplicate job after documents (uq_user_job_company_active) — session reverted and application hidden', sanitize_log_value(session_id))
                else:
                    logger.info('Document generation completed for session %s', sanitize_log_value(session_id))

            except Exception as e:
                logger.error('Document generation failed for session %s: %s', sanitize_log_value(session_id), sanitize_log_value(e), exc_info=True)
                try:
                    await db.rollback()
                except Exception as rb_err:
                    logger.debug('Rollback failed (connection already closed or rolled back): %s', sanitize_log_value(rb_err))
                try:
                    # Document generation failed, but the analysis phase already
                    # succeeded once: revert to analysis_complete (retryable)
                    # and keep outputs instead of failing + stripping the
                    # completed analysis. Rollback expired the loaded
                    # instance; re-fetch so the check reads current DB state.
                    from sqlalchemy.orm.attributes import flag_modified
                    fresh = (
                        await db.execute(
                            select(WorkflowSession).where(
                                WorkflowSession.session_id == session_id
                            )
                        )
                    ).scalar_one_or_none()
                    if fresh is not None and fresh.workflow_status == WorkflowStatus.IN_PROGRESS.value:
                        fresh.workflow_status = WorkflowStatus.ANALYSIS_COMPLETE.value
                        fresh.error_messages = (fresh.error_messages or []) + [_safe_error_msg(e, False)]  # persisted text must never be the debug/raw variant
                        flag_modified(fresh, "error_messages")
                        await db.commit()
                    else:
                        logger.warning('Session %s doc-gen failed but status is %s — not overwriting', sanitize_log_value(session_id), sanitize_log_value(fresh.workflow_status if fresh else None))
                except Exception as rollback_err:
                    logger.error('Session %s: failed to persist error state: %s', sanitize_log_value(session_id), sanitize_log_value(rollback_err), exc_info=True)

    except Exception as e:
        logger.error('Background document generation task failed: %s', sanitize_log_value(e), exc_info=True)
        try:
            # Pre-flight failure (e.g. CFG_6001): revert to analysis_complete
            # so generation can be retried; never null a completed analysis.
            async with get_session() as _db:
                await _db.execute(
                    update(WorkflowSession)
                    .where(
                        WorkflowSession.session_id == session_id,
                        WorkflowSession.workflow_status == WorkflowStatus.IN_PROGRESS.value,
                    )
                    .values(
                        workflow_status=WorkflowStatus.ANALYSIS_COMPLETE.value,
                    )
                )
                await _db.commit()
        except Exception as _update_err:
            logger.error('Session %s: failed to revert status after top-level doc gen error: %s', sanitize_log_value(session_id), sanitize_log_value(_update_err), exc_info=True)


async def _update_workflow_session_with_state(
    db: AsyncSession,
    session_id: str,
    final_state: Dict[str, Any],
) -> None:
    """Update workflow session with final state."""
    result = await db.execute(
        select(WorkflowSession).where(WorkflowSession.session_id == session_id)
    )
    workflow_session = result.scalar_one_or_none()

    if not workflow_session:
        return

    from sqlalchemy.orm.attributes import flag_modified

    # Update fields from state
    workflow_session.workflow_status = final_state.get("workflow_status", WorkflowStatus.COMPLETED.value)
    workflow_session.current_phase = final_state.get("current_phase", WorkflowPhase.COMPLETED.value)
    workflow_session.current_agent = final_state.get("current_agent")
    workflow_session.agent_status = final_state.get("agent_status", {})
    workflow_session.error_messages = final_state.get("error_messages", [])

    flag_modified(workflow_session, "agent_status")
    flag_modified(workflow_session, "error_messages")

    # Failed workflows must not retain partial agent outputs in the session row.
    if _normalize_workflow_status_string(final_state.get("workflow_status")) == WorkflowStatus.FAILED.value:
        for _col in (
            "job_analysis",
            "company_research",
            "profile_matching",
            "resume_recommendations",
            "cover_letter",
        ):
            setattr(workflow_session, _col, None)
            flag_modified(workflow_session, _col)
    else:
        if final_state.get("job_analysis"):
            workflow_session.job_analysis = final_state["job_analysis"]
            flag_modified(workflow_session, "job_analysis")
        if final_state.get("company_research"):
            workflow_session.company_research = final_state["company_research"]
            flag_modified(workflow_session, "company_research")
        if final_state.get("profile_matching"):
            workflow_session.profile_matching = final_state["profile_matching"]
            flag_modified(workflow_session, "profile_matching")
        if final_state.get("resume_recommendations"):
            workflow_session.resume_recommendations = final_state["resume_recommendations"]
            flag_modified(workflow_session, "resume_recommendations")
        if final_state.get("cover_letter"):
            workflow_session.cover_letter = final_state["cover_letter"]
            flag_modified(workflow_session, "cover_letter")

    await db.commit()


def _normalize_workflow_status_string(raw: Any) -> str:
    """Coerce workflow_status from final_state (enum or str) to a lowercase string."""
    if raw is None:
        return str(WorkflowStatus.COMPLETED.value)
    if hasattr(raw, "value"):
        return str(raw.value).strip().lower()
    return str(raw).strip().lower()


async def _update_job_application_with_final_state(
    db: AsyncSession,
    session_id: str,
    final_state: Dict[str, Any],
) -> bool:
    """
    Update job application based on final workflow state.

    Returns:
        True if the run hit ``uq_user_job_company`` after the workflow had already
        completed in the session row — the session was reverted to failed and the
        application soft-deleted (duplicate job). Caller should not log success.
    """
    logger.info('Updating job application for session %s', sanitize_log_value(session_id))

    # Get job analysis for title and company.
    # Use `or {}` instead of a default — when a workflow fails, job_analysis is
    # explicitly None in the state dict, so get(..., {}) still returns None.
    job_analysis = final_state.get("job_analysis") or {}
    job_title = job_analysis.get("job_title")
    company_name = job_analysis.get("company_name")

    ws_raw = final_state.get("workflow_status")
    workflow_status_norm = _normalize_workflow_status_string(ws_raw)

    logger.info('Job application update: title=%s, company=%s, workflow_status=%s (normalized=%s)', sanitize_log_value(job_title), sanitize_log_value(company_name), sanitize_log_value(ws_raw), sanitize_log_value(workflow_status_norm))

    # Determine application status
    failed_workflow = False

    if workflow_status_norm == WorkflowStatus.COMPLETED.value:
        app_status = ApplicationStatus.COMPLETED.value
    elif workflow_status_norm == WorkflowStatus.ANALYSIS_COMPLETE.value:
        app_status = ApplicationStatus.COMPLETED.value
    elif workflow_status_norm == WorkflowStatus.AWAITING_CONFIRMATION.value:
        app_status = ApplicationStatus.COMPLETED.value
    elif workflow_status_norm == WorkflowStatus.FAILED.value:
        app_status = ApplicationStatus.FAILED.value
        failed_workflow = True
    else:
        app_status = ApplicationStatus.PROCESSING.value

    # Match score is derived at read time from profile_matching.final_scores
    # (see api/applications.py) — no denormalized column to maintain here.

    # Update application.
    # Try the full update (status + title + company) inside a savepoint.
    # If ``uq_user_job_company_active`` fires on a completed workflow, we revert the session row
    # and soft-delete this application (see IntegrityError branch) — we do not drop
    # title/company and leave a second visible card.
    now_ts = datetime.now(timezone.utc)
    full_values: Dict[str, Any] = {
        "status": app_status,
        "updated_at": now_ts,
    }
    if failed_workflow:
        full_values["deleted_at"] = now_ts
    if job_title:
        full_values["job_title"] = job_title
    if company_name:
        full_values["company_name"] = company_name

    attempted_title_company = bool(job_title or company_name)

    try:
        async with db.begin_nested():
            await db.execute(
                update(JobApplication)
                .where(JobApplication.session_id == session_id)
                .values(**full_values)
            )
    except IntegrityError:
        # Unique on (user_id, job_title, company_name) for active rows — do not strip
        # title/company and "complete" anyway; that leaves two cards with the same
        # display names (list API falls back to job_analysis). Revert session + hide row.
        if attempted_title_company and not failed_workflow:
            logger.warning('Workflow %s: duplicate constraint on job_applications (uq_user_job_company_active) — reverting completed session and soft-deleting row', sanitize_log_value(session_id))
            ws_user_id = await _revert_workflow_session_after_duplicate_job_constraint(
                db, session_id
            )
            await _soft_delete_job_application_for_failed_workflow(db, session_id)
            await db.commit()
            if ws_user_id:
                try:
                    await broadcast_workflow_error(
                        user_id=ws_user_id,
                        session_id=session_id,
                        error_message=_DUPLICATE_JOB_CONSTRAINT_MESSAGE,
                        failed_agent=None,
                    )
                except Exception as broadcast_err:
                    logger.debug('broadcast_workflow_error after duplicate constraint: %s', sanitize_log_value(broadcast_err), exc_info=True)
            return True

        # Failed workflow path: still persist status/deleted_at without title churn.
        logger.warning('Workflow %s: duplicate constraint on job_applications — retrying without title/company', sanitize_log_value(session_id))
        minimal_values: Dict[str, Any] = {
            "status": app_status,
            "updated_at": now_ts,
        }
        if failed_workflow:
            minimal_values["deleted_at"] = now_ts
        await db.execute(
            update(JobApplication)
            .where(JobApplication.session_id == session_id)
            .values(**minimal_values)
        )

    await db.commit()
    return False


# =============================================================================
# WORKFLOW HISTORY / LIST
# =============================================================================


class WorkflowHistoryItem(BaseModel):
    """Summary item for the workflow history list."""

    session_id: str
    workflow_status: str
    current_phase: Optional[str] = None
    job_title: Optional[str] = None
    company_name: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class WorkflowHistoryResponse(BaseModel):
    """Paginated list of workflow sessions."""

    sessions: List[WorkflowHistoryItem]
    total: int
    page: int
    per_page: int
    has_next: bool
    has_prev: bool


@router.get("/history", response_model=WorkflowHistoryResponse)
async def list_workflow_history(
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
    page: int = Query(default=1, ge=1, le=10000, description="Page number (1-indexed)"),
    per_page: int = Query(default=10, ge=1, le=100, description="Items per page"),
    status_filter: Optional[str] = Query(default=None, description="Filter by workflow_status"),
    sort: Optional[str] = Query(
        default="created_desc",
        description="Sort order: created_desc | created_asc | updated_desc",
    ),
) -> WorkflowHistoryResponse:
    """
    List the calling user's workflow sessions with pagination.

    Args:
        page: Page number (1-indexed)
        per_page: Results per page (max 100)
        status_filter: Optional workflow status filter
        sort: Sort order (created_desc, created_asc, updated_desc)

    Returns:
        Paginated WorkflowHistoryResponse
    """
    try:
        user_id = get_user_uuid(current_user)

        base_where = [WorkflowSession.user_id == user_id]
        if status_filter:
            base_where.append(WorkflowSession.workflow_status == status_filter)

        from sqlalchemy import and_ as sql_and

        count_result = await db.execute(
            select(func.count()).where(sql_and(*base_where))
        )
        total: int = count_result.scalar() or 0

        sort_map = {
            "created_asc":  WorkflowSession.created_at.asc(),
            "updated_desc": WorkflowSession.updated_at.desc(),
        }
        order_clause = sort_map.get(sort or "", WorkflowSession.created_at.desc())

        result = await db.execute(
            select(WorkflowSession)
            .where(sql_and(*base_where))
            .order_by(order_clause)
            .offset((page - 1) * per_page)
            .limit(per_page)
        )
        sessions = result.scalars().all()

        # Failed-early sessions have no job_analysis yet; fall back to the
        # JobApplication row created at workflow start (seeded with the
        # user-/extension-provided title/company) so history stays useful.
        _missing_ids = [
            str(ws.session_id)
            for ws in sessions
            if not (ws.job_analysis and ws.job_analysis.get("job_title"))
        ]
        _app_title_by_session: dict = {}
        if _missing_ids:
            _apps_result = await db.execute(
                select(JobApplication.session_id, JobApplication.job_title, JobApplication.company_name)
                .where(JobApplication.session_id.in_(_missing_ids))
            )
            for _sid, _t, _c in _apps_result.all():
                _app_title_by_session[str(_sid)] = (_t, _c)

        items = []
        for ws in sessions:
            job_title = None
            company_name = None
            if ws.job_analysis:
                job_title = ws.job_analysis.get("job_title")
                company_name = ws.job_analysis.get("company_name")
            if not job_title or not company_name:
                _fb_title, _fb_company = _app_title_by_session.get(str(ws.session_id), (None, None))
                job_title = job_title or _fb_title
                company_name = company_name or _fb_company
            items.append(
                WorkflowHistoryItem(
                    session_id=ws.session_id,
                    workflow_status=ws.workflow_status,
                    current_phase=ws.current_phase,
                    job_title=job_title,
                    company_name=company_name,
                    created_at=isoformat_utc(ws.created_at),
                    updated_at=isoformat_utc(ws.updated_at),
                )
            )

        return WorkflowHistoryResponse(
            sessions=items,
            total=total,
            page=page,
            per_page=per_page,
            has_next=(page - 1) * per_page + per_page < total,
            has_prev=page > 1,
        )

    except Exception as e:
        logger.error('Failed to list workflow history: %s', sanitize_log_value(e), exc_info=True)
        raise internal_error("Failed to list workflow history")
