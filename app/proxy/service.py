"""End-to-end proxy orchestration with cache analysis, canonicalization, and consistent routing."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import httpx
import structlog
from fastapi import Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from app.cache_analyzer.canonicalizer import compute_vllm_cache_salt
from app.cache_analyzer.diff_engine import SessionDiffEngine
from app.cache_analyzer.router import ConsistentPrefixRouter
from app.config import Settings, UpstreamConfig
from app.db.batch_writer import AsyncBatchWriter
from app.observability.metrics import (
    gateway_cache_patterns_total,
    gateway_client_disconnects_total,
    gateway_inflight_streams,
    gateway_overhead_seconds,
    gateway_ratelimit_rejections_total,
    gateway_requests_total,
    gateway_tokens_total,
    gateway_ttft_seconds,
    gateway_wasted_prefill_tokens_total,
)
from app.proxy.http_client import UpstreamHTTPPool
from app.proxy.sse import SSEStreamStats, stream_sse_response
from app.ratelimit.limiter import RateLimiterUnavailableError, TokenBucketLimiter
from app.ratelimit.token_counter import (
    compute_actual_tokens,
    estimate_prompt_tokens,
    estimate_reservation_tokens,
)
from app.reliability.circuit_breaker import CircuitBreakerRegistry
from app.reliability.health_checker import HealthChecker
from app.reliability.retry import (
    RETRYABLE_EXCEPTIONS,
    compute_backoff_delay,
    is_retryable_status,
)
from app.reliability.shutdown import ShutdownCoordinator
from app.schemas.internal import AuthenticatedKey, CacheAnalysisResult, RequestTelemetry
from app.schemas.openai import ChatCompletionRequest, UsageInfo, openai_error_payload


class ProxyService:
    """Coordinates cache analysis, rate limiting, routing, retries, and streaming."""

    def __init__(
        self,
        settings: Settings,
        http_pool: UpstreamHTTPPool,
        batch_writer: AsyncBatchWriter | None = None,
        rate_limiter: TokenBucketLimiter | None = None,
        circuit_breakers: CircuitBreakerRegistry | None = None,
        health_checker: HealthChecker | None = None,
        shutdown: ShutdownCoordinator | None = None,
        diff_engine: SessionDiffEngine | None = None,
        prefix_router: ConsistentPrefixRouter | None = None,
    ) -> None:
        self._settings = settings
        self._http_pool = http_pool
        self._batch_writer = batch_writer
        self._rate_limiter = rate_limiter
        self._circuit_breakers = circuit_breakers
        self._health_checker = health_checker
        self._shutdown = shutdown
        self._diff_engine = diff_engine
        self._prefix_router = prefix_router

    def select_upstream(
        self,
        routing_key: str = "",
        excluded_ids: set[str] | None = None,
    ) -> UpstreamConfig | None:
        """Select an eligible healthy upstream via consistent prefix ring or fallback."""
        excluded = excluded_ids or set()
        if self._prefix_router is not None:
            return self._prefix_router.select_upstream(routing_key, excluded_ids=excluded)

        candidates = [u for u in self._settings.upstreams if u.id not in excluded]
        if not candidates:
            return None

        if self._health_checker is not None:
            for u in candidates:
                if self._health_checker.is_healthy(u.id) and self._try_acquire_cb(u.id):
                    return u

        for u in candidates:
            if self._try_acquire_cb(u.id):
                return u

        return None

    def _try_acquire_cb(self, upstream_id: str) -> bool:
        if self._circuit_breakers is None:
            return True
        return self._circuit_breakers.try_acquire(upstream_id)

    def _record_cb_success(self, upstream_id: str) -> None:
        if self._circuit_breakers is not None:
            self._circuit_breakers.record_success(upstream_id)

    def _record_cb_failure(self, upstream_id: str) -> None:
        if self._circuit_breakers is not None:
            self._circuit_breakers.record_failure(upstream_id)

    def _acquire_inflight(self, upstream_id: str) -> None:
        structlog.contextvars.bind_contextvars(upstream_id=upstream_id)
        gateway_inflight_streams.labels(upstream_id=upstream_id).inc()
        if self._prefix_router is not None:
            self._prefix_router.acquire_inflight(upstream_id)

    def _release_inflight(self, upstream_id: str) -> None:
        gateway_inflight_streams.labels(upstream_id=upstream_id).dec()
        if self._prefix_router is not None:
            self._prefix_router.release_inflight(upstream_id)

    async def list_models(self) -> JSONResponse:
        """Aggregate /v1/models across configured upstreams."""
        seen_ids: set[str] = set()
        models: list[dict[str, Any]] = []
        client = self._http_pool.client

        for upstream in self._settings.upstreams:
            url = f"{upstream.url.rstrip('/')}/v1/models"
            try:
                resp = await client.get(url, timeout=5.0)
                if resp.status_code != 200:
                    continue
                payload = resp.json()
                for item in payload.get("data", []):
                    model_id = item.get("id")
                    if model_id and model_id not in seen_ids:
                        seen_ids.add(model_id)
                        models.append(item)
            except Exception:
                continue

        return JSONResponse({"object": "list", "data": models})

    async def chat_completions(
        self,
        request: Request,
        body: ChatCompletionRequest,
        api_key: AuthenticatedKey,
    ) -> Response:
        """Proxy POST /v1/chat/completions with cache diagnostics, rate limits, and routing."""
        request_id_str = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        try:
            request_uuid = uuid.UUID(request_id_str)
        except ValueError:
            request_uuid = uuid.uuid4()
            request_id_str = str(request_uuid)

        if self._shutdown is not None and not self._shutdown.acquire():
            return JSONResponse(
                status_code=503,
                content=openai_error_payload(
                    "Gateway is shutting down; not accepting new requests.",
                    err_type="service_unavailable",
                ),
                headers={"X-Request-ID": request_id_str},
            )

        slot_transferred_to_stream = False
        try:
            session_id = request.headers.get("X-Session-ID")
            optimize = request.headers.get("X-Cache-Optimize", "false").lower() == "true"
            start_monotonic = time.monotonic()

            cache_analysis: CacheAnalysisResult | None = None
            effective_body = body
            if self._diff_engine is not None:
                effective_body, cache_analysis = await self._diff_engine.analyze_and_transform(
                    request=body,
                    api_key_id=api_key.id,
                    session_id=session_id,
                    optimize=optimize,
                )
                prompt_tokens = max(1, cache_analysis.prompt_tokens)
            else:
                prompt_tokens = estimate_prompt_tokens(effective_body)

            cache_headers = self._build_cache_headers(cache_analysis, optimize)
            reserved_tokens = estimate_reservation_tokens(
                prompt_tokens, effective_body, self._settings
            )

            rl_headers: dict[str, str] = {}
            reserved_active = False
            if self._rate_limiter is not None:
                try:
                    rl_result = await self._rate_limiter.reserve(api_key, reserved_tokens)
                except RateLimiterUnavailableError:
                    return JSONResponse(
                        status_code=503,
                        content=openai_error_payload(
                            "Rate limiter service temporarily unavailable.",
                            err_type="service_unavailable",
                        ),
                        headers={"X-Request-ID": request_id_str, **cache_headers},
                    )

                rl_headers = {
                    "X-RateLimit-Remaining-Tokens": str(rl_result.remaining_tokens),
                    "X-RateLimit-Reset": str(rl_result.reset_epoch),
                }
                if not rl_result.allowed:
                    gateway_ratelimit_rejections_total.labels(
                        reason=rl_result.reason or "tpm"
                    ).inc()
                    self._emit_telemetry(
                        request_uuid=request_uuid,
                        api_key=api_key,
                        session_id=session_id,
                        model=effective_body.model,
                        upstream_id="rate_limiter",
                        status_code=429,
                        stream=effective_body.stream,
                        prompt_tokens=prompt_tokens,
                        completion_tokens=0,
                        engine_cached_tokens=None,
                        ttft_ms=None,
                        total_latency_ms=(time.monotonic() - start_monotonic) * 1000.0,
                        gateway_overhead_ms=(time.monotonic() - start_monotonic) * 1000.0,
                        cache_optimized=optimize,
                        disconnect_aborted=False,
                        cache_analysis=cache_analysis,
                    )
                    return JSONResponse(
                        status_code=429,
                        content=openai_error_payload(
                            f"Rate limit exceeded ({rl_result.reason or 'quota'}).",
                            err_type="rate_limit_exceeded",
                            code="rate_limit_exceeded",
                        ),
                        headers={
                            "X-Request-ID": request_id_str,
                            "Retry-After": str(rl_result.retry_after_sec),
                            **rl_headers,
                            **cache_headers,
                        },
                    )
                reserved_active = True

            payload = effective_body.model_dump(exclude_none=True)
            if effective_body.stream:
                stream_opts = dict(payload.get("stream_options") or {})
                stream_opts.setdefault("include_usage", True)
                payload["stream_options"] = stream_opts

            forward_headers = self._build_forward_headers(request, request_id_str)
            routing_key = cache_analysis.routing_key if cache_analysis else (session_id or "")
            merged_extra_headers = {**rl_headers, **cache_headers}

            if not effective_body.stream:
                return await self._handle_non_streaming(
                    request_uuid=request_uuid,
                    api_key=api_key,
                    session_id=session_id,
                    model=effective_body.model,
                    payload=payload,
                    forward_headers=forward_headers,
                    request_id_str=request_id_str,
                    extra_headers=merged_extra_headers,
                    routing_key=routing_key,
                    start_monotonic=start_monotonic,
                    prompt_tokens=prompt_tokens,
                    reserved_tokens=reserved_tokens,
                    reserved_active=reserved_active,
                    optimize=optimize,
                    cache_analysis=cache_analysis,
                )

            response = await self._handle_streaming(
                request=request,
                request_uuid=request_uuid,
                api_key=api_key,
                session_id=session_id,
                model=effective_body.model,
                payload=payload,
                forward_headers=forward_headers,
                request_id_str=request_id_str,
                extra_headers=merged_extra_headers,
                routing_key=routing_key,
                start_monotonic=start_monotonic,
                prompt_tokens=prompt_tokens,
                reserved_tokens=reserved_tokens,
                reserved_active=reserved_active,
                optimize=optimize,
                cache_analysis=cache_analysis,
            )
            if isinstance(response, StreamingResponse):
                slot_transferred_to_stream = True
            return response
        finally:
            if self._shutdown is not None and not slot_transferred_to_stream:
                self._shutdown.release()

    def _build_cache_headers(
        self,
        analysis: CacheAnalysisResult | None,
        optimize: bool,
    ) -> dict[str, str]:
        headers: dict[str, str] = {
            "X-Cache-Optimized": "true" if optimize else "false",
        }
        if analysis is None:
            return headers
        headers["X-Cache-Status"] = analysis.cache_status
        if analysis.divergence_token_offset is not None:
            headers["X-Cache-Divergence-Token"] = str(analysis.divergence_token_offset)
        if analysis.detected_patterns:
            headers["X-Cache-Patterns-Detected"] = ",".join(
                p.rule_id for p in analysis.detected_patterns
            )
        return headers

    def _build_forward_headers(self, request: Request, request_id: str) -> dict[str, str]:
        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "X-Request-ID": request_id,
        }
        for key in (
            "X-Mock-Fail-Status",
            "X-Mock-Hang-After-Chunks",
            "X-Mock-TTFT-Ms",
            "X-Mock-Token-Delay-Ms",
        ):
            val = request.headers.get(key)
            if val is not None:
                headers[key] = val
        return headers

    def _prepare_upstream_payload(
        self,
        payload: dict[str, Any],
        upstream: UpstreamConfig,
        api_key: AuthenticatedKey,
    ) -> dict[str, Any]:
        if (
            upstream.engine_type == "vllm"
            and self._settings.vllm_tenant_isolation
            and "cache_salt" not in payload
        ):
            return {**payload, "cache_salt": compute_vllm_cache_salt(str(api_key.id))}
        return payload

    async def _reconcile_tokens(
        self,
        api_key: AuthenticatedKey,
        reserved_active: bool,
        reserved_tokens: int,
        actual_total_tokens: int,
    ) -> None:
        if reserved_active and self._rate_limiter is not None:
            await self._rate_limiter.reconcile(api_key, reserved_tokens, actual_total_tokens)

    async def _handle_non_streaming(
        self,
        *,
        request_uuid: uuid.UUID,
        api_key: AuthenticatedKey,
        session_id: str | None,
        model: str,
        payload: dict[str, Any],
        forward_headers: dict[str, str],
        request_id_str: str,
        extra_headers: dict[str, str],
        routing_key: str,
        start_monotonic: float,
        prompt_tokens: int,
        reserved_tokens: int,
        reserved_active: bool,
        optimize: bool,
        cache_analysis: CacheAnalysisResult | None,
    ) -> Response:
        client = self._http_pool.client
        max_attempts = 1 + self._settings.retry_max_attempts
        tried_upstreams: set[str] = set()
        last_error_response: JSONResponse | None = None
        last_upstream_id = "none"

        for attempt in range(max_attempts):
            upstream = self.select_upstream(routing_key=routing_key, excluded_ids=tried_upstreams)
            if upstream is None:
                break
            tried_upstreams.add(upstream.id)
            last_upstream_id = upstream.id
            target_url = f"{upstream.url.rstrip('/')}/v1/chat/completions"
            base_headers = {
                "X-Request-ID": request_id_str,
                "X-Upstream-ID": upstream.id,
                **extra_headers,
            }
            upstream_payload = self._prepare_upstream_payload(payload, upstream, api_key)

            self._acquire_inflight(upstream.id)
            try:
                pre_overhead_ms = (time.monotonic() - start_monotonic) * 1000.0
                upstream_resp = await client.post(
                    target_url, json=upstream_payload, headers=forward_headers
                )
            except RETRYABLE_EXCEPTIONS as exc:
                self._record_cb_failure(upstream.id)
                last_error_response = JSONResponse(
                    status_code=502,
                    content=openai_error_payload(
                        f"Upstream request failed: {exc}", "api_connection_error"
                    ),
                    headers=base_headers,
                )
                if attempt + 1 < max_attempts:
                    delay = compute_backoff_delay(
                        attempt,
                        self._settings.retry_base_delay_sec,
                        self._settings.retry_max_delay_sec,
                    )
                    if delay > 0:
                        await asyncio.sleep(delay)
                    continue
                break
            except httpx.HTTPError as exc:
                self._record_cb_failure(upstream.id)
                last_error_response = JSONResponse(
                    status_code=502,
                    content=openai_error_payload(
                        f"Upstream request failed: {exc}", "api_connection_error"
                    ),
                    headers=base_headers,
                )
                break
            finally:
                self._release_inflight(upstream.id)

            if is_retryable_status(upstream_resp.status_code):
                self._record_cb_failure(upstream.id)
                last_error_response = self._normalize_upstream_error(upstream_resp, base_headers)
                if attempt + 1 < max_attempts:
                    delay = compute_backoff_delay(
                        attempt,
                        self._settings.retry_base_delay_sec,
                        self._settings.retry_max_delay_sec,
                    )
                    if delay > 0:
                        await asyncio.sleep(delay)
                    continue
                break

            post_start = time.monotonic()
            status_code = upstream_resp.status_code
            if status_code >= 500:
                self._record_cb_failure(upstream.id)
            else:
                self._record_cb_success(upstream.id)

            usage: UsageInfo | None = None
            if status_code < 400:
                usage = extract_usage(upstream_resp.content)
                actual_prompt, actual_completion = compute_actual_tokens(prompt_tokens, usage, [])
                await self._reconcile_tokens(
                    api_key, reserved_active, reserved_tokens, actual_prompt + actual_completion
                )
                response: Response = Response(
                    content=upstream_resp.content,
                    status_code=status_code,
                    media_type="application/json",
                    headers=base_headers,
                )
            else:
                actual_prompt, actual_completion = 0, 0
                await self._reconcile_tokens(api_key, reserved_active, reserved_tokens, 0)
                response = self._normalize_upstream_error(upstream_resp, base_headers)

            end_monotonic = time.monotonic()
            total_ms = (end_monotonic - start_monotonic) * 1000.0
            overhead_ms = pre_overhead_ms + (end_monotonic - post_start) * 1000.0
            engine_cached = (
                usage.prompt_tokens_details.cached_tokens
                if usage and usage.prompt_tokens_details
                else None
            )
            self._emit_telemetry(
                request_uuid=request_uuid,
                api_key=api_key,
                session_id=session_id,
                model=model,
                upstream_id=upstream.id,
                status_code=status_code,
                stream=False,
                prompt_tokens=actual_prompt,
                completion_tokens=actual_completion,
                engine_cached_tokens=engine_cached,
                ttft_ms=total_ms if status_code < 400 else None,
                total_latency_ms=total_ms,
                gateway_overhead_ms=overhead_ms,
                cache_optimized=optimize,
                disconnect_aborted=False,
                cache_analysis=cache_analysis,
            )
            return response

        await self._reconcile_tokens(api_key, reserved_active, reserved_tokens, 0)
        total_ms = (time.monotonic() - start_monotonic) * 1000.0
        if last_error_response is None:
            last_error_response = JSONResponse(
                status_code=503,
                content=openai_error_payload(
                    "No healthy upstream available.", "service_unavailable"
                ),
                headers={"X-Request-ID": request_id_str, **extra_headers},
            )
        self._emit_telemetry(
            request_uuid=request_uuid,
            api_key=api_key,
            session_id=session_id,
            model=model,
            upstream_id=last_upstream_id,
            status_code=last_error_response.status_code,
            stream=False,
            prompt_tokens=0,
            completion_tokens=0,
            engine_cached_tokens=None,
            ttft_ms=None,
            total_latency_ms=total_ms,
            gateway_overhead_ms=total_ms,
            cache_optimized=optimize,
            disconnect_aborted=False,
            cache_analysis=cache_analysis,
        )
        return last_error_response

    async def _handle_streaming(
        self,
        *,
        request: Request,
        request_uuid: uuid.UUID,
        api_key: AuthenticatedKey,
        session_id: str | None,
        model: str,
        payload: dict[str, Any],
        forward_headers: dict[str, str],
        request_id_str: str,
        extra_headers: dict[str, str],
        routing_key: str,
        start_monotonic: float,
        prompt_tokens: int,
        reserved_tokens: int,
        reserved_active: bool,
        optimize: bool,
        cache_analysis: CacheAnalysisResult | None,
    ) -> Response:
        client = self._http_pool.client
        max_attempts = 1 + self._settings.retry_max_attempts
        tried_upstreams: set[str] = set()
        last_error_response: JSONResponse | None = None
        last_upstream_id = "none"

        for attempt in range(max_attempts):
            upstream = self.select_upstream(routing_key=routing_key, excluded_ids=tried_upstreams)
            if upstream is None:
                break
            tried_upstreams.add(upstream.id)
            last_upstream_id = upstream.id
            target_url = f"{upstream.url.rstrip('/')}/v1/chat/completions"
            base_headers = {
                "X-Request-ID": request_id_str,
                "X-Upstream-ID": upstream.id,
                **extra_headers,
            }
            upstream_payload = self._prepare_upstream_payload(payload, upstream, api_key)
            pre_overhead_ms = (time.monotonic() - start_monotonic) * 1000.0
            req = client.build_request(
                "POST", target_url, json=upstream_payload, headers=forward_headers
            )

            self._acquire_inflight(upstream.id)
            try:
                upstream_resp = await client.send(req, stream=True)
            except RETRYABLE_EXCEPTIONS as exc:
                self._release_inflight(upstream.id)
                self._record_cb_failure(upstream.id)
                last_error_response = JSONResponse(
                    status_code=502,
                    content=openai_error_payload(
                        f"Upstream request failed: {exc}", "api_connection_error"
                    ),
                    headers=base_headers,
                )
                if attempt + 1 < max_attempts:
                    delay = compute_backoff_delay(
                        attempt,
                        self._settings.retry_base_delay_sec,
                        self._settings.retry_max_delay_sec,
                    )
                    if delay > 0:
                        await asyncio.sleep(delay)
                    continue
                break
            except httpx.HTTPError as exc:
                self._release_inflight(upstream.id)
                self._record_cb_failure(upstream.id)
                last_error_response = JSONResponse(
                    status_code=502,
                    content=openai_error_payload(
                        f"Upstream request failed: {exc}", "api_connection_error"
                    ),
                    headers=base_headers,
                )
                break

            if is_retryable_status(upstream_resp.status_code):
                try:
                    await upstream_resp.aread()
                    self._record_cb_failure(upstream.id)
                    last_error_response = self._normalize_upstream_error(
                        upstream_resp, base_headers
                    )
                finally:
                    await upstream_resp.aclose()
                    self._release_inflight(upstream.id)
                if attempt + 1 < max_attempts:
                    delay = compute_backoff_delay(
                        attempt,
                        self._settings.retry_base_delay_sec,
                        self._settings.retry_max_delay_sec,
                    )
                    if delay > 0:
                        await asyncio.sleep(delay)
                    continue
                break

            if upstream_resp.status_code >= 400:
                try:
                    await upstream_resp.aread()
                    if upstream_resp.status_code >= 500:
                        self._record_cb_failure(upstream.id)
                    else:
                        self._record_cb_success(upstream.id)
                    await self._reconcile_tokens(api_key, reserved_active, reserved_tokens, 0)
                    self._emit_telemetry(
                        request_uuid=request_uuid,
                        api_key=api_key,
                        session_id=session_id,
                        model=model,
                        upstream_id=upstream.id,
                        status_code=upstream_resp.status_code,
                        stream=True,
                        prompt_tokens=0,
                        completion_tokens=0,
                        engine_cached_tokens=None,
                        ttft_ms=None,
                        total_latency_ms=(time.monotonic() - start_monotonic) * 1000.0,
                        gateway_overhead_ms=pre_overhead_ms,
                        cache_optimized=optimize,
                        disconnect_aborted=False,
                        cache_analysis=cache_analysis,
                    )
                    return self._normalize_upstream_error(upstream_resp, base_headers)
                finally:
                    await upstream_resp.aclose()
                    self._release_inflight(upstream.id)

            stats = SSEStreamStats()
            selected_upstream_id = upstream.id

            async def wrapped_stream(
                resp: httpx.Response = upstream_resp,
                uid: str = selected_upstream_id,
                stream_stats: SSEStreamStats = stats,
                overhead: float = pre_overhead_ms,
            ) -> AsyncIterator[bytes]:
                try:
                    async for chunk in stream_sse_response(
                        upstream_response=resp,
                        request=request,
                        start_monotonic=start_monotonic,
                        stats=stream_stats,
                    ):
                        yield chunk
                finally:
                    self._release_inflight(uid)
                    if stream_stats.upstream_error is not None:
                        self._record_cb_failure(uid)
                    else:
                        self._record_cb_success(uid)

                    actual_prompt, actual_completion = compute_actual_tokens(
                        prompt_tokens, stream_stats.usage, stream_stats.accumulated_fragments
                    )
                    await self._reconcile_tokens(
                        api_key,
                        reserved_active,
                        reserved_tokens,
                        actual_prompt + actual_completion,
                    )
                    total_ms = (time.monotonic() - start_monotonic) * 1000.0
                    engine_cached = (
                        stream_stats.usage.prompt_tokens_details.cached_tokens
                        if stream_stats.usage and stream_stats.usage.prompt_tokens_details
                        else None
                    )
                    self._emit_telemetry(
                        request_uuid=request_uuid,
                        api_key=api_key,
                        session_id=session_id,
                        model=model,
                        upstream_id=uid,
                        status_code=200 if stream_stats.upstream_error is None else 502,
                        stream=True,
                        prompt_tokens=actual_prompt,
                        completion_tokens=actual_completion,
                        engine_cached_tokens=engine_cached,
                        ttft_ms=stream_stats.ttft_ms,
                        total_latency_ms=total_ms,
                        gateway_overhead_ms=overhead,
                        cache_optimized=optimize,
                        disconnect_aborted=stream_stats.disconnect_aborted,
                        cache_analysis=cache_analysis,
                    )
                    if self._shutdown is not None:
                        self._shutdown.release()

            stream_headers = {
                **base_headers,
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            }
            return StreamingResponse(
                wrapped_stream(),
                status_code=200,
                media_type="text/event-stream",
                headers=stream_headers,
            )

        await self._reconcile_tokens(api_key, reserved_active, reserved_tokens, 0)
        total_ms = (time.monotonic() - start_monotonic) * 1000.0
        if last_error_response is None:
            last_error_response = JSONResponse(
                status_code=503,
                content=openai_error_payload(
                    "No healthy upstream available.", "service_unavailable"
                ),
                headers={"X-Request-ID": request_id_str, **extra_headers},
            )
        self._emit_telemetry(
            request_uuid=request_uuid,
            api_key=api_key,
            session_id=session_id,
            model=model,
            upstream_id=last_upstream_id,
            status_code=last_error_response.status_code,
            stream=True,
            prompt_tokens=0,
            completion_tokens=0,
            engine_cached_tokens=None,
            ttft_ms=None,
            total_latency_ms=total_ms,
            gateway_overhead_ms=total_ms,
            cache_optimized=optimize,
            disconnect_aborted=False,
            cache_analysis=cache_analysis,
        )
        return last_error_response

    def _emit_telemetry(
        self,
        *,
        request_uuid: uuid.UUID,
        api_key: AuthenticatedKey,
        session_id: str | None,
        model: str,
        upstream_id: str,
        status_code: int,
        stream: bool,
        prompt_tokens: int,
        completion_tokens: int,
        engine_cached_tokens: int | None,
        ttft_ms: float | None,
        total_latency_ms: float,
        gateway_overhead_ms: float,
        cache_optimized: bool,
        disconnect_aborted: bool,
        cache_analysis: CacheAnalysisResult | None,
    ) -> None:
        stream_lbl = "true" if stream else "false"
        opt_lbl = "true" if cache_optimized else "false"
        gateway_requests_total.labels(
            model=model,
            upstream_id=upstream_id,
            status_code=str(status_code),
            stream=stream_lbl,
        ).inc()
        if prompt_tokens > 0:
            gateway_tokens_total.labels(model=model, type="prompt").inc(prompt_tokens)
        if completion_tokens > 0:
            gateway_tokens_total.labels(model=model, type="completion").inc(completion_tokens)
        est_cached = cache_analysis.estimated_cached_tokens if cache_analysis else 0
        if est_cached > 0:
            gateway_tokens_total.labels(model=model, type="estimated_cached").inc(est_cached)
        if engine_cached_tokens and engine_cached_tokens > 0:
            gateway_tokens_total.labels(model=model, type="engine_cached").inc(
                engine_cached_tokens
            )
        if ttft_ms is not None:
            gateway_ttft_seconds.labels(
                model=model, upstream_id=upstream_id, cache_optimized=opt_lbl
            ).observe(ttft_ms / 1000.0)
        gateway_overhead_seconds.labels(stream=stream_lbl).observe(
            max(0.0, gateway_overhead_ms / 1000.0)
        )
        if disconnect_aborted:
            gateway_client_disconnects_total.labels(upstream_id=upstream_id).inc()
        if cache_analysis is not None:
            wasted = cache_analysis.wasted_prefill_tokens
            for pat in cache_analysis.detected_patterns:
                gateway_cache_patterns_total.labels(pattern_id=pat.rule_id).inc()
                if wasted > 0:
                    gateway_wasted_prefill_tokens_total.labels(pattern_id=pat.rule_id).inc(wasted)

        if self._batch_writer is None:
            return
        cost = self._estimate_cost(
            model, prompt_tokens, engine_cached_tokens or 0, completion_tokens
        )
        self._batch_writer.enqueue(
            RequestTelemetry(
                request_id=request_uuid,
                api_key_id=api_key.id,
                session_id=session_id,
                model=model,
                upstream_id=upstream_id,
                status_code=status_code,
                stream=stream,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                estimated_cached_tokens=(
                    cache_analysis.estimated_cached_tokens if cache_analysis else 0
                ),
                engine_cached_tokens=engine_cached_tokens,
                ttft_ms=ttft_ms,
                total_latency_ms=total_latency_ms,
                gateway_overhead_ms=gateway_overhead_ms,
                cache_optimized=cache_optimized,
                disconnect_aborted=disconnect_aborted,
                estimated_cost_usd=cost,
                turn_index=cache_analysis.turn_index if cache_analysis else 0,
                prefix_hash_256=cache_analysis.prefix_hash_256 if cache_analysis else None,
                prefix_hash_512=cache_analysis.prefix_hash_512 if cache_analysis else None,
                divergence_token_offset=(
                    cache_analysis.divergence_token_offset if cache_analysis else None
                ),
                wasted_prefill_tokens=(
                    cache_analysis.wasted_prefill_tokens if cache_analysis else 0
                ),
                detected_patterns=(
                    cache_analysis.detected_patterns if cache_analysis else []
                ),
                canonicalization_applied=(
                    cache_analysis.canonicalization.transforms if cache_analysis else []
                ),
            )
        )

    def _estimate_cost(
        self,
        model: str,
        prompt_tokens: int,
        cached_tokens: int,
        completion_tokens: int,
    ) -> Decimal:
        pricing = self._settings.get_pricing(model)
        uncached_prompt = max(0, prompt_tokens - cached_tokens)
        total_usd = (
            (uncached_prompt * pricing.input_per_1m)
            + (cached_tokens * pricing.cached_input_per_1m)
            + (completion_tokens * pricing.output_per_1m)
        ) / 1_000_000.0
        return Decimal(f"{total_usd:.8f}")

    def _normalize_upstream_error(
        self,
        upstream_resp: httpx.Response,
        base_headers: dict[str, str],
    ) -> JSONResponse:
        try:
            data = upstream_resp.json()
            if isinstance(data, dict) and "error" in data:
                return JSONResponse(
                    status_code=upstream_resp.status_code,
                    content=data,
                    headers=base_headers,
                )
            detail = data.get("detail") if isinstance(data, dict) else None
            if isinstance(detail, dict) and "error" in detail:
                return JSONResponse(
                    status_code=upstream_resp.status_code,
                    content=detail,
                    headers=base_headers,
                )
        except (json.JSONDecodeError, ValueError):
            pass

        text = upstream_resp.text or f"Upstream returned HTTP {upstream_resp.status_code}"
        return JSONResponse(
            status_code=upstream_resp.status_code,
            content=openai_error_payload(text, "upstream_error"),
            headers=base_headers,
        )


def extract_usage(body_bytes: bytes) -> UsageInfo | None:
    """Parse UsageInfo from a non-streaming OpenAI JSON response body."""
    try:
        data = json.loads(body_bytes)
        usage_raw = data.get("usage")
        if isinstance(usage_raw, dict):
            return UsageInfo.model_validate(usage_raw)
    except Exception:
        return None
    return None
