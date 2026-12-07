"""Unit tests for API key hashing, cache invalidation, and batch writer resilience."""

from __future__ import annotations

import asyncio
import uuid
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

from sqlalchemy.exc import OperationalError

from app.auth.dependency import APIKeyCache
from app.auth.hashing import constant_time_equals, generate_api_key, hash_api_key
from app.db.batch_writer import AsyncBatchWriter
from app.schemas.internal import AuthenticatedKey, RequestTelemetry


def _sample_telemetry() -> RequestTelemetry:
    return RequestTelemetry(
        request_id=uuid.uuid4(),
        api_key_id=uuid.uuid4(),
        session_id="sess-1",
        model="mock-gpt-4o",
        upstream_id="mock-1",
        status_code=200,
        stream=True,
        prompt_tokens=100,
        completion_tokens=20,
        total_latency_ms=50.0,
        gateway_overhead_ms=1.2,
        estimated_cost_usd=Decimal("0.00010000"),
    )


def test_key_generation_prefix_hash_and_cache_invalidation() -> None:
    plaintext, prefix, key_hash = generate_api_key()
    assert plaintext.startswith("gw_live_")
    assert prefix == plaintext[:16]
    assert constant_time_equals(hash_api_key(plaintext), key_hash)

    cache = APIKeyCache(ttl_sec=30)
    auth_key = AuthenticatedKey(
        id=uuid.uuid4(),
        name="agent-1",
        key_prefix=prefix,
        rate_limit_tpm=10000,
        rate_limit_rpm=60,
        burst_tokens=10000,
    )
    cache.set(key_hash, auth_key)
    assert cache.get(key_hash) == auth_key
    cache.invalidate(key_hash)
    assert cache.get(key_hash) is None


async def test_batch_writer_retries_and_tracks_drops_on_db_failure() -> None:
    mock_session = MagicMock()
    mock_session.add_all = MagicMock()
    mock_session.commit = AsyncMock(side_effect=OperationalError("stmt", {}, Exception("down")))

    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=mock_session)
    ctx.__aexit__ = AsyncMock(return_value=False)
    session_factory = MagicMock(return_value=ctx)

    dropped_events: list[int] = []
    writer = AsyncBatchWriter(
        session_factory,
        batch_size=2,
        flush_interval_sec=0.05,
        maxsize=2,
        on_dropped=dropped_events.append,
    )

    assert writer.enqueue(_sample_telemetry()) is True
    assert writer.enqueue(_sample_telemetry()) is True
    # Third item overflows maxsize=2
    assert writer.enqueue(_sample_telemetry()) is False
    assert writer.dropped_count == 1

    await writer.flush_pending()
    # 3 attempts for the 2-item batch, then dropped
    assert mock_session.commit.await_count == 3
    assert writer.dropped_count == 3
    assert dropped_events == [1, 2]
    await asyncio.sleep(0)
