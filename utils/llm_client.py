"""
LLM Client utility — backward-compatible facade.

Implementation lives in ``utils.llm``. Prefer ``get_llm_client()`` for new code.
Existing imports from ``utils.llm_client`` continue to work unchanged.
"""

from __future__ import annotations

from typing import Any

from config.settings import get_settings

from utils.llm.client import (
    GeminiClient,
    LLMClient,
    check_gemini_health,
    check_llm_health,
    close_gemini_client,
    close_llm_client,
    get_gemini_client,
    get_llm_client,
    get_llm_usage_stats,
    reset_gemini_client,
    reset_llm_client,
)
from utils.llm.constants import (
    DEFAULT_LLM_PROVIDER,
    DEFAULT_MAX_TOKENS,
    DEFAULT_TEMPERATURE,
    DEFAULT_TIMEOUT,
    DEFAULT_TOP_K,
    DEFAULT_TOP_P,
    MAX_RETRIES,
    RETRY_MAX_WAIT,
    RETRY_MIN_WAIT,
    VALID_LLM_PROVIDERS,
)
from utils.llm.errors import (
    GeminiError,
    LLMError,
    _GEMINI_QUOTA_USER_MESSAGE,
    _exception_chain_text,
    _text_indicates_gemini_quota_exhausted,
    is_llm_quota_or_rate_limit_exception,
    user_facing_message_from_llm_exception,
)


def __getattr__(name: str) -> Any:
    """Expose live singleton as ``_gemini_client`` for tests."""
    if name == "_gemini_client":
        from utils.llm import client as llm_client_mod

        return llm_client_mod._llm_client
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# Keep get_settings importable for legacy test patches on utils.llm_client.get_settings
__all__ = [
    "DEFAULT_LLM_PROVIDER",
    "DEFAULT_MAX_TOKENS",
    "DEFAULT_TEMPERATURE",
    "DEFAULT_TIMEOUT",
    "DEFAULT_TOP_K",
    "DEFAULT_TOP_P",
    "GeminiClient",
    "GeminiError",
    "LLMClient",
    "LLMError",
    "MAX_RETRIES",
    "RETRY_MAX_WAIT",
    "RETRY_MIN_WAIT",
    "VALID_LLM_PROVIDERS",
    "_GEMINI_QUOTA_USER_MESSAGE",
    "_exception_chain_text",
    "_text_indicates_gemini_quota_exhausted",
    "check_gemini_health",
    "check_llm_health",
    "close_gemini_client",
    "close_llm_client",
    "get_gemini_client",
    "get_llm_client",
    "get_llm_usage_stats",
    "get_settings",
    "is_llm_quota_or_rate_limit_exception",
    "reset_gemini_client",
    "reset_llm_client",
    "user_facing_message_from_llm_exception",
]
