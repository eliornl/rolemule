"""
Regression tests for the agents cleanup pass.

Each test pins a specific malformed-input or shape bug found in audit:
explicit-None fields from the API layer, wrong-typed LLM JSON, non-dict
responses, flat-vs-nested company research shapes, and degraded-fallback
caching. Well-formed inputs keep their previous behavior (covered by the
per-agent suites); these tests cover the shapes that used to crash or
silently corrupt.
"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from agents._career_tool_base import CareerToolAgent  # noqa: F401  (import smoke)
from agents.company_research import CompanyResearchAgent
from agents.cover_letter_writer import CoverLetterWriterAgent
from agents.cv_optimizer_loop import (
    CoverLetterFinalizer,
    CVOptimizationOrchestrator,
    OptimizationConfig,
    _compose_cv_from_profile,
)
from agents.followup_generator import FollowUpGeneratorAgent
from agents.hiring_manager import HiringManagerAgent, HiringManagerEvaluation
from agents.job_analyzer import JobAnalyzerAgent
from agents.job_comparison import JobComparisonAgent
from agents.mock_interview import MockInterviewAgent
from agents.profile_matching import ProfileMatchingAgent
from agents.reference_request_writer import ReferenceRequestWriterAgent
from agents.rejection_analyzer import RejectionAnalyzerAgent
from agents.salary_coach import SalaryCoachAgent
from agents.thank_you_writer import ThankYouWriterAgent
from agents.hiring_outreach import HiringOutreachAgent
from utils.llm.errors import LLMError, should_retry_without_grounding
from utils.llm_preferences import resolve_llm_context
from utils.text_processing import as_dict, join_strs, safe_float, text_or


def _client(response):
    client = AsyncMock()
    client.generate = AsyncMock(return_value=response)
    return client


def _last_prompt(client) -> str:
    return client.generate.call_args.kwargs["prompt"]


# =============================================================================
# Shared text helpers
# =============================================================================


class TestTextHelpers:
    def test_join_strs_string_passthrough(self):
        assert join_strs("Python, Go") == "Python, Go"
        assert join_strs(42) == ""
        assert join_strs(None) == ""

    def test_join_strs_dict_items(self):
        assert join_strs([{"skill": "Python"}, "Go", None, 5]) == "Python, Go, 5"
        assert join_strs([{"unrelated": 1}]) == ""

    def test_safe_float_and_text_or(self):
        assert safe_float("0.8") == 0.8
        assert safe_float(None) == 0.0
        assert safe_float(True) == 0.0
        assert safe_float("junk", 1.5) == 1.5
        assert text_or(0) == "0"
        assert text_or(None, "fallback") == "fallback"
        assert as_dict([1]) == {}


# =============================================================================
# Career-tool agents (shared base)
# =============================================================================


class TestCareerToolRobustness:
    @pytest.mark.asyncio
    async def test_thank_you_none_response_is_parse_error_not_crash(self):
        agent = ThankYouWriterAgent()
        client = _client({"response": None})
        with patch("agents.thank_you_writer.get_gemini_client", return_value=client):
            result = await agent.generate(
                interviewer_name="Sarah",
                interview_type="technical",
                company_name="Acme",
                job_title="Engineer",
            )
        assert result["parse_error"] is True
        assert result["email_body"] == ""
        assert "generated_at" in result and result["version"] == "1.0"

    @pytest.mark.asyncio
    async def test_thank_you_non_dict_response_is_parse_error(self):
        agent = ThankYouWriterAgent()
        client = _client("not-a-dict")
        with patch("agents.thank_you_writer.get_gemini_client", return_value=client):
            result = await agent.generate(
                interviewer_name="Sarah",
                interview_type="technical",
                company_name="Acme",
                job_title="Engineer",
            )
        assert result["parse_error"] is True

    @pytest.mark.asyncio
    async def test_thank_you_wrong_type_fields_normalized(self):
        payload = {
            "subject_line": None,
            "email_body": 5,
            "key_points_referenced": "abc",
            "tone": {"x": 1},
        }
        agent = ThankYouWriterAgent()
        client = _client({"response": json.dumps(payload)})
        with patch("agents.thank_you_writer.get_gemini_client", return_value=client):
            result = await agent.generate(
                interviewer_name="Sarah",
                interview_type="technical",
                company_name="Acme",
                job_title="Engineer",
            )
        assert result["subject_line"] == "Thank you for the interview - Engineer"
        assert result["email_body"] == "5"
        assert result["key_points_referenced"] == []
        assert result["tone"] == "professional"

    @pytest.mark.asyncio
    async def test_followup_zero_days_and_no_name(self):
        agent = FollowUpGeneratorAgent()
        client = _client({"response": '{"subject_line":"s","email_body":"b"}'})
        with patch("agents.followup_generator.get_gemini_client", return_value=client):
            await agent.generate(
                stage="after_application",
                company_name="Acme",
                job_title="Engineer",
                days_since_contact=0,
            )
        prompt = _last_prompt(client)
        assert "0 days" in prompt
        assert "[Your Name]" not in prompt
        assert "Best regards" in prompt

    @pytest.mark.asyncio
    async def test_followup_string_key_points_not_char_split(self):
        agent = FollowUpGeneratorAgent()
        client = _client({"response": '{"subject_line":"s","email_body":"b"}'})
        with patch("agents.followup_generator.get_gemini_client", return_value=client):
            await agent.generate(
                stage="after_application",
                company_name="Acme",
                job_title="Engineer",
                key_points="shipped the migration",
            )
        assert "shipped the migration" in _last_prompt(client)

    @pytest.mark.asyncio
    async def test_job_comparison_none_description_does_not_crash(self):
        agent = JobComparisonAgent()
        client = _client({"response": '{"executive_summary":"x"}'})
        jobs = [
            {"title": "A", "company": "X", "description": None},
            {"title": "B", "company": "Y", "description": "desc"},
        ]
        ctx = {"career_goals": None, "experience_years": 0}
        with patch("agents.job_comparison.get_gemini_client", return_value=client):
            result = await agent.compare(jobs, user_context=ctx)
        prompt = _last_prompt(client)
        assert "No description provided" in prompt
        assert result["jobs_compared"] == 2

    @pytest.mark.asyncio
    async def test_job_comparison_none_jobs_raises_value_error(self):
        with pytest.raises(ValueError):
            await JobComparisonAgent().compare(None)

    @pytest.mark.asyncio
    async def test_reference_years_worked_together_reaches_prompt(self):
        agent = ReferenceRequestWriterAgent()
        client = _client({"response": '{"subject_line":"s","email_body":"b"}'})
        with patch(
            "agents.reference_request_writer.get_gemini_client", return_value=client
        ):
            await agent.generate(
                reference_name="Pat",
                reference_relationship="former manager",
                years_worked_together=5,
            )
        assert "Years working together: 5" in _last_prompt(client)

    @pytest.mark.asyncio
    async def test_salary_wrong_type_sections_normalized(self):
        payload = {
            "market_analysis": "oops",
            "pushback_responses": 5,
            "dos_and_donts": "oops",
            "walk_away_point": {"floor": 100},
        }
        agent = SalaryCoachAgent()
        client = _client({"response": json.dumps(payload)})
        with patch("agents.salary_coach.get_gemini_client", return_value=client):
            result = await agent.generate_strategy(
                job_title="Engineer", company_name="Acme", offered_salary="$100k"
            )
        assert result["market_analysis"] == {}
        assert result["pushback_responses"] == []
        assert result["dos_and_donts"] == {"dos": [], "donts": []}
        assert result["walk_away_point"] == ""

    @pytest.mark.asyncio
    async def test_rejection_wrong_type_fields_normalized(self):
        payload = {
            "analysis_summary": "s",
            "likely_reasons": "not-a-list",
            "follow_up_recommended": "yes",
            "follow_up_subject": 5,
            "follow_up_body": None,
        }
        agent = RejectionAnalyzerAgent()
        client = _client({"response": json.dumps(payload)})
        with patch("agents.rejection_analyzer.get_gemini_client", return_value=client):
            result = await agent.analyze(rejection_email="We regret...")
        assert result["likely_reasons"] == []
        assert result["follow_up_recommended"] is False
        assert result["follow_up_subject"] is None
        assert result["follow_up_body"] is None


# =============================================================================
# Workflow agents
# =============================================================================


class TestWorkflowAgents:
    @pytest.mark.asyncio
    async def test_company_filtered_result_not_cached(self):
        client = _client({"response": "blocked", "filtered": True})
        agent = CompanyResearchAgent(gemini_client=client)
        state = {
            "session_id": "s1",
            "user_id": "u1",
            "user_api_key": None,
            "job_input_data": {"input_method": "manual", "job_content": "x" * 60},
            "job_analysis": {
                "job_title": "Engineer",
                "company_name": "Acme",
                "company_name_confidence": "HIGH",
                "employer_type": "direct",
                "industry": "Technology",
            },
        }
        cache_mock = AsyncMock()
        with patch(
            "agents.company_research.get_cached_company_research", return_value=None
        ), patch(
            "agents.company_research.acquire_compute_lock", return_value=True
        ), patch(
            "agents.company_research.release_compute_lock", return_value=None
        ), patch(
            "agents.company_research.cache_company_research", cache_mock
        ):
            result = await agent.process(state)
        cache_mock.assert_not_awaited()
        assert result["company_research"]["research_quality"] == "uncertain"

    def test_company_map_to_result_tolerates_non_dict_sections(self):
        agent = CompanyResearchAgent(gemini_client=_client({}))
        result = agent._map_to_result(
            {"company_overview": "oops", "culture_and_values": [1, 2]}
        )
        assert result.mission_vision is None
        assert result.core_values == []

    @pytest.mark.asyncio
    async def test_cover_letter_none_industry_and_retail_tone(self):
        client = _client({"response": "Dear team,\n\nI am excited..."})
        agent = CoverLetterWriterAgent(gemini_client=client)
        # None industry/company/title must not crash .lower() (used to raise).
        letter = await agent._generate_cover_letter(
            {"full_name": "Sam"},
            {"job_title": None, "company_name": None, "industry": "Retail"},
            None,
            None,
        )
        assert letter.startswith("Dear team")
        prompt = _last_prompt(client)
        # "ai" must not substring-match "retail" (used to pick AI tone).
        assert "Intellectually curious" not in prompt
        assert "Professional yet personable" in prompt

    @pytest.mark.asyncio
    async def test_cover_letter_ai_industry_still_matches(self):
        client = _client({"response": "Dear team,\n\nI am excited..."})
        agent = CoverLetterWriterAgent(gemini_client=client)
        await agent._generate_cover_letter(
            {"full_name": "Sam"},
            {"job_title": "ML Engineer", "company_name": "Acme", "industry": "AI"},
            None,
            None,
        )
        assert "Intellectually curious" in _last_prompt(client)

    @pytest.mark.asyncio
    async def test_job_analyzer_normalizes_dict_shaped_lists_and_scalars(self):
        payload = {
            "job_title": "Engineer",
            "company_name": "Acme",
            "required_skills": [{"skill": "Python"}, {"qualification": "Go"}, "Rust", 5, None],
            "keywords": "fast-paced",
            "industry": {"bad": 1},
            "job_city": 123,
            "salary_range": "oops",
            "language_requirements": [{"language": "English"}, "bad"],
        }
        client = _client({"response": json.dumps(payload)})
        agent = JobAnalyzerAgent(gemini_client=client)
        result = await agent._parse_generic_job_content("x" * 200, "manual")
        assert result.required_skills == ["Python", "Go", "Rust"]
        assert result.keywords == ["fast-paced"]
        assert result.industry is None
        assert result.job_city == "123"
        assert result.salary_range == {}
        assert result.language_requirements == [{"language": "English"}]

    @pytest.mark.asyncio
    async def test_profile_filtered_keeps_degraded_method_and_provider(self):
        client = _client({"response": "blocked", "filtered": True})
        agent = ProfileMatchingAgent()
        state = {
            "session_id": "s1",
            "user_profile": {"full_name": "Sam", "skills": [], "work_experience": []},
            "job_analysis": {"job_title": "Engineer", "required_skills": []},
            "llm_provider": "openai",
        }
        with patch("agents.profile_matching.get_gemini_client", return_value=client):
            result = await agent.process(state)
        matching = result["profile_matching"]
        assert matching["analysis_method"] == "FILTERED_FALLBACK"
        assert matching["model_used"] == "openai"
        assert matching["filtered"] is True
        # Honest zero scores: a fabricated 0.5 auto-passed the 0.5 gate.
        assert matching["overall_score"] == 0.0
        assert matching["final_scores"]["overall_match_score"] == 0.0

    def _matching_state(self, profile, job):
        return {
            "session_id": "s1",
            "user_profile": {"full_name": "Sam", "skills": [], "work_experience": [], **profile},
            "job_analysis": {"required_skills": [], **job},
        }

    _LOCATION_LLM_JSON = (
        '{"preference_analysis": {"location_fit": {"score": 0.2, "assessment": "far away"}},'
        ' "deal_breaker_analysis": {"location_viable": false},'
        ' "final_scores": {"overall_match_score": 0.9, "qualification_score": 0.9,'
        ' "preference_score": 0.5, "deal_breaker_score": 1.0},'
        ' "executive_summary": {"recommendation": "GOOD_MATCH"}}'
    )

    @pytest.mark.asyncio
    async def test_location_exact_match_overrides_llm_score(self):
        """User in NY, job in NY (as NYC): deterministic 1.0 beats LLM's 0.2."""
        client = _client({"response": self._LOCATION_LLM_JSON})
        agent = ProfileMatchingAgent()
        state = self._matching_state(
            {"city": "New York", "state": "NY", "country": "USA"},
            {"job_title": "Engineer", "job_city": "NYC", "job_state": "New York",
             "job_country": "United States"},
        )
        with patch("agents.profile_matching.get_gemini_client", return_value=client):
            result = await agent.process(state)
        matching = result["profile_matching"]
        assert matching["preference_analysis"]["location_fit"]["score"] == 1.0
        assert matching["deal_breaker_analysis"]["location_viable"] is True
        assert matching["location_fit_deterministic"]["level"] == "exact"
        assert "DETERMINISTIC LOCATION FIT" in client.generate.call_args.kwargs["prompt"]

    @pytest.mark.asyncio
    async def test_location_metro_match_overrides_llm_score(self):
        client = _client({"response": self._LOCATION_LLM_JSON})
        agent = ProfileMatchingAgent()
        state = self._matching_state(
            {"city": "Hoboken", "state": "NJ", "country": "USA"},
            {"job_title": "Engineer", "job_city": "New York", "job_state": "NY",
             "job_country": "USA"},
        )
        with patch("agents.profile_matching.get_gemini_client", return_value=client):
            result = await agent.process(state)
        matching = result["profile_matching"]
        assert matching["preference_analysis"]["location_fit"]["score"] == 0.9
        assert matching["location_fit_deterministic"]["level"] == "metro"

    def _location_answers(self, choice, confidence, noul):
        return {
            "commute_feasible": {"choice": choice, "confidence": confidence},
            "commute_ok": {"noul": noul},
        }

    @pytest.mark.asyncio
    async def test_location_shadow_mode_never_changes_score(self):
        client = _client({"response": self._LOCATION_LLM_JSON})
        agent = ProfileMatchingAgent()
        state = self._matching_state(
            {"city": "Buffalo", "state": "NY", "country": "USA"},
            {"job_title": "Engineer", "job_city": "New York", "job_state": "NY",
             "job_country": "USA"},
        )
        decide_mock = AsyncMock(return_value=self._location_answers("feasible", 0.99, 0.99))
        with patch("agents.profile_matching.get_gemini_client", return_value=client), \
             patch("agents.profile_matching.decision_model_mode", return_value="shadow"), \
             patch("agents.profile_matching.decide", decide_mock):
            result = await agent.process(state)
        decide_mock.assert_awaited_once()
        det = result["profile_matching"]["location_fit_deterministic"]
        assert det["level"] == "same_state"
        assert det["score"] == 0.7
        assert det["source"] == "deterministic"

    @pytest.mark.asyncio
    async def test_location_active_mode_refines_same_state(self):
        client = _client({"response": self._LOCATION_LLM_JSON})
        agent = ProfileMatchingAgent()
        state = self._matching_state(
            {"city": "Buffalo", "state": "NY", "country": "USA"},
            {"job_title": "Engineer", "job_city": "New York", "job_state": "NY",
             "job_country": "USA"},
        )
        decide_mock = AsyncMock(return_value=self._location_answers("feasible", 0.9, 0.9))
        with patch("agents.profile_matching.get_gemini_client", return_value=client), \
             patch("agents.profile_matching.decision_model_mode", return_value="active"), \
             patch("agents.profile_matching.decision_min_confidence", return_value=0.75), \
             patch("agents.profile_matching.decide", decide_mock):
            result = await agent.process(state)
        det = result["profile_matching"]["location_fit_deterministic"]
        assert det["score"] == 0.8
        assert det["source"] == "decision_model"

    @pytest.mark.asyncio
    async def test_location_active_contradiction_falls_back(self):
        client = _client({"response": self._LOCATION_LLM_JSON})
        agent = ProfileMatchingAgent()
        state = self._matching_state(
            {"city": "Buffalo", "state": "NY", "country": "USA"},
            {"job_title": "Engineer", "job_city": "New York", "job_state": "NY",
             "job_country": "USA"},
        )
        decide_mock = AsyncMock(
            return_value=self._location_answers("feasible", 0.95, 0.05)
        )
        with patch("agents.profile_matching.get_gemini_client", return_value=client), \
             patch("agents.profile_matching.decision_model_mode", return_value="active"), \
             patch("agents.profile_matching.decision_min_confidence", return_value=0.75), \
             patch("agents.profile_matching.decide", decide_mock):
            result = await agent.process(state)
        det = result["profile_matching"]["location_fit_deterministic"]
        assert det["score"] == 0.7
        assert det["source"] == "deterministic"

    _FACTS_LLM_JSON = (
        '{"preference_analysis": {"salary_fit": {"assessment": "BELOW_RANGE", "score": 0.2},'
        ' "work_arrangement_fit": {"compatible": true}},'
        ' "deal_breaker_analysis": {"visa_viable": true, "student_status_compatible": true,'
        ' "security_clearance_viable": true},'
        ' "final_scores": {"overall_match_score": 0.9},'
        ' "executive_summary": {"recommendation": "GOOD_MATCH"}}'
    )

    @pytest.mark.asyncio
    async def test_deterministic_salary_and_deal_breakers_override_llm(self):
        """Offer below desired range + no sponsorship + clearance required:
        LLM says fine on all three; deterministic facts must win."""
        client = _client({"response": self._FACTS_LLM_JSON})
        agent = ProfileMatchingAgent()
        state = self._matching_state(
            {
                "city": "Austin", "state": "TX", "country": "USA",
                "desired_salary_range": {"min": 150000, "max": 170000},
                "work_arrangements": ["Remote"],
                "requires_visa_sponsorship": True,
                "has_security_clearance": False,
                "years_experience": 6,
                "skills": ["Python", "Go"],
            },
            {
                "job_title": "Engineer", "job_city": "Austin", "job_state": "TX",
                "job_country": "USA", "salary_range": {"min": 90000, "max": 100000},
                "work_arrangement": "Onsite",
                "visa_sponsorship": False,
                "security_clearance": True,
                "years_experience_required": 5,
                "required_skills": ["Python", "Kubernetes"],
            },
        )
        with patch("agents.profile_matching.get_gemini_client", return_value=client):
            result = await agent.process(state)
        matching = result["profile_matching"]
        salary = matching["preference_analysis"]["salary_fit"]
        assert salary["assessment"] == "BELOW_RANGE"
        assert salary["score"] == 0.35
        assert matching["preference_analysis"]["work_arrangement_fit"]["compatible"] is False
        assert matching["deal_breaker_analysis"]["visa_viable"] is False
        assert matching["deal_breaker_analysis"]["security_clearance_viable"] is False
        assert matching["deterministic_facts"]["salary_fit"]["assessment"] == "BELOW_RANGE"
        prompt = client.generate.call_args.kwargs["prompt"]
        assert "DETERMINISTIC FACTS" in prompt
        assert "matched by name: 1/2 (Python)" in prompt
        assert "TOTAL career years" in prompt

    @pytest.mark.asyncio
    async def test_deterministic_facts_do_not_override_when_unknown(self):
        """No salary/visa data: LLM fields pass through untouched."""
        client = _client({"response": self._FACTS_LLM_JSON})
        agent = ProfileMatchingAgent()
        state = self._matching_state(
            {"city": "Austin", "state": "TX", "country": "USA"},
            {"job_title": "Engineer", "job_city": "Austin", "job_state": "TX",
             "job_country": "USA", "visa_sponsorship": True},
        )
        with patch("agents.profile_matching.get_gemini_client", return_value=client):
            result = await agent.process(state)
        matching = result["profile_matching"]
        # Salary unknown -> LLM's (wrong-looking) values stand.
        assert matching["preference_analysis"]["salary_fit"]["score"] == 0.2
        # visa_sponsorship offered + no sponsorship need -> viable True (fact).
        assert matching["deal_breaker_analysis"]["visa_viable"] is True

    def test_resolve_llm_context_precedence(self):
        state = {"user_api_key": "state-key", "llm_provider": "gemini"}
        # ctx key wins over legacy state key.
        assert resolve_llm_context(state, SimpleNamespace(user_api_key="ctx-key"))[0] == "ctx-key"
        # ctx present but key None falls back to state (transition safety).
        assert resolve_llm_context(state, SimpleNamespace(user_api_key=None))[0] == "state-key"
        # No ctx at all falls back to state.
        assert resolve_llm_context(state, None)[0] == "state-key"
        assert resolve_llm_context(state, None)[1] == "gemini"


# =============================================================================
# Standalone agents
# =============================================================================


class TestStandaloneAgents:
    @pytest.mark.asyncio
    async def test_hiring_manager_nan_and_bool_scores_become_neutral(self):
        for raw in ('{"score": NaN, "strengths":["s"],"gaps":["g"],"action_items":["a"]}',
                    '{"score": true, "strengths":["s"],"gaps":["g"],"action_items":["a"]}'):
            client = _client({"response": raw})
            agent = HiringManagerAgent()
            with patch("agents.hiring_manager.get_gemini_client", return_value=client):
                ev = await agent.evaluate(
                    cv_text="cv",
                    job_description="jd",
                    job_analysis={},
                    iteration=0,
                )
            assert ev.score == 5.0

    def test_hiring_manager_requirements_string_skills_not_char_split(self):
        agent = HiringManagerAgent()
        out = agent._format_requirements({"required_skills": "Python"})
        assert "Required Skills: Python" in out
        out2 = agent._format_requirements({"required_skills": [123, None]})
        assert "123" in out2

    @pytest.mark.asyncio
    async def test_mock_debrief_keeps_newest_turns(self):
        client = _client(
            {
                "response": (
                    '{"overall_score":7,"scores":{"content":7,"structure":7,'
                    '"clarity":7,"role_fit":7,"style_focus":7},"strengths":[],'
                    '"improvements":[],"summary":"ok"}'
                )
            }
        )
        agent = MockInterviewAgent()
        turns = [
            {"role": "candidate", "text": f"turn-{i:02d}-" + "x" * 400} for i in range(40)
        ]
        with patch("agents.mock_interview.get_gemini_client", return_value=client):
            await agent.debrief(style="hr", turns=turns, user_api_key="k")
        prompt = _last_prompt(client)
        assert "turn-39-" in prompt
        assert "turn-00-" not in prompt

    @pytest.mark.asyncio
    async def test_mock_debrief_propagates_error(self):
        client = _client({"response": "x", "filtered": True})
        agent = MockInterviewAgent()
        with patch("agents.mock_interview.get_gemini_client", return_value=client):
            result = await agent.debrief(
                style="hr",
                turns=[{"role": "candidate", "text": "hi"}],
                user_api_key="k",
            )
        assert result["error"] == "filtered"

    @pytest.mark.asyncio
    async def test_mock_open_session_caps_running_notes(self):
        notes = [f"note-{i}-" + "y" * 300 for i in range(20)]
        payload = {"speak": "Hi", "act": "next_question", "plan": [], "running_notes": notes}
        client = _client({"response": json.dumps(payload)})
        agent = MockInterviewAgent()
        with patch("agents.mock_interview.get_gemini_client", return_value=client):
            result = await agent.open_session(style="hr", duration_minutes=15, user_api_key="k")
        assert len(result["running_notes"]) == 8
        assert all(len(n) <= 200 for n in result["running_notes"])


class TestSalaryFactsAndPlaceholders:
    @pytest.mark.asyncio
    async def test_job_comparison_prompt_includes_parsed_compensation(self):
        agent = JobComparisonAgent()
        client = _client({"response": '{"executive_summary":"x"}'})
        jobs = [
            {"title": "A", "company": "X", "salary": "$120k-$150k"},
            {"title": "B", "company": "Y", "salary": "competitive"},
        ]
        with patch("agents.job_comparison.get_gemini_client", return_value=client):
            await agent.compare(jobs)
        prompt = _last_prompt(client)
        assert "Parsed compensation" in prompt
        assert "$120,000 - $150,000/year (midpoint $135,000)" in prompt

    @pytest.mark.asyncio
    async def test_salary_coach_prompt_includes_offer_vs_target(self):
        agent = SalaryCoachAgent()
        client = _client({"response": '{"market_analysis": {}}'})
        with patch("agents.salary_coach.get_gemini_client", return_value=client):
            await agent.generate_strategy(
                job_title="Engineer",
                company_name="Acme",
                offered_salary="$95,000",
                target_range="$140k-$160k",
            )
        prompt = _last_prompt(client)
        assert "Deterministic offer-vs-target check" in prompt
        assert "BELOW_RANGE" in prompt

    def test_reject_placeholders_keeps_legit_brackets(self):
        from agents.hiring_outreach import _reject_placeholders

        assert _reject_placeholders("Hi [Your Name],") == "Hi ,"
        assert _reject_placeholders("Skills: [Python, Go]") == "Skills: [Python, Go]"
        assert _reject_placeholders("Score [85/100]") == "Score [85/100]"
        assert _reject_placeholders("Reach [First Name] soon") == "Reach soon"


# =============================================================================
# Grounding retry gating
# =============================================================================


class TestGroundingRetryGating:
    def test_auth_billing_not_found_and_quota_never_retry(self):
        assert should_retry_without_grounding(LLMError("bad key", status_code=401)) is False
        assert should_retry_without_grounding(LLMError("forbidden", status_code=403)) is False
        assert should_retry_without_grounding(LLMError("no balance", status_code=402)) is False
        assert should_retry_without_grounding(LLMError("no model", status_code=404)) is False
        assert should_retry_without_grounding(LLMError("slow down", status_code=429)) is False
        assert should_retry_without_grounding(
            RuntimeError("exceeded your current quota")
        ) is False

    def test_generic_failures_retry(self):
        assert should_retry_without_grounding(LLMError("boom", status_code=500)) is True
        assert should_retry_without_grounding(RuntimeError("tool unavailable")) is True

    @pytest.mark.asyncio
    async def test_outreach_failover_skips_retry_on_auth_error(self):
        client = _client(None)
        client.generate = AsyncMock(
            side_effect=[LLMError("bad key", status_code=401), {"response": "{}"}]
        )
        agent = HiringOutreachAgent()
        agent.gemini_client = client
        with pytest.raises(LLMError):
            await agent._generate_with_grounding_failover(prompt="p", use_grounding=True)
        assert client.generate.call_count == 1

    @pytest.mark.asyncio
    async def test_outreach_failover_retries_on_generic_error(self):
        client = _client(None)
        client.generate = AsyncMock(
            side_effect=[RuntimeError("tool unavailable"), {"response": "{}"}]
        )
        agent = HiringOutreachAgent()
        agent.gemini_client = client
        response, grounding_used = await agent._generate_with_grounding_failover(
            prompt="p", use_grounding=True
        )
        assert response == {"response": "{}"}
        assert grounding_used is False
        assert client.generate.call_count == 2


# =============================================================================
# CV optimizer loop
# =============================================================================


class TestCvOptimizer:
    def test_compose_cv_uses_canonical_job_title(self):
        profile = {
            "full_name": "Jane",
            "work_experience": [
                {"job_title": "Engineer", "company": "Acme", "description": "Built things"},
                {"title": "Legacy Role", "company": "OldCo", "description": "More things"},
            ],
        }
        cv = _compose_cv_from_profile(profile)
        assert "### Engineer — Acme" in cv
        assert "### Legacy Role — OldCo" in cv

    @pytest.mark.asyncio
    async def test_cover_finalizer_uses_flat_company_keys(self):
        client = _client({"response": "Dear Acme team,\n\n..."})
        finalizer = CoverLetterFinalizer()
        with patch("agents.cv_optimizer_loop.get_gemini_client", return_value=client):
            await finalizer.generate_cover_letter(
                optimized_cv="cv",
                job_description="jd",
                job_analysis={"job_title": "Engineer", "company_name": "Acme"},
                company_research={
                    "mission_vision": "Build things",
                    "work_environment": "Remote-first",
                },
                user_api_key="k",
            )
        prompt = _last_prompt(client)
        assert "Build things" in prompt
        assert "Remote-first" in prompt

    @pytest.mark.asyncio
    async def test_cover_finalizer_tolerates_raw_nested_shape(self):
        client = _client({"response": "Dear Acme team,\n\n..."})
        finalizer = CoverLetterFinalizer()
        with patch("agents.cv_optimizer_loop.get_gemini_client", return_value=client):
            await finalizer.generate_cover_letter(
                optimized_cv="cv",
                job_description="jd",
                job_analysis={"job_title": "Engineer", "company_name": "Acme"},
                company_research={
                    "company_overview": {"mission_vision": "Nested mission"},
                    "culture_and_values": "Warm culture",
                },
                user_api_key="k",
            )
        prompt = _last_prompt(client)
        assert "Nested mission" in prompt
        assert "Warm culture" in prompt

    @pytest.mark.asyncio
    async def test_orchestrator_stops_on_no_change_revision(self):
        evaluation = HiringManagerEvaluation(
            score=6.0, strengths=["s"], gaps=["g"], action_items=["a"], reasoning="r"
        )
        hiring_manager = AsyncMock()
        hiring_manager.evaluate = AsyncMock(return_value=evaluation)
        optimizer = AsyncMock()
        optimizer.revise = AsyncMock(return_value="# Same CV")
        cover = AsyncMock()
        cover.generate_cover_letter = AsyncMock(return_value="letter")

        orchestrator = CVOptimizationOrchestrator()
        orchestrator._hiring_manager = hiring_manager
        orchestrator._cv_optimizer = optimizer
        orchestrator._cover_letter_finalizer = cover

        async def _noop(_record):
            return None

        result = await orchestrator.run(
            session_id="s",
            user_id="u",
            initial_cv="# Same CV",
            job_description="jd",
            job_analysis={},
            company_research=None,
            config=OptimizationConfig(max_iterations=5, score_threshold=9.5),
            user_api_key="k",
            broadcast_iteration_fn=_noop,
        )
        assert result.stop_reason == "score_plateau"
        assert hiring_manager.evaluate.call_count == 1
        assert optimizer.revise.call_count == 1
