import React, { useMemo, useState } from "react";
import {
  Activity,
  Cpu,
  KeyRound,
  Lock,
  LogOut,
  RefreshCw,
  Server,
} from "lucide-react";
import {
  ApiError,
  clearAdminSession,
  GatewayApiClient,
  getSessionAdminKey,
  getSessionBaseUrl,
  setSessionAdminKey,
  setSessionBaseUrl,
} from "./api/client";
import { usePolling } from "./hooks/usePolling";
import { CacheReportsPage } from "./pages/CacheReportsPage";
import { KeysPage } from "./pages/KeysPage";
import { UsagePage } from "./pages/UsagePage";

type TabId = "usage" | "cache" | "keys";

export const App: React.FC = () => {
  const [adminKey, setAdminKey] = useState<string>(() => getSessionAdminKey());
  const [baseUrl, setBaseUrl] = useState<string>(() => getSessionBaseUrl());
  const [activeTab, setActiveTab] = useState<TabId>("usage");
  const [pollIntervalMs, setPollIntervalMs] = useState<number>(5000);
  const [selectedKeyId, setSelectedKeyId] = useState<string>("");

  // Login form state
  const [inputBaseUrl, setInputBaseUrl] = useState<string>(baseUrl);
  const [inputAdminKey, setInputAdminKey] = useState<string>("");
  const [authError, setAuthError] = useState<string | null>(null);
  const [connecting, setConnecting] = useState<boolean>(false);

  const client = useMemo(
    () => (adminKey ? new GatewayApiClient(baseUrl, adminKey) : null),
    [baseUrl, adminKey]
  );

  const healthPoll = usePolling(
    (signal) =>
      client
        ? client.getHealthReady(signal)
        : Promise.resolve({ status: "not_ready" as const }),
    [client],
    { intervalMs: pollIntervalMs || 15000, enabled: Boolean(client) }
  );

  const keysPoll = usePolling(
    (signal) => (client ? client.listKeys(signal) : Promise.resolve([])),
    [client],
    { intervalMs: pollIntervalMs, enabled: Boolean(client) }
  );

  const handleConnect = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleanedUrl = inputBaseUrl.trim().replace(/\/+$/, "");
    const cleanedKey = inputAdminKey.trim();
    if (!cleanedUrl || !cleanedKey) {
      setAuthError("Both Gateway URL and X-Admin-Key are required.");
      return;
    }

    setConnecting(true);
    setAuthError(null);
    try {
      const testClient = new GatewayApiClient(cleanedUrl, cleanedKey);
      await testClient.listKeys();
      setSessionBaseUrl(cleanedUrl);
      setSessionAdminKey(cleanedKey);
      setBaseUrl(cleanedUrl);
      setAdminKey(cleanedKey);
      setInputAdminKey("");
    } catch (err) {
      if (err instanceof ApiError) {
        setAuthError(`Authentication failed (${err.status}): ${err.message}`);
      } else {
        setAuthError(
          err instanceof Error
            ? `Unable to reach gateway at ${cleanedUrl}: ${err.message}`
            : "Connection failed."
        );
      }
    } finally {
      setConnecting(false);
    }
  };

  const handleDisconnect = () => {
    clearAdminSession();
    setAdminKey("");
    setSelectedKeyId("");
  };

  if (!client) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-950 p-4">
        <div className="w-full max-w-md rounded-2xl border border-slate-800 bg-slate-900/80 p-6 shadow-2xl">
          <div className="mb-6 flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-emerald-500/15 text-emerald-400">
              <Cpu className="h-5 w-5" />
            </div>
            <div>
              <h1 className="text-lg font-semibold text-slate-100">
                Agent-Aware LLM Gateway
              </h1>
              <p className="text-xs text-slate-400">
                Session-only Admin Console (<code className="font-mono">X-Admin-Key</code>)
              </p>
            </div>
          </div>

          <form onSubmit={(e) => void handleConnect(e)} className="space-y-4">
            {authError && (
              <div className="rounded-xl border border-rose-500/40 bg-rose-950/40 p-3 text-xs text-rose-200">
                {authError}
              </div>
            )}

            <div>
              <label className="mb-1 block text-xs font-medium text-slate-300">
                Gateway Base URL
              </label>
              <input
                type="url"
                required
                value={inputBaseUrl}
                onChange={(e) => setInputBaseUrl(e.target.value)}
                placeholder="http://localhost:8000"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100 focus:border-emerald-500 focus:outline-none"
              />
            </div>

            <div>
              <label className="mb-1 block text-xs font-medium text-slate-300">
                Admin Key (<code className="font-mono">X-Admin-Key</code>)
              </label>
              <div className="relative">
                <Lock className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-500" />
                <input
                  type="password"
                  required
                  value={inputAdminKey}
                  onChange={(e) => setInputAdminKey(e.target.value)}
                  placeholder="gw_admin_..."
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2 pl-9 pr-3 font-mono text-xs text-slate-100 focus:border-emerald-500 focus:outline-none"
                />
              </div>
              <p className="mt-1.5 text-[11px] text-slate-500">
                Stored strictly in <code className="font-mono">sessionStorage</code> for this tab.
              </p>
            </div>

            <button
              type="submit"
              disabled={connecting}
              className="w-full rounded-lg bg-emerald-500 px-4 py-2.5 text-sm font-semibold text-slate-950 transition hover:bg-emerald-400 disabled:opacity-50"
            >
              {connecting ? "Verifying Admin Key..." : "Connect to Gateway"}
            </button>
          </form>
        </div>
      </div>
    );
  }

  const readyStatus = healthPoll.data?.status;
  const authInvalid =
    keysPoll.error instanceof ApiError &&
    (keysPoll.error.status === 401 || keysPoll.error.status === 403);

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      {/* Top Bar */}
      <header className="sticky top-0 z-30 border-b border-slate-800/80 bg-slate-950/90 backdrop-blur">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-4 px-4 py-3 sm:px-6">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-emerald-500/15 text-emerald-400">
              <Cpu className="h-5 w-5" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h1 className="text-sm font-semibold text-slate-100 sm:text-base">
                  Agent-Aware LLM Gateway
                </h1>
                <span
                  className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium ${
                    readyStatus === "ready"
                      ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                      : "border-amber-500/30 bg-amber-500/10 text-amber-300"
                  }`}
                  title={
                    healthPoll.data?.checks
                      ? JSON.stringify(healthPoll.data.checks)
                      : "Gateway readiness"
                  }
                >
                  <span
                    className={`h-1.5 w-1.5 rounded-full ${
                      readyStatus === "ready" ? "bg-emerald-400" : "bg-amber-400"
                    }`}
                  />
                  {readyStatus ?? "checking"}
                </span>
              </div>
              <div className="flex items-center gap-1.5 text-[11px] text-slate-400">
                <Server className="h-3 w-3" />
                <span className="font-mono">{baseUrl}</span>
              </div>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {activeTab !== "keys" && (
              <select
                value={selectedKeyId}
                onChange={(e) => setSelectedKeyId(e.target.value)}
                aria-label="Filter by API Key"
                className="rounded-lg border border-slate-800 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-200 focus:border-emerald-500 focus:outline-none"
              >
                <option value="">All API Keys</option>
                {(keysPoll.data ?? []).map((k) => (
                  <option key={k.id} value={k.id}>
                    {k.name} ({k.key_prefix}…)
                  </option>
                ))}
              </select>
            )}

            <select
              value={pollIntervalMs}
              onChange={(e) => setPollIntervalMs(Number(e.target.value))}
              aria-label="Polling interval"
              className="rounded-lg border border-slate-800 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-200 focus:border-emerald-500 focus:outline-none"
            >
              <option value={5000}>Poll: 5s</option>
              <option value={15000}>Poll: 15s</option>
              <option value={30000}>Poll: 30s</option>
              <option value={0}>Poll: Paused</option>
            </select>

            <button
              type="button"
              onClick={() => {
                keysPoll.refresh();
                healthPoll.refresh();
              }}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-300 hover:bg-slate-800"
              title="Refresh now"
            >
              <RefreshCw
                className={`h-3.5 w-3.5 ${keysPoll.refreshing ? "animate-spin" : ""}`}
              />
              Refresh
            </button>

            <button
              type="button"
              onClick={handleDisconnect}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-300 hover:border-rose-500/40 hover:text-rose-300"
              title="Clear session admin key"
            >
              <LogOut className="h-3.5 w-3.5" />
              Disconnect
            </button>
          </div>
        </div>

        {/* Navigation Tabs */}
        <div className="mx-auto flex max-w-7xl gap-1 px-4 sm:px-6">
          <button
            type="button"
            onClick={() => setActiveTab("usage")}
            className={`inline-flex items-center gap-2 border-b-2 px-4 py-2.5 text-sm font-medium transition ${
              activeTab === "usage"
                ? "border-emerald-400 text-emerald-300"
                : "border-transparent text-slate-400 hover:text-slate-200"
            }`}
          >
            <Activity className="h-4 w-4" />
            Usage &amp; TTFT
          </button>

          <button
            type="button"
            onClick={() => setActiveTab("cache")}
            className={`inline-flex items-center gap-2 border-b-2 px-4 py-2.5 text-sm font-medium transition ${
              activeTab === "cache"
                ? "border-emerald-400 text-emerald-300"
                : "border-transparent text-slate-400 hover:text-slate-200"
            }`}
          >
            <Cpu className="h-4 w-4" />
            Cache Diagnostics
          </button>

          <button
            type="button"
            onClick={() => setActiveTab("keys")}
            className={`inline-flex items-center gap-2 border-b-2 px-4 py-2.5 text-sm font-medium transition ${
              activeTab === "keys"
                ? "border-emerald-400 text-emerald-300"
                : "border-transparent text-slate-400 hover:text-slate-200"
            }`}
          >
            <KeyRound className="h-4 w-4" />
            API Keys
          </button>
        </div>
      </header>

      {/* Main Content */}
      <main className="mx-auto max-w-7xl px-4 py-6 sm:px-6">
        {authInvalid && (
          <div className="mb-6 flex items-center justify-between rounded-xl border border-rose-500/40 bg-rose-950/40 p-4 text-sm text-rose-200">
            <span>Admin session key rejected ({keysPoll.error?.message}).</span>
            <button
              type="button"
              onClick={handleDisconnect}
              className="rounded-lg bg-rose-500 px-3 py-1.5 text-xs font-semibold text-white hover:bg-rose-400"
            >
              Re-authenticate
            </button>
          </div>
        )}

        {activeTab === "usage" && (
          <UsagePage
            client={client}
            pollIntervalMs={pollIntervalMs}
            selectedKeyId={selectedKeyId}
          />
        )}

        {activeTab === "cache" && (
          <CacheReportsPage
            client={client}
            pollIntervalMs={pollIntervalMs}
            selectedKeyId={selectedKeyId}
          />
        )}

        {activeTab === "keys" && (
          <KeysPage
            client={client}
            pollIntervalMs={pollIntervalMs}
            onKeysChanged={keysPoll.refresh}
          />
        )}
      </main>
    </div>
  );
};

export default App;
