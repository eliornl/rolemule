"""Branch coverage for CoverLetterWriterAgent formatters and generate paths."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from agents.cover_letter_writer import CoverLetterWriterAgent


def _agent(client=None) -> CoverLetterWriterAgent:
    agent = CoverLetterWriterAgent(gemini_client=client or MagicMock())
    # process() sets these per-run attrs; direct _generate_cover_letter
    # callers must set them too (mirrors the production entry point).
    agent._current_user_api_key = None
    agent._current_llm_provider = None
    return agent


class TestFormatProfile:
    def test_minimal_profile_uses_defaults(self) -> None:
        out = _agent()._format_profile({})
        assert "Name: Candidate" in out
        assert "Current Role: Professional" in out
        assert "Experience: 0 years" in out
        assert "Email:" not in out
        assert "Location:" not in out

    def test_full_profile_all_sections(self) -> None:
        profile = {
            "full_name": "Jane Doe",
            "professional_title": "Backend Engineer",
            "years_experience": 6,
            "email": "jane@example.com",
            "city": "Austin",
            "state": "TX",
            "summary": "Builds reliable APIs.",
            "skills": [f"skill{i}" for i in range(20)],
            "work_experience": [
                {"job_title": "Senior Eng", "company": "Acme", "description": "Built things."},
                {"job_title": "Eng", "company_name": "Beta", "description": "x" * 600},
                {"job_title": "Junior", "company": "Gamma"},
                {"job_title": "Intern", "company": "Delta", "description": "extra"},
            ],
            "education": [
                {"institution": "MIT", "degree": "BS", "field_of_study": "CS"},
                {"institution": "State U", "degree": "MS"},
                {"institution": "College", "degree": "AA"},
                {"institution": "Extra", "degree": "PhD"},
            ],
        }
        out = _agent()._format_profile(profile)
        assert "Email: jane@example.com" in out
        assert "Location: Austin, TX" in out
        assert "Professional Summary:" in out
        assert "skill0" in out and "skill14" in out and "skill15" not in out
        assert "Senior Eng at Acme" in out
        assert "Eng at Beta" in out  # company_name fallback key
        assert "x" * 500 + "..." in out
        assert "Junior at Gamma" in out
        assert "Intern" not in out  # sliced to 3 roles
        assert "BS at MIT, CS" in out  # field_of_study suffix
        assert "MS at State U" in out  # no field_of_study
        assert "PhD" not in out  # sliced to 3 education rows

    def test_profile_none_education_and_missing_company(self) -> None:
        out = _agent()._format_profile(
            {"full_name": "Jo", "education": None, "work_experience": [{"job_title": "Dev"}]}
        )
        assert "Dev at N/A" in out
        assert "Education:" not in out


class TestFormatJob:
    def test_minimal_job_defaults(self) -> None:
        out = _agent()._format_job({})
        assert "Position: N/A" in out
        assert "Company: N/A" in out
        assert "Location:" not in out

    def test_full_job_all_sections(self) -> None:
        job = {
            "job_title": "Platform Engineer",
            "company_name": "Acme",
            "industry": "Fintech",
            "job_city": "Remote",
            "work_arrangement": "hybrid",
            "required_skills": [f"s{i}" for i in range(15)],
            "soft_skills": ["communication", "ownership"],
            "required_qualifications": [
                "5+ years Python",
                {"qualification": "Kubernetes experience"},
                {"other": "fallback str"},
            ],
            "responsibilities": ["Build APIs", "Own deploys"],
            "preferred_qualifications": [
                "Go",
                {"qualification": "Rust"},
                {"nope": 1},
            ],
            "years_experience_required": 5,
            "team_info": "Team of 8",
        }
        out = _agent()._format_job(job)
        assert "Location: Remote" in out
        assert "KEY TECHNICAL SKILLS REQUIRED" in out
        assert "s11" in out and "s12" not in out
        assert "Soft Skills They Want" in out
        assert "1. 5+ years Python" in out
        assert "2. Kubernetes experience" in out
        assert "3. {'other': 'fallback str'}" in out
        assert "Build APIs" in out
        assert "Rust" in out
        assert "Experience Level: 5+ years" in out
        assert "Team Context: Team of 8" in out


class TestFormatMatching:
    def test_none_and_empty(self) -> None:
        agent = _agent()
        assert agent._format_matching(None).startswith("No matching analysis")
        assert agent._format_matching({}).startswith("No matching analysis")

    def test_full_matching_all_sections(self) -> None:
        matching = {
            "executive_summary": {
                "recommendation": "Strong Apply",
                "one_line_verdict": "Great fit",
                "fit_assessment": "Detailed reasons",
            },
            "qualification_score": 0.876,
            "qualification_analysis": {
                "skills_assessment": {
                    "matched_skills": [
                        {"skill": "Python", "strength": "expert", "evidence": "e" * 150},
                        {"skill": "Go", "strength": "proficient"},
                        "Rust",
                    ],
                    "missing_critical_skills": [
                        {"skill": "Spark", "importance": "high", "can_learn_quickly": True},
                        {"skill": "Kafka", "importance": "medium", "can_learn_quickly": False},
                        "Go",
                    ],
                    "hidden_skills": [
                        {"skill": "Mentoring", "reasoning": "r" * 120},
                        "Teaching",
                    ],
                }
            },
            "application_strategy": {
                "key_talking_points": ["Point A"],
                "address_these_concerns": [
                    {"concern": "Job hopping", "how_to_address": "Frame growth"},
                    {"concern": "No degree"},
                    "Salary",
                ],
                "cover_letter_angle": "Use the platform story",
            },
            "competitive_positioning": {
                "unique_value_proposition": "Full-stack infra",
                "strengths_vs_typical_applicant": ["Depth"],
            },
            "risk_assessment": {"red_flags_for_candidate": ["Long hiring loop"]},
        }
        out = _agent()._format_matching(matching)
        assert "Match Level: Strong Apply" in out
        assert "One-Line Assessment: Great fit" in out
        assert "Detailed Fit: Detailed reasons" in out
        assert "Qualification Score: 0.88/1.0" in out
        assert "Python (expert)" in out
        assert "Evidence: " + "e" * 100 in out
        assert "Go (proficient)" in out
        assert "• Rust" in out
        assert "Spark (high)" in out
        assert "Can be learned quickly" in out
        assert "Kafka (medium)" in out
        assert "Mentoring - " + "r" * 80 in out
        assert "• Teaching" in out
        assert "Point A" in out
        assert "Issue: Job hopping" in out
        assert "Strategy: Frame growth" in out
        assert "Issue: No degree" in out
        assert "• Salary" in out
        assert "Use the platform story" in out
        assert "Full-stack infra" in out
        assert "Depth" in out
        assert "Long hiring loop" in out

    def test_matching_score_fallback_and_bare_sections(self) -> None:
        matching = {
            "executive_summary": {"recommendation": "Apply"},
            "final_scores": {"qualification_score": 0.5},
            "qualification_analysis": {"skills_assessment": {"matched_skills": []}},
            "application_strategy": {},
            "competitive_positioning": {},
            "risk_assessment": {},
        }
        out = _agent()._format_matching(matching)
        assert "Qualification Score: 0.50/1.0" in out
        assert "One-Line Assessment" not in out
        assert "Detailed Fit" not in out


class TestFormatCompany:
    def test_none_and_empty(self) -> None:
        agent = _agent()
        assert agent._format_company(None).startswith("Limited company information")
        assert agent._format_company({}).startswith("Limited company information - focus")
        assert agent._format_company({"unknown": 1}) == "Limited company information available"

    def test_full_company_all_sections(self) -> None:
        company = {
            "company_size": "500-1000",
            "industry": "Fintech",
            "mission_vision": "m" * 600,
            "core_values": [f"v{i}" for i in range(8)],
            "application_insights": {
                "what_to_emphasize": ["Ownership"],
                "culture_fit_signals": ["Async-first"],
            },
            "recent_news": [
                {"headline": "Raised Series B", "summary": "s" * 200},
                {"title": "New product launch"},
                "Plain news item " + "n" * 200,
                {"summary": "no headline here"},
            ],
            "company_overview": {"key_products_services": ["Payments", "Ledger"]},
            "competitive_landscape": {"competitive_advantages": ["Scale"]},
        }
        out = _agent()._format_company(company)
        assert "Company Size: 500-1000" in out
        assert "Industry: Fintech" in out
        assert "m" * 500 + "..." in out
        assert "v5" in out and "v6" not in out  # sliced to 6 values
        assert "Ownership" in out
        assert "Async-first" in out
        assert "Raised Series B" in out
        assert "(" + "s" * 150 + ")" in out
        assert "New product launch" in out
        assert "no headline here" not in out
        assert "Plain news item" in out
        assert "Key Products/Services: Payments, Ledger" in out
        assert "Their Strengths: Scale" in out

    def test_company_top_level_fallbacks_and_short_mission(self) -> None:
        company = {
            "mission_vision": "Short mission",
            "what_to_emphasize": ["Top level emphasis"],
            "competitive_advantages": ["Top advantage"],
            "recent_news": "a string not a list",
        }
        out = _agent()._format_company(company)
        assert "Short mission" in out
        assert "Top level emphasis" in out  # application_insights key absent -> top-level
        assert "Top advantage" in out
        assert "RECENT NEWS" not in out


class TestFallbackLetter:
    def test_fallback_with_details(self) -> None:
        out = _agent()._create_fallback_letter(
            {"full_name": "Jane Doe", "professional_title": "Engineer",
             "years_experience": 4, "skills": ["Python", "Go"]},
            {"company_name": "Acme", "job_title": "Platform Engineer"},
        )
        assert "Dear Hiring Manager" in out
        assert "4 years of" in out
        assert "Python, Go" in out
        assert "Jane Doe" in out

    def test_fallback_defaults(self) -> None:
        out = _agent()._create_fallback_letter({}, {})
        assert "extensive" in out
        assert "relevant technical skills" in out
        assert "Candidate" in out
        assert "your organization" in out


class TestProcessAndGenerate:
    def test_init_rejects_none_client(self) -> None:
        with pytest.raises(TypeError, match="cannot be None"):
            CoverLetterWriterAgent(gemini_client=None)  # type: ignore[arg-type]

    @staticmethod
    def _state(**overrides):
        state = {
            "session_id": "s-1",
            "user_profile": {"full_name": "Jane Doe"},
            "job_analysis": {"job_title": "Engineer", "company_name": "Acme"},
            "profile_matching": None,
            "company_research": None,
        }
        state.update(overrides)
        return state

    @pytest.mark.asyncio
    async def test_process_missing_profile_raises(self) -> None:
        agent = _agent()
        with pytest.raises(ValueError, match="profile is required"):
            await agent.process(self._state(user_profile={}))

    @pytest.mark.asyncio
    async def test_process_missing_job_raises(self) -> None:
        agent = _agent()
        with pytest.raises(ValueError, match="Job analysis is required"):
            await agent.process(self._state(job_analysis={}))

    @pytest.mark.asyncio
    async def test_process_success_with_tone_override(self) -> None:
        client = MagicMock()
        client.generate = AsyncMock(
            return_value={"response": "Dear Acme team...", "filtered": False}
        )
        agent = _agent(client)
        state = self._state(
            user_api_key="key-1",
            llm_provider="openai",
            workflow_preferences={"cover_letter_tone": "enthusiastic"},
            job_analysis={
                "job_title": "ML Engineer",
                "company_name": "FintechCo",
                "industry": "Fintech",
            },
        )
        result = await agent.process(state)
        assert result["cover_letter"]["content"] == "Dear Acme team..."
        assert result["cover_letter"]["processing_time"] >= 0
        prompt = client.generate.await_args.kwargs["prompt"]
        assert "Jane Doe" in prompt
        assert client.generate.await_args.kwargs["provider"] == "openai"

    @pytest.mark.asyncio
    async def test_generate_filtered_returns_fallback(self) -> None:
        client = MagicMock()
        client.generate = AsyncMock(return_value={"response": "", "filtered": True})
        agent = _agent(client)
        content = await agent._generate_cover_letter({}, {}, None, None)
        assert "Dear Hiring Manager" in content

    @pytest.mark.asyncio
    async def test_generate_empty_response_raises(self) -> None:
        client = MagicMock()
        client.generate = AsyncMock(return_value={"response": "  ", "filtered": False})
        agent = _agent(client)
        with pytest.raises(Exception, match="Empty response"):
            await agent._generate_cover_letter({}, {}, None, None)

    @pytest.mark.asyncio
    async def test_generate_timeout_reraises(self) -> None:
        client = MagicMock()
        client.generate = AsyncMock(side_effect=asyncio.TimeoutError())
        agent = _agent(client)
        with pytest.raises(asyncio.TimeoutError):
            await agent._generate_cover_letter({}, {}, None, None)

    @pytest.mark.asyncio
    async def test_generate_llm_error_reraises(self) -> None:
        client = MagicMock()
        client.generate = AsyncMock(side_effect=RuntimeError("llm down"))
        agent = _agent(client)
        with pytest.raises(RuntimeError, match="llm down"):
            await agent._generate_cover_letter({}, {}, None, None)

    @pytest.mark.asyncio
    async def test_generate_tone_match_and_missing_candidate_name(self) -> None:
        client = MagicMock()
        client.generate = AsyncMock(return_value={"response": "letter", "filtered": False})
        agent = _agent(client)
        await agent._generate_cover_letter(
            {}, {"industry": "Healthcare", "company_name": "MedCo"}, None, None
        )
        prompt = client.generate.await_args.kwargs["prompt"]
        assert "the candidate" in prompt  # empty full_name fallback in prompt


class TestFormatterSkips:
    def test_non_dict_work_and_education_entries_skipped(self) -> None:
        out = _agent()._format_profile(
            {
                "full_name": "Jane Doe",
                "work_experience": ["junk", {"job_title": "Eng", "company": "Acme"}],
                "education": [42, {"institution": "MIT", "degree": "BS"}],
            }
        )
        assert "Eng at Acme" in out
        assert "BS at MIT" in out
        assert "junk" not in out

    def test_company_recent_developments_string(self) -> None:
        out = _agent()._format_company(
            {"recent_developments": "Launched a new product in 2026"}
        )
        assert "Recent Developments: Launched a new product in 2026" in out


class TestFormatCompanyStringItems:
    def test_what_to_emphasize_as_string(self) -> None:
        out = _agent()._format_company({"what_to_emphasize": "Ownership"})
        assert "Ownership" in out
        assert "WHAT THEY LOOK FOR" in out
