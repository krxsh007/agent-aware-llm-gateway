import type { SessionTurnItem } from "../api/types";

export interface RuleGuidance {
  title: string;
  severity: "high" | "medium" | "low";
  suggestion: string;
}

export const CACHE_PATTERN_CATALOG: Record<string, RuleGuidance> = {
  LEADING_TIMESTAMP: {
    title: "Leading Timestamp in Prefix",
    severity: "high",
    suggestion:
      "Move timestamps/dates out of the system prompt or prefix into the latest user/tool message or enable X-Cache-Optimize: true.",
  },
  VOLATILE_ID_IN_PREFIX: {
    title: "Volatile ID / UUID in Prefix",
    severity: "high",
    suggestion:
      "Remove UUIDs, trace IDs, or random hex tokens from the static prompt prefix; pass them in HTTP headers or trailing metadata.",
  },
  UNSORTED_TOOL_SCHEMA: {
    title: "Unsorted Tool Schema / Keys",
    severity: "high",
    suggestion:
      "Sort tool definitions by name and recursively sort JSON schema keys, or pass X-Cache-Optimize: true.",
  },
  DYNAMIC_SYSTEM_MUTATION: {
    title: "Dynamic System Prompt Mutation",
    severity: "high",
    suggestion:
      "Keep the system prompt byte-identical across turns; inject per-turn state into the newest message instead.",
  },
  PREFIX_RAG_INJECTION: {
    title: "Prefix RAG Context Injection",
    severity: "high",
    suggestion:
      "Append retrieved RAG context after prior conversation turns instead of inserting it ahead of stable history.",
  },
  MID_HISTORY_MUTATION: {
    title: "Mid-History Message Mutation",
    severity: "medium",
    suggestion:
      "Avoid editing, truncating, or reformatting historical assistant or tool messages in-place; append new turns strictly.",
  },
  CHAT_TEMPLATE_WHITESPACE_DRIFT: {
    title: "Chat Template Whitespace Drift",
    severity: "low",
    suggestion:
      "Strip leading/trailing whitespace and redundant blank lines from static system blocks to preserve token boundaries.",
  },
};

export interface PrefixSegments {
  promptTokens: number;
  cachedTokens: number;
  recomputedTokens: number;
  cachedPct: number;
  recomputedPct: number;
  divergenceOffset: number | null;
  hasBreak: boolean;
}

/**
 * Compute exact cached vs recomputed suffix proportions for PrefixDiffBar.
 * Handles cold Turn 0 (divergenceOffset === null, cached === 0), engine-reported
 * cached tokens, and mid-turn divergence recovery when canonicalization activates.
 */
export function computePrefixSegments(turn: SessionTurnItem): PrefixSegments {
  const promptTokens = Math.max(0, turn.prompt_tokens);
  if (promptTokens === 0) {
    return {
      promptTokens: 0,
      cachedTokens: 0,
      recomputedTokens: 0,
      cachedPct: 0,
      recomputedPct: 0,
      divergenceOffset: turn.divergence_token_offset,
      hasBreak: false,
    };
  }

  const rawCached =
    turn.engine_cached_tokens !== null && turn.engine_cached_tokens !== undefined
      ? Math.max(turn.engine_cached_tokens, turn.estimated_cached_tokens)
      : turn.estimated_cached_tokens;

  const cachedTokens = Math.min(promptTokens, Math.max(0, rawCached));
  const recomputedTokens = Math.max(0, promptTokens - cachedTokens);
  const cachedPct = Number(((cachedTokens / promptTokens) * 100).toFixed(2));
  const recomputedPct = Number((100 - cachedPct).toFixed(2));
  const hasBreak =
    turn.wasted_prefill_tokens > 0 ||
    (turn.divergence_token_offset !== null &&
      turn.turn_index > 0 &&
      cachedTokens < promptTokens * 0.5 &&
      turn.detected_patterns.length > 0);

  return {
    promptTokens,
    cachedTokens,
    recomputedTokens,
    cachedPct,
    recomputedPct,
    divergenceOffset: turn.divergence_token_offset,
    hasBreak,
  };
}

export function formatTokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 10_000) return `${(n / 1_000).toFixed(1)}k`;
  return n.toLocaleString();
}

export function formatUsd(val: string | number): string {
  const num = typeof val === "string" ? Number(val) : val;
  if (!Number.isFinite(num)) return "$0.0000";
  if (num >= 1) return `$${num.toFixed(2)}`;
  return `$${num.toFixed(4)}`;
}

export function formatPercent(ratio: number): string {
  if (!Number.isFinite(ratio)) return "0.0%";
  return `${(ratio * 100).toFixed(1)}%`;
}
