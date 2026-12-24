"use client";

import { useEffect, useMemo, useRef, useState } from "react";

export type PollState<T> = {
  readonly data: T | null;
  readonly error: Error | null;
  readonly loading: boolean;
};

type PollGeneration = {
  readonly enabled: boolean;
  readonly key: string | number | null | undefined;
  nextRequest: number;
  latestApplied: number;
};
type TaggedPollState<T> = PollState<T> & {
  readonly generation: PollGeneration;
};

/** Poll immediately and retain last-good data only within the current selection. */
export function usePolling<T>(
  fetcher: () => Promise<T>,
  intervalMs: number,
  enabled = true,
  resetKey?: string | number | null,
): PollState<T> {
  const generation = useMemo(
    () => ({ enabled, key: resetKey, nextRequest: 0, latestApplied: 0 }),
    [enabled, resetKey],
  );
  const [state, setState] = useState<TaggedPollState<T> | null>(null);
  const fetcherRef = useRef(fetcher);
  useEffect(() => {
    fetcherRef.current = fetcher;
  }, [fetcher]);

  useEffect(() => {
    if (!generation.enabled) return;
    let active = true;
    const tick = async (): Promise<void> => {
      const request = ++generation.nextRequest;
      try {
        const data = await fetcherRef.current();
        if (active && request > generation.latestApplied) {
          generation.latestApplied = request;
          setState({ generation, data, error: null, loading: false });
        }
      } catch (error) {
        if (active && request > generation.latestApplied) {
          generation.latestApplied = request;
          setState((previous) => ({
            generation,
            data: previous?.generation === generation ? previous.data : null,
            error: error as Error,
            loading: false,
          }));
        }
      }
    };
    void tick();
    const id = setInterval(() => void tick(), intervalMs);
    return () => {
      active = false;
      clearInterval(id);
    };
  }, [intervalMs, generation]);

  if (!enabled) return { data: null, error: null, loading: false };
  if (!state || state.generation !== generation)
    return { data: null, error: null, loading: true };
  return { data: state.data, error: state.error, loading: state.loading };
}
