"""Shared LLM typing helpers."""

from __future__ import annotations

from typing import Any, Dict, Literal, Optional, TypedDict

ProviderName = Literal[
    "gemini",
    "openai",
    "anthropic",
    "ollama",
    "deepseek",
    "glm",
    "meta",
    "kimi",
    "huggingface",
]


class GenerateResult(TypedDict, total=False):
    """Normalized generate() payload returned to agents."""

    response: str
    done: bool
    model: str
    filtered: bool
    from_cache: bool
    input_tokens: int
    output_tokens: int
    total_tokens: int
    cached_tokens: int


def as_generate_result(
    *,
    response: str,
    model: Optional[str] = None,
    done: bool = True,
    filtered: bool = False,
    from_cache: bool = False,
    input_tokens: Optional[int] = None,
    output_tokens: Optional[int] = None,
    total_tokens: Optional[int] = None,
    cached_tokens: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Build a generate result dict with a stable shape.

    Args:
        response: Model text output
        model: Model id used for the call
        done: Whether generation completed
        filtered: Whether safety filters blocked content
        from_cache: Whether the payload came from Redis cache
        input_tokens: Prompt tokens consumed, when the provider reports them
        output_tokens: Completion tokens produced, when reported
        total_tokens: Total tokens consumed, when reported
        cached_tokens: Prompt tokens served from provider cache, when reported

    Returns:
        Dict suitable for agent consumption
    """
    result: Dict[str, Any] = {"response": response, "done": done}
    if model is not None:
        result["model"] = model
    if filtered:
        result["filtered"] = True
    if from_cache:
        result["from_cache"] = True
    if input_tokens is not None:
        result["input_tokens"] = input_tokens
    if output_tokens is not None:
        result["output_tokens"] = output_tokens
    if total_tokens is not None:
        result["total_tokens"] = total_tokens
    if cached_tokens is not None:
        result["cached_tokens"] = cached_tokens
    return result
