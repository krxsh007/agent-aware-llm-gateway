"""Background upstream health probe loop."""

from __future__ import annotations

import asyncio
import contextlib

import httpx
import structlog

from app.config import UpstreamConfig

logger = structlog.get_logger(__name__)


class HealthChecker:
    """Periodically polls each upstream health endpoint to track reachability."""

    def __init__(
        self,
        upstreams: list[UpstreamConfig],
        client: httpx.AsyncClient,
        *,
        interval_sec: float = 10.0,
    ) -> None:
        self._upstreams = upstreams
        self._client = client
        self._interval_sec = interval_sec
        self._healthy: dict[str, bool] = {u.id: True for u in upstreams}
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    def is_healthy(self, upstream_id: str) -> bool:
        return self._healthy.get(upstream_id, False)

    def healthy_count(self) -> int:
        return sum(1 for ok in self._healthy.values() if ok)

    async def probe_once(self) -> None:
        """Probe all upstreams concurrently once."""
        await asyncio.gather(*(self._probe_one(u) for u in self._upstreams))

    async def _probe_one(self, upstream: UpstreamConfig) -> None:
        url = f"{upstream.url.rstrip('/')}{upstream.health_path}"
        try:
            resp = await self._client.get(url, timeout=3.0)
            ok = resp.status_code < 500
        except Exception:
            ok = False

        prev = self._healthy.get(upstream.id, True)
        self._healthy[upstream.id] = ok
        if prev != ok:
            logger.info("upstream_health_changed", upstream_id=upstream.id, healthy=ok)

    async def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            await self.probe_once()
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self._interval_sec)
            except TimeoutError:
                continue
