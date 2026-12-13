"""Branch coverage for InterviewPrepAgent formatter helpers."""

from __future__ import annotations

import pytest

from agents.interview_prep import InterviewPrepAgent


@pytest.fixture
def agent() -> InterviewPrepAgent:
    return InterviewPrepAgent()


class TestJoinStrs:
    def test_string_passthrough_not_char_split(self) -> None:
        assert InterviewPrepAgent._join_strs("Python") == "Python"

    def test_non_list_values_return_empty(self) -> None:
        assert InterviewPrepAgent._join_strs(42) == ""
        assert InterviewPrepAgent._join_strs(None) == ""
        assert InterviewPrepAgent._join_strs({"skill": "Go"}) == ""

    def test_mixed_list_items(self) -> None:
        value = [
            " Python ",
            "",
            "  ",
            {"skill": "Kubernetes"},
            {"name": "Docker"},
            {"text": "CI/CD"},
            {"qualification": "AWS"},
            {"requirement": "Terraform"},
            {"unrelated": "skip-me"},
            {"skill": "  ", "name": "FallbackName"},
            None,
            7,
        ]
        out = InterviewPrepAgent._join_strs(value)
        assert out == "Python, Kubernetes, Docker, CI/CD, AWS, Terraform, FallbackName, 7"

    def test_limit_stops_early(self) -> None:
        assert InterviewPrepAgent._join_strs(["a", "b", "c"], limit=2) == "a, b"
        assert InterviewPrepAgent._join_strs([], limit=3) == ""


class TestAsDict:
    def test_dict_passthrough_and_non_dict(self) -> None:
        assert InterviewPrepAgent._as_dict({"a": 1}) == {"a": 1}
        assert InterviewPrepAgent._as_dict([1, 2]) == {}
        assert InterviewPrepAgent._as_dict(None) == {}
        assert InterviewPrepAgent._as_dict("x") == {}


class TestFormatJobInfo:
    def test_empty_job(self, agent: InterviewPrepAgent) -> None:
        assert agent._format_job_info({}) == "No job analysis available."

    def test_full_job(self, agent: InterviewPrepAgent) -> None:
        job = {
            "job_title": "Platform Engineer",
            "company_name": "Acme",
            "job_city": "Austin",
            "job_state": "TX",
            "job_country": "US",
            "work_arrangement": "hybrid",
            "employment_type": "full-time",
            "industry": "Fintech",
            "years_experience_required": 5,
            "required_skills": ["Python", {"skill": "Kubernetes"}],
            "soft_skills": "communication",  # plain string must not char-split
            "responsibilities": [f"r{i}" for i in range(10)],
            "required_qualifications": [f"q{i}" for i in range(7)],
        }
        out = agent._format_job_info(job)
        assert "Title: Platform Engineer" in out
        assert "Python, Kubernetes" in out
        assert "SOFT SKILLS\ncommunication" in out
        assert "- r7" in out and "- r8" not in out  # sliced to 8
        assert "- q4" in out and "- q5" not in out  # sliced to 5


class TestFormatCompanyInfo:
    def test_empty_company(self, agent: InterviewPrepAgent) -> None:
        assert agent._format_company_info({}) == "No company research available."

    def test_full_company(self, agent: InterviewPrepAgent) -> None:
        company = {
            "industry": "Fintech",
            "company_size": "500-1000",
            "headquarters": "NYC",
            "core_values": [f"v{i}" for i in range(7)],
            "work_environment": "Async-first",
            "typical_interview_process": ["Recruiter screen", "Onsite"],
            "interview_format": "Panel",
            "application_insights": {
                "what_to_emphasize": ["Ownership"],
                "culture_fit_signals": ["Directness"],
            },
        }
        out = agent._format_company_info(company)
        assert "CORE VALUES" in out
        assert "v4" in out and "v5" not in out  # limit=5
        assert "Async-first" in out
        assert "Recruiter screen" in out
        assert "INTERVIEW FORMAT\nPanel" in out
        assert "Ownership" in out
        assert "Directness" in out

    def test_non_dict_application_insights_ignored(self, agent: InterviewPrepAgent) -> None:
        out = agent._format_company_info(
            {"industry": "X", "application_insights": ["not", "a", "dict"]}
        )
        assert "WHAT TO EMPHASIZE" not in out


class TestFormatProfileInfo:
    def test_empty_profile(self, agent: InterviewPrepAgent) -> None:
        assert agent._format_profile_info({}) == "No profile available."

    def test_full_profile(self, agent: InterviewPrepAgent) -> None:
        profile = {
            "full_name": "Jane Doe",
            "professional_title": "Engineer",
            "years_experience": 6,
            "city": "Austin",
            "state": "TX",
            "country": "US",
            "summary": "s" * 1200,
            "skills": [f"skill{i}" for i in range(35)],
            "work_experience": [
                {
                    "job_title": "Senior",
                    "company": "Acme",
                    "start_date": "2022",
                    "is_current": True,
                    "description": "d" * 600,
                },
                {
                    "job_title": "Junior",
                    "company": "Beta",
                    "start_date": "2020",
                },
                "not-a-dict-entry",
                {"job_title": "Intern", "company": "Gamma", "description": None},
                {"job_title": "Extra", "company": "Delta"},
            ],
            "education": [
                {
                    "institution": "MIT",
                    "degree": "BS",
                    "field_of_study": "CS",
                    "start_date": "2016",
                    "is_current": True,
                },
                {"institution": "State U", "degree": "MS", "end_date": "2020"},
                "skip-me",
                {"institution": "College", "degree": "AA"},
                {"institution": "Extra", "degree": "PhD"},
            ],
        }
        out = agent._format_profile_info(profile)
        assert "s" * 1000 in out and "s" * 1001 not in out
        assert "skill29" in out and "skill30" not in out  # limit=30
        assert "Experience 1: Senior at Acme" in out
        assert "2022 to Present" in out  # is_current overrides end_date
        assert "d" * 500 in out
        assert "2020 to N/A" in out  # no end_date, not current
        assert "No description" in out  # None description (Intern entry)
        assert "Extra" not in out  # work sliced to 4, education sliced to 4
        assert "BS — MIT" in out
        assert "- Field: CS" in out
        assert "2016 to Present" in out  # education is_current
        assert "MS — State U" in out

    def test_profile_none_education(self, agent: InterviewPrepAgent) -> None:
        out = agent._format_profile_info({"full_name": "Jo", "education": None})
        assert "EDUCATION" not in out


class TestFormatMatchingInsights:
    def test_empty_matching(self, agent: InterviewPrepAgent) -> None:
        assert agent._format_matching_insights({}) == "No matching analysis available."

    def test_matching_without_sections(self, agent: InterviewPrepAgent) -> None:
        assert (
            agent._format_matching_insights({"executive_summary": {}})
            == "No specific matching insights available."
        )

    def test_full_matching(self, agent: InterviewPrepAgent) -> None:
        matching = {
            "executive_summary": {
                "recommendation": "Strong Apply",
                "fit_assessment": "Excellent alignment",
            },
            "qualification_analysis": {
                "skills_assessment": {
                    "missing_critical_skills": [
                        {"skill": "Spark", "importance": "high"},
                        {"skill": "Kafka", "importance": "medium"},
                    ]
                },
                "experience_assessment": {
                    "years_evaluation": {
                        "candidate_years": 6,
                        "required_years": 5,
                        "assessment": "Meets bar",
                    }
                },
            },
            "deal_breaker_analysis": {
                "deal_breakers_found": [{"issue": "No degree", "severity": "low"}]
            },
            "risk_assessment": {
                "candidate_risks": [{"risk": "Salary expectations"}]
            },
            "competitive_positioning": {
                "strengths_vs_typical_applicant": ["Depth", "Speed"],
                "unique_value_proposition": "Infra + product",
            },
        }
        out = agent._format_matching_insights(matching)
        assert "Recommendation: Strong Apply" in out
        assert "Spark (high)" in out
        assert "Candidate Years: 6" in out
        assert "Meets bar" in out
        assert "No degree (low)" in out
        assert "Salary expectations" in out
        assert "Depth, Speed" in out
        assert "Infra + product" in out


class TestFormatInputs:
    def test_format_inputs_combines_all(self, agent: InterviewPrepAgent) -> None:
        formatted = agent._format_inputs({}, {}, {}, {})
        assert formatted == {
            "job_info": "No job analysis available.",
            "company_info": "No company research available.",
            "profile_info": "No profile available.",
            "matching_insights": "No matching analysis available.",
        }


class TestMatchingStringItems:
    def test_missing_skills_and_breakers_as_strings(self, agent: InterviewPrepAgent) -> None:
        out = agent._format_matching_insights(
            {
                "qualification_analysis": {
                    "skills_assessment": {"missing_critical_skills": ["Spark"]},
                },
                "deal_breaker_analysis": {
                    "deal_breakers_found": ["No degree"],
                },
            }
        )
        assert "- Spark" in out
        assert "- No degree" in out
