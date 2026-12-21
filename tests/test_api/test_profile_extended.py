"""
Extended integration tests for api/profile.py — full CRUD flow, resume parse/upload,
API key management, preferences, account deletion, clear data, and completion.
"""

from __future__ import annotations

import io
import uuid
import zipfile
from datetime import datetime, timezone
from typing import Any, Dict, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import AsyncClient
from passlib.context import CryptContext
from sqlalchemy import delete, select, update

from main import app
from models.database import AuthMethod, JobApplication, User, UserProfile, UserResumeAsset, UserWorkflowPreferences, WorkflowSession
from tests.test_api.conftest import _NullSessionLocal, _make_test_jwt
from tests.gemini_test_keys import DUMMY_GEMINI_API_KEY
from utils.auth import get_current_user, get_current_user_with_complete_profile

BASE = "/api/v1/profile"
pwd_ctx = CryptContext(schemes=["bcrypt"], deprecated="auto")

MOCK_PARSED_RESUME: Dict[str, Any] = {
    "professional_title": "Software Engineer",
    "years_experience": 4,
    "summary": "Backend developer with Python experience.",
    "city": "Austin",
    "state": "TX",
    "country": "USA",
    "skills": ["Python", "FastAPI"],
    "parsing_confidence": "HIGH",
    "processing_time": 1.2,
}

CAREER_PREFS = {
    "desired_salary_range": {"min": 90000, "max": 130000},
    "desired_company_sizes": ["Startup (1-10 employees)"],
    "job_types": ["Full-time"],
    "work_arrangements": ["Remote"],
    "willing_to_relocate": False,
    "requires_visa_sponsorship": False,
    "work_authorization": "us_citizen",
    "has_security_clearance": False,
    "max_travel_preference": "0",
}

BASIC_INFO = {
    "city": "Austin",
    "state": "TX",
    "country": "USA",
    "professional_title": "Software Engineer",
    "years_experience": 4,
    "is_student": False,
    "summary": "Backend developer with four years of Python and FastAPI experience.",
    "phone": "+1 512 555 0100",
}


def _make_docx_bytes(text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types></Types>")
        zf.writestr(
            "word/document.xml",
            f'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>",
        )
    return buf.getvalue()


async def _create_user_with_password(
    *,
    email: Optional[str] = None,
    password: str = "SecurePass123!",
) -> tuple[uuid.UUID, str]:
    uid = uuid.uuid4()
    email = email or f"profileext_{uid.hex[:10]}@example.com"
    async with _NullSessionLocal() as session:
        session.add(
            User(
                id=uid,
                email=email,
                password_hash=pwd_ctx.hash(password[:72]),
                auth_method=AuthMethod.LOCAL.value,
                full_name="Profile Extended User",
                profile_completed=False,
            )
        )
        session.add(
            UserWorkflowPreferences(
                user_id=uid,
                preferred_provider="ollama",
            )
        )
        await session.commit()
    return uid, email


async def _delete_user_data(uid: uuid.UUID) -> None:
    async with _NullSessionLocal() as session:
        await session.execute(delete(JobApplication).where(JobApplication.user_id == uid))
        await session.execute(delete(WorkflowSession).where(WorkflowSession.user_id == uid))
        await session.execute(delete(UserResumeAsset).where(UserResumeAsset.user_id == uid))
        await session.execute(delete(UserProfile).where(UserProfile.user_id == uid))
        await session.execute(delete(User).where(User.id == uid))
        await session.commit()


async def _client_for(uid: uuid.UUID, email: str, *, profile_completed: bool = False) -> AsyncClient:
    now = datetime.now(timezone.utc)
    user_dict = {
        "id": str(uid),
        "_id": str(uid),
        "email": email,
        "full_name": "Profile Extended User",
        "auth_method": "local",
        "is_admin": False,
        "profile_completed": profile_completed,
        "profile_completion_percentage": 100 if profile_completed else 0,
        "has_google_linked": False,
        "has_password": True,
        "created_at": now,
        "updated_at": now,
        "last_login": now,
    }

    async def _mock():
        return user_dict

    app.dependency_overrides[get_current_user] = _mock
    app.dependency_overrides[get_current_user_with_complete_profile] = _mock
    from httpx import ASGITransport

    return AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://localhost",
        headers={"Authorization": f"Bearer {_make_test_jwt(str(uid), email)}"},
    )


async def _fill_all_profile_sections(client: AsyncClient) -> None:
    resp = await client.put(f"{BASE}/basic-info", json=BASIC_INFO)
    assert resp.status_code in (200, 201, 204), resp.text
    resp = await client.put(f"{BASE}/work-experience", json={"work_experience": []})
    assert resp.status_code in (200, 201, 204), resp.text
    resp = await client.put(f"{BASE}/education", json={"education": []})
    assert resp.status_code in (200, 201, 204), resp.text
    resp = await client.put(
        f"{BASE}/skills-qualifications",
        json={"skills": ["Python", "FastAPI", "PostgreSQL"]},
    )
    assert resp.status_code in (200, 201, 204), resp.text
    resp = await client.put(f"{BASE}/career-preferences", json=CAREER_PREFS)
    assert resp.status_code in (200, 201, 204), resp.text


# ---------------------------------------------------------------------------
# Full profile CRUD
# ---------------------------------------------------------------------------


class TestProfileCrudExtended:
    @pytest.mark.asyncio
    async def test_get_profile_returns_nested_structure(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            await _fill_all_profile_sections(client)
            resp = await client.get(f"{BASE}/")
            assert resp.status_code == 200, resp.text
            data = resp.json()
            assert "profile_data" in data or "user_info" in data
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_work_experience_valid_row(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            resp = await client.put(
                f"{BASE}/work-experience",
                json={
                    "work_experience": [
                        {
                            "job_title": "Engineer",
                            "company": "Acme Corp",
                            "start_date": "2020-01",
                            "end_date": "2023-06",
                            "is_current": False,
                            "description": "Built APIs.",
                        }
                    ]
                },
            )
            assert resp.status_code in (200, 201, 204), resp.text
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_career_preferences_invalid_salary_returns_422(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            bad = dict(CAREER_PREFS)
            bad["desired_salary_range"] = {"min": 150000, "max": 100000}
            resp = await client.put(f"{BASE}/career-preferences", json=bad)
            assert resp.status_code == 422
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)


# ---------------------------------------------------------------------------
# Profile completion
# ---------------------------------------------------------------------------


class TestProfileCompletion:
    @pytest.mark.asyncio
    async def test_complete_profile_success(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            await _fill_all_profile_sections(client)
            resp = await client.post(f"{BASE}/complete")
            assert resp.status_code == 200, resp.text
            assert resp.json()["profile_completed"] is True
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_complete_profile_missing_sections_returns_422(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            resp = await client.post(f"{BASE}/complete")
            assert resp.status_code == 422
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_status_reflects_completed_steps(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            await client.put(f"{BASE}/basic-info", json=BASIC_INFO)
            resp = await client.get(f"{BASE}/status")
            assert resp.status_code == 200
            data = resp.json()
            assert "basic_info" in data.get("completed_steps", [])
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)


# ---------------------------------------------------------------------------
# Resume parse / upload / download / delete
# ---------------------------------------------------------------------------


class TestResumeExtended:
    @pytest.mark.asyncio
    async def test_parse_resume_txt_success(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        content = b"Jane Doe\nSoftware Engineer\nPython FastAPI PostgreSQL"
        try:
            with patch(
                "api.profile.parse_resume_from_file",
                AsyncMock(return_value=MOCK_PARSED_RESUME),
            ), patch(
                "config.settings.get_settings",
                return_value=MagicMock(
                    gemini_api_key=DUMMY_GEMINI_API_KEY,
                    user_resume_storage_dir="/tmp/rolemule-test-resumes",
                ),
            ), patch(
                "utils.llm_context.require_user_llm_context",
                AsyncMock(
                    return_value=(
                        None,
                        MagicMock(
                            user_api_key=DUMMY_GEMINI_API_KEY, provider="gemini"
                        ),
                        None,
                    )
                ),
            ), patch(
                "api.profile.save_resume_bytes", return_value=("rel/path", "sha", "txt")
            ), patch(
                "api.profile.invalidate_user_profile", AsyncMock(return_value=None)
            ):
                files = {"resume": ("resume.txt", content, "text/plain")}
                resp = await client.post(f"{BASE}/parse-resume", files=files)
            assert resp.status_code == 200, resp.text
            assert resp.json()["success"] is True
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_parse_resume_no_api_key_returns_422(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            async with _NullSessionLocal() as session:
                await session.execute(
                    update(UserWorkflowPreferences)
                    .where(UserWorkflowPreferences.user_id == uid)
                    .values(preferred_provider=None)
                )
                await session.commit()
            files = {"resume": ("resume.txt", b"hello world resume text", "text/plain")}
            resp = await client.post(f"{BASE}/parse-resume", files=files)
            assert resp.status_code == 422
            assert resp.json().get("error_code") == "CFG_6001"
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_parse_resume_oversized_returns_413(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            with patch("api.profile.settings") as mock_settings:
                mock_settings.gemini_api_key = DUMMY_GEMINI_API_KEY
                huge = b"x" * (11 * 1024 * 1024)
                files = {"resume": ("resume.txt", huge, "text/plain")}
                resp = await client.post(f"{BASE}/parse-resume", files=files)
            assert resp.status_code == 413
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_stored_resume_lifecycle(self, tmp_path):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            async with _NullSessionLocal() as session:
                session.add(
                    UserResumeAsset(
                        user_id=uid,
                        storage_relative_path=f"{uid}/resume.txt",
                        original_filename="resume.txt",
                        mime_type="text/plain",
                        byte_size=12,
                    )
                )
                await session.commit()

            with patch("api.profile.resume_absolute_path") as mock_path, patch(
                "api.profile.delete_resume_file"
            ), patch("api.profile.invalidate_user_profile", AsyncMock(return_value=None)):
                tmp = tmp_path / "rolemule-test-resume.txt"
                tmp.write_text("resume content", encoding="utf-8")
                mock_path.return_value = tmp
                get_resp = await client.get(f"{BASE}/resume")
                assert get_resp.status_code == 200
                del_resp = await client.delete(f"{BASE}/resume")
                assert del_resp.status_code == 200
                tmp.unlink(missing_ok=True)
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)


# ---------------------------------------------------------------------------
# API key management
# ---------------------------------------------------------------------------


class TestApiKeyExtended:
    VALID_KEY = DUMMY_GEMINI_API_KEY

    @pytest.mark.asyncio
    async def test_set_and_delete_api_key(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            with patch("api.profile.invalidate_user_profile", AsyncMock(return_value=None)), patch(
                "api.profile.invalidate_user_llm_cache", AsyncMock(return_value=None)
            ):
                set_resp = await client.post(f"{BASE}/api-key", json={"api_key": self.VALID_KEY})
            assert set_resp.status_code == 200, set_resp.text

            status_resp = await client.get(f"{BASE}/api-key/status")
            assert status_resp.status_code == 200
            status = status_resp.json()
            assert status["has_user_key"] is True
            assert status.get("has_credentials") is True
            assert status.get("preferred_provider") == "gemini"
            assert status["providers"]["gemini"]["has_key"] is True

            with patch("api.profile.invalidate_user_profile", AsyncMock(return_value=None)), patch(
                "api.profile.invalidate_user_llm_cache", AsyncMock(return_value=None)
            ):
                del_resp = await client.delete(f"{BASE}/api-key?provider=gemini")
            assert del_resp.status_code == 200
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_set_openai_api_key(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        openai_key = "sk-" + ("x" * 40)
        try:
            with patch("api.profile.invalidate_user_profile", AsyncMock(return_value=None)), patch(
                "api.profile.invalidate_user_llm_cache", AsyncMock(return_value=None)
            ):
                set_resp = await client.post(
                    f"{BASE}/api-key",
                    json={"api_key": openai_key, "provider": "openai"},
                )
            assert set_resp.status_code == 200, set_resp.text
            assert set_resp.json().get("provider") == "openai"

            status_resp = await client.get(f"{BASE}/api-key/status")
            assert status_resp.status_code == 200
            status = status_resp.json()
            assert status["preferred_provider"] == "openai"
            assert status["has_credentials"] is True
            assert status["providers"]["openai"]["has_key"] is True
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_preferred_provider_ollama_ready_without_key(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            patch_resp = await client.patch(
                f"{BASE}/preferences",
                json={"preferred_provider": "ollama"},
            )
            assert patch_resp.status_code == 200, patch_resp.text
            assert patch_resp.json().get("preferred_provider") == "ollama"

            status_resp = await client.get(f"{BASE}/api-key/status")
            assert status_resp.status_code == 200
            status = status_resp.json()
            assert status["preferred_provider"] == "ollama"
            assert status["has_credentials"] is True
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_status_not_ready_without_provider(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            async with _NullSessionLocal() as session:
                await session.execute(
                    update(UserWorkflowPreferences)
                    .where(UserWorkflowPreferences.user_id == uid)
                    .values(preferred_provider=None)
                )
                await session.commit()
            status_resp = await client.get(f"{BASE}/api-key/status")
            assert status_resp.status_code == 200
            status = status_resp.json()
            assert status["has_credentials"] is False
            assert not status.get("preferred_provider")
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_switching_provider_clears_preferred_model(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            with patch("api.profile.invalidate_user_profile", AsyncMock(return_value=None)), patch(
                "api.profile.invalidate_user_llm_cache", AsyncMock(return_value=None)
            ):
                set_resp = await client.post(
                    f"{BASE}/api-key",
                    json={"api_key": self.VALID_KEY, "provider": "gemini"},
                )
            assert set_resp.status_code == 200, set_resp.text

            patch_model = await client.patch(
                f"{BASE}/preferences",
                json={"preferred_model": "gemini-3.8-flash"},
            )
            assert patch_model.status_code == 200, patch_model.text
            assert patch_model.json().get("preferred_model") == "gemini-3.8-flash"

            switch = await client.patch(
                f"{BASE}/preferences",
                json={"preferred_provider": "ollama"},
            )
            assert switch.status_code == 200, switch.text
            assert switch.json().get("preferred_provider") == "ollama"
            assert switch.json().get("preferred_model") is None
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_validate_api_key_success(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            mock_model = MagicMock()
            with patch("api.profile.validate_gemini_api_key", return_value=True), patch(
                "google.genai.Client"
            ) as mock_client_cls:
                mock_client = MagicMock()
                mock_client.models.list.return_value = [mock_model]
                mock_client_cls.return_value = mock_client
                resp = await client.post(f"{BASE}/api-key/validate", json={"api_key": self.VALID_KEY})
            assert resp.status_code == 200
            assert resp.json()["valid"] is True
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_validate_api_key_invalid_format_returns_422(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            with patch("api.profile.validate_gemini_api_key", return_value=False):
                resp = await client.post(f"{BASE}/api-key/validate", json={"api_key": "bad-key"})
            assert resp.status_code == 422
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)


class TestApiKeyCompatProviders:
    """DeepSeek/GLM/Kimi/Meta/HuggingFace key save + validate branches."""

    @staticmethod
    def _mock_models_client(status_code=200, exc=None):
        mock_client = AsyncMock()
        if exc is not None:
            mock_client.get = AsyncMock(side_effect=exc)
        else:
            mock_client.get = AsyncMock(
                return_value=MagicMock(status_code=status_code, text="err-body")
            )
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        return mock_client

    @pytest.mark.asyncio
    async def test_save_rejects_bad_formats(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            bad_cases = [
                ("deepseek", "not-a-deepseek-key"),
                ("glm", "tiny"),
                ("kimi", "not-a-kimi-key"),
                ("huggingface", "hf-missing-underscore-prefix"),
                ("meta", "tiny"),
                ("ollama", "sk-" + "x" * 20),
                ("bogus-provider", "sk-" + "x" * 20),
            ]
            for provider, key in bad_cases:
                resp = await client.post(
                    f"{BASE}/api-key", json={"api_key": key, "provider": provider}
                )
                assert resp.status_code == 422, (provider, resp.text)
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_save_deepseek_and_glm_keys(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            with patch("api.profile.invalidate_user_profile", AsyncMock(return_value=None)), patch(
                "api.profile.invalidate_user_llm_cache", AsyncMock(return_value=None)
            ):
                resp = await client.post(
                    f"{BASE}/api-key",
                    json={"api_key": "sk-" + "d" * 32, "provider": "deepseek"},
                )
            assert resp.status_code == 200, resp.text
            assert resp.json().get("provider") == "deepseek"

            with patch("api.profile.invalidate_user_profile", AsyncMock(return_value=None)), patch(
                "api.profile.invalidate_user_llm_cache", AsyncMock(return_value=None)
            ):
                resp = await client.post(
                    f"{BASE}/api-key",
                    json={"api_key": "glm-id-123456.secret-abcdef", "provider": "glm"},
                )
            assert resp.status_code == 200, resp.text

            status_resp = await client.get(f"{BASE}/api-key/status")
            status = status_resp.json()
            assert status["providers"]["deepseek"]["has_key"] is True
            assert status["providers"]["glm"]["has_key"] is True
            assert status["preferred_provider"] == "glm"
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_save_creates_prefs_row_when_missing(self):
        uid, email = await _create_user_with_password()
        async with _NullSessionLocal() as session:
            await session.execute(
                delete(UserWorkflowPreferences).where(
                    UserWorkflowPreferences.user_id == uid
                )
            )
            await session.commit()
        client = await _client_for(uid, email)
        try:
            with patch("api.profile.invalidate_user_profile", AsyncMock(return_value=None)), patch(
                "api.profile.invalidate_user_llm_cache", AsyncMock(return_value=None)
            ):
                resp = await client.post(
                    f"{BASE}/api-key",
                    json={"api_key": "sk-" + "d" * 32, "provider": "deepseek"},
                )
            assert resp.status_code == 200, resp.text
            status_resp = await client.get(f"{BASE}/api-key/status")
            assert status_resp.json()["preferred_provider"] == "deepseek"
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_validate_compat_providers_success(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        cases = [
            ("deepseek", "sk-" + "d" * 32),
            ("glm", "glm-id-123456.secret-abcdef"),
            ("meta", "meta-key-123456"),
            ("kimi", "sk-" + "k" * 32),
            ("huggingface", "hf_testtoken1234567890"),
        ]
        try:
            for provider, key in cases:
                with patch(
                    "httpx.AsyncClient",
                    return_value=self._mock_models_client(status_code=200),
                ):
                    resp = await client.post(
                        f"{BASE}/api-key/validate",
                        json={"api_key": key, "provider": provider},
                    )
                assert resp.status_code == 200, (provider, resp.text)
                assert resp.json()["valid"] is True
                assert resp.json()["provider"] == provider
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_validate_compat_provider_http_and_transport_failures(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            with patch(
                "httpx.AsyncClient",
                return_value=self._mock_models_client(status_code=401),
            ):
                resp = await client.post(
                    f"{BASE}/api-key/validate",
                    json={"api_key": "sk-" + "d" * 32, "provider": "deepseek"},
                )
            assert resp.status_code == 422

            with patch(
                "httpx.AsyncClient",
                return_value=self._mock_models_client(exc=RuntimeError("down")),
            ):
                resp = await client.post(
                    f"{BASE}/api-key/validate",
                    json={"api_key": "glm-id-123456.secret-abcdef", "provider": "glm"},
                )
            assert resp.status_code == 422

            # Format failures are rejected before any HTTP call.
            for provider, key in [
                ("deepseek", "bad"),
                ("glm", "tiny"),
                ("kimi", "bad"),
                ("huggingface", "not-hf-token-value"),
                ("meta", "tiny"),
                ("bogus-provider", "sk-" + "x" * 20),
            ]:
                resp = await client.post(
                    f"{BASE}/api-key/validate",
                    json={"api_key": key, "provider": provider},
                )
                assert resp.status_code == 422, (provider, resp.text)
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_validate_openai_and_anthropic_http_failures(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            with patch(
                "httpx.AsyncClient",
                return_value=self._mock_models_client(status_code=401),
            ):
                resp = await client.post(
                    f"{BASE}/api-key/validate",
                    json={"api_key": "sk-" + "x" * 40, "provider": "openai"},
                )
            assert resp.status_code == 422

            with patch(
                "httpx.AsyncClient",
                return_value=self._mock_models_client(exc=RuntimeError("down")),
            ):
                resp = await client.post(
                    f"{BASE}/api-key/validate",
                    json={"api_key": "sk-" + "x" * 40, "provider": "openai"},
                )
            assert resp.status_code == 422

            anthropic_key = "sk-ant-" + "a" * 40
            with patch(
                "httpx.AsyncClient",
                return_value=self._mock_models_client(status_code=403),
            ):
                resp = await client.post(
                    f"{BASE}/api-key/validate",
                    json={"api_key": anthropic_key, "provider": "anthropic"},
                )
            assert resp.status_code == 422

            with patch(
                "httpx.AsyncClient",
                return_value=self._mock_models_client(exc=RuntimeError("down")),
            ):
                resp = await client.post(
                    f"{BASE}/api-key/validate",
                    json={"api_key": anthropic_key, "provider": "anthropic"},
                )
            assert resp.status_code == 422
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)


# ---------------------------------------------------------------------------
# Preferences
# ---------------------------------------------------------------------------


class TestPreferencesExtended:
    @pytest.mark.asyncio
    async def test_get_and_patch_preferences(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            get_resp = await client.get(f"{BASE}/preferences")
            assert get_resp.status_code in (200, 500)
            if get_resp.status_code == 200:
                patch_resp = await client.patch(
                    f"{BASE}/preferences",
                    json={"cover_letter_tone": "conversational", "resume_length": "detailed"},
                )
                assert patch_resp.status_code in (200, 500)
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)


# ---------------------------------------------------------------------------
# Export / delete account / clear data / notifications
# ---------------------------------------------------------------------------


class TestAccountManagement:
    @pytest.mark.asyncio
    async def test_export_excludes_custom_api_key(self):
        from models.database import User

        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        key = "test-custom-export-secret-123456"

        try:
            with (
                patch(
                    "api.profile.invalidate_user_profile",
                    AsyncMock(return_value=None),
                ),
                patch(
                    "api.profile.invalidate_user_llm_cache",
                    AsyncMock(return_value=None),
                ),
            ):
                saved = await client.post(
                    f"{BASE}/api-key",
                    json={
                        "api_key": key,
                        "provider": "custom",
                    },
                )

            assert saved.status_code == 200, saved.text

            async with _NullSessionLocal() as db:
                result = await db.execute(
                    select(User).where(User.id == uid)
                )
                user = result.scalar_one()
                encrypted_key = user.custom_api_key_encrypted

                assert encrypted_key
                assert encrypted_key != key

            resp = await client.get(f"{BASE}/export")

            assert resp.status_code == 200, resp.text
            assert resp.json()["account"]["email"] == email

            assert key not in resp.text
            assert encrypted_key not in resp.text
            assert "custom_api_key_encrypted" not in resp.text

        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    async def test_export_returns_json_attachment(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            await _fill_all_profile_sections(client)
            resp = await client.get(f"{BASE}/export")
            assert resp.status_code == 200
            assert "application/json" in resp.headers.get("content-type", "")
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_export_includes_resume_tokens_and_sections(self, tmp_path, monkeypatch):
        import base64

        import api.profile as profile_module
        from models.database import PersonalAccessToken

        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            monkeypatch.setattr(
                profile_module.settings, "user_resume_storage_dir", str(tmp_path)
            )
            (tmp_path / "cv.pdf").write_bytes(b"%PDF-fake-content")
            async with _NullSessionLocal() as db:
                db.add(
                    PersonalAccessToken(
                        user_id=uid,
                        name="cli-laptop",
                        token_prefix="rm_pat_ab",
                        token_hash="x" * 64,
                    )
                )
                db.add(
                    UserResumeAsset(
                        user_id=uid,
                        storage_relative_path="cv.pdf",
                        original_filename="cv.pdf",
                        mime_type="application/pdf",
                        byte_size=17,
                    )
                )
                await db.commit()
            resp = await client.get(f"{BASE}/export")
            assert resp.status_code == 200, resp.text
            data = resp.json()
            assert data["export_info"]["export_version"] == "2.0"
            assert data["personal_access_tokens"][0]["name"] == "cli-laptop"
            assert "token_hash" not in data["personal_access_tokens"][0]
            assert data["resume"]["metadata"]["original_filename"] == "cv.pdf"
            assert (
                base64.b64decode(data["resume"]["content_base64"])
                == b"%PDF-fake-content"
            )
            assert data["workflow_checkpoints"] == []
            assert data["statistics"]["total_personal_access_tokens"] == 1
        finally:
            async with _NullSessionLocal() as db:
                await db.execute(
                    delete(PersonalAccessToken).where(
                        PersonalAccessToken.user_id == uid
                    )
                )
                await db.commit()
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_export_resume_missing_file_metadata_only(self, tmp_path, monkeypatch):
        import api.profile as profile_module

        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            monkeypatch.setattr(
                profile_module.settings, "user_resume_storage_dir", str(tmp_path)
            )
            async with _NullSessionLocal() as db:
                db.add(
                    UserResumeAsset(
                        user_id=uid,
                        storage_relative_path="gone.pdf",
                        original_filename="gone.pdf",
                        mime_type="application/pdf",
                        byte_size=10,
                    )
                )
                await db.commit()
            resp = await client.get(f"{BASE}/export")
            assert resp.status_code == 200, resp.text
            data = resp.json()
            assert data["resume"]["content_base64"] is None
            assert data["resume"]["original_filename"] == "gone.pdf"
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_export_includes_paused_checkpoint_state(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        sid = str(uuid.uuid4())
        try:
            async with _NullSessionLocal() as db:
                db.add(
                    WorkflowSession(
                        session_id=sid,
                        user_id=uid,
                        workflow_status="awaiting_confirmation",
                        job_input_data={},
                        user_data={},
                    )
                )
                await db.commit()
            fake_cp = {
                "checkpoint_id": "cp-1",
                "timestamp": "2026-01-01T00:00:00Z",
                "channel_values": {"user_id": str(uid)},
            }
            with patch(
                "workflows.job_application_workflow.get_session_checkpoint",
                AsyncMock(return_value=fake_cp),
            ) as mock_cp:
                resp = await client.get(f"{BASE}/export")
            assert resp.status_code == 200, resp.text
            mock_cp.assert_awaited_once_with(sid)
            data = resp.json()
            assert data["workflow_checkpoints"] == [{"session_id": sid, **fake_cp}]
            assert data["statistics"]["workflow_checkpoints"] == 1
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_delete_account_erases_checkpoints(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        sid = str(uuid.uuid4())
        try:
            async with _NullSessionLocal() as db:
                db.add(
                    WorkflowSession(
                        session_id=sid,
                        user_id=uid,
                        workflow_status="awaiting_confirmation",
                        job_input_data={},
                        user_data={},
                    )
                )
                await db.commit()
            with patch(
                "api.profile.invalidate_all_user_tokens",
                AsyncMock(return_value=True),
            ), patch(
                "workflows.job_application_workflow.delete_session_checkpoints",
                AsyncMock(return_value=1),
            ) as mock_del:
                resp = await client.request(
                    "DELETE",
                    f"{BASE}/delete-account",
                    json={"password": "SecurePass123!"},
                )
            assert resp.status_code == 200, resp.text
            mock_del.assert_awaited_once_with([sid])
        finally:
            await client.aclose()
            app.dependency_overrides.clear()

    @pytest.mark.asyncio
    async def test_clear_data_erases_checkpoints(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        sid = str(uuid.uuid4())
        try:
            async with _NullSessionLocal() as db:
                db.add(
                    WorkflowSession(
                        session_id=sid,
                        user_id=uid,
                        workflow_status="awaiting_confirmation",
                        job_input_data={},
                        user_data={},
                    )
                )
                await db.commit()
            with patch(
                "workflows.job_application_workflow.delete_session_checkpoints",
                AsyncMock(return_value=1),
            ) as mock_del:
                resp = await client.request(
                    "DELETE", f"{BASE}/clear-data", json={"confirm": True}
                )
            assert resp.status_code == 200, resp.text
            mock_del.assert_awaited_once_with([sid])
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_clear_data_requires_confirm(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            resp = await client.request("DELETE", f"{BASE}/clear-data", json={"confirm": False})
            assert resp.status_code == 422
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_clear_data_success(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            async with _NullSessionLocal() as session:
                session.add(
                    JobApplication(
                        id=uuid.uuid4(),
                        user_id=uid,
                        job_title="Engineer",
                        company_name="Acme",
                        status="completed",
                    )
                )
                await session.commit()
            resp = await client.request("DELETE", f"{BASE}/clear-data", json={"confirm": True})
            assert resp.status_code == 200, resp.text
            assert resp.json()["deleted"]["applications"] >= 1
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_delete_account_wrong_password_returns_422(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            resp = await client.request(
                "DELETE",
                f"{BASE}/delete-account",
                json={"password": "WrongPass99!"},
            )
            assert resp.status_code == 422
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_delete_account_success(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            from datetime import datetime, timedelta, timezone

            from models.database import LoginLockout

            async with _NullSessionLocal() as seed_session:
                seed_session.add(
                    LoginLockout(
                        email=email,
                        failed_count=5,
                        window_expires_at=datetime.now(timezone.utc)
                        + timedelta(seconds=900),
                    )
                )
                await seed_session.commit()
            with patch("api.profile.invalidate_all_user_tokens", AsyncMock(return_value=True)), patch(
                "api.profile.invalidate_user_profile", AsyncMock(return_value=None)
            ), patch("api.profile.invalidate_user_llm_cache", AsyncMock(return_value=None)):
                resp = await client.request(
                    "DELETE",
                    f"{BASE}/delete-account",
                    json={"password": "SecurePass123!"},
                )
            assert resp.status_code == 200, resp.text
            async with _NullSessionLocal() as session:
                row = await session.execute(select(User).where(User.id == uid))
                assert row.scalar_one_or_none() is None
                # The email-keyed lockout row is removed with the account.
                lockout = (
                    await session.execute(
                        select(LoginLockout).where(LoginLockout.email == email)
                    )
                ).scalar_one_or_none()
                assert lockout is None
        finally:
            await client.aclose()
            app.dependency_overrides.clear()

    @pytest.mark.asyncio
    async def test_notifications_endpoint_removed(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            resp = await client.put(
                f"{BASE}/notifications",
                json={"email_notifications": True},
            )
            assert resp.status_code == 404
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)


# ---------------------------------------------------------------------------
# Branch coverage: validators, provider guards, preferences, export, delete
# ---------------------------------------------------------------------------


class TestProfileBranchCoverage:
    def test_validator_field_values_helper(self):
        from types import SimpleNamespace

        from api.profile import _validator_field_values, _validate_skills_list

        assert _validator_field_values(None) == {}
        assert _validator_field_values({"a": 1}) == {"a": 1}
        assert _validator_field_values(SimpleNamespace(data={"b": 2})) == {"b": 2}
        assert _validator_field_values(SimpleNamespace()) == {}
        # Single-char skills are dropped; duplicates collapse case-insensitively.
        assert _validate_skills_list(["x", "Go", "go", "Rust"]) == ["Go", "Rust"]

    @pytest.mark.asyncio
    async def test_skills_update_http_exception_reraises(self, authed_client_with_user):
        from utils.error_responses import validation_error

        with patch(
            "api.profile.invalidate_user_profile",
            AsyncMock(side_effect=validation_error("boom")),
        ):
            resp = await authed_client_with_user.put(
                f"{BASE}/skills-qualifications", json={"skills": ["Go"]}
            )
        assert resp.status_code == 422

    @pytest.mark.asyncio
    async def test_career_prefs_http_exception_reraises(self, authed_client_with_user):
        from utils.error_responses import validation_error

        with patch(
            "api.profile.invalidate_user_profile",
            AsyncMock(side_effect=validation_error("boom")),
        ):
            resp = await authed_client_with_user.put(
                f"{BASE}/career-preferences",
                json={
                    "desired_salary_range": {"min": 90000, "max": 120000},
                    "desired_company_sizes": ["Startup (1-10 employees)"],
                    "job_types": ["Full-time"],
                    "work_arrangements": ["Remote"],
                    "willing_to_relocate": False,
                    "requires_visa_sponsorship": False,
                    "work_authorization": "us_citizen",
                    "has_security_clearance": False,
                    "max_travel_preference": "0",
                },
            )
        assert resp.status_code == 422

    @pytest.mark.asyncio
    async def test_status_decrypt_failure_shows_invalid_preview(
        self, authed_client_with_user
    ):
        # Store a key first so the status handler actually decrypts it.
        with patch("api.profile.invalidate_user_profile", AsyncMock(return_value=None)), patch(
            "api.profile.invalidate_user_llm_cache", AsyncMock(return_value=None)
        ):
            save_resp = await authed_client_with_user.post(
                f"{BASE}/api-key", json={"api_key": DUMMY_GEMINI_API_KEY}
            )
        assert save_resp.status_code == 200, save_resp.text
        calls = {"n": 0}

        def _flaky_decrypt(user, provider):
            calls["n"] += 1
            if calls["n"] == 1:
                return "sk-resolved-key-value"  # context resolution succeeds
            raise RuntimeError("decrypt boom")

        with patch(
            "utils.llm.availability.decrypt_user_key_for_provider",
            side_effect=_flaky_decrypt,
        ):
            resp = await authed_client_with_user.get(f"{BASE}/api-key/status")
        assert resp.status_code == 200, resp.text
        assert "(invalid)" in resp.text

    @pytest.mark.asyncio
    async def test_status_api_error_reraises(self, authed_client_with_user):
        from utils.error_responses import validation_error

        with patch("api.profile.invalidate_user_profile", AsyncMock(return_value=None)), patch(
            "api.profile.invalidate_user_llm_cache", AsyncMock(return_value=None)
        ):
            save_resp = await authed_client_with_user.post(
                f"{BASE}/api-key", json={"api_key": DUMMY_GEMINI_API_KEY}
            )
        assert save_resp.status_code == 200, save_resp.text
        with patch(
            "utils.llm.availability.decrypt_user_key_for_provider",
            side_effect=validation_error("boom"),
        ):
            resp = await authed_client_with_user.get(f"{BASE}/api-key/status")
        assert resp.status_code == 422

    @pytest.mark.asyncio
    async def test_save_glm_meta_short_key_direct(self):
        from api.profile import ApiKeyRequest, set_api_key
        from utils.error_responses import APIError

        for provider in ("glm", "meta"):
            req = ApiKeyRequest.model_construct(api_key="tiny", provider=provider)
            with pytest.raises(APIError) as exc:
                await set_api_key(
                    req, {"id": str(uuid.uuid4())}, AsyncMock()
                )
            assert exc.value.status_code == 422

    @pytest.mark.asyncio
    async def test_save_unknown_attr_guard(self, authed_client_with_user):
        with patch(
            "utils.llm.availability.encrypted_key_attr_for_provider",
            return_value=None,
        ):
            resp = await authed_client_with_user.post(
                f"{BASE}/api-key",
                json={"api_key": "sk-" + "d" * 32, "provider": "deepseek"},
            )
        assert resp.status_code == 422

    @pytest.mark.asyncio
    async def test_delete_unknown_attr_guard(self, authed_client_with_user):
        with patch(
            "utils.llm.availability.encrypted_key_attr_for_provider",
            return_value=None,
        ):
            resp = await authed_client_with_user.delete(
                f"{BASE}/api-key?provider=deepseek"
            )
        assert resp.status_code == 422

    @pytest.mark.asyncio
    async def test_delete_ollama_provider_422(self, authed_client_with_user):
        resp = await authed_client_with_user.delete(f"{BASE}/api-key?provider=ollama")
        assert resp.status_code == 422

    @pytest.mark.asyncio
    async def test_validate_deepseek_bad_format_long_key(
        self, authed_client_with_user
    ):
        resp = await authed_client_with_user.post(
            f"{BASE}/api-key/validate",
            json={"api_key": "not-a-deepseek-key", "provider": "deepseek"},
        )
        assert resp.status_code == 422

    @pytest.mark.asyncio
    async def test_validate_unsupported_provider_fallback_direct(self):
        from api.profile import ApiKeyRequest, validate_api_key_endpoint

        req = ApiKeyRequest.model_construct(
            api_key="sk-" + "x" * 20, provider="deepseek"
        )
        with (
            patch(
                "api.profile._normalize_key_provider", return_value="bogus"
            ),
            patch(
                "api.profile.check_rate_limit",
                AsyncMock(return_value=(True, 0)),
            ),
        ):
            result = await validate_api_key_endpoint(
                req, {"id": str(uuid.uuid4())}
            )
        assert result["valid"] is False
        assert result["provider"] == "bogus"

    @pytest.mark.asyncio
    async def test_preferences_no_row_defaults_and_create(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            async with _NullSessionLocal() as db:
                await db.execute(
                    delete(UserWorkflowPreferences).where(
                        UserWorkflowPreferences.user_id == uid
                    )
                )
                await db.commit()

            resp = await client.get(f"{BASE}/preferences")
            assert resp.status_code == 200, resp.text
            assert resp.json()["workflow_gate_threshold"] == 0.5

            patch_resp = await client.patch(
                f"{BASE}/preferences", json={"workflow_gate_threshold": 0.7}
            )
            assert patch_resp.status_code == 200, patch_resp.text

            resp2 = await client.get(f"{BASE}/preferences")
            assert resp2.json()["workflow_gate_threshold"] == 0.7
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    async def test_preferences_provider_set_ch_then_clear_and_bogus(
        self, authed_client_with_user
    ):
        resp = await authed_client_with_user.patch(
            f"{BASE}/preferences", json={"preferred_provider": "bogus-provider"}
        )
        assert resp.status_code == 422

        resp = await authed_client_with_user.patch(
            f"{BASE}/preferences", json={"preferred_provider": "anthropic"}
        )
        assert resp.status_code == 200, resp.text

        resp = await authed_client_with_user.patch(
            f"{BASE}/preferences", json={"preferred_provider": None}
        )
        assert resp.status_code == 200, resp.text
        got = await authed_client_with_user.get(f"{BASE}/preferences")
        assert got.json().get("preferred_provider") is None

    @pytest.mark.asyncio
    async def test_export_rate_limit_checked_in_all_modes(
        self, authed_client_with_user
    ):
        """Export is rate-limited unconditionally (no server-mode gate)."""
        check = AsyncMock(return_value=(True, 4))
        with patch("api.profile.check_rate_limit", check):
            resp = await authed_client_with_user.get(f"{BASE}/export")
        assert resp.status_code == 200, resp.text
        check.assert_awaited_once()
        assert check.await_args.kwargs["identifier"].startswith("export_data:")

    @pytest.mark.asyncio
    async def test_delete_account_resume_file_failure_tolerated(self):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)
        try:
            async with _NullSessionLocal() as db:
                db.add(
                    UserResumeAsset(
                        user_id=uid,
                        storage_relative_path="resume.pdf",
                        original_filename="resume.pdf",
                        mime_type="application/pdf",
                        byte_size=10,
                    )
                )
                await db.commit()
            with patch("api.profile.invalidate_all_user_tokens", AsyncMock(return_value=True)), patch(
                "api.profile.invalidate_user_profile", AsyncMock(return_value=None)
            ), patch("api.profile.invalidate_user_llm_cache", AsyncMock(return_value=None)), patch(
                "api.profile.delete_resume_file",
                side_effect=RuntimeError("fs boom"),
            ):
                resp = await client.request(
                    "DELETE",
                    f"{BASE}/delete-account",
                    json={"password": "SecurePass123!"},
                )
            assert resp.status_code == 200, resp.text
            async with _NullSessionLocal() as session:
                row = await session.execute(select(User).where(User.id == uid))
                assert row.scalar_one_or_none() is None
        finally:
            await client.aclose()
            app.dependency_overrides.clear()


class TestValidateDeepseekLongBadKey:
    @pytest.mark.asyncio
    async def test_validate_deepseek_format_reject_long_key(
        self, authed_client_with_user
    ):
        resp = await authed_client_with_user.post(
            f"{BASE}/api-key/validate",
            json={"api_key": "not-a-deepseek-key", "provider": "deepseek"},
        )
        assert resp.status_code == 422


class TestProfileStatusBranches:
    @pytest.mark.asyncio
    async def test_status_api_error_reraises(self, authed_client_with_user):
        from utils.error_responses import validation_error

        with patch(
            "api.profile.select",
            side_effect=validation_error("boom"),
        ):
            resp = await authed_client_with_user.get(f"{BASE}/status")
        assert resp.status_code == 422


class TestCustomApiKeyValidation:
    """Custom OpenAI-compatible gateway validation tests."""

    @pytest.mark.asyncio
    async def test_custom_validation_success(self):
        from types import SimpleNamespace
        from api.profile import ApiKeyRequest, validate_api_key_endpoint

        key = "test-custom-api-key-123456"
        settings = SimpleNamespace(
            custom_api_base_url="http://localhost:8317/v1/"
        )

        response = MagicMock(status_code=200)
        response.json.return_value = {
            "data": [{"id": "test-model"}]
        }

        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.return_value = response

        with (
            patch("config.settings.get_settings", return_value=settings),
            patch(
                "api.profile.check_rate_limit",
                AsyncMock(return_value=(True, 9)),
            ),
            patch("httpx.AsyncClient", return_value=client) as client_cls,
        ):
            result = await validate_api_key_endpoint(
                ApiKeyRequest(api_key=key, provider="custom"),
                {"id": str(uuid.uuid4())},
            )

        assert result["valid"] is True
        assert result["provider"] == "custom"
        assert client_cls.call_args.kwargs["follow_redirects"] is False
        client.get.assert_awaited_once_with(
            "http://localhost:8317/v1/models",
            headers={"Authorization": f"Bearer {key}"},
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "base_url",
        [
            "",
            "ftp://localhost/v1",
            "http:///v1",
            "http://user:password@localhost/v1",
            "http://localhost/v1?token=test",
            "http://localhost/v1#fragment",
        ],
    )
    async def test_custom_validation_invalid_url(self, base_url):
        from types import SimpleNamespace
        from api.profile import ApiKeyRequest, validate_api_key_endpoint

        settings = SimpleNamespace(custom_api_base_url=base_url)

        with (
            patch("config.settings.get_settings", return_value=settings),
            patch(
                "api.profile.check_rate_limit",
                AsyncMock(return_value=(True, 9)),
            ),
            patch("httpx.AsyncClient") as client_cls,
            pytest.raises(Exception) as exc,
        ):
            await validate_api_key_endpoint(
                ApiKeyRequest(
                    api_key="test-custom-api-key",
                    provider="custom",
                ),
                {"id": str(uuid.uuid4())},
            )

        assert exc.value.status_code == 422
        client_cls.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status_code", [302, 401, 403, 500])
    async def test_custom_validation_http_failure(self, status_code):
        from types import SimpleNamespace
        from api.profile import ApiKeyRequest, validate_api_key_endpoint

        settings = SimpleNamespace(
            custom_api_base_url="http://localhost:8317/v1"
        )

        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.return_value = MagicMock(status_code=status_code)

        with (
            patch("config.settings.get_settings", return_value=settings),
            patch(
                "api.profile.check_rate_limit",
                AsyncMock(return_value=(True, 9)),
            ),
            patch("httpx.AsyncClient", return_value=client),
            pytest.raises(Exception) as exc,
        ):
            await validate_api_key_endpoint(
                ApiKeyRequest(
                    api_key="test-custom-api-key",
                    provider="custom",
                ),
                {"id": str(uuid.uuid4())},
            )

        assert exc.value.status_code == 422

    @pytest.mark.asyncio
    async def test_custom_validation_invalid_response(self):
        from types import SimpleNamespace
        from api.profile import ApiKeyRequest, validate_api_key_endpoint

        settings = SimpleNamespace(
            custom_api_base_url="http://localhost:8317/v1"
        )

        response = MagicMock(status_code=200)
        response.json.return_value = {"unexpected": "response"}

        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.return_value = response

        with (
            patch("config.settings.get_settings", return_value=settings),
            patch(
                "api.profile.check_rate_limit",
                AsyncMock(return_value=(True, 9)),
            ),
            patch("httpx.AsyncClient", return_value=client),
            pytest.raises(Exception) as exc,
        ):
            await validate_api_key_endpoint(
                ApiKeyRequest(
                    api_key="test-custom-api-key",
                    provider="custom",
                ),
                {"id": str(uuid.uuid4())},
            )

        assert exc.value.status_code == 422

    @pytest.mark.asyncio
    async def test_custom_validation_connection_failure(self):
        from types import SimpleNamespace
        from api.profile import ApiKeyRequest, validate_api_key_endpoint

        settings = SimpleNamespace(
            custom_api_base_url="http://localhost:8317/v1"
        )

        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.side_effect = RuntimeError("Gateway unavailable")

        with (
            patch("config.settings.get_settings", return_value=settings),
            patch(
                "api.profile.check_rate_limit",
                AsyncMock(return_value=(True, 9)),
            ),
            patch("httpx.AsyncClient", return_value=client),
            pytest.raises(Exception) as exc,
        ):
            await validate_api_key_endpoint(
                ApiKeyRequest(
                    api_key="test-custom-api-key",
                    provider="custom",
                ),
                {"id": str(uuid.uuid4())},
            )

        assert exc.value.status_code == 422


class TestCustomApiKeyManagement:
    """Custom provider credential persistence and lifecycle tests."""

    @pytest.mark.asyncio
    async def test_custom_key_lifecycle(self):
        from models.database import User
        from utils.llm.availability import decrypt_user_key_for_provider

        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)

        key = "test-custom-api-key-123456"
        deepseek_key = "sk-" + "d" * 32

        try:
            with (
                patch(
                    "api.profile.invalidate_user_profile",
                    AsyncMock(return_value=None),
                ),
                patch(
                    "api.profile.invalidate_user_llm_cache",
                    AsyncMock(return_value=None),
                ),
            ):
                resp = await client.post(
                    f"{BASE}/api-key",
                    json={
                        "api_key": deepseek_key,
                        "provider": "deepseek",
                    },
                )
                assert resp.status_code == 200, resp.text

                resp = await client.post(
                    f"{BASE}/api-key",
                    json={
                        "api_key": key,
                        "provider": "custom",
                    },
                )
                assert resp.status_code == 200, resp.text
                assert resp.json()["provider"] == "custom"
                assert key not in resp.text

                async with _NullSessionLocal() as session:
                    user = (
                        await session.execute(
                            select(User).where(User.id == uid)
                        )
                    ).scalar_one()

                    assert user.custom_api_key_encrypted
                    assert user.custom_api_key_encrypted != key
                    assert (
                        decrypt_user_key_for_provider(user, "custom")
                        == key
                    )

                    prefs = (
                        await session.execute(
                            select(UserWorkflowPreferences).where(
                                UserWorkflowPreferences.user_id == uid
                            )
                        )
                    ).scalar_one()

                    assert prefs.preferred_provider == "custom"
                    assert prefs.preferred_model is None

                resp = await client.get(f"{BASE}/api-key/status")
                assert resp.status_code == 200, resp.text

                status = resp.json()
                assert status["preferred_provider"] == "custom"
                assert status["providers"]["custom"]["has_key"] is True
                assert status["providers"]["deepseek"]["has_key"] is True
                assert (
                    status["providers"]["custom"]["key_preview"]
                    == f"{key[:4]}...{key[-4:]}"
                )
                assert key not in resp.text

                resp = await client.delete(
                    f"{BASE}/api-key",
                    params={"provider": "custom"},
                )
                assert resp.status_code == 200, resp.text
                assert resp.json()["provider"] == "custom"

                async with _NullSessionLocal() as session:
                    user = (
                        await session.execute(
                            select(User).where(User.id == uid)
                        )
                    ).scalar_one()

                    assert user.custom_api_key_encrypted is None
                    assert user.deepseek_api_key_encrypted is not None

                resp = await client.get(f"{BASE}/api-key/status")
                assert resp.status_code == 200, resp.text

                status = resp.json()
                assert status["providers"]["custom"]["has_key"] is False
                assert status["providers"]["custom"]["key_preview"] is None
                assert status["providers"]["deepseek"]["has_key"] is True

        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "key",
        [" " * 16, "    short    "],
    )
    async def test_custom_rejects_invalid_key(self, key):
        uid, email = await _create_user_with_password()
        client = await _client_for(uid, email)

        try:
            resp = await client.post(
                f"{BASE}/api-key",
                json={
                    "api_key": key,
                    "provider": "custom",
                },
            )
            assert resp.status_code == 422, resp.text

            with patch(
                "api.profile.check_rate_limit",
                AsyncMock(return_value=(True, 9)),
            ), patch("httpx.AsyncClient") as mock_client:
                resp = await client.post(
                    f"{BASE}/api-key/validate",
                    json={
                        "api_key": key,
                        "provider": "custom",
                    },
                )

                assert resp.status_code == 422, resp.text
                mock_client.assert_not_called()

        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await _delete_user_data(uid)
