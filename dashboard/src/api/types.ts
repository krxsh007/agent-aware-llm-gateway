export interface APIKeyCreateRequest {
  name: string;
  rate_limit_tpm: number;
  rate_limit_rpm: number;
  burst_tokens: number;
}

export interface APIKeyCreateResponse {
  id: string;
  name: string;
  key_prefix: string;
  api_key: string;
  rate_limit_tpm: number;
  rate_limit_rpm: number;
  burst_tokens: number;
  is_active: boolean;
  created_at: string;
}

export interface APIKeySummary {
  id: string;
  name: string;
  key_prefix: string;
  rate_limit_tpm: number;
  rate_limit_rpm: number;
  burst_tokens: number;
  is_active: boolean;
  created_at: string;
  revoked_at: string | null;
}

export interface UsageSummaryResponse {
  total_requests: number;
  prompt_tokens: number;
  completion_tokens: number;
  estimated_cached_tokens: number;
  engine_cached_tokens: number;
  estimated_cache_hit_ratio: number;
  engine_cache_hit_ratio: number;
  estimated_cost_usd: string | number;
  estimated_savings_usd: string | number;
  ttft_p50_ms: number | null;
  ttft_p95_ms: number | null;
  ttft_p99_ms: number | null;
}

export type TimeseriesBucket = "minute" | "hour" | "day";

export interface UsageTimeseriesPoint {
  bucket_start: string;
  total_requests: number;
  prompt_tokens: number;
  completion_tokens: number;
  estimated_cached_tokens: number;
  engine_cached_tokens: number;
  cache_hit_ratio: number;
  avg_ttft_ms: number | null;
  p95_ttft_ms: number | null;
  estimated_cost_usd: string | number;
}

export interface UsageTimeseriesResponse {
  bucket: TimeseriesBucket;
  points: UsageTimeseriesPoint[];
}

export interface PatternReportItem {
  rule_id: string;
  occurrences: number;
  total_wasted_prefill_tokens: number;
  severity?: string | null;
  suggestion?: string | null;
}

export interface OptimizationModeStats {
  request_count: number;
  estimated_cache_hit_ratio: number;
  engine_cache_hit_ratio: number;
  mean_ttft_ms: number | null;
  p95_ttft_ms: number | null;
}

export interface OptimizationComparison {
  raw: OptimizationModeStats;
  optimized: OptimizationModeStats;
}

export interface CacheReportsResponse {
  total_analyzed_requests: number;
  estimated_cache_hit_ratio: number;
  engine_cache_hit_ratio: number;
  patterns: PatternReportItem[];
  optimization_comparison: OptimizationComparison;
}

export interface DetectedPattern {
  rule_id: string;
  severity?: string;
  location?: string;
  suggestion?: string;
}

export interface SessionTurnItem {
  request_id: string;
  turn_index: number;
  prompt_tokens: number;
  completion_tokens: number;
  estimated_cached_tokens: number;
  engine_cached_tokens: number | null;
  divergence_token_offset: number | null;
  wasted_prefill_tokens: number;
  ttft_ms: number | null;
  cache_optimized: boolean;
  detected_patterns: DetectedPattern[];
  canonicalization_applied: string[];
  created_at: string;
}

export interface SessionTrajectoryResponse {
  session_id: string;
  turns: SessionTurnItem[];
}

export interface SessionSummaryItem {
  session_id: string;
  turn_count: number;
  latest_prompt_tokens: number;
  total_wasted_prefill_tokens: number;
  estimated_cache_hit_ratio: number;
  has_optimized_turns: boolean;
  has_raw_turns: boolean;
  last_seen_at: string;
}

export interface HealthReadyResponse {
  status: "ready" | "not_ready" | "draining";
  checks?: Record<string, string>;
}
