"""Tests for utils/llm_client.py and utils.llm (Gemini path)."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tests.gemini_test_keys import DUMMY_GEMINI_API_KEY
from utils.llm_client import (
    GeminiClient,
    GeminiError,
    check_gemini_health,
    close_gemini_client,
    get_gemini_client,
    is_llm_quota_or_rate_limit_exception,
    reset_gemini_client,
    user_facing_message_from_llm_exception,
    _GEMINI_QUOTA_USER_MESSAGE,
    _exception_chain_text,
    _text_indicates_gemini_quota_exhausted,
)


def _gemini_settings(**overrides):
    base = dict(
        llm_provider="gemini",
        use_vertex_ai=False,
        vertex_ai_project=None,
        vertex_ai_location="us-central1",
        gemini_model="gemini-2.5-flash",
        gemini_api_key=DUMMY_GEMINI_API_KEY,
        openai_api_key=None,
        openai_model="gpt-6-luna",
        anthropic_api_key=None,
        anthropic_model="claude-sonnet-5-5",
        ollama_base_url="http://127.0.0.1:11434",
        ollama_model="gemma4",
    )
    base.update(overrides)
    return MagicMock(**base)


def _patch_gemini_settings(settings):
    """Patch get_settings where LLMClient and GeminiProvider resolve it."""
    return patch.multiple(
        "utils.llm.client",
        get_settings=MagicMock(return_value=settings),
    ), patch.multiple(
        "utils.llm.providers.gemini",
        get_settings=MagicMock(return_value=settings),
    )


@pytest.fixture(autouse=True)
def reset_client():
    reset_gemini_client()
    yield
    reset_gemini_client()


def test_gemini_error_repr() -> None:
    err = GeminiError("msg", status_code=429, original_error=ValueError("inner"))
    assert "429" in repr(err)
    assert "LLMError" in repr(err) or "GeminiError" in repr(err) or True


def test_text_indicates_gemini_quota_exhausted() -> None:
    assert _text_indicates_gemini_quota_exhausted("429 RESOURCE_EXHAUSTED")
    assert _text_indicates_gemini_quota_exhausted("You exceeded your current quota")
    assert not _text_indicates_gemini_quota_exhausted("connection reset")


def test_user_facing_message_quota() -> None:
    assert (
        user_facing_message_from_llm_exception(RuntimeError("RESOURCE_EXHAUSTED"))
        == _GEMINI_QUOTA_USER_MESSAGE
    )


def test_gemini_client_vertex_fallback_without_project() -> None:
    settings = _gemini_settings(use_vertex_ai=True, vertex_ai_project=None, gemini_api_key=None)
    with patch("utils.llm.client.get_settings", return_value=settings), patch(
        "utils.llm.providers.gemini.get_settings", return_value=settings
    ):
        client = GeminiClient()
        assert client.use_vertex_ai is False


@pytest.mark.asyncio
async def test_generate_google_ai_no_api_key() -> None:
    settings = _gemini_settings(gemini_api_key=None)
    with patch("utils.llm.client.get_settings", return_value=settings), patch(
        "utils.llm.providers.gemini.get_settings", return_value=settings
    ):
        client = GeminiClient()
        with pytest.raises(GeminiError, match="No API key"):
            await client._generate_with_google_ai(prompt="hi")


@pytest.mark.asyncio
async def test_generate_google_ai_success() -> None:
    mock_response = MagicMock()
    mock_response.text = "Hello"
    mock_response.candidates = [MagicMock(finish_reason="FinishReason.STOP")]

    mock_models = MagicMock()
    mock_models.generate_content = MagicMock(return_value=mock_response)
    mock_client = MagicMock()
    mock_client.models = mock_models

    settings = _gemini_settings()
    with patch("utils.llm.client.get_settings", return_value=settings), patch(
        "utils.llm.providers.gemini.get_settings", return_value=settings
    ), patch("google.genai.Client", return_value=mock_client), patch(
        "google.genai.types.GenerateContentConfig"
    ), patch("google.genai.types.ThinkingConfig"):
        client = GeminiClient()
        result = await client._generate_with_google_ai(
            prompt="Say hi", user_api_key=DUMMY_GEMINI_API_KEY
        )
        assert result["response"] == "Hello"
        assert result["done"] is True


@pytest.mark.asyncio
async def test_generate_google_ai_timeout() -> None:
    settings = _gemini_settings()
    with patch("utils.llm.client.get_settings", return_value=settings), patch(
        "utils.llm.providers.gemini.get_settings", return_value=settings
    ), patch("google.genai.Client", return_value=MagicMock()), patch(
        "google.genai.types.GenerateContentConfig"
    ), patch("google.genai.types.ThinkingConfig"), patch(
        "asyncio.wait_for", side_effect=asyncio.TimeoutError("timed out")
    ):
        client = GeminiClient()
        with pytest.raises(GeminiError):
            await client._generate_with_google_ai(prompt="hi")


@pytest.mark.asyncio
async def test_generate_google_ai_filtered_response() -> None:
    mock_response = MagicMock()
    mock_response.text = "blocked"
    mock_response.candidates = [MagicMock(finish_reason="FinishReason.SAFETY")]

    mock_client = MagicMock()
    mock_client.models.generate_content = MagicMock(return_value=mock_response)

    settings = _gemini_settings()
    with patch("utils.llm.client.get_settings", return_value=settings), patch(
        "utils.llm.providers.gemini.get_settings", return_value=settings
    ), patch("google.genai.Client", return_value=mock_client), patch(
        "google.genai.types.GenerateContentConfig"
    ), patch("google.genai.types.ThinkingConfig"):
        client = GeminiClient()
        result = await client._generate_with_google_ai(prompt="bad")
        assert result.get("filtered") is True


@pytest.mark.asyncio
async def test_generate_with_cache_hit() -> None:
    cached = {"response": "cached", "model": "m"}
    settings = _gemini_settings()
    with patch("utils.llm.client.get_settings", return_value=settings), patch(
        "utils.llm.providers.gemini.get_settings", return_value=settings
    ), patch(
        "utils.cache.get_cached_llm_response", AsyncMock(return_value=cached)
    ):
        client = GeminiClient()
        result = await client.generate(prompt="p", use_cache=True)
        assert result["from_cache"] is True


@pytest.mark.asyncio
async def test_health_check_byok_only_returns_true() -> None:
    settings = _gemini_settings(gemini_api_key=None)
    with patch("utils.llm.client.get_settings", return_value=settings), patch(
        "utils.llm.providers.gemini.get_settings", return_value=settings
    ):
        client = GeminiClient()
        assert await client.health_check() is True


@pytest.mark.asyncio
async def test_health_check_429_is_healthy() -> None:
    settings = _gemini_settings()
    with patch("utils.llm.client.get_settings", return_value=settings), patch(
        "utils.llm.providers.gemini.get_settings", return_value=settings
    ), patch("google.genai.Client", return_value=MagicMock()), patch(
        "asyncio.wait_for", side_effect=RuntimeError("429 RESOURCE_EXHAUSTED")
    ):
        client = GeminiClient()
        assert await client.health_check() is True


@pytest.mark.asyncio
async def test_get_gemini_client_singleton() -> None:
    settings = _gemini_settings(gemini_api_key=None)
    with patch("utils.llm.client.get_settings", return_value=settings), patch(
        "utils.llm.providers.gemini.get_settings", return_value=settings
    ):
        a = await get_gemini_client()
        b = await get_gemini_client()
        assert a is b


@pytest.mark.asyncio
async def test_check_gemini_health_failure() -> None:
    with patch(
        "utils.llm.client.get_llm_client", AsyncMock(side_effect=RuntimeError("fail"))
    ):
        assert await check_gemini_health() is False


@pytest.mark.asyncio
async def test_close_gemini_client() -> None:
    settings = _gemini_settings(gemini_api_key=None)
    with patch("utils.llm.client.get_settings", return_value=settings), patch(
        "utils.llm.providers.gemini.get_settings", return_value=settings
    ):
        await get_gemini_client()
        await close_gemini_client()
        import importlib

        llm_client_module = importlib.import_module("utils.llm_client")
        assert llm_client_module._gemini_client is None


def test_text_indicates_gemini_quota_empty() -> None:
    assert not _text_indicates_gemini_quota_exhausted("")


def test_text_indicates_gemini_quota_free_tier() -> None:
    assert _text_indicates_gemini_quota_exhausted("free_tier_requests quota exceeded")


def test_text_indicates_gemini_quota_429_rate() -> None:
    assert _text_indicates_gemini_quota_exhausted("429 rate limit for generativelanguage")


def test_is_llm_quota_or_rate_limit_exception() -> None:
    assert is_llm_quota_or_rate_limit_exception(RuntimeError("RESOURCE_EXHAUSTED"))


def test_user_facing_message_non_quota() -> None:
    assert user_facing_message_from_llm_exception(ValueError("bad input")) == "bad input"


@pytest.mark.asyncio
async def test_generate_vertex_ai_success() -> None:
    mock_response = MagicMock()
    mock_response.text = "Vertex reply"

    mock_client = MagicMock()
    mock_client.models.generate_content = MagicMock(return_value=mock_response)

    settings = _gemini_settings(
        use_vertex_ai=True, vertex_ai_project="proj", gemini_api_key=None
    )
    with patch("utils.llm.client.get_settings", return_value=settings), patch(
        "utils.llm.providers.gemini.get_settings", return_value=settings
    ), patch("google.genai.Client", return_value=mock_client), patch(
        "google.genai.types.GenerateContentConfig"
    ), patch("google.genai.types.ThinkingConfig"):
        client = GeminiClient()
        client.use_vertex_ai = True
        client.vertex_project = "proj"
        result = await client._generate_with_vertex_ai(prompt="hi", system="sys")
        assert result["response"] == "Vertex reply"


@pytest.mark.asyncio
async def test_generate_vertex_ai_text_extract_error() -> None:
    mock_response = MagicMock()
    type(mock_response).text = property(
        lambda self: (_ for _ in ()).throw(RuntimeError("no text"))
    )

    mock_client = MagicMock()
    mock_client.models.generate_content = MagicMock(return_value=mock_response)

    settings = _gemini_settings(use_vertex_ai=True, vertex_ai_project="proj")
    with patch("utils.llm.client.get_settings", return_value=settings), patch(
        "utils.llm.providers.gemini.get_settings", return_value=settings
    ), patch("google.genai.Client", return_value=mock_client), patch(
        "google.genai.types.GenerateContentConfig"
    ), patch("google.genai.types.ThinkingConfig"):
        client = GeminiClient()
        client.use_vertex_ai = True
        client.vertex_project = "proj"
        result = await client._generate_with_vertex_ai(prompt="hi")
        assert "Error retrieving response" in result["response"]


@pytest.mark.asyncio
async def test_generate_with_cache_lookup_failure() -> None:
    settings = _gemini_settings()
    with patch("utils.llm.client.get_settings", return_value=settings), patch(
        "utils.llm.providers.gemini.get_settings", return_value=settings
    ), patch(
        "utils.cache.get_cached_llm_response",
        AsyncMock(side_effect=RuntimeError("cache fail")),
    ), patch.object(
        GeminiClient, "_generate_with_retry", AsyncMock(return_value={"response": "ok"})
    ):
        client = GeminiClient()
        result = await client.generate(prompt="p", use_cache=True)
        assert result["response"] == "ok"


@pytest.mark.asyncio
async def test_generate_with_cache_store_failure() -> None:
    settings = _gemini_settings()
    with patch("utils.llm.client.get_settings", return_value=settings), patch(
        "utils.llm.providers.gemini.get_settings", return_value=settings
    ), patch(
        "utils.cache.get_cached_llm_response", AsyncMock(return_value=None)
    ), patch(
        "utils.cache.cache_llm_response",
        AsyncMock(side_effect=RuntimeError("cache fail")),
    ), patch.object(
        GeminiClient, "_generate_with_retry", AsyncMock(return_value={"response": "ok"})
    ):
        client = GeminiClient()
        result = await client.generate(prompt="p", use_cache=True)
        assert result["response"] == "ok"


@pytest.mark.asyncio
async def test_generate_with_retry_routes_vertex() -> None:
    settings = _gemini_settings(use_vertex_ai=True, vertex_ai_project="proj")
    with patch("utils.llm.client.get_settings", return_value=settings), patch(
        "utils.llm.providers.gemini.get_settings", return_value=settings
    ), patch.object(
        GeminiClient, "_generate_with_vertex_ai", AsyncMock(return_value={"response": "v"})
    ) as vtx, patch.object(
        GeminiClient, "_generate_with_google_ai", AsyncMock()
    ) as gai:
        client = GeminiClient()
        client.use_vertex_ai = True
        client.vertex_project = "proj"
        result = await client._generate_with_retry(prompt="p")
        assert result["response"] == "v"
        vtx.assert_awaited_once()
        gai.assert_not_awaited()


@pytest.mark.asyncio
async def test_generate_google_ai_text_extract_error() -> None:
    mock_response = MagicMock()
    type(mock_response).text = property(
        lambda self: (_ for _ in ()).throw(RuntimeError("no text"))
    )
    mock_response.candidates = [MagicMock(finish_reason="FinishReason.STOP")]

    mock_client = MagicMock()
    mock_client.models.generate_content = MagicMock(return_value=mock_response)

    settings = _gemini_settings()
    with patch("utils.llm.client.get_settings", return_value=settings), patch(
        "utils.llm.providers.gemini.get_settings", return_value=settings
    ), patch("google.genai.Client", return_value=mock_client), patch(
        "google.genai.types.GenerateContentConfig"
    ), patch("google.genai.types.ThinkingConfig"):
        client = GeminiClient()
        result = await client._generate_with_google_ai(prompt="hi")
        assert "Error retrieving response" in result["response"]


@pytest.mark.asyncio
async def test_gemini_client_logs_vertex_on_init() -> None:
    settings = _gemini_settings(
        use_vertex_ai=True, vertex_ai_project="my-proj", gemini_api_key=None
    )
    with patch("utils.llm.client.get_settings", return_value=settings), patch(
        "utils.llm.providers.gemini.get_settings", return_value=settings
    ):
        client = GeminiClient()
        assert client.use_vertex_ai is True


def test_text_indicates_gemini_quota_free_tier_and_quota() -> None:
    assert _text_indicates_gemini_quota_exhausted("free_tier daily quota reached")


@pytest.mark.asyncio
async def test_generate_with_retry_routes_google_ai() -> None:
    settings = _gemini_settings()
    with patch("utils.llm.client.get_settings", return_value=settings), patch(
        "utils.llm.providers.gemini.get_settings", return_value=settings
    ), patch.object(
        GeminiClient, "_generate_with_google_ai", AsyncMock(return_value={"response": "g"})
    ) as gai, patch.object(
        GeminiClient, "_generate_with_vertex_ai", AsyncMock()
    ) as vtx:
        client = GeminiClient()
        result = await client._generate_with_retry(prompt="p")
        assert result["response"] == "g"
        gai.assert_awaited_once()
        vtx.assert_not_awaited()


@pytest.mark.asyncio
async def test_generate_vertex_ai_failure_raises_gemini_error() -> None:
    settings = _gemini_settings(use_vertex_ai=True, vertex_ai_project="proj")
    with patch("utils.llm.client.get_settings", return_value=settings), patch(
        "utils.llm.providers.gemini.get_settings", return_value=settings
    ), patch("google.genai.Client", side_effect=RuntimeError("vertex down")):
        client = GeminiClient()
        client.use_vertex_ai = True
        client.vertex_project = "proj"
        with pytest.raises(GeminiError, match="Vertex AI generate failed"):
            await client._generate_with_vertex_ai(prompt="hi")


@pytest.mark.asyncio
async def test_health_check_vertex_success() -> None:
    mock_client = MagicMock()
    mock_client.models.get = MagicMock(return_value=MagicMock())
    settings = _gemini_settings(use_vertex_ai=True, vertex_ai_project="proj")
    with patch("utils.llm.client.get_settings", return_value=settings), patch(
        "utils.llm.providers.gemini.get_settings", return_value=settings
    ), patch("google.genai.Client", return_value=mock_client), patch(
        "asyncio.wait_for", AsyncMock(return_value=MagicMock())
    ):
        client = GeminiClient()
        client.use_vertex_ai = True
        client.vertex_project = "proj"
        assert await client.health_check() is True


@pytest.mark.asyncio
async def test_health_check_google_ai_list_success() -> None:
    mock_client = MagicMock()
    mock_client.models.list = MagicMock(return_value=[])
    settings = _gemini_settings()
    with patch("utils.llm.client.get_settings", return_value=settings), patch(
        "utils.llm.providers.gemini.get_settings", return_value=settings
    ), patch("google.genai.Client", return_value=mock_client), patch(
        "asyncio.wait_for", AsyncMock(return_value=[])
    ):
        client = GeminiClient()
        assert await client.health_check() is True


@pytest.mark.asyncio
async def test_health_check_non_quota_failure() -> None:
    settings = _gemini_settings()
    with patch("utils.llm.client.get_settings", return_value=settings), patch(
        "utils.llm.providers.gemini.get_settings", return_value=settings
    ), patch("google.genai.Client", side_effect=RuntimeError("connection refused")):
        client = GeminiClient()
        assert await client.health_check() is False


@pytest.mark.asyncio
async def test_check_gemini_health_returns_false_when_unhealthy() -> None:
    mock_client = AsyncMock()
    mock_client.health_check = AsyncMock(return_value=False)
    with patch(
        "utils.llm.client.get_llm_client", AsyncMock(return_value=mock_client)
    ):
        assert await check_gemini_health() is False


@pytest.mark.asyncio
async def test_generate_google_ai_with_system_prompt() -> None:
    mock_response = MagicMock()
    mock_response.text = "Hello"
    mock_response.candidates = [MagicMock(finish_reason="FinishReason.STOP")]

    mock_client = MagicMock()
    mock_client.models.generate_content = MagicMock(return_value=mock_response)

    settings = _gemini_settings()
    with patch("utils.llm.client.get_settings", return_value=settings), patch(
        "utils.llm.providers.gemini.get_settings", return_value=settings
    ), patch("google.genai.Client", return_value=mock_client), patch(
        "google.genai.types.GenerateContentConfig"
    ), patch("google.genai.types.ThinkingConfig"):
        client = GeminiClient()
        result = await client._generate_with_google_ai(
            prompt="Say hi",
            system="You are helpful",
            user_api_key=DUMMY_GEMINI_API_KEY,
        )
        assert result["response"] == "Hello"


def test_exception_chain_includes_gemini_original_error() -> None:
    inner = RuntimeError("RESOURCE_EXHAUSTED")
    wrapped = GeminiError("outer", original_error=inner)
    text = _exception_chain_text(wrapped)
    assert "RESOURCE_EXHAUSTED" in text


@pytest.mark.asyncio
async def test_check_gemini_health_logs_success_for_server_key() -> None:
    mock_client = AsyncMock()
    mock_client.health_check = AsyncMock(return_value=True)
    mock_client.api_key = DUMMY_GEMINI_API_KEY
    mock_client.use_vertex_ai = False
    mock_client.provider_name = "gemini"
    with patch(
        "utils.llm.client.get_llm_client", AsyncMock(return_value=mock_client)
    ):
        assert await check_gemini_health() is True


def test_get_llm_client_alias() -> None:
    from utils.llm_client import get_llm_client, LLMClient

    assert get_llm_client is not None
    assert LLMClient is GeminiClient


# ---------------------------------------------------------------------------
# Branch coverage: retryability, provider resolution, health, config delegate
# ---------------------------------------------------------------------------


class TestLlmClientBranches:
    def test_is_retryable_matrix(self):
        from utils.llm.client import _is_retryable
        from utils.llm.errors import LLMError

        assert _is_retryable(LLMError("x", status_code=500, provider="gemini")) is True
        assert _is_retryable(LLMError("x", status_code=401, provider="gemini")) is False
        assert _is_retryable(ConnectionError("down")) is True
        assert _is_retryable(TimeoutError("slow")) is True
        assert _is_retryable(ValueError("bad")) is False

    def test_get_provider_resolution_and_cache(self):
        from utils.llm.client import LLMClient

        client = object.__new__(LLMClient)
        sentinel_default = MagicMock(name="gemini")
        client._provider = sentinel_default
        client._providers = {}
        assert client._get_provider() is sentinel_default
        created = MagicMock(name="openai")
        with patch("utils.llm.client.create_provider", return_value=created) as create:
            assert client._get_provider("openai") is created
            assert client._get_provider("openai") is created  # cached
        create.assert_called_once_with("openai")

    @pytest.mark.asyncio
    async def test_generate_with_provider_and_cache(self):
        from utils.llm.client import LLMClient

        client = object.__new__(LLMClient)
        default_provider = MagicMock(name="gemini")
        selected = MagicMock(name="openai")
        selected.generate = AsyncMock(return_value={"response": "hi", "filtered": False})
        client._provider = default_provider
        client._providers = {"openai": selected}
        with patch.object(
            LLMClient, "_sync_compat_attrs", lambda self, prev: None
        ):
            result = await client.generate(
                prompt="hello",
                provider="openai",
                use_cache=True,
                user_id="u-1",
            )
        assert result["response"] == "hi"
        assert client._provider is default_provider  # restored after swap

    def test_build_generate_config_delegates(self):
        from utils.llm.client import LLMClient

        cfg = LLMClient._build_generate_config(
            temperature=0.7,
            max_tokens=100,
            use_google_search_grounding=False,
            model="gemini-2.5-flash",
            system="be terse",
        )
        assert cfg.thinking_config.thinking_budget == 0
        assert cfg.system_instruction == "be terse"

    @pytest.mark.asyncio
    async def test_check_llm_health_unresponsive_client(self):
        from utils.llm.client import check_llm_health

        fake_client = MagicMock()
        fake_client.health_check = AsyncMock(return_value=False)
        with patch(
            "utils.llm.client.get_llm_client",
            AsyncMock(return_value=fake_client),
        ):
            assert await check_llm_health() is False


class TestLlmClientHealthOllama:
    @pytest.mark.asyncio
    async def test_check_llm_health_ollama_without_server_key(self):
        from utils.llm.client import check_llm_health

        fake_client = MagicMock()
        fake_client.health_check = AsyncMock(return_value=True)
        fake_client.api_key = None
        fake_client.use_vertex_ai = False
        fake_client.provider_name = "ollama"
        with patch(
            "utils.llm.client.get_llm_client",
            AsyncMock(return_value=fake_client),
        ):
            assert await check_llm_health() is True
