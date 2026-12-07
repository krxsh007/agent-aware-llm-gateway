"""Non-buffering SSE stream forwarder with inline TTFT, usage, and disconnect handling."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx
from fastapi import Request

from app.schemas.openai import UsageInfo


@dataclass
class SSEStreamStats:
    """Mutable telemetry collected incrementally while forwarding an SSE stream."""

    ttft_ms: float | None = None
    usage: UsageInfo | None = None
    accumulated_fragments: list[str] = field(default_factory=list)
    first_chunk_emitted: bool = False
    disconnect_aborted: bool = False
    upstream_error: Exception | None = None


def _process_sse_line(
    raw_line: bytes,
    start_monotonic: float,
    stats: SSEStreamStats,
) -> None:
    """Inspect a single SSE line for TTFT, completion fragments, and final usage."""
    line = raw_line.strip()
    if not line.startswith(b"data:"):
        return
    payload_bytes = line[5:].strip()
    if not payload_bytes or payload_bytes == b"[DONE]":
        return

    try:
        data: dict[str, Any] = json.loads(payload_bytes)
    except json.JSONDecodeError:
        return

    choices = data.get("choices") or []
    for choice in choices:
        delta = choice.get("delta") or {}
        content = delta.get("content")
        tool_calls = delta.get("tool_calls")
        if (content or tool_calls) and stats.ttft_ms is None:
            stats.ttft_ms = (time.monotonic() - start_monotonic) * 1000.0
        if isinstance(content, str) and content:
            stats.accumulated_fragments.append(content)
        if isinstance(tool_calls, list):
            for tc in tool_calls:
                fn = (tc or {}).get("function") or {}
                if isinstance(fn.get("name"), str):
                    stats.accumulated_fragments.append(fn["name"])
                if isinstance(fn.get("arguments"), str):
                    stats.accumulated_fragments.append(fn["arguments"])

    usage_raw = data.get("usage")
    if isinstance(usage_raw, dict):
        stats.usage = UsageInfo.model_validate(usage_raw)


async def _wait_for_disconnect(request: Request, poll_interval_sec: float = 0.025) -> None:
    """Poll Starlette disconnect state so stalled prefills abort immediately."""
    while True:
        if await request.is_disconnected():
            return
        await asyncio.sleep(poll_interval_sec)


async def _next_chunk(byte_iter: AsyncIterator[bytes]) -> bytes:
    return await byte_iter.__anext__()


async def stream_sse_response(
    upstream_response: httpx.Response,
    request: Request,
    start_monotonic: float,
    stats: SSEStreamStats,
) -> AsyncIterator[bytes]:
    """Yield upstream SSE byte chunks immediately while propagating client disconnects."""
    line_buffer = b""
    byte_iter = upstream_response.aiter_bytes().__aiter__()
    disconnect_task: asyncio.Task[None] = asyncio.create_task(_wait_for_disconnect(request))

    try:
        while True:
            if await request.is_disconnected():
                stats.disconnect_aborted = True
                break

            next_chunk_task: asyncio.Task[bytes] = asyncio.create_task(_next_chunk(byte_iter))
            done, _ = await asyncio.wait(
                {next_chunk_task, disconnect_task},
                return_when=asyncio.FIRST_COMPLETED,
            )

            if disconnect_task in done:
                next_chunk_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration, Exception):
                    await next_chunk_task
                stats.disconnect_aborted = True
                break

            try:
                chunk = next_chunk_task.result()
            except StopAsyncIteration:
                break

            if not chunk:
                continue

            stats.first_chunk_emitted = True
            line_buffer += chunk
            while b"\n" in line_buffer:
                line, line_buffer = line_buffer.split(b"\n", 1)
                _process_sse_line(line, start_monotonic, stats)

            yield chunk

        if line_buffer.strip():
            _process_sse_line(line_buffer, start_monotonic, stats)
    except (asyncio.CancelledError, GeneratorExit):
        stats.disconnect_aborted = True
        raise
    except Exception as exc:
        stats.upstream_error = exc
        err_frame = json.dumps(
            {"error": {"message": f"Upstream stream interrupted: {exc}", "type": "server_error"}}
        )
        yield f"data: {err_frame}\n\n".encode()
    finally:
        disconnect_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await disconnect_task
        with contextlib.suppress(Exception):
            await asyncio.shield(upstream_response.aclose())
