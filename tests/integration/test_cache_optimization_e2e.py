"""End-to-end integration test proving cache hit and TTFT recovery with X-Cache-Optimize."""

from __future__ import annotations

import asyncio
import socket
import threading
import time
import uuid

import httpx
import uvicorn

from app.auth.dependency import require_api_key
from app.config import Settings, UpstreamConfig
from app.main import create_app
from app.schemas.internal import AuthenticatedKey
from mock_upstream.server import app as mock_app
from mock_upstream.server import state as mock_state


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _ServerHandle:
    def __init__(self, asgi_app: object, port: int) -> None:
        self.server = uvicorn.Server(
            uvicorn.Config(asgi_app, host="127.0.0.1", port=port, log_level="warning")
        )
        self.url = f"http://127.0.0.1:{port}"
        self._thread = threading.Thread(target=self.server.run, daemon=True)

    async def start(self) -> None:
        self._thread.start()
        deadline = time.monotonic() + 5.0
        while not self.server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("Server startup timed out")
            await asyncio.sleep(0.01)

    async def stop(self) -> None:
        self.server.should_exit = True
        self._thread.join(timeout=5.0)


def _shuffled_tools(turn: int) -> list[dict[str, object]]:
    a = {
        "type": "function",
        "function": {
            "name": "code_search",
            "parameters": (
                {"type": "object", "properties": {"query": {"type": "string"}}}
                if turn % 2 == 0
                else {"properties": {"query": {"type": "string"}}, "type": "object"}
            ),
        },
    }
    b = {
        "type": "function",
        "function": {
            "name": "file_read",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
        },
    }
    return [b, a] if turn % 2 == 1 else [a, b]


async def _run_5_turn_agent(
    client: httpx.AsyncClient,
    session_id: str,
    optimize: bool,
) -> tuple[list[int], list[float], list[str]]:
    static_instructions = " ".join(
        [f"Instruction block {i}: adhere strictly to tool contracts." for i in range(60)]
    )
    messages: list[dict[str, object]] = []
    cached_counts: list[int] = []
    latencies_ms: list[float] = []
    statuses: list[str] = []

    for turn in range(5):
        sys_msg = {
            "role": "system",
            "content": f"Current time: 2026-12-07T12:0{turn}:00Z\n{static_instructions}",
        }
        if turn == 0:
            messages.append({"role": "user", "content": "Inspect the gateway codebase."})
        else:
            messages.append({"role": "assistant", "content": f"Turn {turn - 1} result."})
            messages.append({"role": "user", "content": f"Follow-up step {turn}."})

        t0 = time.monotonic()
        resp = await client.post(
            "/v1/chat/completions",
            headers={
                "X-Session-ID": session_id,
                "X-Cache-Optimize": "true" if optimize else "false",
                "X-Mock-TTFT-Ms": "60",
            },
            json={
                "model": "mock-gpt-4o",
                "tools": _shuffled_tools(turn),
                "messages": [sys_msg, *messages],
                "stream": False,
            },
        )
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        assert resp.status_code == 200
        assert resp.headers["x-cache-optimized"] == ("true" if optimize else "false")
        statuses.append(resp.headers["x-cache-status"])
        latencies_ms.append(elapsed_ms)
        usage = resp.json()["usage"]
        cached_counts.append(int(usage["prompt_tokens_details"]["cached_tokens"]))

    return cached_counts, latencies_ms, statuses


async def test_e2e_5_turn_cache_optimization_recovery() -> None:
    mock_state.reset()
    port = _free_port()
    srv = _ServerHandle(mock_app, port)
    await srv.start()

    settings = Settings(
        rate_limit_fail_open=True,
        upstreams=[UpstreamConfig(id="mock-1", url=srv.url, engine_type="mock")],
    )
    gw_app = create_app(settings)
    gw_app.dependency_overrides[require_api_key] = lambda: AuthenticatedKey(
        id=uuid.UUID("00000000-0000-0000-0000-000000000003"),
        name="e2e-cache",
        key_prefix="gw_live_e2e",
        rate_limit_tpm=1_000_000,
        rate_limit_rpm=10_000,
        burst_tokens=1_000_000,
    )

    try:
        async with gw_app.router.lifespan_context(gw_app):
            # Force in-memory session diff store if local Redis is not running
            gw_app.state.diff_engine._redis = None

            transport = httpx.ASGITransport(app=gw_app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                raw_cached, raw_lat, _ = await _run_5_turn_agent(
                    client, "sess-raw", optimize=False
                )
                mock_state.reset()
                opt_cached, opt_lat, opt_statuses = await _run_5_turn_agent(
                    client, "sess-opt", optimize=True
                )

        # Raw turns lose system + history prefix on every turn (only alternating tools match)
        assert sum(opt_cached[1:]) > sum(raw_cached[1:]) * 3
        assert opt_cached[-1] > 400
        assert opt_statuses[0] == "COLD_SESSION"
        assert opt_statuses[-1] == "HIT_ESTIMATED"
        assert sum(opt_lat[1:]) < sum(raw_lat[1:])
    finally:
        await srv.stop()
