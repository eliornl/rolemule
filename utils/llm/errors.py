"""LLM error types and user-facing exception mapping."""

from __future__ import annotations

from typing import Any, List, Optional

_TRANSIENT_MARKERS = (
    "timeout",
    "connect",
    "connection",
    "temporarily",
    "eof",
    "reset",
)


def _original_error_looks_transient(original_error: Optional[BaseException]) -> bool:
    """True when a wrapped error's type name/module looks network-transient.

    Deterministic wrapped errors (validation, bad input, SDK programming
    errors) deliberately return False so the client does not burn retries —
    and paid tokens — replaying a call that will fail identically.
    """
    if original_error is None:
        return False
    haystack = f"{type(original_error).__module__}.{type(original_error).__name__}".lower()
    return any(marker in haystack for marker in _TRANSIENT_MARKERS)


def parse_retry_after_header(headers: Any) -> Optional[float]:
    """Delta-seconds from a ``Retry-After`` header, or None when unusable.

    HTTP-date values and non-numeric values (including mock objects in
    tests) are ignored — only plain numeric seconds count.
    """
    if headers is None:
        return None
    try:
        raw = headers.get("retry-after")
    except Exception:
        return None
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    if isinstance(raw, str):
        try:
            return float(raw.strip())
        except ValueError:
            return None  # HTTP-date form — not parsed
    return None


# =============================================================================
# CUSTOM EXCEPTIONS
# =============================================================================


class LLMError(Exception):
    """
    Provider-agnostic LLM failure.

    Attributes:
        message: Human-readable description of the error.
        status_code: HTTP status from the upstream API, if available.
        original_error: Underlying exception, if any.
        provider: Provider name when known (gemini, openai, anthropic, ollama).
    """

    def __init__(
        self,
        message: str,
        status_code: Optional[int] = None,
        original_error: Optional[Exception] = None,
        provider: Optional[str] = None,
        retry_after: Optional[float] = None,
        retryable_override: Optional[bool] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.original_error = original_error
        self.provider = provider
        self.retry_after = retry_after
        self._retryable_override = retryable_override

    @property
    def retryable(self) -> bool:
        """True for transient failures."""
        if self._retryable_override is not None:
            return self._retryable_override
        if self.status_code is None:
            return _original_error_looks_transient(self.original_error)
        return self.status_code in (408, 429) or self.status_code >= 500


    def __repr__(self) -> str:
        parts = [f"LLMError({self.message!r}"]
        if self.status_code is not None:
            parts.append(f", status_code={self.status_code}")
        if self.provider is not None:
            parts.append(f", provider={self.provider!r}")
        if self.retry_after is not None:
            parts.append(f", retry_after={self.retry_after}")
        if self.original_error is not None:
            parts.append(f", original_error={self.original_error!r}")
        return "".join(parts) + ")"


# Backward-compatible alias — existing agents and tests import GeminiError
GeminiError = LLMError


# =============================================================================
# USER-FACING ERROR STRINGS
# =============================================================================

_GEMINI_QUOTA_USER_MESSAGE: str = (
    "The AI quota or rate limit for the configured API key was reached. "
    "Try again in a little while, review your plan and quotas for that key, "
    "or update your key under Settings → AI Setup."
)

_OPENAI_QUOTA_USER_MESSAGE: str = (
    "The OpenAI quota or rate limit for the configured API key was reached. "
    "Try again later, check your OpenAI plan and usage, or update the key."
)

_ANTHROPIC_QUOTA_USER_MESSAGE: str = (
    "The Anthropic quota or rate limit for the configured API key was reached. "
    "Try again later, check your Anthropic plan and usage, or update the key."
)

def _text_indicates_gemini_quota_exhausted(text: str) -> bool:
    """Return True if text looks like a Gemini / Google AI quota or rate-limit response."""
    if not text:
        return False
    upper = text.upper()
    if "RESOURCE_EXHAUSTED" in upper:
        return True
    lower = text.lower()
    if "exceeded your current quota" in lower or "quota exceeded" in lower:
        return True
    if "free_tier" in lower and "quota" in lower:
        return True
    if "429" in text and (
        "quota" in lower
        or "rate" in lower
        or "resource_exhausted" in lower
        or "generativelanguage" in lower
    ):
        return True
    return False


def _text_indicates_openai_quota(text: str) -> bool:
    """Return True if text looks like an OpenAI rate-limit / quota error."""
    if not text:
        return False
    lower = text.lower()
    if "insufficient_quota" in lower:
        return True
    if "rate_limit" in lower and ("openai" in lower or "tokens" in lower):
        return True
    if "429" in text and ("openai" in lower or "rate limit" in lower):
        return True
    return False


_PROVIDER_LABELS = {
    "gemini": "Gemini",
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "ollama": "Ollama",
    "deepseek": "DeepSeek",
    "glm": "Z.ai",
    "meta": "Meta",
    "kimi": "Moonshot",
    "huggingface": "Hugging Face",
    "custom": "Custom AI",
}


def _provider_label(provider: Optional[str]) -> str:
    return _PROVIDER_LABELS.get(provider or "", "AI")


_INVALID_KEY_MARKERS = (
    "api_key_invalid",
    "invalid_api_key",
    "invalid api key",
    "api key not valid",
    "incorrect api key",
)


def _text_indicates_invalid_api_key(text: str) -> bool:
    """True when the provider rejected the configured key itself.

    Gemini reports this as 400 INVALID_ARGUMENT (reason API_KEY_INVALID),
    which the status-code branches (401/403) miss — the raw upstream
    payload then leaks into workflow error_messages verbatim.
    """
    if not text:
        return False
    lower = text.lower()
    return any(marker in lower for marker in _INVALID_KEY_MARKERS)


def _text_indicates_anthropic_quota(text: str) -> bool:
    """Return True if text looks like an Anthropic rate-limit / quota error."""
    if not text:
        return False
    lower = text.lower()
    if "rate_limit" in lower and "anthropic" in lower:
        return True
    if "429" in text and ("anthropic" in lower or "claude" in lower):
        return True
    if "overloaded" in lower and "anthropic" in lower:
        return True
    return False


def _exception_chain_text(exc: BaseException) -> str:
    """Join str() of exc, LLMError.original_error, and __cause__/__context__."""
    parts: List[str] = []
    seen: set[int] = set()
    cur: Optional[BaseException] = exc
    depth = 0
    while cur is not None and id(cur) not in seen and depth < 8:
        seen.add(id(cur))
        parts.append(str(cur))
        if isinstance(cur, LLMError) and cur.original_error is not None:
            inner = cur.original_error
            if id(inner) not in seen:
                parts.append(str(inner))
        nxt = cur.__cause__ if cur.__cause__ is not None else cur.__context__
        cur = nxt
        depth += 1
    return " ".join(parts)


def user_facing_message_from_llm_exception(exc: BaseException) -> str:
    """
    Map an LLM/SDK exception to text safe for workflow error_messages and the dashboard.

    Quota / rate-limit and invalid-key errors become short, actionable
    messages; everything else returns str(exc).
    """
    if isinstance(exc, LLMError) and exc.provider == "custom":
        if exc.status_code in (401, 403):
            return (
                "The Custom AI API key was rejected. "
                "Check the key under Settings → AI Setup."
            )
        if exc.status_code == 402:
            return (
                "The Custom AI gateway reported a billing error. "
                "Check your gateway account and balance."
            )
        if exc.status_code == 429:
            return (
                "The Custom AI quota or rate limit was reached. "
                "Try again later or check your gateway usage."
            )
    combined = _exception_chain_text(exc)
    # Provider-specific markers first (avoid Gemini false positives on shared "429"+"quota")
    if _text_indicates_openai_quota(combined):
        return _OPENAI_QUOTA_USER_MESSAGE
    if _text_indicates_anthropic_quota(combined):
        return _ANTHROPIC_QUOTA_USER_MESSAGE
    if _text_indicates_gemini_quota_exhausted(combined):
        return _GEMINI_QUOTA_USER_MESSAGE
    if _text_indicates_invalid_api_key(combined):
        label = _provider_label(exc.provider if isinstance(exc, LLMError) else None)
        return (
            f"The {label} API key was rejected. "
            "Check the key under Settings → AI Setup."
        )
    if isinstance(exc, LLMError) and exc.status_code == 402:
        return (
            "The DeepSeek account balance is insufficient. "
            "Top up the key's account or update the key under Settings → AI Setup."
        )
    if isinstance(exc, LLMError) and exc.status_code == 429 and exc.provider in (
        "deepseek",
        "glm",
        "meta",
        "kimi",
        "huggingface",
    ):
        label = {
            "deepseek": "DeepSeek",
            "glm": "Z.ai",
            "meta": "Meta",
            "kimi": "Moonshot",
            "huggingface": "Hugging Face",
        }.get(exc.provider or "", "AI")
        return (
            f"The {label} quota or rate limit for the configured API key was reached. "
            "Try again later, check the plan and usage, or update the key."
        )
    if isinstance(exc, LLMError) and exc.status_code in (401, 403):
        label = _provider_label(exc.provider)
        return (
            f"The {label} API key was rejected. "
            "Check the key under Settings → AI Setup."
        )
    if isinstance(exc, LLMError) and exc.status_code == 404:
        return (
            "The selected model is not available for this API key. "
            "Pick another model under Settings → AI Setup."
        )
    if isinstance(exc, LLMError):
        # Unmapped provider failures (400/413/422/5xx/network) embed raw
        # upstream payloads in str(exc) — never surface those verbatim.
        return "The AI provider request failed. Please try again."
    return str(exc)


def should_retry_without_grounding(exc: BaseException) -> bool:
    """Decide whether retrying a grounded LLM call ungrounded can help.

    The ungrounded retry exists for grounding-specific failures (tool/server
    errors). Auth rejection, billing, missing-model, and quota failures are
    provider/account-level: they fail identically without grounding, so the
    retry would only double cost and latency.

    Args:
        exc: Exception raised by the grounded generate() call

    Returns:
        True if an ungrounded retry is worthwhile, False to surface exc
    """
    if isinstance(exc, LLMError) and exc.status_code in (401, 402, 403, 404):
        return False
    if is_llm_quota_or_rate_limit_exception(exc):
        return False
    return True


def is_llm_quota_or_rate_limit_exception(exc: BaseException) -> bool:
    """Return True when an exception looks like any supported provider quota/rate limit."""
    if isinstance(exc, LLMError) and exc.status_code == 429:
        return True
    combined = _exception_chain_text(exc)
    if "insufficient balance" in combined.lower():  # DeepSeek 402
        return True
    return (
        _text_indicates_gemini_quota_exhausted(combined)
        or _text_indicates_openai_quota(combined)
        or _text_indicates_anthropic_quota(combined)
    )
