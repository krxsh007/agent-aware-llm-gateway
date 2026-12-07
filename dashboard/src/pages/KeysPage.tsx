import React, { useState } from "react";
import { Check, Copy, KeyRound, Plus, ShieldOff, X } from "lucide-react";
import type { GatewayApiClient } from "../api/client";
import type { APIKeyCreateResponse, APIKeySummary } from "../api/types";
import { usePolling } from "../hooks/usePolling";

interface KeysPageProps {
  client: GatewayApiClient;
  pollIntervalMs: number;
  onKeysChanged?: () => void;
}

export const KeysPage: React.FC<KeysPageProps> = ({
  client,
  pollIntervalMs,
  onKeysChanged,
}) => {
  const { data: keys, error, loading, refresh } = usePolling(
    (signal) => client.listKeys(signal),
    [client],
    { intervalMs: pollIntervalMs }
  );

  const [showModal, setShowModal] = useState(false);
  const [name, setName] = useState("");
  const [tpm, setTpm] = useState(100000);
  const [rpm, setRpm] = useState(120);
  const [burst, setBurst] = useState(100000);
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [createdKey, setCreatedKey] = useState<APIKeyCreateResponse | null>(null);
  const [copied, setCopied] = useState(false);
  const [revokingId, setRevokingId] = useState<string | null>(null);
  const [confirmRevokeId, setConfirmRevokeId] = useState<string | null>(null);

  const handleOpenModal = () => {
    setName("");
    setTpm(100000);
    setRpm(120);
    setBurst(100000);
    setFormError(null);
    setCreatedKey(null);
    setCopied(false);
    setShowModal(true);
  };

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) {
      setFormError("Key name is required.");
      return;
    }
    setSubmitting(true);
    setFormError(null);
    try {
      const res = await client.createKey({
        name: name.trim(),
        rate_limit_tpm: Number(tpm),
        rate_limit_rpm: Number(rpm),
        burst_tokens: Number(burst),
      });
      setCreatedKey(res);
      refresh();
      onKeysChanged?.();
    } catch (err) {
      setFormError(err instanceof Error ? err.message : "Failed to create key.");
    } finally {
      setSubmitting(false);
    }
  };

  const handleCopySecret = async () => {
    if (!createdKey) return;
    await navigator.clipboard.writeText(createdKey.api_key);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 2000);
  };

  const handleRevoke = async (key: APIKeySummary) => {
    setRevokingId(key.id);
    try {
      await client.revokeKey(key.id);
      setConfirmRevokeId(null);
      refresh();
      onKeysChanged?.();
    } finally {
      setRevokingId(null);
    }
  };

  const activeCount = keys?.filter((k) => k.is_active).length ?? 0;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h2 className="text-xl font-semibold text-slate-100">API Keys &amp; Quotas</h2>
          <p className="text-sm text-slate-400">
            Manage SHA-256 authenticated tenant keys, TPM/RPM limits, and immediate revocation.
          </p>
        </div>
        <button
          type="button"
          onClick={handleOpenModal}
          className="inline-flex items-center gap-2 rounded-lg bg-emerald-500 px-4 py-2 text-sm font-semibold text-slate-950 transition hover:bg-emerald-400"
        >
          <Plus className="h-4 w-4" />
          Create API Key
        </button>
      </div>

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-950/30 p-4 text-sm text-rose-200">
          Failed to load API keys: {error.message}
        </div>
      )}

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="text-xs font-medium uppercase tracking-wider text-slate-400">
            Total Keys
          </div>
          <div className="mt-1 text-2xl font-semibold text-slate-100">{keys?.length ?? "—"}</div>
        </div>
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="text-xs font-medium uppercase tracking-wider text-slate-400">
            Active Keys
          </div>
          <div className="mt-1 text-2xl font-semibold text-emerald-400">{activeCount}</div>
        </div>
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="text-xs font-medium uppercase tracking-wider text-slate-400">
            Revoked Keys
          </div>
          <div className="mt-1 text-2xl font-semibold text-slate-400">
            {keys ? keys.length - activeCount : "—"}
          </div>
        </div>
      </div>

      <div className="overflow-hidden rounded-xl border border-slate-800 bg-slate-900/60">
        <div className="overflow-x-auto">
          <table className="min-w-full divide-y divide-slate-800 text-left text-sm">
            <thead className="bg-slate-900 text-xs uppercase tracking-wider text-slate-400">
              <tr>
                <th className="px-4 py-3 font-medium">Name</th>
                <th className="px-4 py-3 font-medium">Prefix</th>
                <th className="px-4 py-3 font-medium">TPM Limit</th>
                <th className="px-4 py-3 font-medium">RPM Limit</th>
                <th className="px-4 py-3 font-medium">Burst Tokens</th>
                <th className="px-4 py-3 font-medium">Status</th>
                <th className="px-4 py-3 font-medium">Created</th>
                <th className="px-4 py-3 text-right font-medium">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/80">
              {loading && !keys ? (
                <tr>
                  <td colSpan={8} className="px-4 py-8 text-center text-slate-400">
                    Loading API keys...
                  </td>
                </tr>
              ) : keys && keys.length === 0 ? (
                <tr>
                  <td colSpan={8} className="px-4 py-8 text-center text-slate-400">
                    No API keys created yet. Click &ldquo;Create API Key&rdquo; to issue one.
                  </td>
                </tr>
              ) : (
                keys?.map((k) => (
                  <tr key={k.id} className="hover:bg-slate-800/30">
                    <td className="px-4 py-3 font-medium text-slate-100">{k.name}</td>
                    <td className="px-4 py-3 font-mono text-xs text-slate-300">{k.key_prefix}…</td>
                    <td className="px-4 py-3 font-mono text-slate-300">
                      {k.rate_limit_tpm.toLocaleString()}
                    </td>
                    <td className="px-4 py-3 font-mono text-slate-300">
                      {k.rate_limit_rpm.toLocaleString()}
                    </td>
                    <td className="px-4 py-3 font-mono text-slate-300">
                      {k.burst_tokens.toLocaleString()}
                    </td>
                    <td className="px-4 py-3">
                      {k.is_active ? (
                        <span className="inline-flex items-center rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-0.5 text-xs font-medium text-emerald-300">
                          Active
                        </span>
                      ) : (
                        <span className="inline-flex items-center rounded-full border border-rose-500/30 bg-rose-500/10 px-2.5 py-0.5 text-xs font-medium text-rose-300">
                          Revoked
                        </span>
                      )}
                    </td>
                    <td className="px-4 py-3 text-xs text-slate-400">
                      {new Date(k.created_at).toLocaleString()}
                    </td>
                    <td className="px-4 py-3 text-right">
                      {k.is_active ? (
                        confirmRevokeId === k.id ? (
                          <div className="inline-flex items-center gap-2">
                            <button
                              type="button"
                              disabled={revokingId === k.id}
                              onClick={() => void handleRevoke(k)}
                              className="rounded-md bg-rose-500 px-2.5 py-1 text-xs font-semibold text-white hover:bg-rose-400 disabled:opacity-50"
                            >
                              {revokingId === k.id ? "Revoking..." : "Confirm"}
                            </button>
                            <button
                              type="button"
                              onClick={() => setConfirmRevokeId(null)}
                              className="rounded-md border border-slate-700 px-2 py-1 text-xs text-slate-300 hover:bg-slate-800"
                            >
                              Cancel
                            </button>
                          </div>
                        ) : (
                          <button
                            type="button"
                            onClick={() => setConfirmRevokeId(k.id)}
                            className="inline-flex items-center gap-1 rounded-md border border-rose-500/30 px-2.5 py-1 text-xs font-medium text-rose-300 hover:bg-rose-500/10"
                          >
                            <ShieldOff className="h-3.5 w-3.5" />
                            Revoke
                          </button>
                        )
                      ) : (
                        <span className="text-xs text-slate-500">
                          {k.revoked_at ? `Revoked ${new Date(k.revoked_at).toLocaleDateString()}` : "Revoked"}
                        </span>
                      )}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Create Key Modal */}
      {showModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 p-4 backdrop-blur-sm">
          <div className="w-full max-w-md rounded-2xl border border-slate-800 bg-slate-900 p-6 shadow-2xl">
            <div className="mb-4 flex items-center justify-between">
              <div className="flex items-center gap-2">
                <KeyRound className="h-5 w-5 text-emerald-400" />
                <h3 className="text-lg font-semibold text-slate-100">
                  {createdKey ? "API Key Issued" : "Create API Key"}
                </h3>
              </div>
              <button
                type="button"
                onClick={() => setShowModal(false)}
                className="rounded-lg p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-200"
              >
                <X className="h-5 w-5" />
              </button>
            </div>

            {createdKey ? (
              <div className="space-y-4">
                <div className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-200">
                  Copy this secret now. For security, the plaintext API key is stored only as a
                  SHA-256 hash and cannot be viewed again.
                </div>

                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-400">
                    Plaintext Secret ({createdKey.name})
                  </label>
                  <div className="flex items-center gap-2">
                    <code className="flex-1 overflow-x-auto rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-emerald-300">
                      {createdKey.api_key}
                    </code>
                    <button
                      type="button"
                      onClick={() => void handleCopySecret()}
                      className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-3 py-2 text-xs font-semibold text-slate-950 hover:bg-emerald-400"
                    >
                      {copied ? <Check className="h-4 w-4" /> : <Copy className="h-4 w-4" />}
                      {copied ? "Copied" : "Copy"}
                    </button>
                  </div>
                </div>

                <div className="flex justify-end pt-2">
                  <button
                    type="button"
                    onClick={() => setShowModal(false)}
                    className="rounded-lg bg-slate-800 px-4 py-2 text-sm font-medium text-slate-200 hover:bg-slate-700"
                  >
                    Done
                  </button>
                </div>
              </div>
            ) : (
              <form onSubmit={(e) => void handleCreate(e)} className="space-y-4">
                {formError && (
                  <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200">
                    {formError}
                  </div>
                )}

                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-300">Key Name</label>
                  <input
                    type="text"
                    required
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="e.g. coding-agent-prod"
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder-slate-500 focus:border-emerald-500 focus:outline-none"
                  />
                </div>

                <div className="grid grid-cols-3 gap-3">
                  <div>
                    <label className="mb-1 block text-xs font-medium text-slate-300">TPM Limit</label>
                    <input
                      type="number"
                      min={1}
                      required
                      value={tpm}
                      onChange={(e) => setTpm(Number(e.target.value))}
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-2 font-mono text-xs text-slate-100 focus:border-emerald-500 focus:outline-none"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-xs font-medium text-slate-300">RPM Limit</label>
                    <input
                      type="number"
                      min={1}
                      required
                      value={rpm}
                      onChange={(e) => setRpm(Number(e.target.value))}
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-2 font-mono text-xs text-slate-100 focus:border-emerald-500 focus:outline-none"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-xs font-medium text-slate-300">Burst</label>
                    <input
                      type="number"
                      min={1}
                      required
                      value={burst}
                      onChange={(e) => setBurst(Number(e.target.value))}
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-2 font-mono text-xs text-slate-100 focus:border-emerald-500 focus:outline-none"
                    />
                  </div>
                </div>

                <div className="flex justify-end gap-2 pt-2">
                  <button
                    type="button"
                    onClick={() => setShowModal(false)}
                    className="rounded-lg border border-slate-700 px-4 py-2 text-sm font-medium text-slate-300 hover:bg-slate-800"
                  >
                    Cancel
                  </button>
                  <button
                    type="submit"
                    disabled={submitting}
                    className="rounded-lg bg-emerald-500 px-4 py-2 text-sm font-semibold text-slate-950 hover:bg-emerald-400 disabled:opacity-50"
                  >
                    {submitting ? "Creating..." : "Issue Key"}
                  </button>
                </div>
              </form>
            )}
          </div>
        </div>
      )}
    </div>
  );
};
