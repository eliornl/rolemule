"""Unit tests for utils.llm.models allowlists and helpers."""

from types import SimpleNamespace
from unittest.mock import patch

from utils.llm.models import (
    default_model_for_provider,
    is_valid_model_for_provider,
    model_label,
    model_list_for_provider,
    models_labeled_payload,
    models_payload,
    valid_models_for_provider,
)


def test_valid_models_for_provider_known_and_unknown() -> None:
    assert "gemini-3.8-flash" in valid_models_for_provider("gemini")
    assert "gpt-6-luna" in valid_models_for_provider("openai")
    assert valid_models_for_provider("unknown") == frozenset()


def test_model_list_and_label() -> None:
    gemini = model_list_for_provider("gemini")
    assert gemini[0] == "gemini-3.8-flash"
    assert model_list_for_provider("nope") == []
    assert "Flash" in model_label("gemini-3.8-flash")
    assert model_label("totally-unknown-model") == "totally-unknown-model"


def test_models_payloads() -> None:
    payload = models_payload()
    assert set(payload.keys()) >= {"anthropic", "gemini", "ollama", "openai"}
    assert payload["ollama"][0] == "gemma4"
    labeled = models_labeled_payload()
    assert labeled["gemini"][0]["id"] == "gemini-3.8-flash"
    assert "label" in labeled["gemini"][0]


def test_model_list_heads_are_current_defaults() -> None:
    assert model_list_for_provider("gemini")[0] == "gemini-3.8-flash"
    assert model_list_for_provider("openai")[0] == "gpt-6-luna"
    assert model_list_for_provider("anthropic")[0] == "claude-sonnet-5-5"
    assert model_list_for_provider("deepseek")[0] == "deepseek-flash"
    assert model_list_for_provider("glm")[0] == "glm-5.3-flash"
    assert model_list_for_provider("meta")[0] == "muse-spark-1.3"
    assert model_list_for_provider("kimi")[0] == "kimi-k3.1-pro"
    assert model_list_for_provider("huggingface")[0] == "deepseek-ai/DeepSeek-V4.1-Flash"
    assert "nvidia" not in valid_models_for_provider("nvidia")
    # Retired/routed ids must not be offered.
    assert "gemini-2.5-flash" not in valid_models_for_provider("gemini")
    assert "gpt-5.6-luna" not in valid_models_for_provider("openai")
    assert "claude-sonnet-5" not in valid_models_for_provider("anthropic")


def test_is_valid_model_for_provider() -> None:
    assert is_valid_model_for_provider("gemini", None) is True
    assert is_valid_model_for_provider("gemini", "") is True
    assert is_valid_model_for_provider("gemini", "  ") is True
    assert is_valid_model_for_provider("gemini", "gemini-3.8-flash") is True
    assert is_valid_model_for_provider("gemini", "gpt-6-luna") is False


def test_default_model_for_provider() -> None:
    settings = SimpleNamespace(
        gemini_model="gemini-2.5-flash",
        openai_model="gpt-5.5",
        anthropic_model="claude-haiku-4-5",
        ollama_model="granite4.1",
    )
    assert default_model_for_provider("gemini", settings) == "gemini-2.5-flash"
    assert default_model_for_provider("openai", settings) == "gpt-5.5"
    assert default_model_for_provider("anthropic", settings) == "claude-haiku-4-5"
    assert default_model_for_provider("ollama", settings) == "granite4.1"
    assert default_model_for_provider("unknown", settings) == "gemini-2.5-flash"
    # settings=None resolves get_settings at call time
    assert isinstance(default_model_for_provider("gemini"), str)
    # Missing settings attrs fall back to each provider's own list head
    bare = SimpleNamespace()
    assert default_model_for_provider("openai", bare) == "gpt-6-luna"
    assert default_model_for_provider("anthropic", bare) == "claude-sonnet-5-5"
    assert default_model_for_provider("ollama", bare) == "gemma4"
    assert default_model_for_provider("deepseek", bare) == "deepseek-flash"
    assert default_model_for_provider("glm", bare) == "glm-5.3-flash"
    assert default_model_for_provider("meta", bare) == "muse-spark-1.3"
    assert default_model_for_provider("kimi", bare) == "kimi-k3.1-pro"
    assert default_model_for_provider("huggingface", bare) == "deepseek-ai/DeepSeek-V4.1-Flash"
    assert default_model_for_provider("unknown", bare) == "gemini-3.8-flash"


def test_custom_configured_model() -> None:
    settings = SimpleNamespace(custom_model="test-model")

    with patch("config.settings.get_settings", return_value=settings):
        assert valid_models_for_provider("custom") == frozenset({"test-model"})
        assert model_list_for_provider("custom") == ["test-model"]
        assert is_valid_model_for_provider("custom", "test-model") is True
        assert is_valid_model_for_provider("custom", "unknown-model") is False
        assert models_payload()["custom"] == ["test-model"]
        assert models_labeled_payload()["custom"] == [
            {"id": "test-model", "label": "test-model"}
        ]
        assert default_model_for_provider("custom") == "test-model"


def test_custom_unconfigured_model() -> None:
    settings = SimpleNamespace(custom_model=None)

    with patch("config.settings.get_settings", return_value=settings):
        assert valid_models_for_provider("custom") == frozenset()
        assert model_list_for_provider("custom") == []
        assert models_payload()["custom"] == []
        assert models_labeled_payload()["custom"] == []
        assert default_model_for_provider("custom") == ""


def test_custom_model_whitespace() -> None:
    settings = SimpleNamespace(custom_model="  test-model  ")

    with patch("config.settings.get_settings", return_value=settings):
        assert model_list_for_provider("custom") == ["test-model"]
        assert default_model_for_provider("custom") == "test-model"


def test_custom_default_does_not_fall_back_to_gemini() -> None:
    settings = SimpleNamespace(gemini_model="gemini-3.8-flash")

    assert default_model_for_provider("custom", settings) == ""