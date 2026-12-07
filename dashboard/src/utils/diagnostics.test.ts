import { describe, expect, it } from "vitest";
import type { SessionTurnItem } from "../api/types";
import { computePrefixSegments } from "./diagnostics";

function makeTurn(overrides: Partial<SessionTurnItem>): SessionTurnItem {
  return {
    request_id: "req-1",
    turn_index: 1,
    prompt_tokens: 1000,
    completion_tokens: 100,
    estimated_cached_tokens: 0,
    engine_cached_tokens: null,
    divergence_token_offset: null,
    wasted_prefill_tokens: 0,
    ttft_ms: 45,
    cache_optimized: false,
    detected_patterns: [],
    canonicalization_applied: [],
    created_at: "2026-12-07T12:00:00Z",
    ...overrides,
  };
}

describe("computePrefixSegments", () => {
  it("handles zero prompt tokens safely without NaN", () => {
    const seg = computePrefixSegments(makeTurn({ prompt_tokens: 0, turn_index: 0 }));
    expect(seg.cachedPct).toBe(0);
    expect(seg.recomputedPct).toBe(0);
    expect(seg.hasBreak).toBe(false);
  });

  it("flags broken prefix when raw turn wastes prefill tokens", () => {
    const seg = computePrefixSegments(
      makeTurn({
        turn_index: 2,
        prompt_tokens: 1000,
        estimated_cached_tokens: 120,
        divergence_token_offset: 120,
        wasted_prefill_tokens: 880,
        detected_patterns: [{ rule_id: "LEADING_TIMESTAMP" }],
      })
    );
    expect(seg.cachedPct).toBe(12);
    expect(seg.recomputedPct).toBe(88);
    expect(seg.hasBreak).toBe(true);
    expect(seg.divergenceOffset).toBe(120);
  });

  it("uses engine cached tokens when higher and marks recovery under optimization", () => {
    const seg = computePrefixSegments(
      makeTurn({
        turn_index: 3,
        prompt_tokens: 1000,
        estimated_cached_tokens: 800,
        engine_cached_tokens: 920,
        divergence_token_offset: 920,
        wasted_prefill_tokens: 0,
        cache_optimized: true,
        canonicalization_applied: ["sort_tools", "hoist_volatile_lines"],
      })
    );
    expect(seg.cachedTokens).toBe(920);
    expect(seg.cachedPct).toBe(92);
    expect(seg.recomputedPct).toBe(8);
    expect(seg.hasBreak).toBe(false);
  });
});
