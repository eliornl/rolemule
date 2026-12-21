"""
Profile API endpoints for comprehensive user profile management.
Provides 4-step profile setup with validation, completion tracking, and comprehensive data management.
"""

import asyncio
import logging
import re
import uuid
from urllib.parse import urlparse
from datetime import datetime, timezone
from typing import Dict, Any, Optional, List, Union
from enum import Enum

from fastapi import APIRouter, HTTPException, Depends, UploadFile, File
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, ValidationInfo, model_validator
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, delete as sa_delete, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.attributes import flag_modified

from utils.auth import get_current_user, invalidate_all_user_tokens, reject_pat_auth
from utils.database import get_database
from config.settings import get_settings
from utils.json_utils import isoformat_utc, serialize_object_for_json
from utils.resume_parser import parse_resume_from_file, SUPPORTED_EXTENSIONS
from utils.user_resume_storage import delete_resume_file, resume_absolute_path, save_resume_bytes
from utils.cache import (
    get_cached_user_profile,
    cache_user_profile,
    invalidate_user_profile,
    invalidate_user_llm_cache,
    invalidate_workflow_state,
    check_rate_limit,
)
from utils.encryption import (
    encrypt_api_key,
)
from utils.gemini_api_key_format import validate_gemini_api_key
from utils.logging_config import get_structured_logger, mask_email, sanitize_log_value
from utils.error_responses import APIError, ErrorCode, internal_error, not_found_error, rate_limit_error, validation_error
from models.database import LoginLockout, User, UserProfile as UserProfileModel, JobApplication, WorkflowSession, UserWorkflowPreferences, UserResumeAsset

logger = logging.getLogger(__name__)
structured_logger = get_structured_logger(__name__)
settings = get_settings()

router = APIRouter()

# =============================================================================
# HELPER FUNCTIONS
# =============================================================================


def _log_user_email(current_user: Dict[str, Any]) -> str:
    """Masked email safe for log lines (never pass current_user dict to logging)."""
    return mask_email(str(current_user.get("email", "")))


def get_user_id_from_token(current_user: Dict[str, Any]) -> uuid.UUID:
    """
    Safely extract user ID from current_user object, checking both 'id' and '_id' keys.
    Converts to UUID for consistency in PostgreSQL operations.

    Args:
        current_user: User information from token validation

    Returns:
        User ID as UUID

    Raises:
        HTTPException: If no valid user ID is found in the token
    """
    user_id = current_user.get("id") or current_user.get("_id")
    if not user_id:
        logger.warning("Invalid user session: no user_id found in token")
        raise validation_error("Invalid user session. Please login again.")

    # Ensure user_id is converted to UUID if it's a string
    if isinstance(user_id, str):
        try:
            return uuid.UUID(user_id)
        except Exception as e:
            logger.warning(
                "Failed to convert user_id to UUID: %s",
                sanitize_log_value(e),
            )
            raise validation_error("Invalid user ID format.")

    return user_id


# =============================================================================
# CONSTANTS AND VALIDATION PATTERNS
# =============================================================================

# Maximum lengths
MAX_SUMMARY_LENGTH: int = 1000
MAX_LOCATION_LENGTH: int = 100
MAX_TITLE_LENGTH: int = 100
MAX_YEARS_EXPERIENCE: int = 70
MAX_DESCRIPTION_LENGTH: int = 4000
MAX_WORK_EXPERIENCE_ITEMS: int = 10
MAX_EDUCATION_ITEMS: int = 10
MAX_FIELD_OF_STUDY_LENGTH: int = 200
MAX_SKILLS_ITEMS: int = 50
MAX_COMPANY_SIZE_ITEMS: int = 5
MAX_JOB_TYPE_ITEMS: int = 5
MAX_WORK_ARRANGEMENT_ITEMS: int = 3
MAX_COMPANY_LENGTH: int = 100
MAX_PHONE_LENGTH: int = 40
MAX_PROFILE_URL_LENGTH: int = 500
_VALID_WORK_AUTHORIZATION = frozenset(
    {
        "no_work_authorization",
        "has_work_authorization",
        "us_lawful_permanent_resident",
        "us_citizen",
    }
)
# Minimum lengths
MIN_LENGTH: int = 1
MIN_SKILLS_ITEMS: int = 1
MIN_COMPANY_SIZE_ITEMS: int = 1
MIN_JOB_TYPE_ITEMS: int = 1
MIN_WORK_ARRANGEMENT_ITEMS: int = 1
# Resume upload limits and magic-bytes validation
MAX_RESUME_SIZE_BYTES: int = 10 * 1024 * 1024  # 10 MB
# Maps allowed extension → required leading magic bytes (None = no fixed signature)
_RESUME_MAGIC: Dict[str, Optional[bytes]] = {
    "pdf":  b"%PDF",
    "docx": b"PK\x03\x04",  # DOCX/XLSX/PPTX are ZIP-based
    "txt":  None,            # UTF-8 text has no fixed signature
}
# Legacy Word 97–2003 binary (.doc) — OLE compound document; not supported (use .docx or PDF).
_MS_WORD_DOC_MAGIC_PREFIX: bytes = b"\xd0\xcf\x11\xe0"

_LEGACY_DOC_USER_MSG: str = (
    "Legacy Word (.doc) is not supported. In Word or Google Docs, use Save As → "
    "Word (.docx) or PDF, then upload that file."
)

# Location validation
LOCATION_PATTERN = r"^[\w\s\-\.\,']+$"

# Character validation patterns
PROFESSIONAL_NAME_PATTERN: str = r"^[^\x00-\x08\x0B\x0C\x0E-\x1F\x7F]+$"
SKILL_PATTERN: str = r"^[\w\s\-\.\+\#\&\(\)\/]+$"
DESCRIPTION_PATTERN: str = r"^[^\x00-\x08\x0B\x0C\x0E-\x1F\x7F]+$"

# =============================================================================
# SHARED VALIDATION METHODS
# =============================================================================


def _validate_professional_name(value: str, field_name: str) -> str:
    """Validate professional names (company, job title, institution, degree, etc.)."""
    name: str = value.strip()

    if not name:
        raise ValueError(f"{field_name} cannot be empty")

    if not re.match(PROFESSIONAL_NAME_PATTERN, name):
        raise ValueError(
            f"{field_name} contains invalid characters. Only letters, numbers, spaces, and common punctuation are allowed."
        )

    name = re.sub(r"\s+", " ", name)
    return name.strip()


def _validate_text_field(
    value: Optional[str], field_name: str, max_length: int
) -> Optional[str]:
    """Validate text fields like descriptions and summaries."""
    if not value:
        return None

    text: str = value.strip()

    if len(text) > max_length:
        raise ValueError(f"{field_name} cannot exceed {max_length} characters")

    if not re.match(DESCRIPTION_PATTERN, text):
        raise ValueError(
            f"{field_name} contains invalid characters. Only letters, numbers, spaces, and common punctuation are allowed."
        )

    text = re.sub(r"\r\n|\r|\n", "\n", text)
    text = re.sub(r"\t", " ", text)
    text = re.sub(r" +", " ", text)

    return text.strip()


def _validate_location(v: Optional[str], field_name: str) -> Optional[str]:
    """Validate and normalize location format."""
    if v is None:
        return None

    if not v.strip():
        return None

    if not re.match(LOCATION_PATTERN, v):
        raise ValueError(f"{field_name} contains invalid characters")

    cleaned = " ".join(v.split())

    return cleaned


def _validate_profile_url_field(value: str, field_label: str) -> None:
    """Require http(s) scheme for stored profile URLs."""
    t = value.strip()
    if not t:
        return
    if not t.startswith(("http://", "https://")):
        raise ValueError(f"{field_label} must start with http:// or https://")
    if " " in t or not urlparse(t).netloc:
        raise ValueError(f"{field_label} must be a valid URL")
    if len(t) > MAX_PROFILE_URL_LENGTH:
        raise ValueError(f"{field_label} cannot exceed {MAX_PROFILE_URL_LENGTH} characters")


def _blank_to_none(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    t = str(value).strip()
    return t or None


def _validator_field_values(info_or_values: Union[ValidationInfo, Dict[str, Any], None]) -> Dict[str, Any]:
    """Partial field data from Pydantic ValidationInfo or a raw dict (unit tests)."""
    if info_or_values is None:
        return {}
    if isinstance(info_or_values, dict):
        return info_or_values
    data = getattr(info_or_values, "data", None)
    return data if isinstance(data, dict) else {}


def _validate_required_location_field(v: str, field_name: str) -> str:
    result = _validate_location(v, field_name)
    if result is None:
        raise ValueError(f"{field_name} cannot be empty")
    return result


def _validate_basic_info_years_experience(v: int) -> int:
    if v < 0:
        raise ValueError("Years of experience cannot be negative")
    if v > MAX_YEARS_EXPERIENCE:
        raise ValueError(
            f"Years of experience cannot exceed {MAX_YEARS_EXPERIENCE} years"
        )
    return v


def _validate_basic_info_phone(v: str) -> str:
    if not v:
        return ""
    t = v.strip()
    if len(t) > MAX_PHONE_LENGTH:
        raise ValueError(f"Phone cannot exceed {MAX_PHONE_LENGTH} characters")
    return t


def _validate_optional_profile_url(v: str, field_label: str) -> str:
    if not v or not str(v).strip():
        return ""
    _validate_profile_url_field(str(v), field_label)
    return str(v).strip()[:MAX_PROFILE_URL_LENGTH]


def _validate_employment_start_date(v: str) -> str:
    if not v:
        raise ValueError("Start date is required")

    start_date: str = v.strip()

    if not re.match(r"^\d{4}-\d{2}$", start_date):
        raise ValueError("Start date must be in YYYY-MM format (e.g., 2023-01)")

    try:
        year, month = map(int, start_date.split("-"))
    except ValueError:
        raise ValueError("Start date must be in YYYY-MM format (e.g., 2023-01)")

    if not (1900 <= year <= 2100):
        raise ValueError("Start date year must be between 1900 and 2100")

    if not (1 <= month <= 12):
        raise ValueError("Start date month must be between 01 and 12")

    parsed_date: datetime = datetime.strptime(start_date, "%Y-%m").replace(tzinfo=timezone.utc)
    current_date: datetime = datetime.now(timezone.utc)

    if parsed_date > current_date:
        raise ValueError("Start date cannot be in the future")

    return start_date


def _validate_employment_end_date(v: Optional[str], *_: Any) -> Optional[str]:
    if not v:
        return None

    end_date = v.strip()

    if end_date.lower() == "present":
        return "Present"

    if not re.match(r"^\d{4}-\d{2}$", end_date):
        raise ValueError('End date must be in YYYY-MM format or "Present"')
    try:
        parsed_end_date = datetime.strptime(end_date, "%Y-%m")
    except ValueError:
        raise ValueError('End date must be in YYYY-MM format or "Present"')
    if not (1900 <= parsed_end_date.year <= 2100):
        raise ValueError("End date year must be between 1900 and 2100")

    current_date = datetime.now(timezone.utc)
    max_future_date = datetime(current_date.year + 1, 12, 31, tzinfo=timezone.utc)
    parsed_end_date = parsed_end_date.replace(tzinfo=timezone.utc)
    if parsed_end_date > max_future_date:
        raise ValueError("End date cannot be more than 1 year in the future")

    return end_date


def _validate_employment_is_current(
    v: bool,
    info_or_values: Union[ValidationInfo, Dict[str, Any]],
) -> bool:
    if v:
        values = _validator_field_values(info_or_values)
        end_date = values.get("end_date")
        if end_date and end_date.strip().lower() not in ["present", ""]:
            raise ValueError(
                'If this is your current position, end date should be empty or "Present"'
            )
    return v


def _validate_work_experience_list(
    v: List["WorkExperienceItem"],
) -> List["WorkExperienceItem"]:
    if not v:
        return v

    current_positions = [exp for exp in v if exp.is_current]
    if len(current_positions) > 1:
        raise ValueError(
            "You can only have one current position. Please set is_current=True for only one position."
        )

    return v


def _validate_education_field_of_study(v: str) -> str:
    ft = _validate_professional_name(v, "Field of study")
    if len(ft) > MAX_FIELD_OF_STUDY_LENGTH:
        raise ValueError(f"Field of study cannot exceed {MAX_FIELD_OF_STUDY_LENGTH} characters")
    return ft


def _validate_education_start_date(v: str) -> str:
    if not v or not str(v).strip():
        raise ValueError("Start date is required")
    start_date = str(v).strip()
    if not re.match(r"^\d{4}-\d{2}$", start_date):
        raise ValueError("Start date must be in YYYY-MM format (e.g., 2023-01)")
    try:
        year, month = map(int, start_date.split("-"))
    except ValueError:
        raise ValueError("Start date must be in YYYY-MM format (e.g., 2023-01)")
    if not (1900 <= year <= 2100):
        raise ValueError("Start date year must be between 1900 and 2100")
    if not (1 <= month <= 12):
        raise ValueError("Start date month must be between 01 and 12")
    parsed_date: datetime = datetime.strptime(start_date, "%Y-%m").replace(tzinfo=timezone.utc)
    current_date: datetime = datetime.now(timezone.utc)
    if parsed_date > current_date:
        raise ValueError("Start date cannot be in the future")
    return start_date


def _validate_education_end_date(
    v: Optional[str],
    info_or_values: Union[ValidationInfo, Dict[str, Any]],
) -> Optional[str]:
    if not v:
        return None
    end_date = v.strip()
    if not re.match(r"^\d{4}-\d{2}$", end_date):
        raise ValueError("End date must be in YYYY-MM format")
    try:
        parsed_end_date = datetime.strptime(end_date, "%Y-%m")
    except ValueError:
        raise ValueError("End date must be in YYYY-MM format")
    if not (1900 <= parsed_end_date.year <= 2100):
        raise ValueError("End date year must be between 1900 and 2100")
    current_date = datetime.now(timezone.utc)
    max_future_date = datetime(current_date.year + 1, 12, 31, tzinfo=timezone.utc)
    parsed_end_date = parsed_end_date.replace(tzinfo=timezone.utc)
    if parsed_end_date > max_future_date:
        raise ValueError("End date cannot be more than 1 year in the future")
    start_raw = _validator_field_values(info_or_values).get("start_date")
    if start_raw and isinstance(start_raw, str):
        try:
            parsed_start = datetime.strptime(start_raw.strip(), "%Y-%m").replace(
                tzinfo=timezone.utc
            )
        except ValueError:
            pass  # unparseable start_date; skip cross-field check
        else:
            if parsed_end_date < parsed_start:
                raise ValueError("End date must not be before start date")
    return end_date


def _validate_education_is_current(
    v: bool,
    info_or_values: Union[ValidationInfo, Dict[str, Any]],
) -> bool:
    if v:
        end_date = _validator_field_values(info_or_values).get("end_date")
        if end_date and str(end_date).strip():
            raise ValueError("If currently enrolled, leave end date empty")
    return v


def _validate_skills_list(v: List[str]) -> List[str]:
    if not v:
        return v

    validated_skills: List[str] = []
    seen_skills: set = set()

    for skill in v:
        if not skill or not skill.strip():
            continue

        skill = skill.strip()

        if not re.match(SKILL_PATTERN, skill):
            raise ValueError(
                f'Skill "{skill}" contains invalid characters. Only letters, numbers, spaces, and common technical characters are allowed.'
            )

        if len(skill) > 100:
            raise ValueError(f'Skill "{skill[:40]}…" exceeds 100 characters')

        if len(skill.replace(" ", "")) < 2:
            continue

        skill_lower: str = skill.lower()
        if skill_lower in seen_skills:
            continue

        skill = re.sub(r"\s+", " ", skill)
        skill = skill.strip()

        validated_skills.append(skill)
        seen_skills.add(skill_lower)

    if v and not validated_skills:
        raise ValueError("At least one valid skill is required")
    return validated_skills


# =============================================================================
# ENUMS
# =============================================================================


class JobType(str, Enum):
    """Job type enum for career preferences."""

    FULL_TIME = "Full-time"
    PART_TIME = "Part-time"
    CONTRACT = "Contract"
    FREELANCE = "Freelance"
    INTERNSHIP = "Internship"


class WorkArrangement(str, Enum):
    """Work arrangement enum for career preferences."""

    ONSITE = "Onsite"
    REMOTE = "Remote"
    HYBRID = "Hybrid"


class CompanySize(str, Enum):
    """Company size enum for career preferences."""

    STARTUP = "Startup (1-10 employees)"
    SMALL = "Small (11-50 employees)"
    MEDIUM = "Medium (51-200 employees)"
    LARGE = "Large (201-1000 employees)"
    ENTERPRISE = "Enterprise (1000+ employees)"


class MaxTravelPreference(str, Enum):
    """Maximum travel requirement preference enum for career preferences."""

    NONE = "0"
    MINIMAL = "25"
    MODERATE = "50"
    FREQUENT = "75"
    EXTENSIVE = "100"


def _transform_career_preference_enums(v: Any, info: ValidationInfo) -> Any:
    if not v:
        return v

    enum_map = {
        "job_types": JobType,
        "work_arrangements": WorkArrangement,
        "desired_company_sizes": CompanySize,
        "max_travel_preference": MaxTravelPreference,
    }

    target_enum = enum_map.get(info.field_name)
    if not target_enum:
        return v

    def convert_value(val: Any) -> Any:
        if isinstance(val, str):
            try:
                return target_enum[val.upper().replace("-", "_")]
            except KeyError:
                try:
                    return target_enum(val)
                except ValueError:
                    return val
        return val

    if isinstance(v, list):
        return [convert_value(item) for item in v]
    return convert_value(v)


def _validate_desired_salary_range(v: Optional[Dict[str, int]]) -> Optional[Dict[str, int]]:
    if not v:
        return None

    unknown_keys = set(v) - {"min", "max"}
    if unknown_keys:
        raise ValueError(
            f"desired_salary_range only supports 'min' and 'max' (got: {', '.join(sorted(unknown_keys))})"
        )

    normalized: Dict[str, int] = {}
    for key in ("min", "max"):
        if key not in v:
            continue
        raw = v[key]
        if isinstance(raw, bool):
            raise ValueError(f"Salary {key} must be an integer")
        if isinstance(raw, int):
            amount = raw
        elif isinstance(raw, str):
            digits = re.sub(r"\D", "", raw.strip())
            if not digits:
                continue
            amount = int(digits)
        else:
            raise ValueError(f"Salary {key} must be an integer")
        if amount < 0:
            raise ValueError(f"Salary {key} must be positive")
        if amount > 2000000:
            raise ValueError(f"Salary {key} seems unreasonably high")
        normalized[key] = amount

    if "min" in normalized and "max" in normalized and normalized["min"] >= normalized["max"]:
        raise ValueError("Minimum salary must be less than maximum salary")

    return normalized or None


# =============================================================================
# REQUEST/RESPONSE MODELS
# =============================================================================


class BasicInfoRequest(BaseModel):
    """Basic information step request model."""

    city: str = Field(
        ...,
        min_length=MIN_LENGTH,
        max_length=MAX_LOCATION_LENGTH,
        description="City of residence",
    )
    state: str = Field(
        ...,
        min_length=MIN_LENGTH,
        max_length=MAX_LOCATION_LENGTH,
        description="State/province of residence",
    )
    country: str = Field(
        ...,
        min_length=MIN_LENGTH,
        max_length=MAX_LOCATION_LENGTH,
        description="Country of residence",
    )
    professional_title: str = Field(
        ...,
        min_length=MIN_LENGTH,
        max_length=MAX_TITLE_LENGTH,
        description="Professional title or headline",
    )
    years_experience: int = Field(
        ...,
        ge=0,
        le=MAX_YEARS_EXPERIENCE,
        description="Years of professional experience",
    )
    is_student: bool = Field(False, description="Whether user is currently a student")
    summary: str = Field(
        ...,
        min_length=MIN_LENGTH,
        max_length=MAX_SUMMARY_LENGTH,
        description="Professional summary or bio (resume-style overview of your background)",
    )
    phone: str = Field(
        default="",
        max_length=MAX_PHONE_LENGTH,
        description="Phone for applications (optional)",
    )
    linkedin_url: str = Field(default="", max_length=MAX_PROFILE_URL_LENGTH)
    github_url: str = Field(default="", max_length=MAX_PROFILE_URL_LENGTH)
    portfolio_url: str = Field(default="", max_length=MAX_PROFILE_URL_LENGTH)

    validate_city = field_validator("city")(
        lambda v: _validate_required_location_field(v, "City")
    )
    validate_state = field_validator("state")(
        lambda v: _validate_required_location_field(v, "State")
    )
    validate_country = field_validator("country")(
        lambda v: _validate_required_location_field(v, "Country")
    )
    validate_professional_title = field_validator("professional_title")(
        lambda v: _validate_professional_name(v, "Professional title")
    )
    validate_years_experience = field_validator("years_experience")(
        _validate_basic_info_years_experience
    )
    validate_summary = field_validator("summary")(
        lambda v: _validate_text_field(v, "Professional summary", MAX_SUMMARY_LENGTH)
    )
    validate_phone = field_validator("phone")(_validate_basic_info_phone)
    validate_linkedin_url = field_validator("linkedin_url")(
        lambda v: _validate_optional_profile_url(v, "LinkedIn URL")
    )
    validate_github_url = field_validator("github_url")(
        lambda v: _validate_optional_profile_url(v, "GitHub")
    )
    validate_portfolio_url = field_validator("portfolio_url")(
        lambda v: _validate_optional_profile_url(v, "Portfolio URL")
    )


class WorkExperienceItem(BaseModel):
    """Work experience item model."""

    company: str = Field(
        ...,
        min_length=MIN_LENGTH,
        max_length=MAX_COMPANY_LENGTH,
        description="Company or organization name",
    )
    job_title: str = Field(
        ...,
        min_length=MIN_LENGTH,
        max_length=MAX_TITLE_LENGTH,
        description="Job title or position held",
    )
    start_date: str = Field(
        ...,
        min_length=7,
        max_length=7,
        description="Employment start date in YYYY-MM format",
    )
    end_date: Optional[str] = Field(
        None,
        max_length=7,
        description="Employment end date in YYYY-MM format or 'Present' for current position",
    )
    description: Optional[str] = Field(
        None,
        min_length=MIN_LENGTH,
        max_length=MAX_DESCRIPTION_LENGTH,
        description="Job responsibilities and achievements",
    )
    is_current: bool = Field(False, description="Whether this is the current position")

    validate_company = field_validator("company")(
        lambda v: _validate_professional_name(v, "Company name")
    )
    validate_job_title = field_validator("job_title")(
        lambda v: _validate_professional_name(v, "Job title")
    )
    validate_start_date = field_validator("start_date")(_validate_employment_start_date)
    validate_end_date = field_validator("end_date")(_validate_employment_end_date)
    validate_description = field_validator("description")(
        lambda v: _validate_text_field(v, "Job description", 2000)
    )
    validate_is_current = field_validator("is_current")(_validate_employment_is_current)

    @model_validator(mode="after")
    def validate_end_after_start(self) -> "WorkExperienceItem":
        """End must not precede start; "Present" requires is_current."""
        end = self.end_date
        if end and end.strip().lower() == "present":
            if not self.is_current:
                raise ValueError(
                    'End date "Present" requires marking this as your current position'
                )
            return self
        if end and self.start_date:
            try:
                parsed_end = datetime.strptime(end.strip(), "%Y-%m").replace(
                    tzinfo=timezone.utc
                )
                parsed_start = datetime.strptime(
                    self.start_date.strip(), "%Y-%m"
                ).replace(tzinfo=timezone.utc)
            except ValueError:
                return self  # format errors already reported by field validators
            if parsed_end < parsed_start:
                raise ValueError("End date must not be before start date")
        return self


class WorkExperienceRequest(BaseModel):
    """Work experience step request model."""

    work_experience: List[WorkExperienceItem] = Field(
        default_factory=list,
        max_items=MAX_WORK_EXPERIENCE_ITEMS,
        description="List of work experience entries",
    )

    validate_work_experience = field_validator("work_experience")(
        _validate_work_experience_list
    )


class EducationItem(BaseModel):
    """Single education entry (school / degree / dates)."""

    institution: str = Field(
        ...,
        min_length=MIN_LENGTH,
        max_length=MAX_COMPANY_LENGTH,
        description="School or institution name",
    )
    degree: str = Field(
        ...,
        min_length=MIN_LENGTH,
        max_length=MAX_TITLE_LENGTH,
        description="Degree or qualification",
    )
    field_of_study: str = Field(
        ...,
        min_length=MIN_LENGTH,
        max_length=MAX_FIELD_OF_STUDY_LENGTH,
        description="Major or field of study (required)",
    )
    start_date: str = Field(
        ...,
        min_length=7,
        max_length=7,
        description="Start date in YYYY-MM format (required)",
    )
    end_date: Optional[str] = Field(
        None,
        max_length=7,
        description="End / graduation date in YYYY-MM format",
    )
    is_current: bool = Field(False, description="Currently enrolled")

    validate_institution = field_validator("institution")(
        lambda v: _validate_professional_name(v, "Institution")
    )
    validate_degree = field_validator("degree")(
        lambda v: _validate_professional_name(v, "Degree")
    )
    validate_field_of_study = field_validator("field_of_study")(_validate_education_field_of_study)
    validate_edu_start_date = field_validator("start_date")(_validate_education_start_date)
    validate_edu_end_date = field_validator("end_date")(_validate_education_end_date)
    validate_edu_is_current = field_validator("is_current")(_validate_education_is_current)

    @model_validator(mode="after")
    def validate_education_end_when_completed(self) -> "EducationItem":
        """Require graduation/end date unless the user marks Currently enrolled."""
        if not self.is_current:
            ed = self.end_date
            if ed is None or (isinstance(ed, str) and not str(ed).strip()):
                raise ValueError(
                    "End date is required unless you mark Currently enrolled"
                )
        return self


class EducationRequest(BaseModel):
    """Education step request model."""

    education: List[EducationItem] = Field(
        default_factory=list,
        max_items=MAX_EDUCATION_ITEMS,
        description="Education history entries",
    )


class SkillsQualificationsRequest(BaseModel):
    """Skills and qualifications step request model."""

    skills: List[str] = Field(
        default_factory=list,
        min_items=MIN_SKILLS_ITEMS,
        max_items=MAX_SKILLS_ITEMS,
        description="List of professional skills",
    )

    validate_skills_list = field_validator("skills")(_validate_skills_list)


class CareerPreferencesRequest(BaseModel):
    """Career preferences step request model."""

    desired_salary_range: Optional[Dict[str, int]] = Field(
        None, description="Optional minimum and/or maximum salary expectations"
    )
    desired_company_sizes: List[CompanySize] = Field(
        default_factory=list,
        min_items=MIN_COMPANY_SIZE_ITEMS,
        max_items=MAX_COMPANY_SIZE_ITEMS,
        description="List of preferred company sizes",
    )
    job_types: List[JobType] = Field(
        default_factory=list,
        min_items=MIN_JOB_TYPE_ITEMS,
        max_items=MAX_JOB_TYPE_ITEMS,
        description="List of preferred employment types",
    )
    work_arrangements: List[WorkArrangement] = Field(
        default_factory=list,
        min_items=MIN_WORK_ARRANGEMENT_ITEMS,
        max_items=MAX_WORK_ARRANGEMENT_ITEMS,
        description="List of preferred work arrangements",
    )
    willing_to_relocate: bool = Field(
        False, description="Whether user is willing to relocate for a job"
    )
    requires_visa_sponsorship: bool = Field(
        False, description="Whether user requires visa sponsorship"
    )
    work_authorization: Optional[str] = Field(
        default=None,
        description=(
            "no_work_authorization | has_work_authorization | "
            "us_lawful_permanent_resident | us_citizen"
        ),
    )
    has_security_clearance: bool = Field(
        False, description="Whether user has security clearance"
    )
    max_travel_preference: MaxTravelPreference = Field(
        MaxTravelPreference.NONE,
        description="Maximum travel percentage user is willing to accept",
    )

    transform_enums = field_validator(
        "job_types",
        "work_arrangements",
        "desired_company_sizes",
        "max_travel_preference",
        mode="before",
    )(_transform_career_preference_enums)
    validate_desired_salary_range = field_validator("desired_salary_range")(
        _validate_desired_salary_range
    )

    @model_validator(mode="after")
    def _normalize_work_authorization(self) -> "CareerPreferencesRequest":
        raw = self.work_authorization
        if raw is None or (isinstance(raw, str) and not str(raw).strip()):
            object.__setattr__(self, "work_authorization", None)
            return self
        wa = str(raw).strip().lower()
        if wa not in _VALID_WORK_AUTHORIZATION:
            raise ValueError(
                "work_authorization must be one of: "
                "no_work_authorization, has_work_authorization, "
                "us_lawful_permanent_resident, us_citizen"
            )
        object.__setattr__(self, "work_authorization", wa)
        return self


class ProfileStatusResponse(BaseModel):
    """Profile completion status response."""

    profile_completed: bool = Field(..., description="Whether profile is completed")
    completion_percentage: int = Field(..., description="Completion percentage")
    completed_steps: List[str] = Field(..., description="List of completed steps")
    missing_steps: List[str] = Field(..., description="List of missing steps")
    next_step: Optional[str] = Field(None, description="Next recommended step")


class ProfileDataResponse(BaseModel):
    """Complete profile data response."""

    user_info: Dict[str, Any] = Field(
        ...,
        description="Authentication data (id, email, full_name, created_at, auth_method)",
    )
    profile_data: Dict[str, Any] = Field(
        ..., description="Complete profile data from user_profiles table"
    )
    completion_status: ProfileStatusResponse = Field(
        ..., description="Profile completion status"
    )


# =============================================================================
# RESUME PARSING ENDPOINT
# =============================================================================


class ResumeParseResponse(BaseModel):
    """Response model for resume parsing endpoint."""

    success: bool = Field(..., description="Whether parsing was successful")
    data: Optional[Dict[str, Any]] = Field(
        None, description="Parsed profile data from resume"
    )
    message: str = Field(..., description="Status message")
    confidence: Optional[str] = Field(
        None, description="Parsing confidence: HIGH, MEDIUM, or LOW"
    )
    processing_time: Optional[float] = Field(
        None, description="Time taken to parse in seconds"
    )


_MIME_BY_RESUME_EXT: Dict[str, str] = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "txt": "text/plain; charset=utf-8",
}


def _merge_resume_contact_into_profile_if_empty(
    prof: UserProfileModel,
    parsed: Dict[str, Any],
) -> None:
    """Fill phone / profile URLs from resume parse only when DB fields are empty."""
    p_phone = parsed.get("phone")
    if isinstance(p_phone, str) and p_phone.strip() and not (prof.phone and prof.phone.strip()):
        prof.phone = p_phone.strip()[:MAX_PHONE_LENGTH]

    for fld in ("linkedin_url", "github_url", "portfolio_url"):
        val = parsed.get(fld)
        if not isinstance(val, str) or not val.strip():
            continue
        cur = getattr(prof, fld)
        if cur and str(cur).strip():
            continue
        try:
            _validate_profile_url_field(val, fld)
        except ValueError:
            continue
        setattr(prof, fld, val.strip()[:MAX_PROFILE_URL_LENGTH])


async def _upsert_user_resume_asset(
    db: AsyncSession,
    user_id: uuid.UUID,
    content: bytes,
    filename: str,
    file_extension: str,
) -> None:
    """Write bytes to disk and upsert ``user_resume_assets`` (one row per user)."""
    base_dir = settings.user_resume_storage_dir
    rel, _sha_hex, _ext = save_resume_bytes(base_dir, user_id, content, filename)
    mime = _MIME_BY_RESUME_EXT.get(file_extension, "application/octet-stream")
    res = await db.execute(select(UserResumeAsset).where(UserResumeAsset.user_id == user_id))
    row = res.scalar_one_or_none()
    safe_name = (filename or "resume")[:255]
    if row:
        delete_resume_file(base_dir, row.storage_relative_path)
        row.storage_relative_path = rel
        row.original_filename = safe_name
        row.mime_type = mime[:100]
        row.byte_size = len(content)
        row.updated_at = datetime.now(timezone.utc)
    else:
        db.add(
            UserResumeAsset(
                user_id=user_id,
                storage_relative_path=rel,
                original_filename=safe_name,
                mime_type=mime[:100],
                byte_size=len(content),
            )
        )


@router.post("/parse-resume", response_model=ResumeParseResponse)
async def parse_resume_endpoint(
    resume: UploadFile = File(..., description="Resume file (PDF, DOCX, or TXT)"),
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
):
    """Parse a resume file and extract structured profile data."""
    try:
        user_id = get_user_id_from_token(current_user)

        # Rate limit: 10 parse attempts per hour (LLM + CPU-heavy operation)
        is_allowed, _remaining = await check_rate_limit(
            identifier=f"parse_resume:{user_id}",
            limit=10,
            window_seconds=3600,
        )
        if not is_allowed:
            raise rate_limit_error("Too many resume parse attempts. Please try again later.", retry_after=3600)

        # Validate file shape before API key — users should see format errors even when BYOK/server key is missing.
        if not resume.filename:
            raise validation_error("Filename is required")

        file_extension = resume.filename.lower().split(".")[-1]
        if file_extension == "doc":
            raise validation_error(_LEGACY_DOC_USER_MSG)
        if file_extension not in SUPPORTED_EXTENSIONS:
            raise validation_error(f"Unsupported file format. Supported formats: {', '.join(SUPPORTED_EXTENSIONS)}")

        # Bound the read at limit+1 so an oversized upload is rejected
        # without materializing the whole body in memory first.
        content = await resume.read(MAX_RESUME_SIZE_BYTES + 1)

        if not content:
            raise validation_error("Uploaded file is empty")

        if len(content) > MAX_RESUME_SIZE_BYTES:
            raise APIError(ErrorCode.VALIDATION_ERROR, f"File is too large. Maximum size is {MAX_RESUME_SIZE_BYTES // (1024 * 1024)} MB.", status_code=413)

        # Validate actual file content matches the declared extension (prevents spoofing)
        expected_magic = _RESUME_MAGIC.get(file_extension)
        if expected_magic is not None and not content.startswith(expected_magic):
            if content.startswith(_MS_WORD_DOC_MAGIC_PREFIX):
                raise validation_error(_LEGACY_DOC_USER_MSG)
            raise validation_error(
                "File content does not match the declared type (e.g. renamed file). "
                "Use a real PDF, Word .docx, or UTF-8 text file."
            )
        if file_extension == "txt":
            try:
                content.decode("utf-8")
            except UnicodeDecodeError:
                raise validation_error("TXT files must be UTF-8 encoded.")

        # Resolve per-user LLM credentials (provider + BYOK / Ollama)
        from utils.llm_context import require_user_llm_context

        user_result = await db.execute(select(User).where(User.id == user_id))
        user_record = user_result.scalar_one_or_none()
        _u, llm_ctx, _p = await require_user_llm_context(
            db, user_id, user=user_record
        )
        user_api_key = llm_ctx.user_api_key

        logger.info('Parsing resume for user %s: %s (%d bytes)', sanitize_log_value(current_user.get("id")), sanitize_log_value(resume.filename), len(content))

        # parse_resume_from_file is async: to_thread returns its coroutine
        # (or a plain dict if the callee ever becomes sync), so unwrap either.
        _parsed_or_coro = await asyncio.to_thread(
            parse_resume_from_file,
            content,
            resume.filename,
            user_api_key=user_api_key,
            llm_provider=llm_ctx.provider,
        )
        parsed_data = (
            await _parsed_or_coro if hasattr(_parsed_or_coro, "__await__") else _parsed_or_coro
        )

        try:
            await _upsert_user_resume_asset(
                db,
                user_id,
                content,
                resume.filename or "resume.dat",
                file_extension,
            )
            prof_r = await db.execute(select(UserProfileModel).where(UserProfileModel.user_id == user_id))
            prof = prof_r.scalar_one_or_none()
            if prof:
                _merge_resume_contact_into_profile_if_empty(prof, parsed_data)
                prof.updated_at = datetime.now(timezone.utc)
            await db.commit()
            await invalidate_user_profile(str(user_id))
        except Exception as merge_err:
            await db.rollback()
            logger.warning(
                "Resume parse succeeded but persist/merge failed: %s",
                sanitize_log_value(str(merge_err)),
                exc_info=True,
            )

        return ResumeParseResponse(
            success=True,
            data=parsed_data,
            message="Resume parsed successfully",
            confidence=parsed_data.get("parsing_confidence", "MEDIUM"),
            processing_time=parsed_data.get("processing_time", 0),
        )

    except HTTPException:
        raise

    except ValueError as ve:
        logger.warning("Resume parsing validation error: %s", sanitize_log_value(str(ve)))
        raise validation_error(str(ve))

    except Exception as e:
        logger.error("Resume parsing failed: %s", sanitize_log_value(str(e)), exc_info=True)
        raise internal_error("Failed to parse resume. Please try again or enter your information manually.")


@router.get("/resume")
async def download_stored_resume(
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
):
    """Download the user's stored resume file (from parse-resume or future uploads)."""
    user_id = get_user_id_from_token(current_user)
    res = await db.execute(select(UserResumeAsset).where(UserResumeAsset.user_id == user_id))
    row = res.scalar_one_or_none()
    if not row:
        raise not_found_error(resource_type="Stored resume")
    try:
        path = resume_absolute_path(settings.user_resume_storage_dir, row.storage_relative_path)
    except ValueError as e:
        logger.warning(
            "Invalid resume storage path for user %s: %s",
            sanitize_log_value(user_id),
            sanitize_log_value(e),
        )
        raise not_found_error(resource_type="Stored resume")
    if not path.is_file():
        raise not_found_error(resource_type="Stored resume")
    return FileResponse(
        str(path),
        media_type=row.mime_type or "application/octet-stream",
        filename=row.original_filename or "resume",
    )


@router.delete("/resume")
async def delete_stored_resume(
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
):
    """Remove stored resume file metadata and on-disk bytes."""
    user_id = get_user_id_from_token(current_user)
    res = await db.execute(select(UserResumeAsset).where(UserResumeAsset.user_id == user_id))
    row = res.scalar_one_or_none()
    if not row:
        raise not_found_error(resource_type="Stored resume")
    delete_resume_file(settings.user_resume_storage_dir, row.storage_relative_path)
    await db.execute(sa_delete(UserResumeAsset).where(UserResumeAsset.user_id == user_id))
    await db.commit()
    await invalidate_user_profile(str(user_id))
    return {"message": "Resume file deleted"}


# =============================================================================
# API ENDPOINTS
# =============================================================================


@router.get("/")
async def get_profile_data(
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
):
    """Get complete user profile data with Redis caching."""
    try:
        user_id = get_user_id_from_token(current_user)
        user_id_str = str(user_id)

        # Try to get from cache first
        cached_profile = await get_cached_user_profile(user_id_str)
        if cached_profile:
            logger.debug(
                'Profile cache hit for user %s...',
                sanitize_log_value(sanitize_log_value(user_id_str)[:8]),
            )
            return cached_profile

        # Get user profile from database
        result = await db.execute(
            select(UserProfileModel).where(UserProfileModel.user_id == user_id)
        )
        user_profile = result.scalar_one_or_none()

        if not user_profile:
            logger.info(
                "No profile found for user %s, creating empty profile",
                sanitize_log_value(str(user_id)),
            )
            # Create empty profile
            user_profile = UserProfileModel(
                user_id=user_id,
            )
            db.add(user_profile)
            await db.commit()
            await db.refresh(user_profile)

        # Get completion status
        completion_status = await get_profile_completion_status(
            user_id, user_profile, db
        )

        # Prepare user info
        user_info = {
            "id": current_user["id"],
            "email": current_user["email"],
            "full_name": current_user["full_name"],
            "auth_method": current_user["auth_method"],
            "profile_completed": current_user["profile_completed"],
            "has_google_linked": current_user.get("has_google_linked", False),
            "has_password": current_user.get("has_password", True),
            "created_at": current_user["created_at"],
            "updated_at": current_user["updated_at"],
            "last_login": current_user["last_login"],
        }

        # Profile data structure
        profile_data = user_profile.to_dict() if user_profile else {}
        resume_q = await db.execute(select(UserResumeAsset).where(UserResumeAsset.user_id == user_id))
        resume_row = resume_q.scalar_one_or_none()
        if resume_row:
            profile_data["resume_file"] = {"has_file": True, **resume_row.to_dict()}
        else:
            profile_data["resume_file"] = {"has_file": False}

        response_data = {
            "user_info": serialize_object_for_json(user_info),
            "profile_data": serialize_object_for_json(profile_data),
            "completion_status": serialize_object_for_json(completion_status),
        }

        # Cache the response
        await cache_user_profile(user_id_str, response_data)

        return response_data

    except HTTPException:
        raise

    except Exception as e:
        logger.error("Failed to get profile data: %s", sanitize_log_value(str(e)), exc_info=True)
        raise internal_error("Failed to get profile data")


@router.put("/basic-info")
async def update_basic_info(
    basic_info: BasicInfoRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
):
    """Update basic user information (Step 1 of profile setup)."""
    try:
        user_id = get_user_id_from_token(current_user)

        # Check if profile exists
        result = await db.execute(
            select(UserProfileModel).where(UserProfileModel.user_id == user_id)
        )
        user_profile = result.scalar_one_or_none()

        if user_profile:
            # Update existing profile
            user_profile.city = basic_info.city
            user_profile.state = basic_info.state
            user_profile.country = basic_info.country
            user_profile.professional_title = basic_info.professional_title
            user_profile.years_experience = basic_info.years_experience
            user_profile.is_student = basic_info.is_student
            user_profile.summary = basic_info.summary
            user_profile.phone = _blank_to_none(basic_info.phone)
            user_profile.linkedin_url = _blank_to_none(basic_info.linkedin_url)
            user_profile.github_url = _blank_to_none(basic_info.github_url)
            user_profile.portfolio_url = _blank_to_none(basic_info.portfolio_url)
            user_profile.updated_at = datetime.now(timezone.utc)
        else:
            # Create new profile
            user_profile = UserProfileModel(
                user_id=user_id,
                city=basic_info.city,
                state=basic_info.state,
                country=basic_info.country,
                professional_title=basic_info.professional_title,
                years_experience=basic_info.years_experience,
                is_student=basic_info.is_student,
                summary=basic_info.summary,
                phone=_blank_to_none(basic_info.phone),
                linkedin_url=_blank_to_none(basic_info.linkedin_url),
                github_url=_blank_to_none(basic_info.github_url),
                portfolio_url=_blank_to_none(basic_info.portfolio_url),
            )
            db.add(user_profile)

        await db.commit()
        
        # Invalidate profile cache
        await invalidate_user_profile(str(user_id))
        
        logger.info("Updated basic info for user: %s", _log_user_email(current_user))

        return {"message": "Basic information updated successfully"}

    except HTTPException:
        raise
    except Exception as e:
        await db.rollback()
        logger.error("Failed to update basic info: %s", sanitize_log_value(str(e)), exc_info=True)
        raise internal_error("Failed to update basic information")


@router.put("/work-experience")
async def update_work_experience(
    work_data: WorkExperienceRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
):
    """Update work experience (Step 2 of profile setup)."""
    try:
        user_id = get_user_id_from_token(current_user)

        # Convert to dict format for storage
        work_experience = [exp.model_dump() for exp in work_data.work_experience]

        # Get or create profile
        result = await db.execute(
            select(UserProfileModel).where(UserProfileModel.user_id == user_id)
        )
        user_profile = result.scalar_one_or_none()

        if user_profile:
            user_profile.work_experience = work_experience
            flag_modified(user_profile, "work_experience")
            user_profile.updated_at = datetime.now(timezone.utc)
        else:
            user_profile = UserProfileModel(
                user_id=user_id,
                work_experience=work_experience,
            )
            db.add(user_profile)

        await db.commit()
        
        # Invalidate profile cache
        await invalidate_user_profile(str(user_id))

        logger.info('Updated work experience for user: %s - %s entries', _log_user_email(current_user), sanitize_log_value(len(work_experience)))

        current_positions = [
            exp for exp in work_experience if exp.get("is_current", False)
        ]

        return {
            "message": "Work experience updated successfully",
            "summary": {
                "total_entries": len(work_experience),
                "current_positions": len(current_positions),
                "has_experience": len(work_experience) > 0,
            },
        }

    except HTTPException:
        raise
    except Exception as e:
        await db.rollback()
        logger.error(
            "Failed to update work experience for user %s: %s", _log_user_email(current_user), sanitize_log_value(str(e)),
            exc_info=True,
        )
        raise internal_error("Failed to update work experience")


@router.put("/education")
async def update_education(
    edu_data: EducationRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
):
    """Update education history (Step 3 of profile setup)."""
    try:
        user_id = get_user_id_from_token(current_user)
        education = [row.model_dump() for row in edu_data.education]

        result = await db.execute(
            select(UserProfileModel).where(UserProfileModel.user_id == user_id)
        )
        user_profile = result.scalar_one_or_none()

        if user_profile:
            user_profile.education = education
            flag_modified(user_profile, "education")
            user_profile.updated_at = datetime.now(timezone.utc)
        else:
            user_profile = UserProfileModel(
                user_id=user_id,
                education=education,
            )
            db.add(user_profile)

        await db.commit()

        await invalidate_user_profile(str(user_id))

        logger.info('Updated education for user: %s — %s entries', _log_user_email(current_user), sanitize_log_value(len(education)))

        return {
            "message": "Education updated successfully",
            "summary": {
                "total_entries": len(education),
                "has_education": len(education) > 0,
            },
        }

    except HTTPException:
        raise
    except Exception as e:
        await db.rollback()
        logger.error(
            "Failed to update education for user %s: %s", _log_user_email(current_user), sanitize_log_value(str(e)),
            exc_info=True,
        )
        raise internal_error("Failed to update education")


@router.put("/skills-qualifications")
async def update_skills_qualifications(
    skills_data: SkillsQualificationsRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
):
    """Update skills and qualifications (Step 4 of profile setup)."""
    try:
        user_id = get_user_id_from_token(current_user)

        # Get or create profile
        result = await db.execute(
            select(UserProfileModel).where(UserProfileModel.user_id == user_id)
        )
        user_profile = result.scalar_one_or_none()

        if user_profile:
            user_profile.skills = skills_data.skills
            flag_modified(user_profile, "skills")
            user_profile.updated_at = datetime.now(timezone.utc)
        else:
            user_profile = UserProfileModel(
                user_id=user_id,
                skills=skills_data.skills,
            )
            db.add(user_profile)

        await db.commit()
        
        # Invalidate profile cache
        await invalidate_user_profile(str(user_id))

        logger.info('Updated skills and qualifications for user: %s', _log_user_email(current_user))

        return {"message": "Skills and qualifications updated successfully"}

    except HTTPException:
        raise
    except Exception as e:
        await db.rollback()
        logger.error("Failed to update skills and qualifications: %s", sanitize_log_value(str(e)), exc_info=True)
        raise internal_error("Failed to update skills and qualifications")


@router.put("/career-preferences")
async def update_career_preferences(
    preferences: CareerPreferencesRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
):
    """Update career preferences (Step 5 of profile setup)."""
    try:
        user_id = get_user_id_from_token(current_user)

        # Get or create profile
        result = await db.execute(
            select(UserProfileModel).where(UserProfileModel.user_id == user_id)
        )
        user_profile = result.scalar_one_or_none()

        # Convert enums to values
        job_types = [jt.value for jt in preferences.job_types] if preferences.job_types else []
        work_arrangements = [wa.value for wa in preferences.work_arrangements] if preferences.work_arrangements else []
        company_sizes = [cs.value for cs in preferences.desired_company_sizes] if preferences.desired_company_sizes else []
        max_travel = preferences.max_travel_preference.value if preferences.max_travel_preference else None

        if user_profile:
            user_profile.desired_salary_range = preferences.desired_salary_range
            user_profile.job_types = job_types
            user_profile.work_arrangements = work_arrangements
            user_profile.desired_company_sizes = company_sizes
            user_profile.willing_to_relocate = preferences.willing_to_relocate
            user_profile.requires_visa_sponsorship = preferences.requires_visa_sponsorship
            user_profile.work_authorization = preferences.work_authorization
            user_profile.has_security_clearance = preferences.has_security_clearance
            user_profile.max_travel_preference = max_travel
            user_profile.updated_at = datetime.now(timezone.utc)
            for _f in ("desired_salary_range", "job_types", "work_arrangements", "desired_company_sizes"):
                flag_modified(user_profile, _f)
        else:
            user_profile = UserProfileModel(
                user_id=user_id,
                desired_salary_range=preferences.desired_salary_range,
                job_types=job_types,
                work_arrangements=work_arrangements,
                desired_company_sizes=company_sizes,
                willing_to_relocate=preferences.willing_to_relocate,
                requires_visa_sponsorship=preferences.requires_visa_sponsorship,
                work_authorization=preferences.work_authorization,
                has_security_clearance=preferences.has_security_clearance,
                max_travel_preference=max_travel,
            )
            db.add(user_profile)

        await db.commit()
        
        # Invalidate profile cache
        await invalidate_user_profile(str(user_id))

        logger.info("Updated career preferences for user: %s", _log_user_email(current_user))

        return {"message": "Career preferences updated successfully"}

    except HTTPException:
        raise
    except Exception as e:
        await db.rollback()
        logger.error("Failed to update career preferences: %s", sanitize_log_value(str(e)), exc_info=True)
        raise internal_error("Failed to update career preferences")


# =============================================================================
# PROFILE COMPLETION ENDPOINT
# =============================================================================


@router.post("/complete")
async def complete_profile(
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
):
    """
    Mark user profile as complete after all sections are filled.
    
    This endpoint validates that all required sections are complete
    and updates the user's profile_completed flag.
    """
    try:
        user_id = get_user_id_from_token(current_user)

        # Get user profile to check completion
        result = await db.execute(
            select(UserProfileModel).where(UserProfileModel.user_id == user_id)
        )
        user_profile = result.scalar_one_or_none()

        if not user_profile:
            raise validation_error("Profile data not found. Please complete all profile sections first.")

        # Check all required sections are complete
        basic_complete = _check_basic_info_completion(user_profile)
        work_complete = _check_work_experience_completion(user_profile)
        education_complete = _check_education_completion(user_profile)
        skills_complete = _check_skills_qualifications_completion(user_profile)
        preferences_complete = _check_career_preferences_completion(user_profile)

        if not all(
            [
                basic_complete,
                work_complete,
                education_complete,
                skills_complete,
                preferences_complete,
            ]
        ):
            missing = []
            if not basic_complete:
                missing.append("Basic Info")
            if not work_complete:
                missing.append("Work Experience")
            if not education_complete:
                missing.append("Education")
            if not skills_complete:
                missing.append("Skills")
            if not preferences_complete:
                missing.append("Career Preferences")
            
            raise validation_error(f"Please complete the following sections: {', '.join(missing)}")

        # Update user's profile_completed flag
        await db.execute(
            update(User)
            .where(User.id == user_id)
            .values(
                profile_completed=True,
                updated_at=datetime.now(timezone.utc),
            )
        )
        await db.commit()

        # Invalidate profile cache
        await invalidate_user_profile(str(user_id))

        logger.info("Profile marked as complete for user: %s", _log_user_email(current_user))

        return {
            "success": True,
            "message": "Profile completed successfully!",
            "profile_completed": True,
        }

    except HTTPException:
        raise
    except Exception as e:
        await db.rollback()
        logger.error("Failed to complete profile: %s", sanitize_log_value(str(e)), exc_info=True)
        raise internal_error("Failed to complete profile")


# =============================================================================
# API KEY MANAGEMENT ENDPOINTS
# =============================================================================


class ApiKeyRequest(BaseModel):
    """Request model for setting / validating a provider API key."""

    api_key: str = Field(
        ...,
        min_length=12,
        max_length=512,
        description="The API key to store or validate",
    )
    provider: Optional[str] = Field(
        None,
        max_length=32,
        description="LLM provider: gemini | openai | anthropic | deepseek | glm | meta | kimi | huggingface | custom (defaults to gemini)",
    )


class ProviderKeyStatus(BaseModel):
    """Per-provider key presence."""

    has_key: bool
    key_preview: Optional[str] = None


class ApiKeyStatusResponse(BaseModel):
    """Response model for API key / AI setup status."""

    has_user_key: bool = Field(
        ...,
        description="Whether the user is ready to run LLM (BYOK/Ollama)",
    )
    has_api_key: bool = Field(
        ...,
        description="Alias for has_user_key (backward compatible)",
    )
    has_credentials: bool = Field(
        ...,
        description="True when resolve_user_llm_context is ready",
    )
    preferred_provider: Optional[str] = Field(
        None, description="User's chosen LLM provider, or null if unset"
    )
    key_preview: Optional[str] = Field(
        None,
        description="Masked preview of the active provider key (if any)",
    )
    providers: Dict[str, ProviderKeyStatus] = Field(
        default_factory=dict,
        description="Per-provider key status",
    )
    models: Dict[str, List[str]] = Field(
        default_factory=dict,
        description="Selectable model ids per provider",
    )


def _mask_key_preview(decrypted_key: str) -> str:
    """Return a masked preview of a decrypted API key."""
    if len(decrypted_key) > 8:
        return f"{decrypted_key[:4]}...{decrypted_key[-4:]}"
    return "****"


def _normalize_key_provider(raw: Optional[str]) -> str:
    """Normalize API-key provider; default gemini for backward compatibility."""
    from utils.llm.errors import LLMError
    from utils.llm.registry import normalize_provider_name

    if not raw or not str(raw).strip():
        return "gemini"
    try:
        name = normalize_provider_name(str(raw))
    except LLMError:
        # normalize_provider_name raises for names outside the allowlist;
        # at this API boundary that's a client error (422), not a 500.
        raise validation_error(f"Unsupported provider: {raw}")
    if name == "ollama":
        raise validation_error("Ollama does not use an API key")
    # normalize_provider_name already rejects names outside the allowlist
    # (with LLMError, translated above), so no second check is needed here.
    return name


@router.get("/api-key/status", response_model=ApiKeyStatusResponse)
async def get_api_key_status(
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
) -> ApiKeyStatusResponse:
    """
    Return AI setup status: preferred provider, per-provider keys, model lists.
    """
    try:
        from utils.llm.availability import (
            decrypt_user_key_for_provider,
            resolve_user_llm_context,
            user_has_key_for_provider,
        )
        from utils.llm.models import models_payload
        from utils.llm_preferences import load_workflow_preferences

        user_id = get_user_id_from_token(current_user)

        result = await db.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
        if not user:
            raise not_found_error("User not found")

        prefs = await load_workflow_preferences(db, user_id)
        ctx = resolve_user_llm_context(user, prefs)

        providers_status: Dict[str, ProviderKeyStatus] = {}
        for pname in (
            "gemini",
            "openai",
            "anthropic",
            "deepseek",
            "glm",
            "meta",
            "kimi",
            "huggingface",
            "custom",
            "ollama",
        ):
            if pname == "ollama":
                providers_status[pname] = ProviderKeyStatus(has_key=True, key_preview=None)
                continue
            has_key = user_has_key_for_provider(user, pname)
            preview = None
            if has_key:
                try:
                    decrypted = decrypt_user_key_for_provider(user, pname)
                    preview = _mask_key_preview(decrypted) if decrypted else "(invalid)"
                except Exception:
                    preview = "(invalid)"
            providers_status[pname] = ProviderKeyStatus(
                has_key=has_key, key_preview=preview
            )

        preferred = ctx.provider if ctx.provider else (
            prefs.preferred_provider if prefs else None
        )
        key_preview = None
        if preferred and preferred != "ollama":
            key_preview = providers_status.get(
                preferred, ProviderKeyStatus(has_key=False)
            ).key_preview

        return ApiKeyStatusResponse(
            has_user_key=ctx.ready,
            has_api_key=ctx.ready,
            has_credentials=ctx.ready,
            preferred_provider=preferred or None,
            key_preview=key_preview,
            providers=providers_status,
            models=models_payload(),
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to get API key status: %s", sanitize_log_value(str(e)), exc_info=True)
        raise internal_error("Failed to get API key status")


@router.post("/api-key")
async def set_api_key(
    request: ApiKeyRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
):
    """
    Set or update a BYOK API key for the given provider.

    The key is encrypted before storage and never logged.
    """
    reject_pat_auth(current_user, "change API keys")
    try:
        from utils.anthropic_api_key_format import validate_anthropic_api_key
        from utils.llm.availability import encrypted_key_attr_for_provider
        from utils.openai_api_key_format import validate_openai_api_key

        user_id = get_user_id_from_token(current_user)
        provider = _normalize_key_provider(request.provider)
        key = request.api_key.strip()

        if provider == "gemini":
            if not validate_gemini_api_key(key):
                raise validation_error(
                    "Invalid API key format. Please check your Gemini API key."
                )
        elif provider == "openai":
            if not validate_openai_api_key(key):
                raise validation_error(
                    "Invalid API key format. OpenAI keys usually start with sk-."
                )
        elif provider == "anthropic":
            if not validate_anthropic_api_key(key):
                raise validation_error(
                    "Invalid API key format. Anthropic keys usually start with sk-ant-."
                )
        elif provider == "deepseek":
            # DeepSeek keys are sk-<hex>, same loose shape as OpenAI keys.
            if not validate_openai_api_key(key):
                raise validation_error(
                    "Invalid API key format. DeepSeek keys usually start with sk-."
                )
        elif provider == "glm":
            # Z.ai keys are dotted id.secret pairs; live validation will verify.
            if len(key) < 8:
                raise validation_error("Invalid API key format. Please check your Z.ai API key.")
        elif provider == "kimi":
            # Moonshot keys are sk-… like OpenAI keys.
            if not validate_openai_api_key(key):
                raise validation_error(
                    "Invalid API key format. Moonshot keys usually start with sk-."
                )
        elif provider == "huggingface":
            if not key.startswith("hf_"):
                raise validation_error(
                    "Invalid API key format. Hugging Face tokens usually start with hf_."
                )
        elif provider == "meta":
            if len(key) < 8:
                raise validation_error("Invalid API key format. Please check your Meta API key.")
        elif provider == "custom":
            if len(key) < 12:
                raise validation_error(
                    "Custom AI API key must contain at least 12 characters."
                )

        encrypted_key = encrypt_api_key(key)
        attr = encrypted_key_attr_for_provider(provider)
        if not attr:
            raise validation_error(f"Unsupported provider: {provider}")

        await db.execute(
            update(User)
            .where(User.id == user_id)
            .values(
                **{attr: encrypted_key, "updated_at": datetime.now(timezone.utc)}
            )
        )

        # Saving a key for a provider also activates that provider
        prefs_result = await db.execute(
            select(UserWorkflowPreferences).where(
                UserWorkflowPreferences.user_id == user_id
            )
        )
        prefs_row = prefs_result.scalar_one_or_none()
        if prefs_row is None:
            prefs_row = UserWorkflowPreferences(
                user_id=user_id,
                preferred_provider=provider,
                preferred_model=None,
            )
            db.add(prefs_row)
        else:
            if prefs_row.preferred_provider != provider:
                prefs_row.preferred_model = None
            prefs_row.preferred_provider = provider

        await db.commit()

        await invalidate_user_profile(str(user_id))
        await invalidate_user_llm_cache(str(user_id))

        logger.info(
            "API key updated for user=%s provider=%s",
            _log_user_email(current_user),
            sanitize_log_value(provider),
        )

        return {"message": "API key saved successfully", "provider": provider}

    except HTTPException:
        raise
    except ValueError as e:
        raise validation_error(str(e))
    except Exception as e:
        await db.rollback()
        logger.error("Failed to save API key: %s", sanitize_log_value(str(e)), exc_info=True)
        raise internal_error("Failed to save API key")


@router.delete("/api-key")
async def delete_api_key(
    provider: Optional[str] = None,
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
):
    """
    Delete the user's stored API key for a provider (query ``?provider=``).
    """
    reject_pat_auth(current_user, "change API keys")
    try:
        from utils.llm.availability import encrypted_key_attr_for_provider

        user_id = get_user_id_from_token(current_user)
        resolved = _normalize_key_provider(provider)
        attr = encrypted_key_attr_for_provider(resolved)
        if not attr:
            raise validation_error(f"Unsupported provider: {resolved}")

        await db.execute(
            update(User)
            .where(User.id == user_id)
            .values(**{attr: None, "updated_at": datetime.now(timezone.utc)})
        )
        await db.commit()

        await invalidate_user_profile(str(user_id))
        await invalidate_user_llm_cache(str(user_id))

        logger.info(
            "API key deleted for user=%s provider=%s",
            _log_user_email(current_user),
            sanitize_log_value(resolved),
        )

        return {"message": "API key deleted successfully", "provider": resolved}

    except HTTPException:
        raise
    except Exception as e:
        await db.rollback()
        logger.error("Failed to delete API key: %s", sanitize_log_value(str(e)), exc_info=True)
        raise internal_error("Failed to delete API key")


@router.post("/api-key/validate")
async def validate_api_key_endpoint(
    request: ApiKeyRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """
    Validate an API key by making a lightweight provider API call (does not save).
    """
    try:
        import httpx

        from utils.anthropic_api_key_format import validate_anthropic_api_key
        from utils.llm.constants import HTTP_CONNECT_TIMEOUT
        from utils.openai_api_key_format import validate_openai_api_key

        user_id = get_user_id_from_token(current_user)

        is_allowed, _remaining = await check_rate_limit(
            identifier=f"api_key_validate:{user_id}",
            limit=10,
            window_seconds=3600,
        )
        if not is_allowed:
            raise rate_limit_error(
                "Too many API key validation attempts. Please try again later.",
                retry_after=3600,
            )

        provider = _normalize_key_provider(request.provider)
        key = request.api_key.strip()

        if provider == "gemini":
            if not validate_gemini_api_key(key):
                raise validation_error("Invalid API key format")
            from google import genai as google_genai

            client = google_genai.Client(api_key=key)
            try:
                # Sync SDK network call — keep it off the event loop, bounded
                # like the sibling httpx branches (15s).
                models = await asyncio.wait_for(
                    asyncio.to_thread(lambda: list(client.models.list())), timeout=15
                )
                if not models:
                    raise validation_error(
                        "API key appears valid but returned no models"
                    )
            except HTTPException:
                raise
            except Exception as api_error:
                logger.warning(
                    "API key validation failed: %s",
                    sanitize_log_value(str(api_error)),
                )
                raise validation_error(
                    "API key validation failed. Please check your key is correct "
                    "and has proper permissions."
                )
            return {
                "valid": True,
                "message": "API key is valid",
                "provider": provider,
                "models_available": len(models),
            }

        if provider == "openai":
            if not validate_openai_api_key(key):
                raise validation_error("Invalid API key format")
            try:
                timeout = httpx.Timeout(15.0, connect=HTTP_CONNECT_TIMEOUT)
                async with httpx.AsyncClient(timeout=timeout) as client:
                    resp = await client.get(
                        "https://api.openai.com/v1/models",
                        headers={"Authorization": f"Bearer {key}"},
                    )
                if resp.status_code >= 400:
                    raise validation_error(
                        "API key validation failed. Please check your OpenAI key."
                    )
            except HTTPException:
                raise
            except Exception as api_error:
                logger.warning(
                    "OpenAI key validation failed: %s",
                    sanitize_log_value(str(api_error)),
                )
                raise validation_error(
                    "API key validation failed. Please check your OpenAI key."
                )
            return {
                "valid": True,
                "message": "API key is valid",
                "provider": provider,
            }

        if provider == "anthropic":
            if not validate_anthropic_api_key(key):
                raise validation_error("Invalid API key format")
            try:
                timeout = httpx.Timeout(15.0, connect=HTTP_CONNECT_TIMEOUT)
                async with httpx.AsyncClient(timeout=timeout) as client:
                    resp = await client.get(
                        "https://api.anthropic.com/v1/models",
                        headers={
                            "x-api-key": key,
                            "anthropic-version": "2023-06-01",
                        },
                    )
                if resp.status_code >= 400:
                    raise validation_error(
                        "API key validation failed. Please check your Anthropic key."
                    )
            except HTTPException:
                raise
            except Exception as api_error:
                logger.warning(
                    "Anthropic key validation failed: %s",
                    sanitize_log_value(str(api_error)),
                )
                raise validation_error(
                    "API key validation failed. Please check your Anthropic key."
                )
            return {
                "valid": True,
                "message": "API key is valid",
                "provider": provider,
            }

        if provider == "custom":
            from config.settings import get_settings
            from urllib.parse import urlsplit

            if len(key) < 12:
                raise validation_error(
                    "Custom AI API key must contain at least 12 characters."
                )
            settings = get_settings()
            base_url = (settings.custom_api_base_url or "").strip().rstrip("/")

            if not base_url:
                raise validation_error(
                    "Custom AI provider base URL is not configured."
                )

            try:
                parsed = urlsplit(base_url)
                if (
                    parsed.scheme not in ("http", "https")
                    or not parsed.hostname
                    or parsed.username is not None
                    or parsed.password is not None
                    or parsed.query
                    or parsed.fragment
                ):
                    raise ValueError("Invalid base URL")
            except ValueError:
                raise validation_error(
                    "Custom AI provider base URL is invalid."
                )

            try:
                timeout = httpx.Timeout(15.0, connect=HTTP_CONNECT_TIMEOUT)
                async with httpx.AsyncClient(
                    timeout=timeout,
                    follow_redirects=False,
                ) as client:
                    resp = await client.get(
                        f"{base_url}/models",
                        headers={"Authorization": f"Bearer {key}"},
                    )

                if not 200 <= resp.status_code < 300:
                    raise validation_error(
                        "Custom AI API key validation failed."
                    )

                payload = resp.json()
                if not isinstance(payload, dict) or not isinstance(
                    payload.get("data"), list
                ):
                    raise validation_error(
                        "Custom AI gateway returned an invalid models response."
                    )

            except HTTPException:
                raise
            except Exception:
                logger.warning("Custom AI gateway validation failed")
                raise validation_error(
                    "Unable to validate the custom AI API key. "
                    "Please check the gateway configuration and credentials."
                )

            return {
                "valid": True,
                "message": "Custom AI gateway validation succeeded",
                "provider": provider,
            }
        _compat_models_urls = {
            "deepseek": "https://api.deepseek.com/models",
            "glm": "https://api.z.ai/api/paas/v4/models",
            "meta": "https://api.meta.ai/v1/models",
            "kimi": "https://api.moonshot.ai/v1/models",
            # HF's models list is public (200 with any/no key), so it cannot
            # prove key validity; whoami-v2 requires a real token.
            "huggingface": "https://huggingface.co/api/whoami-v2",
        }
        if provider in _compat_models_urls:
            if provider in ("deepseek", "kimi") and not validate_openai_api_key(key):
                raise validation_error("Invalid API key format")
            if provider == "huggingface" and not key.startswith("hf_"):
                raise validation_error("Invalid API key format")
            _labels = {
                "deepseek": "DeepSeek",
                "glm": "Z.ai",
                "meta": "Meta",
                "kimi": "Moonshot",
                "huggingface": "Hugging Face",
            }
            label = _labels[provider]
            models_url = _compat_models_urls[provider]
            try:
                timeout = httpx.Timeout(15.0, connect=HTTP_CONNECT_TIMEOUT)
                async with httpx.AsyncClient(timeout=timeout) as client:
                    resp = await client.get(
                        models_url,
                        headers={"Authorization": f"Bearer {key}"},
                    )
                if resp.status_code >= 400:
                    raise validation_error(
                        f"API key validation failed. Please check your {label} key."
                    )
            except HTTPException:
                raise
            except Exception as api_error:
                logger.warning(
                    "%s key validation failed: %s",
                    sanitize_log_value(label),
                    sanitize_log_value(str(api_error)),
                )
                raise validation_error(
                    f"API key validation failed. Please check your {label} key."
                )
            return {
                "valid": True,
                "message": "API key is valid",
                "provider": provider,
            }

        # Unreachable in production: _normalize_key_provider only returns
        # handled providers. Kept as a safe fallback for future providers.
        return {
            "valid": False,
            "message": f"Unsupported provider: {provider}",
            "provider": provider,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            "API key validate endpoint failed: %s",
            sanitize_log_value(str(e)),
            exc_info=True,
        )
        raise internal_error("Failed to validate API key")


@router.get("/status", response_model=ProfileStatusResponse)
async def get_profile_status(
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
) -> ProfileStatusResponse:
    """Get profile completion status for the authenticated user."""
    try:
        user_id = get_user_id_from_token(current_user)

        result = await db.execute(
            select(UserProfileModel).where(UserProfileModel.user_id == user_id)
        )
        user_profile = result.scalar_one_or_none()

        steps: Dict[str, bool] = {
            "basic_info": _check_basic_info_completion(user_profile),
            "work_experience": _check_work_experience_completion(user_profile),
            "education": _check_education_completion(user_profile),
            "skills_qualifications": _check_skills_qualifications_completion(user_profile),
            "career_preferences": _check_career_preferences_completion(user_profile),
        }

        completed_steps: List[str] = [step for step, completed in steps.items() if completed]
        missing_steps: List[str] = [step for step, completed in steps.items() if not completed]

        completion_percentage: int = int((len(completed_steps) / len(steps)) * 100)
        next_step: Optional[str] = missing_steps[0] if missing_steps else None
        profile_completed: bool = len(missing_steps) == 0

        return ProfileStatusResponse(
            profile_completed=profile_completed,
            completion_percentage=completion_percentage,
            completed_steps=completed_steps,
            missing_steps=missing_steps,
            next_step=next_step,
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to get profile status: %s", sanitize_log_value(str(e)), exc_info=True)
        raise internal_error("Failed to get profile status")


# =============================================================================
# HELPER FUNCTIONS
# =============================================================================


async def get_profile_completion_status(
    user_id: uuid.UUID, user_profile: Optional[UserProfileModel], db: AsyncSession
) -> Dict[str, Any]:
    """Get profile completion status for a user."""
    basic_info_complete = _check_basic_info_completion(user_profile)
    work_experience_complete = _check_work_experience_completion(user_profile)
    education_complete = _check_education_completion(user_profile)
    skills_qualifications_complete = _check_skills_qualifications_completion(user_profile)
    career_preferences_complete = _check_career_preferences_completion(user_profile)

    completed_sections = sum([
        1 if basic_info_complete else 0,
        1 if work_experience_complete else 0,
        1 if education_complete else 0,
        1 if skills_qualifications_complete else 0,
        1 if career_preferences_complete else 0,
    ])
    total_sections = 5
    completion_percentage = int((completed_sections / total_sections) * 100)

    # Sync the stored profile_completed gate flag (the percentage itself is
    # derived live above and returned, never stored). Only write when the
    # flag actually changes — this helper runs inside GET handlers, and an
    # unconditional UPDATE+commit on every cache miss is wasted I/O.
    desired_completed = completion_percentage == 100
    current_completed = (
        await db.execute(select(User.profile_completed).where(User.id == user_id))
    ).scalar_one_or_none()
    if current_completed is not None and bool(current_completed) != desired_completed:
        await db.execute(
            update(User)
            .where(User.id == user_id)
            .values(
                profile_completed=desired_completed,
                updated_at=datetime.now(timezone.utc),
            )
        )
        await db.commit()

    return {
        "basic_info": basic_info_complete,
        "work_experience": work_experience_complete,
        "education": education_complete,
        "skills_qualifications": skills_qualifications_complete,
        "career_preferences": career_preferences_complete,
        "completion_percentage": completion_percentage,
        "profile_completed": completion_percentage == 100,
    }


def _check_basic_info_completion(user_profile: Optional[UserProfileModel]) -> bool:
    """Check if basic info step is completed."""
    if not user_profile:
        return False

    all_fields = [
        user_profile.city,
        user_profile.state,
        user_profile.country,
        user_profile.professional_title,
        user_profile.years_experience,
        user_profile.summary,
    ]

    return all(field is not None for field in all_fields)


def _check_work_experience_completion(user_profile: Optional[UserProfileModel]) -> bool:
    """Check if work experience step is completed."""
    if not user_profile:
        return False

    work_experience = user_profile.work_experience
    # NULL = step never saved. Empty JSON list [] = user saved "no relevant experience yet"
    # (distinct from NULL in PostgreSQL JSONB).
    if work_experience is None:
        return False
    return True


def _check_education_completion(user_profile: Optional[UserProfileModel]) -> bool:
    """Check if education step is completed (saved rows or explicit empty list)."""
    if not user_profile:
        return False

    education = user_profile.education
    if education is None:
        return False
    return True


def _check_skills_qualifications_completion(user_profile: Optional[UserProfileModel]) -> bool:
    """Check if skills and qualifications step is completed."""
    if not user_profile:
        return False

    skills = user_profile.skills or []
    return len(skills) > 0


def _check_career_preferences_completion(user_profile: Optional[UserProfileModel]) -> bool:
    """Check if career preferences step is completed."""
    if not user_profile:
        return False

    desired_company_sizes = user_profile.desired_company_sizes or []
    job_types = user_profile.job_types or []
    work_arrangements = user_profile.work_arrangements or []
    career_fields_ok = (
        len(desired_company_sizes) > 0
        and len(job_types) > 0
        and len(work_arrangements) > 0
    )
    if not career_fields_ok:
        return False

    wa = (user_profile.work_authorization or "").strip()
    if wa in _VALID_WORK_AUTHORIZATION:
        return True

    # Profiles completed before work_authorization existed: leave column NULL but
    # treat career step as done when the rest of the profile is already complete.
    return (
        _check_basic_info_completion(user_profile)
        and _check_work_experience_completion(user_profile)
        and _check_education_completion(user_profile)
        and _check_skills_qualifications_completion(user_profile)
    )


# =============================================================================
# APPLICATION PREFERENCES ENDPOINTS
# =============================================================================

# Column-level defaults — must match UserWorkflowPreferences model defaults
_PREFERENCE_DEFAULTS: Dict[str, Any] = {
    "workflow_gate_threshold": 0.5,
    "auto_generate_documents": False,
    "cover_letter_tone": "professional",
    "resume_length": "concise",
    "preferred_model": None,
    "preferred_provider": None,
}

_VALID_COVER_LETTER_TONES = {"professional", "conversational", "enthusiastic"}
_VALID_RESUME_LENGTHS = {"concise", "detailed"}
# Kept for backward-compatible imports/tests; prefer utils.llm.models


class ApplicationPreferencesRequest(BaseModel):
    """Request model for updating workflow application preferences."""

    model_config = ConfigDict(extra="forbid")

    workflow_gate_threshold: Optional[float] = Field(
        None,
        ge=0.0,
        le=1.0,
        description=(
            "Match-score threshold (0–1) below which the workflow pauses for confirmation. "
            "Default: 0.5 (50%)"
        ),
    )
    auto_generate_documents: Optional[bool] = Field(
        None,
        description=(
            "When true, resume advice and cover letter are generated automatically "
            "after company research. When false (default), they are generated on demand."
        ),
    )
    cover_letter_tone: Optional[str] = Field(
        None,
        description="Writing tone for cover letters. One of: professional, conversational, enthusiastic.",
    )
    resume_length: Optional[str] = Field(
        None,
        description="Verbosity of resume advice. One of: concise, detailed.",
    )
    preferred_model: Optional[str] = Field(
        None,
        description=(
            "Preferred model for the user's chosen provider. "
            "Set to null to revert to the system default."
        ),
    )
    preferred_provider: Optional[str] = Field(
        None,
        description="LLM provider: gemini | openai | anthropic | ollama | deepseek | glm | meta | kimi | huggingface | custom. Required before AI features work.",
    )


class ApplicationPreferencesResponse(BaseModel):
    """Response model for application preferences."""

    workflow_gate_threshold: float
    auto_generate_documents: bool
    cover_letter_tone: str
    resume_length: str
    preferred_model: Optional[str] = None
    preferred_provider: Optional[str] = None


@router.get("/preferences", response_model=ApplicationPreferencesResponse)
async def get_application_preferences(
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
) -> ApplicationPreferencesResponse:
    """Return the current user's workflow preferences (with defaults if no row exists yet)."""
    try:
        user_id = get_user_id_from_token(current_user)

        result = await db.execute(
            select(UserWorkflowPreferences).where(
                UserWorkflowPreferences.user_id == user_id
            )
        )
        prefs_row = result.scalar_one_or_none()

        if prefs_row:
            return ApplicationPreferencesResponse(
                workflow_gate_threshold=prefs_row.workflow_gate_threshold,
                auto_generate_documents=prefs_row.auto_generate_documents,
                cover_letter_tone=prefs_row.cover_letter_tone,
                resume_length=prefs_row.resume_length,
                preferred_model=prefs_row.preferred_model,
                preferred_provider=prefs_row.preferred_provider,
            )

        # No row yet — return defaults without writing anything
        return ApplicationPreferencesResponse(**_PREFERENCE_DEFAULTS)

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to get application preferences: %s", sanitize_log_value(str(e)), exc_info=True)
        raise internal_error("Failed to get application preferences")


@router.patch("/preferences", response_model=ApplicationPreferencesResponse)
async def update_application_preferences(
    request: ApplicationPreferencesRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
) -> ApplicationPreferencesResponse:
    """Partially update the user's workflow preferences.

    Creates the preferences row on first call (upsert pattern).
    Only provided fields are updated; omitted fields keep their current value.
    """
    try:
        from utils.llm.constants import VALID_LLM_PROVIDERS
        from utils.llm.models import is_valid_model_for_provider
        from utils.llm.registry import normalize_provider_name

        user_id = get_user_id_from_token(current_user)

        result = await db.execute(
            select(UserWorkflowPreferences).where(
                UserWorkflowPreferences.user_id == user_id
            )
        )
        prefs_row = result.scalar_one_or_none()

        if prefs_row is None:
            try:
                async with db.begin_nested():
                    prefs_row = UserWorkflowPreferences(
                        user_id=user_id,
                        workflow_gate_threshold=_PREFERENCE_DEFAULTS["workflow_gate_threshold"],
                        auto_generate_documents=_PREFERENCE_DEFAULTS["auto_generate_documents"],
                        cover_letter_tone=_PREFERENCE_DEFAULTS["cover_letter_tone"],
                        resume_length=_PREFERENCE_DEFAULTS["resume_length"],
                        preferred_model=_PREFERENCE_DEFAULTS["preferred_model"],
                        preferred_provider=_PREFERENCE_DEFAULTS["preferred_provider"],
                    )
                    db.add(prefs_row)
            except IntegrityError:
                result2 = await db.execute(
                    select(UserWorkflowPreferences).where(
                        UserWorkflowPreferences.user_id == user_id
                    )
                )
                prefs_row = result2.scalar_one()

        if request.workflow_gate_threshold is not None:
            prefs_row.workflow_gate_threshold = request.workflow_gate_threshold
        if request.auto_generate_documents is not None:
            prefs_row.auto_generate_documents = request.auto_generate_documents
        if request.cover_letter_tone is not None:
            tone = request.cover_letter_tone.lower()
            if tone not in _VALID_COVER_LETTER_TONES:
                raise validation_error(f"cover_letter_tone must be one of: {', '.join(_VALID_COVER_LETTER_TONES)}")
            prefs_row.cover_letter_tone = tone
        if request.resume_length is not None:
            length = request.resume_length.lower()
            if length not in _VALID_RESUME_LENGTHS:
                raise validation_error(f"resume_length must be one of: {', '.join(_VALID_RESUME_LENGTHS)}")
            prefs_row.resume_length = length

        if "preferred_provider" in request.model_fields_set:
            if request.preferred_provider is None:
                prefs_row.preferred_provider = None
                prefs_row.preferred_model = None
            elif not str(request.preferred_provider).strip():
                raise validation_error(
                    "preferred_provider cannot be empty; send null to clear it"
                )
            else:
                try:
                    provider = normalize_provider_name(request.preferred_provider)
                except Exception:
                    raise validation_error(
                        f"preferred_provider must be one of: {', '.join(sorted(VALID_LLM_PROVIDERS))}"
                    )
                if prefs_row.preferred_provider != provider:
                    prefs_row.preferred_model = None
                prefs_row.preferred_provider = provider

        if "preferred_model" in request.model_fields_set:
            target_provider = prefs_row.preferred_provider or "gemini"
            _model_val = request.preferred_model
            if isinstance(_model_val, str) and not _model_val.strip():
                _model_val = None  # "" means clear, like null
            if _model_val is not None and not is_valid_model_for_provider(
                target_provider, _model_val
            ):
                raise validation_error(
                    f"preferred_model is not valid for provider {target_provider}"
                )
            prefs_row.preferred_model = _model_val

        await db.commit()

        logger.info(
            "Updated workflow preferences for %s: gate=%s auto_docs=%s tone=%s resume_length=%s model=%s provider=%s",
            _log_user_email(current_user),
            sanitize_log_value(prefs_row.workflow_gate_threshold),
            sanitize_log_value(prefs_row.auto_generate_documents),
            sanitize_log_value(prefs_row.cover_letter_tone),
            sanitize_log_value(prefs_row.resume_length),
            sanitize_log_value(prefs_row.preferred_model),
            sanitize_log_value(prefs_row.preferred_provider),
        )

        return ApplicationPreferencesResponse(
            workflow_gate_threshold=prefs_row.workflow_gate_threshold,
            auto_generate_documents=prefs_row.auto_generate_documents,
            cover_letter_tone=prefs_row.cover_letter_tone,
            resume_length=prefs_row.resume_length,
            preferred_model=prefs_row.preferred_model,
            preferred_provider=prefs_row.preferred_provider,
        )

    except HTTPException:
        raise
    except Exception as e:
        await db.rollback()
        logger.error("Failed to update application preferences: %s", sanitize_log_value(str(e)), exc_info=True)
        raise internal_error("Failed to update application preferences")


# =============================================================================
# DATA EXPORT, DELETION, AND ACCOUNT MANAGEMENT ENDPOINTS
# =============================================================================


class DeleteAccountRequest(BaseModel):
    """
    Request model for account deletion — requires password confirmation.
    For Google-only accounts (no password), pass an empty string to confirm.
    """

    password: str = Field(..., max_length=128, description="Current password to confirm deletion. Pass empty string for Google-only accounts.")


@router.get("/export")
async def export_user_data(
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
):
    """
    Export all user data as a streamed JSON download (GDPR portability).

    Sections: account, profile, applications, workflow sessions, resume
    (metadata + base64 file content), personal-access-token metadata
    (never token hashes), and checkpoint state for paused sessions.
    Encrypted BYOK keys are excluded by design (they are credentials,
    not data; re-enter them after an import). Rate-limited to 5/hour
    per user in every mode.
    """
    reject_pat_auth(current_user, "export account data")
    import base64
    import json

    from fastapi.responses import StreamingResponse
    from models.database import (
        PersonalAccessToken,
        User,
        UserProfile as UserProfileModel,
        UserResumeAsset,
    )

    try:
        user_id = get_user_id_from_token(current_user)

        is_allowed, _remaining = await check_rate_limit(
            identifier=f"export_data:{user_id}",
            limit=5,
            window_seconds=3600,
        )
        if not is_allowed:
            raise rate_limit_error(
                "Too many export requests. Please try again later.",
                retry_after=3600,
            )

        result = await db.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
        if not user:
            raise not_found_error("User not found")

        result = await db.execute(
            select(UserProfileModel).where(UserProfileModel.user_id == user_id)
        )
        user_profile = result.scalar_one_or_none()

        result = await db.execute(
            select(JobApplication).where(JobApplication.user_id == user_id)
        )
        applications = result.scalars().all()

        result = await db.execute(
            select(WorkflowSession).where(WorkflowSession.user_id == user_id)
        )
        workflow_sessions = result.scalars().all()

        result = await db.execute(
            select(UserResumeAsset).where(UserResumeAsset.user_id == user_id)
        )
        resume_asset = result.scalar_one_or_none()

        result = await db.execute(
            select(PersonalAccessToken)
            .where(PersonalAccessToken.user_id == user_id)
            .order_by(PersonalAccessToken.created_at)
        )
        personal_access_tokens = result.scalars().all()

        account_section = {
            "email": user.email,
            "full_name": user.full_name,
            "auth_method": user.auth_method,
            "profile_completed": user.profile_completed,
            "created_at": isoformat_utc(user.created_at),
            "updated_at": isoformat_utc(user.updated_at),
            "last_login": isoformat_utc(user.last_login),
        }
        application_dicts = [app.to_dict() for app in applications]
        session_dicts = [session.to_dict() for session in workflow_sessions]
        paused_session_ids = [
            str(session.session_id)
            for session in workflow_sessions
            if session.workflow_status
            in ("awaiting_confirmation", "analysis_complete")
        ]
        token_dicts = [
            {
                "id": str(token.id),
                "name": token.name,
                "token_prefix": token.token_prefix,
                "created_at": isoformat_utc(token.created_at),
                "last_used_at": isoformat_utc(token.last_used_at),
                "expires_at": isoformat_utc(token.expires_at),
                "revoked_at": isoformat_utc(token.revoked_at),
            }
            for token in personal_access_tokens
        ]

        resume_meta: Optional[Dict[str, Any]] = None
        resume_b64: Optional[str] = None
        if resume_asset is not None:
            resume_meta = {
                "original_filename": resume_asset.original_filename,
                "mime_type": resume_asset.mime_type,
                "byte_size": resume_asset.byte_size,
                "created_at": isoformat_utc(resume_asset.created_at),
                "updated_at": isoformat_utc(resume_asset.updated_at),
            }
            try:
                resume_path = resume_absolute_path(
                    settings.user_resume_storage_dir,
                    resume_asset.storage_relative_path,
                )
                if resume_path.exists():
                    resume_b64 = base64.b64encode(resume_path.read_bytes()).decode("ascii")
            except Exception as resume_err:
                logger.warning(
                    "Export: resume file unreadable, metadata only: %s",
                    sanitize_log_value(resume_err),
                    exc_info=True,
                )

        info_section = {
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "export_version": "2.0",
            "user_id": str(user_id),
            "notes": (
                "Encrypted API keys are excluded (credentials, not data). "
                "workflow_checkpoints contains latest LangGraph state for "
                "paused sessions only."
            ),
        }

        masked_email = mask_email(str(user.email))
        logger.info('User data exported for: %s', sanitize_log_value(masked_email))

        async def _chunks():
            yield '{"export_info": ' + json.dumps(info_section, default=str)
            yield ', "account": ' + json.dumps(account_section, default=str)
            yield ', "profile": ' + json.dumps(
                user_profile.to_dict() if user_profile else None, default=str
            )
            yield ', "applications": ['
            for idx, item in enumerate(application_dicts):
                yield (", " if idx else "") + json.dumps(item, default=str)
            yield '], "workflow_sessions": ['
            for idx, item in enumerate(session_dicts):
                yield (", " if idx else "") + json.dumps(item, default=str)
            yield '], "resume": '
            if resume_meta is None:
                yield "null"
            elif resume_b64 is None:
                yield json.dumps({**resume_meta, "content_base64": None}, default=str)
            else:
                yield '{"metadata": ' + json.dumps(resume_meta, default=str) + ', "content_base64": "'
                for off in range(0, len(resume_b64), 65536):
                    yield resume_b64[off : off + 65536]
                yield '"}'
            yield ', "personal_access_tokens": ' + json.dumps(token_dicts, default=str)
            yield ', "workflow_checkpoints": ['
            from workflows.job_application_workflow import get_session_checkpoint

            checkpoint_count = 0
            for sid in paused_session_ids:
                checkpoint = await get_session_checkpoint(sid)
                if checkpoint is None:
                    continue
                yield (", " if checkpoint_count else "") + json.dumps(
                    {"session_id": sid, **checkpoint}, default=str
                )
                checkpoint_count += 1
            statistics = {
                "total_applications": len(application_dicts),
                "total_workflow_sessions": len(session_dicts),
                "total_personal_access_tokens": len(token_dicts),
                "workflow_checkpoints": checkpoint_count,
            }
            yield '], "statistics": ' + json.dumps(statistics, default=str) + "}"

        filename = f"rolemule-export-{datetime.now(timezone.utc).strftime('%Y-%m-%d')}.json"
        return StreamingResponse(
            _chunks(),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to export user data: %s", sanitize_log_value(str(e)), exc_info=True)
        raise internal_error("Failed to export user data")


@router.delete("/delete-account")
async def delete_user_account(
    request_data: DeleteAccountRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
):
    """
    Permanently delete user account and all associated data (GDPR Right to Erasure).
    Requires password confirmation to prevent accidental or unauthorized deletion.

    This action:
    - Deletes the user account
    - Deletes all profile data
    - Deletes all job applications
    - Deletes all workflow sessions
    - Invalidates all cached data and active tokens

    THIS ACTION CANNOT BE UNDONE. Recommend users export their data first.
    """
    from models.database import (
        PersonalAccessToken,
        User,
        UserProfile as UserProfileModel,
        UserResumeAsset,
    )
    from api.auth import _verify_password_safe

    try:
        user_id = get_user_id_from_token(current_user)
        masked_user_email = mask_email(str(current_user.get("email", "")))

        # Rate limit: 3 attempts per hour per user (destructive endpoint)
        is_allowed, _remaining = await check_rate_limit(
            identifier=f"delete_account:{user_id}",
            limit=3,
            window_seconds=3600,
        )
        if not is_allowed:
            raise rate_limit_error("Too many account deletion attempts. Please try again later.", retry_after=3600)

        # Confirm identity: verify the provided password before deleting
        user_check = await db.execute(select(User).where(User.id == user_id))
        user_obj = user_check.scalar_one_or_none()
        if not user_obj:
            raise not_found_error("User not found")
        # Migrated Google-only rows carry an unusable sentinel hash; those
        # accounts must be reset by the owner (scripts/reset_password.py)
        # before password-confirmed deletion is possible.
        if not _verify_password_safe(request_data.password, user_obj.password_hash):
            raise validation_error("Incorrect password. Account deletion cancelled.")

        # Revoke all active tokens before deletion
        try:
            await invalidate_all_user_tokens(user_id)
            from utils.personal_access_tokens import revoke_all_user_pats

            await revoke_all_user_pats(db, user_id)
        except Exception as revoke_error:
            logger.warning(
                "Failed to revoke tokens during account deletion: %s",
                sanitize_log_value(str(revoke_error)),
            )

        # Use bulk DELETE statements instead of ORM-level per-object deletes.
        # All statements execute in the same implicit transaction; if any
        # statement raises, the session context manager rolls the whole thing back.
        # Count before deleting so we can report accurate numbers.
        app_count_result = await db.execute(
            select(func.count()).select_from(JobApplication).where(JobApplication.user_id == user_id)
        )
        application_count: int = app_count_result.scalar_one() or 0

        session_count_result = await db.execute(
            select(func.count()).select_from(WorkflowSession).where(WorkflowSession.user_id == user_id)
        )
        session_count: int = session_count_result.scalar_one() or 0

        profile_result = await db.execute(
            select(func.count()).select_from(UserProfileModel).where(UserProfileModel.user_id == user_id)
        )
        has_profile: bool = (profile_result.scalar_one() or 0) > 0

        resume_row_result = await db.execute(
            select(UserResumeAsset).where(UserResumeAsset.user_id == user_id)
        )
        resume_asset = resume_row_result.scalar_one_or_none()
        # Capture the path now; delete the file only after a successful
        # commit so a rollback cannot leave the DB pointing at a gone file.
        resume_rel_path = resume_asset.storage_relative_path if resume_asset else None

        # Capture session ids now; their LangGraph checkpoint threads live
        # in checkpoints.db (not covered by the bulk SQL deletes) and are
        # erased after commit.
        session_id_rows = await db.execute(
            select(WorkflowSession.session_id).where(WorkflowSession.user_id == user_id)
        )
        checkpoint_session_ids = [str(row[0]) for row in session_id_rows.all()]

        # Bulk-delete in child-to-parent order to respect FK constraints.
        # Every table is explicit (no reliance on FK cascade firing).
        await db.execute(sa_delete(JobApplication).where(JobApplication.user_id == user_id))
        await db.execute(sa_delete(WorkflowSession).where(WorkflowSession.user_id == user_id))
        await db.execute(sa_delete(UserWorkflowPreferences).where(UserWorkflowPreferences.user_id == user_id))
        await db.execute(sa_delete(UserProfileModel).where(UserProfileModel.user_id == user_id))
        await db.execute(sa_delete(UserResumeAsset).where(UserResumeAsset.user_id == user_id))
        await db.execute(sa_delete(PersonalAccessToken).where(PersonalAccessToken.user_id == user_id))
        await db.execute(sa_delete(LoginLockout).where(LoginLockout.email == user_obj.email.lower()))
        await db.execute(sa_delete(User).where(User.id == user_id))

        await db.commit()

        if resume_rel_path:
            try:
                delete_resume_file(settings.user_resume_storage_dir, resume_rel_path)
            except Exception as file_err:
                logger.warning(
                    "Failed to delete resume file after account deletion: %s",
                    sanitize_log_value(file_err),
                    exc_info=True,
                )

        # Erase checkpoint threads + per-session caches (best-effort,
        # post-commit). Payload-hash tool-result cache entries are not
        # user-scoped and simply expire by TTL.
        if checkpoint_session_ids:
            from workflows.job_application_workflow import delete_session_checkpoints

            await delete_session_checkpoints(checkpoint_session_ids)
            for _sid in checkpoint_session_ids:
                await invalidate_workflow_state(_sid)

        # Invalidate cached data for this user (best-effort, post-commit)
        try:
            await invalidate_user_profile(str(user_id))
            await invalidate_user_llm_cache(str(user_id))
        except Exception as cache_error:
            logger.warning(
                "Failed to invalidate cache during account deletion: %s",
                sanitize_log_value(str(cache_error)),
            )

        logger.info('Account deleted for user: %s - Deleted %s applications, %s workflow sessions', sanitize_log_value(masked_user_email), sanitize_log_value(application_count), sanitize_log_value(session_count))

        return {
            "message": "Account successfully deleted",
            "deleted": {
                "applications": application_count,
                "workflow_sessions": session_count,
                "profile": has_profile,
            },
        }

    except HTTPException:
        raise
    except Exception as e:
        await db.rollback()
        logger.error("Failed to delete user account: %s", sanitize_log_value(str(e)), exc_info=True)
        raise internal_error("Failed to delete account. Please try again or contact support.")


class ClearDataRequest(BaseModel):
    """Confirmation payload required to clear all application data."""
    confirm: bool = Field(..., description="Must be true to confirm data deletion")


@router.delete("/clear-data")
async def clear_user_data(
    request_data: ClearDataRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
):
    """
    Clear all application data while keeping the account.

    Requires an explicit ``{"confirm": true}`` body to prevent accidental
    calls and is rate-limited to once per hour per user.

    This action:
    - Deletes all job applications
    - Deletes all workflow sessions
    - Keeps the user account and profile intact

    Use this to start fresh without losing your profile setup.
    """
    reject_pat_auth(current_user, "clear account data")

    try:
        if not request_data.confirm:
            raise validation_error("Set 'confirm' to true to confirm data deletion.")

        user_id = get_user_id_from_token(current_user)
        masked_user_email = mask_email(str(current_user.get("email", "")))

        # Rate limit: at most once per hour to prevent accidental/abusive calls
        is_allowed, _remaining = await check_rate_limit(
            identifier=f"clear_data:{user_id}",
            limit=1,
            window_seconds=3600,
        )
        if not is_allowed:
            raise rate_limit_error(
                "Data has already been cleared recently. Please wait before clearing again.",
                retry_after=3600,
            )

        # Bulk deletes for efficiency and atomicity
        app_count_result = await db.execute(
            select(func.count()).select_from(JobApplication).where(JobApplication.user_id == user_id)
        )
        application_count: int = app_count_result.scalar_one() or 0

        session_count_result = await db.execute(
            select(func.count()).select_from(WorkflowSession).where(WorkflowSession.user_id == user_id)
        )
        session_count: int = session_count_result.scalar_one() or 0

        session_id_rows = await db.execute(
            select(WorkflowSession.session_id).where(WorkflowSession.user_id == user_id)
        )
        checkpoint_session_ids = [str(row[0]) for row in session_id_rows.all()]

        await db.execute(sa_delete(JobApplication).where(JobApplication.user_id == user_id))
        await db.execute(sa_delete(WorkflowSession).where(WorkflowSession.user_id == user_id))
        await db.commit()

        if checkpoint_session_ids:
            from workflows.job_application_workflow import delete_session_checkpoints

            await delete_session_checkpoints(checkpoint_session_ids)
            for _sid in checkpoint_session_ids:
                await invalidate_workflow_state(_sid)

        logger.info('Data cleared for user: %s - Deleted %s applications, %s workflow sessions', sanitize_log_value(masked_user_email), sanitize_log_value(application_count), sanitize_log_value(session_count))

        return {
            "message": "All application data has been cleared",
            "deleted": {
                "applications": application_count,
                "workflow_sessions": session_count,
            },
        }

    except HTTPException:
        raise
    except Exception as e:
        await db.rollback()
        logger.error("Failed to clear user data: %s", sanitize_log_value(str(e)), exc_info=True)
        raise internal_error("Failed to clear data. Please try again.")
