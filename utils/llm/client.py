"""LLMClient facade — cache, retry, and provider routing."""

from __future__ import annotations

import asyncio
import inspect
import logging
from time import perf_counter
from typing import Any, AsyncIterator, Callable, Dict, Optional

from tenacity import (
    before_sleep_log,
    retry,
    retry_if_exception,
    stop_after_attempt,
)

from config.settings import get_settings
from utils.llm.base import LLMProvider
from utils.llm.constants import (
    DEFAULT_MAX_TOKENS,
    DEFAULT_TEMPERATURE,
    DEFAULT_TIMEOUT,
    MAX_RETRIES,
)
from utils.llm.errors import LLMError
from utils.llm.models import lite_model_for_provider
from utils.llm.providers.gemini import GeminiProvider
from utils.llm.registry import create_provider, normalize_provider_name
from utils.logging_config import sanitize_log_value

logger = logging.getLogger(__name__)

# Module-level singleton (also mirrored on utils.llm for tests)
_llm_client: Optional["LLMClient"] = None


def _is_retryable(exc: BaseException) -> bool:
    """Retry only transient failures — never bad keys/models (4xx)."""
    if isinstance(exc, LLMError):
        return exc.retryable
    return isinstance(exc, (ConnectionError, TimeoutError))


def _retry_wait(retry_state: Any) -> float:
    """Exponential backoff (2, 4, 8, 10...) honoring provider Retry-After."""
    attempt_number = getattr(retry_state, "attempt_number", 1) or 1
    base = min(2**attempt_number, 10)
    outcome = getattr(retry_state, "outcome", None)
    exc: Optional[BaseException] = None
    if outcome is not None:
        try:
            exc = outcome.exception()
        except Exception:
            exc = None
    if isinstance(exc, LLMError) and exc.retry_after is not None:
        return min(max(base, exc.retry_after), 60)
    return base


def _callable_accepts_kwarg(fn: Any, name: str) -> bool:
    """True when ``fn`` accepts ``name=`` (explicit param or **kwargs).

    Inspection failures (e.g. unittest.mock objects) conservatively return
    False so test fakes with strict signatures never receive unknown kwargs.
    """
    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    parameters = signature.parameters
    if name in parameters:
        return True
    return any(
        param.kind is inspect.Parameter.VAR_KEYWORD for param in parameters.values()
    )


class LLMClient:
    """
    Unified async LLM client.

    Caches provider instances by name and routes each generate() call.
    Gemini-specific private helpers remain for backward-compatible unit tests.
    """

    def __init__(self, provider: Optional[LLMProvider] = None) -> None:
        """
        Initialize the client with an optional default provider.

        Args:
            provider: Optional pre-built default provider; otherwise created
                from settings.llm_provider (health/admin fallback)
        """
        settings = get_settings()
        provider_name = normalize_provider_name(
            getattr(settings, "llm_provider", None)
        )
        self._providers: Dict[str, LLMProvider] = {}
        self._provider: LLMProvider = provider or create_provider(provider_name)
        self._providers[getattr(self._provider, "name", provider_name)] = (
            self._provider
        )
        self.timeout = DEFAULT_TIMEOUT
        self.usage_counters: Dict[str, Dict[str, int]] = {}
        self._sync_compat_attrs(self._provider)

    def _sync_compat_attrs(self, provider: LLMProvider) -> None:
        """Update Gemini-compat attributes from the given provider."""
        if isinstance(provider, GeminiProvider):
            self.api_key = provider.api_key
        else:
            self.api_key = getattr(provider, "api_key", None)

    def _get_provider(self, provider: Optional[str] = None) -> LLMProvider:
        """
        Resolve a provider instance by name (cached).

        Args:
            provider: Explicit provider name; None → default ``self._provider``

        Returns:
            LLMProvider instance
        """
        if not provider:
            return self._provider
        name = normalize_provider_name(provider)
        existing = self._providers.get(name)
        if existing is not None:
            return existing
        created = create_provider(name)
        self._providers[name] = created
        return created

    @property
    def provider_name(self) -> str:
        """Default (admin/health) provider name."""
        return getattr(self._provider, "name", "unknown")

    def _efficiency_enabled(self) -> bool:
        """True only when settings.llm_efficiency_mode is exactly "cheap"."""
        try:
            mode = getattr(get_settings(), "llm_efficiency_mode", None)
        except Exception:
            return False
        return mode == "cheap"

    def _resolved_provider_name(self, provider: Optional[str]) -> str:
        """Explicit provider when given, else the default provider's name."""
        if provider:
            return normalize_provider_name(provider)
        try:
            return self.provider_name
        except Exception:
            return "unknown"

    def _record_usage(
        self, provider_name: str, model_name: Any, result: Any
    ) -> None:
        """Increment per-model counters from a successful generate result."""
        counters = getattr(self, "usage_counters", None)
        if counters is None:
            counters = {}
            self.usage_counters = counters
        key = f"{provider_name}:{model_name}"
        entry = counters.setdefault(
            key,
            {
                "calls": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
                "cached_tokens": 0,
            },
        )
        entry["calls"] += 1
        if isinstance(result, dict):
            for field in ("input_tokens", "output_tokens", "total_tokens", "cached_tokens"):
                value = result.get(field)
                if isinstance(value, int) and not isinstance(value, bool):
                    entry[field] += value

    def get_usage_stats(self) -> Dict[str, Any]:
        """Snapshot of per-model usage counters with totals."""
        counters = getattr(self, "usage_counters", None) or {}
        by_model = {key: dict(entry) for key, entry in counters.items()}
        return {
            "by_model": by_model,
            "total_calls": sum(e.get("calls", 0) for e in by_model.values()),
            "total_input_tokens": sum(
                e.get("input_tokens", 0) for e in by_model.values()
            ),
            "total_output_tokens": sum(
                e.get("output_tokens", 0) for e in by_model.values()
            ),
            "total_tokens": sum(e.get("total_tokens", 0) for e in by_model.values()),
            "total_cached_tokens": sum(
                e.get("cached_tokens", 0) for e in by_model.values()
            ),
        }

    async def generate(
        self,
        prompt: str,
        model: Optional[str] = None,
        system: Optional[str] = None,
        temperature: float = DEFAULT_TEMPERATURE,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        use_cache: bool = False,
        user_api_key: Optional[str] = None,
        user_id: Optional[str] = None,
        use_google_search_grounding: bool = False,
        provider: Optional[str] = None,
        tier: Optional[str] = None,
        json_mode: bool = False,
        validate: Optional[Callable[[str], bool]] = None,
    ) -> Dict[str, Any]:
        """
        Generate a response with optional caching.

        Args:
            prompt: User prompt
            model: Optional model override
            system: Optional system instruction
            temperature: Sampling temperature
            max_tokens: Max output tokens
            use_cache: When True, use Redis LLM response cache
            user_api_key: Optional BYOK key
            user_id: Scopes cache key for personal prompts
            use_google_search_grounding: Web-search / Google grounding flag
            provider: Explicit provider name (required for per-user routing)
            tier: "lite" downgrades to the provider's lite model when
                llm_efficiency_mode is "cheap" (others keep ``model``)
            json_mode: Ask the provider for JSON-only output where supported
            validate: Optional response checker; with tier="lite" a failed
                check cascades once to the original (quality) model

        Returns:
            Normalized generate result dict

        Raises:
            LLMError: On upstream failure after retries
        """
        cache_provider = None
        if provider:
            cache_provider = normalize_provider_name(provider)

        resolved_provider = self._resolved_provider_name(provider)

        lite_enabled = tier == "lite" and self._efficiency_enabled()
        effective_model = model
        if lite_enabled:
            effective_model = (
                lite_model_for_provider(provider or resolved_provider) or model
            )

        if use_cache:
            try:
                from utils.cache import get_cached_llm_response

                cached_response = await get_cached_llm_response(
                    prompt,
                    system,
                    user_id,
                    provider=cache_provider,
                    model=effective_model,
                    temperature=temperature,
                    use_grounding=use_google_search_grounding,
                )
                if cached_response:
                    logger.info("LLM response served from cache")
                    cached_response["from_cache"] = True
                    return cached_response
            except Exception as cache_error:
                logger.warning(
                    "Cache lookup failed, proceeding with API call: %s",
                    sanitize_log_value(str(cache_error)),
                )

        api_start = perf_counter()
        try:
            result = await self._generate_with_retry(
                prompt=prompt,
                model=effective_model,
                system=system,
                temperature=temperature,
                max_tokens=max_tokens,
                user_api_key=user_api_key,
                use_google_search_grounding=use_google_search_grounding,
                provider=provider,
                json_mode=json_mode,
            )
        except Exception as primary_error:
            # Primary→lite fallback: when the caller's model fails retryable
            # (503 demand spike, timeout, ...) after tenacity retries, one
            # attempt on the provider's lite model beats failing the feature
            # outright (mirrors the lite→quality validation cascade below).
            # Non-retryable errors (bad key/model) and cancellations surface
            # unchanged; a failed lite attempt re-raises the primary error.
            lite_model = lite_model_for_provider(provider or resolved_provider)
            if (
                lite_enabled
                or not lite_model
                or lite_model == effective_model
                or not _is_retryable(primary_error)
            ):
                raise
            logger.warning(
                "LLM primary model failed (provider=%s model=%s); retrying once on lite model %s: %s",
                sanitize_log_value(str(resolved_provider)),
                sanitize_log_value(str(effective_model)),
                sanitize_log_value(str(lite_model)),
                sanitize_log_value(str(primary_error)),
                exc_info=True,
            )
            try:
                result = await self._generate_with_retry(
                    prompt=prompt,
                    model=lite_model,
                    system=system,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    user_api_key=user_api_key,
                    use_google_search_grounding=use_google_search_grounding,
                    provider=provider,
                    json_mode=json_mode,
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                raise primary_error
        first_result = result
        first_model = (
            first_result.get("model") if isinstance(first_result, dict) else None
        ) or effective_model
        self._record_usage(resolved_provider, first_model, first_result)

        # Lite-tier cascade: a response that fails validation retries once on
        # the original (quality) model instead of being served as-is.
        if (
            lite_enabled
            and validate is not None
            and effective_model != model
            and isinstance(result, dict)
        ):
            try:
                passes = bool(validate(result.get("response") or ""))
            except Exception:
                passes = True  # a broken validator must not fail the call
            if not passes:
                try:
                    cascade_result = await self._generate_with_retry(
                        prompt=prompt,
                        model=model,
                        system=system,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        user_api_key=user_api_key,
                        use_google_search_grounding=use_google_search_grounding,
                        provider=provider,
                        json_mode=json_mode,
                    )
                    cascade_model = (
                        cascade_result.get("model")
                        if isinstance(cascade_result, dict)
                        else None
                    ) or model
                    self._record_usage(
                        resolved_provider, cascade_model, cascade_result
                    )
                    result = cascade_result
                except Exception as cascade_error:
                    logger.warning(
                        "LLM lite cascade retry failed, keeping first result: %s",
                        sanitize_log_value(str(cascade_error)),
                    )

        elapsed_ms = (perf_counter() - api_start) * 1000
        log_model = (
            result.get("model") if isinstance(result, dict) else None
        ) or effective_model
        logger.info(
            "LLM call provider=%s model=%s tier=%s in_tok=%s out_tok=%s elapsed_ms=%s",
            sanitize_log_value(str(resolved_provider)),
            sanitize_log_value(str(log_model)),
            sanitize_log_value(str(tier) if tier else "none"),
            sanitize_log_value(
                str(result.get("input_tokens") or 0) if isinstance(result, dict) else "0"
            ),
            sanitize_log_value(
                str(result.get("output_tokens") or 0) if isinstance(result, dict) else "0"
            ),
            sanitize_log_value(str(round(elapsed_ms))),
        )

        if use_cache and result:
            try:
                from utils.cache import cache_llm_response

                await cache_llm_response(
                    prompt,
                    result,
                    system,
                    user_id,
                    provider=cache_provider,
                    model=effective_model,
                    temperature=temperature,
                    use_grounding=use_google_search_grounding,
                )
            except Exception as cache_error:
                logger.warning(
                    "Failed to cache LLM response: %s",
                    sanitize_log_value(str(cache_error)),
                )

        return result

    async def generate_stream(
        self,
        prompt: str,
        model: Optional[str] = None,
        system: Optional[str] = None,
        temperature: float = DEFAULT_TEMPERATURE,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        user_api_key: Optional[str] = None,
        use_google_search_grounding: bool = False,
        provider: Optional[str] = None,
        tier: Optional[str] = None,
        json_mode: bool = False,
    ) -> AsyncIterator[str]:
        """
        Stream text deltas from the selected provider (no Redis cache, no retry).

        Args:
            prompt: User prompt
            model: Optional model override
            system: Optional system instruction
            temperature: Sampling temperature
            max_tokens: Max output tokens
            user_api_key: Optional BYOK key
            use_google_search_grounding: When True, providers may fall back to
                a single full-text yield
            provider: Explicit provider name for per-user routing
            tier: "lite" applies the same lite-model downgrade as generate()
                (no cascade — streams have no validate step)
            json_mode: Threaded to providers that accept it

        Yields:
            Text deltas as they arrive from the model
        """
        effective_model = model
        if tier == "lite" and self._efficiency_enabled():
            effective_model = (
                lite_model_for_provider(
                    provider or self._resolved_provider_name(provider)
                )
                or model
            )
        selected = self._get_provider(provider)
        stream_kwargs: Dict[str, Any] = {
            "model": effective_model,
            "system": system,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "user_api_key": user_api_key,
            "use_google_search_grounding": use_google_search_grounding,
        }
        if _callable_accepts_kwarg(selected.generate_stream, "json_mode"):
            stream_kwargs["json_mode"] = json_mode
        async for delta in selected.generate_stream(prompt, **stream_kwargs):
            yield delta

    @retry(
        stop=stop_after_attempt(MAX_RETRIES),
        wait=_retry_wait,
        retry=retry_if_exception(_is_retryable),
        before_sleep=before_sleep_log(logger, logging.WARNING),
        reraise=True,
    )
    async def _generate_with_retry(
        self,
        prompt: str,
        model: Optional[str] = None,
        system: Optional[str] = None,
        temperature: float = DEFAULT_TEMPERATURE,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        user_api_key: Optional[str] = None,
        use_google_search_grounding: bool = False,
        provider: Optional[str] = None,
        json_mode: bool = False,
    ) -> Dict[str, Any]:
        """Retry wrapper around the selected provider."""
        selected = self._get_provider(provider)

        # Gemini: route through the facade helper; tests patch it.
        # GeminiProvider._generate_with_google_ai accepts json_mode.
        if isinstance(selected, GeminiProvider):
            # Pass the selected provider explicitly — never swap shared
            # instance state (self._provider/self.api_key) around the call:
            # concurrent calls for different providers would race on it.
            return await self._generate_with_google_ai(
                _provider=selected,
                prompt=prompt,
                model=model,
                system=system,
                temperature=temperature,
                max_tokens=max_tokens,
                user_api_key=user_api_key,
                use_google_search_grounding=use_google_search_grounding,
                json_mode=json_mode,
            )

        generate_kwargs: Dict[str, Any] = {
            "model": model,
            "system": system,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "user_api_key": user_api_key,
            "use_google_search_grounding": use_google_search_grounding,
        }
        if _callable_accepts_kwarg(selected.generate, "json_mode"):
            generate_kwargs["json_mode"] = json_mode
        return await selected.generate(prompt, **generate_kwargs)

    # -------------------------------------------------------------------------
    # Gemini-compatible helpers (delegate to GeminiProvider for unit tests)
    # -------------------------------------------------------------------------

    @staticmethod
    def _build_generate_config(
        *,
        temperature: float,
        max_tokens: int,
        use_google_search_grounding: bool,
        model: Optional[str] = None,
        system: Optional[str] = None,
        json_mode: bool = False,
    ) -> Any:
        return GeminiProvider._build_generate_config(
            temperature=temperature,
            max_tokens=max_tokens,
            use_google_search_grounding=use_google_search_grounding,
            model=model,
            system=system,
            json_mode=json_mode,
        )

    async def _generate_with_google_ai(
        self, _provider: Optional[GeminiProvider] = None, **kwargs: Any
    ) -> Dict[str, Any]:
        provider = _provider if _provider is not None else self._provider
        assert isinstance(provider, GeminiProvider)
        return await provider._generate_with_google_ai(**kwargs)

    async def health_check(self) -> bool:
        """Delegate health check to the default provider."""
        return await self._provider.health_check()


# Backward-compatible class name
GeminiClient = LLMClient


def reset_llm_client() -> None:
    """Reset the global LLM client singleton."""
    global _llm_client
    _llm_client = None
    logger.info("Reset LLM client")


def reset_gemini_client() -> None:
    """Alias for reset_llm_client (backward compatible)."""
    reset_llm_client()


def get_llm_usage_stats() -> Dict[str, Any]:
    """Usage counters of the singleton client (empty shape before first use)."""
    if _llm_client is None:
        return {
            "by_model": {},
            "total_calls": 0,
            "total_input_tokens": 0,
            "total_output_tokens": 0,
            "total_tokens": 0,
            "total_cached_tokens": 0,
        }
    return _llm_client.get_usage_stats()


async def get_llm_client() -> LLMClient:
    """
    Get or create the global LLM client singleton.

    Returns:
        Shared LLMClient instance
    """
    global _llm_client
    if _llm_client is None:
        _llm_client = LLMClient()
        logger.info(
            "Initialized LLM client provider=%s",
            sanitize_log_value(_llm_client.provider_name),
        )
    return _llm_client


async def get_gemini_client() -> LLMClient:
    """Alias for get_llm_client (backward compatible)."""
    return await get_llm_client()


async def check_llm_health() -> bool:
    """
    Check whether the configured LLM provider is healthy.

    Returns:
        True when healthy / reachable (including quota 429)
    """
    try:
        client = await get_llm_client()
        response = await client.health_check()
        if not response:
            logger.warning("LLM health check failed: Service not responsive")
            return False
        server_has_key = bool(client.api_key)
        if client.provider_name == "ollama":
            server_has_key = True
        if server_has_key:
            logger.info(
                "LLM health check successful provider=%s",
                sanitize_log_value(client.provider_name),
            )
        return True
    except Exception as e:
        logger.error(
            "LLM health check failed: %s",
            sanitize_log_value(str(e)),
            exc_info=True,
        )
        return False


async def check_gemini_health() -> bool:
    """Alias for check_llm_health (backward compatible)."""
    return await check_llm_health()


async def close_llm_client() -> None:
    """Drop the singleton reference (no open sockets held at facade level)."""
    global _llm_client
    if _llm_client:
        _llm_client = None
        logger.info("LLM client connection closed")


async def close_gemini_client() -> None:
    """Alias for close_llm_client (backward compatible)."""
    await close_llm_client()
