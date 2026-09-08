import { useCallback, useEffect, useRef, useState } from "react";

/**
 * Polls `fetcher` (which resolves to { ok, data, error }) every `intervalMs`.
 * Requests never overlap. Last good data is kept when a poll fails; `ok` flips to false.
 * Pass intervalMs = 0 to fetch once.
 */
export function usePoll(fetcher, intervalMs, deps = []) {
  const [state, setState] = useState({ data: null, ok: null, error: null, updatedAt: null });
  const runRef = useRef(null);

  useEffect(() => {
    let alive = true;
    let timer = null;
    setState({ data: null, ok: null, error: null, updatedAt: null });

    const run = async () => {
      clearTimeout(timer);
      const res = await fetcher();
      if (!alive) return;
      setState((prev) =>
        res.ok
          ? { data: res.data, ok: true, error: null, updatedAt: Date.now() }
          : { ...prev, ok: false, error: res.error }
      );
      if (intervalMs > 0) timer = setTimeout(run, intervalMs);
    };
    runRef.current = run;
    run();
    return () => {
      alive = false;
      clearTimeout(timer);
      runRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);

  const refresh = useCallback(() => {
    if (runRef.current) runRef.current();
  }, []);

  return [state, refresh];
}

/** Re-renders every `ms` and returns the current Date. */
export function useNow(ms = 1000) {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const id = setInterval(() => setNow(new Date()), ms);
    return () => clearInterval(id);
  }, [ms]);
  return now;
}
