"""Decision-model resolution paths in CompanyResearchAgent (merged flow).

The decision client is mocked; these tests assert the no-harm contract
at the ``_research_company_with_llm`` level: off/shadow never override the
research call's own ``employer_resolution``, active only wins above the
confidence floor with a consistent cross-check, and every decision failure
falls back to the research-emitted resolution.
"""

import json
from typing import Any, Dict
from unittest.mock import AsyncMock

import pytest

import agents.company_research as company_research

JOB_ANALYSIS: Dict[str, Any] = {
    "job_title": "Software Engineer",
    "industry": "Technology",
    "employer_type": None,
}

LLM_RESOLUTION: Dict[str, Any] = {
    "resolved_company_name": "LLM Resolved Ltd",
    "confidence": "HIGH",
    "employer_type": "direct",
    "notes": "llm answer",
}

RESEARCH_WITH_RESOLUTION: Dict[str, Any] = {
    "employer_resolution": LLM_RESOLUTION,
    "company_overview": {"industry": "Technology", "company_size": "1000+"},
    "confidence_assessment": {"overall_confidence": "HIGH"},
}


def _answers(employer_type: str, confidence: float, staffing: float) -> Dict[str, Any]:
    return {
        "employer_type": {
            "type": "choice",
            "choice": employer_type,
            "confidence": confidence,
            "probabilities": {employer_type: confidence},
        },
        "staffing_posted": {"type": "noul", "noul": staffing},
    }


@pytest.fixture
def agent() -> company_research.CompanyResearchAgent:
    gemini = AsyncMock()
    gemini.generate = AsyncMock(
        return_value={"response": json.dumps(RESEARCH_WITH_RESOLUTION), "filtered": False}
    )
    instance = company_research.CompanyResearchAgent(gemini_client=gemini)
    return instance


@pytest.fixture
def patch_decision(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Patch mode/decide/min-confidence in the agent module namespace."""
    holder: Dict[str, Any] = {}

    def _setup(
        mode: str, answers: Any = None, min_confidence: float = 0.75
    ) -> AsyncMock:
        decide_mock = AsyncMock(return_value=answers)
        monkeypatch.setattr(company_research, "decision_model_mode", lambda: mode)
        monkeypatch.setattr(company_research, "decide", decide_mock)
        monkeypatch.setattr(
            company_research, "decision_min_confidence", lambda: min_confidence
        )
        holder["decide"] = decide_mock
        return decide_mock

    holder["setup"] = _setup
    return holder


async def _run(agent: company_research.CompanyResearchAgent) -> Any:
    result, _cacheable = await agent._research_company_with_llm(
        "TechCorp", job_analysis=JOB_ANALYSIS, job_input_data={}
    )
    return result


class TestOffMode:
    @pytest.mark.asyncio
    async def test_off_never_calls_decision_model(
        self, agent: Any, patch_decision: Any
    ) -> None:
        decide_mock = patch_decision["setup"](
            "off", _answers("staffing_agency", 0.99, 0.99)
        )
        result = await _run(agent)
        decide_mock.assert_not_called()
        assert result.resolved_company_name == "LLM Resolved Ltd"
        assert result.employer_type == "direct"
        agent.gemini_client.generate.assert_awaited_once()


class TestShadowMode:
    @pytest.mark.asyncio
    async def test_shadow_agreement_keeps_llm_result(
        self, agent: Any, patch_decision: Any
    ) -> None:
        patch_decision["setup"]("shadow", _answers("direct", 0.9, 0.1))
        result = await _run(agent)
        # Research-emitted resolution wins verbatim (distinct name proves it)
        assert result.resolved_company_name == "LLM Resolved Ltd"
        assert result.employer_type == "direct"
        agent.gemini_client.generate.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_shadow_disagreement_keeps_llm_result(
        self, agent: Any, patch_decision: Any
    ) -> None:
        patch_decision["setup"]("shadow", _answers("staffing_agency", 0.95, 0.9))
        result = await _run(agent)
        assert result.employer_type == "direct"
        assert result.resolved_company_name == "LLM Resolved Ltd"

    @pytest.mark.asyncio
    async def test_shadow_decision_failure_keeps_llm_result(
        self, agent: Any, patch_decision: Any
    ) -> None:
        patch_decision["setup"]("shadow", None)
        result = await _run(agent)
        assert result.resolved_company_name == "LLM Resolved Ltd"


class TestActiveMode:
    @pytest.mark.asyncio
    async def test_high_confidence_decision_wins(
        self, agent: Any, patch_decision: Any
    ) -> None:
        patch_decision["setup"]("active", _answers("direct", 0.9, 0.1))
        result = await _run(agent)
        # Research call still runs (merged design); decision resolution wins.
        agent.gemini_client.generate.assert_awaited_once()
        assert result.employer_type == "direct"
        assert result.resolved_company_name == "TechCorp"  # name never invented
        assert "decision model" in (result.disambiguation_notes or "").lower()

    @pytest.mark.asyncio
    async def test_staffing_agency_accepted_when_consistent(
        self, agent: Any, patch_decision: Any
    ) -> None:
        patch_decision["setup"]("active", _answers("staffing_agency", 0.8, 0.85))
        result = await _run(agent)
        agent.gemini_client.generate.assert_awaited_once()
        assert result.employer_type == "staffing_agency"

    @pytest.mark.asyncio
    async def test_below_floor_falls_back_to_llm(
        self, agent: Any, patch_decision: Any
    ) -> None:
        patch_decision["setup"]("active", _answers("direct", 0.6, 0.1))
        result = await _run(agent)
        assert result.resolved_company_name == "LLM Resolved Ltd"
        agent.gemini_client.generate.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_exactly_at_floor_is_accepted(
        self, agent: Any, patch_decision: Any
    ) -> None:
        patch_decision["setup"]("active", _answers("direct", 0.75, 0.1))
        result = await _run(agent)
        agent.gemini_client.generate.assert_awaited_once()
        assert result.resolved_company_name == "TechCorp"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "answers",
        [
            _answers("direct", 0.95, 0.9),  # choice/noul contradiction
            _answers("staffing_agency", 0.95, 0.1),  # contradiction, other way
            _answers("unknown", 0.99, 0.1),  # unknown is never actionable
            _answers("Bogus Type", 0.99, 0.1),  # not an allowed employer type
            {
                "employer_type": {
                    "type": "choice",
                    "choice": "direct",
                    "confidence": 0.9,
                }
            },  # no noul
            None,  # model down / disabled mid-flight
        ],
    )
    async def test_unusable_answers_fall_back_to_llm(
        self, agent: Any, patch_decision: Any, answers: Any
    ) -> None:
        patch_decision["setup"]("active", answers)
        result = await _run(agent)
        assert result.resolved_company_name == "LLM Resolved Ltd"
        agent.gemini_client.generate.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_decision_exception_falls_back_to_llm(
        self, agent: Any, patch_decision: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        decide_mock = patch_decision["setup"]("active", _answers("direct", 0.9, 0.1))
        decide_mock.side_effect = RuntimeError("boom")
        result = await _run(agent)
        assert result.resolved_company_name == "LLM Resolved Ltd"
        agent.gemini_client.generate.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_llm_filtered_returns_degraded_fallback(
        self, agent: Any, patch_decision: Any
    ) -> None:
        patch_decision["setup"]("active", _answers("direct", 0.6, 0.1))  # below floor
        agent.gemini_client.generate = AsyncMock(
            return_value={"response": "", "filtered": True}
        )
        result, cacheable = await agent._research_company_with_llm(
            "TechCorp", job_analysis=JOB_ANALYSIS, job_input_data={}
        )
        assert cacheable is False
        assert result.resolved_company_name is None
