"""OpenAI-compatible Chat Completions providers.

DeepSeek, Z.ai, Meta (Muse Spark), Moonshot, and Hugging Face
Inference Providers all expose an OpenAI-shaped ``/chat/completions``
endpoint, so one small base class serves them; subclasses only supply URL,
defaults, and their thinking/temperature/web-search quirks.
"""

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
from utils.llm.custom_config import normalize_custom_base_url
from utils.llm.errors import LLMError, parse_retry_after_header
from utils.llm.types import as_generate_result
from utils.logging_config import get_structured_logger, sanitize_log_value

logger = logging.getLogger(__name__)
structured_logger = get_structured_logger(__name__)


def _usage_kwargs(data: Any) -> Dict[str, Any]:
    """Extract token usage from an OpenAI-shaped Chat Completions payload."""
    usage = data.get("usage") if isinstance(data, dict) else None
    if not isinstance(usage, dict):
        return {}
    out: Dict[str, Any] = {}
    for src, dst in (
        ("prompt_tokens", "input_tokens"),
        ("completion_tokens", "output_tokens"),
        ("total_tokens", "total_tokens"),
    ):
        value = usage.get(src)
        if isinstance(value, int) and not isinstance(value, bool):
            out[dst] = value
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict):
        cached = details.get("cached_tokens")
        if isinstance(cached, int) and not isinstance(cached, bool):
            out["cached_tokens"] = cached
    return out


class _OpenAICompatibleProvider:
    """Shared Chat Completions + SSE streaming implementation."""

    name: str = ""
    _label: str = ""
    _chat_url: str = ""
    _models_url: str = ""
    _key_attr: str = ""
    _model_attr: str = ""
    _fallback_model: str = ""

    def __init__(self) -> None:
        """Load server key/default model from settings."""
        settings = get_settings()
        self.api_key: Optional[str] = getattr(settings, self._key_attr, None)
        self.default_model: str = (
            getattr(settings, self._model_attr, None) or self._fallback_model
        )
        self.timeout = DEFAULT_TIMEOUT
        logger.info(
            "[LLM] Ready  model=%s  backend=%s  key=%s",
            sanitize_log_value(self.default_model),
            sanitize_log_value(self._label),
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

    # -- provider-specific hooks -------------------------------------------------
    def _extra_params(self, model: str) -> Dict[str, Any]:
        """Extra body params (e.g. thinking controls) for the model."""
        return {}

    def _temperature(self, temperature: float) -> Optional[float]:
        """Effective temperature, or None to omit the parameter entirely."""
        return temperature

    def _web_search_tools(self) -> Optional[List[Dict[str, Any]]]:
        """Tools payload for grounded calls, or None when unsupported."""
        return None

    # -- internals ---------------------------------------------------------------
    def _key(self, user_api_key: Optional[str]) -> str:
        key = user_api_key or self.api_key
        if not key:
            raise LLMError(
                f"No API key available. Configure the {self._label} API key "
                "in Settings → AI Setup.",
                status_code=401,
                provider=self.name,
            )
        return key

    def _payload(
        self,
        *,
        model: str,
        system: Optional[str],
        prompt: str,
        temperature: float,
        max_tokens: int,
        grounded: bool,
        json_mode: bool = False,
    ) -> Dict[str, Any]:
        messages: List[Dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        payload: Dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            **self._extra_params(model),
        }
        effective_temperature = self._temperature(temperature)
        if effective_temperature is not None:
            payload["temperature"] = effective_temperature
        # JSON mode via response_format — Hugging Face router rejects/ignores
        # it, so it is deliberately not sent there.
        if json_mode and self.name != "huggingface":
            payload["response_format"] = {"type": "json_object"}
        if grounded:
            tools = self._web_search_tools()
            if tools:
                payload["tools"] = tools
        return payload

    def _headers(self, key: str) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        }

    def _fail(self, operation: str, exc: Exception) -> LLMError:
        if self.name == "custom":
            retryable = LLMError(original_error=exc, message="").retryable
            message = "Gateway communication failed."

            structured_logger.log_external_api_call(
                service=self.name,
                operation=operation,
                duration_ms=0,
                success=False,
                error=message,
            )

            return LLMError(
                f"{self._label} {operation} failed: {message}",
                provider=self.name,
                retryable_override=retryable,
            )
        structured_logger.log_external_api_call(
            service=self.name,
            operation=operation,
            duration_ms=0,
            success=False,
            error=str(exc),
        )
        logger.error(
            "Error in %s %s: %s",
            sanitize_log_value(self._label),
            sanitize_log_value(operation),
            sanitize_log_value(str(exc)),
            exc_info=True,
        )
        return LLMError(
            f"{self._label} {operation} failed: {exc}",
            original_error=exc,
            provider=self.name,
        )

    # -- LLMProvider API ---------------------------------------------------------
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
        """Call Chat Completions (with web-search tool when grounded)."""
        key = self._key(user_api_key)
        model_to_use = model or self.default_model
        if use_google_search_grounding and not self._web_search_tools():
            logger.debug(
                "Web-search grounding not supported by %s; ignoring",
                sanitize_log_value(self._label),
            )
        payload = self._payload(
            model=model_to_use,
            system=system,
            prompt=prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            grounded=use_google_search_grounding,
            json_mode=json_mode,
        )
        logger.info(
            "[LLM] %s  model=%s  prompt=%s chars  temp=%s  grounding=%s",
            sanitize_log_value(self._label),
            sanitize_log_value(model_to_use),
            sanitize_log_value(len(prompt) + len(system or "")),
            sanitize_log_value(temperature),
            sanitize_log_value(use_google_search_grounding),
        )
        operation = "chat.completions.web_search" if "tools" in payload else "chat.completions"
        api_start = perf_counter()
        try:
            client = await self._get_http_client()
            response = await client.post(
                self._chat_url, json=payload, headers=self._headers(key)
            )
            if response.status_code >= 400:
                detail = (
                    "Gateway request failed."
                    if self.name == "custom"
                    else response.text[:500]
                )
                raise LLMError(
                    f"{self._label} generate failed ({response.status_code}): "
                    f"{detail}",
                    status_code=response.status_code,
                    provider=self.name,
                    retry_after=parse_retry_after_header(
                        getattr(response, "headers", None)
                    ),
                )
            data = response.json()
            choices = data.get("choices") or []
            text = ((choices[0].get("message") or {}).get("content") or "") if choices else ""
            if not text:
                raise LLMError(
                    f"{self._label} generate failed: empty choices",
                    provider=self.name,
                )
            logger.info(
                "[LLM] Done  %sms  response=%s chars",
                sanitize_log_value((perf_counter() - api_start) * 1000),
                sanitize_log_value(len(text)),
            )
            structured_logger.log_external_api_call(
                service=self.name,
                operation=operation,
                duration_ms=(perf_counter() - api_start) * 1000,
                success=True,
            )
            return as_generate_result(
                response=text, model=model_to_use, **_usage_kwargs(data)
            )
        except LLMError:
            raise
        except Exception as e:
            if self.name != "custom":
                raise self._fail(operation, e) from e
            safe_error = self._fail(operation, e)

        raise safe_error from None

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
        """Stream Chat Completions deltas (SSE ``data:`` lines)."""
        if use_google_search_grounding:
            # Server tools produce one complete answer; emit it once.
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

        key = self._key(user_api_key)
        model_to_use = model or self.default_model
        payload = self._payload(
            model=model_to_use,
            system=system,
            prompt=prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            grounded=False,
            json_mode=json_mode,
        )
        payload["stream"] = True
        logger.info(
            "[LLM] %s stream  model=%s  prompt=%s chars",
            sanitize_log_value(self._label),
            sanitize_log_value(model_to_use),
            sanitize_log_value(len(prompt) + len(system or "")),
        )
        api_start = perf_counter()
        total_chars = 0
        try:
            client = await self._get_http_client()
            async with client.stream(
                "POST", self._chat_url, json=payload, headers=self._headers(key)
            ) as response:
                if response.status_code >= 400:
                    if self.name == "custom":
                        body = "Gateway request failed."
                    else:
                        body = (await response.aread()).decode(
                            "utf-8", errors="replace"
                        )[:500]
                    raise LLMError(
                        f"{self._label} stream failed ({response.status_code}): {body}",
                        status_code=response.status_code,
                        provider=self.name,
                        retry_after=parse_retry_after_header(
                            getattr(response, "headers", None)
                        ),
                    )
                async for line in response.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        data = json.loads(data_str)
                    except json.JSONDecodeError:
                        if self.name == "custom":
                            logger.debug(
                                "%s stream skipped malformed JSON",
                                sanitize_log_value(self._label),
                            )
                        else:
                            logger.debug(
                                "%s stream skip bad JSON: %s",
                                sanitize_log_value(self._label),
                                sanitize_log_value(data_str[:80]),
                            )
                        continue
                    choices = data.get("choices") or []
                    if not choices:
                        continue
                    # reasoning_content (thinking) is deliberately ignored.
                    delta = (choices[0].get("delta") or {}).get("content") or ""
                    if delta:
                        total_chars += len(delta)
                        yield delta
            logger.info(
                "[LLM] Done stream  %sms  response=%s chars",
                sanitize_log_value((perf_counter() - api_start) * 1000),
                sanitize_log_value(total_chars),
            )
            structured_logger.log_external_api_call(
                service=self.name,
                operation="chat.completions.stream",
                duration_ms=(perf_counter() - api_start) * 1000,
                success=True,
            )
        except LLMError:
            raise
        except Exception as e:
            if self.name != "custom":
                raise self._fail("chat.completions.stream", e) from e
            safe_error = self._fail("chat.completions.stream", e)
        else:
            return

        raise safe_error from None

    async def health_check(self) -> bool:
        """List models with the server key; missing key is a no-op success."""
        if not self.api_key:
            return True
        try:
            client = await self._get_http_client(timeout_value=10.0)
            response = await client.get(
                self._models_url, headers=self._headers(self.api_key)
            )
            if response.status_code == 429:
                logger.info("%s health check: rate limited but reachable", self._label)
                return True
            return response.status_code < 500
        except Exception as e:
            if self.name == "custom":
                logger.warning(
                    "%s health check failed: Gateway communication failed.",
                    sanitize_log_value(self._label),
                )
            else:
                logger.warning(
                    "%s health check failed: %s",
                    sanitize_log_value(self._label),
                    sanitize_log_value(str(e)),
                )
            return False


class DeepSeekProvider(_OpenAICompatibleProvider):
    """DeepSeek Chat Completions (OpenAI format, non-thinking mode)."""

    name = "deepseek"
    _label = "DeepSeek"
    _chat_url = "https://api.deepseek.com/chat/completions"
    _models_url = "https://api.deepseek.com/models"
    _key_attr = "deepseek_api_key"
    _model_attr = "deepseek_model"
    _fallback_model = "deepseek-flash"

    def _extra_params(self, model: str) -> Dict[str, Any]:
        # Non-thinking mode: temperature applies, no billed reasoning tokens.
        return {"thinking": {"type": "disabled"}}


class GlmProvider(_OpenAICompatibleProvider):
    """Z.ai Chat Completions with built-in web_search tool."""

    name = "glm"
    _label = "Z.ai"
    _chat_url = "https://api.z.ai/api/paas/v4/chat/completions"
    _models_url = "https://api.z.ai/api/paas/v4/models"
    _key_attr = "glm_api_key"
    _model_attr = "glm_model"
    _fallback_model = "glm-5.3-flash"

    def _extra_params(self, model: str) -> Dict[str, Any]:
        # GLM-5.4/5.3 series force thinking on; dial effort to low instead.
        if (model or "").lower().startswith(("glm-5.4", "glm-5.3")):
            return {"reasoning_effort": "low"}
        return {"thinking": {"type": "disabled"}}

    def _temperature(self, temperature: float) -> float:
        return max(0.0, min(1.0, temperature))  # Z.ai range is [0.0, 1.0]

    def _web_search_tools(self) -> Optional[List[Dict[str, Any]]]:
        return [
            {
                "type": "web_search",
                "web_search": {
                    "enable": True,
                    "search_engine": "search_pro_jina",
                    "count": 5,
                },
            }
        ]


class MetaProvider(_OpenAICompatibleProvider):
    """Meta Model API — Muse Spark reasoning models (Chat Completions)."""

    name = "meta"
    _label = "Meta"
    _chat_url = "https://api.meta.ai/v1/chat/completions"
    _models_url = "https://api.meta.ai/v1/models"
    _key_attr = "meta_api_key"
    _model_attr = "meta_model"
    _fallback_model = "muse-spark-1.3"

    def _extra_params(self, model: str) -> Dict[str, Any]:
        # Muse Spark 1.3 documents reasoning_effort; minimize reasoning cost.
        if (model or "").lower().startswith("muse-spark-1.3"):
            return {"reasoning_effort": "minimal"}
        return {}

    def _temperature(self, temperature: float) -> Optional[float]:
        return None  # reasoning model: effort controls depth, temp unused


class KimiProvider(_OpenAICompatibleProvider):
    """Moonshot K3 series (Chat Completions, reasoning always on)."""

    name = "kimi"
    _label = "Moonshot"
    _chat_url = "https://api.moonshot.ai/v1/chat/completions"
    _models_url = "https://api.moonshot.ai/v1/models"
    _key_attr = "kimi_api_key"
    _model_attr = "kimi_model"
    _fallback_model = "kimi-k3.1-pro"

    def _extra_params(self, model: str) -> Dict[str, Any]:
        # K3 series: reasoning_effort low/high/max (default max bills most).
        return {"reasoning_effort": "low"}

    def _temperature(self, temperature: float) -> Optional[float]:
        return None  # K3 fixes temperature at 1.0; passing another errors


class HuggingFaceProvider(_OpenAICompatibleProvider):
    """Hugging Face Inference Providers router (OpenAI-compatible)."""

    name = "huggingface"
    _label = "Hugging Face"
    _chat_url = "https://router.huggingface.co/v1/chat/completions"
    _models_url = "https://router.huggingface.co/v1/models"
    _key_attr = "huggingface_api_key"
    _model_attr = "huggingface_model"
    _fallback_model = "deepseek-ai/DeepSeek-V4.1-Flash"


class CustomProvider(_OpenAICompatibleProvider):
    """Custom OpenAI-compatible API wrappers and self-hosted AI gateways."""

    name = "custom"
    _label = "Custom AI"
    _key_attr = "custom_api_key"
    _model_attr = "custom_model"
    _fallback_model = ""

    def __init__(self) -> None:
        """Load custom gateway configuration."""
        super().__init__()

        settings = get_settings()
        self.default_model = self.default_model.strip()
        self._configuration_error: Optional[str] = None

        try:
            base_url = normalize_custom_base_url(
                settings.custom_api_base_url
            )
            self._chat_url = f"{base_url}/chat/completions"
            self._models_url = f"{base_url}/models"
        except ValueError as exc:
            self._configuration_error = str(exc)

        if not self.default_model and not self._configuration_error:
            self._configuration_error = (
                "Custom AI provider model is not configured."
            )

    def _key(self, user_api_key: Optional[str]) -> str:
        """Reject invalid configuration before sending requests."""
        if self._configuration_error:
            raise LLMError(
                self._configuration_error,
                provider=self.name,
            )

        return super()._key(user_api_key)

    async def health_check(self) -> bool:
        """Reject invalid configuration before checking the gateway."""
        if self._configuration_error:
            return False

        return await super().health_check()
