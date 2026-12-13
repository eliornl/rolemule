"""
Follow-up Email Generator Agent.
Generates personalized follow-up emails for different stages of the job application process.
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

# Follow-up stages
FOLLOWUP_STAGES = [
    "after_application",
    "after_phone_screen",
    "after_interview",
    "after_final_round",
    "no_response",
    "after_rejection",
    "after_offer",
]

# =============================================================================
# PROMPT TEMPLATES
# =============================================================================

SYSTEM_CONTEXT = """You are an expert career coach specializing in professional communication \
during the job search process. You write complete, polished follow-up emails that are \
ready to send immediately — no placeholders, no fill-in-the-blank markers, no brackets \
of any kind. Every email you produce is specific, confident, and leaves a lasting positive impression."""

FOLLOWUP_PROMPT = """Generate a complete, ready-to-send professional follow-up email for a job application.

Context:
- Stage: {stage}
- Company: {company_name}
- Position: {job_title}
- Contact Person: {contact_name} {contact_role}
- Days Since Last Contact: {days_since_contact}
- Previous Interactions: {previous_interactions}
- Key Points to Mention: {key_points}
- Sender's Name: {user_name}

Stage-Specific Guidelines:
{stage_guidelines}

CRITICAL WRITING RULES — every rule is mandatory:
1. Write a COMPLETE, polished email that is 100% ready to send. Zero placeholder text.
2. NEVER use square brackets like [mention X], [specific detail], [your achievement], \
or any fill-in-the-blank markers. If you do not have a specific detail, write naturally \
around the gap — omit the reference entirely rather than inserting a bracket.
3. Every sentence must be final, concrete prose. No example text, no italicised suggestions.
4. Keep the body under 150 words. Every sentence must earn its place.
5. Address the contact by FIRST NAME ONLY in the greeting (e.g., "Hi Jack," or "Dear Jack," — never use the full name like "Dear Jack Dennis,").
6. Sign off with "{user_name}" at the end.
7. Subject line must be specific to this role and company — not generic.
8. If Key Points to Mention are provided, weave them naturally into the email. \
If none are provided, draw on the company name and role to write something specific and genuine.

Return your response as JSON with this exact structure:
{{
    "subject_line": "Specific, role-focused subject line",
    "email_body": "Complete, polished email body — no placeholders whatsoever",
    "key_elements": ["What makes this email effective"],
    "tone": "professional/warm/enthusiastic/empathetic",
    "timing_advice": "Specific best time/day to send this email and why",
    "next_steps": "Specific action to take if no response within a defined timeframe",
    "alternative_subject": "Alternative subject line option"
}}"""

STAGE_GUIDELINES = {
    "after_application": """
- Purpose: Confirm application receipt and express interest
- Tone: Professional, enthusiastic
- Timing: 3-5 business days after applying
- Focus: Reiterate qualifications, show research about company
- Avoid: Being pushy, asking for timeline prematurely
""",
    "after_phone_screen": """
- Purpose: Thank them and reinforce fit
- Tone: Warm, professional
- Timing: Within 24 hours
- Focus: Reference specific points discussed, address any concerns
- Avoid: Repeating your entire resume
""",
    "after_interview": """
- Purpose: Express gratitude, reinforce interest
- Tone: Warm, enthusiastic
- Timing: Within 24 hours
- Focus: Reference memorable moments, address any questions left open
- Avoid: Being too casual or presumptuous
""",
    "after_final_round": """
- Purpose: Strong close, express commitment
- Tone: Confident, enthusiastic
- Timing: Within 24 hours
- Focus: Summarize why you're the ideal fit, express excitement
- Avoid: Pressuring for a decision
""",
    "no_response": """
- Purpose: Gentle check-in on status
- Tone: Understanding, professional
- Timing: 5-7 business days after expected response
- Focus: Brief, add value if possible, make it easy to respond
- Avoid: Guilt-tripping, being passive-aggressive
""",
    "after_rejection": """
- Purpose: Maintain relationship for future opportunities
- Tone: Gracious, professional
- Timing: Within 48 hours
- Focus: Thank them, ask for feedback (optional), express future interest
- Avoid: Arguing, being bitter, over-explaining
""",
    "after_offer": """
- Purpose: Express gratitude, clarify next steps
- Tone: Excited, professional
- Timing: Within 24 hours
- Focus: Thank them, confirm timeline for response, ask clarifying questions
- Avoid: Negotiating in this email (do that separately)
""",
}

# User-facing stage labels for the stage picker (single source; order and
# membership come from FOLLOWUP_STAGES, names derive from the stage id).
_STAGE_DESCRIPTIONS: Dict[str, str] = {
    "after_application": "Follow up after submitting your application",
    "after_phone_screen": "Thank you and follow up after initial phone call",
    "after_interview": "Post-interview thank you and reinforcement",
    "after_final_round": "Strong close after final interview",
    "no_response": "Gentle check-in when you haven't heard back",
    "after_rejection": "Gracious response to maintain relationship",
    "after_offer": "Acknowledge offer and clarify next steps",
}
_STAGE_NAME_OVERRIDES: Dict[str, str] = {"no_response": "No Response Check-in"}


# =============================================================================
# AGENT CLASS
# =============================================================================


class FollowUpGeneratorAgent(CareerToolAgent):
    """
    Agent for generating follow-up emails at various stages of job applications.

    Supports multiple stages from initial application through offer,
    with stage-appropriate tone and content.
    """

    agent_name = "followup_generator"
    system = SYSTEM_CONTEXT
    temperature = LLM_TEMPERATURE

    async def generate(
        self,
        stage: str,
        company_name: str,
        job_title: str,
        contact_name: Optional[str] = None,
        contact_role: Optional[str] = None,
        days_since_contact: Optional[int] = None,
        previous_interactions: Optional[str] = None,
        key_points: Optional[List[str]] = None,
        user_name: Optional[str] = None,
        user_api_key: Optional[str] = None,
        model: Optional[str] = None,
        llm_provider: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Generate a follow-up email for a specific stage.
        
        Args:
            stage: Stage of follow-up (after_application, after_interview, etc.)
            company_name: Name of the company
            job_title: Position applied for
            contact_name: Optional name of contact person
            contact_role: Optional role of contact person
            days_since_contact: Optional days since last interaction
            previous_interactions: Optional description of previous interactions
            key_points: Optional list of key points to mention
            user_name: Optional user's name for sign-off
            user_api_key: Optional user API key for BYOK mode
            model: Optional BYOK preferred Gemini model from Settings
            
        Returns:
            Dict containing email content and guidance
        """
        # Validate stage
        if stage not in FOLLOWUP_STAGES:
            raise ValueError(f"Invalid stage. Must be one of: {FOLLOWUP_STAGES}")

        # Format inputs
        contact_role_str = f"({contact_role})" if contact_role else ""
        days_str = (
            f"{days_since_contact} days" if days_since_contact is not None else "Not specified"
        )
        interactions_str = previous_interactions if previous_interactions else "Initial contact"
        key_points_str = join_strs(key_points) or "None specified"
        user_name_str = user_name if user_name else ""

        # Get stage guidelines
        stage_guidelines = STAGE_GUIDELINES.get(stage, "General follow-up")

        # Format stage for display
        stage_display = stage.replace("_", " ").title()

        # Build prompt
        prompt = FOLLOWUP_PROMPT.format(
            stage=stage_display,
            company_name=company_name,
            job_title=job_title,
            contact_name=contact_name or "Hiring Manager",
            contact_role=contact_role_str,
            days_since_contact=days_str,
            previous_interactions=interactions_str,
            key_points=key_points_str,
            user_name=user_name_str,
            stage_guidelines=stage_guidelines,
        )
        if not user_name_str:
            prompt += (
                "\nNo sender name was provided: sign off with \"Best regards,\" "
                "and no name after it. Never invent a name or use brackets."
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
                    parsed, "subject_line", f"Following up - {job_title} application"
                ),
                "email_body": str_field(parsed, "email_body"),
                "key_elements": list_field(parsed, "key_elements"),
                "tone": str_field(parsed, "tone", "professional"),
                "timing_advice": str_field(
                    parsed, "timing_advice", "Send during business hours"
                ),
                "next_steps": str_field(
                    parsed, "next_steps", "Wait 5-7 days before following up again"
                ),
                "alternative_subject": str_field(parsed, "alternative_subject"),
                "stage": stage,
            },
            filtered_result=lambda text: self._create_filtered_result(text, stage),
            parse_error_result=lambda text: self._create_parse_error_result(
                text, stage, job_title
            ),
        )

    def _create_filtered_result(self, filter_message: str, stage: str) -> Dict[str, Any]:
        """Create a result when content was filtered."""
        return {
            "subject_line": "Following up on my application",
            "email_body": "Content generation was filtered. Please try again with different input.",
            "key_elements": [],
            "tone": "professional",
            "timing_advice": "Send during business hours",
            "next_steps": "Wait before following up again",
            "alternative_subject": "",
            "stage": stage,
            "filtered": True,
            "filter_message": filter_message,
        }

    def _create_parse_error_result(
        self, raw_response: str, stage: str, job_title: str
    ) -> Dict[str, Any]:
        """Create a result when JSON parsing failed."""
        return {
            "subject_line": f"Following up - {job_title} application",
            "email_body": raw_response if len(raw_response) < 2000 else raw_response[:2000],
            "key_elements": [],
            "tone": "professional",
            "timing_advice": "Send during business hours",
            "next_steps": "Wait 5-7 days before following up again",
            "alternative_subject": "",
            "stage": stage,
            "parse_error": True,
        }

    @staticmethod
    def get_available_stages() -> List[Dict[str, str]]:
        """Get list of available follow-up stages with descriptions."""
        return [
            {
                "id": stage,
                "name": _STAGE_NAME_OVERRIDES.get(stage, stage.replace("_", " ").title()),
                "description": _STAGE_DESCRIPTIONS.get(stage, ""),
            }
            for stage in FOLLOWUP_STAGES
        ]
