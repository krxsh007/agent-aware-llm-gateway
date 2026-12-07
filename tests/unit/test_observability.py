"""Tests for Prometheus /metrics exposition and /health/ready failure gates."""

from __future__ import annotations

import httpx

from app.config import Settings, UpstreamConfig
from app.main import create_app


async def test_health_ready_503_when_dependencies_unreachable_and_metrics_exposed() -> None:
    settings = Settings(
        database_url="postgresql+asyncpg://gateway:gateway@127.0.0.1:59999/none",
        redis_url="redis://127.0.0.1:59998/0",
        health_check_interval_sec=60.0,
        upstreams=[UpstreamConfig(id="u1", url="http://127.0.0.1:59997")],
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            live = await client.get("/health/live")
            assert live.status_code == 200

            ready = await client.get("/health/ready")
            assert ready.status_code == 503
            body = ready.json()
            assert body["status"] == "not_ready"
            assert body["checks"]["postgres"].startswith("error:")
            assert body["checks"]["redis"].startswith("error:")

            metrics = await client.get("/metrics")
            assert metrics.status_code == 200
            assert "gateway_upstream_circuit_state" in metrics.text
            assert "gateway_requests_total" in metrics.text
