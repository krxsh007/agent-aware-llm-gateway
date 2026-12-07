import type {
  APIKeyCreateRequest,
  APIKeyCreateResponse,
  APIKeySummary,
  CacheReportsResponse,
  HealthReadyResponse,
  SessionSummaryItem,
  SessionTrajectoryResponse,
  TimeseriesBucket,
  UsageSummaryResponse,
  UsageTimeseriesResponse,
} from "./types";

const ADMIN_KEY_STORAGE = "gw_admin_key_session";
const BASE_URL_STORAGE = "gw_base_url_session";
const DEFAULT_BASE_URL =
  (import.meta.env.VITE_API_BASE_URL as string | undefined) || "http://localhost:8000";

export class ApiError extends Error {
  status: number;
  code: string | null;

  constructor(status: number, message: string, code: string | null = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

export function getSessionAdminKey(): string {
  return typeof sessionStorage !== "undefined" ? sessionStorage.getItem(ADMIN_KEY_STORAGE) || "" : "";
}

export function setSessionAdminKey(key: string): void {
  if (typeof sessionStorage === "undefined") return;
  if (key.trim()) {
    sessionStorage.setItem(ADMIN_KEY_STORAGE, key.trim());
  } else {
    sessionStorage.removeItem(ADMIN_KEY_STORAGE);
  }
}

export function getSessionBaseUrl(): string {
  if (typeof sessionStorage === "undefined") return DEFAULT_BASE_URL;
  return sessionStorage.getItem(BASE_URL_STORAGE) || DEFAULT_BASE_URL;
}

export function setSessionBaseUrl(url: string): void {
  if (typeof sessionStorage === "undefined") return;
  const cleaned = url.trim().replace(/\/+$/, "");
  if (cleaned) {
    sessionStorage.setItem(BASE_URL_STORAGE, cleaned);
  } else {
    sessionStorage.removeItem(BASE_URL_STORAGE);
  }
}

export function clearAdminSession(): void {
  if (typeof sessionStorage === "undefined") return;
  sessionStorage.removeItem(ADMIN_KEY_STORAGE);
}

interface FilterParams {
  keyId?: string;
  from?: string;
  to?: string;
  sessionId?: string;
  bucket?: TimeseriesBucket;
  limit?: number;
}

function buildQuery(params: Record<string, string | number | undefined>): string {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== "") {
      qs.set(k, String(v));
    }
  }
  const encoded = qs.toString();
  return encoded ? `?${encoded}` : "";
}

async function parseErrorMessage(res: Response): Promise<{ message: string; code: string | null }> {
  try {
    const body = (await res.json()) as Record<string, unknown>;
    const detail = body.detail as Record<string, unknown> | string | undefined;
    if (detail && typeof detail === "object" && "error" in detail) {
      const err = detail.error as Record<string, unknown>;
      return {
        message: typeof err.message === "string" ? err.message : `HTTP ${res.status}`,
        code: typeof err.code === "string" ? err.code : null,
      };
    }
    if (typeof detail === "string") {
      return { message: detail, code: null };
    }
    if (body.error && typeof body.error === "object") {
      const err = body.error as Record<string, unknown>;
      return {
        message: typeof err.message === "string" ? err.message : `HTTP ${res.status}`,
        code: typeof err.code === "string" ? err.code : null,
      };
    }
  } catch {
    // Non-JSON response body
  }
  return { message: `Request failed with HTTP ${res.status}`, code: null };
}

export class GatewayApiClient {
  private baseUrl: string;
  private adminKey: string;

  constructor(baseUrl: string, adminKey: string) {
    this.baseUrl = baseUrl.replace(/\/+$/, "");
    this.adminKey = adminKey;
  }

  private async request<T>(
    path: string,
    init: RequestInit = {},
    requireAuth = true
  ): Promise<T> {
    const headers = new Headers(init.headers);
    if (requireAuth) {
      headers.set("X-Admin-Key", this.adminKey);
    }
    if (init.body && !headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }

    const res = await fetch(`${this.baseUrl}${path}`, {
      ...init,
      headers,
    });

    if (!res.ok) {
      const { message, code } = await parseErrorMessage(res);
      throw new ApiError(res.status, message, code);
    }

    return (await res.json()) as T;
  }

  async getHealthReady(signal?: AbortSignal): Promise<HealthReadyResponse> {
    const res = await fetch(`${this.baseUrl}/health/ready`, { signal });
    const data = (await res.json()) as HealthReadyResponse;
    return data;
  }

  listKeys(signal?: AbortSignal): Promise<APIKeySummary[]> {
    return this.request<APIKeySummary[]>("/admin/keys", { signal });
  }

  createKey(payload: APIKeyCreateRequest): Promise<APIKeyCreateResponse> {
    return this.request<APIKeyCreateResponse>("/admin/keys", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  revokeKey(keyId: string): Promise<APIKeySummary> {
    return this.request<APIKeySummary>(`/admin/keys/${encodeURIComponent(keyId)}`, {
      method: "DELETE",
    });
  }

  getUsage(params: FilterParams = {}, signal?: AbortSignal): Promise<UsageSummaryResponse> {
    const query = buildQuery({
      key_id: params.keyId,
      from: params.from,
      to: params.to,
    });
    return this.request<UsageSummaryResponse>(`/admin/usage${query}`, { signal });
  }

  getUsageTimeseries(
    params: FilterParams = {},
    signal?: AbortSignal
  ): Promise<UsageTimeseriesResponse> {
    const query = buildQuery({
      bucket: params.bucket || "hour",
      key_id: params.keyId,
      from: params.from,
      to: params.to,
    });
    return this.request<UsageTimeseriesResponse>(`/admin/usage/timeseries${query}`, { signal });
  }

  getCacheReports(
    params: FilterParams = {},
    signal?: AbortSignal
  ): Promise<CacheReportsResponse> {
    const query = buildQuery({
      key_id: params.keyId,
      session_id: params.sessionId,
      from: params.from,
      to: params.to,
    });
    return this.request<CacheReportsResponse>(`/admin/cache-reports${query}`, { signal });
  }

  listCacheSessions(
    params: FilterParams = {},
    signal?: AbortSignal
  ): Promise<SessionSummaryItem[]> {
    const query = buildQuery({
      key_id: params.keyId,
      limit: params.limit ?? 50,
    });
    return this.request<SessionSummaryItem[]>(`/admin/cache-reports/sessions${query}`, {
      signal,
    });
  }

  getSessionTrajectory(
    sessionId: string,
    keyId?: string,
    signal?: AbortSignal
  ): Promise<SessionTrajectoryResponse> {
    const query = buildQuery({ key_id: keyId });
    return this.request<SessionTrajectoryResponse>(
      `/admin/cache-reports/sessions/${encodeURIComponent(sessionId)}${query}`,
      { signal }
    );
  }
}
