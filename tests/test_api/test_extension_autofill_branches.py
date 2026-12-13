"""Branch coverage for api/extension_autofill.py helpers + endpoint guard."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api.extension_autofill import (
    _load_profile_bundle,
    _llm_ready,
    _missing_required_warnings,
    _sanitize_form_autofill_value,
    _server_has_llm,
    _validate_assignments,
)
from api.extension_autofill_models import AutofillFieldIn

BASE = "/api/v1/extension"


def _field(uid="0", label="First name", required=False, input_type="text", **kw):
    return AutofillFieldIn(
        field_uid=uid,
        tag="input",
        input_type=input_type,
        label_text=label,
        required=required,
        **kw,
    )


class TestLlmReadyBranches:
    @pytest.mark.asyncio
    async def test_llm_ready_success_and_failure(self) -> None:
        db = AsyncMock()
        uid = uuid.uuid4()
        with patch(
            "utils.llm_context.require_user_llm_context",
            AsyncMock(return_value=(None, MagicMock(), None)),
        ):
            assert await _llm_ready(db, uid) is True
        with patch(
            "utils.llm_context.require_user_llm_context",
            AsyncMock(side_effect=RuntimeError("no ctx")),
        ):
            assert await _llm_ready(db, uid) is False

    def test_server_has_llm_delegates(self) -> None:
        with (
            patch("api.extension_autofill.get_settings", return_value=MagicMock()),
            patch(
                "utils.llm.availability.server_has_llm_credentials",
                return_value=True,
            ) as has_creds,
        ):
            assert _server_has_llm() is True
        has_creds.assert_called_once()


class TestLoadProfileBundle:
    @pytest.mark.asyncio
    async def test_no_profile_row_snapshot_empty_profile(self) -> None:
        user_row = SimpleNamespace(email="a@b.com", full_name="Ann A")
        profile_result = MagicMock()
        profile_result.scalar_one_or_none = MagicMock(return_value=None)
        resume_result = MagicMock()
        resume_result.scalar_one_or_none = MagicMock(return_value=None)
        db = AsyncMock()
        db.execute = AsyncMock(side_effect=[profile_result, resume_result])

        snap, sig = await _load_profile_bundle(db, uuid.uuid4(), user_row)  # type: ignore[arg-type]
        assert snap["profile"] == {}
        assert snap["resume_file"] == {"has_file": False}
        assert sig == ""


class TestSanitizeFormValue:
    def test_empty_value(self) -> None:
        assert _sanitize_form_autofill_value("") == ""
        assert _sanitize_form_autofill_value(None) == ""  # type: ignore[arg-type]


class TestValidateAssignments:
    def test_skips_junk_and_coerces_non_string(self) -> None:
        field = _field("0", "First name")
        out = _validate_assignments(
            [
                "junk",  # type: ignore[list-item]
                {"field_uid": "missing", "value": "x"},
                {"field_uid": "0", "value": 123},
                {"field_uid": "0", "value": "second"},
            ],
            {"0": field},
        )
        assert [a.value for a in out] == ["123", "second"]


class TestMissingRequiredWarnings:
    def test_file_inputs_skipped_and_preview_truncated(self) -> None:
        fields = [
            _field(str(i), f"Field {i}", required=True) for i in range(5)
        ]
        fields.append(
            _field("9", "Resume file", required=True, input_type="file")
        )
        warnings = _missing_required_warnings(fields, [])
        assert len(warnings) == 1
        assert warnings[0].startswith("5 required field(s)")
        assert "(+2 more)" in warnings[0]
        assert "Resume file" not in warnings[0]

    def test_no_missing_returns_empty(self) -> None:
        assert _missing_required_warnings([_field("0", "Name")], []) == []


class TestEndpointUserNotFound:
    @pytest.mark.asyncio
    async def test_autofill_map_unknown_user_404(self, authed_client) -> None:
        from main import app
        from utils.auth import get_current_user_with_complete_profile

        ghost_id = str(uuid.uuid4())

        async def _ghost_user():
            return {
                "id": ghost_id,
                "email": "ghost@example.com",
                "full_name": "Ghost",
                "auth_method": "local",
                "is_admin": False,
                "profile_completed": True,
                "profile_completion_percentage": 100,
                "has_google_linked": False,
                "has_password": True,
            }

        app.dependency_overrides[get_current_user_with_complete_profile] = _ghost_user
        try:
          with patch(
            "utils.llm_context.require_user_llm_context",
            AsyncMock(return_value=(None, MagicMock(user_api_key=None, provider="ollama"), None)),
          ), patch(
            "utils.llm_preferences.load_preferred_model",
            AsyncMock(return_value=None),
          ):
            resp = await authed_client.post(
            f"{BASE}/autofill/map",
            json={
                "page_url": "https://careers.example.com/apply",
                "fields": [
                    {
                        "field_uid": "0",
                        "tag": "input",
                        "input_type": "text",
                        "label_text": "First name",
                    }
                    ],
                },
            )
        finally:
            app.dependency_overrides.pop(get_current_user_with_complete_profile, None)
        assert resp.status_code == 404
