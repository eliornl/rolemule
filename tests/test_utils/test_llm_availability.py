"""Tests for utils.llm.availability helpers (per-user BYOK model)."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from utils.llm.availability import (
    active_llm_provider,
    decrypt_user_key_for_provider,
    encrypted_key_attr_for_provider,
    resolve_user_llm_context,
    user_has_key_for_provider,
)


def test_active_llm_provider() -> None:
    s = MagicMock(llm_provider="Anthropic")
    assert active_llm_provider(s) == "anthropic"


def test_active_llm_provider_invalid_and_non_string() -> None:
    assert active_llm_provider(MagicMock(llm_provider=None)) == "gemini"
    assert active_llm_provider(MagicMock(llm_provider=123)) == "gemini"
    assert active_llm_provider(MagicMock(llm_provider="not-a-provider")) == "gemini"


def test_encrypted_key_attr_for_provider() -> None:
    assert encrypted_key_attr_for_provider("gemini") == "gemini_api_key_encrypted"
    assert encrypted_key_attr_for_provider("openai") == "openai_api_key_encrypted"
    assert encrypted_key_attr_for_provider("anthropic") == "anthropic_api_key_encrypted"
    assert encrypted_key_attr_for_provider("ollama") is None
    assert encrypted_key_attr_for_provider("unknown") is None


def test_decrypt_user_key_for_provider_paths() -> None:
    user = SimpleNamespace(
        gemini_api_key_encrypted="enc",
        openai_api_key_encrypted=None,
        anthropic_api_key_encrypted=None,
    )
    assert decrypt_user_key_for_provider(user, "ollama") is None
    assert decrypt_user_key_for_provider(user, "openai") is None
    assert decrypt_user_key_for_provider(user, "unknown") is None
    with patch("utils.encryption.decrypt_api_key", return_value="sk-gemini"):
        assert decrypt_user_key_for_provider(user, "gemini") == "sk-gemini"
    with patch("utils.encryption.decrypt_api_key", side_effect=RuntimeError("bad")):
        assert decrypt_user_key_for_provider(user, "gemini") is None


def test_resolve_requires_provider() -> None:
    user = SimpleNamespace(
        gemini_api_key_encrypted=None,
        openai_api_key_encrypted=None,
        anthropic_api_key_encrypted=None,
    )
    ctx = resolve_user_llm_context(user, prefs=None, settings=MagicMock())
    assert ctx.ready is False
    assert ctx.reason == "no_provider"


def test_resolve_invalid_provider() -> None:
    user = SimpleNamespace(
        gemini_api_key_encrypted=None,
        openai_api_key_encrypted=None,
        anthropic_api_key_encrypted=None,
    )
    prefs = SimpleNamespace(preferred_provider="nope", preferred_model=None)
    ctx = resolve_user_llm_context(user, prefs, settings=MagicMock())
    assert ctx.ready is False
    assert ctx.reason == "invalid_provider"


def test_resolve_gemini_key_alone_not_ready_without_provider() -> None:
    """Product rule: preferred_provider is required (migration backfills existing rows)."""
    user = SimpleNamespace(
        gemini_api_key_encrypted="enc:v1:fake",
        openai_api_key_encrypted=None,
        anthropic_api_key_encrypted=None,
    )
    ctx = resolve_user_llm_context(
        user, prefs=None, settings=MagicMock()
    )
    assert ctx.ready is False
    assert ctx.reason == "no_provider"


def test_resolve_drops_stale_preferred_model() -> None:
    user = SimpleNamespace(
        gemini_api_key_encrypted=None,
        openai_api_key_encrypted="enc:v1:fake",
        anthropic_api_key_encrypted=None,
    )
    prefs = SimpleNamespace(
        preferred_provider="openai",
        preferred_model="gemini-3.8-flash",  # wrong provider
    )
    with patch(
        "utils.encryption.decrypt_api_key", return_value="sk-test-openai-key-1234567890"
    ):
        ctx = resolve_user_llm_context(
            user, prefs, settings=MagicMock()
        )
    assert ctx.ready is True
    assert ctx.provider == "openai"
    assert ctx.preferred_model is None


def test_resolve_ollama_ready_without_key() -> None:
    user = SimpleNamespace(
        gemini_api_key_encrypted=None,
        openai_api_key_encrypted=None,
        anthropic_api_key_encrypted=None,
    )
    prefs = SimpleNamespace(preferred_provider="ollama", preferred_model="gemma4")
    ctx = resolve_user_llm_context(user, prefs, settings=MagicMock())
    assert ctx.ready is True
    assert ctx.provider == "ollama"
    assert ctx.user_api_key is None
    assert ctx.preferred_model == "gemma4"


def test_resolve_openai_needs_key() -> None:
    user = SimpleNamespace(
        gemini_api_key_encrypted=None,
        openai_api_key_encrypted=None,
        anthropic_api_key_encrypted=None,
    )
    prefs = SimpleNamespace(preferred_provider="openai", preferred_model=None)
    ctx = resolve_user_llm_context(user, prefs, settings=MagicMock())
    assert ctx.ready is False
    assert ctx.reason == "no_api_key"


def test_resolve_openai_with_key() -> None:
    user = SimpleNamespace(
        gemini_api_key_encrypted=None,
        openai_api_key_encrypted="enc:v1:fake",
        anthropic_api_key_encrypted=None,
    )
    prefs = SimpleNamespace(preferred_provider="openai", preferred_model="gpt-6-luna")
    with patch(
        "utils.encryption.decrypt_api_key", return_value="sk-test-openai-key-1234567890"
    ):
        ctx = resolve_user_llm_context(
            user, prefs, settings=MagicMock()
        )
    assert ctx.ready is True
    assert ctx.provider == "openai"
    assert ctx.user_api_key == "sk-test-openai-key-1234567890"


def test_resolve_prefs_dict() -> None:
    user = SimpleNamespace(
        gemini_api_key_encrypted=None,
        openai_api_key_encrypted=None,
        anthropic_api_key_encrypted=None,
    )
    ctx = resolve_user_llm_context(
        user,
        {"preferred_provider": "ollama", "preferred_model": None},
        settings=MagicMock(),
    )
    assert ctx.ready is True
    assert ctx.provider == "ollama"


def test_user_has_key_for_provider() -> None:
    user = SimpleNamespace(
        gemini_api_key_encrypted="x",
        openai_api_key_encrypted=None,
        anthropic_api_key_encrypted=None,
    )
    assert user_has_key_for_provider(user, "gemini") is True
    assert user_has_key_for_provider(user, "openai") is False
    assert user_has_key_for_provider(user, "ollama") is True
    assert user_has_key_for_provider(user, "unknown") is False


def test_custom_provider_key_mapping() -> None:
    assert encrypted_key_attr_for_provider("custom") == "custom_api_key_encrypted"


def test_resolve_custom_missing_base_url() -> None:
    user = SimpleNamespace(custom_api_key_encrypted="enc:v1:fake")
    prefs = SimpleNamespace(
        preferred_provider="custom",
        preferred_model=None,
    )
    settings = SimpleNamespace(
        custom_api_base_url="",
        custom_model="test-model",
    )

    ctx = resolve_user_llm_context(user, prefs, settings=settings)

    assert ctx.ready is False
    assert ctx.reason == "custom_provider_not_configured"


def test_resolve_custom_missing_model() -> None:
    user = SimpleNamespace(custom_api_key_encrypted="enc:v1:fake")
    prefs = SimpleNamespace(
        preferred_provider="custom",
        preferred_model=None,
    )
    settings = SimpleNamespace(
        custom_api_base_url="http://localhost:8317/v1",
        custom_model="",
    )

    ctx = resolve_user_llm_context(user, prefs, settings=settings)

    assert ctx.ready is False
    assert ctx.reason == "custom_provider_not_configured"


def test_resolve_custom_missing_key() -> None:
    user = SimpleNamespace(custom_api_key_encrypted=None)
    prefs = SimpleNamespace(
        preferred_provider="custom",
        preferred_model=None,
    )
    settings = SimpleNamespace(
        custom_api_base_url="http://localhost:8317/v1",
        custom_model="test-model",
    )

    ctx = resolve_user_llm_context(user, prefs, settings=settings)

    assert ctx.ready is False
    assert ctx.reason == "no_api_key"


def test_resolve_custom_with_key() -> None:
    user = SimpleNamespace(custom_api_key_encrypted="enc:v1:fake")
    prefs = SimpleNamespace(
        preferred_provider="custom",
        preferred_model=None,
    )
    settings = SimpleNamespace(
        custom_api_base_url="http://localhost:8317/v1",
        custom_model="test-model",
    )

    with patch(
        "utils.encryption.decrypt_api_key",
        return_value="test-custom-api-key",
    ):
        ctx = resolve_user_llm_context(user, prefs, settings=settings)

    assert ctx.ready is True
    assert ctx.provider == "custom"
    assert ctx.user_api_key == "test-custom-api-key"



def test_resolve_custom_invalid_base_url() -> None:
    user = SimpleNamespace(custom_api_key_encrypted="enc:v1:fake")
    prefs = SimpleNamespace(
        preferred_provider="custom",
        preferred_model=None,
    )
    settings = SimpleNamespace(
        custom_api_base_url="ftp://localhost:8317/v1",
        custom_model="test-model",
    )

    with patch(
        "utils.encryption.decrypt_api_key",
        return_value="test-custom-api-key",
    ) as mock_decrypt:
        ctx = resolve_user_llm_context(user, prefs, settings=settings)

    assert ctx.ready is False
    assert ctx.provider == "custom"
    assert ctx.reason == "custom_provider_not_configured"
    assert ctx.user_api_key is None
    mock_decrypt.assert_not_called()