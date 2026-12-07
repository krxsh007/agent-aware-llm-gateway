import React, { useMemo, useState } from "react";
import {
  Area,
  AreaChart,
  Bar,
  CartesianGrid,
  ComposedChart,
  Legend,
  Line,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { Activity, Coins, Cpu, Gauge, Layers } from "lucide-react";
import type { GatewayApiClient } from "../api/client";
import type { TimeseriesBucket } from "../api/types";
import { usePolling } from "../hooks/usePolling";
import { formatPercent, formatTokens, formatUsd } from "../utils/diagnostics";

interface UsagePageProps {
  client: GatewayApiClient;
  pollIntervalMs: number;
  selectedKeyId: string;
}

type RangePreset = "1h" | "6h" | "24h" | "7d" | "all";

const RANGE_MS: Record<Exclude<RangePreset, "all">, number> = {
  "1h": 3600_000,
  "6h": 6 * 3600_000,
  "24h": 24 * 3600_000,
  "7d": 7 * 24 * 3600_000,
};

function formatBucketLabel(iso: string, bucket: TimeseriesBucket): string {
  const d = new Date(iso);
  if (bucket === "day") {
    return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
  }
  return d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
}

export const UsagePage: React.FC<UsagePageProps> = ({
  client,
  pollIntervalMs,
  selectedKeyId,
}) => {
  const [range, setRange] = useState<RangePreset>("24h");
  const [bucket, setBucket] = useState<TimeseriesBucket>("hour");

  const fromIso = useMemo(() => {
    if (range === "all") return undefined;
    return new Date(Date.now() - RANGE_MS[range]).toISOString();
  }, [range]);

  const summaryPoll = usePolling(
    (signal) =>
      client.getUsage(
        {
          keyId: selectedKeyId || undefined,
          from: fromIso,
        },
        signal
      ),
    [client, selectedKeyId, fromIso],
    { intervalMs: pollIntervalMs }
  );

  const seriesPoll = usePolling(
    (signal) =>
      client.getUsageTimeseries(
        {
          bucket,
          keyId: selectedKeyId || undefined,
          from: fromIso,
        },
        signal
      ),
    [client, bucket, selectedKeyId, fromIso],
    { intervalMs: pollIntervalMs }
  );

  const summary = summaryPoll.data;
  const chartData = useMemo(
    () =>
      (seriesPoll.data?.points ?? []).map((p) => ({
        label: formatBucketLabel(p.bucket_start, bucket),
        requests: p.total_requests,
        prompt_tokens: p.prompt_tokens,
        cached_tokens:
          p.engine_cached_tokens > 0 ? p.engine_cached_tokens : p.estimated_cached_tokens,
        completion_tokens: p.completion_tokens,
        hit_pct: Number((p.cache_hit_ratio * 100).toFixed(1)),
        avg_ttft_ms: p.avg_ttft_ms,
        p95_ttft_ms: p.p95_ttft_ms,
      })),
    [seriesPoll.data, bucket]
  );

  const totalTokens = summary ? summary.prompt_tokens + summary.completion_tokens : 0;
  const activeHitRatio = summary
    ? summary.engine_cached_tokens > 0
      ? summary.engine_cache_hit_ratio
      : summary.estimated_cache_hit_ratio
    : 0;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h2 className="text-xl font-semibold text-slate-100">Usage &amp; TTFT Telemetry</h2>
          <p className="text-sm text-slate-400">
            Live request throughput, KV cache savings, and streaming time-to-first-token percentiles.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex rounded-lg border border-slate-800 bg-slate-900 p-0.5 text-xs">
            {(["1h", "6h", "24h", "7d", "all"] as RangePreset[]).map((r) => (
              <button
                key={r}
                type="button"
                onClick={() => setRange(r)}
                className={`rounded-md px-2.5 py-1 font-medium uppercase transition ${
                  range === r
                    ? "bg-slate-800 text-emerald-300"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                {r}
              </button>
            ))}
          </div>

          <select
            value={bucket}
            onChange={(e) => setBucket(e.target.value as TimeseriesBucket)}
            aria-label="Time-series bucket"
            className="rounded-lg border border-slate-800 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-200 focus:border-emerald-500 focus:outline-none"
          >
            <option value="minute">1m buckets</option>
            <option value="hour">1h buckets</option>
            <option value="day">1d buckets</option>
          </select>
        </div>
      </div>

      {(summaryPoll.error || seriesPoll.error) && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-950/30 p-4 text-sm text-rose-200">
          Failed to fetch usage telemetry:{" "}
          {(summaryPoll.error || seriesPoll.error)?.message}
        </div>
      )}

      {/* KPI Cards */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-5">
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="flex items-center justify-between text-xs font-medium uppercase tracking-wider text-slate-400">
            <span>Total Requests</span>
            <Activity className="h-4 w-4 text-cyan-400" />
          </div>
          <div className="mt-2 text-2xl font-semibold text-slate-100">
            {summary ? summary.total_requests.toLocaleString() : "—"}
          </div>
          <div className="mt-1 text-xs text-slate-400">
            Completed &amp; aborted streams
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="flex items-center justify-between text-xs font-medium uppercase tracking-wider text-slate-400">
            <span>Total Tokens</span>
            <Layers className="h-4 w-4 text-indigo-400" />
          </div>
          <div className="mt-2 text-2xl font-semibold text-slate-100">
            {summary ? formatTokens(totalTokens) : "—"}
          </div>
          <div className="mt-1 text-xs text-slate-400">
            {summary
              ? `${formatTokens(summary.prompt_tokens)} in · ${formatTokens(summary.completion_tokens)} out`
              : "Prompt + completion"}
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="flex items-center justify-between text-xs font-medium uppercase tracking-wider text-slate-400">
            <span>Cache Hit %</span>
            <Cpu className="h-4 w-4 text-emerald-400" />
          </div>
          <div className="mt-2 text-2xl font-semibold text-emerald-400">
            {summary ? formatPercent(activeHitRatio) : "—"}
          </div>
          <div className="mt-1 text-xs text-slate-400">
            {summary
              ? `Est ${formatPercent(summary.estimated_cache_hit_ratio)} · Eng ${formatPercent(summary.engine_cache_hit_ratio)}`
              : "Estimated vs engine"}
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="flex items-center justify-between text-xs font-medium uppercase tracking-wider text-slate-400">
            <span>Est. Cost Savings</span>
            <Coins className="h-4 w-4 text-amber-400" />
          </div>
          <div className="mt-2 text-2xl font-semibold text-amber-300">
            {summary ? formatUsd(summary.estimated_savings_usd) : "—"}
          </div>
          <div className="mt-1 text-xs text-slate-400">
            {summary ? `Net spend: ${formatUsd(summary.estimated_cost_usd)}` : "Modeled prefix discount"}
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="flex items-center justify-between text-xs font-medium uppercase tracking-wider text-slate-400">
            <span>p50 / p99 TTFT</span>
            <Gauge className="h-4 w-4 text-rose-400" />
          </div>
          <div className="mt-2 text-2xl font-semibold text-slate-100">
            {summary?.ttft_p50_ms !== null && summary?.ttft_p50_ms !== undefined
              ? `${summary.ttft_p50_ms.toFixed(0)} / ${(summary.ttft_p99_ms ?? 0).toFixed(0)} ms`
              : "—"}
          </div>
          <div className="mt-1 text-xs text-slate-400">
            {summary?.ttft_p95_ms !== null && summary?.ttft_p95_ms !== undefined
              ? `p95: ${summary.ttft_p95_ms.toFixed(1)} ms`
              : "Awaiting streaming samples"}
          </div>
        </div>
      </div>

      {/* Time-Series Charts */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
          <div className="mb-4 flex items-center justify-between">
            <div>
              <h3 className="text-sm font-semibold text-slate-100">
                Token Throughput &amp; Cached Prefill
              </h3>
              <p className="text-xs text-slate-400">
                Prompt tokens vs. prefix-cached tokens and completions
              </p>
            </div>
          </div>

          {chartData.length === 0 ? (
            <div className="flex h-64 items-center justify-center text-sm text-slate-500">
              No request telemetry in the selected window yet.
            </div>
          ) : (
            <div className="h-64 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <AreaChart data={chartData} margin={{ top: 8, right: 12, left: 0, bottom: 0 }}>
                  <defs>
                    <linearGradient id="promptGrad" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="5%" stopColor="#6366f1" stopOpacity={0.35} />
                      <stop offset="95%" stopColor="#6366f1" stopOpacity={0.0} />
                    </linearGradient>
                    <linearGradient id="cachedGrad" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="5%" stopColor="#10b981" stopOpacity={0.45} />
                      <stop offset="95%" stopColor="#10b981" stopOpacity={0.05} />
                    </linearGradient>
                  </defs>
                  <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
                  <XAxis dataKey="label" stroke="#64748b" fontSize={11} />
                  <YAxis stroke="#64748b" fontSize={11} />
                  <Tooltip
                    contentStyle={{
                      backgroundColor: "#0f172a",
                      borderColor: "#334155",
                      borderRadius: "0.75rem",
                      fontSize: "12px",
                    }}
                  />
                  <Legend wrapperStyle={{ fontSize: "12px" }} />
                  <Area
                    type="monotone"
                    dataKey="prompt_tokens"
                    name="Prompt Tokens"
                    stroke="#818cf8"
                    fill="url(#promptGrad)"
                    strokeWidth={2}
                  />
                  <Area
                    type="monotone"
                    dataKey="cached_tokens"
                    name="Cached Tokens"
                    stroke="#10b981"
                    fill="url(#cachedGrad)"
                    strokeWidth={2}
                  />
                  <Area
                    type="monotone"
                    dataKey="completion_tokens"
                    name="Completion Tokens"
                    stroke="#38bdf8"
                    fillOpacity={0}
                    strokeWidth={1.5}
                  />
                </AreaChart>
              </ResponsiveContainer>
            </div>
          )}
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
          <div className="mb-4 flex items-center justify-between">
            <div>
              <h3 className="text-sm font-semibold text-slate-100">
                TTFT Latency &amp; Request Volume
              </h3>
              <p className="text-xs text-slate-400">
                Mean &amp; p95 TTFT (ms) overlaid against request count per bucket
              </p>
            </div>
          </div>

          {chartData.length === 0 ? (
            <div className="flex h-64 items-center justify-center text-sm text-slate-500">
              No TTFT samples in the selected window yet.
            </div>
          ) : (
            <div className="h-64 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <ComposedChart data={chartData} margin={{ top: 8, right: 12, left: 0, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
                  <XAxis dataKey="label" stroke="#64748b" fontSize={11} />
                  <YAxis yAxisId="left" stroke="#64748b" fontSize={11} unit=" ms" />
                  <YAxis yAxisId="right" orientation="right" stroke="#64748b" fontSize={11} />
                  <Tooltip
                    contentStyle={{
                      backgroundColor: "#0f172a",
                      borderColor: "#334155",
                      borderRadius: "0.75rem",
                      fontSize: "12px",
                    }}
                  />
                  <Legend wrapperStyle={{ fontSize: "12px" }} />
                  <Bar
                    yAxisId="right"
                    dataKey="requests"
                    name="Requests"
                    fill="#334155"
                    radius={[4, 4, 0, 0]}
                  />
                  <Line
                    yAxisId="left"
                    type="monotone"
                    dataKey="avg_ttft_ms"
                    name="Mean TTFT (ms)"
                    stroke="#22d3ee"
                    strokeWidth={2}
                    dot={false}
                  />
                  <Line
                    yAxisId="left"
                    type="monotone"
                    dataKey="p95_ttft_ms"
                    name="p95 TTFT (ms)"
                    stroke="#f43f5e"
                    strokeWidth={2}
                    dot={false}
                  />
                </ComposedChart>
              </ResponsiveContainer>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
