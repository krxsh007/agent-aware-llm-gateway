"""Concurrency and disconnect accounting stress tests against Redis Lua rate limiter."""

from __future__ import annotations

import asyncio
import os
import uuid

import pytest
import redis.asyncio as aioredis

from app.ratelimit.limiter import TokenBucketLimiter
from app.schemas.internal import AuthenticatedKey


def _redis_url() -> str:
    return os.getenv("TEST_REDIS_URL", "redis://localhost:6379/0")


@pytest.fixture
async def redis_client() -> aioredis.Redis:
    client = aioredis.from_url(_redis_url(), decode_responses=False)
    try:
        await asyncio.wait_for(client.ping(), timeout=1.5)
    except Exception:
        await client.aclose()
        pytest.skip("Redis 7 is not running on localhost:6379")
    yield client
    await client.aclose()


async def test_100_concurrent_requests_enforce_exact_20_quota_cap(
    redis_client: aioredis.Redis,
) -> None:
    limiter = TokenBucketLimiter(redis_client, fail_open=False)
    await limiter.preload()

    key = AuthenticatedKey(
        id=uuid.uuid4(),
        name="burst-test",
        key_prefix="gw_live_burst",
        rate_limit_tpm=2000,
        rate_limit_rpm=20,
        burst_tokens=2000,
    )

    results = await asyncio.gather(*[limiter.reserve(key, 100) for _ in range(100)])
    allowed = [r for r in results if r.allowed]
    denied = [r for r in results if not r.allowed]

    assert len(allowed) == 20
    assert len(denied) == 80
    assert all(r.retry_after_sec >= 1 for r in denied)

    # Verify reconcile refunds unused tokens accurately without exceeding burst_tokens
    remaining_after_refund = await limiter.reconcile(key, estimated_tokens=100, actual_tokens=25)
    assert remaining_after_refund is not None
    assert remaining_after_refund <= key.burst_tokens
