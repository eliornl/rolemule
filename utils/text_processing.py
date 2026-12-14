"""
Text Processing Utilities

Provides text processing functions for similarity calculation, skill extraction,
and other text analysis operations used across RoleMule.
"""

from difflib import SequenceMatcher
import re
from typing import Any, Dict, List, Optional

MAX_LENGTH: int = 10000


def clean_text(text: str) -> str:
    """
    Clean and normalize text content for processing.

    Args:
        text: Raw text content to clean

    Returns:
        str: Cleaned and normalized text
    """
    # Input validation
    if not text.strip():
        return ""

    try:
        # Remove extra whitespace
        cleaned: str = re.sub(r"\s+", " ", text)

        # Remove special characters that might interfere with processing
        cleaned: str = re.sub(r"[\r\n\t]+", " ", cleaned)

        # Remove HTML tags if present (improved regex)
        cleaned: str = re.sub(r"<[^<>]*>", "", cleaned)

        # Remove any remaining HTML entities
        cleaned: str = re.sub(r"&[a-zA-Z0-9#]+;", " ", cleaned)

        # Normalize whitespace
        cleaned: str = cleaned.strip()

        return cleaned
    except Exception:
        # Fallback to basic cleaning if regex fails
        return text.strip() if text else ""


def calculate_similarity(text1: str, text2: str) -> float:
    """
    Calculate similarity between two text strings using sequence matching.

    Args:
        text1: First text string
        text2: Second text string

    Returns:
        float: Similarity score between 0.0 and 1.0
    """
    # Handle empty strings
    if not text1.strip() and not text2.strip():
        return 1.0  # Both empty strings are identical
    if not text1.strip() or not text2.strip():
        return 0.0  # One empty, one not

    try:
        # Normalize texts - lowercase and remove extra whitespace
        text1_norm: str = " ".join(text1.lower().split())
        text2_norm: str = " ".join(text2.lower().split())

        # Handle very long texts by truncating for performance
        if len(text1_norm) > MAX_LENGTH:
            text1_norm: str = text1_norm[:MAX_LENGTH]
        if len(text2_norm) > MAX_LENGTH:
            text2_norm: str = text2_norm[:MAX_LENGTH]

        # Use SequenceMatcher for similarity calculation
        similarity: float = SequenceMatcher(None, text1_norm, text2_norm).ratio()

        return similarity
    except Exception:
        # Fallback to basic comparison if SequenceMatcher fails
        return 1.0 if text1.strip().lower() == text2.strip().lower() else 0.0


# =============================================================================
# DEFENSIVE COERCION HELPERS FOR LLM/UPSTREAM JSON
# =============================================================================
#
# Stored workflow/agent JSON is not always well-typed (LLMs emit strings where
# lists were requested, None where strings were requested, dict items inside
# string lists). Prompt formatters use these so malformed shapes degrade to
# text instead of crashing the whole agent before its fallback can run.

_TEXT_KEYS = ("qualification", "requirement", "skill", "name", "text", "description")


def as_dict(value: Any) -> Dict[str, Any]:
    """
    Return value if it is a dict, else an empty dict.

    Args:
        value: Arbitrary upstream JSON value

    Returns:
        The dict itself, or ``{}``
    """
    return value if isinstance(value, dict) else {}


def item_text(item: Any) -> str:
    """
    Coerce a single list item to display text.

    Args:
        item: String, dict (e.g. ``{"qualification": ...}``), number, or None

    Returns:
        Text form of the item (``""`` for None/empty)
    """
    if item is None:
        return ""
    if isinstance(item, str):
        return item.strip()
    if isinstance(item, dict):
        for key in _TEXT_KEYS:
            raw = item.get(key)
            if isinstance(raw, str) and raw.strip():
                return raw.strip()
        return str(item)
    return str(item)


def join_strs(value: Any, limit: Optional[int] = None) -> str:
    """
    Join a value that may be a string or a list of arbitrary items.

    A plain string is returned as-is (never char-split); dict items without
    a text field are skipped.

    Args:
        value: String, list of items, or anything else
        limit: Optional maximum number of items to include

    Returns:
        Comma-joined text (``""`` for non-list/non-string input)
    """
    if isinstance(value, str):
        return value
    if not isinstance(value, list):
        return ""
    parts: List[str] = []
    for item in value:
        if limit is not None and len(parts) >= limit:
            break
        text = item_text(item) if not isinstance(item, dict) else ""
        if isinstance(item, dict):
            for key in _TEXT_KEYS:
                raw = item.get(key)
                if isinstance(raw, str) and raw.strip():
                    text = raw.strip()
                    break
        if text:
            parts.append(text)
    return ", ".join(parts)


def safe_float(value: Any, default: float = 0.0) -> float:
    """
    Coerce a value to float, falling back to default.

    Args:
        value: Arbitrary upstream JSON value
        default: Returned when coercion fails (including bool/None)

    Returns:
        Float value or default
    """
    if isinstance(value, bool) or value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# Conservative job-posting boilerplate markers (whole-line, anchored).
# Deliberately narrow: only lines that are never substantive posting content.
_BOILERPLATE_LINE_PATTERNS = (
    re.compile(r"^(we use cookies|this (website|site) uses cookies|accept all cookies|cookie preferences|manage cookies)\b", re.I),
    re.compile(r"^(privacy policy|terms of (use|service)|all rights reserved)\s*\.?\s*$", re.I),
    re.compile(r"^copyright\s*(©|\(c\)|&copy;|©)", re.I),
    re.compile(r"^(sign in|log in|create (an )?account|join now)\s*\.?\s*$", re.I),
    re.compile(r"^(subscribe|follow us|share this job|get job alerts?|create job alerts?)\b", re.I),
)

_REPEATED_LINE_MIN_OCCURRENCES = 4
_REPEATED_LINE_MAX_CHARS = 80


def strip_job_boilerplate(text: str) -> str:
    """
    Remove obvious page boilerplate from a raw job posting before analysis.

    Conservative by design: drops only whole lines that match nav/footer/
    cookie markers, plus short lines repeated at least
    ``_REPEATED_LINE_MIN_OCCURRENCES`` times (site navigation repeats).
    Substantive lines are never reordered or truncated here; blank-line
    runs are collapsed. Applied to the raw text before ``clean_text``
    flattens whitespace.

    Args:
        text: Raw posting text (may be empty)

    Returns:
        Text with boilerplate lines removed
    """
    if not text:
        return text

    lines = text.splitlines()
    counts: Dict[str, int] = {}
    for line in lines:
        stripped = line.strip().lower()
        if stripped:
            counts[stripped] = counts.get(stripped, 0) + 1

    kept: List[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped:
            lowered = stripped.lower()
            if any(pattern.match(lowered) for pattern in _BOILERPLATE_LINE_PATTERNS):
                continue
            if (
                len(stripped) <= _REPEATED_LINE_MAX_CHARS
                and counts.get(lowered, 0) >= _REPEATED_LINE_MIN_OCCURRENCES
            ):
                continue
        kept.append(line)

    collapsed = re.sub(r"\n{4,}", "\n\n\n", "\n".join(kept))
    return collapsed.strip()


def text_or(value: Any, default: str = "") -> str:
    """
    Coerce a scalar to text, using default for None/empty.

    Args:
        value: Arbitrary upstream JSON value
        default: Returned for None or empty-string values

    Returns:
        String form of value, or default
    """
    if value is None or value == "":
        return default
    return str(value)
