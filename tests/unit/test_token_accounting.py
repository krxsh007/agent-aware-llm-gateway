"""Unit tests for token reservation bounds, disconnect fallback estimation, and fail-open/closed."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from app.config import Settings
from app.ratelimit.limiter import RateLimiterUnavailableError, TokenBucketLimiter
from app.ratelimit.token_counter import compute_actual_tokens, estimate_reservation_tokens
from app.schemas.internal import AuthenticatedKey
from app.schemas.openai import ChatCompletionRequest, PromptTokensDetails, UsageInfo


def test_reservation_caps_missing_or_huge_max_tokens() -> None:
    settings = Settings(rate_limit_default_reserve=1024, rate_limit_max_reserve_cap=4096)
    req_default = ChatCompletionRequest(
        model="mock", messages=[{"role": "user", "content": "hi"}]
    )
    req_huge = ChatCompletionRequest(
        model="mock", messages=[{"role": "user", "content": "hi"}], max_tokens=32000
    )
    assert estimate_reservation_tokens(200, req_default, settings) == 1224
    assert estimate_reservation_tokens(200, req_huge, settings) == 4296


def test_disconnect_fallback_estimates_tokens_from_fragments() -> None:
    prompt_toks, comp_toks = compute_actual_tokens(
        150, None, ["Hello", " world", " from", " streamed", " tool", " output"]
    )
    assert prompt_toks == 150
    assert comp_toks >= 6

    usage = UsageInfo(
        prompt_tokens=155,
        completion_tokens=42,
        total_tokens=197,
        prompt_tokens_details=PromptTokensDetails(cached_tokens=128),
    )
    p2, c2 = compute_actual_tokens(150, usage, ["ignored"])
    assert (p2, c2) == (155, 42)


async def test_rate_limiter_fail_closed_vs_fail_open_on_redis_down() -> None:
    mock_redis = AsyncMock()
    mock_redis.script_load = AsyncMock(side_effect=RedisConnectionError("refused"))
    key = AuthenticatedKey(
        id=uuid.uuid4(),
        name="k1",
        key_prefix="gw_live_test",
        rate_limit_tpm=10000,
        rate_limit_rpm=60,
        burst_tokens=10000,
    )

    closed_limiter = TokenBucketLimiter(mock_redis, fail_open=False)
    with pytest.raises(RateLimiterUnavailableError):
        await closed_limiter.reserve(key, 500)

    open_limiter = TokenBucketLimiter(mock_redis, fail_open=True)
    res = await open_limiter.reserve(key, 500)
    assert res.allowed is True
