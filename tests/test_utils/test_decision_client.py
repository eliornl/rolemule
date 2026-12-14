"""Unit tests for utils.decision_client (self-hosted /v1/systemone client).

Everything is mocked at the httpx layer — no server, no network.
"""

from types import SimpleNamespace
from typing import Any, Dict, Optional

import pytest

from utils import decision_client
from utils.decision_client import (
    MAX_DECISION_STATE_CHARS,
    decide,
    decision_min_confidence,
    decision_model_mode,
    get_choice,
    get_noul,
)

QUESTIONS: Dict[str, Any] = {
    "employer_type": {
        "type": "choice",
        "instructions": "Which type?",
        "criteria": {"direct": "d"},
    },
    "staffing_posted": {"type": "noul", "instructions": "Staffing?"},
}


def _settings(**overrides: Any) -> SimpleNamespace:
    base: Dict[str, Any] = {
        "decision_model_mode": "active",
        "decision_model_base_url": "http://127.0.0.1:8009/",
        "decision_model_name": "kev-4b",
        "decision_model_api_key": None,
        "decision_model_timeout_seconds": 5.0,
        "decision_model_min_confidence": 0.75,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


@pytest.fixture(autouse=True)
def settings(monkeypatch: pytest.MonkeyPatch) -> Any:
    cfg = _settings()
    monkeypatch.setattr(decision_client, "get_settings", lambda: cfg)
    return cfg


class _FakeResponse:
    def __init__(
        self, status_code: int = 200, payload: Any = None, json_error: bool = False
    ):
        self.status_code = status_code
        self._payload = payload
        self._json_error = json_error

    def json(self) -> Any:
        if self._json_error:
            raise ValueError("not json")
        return self._payload


class _FakeAsyncClient:
    """Records the request and replays a canned response (or raises)."""

    calls: list = []
    response: Optional[_FakeResponse] = None
    error: Optional[Exception] = None

    def __init__(self, **_kwargs: Any):
        pass

    async def __aenter__(self) -> "_FakeAsyncClient":
        return self

    async def __aexit__(self, *_args: Any) -> bool:
        return False

    async def post(self, url: str, json: Any, headers: Any) -> _FakeResponse:
        type(self).calls.append({"url": url, "json": json, "headers": headers})
        if type(self).error is not None:
            raise type(self).error
        assert type(self).response is not None
        return type(self).response


@pytest.fixture
def fake_http(monkeypatch: pytest.MonkeyPatch) -> Any:
    _FakeAsyncClient.calls = []
    _FakeAsyncClient.error = None
    _FakeAsyncClient.response = _FakeResponse(
        payload={
            "answers": {
                "employer_type": {
                    "type": "choice",
                    "choice": "direct",
                    "confidence": 0.9,
                },
                "staffing_posted": {"type": "noul", "noul": 0.1},
            }
        }
    )
    monkeypatch.setattr(decision_client.httpx, "AsyncClient", _FakeAsyncClient)
    return _FakeAsyncClient


# =============================================================================
# Config helpers
# =============================================================================


class TestConfigHelpers:
    def test_mode_normalizes(self, settings: Any) -> None:
        settings.decision_model_mode = " ACTIVE "
        assert decision_model_mode() == "active"

    def test_mode_invalid_falls_back_to_off(self, settings: Any) -> None:
        settings.decision_model_mode = "turbo"
        assert decision_model_mode() == "off"

    def test_mode_missing_falls_back_to_off(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(decision_client, "get_settings", SimpleNamespace)
        assert decision_model_mode() == "off"

    def test_min_confidence_clamped(self, settings: Any) -> None:
        settings.decision_model_min_confidence = 1.7
        assert decision_min_confidence() == 1.0
        settings.decision_model_min_confidence = -0.5
        assert decision_min_confidence() == 0.0

    def test_min_confidence_invalid_uses_default(self, settings: Any) -> None:
        settings.decision_model_min_confidence = "high"
        assert decision_min_confidence() == 0.75


# =============================================================================
# Answer accessors
# =============================================================================


class TestAccessors:
    def test_get_choice_ok(self) -> None:
        answers = {"q": {"choice": "direct", "confidence": 0.9}}
        assert get_choice(answers, "q") == ("direct", 0.9)

    @pytest.mark.parametrize(
        "answer",
        [
            {"choice": "direct", "confidence": True},  # bool is not a probability
            {"choice": "direct", "confidence": 1.5},
            {"choice": "direct", "confidence": -0.1},
            {"choice": "direct"},  # no confidence
            {"choice": "", "confidence": 0.9},
            {"choice": 3, "confidence": 0.9},
            {"confidence": 0.9},
            "not-a-dict",
        ],
    )
    def test_get_choice_rejects_invalid(self, answer: Any) -> None:
        assert get_choice({"q": answer}, "q") is None

    def test_get_choice_missing_question(self) -> None:
        assert get_choice({}, "nope") is None

    def test_get_noul_ok_and_invalid(self) -> None:
        assert get_noul({"q": {"noul": 0}}, "q") == 0.0
        assert get_noul({"q": {"noul": 1}}, "q") == 1.0
        assert get_noul({"q": {"noul": False}}, "q") is None
        assert get_noul({"q": {"noul": 2}}, "q") is None
        assert get_noul({"q": {}}, "q") is None
        assert get_noul({}, "q") is None


# =============================================================================
# decide()
# =============================================================================


class TestDecideGuards:
    @pytest.mark.asyncio
    async def test_off_mode_makes_no_call(self, settings: Any, fake_http: Any) -> None:
        settings.decision_model_mode = "off"
        assert await decide("some state", QUESTIONS) is None
        assert fake_http.calls == []

    @pytest.mark.asyncio
    async def test_missing_base_url_makes_no_call(
        self, settings: Any, fake_http: Any
    ) -> None:
        settings.decision_model_base_url = None
        assert await decide("some state", QUESTIONS) is None
        assert fake_http.calls == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("state", ["", "   ", None, 42])
    async def test_empty_state_rejected(self, fake_http: Any, state: Any) -> None:
        assert await decide(state, QUESTIONS) is None
        assert fake_http.calls == []

    @pytest.mark.asyncio
    async def test_overlong_state_rejected_not_truncated(self, fake_http: Any) -> None:
        assert await decide("x" * (MAX_DECISION_STATE_CHARS + 1), QUESTIONS) is None
        assert fake_http.calls == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "questions",
        [{}, None, {"q": "choice"}, {"q": {"type": "essay"}}, {"": {"type": "noul"}}],
    )
    async def test_malformed_questions_rejected(
        self, fake_http: Any, questions: Any
    ) -> None:
        assert await decide("some state", questions) is None
        assert fake_http.calls == []

    @pytest.mark.asyncio
    async def test_settings_failure_returns_none(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _boom() -> Any:
            raise RuntimeError("bad env")

        monkeypatch.setattr(decision_client, "get_settings", _boom)
        assert await decide("some state", QUESTIONS) is None


class TestDecideCall:
    @pytest.mark.asyncio
    async def test_success_returns_answers_and_sends_contract(
        self, fake_http: Any
    ) -> None:
        answers = await decide("posting text", QUESTIONS)
        assert answers is not None
        assert answers["employer_type"]["choice"] == "direct"
        call = fake_http.calls[0]
        assert call["url"] == "http://127.0.0.1:8009/v1/systemone"
        assert call["json"] == {
            "state": "posting text",
            "model": "kev-4b",
            "questions": QUESTIONS,
        }
        assert "Authorization" not in call["headers"]

    @pytest.mark.asyncio
    async def test_api_key_sent_as_bearer_when_configured(
        self, settings: Any, fake_http: Any
    ) -> None:
        settings.decision_model_api_key = "test-key"
        assert await decide("posting text", QUESTIONS) is not None
        assert fake_http.calls[0]["headers"]["Authorization"] == "Bearer test-key"

    @pytest.mark.asyncio
    async def test_http_error_returns_none(self, fake_http: Any) -> None:
        fake_http.response = _FakeResponse(status_code=500, payload={"error": "boom"})
        assert await decide("posting text", QUESTIONS) is None

    @pytest.mark.asyncio
    async def test_transport_error_returns_none(self, fake_http: Any) -> None:
        fake_http.error = RuntimeError("connection refused")
        assert await decide("posting text", QUESTIONS) is None

    @pytest.mark.asyncio
    async def test_non_json_returns_none(self, fake_http: Any) -> None:
        fake_http.response = _FakeResponse(json_error=True)
        assert await decide("posting text", QUESTIONS) is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [
            None,
            [],
            {},
            {"answers": None},
            {"answers": {}},
            {"answers": {"q": "x"}},
            {"other": {}},
        ],
    )
    async def test_unusable_payload_returns_none(
        self, fake_http: Any, payload: Any
    ) -> None:
        fake_http.response = _FakeResponse(payload=payload)
        assert await decide("posting text", QUESTIONS) is None

    @pytest.mark.asyncio
    async def test_partial_answers_keep_only_valid_entries(
        self, fake_http: Any
    ) -> None:
        fake_http.response = _FakeResponse(
            payload={
                "answers": {
                    "employer_type": {
                        "type": "choice",
                        "choice": "direct",
                        "confidence": 0.9,
                    },
                    "broken": "not-a-dict",
                }
            }
        )
        answers = await decide("posting text", QUESTIONS)
        assert answers is not None
        assert set(answers) == {"employer_type"}


# ---------------------------------------------------------------------------
# Branch coverage: timeout settings + settings-unavailable path
# ---------------------------------------------------------------------------


class TestDecisionClientBranches:
    def test_timeout_seconds_invalid_setting_falls_back(self):
        from unittest.mock import patch

        from utils import decision_client

        with patch.object(
            decision_client,
            "get_settings",
            side_effect=RuntimeError("settings down"),
        ):
            assert (
                decision_client._timeout_seconds()
                == decision_client.DEFAULT_DECISION_TIMEOUT_SECONDS
            )

    def test_timeout_seconds_non_positive_falls_back(self):
        from unittest.mock import MagicMock, patch

        from utils import decision_client

        settings = MagicMock(decision_model_timeout_seconds=0)
        with patch.object(decision_client, "get_settings", return_value=settings):
            assert (
                decision_client._timeout_seconds()
                == decision_client.DEFAULT_DECISION_TIMEOUT_SECONDS
            )

    @pytest.mark.asyncio
    async def test_decide_settings_unavailable_returns_none(self):
        from unittest.mock import patch

        from utils import decision_client

        with (
            patch.object(
                decision_client, "decision_model_mode", return_value="active"
            ),
            patch.object(
                decision_client,
                "get_settings",
                side_effect=RuntimeError("settings down"),
            ),
        ):
            result = await decision_client.decide(
                "some state",
                {"employer_type": {"type": "choice", "criteria": {"direct": "yes"}}},
            )
        assert result is None


def test_get_score_valid() -> None:
    from utils.decision_client import get_score

    answers = {"cv_fit_score": {"score": 7.4, "confidence": 0.9}}
    assert get_score(answers, "cv_fit_score") == (7.4, 0.9)


@pytest.mark.parametrize(
    "answers",
    [
        {},
        {"q": "not-a-dict"},
        {"q": {"score": "7", "confidence": 0.9}},
        {"q": {"score": True, "confidence": 0.9}},
        {"q": {"score": 7.0}},
        {"q": {"score": 7.0, "confidence": 1.5}},
        {"q": {"score": -1.0, "confidence": 0.9}},
        {"q": {"score": float("inf"), "confidence": 0.9}},
    ],
)
def test_get_score_invalid(answers) -> None:
    from utils.decision_client import get_score

    assert get_score(answers, "q") is None
