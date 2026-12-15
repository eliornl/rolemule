"""
Authentication utilities for the RoleMule.
Provides JWT token validation and FastAPI authentication dependencies for protected endpoints.
"""

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, Optional

from fastapi import Depends, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from fastapi import status
import jwt
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import noload

from config.settings import get_security_settings
from utils.database import get_database, get_session
from utils.error_responses import APIError, ErrorCode, forbidden_error
from models.database import RevokedToken, User
from utils.logging_config import sanitize_log_value

# =============================================================================
# CONFIGURATION
# =============================================================================

logger: logging.Logger = logging.getLogger(__name__)
security: HTTPBearer = HTTPBearer()
security_settings = get_security_settings()

# Redis key prefix and buffer for the JWT blocklist
_BLOCKLIST_PREFIX: str = "jwt_blocklist:"
_BLOCKLIST_TTL_BUFFER: int = 60  # extra seconds beyond token expiry


def _as_aware_utc(value: datetime) -> datetime:
    """Return ``value`` as timezone-aware UTC (SQLite loads naive datetimes)."""
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _token_predates_valid_after(iat: Any, tokens_valid_after: Any) -> bool:
    """True when a token was issued (whole seconds) before the user's
    durable invalidation point.

    Strict ``<`` on int seconds: a token issued in the same second as the
    invalidation (e.g. the fresh token from change-password) survives,
    matching the integer encoding of the LocalKV marker.
    """
    if iat is None or tokens_valid_after is None:
        return False
    # Fail closed on malformed claims: an invalidation point that exists
    # but cannot be parsed must reject, never silently accept. (Server-
    # issued tokens/store values are always well-formed; this guards the
    # WS verifier, which calls this outside a try block.)
    if not isinstance(tokens_valid_after, datetime):
        return True
    try:
        iat_ts = int(iat)
    except (TypeError, ValueError):
        return True
    return iat_ts < int(_as_aware_utc(tokens_valid_after).timestamp())


async def _db_user_tokens_valid_after(user_id: str) -> Optional[datetime]:
    """Fetch ``users.tokens_valid_after`` in its own session.

    Returns None when the user exists but was never invalidated. Raises
    LookupError when the user does not exist (or the id is not a UUID) so
    callers can reject tokens for missing users, matching the HTTP
    validator. DB exceptions propagate — callers fail closed.
    """
    try:
        uid = uuid.UUID(str(user_id))
    except (ValueError, TypeError) as e:
        raise LookupError(f"invalid user id: {user_id!s:.8}") from e
    async with get_session() as db:
        result = await db.execute(
            select(User.tokens_valid_after).where(User.id == uid)
        )
        row = result.first()
        if row is None:
            raise LookupError(f"user not found: {user_id!s:.8}")
        return row[0]

# =============================================================================
# AUTHENTICATION DEPENDENCIES
# =============================================================================


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: AsyncSession = Depends(get_database),
) -> Dict[str, Any]:
    """
    Get current authenticated user from JWT token.

    This is the main authentication dependency used across the application.
    It validates the JWT token from either URL parameters or Authorization header,
    then fetches current user information from the database.

    Args:
        credentials: HTTP Bearer token from Authorization header (may be None if using URL params)
        request: FastAPI request object for extracting tokens from query parameters
        db: PostgreSQL database session for user lookup

    Returns:
        Dictionary containing current user information and metadata

    Raises:
        HTTPException: 401 for invalid, expired, or malformed tokens
                       401 for non-existent users
    """
    try:
        # Extract token from request (query params first, then header)
        token = extract_token_from_request(request)

        # If no token found in query params, use the header token
        if not token and credentials:
            token = credentials.credentials

        if not token:
            raise APIError(
                ErrorCode.AUTH_UNAUTHORIZED,
                "No authentication token provided",
                status_code=status.HTTP_401_UNAUTHORIZED,
                headers={"WWW-Authenticate": "Bearer"},
            )

        # Personal access tokens (CLI / automation)
        from utils.personal_access_tokens import PAT_PREFIX, authenticate_pat

        if token.startswith(PAT_PREFIX):
            pat_user = await authenticate_pat(token, db)
            if pat_user:
                return pat_user
            raise APIError(
                ErrorCode.AUTH_TOKEN_INVALID,
                "Invalid or expired personal access token",
                status_code=status.HTTP_401_UNAUTHORIZED,
                headers={"WWW-Authenticate": "Bearer"},
            )

        # Validate and decode JWT token
        user_info: Optional[Dict[str, Any]] = await _validate_jwt_token(token, db)

        if not user_info:
            raise APIError(
                ErrorCode.AUTH_TOKEN_INVALID,
                "Invalid authentication credentials",
                status_code=status.HTTP_401_UNAUTHORIZED,
                headers={"WWW-Authenticate": "Bearer"},
            )

        return user_info

    except jwt.ExpiredSignatureError:
        logger.warning("Token has expired")
        raise APIError(
            ErrorCode.AUTH_TOKEN_EXPIRED,
            "Token has expired",
            status_code=status.HTTP_401_UNAUTHORIZED,
            headers={"WWW-Authenticate": "Bearer"},
        )
    except jwt.InvalidTokenError:
        logger.warning("Invalid token provided")
        raise APIError(
            ErrorCode.AUTH_TOKEN_INVALID,
            "Invalid token",
            status_code=status.HTTP_401_UNAUTHORIZED,
            headers={"WWW-Authenticate": "Bearer"},
        )
    except (APIError, Exception) as e:
        if isinstance(e, APIError):
            raise
        logger.error("Authentication error: %s", sanitize_log_value(str(e)), exc_info=True)
        raise APIError(
            ErrorCode.AUTH_UNAUTHORIZED,
            "Authentication failed",
            status_code=status.HTTP_401_UNAUTHORIZED,
            headers={"WWW-Authenticate": "Bearer"},
        )


async def get_current_user_with_complete_profile(
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    """
    Get current user with complete profile requirement.

    Ensures the current user has completed their profile setup
    before allowing access to profile-dependent endpoints.

    Args:
        current_user: Current user from get_current_user dependency

    Returns:
        User information with complete profile

    Raises:
        HTTPException: 403 if profile is not completed
    """
    if not current_user.get("profile_completed", False):
        raise forbidden_error("Profile setup must be completed to access this resource")

    return current_user


def reject_pat_auth(current_user: Dict[str, Any], action: str) -> None:
    """Forbid personal-access-token callers from credential-level operations.

    PATs are for API automation (analyze/tools/reads). They must not mint
    replacement credentials, refresh into session JWTs (revocation bypass),
    rotate BYOK keys, clear account data, or export the full account —
    a leaked PAT would otherwise persist after revocation of the original.
    """
    if current_user.get("auth_via_pat"):
        raise forbidden_error(
            f"Personal access tokens cannot {action}. "
            "Sign in with your session token to perform this action."
        )


def require_admin(current_user: Dict[str, Any]) -> None:
    """Gate operator endpoints (maintenance, metrics, instance stats).

    Caller must be a session (non-PAT) user whose email is in
    ``ADMIN_EMAILS`` (``"*"`` = any authenticated session user, the legacy
    behavior). Empty allowlist denies everyone — fail closed.
    """
    if current_user.get("auth_via_pat"):
        raise forbidden_error("Admin endpoints require a session token.")
    from config.settings import get_settings

    admins = get_settings().admin_emails or []
    email = str(current_user.get("email", "")).lower()
    if "*" not in admins and email not in admins:
        raise forbidden_error("Admin access required.")


# =============================================================================
# HELPER FUNCTIONS
# =============================================================================


def extract_token_from_request(request: Request) -> Optional[str]:
    """
    Extract authentication token from request.

    For WebSocket connections, tokens may be passed as query parameters because
    the WebSocket protocol does not support custom headers.  For all other HTTP
    requests only the Authorization header is accepted — tokens in URL query
    parameters leak into server logs, browser history, and Referer headers.

    Args:
        request: The FastAPI Request object containing headers and query parameters

    Returns:
        The extracted token or None if not found
    """
    # Allow query-param tokens only for WebSocket upgrade requests
    is_websocket = request.url.path.startswith("/api/v1/ws/")
    if is_websocket:
        token_param: Optional[str] = request.query_params.get(
            "token"
        ) or request.query_params.get("access_token")
        if token_param:
            logger.debug("WebSocket token found in query parameters")
            return token_param

    # For all paths: accept the Authorization header
    auth_header: Optional[str] = request.headers.get("Authorization")
    if auth_header and auth_header.startswith("Bearer "):
        logger.debug("Token found in Authorization header")
        return auth_header.replace("Bearer ", "").strip()

    logger.debug("No token found in request")
    return None


def create_access_token(data: dict, expire_hours: Optional[int] = None) -> str:
    """
    Create a new access token.

    A unique `jti` (JWT ID) and `iat` (issued-at) claim are always added so
    that tokens can be individually revoked via the blocklist.

    Args:
        data: The data to encode in the token.
        expire_hours: Override the default expiry in hours.

    Returns:
        The encoded JWT token.
    """
    to_encode: Dict[str, Any] = data.copy()
    hours = expire_hours if expire_hours is not None else security_settings.jwt_config["expire_hours"]
    now = datetime.now(timezone.utc)
    expire: datetime = now + timedelta(hours=hours)
    to_encode.update({
        "exp": expire,
        "iat": now,
        "nbf": now,
        "jti": str(uuid.uuid4()),
    })
    encoded_jwt: str = jwt.encode(
        to_encode,
        security_settings.jwt_config["secret_key"],
        algorithm=security_settings.jwt_config["algorithm"],
    )
    return encoded_jwt


async def revoke_token(token: str) -> bool:
    """
    Add a JWT to the blocklist so it cannot be used again.

    The ``revoked_tokens`` DB row (schema v5) is authoritative and durable
    across restarts; the LocalKV ``jwt_blocklist:{jti}`` key is written
    best-effort afterwards as an in-process fast path. DB first: returns
    True only when the durable row was persisted (a cache-only revocation
    would silently resurrect on restart) — callers (logout/refresh) treat
    False as a logged warning and proceed regardless.

    Args:
        token: The raw JWT string to revoke.

    Returns:
        True if the token was durably blocklisted, False otherwise.
    """
    try:
        from utils.local_kv import get_redis_client
        payload: Dict[str, Any] = jwt.decode(
            token,
            security_settings.jwt_config["secret_key"],
            algorithms=[security_settings.jwt_config["algorithm"]],
        )
        jti: Optional[str] = payload.get("jti")
        exp = payload.get("exp")

        if not jti or not exp:
            logger.warning("Cannot revoke token: missing jti or exp claim")
            return False

        expires_at = datetime.fromtimestamp(exp, tz=timezone.utc)
        db_ok = False
        try:
            async with get_session() as db:
                await db.execute(
                    sqlite_insert(RevokedToken)
                    .values(jti=jti, expires_at=expires_at)
                    .on_conflict_do_nothing()
                )
            db_ok = True
        except Exception as e:
            logger.error(
                "Failed to persist token revocation to DB (jti=%s): %s",
                sanitize_log_value(sanitize_log_value(jti)[:8]),
                sanitize_log_value(str(e)),
                exc_info=True,
            )

        cache_ok = False
        try:
            ttl = max(1, int(exp - datetime.now(timezone.utc).timestamp()) + _BLOCKLIST_TTL_BUFFER)
            redis_client = await get_redis_client()
            if redis_client:
                await redis_client.setex(f"{_BLOCKLIST_PREFIX}{jti}", ttl, "1")
                cache_ok = True
                logger.info('JWT %s… added to blocklist (TTL %ss)', sanitize_log_value(sanitize_log_value(jti)[:8]), sanitize_log_value(ttl))
            else:
                logger.warning("Token revocation cache unavailable (DB row is authoritative)")
        except Exception as e:
            logger.warning(
                "Token revocation cache write failed (jti=%s): %s",
                sanitize_log_value(sanitize_log_value(jti)[:8]),
                sanitize_log_value(str(e)),
            )

        if db_ok:
            return True
        logger.warning(
            "Token revocation not durable: DB write failed (cache write ok=%s)",
            sanitize_log_value(str(cache_ok)),
        )
        return False

    except jwt.ExpiredSignatureError:
        logger.debug("Revoke called on already-expired token — no-op")
        return True
    except Exception as e:
        logger.error("Token revocation failed: %s", sanitize_log_value(str(e)), exc_info=True)
        return False


_INVALIDATED_PREFIX = "user_invalidated_before:"


async def invalidate_all_user_tokens(user_id: str) -> bool:
    """
    Record a per-user invalidation point, durably and in cache.
    Any token whose `iat` (issued-at, whole seconds) is strictly earlier
    than this point will be rejected, effectively revoking all tokens
    issued before it.

    Ordering: DB first (``users.tokens_valid_after`` — authoritative and
    restart-safe), then the LocalKV marker best-effort as a fast path.
    The cache marker is attempted even when the DB write fails, so the
    in-process check still protects until restart; the return value
    nevertheless reflects the DB write (True only when durable — a
    cache-only invalidation would silently resurrect on restart).
    Updating a nonexistent user affects zero rows and counts as success
    (nothing to invalidate durably), preserving the cache-marker result.

    Used on password change and account compromise recovery.

    Args:
        user_id: UUID string of the user whose tokens should be invalidated.

    Returns:
        True if the durable DB write succeeded, False on DB error
        (including an unparseable user id).
    """
    from utils.local_kv import get_redis_client

    # Integer seconds to match PyJWT's integer `iat` encoding (see
    # _token_predates_valid_after): tokens issued in the same second as
    # the invalidation must survive.
    now = datetime.now(timezone.utc)
    now_ts = int(now.timestamp())

    db_ok = False
    try:
        uid = uuid.UUID(str(user_id))
    except (ValueError, TypeError) as e:
        logger.warning(
            "Cannot invalidate user tokens: invalid user id %s: %s",
            sanitize_log_value(str(user_id)[:8]),
            sanitize_log_value(str(e)),
        )
    else:
        try:
            async with get_session() as db:
                await db.execute(
                    update(User)
                    .where(User.id == uid)
                    .values(tokens_valid_after=now)
                )
            db_ok = True
        except Exception as e:
            logger.error(
                "Failed to persist token invalidation to DB (user=%s): %s",
                sanitize_log_value(sanitize_log_value(str(user_id))[:8]),
                sanitize_log_value(str(e)),
                exc_info=True,
            )

    cache_ok = False
    try:
        redis_client = await get_redis_client()
        if redis_client:
            key = f"{_INVALIDATED_PREFIX}{user_id}"
            # TTL must outlive the longest token it invalidates. Login's
            # remember-me multiplies the base expiry by 30, so a marker that
            # expired earlier would let pre-invalidation tokens resurrect.
            max_lifetime_hours = security_settings.jwt_config["expire_hours"] * 30
            ttl_seconds = max_lifetime_hours * 3600 + _BLOCKLIST_TTL_BUFFER
            await redis_client.set(key, str(now_ts), ex=ttl_seconds)
            cache_ok = True
        else:
            logger.warning("User token invalidation cache unavailable (DB row is authoritative)")
    except Exception as e:
        logger.warning(
            "Failed to write user invalidation cache marker (user=%s): %s",
            sanitize_log_value(sanitize_log_value(str(user_id))[:8]),
            sanitize_log_value(str(e)),
        )

    if db_ok:
        logger.info(
            "Invalidated all tokens for user %s",
            sanitize_log_value(sanitize_log_value(str(user_id))[:8]),
        )
        return True
    logger.warning(
        "User token invalidation not durable: DB write failed (cache write ok=%s)",
        sanitize_log_value(str(cache_ok)),
    )
    return False


async def _is_token_revoked(jti: str, db: Optional[AsyncSession] = None) -> bool:
    """
    Check whether a token JTI is in the blocklist.

    Fast path: a LocalKV hit (or any cache error) decides immediately —
    cache errors fail **closed**. On a cache miss (or unavailable cache)
    the authoritative ``revoked_tokens`` DB row decides: an unexpired row
    revokes, no/expired row does not. Any DB error fails **closed**, so a
    store outage cannot be exploited to bypass revocation. This DB
    fallback is what makes revocation survive a server restart.

    Args:
        jti: The JWT ID to look up.
        db: Optional caller session for the DB fallback (HTTP validator
            passes its request session to avoid a second checkout on the
            cache-miss path). None opens a dedicated session (WS path).

    Returns:
        True if the token has been revoked (or a store is unreachable), False otherwise.
    """
    try:
        from utils.local_kv import get_redis_client
        redis_client = await get_redis_client()
        if redis_client is not None:
            result = await redis_client.get(f"{_BLOCKLIST_PREFIX}{jti}")
            if result is not None:
                return True
            # Cache miss: fall through to the DB fallback below.
        else:
            logger.debug("Blocklist check: cache unavailable — falling back to DB")
    except Exception as e:
        logger.warning("Blocklist check failed (cache error): %s — failing closed (token treated as revoked)", sanitize_log_value(str(e)))
        return True

    try:
        if db is not None:
            row = await db.get(RevokedToken, jti)
        else:
            async with get_session() as fallback_db:
                row = await fallback_db.get(RevokedToken, jti)
        if row is None:
            return False
        if _as_aware_utc(row.expires_at) <= datetime.now(timezone.utc):
            # Expired blocklist row: the token itself is expired too.
            return False
        return True
    except Exception as e:
        logger.warning("Blocklist check failed (DB error): %s — failing closed (token treated as revoked)", sanitize_log_value(str(e)))
        return True


async def _validate_jwt_token(
    token: str, db: AsyncSession
) -> Optional[Dict[str, Any]]:
    """
    Validate JWT token and return user information from database.

    This internal function handles JWT token validation and user lookup.
    It ensures the token is valid and the user still exists in the database.

    Args:
        token: JWT token string to validate
        db: PostgreSQL database session for user lookup

    Returns:
        Dictionary containing user information if valid, None otherwise

    Raises:
        jwt.ExpiredSignatureError: If token has expired
        jwt.InvalidTokenError: If token is malformed or invalid

    Note:
        This is an internal function and should not be called directly.
        Use the authentication dependencies instead.
    """
    try:
        # Decode and validate JWT token
        payload: Dict[str, Any] = jwt.decode(
            token,
            security_settings.jwt_config["secret_key"],
            algorithms=[security_settings.jwt_config["algorithm"]],
        )

        # Reject non-access tokens used as access tokens (e.g., password_reset tokens)
        token_type: Optional[str] = payload.get("type")
        if token_type is not None and token_type != "access":
            logger.warning("Rejected token with wrong type (type=%s)", sanitize_log_value(str(token_type)))
            return None

        # Check revocation blocklist
        jti: Optional[str] = payload.get("jti")
        if jti and await _is_token_revoked(jti, db):
            logger.warning("Rejected revoked token (jti=%s)", sanitize_log_value(sanitize_log_value(jti)[:8] if jti else "?"))
            return None

        # Check per-user invalidation timestamp (set on password change, account recovery)
        user_id_for_check: Optional[str] = payload.get("sub") or payload.get("user_id") or payload.get("id")
        iat: Optional[float] = payload.get("iat")
        if user_id_for_check and iat is not None:
            try:
                from utils.local_kv import get_redis_client
                redis_client = await get_redis_client()
                if redis_client:
                    inv_key = f"{_INVALIDATED_PREFIX}{user_id_for_check}"
                    inv_ts = await redis_client.get(inv_key)
                    if inv_ts and float(inv_ts) > iat:
                        logger.warning(
                            "Rejected token issued before user invalidation (user=%s)",
                            sanitize_log_value(sanitize_log_value(str(user_id_for_check))[:8]),
                        )
                        return None
            except Exception as e:
                # Fail closed, matching the blocklist check above: a cache
                # error must not silently accept pre-invalidation tokens.
                logger.warning(
                    "User invalidation check failed (cache error): %s — rejecting token",
                    sanitize_log_value(str(e)),
                )
                return None

        # Extract user information from token payload
        # Look for user ID in multiple fields for compatibility
        user_id_str: Optional[str] = (
            payload.get("sub") or payload.get("user_id") or payload.get("id")
        )

        # Validate required fields are present
        if not user_id_str:
            logger.warning("Token missing user ID field (checked sub, user_id, and id)")
            return None

        # Convert string to UUID
        try:
            user_id = uuid.UUID(user_id_str)
        except (ValueError, TypeError) as e:
            logger.error(
                "Invalid UUID format for user_id: %s, error: %s",
                sanitize_log_value(str(user_id_str)),
                sanitize_log_value(str(e)),
                exc_info=True,
            )
            return None

        # Fetch current user information from database using SQLAlchemy.
        # noload(User.profile): the auth dict never reads .profile, and the
        # relationship default is selectin (an extra profile SELECT per call).
        result = await db.execute(
            select(User).where(User.id == user_id).options(noload(User.profile))
        )
        user: Optional[User] = result.scalar_one_or_none()

        if not user:
            logger.warning("User not found in database: %s", sanitize_log_value(str(user_id)))
            return None

        # Durable per-user invalidation check (schema v5): the LocalKV
        # marker above is only a fast path and does not survive restarts.
        # Strict int-second comparison — same-second tokens survive.
        if iat is not None and _token_predates_valid_after(
            iat, getattr(user, "tokens_valid_after", None)
        ):
            logger.warning(
                "Rejected token issued before user invalidation (DB) (user=%s)",
                sanitize_log_value(sanitize_log_value(str(user_id))[:8]),
            )
            return None

        # Return comprehensive user information
        return {
            "id": str(user.id),
            "_id": str(user.id),  # For backward compatibility
            "email": user.email,
            "auth_method": user.auth_method,
            "full_name": user.full_name,
            "profile_completed": user.profile_completed,
            "has_password": user.password_hash is not None,
            "created_at": user.created_at,
            "updated_at": user.updated_at,
            "last_login": user.last_login,
        }

    except jwt.ExpiredSignatureError:
        logger.warning("Token validation failed: Token has expired")
        raise
    except jwt.InvalidTokenError:
        logger.warning("Token validation failed: Invalid token")
        raise
    except Exception as e:
        logger.error("Unexpected error during token validation: %s", sanitize_log_value(str(e)), exc_info=True)
        return None
