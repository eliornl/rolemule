"""Branch coverage for agents/hiring_outreach.py helpers and failover paths."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from agents.hiring_outreach import (
    HiringOutreachAgent,
    _normalize_role_type,
    _normalize_source_hint,
)
from utils.llm.errors import LLMError


class TestNormalizers:
    def test_role_type_hiring_branch(self) -> None:
        assert _normalize_role_type("Platform Hiring Lead") == "hiring_manager"
        assert _normalize_role_type("Engineering Manager") == "hiring_manager"
        assert _normalize_role_type("Team Lead") == "team_peer"
        assert _normalize_role_type("Peer Engineer") == "team_peer"
        assert _normalize_role_type("something else") == "generic"
        assert _normalize_role_type(None) == "generic"

    def test_source_hint_fallback(self) -> None:
        assert _normalize_source_hint("some obscure blog") == "other_public"
        assert _normalize_source_hint(None) == "other_public"
        assert _normalize_source_hint("Press release") == "news"
        assert _normalize_source_hint("company careers page") == "company website"


class TestNormalizeContacts:
    def test_non_list_and_junk_items(self) -> None:
        agent = HiringOutreachAgent()
        assert agent._normalize_contacts("not-a-list") == []  # type: ignore[arg-type]
        out = agent._normalize_contacts(
            [
                "junk",
                {"name": "   ", "role_type": "hiring manager"},
                {"name": "Real Person", "role_type": "recruiter"},
            ]
        )
        assert len(out) == 2
        assert out[0]["name"] is None  # blank-after-sanitize -> None
        assert out[1]["name"] == "Real Person"


class TestFormatCompanyInfoBranches:
    def test_non_dict_overview_uses_top_level(self) -> None:
        agent = HiringOutreachAgent()
        out = agent._format_company_info(
            {
                "company_overview": "not-a-dict",
                "mission_vision": "Top mission",
                "industry": "Healthcare",
                "website": "https://example.com",
                "leadership_info": ["not-a-dict", {"name": "Jane Doe", "title": "VP Eng"}],
                "application_insights": {"what_to_emphasize": ["Ownership", "Speed"]},
            }
        )
        assert "Top mission" in out
        assert "Jane Doe — VP Eng" in out
        assert "not-a-dict" not in out
        assert "Ownership, Speed" in out

    def test_empty_company(self) -> None:
        agent = HiringOutreachAgent()
        assert agent._format_company_info({}) == "No company research available."


class TestFormatMatchingHighlights:
    def test_empty_and_bare(self) -> None:
        agent = HiringOutreachAgent()
        assert agent._format_matching_highlights({}) == "No profile matching insights available."
        assert (
            agent._format_matching_highlights({"overall_match_score": 55})
            == "Overall match score: 55"
        )
        assert (
            agent._format_matching_highlights({"unrelated": 1})
            == "No specific matching highlights."
        )

    def test_strengths_fallback_key_and_strategy(self) -> None:
        agent = HiringOutreachAgent()
        out = agent._format_matching_highlights(
            {
                "strengths": ["Python"],
                "application_strategy": "Lead with platform work",
            }
        )
        assert "Python" in out
        assert "Lead with platform work" in out


class TestFormatProfileSummary:
    def test_empty_and_full(self) -> None:
        agent = HiringOutreachAgent()
        assert agent._format_profile_summary({}) == "No profile available."
        out = agent._format_profile_summary(
            {
                "professional_title": "Engineer",
                "years_experience": 5,
                "summary": "s" * 700,
                "skills": ["Go", "Rust"],
            }
        )
        assert "Years experience (total career): 5" in out
        assert "s" * 600 in out and "s" * 601 not in out
        assert "Skills: Go, Rust" in out


def _agent_with_client(client) -> HiringOutreachAgent:
    agent = HiringOutreachAgent()
    agent.gemini_client = client
    agent._current_user_api_key = "key"
    agent._current_user_model = None
    agent._current_llm_provider = "gemini"
    return agent


class TestGroundingFailover:
    @pytest.mark.asyncio
    async def test_grounded_failure_retries_ungrounded(self) -> None:
        client = MagicMock()
        client.generate = AsyncMock(
            side_effect=[RuntimeError("grounding unavailable"), {"response": "ok"}]
        )
        agent = _agent_with_client(client)
        response, used = await agent._generate_with_grounding_failover(
            prompt="p", use_grounding=True
        )
        assert response == {"response": "ok"}
        assert used is False
        assert client.generate.await_count == 2
        second_kwargs = client.generate.await_args_list[1].kwargs
        assert second_kwargs["use_google_search_grounding"] is False

    @pytest.mark.asyncio
    async def test_non_retryable_grounded_failure_raises_immediately(self) -> None:
        client = MagicMock()
        client.generate = AsyncMock(
            side_effect=LLMError("bad key", status_code=401, provider="gemini")
        )
        agent = _agent_with_client(client)
        with pytest.raises(LLMError):
            await agent._generate_with_grounding_failover(prompt="p", use_grounding=True)
        assert client.generate.await_count == 1

    @pytest.mark.asyncio
    async def test_ungrounded_failure_raises_without_retry(self) -> None:
        client = MagicMock()
        client.generate = AsyncMock(side_effect=RuntimeError("down"))
        agent = _agent_with_client(client)
        with pytest.raises(RuntimeError, match="down"):
            await agent._generate_with_grounding_failover(prompt="p", use_grounding=False)
        assert client.generate.await_count == 1


class TestGenerateFiltered:
    @pytest.mark.asyncio
    async def test_filtered_response_returns_fallback_result(self) -> None:
        from unittest.mock import patch

        client = MagicMock()
        client.generate = AsyncMock(return_value={"response": "", "filtered": True})
        agent = _agent_with_client(client)
        with patch(
            "agents.hiring_outreach.get_gemini_client",
            AsyncMock(return_value=client),
        ):
            result = await agent.generate(
                job_analysis={"job_title": "Engineer", "company_name": "Acme"},
                company_research={},
                profile_matching={},
                user_profile={"professional_title": "Engineer"},
            )
        assert result["contacts"] == []
        assert "filtered" in result["summary"].lower()


class TestGenerateExceptionAndJobInfo:
    @pytest.mark.asyncio
    async def test_generate_llm_failure_raises(self) -> None:
        from unittest.mock import patch

        client = MagicMock()
        client.generate = AsyncMock(side_effect=RuntimeError("llm down"))
        agent = _agent_with_client(client)
        with patch(
            "agents.hiring_outreach.get_gemini_client",
            AsyncMock(return_value=client),
        ):
            with pytest.raises(RuntimeError, match="llm down"):
                await agent.generate(
                    job_analysis={"job_title": "Engineer", "company_name": "Acme"},
                    company_research={},
                    profile_matching={},
                    user_profile={"professional_title": "Engineer"},
                    llm_provider="ollama",
                )

    def test_format_job_info_reporting_to_and_responsibilities(self) -> None:
        agent = HiringOutreachAgent()
        out = agent._format_job_info(
            {
                "job_title": "Engineer",
                "company_name": "Acme",
                "required_skills": ["Python"],
                "responsibilities": ["Build APIs"],
                "reporting_to": "VP Engineering",
            }
        )
        assert "Reports to: VP Engineering" in out
        assert "Build APIs" in out
