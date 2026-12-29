"""Provider model allowlists for BYOK Settings — single source of truth.

IDs verified against provider docs (Dec 2026):
- Gemini: https://ai.google.dev/gemini-api/docs/models
- OpenAI: https://developers.openai.com/api/docs/models
- Anthropic: https://platform.claude.com/docs/en/about-claude/models/overview
- Ollama: https://ollama.com/library (local pull tags only, no ``:cloud``)

Each list is ordered recommended-first; the first entry is the default.
A stored ``preferred_model`` not in its provider's list is dropped by the
resolver and falls back to the provider default.
"""

from __future__ import annotations

from typing import Dict, FrozenSet, List, Optional, Tuple

from utils.llm.constants import VALID_LLM_PROVIDERS

# provider -> [(model id, dropdown label)] in recommended-first order
_MODELS: Dict[str, List[Tuple[str, str]]] = {
    "gemini": [
        ("gemini-3.8-flash", "Gemini 3.8 Flash — best speed & quality (recommended)"),
        ("gemini-4-hydrogen", "Gemini 4 Hydrogen — frontier everyday intelligence"),
        ("gemini-3.5-flash-lite", "Gemini 3.5 Flash-Lite — fastest & cheapest"),
        ("gemini-4-neon", "Gemini 4 Neon — fast frontier intelligence"),
        ("gemini-4-carbon", "Gemini 4 Carbon — strongest reasoning"),
    ],
    "openai": [
        ("gpt-6-luna", "GPT-6 Luna — most efficient high volume (recommended)"),
        ("gpt-6.1-terra", "GPT-6.1 Terra — fast, balanced intelligence & cost"),
        ("gpt-6.2-sol", "GPT-6.2 Sol — go-to everyday frontier"),
        ("gpt-6.3-astra", "GPT-6.3 Astra — flagship hardest reasoning"),
    ],
    "anthropic": [
        ("claude-sonnet-5-5", "Claude Sonnet 5.5 — best speed & intelligence (recommended)"),
        ("claude-haiku-5-5", "Claude Haiku 5.5 — fastest & cheapest"),
        ("claude-opus-5-5", "Claude Opus 5.5 — long-running agentic coding"),
        ("claude-fable-5-2", "Claude Fable 5.2 — highest capability"),
    ],
    "ollama": [
        ("gemma4", "Gemma 4 — fast local general & tools (recommended)"),
        ("qwen4", "Qwen 4 — newest Alibaba agents & coding (heavy)"),
        ("gpt-oss", "GPT-OSS — OpenAI open weights, tools & thinking"),
        ("qwen3.8", "Qwen 3.8 — previous flagship (27B)"),
        ("qwen3.5", "Qwen 3.5 — many sizes incl. small/light"),
    ],
    "deepseek": [
        ("deepseek-flash", "DeepSeek Flash — fast & cheapest (recommended)"),
        ("deepseek-v4-pro", "DeepSeek V4 Pro — strongest reasoning"),
    ],
    "glm": [
        ("glm-5.3-flash", "GLM-5.3 Flash — fast & cheapest (recommended)"),
        ("glm-4.7", "GLM-4.7 — balanced flagship value"),
        ("glm-5.3-flashx", "GLM-5.3 FlashX — faster mid-tier"),
        ("glm-5.4", "GLM-5.4 — flagship agents & coding"),
    ],
    "meta": [
        ("muse-spark-1.3", "Muse Spark 1.3 — latest Meta flagship (recommended)"),
        ("muse-spark-1.2", "Muse Spark 1.2 — previous Meta flagship"),
        ("muse-spark-1.1", "Muse Spark 1.1 — first Meta API flagship"),
    ],
    "kimi": [
        ("kimi-k3.1-pro", "Kimi K3.1 Pro — flagship 1M context (recommended)"),
        ("kimi-k3.1-pro-highspeed", "Kimi K3.1 Pro Highspeed — 2-3× faster"),
        ("kimi-k3", "Kimi K3 — previous open flagship"),
    ],
    "huggingface": [
        ("deepseek-ai/DeepSeek-V4.1-Flash", "DeepSeek V4.1 Flash via HF (recommended)"),
        ("zai-org/GLM-5.3-Flash", "GLM-5.3 Flash via HF"),
        ("moonshotai/Kimi-K3.1-Pro", "Kimi K3.1 Pro via HF"),
        ("zai-org/GLM-5.3", "GLM-5.3 via HF"),
        ("openai/gpt-oss-120b", "GPT-OSS 120B via HF"),
    ],
}

MODEL_LABELS: Dict[str, str] = {
    model: label for entries in _MODELS.values() for model, label in entries
}


# Cheapest/fastest labelled model per provider, used by the LLM client's
# ``tier="lite"`` downgrade when ``llm_efficiency_mode == "cheap"``.
# meta / kimi / huggingface intentionally map to their head defaults: no
# cheaper labelled model exists in their allowlists. ollama is intentionally
# absent: it is already free/local, and forcing a specific local model would
# break installs that pulled a different one (lite tier falls back to the
# user's chosen model).
# custom is also intentionally absent: available models and their costs
# depend on the configured gateway.
LITE_MODEL_FOR_PROVIDER: Dict[str, str] = {
    "gemini": "gemini-3.5-flash-lite",
    "openai": "gpt-6-luna",
    "anthropic": "claude-haiku-5-5",
    "deepseek": "deepseek-flash",
    "glm": "glm-5.3-flash",
    "meta": "muse-spark-1.3",
    "kimi": "kimi-k3.1-pro",
    "huggingface": "deepseek-ai/DeepSeek-V4.1-Flash",
}


def lite_model_for_provider(provider: Optional[str]) -> Optional[str]:
    """Return the lite-tier model id for a provider, or None when unknown."""
    if not provider or not isinstance(provider, str):
        return None
    return LITE_MODEL_FOR_PROVIDER.get(provider.strip().lower())


def _custom_model_entries() -> List[Tuple[str, str]]:
    """Return the administrator-configured custom model."""
    from config.settings import get_settings

    model = (get_settings().custom_model or "").strip()
    return [(model, model)] if model else []


def valid_models_for_provider(provider: str) -> FrozenSet[str]:
    """Return the allowlist of model ids for a provider."""
    if provider == "custom":
        return frozenset(m for m, _ in _custom_model_entries())
    return frozenset(m for m, _ in _MODELS.get(provider, []))


def model_list_for_provider(provider: str) -> List[str]:
    """Ordered model ids for Settings UI dropdowns."""
    if provider == "custom":
        return [m for m, _ in _custom_model_entries()]
    return [m for m, _ in _MODELS.get(provider, [])]


def model_label(model_id: str) -> str:
    """Return a human-readable label for a model id."""
    return MODEL_LABELS.get(model_id, model_id)


def models_payload() -> Dict[str, List[str]]:
    """All provider → model lists for GET /api-key/status."""
    return {name: model_list_for_provider(name) for name in sorted(VALID_LLM_PROVIDERS)}


def models_labeled_payload() -> Dict[str, List[Dict[str, str]]]:
    """Provider → [{id, label}] for richer Settings dropdowns."""
    return {
        name: [
            {"id": m, "label": label}
            for m, label in (
                _custom_model_entries()
                if name == "custom"
                else _MODELS.get(name, [])
            )
        ]
        for name in sorted(VALID_LLM_PROVIDERS)
    }


def is_valid_model_for_provider(provider: str, model: Optional[str]) -> bool:
    """True when model is None/empty (system default) or in the allowlist."""
    if model is None or (isinstance(model, str) and not model.strip()):
        return True
    return model.strip() in valid_models_for_provider(provider)


def default_model_for_provider(provider: str, settings: object = None) -> str:
    """Server default model for a provider (settings env wins, else list head)."""
    if settings is None:
        from config.settings import get_settings
        settings = get_settings()
    if provider == "custom":
        return (getattr(settings, "custom_model", None) or "").strip()

    attr = {
        "gemini": "gemini_model",
        "openai": "openai_model",
        "anthropic": "anthropic_model",
        "ollama": "ollama_model",
        "deepseek": "deepseek_model",
        "glm": "glm_model",
        "meta": "meta_model",
        "kimi": "kimi_model",
        "huggingface": "huggingface_model",
    }.get(provider, "gemini_model")
    head = _MODELS.get(provider, _MODELS["gemini"])[0][0]
    return str(getattr(settings, attr, head) or head)
