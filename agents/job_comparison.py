"""
Job Comparison Agent.
Compares multiple jobs side-by-side to help users decide which to pursue.
"""

from typing import Dict, Any, Optional, List

from agents._career_tool_base import (
    CareerToolAgent,
    dict_field,
    list_field,
    str_field,
)
from utils.llm_client import get_gemini_client  # noqa: F401  # test-patch alias
from utils.salary_match import parse_salary_range

# =============================================================================
# CONSTANTS AND CONFIGURATION
# =============================================================================

# LLM Configuration
LLM_TEMPERATURE = 0.5
LLM_MAX_TOKENS = 8192  # Per-agent output cap (prompt-bounded output, >=3x headroom)

# =============================================================================
# PROMPT TEMPLATES
# =============================================================================

SYSTEM_CONTEXT = """You are an expert career advisor specializing in helping job seekers 
make informed decisions about job opportunities. You analyze multiple job opportunities 
objectively and provide clear, actionable comparisons based on various factors including 
compensation, growth potential, work-life balance, and career trajectory.

YEARS OF EXPERIENCE RULE: The "Years of Experience" field is the candidate's TOTAL career years — NEVER use it as domain-specific experience. When referencing experience in a specific skill or domain, only do so if it can be derived from their actual work history. If uncertain, say "experience with [skill]" without claiming a specific year count."""

COMPARISON_PROMPT = """Compare the following job opportunities and help the user decide which to pursue.

{jobs_section}

User Profile Context:
- Career Goals: {career_goals}
- Top Priorities: {priorities}
- Years of Experience: {experience_years}
- Preferred Work Style: {work_style}
- Location Preference: {location_preference}
- Salary Expectations: {salary_expectations}

Analyze each job across these dimensions:
1. Compensation & Benefits (salary, equity, perks)
2. Career Growth (promotion potential, learning opportunities)
3. Work-Life Balance (flexibility, expected hours, remote options)
4. Company Stability & Culture (company size, stability, culture fit)
5. Role Fit (skills match, responsibilities, challenge level)
6. Long-term Career Impact (resume building, industry reputation)

CRITICAL: Never use "Job 1", "Job 2", "Job 3" anywhere in your response.
Refer to each job by its JOB TITLE (e.g., "Founding Engineer", "Applied AI Engineer").
If two jobs share the same title, use "Title at Company" (e.g., "SWE at Google" vs "SWE at Meta").
This applies to every field: job_identifier, recommended_job, decision_factors winner,
questions_to_ask prefixes, comparison_matrix values, and final_advice.

Return your analysis as JSON with this exact structure:
{{
    "executive_summary": "2-3 sentence summary using job titles, not job numbers",
    "recommended_job": "Job title (e.g. 'Founding Engineer') or 'No clear winner'",
    "recommendation_confidence": "high" or "medium" or "low",
    "recommendation_reasoning": "Why this role is recommended",
    "jobs_analysis": [
        {{
            "job_identifier": "Job title — or 'Title at Company' if two titles are identical — NEVER 'Job 1'",
            "title": "Job title",
            "company": "Full company name",
            "overall_score": 85,
            "scores": {{
                "compensation": 80,
                "career_growth": 90,
                "work_life_balance": 75,
                "company_culture": 85,
                "role_fit": 88,
                "career_impact": 82
            }},
            "pros": ["pro 1", "pro 2", "pro 3"],
            "cons": ["con 1", "con 2"],
            "ideal_for": "Type of candidate this job is ideal for",
            "concerns": ["Any red flags or concerns"]
        }}
    ],
    "comparison_matrix": {{
        "best_compensation": "Job title",
        "best_growth": "Job title",
        "best_balance": "Job title",
        "best_culture": "Job title",
        "best_fit": "Job title"
    }},
    "decision_factors": [
        {{
            "factor": "Factor name",
            "importance": "high/medium/low",
            "winner": "Job title (e.g. 'Founding Engineer') — NEVER 'Job 1'",
            "explanation": "Why this role wins on this factor"
        }}
    ],
    "questions_to_ask": ["To [job title]: specific question — use job titles not job numbers"],
    "final_advice": "Final advice using job titles throughout, never job numbers"
}}"""

JOB_TEMPLATE = """
--- Job {index} (refer to this job as "{title}" throughout your response; if another job has the same title, use "{title} at {company}") ---
Title: {title}
Company: {company}
Location: {location}
Salary Range: {salary}
Job Type: {job_type}
Remote Policy: {remote_policy}
Description/Requirements:
{description}
"""


# =============================================================================
# AGENT CLASS
# =============================================================================


class JobComparisonAgent(CareerToolAgent):
    """
    Agent for comparing multiple job opportunities side-by-side.

    Analyzes jobs across multiple dimensions and provides objective
    comparison with recommendations based on user priorities.
    """

    agent_name = "job_comparison"
    system = SYSTEM_CONTEXT
    temperature = LLM_TEMPERATURE

    async def compare(
        self,
        jobs: List[Dict[str, Any]],
        user_context: Optional[Dict[str, Any]] = None,
        user_api_key: Optional[str] = None,
        model: Optional[str] = None,
        llm_provider: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Compare multiple job opportunities.
        
        Args:
            jobs: List of job dictionaries with title, company, location, 
                  salary, job_type, remote_policy, description
            user_context: Optional dict with career_goals, priorities, 
                         experience_years, work_style, location_preference,
                         salary_expectations
            user_api_key: Optional user API key for BYOK mode
            model: Optional BYOK preferred Gemini model from Settings
            
        Returns:
            Dict containing comparison analysis and recommendation
        """
        jobs = jobs or []
        if len(jobs) < 2:
            raise ValueError("At least 2 jobs required for comparison")
        if len(jobs) > 3:
            raise ValueError("Maximum 3 jobs can be compared at once")

        # Build jobs section. API layer sends explicit None for omitted
        # fields, so .get(key, default) is not enough - coerce None -> default.
        def _text(value: Any, default: str) -> str:
            return str(value) if value not in (None, "") else default

        jobs_section = ""
        for i, raw_job in enumerate(jobs, 1):
            job = raw_job if isinstance(raw_job, dict) else {}
            jobs_section += JOB_TEMPLATE.format(
                index=i,
                title=_text(job.get("title"), "Not specified"),
                company=_text(job.get("company"), "Not specified"),
                location=_text(job.get("location"), "Not specified"),
                salary=_text(job.get("salary"), "Not specified"),
                job_type=_text(job.get("job_type"), "Full-time"),
                remote_policy=_text(job.get("remote_policy"), "Not specified"),
                description=_text(job.get("description"), "No description provided")[:5000],
            )

        # Extract user context
        ctx = user_context if isinstance(user_context, dict) else {}
        career_goals = _text(ctx.get("career_goals"), "Not specified")
        priorities = _text(ctx.get("priorities"), "Not specified")
        experience_years = _text(ctx.get("experience_years"), "Not specified")
        work_style = _text(ctx.get("work_style"), "Not specified")
        location_preference = _text(ctx.get("location_preference"), "Flexible")
        salary_expectations = _text(ctx.get("salary_expectations"), "Not specified")

        # Build prompt
        prompt = COMPARISON_PROMPT.format(
            jobs_section=jobs_section,
            career_goals=career_goals,
            priorities=priorities,
            experience_years=experience_years,
            work_style=work_style,
            location_preference=location_preference,
            salary_expectations=salary_expectations,
        )

        # Deterministic compensation figures (the LLM compares numbers poorly
        # from raw strings like "$120k-$150k").
        salary_lines = []
        for i, raw_job in enumerate(jobs, 1):
            job = raw_job if isinstance(raw_job, dict) else {}
            parsed_salary = parse_salary_range(job.get("salary"))
            if parsed_salary:
                low, high = parsed_salary
                label = _text(job.get("title"), "Not specified")
                salary_lines.append(
                    f"- Job {i} ({label}): ${low:,.0f} - ${high:,.0f}/year "
                    f"(midpoint ${(low + high) / 2:,.0f})"
                )
        if salary_lines:
            prompt += (
                "\n\nParsed compensation (deterministic - use these figures):\n"
                + "\n".join(salary_lines)
            )

        return await self._run(
            prompt,
            client_getter=get_gemini_client,
            user_api_key=user_api_key,
            model=model,
            llm_provider=llm_provider,
            max_tokens=LLM_MAX_TOKENS,
            normalize=lambda parsed: {
                "executive_summary": str_field(parsed, "executive_summary"),
                "recommended_job": str_field(parsed, "recommended_job", "No clear winner"),
                "recommendation_confidence": str_field(
                    parsed, "recommendation_confidence", "medium"
                ),
                "recommendation_reasoning": str_field(parsed, "recommendation_reasoning"),
                "jobs_analysis": list_field(parsed, "jobs_analysis"),
                "comparison_matrix": dict_field(parsed, "comparison_matrix"),
                "decision_factors": list_field(parsed, "decision_factors"),
                "questions_to_ask": list_field(parsed, "questions_to_ask"),
                "final_advice": str_field(parsed, "final_advice"),
                "jobs_compared": len(jobs),
            },
            filtered_result=self._create_filtered_result,
            parse_error_result=lambda text: self._create_parse_error_result(text, jobs),
        )

    def _create_filtered_result(self, filter_message: str) -> Dict[str, Any]:
        """Create a result when content was filtered."""
        return {
            "executive_summary": "Content generation was filtered.",
            "recommended_job": "Unable to determine",
            "recommendation_confidence": "low",
            "recommendation_reasoning": "Analysis could not be completed due to content filtering.",
            "jobs_analysis": [],
            "comparison_matrix": {},
            "decision_factors": [],
            "questions_to_ask": [],
            "final_advice": "Please try again with different job descriptions.",
            "filtered": True,
            "filter_message": filter_message,
        }

    def _create_parse_error_result(
        self, raw_response: str, jobs: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """Create a result when JSON parsing failed."""
        return {
            "executive_summary": "Analysis completed but formatting error occurred.",
            "recommended_job": "See raw analysis",
            "recommendation_confidence": "low",
            "recommendation_reasoning": raw_response[:2000] if len(raw_response) > 2000 else raw_response,
            "jobs_analysis": [],
            "comparison_matrix": {},
            "decision_factors": [],
            "questions_to_ask": [],
            "final_advice": "Review the raw analysis above for insights.",
            "jobs_compared": len(jobs),
            "parse_error": True,
        }
