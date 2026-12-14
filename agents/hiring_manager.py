"""
AI Hiring Manager agent for evaluating CV fit against a job description.

Standalone agent used by the CV optimization loop. NOT part of the main
LangGraph workflow. Uses chain-of-thought scoring to produce a structured
evaluation with a numeric score, strengths, gaps, and action items.
"""

import logging
import math
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from utils.llm import get_gemini_client  # noqa: F401  # test-patch alias
from utils.llm_parsing import parse_json_from_llm_response
from utils.logging_config import get_structured_logger, sanitize_log_value

logger = logging.getLogger(__name__)
structured_logger = get_structured_logger(__name__)

# =============================================================================
# CONSTANTS AND CONFIGURATION
# =============================================================================

LLM_TEMPERATURE: float = 0.1
LLM_MAX_TOKENS = 2048  # Per-agent output cap (prompt-bounded output, >=3x headroom)

SYSTEM_CONTEXT: str = """You are a senior hiring manager with 20+ years of experience across technology, finance, and consulting. You evaluate candidates rigorously and fairly.

## YOUR ROLE
You evaluate a candidate's CV against a specific job description. Your goal is to produce an honest, structured assessment that identifies both strengths and gaps.

## SCORING PRINCIPLES
- Score is 0.0–10.0 (one decimal place)
- 0.0–4.9: Significant gaps — would not advance to interview
- 5.0–6.9: Partial match — might advance with reservations
- 7.0–8.4: Good match — strong interview candidate
- 8.5–10.0: Excellent match — priority candidate
- Score based on substance, not presentation style
- Never inflate scores — a 9.0+ requires near-perfect alignment

## EVALUATION METHODOLOGY
Step 1: Extract the top 5–7 requirements from the job description (must-have skills, experience level, domain knowledge)
Step 2: Score each requirement: fully met (1.0), partially met (0.5), not met (0.0)
Step 3: Weight required qualifications 2x over preferred qualifications
Step 4: Aggregate into a 0–10 score
Step 5: Identify 3–5 specific strengths and 3–5 specific gaps
Step 6: Provide concrete, actionable improvement items (what could be rephrased/reordered, not fabricated)

## CONSTRAINTS
- Only evaluate what is written in the CV — do not assume unlisted experience
- Action items must only suggest rephrasing, reordering, or emphasizing existing content
- Never suggest fabricating experience, degrees, skills, or metrics
- Never suggest changing employment dates or inventing numbers to improve the score
- Be specific: "Quantify the impact of the migration project in the 2022 role" is better than "Add metrics" — but only when the CV already mentions that project
"""

EVALUATION_PROMPT_TEMPLATE: str = """# CV Evaluation — Iteration {iteration}

## JOB DESCRIPTION
{job_description}

## KEY REQUIREMENTS EXTRACTED FROM JOB ANALYSIS
{requirements_summary}

## CANDIDATE CV
{cv_text}

{previous_context}

## YOUR TASK
Evaluate this CV against the job description using the chain-of-thought methodology described in your instructions.

Respond with a JSON object in this exact format:
{{
  "requirement_scores": [
    {{"requirement": "...", "status": "fully_met|partially_met|not_met", "evidence": "...", "weight": "required|preferred"}}
  ],
  "score": <float 0.0-10.0>,
  "strengths": ["<specific strength 1>", "<specific strength 2>", "<specific strength 3>"],
  "gaps": ["<specific gap 1>", "<specific gap 2>", "<specific gap 3>"],
  "action_items": ["<specific actionable item 1>", "<specific actionable item 2>", "<specific actionable item 3>"],
  "reasoning": "<2-3 sentence summary of the overall assessment>"
}}

Return only the JSON object, no other text.
"""


# =============================================================================
# DATA CLASSES
# =============================================================================


@dataclass
class HiringManagerEvaluation:
    """Structured evaluation output from the HiringManagerAgent."""

    score: float
    strengths: List[str]
    gaps: List[str]
    action_items: List[str]
    reasoning: str
    requirement_scores: List[Dict[str, Any]] = field(default_factory=list)
    parse_error: bool = False
    # True when the score was replaced by the self-hosted decision model
    # in active mode (see _decision_cv_score).
    decision_score_used: bool = False

    def to_dict(self) -> Dict[str, Any]:
        """Serialize to a plain dict for JSON storage."""
        data: Dict[str, Any] = {
            "score": self.score,
            "strengths": self.strengths,
            "gaps": self.gaps,
            "action_items": self.action_items,
            "reasoning": self.reasoning,
            "requirement_scores": self.requirement_scores,
        }
        if self.parse_error:
            data["parse_error"] = True
        if self.decision_score_used:
            data["decision_score_used"] = True
        return data


# =============================================================================
# AGENT
# =============================================================================


class HiringManagerAgent:
    """
    Evaluates a CV against a job description using chain-of-thought scoring.

    Standalone agent — not part of the main LangGraph workflow.
    Always requires a BYOK user API key.
    """

    def __init__(self) -> None:
        self.gemini_client = None

    async def evaluate(
        self,
        cv_text: str,
        job_description: str,
        job_analysis: Dict[str, Any],
        iteration: int,
        previous_score: Optional[float] = None,
        user_api_key: Optional[str] = None,
        model: Optional[str] = None,
        llm_provider: Optional[str] = None,
    ) -> HiringManagerEvaluation:
        """
        Score a CV against the job description and return structured feedback.

        Args:
            cv_text: Current CV content as plain text or markdown
            job_description: Full job description text
            job_analysis: Structured job analysis from the main workflow (used to extract requirements)
            iteration: Current loop iteration number (0-indexed)
            previous_score: Score from the previous iteration, if any
            user_api_key: BYOK Gemini API key
            model: Optional BYOK preferred Gemini model from Settings
            llm_provider: Active provider name for generate() routing

        Returns:
            HiringManagerEvaluation with score, strengths, gaps, and action items

        Raises:
            Exception: On LLM failure after retries
        """
        self.gemini_client = await get_gemini_client()

        requirements_summary = self._format_requirements(job_analysis)
        previous_context = self._format_previous_context(previous_score)

        prompt = EVALUATION_PROMPT_TEMPLATE.format(
            iteration=iteration,
            job_description=job_description[:8000],
            requirements_summary=requirements_summary,
            cv_text=cv_text[:10000],
            previous_context=previous_context,
        )

        structured_logger.log_agent_start("hiring_manager", None)
        start_time = time.monotonic()

        response = await self.gemini_client.generate(
            prompt=prompt,
            system=SYSTEM_CONTEXT,
            temperature=LLM_TEMPERATURE,
            max_tokens=LLM_MAX_TOKENS,
            user_api_key=user_api_key,
            model=model,
            provider=llm_provider,
            tier="lite",
            json_mode=True,
            validate=lambda text: bool(parse_json_from_llm_response(text)),
        )

        duration_ms = (time.monotonic() - start_time) * 1000

        if response.get("filtered"):
            logger.warning('HiringManagerAgent: content filtered at iteration %d', iteration)
            # parse_error=True reuses the loop's stop-on-unparseable path:
            # a fabricated neutral score must never drive revisions.
            return self._fallback_evaluation(iteration, parse_error=True)

        parsed = parse_json_from_llm_response(response.get("response", ""))
        if not parsed:
            logger.warning('HiringManagerAgent: JSON parse failed at iteration %d, using fallback', iteration)
            return self._fallback_evaluation(iteration, parse_error=True)

        evaluation = self._build_evaluation(parsed)

        # Decision-model pilot (off by default): shadow logs agreement with
        # the LLM score; active replaces the score only at/above the
        # configured confidence floor. Strengths/gaps stay the LLM's.
        decision = await self._decision_cv_score(
            cv_text, job_description, requirements_summary
        )
        if decision is not None:
            decision_score, decision_confidence = decision
            from utils.decision_client import (
                decision_min_confidence,
                decision_model_mode,
            )

            if decision_model_mode() == "active" and (
                decision_confidence >= decision_min_confidence()
            ):
                logger.info(
                    'Decision model CV score accepted: decision=%s llm=%s conf=%s iteration=%d',
                    sanitize_log_value(decision_score),
                    sanitize_log_value(evaluation.score),
                    sanitize_log_value(decision_confidence),
                    iteration,
                )
                evaluation.score = round(
                    max(0.0, min(10.0, decision_score)), 1
                )
                evaluation.decision_score_used = True
            else:
                logger.info(
                    "Decision shadow cv_score decision=%s llm=%s diff=%s conf=%s iteration=%d",
                    sanitize_log_value(decision_score),
                    sanitize_log_value(evaluation.score),
                    sanitize_log_value(round(abs(decision_score - evaluation.score), 2)),
                    sanitize_log_value(decision_confidence),
                    iteration,
                )

        structured_logger.log_agent_complete("hiring_manager", None, duration_ms)
        return evaluation

    async def _decision_cv_score(
        self, cv_text: str, job_description: str, requirements_summary: str
    ) -> Optional[tuple[float, float]]:
        """Ask the self-hosted decision model for a 1–10 CV-fit score.

        Returns ``(score_1_to_10, confidence)`` or ``None`` (mode off, or
        any failure — the LLM evaluation stands). Criteria are the 10
        integer levels; SystemOne returns a weighted level index in
        [0, 9], mapped here to [1, 10]. State is excerpt-bounded to fit
        the client's no-truncation guard (over-limit returns None).
        """
        from utils.decision_client import decide, decision_model_mode, get_score

        if decision_model_mode() == "off":
            return None
        state = (
            f"JOB DESCRIPTION\n{job_description[:3500]}\n\n"
            f"REQUIREMENTS\n{requirements_summary[:2000]}\n\n"
            f"CANDIDATE CV\n{cv_text[:5500]}"
        )
        criteria = [
            f"{level} - " + label
            for level, label in [
                (1, "misses most requirements"),
                (2, "major gaps"),
                (3, "below the bar"),
                (4, "partial match with significant gaps"),
                (5, "borderline partial match"),
                (6, "partial match, some requirements met"),
                (7, "good match"),
                (8, "strong match"),
                (9, "very strong match"),
                (10, "exceptional, near-perfect match"),
            ]
        ]
        try:
            answers = await decide(
                state,
                {
                    "cv_fit_score": {
                        "type": "score",
                        "instructions": (
                            "Rate how well this CV matches the job "
                            "requirements overall."
                        ),
                        "criteria": criteria,
                    }
                },
            )
        except Exception as e:
            logger.warning(
                "Decision-model scoring failed; LLM evaluation stands: %s",
                sanitize_log_value(str(e)),
                exc_info=True,
            )
            return None
        if not answers:
            return None
        picked = get_score(answers, "cv_fit_score")
        if picked is None:
            return None
        index, confidence = picked
        if not (0.0 <= index <= 9.0):
            return None
        return index + 1.0, confidence

    def _format_requirements(self, job_analysis: Dict[str, Any]) -> str:
        """Extract a human-readable requirements summary from job_analysis."""
        def _as_list(value: Any) -> List[Any]:
            if isinstance(value, list):
                return value
            return [value] if value else []

        required = _as_list(job_analysis.get("required_qualifications"))
        preferred = _as_list(job_analysis.get("preferred_qualifications"))
        required_skills = _as_list(job_analysis.get("required_skills"))

        lines: List[str] = []
        if required_skills:
            lines.append(
                "Required Skills: " + ", ".join(str(s) for s in required_skills[:10] if s)
            )
        for q in required[:5]:
            lines.append(f"REQUIRED: {q}")
        for q in preferred[:5]:
            lines.append(f"PREFERRED: {q}")
        return "\n".join(lines) if lines else "See job description above."

    def _format_previous_context(self, previous_score: Optional[float]) -> str:
        """Add context about the previous score when applicable."""
        if previous_score is None:
            return ""
        return (
            f"## CONTEXT\nPrevious iteration score: {previous_score:.1f}/10. "
            "Revisions have been made. Re-evaluate the updated CV from scratch."
        )

    def _build_evaluation(self, parsed: Dict[str, Any]) -> HiringManagerEvaluation:
        """Validate and build a HiringManagerEvaluation from parsed JSON."""
        raw_score = parsed.get("score", 5.0)
        score_defaulted = False
        try:
            # bool is an int subclass (True -> 1.0); NaN survives clamping
            # and breaks every comparison in the orchestrator. Both -> neutral.
            if isinstance(raw_score, bool):
                raise ValueError("boolean score")
            score = float(raw_score)
            if math.isnan(score):
                raise ValueError("NaN score")
            score = max(0.0, min(10.0, score))
            score = round(score, 1)
        except (TypeError, ValueError):
            score = 5.0
            score_defaulted = True

        strengths = self._extract_list(parsed, "strengths", 3, 5)
        gaps = self._extract_list(parsed, "gaps", 3, 5)
        action_items = self._extract_list(parsed, "action_items", 1, 10)
        reasoning = str(parsed.get("reasoning", ""))[:500]
        requirement_scores = parsed.get("requirement_scores") or []
        if not isinstance(requirement_scores, list):
            requirement_scores = []
        requirement_scores = [
            item for item in requirement_scores[:10] if isinstance(item, dict)
        ]

        return HiringManagerEvaluation(
            score=score,
            strengths=strengths,
            gaps=gaps,
            action_items=action_items,
            reasoning=reasoning,
            requirement_scores=requirement_scores,
            # A defaulted score is a parse failure for loop purposes: the
            # orchestrator stops instead of revising against a fake 5.0.
            parse_error=score_defaulted,
        )

    def _extract_list(
        self, parsed: Dict[str, Any], key: str, min_items: int, max_items: int
    ) -> List[str]:
        """Safely extract a string list from parsed JSON."""
        raw = parsed.get(key) or []
        if not isinstance(raw, list):
            return [f"Unable to parse {key}"]
        items = [str(item).strip() for item in raw if item and str(item).strip()]
        if not items:
            return [f"No {key} identified"]
        return items[:max_items]

    def _fallback_evaluation(
        self, iteration: int, *, parse_error: bool = False
    ) -> HiringManagerEvaluation:
        """Return a safe default evaluation when LLM output cannot be parsed."""
        return HiringManagerEvaluation(
            score=5.0,
            strengths=["Unable to evaluate — content filtering or parse error"],
            gaps=["Unable to evaluate — content filtering or parse error"],
            action_items=["Retry optimization or review CV content"],
            reasoning=f"Evaluation failed at iteration {iteration}; using neutral score.",
            parse_error=parse_error,
        )
