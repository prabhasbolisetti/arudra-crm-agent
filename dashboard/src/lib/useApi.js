import { useCallback, useEffect, useRef, useState } from "react";

// Last result of every request, kept while the tab is open. A page shows
// it at once and refreshes it in the background, so moving between
// pages never shows an empty loading screen twice.
const cache = new Map();

export function clearCache(prefix = "") {
  for (const key of cache.keys()) {
    if (key.startsWith(prefix)) cache.delete(key);
  }
}

export function useApi(key, fetcher, { keepPrevious = false } = {}) {
  const [data, setDataState] = useState(() => cache.get(key));
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(() => !cache.has(key));
  const [refreshing, setRefreshing] = useState(false);

  const fetcherRef = useRef(fetcher);

  useEffect(() => {
    fetcherRef.current = fetcher;
  });

  const latest = useRef(0);
  const shown = useRef(data);

  const load = useCallback(async () => {
    const id = ++latest.current;

    // With something already on screen, refresh quietly.
    if (cache.has(key) || shown.current !== undefined) setRefreshing(true);
    else setLoading(true);

    setError("");

    try {
      const result = await fetcherRef.current();

      // Ignore answers to requests that were replaced by a newer one.
      if (id !== latest.current) return;

      cache.set(key, result);
      shown.current = result;
      setDataState(result);
    } catch (err) {
      if (id === latest.current) setError(err.message);
    } finally {
      if (id === latest.current) {
        setLoading(false);
        setRefreshing(false);
      }
    }
  }, [key]);

  // With keepPrevious, a new key (other filters) keeps the old results
  // visible until the new ones arrive.
  useEffect(() => {
    if (cache.has(key)) {
      shown.current = cache.get(key);
      setDataState(shown.current);
      setLoading(false);
    } else if (!keepPrevious) {
      shown.current = undefined;
      setDataState(undefined);
    }
    load();
  }, [key, load, keepPrevious]);

  // Change the shown data at once (for example after a status change).
  const setData = useCallback((update) => {
    setDataState((current) => {
      const next = typeof update === "function" ? update(current) : update;
      cache.set(key, next);
      shown.current = next;
      return next;
    });
  }, [key]);

  return { data, error, setError, loading, refreshing, reload: load, setData };
}
