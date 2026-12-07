"""Off-path async batched telemetry writer for PostgreSQL."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable

import structlog
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import CacheDiagnostic, RequestLog
from app.schemas.internal import RequestTelemetry

logger = structlog.get_logger(__name__)


class AsyncBatchWriter:
    """Buffers RequestTelemetry records off the request path and bulk-flushes to DB."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        batch_size: int = 100,
        flush_interval_sec: float = 1.0,
        maxsize: int = 10000,
        on_dropped: Callable[[int], None] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._batch_size = batch_size
        self._flush_interval_sec = flush_interval_sec
        self._queue: asyncio.Queue[RequestTelemetry] = asyncio.Queue(maxsize=maxsize)
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._on_dropped = on_dropped
        self.dropped_count = 0
        self.written_count = 0

    def start(self) -> None:
        """Launch the background batch consumer task."""
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self._run_loop())

    def enqueue(self, item: RequestTelemetry) -> bool:
        """Non-blocking enqueue; drops with counter increment if queue is saturated."""
        try:
            self._queue.put_nowait(item)
            return True
        except asyncio.QueueFull:
            self._record_drop(1)
            logger.warning("telemetry_queue_full", request_id=str(item.request_id))
            return False

    async def stop(self) -> None:
        """Signal shutdown and drain remaining queued telemetry records."""
        self._stop_event.set()
        if self._task is not None:
            await self._task
            self._task = None
        await self.flush_pending()

    async def flush_pending(self) -> None:
        """Flush all currently queued records immediately."""
        batch: list[RequestTelemetry] = []
        while not self._queue.empty():
            batch.append(self._queue.get_nowait())
            if len(batch) >= self._batch_size:
                await self._flush_batch_with_retry(batch)
                batch = []
        if batch:
            await self._flush_batch_with_retry(batch)

    async def _run_loop(self) -> None:
        batch: list[RequestTelemetry] = []
        last_flush = time.monotonic()

        while not self._stop_event.is_set() or not self._queue.empty():
            remaining = max(0.01, self._flush_interval_sec - (time.monotonic() - last_flush))
            try:
                item = await asyncio.wait_for(self._queue.get(), timeout=remaining)
                batch.append(item)
                while len(batch) < self._batch_size and not self._queue.empty():
                    batch.append(self._queue.get_nowait())
            except TimeoutError:
                pass

            elapsed = time.monotonic() - last_flush
            if batch and (
                len(batch) >= self._batch_size
                or elapsed >= self._flush_interval_sec
                or self._stop_event.is_set()
            ):
                await self._flush_batch_with_retry(batch)
                batch = []
                last_flush = time.monotonic()

    async def _flush_batch_with_retry(self, batch: list[RequestTelemetry]) -> None:
        for attempt in range(1, 4):
            try:
                await self._write_batch(batch)
                self.written_count += len(batch)
                return
            except (SQLAlchemyError, OSError) as exc:
                logger.error(
                    "telemetry_batch_write_failed",
                    attempt=attempt,
                    batch_size=len(batch),
                    error=str(exc),
                )
                if attempt < 3:
                    await asyncio.sleep(0.05 * attempt)

        self._record_drop(len(batch))

    async def _write_batch(self, batch: list[RequestTelemetry]) -> None:
        rows: list[RequestLog] = []
        for item in batch:
            diag = CacheDiagnostic(
                session_id=item.session_id,
                turn_index=item.turn_index,
                prefix_hash_256=item.prefix_hash_256,
                prefix_hash_512=item.prefix_hash_512,
                divergence_token_offset=item.divergence_token_offset,
                wasted_prefill_tokens=item.wasted_prefill_tokens,
                detected_patterns=[p.model_dump() for p in item.detected_patterns],
                canonicalization_applied=item.canonicalization_applied,
            )
            rows.append(
                RequestLog(
                    request_id=item.request_id,
                    api_key_id=item.api_key_id,
                    session_id=item.session_id,
                    model=item.model,
                    upstream_id=item.upstream_id,
                    status_code=item.status_code,
                    stream=item.stream,
                    prompt_tokens=item.prompt_tokens,
                    completion_tokens=item.completion_tokens,
                    estimated_cached_tokens=item.estimated_cached_tokens,
                    engine_cached_tokens=item.engine_cached_tokens,
                    ttft_ms=item.ttft_ms,
                    total_latency_ms=item.total_latency_ms,
                    gateway_overhead_ms=item.gateway_overhead_ms,
                    cache_optimized=item.cache_optimized,
                    disconnect_aborted=item.disconnect_aborted,
                    estimated_cost_usd=item.estimated_cost_usd,
                    cache_diagnostic=diag,
                )
            )

        async with self._session_factory() as session:
            session.add_all(rows)
            await session.commit()

    def _record_drop(self, count: int) -> None:
        self.dropped_count += count
        if self._on_dropped is not None:
            with contextlib.suppress(Exception):
                self._on_dropped(count)
