"""Branch coverage: cv_optimizer_loop compose, resume_advisor formatters, mock interview tails."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agents.cv_optimizer_loop import _compose_cv_from_profile
from agents.mock_interview import MockInterviewAgent
from agents.resume_advisor import ResumeAdvisorAgent


class TestComposeCvFromProfile:
    def test_non_dict_entries_skipped_and_string_skills(self) -> None:
        out = _compose_cv_from_profile(
            {
                "full_name": "Jane Doe",
                "work_experience": [
                    "not-a-dict",
                    {"job_title": "Engineer", "company": "Acme", "description": "Built APIs"},
                ],
                "education": [
                    42,
                    {"institution": "MIT", "degree": "BS"},
                ],
                "skills": "Python, Go",
            }
        )
        assert "Engineer" in out
        assert "MIT" in out
        assert "Python, Go" in out
        assert "not-a-dict" not in out


class TestResumeAdvisorFormatProfile:
    def test_non_dict_entries_skipped(self) -> None:
        agent = ResumeAdvisorAgent(gemini_client=MagicMock())
        out = agent._format_profile(
            {
                "full_name": "Jane Doe",
                "work_experience": [
                    "junk",
                    {"job_title": "Engineer", "company": "Acme"},
                ],
                "education": [42, {"degree": "BS", "institution": "MIT"}],
            }
        )
        assert "Engineer" in out
        assert "MIT" in out
        assert "junk" not in out


class TestMockInterviewTails:
    @pytest.mark.asyncio
    async def test_stream_empty_chunk_skipped(self) -> None:
        agent = MockInterviewAgent()

        class _FakeClient:
            async def generate_stream(self, **kwargs):
                yield ""
                yield '{"speak": "Hello there", "act": "next_question"}'

        with patch(
            "agents.mock_interview.get_gemini_client",
            AsyncMock(return_value=_FakeClient()),
        ):
            out = await agent._generate_json_streaming(
                "prompt", user_api_key=None, model=None, llm_provider=None,
                on_speak_delta=AsyncMock(),
            )
        assert out["speak"] == "Hello there"

    @pytest.mark.asyncio
    async def test_next_turn_invalid_style_defaults_hr(self) -> None:
        agent = MockInterviewAgent()
        out = await agent.next_turn(
            style="bogus-style",
            seconds_remaining=0,
            transcript="answer",
            turns=[],
            plan=[],
            running_notes=[],
        )
        assert out["act"] == "wrap_up"

    @pytest.mark.asyncio
    async def test_next_turn_speak_fallback_at_120_seconds(self) -> None:
        agent = MockInterviewAgent()
        agent._generate_json = AsyncMock(return_value={"speak": "", "act": "next_question"})  # type: ignore[method-assign]
        out = await agent.next_turn(
            style="hr",
            seconds_remaining=90,
            transcript="answer",
            turns=[],
            plan=[],
            running_notes=[],
        )
        assert out["speak"] == (
            "Last full question — can you share one brief example that shows your impact?"
        )

    @pytest.mark.asyncio
    async def test_debrief_invalid_style_defaults_hr(self) -> None:
        agent = MockInterviewAgent()
        agent._generate_json = AsyncMock(return_value={})  # type: ignore[method-assign]
        out = await agent.debrief(style="bogus-style", turns=[])
        assert out["overall_score"] == 5
