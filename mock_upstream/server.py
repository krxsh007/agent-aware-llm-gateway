"""Standalone mock OpenAI server simulating TTFT, APC block caching, faults, and slot tracking."""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from collections import OrderedDict
from collections.abc import AsyncIterator
from typing import Any

import tiktoken
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

BLOCK_SIZE = int(os.getenv("MOCK_CACHE_BLOCK_SIZE", "16"))
DEFAULT_TTFT_MS = float(os.getenv("MOCK_DEFAULT_TTFT_MS", "40.0"))
DEFAULT_TOKEN_DELAY_MS = float(os.getenv("MOCK_TOKEN_DELAY_MS", "5.0"))
MAX_CACHED_PREFIXES = int(os.getenv("MOCK_MAX_CACHED_PREFIXES", "256"))


class MockState:
    """In-memory APC prefix store and active generation counters."""

    def __init__(self) -> None:
        self.encoding = tiktoken.get_encoding("cl100k_base")
        self.cached_prefixes: OrderedDict[int, list[int]] = OrderedDict()
        self.next_entry_id = 0
        self.in_flight = 0
        self.total_requests = 0
        self.completed = 0
        self.cancelled = 0

    def reset(self) -> None:
        self.cached_prefixes.clear()
        self.next_entry_id = 0
        self.in_flight = 0
        self.total_requests = 0
        self.completed = 0
        self.cancelled = 0

    def tokenize_request(self, body: dict[str, Any]) -> list[int]:
        """Deterministically serialize messages and tools into token IDs."""
        parts: list[str] = []
        if body.get("tools"):
            parts.append("TOOLS:" + json.dumps(body["tools"], separators=(",", ":")))
        if body.get("functions"):
            parts.append("FUNCS:" + json.dumps(body["functions"], separators=(",", ":")))
        for msg in body.get("messages", []):
            role = msg.get("role", "")
            content = msg.get("content", "")
            if isinstance(content, list):
                content_str = json.dumps(content, separators=(",", ":"))
            else:
                content_str = str(content or "")
            tool_calls = msg.get("tool_calls")
            tc_str = json.dumps(tool_calls, separators=(",", ":")) if tool_calls else ""
            parts.append(f"<|{role}|>{content_str}{tc_str}")
        return self.encoding.encode("\n".join(parts))

    def match_and_store_prefix(self, token_ids: list[int]) -> int:
        """Find longest block-aligned prefix match and record current prompt."""
        best_match = 0
        for cached in self.cached_prefixes.values():
            limit = min(len(token_ids), len(cached))
            matched = 0
            while matched < limit and token_ids[matched] == cached[matched]:
                matched += 1
            block_aligned = (matched // BLOCK_SIZE) * BLOCK_SIZE
            if block_aligned > best_match:
                best_match = block_aligned

        self.next_entry_id += 1
        self.cached_prefixes[self.next_entry_id] = token_ids
        while len(self.cached_prefixes) > MAX_CACHED_PREFIXES:
            self.cached_prefixes.popitem(last=False)
        return best_match


state = MockState()
app = FastAPI(title="Mock OpenAI Inference Server")


def _extract_param(request: Request, header_name: str, query_name: str) -> str | None:
    return request.headers.get(header_name) or request.query_params.get(query_name)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/v1/models")
async def list_models() -> dict[str, Any]:
    return {
        "object": "list",
        "data": [
            {"id": "mock-gpt-4o", "object": "model", "owned_by": "mock"},
            {"id": "mock-llama-3-8b", "object": "model", "owned_by": "mock"},
        ],
    }


@app.get("/mock/stats")
async def mock_stats() -> dict[str, int]:
    return {
        "in_flight": state.in_flight,
        "total_requests": state.total_requests,
        "completed": state.completed,
        "cancelled": state.cancelled,
    }


@app.post("/mock/reset")
async def mock_reset() -> dict[str, str]:
    state.reset()
    return {"status": "reset"}


@app.post("/v1/chat/completions", response_model=None)
async def chat_completions(request: Request) -> JSONResponse | StreamingResponse:
    fail_status = _extract_param(request, "X-Mock-Fail-Status", "fail_status")
    if fail_status is not None:
        code = int(fail_status)
        raise HTTPException(
            status_code=code,
            detail={"error": {"message": f"Mock injected failure {code}", "type": "server_error"}},
        )

    body: dict[str, Any] = await request.json()
    model = str(body.get("model", "mock-gpt-4o"))
    stream = bool(body.get("stream", False))
    include_usage = bool((body.get("stream_options") or {}).get("include_usage", False))

    ttft_override = _extract_param(request, "X-Mock-TTFT-Ms", "ttft_ms")
    base_ttft_ms = float(ttft_override) if ttft_override is not None else DEFAULT_TTFT_MS
    delay_override = _extract_param(request, "X-Mock-Token-Delay-Ms", "token_delay_ms")
    token_delay_ms = float(delay_override) if delay_override is not None else DEFAULT_TOKEN_DELAY_MS
    hang_after_raw = _extract_param(request, "X-Mock-Hang-After-Chunks", "hang_after_chunks")
    hang_after = int(hang_after_raw) if hang_after_raw is not None else None

    prompt_tokens_ids = state.tokenize_request(body)
    prompt_tokens = len(prompt_tokens_ids)
    cached_tokens = state.match_and_store_prefix(prompt_tokens_ids)

    hit_ratio = (cached_tokens / prompt_tokens) if prompt_tokens > 0 else 0.0
    effective_ttft_sec = (base_ttft_ms * (1.0 - 0.85 * hit_ratio)) / 1000.0

    output_tokens = ["Mock", " agent", " response", " chunk", " one", "."]
    max_tokens = body.get("max_tokens")
    if isinstance(max_tokens, int) and max_tokens > 0:
        output_tokens = (output_tokens * ((max_tokens // len(output_tokens)) + 1))[:max_tokens]
    completion_tokens = len(output_tokens)

    usage_payload = {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
        "prompt_tokens_details": {"cached_tokens": cached_tokens},
    }

    if not stream:
        state.total_requests += 1
        state.in_flight += 1
        try:
            if hang_after == 0:
                await asyncio.sleep(60.0)
            elif effective_ttft_sec > 0:
                await asyncio.sleep(effective_ttft_sec)
            state.completed += 1
        except asyncio.CancelledError:
            state.cancelled += 1
            raise
        finally:
            state.in_flight -= 1

        return JSONResponse(
            {
                "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "".join(output_tokens)},
                        "finish_reason": "stop",
                    }
                ],
                "usage": usage_payload,
            }
        )

    async def event_stream() -> AsyncIterator[bytes]:
        state.total_requests += 1
        state.in_flight += 1
        completion_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
        created = int(time.time())
        finished_cleanly = False
        try:
            if hang_after == 0:
                for _ in range(600):
                    if await request.is_disconnected():
                        raise asyncio.CancelledError()
                    await asyncio.sleep(0.05)

            if effective_ttft_sec > 0:
                elapsed = 0.0
                while elapsed < effective_ttft_sec:
                    if await request.is_disconnected():
                        raise asyncio.CancelledError()
                    step = min(0.02, effective_ttft_sec - elapsed)
                    await asyncio.sleep(step)
                    elapsed += step

            for idx, tok in enumerate(output_tokens):
                if await request.is_disconnected():
                    raise asyncio.CancelledError()
                chunk = {
                    "id": completion_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"role": "assistant", "content": tok}
                            if idx == 0
                            else {"content": tok},
                            "finish_reason": None,
                        }
                    ],
                }
                yield f"data: {json.dumps(chunk)}\n\n".encode()

                if hang_after is not None and (idx + 1) >= hang_after:
                    for _ in range(600):
                        if await request.is_disconnected():
                            raise asyncio.CancelledError()
                        await asyncio.sleep(0.05)

                if token_delay_ms > 0:
                    await asyncio.sleep(token_delay_ms / 1000.0)

            stop_chunk = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
            yield f"data: {json.dumps(stop_chunk)}\n\n".encode()

            if include_usage:
                usage_chunk = {
                    "id": completion_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [],
                    "usage": usage_payload,
                }
                yield f"data: {json.dumps(usage_chunk)}\n\n".encode()

            yield b"data: [DONE]\n\n"
            state.completed += 1
            finished_cleanly = True
        finally:
            if not finished_cleanly:
                state.cancelled += 1
            state.in_flight -= 1

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        },
    )
