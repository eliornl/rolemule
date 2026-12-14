"""Structural guards for the profile-matching prompt pass.

These tests lock the contract that must survive prompt slimming/reordering:
every JSON output key and enum from the pre-pass template, the verbatim
years-of-experience rule (canonical invariant), and static-before-dynamic
ordering (system + schema before profile/job data) for prefix caching.
"""

import re

from agents.profile_matching import PROFILE_MATCHING_PROMPT, SYSTEM_CONTEXT

# Key set captured from the pre-pass template (106 keys). Any slimming must
# preserve exactly this set so downstream parsing/UI fields cannot drift.
EXPECTED_KEYS = {
    'address_these_concerns', 'ai_insights', 'alternative_roles',
    'application_priority', 'application_strategy', 'assessment',
    'can_learn_quickly', 'candidate_preference', 'candidate_risks',
    'candidate_years', 'career_advice', 'career_growth_alignment',
    'career_trajectory', 'certification_assessment',
    'certification_requirements_met', 'company_culture_signals',
    'compatible', 'competitive_positioning', 'concern', 'confidence_level',
    'consideration', 'context', 'cover_letter_angle', 'deal_breaker_analysis',
    'deal_breaker_score', 'deal_breakers_found', 'degree_level_match',
    'education_assessment', 'education_notes',
    'estimated_candidate_pool_percentile', 'evidence', 'executive_summary',
    'experience_assessment', 'experience_gaps', 'experience_quality',
    'field_relevance', 'final_scores', 'fit_assessment', 'hidden_skills',
    'how_to_address', 'importance', 'industry_fit', 'interview_preparation',
    'issue', 'job_offers', 'key_talking_points', 'learning_time_estimate',
    'likely_competition', 'likely_question', 'location_fit', 'location_viable',
    'matched_certifications', 'matched_skills', 'missing_critical_skills',
    'missing_required', 'mitigation', 'most_relevant_experience',
    'networking_suggestions', 'notes', 'one_line_verdict', 'overall_match_score',
    'overall_passed', 'overall_score', 'potential_concerns',
    'potential_fit_indicators', 'preference_analysis', 'preference_score',
    'profile_education_summary', 'qualification_analysis',
    'qualification_score', 'reasoning', 'recommendation',
    'recommended_certifications', 'red_flags_for_employer', 'relevance_score',
    'required_years', 'resume_optimization_tips', 'risk', 'risk_assessment',
    'role_risks', 'salary_fit', 'same_industry', 'score',
    'security_clearance_viable', 'severity', 'should_apply',
    'skill', 'skill_development_priority', 'skill_gaps_analysis',
    'skills_assessment', 'strength', 'strengths_vs_typical_applicant',
    'student_status_compatible', 'success_probability',
    'suggested_answer_strategy', 'transferability_assessment',
    'transferable_achievements', 'unexpected_findings',
    'unique_value_proposition', 'visa_viable', 'weaknesses_vs_typical_applicant',
    'weighted_recommendation_score', 'work_arrangement_fit', 'workaround',
    'years_evaluation', 'yellow_flags_for_candidate',
}


def test_template_preserves_exact_output_key_set():
    keys = set(re.findall(r'"([a-z_]+)":', PROFILE_MATCHING_PROMPT))
    assert keys == EXPECTED_KEYS


def test_template_preserves_enums_and_constraints():
    for fragment in (
        "STRONG_MATCH | GOOD_MATCH | MODERATE_MATCH | WEAK_MATCH | NOT_RECOMMENDED",
        "HIGH | MEDIUM | LOW",
        "EXCEEDS or MEETS or CLOSE or BELOW",
        "WITHIN_RANGE or ABOVE_RANGE or BELOW_RANGE or UNKNOWN",
        "BLOCKING or CONCERNING or MINOR",
        "STRONG_MATCH: Qualification ≥ 0.8 AND Preference ≥ 0.7",
    ):
        assert fragment in PROFILE_MATCHING_PROMPT, fragment


def test_years_of_experience_rule_verbatim_in_system():
    assert "TOTAL career years" in SYSTEM_CONTEXT
    assert "NEVER use it as domain-specific experience" in SYSTEM_CONTEXT
    assert "derive that number only from the relevant work history" in SYSTEM_CONTEXT


def test_static_schema_precedes_dynamic_placeholders():
    schema_at = PROFILE_MATCHING_PROMPT.index("=== REQUIRED JSON OUTPUT FORMAT ===")
    profile_at = PROFILE_MATCHING_PROMPT.index("{user_profile}")
    job_at = PROFILE_MATCHING_PROMPT.index("{job_analysis}")
    assert schema_at < profile_at < job_at
    assert PROFILE_MATCHING_PROMPT.count("{user_profile}") == 1
    assert PROFILE_MATCHING_PROMPT.count("{job_analysis}") == 1


def test_interview_preparation_asks_exactly_five_and_networking_present():
    # UI renders at most 5 interview questions + the networking box from
    # matching output (render-overview.ts) — both must stay populated.
    assert PROFILE_MATCHING_PROMPT.count('"likely_question":') == 5
    assert '"networking_suggestions":' in PROFILE_MATCHING_PROMPT
    assert '"interview_preparation":' in PROFILE_MATCHING_PROMPT
