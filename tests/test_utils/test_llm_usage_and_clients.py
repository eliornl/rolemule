"""Unit tests for provider usage extraction + shared HTTP client reuse."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from utils.llm.providers import anthropic as anthropic_mod
from utils.llm.providers import ollama as ollama_mod
from utils.llm.providers import openai as openai_mod
from utils.llm.providers import openai_compatible as compat_mod


# ---------------------------------------------------------------------------
# _usage_kwargs extraction
# ---------------------------------------------------------------------------


def test_ollama_usage_kwargs_non_dict_and_counts() -> None:
    assert ollama_mod._usage_kwargs("nope") == {}
    assert ollama_mod._usage_kwargs({}) == {}
    assert ollama_mod._usage_kwargs(
        {"prompt_eval_count": 10, "eval_count": 5}
    ) == {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
    # Bools are not counts; total only when both sides present.
    assert ollama_mod._usage_kwargs(
        {"prompt_eval_count": True, "eval_count": 5}
    ) == {"output_tokens": 5}


def test_openai_compatible_usage_kwargs_mapping_and_cached() -> None:
    assert compat_mod._usage_kwargs("nope") == {}
    assert compat_mod._usage_kwargs({"usage": "nope"}) == {}
    out = compat_mod._usage_kwargs(
        {
            "usage": {
                "prompt_tokens": 11,
                "completion_tokens": 7,
                "total_tokens": 18,
                "prompt_tokens_details": {"cached_tokens": 3},
            }
        }
    )
    assert out == {
        "input_tokens": 11,
        "output_tokens": 7,
        "total_tokens": 18,
        "cached_tokens": 3,
    }
    # Cached detail present but not an int -> ignored; bool counts ignored.
    out2 = compat_mod._usage_kwargs(
        {
            "usage": {
                "prompt_tokens": True,
                "prompt_tokens_details": {"cached_tokens": "x"},
            }
        }
    )
    assert out2 == {}


def test_openai_usage_kwargs_alt_keys_do_not_overwrite() -> None:
    out = openai_mod._usage_kwargs(
        {
            "usage": {
                "prompt_tokens": 4,
                "input_tokens": 9,
                "output_tokens": 6,
                "prompt_tokens_details": {"cached_tokens": 2},
            }
        }
    )
    assert out["input_tokens"] == 4  # first mapping wins
    assert out["output_tokens"] == 6
    assert out["cached_tokens"] == 2


def test_anthropic_usage_kwargs_total_and_cache() -> None:
    out = anthropic_mod._usage_kwargs(
        {
            "usage": {
                "input_tokens": 10,
                "output_tokens": 4,
                "cache_read_input_tokens": 6,
            }
        }
    )
    assert out == {
        "input_tokens": 10,
        "output_tokens": 4,
        "cached_tokens": 6,
        "total_tokens": 14,
    }
    assert anthropic_mod._usage_kwargs(None) == {}


def test_ollama_num_ctx_falls_back_when_settings_raise(monkeypatch) -> None:
    def _boom():
        raise RuntimeError("settings unavailable")

    monkeypatch.setattr(ollama_mod, "get_settings", _boom)
    assert ollama_mod._configured_num_ctx() == 16384


# ---------------------------------------------------------------------------
# Shared HTTP client: reuse / replace / close-failure / no-running-loop
# ---------------------------------------------------------------------------

_PROVIDERS = [
    anthropic_mod.AnthropicProvider,
    openai_mod.OpenAIProvider,
    compat_mod._OpenAICompatibleProvider,
    ollama_mod.OllamaProvider,
]


def _bare_provider(cls: Any) -> Any:
    provider = cls.__new__(cls)
    provider._shared_http_client = None
    provider._shared_http_client_key = None
    return provider


@pytest.mark.asyncio
@pytest.mark.parametrize("cls", _PROVIDERS)
async def test_shared_http_client_reused_for_same_key(cls) -> None:
    provider = _bare_provider(cls)
    fake = MagicMock(name="shared-client")
    provider._shared_http_client = fake
    provider._shared_http_client_key = (
        id(asyncio.get_running_loop()),
        id(httpx.AsyncClient),
        12.5,
    )
    assert await provider._get_http_client(12.5) is fake


@pytest.mark.asyncio
@pytest.mark.parametrize("cls", _PROVIDERS)
async def test_shared_http_client_replaced_and_old_closed(cls) -> None:
    provider = _bare_provider(cls)
    old = MagicMock(name="old-client")
    old.aclose = AsyncMock()
    provider._shared_http_client = old
    provider._shared_http_client_key = ("stale",)
    new_client = await provider._get_http_client(12.5)
    old.aclose.assert_awaited_once()
    assert new_client is not old
    await new_client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("cls", _PROVIDERS)
async def test_shared_http_client_close_failure_swallowed(cls) -> None:
    provider = _bare_provider(cls)
    old = MagicMock(name="broken-client")
    old.aclose = AsyncMock(side_effect=RuntimeError("close failed"))
    provider._shared_http_client = old
    provider._shared_http_client_key = ("stale",)
    new_client = await provider._get_http_client(12.5)
    assert new_client is not old
    await new_client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("cls", _PROVIDERS)
async def test_shared_http_client_no_running_loop_key_zero(cls, monkeypatch) -> None:
    provider = _bare_provider(cls)
    fake = MagicMock(name="shared-client")
    provider._shared_http_client = fake
    provider._shared_http_client_key = (0, id(httpx.AsyncClient), 12.5)

    def _boom():
        raise RuntimeError("no running loop")

    monkeypatch.setattr(asyncio, "get_running_loop", _boom)
    assert await provider._get_http_client(12.5) is fake


# ---------------------------------------------------------------------------
# Gemini: cached genai client + json-mode config
# ---------------------------------------------------------------------------


def test_gemini_client_cache_hit_and_eviction() -> None:
    from utils.llm.providers.gemini import GeminiProvider

    provider = GeminiProvider.__new__(GeminiProvider)
    created = []

    class _FakeClient:
        def __init__(self, api_key):
            self.api_key = api_key
            created.append(api_key)

    with patch("google.genai.Client", _FakeClient):
        first = provider._get_genai_client("key-a")
        second = provider._get_genai_client("key-a")
        assert first is second
        assert created == ["key-a"]
        for i in range(20):
            provider._get_genai_client(f"key-{i}")
        assert len(provider._genai_client_cache) == 16
        # key-a was evicted FIFO; a fresh call re-creates it.
        provider._get_genai_client("key-a")
        assert created.count("key-a") == 2


def test_gemini_build_config_json_mode() -> None:
    from utils.llm.providers.gemini import GeminiProvider

    config = GeminiProvider._build_generate_config(
        temperature=0.5,
        max_tokens=100,
        use_google_search_grounding=False,
        model="gemini-2.5-flash",
        json_mode=True,
    )
    assert config.response_mime_type == "application/json"


def test_gemini_generate_extracts_usage_metadata() -> None:
    import asyncio as _asyncio
    from types import SimpleNamespace

    from utils.llm.providers.gemini import GeminiProvider

    provider = GeminiProvider.__new__(GeminiProvider)
    provider.timeout = 5
    provider.api_key = "server-key"
    provider._genai_client_cache = {}
    response = SimpleNamespace(
        text="ok",
        usage_metadata=SimpleNamespace(
            prompt_token_count=3,
            candidates_token_count=2,
            total_token_count=5,
            cached_content_token_count=1,
        ),
        candidates=[],
    )
    fake_client = MagicMock()
    fake_client.models.generate_content = MagicMock(return_value=response)
    with patch.object(provider, "_get_genai_client", return_value=fake_client):
        result = _asyncio.run(
            provider._generate_with_google_ai(
                prompt="hi", model="gemini-2.5-flash", user_api_key="byok"
            )
        )
    assert result["response"] == "ok"
    assert result["input_tokens"] == 3
    assert result["output_tokens"] == 2
    assert result["total_tokens"] == 5
    assert result["cached_tokens"] == 1


def test_openai_compatible_payload_json_mode_by_provider() -> None:
    from utils.llm.providers.openai_compatible import (
        DeepSeekProvider,
        HuggingFaceProvider,
    )

    deep = DeepSeekProvider.__new__(DeepSeekProvider)
    payload = deep._payload(
        model="deepseek-flash",
        system=None,
        prompt="hi",
        temperature=0.5,
        max_tokens=10,
        grounded=False,
        json_mode=True,
    )
    assert payload["response_format"] == {"type": "json_object"}

    hf = HuggingFaceProvider.__new__(HuggingFaceProvider)
    payload_hf = hf._payload(
        model="some/model",
        system=None,
        prompt="hi",
        temperature=0.5,
        max_tokens=10,
        grounded=False,
        json_mode=True,
    )
    assert "response_format" not in payload_hf
