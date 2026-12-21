"""Configuration validation for custom OpenAI-compatible gateways."""

from __future__ import annotations

from urllib.parse import urlsplit


def normalize_custom_base_url(value: str | None) -> str:
    """Normalize and validate an administrator-configured gateway URL."""
    base_url = (value or "").strip().rstrip("/")

    if not base_url:
        raise ValueError("Custom AI provider base URL is not configured.")

    try:
        parsed = urlsplit(base_url)

        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or "?" in base_url
            or "#" in base_url
            or "\\" in base_url
            or any(char.isspace() or ord(char) < 32 for char in base_url)
        ):
            raise ValueError("Invalid base URL")

        # Accessing port validates its format and range.
        _ = parsed.port

    except ValueError:
        raise ValueError(
            "Custom AI provider base URL is invalid."
        ) from None

    return base_url