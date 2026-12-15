# =============================================================================
# CONSTANTS AND CONFIGURATION
# =============================================================================

from __future__ import annotations

import time
from typing import Any, Callable, Dict, Optional

from rolemule_client.errors import ApiClientError

_MAX_CONSECUTIVE_TRANSPORT_FAILURES = 3


def _call_status(get_status: Callable[[], Dict[str, Any]], failures: list) -> Optional[Dict[str, Any]]:
    """Call get_status, tolerating transient transport failures.

    Returns None for a tolerated failure (caller keeps polling); after
    _MAX_CONSECUTIVE_TRANSPORT_FAILURES in a row, re-raises so callers'
    timeout handling can surface a clean error with session context
    instead of a raw traceback.
    """
    try:
        result = get_status()
    except ApiClientError:
        failures[0] += 1
        if failures[0] > _MAX_CONSECUTIVE_TRANSPORT_FAILURES:
            raise
        return None
    failures[0] = 0
    return result


WORKFLOW_STOP_STATUSES = frozenset(
    {
        "awaiting_confirmation",
        "analysis_complete",
        "completed",
        "failed",
    }
)


class WorkflowPollTimeout(TimeoutError):
    """Raised when workflow polling exceeds the configured timeout."""

    def __init__(self, session_id: str, last_status: Optional[Dict[str, Any]] = None) -> None:
        self.session_id = session_id
        self.last_status = last_status or {}
        super().__init__(f"Workflow {session_id} did not reach a terminal status in time")


# =============================================================================
# CLASSES/FUNCTIONS
# =============================================================================


def wait_for_terminal_status(
    get_status: Callable[[], Dict[str, Any]],
    *,
    interval_seconds: float = 3.0,
    timeout_seconds: float = 600.0,
    on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """
    Poll workflow status until a stop state or timeout.

    Stop states: awaiting_confirmation, analysis_complete, completed, failed.
    """
    interval_seconds = max(0.1, interval_seconds)
    deadline = time.monotonic() + timeout_seconds
    last: Dict[str, Any] = {}
    failures = [0]

    while True:
        result = _call_status(get_status, failures)
        if result is not None:
            last = result
            if on_progress:
                on_progress(last)

        status = last.get("status")
        if status in WORKFLOW_STOP_STATUSES:
            return last

        if time.monotonic() >= deadline:
            session_id = str(last.get("session_id") or "")
            raise WorkflowPollTimeout(session_id, last)

        time.sleep(interval_seconds)


class InterviewPollTimeout(TimeoutError):
    """Raised when interview prep polling exceeds timeout or generation failed."""

    def __init__(
        self,
        session_id: str,
        *,
        last_status: Optional[Dict[str, Any]] = None,
        generation_failed: bool = False,
    ) -> None:
        self.session_id = session_id
        self.last_status = last_status or {}
        self.generation_failed = generation_failed
        if generation_failed:
            super().__init__(f"Interview prep generation failed for session {session_id}")
        else:
            super().__init__(f"Interview prep for session {session_id} did not complete in time")


def wait_for_interview_prep(
    get_status: Callable[[], Dict[str, Any]],
    *,
    interval_seconds: float = 3.0,
    timeout_seconds: float = 600.0,
    on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """Poll until interview prep exists and generation is no longer in progress."""
    interval_seconds = max(0.1, interval_seconds)
    deadline = time.monotonic() + timeout_seconds
    last: Dict[str, Any] = {}
    failures = [0]

    while True:
        result = _call_status(get_status, failures)
        if result is not None:
            last = result
            if on_progress:
                on_progress(last)
        elif last:
            # transport hiccup: keep prior state, keep polling until deadline
            pass

        if last.get("has_interview_prep") and not last.get("is_generating"):
            return last

        if not last.get("is_generating") and not last.get("has_interview_prep"):
            session_id = str(last.get("session_id") or "")
            raise InterviewPollTimeout(session_id, last_status=last, generation_failed=True)

        if time.monotonic() >= deadline:
            session_id = str(last.get("session_id") or "")
            raise InterviewPollTimeout(session_id, last_status=last)

        time.sleep(interval_seconds)


class CvPollTimeout(TimeoutError):
    """Raised when CV optimization polling times out or fails without a result."""

    def __init__(
        self,
        session_id: str,
        *,
        last_status: Optional[Dict[str, Any]] = None,
        failed: bool = False,
    ) -> None:
        self.session_id = session_id
        self.last_status = last_status or {}
        self.failed = failed
        if failed:
            super().__init__(f"CV optimization failed for session {session_id}")
        else:
            super().__init__(f"CV optimization for session {session_id} did not complete in time")


def wait_for_cv_optimization(
    get_status: Callable[[], Dict[str, Any]],
    *,
    interval_seconds: float = 3.0,
    timeout_seconds: float = 600.0,
    on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """Poll until CV optimization has a result and is no longer running."""
    interval_seconds = max(0.1, interval_seconds)
    deadline = time.monotonic() + timeout_seconds
    last: Dict[str, Any] = {}
    failures = [0]

    while True:
        result = _call_status(get_status, failures)
        if result is not None:
            last = result
            if on_progress:
                on_progress(last)

        if last.get("has_result") and not last.get("is_running"):
            return last

        if not last.get("is_running") and not last.get("has_result"):
            session_id = str(last.get("session_id") or "")
            raise CvPollTimeout(session_id, last_status=last, failed=True)

        if time.monotonic() >= deadline:
            session_id = str(last.get("session_id") or "")
            raise CvPollTimeout(session_id, last_status=last)

        time.sleep(interval_seconds)
