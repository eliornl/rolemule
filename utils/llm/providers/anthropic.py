"""Anthropic Messages API provider with optional web_search tool (httpx async)."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from time import perf_counter
from typing import Any, AsyncIterator, Dict, List, Optional

import httpx

from config.settings import get_settings
from utils.llm.constants import (
    DEFAULT_MAX_TOKENS,
    DEFAULT_TEMPERATURE,
    DEFAULT_TIMEOUT,
    HTTP_CONNECT_TIMEOUT,
)
from utils.llm.errors import LLMError, parse_retry_after_header
from utils.llm.types import as_generate_result
from utils.logging_config import get_structured_logger, sanitize_log_value

logger = logging.getLogger(__name__)
structured_logger = get_structured_logger(__name__)

_ANTHROPIC_MESSAGES_URL = "https://api.anthropic.com/v1/messages"
_ANTHROPIC_VERSION = "2023-06-01"
_WEB_SEARCH_TOOL = {
    "type": "web_search_20250305",
    "name": "web_search",
    "max_uses": 5,
}


def _usage_kwargs(data: Any) -> Dict[str, Any]:
    """Extract token usage from a Messages API payload."""
    usage = data.get("usage") if isinstance(data, dict) else None
    if not isinstance(usage, dict):
        return {}
    out: Dict[str, Any] = {}
    for src, dst in (
        ("input_tokens", "input_tokens"),
        ("output_tokens", "output_tokens"),
        ("cache_read_input_tokens", "cached_tokens"),
    ):
        value = usage.get(src)
        if isinstance(value, int) and not isinstance(value, bool):
            out[dst] = value
    if "input_tokens" in out and "output_tokens" in out:
        out["total_tokens"] = out["input_tokens"] + out["output_tokens"]
    return out


def _system_blocks(system: str) -> List[Dict[str, Any]]:
    """Wrap a system prompt in a cache_control block.

    Agent system prompts are identical across calls, so the ephemeral
    prompt cache (write premium once, ~90% read discount after) is a net
    win. The breakpoint covers only the system block; user-prompt prefix
    caching is left to provider-automatic schemes.
    """
    return [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]


def _anthropic_omits_temperature(model: str) -> bool:
    """
    Return True when the model rejects or deprecates ``temperature``.

    Claude 5.x / recent Opus & Haiku return HTTP 400 if ``temperature`` is sent.
    """
    m = (model or "").strip().lower()
    return m.startswith(
        (
            "claude-sonnet-5",
            "claude-opus-",
            "claude-haiku-4-5",
            "claude-haiku-5",
            "claude-fable",
        )
    )


class AnthropicProvider:
    """Anthropic Messages API adapter."""

    name: str = "anthropic"

    def __init__(self) -> None:
        """Load Anthropic settings."""
        settings = get_settings()
        self.api_key: Optional[str] = getattr(settings, "anthropic_api_key", None)
        self.default_model: str = getattr(
            settings, "anthropic_model", "claude-sonnet-5-5"
        )
        self.timeout = DEFAULT_TIMEOUT
        logger.info(
            "[LLM] Ready  model=%s  backend=Anthropic  key=%s",
            sanitize_log_value(self.default_model),
            sanitize_log_value("set" if self.api_key else "missing"),
        )
        self._shared_http_client: Any = None
        self._shared_http_client_key: Any = None

    async def _get_http_client(self, timeout_value: Optional[float] = None) -> Any:
        """Lazy per-instance shared AsyncClient (connection reuse).

        Cached keyed by (running loop, httpx.AsyncClient class, timeout) so
        test patches that swap the AsyncClient class get a fresh client.
        """
        effective_timeout = (
            timeout_value if timeout_value is not None else getattr(self, "timeout", DEFAULT_TIMEOUT)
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
        """Call Anthropic messages API (optional server-side web_search).

        ``json_mode`` is a no-op here: the Messages API has no JSON-mode
        equivalent, so callers must not rely on structured output from it.
        """
        _ = json_mode
        effective_key = user_api_key or self.api_key
        if not effective_key:
            raise LLMError(
                "No API key available. Configure ANTHROPIC_API_KEY or provide a user key.",
                status_code=401,
                provider="anthropic",
            )

        model_to_use = model or self.default_model
        payload: Dict[str, Any] = {
            "model": model_to_use,
            "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": prompt}],
            # Thinking tokens bill as output — keep thinking off.
            "thinking": {"type": "disabled"},
        }
        if not _anthropic_omits_temperature(model_to_use):
            payload["temperature"] = temperature
        if system:
            payload["system"] = _system_blocks(system)
        if use_google_search_grounding:
            payload["tools"] = [_WEB_SEARCH_TOOL]

        headers = {
            "x-api-key": effective_key,
            "anthropic-version": _ANTHROPIC_VERSION,
            "Content-Type": "application/json",
        }

        op_name = "messages.web_search" if use_google_search_grounding else "messages"
        logger.info(
            "[LLM] Anthropic  model=%s  prompt=%s chars  temp=%s  grounding=%s",
            sanitize_log_value(model_to_use),
            sanitize_log_value(len(prompt) + (len(system) if system else 0)),
            sanitize_log_value(temperature),
            sanitize_log_value(use_google_search_grounding),
        )

        api_start = perf_counter()
        try:
            client = await self._get_http_client()
            response = await client.post(
                _ANTHROPIC_MESSAGES_URL, json=payload, headers=headers
            )
            api_duration_ms = (perf_counter() - api_start) * 1000

            if response.status_code >= 400:
                body = response.text[:500]
                raise LLMError(
                    f"Anthropic generate failed ({response.status_code}): {body}",
                    status_code=response.status_code,
                    provider="anthropic",
                    retry_after=parse_retry_after_header(
                        getattr(response, "headers", None)
                    ),
                )

            data = response.json()
            blocks = data.get("content") or []
            text_parts = [
                b.get("text", "")
                for b in blocks
                if isinstance(b, dict) and b.get("type") == "text"
            ]
            text = "".join(text_parts)
            logger.info(
                "[LLM] Done  %sms  response=%s chars",
                sanitize_log_value(api_duration_ms),
                sanitize_log_value(len(text)),
            )
            structured_logger.log_external_api_call(
                service="anthropic",
                operation=op_name,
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
                service="anthropic",
                operation=op_name,
                duration_ms=0,
                success=False,
                error=str(e),
            )
            logger.error(
                "Error in Anthropic generate: %s",
                sanitize_log_value(str(e)),
                exc_info=True,
            )
            raise LLMError(
                f"Anthropic generate failed: {e}",
                original_error=e if isinstance(e, Exception) else None,
                provider="anthropic",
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
        """Stream Anthropic message text deltas (no tools on stream path).

        ``json_mode`` is a no-op for Anthropic (no JSON-mode equivalent).
        """
        _ = json_mode
        if use_google_search_grounding:
            full = await self.generate(
                prompt,
                model=model,
                system=system,
                temperature=temperature,
                max_tokens=max_tokens,
                user_api_key=user_api_key,
                use_google_search_grounding=True,
                json_mode=json_mode,
            )
            text = full.get("response") or ""
            if text:
                yield text
            return

        effective_key = user_api_key or self.api_key
        if not effective_key:
            raise LLMError(
                "No API key available. Configure ANTHROPIC_API_KEY or provide a user key.",
                status_code=401,
                provider="anthropic",
            )
        model_to_use = model or self.default_model
        payload: Dict[str, Any] = {
            "model": model_to_use,
            "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": prompt}],
            "stream": True,
            "thinking": {"type": "disabled"},
        }
        if not _anthropic_omits_temperature(model_to_use):
            payload["temperature"] = temperature
        if system:
            payload["system"] = _system_blocks(system)
        headers = {
            "x-api-key": effective_key,
            "anthropic-version": _ANTHROPIC_VERSION,
            "Content-Type": "application/json",
        }
        logger.info(
            "[LLM] Anthropic stream  model=%s  prompt=%s chars",
            sanitize_log_value(model_to_use),
            sanitize_log_value(len(prompt) + (len(system) if system else 0)),
        )
        api_start = perf_counter()
        total_chars = 0
        try:
            client = await self._get_http_client()
            async with client.stream(
                "POST", _ANTHROPIC_MESSAGES_URL, json=payload, headers=headers
            ) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", errors="replace")[
                        :500
                    ]
                    raise LLMError(
                        f"Anthropic stream failed ({response.status_code}): {body}",
                        status_code=response.status_code,
                        provider="anthropic",
                        retry_after=parse_retry_after_header(
                            getattr(response, "headers", None)
                        ),
                    )
                async for line in response.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if not data_str:
                        continue
                    try:
                        data = json.loads(data_str)
                    except json.JSONDecodeError:
                        logger.debug(
                            "Anthropic stream skip bad JSON: %s",
                            sanitize_log_value(data_str[:80]),
                        )
                        continue
                    if data.get("type") != "content_block_delta":
                        continue
                    delta_obj = data.get("delta") or {}
                    if delta_obj.get("type") == "text_delta":
                        text = delta_obj.get("text") or ""
                        if text:
                            total_chars += len(text)
                            yield text
            api_duration_ms = (perf_counter() - api_start) * 1000
            logger.info(
                "[LLM] Done stream  %sms  response=%s chars",
                sanitize_log_value(api_duration_ms),
                sanitize_log_value(total_chars),
            )
            structured_logger.log_external_api_call(
                service="anthropic",
                operation="messages.stream",
                duration_ms=api_duration_ms,
                success=True,
            )
        except LLMError:
            raise
        except Exception as e:
            structured_logger.log_external_api_call(
                service="anthropic",
                operation="messages.stream",
                duration_ms=0,
                success=False,
                error=str(e),
            )
            logger.error(
                "Error in Anthropic stream: %s",
                sanitize_log_value(str(e)),
                exc_info=True,
            )
            raise LLMError(
                f"Anthropic stream failed: {e}",
                original_error=e if isinstance(e, Exception) else None,
                provider="anthropic",
            ) from e

    async def health_check(self) -> bool:
        """Lightweight models list; missing key is a no-op success."""
        if not self.api_key:
            return True
        try:
            client = await self._get_http_client(timeout_value=10.0)
            response = await client.get(
                "https://api.anthropic.com/v1/models",
                headers={
                    "x-api-key": self.api_key,
                    "anthropic-version": _ANTHROPIC_VERSION,
                },
            )
            if response.status_code == 429:
                logger.info("Anthropic health check: rate limited but reachable")
                return True
            return response.status_code < 500
        except Exception as e:
            logger.warning(
                "Anthropic health check failed: %s", sanitize_log_value(str(e))
            )
            return False
