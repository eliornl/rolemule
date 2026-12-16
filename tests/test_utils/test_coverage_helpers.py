"""Targeted branch coverage for small pure helpers (llm errors, url signals, titles)."""

from __future__ import annotations

import pytest

from agents.job_analyzer import (
    _build_title_hint_block,
    _is_informal_job_title,
    _is_reliable_detected_title,
    _prefer_job_title,
)
from utils.employer_disambiguation import parse_job_url_signals
from utils.llm.errors import (
    LLMError,
    _text_indicates_anthropic_quota,
    _text_indicates_openai_quota,
    user_facing_message_from_llm_exception,
)


class TestEmployerUrlSignals:
    def test_single_label_hostname_registrable_is_host(self) -> None:
        signals = parse_job_url_signals("http://localhost:8000/jobs/1")
        assert signals is not None
        assert signals.registrable_domain == "localhost"

    def test_workday_locale_path_slug(self) -> None:
        signals = parse_job_url_signals(
            "https://acme.wd5.myworkdayjobs.com/en-US/acme_corp/job/123"
        )
        assert signals is not None
        assert signals.ats_platform == "workday"
        assert signals.ats_slug == "acme_corp"

    def test_workday_non_locale_path_slug(self) -> None:
        signals = parse_job_url_signals(
            "https://acme.wd5.myworkdayjobs.com/acme/job/123"
        )
        assert signals is not None
        assert signals.ats_slug == "acme"

    def test_missing_hostname_returns_none(self) -> None:
        assert parse_job_url_signals("http:///just/a/path") is None
        assert parse_job_url_signals("") is None
        assert parse_job_url_signals("ftp://example.com/job") is None


class TestJobTitleHelpers:
    def test_informal_titles(self) -> None:
        assert _is_informal_job_title(None) is True
        assert _is_informal_job_title("   ") is True
        assert _is_informal_job_title("backend engineer wanted") is True  # all-lowercase
        assert _is_informal_job_title("Looking to hire a backend engineer") is True
        assert _is_informal_job_title("Senior Backend Engineer") is False

    def test_reliable_detected_title(self) -> None:
        assert _is_reliable_detected_title(None) is False
        assert _is_reliable_detected_title("ab") is False
        assert _is_reliable_detected_title("LinkedIn Jobs") is False
        assert _is_reliable_detected_title("Senior Backend Engineer") is True

    def test_prefer_job_title_paths(self) -> None:
        # Reliable detected title wins over informal/missing extracted.
        assert _prefer_job_title("we are looking for x", "Staff Engineer") == "Staff Engineer"
        assert _prefer_job_title(None, "Staff Engineer") == "Staff Engineer"
        # Equal titles keep extracted.
        assert _prefer_job_title("Staff Engineer", "staff engineer") == "Staff Engineer"
        # No detected title -> extracted; nothing -> None.
        assert _prefer_job_title("Staff Engineer", None) == "Staff Engineer"
        assert _prefer_job_title(None, None) is None

    def test_title_hint_block(self) -> None:
        assert _build_title_hint_block(None, None) == ""
        assert _build_title_hint_block("  ", "") == ""
        title_only = _build_title_hint_block("Staff Engineer", None)
        assert "Job title: Staff Engineer" in title_only
        assert "Company:" not in title_only
        company_only = _build_title_hint_block(None, "Acme")
        assert "Company: Acme" in company_only
        assert "Job title:" not in company_only
        both = _build_title_hint_block("Staff Engineer", "Acme")
        assert "KNOWN HEADER" in both


class TestLlmErrorTextHeuristics:
    def test_openai_quota_text(self) -> None:
        assert _text_indicates_openai_quota("") is False
        assert _text_indicates_openai_quota("insufficient_quota: billing") is True
        assert _text_indicates_openai_quota("rate_limit exceeded for openai") is True
        assert _text_indicates_openai_quota("HTTP 429 from OpenAI") is True
        assert _text_indicates_openai_quota("something else entirely") is False

    def test_anthropic_quota_text(self) -> None:
        assert _text_indicates_anthropic_quota("") is False
        assert _text_indicates_anthropic_quota("rate_limit_error anthropic") is True
        assert _text_indicates_anthropic_quota("429 claude overloaded") is True
        assert _text_indicates_anthropic_quota("server is overloaded anthropic") is True
        assert _text_indicates_anthropic_quota("random failure") is False


class TestUserFacingLlmMessage:
    def test_402_deepseek_balance(self) -> None:
        exc = LLMError("payment required", status_code=402, provider="deepseek")
        msg = user_facing_message_from_llm_exception(exc)
        assert "DeepSeek account balance is insufficient" in msg

    @pytest.mark.parametrize(
        "provider,label",
        [
            ("deepseek", "DeepSeek"),
            ("glm", "Z.ai"),
            ("meta", "Meta"),
            ("kimi", "Moonshot"),
            ("huggingface", "Hugging Face"),
        ],
    )
    def test_429_compat_provider_labels(self, provider: str, label: str) -> None:
        exc = LLMError("slow down", status_code=429, provider=provider)
        msg = user_facing_message_from_llm_exception(exc)
        assert f"The {label} quota or rate limit" in msg

    def test_401_unknown_provider_label_fallback(self) -> None:
        exc = LLMError("unauthorized", status_code=401, provider="someone-else")
        msg = user_facing_message_from_llm_exception(exc)
        assert msg.startswith("The AI API key was rejected")

    def test_gemini_400_api_key_invalid_maps_to_rejected_key(self) -> None:
        # Gemini reports invalid keys as 400 INVALID_ARGUMENT (reason
        # API_KEY_INVALID) — the status branches miss it and the raw
        # provider payload used to leak into workflow error_messages.
        raw = (
            "Generate failed: 400 INVALID_ARGUMENT. {'error': {'code': 400, "
            "'message': 'API key not valid. Please pass a valid API key.', "
            "'status': 'INVALID_ARGUMENT', 'details': [{'reason': 'API_KEY_INVALID'}]}}"
        )
        exc = LLMError(raw, status_code=400, provider="gemini")
        msg = user_facing_message_from_llm_exception(exc)
        assert msg.startswith("The Gemini API key was rejected")
        assert "INVALID_ARGUMENT" not in msg

    def test_invalid_api_key_text_without_status(self) -> None:
        msg = user_facing_message_from_llm_exception(
            ValueError("Incorrect API key provided: sk-...")
        )
        assert msg.startswith("The AI API key was rejected")

    def test_404_model_unavailable(self) -> None:
        exc = LLMError("not found", status_code=404, provider="gemini")
        msg = user_facing_message_from_llm_exception(exc)
        assert "not available for this API key" in msg

    def test_unclassified_falls_back_to_str(self) -> None:
        # Provider-owned errors must never leak their raw payload: unmapped
        # LLMError becomes the generic sentence (detail stays in logs).
        exc = LLMError("plain failure", status_code=500, provider="gemini")
        msg = user_facing_message_from_llm_exception(exc)
        assert msg == "The AI provider request failed. Please try again."
        assert user_facing_message_from_llm_exception(ValueError("boom")) == "boom"


class TestEmployerWorkdayEmptyPath:
    def test_workday_no_path_slug_none(self) -> None:
        signals = parse_job_url_signals("https://acme.wd5.myworkdayjobs.com/")
        assert signals is not None
        assert signals.ats_platform == "workday"
        assert signals.ats_slug is None


class TestDegreeAliasesBranches:
    def test_pick_level_generic_unknown_spec(self) -> None:
        from utils.degree_aliases import DegreeAliasSpec, _pick_level_generic_option

        spec = DegreeAliasSpec(
            key="unknown-key", patterns=(), fallback_labels=("X",), option_matchers=()
        )
        assert _pick_level_generic_option(spec, ["Bachelor's Degree"]) is None

    def test_align_picks_level_generic_option(self) -> None:
        from utils.degree_aliases import align_degree_to_form_options

        assert align_degree_to_form_options("BS", ["Bachelors Degree"]) == "Bachelors Degree"


class TestSalaryMatchBranches:
    def test_parse_salary_value_variants(self) -> None:
        from utils.salary_match import parse_salary_range, parse_salary_value

        assert parse_salary_value("1..2 dollars") == 1.0
        assert parse_salary_range({"max": 150000}) == (150000.0, 150000.0)
        assert parse_salary_range("$50 per hour") == (104000.0, 104000.0)
        assert parse_salary_value(True) is None
        assert parse_salary_value(None) is None


class TestLlmTypesAndRetry:
    def test_as_generate_result_from_cache(self) -> None:
        from utils.llm.types import as_generate_result

        result = as_generate_result(response="resp", model="m1", from_cache=True)
        assert result["from_cache"] is True
        assert result["model"] == "m1"
        plain = as_generate_result(response="resp")
        assert "from_cache" not in plain

    def test_should_retry_without_grounding_generic(self) -> None:
        from utils.llm.errors import should_retry_without_grounding

        assert should_retry_without_grounding(ValueError("boom")) is True
        assert should_retry_without_grounding(RuntimeError("tool unavailable")) is True
