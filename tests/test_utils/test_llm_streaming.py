"""Unit tests for provider generate_stream + LLMClient.generate_stream."""

from __future__ import annotations

import json
from typing import Any, AsyncIterator, List
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from utils.llm.client import LLMClient
from utils.llm.errors import LLMError
from utils.llm.providers.anthropic import AnthropicProvider
from utils.llm.providers.gemini import GeminiProvider
from utils.llm.providers.ollama import OllamaProvider
from utils.llm.providers.openai import OpenAIProvider


def _settings(**overrides: Any) -> MagicMock:
    base = dict(
        openai_api_key="sk-test",
        openai_model="gpt-test",
        anthropic_api_key="sk-ant-test",
        anthropic_model="claude-test",
        ollama_base_url="http://127.0.0.1:11434",
        ollama_model="qwen3",
        gemini_api_key="Gsk_test_dummy_key_shape_123456789012345678901234567890",
        gemini_model="gemini-test",
        use_vertex_ai=False,
        vertex_ai_project=None,
        vertex_ai_location="us-central1",
        llm_provider="gemini",
    )
    base.update(overrides)
    return MagicMock(**base)


class _FakeStreamResponse:
    def __init__(self, lines: List[str], status_code: int = 200, error_body: bytes = b"err"):
        self.status_code = status_code
        self._lines = lines
        self._error_body = error_body

    async def aiter_lines(self) -> AsyncIterator[str]:
        for line in self._lines:
            yield line

    async def aread(self) -> bytes:
        return self._error_body

    async def __aenter__(self) -> "_FakeStreamResponse":
        return self

    async def __aexit__(self, *args: Any) -> bool:
        return False


def _mock_async_client_with_stream(stream_resp: _FakeStreamResponse) -> AsyncMock:
    client = AsyncMock()
    client.stream = MagicMock(return_value=stream_resp)
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    return client


@pytest.mark.asyncio
async def test_openai_generate_stream_deltas() -> None:
    lines = [
        'data: {"choices":[{"delta":{"content":"Hel"}}]}',
        'data: {"choices":[{"delta":{"content":"lo"}}]}',
        "data: [DONE]",
    ]
    client = _mock_async_client_with_stream(_FakeStreamResponse(lines))
    with patch(
        "utils.llm.providers.openai.get_settings", return_value=_settings()
    ), patch(
        "utils.llm.providers.openai.httpx.AsyncClient", return_value=client
    ):
        provider = OpenAIProvider()
        chunks = [c async for c in provider.generate_stream(prompt="hi", system="sys")]
    assert "".join(chunks) == "Hello"


@pytest.mark.asyncio
async def test_openai_generate_stream_http_error() -> None:
    client = _mock_async_client_with_stream(
        _FakeStreamResponse([], status_code=500, error_body=b"boom")
    )
    with patch(
        "utils.llm.providers.openai.get_settings", return_value=_settings()
    ), patch(
        "utils.llm.providers.openai.httpx.AsyncClient", return_value=client
    ):
        provider = OpenAIProvider()
        with pytest.raises(LLMError, match="500"):
            async for _ in provider.generate_stream(prompt="hi"):
                pass


@pytest.mark.asyncio
async def test_openai_generate_stream_grounding_fallback() -> None:
    provider = OpenAIProvider.__new__(OpenAIProvider)
    provider.api_key = "sk-test"
    provider.default_model = "gpt-test"
    provider.timeout = 30
    provider.generate = AsyncMock(return_value={"response": "full", "model": "gpt-test"})
    chunks = [
        c
        async for c in provider.generate_stream(
            prompt="hi", use_google_search_grounding=True
        )
    ]
    assert chunks == ["full"]
    provider.generate.assert_awaited()


@pytest.mark.asyncio
async def test_anthropic_generate_stream_deltas() -> None:
    lines = [
        'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"Hi"}}',
        'data: {"type":"message_stop"}',
    ]
    client = _mock_async_client_with_stream(_FakeStreamResponse(lines))
    with patch(
        "utils.llm.providers.anthropic.get_settings", return_value=_settings()
    ), patch(
        "utils.llm.providers.anthropic.httpx.AsyncClient", return_value=client
    ):
        provider = AnthropicProvider()
        chunks = [c async for c in provider.generate_stream(prompt="hi", system="sys")]
    assert "".join(chunks) == "Hi"


@pytest.mark.asyncio
async def test_anthropic_generate_stream_http_error() -> None:
    client = _mock_async_client_with_stream(
        _FakeStreamResponse([], status_code=429, error_body=b"rate")
    )
    with patch(
        "utils.llm.providers.anthropic.get_settings", return_value=_settings()
    ), patch(
        "utils.llm.providers.anthropic.httpx.AsyncClient", return_value=client
    ):
        provider = AnthropicProvider()
        with pytest.raises(LLMError, match="429"):
            async for _ in provider.generate_stream(prompt="hi"):
                pass


@pytest.mark.asyncio
async def test_anthropic_generate_stream_grounding_fallback() -> None:
    provider = AnthropicProvider.__new__(AnthropicProvider)
    provider.api_key = "sk-ant-test"
    provider.default_model = "claude-test"
    provider.timeout = 30
    provider.generate = AsyncMock(return_value={"response": "grounded", "model": "claude-test"})
    chunks = [
        c
        async for c in provider.generate_stream(
            prompt="hi", use_google_search_grounding=True
        )
    ]
    assert chunks == ["grounded"]


@pytest.mark.asyncio
async def test_ollama_generate_stream_deltas() -> None:
    lines = [
        json.dumps({"message": {"content": "a"}, "done": False}),
        json.dumps({"message": {"content": "b"}, "done": True}),
    ]
    client = _mock_async_client_with_stream(_FakeStreamResponse(lines))
    with patch(
        "utils.llm.providers.ollama.get_settings", return_value=_settings()
    ), patch(
        "utils.llm.providers.ollama.httpx.AsyncClient", return_value=client
    ):
        provider = OllamaProvider()
        chunks = [c async for c in provider.generate_stream(prompt="hi", system="sys")]
    assert "".join(chunks) == "ab"


@pytest.mark.asyncio
async def test_ollama_generate_stream_http_error() -> None:
    client = _mock_async_client_with_stream(
        _FakeStreamResponse([], status_code=502, error_body=b"bad gateway")
    )
    with patch(
        "utils.llm.providers.ollama.get_settings", return_value=_settings()
    ), patch(
        "utils.llm.providers.ollama.httpx.AsyncClient", return_value=client
    ):
        provider = OllamaProvider()
        with pytest.raises(LLMError, match="502"):
            async for _ in provider.generate_stream(prompt="hi"):
                pass


@pytest.mark.asyncio
async def test_gemini_generate_stream_google_ai() -> None:
    with patch(
        "utils.llm.providers.gemini.get_settings", return_value=_settings()
    ):
        provider = GeminiProvider()

    async def _fake_stream(**_kwargs: Any) -> AsyncIterator[str]:
        yield "one"
        yield "two"

    with patch.object(provider, "_stream_google_ai", _fake_stream):
        chunks = [c async for c in provider.generate_stream(prompt="hi", system="sys")]
    assert chunks == ["one", "two"]


@pytest.mark.asyncio
async def test_gemini_stream_sync_iterator() -> None:
    with patch(
        "utils.llm.providers.gemini.get_settings", return_value=_settings()
    ):
        provider = GeminiProvider()

    class _Chunk:
        def __init__(self, text: str) -> None:
            self.text = text

    def _factory():
        return iter([_Chunk("A"), _Chunk("B")])

    chunks = [
        c
        async for c in provider._stream_sync_iterator(
            iterator_factory=_factory,
            service="gemini",
            model_to_use="m",
        )
    ]
    assert chunks == ["A", "B"]


@pytest.mark.asyncio
async def test_gemini_stream_sync_iterator_raises() -> None:
    with patch(
        "utils.llm.providers.gemini.get_settings", return_value=_settings()
    ):
        provider = GeminiProvider()

    def _factory():
        raise RuntimeError("stream boom")
        yield  # pragma: no cover

    with pytest.raises(LLMError, match="stream"):
        async for _ in provider._stream_sync_iterator(
            iterator_factory=_factory,
            service="gemini",
            model_to_use="m",
        ):
            pass


@pytest.mark.asyncio
async def test_llm_client_generate_stream_routes() -> None:
    fake_provider = MagicMock()

    async def _gen_stream(*_args: Any, **_kwargs: Any) -> AsyncIterator[str]:
        yield "x"

    fake_provider.generate_stream = _gen_stream
    fake_provider.name = "openai"

    with patch(
        "utils.llm.client.get_settings",
        return_value=_settings(llm_provider="openai"),
    ), patch(
        "utils.llm.client.create_provider", return_value=fake_provider
    ):
        client = LLMClient()
        chunks = [c async for c in client.generate_stream(prompt="hi", provider="openai")]
    assert chunks == ["x"]


class _Chunk:
    def __init__(self, text: str) -> None:
        self.text = text


def _gemini_provider(**overrides: Any) -> GeminiProvider:
    with patch(
        "utils.llm.providers.gemini.get_settings", return_value=_settings(**overrides)
    ):
        return GeminiProvider()


def test_gemini_chunk_text_variants() -> None:
    assert GeminiProvider._chunk_text(_Chunk("hello")) == "hello"
    assert GeminiProvider._chunk_text(_Chunk("")) == ""
    assert GeminiProvider._chunk_text(object()) == ""

    class _ExplodingChunk:
        @property
        def text(self) -> str:
            raise RuntimeError("no text attr")

    assert GeminiProvider._chunk_text(_ExplodingChunk()) == ""


@pytest.mark.asyncio
async def test_gemini_stream_sync_iterator_wraps_errors() -> None:
    provider = _gemini_provider()

    def _factory_boom():
        def _gen():
            yield _Chunk("partial")
            raise RuntimeError("stream exploded")

        return _gen()

    with pytest.raises(LLMError, match="stream exploded"):
        _ = [
            c
            async for c in provider._stream_sync_iterator(
                iterator_factory=_factory_boom,
                service="gemini",
                model_to_use="m",
            )
        ]


@pytest.mark.asyncio
async def test_gemini_stream_sync_iterator_reraises_llm_error() -> None:
    provider = _gemini_provider()
    sentinel_error = LLMError("quota hit", provider="gemini")

    def _factory():
        def _gen():
            yield _Chunk("partial")
            raise sentinel_error

        return _gen()

    with pytest.raises(LLMError) as excinfo:
        _ = [
            c
            async for c in provider._stream_sync_iterator(
                iterator_factory=_factory,
                service="gemini",
                model_to_use="m",
            )
        ]
    assert excinfo.value is sentinel_error


@pytest.mark.asyncio
async def test_gemini_stream_google_ai_requires_key() -> None:
    provider = _gemini_provider(gemini_api_key=None)
    provider.api_key = None
    with pytest.raises(LLMError) as excinfo:
        _ = [
            c
            async for c in provider._stream_google_ai(
                prompt="hi",
                model=None,
                system=None,
                temperature=0.7,
                max_tokens=100,
                user_api_key=None,
            )
        ]
    assert excinfo.value.status_code == 401


@pytest.mark.asyncio
async def test_gemini_stream_google_ai_yields_chunks() -> None:
    provider = _gemini_provider()
    fake_client = MagicMock()
    fake_client.models.generate_content_stream = MagicMock(
        return_value=iter([_Chunk("a"), _Chunk("b")])
    )
    with patch("google.genai.Client", return_value=fake_client):
        chunks = [
            c
            async for c in provider._stream_google_ai(
                prompt="hi",
                model="gemini-test",
                system="sys",
                temperature=0.7,
                max_tokens=100,
                user_api_key="user-key",
            )
        ]
    assert chunks == ["a", "b"]
    assert fake_client.models.generate_content_stream.call_args.kwargs["model"] == "gemini-test"


@pytest.mark.asyncio
async def test_gemini_stream_vertex_ai_yields_chunks() -> None:
    provider = _gemini_provider(use_vertex_ai=True, vertex_ai_project="proj-1")
    assert provider.use_vertex_ai is True
    fake_client = MagicMock()
    fake_client.models.generate_content_stream = MagicMock(
        return_value=iter([_Chunk("v1"), _Chunk("v2")])
    )
    with patch("google.genai.Client", return_value=fake_client) as client_ctor:
        chunks = [
            c
            async for c in provider._stream_vertex_ai(
                prompt="hi",
                model=None,
                system=None,
                temperature=0.7,
                max_tokens=100,
            )
        ]
    assert chunks == ["v1", "v2"]
    assert client_ctor.call_args.kwargs["vertexai"] is True
    assert client_ctor.call_args.kwargs["project"] == "proj-1"


@pytest.mark.asyncio
async def test_gemini_generate_routes_to_vertex() -> None:
    provider = _gemini_provider(use_vertex_ai=True, vertex_ai_project="proj-1")
    with patch.object(
        provider,
        "_generate_with_vertex_ai",
        AsyncMock(return_value={"response": "vertex-result"}),
    ) as vertex_mock:
        result = await provider.generate(
            prompt="hi", model="m1", use_google_search_grounding=True
        )
    assert result == {"response": "vertex-result"}
    assert vertex_mock.await_args.kwargs["model"] == "m1"
    assert vertex_mock.await_args.kwargs["use_google_search_grounding"] is True


@pytest.mark.asyncio
async def test_gemini_generate_stream_grounding_debug_and_vertex_branch() -> None:
    provider = _gemini_provider()

    async def _fake_google(**_kwargs: Any) -> AsyncIterator[str]:
        yield "g1"

    with patch.object(provider, "_stream_google_ai", _fake_google):
        chunks = [
            c
            async for c in provider.generate_stream(
                prompt="hi", use_google_search_grounding=True
            )
        ]
    assert chunks == ["g1"]

    provider.use_vertex_ai = True

    async def _fake_vertex(**_kwargs: Any) -> AsyncIterator[str]:
        yield "v1"

    with patch.object(provider, "_stream_vertex_ai", _fake_vertex):
        chunks = [c async for c in provider.generate_stream(prompt="hi")]
    assert chunks == ["v1"]


def test_gemini_config_grounding_tools() -> None:
    cfg = GeminiProvider._build_generate_config(
        temperature=0.7,
        max_tokens=100,
        use_google_search_grounding=True,
        model="gemini-test",
        system=None,
    )
    assert cfg.tools is not None
    assert cfg.system_instruction is None


# ---------------------------------------------------------------------------
# Provider branch coverage (error paths)
# ---------------------------------------------------------------------------


def _post_client(status_code: int = 200, payload: dict | None = None, exc=None):
    client = AsyncMock()
    if exc is not None:
        client.post = AsyncMock(side_effect=exc)
    else:
        response = MagicMock()
        response.status_code = status_code
        response.text = "err-body"
        response.json = MagicMock(return_value=payload or {})
        client.post = AsyncMock(return_value=response)
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    return client


@pytest.mark.asyncio
async def test_openai_extract_responses_text_skips_non_dict_items() -> None:
    from utils.llm.providers.openai import _extract_responses_text

    data = {
        "output": [
            "junk",
            {"type": "message", "content": [{"type": "output_text", "text": "extracted"}]},
        ]
    }
    assert _extract_responses_text(data) == "extracted"
    assert _extract_responses_text({"output_text": " direct "}) == " direct "
    assert _extract_responses_text({}) == ""


@pytest.mark.asyncio
async def test_openai_generate_empty_choices_raises() -> None:
    client = _post_client(payload={"choices": []})
    with patch(
        "utils.llm.providers.openai.get_settings", return_value=_settings()
    ), patch("utils.llm.providers.openai.httpx.AsyncClient", return_value=client):
        provider = OpenAIProvider()
        with pytest.raises(LLMError, match="empty choices"):
            await provider.generate(prompt="hi")


@pytest.mark.asyncio
async def test_openai_stream_no_key_401() -> None:
    provider = OpenAIProvider.__new__(OpenAIProvider)
    provider.api_key = None
    provider.default_model = "gpt-test"
    provider.timeout = 30
    with pytest.raises(LLMError) as excinfo:
        _ = [c async for c in provider.generate_stream(prompt="hi")]
    assert excinfo.value.status_code == 401


@pytest.mark.asyncio
async def test_openai_stream_grounded_empty_text_yields_nothing() -> None:
    provider = OpenAIProvider.__new__(OpenAIProvider)
    provider.api_key = "sk-test"
    provider.default_model = "gpt-test"
    provider.timeout = 30
    provider.generate = AsyncMock(return_value={"response": "", "model": "gpt-test"})
    chunks = [
        c
        async for c in provider.generate_stream(
            prompt="hi", use_google_search_grounding=True
        )
    ]
    assert chunks == []


@pytest.mark.asyncio
async def test_openai_stream_skips_bad_json_and_empty_choices() -> None:
    lines = [
        "data: not-json",
        'data: {"choices": []}',
        'data: {"choices":[{"delta":{"content":"ok"}}]}',
        "data: [DONE]",
    ]
    client = _mock_async_client_with_stream(_FakeStreamResponse(lines))
    with patch(
        "utils.llm.providers.openai.get_settings", return_value=_settings()
    ), patch("utils.llm.providers.openai.httpx.AsyncClient", return_value=client):
        provider = OpenAIProvider()
        chunks = [c async for c in provider.generate_stream(prompt="hi")]
    assert chunks == ["ok"]


@pytest.mark.asyncio
async def test_openai_stream_transport_error_wrapped() -> None:
    client = _mock_async_client_with_stream(_FakeStreamResponse([]))
    client.stream = MagicMock(side_effect=RuntimeError("socket reset"))
    with patch(
        "utils.llm.providers.openai.get_settings", return_value=_settings()
    ), patch("utils.llm.providers.openai.httpx.AsyncClient", return_value=client):
        provider = OpenAIProvider()
        with pytest.raises(LLMError, match="socket reset"):
            _ = [c async for c in provider.generate_stream(prompt="hi")]


@pytest.mark.asyncio
async def test_openai_web_search_old_family_includes_temperature() -> None:
    client = _post_client(payload={"output_text": "grounded answer"})
    with patch(
        "utils.llm.providers.openai.get_settings", return_value=_settings()
    ), patch("utils.llm.providers.openai.httpx.AsyncClient", return_value=client):
        provider = OpenAIProvider()
        result = await provider.generate(
            prompt="hi", model="gpt-4o", use_google_search_grounding=True, temperature=0.3
        )
    assert result["response"] == "grounded answer"
    payload = client.post.call_args.kwargs["json"]
    assert payload["temperature"] == 0.3


@pytest.mark.asyncio
async def test_anthropic_stream_no_key_401() -> None:
    provider = AnthropicProvider.__new__(AnthropicProvider)
    provider.api_key = None
    provider.default_model = "claude-test"
    provider.timeout = 30
    with pytest.raises(LLMError) as excinfo:
        _ = [c async for c in provider.generate_stream(prompt="hi")]
    assert excinfo.value.status_code == 401


@pytest.mark.asyncio
async def test_anthropic_stream_skips_empty_and_bad_json_lines() -> None:
    lines = [
        "data: ",
        "data: not-json",
        'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"Hi"}}',
        "data: [DONE]",
    ]
    client = _mock_async_client_with_stream(_FakeStreamResponse(lines))
    with patch(
        "utils.llm.providers.anthropic.get_settings", return_value=_settings()
    ), patch("utils.llm.providers.anthropic.httpx.AsyncClient", return_value=client):
        provider = AnthropicProvider()
        chunks = [c async for c in provider.generate_stream(prompt="hi")]
    assert chunks == ["Hi"]


@pytest.mark.asyncio
async def test_anthropic_stream_transport_error_wrapped() -> None:
    client = _mock_async_client_with_stream(_FakeStreamResponse([]))
    client.stream = MagicMock(side_effect=RuntimeError("conn reset"))
    with patch(
        "utils.llm.providers.anthropic.get_settings", return_value=_settings()
    ), patch("utils.llm.providers.anthropic.httpx.AsyncClient", return_value=client):
        provider = AnthropicProvider()
        with pytest.raises(LLMError, match="conn reset"):
            _ = [c async for c in provider.generate_stream(prompt="hi")]


@pytest.mark.asyncio
async def test_ollama_generate_grounding_ignored() -> None:
    client = _post_client(
        payload={"message": {"content": "local answer"}, "done": True}
    )
    with patch(
        "utils.llm.providers.ollama.get_settings", return_value=_settings()
    ), patch("utils.llm.providers.ollama.httpx.AsyncClient", return_value=client):
        provider = OllamaProvider()
        result = await provider.generate(
            prompt="hi", use_google_search_grounding=True
        )
    assert result["response"] == "local answer"


@pytest.mark.asyncio
async def test_ollama_stream_grounding_ignored_and_bad_json_skip() -> None:
    lines = [
        "not-json",
        json.dumps({"message": {"content": "a"}, "done": False}),
        json.dumps({"message": {"content": "b"}, "done": True}),
    ]
    client = _mock_async_client_with_stream(_FakeStreamResponse(lines))
    with patch(
        "utils.llm.providers.ollama.get_settings", return_value=_settings()
    ), patch("utils.llm.providers.ollama.httpx.AsyncClient", return_value=client):
        provider = OllamaProvider()
        chunks = [
            c
            async for c in provider.generate_stream(
                prompt="hi", use_google_search_grounding=True
            )
        ]
    assert "".join(chunks) == "ab"


@pytest.mark.asyncio
async def test_ollama_stream_transport_error_wrapped() -> None:
    client = _mock_async_client_with_stream(_FakeStreamResponse([]))
    client.stream = MagicMock(side_effect=RuntimeError("refused"))
    with patch(
        "utils.llm.providers.ollama.get_settings", return_value=_settings()
    ), patch("utils.llm.providers.ollama.httpx.AsyncClient", return_value=client):
        provider = OllamaProvider()
        with pytest.raises(LLMError, match="refused"):
            _ = [c async for c in provider.generate_stream(prompt="hi")]


@pytest.mark.asyncio
async def test_openai_stream_skips_non_data_lines() -> None:
    lines = [
        "event: ping",
        "data: {\"choices\":[{\"delta\":{\"content\":\"ok\"}}]}",
        "data: [DONE]",
    ]
    client = _mock_async_client_with_stream(_FakeStreamResponse(lines))
    with patch(
        "utils.llm.providers.openai.get_settings", return_value=_settings()
    ), patch("utils.llm.providers.openai.httpx.AsyncClient", return_value=client):
        provider = OpenAIProvider()
        chunks = [c async for c in provider.generate_stream(prompt="hi")]
    assert chunks == ["ok"]


@pytest.mark.asyncio
async def test_anthropic_stream_skips_non_data_lines() -> None:
    lines = [
        "event: ping",
        'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"Hi"}}',
        "data: [DONE]",
    ]
    client = _mock_async_client_with_stream(_FakeStreamResponse(lines))
    with patch(
        "utils.llm.providers.anthropic.get_settings", return_value=_settings()
    ), patch("utils.llm.providers.anthropic.httpx.AsyncClient", return_value=client):
        provider = AnthropicProvider()
        chunks = [c async for c in provider.generate_stream(prompt="hi")]
    assert chunks == ["Hi"]


@pytest.mark.asyncio
async def test_ollama_stream_skips_empty_lines() -> None:
    lines = [
        "",
        json.dumps({"message": {"content": "a"}, "done": True}),
    ]
    client = _mock_async_client_with_stream(_FakeStreamResponse(lines))
    with patch(
        "utils.llm.providers.ollama.get_settings", return_value=_settings()
    ), patch("utils.llm.providers.ollama.httpx.AsyncClient", return_value=client):
        provider = OllamaProvider()
        chunks = [c async for c in provider.generate_stream(prompt="hi")]
    assert chunks == ["a"]


@pytest.mark.asyncio
async def test_gemini_generate_routes_to_google_ai() -> None:
    provider = GeminiProvider.__new__(GeminiProvider)
    provider.use_vertex_ai = False
    provider._generate_with_google_ai = AsyncMock(return_value={"response": "google"})
    result = await provider.generate(prompt="hi")
    assert result == {"response": "google"}
    provider._generate_with_google_ai.assert_awaited_once()
