"""Integration tests for Alembic migrations, API key auth, and async Postgres logging."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys

import asyncpg
import httpx
import pytest
from sqlalchemy import select

from app.config import Settings, UpstreamConfig
from app.db.models import RequestLog
from app.main import create_app


def _pg_dsn() -> str:
    return os.getenv(
        "TEST_DATABASE_URL",
        "postgresql+asyncpg://gateway:gateway@localhost:5432/llm_gateway",
    )


async def _postgres_reachable() -> bool:
    raw = _pg_dsn().replace("postgresql+asyncpg://", "postgresql://", 1)
    try:
        conn = await asyncio.wait_for(asyncpg.connect(raw), timeout=1.5)
        await conn.close()
        return True
    except Exception:
        return False


@pytest.fixture
async def pg_settings() -> Settings:
    if not await _postgres_reachable():
        pytest.skip("PostgreSQL 16 is not running on localhost:5432")
    return Settings(
        database_url=_pg_dsn(),
        admin_key="test_admin_secret",  # type: ignore[arg-type]
        log_batch_size=2,
        log_flush_interval_sec=0.1,
        upstreams=[
            UpstreamConfig(id="mock-1", url="http://127.0.0.1:8001", engine_type="mock"),
        ],
    )


def test_alembic_upgrade_downgrade_roundtrip(pg_settings: Settings) -> None:
    env = {**os.environ, "DATABASE_URL": pg_settings.database_url}
    alembic_bin = os.path.join(os.path.dirname(sys.executable), "alembic")
    subprocess.run([alembic_bin, "upgrade", "head"], env=env, check=True)
    subprocess.run([alembic_bin, "downgrade", "base"], env=env, check=True)
    subprocess.run([alembic_bin, "upgrade", "head"], env=env, check=True)


async def test_api_key_lifecycle_and_async_batch_persistence(pg_settings: Settings) -> None:
    env = {**os.environ, "DATABASE_URL": pg_settings.database_url}
    alembic_bin = os.path.join(os.path.dirname(sys.executable), "alembic")
    subprocess.run([alembic_bin, "upgrade", "head"], env=env, check=True)

    app = create_app(pg_settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Invalid admin key rejected
            bad_admin = await client.get("/admin/keys", headers={"X-Admin-Key": "wrong"})
            assert bad_admin.status_code == 403

            # 2. Create API key
            create_resp = await client.post(
                "/admin/keys",
                headers={"X-Admin-Key": "test_admin_secret"},
                json={"name": "ci-key", "rate_limit_tpm": 50000, "rate_limit_rpm": 100},
            )
            assert create_resp.status_code == 201
            created = create_resp.json()
            secret = created["api_key"]
            key_id = created["id"]

            # 3. Missing/bad bearer rejected
            no_auth = await client.get("/v1/models")
            assert no_auth.status_code == 401

            # 4. Valid bearer passes auth (even if upstream is unreachable -> 200 empty models)
            ok_models = await client.get(
                "/v1/models",
                headers={"Authorization": f"Bearer {secret}"},
            )
            assert ok_models.status_code == 200

            # 5. Revoke key -> immediate 401 on cached key
            del_resp = await client.delete(
                f"/admin/keys/{key_id}",
                headers={"X-Admin-Key": "test_admin_secret"},
            )
            assert del_resp.status_code == 200
            assert del_resp.json()["is_active"] is False

            revoked_call = await client.get(
                "/v1/models",
                headers={"Authorization": f"Bearer {secret}"},
            )
            assert revoked_call.status_code == 401

            # 6. Verify batch writer flushes telemetry cleanly
            writer = app.state.batch_writer
            import uuid
            from decimal import Decimal

            from app.schemas.internal import RequestTelemetry

            req_uuid = uuid.uuid4()
            writer.enqueue(
                RequestTelemetry(
                    request_id=req_uuid,
                    api_key_id=uuid.UUID(key_id),
                    session_id="sess-pg-1",
                    model="mock-gpt-4o",
                    upstream_id="mock-1",
                    status_code=200,
                    stream=False,
                    prompt_tokens=42,
                    completion_tokens=10,
                    total_latency_ms=12.5,
                    gateway_overhead_ms=0.8,
                    estimated_cost_usd=Decimal("0.00003600"),
                )
            )
            await writer.flush_pending()

            async with app.state.db.session_factory() as session:
                row = (
                    await session.execute(
                        select(RequestLog).where(RequestLog.request_id == req_uuid)
                    )
                ).scalar_one()
                assert row.prompt_tokens == 42
                assert row.session_id == "sess-pg-1"
