"""Branch coverage for agents/profile_matching.py deterministic facts + refinement."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import pytest

from agents.profile_matching import ProfileMatchingAgent


def _agent() -> ProfileMatchingAgent:
    return ProfileMatchingAgent()


class TestTriBool:
    def test_coercions(self) -> None:
        agent = _agent()
        assert agent._tri_bool(True) is True
        assert agent._tri_bool(False) is False
        assert agent._tri_bool("yes") is True
        assert agent._tri_bool("Required") is True
        assert agent._tri_bool("n/a") is False
        assert agent._tri_bool("0") is False
        assert agent._tri_bool("maybe") is None
        assert agent._tri_bool(123) is None
        assert agent._tri_bool(None) is None


class TestDeterministicFacts:
    def test_visa_student_clearance_facts(self) -> None:
        agent = _agent()
        facts = agent._compute_deterministic_facts(
            {
                "work_authorization": "no_work_authorization",
                "is_student": False,
                "has_security_clearance": False,
                "years_experience": 6,
                "skills": ["Python", "Go"],
                "desired_salary_range": {"min": 150000, "max": 200000},
                "work_arrangements": ["Remote"],
            },
            {
                "visa_sponsorship": True,
                "is_student_position": False,
                "security_clearance": True,
                "years_experience_required": 5,
                "required_skills": ["Python", "Rust"],
                "salary_range": {"min": 160000, "max": 210000},
                "work_arrangement": "Remote",
            },
        )
        assert facts["visa_viable"] is True
        assert facts["student_compatible"] is True
        assert facts["clearance_viable"] is False
        assert facts["arrangement_compatible"] is True
        assert facts["salary_fit"] is not None
        assert "Candidate years_experience=6" in facts["years_fact"]
        assert "Python" in facts["skills_fact"]

    def test_student_both_and_visa_false(self) -> None:
        agent = _agent()
        facts = agent._compute_deterministic_facts(
            {"is_student": True, "work_authorization": "no_work_authorization"},
            {"is_student_position": True, "visa_sponsorship": False},
        )
        assert facts["student_compatible"] is True
        assert facts["visa_viable"] is False

        facts2 = agent._compute_deterministic_facts(
            {"is_student": False},
            {"is_student_position": True},
        )
        assert facts2.get("student_compatible") is None

    def test_arrangement_incompatible(self) -> None:
        agent = _agent()
        facts = agent._compute_deterministic_facts(
            {"work_arrangements": ["Onsite"]},
            {"work_arrangement": "Remote"},
        )
        assert facts["arrangement_compatible"] is False


class TestLocationRefinement:
    USER = {"city": "Austin", "state": "TX", "country": "US"}
    JOB = {"job_city": "Dallas", "job_state": "TX", "job_country": "US"}

    @pytest.mark.asyncio
    async def test_mode_off_returns_fit_unchanged(self) -> None:
        agent = _agent()
        with patch("agents.profile_matching.decision_model_mode", return_value="off"):
            fit = await agent._compute_location_fit(self.USER, self.JOB)
        assert fit["level"] == "same_state"
        assert fit.get("source") != "decision_model"

    @pytest.mark.asyncio
    async def test_decide_failure_returns_fit(self) -> None:
        agent = _agent()
        with (
            patch("agents.profile_matching.decision_model_mode", return_value="active"),
            patch(
                "agents.profile_matching.decide",
                AsyncMock(side_effect=RuntimeError("model down")),
            ),
        ):
            fit = await agent._compute_location_fit(self.USER, self.JOB)
        assert fit["level"] == "same_state"

    @pytest.mark.asyncio
    async def test_empty_answers_returns_fit(self) -> None:
        agent = _agent()
        with (
            patch("agents.profile_matching.decision_model_mode", return_value="active"),
            patch(
                "agents.profile_matching.decide", AsyncMock(return_value={})
            ),
        ):
            fit = await agent._compute_location_fit(self.USER, self.JOB)
        assert fit["level"] == "same_state"

    @pytest.mark.asyncio
    async def test_missing_commute_answer_returns_fit(self) -> None:
        agent = _agent()
        answers = {"commute_feasible": {"choice": "feasible", "confidence": 0.9}}
        with (
            patch("agents.profile_matching.decision_model_mode", return_value="active"),
            patch(
                "agents.profile_matching.decide", AsyncMock(return_value=answers)
            ),
        ):
            fit = await agent._compute_location_fit(self.USER, self.JOB)
        assert fit["level"] == "same_state"
        assert fit.get("source") != "decision_model"

    @pytest.mark.asyncio
    async def test_invalid_choice_returns_fit(self) -> None:
        agent = _agent()
        answers = {
            "commute_feasible": {"choice": "maybe", "confidence": 0.9},
            "commute_ok": {"noul": 0.9},
        }
        with (
            patch("agents.profile_matching.decision_model_mode", return_value="active"),
            patch(
                "agents.profile_matching.decide", AsyncMock(return_value=answers)
            ),
        ):
            fit = await agent._compute_location_fit(self.USER, self.JOB)
        assert fit["level"] == "same_state"

    @pytest.mark.asyncio
    async def test_shadow_mode_returns_fit_unchanged(self) -> None:
        agent = _agent()
        answers = {
            "commute_feasible": {"choice": "feasible", "confidence": 0.9},
            "commute_ok": {"noul": 0.9},
        }
        with (
            patch("agents.profile_matching.decision_model_mode", return_value="shadow"),
            patch(
                "agents.profile_matching.decide", AsyncMock(return_value=answers)
            ),
        ):
            fit = await agent._compute_location_fit(self.USER, self.JOB)
        assert fit["level"] == "same_state"
        assert fit.get("source") != "decision_model"


class TestProcessEnforcement:
    @pytest.mark.asyncio
    async def test_process_enforces_deterministic_facts(self) -> None:
        payload = {
            "executive_summary": {"recommendation": "GOOD_MATCH"},
            "final_scores": {
                "qualification_score": "abc",
                "preference_score": 0.8,
                "deal_breaker_score": 0.9,
                "overall_match_score": 0.85,
            },
        }
        mock_client = AsyncMock()
        mock_client.generate = AsyncMock(
            return_value={"response": json.dumps(payload), "filtered": False}
        )
        agent = _agent()
        state = {
            "user_id": "test-user-123",
            "session_id": "test-session-456",
            "user_profile": {
                "full_name": "Jane Doe",
                "professional_title": "Engineer",
                "years_experience": 6,
                "city": "Austin",
                "state": "TX",
                "country": "US",
                "skills": ["Python"],
                "desired_salary_range": {"min": 150000, "max": 200000},
                "work_arrangements": ["Remote"],
                "work_authorization": "no_work_authorization",
                "is_student": False,
                "has_security_clearance": False,
            },
            "user_api_key": None,
            "job_input_data": {"input_method": "manual"},
            "job_analysis": {
                "job_title": "Platform Engineer",
                "company_name": "TechCorp",
                "job_city": "Dallas",
                "job_state": "TX",
                "job_country": "US",
                "visa_sponsorship": True,
                "is_student_position": False,
                "security_clearance": True,
                "years_experience_required": 5,
                "required_skills": ["Python", "Go"],
                "salary_range": {"min": 160000, "max": 210000},
                "work_arrangement": "Remote",
            },
            "agent_status": {},
            "completed_agents": ["job_analyzer"],
            "failed_agents": [],
            "current_agent": "profile_matching",
            "error_messages": [],
            "warning_messages": [],
            "agent_start_times": {},
        }
        with patch(
            "agents.profile_matching.get_gemini_client",
            return_value=mock_client,
        ):
            result = await agent.process(state)

        matching = result["profile_matching"]
        assert matching["qualification_score"] == 0.0  # junk score tolerated
        assert matching["overall_score"] == 0.85
        # Deterministic location fit enforced into preference/deal-breaker sections.
        assert matching["preference_analysis"]["location_fit"]["score"] is not None
        assert matching["preference_analysis"]["salary_fit"]["assessment"]
        assert matching["preference_analysis"]["work_arrangement_fit"]["compatible"] is True
        assert matching["deal_breaker_analysis"]["visa_viable"] is True
        assert matching["deal_breaker_analysis"]["student_status_compatible"] is True
        assert matching["deal_breaker_analysis"]["security_clearance_viable"] is False
        prompt = mock_client.generate.await_args.kwargs["prompt"]
        assert "Skills overlap" in prompt


class TestProcessEnforcementBranches:
    def _process_payload(self, **overrides):
        payload = {
            "final_scores": {
                "qualification_score": 0.7,
                "preference_score": 0.8,
                "deal_breaker_score": 0.9,
                "overall_match_score": 0.85,
            }
        }
        payload.update(overrides)
        return payload

    def _state(self, user_profile, job_analysis):
        return {
            "user_id": "test-user-123",
            "session_id": "test-session-456",
            "user_profile": user_profile,
            "user_api_key": None,
            "job_input_data": {"input_method": "manual"},
            "job_analysis": job_analysis,
            "company_research": None,
            "profile_matching": None,
            "resume_recommendations": None,
            "cover_letter": None,
            "current_phase": "profile_matching",
            "workflow_status": "running",
            "agent_status": {},
            "completed_agents": ["job_analyzer"],
            "failed_agents": [],
            "current_agent": "profile_matching",
            "error_messages": [],
            "warning_messages": [],
            "agent_start_times": {},
        }

    @pytest.mark.asyncio
    async def test_process_non_dict_final_scores_and_exec_summary(self) -> None:
        mock_client = AsyncMock()
        mock_client.generate = AsyncMock(
            return_value={
                "response": json.dumps(
                    self._process_payload(
                        final_scores="junk", executive_summary="junk"
                    )
                ),
                "filtered": False,
            }
        )
        agent = _agent()
        state = self._state(
            {"full_name": "Jane Doe", "skills": ["Python"]},
            {"job_title": "Engineer", "company_name": "Acme"},
        )
        with patch(
            "agents.profile_matching.get_gemini_client",
            return_value=mock_client,
        ):
            result = await agent.process(state)
        matching = result["profile_matching"]
        assert matching["overall_score"] == 0.0
        assert matching["qualification_score"] == 0.0

    @pytest.mark.asyncio
    async def test_process_salary_enforcement_creates_preference(self) -> None:
        mock_client = AsyncMock()
        mock_client.generate = AsyncMock(
            return_value={
                "response": json.dumps(self._process_payload()),
                "filtered": False,
            }
        )
        agent = _agent()
        state = self._state(
            {
                "full_name": "Jane Doe",
                "desired_salary_range": {"min": 150000, "max": 200000},
                "skills": ["Python"],
            },
            {
                "job_title": "Engineer",
                "company_name": "Acme",
                "salary_range": {"min": 160000, "max": 210000},
                "required_skills": ["Python"],
            },
        )
        with patch(
            "agents.profile_matching.get_gemini_client",
            return_value=mock_client,
        ):
            result = await agent.process(state)
        matching = result["profile_matching"]
        # No location facts -> preference dict created by the salary block.
        assert matching["preference_analysis"]["salary_fit"]["assessment"]
        # Deal-breaker dict also created fresh in this flow (visa fact mapped).
        assert matching["deal_breaker_analysis"]["visa_viable"] is True

    @pytest.mark.asyncio
    async def test_process_arrangement_enforcement_creates_preference(self) -> None:
        mock_client = AsyncMock()
        mock_client.generate = AsyncMock(
            return_value={
                "response": json.dumps(self._process_payload()),
                "filtered": False,
            }
        )
        agent = _agent()
        state = self._state(
            {
                "full_name": "Jane Doe",
                "work_arrangements": ["Remote"],
                "skills": ["Python"],
            },
            {
                "job_title": "Engineer",
                "company_name": "Acme",
                "work_arrangement": "Remote",
                "required_skills": ["Python"],
            },
        )
        with patch(
            "agents.profile_matching.get_gemini_client",
            return_value=mock_client,
        ):
            result = await agent.process(state)
        matching = result["profile_matching"]
        assert (
            matching["preference_analysis"]["work_arrangement_fit"]["compatible"]
            is True
        )

    def test_facts_visa_us_citizen_and_clearance_not_required(self) -> None:
        agent = _agent()
        facts = agent._compute_deterministic_facts(
            {"work_authorization": "us_citizen"},
            {"security_clearance": False},
        )
        assert facts["visa_viable"] is True
        assert facts["clearance_viable"] is True


class TestLocationRefinementActive:
    USER = {"city": "Austin", "state": "TX", "country": "US"}
    JOB = {"job_city": "Dallas", "job_state": "TX", "job_country": "US"}

    @pytest.mark.asyncio
    async def test_active_not_feasible_willing(self) -> None:
        agent = _agent()
        answers = {
            "commute_feasible": {"choice": "relocation_needed", "confidence": 0.9},
            "commute_ok": {"noul": 0.1},
        }
        with (
            patch("agents.profile_matching.decision_model_mode", return_value="active"),
            patch(
                "agents.profile_matching.decision_min_confidence",
                return_value=0.5,
            ),
            patch("agents.profile_matching.decide", AsyncMock(return_value=answers)),
        ):
            fit = await agent._compute_location_fit(
                {**self.USER, "willing_to_relocate": True}, self.JOB
            )
        assert fit["source"] == "decision_model"
        assert fit["score"] == 0.6
        assert fit["viable"] is True

    @pytest.mark.asyncio
    async def test_active_not_feasible_not_willing(self) -> None:
        agent = _agent()
        answers = {
            "commute_feasible": {"choice": "relocation_needed", "confidence": 0.9},
            "commute_ok": {"noul": 0.1},
        }
        with (
            patch("agents.profile_matching.decision_model_mode", return_value="active"),
            patch(
                "agents.profile_matching.decision_min_confidence",
                return_value=0.5,
            ),
            patch("agents.profile_matching.decide", AsyncMock(return_value=answers)),
        ):
            fit = await agent._compute_location_fit(
                {**self.USER, "willing_to_relocate": False}, self.JOB
            )
        assert fit["score"] == 0.45
        assert fit["viable"] is False


class TestProcessEnforcementVariants:
    def _payload(self, **overrides):
        payload = {
            "final_scores": {
                "qualification_score": 0.7,
                "preference_score": 0.8,
                "deal_breaker_score": 0.9,
                "overall_match_score": 0.85,
            }
        }
        payload.update(overrides)
        return payload

    def _state(self, user_profile, job_analysis):
        return {
            "user_id": "test-user-123",
            "session_id": "test-session-456",
            "user_profile": user_profile,
            "user_api_key": None,
            "job_input_data": {"input_method": "manual"},
            "job_analysis": job_analysis,
            "agent_status": {},
            "completed_agents": ["job_analyzer"],
            "failed_agents": [],
            "current_agent": "profile_matching",
            "error_messages": [],
            "warning_messages": [],
            "agent_start_times": {},
        }

    async def _run_process(self, payload, user_profile, job_analysis):
        mock_client = AsyncMock()
        mock_client.generate = AsyncMock(
            return_value={"response": json.dumps(payload), "filtered": False}
        )
        agent = _agent()
        with patch(
            "agents.profile_matching.get_gemini_client",
            return_value=mock_client,
        ):
            result = await agent.process(self._state(user_profile, job_analysis))
        return result["profile_matching"]

    @pytest.mark.asyncio
    async def test_non_dict_final_scores_and_exec_summary(self) -> None:
        matching = await self._run_process(
            self._payload(final_scores="junk", executive_summary="junk"),
            {"full_name": "Jane Doe", "skills": ["Python"]},
            {"job_title": "Engineer", "company_name": "Acme"},
        )
        assert matching["overall_score"] == 0.0
        assert matching["qualification_score"] == 0.0

    @pytest.mark.asyncio
    async def test_salary_block_creates_preference_without_location(self) -> None:
        matching = await self._run_process(
            self._payload(),
            {
                "full_name": "Jane Doe",
                "city": "Austin",
                "desired_salary_range": {"min": 150000, "max": 200000},
                "skills": ["Python"],
            },
            {
                "job_title": "Engineer",
                "company_name": "Acme",
                "job_city": "Denver",
                "salary_range": {"min": 160000, "max": 210000},
                "required_skills": ["Python"],
            },
        )
        assert matching["preference_analysis"]["salary_fit"]["assessment"]
        assert matching["deal_breaker_analysis"]["visa_viable"] is True

    @pytest.mark.asyncio
    async def test_arrangement_block_creates_preference_without_location(self) -> None:
        matching = await self._run_process(
            self._payload(),
            {
                "full_name": "Jane Doe",
                "city": "Austin",
                "work_arrangements": ["Remote"],
                "skills": ["Python"],
            },
            {
                "job_title": "Engineer",
                "company_name": "Acme",
                "job_city": "Denver",
                "work_arrangement": "Remote",
                "required_skills": ["Python"],
            },
        )
        assert (
            matching["preference_analysis"]["work_arrangement_fit"]["compatible"]
            is True
        )

    def test_facts_visa_us_citizen_and_clearance_not_required(self) -> None:
        agent = _agent()
        facts = agent._compute_deterministic_facts(
            {"work_authorization": "us_citizen"},
            {"security_clearance": False},
        )
        assert facts["visa_viable"] is True
        assert facts["clearance_viable"] is True


class TestProcessArrangementOnsiteCreatesPreference:
    @pytest.mark.asyncio
    async def test_onsite_arrangement_without_location_or_salary_facts(self) -> None:
        # On-site (not Remote) keeps the location fit unknown (score=None),
        # so no earlier block creates preference_analysis; the arrangement
        # block must create it.
        helper = TestProcessEnforcementVariants()
        matching = await helper._run_process(
            helper._payload(),
            {
                "full_name": "Jane Doe",
                "city": "Austin",
                "work_arrangements": ["On-site"],
                "skills": ["Python"],
            },
            {
                "job_title": "Engineer",
                "company_name": "Acme",
                "job_city": "Denver",
                "work_arrangement": "On-site",
                "required_skills": ["Python"],
            },
        )
        assert (
            matching["preference_analysis"]["work_arrangement_fit"]["compatible"]
            is True
        )
