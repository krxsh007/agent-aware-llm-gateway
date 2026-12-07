"""Token reservation estimation and streamed fallback completion accounting."""

from __future__ import annotations

import json
from functools import lru_cache

import tiktoken

from app.config import Settings
from app.schemas.openai import ChatCompletionRequest, UsageInfo


@lru_cache(maxsize=4)
def get_fallback_encoding(name: str = "cl100k_base") -> tiktoken.Encoding:
    """Return cached tiktoken encoding for fast fallback accounting."""
    return tiktoken.get_encoding(name)


def estimate_prompt_tokens(request: ChatCompletionRequest) -> int:
    """Fast local prompt token estimate when full cache-analyzer tokens aren't passed."""
    enc = get_fallback_encoding()
    parts: list[str] = []
    if request.tools:
        parts.append(json.dumps(request.tools, separators=(",", ":")))
    if request.functions:
        parts.append(json.dumps(request.functions, separators=(",", ":")))
    for msg in request.messages:
        if isinstance(msg.content, list):
            parts.append(json.dumps(msg.content, separators=(",", ":")))
        elif msg.content:
            parts.append(msg.content)
        if msg.tool_calls:
            parts.append(
                json.dumps([tc.model_dump() for tc in msg.tool_calls], separators=(",", ":"))
            )
    return max(1, len(enc.encode("\n".join(parts))))


def estimate_reservation_tokens(
    prompt_tokens: int,
    request: ChatCompletionRequest,
    settings: Settings,
) -> int:
    """Compute pre-request token reservation (prompt + bounded completion)."""
    requested_completion = (
        request.max_tokens
        or request.max_completion_tokens
        or settings.rate_limit_default_reserve
    )
    bounded_completion = min(requested_completion, settings.rate_limit_max_reserve_cap)
    return max(1, prompt_tokens + bounded_completion)


def compute_actual_tokens(
    prompt_tokens: int,
    usage: UsageInfo | None,
    accumulated_fragments: list[str],
) -> tuple[int, int]:
    """Return (actual_prompt_tokens, actual_completion_tokens) with disconnect fallback."""
    if usage is not None and (usage.prompt_tokens > 0 or usage.completion_tokens > 0):
        return usage.prompt_tokens, usage.completion_tokens

    if not accumulated_fragments:
        return prompt_tokens, 0

    enc = get_fallback_encoding()
    joined = "".join(accumulated_fragments)
    estimated_completion = len(enc.encode(joined))
    return prompt_tokens, estimated_completion
