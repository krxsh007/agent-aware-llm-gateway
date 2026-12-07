"""Unit tests for Stage 7 admin analytics endpoints and CORS middleware."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import AsyncMock

import httpx

from app.config import Settings, UpstreamConfig
from app.main import create_app
from app.schemas.admin import (
    SessionSummaryItem,
    UsageTimeseriesPoint,
    UsageTimeseriesResponse,
)


async def test_admin_cors_and_analytics_routes() -> None:
    settings = Settings(
        admin_key="test_admin_key",  # type: ignore[arg-type]
        database_url="postgresql+asyncpg://gateway:gateway@127.0.0.1:59999/none",
        redis_url="redis://127.0.0.1:59998/0",
        health_check_interval_sec=60.0,
        upstreams=[UpstreamConfig(id="u1", url="http://127.0.0.1:59997")],
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        now = datetime.now(UTC)
        mock_repo = AsyncMock()
        mock_repo.get_usage_timeseries.return_value = UsageTimeseriesResponse(
            bucket="hour",
            points=[
                UsageTimeseriesPoint(
                    bucket_start=now,
                    total_requests=10,
                    prompt_tokens=4000,
                    completion_tokens=500,
                    estimated_cached_tokens=3000,
                    engine_cached_tokens=2800,
                    cache_hit_ratio=0.7,
                    avg_ttft_ms=45.2,
                    p95_ttft_ms=82.0,
                    estimated_cost_usd=Decimal("0.00180000"),
                )
            ],
        )
        mock_repo.list_cache_sessions.return_value = [
            SessionSummaryItem(
                session_id="sess-demo-1",
                turn_count=6,
                latest_prompt_tokens=2048,
                total_wasted_prefill_tokens=1200,
                estimated_cache_hit_ratio=0.65,
                has_optimized_turns=True,
                has_raw_turns=True,
                last_seen_at=now,
            )
        ]
        app.state.telemetry_repo = mock_repo

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            preflight = await client.options(
                "/admin/usage/timeseries",
                headers={
                    "Origin": "http://localhost:5173",
                    "Access-Control-Request-Method": "GET",
                    "Access-Control-Request-Headers": "X-Admin-Key",
                },
            )
            assert preflight.status_code == 200
            assert preflight.headers.get("access-control-allow-origin") == "http://localhost:5173"

            unauth = await client.get("/admin/usage/timeseries")
            assert unauth.status_code == 401

            ts_resp = await client.get(
                "/admin/usage/timeseries?bucket=hour",
                headers={"X-Admin-Key": "test_admin_key"},
            )
            assert ts_resp.status_code == 200
            assert ts_resp.json()["points"][0]["total_requests"] == 10

            sess_resp = await client.get(
                "/admin/cache-reports/sessions",
                headers={"X-Admin-Key": "test_admin_key"},
            )
            assert sess_resp.status_code == 200
            assert sess_resp.json()[0]["session_id"] == "sess-demo-1"
