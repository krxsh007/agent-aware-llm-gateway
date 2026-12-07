"""Redis Lua token-bucket wrapper with script caching and fail-open/closed handling."""

from __future__ import annotations

from typing import Any, Literal, cast

import redis.asyncio as aioredis
import structlog
from redis.exceptions import NoScriptError, RedisError

from app.ratelimit.lua_scripts import RECONCILE_LUA, RESERVE_LUA
from app.schemas.internal import AuthenticatedKey, RateLimitResult

logger = structlog.get_logger(__name__)


class RateLimiterUnavailableError(RuntimeError):
    """Raised when Redis is unreachable and RATE_LIMIT_FAIL_OPEN=false."""


class TokenBucketLimiter:
    """Two-phase atomic rate limiter (reserve pre-request, reconcile post-stream)."""

    def __init__(self, redis_client: aioredis.Redis, *, fail_open: bool = False) -> None:
        self._redis = redis_client
        self._fail_open = fail_open
        self._reserve_sha: str | None = None
        self._reconcile_sha: str | None = None

    async def preload(self) -> None:
        """Load Lua scripts into Redis and cache their SHA1 digests."""
        self._reserve_sha = str(await self._redis.script_load(RESERVE_LUA))
        self._reconcile_sha = str(await self._redis.script_load(RECONCILE_LUA))

    async def reserve(self, key: AuthenticatedKey, estimated_tokens: int) -> RateLimitResult:
        """Atomically check RPM/TPM and deduct estimated tokens if allowed."""
        tb_key = f"rl:tb:{{{key.id}}}"
        rpm_key = f"rl:rpm:{{{key.id}}}"
        keys = [tb_key, rpm_key]
        args = [
            str(key.rate_limit_tpm),
            str(key.burst_tokens),
            str(key.rate_limit_rpm),
            str(max(1, estimated_tokens)),
        ]

        try:
            raw = await self._eval_reserve(keys, args)
        except (RedisError, OSError) as exc:
            logger.error(
                "rate_limit_reserve_redis_error", error=str(exc), fail_open=self._fail_open
            )
            if self._fail_open:
                return RateLimitResult(
                    allowed=True,
                    remaining_tokens=key.burst_tokens,
                    retry_after_sec=0,
                    reset_epoch=0,
                )
            raise RateLimiterUnavailableError("Rate limiter backend unavailable") from exc

        allowed = bool(int(raw[0]))
        remaining = int(raw[1])
        retry_after = int(raw[2])
        reset_epoch = int(raw[3])
        reason_raw = raw[4].decode("utf-8") if isinstance(raw[4], bytes) else str(raw[4])
        reason = (
            cast(Literal["rpm", "tpm"], reason_raw)
            if reason_raw in ("rpm", "tpm")
            else None
        )
        return RateLimitResult(
            allowed=allowed,
            remaining_tokens=remaining,
            retry_after_sec=retry_after,
            reset_epoch=reset_epoch,
            reason=reason,
        )

    async def reconcile(
        self,
        key: AuthenticatedKey,
        estimated_tokens: int,
        actual_tokens: int,
    ) -> int | None:
        """Refund unused tokens or deduct overrun after request completion."""
        tb_key = f"rl:tb:{{{key.id}}}"
        keys = [tb_key]
        args = [
            str(key.rate_limit_tpm),
            str(key.burst_tokens),
            str(max(1, estimated_tokens)),
            str(max(0, actual_tokens)),
        ]
        try:
            res = await self._eval_reconcile(keys, args)
            return int(res)
        except (RedisError, OSError) as exc:
            logger.warning("rate_limit_reconcile_redis_error", error=str(exc))
            return None

    async def _eval_reserve(self, keys: list[str], args: list[str]) -> list[Any]:
        if self._reserve_sha is None:
            await self.preload()
        assert self._reserve_sha is not None
        try:
            result = await self._redis.evalsha(self._reserve_sha, len(keys), *keys, *args)
            return list(result)
        except NoScriptError:
            await self.preload()
            assert self._reserve_sha is not None
            result = await self._redis.evalsha(self._reserve_sha, len(keys), *keys, *args)
            return list(result)

    async def _eval_reconcile(self, keys: list[str], args: list[str]) -> int:
        if self._reconcile_sha is None:
            await self.preload()
        assert self._reconcile_sha is not None
        try:
            result = await self._redis.evalsha(self._reconcile_sha, len(keys), *keys, *args)
            return int(result)
        except NoScriptError:
            await self.preload()
            assert self._reconcile_sha is not None
            result = await self._redis.evalsha(self._reconcile_sha, len(keys), *keys, *args)
            return int(result)
