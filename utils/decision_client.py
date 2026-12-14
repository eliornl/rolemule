"""Self-hosted decision-model client (Jev-compatible ``/v1/systemone``).

One small advisory client for models like Kev that answer typed
``choice`` / ``score`` / ``noul`` questions with probabilities instead of
generated text. Design rules, deliberately boring:

- **Off by default.** ``DECISION_MODEL_MODE=off`` (or no base URL) means
  zero network calls and zero behavior change.
- **Never raises.** Every failure (disabled, bad input, timeout, HTTP or
  shape errors) returns ``None``; callers fall back to their existing path.
- **No retries.** A retry doubles worst-case latency; the caller's LLM
  fallback is already the retry path.
- **No silent truncation.** Over-long state returns ``None`` instead of
  being cut, so a decision is never made on a partial document.
- **Nothing sensitive logged.** State, questions and response bodies are
  never logged — only model name, question ids, status and latency.

The endpoint is operator-hosted (e.g. Kev on ``127.0.0.1``); state text
may contain user job/profile content, so keep the endpoint internal.
"""

from __future__ import annotations

import logging
from time import perf_counter
from typing import Any, Dict, Optional, Tuple

import httpx

from config.settings import get_settings
from utils.logging_config import sanitize_log_value

logger = logging.getLogger(__name__)

# =============================================================================
# CONSTANTS AND CONFIGURATION
# =============================================================================

VALID_DECISION_MODES: frozenset[str] = frozenset({"off", "shadow", "active"})
DEFAULT_DECISION_TIMEOUT_SECONDS: float = 5.0
DEFAULT_DECISION_MIN_CONFIDENCE: float = 0.75
# ~3k tokens. Kev-4B is validated to 8k tokens; staying well under keeps
# accuracy in the range the model was trained/evaluated on.
MAX_DECISION_STATE_CHARS: int = 12_000
_VALID_QUESTION_TYPES: frozenset[str] = frozenset({"choice", "score", "noul"})


# =============================================================================
# CONFIG ACCESS (never raises — advisory path must not break callers)
# =============================================================================


def decision_model_mode() -> str:
    """Return the configured decision mode (``off`` on any config problem)."""
    try:
        mode = str(getattr(get_settings(), "decision_model_mode", "off") or "off")
    except Exception:
        logger.warning(
            "Decision model settings unavailable; treating as off", exc_info=True
        )
        return "off"
    normalized = mode.strip().lower()
    return normalized if normalized in VALID_DECISION_MODES else "off"


def decision_min_confidence() -> float:
    """Return the active-mode confidence floor (default 0.75, clamped 0..1)."""
    try:
        value = float(getattr(get_settings(), "decision_model_min_confidence", 0.75))
    except Exception:
        logger.warning(
            "Decision confidence setting invalid; using default", exc_info=True
        )
        return DEFAULT_DECISION_MIN_CONFIDENCE
    return min(1.0, max(0.0, value))


def _timeout_seconds() -> float:
    """Return the per-call timeout, falling back to the default when invalid."""
    try:
        value = float(getattr(get_settings(), "decision_model_timeout_seconds", 5.0))
    except Exception:
        logger.warning("Decision timeout setting invalid; using default", exc_info=True)
        return DEFAULT_DECISION_TIMEOUT_SECONDS
    if value <= 0:
        return DEFAULT_DECISION_TIMEOUT_SECONDS
    return min(value, 30.0)


# =============================================================================
# CALL
# =============================================================================


def _valid_questions(questions: Any) -> bool:
    """True when ``questions`` is a non-empty {id: {type, ...}} mapping."""
    if not isinstance(questions, dict) or not questions:
        return False
    for qid, question in questions.items():
        if not isinstance(qid, str) or not qid:
            return False
        if not isinstance(question, dict):
            return False
        if question.get("type") not in _VALID_QUESTION_TYPES:
            return False
    return True


def _valid_answers(payload: Any) -> Optional[Dict[str, Any]]:
    """Extract the answers mapping from a response payload, or ``None``."""
    if not isinstance(payload, dict):
        return None
    answers = payload.get("answers")
    if not isinstance(answers, dict) or not answers:
        return None
    valid = {
        qid: answer
        for qid, answer in answers.items()
        if isinstance(qid, str) and qid and isinstance(answer, dict)
    }
    return valid or None


async def decide(
    state: str,
    questions: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Ask typed questions about ``state``; return answers or ``None``.

    Args:
        state: Text to evaluate (kept under ``MAX_DECISION_STATE_CHARS``).
        questions: ``{question_id: {"type": "choice"|"score"|"noul", ...}}``
            in the Jev/Kev ``/v1/systemone`` shape.

    Returns:
        The ``answers`` mapping from the response, or ``None`` when the
        decision model is off/unconfigured or the call fails in any way.
        This function never raises.
    """
    if decision_model_mode() == "off":
        return None
    if not isinstance(state, str) or not state.strip():
        return None
    if len(state) > MAX_DECISION_STATE_CHARS:
        logger.debug(
            "Decision state too long (chars=%d); skipping decision model",
            len(state),
        )
        return None
    if not _valid_questions(questions):
        logger.debug("Decision questions malformed; skipping decision model")
        return None

    try:
        settings = get_settings()
        base_url = str(getattr(settings, "decision_model_base_url", "") or "").strip()
        if not base_url:
            return None
        model = (
            str(getattr(settings, "decision_model_name", "") or "").strip()
            or "kev-latest"
        )
        api_key = str(getattr(settings, "decision_model_api_key", "") or "").strip()
    except Exception:
        logger.warning("Decision model settings unavailable; skipping", exc_info=True)
        return None

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload = {"state": state, "model": model, "questions": questions}
    url = f"{base_url.rstrip('/')}/v1/systemone"
    timeout = _timeout_seconds()

    started = perf_counter()
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=min(2.0, timeout))
        ) as client:
            response = await client.post(url, json=payload, headers=headers)
    except Exception:
        logger.warning(
            "Decision model call failed model=%s questions=%s",
            sanitize_log_value(model),
            sanitize_log_value(",".join(sorted(questions))),
            exc_info=True,
        )
        return None

    if response.status_code != 200:
        logger.warning(
            "Decision model HTTP %d model=%s questions=%s",
            response.status_code,
            sanitize_log_value(model),
            sanitize_log_value(",".join(sorted(questions))),
        )
        return None

    try:
        answers = _valid_answers(response.json())
    except Exception:
        logger.warning(
            "Decision model returned non-JSON model=%s",
            sanitize_log_value(model),
            exc_info=True,
        )
        return None
    if answers is None:
        logger.warning(
            "Decision model returned no usable answers model=%s",
            sanitize_log_value(model),
        )
        return None

    logger.debug(
        "Decision model ok model=%s questions=%s latency_ms=%.0f",
        sanitize_log_value(model),
        sanitize_log_value(",".join(sorted(questions))),
        (perf_counter() - started) * 1000,
    )
    return answers


# =============================================================================
# ANSWER ACCESSORS (pure validation helpers for callers)
# =============================================================================


def _probability(value: Any) -> Optional[float]:
    """Return ``value`` as a float in [0, 1], or ``None`` when invalid."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    probability = float(value)
    return probability if 0.0 <= probability <= 1.0 else None


def get_choice(
    answers: Dict[str, Any], question_id: str
) -> Optional[Tuple[str, float]]:
    """Return ``(choice, confidence)`` for a choice answer, or ``None``.

    Args:
        answers: Answers mapping returned by :func:`decide`.
        question_id: The question id to read.

    Returns:
        Tuple when the choice is a non-empty string and confidence is a
        valid probability; otherwise ``None``.
    """
    answer = answers.get(question_id)
    if not isinstance(answer, dict):
        return None
    choice = answer.get("choice")
    confidence = _probability(answer.get("confidence"))
    if not isinstance(choice, str) or not choice.strip() or confidence is None:
        return None
    return choice.strip(), confidence


def get_noul(answers: Dict[str, Any], question_id: str) -> Optional[float]:
    """Return the yes-probability for a noul answer, or ``None`` when invalid.

    Args:
        answers: Answers mapping returned by :func:`decide`.
        question_id: The question id to read.

    Returns:
        Probability in [0, 1], or ``None``.
    """
    answer = answers.get(question_id)
    if not isinstance(answer, dict):
        return None
    return _probability(answer.get("noul"))


def get_score(
    answers: Dict[str, Any], question_id: str
) -> Optional[Tuple[float, float]]:
    """Return ``(level_index_score, confidence)`` for a score answer.

    SystemOne score answers carry a probability-weighted level index
    (0-based over the question's ``criteria`` levels) and a confidence
    in [0, 1]. Callers map the index onto their own scale and must
    validate it against the number of levels they sent.

    Returns:
        Tuple of (score, confidence), or ``None`` when invalid.
    """
    answer = answers.get(question_id)
    if not isinstance(answer, dict):
        return None
    raw = answer.get("score")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    score = float(raw)
    if not (0.0 <= score == score and score != float("inf")):
        return None
    confidence = _probability(answer.get("confidence"))
    if confidence is None:
        return None
    return score, confidence
