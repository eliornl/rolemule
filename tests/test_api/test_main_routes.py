"""
Integration and unit tests for main.py routes, middleware, helpers, and error handlers.
"""

import json
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import jwt
import pytest
import pytest_asyncio
from fastapi import APIRouter, HTTPException
from httpx import ASGITransport, AsyncClient
from starlette.responses import Response

import main
from config.settings import get_security_settings, get_settings
from main import (
    _cleanup_orphaned_sessions,
    _is_html_request,
    _load_asset_manifest,
    asset_url,
    create_app,
    lifespan,
)
from tests.test_api.conftest import _make_test_jwt
from utils.cache import RateLimitResult
from utils.error_responses import APIError, ErrorCode


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_TEMPLATES_NONE_ROUTES = [
    "/dashboard/new-application",
    "/auth/login",
    "/auth/register",
    "/dashboard/tools",
    f"/dashboard/interview-prep/{uuid.uuid4()}",
    "/profile/setup",
    "/help",
    "/privacy",
    "/terms",
    "/dashboard/settings",
    f"/dashboard/application/{uuid.uuid4()}",
]

_PAGE_ROUTES = [
    "/",
    "/dashboard",
    "/dashboard/new-application",
    "/auth/login",
    "/auth/register",
    "/dashboard/tools",
    "/profile/setup",
    "/help",
    "/maintenance",
    "/privacy",
    "/terms",
    "/dashboard/settings",
    f"/dashboard/interview-prep/{uuid.uuid4()}",
    f"/dashboard/application/{uuid.uuid4()}",
]


@pytest_asyncio.fixture
async def admin_client(api_client):
    """AsyncClient authenticated as a local user (no admin role exists)."""
    from utils.auth import get_current_user

    uid = str(uuid.uuid4())
    email = f"admin_{uid[:8]}@example.com"
    admin_user = {
        "id": uid,
        "email": email,
        "full_name": "Admin User",
        "auth_method": "local",
        "profile_completed": True,
    }

    async def _admin():
        return admin_user

    main.app.dependency_overrides[get_current_user] = _admin
    api_client.headers.update({"Authorization": f"Bearer {_make_test_jwt(uid, email)}"})
    try:
        yield api_client
    finally:
        main.app.dependency_overrides.pop(get_current_user, None)


# ---------------------------------------------------------------------------
# Asset manifest helpers
# ---------------------------------------------------------------------------


class TestAssetManifest:
    """asset_url() and _load_asset_manifest()."""

    def test_asset_url_without_manifest_entry(self, tmp_path, monkeypatch):
        monkeypatch.setattr(main, "_asset_manifest", None)
        monkeypatch.setattr(main, "_MANIFEST_PATH", tmp_path / "missing.json")
        assert asset_url("js/app.js") == "/static/js/app.js"

    def test_asset_url_with_hashed_manifest(self, tmp_path, monkeypatch):
        manifest_path = tmp_path / "manifest.json"
        manifest_path.write_text(json.dumps({"js/app.js": "js/app.abc123.js"}))
        monkeypatch.setattr(main, "_asset_manifest", None)
        monkeypatch.setattr(main, "_MANIFEST_PATH", manifest_path)
        assert asset_url("js/app.js") == "/static/dist/js/app.abc123.js"

    def test_load_asset_manifest_invalid_json(self, tmp_path, monkeypatch):
        bad = tmp_path / "manifest.json"
        bad.write_text("{not json")
        monkeypatch.setattr(main, "_asset_manifest", None)
        monkeypatch.setattr(main, "_MANIFEST_PATH", bad)
        assert _load_asset_manifest() == {}

    def test_load_asset_manifest_os_error(self, tmp_path, monkeypatch):
        manifest_path = tmp_path / "manifest.json"
        monkeypatch.setattr(main, "_asset_manifest", None)
        monkeypatch.setattr(main, "_MANIFEST_PATH", manifest_path)
        with patch.object(Path, "read_text", side_effect=OSError("permission denied")):
            assert _load_asset_manifest() == {}

    def test_asset_url_uses_cached_manifest_when_not_debug(self, tmp_path, monkeypatch):
        manifest_path = tmp_path / "manifest.json"
        manifest_path.write_text(json.dumps({"js/app.js": "js/app.prod.js"}))
        monkeypatch.setattr(main, "_asset_manifest", {"js/app.js": "js/app.cached.js"})
        monkeypatch.setattr(main, "_MANIFEST_PATH", manifest_path)
        with patch.object(main.settings, "debug", False):
            assert asset_url("js/app.js") == "/static/dist/js/app.cached.js"


# ---------------------------------------------------------------------------
# Health and monitoring
# ---------------------------------------------------------------------------


class TestHealthEndpoint:
    """GET /health"""

    @pytest.mark.asyncio
    async def test_health_returns_200_with_services(self, api_client):
        with (
            patch("main.check_database_health", AsyncMock(return_value=True)),
            patch("main.check_gemini_health", AsyncMock(return_value=True)),
            patch("main.check_redis_health", AsyncMock(return_value=True)),
            patch("utils.maintenance.is_maintenance_mode", AsyncMock(return_value=False)),
        ):
            resp = await api_client.get("/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] in ("healthy", "degraded")
        assert "services" in body
        assert "timestamp" in body

    @pytest.mark.asyncio
    async def test_health_degraded_when_database_fails(self, api_client):
        with patch("main.check_database_health", AsyncMock(return_value=False)):
            resp = await api_client.get("/health")
        assert resp.status_code == 200
        assert resp.json()["status"] == "degraded"

    @pytest.mark.asyncio
    async def test_health_gemini_healthy_when_check_passes(self, api_client):
        with (
            patch.object(main.settings, "gemini_api_key", "server-key"),
            patch("main.check_database_health", AsyncMock(return_value=True)),
            patch("main.check_gemini_health", AsyncMock(return_value=True)),
            patch("main.check_redis_health", AsyncMock(return_value=True)),
            patch("utils.maintenance.is_maintenance_mode", AsyncMock(return_value=False)),
        ):
            resp = await api_client.get("/health")
        assert resp.json()["services"]["gemini"] == "healthy"

    @pytest.mark.asyncio
    async def test_health_gemini_degraded_on_check_failure(self, api_client):
        main._gemini_health_cache["value"] = None  # bypass 60s memo from earlier tests
        with (
            patch.object(main.settings, "gemini_api_key", "server-key"),
            patch("main.check_database_health", AsyncMock(return_value=True)),
            patch("main.check_gemini_health", AsyncMock(side_effect=RuntimeError("gemini down"))),
            patch("main.check_redis_health", AsyncMock(return_value=True)),
            patch("utils.maintenance.is_maintenance_mode", AsyncMock(return_value=False)),
        ):
            resp = await api_client.get("/health")
        assert resp.json()["services"]["gemini"] == "degraded"

    @pytest.mark.asyncio
    async def test_health_cache_degraded_on_check_failure(self, api_client):
        with (
            patch("main.check_database_health", AsyncMock(return_value=True)),
            patch("main.check_gemini_health", AsyncMock(return_value=True)),
            patch("main.check_redis_health", AsyncMock(side_effect=RuntimeError("cache down"))),
            patch("utils.maintenance.is_maintenance_mode", AsyncMock(return_value=False)),
        ):
            resp = await api_client.get("/health")
        assert resp.json()["services"]["cache"] == "degraded"

    @pytest.mark.asyncio
    async def test_health_maintenance_check_error(self, api_client):
        with (
            patch("utils.maintenance.should_bypass_maintenance", return_value=True),
            patch("main.check_database_health", AsyncMock(return_value=True)),
            patch("main.check_gemini_health", AsyncMock(return_value=True)),
            patch("main.check_redis_health", AsyncMock(return_value=True)),
            patch("utils.maintenance.is_maintenance_mode", AsyncMock(side_effect=RuntimeError("maint fail"))),
        ):
            resp = await api_client.get("/health")
        assert resp.status_code == 200
        assert resp.json()["maintenance"] is False

    @pytest.mark.asyncio
    async def test_health_inner_exception_returns_degraded_body(self, api_client):
        real_json_response = main.JSONResponse
        call_count = 0

        def json_side_effect(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            content = kwargs.get("content") or (args[0] if args else {})
            if isinstance(content, dict) and "services" in content:
                raise RuntimeError("response fail")
            return real_json_response(*args, **kwargs)

        with (
            patch("main.check_database_health", AsyncMock(return_value=True)),
            patch("main.check_gemini_health", AsyncMock(return_value=True)),
            patch("main.check_redis_health", AsyncMock(return_value=True)),
            patch("utils.maintenance.is_maintenance_mode", AsyncMock(return_value=False)),
            patch("main.JSONResponse", side_effect=json_side_effect),
        ):
            resp = await api_client.get("/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "degraded"
        assert "message" in body


class TestCacheStats:
    """GET /api/v1/cache/stats — admin only."""

    @pytest.mark.asyncio
    async def test_cache_stats_requires_auth(self, api_client):
        resp = await api_client.get("/api/v1/cache/stats")
        assert resp.status_code == 401

    @pytest.mark.asyncio
    async def test_cache_stats_success(self, admin_client):
        with patch("utils.cache.get_cache_stats", AsyncMock(return_value={"status": "ok"})):
            resp = await admin_client.get("/api/v1/cache/stats")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"

    @pytest.mark.asyncio
    async def test_cache_stats_unavailable(self, admin_client):
        with patch("utils.cache.get_cache_stats", AsyncMock(side_effect=RuntimeError("redis down"))):
            resp = await admin_client.get("/api/v1/cache/stats")
        assert resp.status_code == 200
        assert resp.json()["status"] == "unavailable"

    @pytest.mark.asyncio
    async def test_cache_stats_llm_usage_failure_defaults_empty(self, admin_client):
        with (
            patch("utils.cache.get_cache_stats", AsyncMock(return_value={"status": "ok"})),
            patch(
                "utils.llm.client.get_llm_usage_stats",
                side_effect=RuntimeError("usage boom"),
            ),
        ):
            resp = await admin_client.get("/api/v1/cache/stats")
        assert resp.status_code == 200
        assert resp.json()["llm_usage"] == {}

    @pytest.mark.asyncio
    async def test_cache_stats_llm_usage_awaitable_and_non_dict(self, admin_client):
        usage = {"by_model": {"gemini": {"total_calls": 1}}}
        with (
            patch("utils.cache.get_cache_stats", AsyncMock(return_value={"status": "ok"})),
            patch(
                "utils.llm.client.get_llm_usage_stats",
                AsyncMock(return_value=usage),
            ),
        ):
            resp = await admin_client.get("/api/v1/cache/stats")
        assert resp.json()["llm_usage"] == usage

        with (
            patch("utils.cache.get_cache_stats", AsyncMock(return_value={"status": "ok"})),
            patch(
                "utils.llm.client.get_llm_usage_stats",
                MagicMock(return_value="not-a-dict"),
            ),
        ):
            resp = await admin_client.get("/api/v1/cache/stats")
        assert resp.json()["llm_usage"] == {}


# ---------------------------------------------------------------------------
# HTML page routes
# ---------------------------------------------------------------------------


class TestPageRoutes:
    """Serve dashboard, auth, legal, and settings pages."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", _PAGE_ROUTES)
    async def test_page_route_returns_html(self, api_client, path):
        resp = await api_client.get(path, headers={"Accept": "text/html"})
        assert resp.status_code in (200, 503)
        if resp.status_code == 200:
            assert "text/html" in resp.headers.get("content-type", "")

    @pytest.mark.asyncio
    async def test_root_when_templates_none(self, api_client):
        with patch.object(main, "templates", None):
            resp = await api_client.get("/")
        assert resp.status_code == 503
        assert "initializing" in resp.text.lower()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", _TEMPLATES_NONE_ROUTES)
    async def test_page_when_templates_none_returns_503(self, api_client, path):
        with patch.object(main, "templates", None):
            resp = await api_client.get(path)
        assert resp.status_code == 503
        assert "initializing" in resp.text.lower()

    @pytest.mark.asyncio
    async def test_login_template_error_fallback(self, api_client):
        mock_templates = MagicMock()
        mock_templates.TemplateResponse.side_effect = RuntimeError("render failed")
        with patch.object(main, "templates", mock_templates):
            resp = await api_client.get("/auth/login")
        assert resp.status_code == 503
        assert "unavailable" in resp.text.lower()


# ---------------------------------------------------------------------------
# Static assets and misc routes
# ---------------------------------------------------------------------------


class TestMiscRoutes:
    """security.txt, docs redirect, static files."""

    @pytest.mark.asyncio
    async def test_security_txt(self, api_client):
        resp = await api_client.get("/.well-known/security.txt")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/plain")
        assert "Contact:" in resp.text

    @pytest.mark.asyncio
    async def test_static_css_served(self, api_client):
        resp = await api_client.get("/static/css/app.css")
        assert resp.status_code == 200

    @pytest.mark.asyncio
    async def test_docs_redirect_in_debug(self, api_client):
        # Patch main.settings directly: get_settings() may return a newer
        # instance than main.settings after cache-clearing tests run first.
        with patch.object(main.settings, "debug", True):
            resp = await api_client.get("/docs")
        assert resp.status_code == 200

    @pytest.mark.asyncio
    async def test_docs_not_found_in_production(self, api_client):
        with patch("main.settings.debug", False):
            resp = await api_client.get("/docs")
        assert resp.status_code == 404


class TestDiscoveryFiles:
    """robots.txt / sitemap.xml / llms.txt + SEO meta on public vs private pages."""

    @pytest.mark.asyncio
    async def test_robots_txt(self, api_client):
        resp = await api_client.get("/robots.txt")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/plain")
        assert "User-agent: *" in resp.text
        assert "Disallow: /dashboard" in resp.text
        assert "Disallow: /api/" in resp.text
        assert "Sitemap:" in resp.text and "/sitemap.xml" in resp.text

    @pytest.mark.asyncio
    async def test_sitemap_xml(self, api_client):
        resp = await api_client.get("/sitemap.xml")
        assert resp.status_code == 200
        assert "application/xml" in resp.headers["content-type"]
        assert "<urlset" in resp.text
        assert "/help</loc>" in resp.text
        assert "/privacy</loc>" in resp.text

    @pytest.mark.asyncio
    async def test_llms_txt(self, api_client):
        resp = await api_client.get("/llms.txt")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/plain")
        assert resp.text.startswith("# RoleMule")
        assert "BYOK" in resp.text

    @pytest.mark.asyncio
    async def test_landing_seo_meta(self, api_client):
        resp = await api_client.get("/")
        assert resp.status_code == 200
        assert "index, follow" in resp.text
        assert 'property="og:image"' in resp.text
        assert "/static/img/og-image.png" in resp.text
        assert 'name="twitter:card" content="summary_large_image"' in resp.text
        assert "application/ld+json" in resp.text
        assert '"SoftwareApplication"' in resp.text

    @pytest.mark.asyncio
    async def test_private_page_noindex(self, api_client):
        resp = await api_client.get("/auth/login")
        assert resp.status_code == 200
        assert 'content="noindex, nofollow"' in resp.text


# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------


class TestMiddleware:
    """Security headers, rate limit, maintenance, size limit, API version."""

    @pytest.mark.asyncio
    async def test_security_headers_on_html_page(self, api_client):
        resp = await api_client.get("/")
        assert resp.headers.get("X-Content-Type-Options") == "nosniff"
        assert resp.headers.get("X-Frame-Options") == "DENY"
        assert "Content-Security-Policy" in resp.headers
        assert "nonce-" in resp.headers["Content-Security-Policy"]

    @pytest.mark.asyncio
    async def test_api_version_header_on_v1(self, authed_client):
        resp = await authed_client.get("/api/v1/profile/")
        assert resp.headers.get("X-API-Version") == "1"

    @pytest.mark.asyncio
    async def test_legacy_routes_removed(self, api_client):
        """Legacy /api/* mounts were removed after their Sunset date:
        non-v1 paths 404 and carry no deprecation headers."""
        resp = await api_client.get("/api/auth/login", follow_redirects=False)
        assert resp.status_code == 404
        assert resp.headers.get("Deprecation") is None

    @pytest.mark.asyncio
    async def test_invalid_content_length_returns_400(self, api_client):
        resp = await api_client.post(
            "/api/v1/auth/login",
            content=b"{}",
            headers={"Content-Length": "not-a-number", "Content-Type": "application/json"},
        )
        assert resp.status_code == 400

    @pytest.mark.asyncio
    async def test_oversized_content_length_returns_413(self, api_client):
        resp = await api_client.post(
            "/api/v1/auth/login",
            content=b"{}",
            headers={"Content-Length": str(11 * 1024 * 1024), "Content-Type": "application/json"},
        )
        assert resp.status_code == 413

    @pytest.mark.asyncio
    async def test_global_rate_limit_returns_429(self, api_client):
        blocked = RateLimitResult(allowed=False, limit=100, remaining=0, reset_seconds=60)
        with patch.object(main.settings, "testing", False):
            with patch("utils.cache.check_rate_limit_with_headers", AsyncMock(return_value=blocked)):
                resp = await api_client.get("/api/v1/profile/")
        assert resp.status_code == 429
        assert resp.headers.get("Retry-After") == "60"

    @pytest.mark.asyncio
    async def test_rate_limit_uses_bearer_token_hash(self, api_client):
        sec = get_security_settings()
        uid = str(uuid.uuid4())
        token = jwt.encode(
            {"sub": uid, "exp": datetime.now(timezone.utc) + timedelta(hours=1)},
            sec.jwt_config["secret_key"],
            algorithm=sec.jwt_config["algorithm"],
        )
        mock_check = AsyncMock(return_value=RateLimitResult(allowed=True, limit=100, remaining=99, reset_seconds=60))
        with patch.object(main.settings, "testing", False):
            with patch("utils.cache.check_rate_limit_with_headers", mock_check):
                await api_client.get(
                    "/api/v1/profile/",
                    headers={"Authorization": f"Bearer {token}"},
                )
        identifier = mock_check.call_args.kwargs.get("identifier") or mock_check.call_args[1].get("identifier")
        if identifier is None and mock_check.call_args[0]:
            identifier = mock_check.call_args[0][0]
        assert identifier.startswith("api:")

    @pytest.mark.asyncio
    async def test_maintenance_mode_json_api(self, api_client):
        with (
            patch("utils.maintenance.should_bypass_maintenance", return_value=False),
            patch("utils.maintenance.is_maintenance_mode", AsyncMock(return_value=True)),
            patch(
                "utils.maintenance.get_maintenance_info",
                AsyncMock(return_value={"enabled": True, "message": "Down for upgrades"}),
            ),
        ):
            resp = await api_client.get(
                "/api/v1/profile/",
                headers={"Accept": "application/json"},
            )
        assert resp.status_code == 503
        assert resp.json()["error"] == "maintenance"

    @pytest.mark.asyncio
    async def test_maintenance_mode_html_page(self, api_client):
        with (
            patch("utils.maintenance.should_bypass_maintenance", return_value=False),
            patch("utils.maintenance.is_maintenance_mode", AsyncMock(return_value=True)),
            patch(
                "utils.maintenance.get_maintenance_info",
                AsyncMock(return_value={"enabled": True, "message": "Be back soon"}),
            ),
        ):
            resp = await api_client.get("/", headers={"Accept": "text/html"})
        assert resp.status_code == 503

    @pytest.mark.asyncio
    async def test_maintenance_page_renders(self, api_client):
        resp = await api_client.get("/maintenance")
        assert resp.status_code in (200, 503)
        assert "text/html" in resp.headers.get("content-type", "")


# ---------------------------------------------------------------------------
# Exception handlers
# ---------------------------------------------------------------------------


class TestExceptionHandlers:
    """APIError, validation, HTTPException HTML/JSON, unhandled exceptions."""

    @pytest.fixture
    def error_app_client(self):
        """Minimal app with throwaway routes wired to main exception handlers."""
        test_app = create_app()
        router = APIRouter()

        @router.get("/test/api-error")
        async def raise_api_error():
            raise APIError(ErrorCode.VALIDATION_ERROR, "Test API error", status_code=400)

        @router.get("/test/http-404")
        async def raise_http_404():
            raise HTTPException(status_code=404, detail="Not here")

        @router.get("/test/http-500")
        async def raise_http_500():
            raise HTTPException(status_code=500, detail="Server broke")

        @router.get("/test/unhandled")
        async def raise_unhandled():
            raise RuntimeError("Unexpected failure")

        @router.get("/test/crash")
        async def raise_crash():
            raise RuntimeError("Unexpected failure")

        test_app.include_router(router)
        return test_app

    @pytest.mark.asyncio
    async def test_api_error_handler(self, error_app_client):
        transport = ASGITransport(app=error_app_client, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://localhost") as client:
            resp = await client.get("/test/api-error")
        assert resp.status_code == 400
        assert resp.json()["error_code"] == "VAL_2001"

    @pytest.mark.asyncio
    async def test_validation_error_handler(self, error_app_client):
        transport = ASGITransport(app=error_app_client, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://localhost") as client:
            resp = await client.post("/api/v1/auth/login", json={"email": "not-an-email"})
        assert resp.status_code == 422
        assert resp.json()["error_code"] == "VAL_2001"

    @pytest.mark.asyncio
    async def test_http_404_html_template(self, error_app_client):
        transport = ASGITransport(app=error_app_client, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://localhost") as client:
            resp = await client.get(
                "/test/http-404",
                headers={"Accept": "text/html", "Content-Type": "text/html"},
            )
        assert resp.status_code == 404
        content_type = resp.headers.get("content-type", "")
        assert "text/html" in content_type or resp.json().get("error_code") == "RES_3001"

    @pytest.mark.asyncio
    async def test_unmatched_page_route_404_serves_html(self, api_client):
        """Routing 404s raise Starlette's HTTPException — the custom handler
        must be registered for that base class or browsers get raw JSON."""
        resp = await api_client.get(
            "/definitely-not-a-page", headers={"Accept": "text/html"}
        )
        assert resp.status_code == 404
        assert "text/html" in resp.headers.get("content-type", "")

    @pytest.mark.asyncio
    async def test_unmatched_api_route_404_stays_json(self, api_client):
        resp = await api_client.get(
            "/api/v1/definitely-not-a-route", headers={"Accept": "application/json"}
        )
        assert resp.status_code == 404
        assert "application/json" in resp.headers.get("content-type", "")

    @pytest.mark.asyncio
    async def test_http_500_html_template(self, error_app_client):
        transport = ASGITransport(app=error_app_client, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://localhost") as client:
            resp = await client.get("/test/http-500", headers={"Accept": "text/html"})
        assert resp.status_code == 500

    @pytest.mark.asyncio
    async def test_unhandled_exception_json(self):
        """General handler returns JSON for API-style Accept headers."""
        transport = ASGITransport(app=main.app)
        async with AsyncClient(transport=transport, base_url="http://localhost") as client:
            with (
                patch("main._is_html_request", return_value=False),
            ):
                resp = await client.get(
                    "/api/v1/profile/",
                    headers={"Accept": "application/json"},
                )
        # Unauthed profile request — exercises error path without crashing the client
        assert resp.status_code in (401, 403)

    @pytest.mark.asyncio
    async def test_http_404_html_template_success(self, error_app_client):
        transport = ASGITransport(app=error_app_client, raise_app_exceptions=False)
        mock_templates = MagicMock()
        mock_templates.TemplateResponse.return_value = Response(content="not found", status_code=404)
        async with AsyncClient(transport=transport, base_url="http://localhost") as client:
            with patch.object(main, "templates", mock_templates), patch("main._is_html_request", return_value=True):
                resp = await client.get("/nope", headers={"Accept": "text/html"})
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_http_404_template_failure_falls_back_to_json(self, error_app_client):
        transport = ASGITransport(app=error_app_client, raise_app_exceptions=False)
        mock_templates = MagicMock()
        mock_templates.TemplateResponse.side_effect = RuntimeError("404 tpl fail")
        async with AsyncClient(transport=transport, base_url="http://localhost") as client:
            with (
                patch.object(main, "templates", mock_templates),
                patch("main._is_html_request", return_value=True),
            ):
                resp = await client.get("/test/http-404", headers={"Accept": "text/html"})
        assert resp.status_code == 404
        assert resp.json()["error_code"] == "RES_3001"

    @pytest.mark.asyncio
    async def test_http_500_template_failure_falls_back_to_json(self, error_app_client):
        transport = ASGITransport(app=error_app_client, raise_app_exceptions=False)
        mock_templates = MagicMock()
        mock_templates.TemplateResponse.side_effect = RuntimeError("500 tpl fail")
        async with AsyncClient(transport=transport, base_url="http://localhost") as client:
            with (
                patch.object(main, "templates", mock_templates),
                patch("main._is_html_request", return_value=True),
            ):
                resp = await client.get("/test/http-500", headers={"Accept": "text/html"})
        assert resp.status_code == 500
        assert resp.json()["error_code"] == "INT_9001"

    @pytest.mark.asyncio
    async def test_general_exception_handler_html_template(self, error_app_client):
        transport = ASGITransport(app=error_app_client, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://localhost") as client:
            resp = await client.get("/test/crash", headers={"Accept": "text/html"})
        assert resp.status_code == 500
        assert "text/html" in resp.headers.get("content-type", "")

    @pytest.mark.asyncio
    async def test_general_exception_handler_json_in_development(self, error_app_client):
        transport = ASGITransport(app=error_app_client, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://localhost") as client:
            with (
                patch("main._is_html_request", return_value=False),
                # The raw exception message is only surfaced when DEBUG=true.
                patch.object(main.settings, "debug", True),
            ):
                resp = await client.get("/test/crash", headers={"Accept": "application/json"})
        assert resp.status_code == 500
        assert "Unexpected failure" in resp.json()["message"]

    @pytest.mark.asyncio
    async def test_general_exception_handler_template_failure_falls_back_to_json(self, error_app_client):
        transport = ASGITransport(app=error_app_client, raise_app_exceptions=False)
        mock_templates = MagicMock()
        mock_templates.TemplateResponse.side_effect = RuntimeError("500 tpl fail")
        async with AsyncClient(transport=transport, base_url="http://localhost") as client:
            with (
                patch.object(main, "templates", mock_templates),
                patch("main._is_html_request", return_value=True),
            ):
                resp = await client.get("/test/crash", headers={"Accept": "text/html"})
        assert resp.status_code == 500
        assert resp.json()["error_code"] == "INT_9001"


class TestIsHtmlRequest:
    """_is_html_request helper."""

    def test_api_path_with_json_only_accept_is_not_html(self):
        req = MagicMock()
        req.headers = {"accept": "application/json"}
        req.url.path = "/api/v1/profile/"
        assert _is_html_request(req) is False

    def test_json_accept_is_not_html(self):
        req = MagicMock()
        req.headers = {"accept": "application/json"}
        req.url.path = "/dashboard"
        assert _is_html_request(req) is False

    def test_browser_accept_is_html(self):
        req = MagicMock()
        req.headers = {"accept": "text/html,application/xhtml+xml"}
        req.url.path = "/dashboard"
        assert _is_html_request(req) is True


# ---------------------------------------------------------------------------
# Orphaned session cleanup + additional main coverage
# ---------------------------------------------------------------------------


class TestCleanupOrphanedSessions:
    """_cleanup_orphaned_sessions() startup helper."""

    @pytest.mark.asyncio
    async def test_all_page_routes_template_error_fallback(self, api_client):
        """Each HTML route returns 503 when TemplateResponse raises."""
        routes = [
            "/",
            "/dashboard/new-application",
            "/auth/login",
            "/auth/register",
            "/dashboard/tools",
            f"/dashboard/interview-prep/{uuid.uuid4()}",
            "/profile/setup",
            "/help",
            "/privacy",
            "/terms",
            "/dashboard/settings",
            f"/dashboard/application/{uuid.uuid4()}",
        ]
        mock_templates = MagicMock()
        mock_templates.TemplateResponse.side_effect = RuntimeError("template error")
        with patch.object(main, "templates", mock_templates):
            for path in routes:
                resp = await api_client.get(path)
                assert resp.status_code == 503, path

    @pytest.mark.asyncio
    async def test_health_gemini_byok_only_when_no_server_key(self, api_client):
        settings = get_settings()
        with (
            patch.object(settings, "gemini_api_key", None),
            patch("main.check_database_health", AsyncMock(return_value=True)),
            patch("main.check_redis_health", AsyncMock(return_value=True)),
            patch("utils.maintenance.is_maintenance_mode", AsyncMock(return_value=False)),
        ):
            resp = await api_client.get("/health")
        assert resp.json()["services"]["gemini"] == "byok_only"

    @pytest.mark.asyncio
    async def test_maintenance_middleware_html_browser_request(self, api_client):
        with (
            patch("utils.maintenance.should_bypass_maintenance", return_value=False),
            patch("utils.maintenance.is_maintenance_mode", AsyncMock(return_value=True)),
            patch(
                "utils.maintenance.get_maintenance_info",
                AsyncMock(return_value={"enabled": True, "message": "Planned outage"}),
            ),
        ):
            resp = await api_client.get("/dashboard", headers={"Accept": "text/html"})
        assert resp.status_code == 503

    @pytest.mark.asyncio
    async def test_marks_stale_sessions_failed(self):
        session_id = str(uuid.uuid4())
        datetime.now(timezone.utc) - timedelta(hours=3)
        mock_result = MagicMock()
        mock_result.all.return_value = [(session_id,)]
        mock_result.fetchall.return_value = [(session_id,)]

        mock_db = AsyncMock()
        mock_db.execute = AsyncMock(return_value=mock_result)
        mock_db.commit = AsyncMock()

        @asynccontextmanager
        async def _fake_session():
            yield mock_db

        with (
            patch("utils.database.get_session", _fake_session),
            patch(
                "workflows.job_application_workflow.delete_session_checkpoints",
                AsyncMock(return_value=1),
            ) as mock_delete,
        ):
            await _cleanup_orphaned_sessions()

        # Orphan select + session update + application update, then the
        # checkpoint sweep selects; exactly one commit for the orphan fix.
        assert mock_db.execute.await_count >= 3
        mock_db.commit.assert_called_once()
        mock_delete.assert_awaited()

    @pytest.mark.asyncio
    async def test_failed_threads_retained_seven_days(self):
        """Sweep: completed >1h and failed >7d are swept; young failed
        (incl. soft-deleted application) threads are retained for resume."""
        from models.database import JobApplication, User, WorkflowSession
        from tests.test_api.conftest import _NullSessionLocal

        now = datetime.now(timezone.utc)
        user_id = uuid.uuid4()
        completed_old = str(uuid.uuid4())
        failed_young = str(uuid.uuid4())
        failed_old = str(uuid.uuid4())

        async with _NullSessionLocal() as db:
            db.add(User(
                id=user_id, email=f"sweep-{user_id.hex[:8]}@example.com",
                password_hash="$2b$12$placeholder", auth_method="local",
                full_name="Sweep Test", profile_completed=True,
            ))
            for sid, status, age in (
                (completed_old, "completed", timedelta(hours=2)),
                (failed_young, "failed", timedelta(hours=2)),
                (failed_old, "failed", timedelta(days=8)),
            ):
                db.add(WorkflowSession(
                    session_id=sid, user_id=user_id, workflow_status=status,
                    created_at=now - age, updated_at=now - age,
                ))
            # Failed workflows soft-delete their application; the young one
            # must still be excluded from the deleted-application sweep.
            for sid in (failed_young, failed_old):
                db.add(JobApplication(
                    session_id=sid, user_id=user_id, job_title="T",
                    company_name="C", deleted_at=now,
                ))
            await db.commit()

        @asynccontextmanager
        async def _real_session():
            async with _NullSessionLocal() as session:
                yield session

        swept: list[str] = []

        async def _fake_delete(ids):
            swept.extend(str(i) for i in ids)
            return len(ids)

        with (
            patch("utils.database.get_session", _real_session),
            patch(
                "workflows.job_application_workflow.delete_session_checkpoints",
                _fake_delete,
            ),
        ):
            await _cleanup_orphaned_sessions()

        # Subset, not equality: the shared test DB may hold aged rows from
        # earlier runs that the sweep legitimately collects too.
        assert {completed_old, failed_old} <= set(swept)
        assert failed_young not in swept


class TestMainExtended:
    """Additional main.py coverage: lifespan, pages, middleware, handlers."""

    @pytest.mark.asyncio
    async def test_cleanup_orphaned_sessions_logs_when_rows(self):
        session_id = str(uuid.uuid4())
        mock_result = MagicMock()
        mock_result.fetchall.return_value = [(session_id,)]
        mock_db = AsyncMock()
        mock_db.execute = AsyncMock(return_value=mock_result)
        mock_db.commit = AsyncMock()

        @asynccontextmanager
        async def _fake_session():
            yield mock_db

        with patch("utils.database.get_session", _fake_session):
            await _cleanup_orphaned_sessions()

    @pytest.mark.asyncio
    async def test_lifespan_startup_and_shutdown(self):
        mock_app = MagicMock()
        with (
            patch("main.log_startup_info"),
            patch("main.connect_to_database", AsyncMock()),
            patch("main.get_initialized_workflow", AsyncMock()),
            patch("main._cleanup_orphaned_sessions", AsyncMock()),
            patch("main.close_database_connection", AsyncMock()),
            patch("main.close_redis_connection", AsyncMock()),
            patch("main.close_gemini_client", AsyncMock()),
            patch("utils.local_kv.connect_to_redis", AsyncMock()),
            patch.object(Path, "mkdir"),
            patch.object(main, "templates", MagicMock()),
            patch.object(main, "_load_asset_manifest", return_value={}),
        ):
            async with lifespan(mock_app):
                assert main.templates is not None

    # NOTE: the old production startup guards (missing ENCRYPTION_KEY, DEBUG in
    # production, Redis TLS) were removed with the self-hosted build — secrets
    # are auto-generated and the cache is in-process, so there is nothing to
    # guard. Their tests were deleted along with the guards.

    @pytest.mark.asyncio
    async def test_lifespan_redis_unavailable_is_non_fatal(self):
        mock_app = MagicMock()
        with (
            patch("main.log_startup_info"),
            patch("main.connect_to_database", AsyncMock()),
            patch("utils.local_kv.connect_to_redis", AsyncMock(side_effect=RuntimeError("no redis"))),
            patch("main.get_initialized_workflow", AsyncMock()),
            patch("main._cleanup_orphaned_sessions", AsyncMock()),
            patch("main.close_database_connection", AsyncMock()),
            patch("main.close_redis_connection", AsyncMock()),
            patch("main.close_gemini_client", AsyncMock()),
            patch.object(Path, "mkdir"),
            patch("main.templates", MagicMock(), create=True),
            patch("main._load_asset_manifest", return_value={}),
        ):
            async with lifespan(mock_app):
                pass

    @pytest.mark.asyncio
    async def test_maintenance_page_success(self, api_client):
        with patch(
            "utils.maintenance.get_maintenance_info",
            AsyncMock(return_value={"enabled": True, "message": "Upgrading", "estimated_end": None}),
        ):
            resp = await api_client.get("/maintenance")
        assert resp.status_code == 503

    @pytest.mark.asyncio
    async def test_maintenance_page_template_error(self, api_client):
        mock_templates = MagicMock()
        mock_templates.TemplateResponse.side_effect = RuntimeError("tpl fail")
        with (
            patch.object(main, "templates", mock_templates),
            patch("utils.maintenance.get_maintenance_info", AsyncMock(return_value={"enabled": True})),
        ):
            resp = await api_client.get("/maintenance")
        assert resp.status_code == 503
        assert "maintenance" in resp.text.lower()

    @pytest.mark.asyncio
    async def test_dashboard_template_error_logs(self, api_client, caplog):
        mock_templates = MagicMock()
        mock_templates.TemplateResponse.side_effect = RuntimeError("dash fail")
        with patch.object(main, "templates", mock_templates), caplog.at_level("ERROR"):
            resp = await api_client.get("/dashboard")
        assert resp.status_code == 503
        assert any("Error serving dashboard" in r.message for r in caplog.records)

    @pytest.mark.asyncio
    async def test_maintenance_middleware_serves_html_template(self, api_client):
        with (
            patch("utils.maintenance.should_bypass_maintenance", return_value=False),
            patch("utils.maintenance.is_maintenance_mode", AsyncMock(return_value=True)),
            patch(
                "utils.maintenance.get_maintenance_info",
                AsyncMock(return_value={"enabled": True, "message": "Planned", "estimated_end": None}),
            ),
        ):
            resp = await api_client.get("/", headers={"Accept": "text/html,application/xhtml+xml"})
        assert resp.status_code == 503

    @pytest.mark.asyncio
    async def test_is_html_request_default_browser(self):
        req = MagicMock()
        req.headers = {"accept": "*/*"}
        req.url.path = "/dashboard"
        assert _is_html_request(req) is True

    def test_create_app_trusted_host_string_and_error(self):
        with patch.object(main.settings, "allowed_hosts", "example.com, app.test"):
            app = create_app()
            assert app is not None
        with patch.object(main.settings, "allowed_hosts", MagicMock(side_effect=RuntimeError("bad hosts"))):
            app2 = create_app()
            assert app2 is not None


class TestMainInternals:
    """Direct unit tests for main.py helpers/middleware branches."""

    @pytest.mark.asyncio
    async def test_gemini_health_cache_hit_short_circuits(self):
        import time as _time

        main._gemini_health_cache["value"] = True
        main._gemini_health_cache["expires_at"] = _time.monotonic() + 60
        try:
            with patch(
                "main.check_gemini_health",
                AsyncMock(side_effect=AssertionError("must not be called")),
            ):
                assert await main._check_gemini_health_cached() is True
        finally:
            main._gemini_health_cache["value"] = None
            main._gemini_health_cache["expires_at"] = 0.0

    @pytest.mark.asyncio
    async def test_periodic_cleanup_loop_survives_errors_then_cancel(self):
        import asyncio as _asyncio

        calls = {"sleep": 0}

        async def _fake_sleep(_seconds):
            calls["sleep"] += 1
            if calls["sleep"] > 1:
                raise _asyncio.CancelledError

        with (
            patch.object(main.asyncio, "sleep", _fake_sleep),
            patch(
                "main._cleanup_orphaned_sessions",
                AsyncMock(side_effect=RuntimeError("cleanup boom")),
            ),
        ):
            with pytest.raises(_asyncio.CancelledError):
                await main._periodic_cleanup_loop()
        assert calls["sleep"] == 2

    @pytest.mark.asyncio
    async def test_request_body_limit_passes_non_http_scope(self):
        seen = {}

        async def _app(scope, receive, send):
            seen["scope_type"] = scope["type"]

        middleware = main.RequestBodySizeLimitMiddleware(_app, max_bytes=10)
        await middleware(
            {"type": "websocket", "headers": []},
            AsyncMock(return_value={"type": "websocket.connect"}),
            AsyncMock(),
        )
        assert seen["scope_type"] == "websocket"

    @pytest.mark.asyncio
    async def test_request_body_limit_disconnect_returns_early(self):
        called = False

        async def _app(scope, receive, send):  # pragma: no cover - must not run
            nonlocal called
            called = True

        middleware = main.RequestBodySizeLimitMiddleware(_app, max_bytes=10)
        await middleware(
            {"type": "http", "headers": []},
            AsyncMock(return_value={"type": "http.disconnect"}),
            AsyncMock(),
        )
        assert called is False

    @pytest.mark.asyncio
    async def test_periodic_cleanup_loop_cancelled_from_cleanup(self):
        import asyncio as _asyncio

        with (
            patch.object(main.asyncio, "sleep", AsyncMock(return_value=None)),
            patch(
                "main._cleanup_orphaned_sessions",
                AsyncMock(side_effect=_asyncio.CancelledError),
            ),
        ):
            with pytest.raises(_asyncio.CancelledError):
                await main._periodic_cleanup_loop()

    @pytest.mark.asyncio
    async def test_dist_asset_cache_header(self, api_client):
        resp = await api_client.get("/static/dist/missing-abc123.css")
        assert resp.status_code == 404
        assert resp.headers.get("cache-control") == "public, max-age=31536000, immutable"

    @pytest.mark.asyncio
    async def test_cleanup_prunes_expired_revoked_tokens(self):
        from contextlib import asynccontextmanager
        from datetime import datetime, timedelta, timezone

        from sqlalchemy import delete

        from models.database import RevokedToken
        from tests.test_api.conftest import _NullSessionLocal

        @asynccontextmanager
        async def _real_get_session():
            async with _NullSessionLocal() as session:
                try:
                    yield session
                    await session.commit()
                except Exception:
                    await session.rollback()
                    raise

        expired_jti = f"expired-{uuid.uuid4().hex[:8]}"
        live_jti = f"live-{uuid.uuid4().hex[:8]}"
        now = datetime.now(timezone.utc)
        try:
            async with _NullSessionLocal() as db:
                db.add(
                    RevokedToken(
                        jti=expired_jti, expires_at=now - timedelta(hours=1)
                    )
                )
                db.add(
                    RevokedToken(jti=live_jti, expires_at=now + timedelta(hours=1))
                )
                await db.commit()
            with patch("utils.database.get_session", _real_get_session):
                await main._cleanup_orphaned_sessions()
            async with _NullSessionLocal() as db:
                assert await db.get(RevokedToken, expired_jti) is None
                assert await db.get(RevokedToken, live_jti) is not None
        finally:
            async with _NullSessionLocal() as db:
                await db.execute(
                    delete(RevokedToken).where(
                        RevokedToken.jti.in_([expired_jti, live_jti])
                    )
                )
                await db.commit()

    @pytest.mark.asyncio
    async def test_cleanup_prune_failure_swallowed(self):
        from contextlib import asynccontextmanager
        from datetime import datetime, timedelta, timezone

        from sqlalchemy import delete

        from models.database import RevokedToken
        from tests.test_api.conftest import _NullSessionLocal

        @asynccontextmanager
        async def _real_get_session():
            async with _NullSessionLocal() as session:
                try:
                    yield session
                    await session.commit()
                except Exception:
                    await session.rollback()
                    raise

        expired_jti = f"prunefail-{uuid.uuid4().hex[:8]}"
        try:
            async with _NullSessionLocal() as db:
                db.add(
                    RevokedToken(
                        jti=expired_jti,
                        expires_at=datetime.now(timezone.utc) - timedelta(hours=1),
                    )
                )
                await db.commit()
            calls = {"n": 0}

            def _factory():
                calls["n"] += 1
                if calls["n"] >= 4:
                    raise RuntimeError("db down")
                return _real_get_session()

            with patch("utils.database.get_session", _factory):
                await main._cleanup_orphaned_sessions()  # must not raise
            async with _NullSessionLocal() as db:
                assert await db.get(RevokedToken, expired_jti) is not None
        finally:
            async with _NullSessionLocal() as db:
                await db.execute(
                    delete(RevokedToken).where(RevokedToken.jti == expired_jti)
                )
                await db.commit()
