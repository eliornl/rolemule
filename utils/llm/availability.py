"""LLM credential / availability helpers used by API gates."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from utils.llm.constants import DEFAULT_LLM_PROVIDER
from utils.llm.errors import LLMError
from utils.llm.registry import normalize_provider_name
from utils.logging_config import sanitize_log_value
from utils.llm.custom_config import normalize_custom_base_url

import logging

logger = logging.getLogger(__name__)


def _settings(settings: Any = None) -> Any:
    """Return settings, resolving get_settings at call time so test patches apply."""
    if settings is not None:
        return settings
    from config.settings import get_settings

    return get_settings()


def active_llm_provider(settings: Any = None) -> str:
    """
    Return the server-admin configured provider (health / admin fallback).

    User-facing generate paths must use ``resolve_user_llm_context`` instead.
    """
    cfg = _settings(settings)
    raw = getattr(cfg, "llm_provider", None)
    if not isinstance(raw, str):
        return DEFAULT_LLM_PROVIDER
    try:
        return normalize_provider_name(raw)
    except LLMError:
        return DEFAULT_LLM_PROVIDER


def encrypted_key_attr_for_provider(provider: str) -> Optional[str]:
    """Return the User model column name for a provider's encrypted key."""
    return {
        "gemini": "gemini_api_key_encrypted",
        "openai": "openai_api_key_encrypted",
        "anthropic": "anthropic_api_key_encrypted",
        "deepseek": "deepseek_api_key_encrypted",
        "glm": "glm_api_key_encrypted",
        "meta": "meta_api_key_encrypted",
        "kimi": "kimi_api_key_encrypted",
        "huggingface": "huggingface_api_key_encrypted",
        "custom": "custom_api_key_encrypted",
    }.get(provider)


def decrypt_user_key_for_provider(user: Any, provider: str) -> Optional[str]:
    """
    Decrypt the BYOK key stored for ``provider`` on the user row.

    Args:
        user: User ORM object (or duck-typed with encrypted columns)
        provider: Canonical provider name

    Returns:
        Decrypted key, or None when missing / Ollama / decrypt failure
    """
    if provider == "ollama":
        return None
    attr = encrypted_key_attr_for_provider(provider)
    if not attr:
        return None
    encrypted = getattr(user, attr, None)
    if not encrypted:
        return None
    try:
        from utils.encryption import decrypt_api_key

        return decrypt_api_key(encrypted)
    except Exception as exc:
        logger.warning(
            "Failed to decrypt %s API key for user: %s",
            sanitize_log_value(provider),
            sanitize_log_value(str(exc)),
        )
        return None


def user_has_key_for_provider(user: Any, provider: str) -> bool:
    """Return True when the user has a stored encrypted key for the provider."""
    if provider == "ollama":
        return True
    attr = encrypted_key_attr_for_provider(provider)
    if not attr:
        return False
    return bool(getattr(user, attr, None))


@dataclass(frozen=True)
class UserLLMContext:
    """Resolved per-user LLM routing context for generate() calls."""

    provider: str
    user_api_key: Optional[str]
    preferred_model: Optional[str]
    ready: bool
    reason: Optional[str] = None


def resolve_user_llm_context(
    user: Any,
    prefs: Any = None,
    *,
    settings: Any = None,
) -> UserLLMContext:
    """
    Resolve provider + BYOK key + preferred model for a user.

    Product rules:
    - User must have chosen ``preferred_provider`` (no implicit default).
    - Cloud providers require a BYOK key for that provider.
    - Ollama requires provider pick only (no key).

    Args:
        user: User ORM object with encrypted key columns
        prefs: UserWorkflowPreferences row or dict with preferred_* fields
        settings: Optional Settings instance

    Returns:
        UserLLMContext (ready=False when CFG_6001 should be raised)
    """
    preferred_provider = _prefs_get(prefs, "preferred_provider")
    if not preferred_provider or not str(preferred_provider).strip():
        return UserLLMContext(
            provider="",
            user_api_key=None,
            preferred_model=None,
            ready=False,
            reason="no_provider",
        )

    try:
        provider = normalize_provider_name(str(preferred_provider))
    except LLMError:
        return UserLLMContext(
            provider="",
            user_api_key=None,
            preferred_model=None,
            ready=False,
            reason="invalid_provider",
        )

    preferred_model_raw = _prefs_get(prefs, "preferred_model")
    preferred_model = (
        preferred_model_raw.strip()
        if isinstance(preferred_model_raw, str) and preferred_model_raw.strip()
        else None
    )
    # Drop stale models left over after a provider switch
    if preferred_model:
        from utils.llm.models import is_valid_model_for_provider

        if not is_valid_model_for_provider(provider, preferred_model):
            preferred_model = None

    if provider == "ollama":
        return UserLLMContext(
            provider=provider,
            user_api_key=None,
            preferred_model=preferred_model,
            ready=True,
        )
    if provider == "custom":
        cfg = _settings(settings)
        model = (getattr(cfg, "custom_model", None) or "").strip()

        try:
            normalize_custom_base_url(
                getattr(cfg, "custom_api_base_url", None)
            )
            configured = bool(model)
        except ValueError:
            configured = False

        if not configured:
            return UserLLMContext(
                provider=provider,
                user_api_key=None,
                preferred_model=preferred_model,
                ready=False,
                reason="custom_provider_not_configured",
            )
    key = decrypt_user_key_for_provider(user, provider)
    if not key:
        return UserLLMContext(
            provider=provider,
            user_api_key=None,
            preferred_model=preferred_model,
            ready=False,
            reason="no_api_key",
        )

    return UserLLMContext(
        provider=provider,
        user_api_key=key,
        preferred_model=preferred_model,
        ready=True,
    )


def _prefs_get(prefs: Any, field: str) -> Any:
    """Read a preference from an ORM row or dict."""
    if prefs is None:
        return None
    if isinstance(prefs, dict):
        return prefs.get(field)
    return getattr(prefs, field, None)
