"""
Authentication API endpoints for comprehensive user management.
Provides JWT-based authentication, OAuth integration, and password operations with security validation.
"""

import asyncio
import re
import uuid
import jwt
import logging
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, Optional, List, Union

from fastapi import APIRouter, HTTPException, Depends, status, Request, Response
from fastapi.security import HTTPBearer
from pydantic import BaseModel, Field, field_validator, ValidationInfo, EmailStr
from passlib.context import CryptContext
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError as _SQLIntegrityError

from config.settings import get_settings, get_security_settings
from models.database import User, AuthMethod
from utils.database import get_database
from utils.cache import (
    check_account_lockout,
    record_failed_login,
    clear_login_attempts,
    check_rate_limit,
    check_rate_limit_with_headers,
    LOCKOUT_THRESHOLD,
    LOCKOUT_DURATION,
)
from utils.auth import get_current_user, extract_token_from_request, revoke_token, invalidate_all_user_tokens, reject_pat_auth
from utils.error_responses import (
    APIError,
    ErrorCode,
    account_locked_error,
    internal_error,
    not_found_error,
    rate_limit_error,
    unauthorized_error,
    validation_error,
)
from utils.logging_config import get_structured_logger, mask_email, sanitize_log_value

# =============================================================================
# CONSTANTS AND CONFIGURATION
# =============================================================================

# Password validation constants
MIN_PASSWORD_LENGTH: int = 8
MAX_PASSWORD_LENGTH: int = 128
SPECIAL_CHARACTERS: str = "!@#$%^&*()_+-=[]{}|;:,.<>?"

# Name validation constants
MIN_NAME_LENGTH: int = 2
MAX_NAME_LENGTH: int = 100

# Email validation constants
MAX_EMAIL_LENGTH: int = 254

# Validation patterns
NAME_PATTERN: str = r"^[^\W\d_](?:[^\W\d_]|[\s\-'\.])*$"
EMAIL_PATTERN: str = r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$"

# Token and session constants
SECONDS_PER_HOUR: int = 3600
REMEMBER_ME_DURATION_HOURS: int = 24 * 7  # 1 week
AUTH_TOKEN_TYPE: str = "bearer"

# HTTP response constants
SUCCESS_MESSAGE_LOGOUT: str = "Logged out successfully"
SUCCESS_MESSAGE_PASSWORD_CHANGE: str = "Password changed successfully"

# Google OAuth constants

# =============================================================================
# SHARED VALIDATION METHODS
# =============================================================================


def _validate_email(email: str, field_name: str = "Email") -> str:
    """
    Validate and normalize email address format.

    Ensures email address is properly formatted, within length limits,
    and normalized to lowercase for consistent storage and comparison.

    Args:
        email: Email address string to validate
        field_name: Name of the field being validated (for error messages)

    Returns:
        Cleaned and validated email address string

    Raises:
        ValueError: If email format is invalid or exceeds length limits
    """
    if not email:
        raise ValueError(f"{field_name} cannot be empty")

    email = email.strip().lower()

    # Check length limits
    if len(email) > MAX_EMAIL_LENGTH:
        raise ValueError(f"{field_name} cannot exceed {MAX_EMAIL_LENGTH} characters")

    # Validate email format
    if not re.match(EMAIL_PATTERN, email):
        raise ValueError("Invalid email format")

    return email


def _validate_password_strength(password: str, field_name: str = "Password") -> str:
    """
    Validate password strength requirements.

    Ensures password meets security requirements including length, character variety,
    and complexity standards to protect against common attacks.

    Args:
        password: Password string to validate
        field_name: Name of the field being validated (for error messages)

    Returns:
        Validated password string

    Raises:
        ValueError: If password doesn't meet strength requirements
    """
    if not password:
        raise ValueError(f"{field_name} cannot be empty")

    # Check length limits
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(
            f"{field_name} must be at least {MIN_PASSWORD_LENGTH} characters long"
        )

    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"{field_name} cannot exceed {MAX_PASSWORD_LENGTH} characters")

    # Check character variety requirements
    has_upper: bool = any(c.isupper() for c in password)
    has_lower: bool = any(c.islower() for c in password)
    has_digit: bool = any(c.isdigit() for c in password)
    has_special: bool = any(c in SPECIAL_CHARACTERS for c in password)

    missing_requirements: List[str] = []
    if not has_upper:
        missing_requirements.append("uppercase letter")
    if not has_lower:
        missing_requirements.append("lowercase letter")
    if not has_digit:
        missing_requirements.append("digit")
    if not has_special:
        missing_requirements.append("special character")

    if missing_requirements:
        requirements_text = ", ".join(missing_requirements)
        raise ValueError(f"{field_name} must contain at least one: {requirements_text}")

    return password


def _validate_password_confirmation(
    password: str, confirm_password: str, field_name: str = "Password"
) -> str:
    """
    Validate password confirmation matches original password.

    Ensures the password confirmation exactly matches the original password
    for account security and user experience.

    Args:
        password: Original password string
        confirm_password: Password confirmation string to validate
        field_name: Name of the password field being confirmed (for error messages)

    Returns:
        Validated password confirmation string

    Raises:
        ValueError: If passwords don't match
    """
    if not confirm_password:
        raise ValueError(f"{field_name} confirmation cannot be empty")

    if password != confirm_password:
        raise ValueError("Passwords do not match")

    return confirm_password


def _validator_field_values(info_or_values: Union[ValidationInfo, Dict[str, Any], None]) -> Dict[str, Any]:
    """Partial field data from Pydantic ValidationInfo or a raw dict (unit tests)."""
    if info_or_values is None:
        return {}
    if isinstance(info_or_values, dict):
        return info_or_values
    data = getattr(info_or_values, "data", None)
    return data if isinstance(data, dict) else {}


def _validate_register_full_name(v: str) -> str:
    """Validate and clean full name."""
    if not v:
        raise ValueError("Full name cannot be empty")

    name: str = v.strip()

    if len(name) < MIN_NAME_LENGTH:
        raise ValueError(f"Full name must be at least {MIN_NAME_LENGTH} characters")

    if len(name) > MAX_NAME_LENGTH:
        raise ValueError(f"Full name cannot exceed {MAX_NAME_LENGTH} characters")

    if not re.match(NAME_PATTERN, name):
        raise ValueError(
            "Full name can only contain letters, spaces, hyphens, apostrophes, and periods"
        )

    name = re.sub(r"\s+", " ", name)
    return name.title()


def _validate_login_password(v: str) -> str:
    """Validate password for login authentication.

    Never mutate the password (registration hashes the raw string);
    only reject empty/all-whitespace input.
    """
    if not v or not v.strip():
        raise ValueError("Password cannot be empty")

    return v


def _validate_confirm_password_field(
    v: str,
    info_or_values: Union[ValidationInfo, Dict[str, Any], None],
    password_field: str,
    field_name: str = "Password",
) -> str:
    password: str = _validator_field_values(info_or_values).get(password_field, "")
    return _validate_password_confirmation(password, v, field_name)


# =============================================================================
# SETUP AND INITIALIZATION
# =============================================================================

logger: logging.Logger = logging.getLogger(__name__)
structured_logger = get_structured_logger(__name__)
router: APIRouter = APIRouter()
security: HTTPBearer = HTTPBearer()

# Configuration instances
settings = get_settings()
security_settings = get_security_settings()
pwd_context: CryptContext = CryptContext(
    schemes=["bcrypt"],
    deprecated="auto",
    bcrypt__rounds=security_settings.settings.bcrypt_rounds,
)

# bcrypt 5.x+ raises an error for passwords longer than 72 bytes instead of
# silently truncating (old behavior). Always normalise before hash/verify so
# that existing stored hashes (computed from the first 72 bytes) remain valid.
_BCRYPT_MAX_BYTES: int = 72

# Dummy hash used to perform a constant-time bcrypt comparison when a user is
# not found. This prevents timing-based user enumeration: without it, login
# attempts for non-existent accounts return in ~5 ms while real accounts take
# ~200 ms due to bcrypt work factor.
_DUMMY_HASH: str = pwd_context.hash("dummy-timing-protection-placeholder")


def _bcrypt_safe(password: str) -> str:
    """Return password truncated to 72 UTF-8 bytes, safe for bcrypt."""
    encoded: bytes = password.encode("utf-8")
    if len(encoded) <= _BCRYPT_MAX_BYTES:
        return password
    return encoded[:_BCRYPT_MAX_BYTES].decode("utf-8", errors="ignore")


def _verify_password_safe(password: str, password_hash: Optional[str]) -> bool:
    """Verify a password, returning False for missing/malformed hashes.

    Migrated Google-only accounts carry the sentinel
    ``!no-local-password`` instead of a bcrypt hash; passlib raises on
    such values, so verification must fail closed rather than 500.
    """
    if not password_hash or password_hash.startswith("!"):
        # Sentinel/missing hashes: burn the same bcrypt work as a real
        # verification so login timing does not reveal account type.
        try:
            pwd_context.verify(_bcrypt_safe(password), _DUMMY_HASH)
        except Exception:
            pass
        return False
    try:
        return bool(pwd_context.verify(_bcrypt_safe(password), password_hash))
    except Exception:
        try:
            pwd_context.verify(_bcrypt_safe(password), _DUMMY_HASH)
        except Exception:
            pass
        return False


def _make_jwt(payload: Dict[str, Any], expire_hours: int, token_type: str = "access") -> str:
    """
    Encode a JWT with a unique `jti`, `iat`, and `type` claim.

    Centralises token creation so that every issued token can be individually
    revoked via the Redis blocklist.  All callers in this module must use this
    helper instead of calling `jwt.encode` directly.

    The `type` claim prevents an access token from being used where a different
    token type is expected (e.g., password-reset token vs. access token).

    Args:
        payload: Claims to include (must NOT already contain exp/iat/jti/type).
        expire_hours: Lifetime of the token in hours.
        token_type: Semantic type of the token (e.g. "access", "password_reset").

    Returns:
        Encoded JWT string.
    """
    now = datetime.now(timezone.utc)
    payload = {
        **payload,
        "type": token_type,
        "exp": now + timedelta(hours=expire_hours),
        "iat": now,
        "nbf": now,
        "jti": str(uuid.uuid4()),
    }
    return jwt.encode(
        payload,
        security_settings.jwt_config["secret_key"],
        algorithm=security_settings.jwt_config["algorithm"],
    )

# =============================================================================
# REQUEST/RESPONSE MODELS
# =============================================================================


class RegisterRequest(BaseModel):
    """
    User registration request model.

    Validates user input for account creation including name, email, and password
    with confirmation. Enforces password strength requirements and email format validation.
    """

    full_name: str = Field(
        ...,
        min_length=MIN_NAME_LENGTH,
        max_length=MAX_NAME_LENGTH,
        description="User's full name (2-100 characters)",
    )
    email: EmailStr = Field(..., description="Valid email address")
    password: str = Field(
        ...,
        min_length=MIN_PASSWORD_LENGTH,
        max_length=MAX_PASSWORD_LENGTH,
        description=f"Password (minimum {MIN_PASSWORD_LENGTH} characters)",
    )
    confirm_password: str = Field(
        ...,
        min_length=MIN_PASSWORD_LENGTH,
        max_length=MAX_PASSWORD_LENGTH,
        description="Password confirmation - must match password",
    )

    validate_full_name = field_validator("full_name")(_validate_register_full_name)
    validate_email = field_validator("email")(_validate_email)
    validate_password_strength = field_validator("password")(_validate_password_strength)
    passwords_match = field_validator("confirm_password")(
        lambda v, info: _validate_confirm_password_field(v, info, "password")
    )


class LoginRequest(BaseModel):
    """
    User login request model.

    Handles authentication credentials and login preferences including
    remember me functionality for extended session duration.
    """

    email: EmailStr = Field(..., description="Registered email address")
    password: str = Field(..., max_length=MAX_PASSWORD_LENGTH, description="User password")
    remember_me: bool = Field(
        False, description="Extend session duration for convenience (less secure)"
    )

    validate_email = field_validator("email")(_validate_email)
    validate_password = field_validator("password")(_validate_login_password)


class UserInfo(BaseModel):
    """User information model."""

    id: str = Field(..., description="User ID")
    email: str = Field(..., description="User email address")
    full_name: str = Field("", description="User's full name")
    auth_method: str = Field(..., description="Authentication method used")


class AuthResponse(BaseModel):
    """Authentication response model."""

    access_token: str = Field(..., description="JWT access token for API authorization")
    token_type: str = Field(
        default=AUTH_TOKEN_TYPE, description="Token type (always 'bearer')"
    )
    expires_in: int = Field(..., description="Token expiration time in seconds")
    user: Dict[str, Any] = Field(..., description="User profile information")
    profile_completed: bool = Field(
        ..., description="Whether user has completed profile setup"
    )


class UserInfoResponse(BaseModel):
    """User information response model."""

    id: str = Field(..., description="Unique user identifier")
    full_name: str = Field(..., description="User's full name")
    email: str = Field(..., description="User's email address")
    auth_method: str = Field(..., description="Authentication method used (local)")
    profile_completed: bool = Field(..., description="Profile completion status")
    created_at: datetime = Field(..., description="Account creation timestamp")
    updated_at: datetime = Field(..., description="Profile last updated timestamp")
    last_login: Optional[datetime] = Field(None, description="Last login timestamp")


class PasswordChangeRequest(BaseModel):
    """Password change request model."""

    current_password: str = Field(..., description="Current password for verification")
    new_password: str = Field(
        ...,
        min_length=MIN_PASSWORD_LENGTH,
        max_length=MAX_PASSWORD_LENGTH,
        description=f"New password (minimum {MIN_PASSWORD_LENGTH} characters)",
    )
    confirm_password: str = Field(..., description="New password confirmation")

    validate_new_password_strength = field_validator("new_password")(
        lambda v: _validate_password_strength(v, "New password")
    )
    new_passwords_match = field_validator("confirm_password")(
        lambda v, info: _validate_confirm_password_field(v, info, "new_password", "New password")
    )


# =============================================================================
# API ENDPOINTS
# =============================================================================


@router.post("/register", response_model=AuthResponse)
async def register_user(
    request: Request, user_data: RegisterRequest, db: AsyncSession = Depends(get_database)
) -> AuthResponse:
    """
    Register a new user account with email and password.

    Creates a new user account with local authentication, validates input data,
    hashes the password securely, and returns an access token for immediate login.
    """
    try:
        # Rate limit: 10 registration attempts per hour per IP (skipped in TESTING for E2E/CI)
        if not settings.testing:
            client_ip = request.client.host if request.client else "unknown"
            is_allowed, _remaining = await check_rate_limit(
                identifier=f"register:{client_ip}",
                limit=10,
                window_seconds=3600,
            )
            if not is_allowed:
                raise rate_limit_error("Too many registration attempts. Please try again later.", retry_after=3600)

        # Check if user already exists
        result = await db.execute(
            select(User).where(User.email == user_data.email.lower())
        )
        existing_user = result.scalar_one_or_none()

        if existing_user:
            raise validation_error("User with this email already exists")

        # Hash password securely (CPU-bound bcrypt off the event loop)
        password_hash: str = await asyncio.to_thread(
            pwd_context.hash, _bcrypt_safe(user_data.password)
        )

        now = datetime.now(timezone.utc)

        # Create user model (local accounts are always login-ready: there
        # is no email-verification step in the self-hosted build)
        new_user = User(
            id=uuid.uuid4(),
            email=user_data.email.lower(),
            password_hash=password_hash,
            auth_method=AuthMethod.LOCAL.value,
            full_name=user_data.full_name,
            profile_completed=False,
            last_login=now,
        )

        # Insert user into database
        db.add(new_user)
        try:
            await db.commit()
            await db.refresh(new_user)
        except _SQLIntegrityError:
            # Two concurrent requests with the same email both passed the
            # existence check before either committed.  Return the same
            # user-friendly message rather than letting the 500 bubble up.
            await db.rollback()
            raise validation_error("An account with this email already exists.")

        user_id: str = str(new_user.id)

        # Create JWT access token
        access_token: str = _make_jwt(
            {
                "sub": user_id,
                "email": user_data.email.lower(),
                "auth_method": AuthMethod.LOCAL.value,
            },
            expire_hours=security_settings.jwt_config["expire_hours"],
        )

        structured_logger.log_registration(user_data.email, AuthMethod.LOCAL.value)

        return AuthResponse(
            access_token=access_token,
            token_type=AUTH_TOKEN_TYPE,
            expires_in=security_settings.jwt_config["expire_hours"] * SECONDS_PER_HOUR,
            user={
                "id": user_id,
                "email": user_data.email.lower(),
                "full_name": user_data.full_name,
                "auth_method": AuthMethod.LOCAL.value,
            },
            profile_completed=False,
        )

    except HTTPException:
        raise
    except Exception as e:
        await db.rollback()
        logger.error("Registration failed: %s", sanitize_log_value(str(e)), exc_info=True)
        raise internal_error("Registration failed")


@router.post("/login", response_model=AuthResponse)
async def login_user(
    request: Request, user_data: LoginRequest, db: AsyncSession = Depends(get_database)
) -> AuthResponse:
    """
    Authenticate user with email and password.

    Validates user credentials against the database, creates a JWT token,
    and returns access token for API access. Supports remember me functionality.
    Includes account lockout protection after multiple failed attempts.
    """
    try:
        logger.debug("Login attempt for email: %s", mask_email(str(user_data.email)))

        if not user_data.email or not user_data.password:
            raise validation_error("Email and password are required")

        # Rate limit: 60 login attempts per hour per IP (skipped in TESTING for E2E/CI).
        # Per-account lockout (5 failures/15 min) is the primary brute-force
        # defense; the IP limiter is a backstop and must stay loose enough
        # for shared-NAT users (many people behind one address).
        if not settings.testing:
            client_ip = request.client.host if request.client else "unknown"
            is_allowed, _remaining = await check_rate_limit(
                identifier=f"login:{client_ip}",
                limit=60,
                window_seconds=3600,
            )
            if not is_allowed:
                raise rate_limit_error("Too many login attempts. Please try again later.", retry_after=3600)

        # Check for account lockout before processing
        is_locked, remaining_seconds = await check_account_lockout(user_data.email)
        if is_locked:
            structured_logger.log_login_failure(
                user_data.email, "account_locked", attempts_remaining=0
            )
            raise account_locked_error(
                f"Account temporarily locked due to too many failed login attempts. Try again in {remaining_seconds // 60} minutes.",
                retry_after=remaining_seconds,
            )

        # Find user by email
        result = await db.execute(
            select(User).where(User.email == user_data.email.lower())
        )
        user = result.scalar_one_or_none()

        if not user:
            # Perform a dummy bcrypt comparison to equalise response time with
            # the real-user path and prevent timing-based account enumeration.
            await asyncio.to_thread(
                pwd_context.verify, _bcrypt_safe(user_data.password), _DUMMY_HASH
            )
            _attempts, is_now_locked = await record_failed_login(user_data.email)
            if is_now_locked:
                # Same 423 shape as the wrong-password lockout below, so the
                # lockout transition does not reveal whether the account exists.
                structured_logger.log_account_lockout(user_data.email, LOCKOUT_DURATION)
                raise APIError(
                    ErrorCode.AUTH_ACCOUNT_LOCKED,
                    f"Account temporarily locked due to too many failed login attempts. Try again in {LOCKOUT_DURATION // 60} minutes.",
                    status_code=status.HTTP_423_LOCKED,
                    headers={"Retry-After": str(LOCKOUT_DURATION)},
                )
            structured_logger.log_login_failure(user_data.email, "user_not_found")
            raise APIError(
                ErrorCode.AUTH_INVALID_CREDENTIALS,
                "Invalid email or password",
                status_code=status.HTTP_401_UNAUTHORIZED,
            )

        # Verify password (CPU-bound bcrypt off the event loop)
        if not await asyncio.to_thread(
            _verify_password_safe, user_data.password, user.password_hash
        ):
            # Record failed login attempt
            attempts, is_now_locked = await record_failed_login(user_data.email)
            remaining = LOCKOUT_THRESHOLD - attempts
            
            if is_now_locked:
                structured_logger.log_account_lockout(user_data.email, LOCKOUT_DURATION)
                raise APIError(
                    ErrorCode.AUTH_ACCOUNT_LOCKED,
                    f"Account temporarily locked due to too many failed login attempts. Try again in {LOCKOUT_DURATION // 60} minutes.",
                    status_code=status.HTTP_423_LOCKED,
                    headers={"Retry-After": str(LOCKOUT_DURATION)},
                )
            
            structured_logger.log_login_failure(
                user_data.email, "invalid_password", attempts_remaining=remaining
            )

            raise APIError(
                ErrorCode.AUTH_INVALID_CREDENTIALS,
                "Invalid email or password",
                status_code=status.HTTP_401_UNAUTHORIZED,
            )

        # Clear failed login attempts on successful login
        await clear_login_attempts(user_data.email)

        # Log successful login
        structured_logger.log_login_success(user_data.email, user.auth_method)

        # Update last login time
        user.last_login = datetime.now(timezone.utc)
        await db.commit()

        # Generate JWT token
        expire_hours = (
            security_settings.jwt_config["expire_hours"]
            if not user_data.remember_me
            else security_settings.jwt_config["expire_hours"] * 30
        )

        try:
            access_token = _make_jwt(
                {"sub": str(user.id), "email": user.email},
                expire_hours=expire_hours,
            )
        except Exception as e:
            logger.error("JWT encoding error: %s", sanitize_log_value(str(e)), exc_info=True)
            raise internal_error("Authentication error")

        expires_in = expire_hours * SECONDS_PER_HOUR

        user_info = {
            "id": str(user.id),
            "email": user.email,
            "full_name": user.full_name,
            "auth_method": user.auth_method,
        }

        return AuthResponse(
            access_token=access_token,
            token_type=AUTH_TOKEN_TYPE,
            expires_in=expires_in,
            user=user_info,
            profile_completed=user.profile_completed,
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Login failed: %s", sanitize_log_value(str(e)), exc_info=True)
        raise internal_error("An unexpected error occurred. Please try again later.")


@router.post("/logout")
async def logout_user(request: Request) -> Dict[str, str]:
    """
    Logout user by revoking the current JWT.

    The token is added to a Redis blocklist keyed by its `jti` claim so that
    even if the client retains a copy it will be rejected on next use.

    Args:
        request: FastAPI request used to extract the current token.

    Returns:
        Success message.
    """
    from utils.auth import extract_token_from_request, revoke_token

    token = extract_token_from_request(request)
    if token:
        revoked = await revoke_token(token)
        if not revoked:
            logger.warning("Logout: token could not be added to blocklist (cache may be down)")

    logger.info("User logout requested")
    return {"message": SUCCESS_MESSAGE_LOGOUT}


@router.post("/refresh", response_model=AuthResponse)
async def refresh_token(
    request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> AuthResponse:
    """
    Refresh JWT token for extended session.

    Generates a new access token and revokes the old one so the previous token
    cannot be reused after a successful refresh.

    Returns:
        AuthResponse with new access token and user info
    """
    try:
        user_id = current_user.get("id") or current_user.get("_id")
        email = current_user.get("email", "")

        if not user_id:
            raise unauthorized_error()

        # A PAT must not refresh into a session JWT: that would survive
        # later revocation of the PAT itself.
        reject_pat_auth(current_user, "refresh a session token")

        # Rate-limit refresh attempts to 20 per hour per user
        allowed, _remaining = await check_rate_limit(
            identifier=f"{user_id}:token_refresh",
            limit=20,
            window_seconds=3600,
        )
        if not allowed:
            raise rate_limit_error(retry_after=3600)

        # Revoke the incoming token so it cannot be reused after this refresh
        old_token = extract_token_from_request(request)
        if old_token:
            revoked = await revoke_token(old_token)
            if not revoked:
                logger.warning("refresh_token: could not revoke old token (cache may be down)")

        # Generate new token with fresh expiry
        access_token = _make_jwt(
            {"sub": user_id, "email": email},
            expire_hours=security_settings.jwt_config["expire_hours"],
        )

        expires_in = security_settings.jwt_config["expire_hours"] * SECONDS_PER_HOUR

        structured_logger.log_token_refresh(email)

        return AuthResponse(
            access_token=access_token,
            token_type=AUTH_TOKEN_TYPE,
            expires_in=expires_in,
            user={
                "id": user_id,
                "email": email,
                "full_name": current_user.get("full_name", ""),
                "auth_method": current_user.get("auth_method", AuthMethod.LOCAL.value),
            },
            profile_completed=current_user.get("profile_completed", False),
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Token refresh failed: %s", sanitize_log_value(str(e)), exc_info=True)
        raise internal_error("Failed to refresh token")


@router.get("/verify")
async def verify_token(
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    """
    Verify if the current token is valid.

    Used by frontend to check authentication status without
    making a full user info request.

    Returns:
        Success status and basic user info
    """
    return {
        "success": True,
        "user_id": current_user.get("id") or current_user.get("_id"),
        "email": current_user.get("email"),
        "profile_completed": current_user.get("profile_completed", False),
    }


@router.get("/extension-status")
async def get_extension_status(
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    """
    Get authentication status for Chrome extension.

    Returns user info and token validity status specifically
    formatted for the Chrome extension popup.

    Returns:
        Success status, user info, and extension-specific metadata
    """
    user_id = current_user.get("id") or current_user.get("_id")
    return {
        "success": True,
        "authenticated": True,
        "user": {
            "id": user_id,
            "email": current_user.get("email"),
            "full_name": current_user.get("full_name", ""),
        },
        "profile_completed": current_user.get("profile_completed", False),
        "can_start_workflow": current_user.get("profile_completed", False),
    }


# =============================================================================
# GOOGLE OAUTH ENDPOINTS
# =============================================================================


# =============================================================================
# OAUTH EXCHANGE CODE ENDPOINT
# =============================================================================


# =============================================================================
# PASSWORD RESET ENDPOINTS
# =============================================================================


# Password reset token settings


# Keep backward-compatible aliases pointing to the atomic versions.


@router.put("/change-password")
async def change_password(
    request_data: PasswordChangeRequest,
    response: Response,
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
) -> Dict[str, str]:
    """
    Change password for authenticated user.

    Requires current password verification before setting new password.

    Args:
        request_data: Current password and new password
        response: FastAPI response (for rate-limit headers)
        current_user: Authenticated user
        db: Database session

    Returns:
        Success message

    Raises:
        HTTPException: 400 if current password is wrong, 500 on error
    """
    try:
        user_id = current_user.get("id")

        rate_result = await check_rate_limit_with_headers(
            identifier=f"{user_id}:change_password",
            limit=5,
            window_seconds=3600,
        )
        response.headers["X-RateLimit-Limit"] = str(rate_result.limit)
        response.headers["X-RateLimit-Remaining"] = str(rate_result.remaining)
        response.headers["X-RateLimit-Reset"] = str(rate_result.reset_seconds)
        if not rate_result.allowed:
            raise rate_limit_error("Rate limit exceeded. Maximum 5 password changes per hour.")
        
        result = await db.execute(select(User).where(User.id == uuid.UUID(user_id)))
        user = result.scalar_one_or_none()

        if not user:
            raise not_found_error("User not found")

        # Verify current password
        if not user.password_hash:
            raise validation_error("No password set for this account. Ask the instance operator to reset it (scripts/reset_password.py).")

        if not await asyncio.to_thread(
            _verify_password_safe, request_data.current_password, user.password_hash
        ):
            raise validation_error("Current password is incorrect")

        # Check that new password is different
        if await asyncio.to_thread(
            _verify_password_safe, request_data.new_password, user.password_hash
        ):
            raise validation_error("New password must be different from current password")

        # Hash and set new password
        user.password_hash = await asyncio.to_thread(
            pwd_context.hash, _bcrypt_safe(request_data.new_password)
        )
        user.updated_at = datetime.now(timezone.utc)

        await db.commit()

        # Invalidate all existing tokens so stolen tokens cannot be reused after password change
        await invalidate_all_user_tokens(str(user.id))
        from utils.personal_access_tokens import revoke_all_user_pats

        await revoke_all_user_pats(db, str(user.id))

        # Issue a fresh token so the current session stays alive
        new_token = _make_jwt(
            {"sub": str(user.id), "email": user.email},
            expire_hours=security_settings.jwt_config["expire_hours"],
        )

        structured_logger.log_password_change(user.email)

        return {
            "message": SUCCESS_MESSAGE_PASSWORD_CHANGE,
            "access_token": new_token,
            "token_type": "bearer",
        }

    except HTTPException:
        raise
    except Exception as e:
        await db.rollback()
        logger.error("Password change failed: %s", sanitize_log_value(str(e)), exc_info=True)
        raise internal_error("Failed to change password. Please try again.")


# =============================================================================
# PERSONAL ACCESS TOKENS (CLI / automation)
# =============================================================================


class CreatePatRequest(BaseModel):
    """Request body for creating a personal access token."""

    name: str = Field(..., min_length=1, max_length=100, description="Label for this token")
    expires_days: Optional[int] = Field(
        default=90,
        ge=1,
        le=365,
        description="Days until expiry (omit for no expiry — not recommended)",
    )


class CreatePatResponse(BaseModel):
    """Response when a PAT is created (secret shown once)."""

    id: str
    name: str
    token_prefix: str
    token: str = Field(..., description="Full token — store now; not shown again")
    expires_at: Optional[datetime] = None
    created_at: datetime


class PatListItem(BaseModel):
    id: str
    name: str
    token_prefix: str
    created_at: datetime
    expires_at: Optional[datetime] = None
    last_used_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None
    active: bool


@router.post("/tokens", response_model=CreatePatResponse)
async def create_personal_access_token_endpoint(
    body: CreatePatRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
) -> CreatePatResponse:
    """Create a long-lived personal access token for CLI and automation."""
    from utils.personal_access_tokens import create_personal_access_token, pat_to_dict

    # A PAT must not mint replacement PATs (persistence after revocation).
    # Guards sit before the try so their APIError is not masked as a 500.
    reject_pat_auth(current_user, "create personal access tokens")
    _pat_uid = uuid.UUID(str(current_user.get("id") or current_user.get("_id")))
    _allowed, _remaining = await check_rate_limit(
        identifier=f"pat_create:{_pat_uid}",
        limit=10,
        window_seconds=3600,
    )
    if not _allowed:
        raise rate_limit_error(retry_after=3600)

    try:
        user_id = uuid.UUID(str(current_user.get("id") or current_user.get("_id")))
        row, plaintext = await create_personal_access_token(
            db,
            user_id=user_id,
            name=body.name,
            expires_days=body.expires_days,
        )
        meta = pat_to_dict(row)
        return CreatePatResponse(
            id=meta["id"],
            name=meta["name"],
            token_prefix=meta["token_prefix"],
            token=plaintext,
            expires_at=meta["expires_at"],
            created_at=meta["created_at"],
        )
    except ValueError as exc:
        raise validation_error(str(exc))
    except Exception as e:
        logger.error("PAT create failed: %s", sanitize_log_value(str(e)), exc_info=True)
        raise internal_error("Failed to create personal access token")


@router.get("/tokens")
async def list_personal_access_tokens_endpoint(
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
) -> Dict[str, Any]:
    """List personal access tokens for the current user (metadata only)."""
    from utils.personal_access_tokens import list_personal_access_tokens, pat_to_dict

    try:
        user_id = uuid.UUID(str(current_user.get("id") or current_user.get("_id")))
        rows = await list_personal_access_tokens(db, user_id)
        return {"tokens": [pat_to_dict(r) for r in rows]}
    except Exception as e:
        logger.error("PAT list failed: %s", sanitize_log_value(str(e)), exc_info=True)
        raise internal_error("Failed to list personal access tokens")


@router.delete("/tokens/{token_id}")
async def revoke_personal_access_token_endpoint(
    token_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
) -> Dict[str, Any]:
    """Revoke a personal access token by ID."""
    from utils.personal_access_tokens import revoke_personal_access_token

    try:
        user_id = uuid.UUID(str(current_user.get("id") or current_user.get("_id")))
        try:
            tid = uuid.UUID(token_id)
        except ValueError:
            raise validation_error("Invalid token ID format")
        revoked = await revoke_personal_access_token(db, user_id=user_id, token_id=tid)
        if not revoked:
            raise not_found_error("Personal access token")
        return {"message": "Token revoked", "id": token_id}
    except HTTPException:
        raise
    except Exception as e:
        logger.error("PAT revoke failed: %s", sanitize_log_value(str(e)), exc_info=True)
        raise internal_error("Failed to revoke personal access token")
