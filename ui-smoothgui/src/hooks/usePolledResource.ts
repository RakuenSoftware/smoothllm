import { useCallback, useEffect, useRef, useState } from "react";

export interface PolledState<T> {
  data: T | null;
  loading: boolean;
  error: string | null;
  lastUpdated: Date | null;
  stale: boolean;
  refresh: () => Promise<void>;
}

/**
 * Per-view query hook with non-overlapping poll guard and stale-sample annotation (ADR-0005).
 * Keeps server snapshots separate from local form drafts so background refreshes never clobber edits.
 */
export function usePolledResource<T>(
  fetcher: () => Promise<T>,
  intervalMs = 5000
): PolledState<T> {
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);
  const [stale, setStale] = useState(false);

  const inFlight = useRef(false);
  const fetcherRef = useRef(fetcher);
  fetcherRef.current = fetcher;

  const refresh = useCallback(async () => {
    if (inFlight.current) {
      return;
    }
    inFlight.current = true;
    try {
      const next = await fetcherRef.current();
      setData(next);
      setError(null);
      setLastUpdated(new Date());
      setStale(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setStale(true);
    } finally {
      setLoading(false);
      inFlight.current = false;
    }
  }, []);

  useEffect(() => {
    void refresh();
    if (intervalMs <= 0) {
      return undefined;
    }
    const timer = window.setInterval(() => {
      void refresh();
    }, intervalMs);
    return () => window.clearInterval(timer);
  }, [intervalMs, refresh]);

  return { data, loading, error, lastUpdated, stale, refresh };
}

/**
 * Formats a consistent PageHeader status string with explicit stale-sample annotation (ADR-0005).
 */
export function formatPollStatus(
  state: Pick<PolledState<unknown>, "stale" | "error" | "lastUpdated" | "loading">,
  summary?: string
): string {
  if (state.stale) {
    const stamp = state.lastUpdated ? ` · last updated ${state.lastUpdated.toLocaleTimeString()}` : "";
    return `Stale sample (${state.error ?? "retrying"})${stamp}`;
  }
  if (state.lastUpdated) {
    const updated = `Updated ${state.lastUpdated.toLocaleTimeString()}`;
    return summary ? `${summary} · ${updated}` : updated;
  }
  return summary ?? "Loading...";
}
