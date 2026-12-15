# =============================================================================
# CONSTANTS AND CONFIGURATION
# =============================================================================

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional

import typer

from rolemule_client.errors import ExitCode


# =============================================================================
# CLASSES/FUNCTIONS
# =============================================================================


def load_json_file(path: str) -> Any:
    """Load JSON from a file path or stdin when path is '-'.

    Raises BadParameter (clean CLI error) on missing files / invalid JSON
    instead of a raw traceback.
    """
    try:
        raw = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise typer.BadParameter(f"Cannot read {path}: {exc.strerror or exc}") from exc
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise typer.BadParameter(f"Invalid JSON in {path}: {exc}") from exc


def payload_from_file(
    path: str,
    *,
    wrapper_key: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Load a JSON object for API requests.

    If wrapper_key is set and the file contains a JSON array, wrap it.
    """
    data = load_json_file(path)
    if wrapper_key and isinstance(data, list):
        return {wrapper_key: data}
    if not isinstance(data, dict):
        raise typer.BadParameter("JSON file must contain an object (or array with --wrap)")
    if wrapper_key and wrapper_key not in data:
        raise typer.BadParameter(
            f"JSON file must contain a '{wrapper_key}' key (or be an array)"
        )
    return data


def require_confirm(cli_ctx: Any, confirm: bool, action: str) -> None:
    """Exit unless --confirm was passed for destructive operations."""
    if not confirm:
        from cli.output import emit_error
        from rolemule_client.errors import ApiClientError

        emit_error(
            cli_ctx,
            ApiClientError(
                f"Add --confirm to {action}.",
                status_code=400,
                exit_code=ExitCode.ERROR,
            ),
        )


def filename_from_headers(headers: Dict[str, str], default: str) -> str:
    """Parse filename from Content-Disposition header."""
    disposition = headers.get("content-disposition") or headers.get("Content-Disposition", "")
    if "filename=" in disposition:
        part = disposition.split("filename=", 1)[1].strip().strip('"')
        if part:
            return part
    return default
