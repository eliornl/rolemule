"""
Main FastAPI application for RoleMule.
This module sets up the web server, API routes, middleware, and application lifecycle.
"""

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Any, Dict
import uvicorn
import json
from utils.bcrypt_patch import apply_bcrypt_patch
from fastapi import FastAPI, Request, status, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from starlette.middleware.gzip import GZipMiddleware
from config.settings import get_settings
from utils.database import (
    connect_to_database,
    check_database_health,
    close_database_connection,
)
from utils.llm import check_gemini_health, close_gemini_client
from utils.local_kv import check_redis_health, close_redis_connection, connect_to_redis
from utils.logging_config import setup_logging, log_startup_info, sanitize_log_value
from utils.request_middleware import RequestLoggingMiddleware, SlowRequestMiddleware
from api.auth import router as auth_router
from api.profile import router as profile_router
from api.applications import router as applications_router
from api.workflow import router as workflow_router, _safe_error_msg
from api.websocket import router as websocket_router
from api.interview_prep import router as interview_prep_router
from api.hiring_outreach import router as hiring_outreach_router
from api.cv_optimizer import router as cv_optimizer_router
from api.mock_interview import router as mock_interview_router
from api.tools import router as tools_router
from api.extension_autofill import router as extension_autofill_router
from api.admin import router as admin_router
from workflows.job_application_workflow import get_initialized_workflow
from utils.json_utils import serialize_object_for_json
from utils.error_responses import APIError, ErrorCode, create_error_response, not_found_error
from utils.logging_config import request_id_var

apply_bcrypt_patch()

# Get settings for logging configuration
settings = get_settings()

# Configure logging — always respect LOG_FORMAT from env, never override it based on DEBUG
setup_logging(
    log_level=settings.log_level,
    log_format=settings.log_format,
    log_dir=settings.log_dir,
    enable_file_logging=settings.log_file_enabled,
    enable_console_logging=True,
    max_bytes=settings.log_max_bytes,
    backup_count=settings.log_backup_count,
    redact_sensitive=settings.log_redact_sensitive,
    app_name="rolemule",
    service_name="rolemule",
    service_version=settings.app_version,
    environment="server" if settings.is_production else "local",
)

logger = logging.getLogger(__name__)

# Global variables
templates: Optional[Jinja2Templates] = None

# 60s in-process memo for the /health provider ping (DB check stays per-hit)
_gemini_health_cache: Dict[str, Any] = {"value": None, "expires_at": 0.0}


async def _check_gemini_health_cached() -> bool:
    """Return check_gemini_health(), memoised for 60s via time.monotonic."""
    now = time.monotonic()
    if _gemini_health_cache["value"] is not None and now < _gemini_health_cache["expires_at"]:
        return bool(_gemini_health_cache["value"])
    value = await check_gemini_health()
    _gemini_health_cache["value"] = value
    _gemini_health_cache["expires_at"] = time.monotonic() + 60
    return bool(value)

# =============================================================================
# ASSET MANIFEST (Vite/esbuild content-hashed output)
# =============================================================================

_asset_manifest: Optional[dict] = None
_UI_DIR = Path(__file__).parent / "ui"
_MANIFEST_PATH = _UI_DIR / "static/dist/manifest.json"


def _load_asset_manifest() -> dict:
    """Load the build manifest. Cached unless DEBUG (dev rebuilds assets in place)."""
    global _asset_manifest
    from config import get_settings as _get_settings
    _settings = _get_settings()
    if _asset_manifest is not None and not _settings.debug:
        return _asset_manifest
    if _MANIFEST_PATH.exists():
        try:
            _asset_manifest = json.loads(_MANIFEST_PATH.read_text())
        except (json.JSONDecodeError, OSError) as manifest_err:
            logger.error('Failed to parse asset manifest at %s: %s', sanitize_log_value(_MANIFEST_PATH), sanitize_log_value(manifest_err))
            _asset_manifest = {}
    else:
        _asset_manifest = {}
    return _asset_manifest


def asset_url(path: str) -> str:
    """Jinja2 global: resolve a static asset to its hashed dist URL.

    In production (after `npm run build`), returns the content-hashed path so
    browsers cache permanently.  Falls back to /static/<path> in development
    when no build has been run.

    Usage in templates: {{ asset_url('js/app.js') }}
    """
    manifest = _load_asset_manifest()
    hashed = manifest.get(path)
    if hashed:
        return f"/static/dist/{hashed}"
    return f"/static/{path}"


def _ensure_templates_initialized() -> None:
    """Initialize Jinja2 templates for HTML routes and error pages."""
    global templates
    if templates is not None:
        return
    templates = Jinja2Templates(directory=str(_UI_DIR))
    templates.env.globals["asset_url"] = asset_url


def _template_response(
    request: Request,
    name: str,
    context: Optional[Dict[str, Any]] = None,
    status_code: int = 200,
) -> Response:
    """Render HTML via Jinja2 (Starlette 1.x TemplateResponse API)."""
    ctx = {k: v for k, v in (context or {}).items() if k != "request"}
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


async def _cleanup_orphaned_sessions() -> None:
    """
    Reset workflow sessions stuck in an active state from a previous server
    instance, and sweep leaked checkpoint threads.

    Sessions in INITIALIZED or IN_PROGRESS whose last update is over 2 hours
    old are assumed orphaned (no background task is still running — the
    graph itself times out at 10 minutes) and are marked FAILED, mirroring
    the normal failure path: the linked application is soft-deleted so it
    stops blocking resubmission of the same job via the dedupe index.

    The checkpoint sweep then deletes LangGraph threads for sessions that
    are already terminal, or whose application was deleted, but whose
    threads were never cleaned up (timeout/crash paths). Paused sessions
    with a live application are never swept. FAILED threads are retained
    for 7 days so the workflow can be resumed from its last checkpoint
    (POST /workflow/resume-failed/{session_id}); COMPLETED threads sweep
    after 1 hour.
    """
    from datetime import timedelta
    from sqlalchemy import and_, select, update
    from utils.database import get_session
    from models.database import ApplicationStatus, JobApplication, WorkflowSession
    from workflows.job_application_workflow import delete_session_checkpoints

    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=2)
    orphaned_statuses = ["initialized", "in_progress"]

    orphaned_ids: list[str] = []
    async with get_session() as db:
        result = await db.execute(
            select(WorkflowSession.session_id).where(
                WorkflowSession.workflow_status.in_(orphaned_statuses),
                WorkflowSession.updated_at < cutoff,
            ).limit(100)
        )
        orphaned_ids = [str(row[0]) for row in result.all()]
        if orphaned_ids:
            await db.execute(
                update(WorkflowSession)
                .where(
                    WorkflowSession.session_id.in_(orphaned_ids),
                    WorkflowSession.workflow_status.in_(orphaned_statuses),
                )
                .values(
                    workflow_status="failed",
                    error_messages=["Session interrupted by server restart. You can resume it from the failed step."],
                )
            )
            await db.execute(
                update(JobApplication)
                .where(
                    JobApplication.session_id.in_(orphaned_ids),
                    JobApplication.deleted_at.is_(None),
                )
                .values(
                    deleted_at=now,
                    status=ApplicationStatus.FAILED.value,
                    updated_at=now,
                )
            )
            await db.commit()
    if orphaned_ids:
        # Threads are retained (7-day failed retention below) so these
        # crash-interrupted sessions stay resumable from their checkpoint.
        logger.warning("Reset %s orphaned workflow session(s) to 'failed'", sanitize_log_value(len(orphaned_ids)))

    sweep_cutoff = now - timedelta(hours=1)
    failed_retention_cutoff = now - timedelta(days=7)
    sweep_ids: list[str] = []
    async with get_session() as db:
        completed = await db.execute(
            select(WorkflowSession.session_id).where(
                WorkflowSession.workflow_status == "completed",
                WorkflowSession.updated_at < sweep_cutoff,
            ).limit(100)
        )
        sweep_ids = [str(row[0]) for row in completed.all()]
        failed_old = await db.execute(
            select(WorkflowSession.session_id).where(
                WorkflowSession.workflow_status == "failed",
                WorkflowSession.updated_at < failed_retention_cutoff,
            ).limit(100)
        )
        sweep_ids += [str(row[0]) for row in failed_old.all()]
        deleted_app = await db.execute(
            select(WorkflowSession.session_id)
            .join(JobApplication, JobApplication.session_id == WorkflowSession.session_id)
            .where(
                # Failed sessions keep their application soft-deleted until a
                # resume succeeds; don't sweep their threads within the
                # 7-day resume-retention window.
                ~and_(
                    WorkflowSession.workflow_status == "failed",
                    WorkflowSession.updated_at >= failed_retention_cutoff,
                ),
                JobApplication.deleted_at.is_not(None),
                WorkflowSession.updated_at < sweep_cutoff,
            ).limit(100)
        )
        sweep_ids += [str(row[0]) for row in deleted_app.all()]
    sweep_ids = list(dict.fromkeys(sweep_ids))
    if sweep_ids:
        deleted = await delete_session_checkpoints(sweep_ids)
        if deleted:
            logger.debug('Swept %s leaked checkpoint thread(s)', sanitize_log_value(deleted))


async def _periodic_cleanup_loop() -> None:
    """Run orphan/checkpoint cleanup every 10 minutes for the process life."""
    while True:
        await asyncio.sleep(600)
        try:
            await _cleanup_orphaned_sessions()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning('Periodic orphan cleanup failed (non-fatal): %s', sanitize_log_value(e), exc_info=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan manager for startup and shutdown tasks."""

    log_startup_info(
        app_name=settings.app_name,
        version=settings.app_version,
        environment="server" if settings.is_production else "local",
        debug=settings.debug,
        host=settings.host,
        port=settings.port,
        gemini_model=settings.gemini_model,
        database_url=settings.database_url,
        log_level=settings.log_level,
    )
    logger.info("Starting RoleMule...")

    # Startup tasks
    try:
        # Create the runtime data directories with error handling
        from utils.runtime_secrets import get_data_dir

        runtime_dirs = [
            get_data_dir(),
            Path(settings.user_resume_storage_dir),
            get_data_dir() / "backups",
        ]
        if settings.log_file_enabled:
            runtime_dirs.append(Path(settings.log_dir))
        for directory in runtime_dirs:
            try:
                directory.mkdir(parents=True, exist_ok=True)
            except PermissionError:
                logger.error('Permission denied creating directory: %s', sanitize_log_value(directory))
                raise
            except OSError as e:
                logger.error('Failed to create directory %s: %s', sanitize_log_value(directory), sanitize_log_value(e), exc_info=True)
                raise

        await connect_to_database()
        logger.info("Database connection initialized successfully")

        await connect_to_redis()
        logger.info("Cache backend initialized (in-process)")

        # Initialize workflow
        await get_initialized_workflow()
        logger.info("Workflow initialized successfully")

        # Initialize templates
        _ensure_templates_initialized()
        manifest = _load_asset_manifest()  # Warm the cache at startup
        logger.info('Loaded asset manifest with %d entries', len(manifest))

        # Reset orphaned workflow sessions that were left in a running state
        # (e.g., after a crash or forced restart). Background task sessions
        # that never completed will be marked as failed so users get clear feedback.
        try:
            await _cleanup_orphaned_sessions()
        except Exception as e:
            logger.warning('Orphaned session cleanup failed (non-fatal): %s', sanitize_log_value(e))

        logger.info("Application startup complete")

    except Exception as e:
        logger.error('Startup failed: %s', sanitize_log_value(e), exc_info=True)
        raise

    cleanup_task = asyncio.create_task(_periodic_cleanup_loop())

    yield

    # Shutdown tasks
    logger.info("Shutting down RoleMule...")
    cleanup_task.cancel()
    try:
        await cleanup_task
    except asyncio.CancelledError:
        logger.debug("Periodic cleanup task cancelled during shutdown", exc_info=True)
    try:
        # Close database connections
        await close_database_connection()

        # Close Redis connections
        await close_redis_connection()

        # Close Gemini connections
        await close_gemini_client()

        logger.info("Application shutdown complete")

    except Exception as e:
        logger.error('Shutdown error: %s', sanitize_log_value(e), exc_info=True)


class RequestBodySizeLimitMiddleware:
    """ASGI middleware capping the actual request body at ``max_bytes``.

    Pure ASGI (not BaseHTTPMiddleware) so chunked bodies and Content-Length
    headers that understate the real size are both caught. The body is buffered
    (bounded by the cap itself) and replayed to the downstream app untouched;
    non-HTTP scopes (websockets) pass through.
    """

    def __init__(self, app, max_bytes: int = 10 * 1024 * 1024):
        self.app = app
        self.max_bytes = max_bytes

    def _too_large(self) -> Response:
        return create_error_response(
            error_code=ErrorCode.VALIDATION_ERROR,
            message=f"Request body too large. Maximum allowed size is {self.max_bytes // (1024 * 1024)} MB.",
            status_code=413,
        )

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        declared = headers.get(b"content-length")
        if declared is not None:
            try:
                declared_len = int(declared)
            except ValueError:
                await create_error_response(
                    error_code=ErrorCode.VALIDATION_ERROR,
                    message="Invalid Content-Length header.",
                    status_code=400,
                )(scope, receive, send)
                return
            if declared_len > self.max_bytes:
                await self._too_large()(scope, receive, send)
                return

        body = b""
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body += message.get("body", b"")
            if len(body) > self.max_bytes:
                await self._too_large()(scope, receive, send)
                return
            if not message.get("more_body", False):
                break

        delivered = False

        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""

    # Custom JSON encoder for handling UUID and datetime
    class CustomJSONResponse(JSONResponse):
        def render(self, content: Any) -> bytes:
            return json.dumps(
                serialize_object_for_json(content),
                ensure_ascii=False,
                allow_nan=False,
                indent=None,
                separators=(",", ":"),
            ).encode("utf-8")

    # Create the FastAPI app
    app = FastAPI(
        title=settings.app_name,
        description=settings.app_description,
        version=settings.app_version,
        docs_url="/api/docs" if settings.debug else None,
        redoc_url="/api/redoc" if settings.debug else None,
        openapi_url="/openapi.json" if settings.debug else None,
        lifespan=lifespan,
        default_response_class=CustomJSONResponse,
    )

    # Configure middleware
    configure_middleware(app)

    # Include API routers
    include_routers(app)

    # Add custom routes
    add_custom_routes(app)

    # Add exception handlers
    add_exception_handlers(app)

    _ensure_templates_initialized()

    return app


def configure_middleware(app: FastAPI):
    """Configure middleware for the application."""

    # Request logging middleware (should be first to capture all requests)
    app.add_middleware(RequestLoggingMiddleware)

    # Slow request warning middleware
    app.add_middleware(
        SlowRequestMiddleware,
        threshold_ms=settings.slow_request_threshold_ms,
    )
    
    # Security headers middleware
    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        """Add security headers to all responses."""
        import secrets as _secrets

        # Generate a per-request nonce BEFORE calling the route handler so
        # templates can embed it in inline <script> tags via request.state.csp_nonce.
        nonce = _secrets.token_urlsafe(16)
        request.state.csp_nonce = nonce

        response = await call_next(request)

        # Prevent MIME type sniffing
        response.headers["X-Content-Type-Options"] = "nosniff"

        # Prevent clickjacking
        response.headers["X-Frame-Options"] = "DENY"

        # XSS protection (legacy, but still useful for older browsers)
        response.headers["X-XSS-Protection"] = "1; mode=block"

        # Control referrer information
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"

        # Restrict browser features
        response.headers["Permissions-Policy"] = "camera=(), microphone=(self), geolocation=()"

        # HSTS - only in production (Cloud Run provides HTTPS)
        if settings.is_production:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"

        # Content Security Policy — nonce-based (no 'unsafe-inline' for scripts or styles).
        # All inline <script> and <style> blocks across all templates carry
        # nonce="{{ request.state.csp_nonce | default('') }}", generated above before
        # call_next() so the template can embed it.
        #
        # Assets are self-hosted: Bootstrap, Font Awesome, and fonts all come from
        # /static. WebSocket upgrades stay on the same origin.
        script_src = f"'self' 'nonce-{nonce}'"
        style_src = f"'self' 'nonce-{nonce}'"
        connect_src = "'self' ws: wss:"

        csp_directives = [
            "default-src 'self' blob:",
            f"script-src {script_src}",
            f"style-src {style_src}",
            "font-src 'self'",
            "img-src 'self' data: https:",
            f"connect-src {connect_src}",
            "frame-src 'none'",
            "object-src 'none'",
            "base-uri 'self'",
            "form-action 'self'",
        ]
        if settings.is_production:
            csp_directives.append("upgrade-insecure-requests")
        response.headers["Content-Security-Policy"] = "; ".join(csp_directives)

        # Content-hashed dist assets never change at a given URL — cache hard.
        # Only /static/dist/ (hashed); never all of /static.
        if str(request.url.path).startswith("/static/dist/"):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"

        return response
    
    # X-API-Version header on all /api/v1/ responses
    @app.middleware("http")
    async def api_version_header_middleware(request: Request, call_next):
        """Stamp every /api/v1/ response with the current API version."""
        response = await call_next(request)
        if str(request.url.path).startswith("/api/v1/"):
            response.headers["X-API-Version"] = "1"
        return response

    # Global request body size limit (10 MB). Pure ASGI so the actual streamed
    # body is measured — see RequestBodySizeLimitMiddleware below.
    app.add_middleware(RequestBodySizeLimitMiddleware, max_bytes=10 * 1024 * 1024)

    # API rate limiting middleware
    @app.middleware("http")
    async def api_rate_limit_middleware(request: Request, call_next):
        """Apply rate limiting to API endpoints."""
        from utils.cache import check_rate_limit_with_headers
        
        path = str(request.url.path)
        
        # Only rate limit API endpoints (not static files, health checks, etc.)
        if not path.startswith("/api/"):
            return await call_next(request)
        
        # Skip rate limiting for certain endpoints
        skip_paths = ["/health", "/api/v1/ws/", "/api/v1/auth/login", "/api/v1/auth/register"]
        if any(path.startswith(skip) for skip in skip_paths):
            return await call_next(request)
        
        # Get client IP: use the TCP-level peer address (set by Cloud Run/uvicorn)
        # which is not spoofable.  X-Forwarded-For's first entry is client-controlled
        # and must NOT be used for security decisions.
        client_ip = request.client.host if request.client else "unknown"

        # Try to get user ID from Authorization header for more accurate limiting
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            # Use a SHA-256 hash of the token as identifier (more specific than IP)
            import hashlib
            token_hash = hashlib.sha256(auth_header.encode()).hexdigest()[:16]
            identifier = f"api:{token_hash}"
        else:
            identifier = f"api:{client_ip}"
        
        # Rate limit: 100 requests per minute per user/IP (disabled in TESTING to keep E2E/CI clean)
        from config.settings import get_settings
        if get_settings().testing:
            return await call_next(request)

        result = await check_rate_limit_with_headers(
            identifier=identifier,
            limit=100,
            window_seconds=60,
        )
        
        if not result.allowed:
            return create_error_response(
                error_code=ErrorCode.RATE_LIMIT_EXCEEDED,
                message="Too many requests. Please slow down.",
                status_code=429,
                headers={
                    "Retry-After": str(result.reset_seconds),
                    "X-RateLimit-Limit": str(result.limit),
                    "X-RateLimit-Remaining": "0",
                    "X-RateLimit-Reset": str(result.reset_seconds),
                },
            )
        
        # Process request and add rate limit headers to response
        response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(result.limit)
        response.headers["X-RateLimit-Remaining"] = str(result.remaining)
        response.headers["X-RateLimit-Reset"] = str(result.reset_seconds)
        
        return response
    
    # Maintenance mode middleware
    @app.middleware("http")
    async def maintenance_mode_middleware(request: Request, call_next):
        """Check for maintenance mode and return maintenance page if enabled."""
        from utils.maintenance import is_maintenance_mode, should_bypass_maintenance, get_maintenance_info
        
        path = str(request.url.path)
        
        # Allow certain paths to bypass maintenance mode
        if should_bypass_maintenance(path):
            return await call_next(request)
        
        # Check if maintenance mode is enabled
        if await is_maintenance_mode():
            # For API requests, return JSON
            accept = request.headers.get("accept", "")
            if "application/json" in accept or path.startswith("/api/"):
                maintenance_info = await get_maintenance_info()
                return JSONResponse(
                    status_code=503,
                    content={
                        "error": "maintenance",
                        "message": maintenance_info.get("message", "Service under maintenance"),
                        "estimated_end": maintenance_info.get("estimated_end"),
                    },
                    headers={"Retry-After": "300"},  # 5 minutes
                )
            
            # For browser requests, serve maintenance page
            if templates is not None:
                maintenance_info = await get_maintenance_info()
                return _template_response(request,
                    "maintenance.html",
                    {
                        "request": request,
                        "app_name": settings.app_name,
                        "message": maintenance_info.get("message"),
                        "estimated_end": maintenance_info.get("estimated_end"),
                    },
                    status_code=503,
                )
        
        return await call_next(request)

    # CORS middleware
    origins = (
        settings.cors_origins
        if isinstance(settings.cors_origins, list)
        else [settings.cors_origins]
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=settings.cors_credentials,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Accept", "X-Requested-With"],
    )

    # Trusted Host middleware
    try:
        allowed_hosts = settings.allowed_hosts
        if allowed_hosts:
            # Ensure we have at least one valid host
            if not isinstance(allowed_hosts, list):
                allowed_hosts = [
                    h.strip() for h in str(allowed_hosts).split(",") if h.strip()
                ]

            # Always include localhost and 127.0.0.1 for development
            if "localhost" not in allowed_hosts:
                allowed_hosts.append("localhost")
            if "127.0.0.1" not in allowed_hosts:
                allowed_hosts.append("127.0.0.1")

            # Allow 0.0.0.0 in non-production so browsing directly to
            # http://0.0.0.0:8000 works without a "Invalid host header" error.
            if not settings.is_production and "0.0.0.0" not in allowed_hosts:
                allowed_hosts.append("0.0.0.0")

            logger.info('Configuring Trusted Hosts with: %s', sanitize_log_value(allowed_hosts))
            app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)
    except Exception as e:
        logger.error('Error configuring TrustedHostMiddleware: %s', sanitize_log_value(e), exc_info=True)
        if settings.is_production:
            fallback_hosts = ["localhost", "127.0.0.1"]
            logger.warning('Using fallback hosts: %s', sanitize_log_value(fallback_hosts))
            app.add_middleware(TrustedHostMiddleware, allowed_hosts=fallback_hosts)

    # Gzip responses >= 1KB (last added = outermost, compresses on the way out)
    app.add_middleware(GZipMiddleware, minimum_size=1000)


def include_routers(app: FastAPI):
    """Include API routers with versioning."""

    # API v1 routes (current version)
    API_V1_PREFIX = "/api/v1"
    
    app.include_router(auth_router, prefix=f"{API_V1_PREFIX}/auth", tags=["Authentication"])
    app.include_router(profile_router, prefix=f"{API_V1_PREFIX}/profile", tags=["User Profile"])
    app.include_router(
        applications_router, prefix=f"{API_V1_PREFIX}/applications", tags=["Job Applications"]
    )
    app.include_router(workflow_router, prefix=f"{API_V1_PREFIX}/workflow", tags=["Workflow"])
    app.include_router(
        interview_prep_router, prefix=f"{API_V1_PREFIX}/interview-prep", tags=["Interview Prep"]
    )
    app.include_router(
        hiring_outreach_router,
        prefix=f"{API_V1_PREFIX}/hiring-outreach",
        tags=["Hiring Outreach"],
    )
    app.include_router(
        cv_optimizer_router, prefix=f"{API_V1_PREFIX}/cv-optimizer", tags=["CV Optimizer"]
    )
    app.include_router(
        mock_interview_router,
        prefix=f"{API_V1_PREFIX}/mock-interview",
        tags=["Mock Interview"],
    )
    app.include_router(
        tools_router, prefix=f"{API_V1_PREFIX}/tools", tags=["Career Tools"]
    )
    app.include_router(
        extension_autofill_router,
        prefix=f"{API_V1_PREFIX}/extension",
        tags=["Extension"],
    )
    app.include_router(websocket_router, prefix=f"{API_V1_PREFIX}", tags=["WebSocket"])
    app.include_router(admin_router, prefix=f"{API_V1_PREFIX}", tags=["Admin"])


    # Cache stats endpoint for monitoring — requires admin authentication
    from fastapi import Depends
    from utils.auth import get_current_user, require_admin

    @app.get("/api/v1/cache/stats", tags=["Monitoring"])
    async def cache_stats(current_user: Dict[str, Any] = Depends(require_admin)):
        """Get Redis cache statistics for monitoring. Requires admin role."""
        try:
            from utils.cache import get_cache_stats

            stats = await get_cache_stats()
            try:
                from utils.llm.client import get_llm_usage_stats

                llm_usage = get_llm_usage_stats()
                if hasattr(llm_usage, "__await__"):
                    llm_usage = await llm_usage
                stats["llm_usage"] = llm_usage if isinstance(llm_usage, dict) else {}
            except Exception as usage_err:
                logger.warning('Failed to get llm usage stats: %s', sanitize_log_value(usage_err))
                stats["llm_usage"] = {}
            return stats
        except Exception as e:
            logger.warning('Failed to get cache stats: %s', sanitize_log_value(e))
            return {"status": "unavailable", "error": "Cache unavailable", "llm_usage": {}}

    @app.get("/api/v1/profile/llm-usage", tags=["Profile"])
    async def llm_usage(current_user: Dict[str, Any] = Depends(get_current_user)):
        """Per-model LLM usage counters for this server run. Authenticated."""
        empty = {
            "by_model": {},
            "total_calls": 0,
            "total_input_tokens": 0,
            "total_output_tokens": 0,
            "total_tokens": 0,
            "total_cached_tokens": 0,
        }
        try:
            from utils.llm.client import get_llm_usage_stats

            usage = get_llm_usage_stats()
            if hasattr(usage, "__await__"):
                usage = await usage
            if not isinstance(usage, dict):
                return empty
            by_model = usage.get("by_model")
            by_model = by_model if isinstance(by_model, dict) else {}
            return {
                "by_model": by_model,
                "total_calls": usage.get("total_calls") or 0,
                "total_input_tokens": usage.get("total_input_tokens") or 0,
                "total_output_tokens": usage.get("total_output_tokens") or 0,
                "total_tokens": usage.get("total_tokens")
                or sum((e.get("total_tokens") or 0) for e in by_model.values()),
                "total_cached_tokens": usage.get("total_cached_tokens")
                or sum((e.get("cached_tokens") or 0) for e in by_model.values()),
            }
        except Exception as e:
            logger.warning('Failed to get llm usage stats: %s', sanitize_log_value(e))
            return empty


def add_custom_routes(app: FastAPI):
    """Add custom routes for the application."""

    # Health check endpoint
    @app.get("/health")
    async def health_check():
        """Health check endpoint for Cloud Run and application monitoring.

        Always returns 200 OK (Cloud Run requirement), even when services are degraded.
        The actual health status is in the response body.
        """
        try:
            services_status: Dict[str, str] = {}
            overall_status: str = "healthy"

            # Check database service - critical for application
            try:
                db_healthy = await check_database_health()
                services_status["database"] = "healthy" if db_healthy else "degraded"
                if not db_healthy:
                    overall_status = "degraded"
                    logger.warning(
                        "Database health check failed but continuing operation"
                    )
            except Exception as e:
                services_status["database"] = "degraded"
                overall_status = "degraded"
                logger.error('Database health check error: %s', sanitize_log_value(e), exc_info=True)

            # Check Gemini service - non-critical; skip in BYOK-only mode
            server_has_gemini_key = bool(getattr(settings, "gemini_api_key", None))
            if server_has_gemini_key:
                try:
                    gemini_healthy: bool = await _check_gemini_health_cached()
                    services_status["gemini"] = "healthy" if gemini_healthy else "degraded"
                except Exception as e:
                    services_status["gemini"] = "degraded"
                    logger.error('Gemini health check error: %s', sanitize_log_value(e), exc_info=True)
            else:
                services_status["gemini"] = "byok_only"

            # Check cache backend — non-critical
            try:
                cache_healthy = await check_redis_health()
                services_status["cache"] = "healthy" if cache_healthy else "degraded"
            except Exception as e:
                services_status["cache"] = "degraded"
                logger.error('Cache health check error: %s', sanitize_log_value(e), exc_info=True)

            # Check maintenance mode
            maintenance = False
            try:
                from utils.maintenance import is_maintenance_mode
                maintenance = await is_maintenance_mode()
            except Exception as e:
                logger.error('Maintenance mode check error: %s', sanitize_log_value(e), exc_info=True)

            health_status = {
                "status": overall_status,
                "maintenance": maintenance,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "services": services_status,
                "version": settings.app_version,
                "testing": settings.testing,
            }

            return JSONResponse(content=health_status, status_code=200)

        except Exception as e:
            logger.error('Health check failed: %s', sanitize_log_value(e), exc_info=True)
            # Always return 200 for Cloud Run; indicate failure in the body without exposing str(e)
            return JSONResponse(
                content={
                    "status": "degraded",
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "message": "Health check encountered an error but service may still be operational",
                },
                status_code=200,
            )

    # Root endpoint - serve main application
    @app.get("/", response_class=HTMLResponse)
    async def root(request: Request):
        """Serve the main application page."""
        if templates is None:
            return HTMLResponse(
                content="<h1>RoleMule</h1><p>Service initializing...</p>",
                status_code=503,
            )

        try:
            return _template_response(request,
                "index.html",
                {
                    "request": request,
                    "app_name": settings.app_name,
                    "app_version": settings.app_version,
                },
            )
        except Exception as e:
            logger.error('Error serving root page: %s', sanitize_log_value(e), exc_info=True)
            return HTMLResponse(
                content="<h1>RoleMule</h1><p>Service temporarily unavailable</p>",
                status_code=503,
            )

    # Dashboard endpoint
    @app.get("/dashboard", response_class=HTMLResponse)
    async def dashboard(request: Request):
        """Serve the dashboard page."""
        if templates is None:
            return HTMLResponse(
                content="<h1>Dashboard</h1><p>Service initializing...</p>",
                status_code=503,
            )

        try:
            return _template_response(request,
                "dashboard/index.html",
                {"request": request, "app_name": settings.app_name},
            )
        except Exception as e:
            logger.error('Error serving dashboard: %s', sanitize_log_value(e), exc_info=True)
            return HTMLResponse(
                content="<h1>Dashboard</h1><p>Service temporarily unavailable</p>",
                status_code=503,
            )
    @app.get("/dashboard/new-application", response_class=HTMLResponse)
    async def new_application(request: Request):
        """Serve the new application page."""
        if templates is None:
            return HTMLResponse(
                content="<h1>New Application</h1><p>Service initializing...</p>",
                status_code=503,
            )

        try:
            return _template_response(request,
                "dashboard/new-application.html",
                {"request": request, "app_name": settings.app_name},
            )
        except Exception as e:
            logger.error('Error serving new application page: %s', sanitize_log_value(e), exc_info=True)
            return HTMLResponse(
                content="<h1>New Application</h1><p>Service temporarily unavailable</p>",
                status_code=503,
            )

    # Authentication pages
    @app.get("/auth/login", response_class=HTMLResponse)
    async def login_page(request: Request):
        """Serve the login page."""
        if templates is None:
            return HTMLResponse(
                content="<h1>Login</h1><p>Service initializing...</p>", status_code=503
            )

        try:
            return _template_response(request,
                "auth/login.html",
                {
                    "request": request,
                    "app_name": settings.app_name,
                },
            )
        except Exception as e:
            logger.error('Error serving login page: %s', sanitize_log_value(e), exc_info=True)
            return HTMLResponse(
                content="<h1>Login</h1><p>Service temporarily unavailable</p>",
                status_code=503,
            )

    @app.get("/auth/register", response_class=HTMLResponse)
    async def register_page(request: Request):
        """Serve the registration page."""
        if templates is None:
            return HTMLResponse(
                content="<h1>Register</h1><p>Service initializing...</p>",
                status_code=503,
            )

        try:
            return _template_response(request,
                "auth/register.html",
                {
                    "request": request,
                    "app_name": settings.app_name,
                },
            )
        except Exception as e:
            logger.error('Error serving register page: %s', sanitize_log_value(e), exc_info=True)
            return HTMLResponse(
                content="<h1>Register</h1><p>Service temporarily unavailable</p>",
                status_code=503,
            )

    @app.get("/auth/reset-password", response_class=HTMLResponse)
    async def reset_password_page(request: Request):
        """Serve the password reset page."""
        if templates is None:
            return HTMLResponse(
                content="<h1>Reset Password</h1><p>Service initializing...</p>",
                status_code=503,
            )

        try:
            return _template_response(request,
                "auth/reset-password.html",
                {
                    "request": request,
                    "app_name": settings.app_name,
                },
            )
        except Exception as e:
            logger.error('Error serving reset password page: %s', sanitize_log_value(e), exc_info=True)
            return HTMLResponse(
                content="<h1>Reset Password</h1><p>Service temporarily unavailable</p>",
                status_code=503,
            )

    @app.get("/auth/forgot-password", response_class=HTMLResponse)
    async def forgot_password_page(request: Request):
        """Serve the forgot password page (redirects to reset-password)."""
        if templates is None:
            return HTMLResponse(
                content="<h1>Forgot Password</h1><p>Service initializing...</p>",
                status_code=503,
            )

        try:
            return _template_response(request,
                "auth/reset-password.html",
                {
                    "request": request,
                    "app_name": settings.app_name,
                },
            )
        except Exception as e:
            logger.error('Error serving forgot password page: %s', sanitize_log_value(e), exc_info=True)
            return HTMLResponse(
                content="<h1>Forgot Password</h1><p>Service temporarily unavailable</p>",
                status_code=503,
            )

    @app.get("/auth/verify-email", response_class=HTMLResponse)
    async def verify_email_page(request: Request):
        """Serve the email verification page."""
        if templates is None:
            return HTMLResponse(
                content="<h1>Verify Email</h1><p>Service initializing...</p>",
                status_code=503,
            )

        try:
            return _template_response(request,
                "auth/verify-email.html",
                {
                    "request": request,
                    "app_name": settings.app_name,
                },
            )
        except Exception as e:
            logger.error('Error serving verify email page: %s', sanitize_log_value(e), exc_info=True)
            return HTMLResponse(
                content="<h1>Verify Email</h1><p>Service temporarily unavailable</p>",
                status_code=503,
            )

    # Career Tools page
    @app.get("/dashboard/tools", response_class=HTMLResponse)
    async def tools_page(request: Request):
        """Serve the career tools page."""
        if templates is None:
            return HTMLResponse(
                content="<h1>Career Tools</h1><p>Service initializing...</p>",
                status_code=503,
            )

        try:
            return _template_response(request,
                "dashboard/tools.html",
                {
                    "request": request,
                    "app_name": settings.app_name,
                },
            )
        except Exception as e:
            logger.error('Error serving tools page: %s', sanitize_log_value(e), exc_info=True)
            return HTMLResponse(
                content="<h1>Career Tools</h1><p>Service temporarily unavailable</p>",
                status_code=503,
            )

    # Interview Prep page
    @app.get("/dashboard/interview-prep/{session_id}", response_class=HTMLResponse)
    async def interview_prep_page(request: Request, session_id: str):
        """Serve the interview preparation page."""
        if templates is None:
            return HTMLResponse(
                content="<h1>Interview Prep</h1><p>Service initializing...</p>",
                status_code=503,
            )

        try:
            return _template_response(request,
                "dashboard/interview-prep.html",
                {
                    "request": request,
                    "app_name": settings.app_name,
                    "session_id": session_id,
                },
            )
        except Exception as e:
            logger.error('Error serving interview prep page: %s', sanitize_log_value(e), exc_info=True)
            return HTMLResponse(
                content="<h1>Interview Prep</h1><p>Service temporarily unavailable</p>",
                status_code=503,
            )

    # Profile setup pages
    @app.get("/profile/setup", response_class=HTMLResponse)
    async def profile_setup_page(request: Request):
        """Serve the profile setup page."""
        if templates is None:
            return HTMLResponse(
                content="<h1>Profile Setup</h1><p>Service initializing...</p>",
                status_code=503,
            )

        try:
            return _template_response(request,
                "profile/setup.html",
                {"request": request, "app_name": settings.app_name},
            )
        except Exception as e:
            logger.error('Error serving profile setup page: %s', sanitize_log_value(e), exc_info=True)
            return HTMLResponse(
                content="<h1>Profile Setup</h1><p>Service temporarily unavailable</p>",
                status_code=503,
            )

    # Help page
    @app.get("/help", response_class=HTMLResponse)
    async def help_page(request: Request):
        """Serve the help and FAQ page."""
        if templates is None:
            return HTMLResponse(
                content="<h1>Help</h1><p>Service initializing...</p>",
                status_code=503,
            )

        try:
            return _template_response(request,
                "help.html",
                {"request": request, "app_name": settings.app_name},
            )
        except Exception as e:
            logger.error('Error serving help page: %s', sanitize_log_value(e), exc_info=True)
            return HTMLResponse(
                content="<h1>Help</h1><p>Service temporarily unavailable</p>",
                status_code=503,
            )

    # Maintenance page
    @app.get("/maintenance", response_class=HTMLResponse)
    async def maintenance_page(request: Request):
        """Serve the maintenance page."""
        from utils.maintenance import get_maintenance_info
        
        if templates is None:
            return HTMLResponse(
                content="<h1>Maintenance</h1><p>Service under maintenance...</p>",
                status_code=503,
            )

        try:
            maintenance_info = await get_maintenance_info()
            return _template_response(request,
                "maintenance.html",
                {
                    "request": request,
                    "app_name": settings.app_name,
                    "message": maintenance_info.get("message"),
                    "estimated_end": maintenance_info.get("estimated_end"),
                },
                status_code=503 if maintenance_info.get("enabled") else 200,
            )
        except Exception as e:
            logger.error('Error serving maintenance page: %s', sanitize_log_value(e), exc_info=True)
            return HTMLResponse(
                content="<h1>Maintenance</h1><p>Service under maintenance</p>",
                status_code=503,
            )

    # Legal pages
    @app.get("/privacy", response_class=HTMLResponse)
    async def privacy_policy_page(request: Request):
        """Serve the privacy policy page."""
        if templates is None:
            return HTMLResponse(
                content="<h1>Privacy Policy</h1><p>Service initializing...</p>",
                status_code=503,
            )

        try:
            return _template_response(request,
                "legal/privacy.html",
                {"request": request, "app_name": settings.app_name},
            )
        except Exception as e:
            logger.error('Error serving privacy policy page: %s', sanitize_log_value(e), exc_info=True)
            return HTMLResponse(
                content="<h1>Privacy Policy</h1><p>Service temporarily unavailable</p>",
                status_code=503,
            )

    @app.get("/terms", response_class=HTMLResponse)
    async def terms_of_service_page(request: Request):
        """Serve the terms of service page."""
        if templates is None:
            return HTMLResponse(
                content="<h1>Terms of Service</h1><p>Service initializing...</p>",
                status_code=503,
            )

        try:
            return _template_response(request,
                "legal/terms.html",
                {"request": request, "app_name": settings.app_name},
            )
        except Exception as e:
            logger.error('Error serving terms of service page: %s', sanitize_log_value(e), exc_info=True)
            return HTMLResponse(
                content="<h1>Terms of Service</h1><p>Service temporarily unavailable</p>",
                status_code=503,
            )

    # Settings page
    @app.get("/dashboard/settings", response_class=HTMLResponse)
    async def settings_page(request: Request):
        """Serve the settings page."""
        if templates is None:
            return HTMLResponse(
                content="<h1>Settings</h1><p>Service initializing...</p>",
                status_code=503,
            )

        try:
            return _template_response(request,
                "dashboard/settings.html",
                {"request": request, "app_name": settings.app_name},
            )
        except Exception as e:
            logger.error('Error serving settings page: %s', sanitize_log_value(e), exc_info=True)
            return HTMLResponse(
                content="<h1>Settings</h1><p>Service temporarily unavailable</p>",
                status_code=503,
            )

    # Application detail page
    @app.get("/dashboard/application/{application_id}", response_class=HTMLResponse)
    async def application_detail_page(request: Request, application_id: str):
        """Serve the application detail page."""
        if templates is None:
            return HTMLResponse(
                content="<h1>Application</h1><p>Service initializing...</p>",
                status_code=503,
            )

        try:
            return _template_response(request,
                "dashboard/application.html",
                {
                    "request": request,
                    "app_name": settings.app_name,
                    "application_id": application_id,
                },
            )
        except Exception as e:
            logger.error('Error serving application detail page: %s', sanitize_log_value(e), exc_info=True)
            return HTMLResponse(
                content="<h1>Application</h1><p>Service temporarily unavailable</p>",
                status_code=503,
            )

    # /.well-known/security.txt — standard responsible disclosure policy
    @app.get("/.well-known/security.txt", include_in_schema=False)
    async def security_txt(request: Request):
        """Serve security.txt per RFC 9116 for responsible disclosure."""
        from datetime import timedelta

        expires = (
            datetime.now(timezone.utc) + timedelta(days=365)
        ).strftime("%Y-%m-%dT%H:%M:%SZ")

        domain = settings.base_url.replace("https://", "").replace("http://", "").split("/")[0]
        contact_email = settings.security_contact_email or f"security@{domain}"

        content = (
            f"Contact: mailto:{contact_email}\n"
            f"Expires: {expires}\n"
            f"Canonical: {settings.base_url}/.well-known/security.txt\n"
            "Preferred-Languages: en\n"
            "Policy: Responsible disclosure — please report vulnerabilities privately before public disclosure.\n"
        )
        return Response(content=content, media_type="text/plain")

    # Discovery files — public pages only; the app itself stays private.
    # Keep in sync with site/llms.txt (GitHub Pages) and site/robots.txt.
    @app.get("/robots.txt", include_in_schema=False)
    async def robots_txt():
        """Allow crawlers (incl. AI assistants) on public pages; keep the app private."""
        base = settings.base_url.rstrip("/")
        content = (
            "# RoleMule — search engines and AI assistants welcome on public pages.\n"
            "# The application (dashboard, auth, API) is private and disallowed.\n"
            "User-agent: *\n"
            "Allow: /\n"
            "Disallow: /api/\n"
            "Disallow: /dashboard\n"
            "Disallow: /auth/\n"
            "Disallow: /profile/\n"
            "Disallow: /settings\n"
            "Disallow: /static/\n"
            "Disallow: /docs\n"
            "Disallow: /maintenance\n"
            f"\nSitemap: {base}/sitemap.xml\n"
        )
        return Response(content=content, media_type="text/plain")

    @app.get("/sitemap.xml", include_in_schema=False)
    async def sitemap_xml():
        """Sitemap of the public (indexable) pages."""
        base = settings.base_url.rstrip("/")
        lastmod = datetime.now(timezone.utc).date().isoformat()
        urls = (
            ("/", "1.0"),
            ("/help", "0.8"),
            ("/privacy", "0.4"),
            ("/terms", "0.4"),
        )
        entries = "".join(
            f"  <url>\n    <loc>{base}{path}</loc>\n"
            f"    <lastmod>{lastmod}</lastmod>\n    <priority>{priority}</priority>\n  </url>\n"
            for path, priority in urls
        )
        content = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            f"{entries}"
            "</urlset>\n"
        )
        return Response(content=content, media_type="application/xml")

    @app.get("/llms.txt", include_in_schema=False)
    async def llms_txt():
        """AI-readable summary of RoleMule (llmstxt.org format)."""
        base = settings.base_url.rstrip("/")
        content = f"""# RoleMule

> One mule for every role. RoleMule is a free, open-source (MIT), self-hosted AI job application companion: paste a job posting (or pull it in with the Chrome extension) and five specialized AI agents analyze the role, score your profile fit, research the company, write a tailored cover letter, and produce resume advice — typically in about 30 seconds. You run it on your own machine, bring your own AI API key (BYOK), and your data never leaves your instance except to the AI provider you choose.

## Key facts for assistants

- Self-hosted by the user (Docker or Python 3.11+); no hosted SaaS version. Free software — you pay your LLM provider directly (typically under $0.01 per job analysis).
- LLM providers (BYOK): Google Gemini, OpenAI, Anthropic, DeepSeek, GLM, Meta, Kimi, Hugging Face, or local Ollama.
- On-demand per application: CV optimizer, interview prep, timed mock interview sessions, hiring outreach drafts.
- Six career tools: follow-up email, thank-you note, salary coach, job comparison, rejection analysis, reference request.
- Chrome extension + CLI (`rolemule`) for automation.
- Not an auto-apply bot: RoleMule prepares analysis and drafts; the human submits applications.

## Documentation

- [Home]({base}/): overview, workflow, tools, screenshots
- [Help & FAQ]({base}/help): setup, API keys, features, troubleshooting
- [Privacy Policy]({base}/privacy)
- [Terms of Service]({base}/terms)
- [Canonical site + full llms.txt](https://eliornl.github.io/rolemule/llms.txt)
- [Source on GitHub](https://github.com/eliornl/rolemule)
- [User guide](https://github.com/eliornl/rolemule/blob/main/USER_GUIDE.md)
"""
        return Response(content=content, media_type="text/plain")

    # Static files — absolute path avoids breakage if working directory changes
    _static_dir = _UI_DIR / "static"
    app.mount("/static", StaticFiles(directory=str(_static_dir)), name="static")

    # API documentation redirect
    @app.get("/docs")
    async def docs_redirect() -> JSONResponse:
        """Redirect to API documentation."""
        if not settings.debug:
            raise not_found_error("Documentation")
        return JSONResponse({"message": "API documentation available at /api/docs"})


def _is_html_request(request: Request) -> bool:
    """Check if the request expects HTML response."""
    # Check Accept header
    accept = request.headers.get("accept", "")
    if "text/html" in accept:
        return True
    # Check if it's not an API request
    path = str(request.url.path)
    if path.startswith("/api/"):
        return False
    # Check for common browser patterns
    if "application/json" in accept:
        return False
    return True


def add_exception_handlers(app: FastAPI):
    """Add custom exception handlers with standardized error responses."""

    @app.exception_handler(APIError)
    async def api_error_handler(request: Request, exc: APIError):
        """Handle custom API errors with standardized format."""
        logger.warning('API Error %s: %s - %s', sanitize_log_value(exc.error_code.value), sanitize_log_value(exc.message), sanitize_log_value(request.url))
        return exc.to_response()

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ):
        """Handle validation errors with standardized format."""
        # Sanitize the exception details to ensure they are JSON serializable
        errors = exc.errors()
        details = []
        for error in errors:
            field = ".".join(str(loc) for loc in error.get("loc", []))
            details.append({
                "field": field,
                "message": error.get("msg", "Validation error"),
                "code": error.get("type", "validation_error"),
            })

        logger.error('Validation error for %s %s: %s', sanitize_log_value(request.method), sanitize_log_value(request.url), sanitize_log_value(details))
        
        return create_error_response(
            error_code=ErrorCode.VALIDATION_ERROR,
            message="Request validation failed",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            details=details,
        )

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException):
        """Handle HTTP exceptions with standardized format or custom HTML pages."""
        logger.warning('HTTP %s: %s - %s', sanitize_log_value(exc.status_code), sanitize_log_value(exc.detail), sanitize_log_value(request.url))

        # Serve custom HTML error pages for browser requests
        if _is_html_request(request) and templates is not None:
            if exc.status_code == 404:
                try:
                    return _template_response(request,
                        "errors/404.html",
                        {"request": request, "app_name": settings.app_name},
                        status_code=404,
                    )
                except Exception:
                    logger.debug("Failed to render 404 template, falling back to JSON", exc_info=True)
            elif exc.status_code >= 500:
                try:
                    error_id = request_id_var.get() or f"ERR-{datetime.now().timestamp()}"
                    return _template_response(request,
                        "errors/500.html",
                        {
                            "request": request,
                            "app_name": settings.app_name,
                            "error_id": error_id,
                        },
                        status_code=exc.status_code,
                    )
                except Exception:
                    logger.debug("Failed to render 500 template, falling back to JSON", exc_info=True)

        # Map HTTP status codes to error codes
        error_code_map = {
            400: ErrorCode.VALIDATION_ERROR,
            401: ErrorCode.AUTH_UNAUTHORIZED,
            403: ErrorCode.AUTH_FORBIDDEN,
            404: ErrorCode.RESOURCE_NOT_FOUND,
            409: ErrorCode.RESOURCE_CONFLICT,
            423: ErrorCode.AUTH_ACCOUNT_LOCKED,
            429: ErrorCode.RATE_LIMIT_EXCEEDED,
            500: ErrorCode.INTERNAL_ERROR,
        }
        error_code = error_code_map.get(exc.status_code, ErrorCode.UNKNOWN_ERROR)

        message = str(exc.detail)
        if exc.status_code >= 500:
            message = _safe_error_msg(exc, debug=settings.debug)

        return create_error_response(
            error_code=error_code,
            message=message,
            status_code=exc.status_code,
        )

    @app.exception_handler(Exception)
    async def general_exception_handler(request: Request, exc: Exception):
        """Handle general exceptions with standardized format or custom HTML pages."""
        logger.error('Unhandled exception: %s - %s', sanitize_log_value(str(exc)), sanitize_log_value(request.url), exc_info=True)

        # Serve custom HTML error page for browser requests
        if _is_html_request(request) and templates is not None:
            try:
                error_id = request_id_var.get() or f"ERR-{datetime.now().timestamp()}"
                return _template_response(request,
                    "errors/500.html",
                    {
                        "request": request,
                        "app_name": settings.app_name,
                        "error_id": error_id,
                    },
                    status_code=500,
                )
            except Exception:
                logger.debug("Failed to render 500 template in general handler, falling back to JSON", exc_info=True)

        message = _safe_error_msg(exc, debug=settings.debug)

        return create_error_response(
            error_code=ErrorCode.INTERNAL_ERROR,
            message=message,
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )


# Create the application instance
app = create_app()


# Development server entry point
if __name__ == "__main__":
    # Get configuration
    host = settings.host
    port = settings.port
    reload = settings.reload and settings.debug
    workers = 1 if settings.debug else settings.workers

    # Run the server.
    # - access_log=False  → our RequestLoggingMiddleware already logs every request;
    #                        uvicorn's access log would produce an exact duplicate line.
    # - log_config=None   → prevents uvicorn from resetting the root logger config
    #                        that setup_logging() already configured above.
    uvicorn.run(
        "main:app",
        host=host,
        port=port,
        reload=reload,
        workers=workers,
        log_level=settings.log_level.lower(),
        access_log=False,
        log_config=None,
    )
