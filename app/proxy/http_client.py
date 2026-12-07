"""Shared async HTTP client pool for upstream inference servers."""

from __future__ import annotations

import httpx

from app.config import Settings


class UpstreamHTTPPool:
    """Manages a shared httpx.AsyncClient with pooling and granular timeouts."""

    def __init__(self, settings: Settings) -> None:
        self._limits = httpx.Limits(
            max_connections=200,
            max_keepalive_connections=50,
        )
        self._timeout = httpx.Timeout(
            connect=settings.upstream_connect_timeout_sec,
            read=settings.upstream_read_timeout_sec,
            write=settings.upstream_write_timeout_sec,
            pool=settings.upstream_pool_timeout_sec,
        )
        self._client: httpx.AsyncClient | None = None

    def start(self) -> httpx.AsyncClient:
        """Create the underlying httpx.AsyncClient if not already started."""
        if self._client is None:
            self._client = httpx.AsyncClient(
                limits=self._limits,
                timeout=self._timeout,
                follow_redirects=False,
            )
        return self._client

    @property
    def client(self) -> httpx.AsyncClient:
        """Return active httpx.AsyncClient, starting lazily if needed."""
        return self.start()

    async def aclose(self) -> None:
        """Close the shared connection pool gracefully."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None
