"""Tests for scripts/llm_eval.py scorer + fixture validity (no live LLM)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest


def _load(name: str):
    path = Path(__file__).resolve().parent.parent.parent / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"{name}_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


llm_eval = _load("llm_eval")
score_case = llm_eval.score_case

EXPECTED = {
    "job_title_contains": "Backend Engineer",
    "company_contains": "Harborline",
    "required_skills_any": ["Python", "PostgreSQL", "FastAPI", "Redis"],
    "recommendation_in": ["STRONG_MATCH", "GOOD_MATCH"],
    "score_min": 0.65,
    "score_max": 1.0,
}


def _perfect_job_analysis(**overrides):
    analysis = {
        "job_title": "Senior Backend Engineer",
        "company_name": "Harborline Systems",
        "required_skills": ["Python", "PostgreSQL", "FastAPI", "Redis", "Docker"],
    }
    analysis.update(overrides)
    return analysis


def _perfect_profile_matching(**overrides):
    matching = {
        "executive_summary": {"recommendation": "STRONG_MATCH"},
        "final_scores": {"overall_match_score": 0.9},
    }
    matching.update(overrides)
    return matching


def test_perfect_outputs_pass_with_accuracy_one() -> None:
    result = score_case(EXPECTED, _perfect_job_analysis(), _perfect_profile_matching())
    assert result["accuracy"] == 1.0
    assert result["passed"] is True
    assert all(result["checks"].values())


def test_overall_fit_key_variant_also_scores() -> None:
    matching = _perfect_profile_matching(final_scores={"overall_fit": 0.8})
    result = score_case(EXPECTED, _perfect_job_analysis(), matching)
    assert result["checks"]["score_in_band"] is True


def test_missing_company_fails_only_that_check() -> None:
    analysis = _perfect_job_analysis(company_name=None)
    result = score_case(EXPECTED, analysis, _perfect_profile_matching())
    assert result["checks"]["company_contains"] is False
    assert result["passed"] is False
    assert result["accuracy"] == pytest.approx(0.8)


def test_skills_half_boundary() -> None:
    # 2 of 4 expected skills present = exactly half -> pass.
    half = _perfect_job_analysis(required_skills=["python", "REDIS"])
    result = score_case(EXPECTED, half, _perfect_profile_matching())
    assert result["checks"]["required_skills_any"] is True

    # 1 of 4 present = below half -> fail.
    below = _perfect_job_analysis(required_skills=["Python"])
    result = score_case(EXPECTED, below, _perfect_profile_matching())
    assert result["checks"]["required_skills_any"] is False


def test_score_out_of_band_fails_that_check() -> None:
    matching = _perfect_profile_matching(final_scores={"overall_match_score": 0.2})
    result = score_case(EXPECTED, _perfect_job_analysis(), matching)
    assert result["checks"]["score_in_band"] is False
    assert result["passed"] is False


def test_missing_score_fails_band_check() -> None:
    matching = _perfect_profile_matching(final_scores={})
    result = score_case(EXPECTED, _perfect_job_analysis(), matching)
    assert result["checks"]["score_in_band"] is False


def test_none_outputs_score_zero() -> None:
    result = score_case(EXPECTED, None, None)
    assert result["accuracy"] == 0.0
    assert result["passed"] is False
    assert not any(result["checks"].values())


def test_fixtures_are_valid() -> None:
    fixtures_dir = (
        Path(__file__).resolve().parent.parent.parent / "tests" / "eval" / "fixtures"
    )
    paths = sorted(fixtures_dir.glob("*.json"))
    assert len(paths) >= 2
    for path in paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(data["name"], str) and data["name"]
        assert isinstance(data["job_content"], str) and data["job_content"]
        assert isinstance(data["user_profile"], dict) and data["user_profile"]
        expected = data["expected"]
        for key in (
            "job_title_contains",
            "company_contains",
            "required_skills_any",
            "recommendation_in",
            "score_min",
            "score_max",
        ):
            assert key in expected, f"{path.name} missing expected.{key}"
        assert isinstance(expected["required_skills_any"], list)
        assert isinstance(expected["recommendation_in"], list)
        assert expected["score_min"] <= expected["score_max"]
