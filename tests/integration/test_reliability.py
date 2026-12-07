"""Integration tests for failover retries, circuit breaker state machine, and graceful drain."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
import uvicorn

from app.auth.dependency import require_api_key
from app.config import Settings, UpstreamConfig
from app.main import create_app
from app.reliability.circuit_breaker import CircuitState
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


def _override_auth(gw_app: object) -> None:
    gw_app.dependency_overrides[require_api_key] = lambda: AuthenticatedKey(  # type: ignore[attr-defined]
        id=uuid.UUID("00000000-0000-0000-0000-000000000002"),
        name="resilience-test",
        key_prefix="gw_live_rel",
        rate_limit_tpm=1_000_000,
        rate_limit_rpm=10_000,
        burst_tokens=1_000_000,
    )


@pytest.fixture
async def two_upstream_gateway() -> AsyncIterator[tuple[object, dict[str, bool], str]]:
    """Run one flaky FastAPI upstream + one live mock upstream behind gateway."""
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse as FastJSONResponse

    mock_state.reset()
    flaky_state = {"fail": True}
    flaky_app = FastAPI()

    @flaky_app.get("/v1/models")
    async def flaky_models() -> dict[str, object]:
        return {"object": "list", "data": [{"id": "mock-gpt-4o", "object": "model"}]}

    @flaky_app.post("/v1/chat/completions")
    async def flaky_chat() -> FastJSONResponse:
        if flaky_state["fail"]:
            return FastJSONResponse(
                status_code=503,
                content={"error": {"message": "Upstream 1 overloaded", "type": "server_error"}},
            )
        return FastJSONResponse(
            status_code=200,
            content={
                "id": "chatcmpl-recovered",
                "object": "chat.completion",
                "model": "mock-gpt-4o",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6},
            },
        )

    flaky_port = _free_port()
    live_port = _free_port()
    flaky_srv = _ServerHandle(flaky_app, flaky_port)
    live_srv = _ServerHandle(mock_app, live_port)
    await flaky_srv.start()
    await live_srv.start()

    settings = Settings(
        rate_limit_fail_open=True,
        upstream_read_timeout_sec=0.35,
        retry_max_attempts=1,
        retry_base_delay_sec=0.01,
        cb_failure_threshold=2,
        cb_open_timeout_sec=0.25,
        health_check_interval_sec=60.0,
        shutdown_drain_timeout_sec=2.0,
        upstreams=[
            UpstreamConfig(id="flaky-1", url=flaky_srv.url, engine_type="mock"),
            UpstreamConfig(id="live-2", url=live_srv.url, engine_type="mock"),
        ],
    )
    gw_app = create_app(settings)
    _override_auth(gw_app)

    try:
        async with gw_app.router.lifespan_context(gw_app):
            yield gw_app, flaky_state, live_srv.url
    finally:
        await flaky_srv.stop()
        await live_srv.stop()


async def test_failover_across_upstreams_and_circuit_breaker_transitions(
    two_upstream_gateway: tuple[object, dict[str, bool], str],
) -> None:
    gw_app, flaky_state, _ = two_upstream_gateway
    cb_registry = gw_app.state.circuit_breakers  # type: ignore[attr-defined]

    transport = httpx.ASGITransport(app=gw_app)  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Request 1: flaky-1 returns 503 -> retries cleanly on live-2
        r1 = await client.post(
            "/v1/chat/completions",
            json={
                "model": "mock-gpt-4o",
                "messages": [{"role": "user", "content": "hi"}],
                "stream": False,
            },
        )
        assert r1.status_code == 200
        assert r1.headers["x-upstream-id"] == "live-2"

        # 2. Request 2: flaky-1 fails 2nd time -> trips flaky-1 OPEN
        r2 = await client.post(
            "/v1/chat/completions",
            json={
                "model": "mock-gpt-4o",
                "messages": [{"role": "user", "content": "hi"}],
                "stream": True,
            },
        )
        assert r2.status_code == 200
        assert r2.headers["x-upstream-id"] == "live-2"
        assert cb_registry.get("flaky-1").state == CircuitState.OPEN

        # 3. While OPEN, traffic goes straight to live-2 without hitting flaky-1
        # After cooldown, flaky-1 transitions to HALF_OPEN
        await asyncio.sleep(0.3)
        assert cb_registry.get("flaky-1").state == CircuitState.HALF_OPEN

        # Probe fails -> back to OPEN
        r3 = await client.post(
            "/v1/chat/completions",
            json={
                "model": "mock-gpt-4o",
                "messages": [{"role": "user", "content": "hi"}],
                "stream": False,
            },
        )
        assert r3.status_code == 200
        assert cb_registry.get("flaky-1").state == CircuitState.OPEN

        # 4. Upstream heals -> cooldown -> HALF_OPEN probe succeeds -> CLOSED
        flaky_state["fail"] = False
        await asyncio.sleep(0.3)
        assert cb_registry.get("flaky-1").state == CircuitState.HALF_OPEN

        r4 = await client.post(
            "/v1/chat/completions",
            json={
                "model": "mock-gpt-4o",
                "messages": [{"role": "user", "content": "hi"}],
                "stream": False,
            },
        )
        assert r4.status_code == 200
        assert r4.headers["x-upstream-id"] == "flaky-1"
        assert cb_registry.get("flaky-1").state == CircuitState.CLOSED


async def test_mid_stream_stall_does_not_retry_and_emits_error_frame() -> None:
    mock_state.reset()
    port = _free_port()
    srv = _ServerHandle(mock_app, port)
    await srv.start()

    settings = Settings(
        rate_limit_fail_open=True,
        upstream_read_timeout_sec=0.2,
        retry_max_attempts=2,
        retry_base_delay_sec=0.01,
        upstreams=[
            UpstreamConfig(id="mock-1", url=srv.url, engine_type="mock"),
            UpstreamConfig(id="mock-2", url=srv.url, engine_type="mock"),
        ],
    )
    gw_app = create_app(settings)
    _override_auth(gw_app)

    try:
        async with gw_app.router.lifespan_context(gw_app):
            transport = httpx.ASGITransport(app=gw_app)
            async with (
                httpx.AsyncClient(transport=transport, base_url="http://test") as client,
                client.stream(
                    "POST",
                    "/v1/chat/completions",
                    json={
                        "model": "mock-gpt-4o",
                        "messages": [{"role": "user", "content": "stall mid stream"}],
                        "stream": True,
                    },
                    headers={"X-Mock-Hang-After-Chunks": "2", "X-Mock-TTFT-Ms": "5"},
                ) as resp,
            ):
                assert resp.status_code == 200
                frames = [
                    line[6:]
                    async for line in resp.aiter_lines()
                    if line.startswith("data: ")
                ]
            # 2 valid chunks + 1 mid-stream error frame; must NOT have duplicated chunks via retry
            assert len(frames) == 3
            last_obj = json.loads(frames[-1])
            assert "error" in last_obj
            # Confirm upstream only received 1 request (zero mid-stream retries)
            async with httpx.AsyncClient() as raw_client:
                stats = (await raw_client.get(f"{srv.url}/mock/stats")).json()
                assert stats["total_requests"] == 1
    finally:
        await srv.stop()


async def test_graceful_drain_finishes_inflight_stream_and_rejects_new_traffic() -> None:
    mock_state.reset()
    port = _free_port()
    srv = _ServerHandle(mock_app, port)
    await srv.start()

    settings = Settings(
        rate_limit_fail_open=True,
        shutdown_drain_timeout_sec=3.0,
        upstreams=[UpstreamConfig(id="mock-1", url=srv.url, engine_type="mock")],
    )
    gw_app = create_app(settings)
    _override_auth(gw_app)

    try:
        async with gw_app.router.lifespan_context(gw_app):
            shutdown = gw_app.state.shutdown
            transport = httpx.ASGITransport(app=gw_app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                # Start an in-flight stream (~150ms total)
                async def run_stream() -> int:
                    async with client.stream(
                        "POST",
                        "/v1/chat/completions",
                        json={
                            "model": "mock-gpt-4o",
                            "messages": [{"role": "user", "content": "drain test"}],
                            "stream": True,
                        },
                        headers={"X-Mock-TTFT-Ms": "100", "X-Mock-Token-Delay-Ms": "10"},
                    ) as resp:
                        lines = [line async for line in resp.aiter_lines() if line]
                        return len(lines)

                stream_task = asyncio.create_task(run_stream())
                await asyncio.sleep(0.03)
                assert shutdown.active_count == 1

                drain_task = asyncio.create_task(shutdown.start_drain())
                await asyncio.sleep(0.01)
                assert shutdown.is_draining is True

                # New requests + /health/ready return 503 while draining
                ready_resp = await client.get("/health/ready")
                assert ready_resp.status_code == 503
                rejected = await client.post(
                    "/v1/chat/completions",
                    json={
                        "model": "mock-gpt-4o",
                        "messages": [{"role": "user", "content": "new"}],
                    },
                )
                assert rejected.status_code == 503

                line_count = await stream_task
                await drain_task
                assert line_count >= 5
                assert shutdown.active_count == 0
    finally:
        await srv.stop()
