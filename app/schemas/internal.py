"""Internal contracts passed across gateway pipeline stages."""

from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.config import EngineType

CacheStatus = Literal["HIT_ESTIMATED", "PARTIAL_HIT", "MISS", "COLD_SESSION"]
PatternSeverity = Literal["low", "medium", "high"]


class UpstreamTarget(BaseModel):
    """Runtime representation of a candidate upstream worker."""

    id: str
    url: str
    weight: int = 1
    max_inflight: int = 64
    engine_type: EngineType = "mock"
    health_path: str = "/v1/models"


class AuthenticatedKey(BaseModel):
    """Authenticated API key metadata attached to a request."""

    id: UUID
    name: str
    key_prefix: str
    rate_limit_tpm: int
    rate_limit_rpm: int
    burst_tokens: int


class RateLimitResult(BaseModel):
    """Result of an atomic Redis token-bucket reservation or check."""

    allowed: bool
    remaining_tokens: int
    retry_after_sec: int = 0
    reset_epoch: int = 0
    reason: Literal["rpm", "tpm"] | None = None


class DetectedPattern(BaseModel):
    """Cache-busting anti-pattern identified in a prompt."""

    rule_id: str
    severity: PatternSeverity
    location: str
    suggestion: str


class CanonicalizationDiff(BaseModel):
    """Summary of opt-in canonicalization transforms applied to a request."""

    applied: bool = False
    transforms: list[str] = Field(default_factory=list)
    hoisted_lines_count: int = 0
    tools_sorted: bool = False
    whitespace_normalized: bool = False


class CacheAnalysisResult(BaseModel):
    """Output of prompt tokenization, prefix hashing, and turn-over-turn diffing."""

    session_id: str | None = None
    turn_index: int = 0
    cache_status: CacheStatus = "COLD_SESSION"
    prompt_tokens: int = 0
    prefix_hash_256: str | None = None
    prefix_hash_512: str | None = None
    routing_key: str = ""
    block_hashes: list[str] = Field(default_factory=list)
    token_ids: list[int] = Field(default_factory=list)
    divergence_token_offset: int | None = None
    estimated_cached_tokens: int = 0
    wasted_prefill_tokens: int = 0
    detected_patterns: list[DetectedPattern] = Field(default_factory=list)
    canonicalization: CanonicalizationDiff = Field(default_factory=CanonicalizationDiff)


class RequestTelemetry(BaseModel):
    """Completed request telemetry persisted asynchronously to PostgreSQL."""

    request_id: UUID
    api_key_id: UUID
    session_id: str | None = None
    model: str
    upstream_id: str
    status_code: int
    stream: bool
    prompt_tokens: int = 0
    completion_tokens: int = 0
    estimated_cached_tokens: int = 0
    engine_cached_tokens: int | None = None
    ttft_ms: float | None = None
    total_latency_ms: float
    gateway_overhead_ms: float
    cache_optimized: bool = False
    disconnect_aborted: bool = False
    estimated_cost_usd: Decimal = Decimal("0")
    turn_index: int = 0
    prefix_hash_256: str | None = None
    prefix_hash_512: str | None = None
    divergence_token_offset: int | None = None
    wasted_prefill_tokens: int = 0
    detected_patterns: list[DetectedPattern] = Field(default_factory=list)
    canonicalization_applied: list[str] = Field(default_factory=list)
