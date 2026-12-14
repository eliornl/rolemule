"""Shared helper to resolve per-user LLM context for API endpoints."""

from __future__ import annotations

from typing import Optional, Tuple
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.database import User, UserWorkflowPreferences
from utils.error_responses import no_api_key_error, not_found_error, validation_error
from utils.llm.availability import UserLLMContext, resolve_user_llm_context


def get_user_uuid(current_user) -> UUID:
    """Extract the authenticated user's UUID from a token payload dict.

    Canonical replacement for the per-module ``_get_user_uuid`` copies:
    accepts ``id`` or ``_id``, converts strings, and raises
    ``validation_error`` when missing/malformed.
    """
    user_id = current_user.get("id") or current_user.get("_id")
    if not user_id:
        raise validation_error("Invalid user session. Please login again.")
    if isinstance(user_id, str):
        try:
            return UUID(user_id)
        except ValueError:
            raise validation_error("Invalid user ID format.")
    return user_id


async def require_user_llm_context(
    db: AsyncSession,
    user_id: UUID,
    *,
    user: Optional[User] = None,
) -> Tuple[User, UserLLMContext, Optional[UserWorkflowPreferences]]:
    """
    Load user + prefs, resolve LLM context, or raise CFG_6001 / not found.

    Args:
        db: Async DB session
        user_id: Authenticated user id
        user: Optional pre-loaded User row

    Returns:
        (user, context, prefs_row)

    Raises:
        APIError: not_found or no_api_key_error
    """
    if user is None:
        result = await db.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
    if not user:
        raise not_found_error("User not found")

    prefs_result = await db.execute(
        select(UserWorkflowPreferences).where(
            UserWorkflowPreferences.user_id == user_id
        )
    )
    prefs = prefs_result.scalar_one_or_none()
    ctx = resolve_user_llm_context(user, prefs)
    if not ctx.ready:
        raise no_api_key_error()
    return user, ctx, prefs
