"""Decision-model pilot in HiringManagerAgent.evaluate (off/shadow/active).

The pilot asks the self-hosted decision model for a 1-10 CV-fit score
after the LLM evaluation: shadow only logs agreement, active replaces
the LLM score only at/above the confidence floor.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agents.hiring_manager import HiringManagerAgent


def _agent_with_llm_score(score: float = 5.0):
    client = MagicMock()
    client.generate = AsyncMock(
        return_value={
            "response": json.dumps(
                {
                    "score": score,
                    "strengths": ["Python"],
                    "gaps": ["Kubernetes"],
                    "action_items": ["Add K8s bullet"],
                    "reasoning": "Partial match.",
                }
            ),
            "filtered": False,
        }
    )
    return HiringManagerAgent(), client


async def _evaluate(agent, client):
    with patch(
        "agents.hiring_manager.get_gemini_client",
        AsyncMock(return_value=client),
    ):
        return await agent.evaluate(
            cv_text="Python developer CV",
            job_description="Backend role requiring Python and Kubernetes",
            job_analysis={"required_skills": ["Python"]},
            iteration=0,
        )


@pytest.mark.asyncio
async def test_decision_off_never_calls_decide() -> None:
    agent, client = _agent_with_llm_score()
    with (
        patch("utils.decision_client.decision_model_mode", return_value="off"),
        patch("utils.decision_client.decide", AsyncMock()) as mock_decide,
    ):
        evaluation = await _evaluate(agent, client)
    mock_decide.assert_not_called()
    assert evaluation.score == 5.0
    assert evaluation.decision_score_used is False


@pytest.mark.asyncio
async def test_decision_shadow_keeps_llm_score() -> None:
    agent, client = _agent_with_llm_score()
    decide = AsyncMock(
        return_value={"cv_fit_score": {"score": 7.4, "confidence": 0.9}}
    )
    with (
        patch("utils.decision_client.decision_model_mode", return_value="shadow"),
        patch("utils.decision_client.decide", decide),
    ):
        evaluation = await _evaluate(agent, client)
    decide.assert_awaited_once()
    assert evaluation.score == 5.0
    assert evaluation.decision_score_used is False


@pytest.mark.asyncio
async def test_decision_active_replaces_score_at_confidence_floor() -> None:
    agent, client = _agent_with_llm_score()
    decide = AsyncMock(
        return_value={"cv_fit_score": {"score": 7.4, "confidence": 0.9}}
    )
    with (
        patch("utils.decision_client.decision_model_mode", return_value="active"),
        patch("utils.decision_client.decision_min_confidence", return_value=0.75),
        patch("utils.decision_client.decide", decide),
    ):
        evaluation = await _evaluate(agent, client)
    # Weighted index 7.4 over 10 levels maps to score 8.4 on the 1-10 scale.
    assert evaluation.score == 8.4
    assert evaluation.decision_score_used is True
    assert evaluation.to_dict()["decision_score_used"] is True
    # LLM strengths/gaps are kept; only the score is replaced.
    assert evaluation.strengths == ["Python"]


@pytest.mark.asyncio
async def test_decision_active_below_floor_keeps_llm_score() -> None:
    agent, client = _agent_with_llm_score()
    decide = AsyncMock(
        return_value={"cv_fit_score": {"score": 7.4, "confidence": 0.3}}
    )
    with (
        patch("utils.decision_client.decision_model_mode", return_value="active"),
        patch("utils.decision_client.decision_min_confidence", return_value=0.75),
        patch("utils.decision_client.decide", decide),
    ):
        evaluation = await _evaluate(agent, client)
    assert evaluation.score == 5.0
    assert evaluation.decision_score_used is False


def test_evaluation_to_dict_parse_error_flag() -> None:
    from agents.hiring_manager import HiringManagerEvaluation

    ev = HiringManagerEvaluation(
        score=5.0,
        strengths=[],
        gaps=[],
        action_items=[],
        reasoning="",
        parse_error=True,
    )
    assert ev.to_dict()["parse_error"] is True
    assert "decision_score_used" not in ev.to_dict()


@pytest.mark.asyncio
async def test_decision_raises_keeps_llm_score() -> None:
    agent, client = _agent_with_llm_score()
    with (
        patch("utils.decision_client.decision_model_mode", return_value="active"),
        patch(
            "utils.decision_client.decide",
            AsyncMock(side_effect=RuntimeError("kev down")),
        ),
    ):
        evaluation = await _evaluate(agent, client)
    assert evaluation.score == 5.0
    assert evaluation.decision_score_used is False


@pytest.mark.asyncio
async def test_decision_missing_score_key_keeps_llm_score() -> None:
    agent, client = _agent_with_llm_score()
    decide = AsyncMock(return_value={"other": {"score": 1.0, "confidence": 0.9}})
    with (
        patch("utils.decision_client.decision_model_mode", return_value="active"),
        patch("utils.decision_client.decide", decide),
    ):
        evaluation = await _evaluate(agent, client)
    assert evaluation.score == 5.0
    assert evaluation.decision_score_used is False


@pytest.mark.asyncio
async def test_decision_index_out_of_range_keeps_llm_score() -> None:
    agent, client = _agent_with_llm_score()
    decide = AsyncMock(
        return_value={"cv_fit_score": {"score": 9.5, "confidence": 0.99}}
    )
    with (
        patch("utils.decision_client.decision_model_mode", return_value="active"),
        patch("utils.decision_client.decide", decide),
    ):
        evaluation = await _evaluate(agent, client)
    assert evaluation.score == 5.0
    assert evaluation.decision_score_used is False


@pytest.mark.asyncio
async def test_decision_unavailable_keeps_llm_score() -> None:
    agent, client = _agent_with_llm_score()
    with (
        patch("utils.decision_client.decision_model_mode", return_value="active"),
        patch("utils.decision_client.decide", AsyncMock(return_value=None)),
    ):
        evaluation = await _evaluate(agent, client)
    assert evaluation.score == 5.0
    assert evaluation.decision_score_used is False
