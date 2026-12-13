"""
Admin API endpoints for system management.
Provides maintenance mode control and system status.
Protected by the require_admin dependency — only users with is_admin=True may call these.
"""

import logging
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select, func, case
from sqlalchemy.ext.asyncio import AsyncSession

from models.database import User, WorkflowSession, JobApplication, WorkflowStatusEnum
from utils.auth import require_admin
from utils.database import get_database
from utils.error_responses import APIError, internal_error
from utils.logging_config import mask_email, sanitize_log_value
from utils.maintenance import (
    get_maintenance_info,
    enable_maintenance_mode,
    disable_maintenance_mode,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/admin", tags=["admin"])


# =============================================================================
# REQUEST/RESPONSE MODELS
# =============================================================================


class MaintenanceRequest(BaseModel):
    """Request model for maintenance mode."""
    
    enabled: bool = Field(..., description="Enable or disable maintenance mode")
    message: Optional[str] = Field(
        None, 
        description="Custom maintenance message to display",
        max_length=500
    )
    estimated_end: Optional[str] = Field(
        None,
        description="Estimated end time (e.g., '2 hours', '15:00 UTC')",
        max_length=100
    )


class MaintenanceResponse(BaseModel):
    """Response model for maintenance status."""
    
    enabled: bool
    message: Optional[str]
    estimated_end: Optional[str]


# =============================================================================
# ADMIN ENDPOINTS
# =============================================================================


@router.get("/maintenance", response_model=MaintenanceResponse)
async def get_maintenance_status(
    current_user: Dict[str, Any] = Depends(require_admin),
) -> MaintenanceResponse:
    """
    Get current maintenance mode status.
    
    Args:
        current_user: Authenticated user (required)
        
    Returns:
        Current maintenance mode status and settings
    """
    try:
        info = await get_maintenance_info()
        return MaintenanceResponse(
            enabled=info.get("enabled", False),
            message=info.get("message"),
            estimated_end=info.get("estimated_end"),
        )
    except Exception as e:
        logger.error('Failed to get maintenance status: %s', sanitize_log_value(e), exc_info=True)
        raise internal_error("Failed to get maintenance status")


@router.post("/maintenance", response_model=MaintenanceResponse)
async def set_maintenance_mode(
    request_data: MaintenanceRequest,
    current_user: Dict[str, Any] = Depends(require_admin),
) -> MaintenanceResponse:
    """
    Enable or disable maintenance mode. Requires admin role.

    Args:
        request_data: Maintenance mode settings
        current_user: Authenticated user (required)
        
    Returns:
        Updated maintenance mode status
        
    Raises:
        HTTPException: 500 if operation fails
    """
    try:
        user_email = current_user.get("email", "unknown")
        
        if request_data.enabled:
            # Enable maintenance mode
            success = await enable_maintenance_mode(
                message=request_data.message,
                estimated_end=request_data.estimated_end,
            )
            if not success:
                raise internal_error("Failed to enable maintenance mode. Check cache/database connection.")
            logger.warning(
                "Maintenance mode ENABLED by %s. Message: %s, Estimated end: %s",
                mask_email(user_email),
                sanitize_log_value(request_data.message),
                sanitize_log_value(request_data.estimated_end),
            )
        else:
            # Disable maintenance mode
            success = await disable_maintenance_mode()
            if not success:
                raise internal_error("Failed to disable maintenance mode. Check cache/database connection.")
            logger.info('Maintenance mode DISABLED by %s', mask_email(user_email))
        
        # Return updated status
        info = await get_maintenance_info()
        return MaintenanceResponse(
            enabled=info.get("enabled", False),
            message=info.get("message"),
            estimated_end=info.get("estimated_end"),
        )
        
    except APIError:
        raise
    except Exception as e:
        logger.error('Failed to set maintenance mode: %s', sanitize_log_value(e), exc_info=True)
        raise internal_error("Failed to update maintenance mode")


@router.delete("/maintenance")
async def clear_maintenance_mode(
    current_user: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, str]:
    """
    Quick endpoint to disable maintenance mode.
    
    Equivalent to POST with enabled=false.
    
    Args:
        current_user: Authenticated user (required)
        
    Returns:
        Success message
    """
    try:
        user_email = current_user.get("email", "unknown")
        
        success = await disable_maintenance_mode()
        if not success:
            raise internal_error("Failed to disable maintenance mode")
        
        logger.info('Maintenance mode DISABLED by %s', mask_email(user_email))
        return {"message": "Maintenance mode disabled successfully"}
        
    except APIError:
        raise
    except Exception as e:
        logger.error('Failed to disable maintenance mode: %s', sanitize_log_value(e), exc_info=True)
        raise internal_error("Failed to disable maintenance mode")


# =============================================================================
# BUSINESS METRICS
# =============================================================================


class WorkflowMetrics(BaseModel):
    """Breakdown of workflow session counts by status."""

    total: int
    completed: int
    failed: int
    in_progress: int
    success_rate_pct: float


class MetricsResponse(BaseModel):
    """Response model for the admin metrics endpoint."""

    generated_at: str
    users: Dict[str, int]
    workflows: WorkflowMetrics
    applications: Dict[str, int]


@router.get("/metrics", response_model=MetricsResponse)
async def get_metrics(
    current_user: Dict[str, Any] = Depends(require_admin),
    db: AsyncSession = Depends(get_database),
) -> MetricsResponse:
    """
    Return aggregate business metrics pulled live from the database.

    Args:
        current_user: Authenticated admin user
        db: Database session

    Returns:
        MetricsResponse with user, workflow, and application stats

    Raises:
        APIError: 500 if database query fails
    """
    try:
        now = datetime.now(timezone.utc)
        thirty_days_ago = now - timedelta(days=30)
        seven_days_ago = now - timedelta(days=7)

        # ── Users (one conditional-aggregation query) ──────────────────────
        user_counts = (
            await db.execute(
                select(
                    func.count(User.id).label("total"),
                    func.sum(
                        case((User.created_at >= thirty_days_ago, 1), else_=0)
                    ).label("new_last_30d"),
                    func.sum(
                        case((User.last_login >= seven_days_ago, 1), else_=0)
                    ).label("active_last_7d"),
                    func.sum(
                        case((User.email_verified.is_(True), 1), else_=0)
                    ).label("email_verified"),
                )
            )
        ).one()
        total_users = int(user_counts.total or 0)
        new_users_30d = int(user_counts.new_last_30d or 0)
        active_users_7d = int(user_counts.active_last_7d or 0)
        verified_users = int(user_counts.email_verified or 0)

        # ── Workflows ──────────────────────────────────────────────────────
        workflow_counts = (
            await db.execute(
                select(
                    func.count(WorkflowSession.session_id).label("total"),
                    func.sum(
                        case(
                            (WorkflowSession.workflow_status == WorkflowStatusEnum.COMPLETED.value, 1),
                            else_=0,
                        )
                    ).label("completed"),
                    func.sum(
                        case(
                            (WorkflowSession.workflow_status == WorkflowStatusEnum.FAILED.value, 1),
                            else_=0,
                        )
                    ).label("failed"),
                    func.sum(
                        case(
                            (WorkflowSession.workflow_status == WorkflowStatusEnum.IN_PROGRESS.value, 1),
                            else_=0,
                        )
                    ).label("in_progress"),
                )
            )
        ).one()

        wf_total = int(workflow_counts.total or 0)
        wf_completed = int(workflow_counts.completed or 0)
        wf_failed = int(workflow_counts.failed or 0)
        wf_in_progress = int(workflow_counts.in_progress or 0)
        success_rate = round((wf_completed / wf_total * 100) if wf_total > 0 else 0.0, 1)

        # ── Applications (one conditional-aggregation query) ───────────────
        app_counts = (
            await db.execute(
                select(
                    func.count(JobApplication.id).label("total"),
                    func.sum(
                        case((JobApplication.created_at >= thirty_days_ago, 1), else_=0)
                    ).label("new_last_30d"),
                ).where(JobApplication.deleted_at.is_(None))
            )
        ).one()
        total_applications = int(app_counts.total or 0)
        new_applications_30d = int(app_counts.new_last_30d or 0)

        return MetricsResponse(
            generated_at=now.isoformat(),
            users={
                "total": int(total_users or 0),
                "new_last_30d": int(new_users_30d or 0),
                "active_last_7d": int(active_users_7d or 0),
                "email_verified": int(verified_users or 0),
            },
            workflows=WorkflowMetrics(
                total=wf_total,
                completed=wf_completed,
                failed=wf_failed,
                in_progress=wf_in_progress,
                success_rate_pct=success_rate,
            ),
            applications={
                "total": int(total_applications or 0),
                "new_last_30d": int(new_applications_30d or 0),
            },
        )

    except Exception as e:
        logger.error('Failed to fetch metrics: %s', sanitize_log_value(e), exc_info=True)
        raise internal_error("Failed to fetch metrics")
