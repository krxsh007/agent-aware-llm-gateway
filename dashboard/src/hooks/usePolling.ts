import { useCallback, useEffect, useRef, useState } from "react";

interface UsePollingOptions {
  intervalMs: number;
  enabled?: boolean;
}

interface UsePollingResult<T> {
  data: T | null;
  error: Error | null;
  loading: boolean;
  refreshing: boolean;
  lastUpdatedAt: Date | null;
  refresh: () => void;
}

export function usePolling<T>(
  fetcher: (signal: AbortSignal) => Promise<T>,
  deps: readonly unknown[],
  options: UsePollingOptions
): UsePollingResult<T> {
  const { intervalMs, enabled = true } = options;
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<Error | null>(null);
  const [loading, setLoading] = useState<boolean>(enabled);
  const [refreshing, setRefreshing] = useState<boolean>(false);
  const [lastUpdatedAt, setLastUpdatedAt] = useState<Date | null>(null);
  const [triggerCount, setTriggerCount] = useState(0);
  const hasDataRef = useRef(false);

  const refresh = useCallback(() => {
    setTriggerCount((n) => n + 1);
  }, []);

  useEffect(() => {
    if (!enabled) {
      setLoading(false);
      return;
    }

    let cancelled = false;
    let activeController: AbortController | null = null;

    const run = async (isInitial: boolean) => {
      activeController?.abort();
      const controller = new AbortController();
      activeController = controller;

      if (isInitial && !hasDataRef.current) {
        setLoading(true);
      } else {
        setRefreshing(true);
      }

      try {
        const result = await fetcher(controller.signal);
        if (cancelled || controller.signal.aborted) return;
        hasDataRef.current = true;
        setData(result);
        setError(null);
        setLastUpdatedAt(new Date());
      } catch (err) {
        if (cancelled || controller.signal.aborted) return;
        if (err instanceof DOMException && err.name === "AbortError") return;
        setError(err instanceof Error ? err : new Error(String(err)));
      } finally {
        if (!cancelled) {
          setLoading(false);
          setRefreshing(false);
        }
      }
    };

    void run(true);

    if (intervalMs <= 0) {
      return () => {
        cancelled = true;
        activeController?.abort();
      };
    }

    const timer = window.setInterval(() => {
      void run(false);
    }, intervalMs);

    return () => {
      cancelled = true;
      window.clearInterval(timer);
      activeController?.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, intervalMs, enabled, triggerCount]);

  return { data, error, loading, refreshing, lastUpdatedAt, refresh };
}
