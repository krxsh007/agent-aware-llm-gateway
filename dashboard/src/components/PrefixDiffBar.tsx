import React from "react";
import { AlertTriangle, CheckCircle2, Sparkles, Zap } from "lucide-react";
import type { SessionTurnItem } from "../api/types";
import { CACHE_PATTERN_CATALOG, computePrefixSegments, formatTokens } from "../utils/diagnostics";

interface PrefixDiffBarProps {
  turn: SessionTurnItem;
}

export const PrefixDiffBar: React.FC<PrefixDiffBarProps> = ({ turn }) => {
  const seg = computePrefixSegments(turn);
  const isCold = turn.turn_index === 0 && seg.cachedTokens === 0;

  return (
    <div
      className={`rounded-xl border p-4 transition-colors ${
        seg.hasBreak
          ? "border-rose-500/40 bg-rose-950/15"
          : turn.cache_optimized
            ? "border-emerald-500/30 bg-slate-900/70"
            : "border-slate-800 bg-slate-900/60"
      }`}
    >
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="inline-flex items-center rounded-md bg-slate-800 px-2 py-0.5 font-mono text-xs font-semibold text-slate-200">
            Turn {turn.turn_index}
          </span>

          {turn.cache_optimized ? (
            <span className="inline-flex items-center gap-1 rounded-full border border-cyan-500/30 bg-cyan-500/10 px-2.5 py-0.5 text-xs font-medium text-cyan-300">
              <Sparkles className="h-3 w-3" />
              X-Cache-Optimize: true
            </span>
          ) : (
            <span className="inline-flex items-center rounded-full border border-slate-700 bg-slate-800/80 px-2.5 py-0.5 text-xs font-medium text-slate-300">
              Raw
            </span>
          )}

          {isCold ? (
            <span className="inline-flex items-center rounded-full border border-slate-700 bg-slate-800/60 px-2.5 py-0.5 text-xs text-slate-400">
              Cold Start (Initial Prefill)
            </span>
          ) : seg.hasBreak ? (
            <span className="inline-flex items-center gap-1 rounded-full border border-rose-500/40 bg-rose-500/15 px-2.5 py-0.5 text-xs font-medium text-rose-300">
              <AlertTriangle className="h-3 w-3" />
              Prefix Broke @ tok {seg.divergenceOffset ?? 0}
            </span>
          ) : (
            <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-0.5 text-xs font-medium text-emerald-300">
              <CheckCircle2 className="h-3 w-3" />
              Prefix Preserved ({seg.cachedPct.toFixed(1)}%)
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-4 text-xs text-slate-400">
          <span>
            Prompt: <strong className="font-mono text-slate-200">{formatTokens(seg.promptTokens)}</strong> tok
          </span>
          <span>
            Cached: <strong className="font-mono text-emerald-400">{formatTokens(seg.cachedTokens)}</strong>
          </span>
          <span>
            Recomputed:{" "}
            <strong className="font-mono text-rose-400">{formatTokens(seg.recomputedTokens)}</strong>
          </span>
          {turn.wasted_prefill_tokens > 0 && (
            <span>
              Wasted:{" "}
              <strong className="font-mono text-amber-400">
                {formatTokens(turn.wasted_prefill_tokens)}
              </strong>
            </span>
          )}
          {turn.ttft_ms !== null && (
            <span className="inline-flex items-center gap-1">
              <Zap className="h-3 w-3 text-amber-400" />
              TTFT: <strong className="font-mono text-slate-200">{turn.ttft_ms.toFixed(1)} ms</strong>
            </span>
          )}
        </div>
      </div>

      {/* Prefix vs Divergence Visual Bar */}
      <div className="relative">
        <div
          className="flex h-6 w-full overflow-hidden rounded-lg border border-slate-800 bg-slate-950"
          role="img"
          aria-label={`Turn ${turn.turn_index}: ${seg.cachedPct}% cached prefix, ${seg.recomputedPct}% recomputed suffix`}
        >
          {seg.cachedPct > 0 && (
            <div
              style={{ width: `${seg.cachedPct}%` }}
              className="flex items-center justify-center bg-emerald-500/80 text-[11px] font-semibold text-slate-950 transition-all"
              title={`Cached Prefix: ${seg.cachedTokens} tokens (${seg.cachedPct}%)`}
            >
              {seg.cachedPct >= 14 ? `${seg.cachedPct.toFixed(0)}% cached` : ""}
            </div>
          )}
          {seg.recomputedPct > 0 && (
            <div
              style={{ width: `${seg.recomputedPct}%` }}
              className={`flex items-center justify-center text-[11px] font-semibold transition-all ${
                isCold
                  ? "bg-slate-700/70 text-slate-200"
                  : "bg-rose-500/80 text-white"
              }`}
              title={`Recomputed Suffix: ${seg.recomputedTokens} tokens (${seg.recomputedPct}%)`}
            >
              {seg.recomputedPct >= 14
                ? isCold
                  ? "initial prefill"
                  : `${seg.recomputedPct.toFixed(0)}% recomputed`
                : ""}
            </div>
          )}
        </div>

        {/* Divergence Offset Marker */}
        {seg.divergenceOffset !== null && seg.promptTokens > 0 && (
          <div className="mt-1.5 flex items-center justify-between text-[11px] text-slate-400">
            <span className="font-mono">tok 0</span>
            <span className="font-mono text-amber-300">
              ▲ Divergence offset: token {seg.divergenceOffset.toLocaleString()} /{" "}
              {seg.promptTokens.toLocaleString()}
            </span>
            <span className="font-mono">tok {seg.promptTokens.toLocaleString()}</span>
          </div>
        )}
      </div>

      {/* Applied Canonicalization & Detected Anti-Patterns */}
      {(turn.canonicalization_applied.length > 0 || turn.detected_patterns.length > 0) && (
        <div className="mt-3 flex flex-col gap-2 border-t border-slate-800/80 pt-3">
          {turn.canonicalization_applied.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5 text-xs">
              <span className="text-slate-400">Canonicalized:</span>
              {turn.canonicalization_applied.map((op) => (
                <span
                  key={op}
                  className="rounded border border-cyan-500/30 bg-cyan-500/10 px-2 py-0.5 font-mono text-[11px] text-cyan-300"
                >
                  {op}
                </span>
              ))}
            </div>
          )}

          {turn.detected_patterns.length > 0 && (
            <div className="space-y-1.5">
              {turn.detected_patterns.map((pat, idx) => {
                const catalog = CACHE_PATTERN_CATALOG[pat.rule_id];
                const suggestion = pat.suggestion || catalog?.suggestion;
                return (
                  <div
                    key={`${pat.rule_id}-${idx}`}
                    className="flex flex-wrap items-start justify-between gap-2 rounded-lg border border-rose-500/20 bg-rose-500/5 px-3 py-2 text-xs"
                  >
                    <div className="space-y-0.5">
                      <div className="flex items-center gap-2">
                        <span className="font-mono font-semibold text-rose-300">
                          {pat.rule_id}
                        </span>
                        {pat.location && (
                          <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[11px] text-slate-300">
                            {pat.location}
                          </span>
                        )}
                      </div>
                      {suggestion && <p className="text-slate-300">{suggestion}</p>}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}
    </div>
  );
};
