"""Shared async Redis connection pool lifecycle."""

from __future__ import annotations

import redis.asyncio as aioredis


class RedisManager:
    """Owns the shared redis.asyncio client pool."""

    def __init__(self, redis_url: str) -> None:
        self.client: aioredis.Redis = aioredis.from_url(
            redis_url,
            decode_responses=False,
        )

    async def ping(self) -> bool:
        """Check Redis connectivity."""
        return bool(await self.client.ping())

    async def aclose(self) -> None:
        """Close the Redis connection pool."""
        await self.client.aclose()
