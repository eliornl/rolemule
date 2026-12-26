"""Unit tests for DeepSeek + GLM (OpenAI-compatible) providers."""

from __future__ import annotations

import json
import traceback
from typing import Any, AsyncIterator, List
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from utils.llm.errors import LLMError
from utils.llm.providers.openai_compatible import (
    CustomProvider,
    DeepSeekProvider,
    GlmProvider,
    KimiProvider,
    HuggingFaceProvider,
    MetaProvider,
)

_MOD = "utils.llm.providers.openai_compatible"


def _settings(**overrides: Any) -> MagicMock:
    base = dict(
        deepseek_api_key="sk-deepseek-test",
        deepseek_model="deepseek-flash",
        glm_api_key="glm-test-key",
        glm_model="glm-5.3-flash",
        meta_api_key="meta-test-key",
        meta_model="muse-spark-1.3",
        kimi_api_key="sk-kimi-test",
        kimi_model="kimi-k3.1-pro",
        huggingface_api_key="hf_testtoken",
        huggingface_model="deepseek-ai/DeepSeek-V4.1-Flash",
        custom_api_key="test-custom-server-key",
        custom_api_base_url="http://localhost:8317/v1",
        custom_model="test-model",
    )
    base.update(overrides)
    return MagicMock(**base)


def _mock_client() -> AsyncMock:
    response = MagicMock()
    response.status_code = 200
    response.json = MagicMock(
        return_value={"choices": [{"message": {"content": "hello"}}]}
    )
    client = AsyncMock()
    client.post = AsyncMock(return_value=response)
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    return client


class _FakeStreamResponse:
    def __init__(self, lines: List[str]) -> None:
        self.status_code = 200
        self._lines = lines

    async def aiter_lines(self) -> AsyncIterator[str]:
        for line in self._lines:
            yield line

    async def __aenter__(self) -> "_FakeStreamResponse":
        return self

    async def __aexit__(self, *args: Any) -> bool:
        return False


@pytest.mark.asyncio
async def test_deepseek_generate_disables_thinking_and_keeps_temperature() -> None:
    client = _mock_client()
    with patch(f"{_MOD}.get_settings", return_value=_settings()), patch(
        f"{_MOD}.httpx.AsyncClient", return_value=client
    ):
        result = await DeepSeekProvider().generate(prompt="hi", system="sys")
    assert result["response"] == "hello"
    assert result["model"] == "deepseek-flash"
    url = client.post.call_args[0][0]
    payload = client.post.call_args[1]["json"]
    headers = client.post.call_args[1]["headers"]
    assert url == "https://api.deepseek.com/chat/completions"
    assert headers["Authorization"] == "Bearer sk-deepseek-test"
    assert payload["thinking"] == {"type": "disabled"}
    assert payload["temperature"] == 0.7
    assert payload["max_tokens"] == 16000


@pytest.mark.asyncio
async def test_deepseek_grounding_ignored_no_tools() -> None:
    client = _mock_client()
    with patch(f"{_MOD}.get_settings", return_value=_settings()), patch(
        f"{_MOD}.httpx.AsyncClient", return_value=client
    ):
        await DeepSeekProvider().generate(
            prompt="hi", use_google_search_grounding=True
        )
    assert "tools" not in client.post.call_args[1]["json"]


@pytest.mark.asyncio
async def test_glm_forced_thinking_uses_low_reasoning_effort() -> None:
    client = _mock_client()
    with patch(
        f"{_MOD}.get_settings", return_value=_settings(glm_model="glm-5.4")
    ), patch(f"{_MOD}.httpx.AsyncClient", return_value=client):
        await GlmProvider().generate(prompt="hi", temperature=1.5)
    payload = client.post.call_args[1]["json"]
    assert payload["reasoning_effort"] == "low"
    assert "thinking" not in payload
    assert payload["temperature"] == 1.0  # clamped to Z.ai range [0, 1]


@pytest.mark.asyncio
async def test_glm_47_disables_thinking_and_supports_web_search() -> None:
    client = _mock_client()
    with patch(
        f"{_MOD}.get_settings", return_value=_settings(glm_model="glm-4.7")
    ), patch(f"{_MOD}.httpx.AsyncClient", return_value=client):
        await GlmProvider().generate(
            prompt="research Acme", use_google_search_grounding=True
        )
    payload = client.post.call_args[1]["json"]
    assert payload["thinking"] == {"type": "disabled"}
    assert payload["tools"][0]["type"] == "web_search"
    assert payload["tools"][0]["web_search"]["enable"] is True


@pytest.mark.asyncio
async def test_deepseek_stream_ignores_reasoning_content() -> None:
    lines = [
        "data: " + json.dumps({"choices": [{"delta": {"reasoning_content": "hmm"}}]}),
        "data: " + json.dumps({"choices": [{"delta": {"content": "hel"}}]}),
        "data: " + json.dumps({"choices": [{"delta": {"content": "lo"}}]}),
        "data: [DONE]",
    ]
    client = AsyncMock()
    client.stream = MagicMock(return_value=_FakeStreamResponse(lines))
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    with patch(f"{_MOD}.get_settings", return_value=_settings()), patch(
        f"{_MOD}.httpx.AsyncClient", return_value=client
    ):
        chunks = [c async for c in DeepSeekProvider().generate_stream(prompt="hi")]
    assert "".join(chunks) == "hello"


@pytest.mark.asyncio
async def test_missing_key_raises_non_retryable_401() -> None:
    with patch(
        f"{_MOD}.get_settings", return_value=_settings(deepseek_api_key=None)
    ):
        with pytest.raises(LLMError) as excinfo:
            await DeepSeekProvider().generate(prompt="hi")
    assert excinfo.value.status_code == 401
    assert excinfo.value.retryable is False


@pytest.mark.asyncio
async def test_meta_minimal_reasoning_effort_no_temperature() -> None:
    client = _mock_client()
    with patch(f"{_MOD}.get_settings", return_value=_settings()), patch(
        f"{_MOD}.httpx.AsyncClient", return_value=client
    ):
        result = await MetaProvider().generate(prompt="hi", temperature=0.2)
    assert result["model"] == "muse-spark-1.3"
    url = client.post.call_args[0][0]
    payload = client.post.call_args[1]["json"]
    assert url == "https://api.meta.ai/v1/chat/completions"
    assert payload["reasoning_effort"] == "minimal"
    assert "temperature" not in payload


@pytest.mark.asyncio
async def test_kimi_low_reasoning_effort_no_temperature() -> None:
    client = _mock_client()
    with patch(f"{_MOD}.get_settings", return_value=_settings()), patch(
        f"{_MOD}.httpx.AsyncClient", return_value=client
    ):
        result = await KimiProvider().generate(prompt="hi", temperature=0.2)
    assert result["model"] == "kimi-k3.1-pro"
    url = client.post.call_args[0][0]
    payload = client.post.call_args[1]["json"]
    assert url == "https://api.moonshot.ai/v1/chat/completions"
    assert payload["reasoning_effort"] == "low"
    assert "temperature" not in payload  # K3 fixes temperature at 1.0


@pytest.mark.asyncio
async def test_huggingface_generate_passthrough_params() -> None:
    client = _mock_client()
    with patch(f"{_MOD}.get_settings", return_value=_settings()), patch(
        f"{_MOD}.httpx.AsyncClient", return_value=client
    ):
        result = await HuggingFaceProvider().generate(prompt="hi")
    assert result["model"] == "deepseek-ai/DeepSeek-V4.1-Flash"
    url = client.post.call_args[0][0]
    payload = client.post.call_args[1]["json"]
    headers = client.post.call_args[1]["headers"]
    assert url == "https://router.huggingface.co/v1/chat/completions"
    assert headers["Authorization"] == "Bearer hf_testtoken"
    assert payload["temperature"] == 0.7
    assert payload["max_tokens"] == 16000


@pytest.mark.asyncio
async def test_health_check_no_key_and_ok() -> None:
    with patch(f"{_MOD}.get_settings", return_value=_settings(glm_api_key=None)):
        assert await GlmProvider().health_check() is True

    client = _mock_client()
    client.get = AsyncMock(return_value=MagicMock(status_code=200))
    with patch(f"{_MOD}.get_settings", return_value=_settings()), patch(
        f"{_MOD}.httpx.AsyncClient", return_value=client
    ):
        assert await DeepSeekProvider().health_check() is True


@pytest.mark.asyncio
async def test_generate_http_error_raises_with_status() -> None:
    client = _mock_client()
    client.post = AsyncMock(
        return_value=MagicMock(status_code=401, text="invalid api key")
    )
    with patch(f"{_MOD}.get_settings", return_value=_settings()), patch(
        f"{_MOD}.httpx.AsyncClient", return_value=client
    ):
        with pytest.raises(LLMError) as excinfo:
            await DeepSeekProvider().generate(prompt="hi")
    assert excinfo.value.status_code == 401
    assert "401" in str(excinfo.value)


@pytest.mark.asyncio
async def test_generate_empty_choices_raises() -> None:
    client = _mock_client()
    response = MagicMock()
    response.status_code = 200
    response.json = MagicMock(return_value={"choices": []})
    client.post = AsyncMock(return_value=response)
    with patch(f"{_MOD}.get_settings", return_value=_settings()), patch(
        f"{_MOD}.httpx.AsyncClient", return_value=client
    ):
        with pytest.raises(LLMError, match="empty choices"):
            await DeepSeekProvider().generate(prompt="hi")


@pytest.mark.asyncio
async def test_generate_transport_error_wrapped_via_fail() -> None:
    client = _mock_client()
    client.post = AsyncMock(side_effect=RuntimeError("connection reset"))
    with patch(f"{_MOD}.get_settings", return_value=_settings()), patch(
        f"{_MOD}.httpx.AsyncClient", return_value=client
    ):
        with pytest.raises(LLMError, match="connection reset") as excinfo:
            await DeepSeekProvider().generate(prompt="hi")
    assert excinfo.value.provider == "deepseek"
    assert isinstance(excinfo.value.original_error, RuntimeError)


@pytest.mark.asyncio
async def test_glm_grounded_stream_delegates_to_generate() -> None:
    client = _mock_client()
    with patch(f"{_MOD}.get_settings", return_value=_settings()), patch(
        f"{_MOD}.httpx.AsyncClient", return_value=client
    ):
        chunks = [
            c
            async for c in GlmProvider().generate_stream(
                prompt="hi", use_google_search_grounding=True
            )
        ]
    assert chunks == ["hello"]


@pytest.mark.asyncio
async def test_stream_http_error_includes_body() -> None:
    error_response = MagicMock()
    error_response.status_code = 500
    error_response.aread = AsyncMock(return_value=b"server boom")
    client = AsyncMock()
    client.stream = MagicMock(return_value=_FakeStreamResponse([]))
    # Replace the fake's internals with the error response shape.
    fake = _FakeStreamResponse([])
    fake.status_code = 500
    fake.aread = AsyncMock(return_value=b"server boom")
    client.stream = MagicMock(return_value=fake)
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    with patch(f"{_MOD}.get_settings", return_value=_settings()), patch(
        f"{_MOD}.httpx.AsyncClient", return_value=client
    ):
        with pytest.raises(LLMError) as excinfo:
            _ = [c async for c in DeepSeekProvider().generate_stream(prompt="hi")]
    assert excinfo.value.status_code == 500
    assert "server boom" in str(excinfo.value)


@pytest.mark.asyncio
async def test_stream_skips_bad_lines_and_empty_choices() -> None:
    lines = [
        "",
        "event: ping",
        "data: not-json",
        'data: {"choices": []}',
        'data: {"choices": [{"delta": {"content": "hi"}}]}',
        "data: [DONE]",
        'data: {"choices": [{"delta": {"content": "late"}}]}',
    ]
    client = AsyncMock()
    client.stream = MagicMock(return_value=_FakeStreamResponse(lines))
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    with patch(f"{_MOD}.get_settings", return_value=_settings()), patch(
        f"{_MOD}.httpx.AsyncClient", return_value=client
    ):
        chunks = [c async for c in DeepSeekProvider().generate_stream(prompt="hi")]
    assert chunks == ["hi"]


@pytest.mark.asyncio
async def test_stream_transport_error_wrapped_via_fail() -> None:
    client = AsyncMock()
    client.stream = MagicMock(side_effect=RuntimeError("stream reset"))
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    with patch(f"{_MOD}.get_settings", return_value=_settings()), patch(
        f"{_MOD}.httpx.AsyncClient", return_value=client
    ):
        with pytest.raises(LLMError, match="stream reset"):
            _ = [c async for c in DeepSeekProvider().generate_stream(prompt="hi")]


@pytest.mark.asyncio
async def test_health_check_429_and_transport_failure() -> None:
    client = _mock_client()
    client.get = AsyncMock(return_value=MagicMock(status_code=429))
    with patch(f"{_MOD}.get_settings", return_value=_settings()), patch(
        f"{_MOD}.httpx.AsyncClient", return_value=client
    ):
        assert await DeepSeekProvider().health_check() is True

    client.get = AsyncMock(side_effect=RuntimeError("unreachable"))
    with patch(f"{_MOD}.get_settings", return_value=_settings()), patch(
        f"{_MOD}.httpx.AsyncClient", return_value=client
    ):
        assert await DeepSeekProvider().health_check() is False


def test_meta_extra_params_unknown_model_is_empty() -> None:
    with patch(f"{_MOD}.get_settings", return_value=_settings()):
        assert MetaProvider()._extra_params("some-other-model") == {}


# ---------------------------------------------------------------------------
# Custom OpenAI-compatible provider
# ---------------------------------------------------------------------------


def test_custom_provider_normalizes_configuration() -> None:
    with patch(
        f"{_MOD}.get_settings",
        return_value=_settings(
            custom_api_base_url="  http://localhost:8317/v1///  ",
            custom_model="  test-model  ",
        ),
    ):
        provider = CustomProvider()

    assert provider.name == "custom"
    assert provider.default_model == "test-model"
    assert provider._chat_url == (
        "http://localhost:8317/v1/chat/completions"
    )
    assert provider._models_url == "http://localhost:8317/v1/models"


@pytest.mark.asyncio
async def test_custom_generate_uses_configured_endpoint() -> None:
    client = _mock_client()

    with patch(
        f"{_MOD}.get_settings", return_value=_settings()
    ), patch(f"{_MOD}.httpx.AsyncClient", return_value=client):
        result = await CustomProvider().generate(
            prompt="hi",
            system="sys",
            temperature=0.5,
            max_tokens=100,
        )

    assert result["response"] == "hello"
    assert result["model"] == "test-model"

    client.post.assert_awaited_once_with(
        "http://localhost:8317/v1/chat/completions",
        json={
            "model": "test-model",
            "messages": [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "hi"},
            ],
            "max_tokens": 100,
            "temperature": 0.5,
        },
        headers={
            "Authorization": "Bearer test-custom-server-key",
            "Content-Type": "application/json",
        },
    )


@pytest.mark.asyncio
async def test_custom_user_key_overrides_server_key() -> None:
    client = _mock_client()

    with patch(
        f"{_MOD}.get_settings", return_value=_settings()
    ), patch(f"{_MOD}.httpx.AsyncClient", return_value=client):
        await CustomProvider().generate(
            prompt="hi",
            user_api_key="test-custom-user-key",
        )

    headers = client.post.call_args.kwargs["headers"]
    assert headers["Authorization"] == "Bearer test-custom-user-key"


@pytest.mark.asyncio
async def test_custom_generate_json_mode() -> None:
    client = _mock_client()

    with patch(
        f"{_MOD}.get_settings", return_value=_settings()
    ), patch(f"{_MOD}.httpx.AsyncClient", return_value=client):
        await CustomProvider().generate(
            prompt="Return JSON",
            json_mode=True,
        )

    payload = client.post.call_args.kwargs["json"]
    assert payload["response_format"] == {"type": "json_object"}


@pytest.mark.asyncio
async def test_custom_generate_stream() -> None:
    lines = [
        'data: {"choices": [{"delta": {"content": "hel"}}]}',
        'data: {"choices": [{"delta": {"content": "lo"}}]}',
        "data: [DONE]",
    ]

    client = AsyncMock()
    client.stream = MagicMock(
        return_value=_FakeStreamResponse(lines)
    )

    with patch(
        f"{_MOD}.get_settings", return_value=_settings()
    ), patch(f"{_MOD}.httpx.AsyncClient", return_value=client):
        chunks = [
            chunk
            async for chunk in CustomProvider().generate_stream(
                prompt="hi",
                user_api_key="test-custom-user-key",
            )
        ]

    assert chunks == ["hel", "lo"]

    args = client.stream.call_args.args
    kwargs = client.stream.call_args.kwargs

    assert args == (
        "POST",
        "http://localhost:8317/v1/chat/completions",
    )
    assert kwargs["json"]["stream"] is True
    assert kwargs["json"]["model"] == "test-model"
    assert kwargs["headers"]["Authorization"] == (
        "Bearer test-custom-user-key"
    )


@pytest.mark.asyncio
async def test_custom_missing_key_raises_401() -> None:
    with patch(
        f"{_MOD}.get_settings",
        return_value=_settings(custom_api_key=None),
    ), patch(f"{_MOD}.httpx.AsyncClient") as client_cls:
        with pytest.raises(LLMError) as excinfo:
            await CustomProvider().generate(prompt="hi")

    assert excinfo.value.status_code == 401
    assert excinfo.value.retryable is False
    assert excinfo.value.provider == "custom"
    client_cls.assert_not_called()

@pytest.mark.asyncio
@pytest.mark.parametrize(
    "overrides,expected_message",
    [
        (
            {"custom_api_base_url": ""},
            "base URL is not configured",
        ),
        (
            {"custom_api_base_url": "ftp://localhost/v1"},
            "base URL is invalid",
        ),
        (
            {"custom_api_base_url": "http://localhost:99999/v1"},
            "base URL is invalid",
        ),
        (
            {"custom_api_base_url": "http://user:pass@localhost/v1"},
            "base URL is invalid",
        ),
        (
            {"custom_api_base_url": "http://localhost/v1?key=test"},
            "base URL is invalid",
        ),
        (
            {"custom_model": "   "},
            "model is not configured",
        ),
    ],
)
async def test_custom_invalid_configuration_blocks_requests(
    overrides, expected_message
) -> None:
    with patch(
        f"{_MOD}.get_settings",
        return_value=_settings(**overrides),
    ), patch(f"{_MOD}.httpx.AsyncClient") as client_cls:
        provider = CustomProvider()

        with pytest.raises(LLMError, match=expected_message) as excinfo:
            await provider.generate(prompt="hi")

        assert excinfo.value.provider == "custom"
        assert excinfo.value.retryable is False

        with pytest.raises(LLMError, match=expected_message):
            _ = [
                chunk
                async for chunk in provider.generate_stream(
                    prompt="hi"
                )
            ]

        assert await provider.health_check() is False
        client_cls.assert_not_called()


@pytest.mark.asyncio
async def test_custom_health_check_uses_configured_endpoint() -> None:
    client = _mock_client()
    client.get = AsyncMock(
        return_value=MagicMock(status_code=200)
    )

    with patch(
        f"{_MOD}.get_settings",
        return_value=_settings(),
    ), patch(f"{_MOD}.httpx.AsyncClient", return_value=client):
        assert await CustomProvider().health_check() is True

    assert client.get.call_args.args[0] == (
        "http://localhost:8317/v1/models"
    )
    assert client.get.call_args.kwargs["headers"]["Authorization"] == (
        "Bearer test-custom-server-key"
    )


@pytest.mark.asyncio
async def test_custom_generate_error_does_not_expose_credentials() -> None:
    secret = "test-custom-sensitive-key-123456"
    client = _mock_client()
    client.post = AsyncMock(
        return_value=MagicMock(
            status_code=429,
            text=f"Gateway rejected credential: {secret}",
            headers={"retry-after": "30"},
        )
    )

    with patch(f"{_MOD}.get_settings", return_value=_settings()), patch(
        f"{_MOD}.httpx.AsyncClient", return_value=client
    ):
        with pytest.raises(LLMError) as excinfo:
            await CustomProvider().generate(
                prompt="hi",
                user_api_key=secret,
            )

    error = excinfo.value
    assert error.status_code == 429
    assert error.provider == "custom"
    assert error.retryable is True
    assert error.retry_after == 30.0
    assert secret not in str(error)
    assert secret not in repr(error)



@pytest.mark.asyncio
async def test_custom_stream_error_does_not_expose_credentials() -> None:
    secret = "test-custom-stream-secret-123456"

    fake = _FakeStreamResponse([])
    fake.status_code = 429
    fake.headers = {"retry-after": "30"}
    fake.aread = AsyncMock(
        return_value=f"Gateway rejected credential: {secret}".encode()
    )

    client = AsyncMock()
    client.stream = MagicMock(return_value=fake)

    with patch(f"{_MOD}.get_settings", return_value=_settings()), patch(
        f"{_MOD}.httpx.AsyncClient", return_value=client
    ):
        with pytest.raises(LLMError) as excinfo:
            _ = [
                chunk
                async for chunk in CustomProvider().generate_stream(
                    prompt="hi",
                    user_api_key=secret,
                )
            ]

    error = excinfo.value
    assert error.status_code == 429
    assert error.provider == "custom"
    assert error.retryable is True
    assert error.retry_after == 30.0
    assert secret not in str(error)
    assert secret not in repr(error)



@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize(
    "error_type, expected_retryable",
    [
        (httpx.ConnectError, True),
        (httpx.ReadTimeout, True),
        (ValueError, False),
    ],
)
async def test_custom_transport_error_does_not_expose_credentials(
    error_type, expected_retryable, streaming, caplog
) -> None:
    secret = "test-custom-transport-secret-123456"
    client = _mock_client()
    failure = error_type(f"Request failed: {secret}")

    client.post = AsyncMock(side_effect=failure)
    client.stream = MagicMock(side_effect=failure)

    with patch(f"{_MOD}.get_settings", return_value=_settings()), patch(
        f"{_MOD}.httpx.AsyncClient", return_value=client
    ):
        provider = CustomProvider()

        with pytest.raises(LLMError) as excinfo:
            if streaming:
                _ = [
                    chunk
                    async for chunk in provider.generate_stream(
                        prompt="hi",
                        user_api_key=secret,
                    )
                ]
            else:
                await provider.generate(
                    prompt="hi",
                    user_api_key=secret,
                )

    error = excinfo.value
    assert error.provider == "custom"
    assert error.retryable is expected_retryable
    assert error.original_error is None
    assert error.__context__ is None
    assert error.__cause__ is None
    assert secret not in str(error)
    assert secret not in repr(error)
    assert secret not in caplog.text
    assert secret not in "".join(
        traceback.format_exception(error)
    )


@pytest.mark.asyncio
async def test_custom_malformed_stream_does_not_expose_credentials(
    caplog,
) -> None:
    secret = "test-custom-malformed-secret-123456"
    caplog.set_level("DEBUG", logger=_MOD)

    fake = _FakeStreamResponse(
        [
            f"data: invalid-json-{secret}",
            'data: {"choices":[{"delta":{"content":"hello"}}]}',
            "data: [DONE]",
        ]
    )

    client = AsyncMock()
    client.stream = MagicMock(return_value=fake)

    with patch(f"{_MOD}.get_settings", return_value=_settings()), patch(
        f"{_MOD}.httpx.AsyncClient", return_value=client
    ):
        chunks = [
            chunk
            async for chunk in CustomProvider().generate_stream(
                prompt="hi",
                user_api_key=secret,
            )
        ]

    assert "".join(chunks) == "hello"
    assert secret not in caplog.text


@pytest.mark.asyncio
async def test_custom_health_check_does_not_expose_credentials(
    caplog,
) -> None:
    secret = "test-custom-health-secret-123456"
    client = _mock_client()

    client.get = AsyncMock(
        side_effect=httpx.ConnectError(
            f"Gateway connection failed: {secret}"
        )
    )

    with patch(
        f"{_MOD}.get_settings",
        return_value=_settings(custom_api_key=secret),
    ), patch(
        f"{_MOD}.httpx.AsyncClient",
        return_value=client,
    ):
        result = await CustomProvider().health_check()

    assert result is False
    assert secret not in caplog.text


@pytest.mark.asyncio
async def test_custom_midstream_error_does_not_expose_credentials(
    caplog,
) -> None:
    secret = "test-custom-midstream-secret-123456"

    async def broken_stream():
        yield 'data: {"choices":[{"delta":{"content":"hello"}}]}'
        raise httpx.ReadTimeout(f"Stream interrupted: {secret}")

    fake = _FakeStreamResponse([])
    fake.aiter_lines = broken_stream

    client = AsyncMock()
    client.stream = MagicMock(return_value=fake)
    chunks = []

    with patch(f"{_MOD}.get_settings", return_value=_settings()), patch(
        f"{_MOD}.httpx.AsyncClient", return_value=client
    ):
        with pytest.raises(LLMError) as excinfo:
            async for chunk in CustomProvider().generate_stream(
                prompt="hi",
                user_api_key=secret,
            ):
                chunks.append(chunk)

    error = excinfo.value

    assert "".join(chunks) == "hello"
    assert error.provider == "custom"
    assert error.retryable is True
    assert error.original_error is None
    assert error.__context__ is None
    assert error.__cause__ is None
    assert secret not in str(error)
    assert secret not in repr(error)
    assert secret not in caplog.text
    assert secret not in "".join(traceback.format_exception(error))
