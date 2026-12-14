"""Runtime secrets and data-directory helpers for self-hosted installs.

Secrets are read from the environment first, then from ``<data>/secrets.json``.
When neither has a usable value, a new secret is generated once and persisted
with ``0600`` permissions so restarts keep sessions and encrypted API keys valid.

This module must not import ``config.settings`` (settings imports it).
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

logger = logging.getLogger(__name__)

DEFAULT_DATA_DIR = "data"
SECRETS_FILENAME = "secrets.json"
_PLACEHOLDER_PREFIX = "REPLACE_WITH_"


def get_data_dir() -> Path:
    """Return the runtime data directory (``ROLEMULE_DATA_DIR`` or ``./data``)."""
    raw = (os.getenv("ROLEMULE_DATA_DIR") or DEFAULT_DATA_DIR).strip()
    return Path(raw).expanduser()


def get_secrets_path() -> Path:
    """Return the path of the persisted secrets file."""
    return get_data_dir() / SECRETS_FILENAME


def _is_placeholder(value: object) -> bool:
    """True when a value is empty or an unfilled ``REPLACE_WITH_*`` template."""
    if value is None:
        return True
    text = str(value).strip()
    return not text or text.upper().startswith(_PLACEHOLDER_PREFIX)


def _quarantine(path: Path) -> Path:
    """Move an unreadable secrets file aside so it can be inspected/recovered."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    dest = path.with_name(f"{path.name}.corrupt-{stamp}")
    try:
        path.replace(dest)
    except OSError:
        logger.warning(
            "Could not quarantine corrupt secrets file at %s", path, exc_info=True
        )
        return path
    return dest


def _fail_corrupt(path: Path, detail: str) -> RuntimeError:
    """Build the error raised when the secrets file cannot be trusted.

    Silently regenerating would invalidate every session and orphan all
    stored (encrypted) BYOK keys, so a corrupt file is a hard startup error:
    the original is quarantined for recovery and a human decides next steps.
    """
    quarantined = _quarantine(path)
    return RuntimeError(
        f"Runtime secrets file {path} is unreadable or corrupt ({detail}). "
        f"The original was preserved at {quarantined}. Fix it, restore it "
        f"from backup, or remove it and restart to generate fresh secrets "
        f"(existing sessions and stored API keys will be invalidated)."
    )


def _load_secrets(path: Path) -> dict[str, str]:
    """Read the secrets file; raise (after quarantining) if it is corrupt."""
    if not path.exists():
        return {}
    try:
        os.chmod(path, 0o600)  # tighten pre-existing loose files; best-effort
    except OSError:
        logger.debug(
            "Could not tighten permissions on secrets file at %s", path, exc_info=True
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise _fail_corrupt(path, str(exc)) from exc
    if not isinstance(data, dict):
        raise _fail_corrupt(path, "top-level JSON value is not an object")
    return {str(key): str(value) for key, value in data.items() if not _is_placeholder(value)}


def _write_secrets(path: Path, data: dict[str, str]) -> None:
    """Atomically write the secrets file with owner-only permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".secrets-", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except BaseException as exc:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            logger.debug("Could not remove temporary secrets file %s", tmp_path, exc_info=True)
        if isinstance(exc, OSError):
            raise RuntimeError(
                f"Cannot write runtime secrets to {path}. Make sure the data "
                f"directory ({path.parent}) is writable — in Docker, mount a "
                f"writable volume at /app/data."
            ) from exc
        raise


def get_or_create_secret(name: str, factory: Callable[[], str]) -> str:
    """Return an env secret, a persisted secret, or a newly generated one.

    Environment variables always win, except unfilled ``REPLACE_WITH_*``
    placeholders, which are treated as unset.
    """
    env_value = os.getenv(name)
    if not _is_placeholder(env_value):
        return str(env_value).strip()

    path = get_secrets_path()
    data = _load_secrets(path)
    existing = data.get(name)
    if existing is not None:
        return str(existing)

    value = factory()
    data[name] = value
    _write_secrets(path, data)
    logger.info("Generated %s in %s", name, path)
    return value


def generate_jwt_secret() -> str:
    """Generate a strong JWT signing secret."""
    return secrets.token_urlsafe(48)


def generate_encryption_key() -> str:
    """Generate a valid Fernet key for stored provider API keys."""
    from cryptography.fernet import Fernet

    return Fernet.generate_key().decode()
