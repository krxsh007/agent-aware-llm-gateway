"""End-to-end proxy orchestration for /v1/chat/completions and /v1/models."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from app.config import Settings, UpstreamConfig
from app.proxy.http_client import UpstreamHTTPPool
from app.proxy.sse import SSEStreamStats, stream_sse_response
from app.schemas.openai import ChatCompletionRequest, UsageInfo, openai_error_payload


class ProxyService:
    """Coordinates upstream selection, forwarding, streaming, and telemetry hooks."""

    def __init__(self, settings: Settings, http_pool: UpstreamHTTPPool) -> None:
        self._settings = settings
        self._http_pool = http_pool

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
    ) -> Response:
        """Proxy POST /v1/chat/completions in streaming or non-streaming mode."""
        request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        start_monotonic = time.monotonic()
        upstream = self.select_upstream()

        payload = body.model_dump(exclude_none=True)
        if body.stream:
            stream_opts = dict(payload.get("stream_options") or {})
            stream_opts.setdefault("include_usage", True)
            payload["stream_options"] = stream_opts

        forward_headers = self._build_forward_headers(request, request_id)
        target_url = f"{upstream.url.rstrip('/')}/v1/chat/completions"
        base_headers = {
            "X-Request-ID": request_id,
            "X-Upstream-ID": upstream.id,
        }

        if not body.stream:
            return await self._handle_non_streaming(
                target_url=target_url,
                payload=payload,
                forward_headers=forward_headers,
                base_headers=base_headers,
            )

        return await self._handle_streaming(
            request=request,
            target_url=target_url,
            payload=payload,
            forward_headers=forward_headers,
            base_headers=base_headers,
            start_monotonic=start_monotonic,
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

    async def _handle_non_streaming(
        self,
        target_url: str,
        payload: dict[str, Any],
        forward_headers: dict[str, str],
        base_headers: dict[str, str],
    ) -> Response:
        client = self._http_pool.client
        try:
            upstream_resp = await client.post(target_url, json=payload, headers=forward_headers)
        except httpx.HTTPError as exc:
            return JSONResponse(
                status_code=502,
                content=openai_error_payload(
                    f"Upstream request failed: {exc}", "api_connection_error"
                ),
                headers=base_headers,
            )

        if upstream_resp.status_code >= 400:
            return self._normalize_upstream_error(upstream_resp, base_headers)

        return Response(
            content=upstream_resp.content,
            status_code=upstream_resp.status_code,
            media_type="application/json",
            headers=base_headers,
        )

    async def _handle_streaming(
        self,
        request: Request,
        target_url: str,
        payload: dict[str, Any],
        forward_headers: dict[str, str],
        base_headers: dict[str, str],
        start_monotonic: float,
    ) -> Response:
        client = self._http_pool.client
        req = client.build_request("POST", target_url, json=payload, headers=forward_headers)
        try:
            upstream_resp = await client.send(req, stream=True)
        except httpx.HTTPError as exc:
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
                return self._normalize_upstream_error(upstream_resp, base_headers)
            finally:
                await upstream_resp.aclose()

        stats = SSEStreamStats()

        async def wrapped_stream() -> AsyncIterator[bytes]:
            async for chunk in stream_sse_response(
                upstream_response=upstream_resp,
                request=request,
                start_monotonic=start_monotonic,
                stats=stats,
            ):
                yield chunk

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
