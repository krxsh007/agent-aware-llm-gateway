"""Graceful shutdown coordinator and active SSE stream draining tracker."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog

logger = structlog.get_logger(__name__)


class ShutdownCoordinator:
    """Tracks in-flight requests/streams and coordinates graceful drain on shutdown."""

    def __init__(self, drain_timeout_sec: float = 30.0) -> None:
        self._drain_timeout_sec = drain_timeout_sec
        self._draining = False
        self._active_count = 0
        self._drained_event = asyncio.Event()
        self._drained_event.set()

    @property
    def is_draining(self) -> bool:
        return self._draining

    @property
    def active_count(self) -> int:
        return self._active_count

    def acquire(self) -> bool:
        """Increment active counter if not draining; return False if draining."""
        if self._draining:
            return False
        self._active_count += 1
        self._drained_event.clear()
        return True

    def release(self) -> None:
        """Decrement active counter and signal drained when zero."""
        if self._active_count > 0:
            self._active_count -= 1
        if self._active_count == 0:
            self._drained_event.set()

    @asynccontextmanager
    async def track(self) -> AsyncIterator[bool]:
        """Context manager acquiring/releasing an active slot for non-streaming calls."""
        acquired = self.acquire()
        try:
            yield acquired
        finally:
            if acquired:
                self.release()

    async def start_drain(self) -> None:
        """Reject new traffic and wait up to drain_timeout_sec for active streams."""
        self._draining = True
        if self._active_count == 0 or self._drain_timeout_sec <= 0.0:
            return
        logger.info(
            "shutdown_draining_active_streams",
            active_streams=self._active_count,
            timeout_sec=self._drain_timeout_sec,
        )
        try:
            await asyncio.wait_for(self._drained_event.wait(), timeout=self._drain_timeout_sec)
        except TimeoutError:
            logger.warning(
                "shutdown_drain_timeout_reached",
                remaining_streams=self._active_count,
            )
