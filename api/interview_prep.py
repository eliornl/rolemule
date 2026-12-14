"""
API endpoints for interview preparation generation.
Provides on-demand interview prep materials for completed job applications.
"""

import copy
import uuid
import logging
from typing import Dict, Any, Optional

from fastapi import APIRouter, Depends, HTTPException, status, BackgroundTasks
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, and_, update
from sqlalchemy.orm.attributes import flag_modified

from utils.auth import get_current_user
from utils.database import get_database, get_session
from utils.error_reporting import report_exception
from utils.cache import (
    get_cached_interview_prep,
    cache_interview_prep,
    invalidate_interview_prep,
    is_interview_prep_generating,
    set_interview_prep_generating,
    clear_interview_prep_generating,
    check_rate_limit,
)
from utils.security import sanitize_llm_output
from utils.error_responses import APIError, ErrorCode, internal_error, not_found_error, rate_limit_error, validation_error
from models.database import WorkflowSession
from agents.interview_prep import InterviewPrepAgent
from api.websocket import (
    broadcast_interview_prep_started,
    broadcast_interview_prep_complete,
    broadcast_interview_prep_error,
)
from config.settings import get_settings
from utils.logging_config import sanitize_log_value

# =============================================================================
# CONSTANTS AND CONFIGURATION
# =============================================================================

logger: logging.Logger = logging.getLogger(__name__)
settings = get_settings()
router: APIRouter = APIRouter()

# Rate limiting: 5 interview prep generations per hour
RATE_LIMIT_INTERVIEW_PREP = 5
RATE_LIMIT_WINDOW_SECONDS = 3600  # 1 hour


# =============================================================================
# REQUEST/RESPONSE MODELS
# =============================================================================


class InterviewPrepResponse(BaseModel):
    """Response model for getting interview prep."""
    
    session_id: str = Field(..., description="Workflow session ID")
    has_interview_prep: bool = Field(..., description="Whether interview prep exists")
    interview_prep: Optional[Dict[str, Any]] = Field(
        None, description="Interview preparation materials"
    )
    generated_at: Optional[str] = Field(
        None, description="When the prep was generated"
    )


class InterviewPrepGenerateResponse(BaseModel):
    """Response model for interview prep generation request."""
    
    session_id: str = Field(..., description="Workflow session ID")
    status: str = Field(
        ..., 
        description="Generation status: generating, exists, or completed"
    )
    message: str = Field(..., description="Status message")


class InterviewPrepStatusResponse(BaseModel):
    """Response model for checking interview prep generation status."""
    
    session_id: str = Field(..., description="Workflow session ID")
    has_interview_prep: bool = Field(..., description="Whether interview prep exists")
    is_generating: bool = Field(
        False, description="Whether generation is in progress"
    )
    generated_at: Optional[str] = Field(
        None, description="When the prep was generated"
    )


# =============================================================================
# HELPER FUNCTIONS
# =============================================================================


def _get_user_uuid(current_user: Dict[str, Any]) -> uuid.UUID:
    """Extract and convert user ID to UUID."""
    user_id = current_user.get("id") or current_user.get("_id")
    if isinstance(user_id, str):
        return uuid.UUID(user_id)
    return user_id


# =============================================================================
# API ENDPOINTS
# =============================================================================


@router.get("/{session_id}", response_model=InterviewPrepResponse)
async def get_interview_prep(
    session_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
) -> InterviewPrepResponse:
    """
    Get interview preparation materials for a workflow session.
    
    Returns cached interview prep if available, otherwise checks database.
    
    Args:
        session_id: Workflow session ID
        current_user: Authenticated user from JWT
        db: Database session
        
    Returns:
        InterviewPrepResponse with interview prep data if available
        
    Raises:
        HTTPException: 404 if session not found
    """
    try:
        user_id = _get_user_uuid(current_user)

        # Verify ownership first, then serve from cache if available
        result = await db.execute(
            select(WorkflowSession).where(
                and_(
                    WorkflowSession.session_id == session_id,
                    WorkflowSession.user_id == user_id,
                )
            )
        )
        workflow_session = result.scalar_one_or_none()

        if not workflow_session:
            raise not_found_error("Workflow session not found")

        cached = await get_cached_interview_prep(session_id)
        if cached and "data" in cached:
            return InterviewPrepResponse(
                session_id=session_id,
                has_interview_prep=True,
                interview_prep=cached["data"],
                generated_at=cached.get("cached_at"),
            )

        interview_prep = workflow_session.interview_prep
        generated_at = None
        
        if interview_prep:
            generated_at = interview_prep.get("generated_at")
            # Cache it for future requests
            await cache_interview_prep(session_id, interview_prep)
        
        return InterviewPrepResponse(
            session_id=session_id,
            has_interview_prep=interview_prep is not None,
            interview_prep=interview_prep,
            generated_at=generated_at,
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error('Failed to get interview prep: %s', sanitize_log_value(e), exc_info=True)
        raise internal_error("Failed to get interview prep")


@router.get("/{session_id}/status", response_model=InterviewPrepStatusResponse)
async def get_interview_prep_status(
    session_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
) -> InterviewPrepStatusResponse:
    """
    Check the status of interview prep for a session.
    
    Useful for polling after starting generation.
    
    Args:
        session_id: Workflow session ID
        current_user: Authenticated user from JWT
        db: Database session
        
    Returns:
        InterviewPrepStatusResponse with current status
        
    Raises:
        HTTPException: 404 if session not found
    """
    try:
        user_id = _get_user_uuid(current_user)
        
        # Query database
        result = await db.execute(
            select(WorkflowSession).where(
                and_(
                    WorkflowSession.session_id == session_id,
                    WorkflowSession.user_id == user_id,
                )
            )
        )
        workflow_session = result.scalar_one_or_none()
        
        if not workflow_session:
            raise not_found_error("Workflow session not found")
        
        interview_prep = workflow_session.interview_prep
        has_prep = interview_prep is not None
        generated_at = interview_prep.get("generated_at") if interview_prep else None
        generating = await is_interview_prep_generating(session_id)

        return InterviewPrepStatusResponse(
            session_id=session_id,
            has_interview_prep=has_prep,
            is_generating=generating,
            generated_at=generated_at,
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error('Failed to get interview prep status: %s', sanitize_log_value(e), exc_info=True)
        raise internal_error("Failed to get interview prep status")


@router.post("/{session_id}/generate", response_model=InterviewPrepGenerateResponse)
async def generate_interview_prep(
    session_id: str,
    background_tasks: BackgroundTasks,
    regenerate: bool = False,
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
) -> InterviewPrepGenerateResponse:
    """
    Generate interview preparation materials for a workflow session.
    
    Generates personalized interview prep including predicted questions,
    answer frameworks, and preparation tips. Generation happens in background.
    
    Args:
        session_id: Workflow session ID
        background_tasks: FastAPI background tasks
        regenerate: If True, regenerate even if prep already exists
        current_user: Authenticated user from JWT
        db: Database session
        
    Returns:
        InterviewPrepGenerateResponse with generation status
        
    Raises:
        HTTPException: 400 if workflow not ready, 404 if not found, 429 if rate limited
    """
    try:
        user_id = _get_user_uuid(current_user)

        # Query workflow session
        result = await db.execute(
            select(WorkflowSession).where(
                and_(
                    WorkflowSession.session_id == session_id,
                    WorkflowSession.user_id == user_id,
                )
            )
        )
        workflow_session = result.scalar_one_or_none()
        
        if not workflow_session:
            raise not_found_error("Workflow session not found")
        
        # Verify workflow has required data
        if not workflow_session.job_analysis:
            raise validation_error("Workflow must have job analysis before generating interview prep. Please complete the workflow first.")
        
        # Check if already exists (unless regenerating) — before rate limit so
        # no-op exists responses do not consume the hourly budget.
        if workflow_session.interview_prep and not regenerate:
            return InterviewPrepGenerateResponse(
                session_id=session_id,
                status="exists",
                message="Interview prep already exists. Use regenerate=true to regenerate.",
            )

        # Rate limiting (only when we will actually generate)
        is_allowed, remaining = await check_rate_limit(
            identifier=f"{user_id}:interview_prep",
            limit=RATE_LIMIT_INTERVIEW_PREP,
            window_seconds=RATE_LIMIT_WINDOW_SECONDS,
        )
        if not is_allowed:
            raise rate_limit_error(f"Rate limit exceeded. Maximum {RATE_LIMIT_INTERVIEW_PREP} generations per hour.")

        # Resolve LLM context (BYOK / Ollama)
        from utils.llm_context import require_user_llm_context

        _u, llm_ctx, _p = await require_user_llm_context(db, user_id)
        user_api_key = llm_ctx.user_api_key
        llm_provider = llm_ctx.provider
        from utils.llm_preferences import load_preferred_model
        preferred_model = await load_preferred_model(
            db, user_id, user_api_key, has_credentials=True
        )
        
        # Invalidate cache if regenerating
        if regenerate:
            await invalidate_interview_prep(session_id)

        # Atomically claim the generating slot — returns False if another request already holds it
        claimed = await set_interview_prep_generating(session_id)
        if not claimed:
            raise APIError(ErrorCode.RESOURCE_CONFLICT, "Interview prep generation is already in progress for this session.", status_code=409)

        # Generate in background
        background_tasks.add_task(
            _generate_interview_prep_background,
            session_id=session_id,
            user_id=str(user_id),
            user_api_key=user_api_key,
            preferred_model=preferred_model,
            llm_provider=llm_provider,
        )
        
        logger.info('Started interview prep generation for session %s', sanitize_log_value(session_id))
        
        return InterviewPrepGenerateResponse(
            session_id=session_id,
            status="generating",
            message="Interview prep generation started. Check status endpoint for completion.",
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error('Failed to start interview prep generation: %s', sanitize_log_value(e), exc_info=True)
        raise internal_error("Failed to start interview prep generation")


@router.delete("/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_interview_prep(
    session_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_database),
) -> None:
    """
    Delete interview preparation materials for a workflow session.
    
    Removes interview prep from both database and cache.
    
    Args:
        session_id: Workflow session ID
        current_user: Authenticated user from JWT
        db: Database session
        
    Raises:
        HTTPException: 404 if session not found
    """
    try:
        user_id = _get_user_uuid(current_user)
        
        # Query workflow session
        result = await db.execute(
            select(WorkflowSession).where(
                and_(
                    WorkflowSession.session_id == session_id,
                    WorkflowSession.user_id == user_id,
                )
            )
        )
        workflow_session = result.scalar_one_or_none()
        
        if not workflow_session:
            raise not_found_error("Workflow session not found")
        
        # Clear from database
        workflow_session.interview_prep = None
        flag_modified(workflow_session, "interview_prep")
        await db.commit()
        
        # Clear from cache
        await invalidate_interview_prep(session_id)
        
        logger.info('Deleted interview prep for session %s', sanitize_log_value(session_id))
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error('Failed to delete interview prep: %s', sanitize_log_value(e), exc_info=True)
        raise internal_error("Failed to delete interview prep")


# =============================================================================
# BACKGROUND TASKS
# =============================================================================


async def _generate_interview_prep_background(
    session_id: str,
    user_id: Optional[str] = None,
    user_api_key: Optional[str] = None,
    preferred_model: Optional[str] = None,
    llm_provider: Optional[str] = None,
) -> None:
    """
    Background task to generate interview preparation materials.

    Args:
        session_id: Workflow session ID
        user_id: User ID string for WebSocket broadcasts
        user_api_key: Optional user API key for BYOK mode
        preferred_model: Optional BYOK preferred Gemini model from Settings
    """
    try:
        # Phase 1: load inputs in a short-lived session (no DB connection held during the LLM call)
        async with get_session() as db:
            result = await db.execute(
                select(WorkflowSession).where(WorkflowSession.session_id == session_id)
            )
            workflow_session = result.scalar_one_or_none()

            if not workflow_session:
                logger.error('Workflow session %s not found for interview prep', sanitize_log_value(session_id))
                return

            ws_user_id = user_id or str(workflow_session.user_id)
            job_analysis = copy.deepcopy(workflow_session.job_analysis or {})
            company_research = copy.deepcopy(workflow_session.company_research or {})
            profile_matching = copy.deepcopy(workflow_session.profile_matching or {})
            user_profile = copy.deepcopy(workflow_session.user_data or {})

        # Notify clients that generation is underway
        await broadcast_interview_prep_started(ws_user_id, session_id)

        # Generate interview prep (outside any DB session)
        agent = InterviewPrepAgent()
        interview_prep = await agent.generate(
            job_analysis=job_analysis,
            company_research=company_research,
            profile_matching=profile_matching,
            user_profile=user_profile,
            user_api_key=user_api_key,
            model=preferred_model,
            llm_provider=llm_provider,
        )

        # Sanitize recursively before storing to prevent XSS when rendered
        interview_prep = sanitize_llm_output(interview_prep)

        # Degraded fallbacks (filtered/parse) are not real prep: don't
        # persist or cache them as completed generation. Mark error so
        # the client can retry (interview_prep stays empty, like the
        # exception path below).
        if isinstance(interview_prep, dict) and (
            interview_prep.get("filtered")
            or interview_prep.get("parse_error")
            or interview_prep.get("error")
        ):
            logger.warning(
                'Interview prep generation returned a degraded result for session %s — not persisting',
                sanitize_log_value(session_id),
            )
            await broadcast_interview_prep_error(
                ws_user_id, session_id, "Interview prep generation failed"
            )
            return

        # Phase 2: persist in a fresh session
        async with get_session() as db:
            await db.execute(
                update(WorkflowSession)
                .where(WorkflowSession.session_id == session_id)
                .values(interview_prep=interview_prep)
            )
            await db.commit()

        # Cache result
        await cache_interview_prep(session_id, interview_prep)

        logger.info('Interview prep generated successfully for session %s', sanitize_log_value(session_id))

        # Notify clients that generation completed
        await broadcast_interview_prep_complete(ws_user_id, session_id)

    except Exception as e:
        logger.error('Interview prep generation failed for session %s: %s', sanitize_log_value(session_id), sanitize_log_value(e), exc_info=True)
        await report_exception(e, user_id=user_id)
        # No error state to persist: interview_prep stays empty, so the client can retry.
        try:
            if user_id:
                await broadcast_interview_prep_error(user_id, session_id, "Interview prep generation failed")
        except Exception as broadcast_err:
            logger.debug('Failed to broadcast interview prep error (WebSocket may be closed): %s', sanitize_log_value(broadcast_err), exc_info=True)
    finally:
        # Always clear the generating flag so clients don't get stuck on is_generating=True
        await clear_interview_prep_generating(session_id)
