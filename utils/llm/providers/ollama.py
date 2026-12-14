"""Ollama local / self-hosted chat provider (httpx async)."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from time import perf_counter
from typing import Any, AsyncIterator, Dict, Optional
from urllib.parse import urljoin

import httpx

from config.settings import get_settings
from utils.llm.constants import (
    DEFAULT_MAX_TOKENS,
    DEFAULT_TEMPERATURE,
    HTTP_CONNECT_TIMEOUT,
)
from utils.llm.errors import LLMError, parse_retry_after_header
from utils.llm.types import as_generate_result
from utils.logging_config import get_structured_logger, sanitize_log_value

logger = logging.getLogger(__name__)
structured_logger = get_structured_logger(__name__)

# Local generation can be slow — Ollama keeps its own longer timeout (300s)
# instead of the cloud DEFAULT_TIMEOUT.
_OLLAMA_TIMEOUT: int = 300


def _usage_kwargs(data: Any) -> Dict[str, Any]:
    """Extract token usage from an Ollama /api/chat payload."""
    if not isinstance(data, dict):
        return {}
    out: Dict[str, Any] = {}
    prompt_count = data.get("prompt_eval_count")
    if isinstance(prompt_count, int) and not isinstance(prompt_count, bool):
        out["input_tokens"] = prompt_count
    eval_count = data.get("eval_count")
    if isinstance(eval_count, int) and not isinstance(eval_count, bool):
        out["output_tokens"] = eval_count
    if "input_tokens" in out and "output_tokens" in out:
        out["total_tokens"] = out["input_tokens"] + out["output_tokens"]
    return out


def _configured_num_ctx() -> int:
    """settings.ollama_num_ctx when it is a positive int, else the 16384 default."""
    try:
        value = getattr(get_settings(), "ollama_num_ctx", 16384)
    except Exception:
        return 16384
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return 16384
    return value


class OllamaProvider:
    """
    Ollama chat adapter using the native `/api/chat` endpoint.

    Designed for local or self-hosted instances. No API key required by default.
    """

    name: str = "ollama"

    def __init__(self) -> None:
        """Load Ollama base URL and default model."""
        settings = get_settings()
        base = getattr(settings, "ollama_base_url", None) or "http://127.0.0.1:11434"
        self.base_url: str = base.rstrip("/") + "/"
        self.default_model: str = getattr(settings, "ollama_model", "gemma4")
        self.timeout = _OLLAMA_TIMEOUT
        logger.info(
            "[LLM] Ready  model=%s  backend=Ollama  base_url=%s",
            sanitize_log_value(self.default_model),
            sanitize_log_value(self.base_url),
        )
        self._shared_http_client: Any = None
        self._shared_http_client_key: Any = None

    async def _get_http_client(self, timeout_value: Optional[float] = None) -> Any:
        """Lazy per-instance shared AsyncClient (connection reuse).

        Cached keyed by (running loop, httpx.AsyncClient class, timeout) so
        test patches that swap the AsyncClient class get a fresh client.
        """
        effective_timeout = (
            timeout_value if timeout_value is not None else getattr(self, "timeout", _OLLAMA_TIMEOUT)
        )
        try:
            loop_id = id(asyncio.get_running_loop())
        except RuntimeError:
            loop_id = 0
        key = (loop_id, id(httpx.AsyncClient), effective_timeout)
        client = getattr(self, "_shared_http_client", None)
        if client is not None and getattr(self, "_shared_http_client_key", None) == key:
            return client
        if client is not None:
            try:
                aclose = getattr(client, "aclose", None)
                if aclose is not None:
                    pending = aclose()
                    if inspect.isawaitable(pending):
                        await pending
            except Exception:
                pass
        timeout = httpx.Timeout(effective_timeout, connect=HTTP_CONNECT_TIMEOUT)
        new_client = httpx.AsyncClient(
            timeout=timeout,
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        )
        self._shared_http_client = new_client
        self._shared_http_client_key = key
        return new_client

    def _url(self, path: str) -> str:
        return urljoin(self.base_url, path.lstrip("/"))

    async def generate(
        self,
        prompt: str,
        *,
        model: Optional[str] = None,
        system: Optional[str] = None,
        temperature: float = DEFAULT_TEMPERATURE,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        user_api_key: Optional[str] = None,
        use_google_search_grounding: bool = False,
        json_mode: bool = False,
    ) -> Dict[str, Any]:
        """Call Ollama /api/chat (non-streaming)."""
        if use_google_search_grounding:
            logger.debug(
                "Google Search grounding requested but not supported by Ollama; ignoring"
            )
        _ = user_api_key  # unused — Ollama typically has no key

        model_to_use = model or self.default_model
        messages: list[Dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        payload = {
            "model": model_to_use,
            "messages": messages,
            "stream": False,
            "think": False,
            "options": {
                "temperature": temperature,
                "num_predict": max_tokens,
                "num_ctx": _configured_num_ctx(),
            },
        }
        if json_mode:
            payload["format"] = "json"

        logger.info(
            "[LLM] Ollama  model=%s  prompt=%s chars  temp=%s",
            sanitize_log_value(model_to_use),
            sanitize_log_value(len(prompt) + (len(system) if system else 0)),
            sanitize_log_value(temperature),
        )

        api_start = perf_counter()
        try:
            client = await self._get_http_client()
            response = await client.post(self._url("api/chat"), json=payload)
            api_duration_ms = (perf_counter() - api_start) * 1000

            if response.status_code >= 400:
                body = response.text[:500]
                raise LLMError(
                    f"Ollama generate failed ({response.status_code}): {body}",
                    status_code=response.status_code,
                    provider="ollama",
                    retry_after=parse_retry_after_header(
                        getattr(response, "headers", None)
                    ),
                )

            data = response.json()
            message = data.get("message") or {}
            text = message.get("content") or ""
            logger.info(
                "[LLM] Done  %sms  response=%s chars",
                sanitize_log_value(api_duration_ms),
                sanitize_log_value(len(text)),
            )
            structured_logger.log_external_api_call(
                service="ollama",
                operation="api/chat",
                duration_ms=api_duration_ms,
                success=True,
            )
            return as_generate_result(
                response=text, model=model_to_use, **_usage_kwargs(data)
            )

        except LLMError:
            raise
        except Exception as e:
            structured_logger.log_external_api_call(
                service="ollama",
                operation="api/chat",
                duration_ms=0,
                success=False,
                error=str(e),
            )
            logger.error(
                "Error in Ollama generate: %s",
                sanitize_log_value(str(e)),
                exc_info=True,
            )
            raise LLMError(
                f"Ollama generate failed: {e}",
                original_error=e if isinstance(e, Exception) else None,
                provider="ollama",
            ) from e

    async def generate_stream(
        self,
        prompt: str,
        *,
        model: Optional[str] = None,
        system: Optional[str] = None,
        temperature: float = DEFAULT_TEMPERATURE,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        user_api_key: Optional[str] = None,
        use_google_search_grounding: bool = False,
        json_mode: bool = False,
    ) -> AsyncIterator[str]:
        """Stream Ollama /api/chat message content deltas."""
        if use_google_search_grounding:
            logger.debug(
                "Google Search grounding requested but not supported by Ollama; ignoring"
            )
        _ = user_api_key
        model_to_use = model or self.default_model
        messages: list[Dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        payload = {
            "model": model_to_use,
            "messages": messages,
            "stream": True,
            "think": False,
            "options": {
                "temperature": temperature,
                "num_predict": max_tokens,
                "num_ctx": _configured_num_ctx(),
            },
        }
        if json_mode:
            payload["format"] = "json"
        logger.info(
            "[LLM] Ollama stream  model=%s  prompt=%s chars",
            sanitize_log_value(model_to_use),
            sanitize_log_value(len(prompt) + (len(system) if system else 0)),
        )
        api_start = perf_counter()
        total_chars = 0
        try:
            client = await self._get_http_client()
            async with client.stream(
                "POST", self._url("api/chat"), json=payload
            ) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", errors="replace")[
                        :500
                    ]
                    raise LLMError(
                        f"Ollama stream failed ({response.status_code}): {body}",
                        status_code=response.status_code,
                        provider="ollama",
                        retry_after=parse_retry_after_header(
                            getattr(response, "headers", None)
                        ),
                    )
                async for line in response.aiter_lines():
                    if not line:
                        continue
                    try:
                        data = json.loads(line)
                    except json.JSONDecodeError:
                        logger.debug(
                            "Ollama stream skip bad JSON: %s",
                            sanitize_log_value(line[:80]),
                        )
                        continue
                    message = data.get("message") or {}
                    text = message.get("content") or ""
                    if text:
                        total_chars += len(text)
                        yield text
                    if data.get("done"):
                        break
            api_duration_ms = (perf_counter() - api_start) * 1000
            logger.info(
                "[LLM] Done stream  %sms  response=%s chars",
                sanitize_log_value(api_duration_ms),
                sanitize_log_value(total_chars),
            )
            structured_logger.log_external_api_call(
                service="ollama",
                operation="api/chat.stream",
                duration_ms=api_duration_ms,
                success=True,
            )
        except LLMError:
            raise
        except Exception as e:
            structured_logger.log_external_api_call(
                service="ollama",
                operation="api/chat.stream",
                duration_ms=0,
                success=False,
                error=str(e),
            )
            logger.error(
                "Error in Ollama stream: %s",
                sanitize_log_value(str(e)),
                exc_info=True,
            )
            raise LLMError(
                f"Ollama stream failed: {e}",
                original_error=e if isinstance(e, Exception) else None,
                provider="ollama",
            ) from e

    async def health_check(self) -> bool:
        """GET /api/tags — confirms the daemon is reachable."""
        try:
            client = await self._get_http_client(timeout_value=10.0)
            response = await client.get(self._url("api/tags"))
            return response.status_code < 500
        except Exception as e:
            logger.warning(
                "Ollama health check failed: %s", sanitize_log_value(str(e))
            )
            return False
