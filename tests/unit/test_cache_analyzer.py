"""Unit tests for tokenizer block hashing, all 7 pattern detectors, diffing, and canonicalizer."""

from __future__ import annotations

import uuid

from app.cache_analyzer.canonicalizer import canonicalize_request
from app.cache_analyzer.diff_engine import SessionDiffEngine
from app.cache_analyzer.tokenizer import TokenizerAdapter
from app.schemas.openai import ChatCompletionRequest


def _sample_tools(reversed_order: bool = False) -> list[dict[str, object]]:
    t_a = {
        "type": "function",
        "function": {
            "name": "alpha_search",
            "description": "Search docs   \n\n\n",
            "parameters": {
                "z_limit": {"type": "integer"},
                "a_query": {"type": "string"},
            },
        },
    }
    t_b = {
        "type": "function",
        "function": {
            "name": "beta_fetch",
            "description": "Fetch URL",
            "parameters": {"url": {"type": "string"}},
        },
    }
    return [t_b, t_a] if reversed_order else [t_a, t_b]


def test_chained_block_hashes_invalidate_from_block_zero() -> None:
    tok = TokenizerAdapter(block_size=16)
    base_text = " ".join(f"tok{i}" for i in range(64))
    # tok0 lands inside block 0 (first 16 tokens including <|user|> prefix)
    edited_text = base_text.replace("tok0", "tokX", 1)

    req1 = ChatCompletionRequest(model="mock", messages=[{"role": "user", "content": base_text}])
    req2 = ChatCompletionRequest(model="mock", messages=[{"role": "user", "content": edited_text}])

    res1 = tok.analyze_tokens(req1)
    res2 = tok.analyze_tokens(req2)

    assert len(res1.block_hashes) >= 3
    assert len(res1.token_ids) == len(res2.token_ids)
    assert all(h1 != h2 for h1, h2 in zip(res1.block_hashes, res2.block_hashes, strict=False))


async def test_all_seven_pattern_rules_and_exact_divergence() -> None:
    tok = TokenizerAdapter(block_size=16)
    engine = SessionDiffEngine(tok, redis_client=None, block_size=16)
    key_id = uuid.uuid4()
    session_id = "sess-rules"

    # Turn 0: timestamp + volatile ID + unsorted tools + whitespace drift
    turn0 = ChatCompletionRequest(
        model="mock",
        tools=_sample_tools(reversed_order=True),
        messages=[
            {
                "role": "system",
                "content": (
                    "2026-12-07T12:00:00Z   \n"
                    "request_id=123e4567-e89b-12d3-a456-426614174000\n"
                    "You are a coding assistant.\n\n\n"
                ),
            },
            {"role": "user", "content": "Hello"},
        ],
    )
    _, res0 = await engine.analyze_and_transform(
        request=turn0, api_key_id=key_id, session_id=session_id, optimize=False
    )
    rules0 = {p.rule_id for p in res0.detected_patterns}
    assert {
        "LEADING_TIMESTAMP",
        "VOLATILE_ID_IN_PREFIX",
        "UNSORTED_TOOL_SCHEMA",
        "CHAT_TEMPLATE_WHITESPACE_DRIFT",
    }.issubset(rules0)

    # Turn 1: dynamic system mutation + mid-history mutation on user[0]
    turn1 = ChatCompletionRequest(
        model="mock",
        tools=_sample_tools(reversed_order=True),
        messages=[
            {"role": "system", "content": "You are a DIFFERENT system prompt."},
            {"role": "user", "content": "Edited earlier user message"},
            {"role": "assistant", "content": "Sure"},
            {"role": "user", "content": "Next turn"},
        ],
    )
    _, res1 = await engine.analyze_and_transform(
        request=turn1, api_key_id=key_id, session_id=session_id, optimize=False
    )
    rules1 = {p.rule_id for p in res1.detected_patterns}
    assert "DYNAMIC_SYSTEM_MUTATION" in rules1
    assert "MID_HISTORY_MUTATION" in rules1
    assert res1.divergence_token_offset is not None

    # Turn 2: PREFIX_RAG_INJECTION (inserts a new context message before Turn 1's user[0])
    turn2 = ChatCompletionRequest(
        model="mock",
        tools=_sample_tools(reversed_order=True),
        messages=[
            {"role": "system", "content": "You are a DIFFERENT system prompt."},
            {"role": "user", "content": "Injected RAG docs ahead of history"},
            {"role": "user", "content": "Edited earlier user message"},
            {"role": "assistant", "content": "Sure"},
            {"role": "user", "content": "Next turn"},
            {"role": "user", "content": "Turn 2 question"},
        ],
    )
    _, res2 = await engine.analyze_and_transform(
        request=turn2, api_key_id=key_id, session_id=session_id, optimize=False
    )
    rules2 = {p.rule_id for p in res2.detected_patterns}
    assert "PREFIX_RAG_INJECTION" in rules2


def test_canonicalizer_idempotency_and_tool_tail_hoisting() -> None:
    req = ChatCompletionRequest(
        model="mock",
        tools=_sample_tools(reversed_order=True),
        messages=[
            {
                "role": "system",
                "content": (
                    "Current time: 2026-12-07T12:00:00Z\n"
                    "trace_id=abcdef1234567890abcdef1234567890\n"
                    "Static system instructions.   \n\n\nFollow rules."
                ),
            },
            {"role": "user", "content": "Run search"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "alpha_search", "arguments": "{}"},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "tool result"},
        ],
    )

    once, diff1 = canonicalize_request(req)
    assert diff1.applied is True
    assert diff1.tools_sorted is True
    assert diff1.hoisted_lines_count == 2
    assert once.tools is not None
    assert once.tools[0]["function"]["name"] == "alpha_search"
    # Volatile metadata was hoisted to the final tool message, leaving earlier user message intact
    assert once.messages[1].content == "Run search"
    assert "[Volatile Context]" in str(once.messages[-1].content)
    assert "2026-12-07T12:00:00Z" not in str(once.messages[0].content)

    # Idempotency: second run makes zero changes
    twice, diff2 = canonicalize_request(once)
    assert diff2.applied is False
    assert twice.model_dump() == once.model_dump()
