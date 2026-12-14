"""Tests for utils/text_processing.py."""

from unittest.mock import patch

from utils.text_processing import MAX_LENGTH, calculate_similarity, clean_text, strip_job_boilerplate


def test_clean_text_empty() -> None:
    assert clean_text("   ") == ""


def test_clean_text_strips_html_and_normalizes() -> None:
    raw = "  Hello   <b>world</b>  \n\n  foo  "
    out = clean_text(raw)
    assert "<b>" not in out
    assert "Hello" in out
    assert "world" in out


def test_clean_text_html_entities() -> None:
    assert "&nbsp;" not in clean_text("Price &amp; value")


def test_calculate_similarity_both_empty() -> None:
    assert calculate_similarity("  ", " ") == 1.0


def test_calculate_similarity_one_empty() -> None:
    assert calculate_similarity("hello", "") == 0.0
    assert calculate_similarity("", "world") == 0.0


def test_calculate_similarity_identical() -> None:
    assert calculate_similarity("Hello World", "hello   world") == 1.0


def test_calculate_similarity_different() -> None:
    score = calculate_similarity("abc", "xyz")
    assert 0.0 <= score < 1.0


def test_calculate_similarity_truncates_long_text() -> None:
    a = "a" * (MAX_LENGTH + 100)
    b = "a" * (MAX_LENGTH + 100)
    assert calculate_similarity(a, b) == 1.0


def test_clean_text_regex_failure_fallback() -> None:
    with patch("utils.text_processing.re.sub", side_effect=RuntimeError("regex fail")):
        assert clean_text("  hello world  ") == "hello world"


def test_calculate_similarity_matcher_failure_fallback() -> None:
    with patch("utils.text_processing.SequenceMatcher", side_effect=RuntimeError("fail")):
        assert calculate_similarity("Hello", "hello") == 1.0
        assert calculate_similarity("abc", "xyz") == 0.0


def test_strip_job_boilerplate_removes_cookie_and_footer_lines() -> None:
    raw = (
        "We use cookies to improve your experience\n"
        "Senior Backend Engineer\n"
        "Responsibilities include building APIs with Python.\n"
        "Privacy Policy\n"
        "Copyright © 2026 Example Corp. All rights reserved.\n"
        "Sign In\n"
    )
    out = strip_job_boilerplate(raw)
    assert "Senior Backend Engineer" in out
    assert "building APIs with Python" in out
    assert "cookies" not in out.lower()
    assert "Privacy Policy" not in out
    assert "Copyright" not in out
    assert "Sign In" not in out


def test_strip_job_boilerplate_removes_repeated_nav_lines() -> None:
    nav = "Apply Now\n" * 4
    raw = nav + "Requirements: Python, SQL\n" + nav + "Benefits: health insurance\n"
    out = strip_job_boilerplate(raw)
    assert "Apply Now" not in out
    assert "Requirements: Python, SQL" in out
    assert "Benefits: health insurance" in out


def test_strip_job_boilerplate_keeps_repeated_substantive_lines_below_threshold() -> None:
    raw = "Team meetings weekly\n" * 3 + "Unique closing line about the role."
    out = strip_job_boilerplate(raw)
    assert out.count("Team meetings weekly") == 3
    assert "Unique closing line" in out


def test_strip_job_boilerplate_collapses_blank_runs_and_empty_input() -> None:
    assert strip_job_boilerplate("") == ""
    out = strip_job_boilerplate("Line one\n\n\n\n\nLine two")
    assert out == "Line one\n\n\nLine two"
