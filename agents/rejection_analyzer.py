"""
Rejection Analyzer Agent.
Analyzes job rejection emails and provides constructive feedback and improvement suggestions.
"""

from typing import Dict, Any, Optional

from agents._career_tool_base import (
    CareerToolAgent,
    bool_field,
    list_field,
    opt_str_field,
    str_field,
)
from utils.llm_client import get_gemini_client  # noqa: F401  # test-patch alias

# =============================================================================
# CONSTANTS AND CONFIGURATION
# =============================================================================

# LLM Configuration
LLM_TEMPERATURE = 0.3
LLM_MAX_TOKENS = 3072  # Per-agent output cap (prompt-bounded output, >=3x headroom)

# =============================================================================
# PROMPT TEMPLATES
# =============================================================================

SYSTEM_CONTEXT = """You are a supportive career coach with expertise in job searching and
professional development. Your role is to help job seekers learn from rejections, identify
improvement areas, and maintain motivation. You provide honest but encouraging feedback,
turning setbacks into learning opportunities.
NEVER use placeholder brackets like [Recruiter Name], [Your Name], [Company], [Position],
[Hiring Team], or any fill-in-the-blank markers. Write complete, ready-to-use text."""

REJECTION_ANALYSIS_PROMPT = """Analyze this job rejection email and provide constructive feedback.

Rejection Email:
{rejection_email}

Context:
- Job Title: {job_title}
- Company: {company_name}
- Interview Stage: {interview_stage}

Please analyze:
1. What the rejection language suggests about the decision
2. Any positive signals in the rejection (they kept your resume, encouraged future applications, etc.)
3. Potential areas for improvement based on the stage and language
4. Whether a follow-up is appropriate and professional

Be honest but encouraging. Focus on actionable growth opportunities.

CRITICAL WRITING RULES for the follow-up email (if follow_up_recommended is true):
1. NEVER write placeholder brackets such as [Recruiter Name], [Your Name], [Company], etc.
2. If a sender name appears in the rejection email, address them by FIRST NAME ONLY (e.g., "Hi Sarah,").
   If no name is available, open with "Dear Hiring Team," — write it exactly like that, not as a placeholder.
3. Close with "Best regards," on its own line. Do NOT add any name — the sender will sign it themselves.
4. Subject line format: "Re: {job_title} Application — {company_name}"
5. Keep the body under 120 words — gracious, brief, and professional.
6. Reference the specific company and role. No generic filler.
7. Provide follow_up_subject and follow_up_body as separate fields.

Return your response as JSON with this exact structure:
{{
    "analysis_summary": "2-3 sentence analysis specific to this rejection, company, and stage",
    "likely_reasons": ["specific reason 1", "specific reason 2", "specific reason 3"],
    "improvement_suggestions": ["actionable suggestion 1", "actionable suggestion 2", "actionable suggestion 3"],
    "positive_signals": ["specific positive signal 1", "specific positive signal 2"],
    "follow_up_recommended": true/false,
    "follow_up_subject": "Subject line if follow_up_recommended is true, null otherwise",
    "follow_up_body": "Email body if follow_up_recommended is true, null otherwise",
    "encouragement": "2-3 sentence encouragement specific to this situation and stage"
}}"""


# =============================================================================
# AGENT CLASS
# =============================================================================


class RejectionAnalyzerAgent(CareerToolAgent):
    """
    Agent for analyzing job rejection emails and providing constructive feedback.

    Helps job seekers understand what might have happened, identify areas for
    improvement, and maintain motivation through the job search process.
    """

    agent_name = "rejection_analyzer"
    system = SYSTEM_CONTEXT
    temperature = LLM_TEMPERATURE

    async def analyze(
        self,
        rejection_email: str,
        job_title: Optional[str] = None,
        company_name: Optional[str] = None,
        interview_stage: Optional[str] = None,
        user_api_key: Optional[str] = None,
        model: Optional[str] = None,
        llm_provider: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Analyze a rejection email and provide constructive feedback.
        
        Args:
            rejection_email: The text of the rejection email
            job_title: Optional job title applied for
            company_name: Optional company name
            interview_stage: Optional stage at which rejection occurred
            user_api_key: Optional user API key for BYOK mode
            model: Optional BYOK preferred Gemini model from Settings
            
        Returns:
            Dict containing analysis_summary, likely_reasons, improvement_suggestions,
            positive_signals, follow_up_recommended, follow_up_subject,
            follow_up_body, encouragement
        """
        # Format optional inputs
        job_title_str = job_title if job_title else "Not specified"
        company_name_str = company_name if company_name else "Not specified"
        interview_stage_str = interview_stage if interview_stage else "Not specified"

        # Build prompt
        prompt = REJECTION_ANALYSIS_PROMPT.format(
            rejection_email=rejection_email,
            job_title=job_title_str,
            company_name=company_name_str,
            interview_stage=interview_stage_str,
        )

        return await self._run(
            prompt,
            client_getter=get_gemini_client,
            user_api_key=user_api_key,
            model=model,
            llm_provider=llm_provider,
            max_tokens=LLM_MAX_TOKENS,
            tier="lite",
            normalize=lambda parsed: {
                "analysis_summary": str_field(
                    parsed, "analysis_summary", "Unable to generate detailed analysis."
                ),
                "likely_reasons": list_field(parsed, "likely_reasons"),
                "improvement_suggestions": list_field(parsed, "improvement_suggestions"),
                "positive_signals": list_field(parsed, "positive_signals"),
                "follow_up_recommended": bool_field(parsed, "follow_up_recommended"),
                "follow_up_subject": opt_str_field(parsed, "follow_up_subject"),
                "follow_up_body": opt_str_field(parsed, "follow_up_body"),
                "encouragement": str_field(
                    parsed,
                    "encouragement",
                    "Every rejection brings you closer to the right opportunity. Keep going!",
                ),
            },
            filtered_result=self._create_filtered_result,
            parse_error_result=self._create_parse_error_result,
        )

    def _create_filtered_result(self, filter_message: str) -> Dict[str, Any]:
        """Create a result when content was filtered."""
        return {
            "analysis_summary": "Content generation was filtered. Please try again.",
            "likely_reasons": [],
            "improvement_suggestions": [],
            "positive_signals": [],
            "follow_up_recommended": False,
            "follow_up_subject": None,
            "follow_up_body": None,
            "encouragement": "Keep your head up! The right opportunity is out there.",
            "filtered": True,
            "filter_message": filter_message,
        }

    def _create_parse_error_result(self, raw_response: str) -> Dict[str, Any]:
        """Create a result when JSON parsing failed."""
        return {
            "analysis_summary": raw_response if len(raw_response) < 500 else raw_response[:500],
            "likely_reasons": [],
            "improvement_suggestions": [],
            "positive_signals": [],
            "follow_up_recommended": False,
            "follow_up_subject": None,
            "follow_up_body": None,
            "encouragement": "Every rejection is a step closer to the right opportunity!",
            "parse_error": True,
        }
