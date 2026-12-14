"""
Shared skeleton for the six single-call career-tool agents.

Each subclass keeps its public signature, prompt constants, input formatting,
and result schema; this base owns the identical control flow around the LLM
call: client resolution, structured logging, filtered/parse-error fallbacks,
JSON parsing, and ``generated_at``/``version`` stamping. BYOK values travel
as locals (never instance state), so concurrent calls on one instance cannot
cross-talk keys between users.

Subclasses must pass ``client_getter=get_gemini_client`` resolved in their own
module so existing test patch points (``agents.<module>.get_gemini_client``)
keep working.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional

from utils.llm_parsing import parse_json_from_llm_response
from utils.logging_config import get_structured_logger, sanitize_log_value

logger = logging.getLogger(__name__)
structured_logger = get_structured_logger(__name__)

NormalizeFn = Callable[[Dict[str, Any]], Dict[str, Any]]
FallbackFn = Callable[[str], Dict[str, Any]]


def str_field(parsed: Dict[str, Any], key: str, default: str = "") -> str:
    """String field from parsed LLM JSON; wrong types fall back to default."""
    value = parsed.get(key)
    if isinstance(value, str):
        return value
    if value is None:
        return default
    return str(value) if not isinstance(value, (dict, list)) else default


def opt_str_field(parsed: Dict[str, Any], key: str) -> Optional[str]:
    """Optional string field; None stays None, wrong types become None."""
    value = parsed.get(key)
    return value if isinstance(value, str) else None


def list_field(parsed: Dict[str, Any], key: str) -> list:
    """List field from parsed LLM JSON; non-lists become []."""
    value = parsed.get(key)
    return value if isinstance(value, list) else []


def dict_field(parsed: Dict[str, Any], key: str) -> Dict[str, Any]:
    """Dict field from parsed LLM JSON; non-dicts become {}."""
    value = parsed.get(key)
    return value if isinstance(value, dict) else {}


def bool_field(parsed: Dict[str, Any], key: str, default: bool = False) -> bool:
    """Bool field from parsed LLM JSON; non-bools fall back to default."""
    value = parsed.get(key)
    return value if isinstance(value, bool) else default


class CareerToolAgent:
    """
    Base for single-call career tools (follow-up, thank-you, reference,
    rejection, salary, job comparison).

    Attributes:
        agent_name: Structured-logger name, e.g. ``"thank_you_writer"``.
        system: System prompt (module ``SYSTEM_CONTEXT``).
        temperature: Generation temperature.
    """

    agent_name: str = "career_tool"
    system: str = ""
    temperature: float = 0.7

    @staticmethod
    def _stamp(result: Dict[str, Any]) -> Dict[str, Any]:
        """Add generated_at/version to a result dict (once, everywhere)."""
        result["generated_at"] = datetime.now(timezone.utc).isoformat()
        result["version"] = "1.0"
        return result

    async def _run(
        self,
        prompt: str,
        *,
        client_getter: Callable[[], Any],
        user_api_key: Optional[str],
        model: Optional[str],
        llm_provider: Optional[str],
        max_tokens: int,
        normalize: NormalizeFn,
        filtered_result: FallbackFn,
        parse_error_result: FallbackFn,
        tier: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Run the single LLM call and shape the result.

        Args:
            prompt: Fully formatted user prompt.
            client_getter: Async callable returning the LLM client (the
                subclass module's ``get_gemini_client``, for test patching).
            user_api_key: Decrypted BYOK key for the user (or None).
            model: User's preferred model override (or None).
            llm_provider: Resolved provider name (or None).
            max_tokens: Output token cap for the call.
            normalize: Maps parsed LLM JSON to the success result dict
                (without generated_at/version; stamped here).
            filtered_result: Builds the fallback from the filter message.
            parse_error_result: Builds the fallback from the raw response.
            tier: Optional client tier (e.g. "lite" for structured analysis).

        Returns:
            Stamped result dict (success, filtered, or parse-error shape).

        Raises:
            Exception: Propagates LLM client failures after logging.
        """
        client = await client_getter()
        structured_logger.log_agent_start(self.agent_name, None)
        start_time = datetime.now(timezone.utc)
        try:
            response = await client.generate(
                prompt=prompt,
                system=self.system,
                temperature=self.temperature,
                max_tokens=max_tokens,
                user_api_key=user_api_key,
                model=model,
                provider=llm_provider,
                tier=tier,
                json_mode=True,
            )
        except Exception as exc:
            duration_ms = (datetime.now(timezone.utc) - start_time).total_seconds() * 1000
            structured_logger.log_agent_error(self.agent_name, None, exc, duration_ms)
            logger.error(
                "%s generation failed: %s",
                self.agent_name,
                sanitize_log_value(str(exc)),
                exc_info=True,
            )
            raise

        duration_ms = (datetime.now(timezone.utc) - start_time).total_seconds() * 1000
        if not isinstance(response, dict):
            response = {}
        raw_text = response.get("response", "")
        response_text = (
            raw_text if isinstance(raw_text, str) else "" if raw_text is None else str(raw_text)
        )

        if response.get("filtered"):
            structured_logger.log_agent_complete(self.agent_name, None, duration_ms)
            return self._stamp(filtered_result(response_text))

        parsed = parse_json_from_llm_response(response_text)
        if not parsed:
            logger.error(
                "Failed to parse %s response: %s",
                self.agent_name,
                sanitize_log_value(response_text[:200]),
            )
            structured_logger.log_agent_error(
                self.agent_name, None, Exception("JSON parse failed"), duration_ms
            )
            return self._stamp(parse_error_result(response_text))

        structured_logger.log_agent_complete(self.agent_name, None, duration_ms)
        return self._stamp(normalize(parsed))
