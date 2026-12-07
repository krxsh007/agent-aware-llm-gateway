"""Integration tests for streaming proxy, disconnect cancellation, and error passthrough."""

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
from app.schemas.internal import AuthenticatedKey
from mock_upstream.server import app as mock_app
from mock_upstream.server import state as mock_state


def _get_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _LiveServer:
    """Runs an ASGI app on a background thread with deterministic startup/shutdown."""

    def __init__(self, asgi_app: object, port: int) -> None:
        config = uvicorn.Config(asgi_app, host="127.0.0.1", port=port, log_level="warning")
        self.server = uvicorn.Server(config)
        self.port = port
        self.url = f"http://127.0.0.1:{port}"
        self._thread = threading.Thread(target=self.server.run, daemon=True)

    async def start(self) -> None:
        self._thread.start()
        deadline = time.monotonic() + 5.0
        while not self.server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("Server failed to start in time")
            await asyncio.sleep(0.01)

    async def stop(self) -> None:
        self.server.should_exit = True
        self._thread.join(timeout=5.0)


@pytest.fixture
async def live_gateway() -> AsyncIterator[tuple[str, str]]:
    """Spin up live mock upstream and gateway uvicorn servers."""
    mock_state.reset()
    mock_port = _get_free_port()
    gw_port = _get_free_port()

    mock_srv = _LiveServer(mock_app, mock_port)
    await mock_srv.start()

    gw_settings = Settings(
        rate_limit_fail_open=True,
        upstreams=[
            UpstreamConfig(
                id="mock-1",
                url=mock_srv.url,
                weight=1,
                max_inflight=32,
                engine_type="mock",
            )
        ],
    )
    gw_app = create_app(gw_settings)
    gw_app.dependency_overrides[require_api_key] = lambda: AuthenticatedKey(
        id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
        name="test-key",
        key_prefix="gw_live_test",
        rate_limit_tpm=1_000_000,
        rate_limit_rpm=10_000,
        burst_tokens=1_000_000,
    )
    gw_srv = _LiveServer(gw_app, gw_port)
    await gw_srv.start()

    try:
        yield gw_srv.url, mock_srv.url
    finally:
        await gw_srv.stop()
        await mock_srv.stop()


async def test_streaming_injects_usage_and_emits_progressive_chunks(
    live_gateway: tuple[str, str],
) -> None:
    gw_url, _ = live_gateway
    payload = {
        "model": "mock-gpt-4o",
        "messages": [{"role": "user", "content": "Explain KV prefix caching briefly."}],
        "stream": True,
    }
    chunks: list[dict[str, object]] = []
    async with (
        httpx.AsyncClient(timeout=10.0) as client,
        client.stream("POST", f"{gw_url}/v1/chat/completions", json=payload) as resp,
    ):
        assert resp.status_code == 200
        assert resp.headers["x-upstream-id"] == "mock-1"
        assert "x-request-id" in resp.headers
        async for line in resp.aiter_lines():
            if not line.startswith("data: "):
                continue
            raw = line[6:]
            if raw == "[DONE]":
                break
            chunks.append(json.loads(raw))

    assert len(chunks) >= 3
    usage_chunks = [c for c in chunks if c.get("usage")]
    assert len(usage_chunks) == 1
    assert usage_chunks[0]["usage"]["prompt_tokens"] > 0  # type: ignore[index]


async def test_disconnect_mid_stream_and_prefill_stall_cancels_upstream_within_250ms(
    live_gateway: tuple[str, str],
) -> None:
    gw_url, mock_url = live_gateway
    async with httpx.AsyncClient(timeout=10.0) as client:
        # 1. Mid-stream disconnect during a hung stream after 2 chunks
        req_payload = {
            "model": "mock-gpt-4o",
            "messages": [{"role": "user", "content": "Long streamed response"}],
            "stream": True,
        }
        async with client.stream(
            "POST",
            f"{gw_url}/v1/chat/completions",
            json=req_payload,
            headers={"X-Mock-Hang-After-Chunks": "2", "X-Mock-TTFT-Ms": "5"},
        ) as resp:
            received = 0
            async for line in resp.aiter_lines():
                if line.startswith("data: "):
                    received += 1
                    if received >= 2:
                        break  # Close client socket early

        await asyncio.sleep(0.25)
        stats1 = (await client.get(f"{mock_url}/mock/stats")).json()
        assert stats1["in_flight"] == 0
        assert stats1["cancelled"] >= 1

        # 2. Prefill stall disconnect before first byte
        mock_state.reset()
        with pytest.raises(httpx.ReadTimeout):
            async with client.stream(
                "POST",
                f"{gw_url}/v1/chat/completions",
                json=req_payload,
                headers={"X-Mock-Hang-After-Chunks": "0"},
                timeout=httpx.Timeout(connect=2.0, read=0.15, write=2.0, pool=2.0),
            ) as resp:
                async for _ in resp.aiter_bytes():
                    pass

        await asyncio.sleep(0.25)
        stats2 = (await client.get(f"{mock_url}/mock/stats")).json()
        assert stats2["in_flight"] == 0
        assert stats2["cancelled"] >= 1


async def test_upstream_503_error_passthrough_format(
    live_gateway: tuple[str, str],
) -> None:
    gw_url, _ = live_gateway
    payload = {
        "model": "mock-gpt-4o",
        "messages": [{"role": "user", "content": "hello"}],
        "stream": False,
    }
    async with httpx.AsyncClient(timeout=5.0) as client:
        resp = await client.post(
            f"{gw_url}/v1/chat/completions",
            json=payload,
            headers={"X-Mock-Fail-Status": "503"},
        )
    assert resp.status_code == 503
    body = resp.json()
    assert "error" in body
    assert "503" in body["error"]["message"]
