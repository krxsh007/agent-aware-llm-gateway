import React, { useEffect, useMemo, useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  ComposedChart,
  Legend,
  Line,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { AlertOctagon, ArrowRight, Flame, Search, Sparkles } from "lucide-react";
import type { GatewayApiClient } from "../api/client";
import { PrefixDiffBar } from "../components/PrefixDiffBar";
import { usePolling } from "../hooks/usePolling";
import {
  CACHE_PATTERN_CATALOG,
  computePrefixSegments,
  formatPercent,
  formatTokens,
} from "../utils/diagnostics";

interface CacheReportsPageProps {
  client: GatewayApiClient;
  pollIntervalMs: number;
  selectedKeyId: string;
}

export const CacheReportsPage: React.FC<CacheReportsPageProps> = ({
  client,
  pollIntervalMs,
  selectedKeyId,
}) => {
  const [selectedSessionId, setSelectedSessionId] = useState<string>("");
  const [manualSessionInput, setManualSessionInput] = useState<string>("");

  const reportsPoll = usePolling(
    (signal) =>
      client.getCacheReports(
        {
          keyId: selectedKeyId || undefined,
        },
        signal
      ),
    [client, selectedKeyId],
    { intervalMs: pollIntervalMs }
  );

  const sessionsPoll = usePolling(
    (signal) =>
      client.listCacheSessions(
        {
          keyId: selectedKeyId || undefined,
          limit: 50,
        },
        signal
      ),
    [client, selectedKeyId],
    { intervalMs: pollIntervalMs }
  );

  // Auto-select the most recent multi-turn session if none selected yet
  useEffect(() => {
    if (!selectedSessionId && sessionsPoll.data && sessionsPoll.data.length > 0) {
      const multiTurn =
        sessionsPoll.data.find((s) => s.turn_count > 1) || sessionsPoll.data[0];
      setSelectedSessionId(multiTurn.session_id);
      setManualSessionInput(multiTurn.session_id);
    }
  }, [sessionsPoll.data, selectedSessionId]);

  const trajectoryPoll = usePolling(
    (signal) =>
      client.getSessionTrajectory(
        selectedSessionId,
        selectedKeyId || undefined,
        signal
      ),
    [client, selectedSessionId, selectedKeyId],
    { intervalMs: pollIntervalMs, enabled: Boolean(selectedSessionId) }
  );

  const report = reportsPoll.data;
  const raw = report?.optimization_comparison.raw;
  const opt = report?.optimization_comparison.optimized;

  const comparisonChartData = useMemo(() => {
    if (!raw || !opt) return [];
    return [
      {
        metric: "Est. Hit %",
        Raw: Number((raw.estimated_cache_hit_ratio * 100).toFixed(1)),
        Optimized: Number((opt.estimated_cache_hit_ratio * 100).toFixed(1)),
      },
      {
        metric: "Engine Hit %",
        Raw: Number((raw.engine_cache_hit_ratio * 100).toFixed(1)),
        Optimized: Number((opt.engine_cache_hit_ratio * 100).toFixed(1)),
      },
    ];
  }, [raw, opt]);

  const ttftChartData = useMemo(() => {
    if (!raw || !opt) return [];
    return [
      {
        metric: "Mean TTFT (ms)",
        Raw: raw.mean_ttft_ms ?? 0,
        Optimized: opt.mean_ttft_ms ?? 0,
      },
      {
        metric: "p95 TTFT (ms)",
        Raw: raw.p95_ttft_ms ?? 0,
        Optimized: opt.p95_ttft_ms ?? 0,
      },
    ];
  }, [raw, opt]);

  const turns = trajectoryPoll.data?.turns ?? [];
  const trajectoryChartData = useMemo(
    () =>
      turns.map((t) => {
        const seg = computePrefixSegments(t);
        return {
          turn: `T${t.turn_index}`,
          cached_tokens: seg.cachedTokens,
          wasted_prefill_tokens: t.wasted_prefill_tokens,
          ttft_ms: t.ttft_ms,
        };
      }),
    [turns]
  );

  const firstBrokenTurn = turns.find((t) => computePrefixSegments(t).hasBreak);
  const firstRecoveredTurn =
    firstBrokenTurn !== undefined
      ? turns.find(
          (t) =>
            t.turn_index > firstBrokenTurn.turn_index &&
            t.cache_optimized &&
            !computePrefixSegments(t).hasBreak
        )
      : turns.find((t) => t.turn_index > 0 && t.cache_optimized);

  const handleManualLookup = (e: React.FormEvent) => {
    e.preventDefault();
    if (manualSessionInput.trim()) {
      setSelectedSessionId(manualSessionInput.trim());
    }
  };

  return (
    <div className="space-y-6">
      <div>
        <h2 className="text-xl font-semibold text-slate-100">
          KV Cache Diagnostics &amp; Trajectory Diff
        </h2>
        <p className="text-sm text-slate-400">
          Identify prompt cache-busters, quantify wasted prefill tokens, and inspect turn-over-turn
          prefix recovery with <code className="font-mono text-cyan-300">X-Cache-Optimize: true</code>.
        </p>
      </div>

      {reportsPoll.error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-950/30 p-4 text-sm text-rose-200">
          Failed to fetch cache reports: {reportsPoll.error.message}
        </div>
      )}

      {/* Before vs After Comparison Panel */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="flex items-center gap-2 text-base font-semibold text-slate-100">
              <Sparkles className="h-4 w-4 text-cyan-400" />
              Raw vs. <code className="font-mono text-cyan-300">X-Cache-Optimize: true</code>
            </h3>
            <p className="text-xs text-slate-400">
              Correlating prefix canonicalization with KV cache hit rate and TTFT reduction
            </p>
          </div>
          {report && (
            <span className="rounded-full border border-slate-700 bg-slate-800 px-3 py-1 text-xs text-slate-300">
              {report.total_analyzed_requests.toLocaleString()} analyzed requests
            </span>
          )}
        </div>

        <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
          {/* Stat Comparison Cards */}
          <div className="space-y-3">
            <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-4">
              <div className="text-xs font-medium uppercase tracking-wider text-slate-400">
                Baseline (Raw)
              </div>
              <div className="mt-2 grid grid-cols-2 gap-3 text-sm">
                <div>
                  <div className="text-xs text-slate-500">Est. Hit %</div>
                  <div className="font-mono text-lg font-semibold text-rose-400">
                    {raw ? formatPercent(raw.estimated_cache_hit_ratio) : "—"}
                  </div>
                </div>
                <div>
                  <div className="text-xs text-slate-500">Mean TTFT</div>
                  <div className="font-mono text-lg font-semibold text-slate-200">
                    {raw?.mean_ttft_ms !== null && raw?.mean_ttft_ms !== undefined
                      ? `${raw.mean_ttft_ms.toFixed(1)} ms`
                      : "—"}
                  </div>
                </div>
                <div className="col-span-2 text-xs text-slate-500">
                  {raw ? `${raw.request_count.toLocaleString()} requests` : ""}
                </div>
              </div>
            </div>

            <div className="rounded-xl border border-cyan-500/30 bg-cyan-950/15 p-4">
              <div className="flex items-center justify-between">
                <span className="text-xs font-medium uppercase tracking-wider text-cyan-300">
                  Canonicalized (Optimized)
                </span>
                {raw && opt && opt.request_count > 0 && raw.request_count > 0 && (
                  <span className="inline-flex items-center gap-1 rounded bg-emerald-500/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-emerald-300">
                    +{((opt.estimated_cache_hit_ratio - raw.estimated_cache_hit_ratio) * 100).toFixed(1)}
                    % hit
                  </span>
                )}
              </div>
              <div className="mt-2 grid grid-cols-2 gap-3 text-sm">
                <div>
                  <div className="text-xs text-slate-400">Est. Hit %</div>
                  <div className="font-mono text-lg font-semibold text-emerald-400">
                    {opt ? formatPercent(opt.estimated_cache_hit_ratio) : "—"}
                  </div>
                </div>
                <div>
                  <div className="text-xs text-slate-400">Mean TTFT</div>
                  <div className="font-mono text-lg font-semibold text-cyan-300">
                    {opt?.mean_ttft_ms !== null && opt?.mean_ttft_ms !== undefined
                      ? `${opt.mean_ttft_ms.toFixed(1)} ms`
                      : "—"}
                  </div>
                </div>
                <div className="col-span-2 text-xs text-slate-400">
                  {opt ? `${opt.request_count.toLocaleString()} requests` : ""}
                </div>
              </div>
            </div>
          </div>

          {/* Hit Rate Bar Chart */}
          <div className="rounded-xl border border-slate-800 bg-slate-950/50 p-3">
            <div className="mb-2 text-xs font-medium text-slate-300">Cache Hit Ratio (%)</div>
            <div className="h-48 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={comparisonChartData}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
                  <XAxis dataKey="metric" stroke="#64748b" fontSize={11} />
                  <YAxis domain={[0, 100]} stroke="#64748b" fontSize={11} unit="%" />
                  <Tooltip
                    contentStyle={{
                      backgroundColor: "#0f172a",
                      borderColor: "#334155",
                      borderRadius: "0.75rem",
                      fontSize: "12px",
                    }}
                  />
                  <Legend wrapperStyle={{ fontSize: "11px" }} />
                  <Bar dataKey="Raw" fill="#f43f5e" radius={[4, 4, 0, 0]} />
                  <Bar dataKey="Optimized" fill="#10b981" radius={[4, 4, 0, 0]} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          </div>

          {/* TTFT Comparison Bar Chart */}
          <div className="rounded-xl border border-slate-800 bg-slate-950/50 p-3">
            <div className="mb-2 text-xs font-medium text-slate-300">TTFT Latency (ms)</div>
            <div className="h-48 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={ttftChartData}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
                  <XAxis dataKey="metric" stroke="#64748b" fontSize={11} />
                  <YAxis stroke="#64748b" fontSize={11} unit=" ms" />
                  <Tooltip
                    contentStyle={{
                      backgroundColor: "#0f172a",
                      borderColor: "#334155",
                      borderRadius: "0.75rem",
                      fontSize: "12px",
                    }}
                  />
                  <Legend wrapperStyle={{ fontSize: "11px" }} />
                  <Bar dataKey="Raw" fill="#fb7185" radius={[4, 4, 0, 0]} />
                  <Bar dataKey="Optimized" fill="#22d3ee" radius={[4, 4, 0, 0]} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          </div>
        </div>
      </div>

      {/* Top Cache-Busting Patterns Ranked by Wasted Prefill Tokens */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
        <div className="mb-4 flex items-center justify-between">
          <div>
            <h3 className="flex items-center gap-2 text-base font-semibold text-slate-100">
              <Flame className="h-4 w-4 text-rose-400" />
              Top Cache-Busting Patterns
            </h3>
            <p className="text-xs text-slate-400">
              Anti-patterns ranked by wasted prefill tokens with actionable remediation
            </p>
          </div>
        </div>

        {!report || report.patterns.length === 0 ? (
          <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-6 text-center text-sm text-slate-400">
            No cache-busting patterns recorded yet.
          </div>
        ) : (
          <div className="space-y-3">
            {report.patterns.map((pat, idx) => {
              const catalog = CACHE_PATTERN_CATALOG[pat.rule_id];
              const severity = pat.severity || catalog?.severity || "medium";
              const suggestion =
                pat.suggestion ||
                catalog?.suggestion ||
                "Enable X-Cache-Optimize: true or stabilize prefix structure.";
              return (
                <div
                  key={pat.rule_id}
                  className="flex flex-col justify-between gap-3 rounded-xl border border-slate-800 bg-slate-950/60 p-4 sm:flex-row sm:items-center"
                >
                  <div className="space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-xs text-slate-500">#{idx + 1}</span>
                      <span className="font-mono text-sm font-semibold text-rose-300">
                        {pat.rule_id}
                      </span>
                      <span
                        className={`rounded-full px-2 py-0.5 text-[11px] font-medium uppercase ${
                          severity === "high"
                            ? "border border-rose-500/30 bg-rose-500/10 text-rose-300"
                            : severity === "low"
                              ? "border border-slate-700 bg-slate-800 text-slate-300"
                              : "border border-amber-500/30 bg-amber-500/10 text-amber-300"
                        }`}
                      >
                        {severity}
                      </span>
                    </div>
                    <p className="text-xs text-slate-300">{suggestion}</p>
                  </div>

                  <div className="flex shrink-0 items-center gap-6 border-t border-slate-800 pt-2 sm:border-t-0 sm:pt-0">
                    <div className="text-right">
                      <div className="text-[11px] uppercase tracking-wider text-slate-500">
                        Occurrences
                      </div>
                      <div className="font-mono text-base font-semibold text-slate-200">
                        {pat.occurrences.toLocaleString()}
                      </div>
                    </div>
                    <div className="text-right">
                      <div className="text-[11px] uppercase tracking-wider text-slate-500">
                        Wasted Prefill
                      </div>
                      <div className="font-mono text-base font-semibold text-amber-400">
                        {formatTokens(pat.total_wasted_prefill_tokens)} tok
                      </div>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* Multi-Turn Session Drill-Down & PrefixDiffBar Timeline */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        {/* Session Selector Rail */}
        <div className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/60 p-4 lg:col-span-4">
          <h3 className="text-sm font-semibold text-slate-100">Multi-Turn Sessions</h3>
          <form onSubmit={handleManualLookup} className="flex gap-2">
            <div className="relative flex-1">
              <Search className="pointer-events-none absolute left-2.5 top-2.5 h-3.5 w-3.5 text-slate-500" />
              <input
                type="text"
                value={manualSessionInput}
                onChange={(e) => setManualSessionInput(e.target.value)}
                placeholder="Enter X-Session-ID..."
                className="w-full rounded-lg border border-slate-700 bg-slate-950 py-1.5 pl-8 pr-2.5 font-mono text-xs text-slate-100 placeholder-slate-500 focus:border-emerald-500 focus:outline-none"
              />
            </div>
            <button
              type="submit"
              className="rounded-lg bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700"
            >
              Inspect
            </button>
          </form>

          <div className="max-h-[480px] space-y-2 overflow-y-auto pr-1">
            {sessionsPoll.loading && !sessionsPoll.data ? (
              <div className="py-6 text-center text-xs text-slate-500">Loading sessions...</div>
            ) : !sessionsPoll.data || sessionsPoll.data.length === 0 ? (
              <div className="py-6 text-center text-xs text-slate-500">
                No sessions with X-Session-ID diagnostics yet.
              </div>
            ) : (
              sessionsPoll.data.map((s) => {
                const active = s.session_id === selectedSessionId;
                return (
                  <button
                    key={s.session_id}
                    type="button"
                    onClick={() => {
                      setSelectedSessionId(s.session_id);
                      setManualSessionInput(s.session_id);
                    }}
                    className={`w-full rounded-xl border p-3 text-left transition ${
                      active
                        ? "border-emerald-500/60 bg-emerald-500/10"
                        : "border-slate-800 bg-slate-950/60 hover:border-slate-700"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate font-mono text-xs font-semibold text-slate-100">
                        {s.session_id}
                      </span>
                      <span className="shrink-0 rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[11px] text-slate-300">
                        {s.turn_count} turns
                      </span>
                    </div>
                    <div className="mt-1.5 flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
                      <span>Hit: {formatPercent(s.estimated_cache_hit_ratio)}</span>
                      <span className="text-amber-400">
                        Wasted: {formatTokens(s.total_wasted_prefill_tokens)}
                      </span>
                    </div>
                    <div className="mt-1.5 flex items-center gap-1.5">
                      {s.has_raw_turns && (
                        <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">
                          Raw
                        </span>
                      )}
                      {s.has_optimized_turns && (
                        <span className="rounded bg-cyan-500/15 px-1.5 py-0.5 text-[10px] text-cyan-300">
                          Optimized
                        </span>
                      )}
                    </div>
                  </button>
                );
              })
            )}
          </div>
        </div>

        {/* Turn-by-Turn Diff Timeline */}
        <div className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/60 p-4 lg:col-span-8">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-sm font-semibold text-slate-100">
                Turn-by-Turn Prefix Timeline
                {selectedSessionId && (
                  <span className="ml-2 font-mono text-xs text-emerald-300">
                    ({selectedSessionId})
                  </span>
                )}
              </h3>
              <p className="text-xs text-slate-400">
                Green = cached prefix blocks · Red = divergence &amp; recomputed suffix
              </p>
            </div>
          </div>

          {!selectedSessionId ? (
            <div className="flex h-48 items-center justify-center text-sm text-slate-500">
              Select a session on the left or enter an X-Session-ID to inspect prefix diffs.
            </div>
          ) : trajectoryPoll.loading && !trajectoryPoll.data ? (
            <div className="flex h-48 items-center justify-center text-sm text-slate-400">
              Loading session trajectory...
            </div>
          ) : trajectoryPoll.error ? (
            <div className="rounded-lg border border-rose-500/40 bg-rose-950/30 p-4 text-sm text-rose-200">
              {trajectoryPoll.error.message}
            </div>
          ) : turns.length === 0 ? (
            <div className="flex h-48 items-center justify-center text-sm text-slate-500">
              No diagnostic turns found for session &ldquo;{selectedSessionId}&rdquo;.
            </div>
          ) : (
            <>
              {/* Break vs Recovery Callout */}
              {(firstBrokenTurn || firstRecoveredTurn) && (
                <div className="flex flex-wrap items-center gap-3 rounded-xl border border-slate-800 bg-slate-950/70 p-3 text-xs">
                  {firstBrokenTurn && (
                    <span className="inline-flex items-center gap-1.5 text-rose-300">
                      <AlertOctagon className="h-4 w-4" />
                      Prefix broke at <strong>Turn {firstBrokenTurn.turn_index}</strong> (offset{" "}
                      <code className="font-mono">
                        {firstBrokenTurn.divergence_token_offset ?? 0}
                      </code>
                      , {formatTokens(firstBrokenTurn.wasted_prefill_tokens)} wasted)
                    </span>
                  )}
                  {firstBrokenTurn && firstRecoveredTurn && (
                    <ArrowRight className="h-3.5 w-3.5 text-slate-500" />
                  )}
                  {firstRecoveredTurn && (
                    <span className="inline-flex items-center gap-1.5 text-emerald-300">
                      <Sparkles className="h-4 w-4" />
                      Recovered at <strong>Turn {firstRecoveredTurn.turn_index}</strong> (
                      {formatPercent(
                        firstRecoveredTurn.prompt_tokens > 0
                          ? computePrefixSegments(firstRecoveredTurn).cachedTokens /
                              firstRecoveredTurn.prompt_tokens
                          : 0
                      )}{" "}
                      cached)
                    </span>
                  )}
                </div>
              )}

              {/* Trajectory Chart */}
              {trajectoryChartData.length > 1 && (
                <div className="h-48 w-full rounded-xl border border-slate-800 bg-slate-950/50 p-3">
                  <ResponsiveContainer width="100%" height="100%">
                    <ComposedChart data={trajectoryChartData}>
                      <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
                      <XAxis dataKey="turn" stroke="#64748b" fontSize={11} />
                      <YAxis yAxisId="tok" stroke="#64748b" fontSize={11} />
                      <YAxis yAxisId="ms" orientation="right" stroke="#64748b" fontSize={11} unit=" ms" />
                      <Tooltip
                        contentStyle={{
                          backgroundColor: "#0f172a",
                          borderColor: "#334155",
                          borderRadius: "0.75rem",
                          fontSize: "12px",
                        }}
                      />
                      <Legend wrapperStyle={{ fontSize: "11px" }} />
                      <Bar
                        yAxisId="tok"
                        dataKey="cached_tokens"
                        name="Cached Tokens"
                        fill="#10b981"
                        radius={[3, 3, 0, 0]}
                      />
                      <Bar
                        yAxisId="tok"
                        dataKey="wasted_prefill_tokens"
                        name="Wasted Prefill"
                        fill="#f43f5e"
                        radius={[3, 3, 0, 0]}
                      />
                      <Line
                        yAxisId="ms"
                        type="monotone"
                        dataKey="ttft_ms"
                        name="TTFT (ms)"
                        stroke="#22d3ee"
                        strokeWidth={2}
                      />
                    </ComposedChart>
                  </ResponsiveContainer>
                </div>
              )}

              {/* PrefixDiffBar List */}
              <div className="space-y-3">
                {turns.map((turn) => (
                  <PrefixDiffBar key={turn.request_id} turn={turn} />
                ))}
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
};
