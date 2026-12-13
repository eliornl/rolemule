"""Unit tests for Gemini GenerateContentConfig thinking/system handling."""

from utils.llm.providers.gemini import GeminiProvider


def _config(model: str, system: str | None = None):
    return GeminiProvider._build_generate_config(
        temperature=0.7,
        max_tokens=16000,
        use_google_search_grounding=False,
        model=model,
        system=system,
    )


def test_gemini4_uses_low_thinking_level() -> None:
    cfg = _config("gemini-4-hydrogen")
    assert cfg.thinking_config.thinking_level.value == "LOW"
    assert cfg.thinking_config.thinking_budget is None


def test_gemini38_flash_rejects_minimal_uses_low() -> None:
    cfg = _config("gemini-3.8-flash")
    assert cfg.thinking_config.thinking_level.value == "LOW"


def test_flash_lite_uses_minimal_thinking() -> None:
    cfg = _config("gemini-3.5-flash-lite")
    assert cfg.thinking_config.thinking_level.value == "MINIMAL"


def test_legacy_25_uses_thinking_budget_zero() -> None:
    cfg = _config("gemini-2.5-flash")
    assert cfg.thinking_config.thinking_budget == 0


def test_system_instruction_passed_through() -> None:
    cfg = _config("gemini-3.8-flash", system="be terse")
    assert cfg.system_instruction == "be terse"
