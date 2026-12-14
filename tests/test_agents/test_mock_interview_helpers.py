"""Branch coverage for agents/mock_interview.py helpers and turn/debrief flows."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agents.mock_interview import (
    MockInterviewAgent,
    _answer_reviews_from_turns,
    _compact_dict,
    _extract_prep_questions,
    _format_turns,
    _normalize_answer_reviews,
    _normalize_covered_ids,
    _normalize_plan,
    _safe_score,
    _time_coaching,
    _tip_from_scores,
)


class TestCompactDict:
    def test_skips_empty_and_joins_lists(self) -> None:
        data = {
            "a": "x",
            "b": "",
            "c": None,
            "d": [],
            "e": {},
            "skills": ["Python", "Go"],
            "n": 5,
        }
        out = _compact_dict(data, ["a", "b", "c", "d", "e", "skills", "n", "missing"])
        assert out == "a: x\nskills: Python, Go\nn: 5"

    def test_limit_truncates(self) -> None:
        out = _compact_dict({"a": "x" * 100}, ["a"], limit=10)
        assert len(out) == 10

    def test_non_dict_data(self) -> None:
        assert _compact_dict(None, ["a"]) == "(none)"
        assert _compact_dict({}, ["a"]) == "(none)"


class TestExtractPrepQuestions:
    def test_none_prep(self) -> None:
        assert _extract_prep_questions(None, "hr").startswith("(none")

    def test_buckets_by_style(self) -> None:
        prep = {
            "predicted_questions": {
                "behavioral": [{"question": "Tell me about a time"}, "Why us?"],
                "company_specific": [{"question": "What do we do?"}],
                "technical": [{"question": "Explain WAL"}, {"no_question": 1}, 42],
                "role_specific": ["Deep dive?"],
            }
        }
        hr = _extract_prep_questions(prep, "hr")
        assert "[behavioral] Tell me about a time" in hr
        assert "[company_specific] What do we do?" in hr
        pro = _extract_prep_questions(prep, "pro")
        assert "[technical] Explain WAL" in pro
        assert "[role_specific] Deep dive?" in pro
        other = _extract_prep_questions(prep, "manager")
        assert "[role_specific] Deep dive?" in other
        assert "[behavioral] Why us?" in other

    def test_non_list_items_and_empty_result(self) -> None:
        prep = {"predicted_questions": {"behavioral": "not-a-list", "company_specific": []}}
        assert _extract_prep_questions(prep, "hr") == "(none)"


class TestFormatTurns:
    def test_empty(self) -> None:
        assert _format_turns([]) == "(none yet)"
        assert _format_turns(None) == "(none yet)"  # type: ignore[arg-type]

    def test_recent_slice_and_defaults(self) -> None:
        turns = [{"role": "interviewer", "text": f"q{i}"} for i in range(5)]
        turns.append({})
        out = _format_turns(turns, limit=2)
        assert "interviewer: q4" in out
        assert "?: " in out


class TestSafeScore:
    def test_clamps_and_tolerates_junk(self) -> None:
        assert _safe_score(True) == 5
        assert _safe_score("junk") == 5
        assert _safe_score(None) == 5
        assert _safe_score(0) == 1
        assert _safe_score(99) == 10
        assert _safe_score("7.6") == 7
        assert _safe_score(3.9) == 3


class TestNormalizeAnswerReviews:
    def test_non_list(self) -> None:
        assert _normalize_answer_reviews("nope") == []
        assert _normalize_answer_reviews(None) == []

    def test_filters_and_truncates(self) -> None:
        raw = [
            "not-a-dict",
            {"question": "", "stronger_answer": ""},
            {
                "question": "q" * 600,
                "your_answer": "a" * 600,
                "answer_score": 99,
                "stronger_answer": "s" * 2500,
            },
        ]
        out = _normalize_answer_reviews(raw)
        assert len(out) == 1
        assert len(out[0]["question"]) == 500
        assert out[0]["answer_score"] == 10
        assert len(out[0]["stronger_answer"]) == 2000


class TestAnswerReviewsFromTurns:
    def test_pairing_and_caps(self) -> None:
        turns = [
            {"role": "interviewer", "text": "Q1?"},
            {"role": "candidate", "text": "A1"},
            {"role": "candidate", "text": "A2 without new question"},
            {"role": "system", "text": "ignored"},
            {"role": "interviewer", "text": ""},
            {"role": "candidate", "text": "  "},
        ]
        out = _answer_reviews_from_turns(turns)
        assert [r["your_answer"] for r in out] == ["A1", "A2 without new question"]
        assert out[0]["question"] == "Q1?"
        assert out[1]["question"] == "Q1?"
        assert all(r["answer_score"] == 5 for r in out)

    def test_empty_turns(self) -> None:
        assert _answer_reviews_from_turns([]) == []
        assert _answer_reviews_from_turns(None) == []  # type: ignore[arg-type]


class TestTimeCoaching:
    @pytest.mark.parametrize(
        "seconds,needle",
        [
            (0, "Time is up"),
            (-5, "Time is up"),
            (30, "MUST wrap_up"),
            (60, "30–60 second"),
            (120, "last full question"),
            (600, "Normal pacing"),
        ],
    )
    def test_bands(self, seconds: int, needle: str) -> None:
        assert needle in _time_coaching(seconds)


class TestNormalizePlan:
    def test_non_list_and_junk_items(self) -> None:
        assert _normalize_plan("nope") == []
        out = _normalize_plan(
            [
                "junk",
                {"id": "p1", "category": "TECHNICAL", "goal": "g" * 250},
                {"category": "unknown-cat"},
                {},
            ]
        )
        assert out[0]["id"] == "p1"
        assert out[0]["category"] == "technical"
        assert len(out[0]["goal"]) == 200
        assert out[1]["id"] == "q3"  # enumerate index-based default (i=2 -> q3)
        assert out[1]["category"] == "behavioral"
        assert out[2]["id"] == "q4"


class TestNormalizeCoveredIds:
    def test_filters_unknown_empty_and_dupes(self) -> None:
        plan = [{"id": "q1"}, {"id": "q2"}, {"no_id": True}]
        assert _normalize_covered_ids(["q1", "bogus", "", "q1", None, "q2"], plan) == ["q1", "q2"]
        assert _normalize_covered_ids("not-a-list", plan) == []


class TestTipFromScores:
    def test_explicit_tip_wins_and_truncates(self) -> None:
        assert _tip_from_scores("t" * 300, {}) == "t" * 240

    def test_structure_branch(self) -> None:
        scores = {"content": 9, "structure": 3, "clarity": 9}
        assert "structure" in _tip_from_scores("", scores)

    def test_content_branch(self) -> None:
        scores = {"content": 3, "structure": 9, "clarity": 9}
        assert "concrete example" in _tip_from_scores("", scores)

    def test_clarity_branch_and_no_tip(self) -> None:
        scores = {"content": 9, "structure": 9, "clarity": 2}
        assert "Slow down" in _tip_from_scores("", scores)
        assert _tip_from_scores("", {"content": 9, "structure": 9, "clarity": 9}) == ""


def _agent_with_json(result: dict) -> MockInterviewAgent:
    agent = MockInterviewAgent()
    agent._generate_json = AsyncMock(return_value=result)  # type: ignore[method-assign]
    return agent


class TestOpenSessionBranches:
    @pytest.mark.asyncio
    async def test_invalid_duration_defaults_to_15(self) -> None:
        agent = _agent_with_json({"speak": "Hello", "plan": [], "running_notes": []})
        out = await agent.open_session(style="hr", duration_minutes="abc")  # type: ignore[arg-type]
        assert out["speak"] == "Hello"
        prompt = agent._generate_json.await_args.args[0]
        assert "15" in prompt

    @pytest.mark.asyncio
    async def test_empty_speak_falls_back_to_greeting(self) -> None:
        agent = _agent_with_json({"speak": "  ", "plan": [], "running_notes": []})
        out = await agent.open_session(style="bogus-style", duration_minutes=10)
        assert "Tell me a bit about yourself" in out["speak"]
        assert out["act"] == "next_question"
        assert out["plan"] == []

    @pytest.mark.asyncio
    async def test_error_result_passes_through(self) -> None:
        agent = _agent_with_json({"error": "filtered", "speak": "x"})
        out = await agent.open_session(style="pro", duration_minutes=10)
        assert out["error"] == "filtered"


class TestNextTurnBranches:
    @pytest.mark.asyncio
    async def test_zero_seconds_early_wrap(self) -> None:
        agent = _agent_with_json({"speak": "unused"})
        out = await agent.next_turn(
            style="hr",
            seconds_remaining=0,
            transcript="answer",
            turns=[],
            plan=[],
            running_notes=[],
        )
        assert out["act"] == "wrap_up"
        assert out["scores"] == {"content": 5, "structure": 5, "clarity": 5}
        agent._generate_json.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_invalid_seconds_treated_as_zero(self) -> None:
        agent = _agent_with_json({"speak": "unused"})
        out = await agent.next_turn(
            style="hr",
            seconds_remaining="abc",  # type: ignore[arg-type]
            transcript="answer",
            turns=[],
            plan=[],
            running_notes=[],
        )
        assert out["act"] == "wrap_up"

    @pytest.mark.asyncio
    async def test_error_result_shape(self) -> None:
        agent = _agent_with_json({"error": "filtered", "speak": ""})
        out = await agent.next_turn(
            style="hr",
            seconds_remaining=300,
            transcript="answer",
            turns=[],
            plan=[],
            running_notes=[],
        )
        assert out["error"] == "filtered"
        assert out["speak"] == "I need a moment — please try submitting that answer again."
        assert out["act"] == "next_question"

    @pytest.mark.asyncio
    async def test_invalid_act_and_speak_fallbacks(self) -> None:
        agent = _agent_with_json({"act": "bogus_act", "speak": "", "scores": "nope"})
        out = await agent.next_turn(
            style="hr",
            seconds_remaining=600,
            transcript="answer",
            turns=[],
            plan=[{"id": "q1"}],
            running_notes=[],
            covered_plan_ids=["q1"],
        )
        assert out["act"] == "next_question"
        assert out["speak"] == "Can you share a specific example of that?"
        assert out["scores"] == {"content": 5, "structure": 5, "clarity": 5}

    @pytest.mark.asyncio
    async def test_low_seconds_forces_wrap_and_speak(self) -> None:
        agent = _agent_with_json({"act": "follow_up", "speak": ""})
        out = await agent.next_turn(
            style="hr",
            seconds_remaining=25,
            transcript="answer",
            turns=[],
            plan=[],
            running_notes=[],
        )
        assert out["act"] == "wrap_up"
        # Low-time wrap-up short-circuits with the neutral text (no LLM call).
        assert out["speak"] == "We're out of time. Thanks for practicing — I'll share feedback next."

        agent2 = _agent_with_json({"act": "follow_up", "speak": ""})
        out2 = await agent2.next_turn(
            style="hr",
            seconds_remaining=45,
            transcript="answer",
            turns=[],
            plan=[],
            running_notes=[],
        )
        assert out2["act"] == "follow_up"  # >30s: act not forced
        assert "strongest reason" in out2["speak"]

    @pytest.mark.asyncio
    async def test_wrap_speak_default_and_covered_merge(self) -> None:
        agent = _agent_with_json(
            {
                "act": "wrap_up",
                "speak": "",
                "scores": {"content": 8, "structure": 8, "clarity": 8},
                "covered_plan_ids": ["q2", "bogus"],
                "tip": "",
            }
        )
        out = await agent.next_turn(
            style="hr",
            seconds_remaining=600,
            transcript="answer",
            turns=[],
            plan=[{"id": "q1"}, {"id": "q2"}],
            running_notes=[{"note": "n"}],
            covered_plan_ids=["q1"],
        )
        assert out["speak"] == "Thanks — that was helpful."
        assert out["covered_plan_ids"] == ["q1", "q2"]
        assert out["tip"] == ""


class TestDebriefBranches:
    @pytest.mark.asyncio
    async def test_debrief_from_llm_result(self) -> None:
        agent = _agent_with_json(
            {
                "overall_score": 42,
                "scores": {"content": 7},
                "strengths": ["a", "b"],
                "improvements": ["x"],
                "answer_reviews": [
                    {"question": "Q?", "your_answer": "A", "answer_score": 3,
                     "stronger_answer": "Better A"},
                    {"question": "Q2?", "your_answer": "A2", "answer_score": 9,
                     "stronger_answer": "Better A2"},
                ],
                "summary": "summary text",
            }
        )
        out = await agent.debrief(
            style="hr",
            turns=[{"role": "interviewer", "text": "Q?"}, {"role": "candidate", "text": "A"}],
        )
        assert out["overall_score"] == 10  # clamped by _safe_score
        assert out["scores"]["structure"] == 5  # default
        assert out["weakest_answer_rewrite"] == "Better A"  # lowest scored review
        assert len(out["answer_reviews"]) == 2
        assert "error" not in out

    @pytest.mark.asyncio
    async def test_debrief_reviews_built_from_turns_and_error_passthrough(self) -> None:
        agent = _agent_with_json({"error": "filtered", "overall_score": "junk"})
        out = await agent.debrief(
            style="hr",
            turns=[
                {"role": "interviewer", "text": "Q1?"},
                {"role": "candidate", "text": "Answer one"},
            ],
        )
        assert out["error"] == "filtered"
        assert out["overall_score"] == 5
        assert out["answer_reviews"][0]["question"] == "Q1?"
        assert out["answer_reviews"][0]["your_answer"] == "Answer one"


class TestStreamingBranches:
    @pytest.mark.asyncio
    async def test_no_callback_delegates_to_generate_json(self) -> None:
        agent = MockInterviewAgent()
        agent._generate_json = AsyncMock(return_value={"speak": "plain"})  # type: ignore[method-assign]
        fake_client = MagicMock()  # no generate_stream attribute
        del fake_client.generate_stream
        with patch(
            "agents.mock_interview.get_gemini_client",
            AsyncMock(return_value=fake_client),
        ):
            out = await agent._generate_json_streaming(
                "prompt", user_api_key=None, model=None, llm_provider=None,
                on_speak_delta=None,
            )
        assert out == {"speak": "plain"}

    @pytest.mark.asyncio
    async def test_stream_success_and_callback_failure_swallowed(self) -> None:
        agent = MockInterviewAgent()

        class _FakeClient:
            async def generate_stream(self, **kwargs):
                yield '{"speak": "Hel'
                yield 'lo there", "act": "next_question"}'

        deltas: list[str] = []

        async def _on_delta(delta: str) -> None:
            deltas.append(delta)
            raise RuntimeError("callback boom")

        with patch(
            "agents.mock_interview.get_gemini_client",
            AsyncMock(return_value=_FakeClient()),
        ):
            out = await agent._generate_json_streaming(
                "prompt", user_api_key=None, model=None, llm_provider=None,
                on_speak_delta=_on_delta,
            )
        assert out["speak"] == "Hello there"

    @pytest.mark.asyncio
    async def test_empty_stream_falls_back_to_generate_json(self) -> None:
        agent = MockInterviewAgent()
        agent._generate_json = AsyncMock(return_value={"speak": "fallback"})  # type: ignore[method-assign]

        class _EmptyClient:
            async def generate_stream(self, **kwargs):
                if False:
                    yield ""

        with patch(
            "agents.mock_interview.get_gemini_client",
            AsyncMock(return_value=_EmptyClient()),
        ):
            out = await agent._generate_json_streaming(
                "prompt", user_api_key=None, model=None, llm_provider=None,
                on_speak_delta=AsyncMock(),
            )
        assert out == {"speak": "fallback"}
        agent._generate_json.assert_awaited_once()
