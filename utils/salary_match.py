"""
Deterministic salary-range parsing and candidate-vs-offer fit.

Salary fit is arithmetic, not judgement: whether an offer range overlaps a
candidate's desired range can be computed exactly once both sides are parsed
to numbers. This module owns that parsing (dict ranges from structured
profile/job data, plus free-text strings like ``"$120k-$150k"``) and the
overlap assessment bands used by profile matching. Returns ``None`` when a
side cannot be parsed — callers then leave the decision to the LLM.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional, Tuple

_NUMBER_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*([kKmM])?")


def parse_salary_value(value: Any) -> Optional[float]:
    """
    Parse a single salary amount to a float (annualized).

    Args:
        value: Number, or string like ``"$120,000"``, ``"120k"``, ``"85/hr"``

    Returns:
        Dollar amount (hourly/monthly figures annualized), or None
    """
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str):
        return None
    match = _NUMBER_RE.search(value)
    if not match:
        return None
    # The regex only matches well-formed numbers, so float() cannot fail here.
    amount = float(match.group(1).replace(",", ""))
    suffix = (match.group(2) or "").lower()
    if suffix == "k":
        amount *= 1_000
    elif suffix == "m":
        amount *= 1_000_000
    lowered = value.lower()
    if "/hr" in lowered or "per hour" in lowered or "hourly" in lowered:
        amount *= 2080
    elif "/mo" in lowered or "per month" in lowered or "monthly" in lowered:
        amount *= 12
    return amount


def parse_salary_range(value: Any) -> Optional[Tuple[float, float]]:
    """
    Parse a salary range to ``(min, max)`` floats (annualized).

    Args:
        value: Dict with min/max-style keys, a numeric/string single amount,
            or a free-text range string like ``"$120k - $150k"``

    Returns:
        ``(min, max)`` tuple (single amounts duplicated), or None
    """
    if isinstance(value, dict):
        low = _first_present(value, ("min", "minimum", "low", "from"))
        high = _first_present(value, ("max", "maximum", "high", "to"))
        parsed_low = parse_salary_value(low)
        parsed_high = parse_salary_value(high)
        if parsed_low is None and parsed_high is None:
            return None
        if parsed_low is None:
            return (parsed_high, parsed_high)
        if parsed_high is None:
            return (parsed_low, parsed_low)
        return (min(parsed_low, parsed_high), max(parsed_low, parsed_high))
    if isinstance(value, str):
        numbers = []
        for match in _NUMBER_RE.finditer(value):
            parsed = parse_salary_value(match.group(0) + _suffix_context(value, match))
            if parsed is not None:
                numbers.append(parsed)
            if len(numbers) >= 2:
                break
        if not numbers:
            return None
        if len(numbers) == 1:
            return (numbers[0], numbers[0])
        return (min(numbers), max(numbers))
    single = parse_salary_value(value)
    return (single, single) if single is not None else None


def _suffix_context(text: str, match: re.Match) -> str:
    """Return the hourly/monthly suffix following a number match, if any."""
    tail = text[match.end() : match.end() + 12].lower()
    for marker in ("/hr", "per hour", "hourly", "/mo", "per month", "monthly"):
        if tail.startswith(marker) or marker in tail:
            return " " + marker
    return ""


def _first_present(mapping: Dict[str, Any], keys: Tuple[str, ...]) -> Any:
    for key in keys:
        if mapping.get(key) is not None:
            return mapping.get(key)
    return None


def salary_fit(
    desired: Any, offer: Any
) -> Optional[Dict[str, Any]]:
    """
    Assess an offer range against a desired range (both unparsed inputs).

    Args:
        desired: Candidate desired salary (dict range or string/number)
        offer: Job offered salary (dict range or string/number)

    Returns:
        Dict with ``assessment`` (WITHIN_RANGE/ABOVE_RANGE/BELOW_RANGE),
        ``score`` (0.0-1.0 rubric band), ``reason``, and annualized
        ``desired_range``/``offer_range`` tuples — or None when either side
        cannot be parsed.
    """
    desired_range = parse_salary_range(desired)
    offer_range = parse_salary_range(offer)
    if desired_range is None or offer_range is None:
        return None
    d_min, d_max = desired_range
    o_min, o_max = offer_range

    def _result(assessment: str, score: float, reason: str) -> Dict[str, Any]:
        return {
            "assessment": assessment,
            "score": score,
            "reason": reason,
            "desired_range": desired_range,
            "offer_range": offer_range,
        }

    if o_min > d_max:
        return _result(
            "ABOVE_RANGE", 0.9, "Offer range is entirely above the desired range."
        )
    if o_max < d_min:
        gap_ratio = (d_min - o_max) / d_min if d_min > 0 else 1.0
        if gap_ratio <= 0.10:
            return _result(
                "BELOW_RANGE",
                0.5,
                "Offer is just below the desired range (within 10%).",
            )
        return _result(
            "BELOW_RANGE",
            0.35,
            "Offer maximum is more than 10% below the desired minimum.",
        )
    offer_mid = (o_min + o_max) / 2
    if d_min <= offer_mid <= d_max:
        return _result(
            "WITHIN_RANGE", 0.9, "Offer midpoint is within the desired range."
        )
    return _result(
        "WITHIN_RANGE", 0.7, "Offer range overlaps the desired range."
    )
