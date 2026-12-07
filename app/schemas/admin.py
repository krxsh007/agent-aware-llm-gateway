"""Admin API request and response DTOs."""

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field


class APIKeyCreateRequest(BaseModel):
    """Request payload for creating a new gateway API key."""

    name: str = Field(min_length=1, max_length=128)
    rate_limit_tpm: int = Field(default=100_000, ge=1)
    rate_limit_rpm: int = Field(default=120, ge=1)
    burst_tokens: int = Field(default=100_000, ge=1)


class APIKeyCreateResponse(BaseModel):
    """Response returning the newly created API key secret once."""

    id: UUID
    name: str
    key_prefix: str
    api_key: str
    rate_limit_tpm: int
    rate_limit_rpm: int
    burst_tokens: int
    is_active: bool
    created_at: datetime


class APIKeySummary(BaseModel):
    """Public metadata for an existing API key."""

    id: UUID
    name: str
    key_prefix: str
    rate_limit_tpm: int
    rate_limit_rpm: int
    burst_tokens: int
    is_active: bool
    created_at: datetime
    revoked_at: datetime | None = None


class UsageSummaryResponse(BaseModel):
    """Aggregated token usage, cache hit ratio, cost savings, and TTFT percentiles."""

    total_requests: int
    prompt_tokens: int
    completion_tokens: int
    estimated_cached_tokens: int
    engine_cached_tokens: int
    estimated_cache_hit_ratio: float
    engine_cache_hit_ratio: float
    estimated_cost_usd: Decimal
    estimated_savings_usd: Decimal
    ttft_p50_ms: float | None = None
    ttft_p95_ms: float | None = None
    ttft_p99_ms: float | None = None


class PatternReportItem(BaseModel):
    """Frequency and prefill cost breakdown for a detected cache-busting pattern."""

    rule_id: str
    occurrences: int
    total_wasted_prefill_tokens: int


class OptimizationModeStats(BaseModel):
    """Cache hit rate and TTFT stats for optimized vs. raw requests."""

    request_count: int
    estimated_cache_hit_ratio: float
    engine_cache_hit_ratio: float
    mean_ttft_ms: float | None = None
    p95_ttft_ms: float | None = None


class OptimizationComparison(BaseModel):
    """Before-vs-after comparison when X-Cache-Optimize is enabled."""

    raw: OptimizationModeStats
    optimized: OptimizationModeStats


class CacheReportsResponse(BaseModel):
    """Aggregated cache diagnostics and pattern breakdown."""

    total_analyzed_requests: int
    estimated_cache_hit_ratio: float
    engine_cache_hit_ratio: float
    patterns: list[PatternReportItem]
    optimization_comparison: OptimizationComparison


class SessionTurnItem(BaseModel):
    """Single turn entry in a session trajectory timeline."""

    request_id: UUID
    turn_index: int
    prompt_tokens: int
    completion_tokens: int
    estimated_cached_tokens: int
    engine_cached_tokens: int | None = None
    divergence_token_offset: int | None = None
    wasted_prefill_tokens: int
    ttft_ms: float | None = None
    cache_optimized: bool
    detected_patterns: list[dict[str, Any]]
    canonicalization_applied: list[str]
    created_at: datetime


class SessionTrajectoryResponse(BaseModel):
    """Turn-over-turn cache diagnostic timeline for a single session."""

    session_id: str
    turns: list[SessionTurnItem]
