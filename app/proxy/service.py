"""End-to-end proxy orchestration for /v1/chat/completions and /v1/models."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from app.config import Settings, UpstreamConfig
from app.db.batch_writer import AsyncBatchWriter
from app.proxy.http_client import UpstreamHTTPPool
from app.proxy.sse import SSEStreamStats, stream_sse_response
from app.ratelimit.limiter import RateLimiterUnavailableError, TokenBucketLimiter
from app.ratelimit.token_counter import (
    compute_actual_tokens,
    estimate_prompt_tokens,
    estimate_reservation_tokens,
)
from app.schemas.internal import AuthenticatedKey, RequestTelemetry
from app.schemas.openai import ChatCompletionRequest, UsageInfo, openai_error_payload


class ProxyService:
    """Coordinates auth context, rate limiting, upstream selection, and streaming."""

    def __init__(
        self,
        settings: Settings,
        http_pool: UpstreamHTTPPool,
        batch_writer: AsyncBatchWriter | None = None,
        rate_limiter: TokenBucketLimiter | None = None,
    ) -> None:
        self._settings = settings
        self._http_pool = http_pool
        self._batch_writer = batch_writer
        self._rate_limiter = rate_limiter

    def select_upstream(self) -> UpstreamConfig:
        """Select the primary configured upstream."""
        if not self._settings.upstreams:
            raise RuntimeError("No upstreams configured")
        return self._settings.upstreams[0]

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
        """Proxy POST /v1/chat/completions in streaming or non-streaming mode."""
        request_id_str = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        try:
            request_uuid = uuid.UUID(request_id_str)
        except ValueError:
            request_uuid = uuid.uuid4()
            request_id_str = str(request_uuid)

        session_id = request.headers.get("X-Session-ID")
        start_monotonic = time.monotonic()

        prompt_tokens = estimate_prompt_tokens(body)
        reserved_tokens = estimate_reservation_tokens(prompt_tokens, body, self._settings)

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
                    headers={"X-Request-ID": request_id_str},
                )

            rl_headers = {
                "X-RateLimit-Remaining-Tokens": str(rl_result.remaining_tokens),
                "X-RateLimit-Reset": str(rl_result.reset_epoch),
            }
            if not rl_result.allowed:
                self._emit_telemetry(
                    request_uuid=request_uuid,
                    api_key=api_key,
                    session_id=session_id,
                    model=body.model,
                    upstream_id="rate_limiter",
                    status_code=429,
                    stream=body.stream,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=0,
                    engine_cached_tokens=None,
                    ttft_ms=None,
                    total_latency_ms=(time.monotonic() - start_monotonic) * 1000.0,
                    gateway_overhead_ms=(time.monotonic() - start_monotonic) * 1000.0,
                    disconnect_aborted=False,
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
                    },
                )
            reserved_active = True

        upstream = self.select_upstream()
        payload = body.model_dump(exclude_none=True)
        if body.stream:
            stream_opts = dict(payload.get("stream_options") or {})
            stream_opts.setdefault("include_usage", True)
            payload["stream_options"] = stream_opts

        forward_headers = self._build_forward_headers(request, request_id_str)
        target_url = f"{upstream.url.rstrip('/')}/v1/chat/completions"
        base_headers = {
            "X-Request-ID": request_id_str,
            "X-Upstream-ID": upstream.id,
            **rl_headers,
        }

        if not body.stream:
            return await self._handle_non_streaming(
                request_uuid=request_uuid,
                api_key=api_key,
                session_id=session_id,
                model=body.model,
                upstream=upstream,
                target_url=target_url,
                payload=payload,
                forward_headers=forward_headers,
                base_headers=base_headers,
                start_monotonic=start_monotonic,
                prompt_tokens=prompt_tokens,
                reserved_tokens=reserved_tokens,
                reserved_active=reserved_active,
            )

        return await self._handle_streaming(
            request=request,
            request_uuid=request_uuid,
            api_key=api_key,
            session_id=session_id,
            model=body.model,
            upstream=upstream,
            target_url=target_url,
            payload=payload,
            forward_headers=forward_headers,
            base_headers=base_headers,
            start_monotonic=start_monotonic,
            prompt_tokens=prompt_tokens,
            reserved_tokens=reserved_tokens,
            reserved_active=reserved_active,
        )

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
        upstream: UpstreamConfig,
        target_url: str,
        payload: dict[str, Any],
        forward_headers: dict[str, str],
        base_headers: dict[str, str],
        start_monotonic: float,
        prompt_tokens: int,
        reserved_tokens: int,
        reserved_active: bool,
    ) -> Response:
        client = self._http_pool.client
        upstream_start = time.monotonic()
        pre_overhead_ms = (upstream_start - start_monotonic) * 1000.0
        status_code = 502
        usage: UsageInfo | None = None

        try:
            upstream_resp = await client.post(target_url, json=payload, headers=forward_headers)
            status_code = upstream_resp.status_code
        except httpx.HTTPError as exc:
            await self._reconcile_tokens(api_key, reserved_active, reserved_tokens, 0)
            self._emit_telemetry(
                request_uuid=request_uuid,
                api_key=api_key,
                session_id=session_id,
                model=model,
                upstream_id=upstream.id,
                status_code=502,
                stream=False,
                prompt_tokens=0,
                completion_tokens=0,
                engine_cached_tokens=None,
                ttft_ms=None,
                total_latency_ms=(time.monotonic() - start_monotonic) * 1000.0,
                gateway_overhead_ms=pre_overhead_ms,
                disconnect_aborted=False,
            )
            return JSONResponse(
                status_code=502,
                content=openai_error_payload(
                    f"Upstream request failed: {exc}", "api_connection_error"
                ),
                headers=base_headers,
            )

        post_start = time.monotonic()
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
            disconnect_aborted=False,
        )
        return response

    async def _handle_streaming(
        self,
        *,
        request: Request,
        request_uuid: uuid.UUID,
        api_key: AuthenticatedKey,
        session_id: str | None,
        model: str,
        upstream: UpstreamConfig,
        target_url: str,
        payload: dict[str, Any],
        forward_headers: dict[str, str],
        base_headers: dict[str, str],
        start_monotonic: float,
        prompt_tokens: int,
        reserved_tokens: int,
        reserved_active: bool,
    ) -> Response:
        client = self._http_pool.client
        pre_overhead_ms = (time.monotonic() - start_monotonic) * 1000.0
        req = client.build_request("POST", target_url, json=payload, headers=forward_headers)
        try:
            upstream_resp = await client.send(req, stream=True)
        except httpx.HTTPError as exc:
            await self._reconcile_tokens(api_key, reserved_active, reserved_tokens, 0)
            self._emit_telemetry(
                request_uuid=request_uuid,
                api_key=api_key,
                session_id=session_id,
                model=model,
                upstream_id=upstream.id,
                status_code=502,
                stream=True,
                prompt_tokens=0,
                completion_tokens=0,
                engine_cached_tokens=None,
                ttft_ms=None,
                total_latency_ms=(time.monotonic() - start_monotonic) * 1000.0,
                gateway_overhead_ms=pre_overhead_ms,
                disconnect_aborted=False,
            )
            return JSONResponse(
                status_code=502,
                content=openai_error_payload(
                    f"Upstream request failed: {exc}", "api_connection_error"
                ),
                headers=base_headers,
            )

        if upstream_resp.status_code >= 400:
            try:
                await upstream_resp.aread()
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
                    disconnect_aborted=False,
                )
                return self._normalize_upstream_error(upstream_resp, base_headers)
            finally:
                await upstream_resp.aclose()

        stats = SSEStreamStats()

        async def wrapped_stream() -> AsyncIterator[bytes]:
            try:
                async for chunk in stream_sse_response(
                    upstream_response=upstream_resp,
                    request=request,
                    start_monotonic=start_monotonic,
                    stats=stats,
                ):
                    yield chunk
            finally:
                actual_prompt, actual_completion = compute_actual_tokens(
                    prompt_tokens, stats.usage, stats.accumulated_fragments
                )
                await self._reconcile_tokens(
                    api_key, reserved_active, reserved_tokens, actual_prompt + actual_completion
                )
                total_ms = (time.monotonic() - start_monotonic) * 1000.0
                engine_cached = (
                    stats.usage.prompt_tokens_details.cached_tokens
                    if stats.usage and stats.usage.prompt_tokens_details
                    else None
                )
                self._emit_telemetry(
                    request_uuid=request_uuid,
                    api_key=api_key,
                    session_id=session_id,
                    model=model,
                    upstream_id=upstream.id,
                    status_code=200 if stats.upstream_error is None else 502,
                    stream=True,
                    prompt_tokens=actual_prompt,
                    completion_tokens=actual_completion,
                    engine_cached_tokens=engine_cached,
                    ttft_ms=stats.ttft_ms,
                    total_latency_ms=total_ms,
                    gateway_overhead_ms=pre_overhead_ms,
                    disconnect_aborted=stats.disconnect_aborted,
                )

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
        disconnect_aborted: bool,
    ) -> None:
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
                estimated_cached_tokens=0,
                engine_cached_tokens=engine_cached_tokens,
                ttft_ms=ttft_ms,
                total_latency_ms=total_latency_ms,
                gateway_overhead_ms=gateway_overhead_ms,
                cache_optimized=False,
                disconnect_aborted=disconnect_aborted,
                estimated_cost_usd=cost,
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
