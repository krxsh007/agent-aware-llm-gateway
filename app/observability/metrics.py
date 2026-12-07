"""Prometheus metrics definitions matching Section 6 (T6.2)."""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

gateway_requests_total = Counter(
    "gateway_requests_total",
    "Total requests handled by the gateway",
    ["model", "upstream_id", "status_code", "stream"],
)

gateway_tokens_total = Counter(
    "gateway_tokens_total",
    "Total tokens processed by type",
    ["model", "type"],
)

gateway_ttft_seconds = Histogram(
    "gateway_ttft_seconds",
    "Time to first token in seconds",
    ["model", "upstream_id", "cache_optimized"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)

gateway_overhead_seconds = Histogram(
    "gateway_overhead_seconds",
    "Gateway added processing overhead in seconds",
    ["stream"],
    buckets=(0.0005, 0.001, 0.0025, 0.005, 0.01, 0.02, 0.05, 0.1),
)

gateway_cache_patterns_total = Counter(
    "gateway_cache_patterns_total",
    "Detected cache-busting anti-patterns",
    ["pattern_id"],
)

gateway_wasted_prefill_tokens_total = Counter(
    "gateway_wasted_prefill_tokens_total",
    "Estimated wasted prefill tokens attributed to cache-busting patterns",
    ["pattern_id"],
)

gateway_ratelimit_rejections_total = Counter(
    "gateway_ratelimit_rejections_total",
    "Rate limit rejections by quota reason",
    ["reason"],
)

gateway_upstream_circuit_state = Gauge(
    "gateway_upstream_circuit_state",
    "Circuit breaker state per upstream (0=closed, 1=open, 2=half_open)",
    ["upstream_id"],
)

gateway_inflight_streams = Gauge(
    "gateway_inflight_streams",
    "Active in-flight requests/streams per upstream",
    ["upstream_id"],
)

gateway_client_disconnects_total = Counter(
    "gateway_client_disconnects_total",
    "Client disconnects aborted cleanly upstream",
    ["upstream_id"],
)

gateway_log_batch_dropped_total = Counter(
    "gateway_log_batch_dropped_total",
    "Telemetry records dropped due to queue saturation or persistent DB failure",
)
