"""
Thank You Note Writer Agent.
Generates personalized thank you emails after job interviews.
"""

from typing import Dict, Any, Optional, List

from agents._career_tool_base import CareerToolAgent, list_field, str_field
from utils.llm_client import get_gemini_client  # noqa: F401  # test-patch alias
from utils.text_processing import join_strs

# =============================================================================
# CONSTANTS AND CONFIGURATION
# =============================================================================

# LLM Configuration
LLM_TEMPERATURE = 0.7
LLM_MAX_TOKENS = 2048  # Per-agent output cap (prompt-bounded output, >=3x headroom)

# =============================================================================
# PROMPT TEMPLATES
# =============================================================================

SYSTEM_CONTEXT = """You are an expert career coach specializing in professional communication.
You help job seekers write compelling, personalized thank you notes that leave a positive
impression after interviews. Your emails are professional yet warm, concise, and memorable.
NEVER use placeholder brackets like [Your Name], [Company], [Date], or any fill-in-the-blank
markers. Write complete, polished emails that are ready to send immediately."""

THANK_YOU_PROMPT = """Generate a professional thank you note email for a job interview.

Context:
- Interviewer: {interviewer_name}{interviewer_role}
- Interview Type: {interview_type}
- Company: {company_name}
- Position: {job_title}
- Key Discussion Points: {discussion_points}
- Additional Notes: {additional_notes}

CRITICAL WRITING RULES (violating any of these is unacceptable):
1. NEVER write placeholder brackets such as [Your Name], [Name], [Company], [Position], etc.
   Every word must be concrete and ready to send.
2. Subject line format: "Thank you: {job_title} Interview — {company_name}"
   Do NOT append the sender's name to the subject line.
3. Address the interviewer by FIRST NAME ONLY (e.g., "Hi Mati," not "Dear Mati Breski,").
4. Close the email with "Best regards," on its own line. Do NOT add any name below it —
   the sender will sign it themselves.
5. Keep the body under 150 words.
6. Reference the specific discussion points provided. If none were given, draw on the
   company name and role to write something concrete and genuine.
7. Reiterate authentic enthusiasm for the specific role at the specific company.

Return your response as JSON with this exact structure:
{{
    "subject_line": "Thank you: {job_title} Interview — {company_name}",
    "email_body": "Full email body with proper greeting and sign-off",
    "key_points_referenced": ["point 1", "point 2"],
    "tone": "professional/warm/enthusiastic"
}}"""


# =============================================================================
# AGENT CLASS
# =============================================================================


class ThankYouWriterAgent(CareerToolAgent):
    """
    Agent for generating personalized thank you notes after job interviews.

    Uses LLM to create professional, contextual thank you emails that
    reference specific discussion points and demonstrate genuine interest.
    """

    agent_name = "thank_you_writer"
    system = SYSTEM_CONTEXT
    temperature = LLM_TEMPERATURE

    async def generate(
        self,
        interviewer_name: str,
        interview_type: str,
        company_name: str,
        job_title: str,
        interviewer_role: Optional[str] = None,
        key_discussion_points: Optional[List[str]] = None,
        additional_notes: Optional[str] = None,
        user_api_key: Optional[str] = None,
        model: Optional[str] = None,
        llm_provider: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Generate a personalized thank you note.
        
        Args:
            interviewer_name: Name of the interviewer
            interview_type: Type of interview (phone, video, onsite, etc.)
            company_name: Name of the company
            job_title: Position applied for
            interviewer_role: Optional role/title of interviewer
            key_discussion_points: Optional list of topics discussed
            additional_notes: Optional additional context
            user_api_key: Optional user API key for BYOK mode
            model: Optional BYOK preferred Gemini model from Settings
            
        Returns:
            Dict containing subject_line, email_body, key_points_referenced, tone
        """
        # Format inputs
        interviewer_role_str = f" ({interviewer_role})" if interviewer_role else ""
        discussion_points_str = (
            join_strs(key_discussion_points) or "General interview discussion"
        )
        additional_notes_str = additional_notes if additional_notes else "None"

        # Build prompt
        prompt = THANK_YOU_PROMPT.format(
            interviewer_name=interviewer_name,
            interviewer_role=interviewer_role_str,
            interview_type=interview_type,
            company_name=company_name,
            job_title=job_title,
            discussion_points=discussion_points_str,
            additional_notes=additional_notes_str,
        )

        return await self._run(
            prompt,
            client_getter=get_gemini_client,
            user_api_key=user_api_key,
            model=model,
            llm_provider=llm_provider,
            max_tokens=LLM_MAX_TOKENS,
            normalize=lambda parsed: {
                "subject_line": str_field(
                    parsed, "subject_line", f"Thank you for the interview - {job_title}"
                ),
                "email_body": str_field(parsed, "email_body"),
                "key_points_referenced": list_field(parsed, "key_points_referenced"),
                "tone": str_field(parsed, "tone", "professional"),
            },
            filtered_result=self._create_filtered_result,
            parse_error_result=lambda text: self._create_parse_error_result(text, job_title),
        )

    def _create_filtered_result(self, filter_message: str) -> Dict[str, Any]:
        """Create a result when content was filtered."""
        return {
            "subject_line": "Thank you for the interview",
            "email_body": "Content generation was filtered. Please try again with different input.",
            "key_points_referenced": [],
            "tone": "professional",
            "filtered": True,
            "filter_message": filter_message,
        }

    def _create_parse_error_result(
        self, raw_response: str, job_title: str
    ) -> Dict[str, Any]:
        """Create a result when JSON parsing failed."""
        return {
            "subject_line": f"Thank you for the interview - {job_title}",
            "email_body": raw_response if len(raw_response) < 2000 else raw_response[:2000],
            "key_points_referenced": [],
            "tone": "professional",
            "parse_error": True,
        }
