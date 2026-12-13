"""Branch coverage for agents/company_research.py formatters + disambiguation."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agents.company_research import (
    CompanyResearchAgent,
    _derive_research_quality,
    _format_job_context_for_research,
    _normalize_confidence,
)

RESEARCH_JSON = json.dumps(
    {
        "company_overview": {"industry": "Technology", "company_size": "1000+"},
        "confidence_assessment": {"overall_confidence": "HIGH"},
    }
)


class TestFormatJobContext:
    def test_all_optional_fields(self) -> None:
        out = _format_job_context_for_research(
            {
                "job_title": "Platform Engineer",
                "role_classification": "senior IC",
                "company_size": "500-1000",
                "team_info": "Team of eight",
                "reporting_to": "VP Engineering",
                "responsibilities": ["Build APIs"],
                "required_skills": ["Python"],
                "keywords": ["platform"],
            }
        )
        assert "Role classification: senior IC" in out
        assert "Company size (from posting): 500-1000" in out
        assert "Team / role context: Team of eight" in out
        assert "Reports to: VP Engineering" in out

    def test_minimal_job(self) -> None:
        out = _format_job_context_for_research({"job_title": "Engineer"})
        assert "Job title: Engineer" in out
        assert "Role classification" not in out


class TestConfidenceHelpers:
    def test_normalize_confidence(self) -> None:
        assert _normalize_confidence("high") == "HIGH"
        assert _normalize_confidence(" low ") == "LOW"
        assert _normalize_confidence("bogus") == "MEDIUM"
        assert _normalize_confidence(None) == "MEDIUM"

    def test_derive_research_quality(self) -> None:
        assert (
            _derive_research_quality(
                unnamed=True, disambiguation_confidence="HIGH", final_confidence="HIGH"
            )
            == "posting_only"
        )
        assert (
            _derive_research_quality(
                unnamed=False, disambiguation_confidence="LOW", final_confidence="HIGH"
            )
            == "uncertain"
        )
        assert (
            _derive_research_quality(
                unnamed=False, disambiguation_confidence="HIGH", final_confidence="low"
            )
            == "uncertain"
        )
        assert (
            _derive_research_quality(
                unnamed=False, disambiguation_confidence="HIGH", final_confidence="MEDIUM"
            )
            == "verified"
        )


def _agent(client=None) -> CompanyResearchAgent:
    agent = CompanyResearchAgent(gemini_client=client or MagicMock())
    agent._current_user_api_key = None
    agent._current_user_model = None
    agent._current_llm_provider = None
    return agent


class TestDecisionDisambiguation:
    @pytest.mark.asyncio
    async def test_decision_accepted_direct(self) -> None:
        agent = _agent()
        answers = {
            "employer_type": {"choice": "direct", "confidence": 0.92},
            "staffing_posted": {"noul": 0.05},
        }
        with patch(
            "agents.company_research.decide", AsyncMock(return_value=answers)
        ):
            out = await agent._decision_disambiguation("Acme", "ctx", "signals")
        assert out is not None
        assert out["employer_type"] == "direct"
        assert out["confidence"] == "HIGH"
        assert out["_decision_confidence"] == 0.92

    @pytest.mark.asyncio
    async def test_decision_cross_check_contradiction_returns_none(self) -> None:
        agent = _agent()
        answers = {
            "employer_type": {"choice": "staffing_agency", "confidence": 0.9},
            "staffing_posted": {"noul": 0.1},
        }
        with patch(
            "agents.company_research.decide", AsyncMock(return_value=answers)
        ):
            assert await agent._decision_disambiguation("Acme", "ctx", "") is None

    @pytest.mark.asyncio
    async def test_decision_unknown_and_empty_answers(self) -> None:
        agent = _agent()
        unknown = {
            "employer_type": {"choice": "unknown", "confidence": 0.9},
            "staffing_posted": {"noul": 0.9},
        }
        with patch(
            "agents.company_research.decide", AsyncMock(return_value=unknown)
        ):
            assert await agent._decision_disambiguation("Acme", "ctx", "") is None
        with patch(
            "agents.company_research.decide", AsyncMock(return_value={})
        ):
            assert await agent._decision_disambiguation("Acme", "ctx", "") is None

    @pytest.mark.asyncio
    async def test_decision_exception_returns_none(self) -> None:
        agent = _agent()
        with patch(
            "agents.company_research.decide",
            AsyncMock(side_effect=RuntimeError("model down")),
        ):
            assert await agent._decision_disambiguation("Acme", "ctx", "") is None


class TestRunDisambiguationStep:
    @pytest.mark.asyncio
    async def test_active_mode_accepts_decision_above_threshold(self) -> None:
        client = MagicMock()
        client.generate = AsyncMock()
        agent = _agent(client)
        decision = {
            "employer_type": "direct",
            "confidence": "HIGH",
            "_decision_confidence": 0.95,
        }
        with (
            patch("agents.company_research.decision_model_mode", return_value="active"),
            patch("agents.company_research.decision_min_confidence", return_value=0.8),
            patch.object(
                agent, "_decision_disambiguation", AsyncMock(return_value=decision)
            ),
        ):
            out = await agent._run_disambiguation_step("Acme", {}, {})
        assert out is not None
        assert out["employer_type"] == "direct"
        assert "_decision_confidence" not in out  # popped on accept
        client.generate.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_active_mode_below_threshold_falls_through_to_llm(self) -> None:
        client = MagicMock()
        client.generate = AsyncMock(
            return_value={
                "response": json.dumps({"employer_type": "direct", "confidence": "HIGH"}),
                "filtered": False,
            }
        )
        agent = _agent(client)
        decision = {"employer_type": "direct", "_decision_confidence": 0.1}
        with (
            patch("agents.company_research.decision_model_mode", return_value="active"),
            patch("agents.company_research.decision_min_confidence", return_value=0.8),
            patch.object(
                agent, "_decision_disambiguation", AsyncMock(return_value=decision)
            ),
        ):
            out = await agent._run_disambiguation_step("Acme", {}, {})
        assert out == {"employer_type": "direct", "confidence": "HIGH"}

    @pytest.mark.asyncio
    async def test_shadow_mode_logs_and_uses_llm_result(self) -> None:
        client = MagicMock()
        client.generate = AsyncMock(
            return_value={
                "response": json.dumps({"employer_type": "staffing_agency"}),
                "filtered": False,
            }
        )
        agent = _agent(client)
        decision = {"employer_type": "direct", "_decision_confidence": 0.7}
        with (
            patch("agents.company_research.decision_model_mode", return_value="shadow"),
            patch.object(
                agent, "_decision_disambiguation", AsyncMock(return_value=decision)
            ),
        ):
            out = await agent._run_disambiguation_step("Acme", {}, {})
        assert out == {"employer_type": "staffing_agency"}


def _state(job_analysis, job_input_data=None):
    return {
        "user_id": "test-user-123",
        "session_id": "sess-cr-1",
        "user_profile": {"full_name": "Test User"},
        "user_api_key": None,
        "job_input_data": job_input_data or {"input_method": "manual"},
        "job_analysis": job_analysis,
        "company_research": None,
        "profile_matching": None,
        "resume_recommendations": None,
        "cover_letter": None,
        "current_phase": "company_research",
        "workflow_status": "running",
        "agent_status": {},
        "completed_agents": ["job_analyzer"],
        "failed_agents": [],
        "current_agent": "company_research",
        "error_messages": [],
        "warning_messages": [],
        "agent_start_times": {},
    }


class TestProcessLockContention:
    @pytest.mark.asyncio
    async def test_lock_busy_waits_and_returns_cached(self) -> None:
        client = MagicMock()
        client.generate = AsyncMock()
        agent = _agent(client)
        state = _state(
            {
                "job_title": "Platform Engineer",
                "company_name": "TechCorp",
                "industry": "Technology",
            }
        )
        waited = {"industry": "Waited Industry"}
        with (
            patch(
                "agents.company_research.get_cached_company_research",
                AsyncMock(return_value=None),
            ),
            patch(
                "agents.company_research.acquire_compute_lock",
                AsyncMock(return_value=False),
            ),
            patch(
                "agents.company_research.wait_for_computed_cache",
                AsyncMock(return_value=waited),
            ),
            patch(
                "agents.company_research.release_compute_lock",
                AsyncMock(return_value=None),
            ),
        ):
            result = await agent.process(state)
        assert result["company_research"]["industry"] == "Waited Industry"
        client.generate.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_lock_wait_timeout_computes_independently(self) -> None:
        client = MagicMock()
        client.generate = AsyncMock(
            return_value={"response": RESEARCH_JSON, "filtered": False}
        )
        agent = _agent(client)
        state = _state(
            {
                "job_title": "Platform Engineer",
                "company_name": "TechCorp",
                "industry": "Technology",
            }
        )
        with (
            patch(
                "agents.company_research.get_cached_company_research",
                AsyncMock(return_value=None),
            ),
            patch(
                "agents.company_research.acquire_compute_lock",
                AsyncMock(return_value=False),
            ),
            patch(
                "agents.company_research.wait_for_computed_cache",
                AsyncMock(return_value=None),
            ),
            patch(
                "agents.company_research.release_compute_lock",
                AsyncMock(return_value=None),
            ),
            patch(
                "agents.company_research.cache_company_research",
                AsyncMock(return_value=None),
            ),
        ):
            result = await agent.process(state)
        assert result["company_research"]["industry"] == "Technology"

    @pytest.mark.asyncio
    async def test_process_prompt_includes_disambiguation_signals(self) -> None:
        client = MagicMock()
        client.generate = AsyncMock(
            return_value={"response": RESEARCH_JSON, "filtered": False}
        )
        agent = _agent(client)
        state = _state(
            {
                "job_title": "Platform Engineer",
                "company_name": "TechCorp",
                "industry": "Technology",
                # LOW confidence forces the disambiguation step to run
                # (high-confidence + strong URL signal would skip it).
                "company_name_confidence": "LOW",
            },
            job_input_data={
                "input_method": "extension",
                "source_url": "https://techcorp.wd5.myworkdayjobs.com/en-US/techcorp/job/1",
            },
        )
        disambiguation = {
            "resolved_company_name": "TechCorp",
            "confidence": "HIGH",
            "disambiguation_signals": ["workday slug techcorp"],
            "rejected_matches": [],
        }
        with (
            patch(
                "agents.company_research.get_cached_company_research",
                AsyncMock(return_value=None),
            ),
            patch(
                "agents.company_research.acquire_compute_lock",
                AsyncMock(return_value=True),
            ),
            patch(
                "agents.company_research.release_compute_lock",
                AsyncMock(return_value=None),
            ),
            patch(
                "agents.company_research.cache_company_research",
                AsyncMock(return_value=None),
            ),
            patch.object(
                agent,
                "_run_disambiguation_step",
                AsyncMock(return_value=disambiguation),
            ),
        ):
            result = await agent.process(state)
        assert result["company_research"]["industry"] == "Technology"
        prompt = client.generate.await_args.kwargs["prompt"]
        assert "Signals: workday slug techcorp" in prompt
        assert "Resolved employer: TechCorp" in prompt


class TestRemainingBranches:
    def test_cap_confidence_at_empty_and_cap(self) -> None:
        from agents.company_research import _cap_confidence_at

        assert _cap_confidence_at({}, "LOW")["overall_confidence"] == "LOW"
        capped = _cap_confidence_at({"overall_confidence": "HIGH", "x": 1}, "LOW")
        assert capped["overall_confidence"] == "LOW"
        uncapped = _cap_confidence_at({"overall_confidence": "LOW"}, "HIGH")
        assert uncapped["overall_confidence"] == "LOW"

    def test_should_enable_grounding_generic_company(self) -> None:
        from agents.company_research import _should_enable_grounding

        settings = MagicMock(
            company_research_grounding_enabled=True,
            company_research_grounding_min_confidence="MEDIUM",
        )
        with patch("agents.company_research.get_settings", return_value=settings):
            assert (
                _should_enable_grounding(
                    company_name="Acme",
                    job_analysis={},
                    disambiguation_confidence=None,
                    llm_provider="gemini",
                )
                is True
            )
            assert (
                _should_enable_grounding(
                    company_name="Acme",
                    job_analysis={},
                    disambiguation_confidence=None,
                    llm_provider="ollama",
                )
                is False
            )

    @pytest.mark.asyncio
    async def test_decision_missing_staffing_answer_returns_none(self) -> None:
        agent = _agent()
        answers = {"employer_type": {"choice": "direct", "confidence": 0.9}}
        with patch(
            "agents.company_research.decide", AsyncMock(return_value=answers)
        ):
            assert await agent._decision_disambiguation("Acme", "ctx", "") is None

    @pytest.mark.asyncio
    async def test_step_filtered_and_generate_error_return_none(self) -> None:
        client = MagicMock()
        client.generate = AsyncMock(return_value={"response": "", "filtered": True})
        agent = _agent(client)
        with patch("agents.company_research.decision_model_mode", return_value="off"):
            assert await agent._run_disambiguation_step("Acme", {}, {}) is None

        client.generate = AsyncMock(side_effect=RuntimeError("llm down"))
        agent2 = _agent(client)
        with patch("agents.company_research.decision_model_mode", return_value="off"):
            assert await agent2._run_disambiguation_step("Acme", {}, {}) is None

    def test_build_research_prompt_with_grounding_hint(self) -> None:
        agent = _agent()
        agent._current_llm_provider = "gemini"
        prompt = agent._build_research_prompt(
            "Acme",
            {"job_title": "Engineer"},
            {},
            unnamed=False,
            use_grounding=True,
        )
        assert "EMPLOYER NAME" in prompt
        assert prompt.strip() != ""

    @pytest.mark.asyncio
    async def test_research_with_none_job_analysis(self) -> None:
        client = MagicMock()
        client.generate = AsyncMock(
            return_value={"response": RESEARCH_JSON, "filtered": False}
        )
        agent = _agent(client)
        result, cacheable = await agent._research_company_with_llm(
            "Employer not stated in posting",
            job_analysis=None,
            job_input_data={},
            unnamed=True,
        )
        assert cacheable is True
        assert result.to_dict()["industry"] == "Technology"

    @pytest.mark.asyncio
    async def test_process_lock_poll_skip_cache_path(self) -> None:
        client = MagicMock()
        client.generate = AsyncMock(
            return_value={"response": RESEARCH_JSON, "filtered": False}
        )
        agent = _agent(client)
        state = _state(
            {"job_title": "Engineer", "company_name": "Acme", "industry": "Tech"}
        )

        async def _wait(key, poll):
            return await poll()

        with (
            patch(
                "agents.company_research.acquire_compute_lock",
                AsyncMock(return_value=False),
            ),
            patch(
                "agents.company_research.wait_for_computed_cache",
                AsyncMock(side_effect=_wait),
            ),
            patch(
                "agents.company_research.release_compute_lock",
                AsyncMock(return_value=None),
            ),
            patch(
                "agents.company_research.cache_company_research",
                AsyncMock(return_value=None),
            ),
        ):
            result = await agent.process(state)
        assert result["company_research"]["industry"] == "Technology"

    @pytest.mark.asyncio
    async def test_process_posting_agency_downgrades_verified(self) -> None:
        client = MagicMock()
        client.generate = AsyncMock(
            return_value={"response": RESEARCH_JSON, "filtered": False}
        )
        agent = _agent(client)
        state = _state(
            {
                "job_title": "Engineer",
                "company_name": "",
                "employer_type": "staffing_agency",
                "industry": "Technology",
            },
            job_input_data={
                "input_method": "extension",
                "detected_company": "AgencyCo",
            },
        )
        with (
            patch(
                "agents.company_research.get_cached_company_research",
                AsyncMock(return_value=None),
            ),
            patch(
                "agents.company_research.acquire_compute_lock",
                AsyncMock(return_value=True),
            ),
            patch(
                "agents.company_research.release_compute_lock",
                AsyncMock(return_value=None),
            ),
            patch(
                "agents.company_research.cache_company_research",
                AsyncMock(return_value=None),
            ),
        ):
            result = await agent.process(state)
        research = result["company_research"]
        assert research["research_quality"] == "uncertain"
        assert research["employer_type"] == "staffing_agency"

    @pytest.mark.asyncio
    async def test_generate_research_grounding_retry(self) -> None:
        client = MagicMock()
        client.generate = AsyncMock(
            side_effect=[
                RuntimeError("grounding tool unavailable"),
                {"response": "ok", "filtered": False},
            ]
        )
        agent = _agent(client)
        out = await agent._generate_research(
            prompt="p", use_google_search_grounding=True
        )
        assert out["response"] == "ok"
        assert client.generate.await_count == 2
        assert (
            client.generate.await_args_list[1].kwargs["use_google_search_grounding"]
            is False
        )

    @pytest.mark.asyncio
    async def test_generate_research_non_retryable_raises(self) -> None:
        from utils.llm.errors import LLMError

        client = MagicMock()
        client.generate = AsyncMock(
            side_effect=LLMError("bad key", status_code=401, provider="gemini")
        )
        agent = _agent(client)
        with pytest.raises(LLMError):
            await agent._generate_research(
                prompt="p", use_google_search_grounding=True
            )
