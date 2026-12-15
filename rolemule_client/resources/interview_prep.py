# =============================================================================
# CONSTANTS AND CONFIGURATION
# =============================================================================

from __future__ import annotations

from urllib.parse import quote

from typing import Any, Dict

from rolemule_client.constants import API_V1_PREFIX


# =============================================================================
# CLASSES/FUNCTIONS
# =============================================================================

class InterviewPrepResource:
    """Interview prep API resource (/api/v1/interview-prep)."""

    def __init__(self, client: Any) -> None:
        self._client = client
        self._prefix = f"{API_V1_PREFIX}/interview-prep"

    def show(self, session_id: str) -> Dict[str, Any]:
        return self._client.get_json(f"{self._prefix}/{quote(session_id, safe='')}")

    def status(self, session_id: str) -> Dict[str, Any]:
        return self._client.get_json(f"{self._prefix}/{quote(session_id, safe='')}/status")

    def generate(self, session_id: str, *, regenerate: bool = False) -> Dict[str, Any]:
        params = {"regenerate": True} if regenerate else None
        return self._client.post_json(
            f"{self._prefix}/{quote(session_id, safe='')}/generate",
            json={},
            params=params,
        )

    def delete(self, session_id: str) -> None:
        self._client.delete_json(f"{self._prefix}/{quote(session_id, safe='')}")
