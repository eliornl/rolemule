"""Unit tests for LLM tiering/cascade, usage counters, retry-after, and payloads.

Targets the new behavior in ``utils.llm.client`` (tier="lite" downgrade when
``llm_efficiency_mode == "cheap"``, lite->quality cascade on validation
failure, per-model usage counters, ``_retry_wait``), ``utils.llm.models``
(``lite_model_for_provider``), ``utils.llm.errors`` (``LLMError.retryable`` /
``retry_after`` / ``parse_retry_after_header``), and ``utils.llm.types``
(``as_generate_result`` token kwargs). Fake providers are injected via the
``LLMClient(provider=...)`` constructor argument or by seeding
``client._providers``, mirroring ``test_llm_client.py``. No network.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import utils.llm.client as client_module
from config.settings import Settings
from utils.llm.client import (
    LLMClient,
    _callable_accepts_kwarg,
    _retry_wait,
    get_llm_usage_stats,
)
from utils.llm.constants import VALID_LLM_PROVIDERS
from utils.llm.errors import LLMError, parse_retry_after_header
from utils.llm.models import (
    LITE_MODEL_FOR_PROVIDER,
    lite_model_for_provider,
    valid_models_for_provider,
)
from utils.llm.types import as_generate_result

LITE_MODEL = "gemini-3.5-flash-lite"
QUALITY_MODEL = "quality-x"


# ---------------------------------------------------------------------------
# Fake providers
# ---------------------------------------------------------------------------


class FakeProvider:
    """Recording fake with an explicit ``json_mode`` parameter."""

    name: str = "gemini"

    def __init__(self, responses: Optional[List[Any]] = None) -> None:
        self.calls: List[Dict[str, Any]] = []
        self.stream_calls: List[Dict[str, Any]] = []
        self._queue: List[Any] = list(responses or [])

    def _default_result(self, model: Optional[str]) -> Dict[str, Any]:
        return {
            "response": f"resp-for-{model}",
            "done": True,
            "model": model,
            "input_tokens": 10,
            "output_tokens": 5,
            "total_tokens": 15,
            "cached_tokens": 2,
        }

    async def generate(
        self,
        prompt: str,
        *,
        model: Optional[str] = None,
        system: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: int = 16000,
        user_api_key: Optional[str] = None,
        use_google_search_grounding: bool = False,
        json_mode: bool = False,
    ) -> Dict[str, Any]:
        self.calls.append(
            {
                "prompt": prompt,
                "model": model,
                "system": system,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "user_api_key": user_api_key,
                "use_google_search_grounding": use_google_search_grounding,
                "json_mode": json_mode,
            }
        )
        if self._queue:
            item = self._queue.pop(0)
            if isinstance(item, BaseException):
                raise item
            return dict(item)
        return self._default_result(model)

    async def generate_stream(
        self,
        prompt: str,
        *,
        model: Optional[str] = None,
        system: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: int = 16000,
        user_api_key: Optional[str] = None,
        use_google_search_grounding: bool = False,
        json_mode: bool = False,
    ):
        self.stream_calls.append(
            {
                "prompt": prompt,
                "model": model,
                "system": system,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "user_api_key": user_api_key,
                "use_google_search_grounding": use_google_search_grounding,
                "json_mode": json_mode,
            }
        )
        yield "a"
        yield "b"

    async def health_check(self) -> bool:
        return True


class StrictProvider(FakeProvider):
    """Fake whose ``generate`` has no ``json_mode`` parameter (and no **kwargs)."""

    async def generate(  # type: ignore[override]
        self,
        prompt: str,
        *,
        model: Optional[str] = None,
        system: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: int = 16000,
        user_api_key: Optional[str] = None,
        use_google_search_grounding: bool = False,
    ) -> Dict[str, Any]:
        self.calls.append(
            {"prompt": prompt, "model": model, "system": system, "temperature": temperature}
        )
        if self._queue:
            item = self._queue.pop(0)
            if isinstance(item, BaseException):
                raise item
            return dict(item)
        return self._default_result(model)


class KwargsProvider(FakeProvider):
    """Fake accepting ``**kwargs`` only — json_mode must be threaded through."""

    async def generate(self, prompt: str, **kwargs: Any) -> Dict[str, Any]:  # type: ignore[override]
        self.calls.append({"prompt": prompt, **kwargs})
        if self._queue:
            item = self._queue.pop(0)
            if isinstance(item, BaseException):
                raise item
            return dict(item)
        return self._default_result(kwargs.get("model"))


class StrictStreamProvider(FakeProvider):
    """Fake whose ``generate_stream`` has no ``json_mode`` parameter."""

    async def generate_stream(  # type: ignore[override]
        self,
        prompt: str,
        *,
        model: Optional[str] = None,
        system: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: int = 16000,
        user_api_key: Optional[str] = None,
        use_google_search_grounding: bool = False,
    ):
        self.stream_calls.append({"prompt": prompt, "model": model})
        yield "x"
        yield "y"


class BrokenNameProvider(FakeProvider):
    """Provider whose ``name`` property raises (resolved-name fallback)."""

    @property
    def name(self) -> str:  # type: ignore[override]
        raise RuntimeError("name unavailable")


def _make_client(fake: FakeProvider, monkeypatch: pytest.MonkeyPatch, mode: str = "cheap"):
    """Build an LLMClient around ``fake`` with a stubbed settings object.

    The returned settings stub is live: mutating its ``llm_efficiency_mode``
    between calls changes what ``_efficiency_enabled()`` sees.
    """
    settings = MagicMock(llm_provider="gemini", llm_efficiency_mode=mode)
    monkeypatch.setattr(client_module, "get_settings", lambda: settings)
    return LLMClient(provider=fake), settings  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 1. lite_model_for_provider / settings default
# ---------------------------------------------------------------------------

_EXPECTED_LITE = {
    "gemini": "gemini-3.5-flash-lite",
    "openai": "gpt-6-luna",
    "anthropic": "claude-haiku-5-5",
    "deepseek": "deepseek-flash",
    "glm": "glm-5.3-flash",
    "meta": "muse-spark-1.3",
    "kimi": "kimi-k3.1-pro",
    "huggingface": "deepseek-ai/DeepSeek-V4.1-Flash",
}


class TestLiteModelForProvider:
    @pytest.mark.parametrize("provider,expected", sorted(_EXPECTED_LITE.items()))
    def test_every_provider_returns_mapped_model(self, provider, expected):
        assert lite_model_for_provider(provider) == expected
        assert LITE_MODEL_FOR_PROVIDER[provider] == expected

    def test_lite_map_covers_all_providers_except_ollama_and_custom(self):
        # Ollama and custom providers intentionally have no fixed lite model.
        # Their available models depend on the user's deployment.
        assert set(LITE_MODEL_FOR_PROVIDER) == set(VALID_LLM_PROVIDERS) - {
            "ollama",
            "custom",
        }

    def test_custom_provider_has_no_fixed_lite_model(self):
        assert lite_model_for_provider("custom") is None

    def test_lite_models_are_in_each_providers_allowlist(self):
        for provider, model in _EXPECTED_LITE.items():
            assert model in valid_models_for_provider(provider), provider

    @pytest.mark.parametrize("provider", ["unknown", "", None, 123, 4.5, object()])
    def test_unknown_or_invalid_provider_returns_none(self, provider):
        assert lite_model_for_provider(provider) is None  # type: ignore[arg-type]

    @pytest.mark.parametrize("provider", ["GEMINI", " Gemini ", "OPENAI", "DeepSeek"])
    def test_lookup_is_case_and_whitespace_insensitive(self, provider):
        assert lite_model_for_provider(provider) == _EXPECTED_LITE[provider.strip().lower()]


def test_settings_efficiency_mode_defaults_to_cheap():
    field = Settings.model_fields["llm_efficiency_mode"]
    assert field.default == "cheap"


# ---------------------------------------------------------------------------
# 2. Tier downgrade
# ---------------------------------------------------------------------------


class TestTierDowngrade:
    @pytest.mark.asyncio
    async def test_lite_tier_downgrades_in_cheap_mode(self, monkeypatch):
        fake = FakeProvider()
        client, _settings = _make_client(fake, monkeypatch, mode="cheap")
        result = await client.generate(
            prompt="p", model=QUALITY_MODEL, provider="gemini", tier="lite"
        )
        assert [c["model"] for c in fake.calls] == [LITE_MODEL]
        assert result["model"] == LITE_MODEL

    @pytest.mark.asyncio
    async def test_lite_tier_keeps_model_when_mode_off(self, monkeypatch):
        fake = FakeProvider()
        client, _settings = _make_client(fake, monkeypatch, mode="off")
        await client.generate(
            prompt="p", model=QUALITY_MODEL, provider="gemini", tier="lite"
        )
        assert [c["model"] for c in fake.calls] == [QUALITY_MODEL]

    @pytest.mark.asyncio
    async def test_no_tier_keeps_model_even_in_cheap_mode(self, monkeypatch):
        fake = FakeProvider()
        client, _settings = _make_client(fake, monkeypatch, mode="cheap")
        await client.generate(prompt="p", model=QUALITY_MODEL, provider="gemini")
        assert [c["model"] for c in fake.calls] == [QUALITY_MODEL]

    @pytest.mark.asyncio
    async def test_non_lite_tier_keeps_model(self, monkeypatch):
        fake = FakeProvider()
        client, _settings = _make_client(fake, monkeypatch, mode="cheap")
        await client.generate(
            prompt="p", model=QUALITY_MODEL, provider="gemini", tier="quality"
        )
        assert [c["model"] for c in fake.calls] == [QUALITY_MODEL]

    @pytest.mark.asyncio
    async def test_lite_tier_without_model_uses_lite_model(self, monkeypatch):
        fake = FakeProvider()
        client, _settings = _make_client(fake, monkeypatch, mode="cheap")
        await client.generate(prompt="p", provider="gemini", tier="lite")
        assert [c["model"] for c in fake.calls] == [LITE_MODEL]

    @pytest.mark.asyncio
    async def test_lite_tier_uses_default_provider_name(self, monkeypatch):
        fake = FakeProvider()  # name == "gemini"
        client, _settings = _make_client(fake, monkeypatch, mode="cheap")
        await client.generate(prompt="p", model=QUALITY_MODEL, tier="lite")
        assert [c["model"] for c in fake.calls] == [LITE_MODEL]

    @pytest.mark.asyncio
    async def test_lite_tier_via_seeded_provider_entry(self, monkeypatch):
        default_fake = FakeProvider()
        client, _settings = _make_client(default_fake, monkeypatch, mode="cheap")
        openai_fake = FakeProvider(responses=None)
        client._providers["openai"] = openai_fake
        await client.generate(
            prompt="p", model="quality-x", provider="openai", tier="lite"
        )
        assert [c["model"] for c in openai_fake.calls] == ["gpt-6-luna"]
        assert default_fake.calls == []
        stats = client.get_usage_stats()
        assert "openai:gpt-6-luna" in stats["by_model"]

    def test_efficiency_enabled_only_exactly_cheap(self, monkeypatch):
        fake = FakeProvider()
        client, settings = _make_client(fake, monkeypatch, mode="cheap")
        assert client._efficiency_enabled() is True
        for mode in ("off", "CHEAP", "Cheap", "", None):
            settings.llm_efficiency_mode = mode
            assert client._efficiency_enabled() is False, mode

    @pytest.mark.asyncio
    async def test_efficiency_disabled_when_settings_raises(self, monkeypatch):
        fake = FakeProvider()
        client, _settings = _make_client(fake, monkeypatch, mode="cheap")
        monkeypatch.setattr(
            client_module, "get_settings", MagicMock(side_effect=RuntimeError("boom"))
        )
        assert client._efficiency_enabled() is False
        await client.generate(
            prompt="p", model=QUALITY_MODEL, provider="gemini", tier="lite"
        )
        assert [c["model"] for c in fake.calls] == [QUALITY_MODEL]

    @pytest.mark.asyncio
    async def test_resolved_provider_name_falls_back_to_unknown(self, monkeypatch):
        fake = FakeProvider()
        client, _settings = _make_client(fake, monkeypatch, mode="cheap")
        broken = BrokenNameProvider()
        client._provider = broken  # type: ignore[assignment]
        assert client._resolved_provider_name(None) == "unknown"
        assert client._resolved_provider_name("gemini") == "gemini"
        result = await client.generate(prompt="p", model=QUALITY_MODEL, tier="lite")
        # Unknown provider has no lite model -> quality model is kept.
        assert [c["model"] for c in broken.calls] == [QUALITY_MODEL]
        assert result["response"] == f"resp-for-{QUALITY_MODEL}"
        assert f"unknown:{QUALITY_MODEL}" in client.get_usage_stats()["by_model"]


# ---------------------------------------------------------------------------
# 3. Cascade
# ---------------------------------------------------------------------------


def _lite_bad_then_quality_ok() -> List[Dict[str, Any]]:
    return [
        {
            "response": "garbage",
            "done": True,
            "model": LITE_MODEL,
            "input_tokens": 10,
            "output_tokens": 5,
            "total_tokens": 15,
        },
        {
            "response": "OK done",
            "done": True,
            "model": QUALITY_MODEL,
            "input_tokens": 20,
            "output_tokens": 7,
            "total_tokens": 27,
        },
    ]


class TestCascade:
    @pytest.mark.asyncio
    async def test_failed_validation_cascades_to_quality_model(self, monkeypatch):
        fake = FakeProvider(responses=_lite_bad_then_quality_ok())
        client, _s = _make_client(fake, monkeypatch, mode="cheap")
        result = await client.generate(
            prompt="p",
            model=QUALITY_MODEL,
            provider="gemini",
            tier="lite",
            validate=lambda t: t.startswith("OK"),
        )
        assert result["response"] == "OK done"
        assert [c["model"] for c in fake.calls] == [LITE_MODEL, QUALITY_MODEL]
        stats = client.get_usage_stats()
        assert stats["total_calls"] == 2
        assert stats["by_model"][f"gemini:{LITE_MODEL}"]["calls"] == 1
        assert stats["by_model"][f"gemini:{QUALITY_MODEL}"]["calls"] == 1

    @pytest.mark.asyncio
    async def test_passing_validation_on_lite_does_not_cascade(self, monkeypatch):
        fake = FakeProvider(
            responses=[{"response": "OK lite", "done": True, "model": LITE_MODEL}]
        )
        client, _s = _make_client(fake, monkeypatch, mode="cheap")
        result = await client.generate(
            prompt="p",
            model=QUALITY_MODEL,
            provider="gemini",
            tier="lite",
            validate=lambda t: t.startswith("OK"),
        )
        assert result["response"] == "OK lite"
        assert len(fake.calls) == 1

    @pytest.mark.asyncio
    async def test_validator_exception_is_treated_as_pass(self, monkeypatch):
        fake = FakeProvider(
            responses=[{"response": "whatever", "done": True, "model": LITE_MODEL}]
        )
        client, _s = _make_client(fake, monkeypatch, mode="cheap")

        def broken_validator(_text: str) -> bool:
            raise RuntimeError("validator bug")

        result = await client.generate(
            prompt="p",
            model=QUALITY_MODEL,
            provider="gemini",
            tier="lite",
            validate=broken_validator,
        )
        assert result["response"] == "whatever"
        assert len(fake.calls) == 1

    @pytest.mark.asyncio
    async def test_no_cascade_when_efficiency_off(self, monkeypatch):
        # Mode off => effective model == quality model, so a validation
        # failure is returned as-is with no second call.
        fake = FakeProvider(
            responses=[
                {"response": "garbage", "done": True, "model": QUALITY_MODEL}
            ]
        )
        client, _s = _make_client(fake, monkeypatch, mode="off")
        result = await client.generate(
            prompt="p",
            model=QUALITY_MODEL,
            provider="gemini",
            tier="lite",
            validate=lambda t: t.startswith("OK"),
        )
        assert result["response"] == "garbage"
        assert [c["model"] for c in fake.calls] == [QUALITY_MODEL]

    @pytest.mark.asyncio
    async def test_no_cascade_without_validator(self, monkeypatch):
        fake = FakeProvider(
            responses=[{"response": "garbage", "done": True, "model": LITE_MODEL}]
        )
        client, _s = _make_client(fake, monkeypatch, mode="cheap")
        result = await client.generate(
            prompt="p", model=QUALITY_MODEL, provider="gemini", tier="lite"
        )
        assert result["response"] == "garbage"
        assert len(fake.calls) == 1

    @pytest.mark.asyncio
    async def test_cascade_failure_keeps_first_result(self, monkeypatch):
        responses: List[Any] = [
            {"response": "garbage", "done": True, "model": LITE_MODEL},
            LLMError("bad key", status_code=401, provider="gemini"),
        ]
        fake = FakeProvider(responses=responses)
        client, _s = _make_client(fake, monkeypatch, mode="cheap")
        result = await client.generate(
            prompt="p",
            model=QUALITY_MODEL,
            provider="gemini",
            tier="lite",
            validate=lambda t: t.startswith("OK"),
        )
        assert result["response"] == "garbage"
        assert [c["model"] for c in fake.calls] == [LITE_MODEL, QUALITY_MODEL]
        # Only the first (successful) call is counted.
        assert client.get_usage_stats()["total_calls"] == 1


class TestPrimaryLiteFallback:
    """Primary→lite fallback: a retryable failure on the caller's model
    (after tenacity retries) retries once on the provider lite model
    instead of failing the feature (e.g. Gemini 503 demand spikes)."""

    @pytest.fixture(autouse=True)
    def _fast_retry(self, monkeypatch):
        async def _no_sleep(*_args: Any, **_kwargs: Any) -> None:
            return None

        monkeypatch.setattr(asyncio, "sleep", _no_sleep)

    @pytest.mark.asyncio
    async def test_retryable_primary_failure_falls_back_to_lite(self, monkeypatch):
        responses: List[Any] = [
            LLMError("demand spike", status_code=503, provider="gemini"),
            LLMError("demand spike", status_code=503, provider="gemini"),
            LLMError("demand spike", status_code=503, provider="gemini"),
            {"response": "lite ok", "done": True, "model": LITE_MODEL},
        ]
        fake = FakeProvider(responses=responses)
        client, _s = _make_client(fake, monkeypatch, mode="cheap")
        result = await client.generate(
            prompt="p", model=QUALITY_MODEL, provider="gemini"
        )
        assert result["response"] == "lite ok"
        assert [c["model"] for c in fake.calls] == [
            QUALITY_MODEL,
            QUALITY_MODEL,
            QUALITY_MODEL,
            LITE_MODEL,
        ]
        stats = client.get_usage_stats()
        assert stats["total_calls"] == 1
        assert stats["by_model"][f"gemini:{LITE_MODEL}"]["calls"] == 1

    @pytest.mark.asyncio
    async def test_non_retryable_primary_failure_does_not_fall_back(self, monkeypatch):
        fake = FakeProvider(
            responses=[LLMError("bad key", status_code=401, provider="gemini")]
        )
        client, _s = _make_client(fake, monkeypatch, mode="cheap")
        with pytest.raises(LLMError) as excinfo:
            await client.generate(
                prompt="p", model=QUALITY_MODEL, provider="gemini"
            )
        assert excinfo.value.status_code == 401
        assert [c["model"] for c in fake.calls] == [QUALITY_MODEL]

    @pytest.mark.asyncio
    async def test_lite_tier_failure_has_no_further_fallback(self, monkeypatch):
        responses: List[Any] = [
            LLMError("demand spike", status_code=503, provider="gemini"),
            LLMError("demand spike", status_code=503, provider="gemini"),
            LLMError("demand spike", status_code=503, provider="gemini"),
        ]
        fake = FakeProvider(responses=responses)
        client, _s = _make_client(fake, monkeypatch, mode="cheap")
        with pytest.raises(LLMError) as excinfo:
            await client.generate(
                prompt="p", model=QUALITY_MODEL, provider="gemini", tier="lite"
            )
        assert excinfo.value.status_code == 503
        assert [c["model"] for c in fake.calls] == [LITE_MODEL] * 3

    @pytest.mark.asyncio
    async def test_fallback_failure_reraises_primary_error(self, monkeypatch):
        responses: List[Any] = [
            LLMError("primary down", status_code=503, provider="gemini"),
            LLMError("primary down", status_code=503, provider="gemini"),
            LLMError("primary down", status_code=503, provider="gemini"),
            LLMError("lite down", status_code=500, provider="gemini"),
            LLMError("lite down", status_code=500, provider="gemini"),
            LLMError("lite down", status_code=500, provider="gemini"),
        ]
        fake = FakeProvider(responses=responses)
        client, _s = _make_client(fake, monkeypatch, mode="cheap")
        with pytest.raises(LLMError, match="primary down"):
            await client.generate(
                prompt="p", model=QUALITY_MODEL, provider="gemini"
            )
        assert len(fake.calls) == 6


# ---------------------------------------------------------------------------
# 4. Usage counters
# ---------------------------------------------------------------------------


class TestUsageCounters:
    @pytest.mark.asyncio
    async def test_calls_and_tokens_accumulate_per_model(self, monkeypatch):
        fake = FakeProvider()
        client, _s = _make_client(fake, monkeypatch, mode="cheap")
        await client.generate(prompt="p1", model=QUALITY_MODEL, provider="gemini")
        await client.generate(prompt="p2", model=QUALITY_MODEL, provider="gemini")
        await client.generate(
            prompt="p3", model=QUALITY_MODEL, provider="gemini", tier="lite"
        )
        stats = client.get_usage_stats()
        assert stats["total_calls"] == 3
        assert stats["total_input_tokens"] == 30
        assert stats["total_output_tokens"] == 15
        quality = stats["by_model"][f"gemini:{QUALITY_MODEL}"]
        assert quality["calls"] == 2
        assert quality["input_tokens"] == 20
        assert quality["output_tokens"] == 10
        assert quality["total_tokens"] == 30
        assert quality["cached_tokens"] == 4
        lite = stats["by_model"][f"gemini:{LITE_MODEL}"]
        assert lite["calls"] == 1
        assert lite["input_tokens"] == 10

    def test_get_usage_stats_snapshot_is_a_copy(self, monkeypatch):
        fake = FakeProvider()
        client, _s = _make_client(fake, monkeypatch)
        client._record_usage(
            "gemini", "m", {"input_tokens": 3, "output_tokens": 4}
        )
        stats = client.get_usage_stats()
        stats["by_model"]["gemini:m"]["calls"] = 999
        assert client.usage_counters["gemini:m"]["calls"] == 1

    def test_record_usage_ignores_bool_and_non_int_tokens(self, monkeypatch):
        fake = FakeProvider()
        client, _s = _make_client(fake, monkeypatch)
        client._record_usage(
            "gemini",
            "m",
            {
                "input_tokens": True,  # bool is not a token count
                "output_tokens": 7,
                "total_tokens": "9",
                "cached_tokens": None,
            },
        )
        entry = client.usage_counters["gemini:m"]
        assert entry == {
            "calls": 1,
            "input_tokens": 0,
            "output_tokens": 7,
            "total_tokens": 0,
            "cached_tokens": 0,
        }

    def test_record_usage_non_dict_result_counts_call_only(self, monkeypatch):
        fake = FakeProvider()
        client, _s = _make_client(fake, monkeypatch)
        client._record_usage("gemini", "m", "plain text")
        assert client.usage_counters["gemini:m"]["calls"] == 1
        assert client.usage_counters["gemini:m"]["input_tokens"] == 0

    def test_record_usage_recreates_missing_counters(self, monkeypatch):
        fake = FakeProvider()
        client, _s = _make_client(fake, monkeypatch)
        del client.usage_counters
        client._record_usage("gemini", "m", {"input_tokens": 1})
        assert client.usage_counters["gemini:m"]["input_tokens"] == 1

    def test_get_usage_stats_empty_when_counters_missing(self, monkeypatch):
        fake = FakeProvider()
        client, _s = _make_client(fake, monkeypatch)
        client.usage_counters = None  # type: ignore[assignment]
        assert client.get_usage_stats() == {
            "by_model": {},
            "total_calls": 0,
            "total_input_tokens": 0,
            "total_output_tokens": 0,
            "total_cached_tokens": 0,
            "total_tokens": 0,
        }

    @pytest.mark.asyncio
    async def test_module_level_usage_stats_delegates_to_singleton(self, monkeypatch):
        fake = FakeProvider()
        client, _s = _make_client(fake, monkeypatch)
        await client.generate(prompt="p", model=QUALITY_MODEL, provider="gemini")
        monkeypatch.setattr(client_module, "_llm_client", client)
        stats = get_llm_usage_stats()
        assert stats == client.get_usage_stats()
        assert stats["total_calls"] == 1
        assert stats["by_model"][f"gemini:{QUALITY_MODEL}"]["input_tokens"] == 10

    def test_module_level_usage_stats_empty_without_singleton(self, monkeypatch):
        monkeypatch.setattr(client_module, "_llm_client", None)
        assert get_llm_usage_stats() == {
            "by_model": {},
            "total_calls": 0,
            "total_input_tokens": 0,
            "total_output_tokens": 0,
            "total_cached_tokens": 0,
            "total_tokens": 0,
        }


# ---------------------------------------------------------------------------
# 5. _retry_wait / _callable_accepts_kwarg
# ---------------------------------------------------------------------------


def _retry_state(attempt_number, exc=None, *, outcome_raises=False):
    if outcome_raises:
        def _raise():
            raise RuntimeError("no outcome")

        outcome = SimpleNamespace(exception=_raise)
    else:
        outcome = SimpleNamespace(exception=lambda: exc)
    return SimpleNamespace(attempt_number=attempt_number, outcome=outcome)


class TestRetryWait:
    def test_retry_after_honored(self):
        exc = LLMError("x", status_code=429, retry_after=30)
        assert _retry_wait(_retry_state(1, exc)) == 30

    def test_exponential_backoff_without_retry_after(self):
        exc = LLMError("x", status_code=503)
        assert _retry_wait(_retry_state(1, exc)) == 2
        assert _retry_wait(_retry_state(2, exc)) == 4
        assert _retry_wait(_retry_state(3, exc)) == 8

    def test_backoff_capped_at_10(self):
        assert _retry_wait(_retry_state(10, LLMError("x", status_code=500))) == 10
        assert _retry_wait(_retry_state(4, None)) == 10

    def test_retry_after_capped_at_60(self):
        exc = LLMError("x", status_code=429, retry_after=120)
        assert _retry_wait(_retry_state(1, exc)) == 60

    def test_retry_after_below_base_uses_base(self):
        exc = LLMError("x", status_code=429, retry_after=1)
        assert _retry_wait(_retry_state(3, exc)) == 8

    @pytest.mark.parametrize("attempt", [None, 0])
    def test_missing_attempt_number_defaults_to_first_retry(self, attempt):
        assert _retry_wait(_retry_state(attempt, LLMError("x", status_code=500))) == 2

    def test_no_outcome_uses_base(self):
        assert _retry_wait(SimpleNamespace(attempt_number=2, outcome=None)) == 4
        assert _retry_wait(SimpleNamespace(attempt_number=1)) == 2

    def test_outcome_exception_raising_uses_base(self):
        assert _retry_wait(_retry_state(2, outcome_raises=True)) == 4

    def test_non_llm_error_outcome_uses_base(self):
        assert _retry_wait(_retry_state(2, ValueError("nope"))) == 4


class TestCallableAcceptsKwarg:
    def test_explicit_parameter(self):
        assert _callable_accepts_kwarg(FakeProvider().generate, "json_mode") is True

    def test_var_keyword_accepts(self):
        assert _callable_accepts_kwarg(KwargsProvider().generate, "json_mode") is True

    def test_missing_parameter_without_var_keyword(self):
        assert _callable_accepts_kwarg(StrictProvider().generate, "json_mode") is False

    def test_uninspectable_callable_returns_false(self):
        assert _callable_accepts_kwarg(object(), "json_mode") is False

        class BadSignature:
            __signature__ = "nope"  # type: ignore[assignment]

            def __call__(self):  # pragma: no cover - never called
                pass

        assert _callable_accepts_kwarg(BadSignature(), "json_mode") is False


# ---------------------------------------------------------------------------
# 6. LLMError retryable classification + parse_retry_after_header
# ---------------------------------------------------------------------------


class _FakeEOFError(Exception):
    pass


class TestLLMErrorRetryable:
    @pytest.mark.parametrize(
        "original",
        [
            ConnectionError("down"),
            TimeoutError("slow"),
            ConnectionResetError("reset"),
            _FakeEOFError("eof"),
        ],
    )
    def test_transient_originals_are_retryable_without_status(self, original):
        assert LLMError("x", original_error=original).retryable is True

    @pytest.mark.parametrize(
        "original", [None, ValueError("bad input"), RuntimeError("boom"), OSError("io")]
    )
    def test_non_transient_originals_are_not_retryable_without_status(self, original):
        assert LLMError("x", original_error=original).retryable is False

    @pytest.mark.parametrize("status", [408, 429, 500, 502, 503])
    def test_transient_statuses_are_retryable(self, status):
        assert LLMError("x", status_code=status).retryable is True

    @pytest.mark.parametrize("status", [400, 401, 402, 403, 404, 422])
    def test_client_error_statuses_are_not_retryable(self, status):
        assert LLMError("x", status_code=status).retryable is False

    def test_status_takes_precedence_over_transient_original(self):
        err = LLMError("x", status_code=401, original_error=ConnectionError("down"))
        assert err.retryable is False

    def test_retry_after_stored_and_in_repr(self):
        err = LLMError("x", status_code=429, retry_after=30.0)
        assert err.retry_after == 30.0
        assert "retry_after=30.0" in repr(err)
        assert LLMError("x").retry_after is None
        assert "retry_after" not in repr(LLMError("x", status_code=500))


class TestParseRetryAfterHeader:
    @pytest.mark.parametrize(
        "headers,expected",
        [
            ({"retry-after": "30"}, 30.0),
            ({"retry-after": 45}, 45.0),
            ({"retry-after": 12.5}, 12.5),
            ({"retry-after": " 15 "}, 15.0),
            ({"retry-after": "0"}, 0.0),
        ],
    )
    def test_numeric_values_parse_to_float(self, headers, expected):
        result = parse_retry_after_header(headers)
        assert result == expected
        assert isinstance(result, float)

    @pytest.mark.parametrize(
        "headers",
        [
            None,
            {},
            {"retry-after": None},
            {"retry-after": "soon"},
            {"retry-after": "Wed, 21 Oct 2015 07:28:00 GMT"},  # HTTP-date form
            {"retry-after": True},
            "30",  # a bare string is not a headers mapping
        ],
    )
    def test_unusable_values_return_none(self, headers):
        assert parse_retry_after_header(headers) is None

    def test_mock_and_broken_headers_return_none(self):
        assert parse_retry_after_header({"retry-after": MagicMock()}) is None

        class BadHeaders:
            def get(self, _key):
                raise RuntimeError("broken")

        assert parse_retry_after_header(BadHeaders()) is None


# ---------------------------------------------------------------------------
# 7. as_generate_result token kwargs
# ---------------------------------------------------------------------------


class TestAsGenerateResult:
    def test_without_token_kwargs_keys_absent(self):
        result = as_generate_result(response="hi")
        assert result == {"response": "hi", "done": True}
        for key in ("input_tokens", "output_tokens", "total_tokens", "cached_tokens"):
            assert key not in result

    def test_with_token_kwargs_keys_present(self):
        result = as_generate_result(
            response="hi",
            model="m",
            input_tokens=11,
            output_tokens=7,
            total_tokens=18,
            cached_tokens=3,
        )
        assert result["input_tokens"] == 11
        assert result["output_tokens"] == 7
        assert result["total_tokens"] == 18
        assert result["cached_tokens"] == 3
        assert result["model"] == "m"
        assert result["response"] == "hi"
        assert result["done"] is True

    def test_zero_token_kwargs_are_present(self):
        result = as_generate_result(response="hi", input_tokens=0, output_tokens=0)
        assert result["input_tokens"] == 0
        assert result["output_tokens"] == 0
        assert "total_tokens" not in result

    def test_done_filtered_and_from_cache_flags(self):
        result = as_generate_result(
            response="blocked", done=False, filtered=True, from_cache=True
        )
        assert result["done"] is False
        assert result["filtered"] is True
        assert result["from_cache"] is True


# ---------------------------------------------------------------------------
# 8. json_mode gating (+ streaming tier)
# ---------------------------------------------------------------------------


class TestJsonModeGating:
    @pytest.mark.asyncio
    async def test_strict_provider_without_json_mode_does_not_type_error(self, monkeypatch):
        fake = StrictProvider()
        client, _s = _make_client(fake, monkeypatch)
        result = await client.generate(
            prompt="p", model=QUALITY_MODEL, provider="gemini", json_mode=True
        )
        assert result["response"] == f"resp-for-{QUALITY_MODEL}"
        assert "json_mode" not in fake.calls[0]

    @pytest.mark.asyncio
    async def test_explicit_json_mode_provider_records_true(self, monkeypatch):
        fake = FakeProvider()
        client, _s = _make_client(fake, monkeypatch)
        await client.generate(
            prompt="p", model=QUALITY_MODEL, provider="gemini", json_mode=True
        )
        assert fake.calls[0]["json_mode"] is True
        await client.generate(prompt="p", model=QUALITY_MODEL, provider="gemini")
        assert fake.calls[1]["json_mode"] is False

    @pytest.mark.asyncio
    async def test_kwargs_provider_receives_json_mode(self, monkeypatch):
        fake = KwargsProvider()
        client, _s = _make_client(fake, monkeypatch)
        await client.generate(
            prompt="p", model=QUALITY_MODEL, provider="gemini", json_mode=True
        )
        assert fake.calls[0]["json_mode"] is True

    @pytest.mark.asyncio
    async def test_stream_tier_lite_downgrades_and_threads_json_mode(self, monkeypatch):
        fake = FakeProvider()
        client, _s = _make_client(fake, monkeypatch, mode="cheap")
        chunks = [
            chunk
            async for chunk in client.generate_stream(
                prompt="p",
                model=QUALITY_MODEL,
                provider="gemini",
                tier="lite",
                json_mode=True,
            )
        ]
        assert chunks == ["a", "b"]
        assert fake.stream_calls[0]["model"] == LITE_MODEL
        assert fake.stream_calls[0]["json_mode"] is True

    @pytest.mark.asyncio
    async def test_stream_strict_provider_without_json_mode(self, monkeypatch):
        fake = StrictStreamProvider()
        client, _s = _make_client(fake, monkeypatch, mode="cheap")
        chunks = [
            chunk
            async for chunk in client.generate_stream(
                prompt="p",
                model=QUALITY_MODEL,
                provider="gemini",
                tier="lite",
                json_mode=True,
            )
        ]
        assert chunks == ["x", "y"]
        assert fake.stream_calls[0]["model"] == LITE_MODEL

    @pytest.mark.asyncio
    async def test_stream_tier_keeps_model_when_mode_off(self, monkeypatch):
        fake = FakeProvider()
        client, _s = _make_client(fake, monkeypatch, mode="off")
        chunks = [
            chunk
            async for chunk in client.generate_stream(
                prompt="p", model=QUALITY_MODEL, provider="gemini", tier="lite"
            )
        ]
        assert chunks == ["a", "b"]
        assert fake.stream_calls[0]["model"] == QUALITY_MODEL


# ---------------------------------------------------------------------------
# Cache kwargs (effective lite model is part of the cache key)
# ---------------------------------------------------------------------------


class TestCacheKwargs:
    @pytest.mark.asyncio
    async def test_cache_hit_uses_lite_model_and_skips_provider(self, monkeypatch):
        fake = FakeProvider()
        client, _s = _make_client(fake, monkeypatch, mode="cheap")
        cached = {"response": "cached", "model": LITE_MODEL}
        with patch(
            "utils.cache.get_cached_llm_response", AsyncMock(return_value=cached)
        ) as lookup:
            result = await client.generate(
                prompt="p",
                system="s",
                model=QUALITY_MODEL,
                provider="gemini",
                tier="lite",
                use_cache=True,
                user_id="u-1",
            )
        assert result["from_cache"] is True
        assert fake.calls == []
        kwargs = lookup.call_args.kwargs
        assert kwargs["provider"] == "gemini"
        assert kwargs["model"] == LITE_MODEL
        assert kwargs["use_grounding"] is False

    @pytest.mark.asyncio
    async def test_cache_store_uses_lite_model(self, monkeypatch):
        fake = FakeProvider()
        client, _s = _make_client(fake, monkeypatch, mode="cheap")
        with patch(
            "utils.cache.get_cached_llm_response", AsyncMock(return_value=None)
        ), patch("utils.cache.cache_llm_response", AsyncMock()) as store:
            result = await client.generate(
                prompt="p",
                model=QUALITY_MODEL,
                provider="gemini",
                tier="lite",
                use_cache=True,
                user_id="u-1",
            )
        assert result["model"] == LITE_MODEL
        assert store.await_count == 1
        assert store.call_args.kwargs["provider"] == "gemini"
        assert store.call_args.kwargs["model"] == LITE_MODEL

    @pytest.mark.asyncio
    async def test_cache_lookup_failure_proceeds_to_provider(self, monkeypatch):
        fake = FakeProvider()
        client, _s = _make_client(fake, monkeypatch, mode="cheap")
        with patch(
            "utils.cache.get_cached_llm_response",
            AsyncMock(side_effect=RuntimeError("cache down")),
        ):
            result = await client.generate(
                prompt="p",
                model=QUALITY_MODEL,
                provider="gemini",
                tier="lite",
                use_cache=True,
            )
        assert result["model"] == LITE_MODEL
        assert len(fake.calls) == 1

    @pytest.mark.asyncio
    async def test_cache_store_failure_still_returns_result(self, monkeypatch):
        fake = FakeProvider()
        client, _s = _make_client(fake, monkeypatch, mode="cheap")
        with patch(
            "utils.cache.get_cached_llm_response", AsyncMock(return_value=None)
        ), patch(
            "utils.cache.cache_llm_response",
            AsyncMock(side_effect=RuntimeError("cache down")),
        ):
            result = await client.generate(
                prompt="p", model=QUALITY_MODEL, provider="gemini", use_cache=True
            )
        assert result["response"] == f"resp-for-{QUALITY_MODEL}"


# ---------------------------------------------------------------------------
# 9. Provider payload additions (httpx mock patterns from existing tests)
# ---------------------------------------------------------------------------


def _mock_http_client(json_payload: Dict[str, Any]):
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.headers = {}
    mock_response.text = ""
    mock_response.json = MagicMock(return_value=json_payload)
    mock_client = AsyncMock()
    mock_client.post = AsyncMock(return_value=mock_response)
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    return mock_client


class TestProviderPayloads:
    @pytest.mark.asyncio
    async def test_openai_json_mode_and_reasoning_effort_for_gpt6(self):
        from utils.llm.providers.openai import OpenAIProvider

        mock_client = _mock_http_client(
            {
                "choices": [{"message": {"content": "{}"}}],
                "usage": {
                    "prompt_tokens": 11,
                    "completion_tokens": 7,
                    "total_tokens": 18,
                    "prompt_tokens_details": {"cached_tokens": 3},
                },
            }
        )
        settings = MagicMock(openai_api_key="sk-test", openai_model="gpt-6-luna")
        with patch(
            "utils.llm.providers.openai.get_settings", return_value=settings
        ), patch(
            "utils.llm.providers.openai.httpx.AsyncClient", return_value=mock_client
        ):
            provider = OpenAIProvider()
            result = await provider.generate(
                prompt="hi", model="gpt-6-luna", json_mode=True
            )
        payload = mock_client.post.call_args[1]["json"]
        assert payload["response_format"] == {"type": "json_object"}
        assert payload["reasoning_effort"] == "low"
        assert result["input_tokens"] == 11
        assert result["output_tokens"] == 7
        assert result["total_tokens"] == 18
        assert result["cached_tokens"] == 3

    @pytest.mark.asyncio
    async def test_openai_no_reasoning_effort_for_legacy_model(self):
        from utils.llm.providers.openai import OpenAIProvider

        mock_client = _mock_http_client(
            {"choices": [{"message": {"content": "ok"}}]}
        )
        settings = MagicMock(openai_api_key="sk-test", openai_model="gpt-4o")
        with patch(
            "utils.llm.providers.openai.get_settings", return_value=settings
        ), patch(
            "utils.llm.providers.openai.httpx.AsyncClient", return_value=mock_client
        ):
            provider = OpenAIProvider()
            await provider.generate(prompt="hi", model="gpt-4o", json_mode=True)
        payload = mock_client.post.call_args[1]["json"]
        assert payload["response_format"] == {"type": "json_object"}
        assert "reasoning_effort" not in payload

    @pytest.mark.asyncio
    async def test_openai_without_json_mode_omits_response_format(self):
        from utils.llm.providers.openai import OpenAIProvider

        mock_client = _mock_http_client(
            {"choices": [{"message": {"content": "ok"}}]}
        )
        settings = MagicMock(openai_api_key="sk-test", openai_model="gpt-6-luna")
        with patch(
            "utils.llm.providers.openai.get_settings", return_value=settings
        ), patch(
            "utils.llm.providers.openai.httpx.AsyncClient", return_value=mock_client
        ):
            provider = OpenAIProvider()
            await provider.generate(prompt="hi", model="gpt-6-luna")
        payload = mock_client.post.call_args[1]["json"]
        assert "response_format" not in payload
        assert payload["reasoning_effort"] == "low"

    @pytest.mark.asyncio
    async def test_anthropic_payload_disables_thinking(self):
        from utils.llm.providers.anthropic import AnthropicProvider

        mock_client = _mock_http_client(
            {
                "content": [{"type": "text", "text": "hi"}],
                "usage": {
                    "input_tokens": 5,
                    "output_tokens": 9,
                    "cache_read_input_tokens": 2,
                },
            }
        )
        settings = MagicMock(
            anthropic_api_key="sk-ant-test", anthropic_model="claude-sonnet-5-5"
        )
        with patch(
            "utils.llm.providers.anthropic.get_settings", return_value=settings
        ), patch(
            "utils.llm.providers.anthropic.httpx.AsyncClient",
            return_value=mock_client,
        ):
            provider = AnthropicProvider()
            result = await provider.generate(prompt="hi", system="sys")
        payload = mock_client.post.call_args[1]["json"]
        assert payload["thinking"] == {"type": "disabled"}
        assert result["input_tokens"] == 5
        assert result["output_tokens"] == 9
        assert result["cached_tokens"] == 2

    @pytest.mark.asyncio
    async def test_ollama_payload_think_false_and_num_ctx(self):
        from utils.llm.providers.ollama import OllamaProvider

        mock_client = _mock_http_client(
            {
                "message": {"content": "ok"},
                "prompt_eval_count": 4,
                "eval_count": 6,
            }
        )
        settings = MagicMock(
            ollama_base_url="http://127.0.0.1:11434",
            ollama_model="gemma4",
            ollama_num_ctx=8192,
        )
        with patch(
            "utils.llm.providers.ollama.get_settings", return_value=settings
        ), patch(
            "utils.llm.providers.ollama.httpx.AsyncClient", return_value=mock_client
        ):
            provider = OllamaProvider()
            result = await provider.generate(prompt="hi", json_mode=True)
        payload = mock_client.post.call_args[1]["json"]
        assert payload["think"] is False
        assert payload["options"]["num_ctx"] == 8192
        assert payload["format"] == "json"
        assert result["input_tokens"] == 4
        assert result["output_tokens"] == 6

    @pytest.mark.asyncio
    async def test_ollama_without_json_mode_omits_format(self):
        from utils.llm.providers.ollama import OllamaProvider

        mock_client = _mock_http_client({"message": {"content": "ok"}})
        settings = MagicMock(
            ollama_base_url="http://127.0.0.1:11434",
            ollama_model="gemma4",
            ollama_num_ctx=16384,
        )
        with patch(
            "utils.llm.providers.ollama.get_settings", return_value=settings
        ), patch(
            "utils.llm.providers.ollama.httpx.AsyncClient", return_value=mock_client
        ):
            provider = OllamaProvider()
            await provider.generate(prompt="hi")
        payload = mock_client.post.call_args[1]["json"]
        assert payload["think"] is False
        assert payload["options"]["num_ctx"] == 16384
        assert "format" not in payload
