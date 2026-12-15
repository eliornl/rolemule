"""
Integration tests for api/admin.py — maintenance and metrics.
"""

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio

from main import app
from models.database import JobApplication, User, WorkflowSession
from tests.test_api.conftest import _NullSessionLocal
from utils.auth import get_current_user


@pytest_asyncio.fixture
async def admin_client(api_client):
    """Authenticated client (local accounts carry no admin role)."""
    uid = str(uuid.uuid4())
    admin_user = {
        "id": uid,
        "email": f"admin_{uid[:8]}@example.com",
        "full_name": "Admin",
        "auth_method": "local",
        "profile_completed": True,
    }

    async def _admin():
        return admin_user

    app.dependency_overrides[get_current_user] = _admin
    try:
        yield api_client
    finally:
        app.dependency_overrides.pop(get_current_user, None)




BASE = "/api/v1/admin"


class TestAdminMaintenance:
    """Maintenance mode admin endpoints."""


    @pytest.mark.asyncio
    async def test_get_maintenance_status(self, admin_client):
        with patch(
            "api.admin.get_maintenance_info",
            AsyncMock(return_value={"enabled": False, "message": None, "estimated_end": None}),
        ):
            resp = await admin_client.get(f"{BASE}/maintenance")
        assert resp.status_code == 200
        assert resp.json()["enabled"] is False

    @pytest.mark.asyncio
    async def test_get_maintenance_internal_error(self, admin_client):
        with patch("api.admin.get_maintenance_info", AsyncMock(side_effect=RuntimeError("redis"))):
            resp = await admin_client.get(f"{BASE}/maintenance")
        assert resp.status_code == 500

    @pytest.mark.asyncio
    async def test_enable_maintenance(self, admin_client):
        with (
            patch("api.admin.enable_maintenance_mode", AsyncMock(return_value=True)),
            patch(
                "api.admin.get_maintenance_info",
                AsyncMock(return_value={"enabled": True, "message": "Upgrade", "estimated_end": "1h"}),
            ),
        ):
            resp = await admin_client.post(
                f"{BASE}/maintenance",
                json={"enabled": True, "message": "Upgrade", "estimated_end": "1h"},
            )
        assert resp.status_code == 200
        assert resp.json()["enabled"] is True

    @pytest.mark.asyncio
    async def test_enable_maintenance_redis_failure(self, admin_client):
        with patch("api.admin.enable_maintenance_mode", AsyncMock(return_value=False)):
            resp = await admin_client.post(
                f"{BASE}/maintenance",
                json={"enabled": True, "message": "Down"},
            )
        assert resp.status_code == 500
        assert resp.json().get("error_code") == "INT_9001"

    @pytest.mark.asyncio
    async def test_disable_maintenance(self, admin_client):
        with (
            patch("api.admin.disable_maintenance_mode", AsyncMock(return_value=True)),
            patch(
                "api.admin.get_maintenance_info",
                AsyncMock(return_value={"enabled": False, "message": None, "estimated_end": None}),
            ),
        ):
            resp = await admin_client.post(f"{BASE}/maintenance", json={"enabled": False})
        assert resp.status_code == 200
        assert resp.json()["enabled"] is False

    @pytest.mark.asyncio
    async def test_delete_maintenance(self, admin_client):
        with patch("api.admin.disable_maintenance_mode", AsyncMock(return_value=True)):
            resp = await admin_client.delete(f"{BASE}/maintenance")
        assert resp.status_code == 200
        assert "disabled" in resp.json()["message"].lower()

    @pytest.mark.asyncio
    async def test_delete_maintenance_failure(self, admin_client):
        with patch("api.admin.disable_maintenance_mode", AsyncMock(return_value=False)):
            resp = await admin_client.delete(f"{BASE}/maintenance")
        assert resp.status_code == 500
        assert resp.json().get("error_code") == "INT_9001"


class TestAdminMetrics:
    """GET /admin/metrics"""


    @pytest.mark.asyncio
    async def test_metrics_returns_aggregate_counts(self, admin_client):
        uid = uuid.uuid4()
        async with _NullSessionLocal() as db:
            db.add(
                User(
                    id=uid,
                    email=f"metrics_{uid.hex[:8]}@example.com",
                    password_hash="$2b$12$placeholder",
                    auth_method="local",
                    full_name="Metrics User",
                )
            )
            db.add(
                WorkflowSession(
                    session_id=str(uuid.uuid4()),
                    user_id=uid,
                    workflow_status="completed",
                )
            )
            db.add(
                JobApplication(
                    id=uuid.uuid4(),
                    user_id=uid,
                    job_title="Engineer",
                    company_name="Co",
                )
            )
            await db.commit()

        try:
            resp = await admin_client.get(f"{BASE}/metrics")
            assert resp.status_code == 200
            data = resp.json()
            assert "users" in data
            assert "workflows" in data
            assert "applications" in data
            assert data["workflows"]["total"] >= 1
        finally:
            async with _NullSessionLocal() as db:
                from sqlalchemy import delete

                await db.execute(delete(JobApplication).where(JobApplication.user_id == uid))
                await db.execute(delete(WorkflowSession).where(WorkflowSession.user_id == uid))
                await db.execute(delete(User).where(User.id == uid))
                await db.commit()


class TestAdminMaintenanceErrors:
    """Exception and failure branches on maintenance endpoints."""

    @pytest.mark.asyncio
    async def test_disable_maintenance_redis_failure(self, admin_client):
        with patch("api.admin.disable_maintenance_mode", AsyncMock(return_value=False)):
            resp = await admin_client.post(f"{BASE}/maintenance", json={"enabled": False})
        assert resp.status_code == 500
        assert resp.json().get("error_code") == "INT_9001"

    @pytest.mark.asyncio
    async def test_set_maintenance_unexpected_exception(self, admin_client):
        with patch("api.admin.enable_maintenance_mode", AsyncMock(side_effect=RuntimeError("boom"))):
            resp = await admin_client.post(
                f"{BASE}/maintenance",
                json={"enabled": True, "message": "Down"},
            )
        assert resp.status_code == 500

    @pytest.mark.asyncio
    async def test_clear_maintenance_unexpected_exception(self, admin_client):
        with patch("api.admin.disable_maintenance_mode", AsyncMock(side_effect=RuntimeError("boom"))):
            resp = await admin_client.delete(f"{BASE}/maintenance")
        assert resp.status_code == 500


class TestAdminMetricsExtended:
    """Full metrics aggregation and error handling."""

    @pytest.mark.asyncio
    async def test_metrics_includes_user_and_workflow_breakdown(self, admin_client):
        uid = uuid.uuid4()
        now = datetime.now(timezone.utc)
        async with _NullSessionLocal() as db:
            db.add(
                User(
                    id=uid,
                    email=f"fullmetrics_{uid.hex[:8]}@example.com",
                    password_hash="$2b$12$placeholder",
                    auth_method="local",
                    full_name="Metrics Full",
                    created_at=now - timedelta(days=10),
                    last_login=now - timedelta(days=2),
                )
            )
            for status in ("completed", "failed", "in_progress", "initialized"):
                db.add(
                    WorkflowSession(
                        session_id=str(uuid.uuid4()),
                        user_id=uid,
                        workflow_status=status,
                    )
                )
            db.add(
                JobApplication(
                    id=uuid.uuid4(),
                    user_id=uid,
                    job_title="Engineer",
                    company_name="Co",
                    created_at=now - timedelta(days=5),
                )
            )
            await db.commit()

        try:
            resp = await admin_client.get(f"{BASE}/metrics")
            assert resp.status_code == 200
            data = resp.json()
            assert data["users"]["active_last_7d"] >= 1
            assert data["users"]["new_last_30d"] >= 1
            assert data["workflows"]["total"] >= 4
            assert data["workflows"]["completed"] >= 1
            assert data["workflows"]["failed"] >= 1
            assert data["workflows"]["in_progress"] >= 1
            assert "success_rate_pct" in data["workflows"]
            assert data["applications"]["new_last_30d"] >= 1
        finally:
            async with _NullSessionLocal() as db:
                from sqlalchemy import delete

                await db.execute(delete(JobApplication).where(JobApplication.user_id == uid))
                await db.execute(delete(WorkflowSession).where(WorkflowSession.user_id == uid))
                await db.execute(delete(User).where(User.id == uid))
                await db.commit()

    @pytest.mark.asyncio
    async def test_metrics_db_failure_returns_500(self, admin_client):
        mock_db = AsyncMock()
        mock_db.scalar = AsyncMock(side_effect=RuntimeError("db down"))

        from utils.database import get_database

        async def _broken_db():
            yield mock_db

        app.dependency_overrides[get_database] = _broken_db
        try:
            resp = await admin_client.get(f"{BASE}/metrics")
        finally:
            from tests.test_api.conftest import _get_null_pool_db

            app.dependency_overrides[get_database] = _get_null_pool_db

        assert resp.status_code == 500
        assert resp.json().get("error_code") == "INT_9001"


class TestAdminGate:
    """Admin endpoints require an allowlisted session user (fail closed)."""

    @pytest.mark.asyncio
    async def test_non_admin_gets_403_on_metrics(self, admin_client, monkeypatch) -> None:
        from config.settings import get_settings

        monkeypatch.setattr(get_settings(), "admin_emails", ["someone-else@example.com"])
        resp = await admin_client.get(f"{BASE}/metrics")
        assert resp.status_code == 403, resp.text
        assert resp.json().get("error_code") == "AUTH_1006"

    @pytest.mark.asyncio
    async def test_non_admin_cannot_toggle_maintenance(self, admin_client, monkeypatch) -> None:
        from config.settings import get_settings

        monkeypatch.setattr(get_settings(), "admin_emails", [])
        resp = await admin_client.post(f"{BASE}/maintenance", json={"enabled": True})
        assert resp.status_code == 403, resp.text

    @pytest.mark.asyncio
    async def test_allowlisted_admin_passes(self, admin_client, monkeypatch) -> None:
        # admin_client fixture email is dynamic; wildcard "*" is the suite
        # default from conftest — assert the happy path still works.
        with patch(
            "api.admin.get_maintenance_info",
            AsyncMock(return_value={"enabled": False, "message": None, "estimated_end": None}),
        ):
            resp = await admin_client.get(f"{BASE}/maintenance")
        assert resp.status_code == 200
