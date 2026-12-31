"use client";

import { useEffect, useMemo, useRef, useState } from "react";

const MAX_IN_FLIGHT = 2;

export type PollState<T> = {
  readonly data: T | null;
  readonly error: Error | null;
  readonly loading: boolean;
};

type PollGeneration = {
  readonly enabled: boolean;
  readonly key: string | number | null | undefined;
};

type TaggedPollState<T> = PollState<T> & {
  readonly generation: PollGeneration;
};

function isAbortError(error: unknown): boolean {
  return (
    typeof error === "object" &&
    error !== null &&
    "name" in error &&
    (error as { name?: unknown }).name === "AbortError"
  );
}

/**
 * Poll immediately and retain last-good data only within the current selection.
 * Caps overlapping in-flight requests via backpressure and aborts superseded or
 * unmounted polls cleanly without mutating memoized render tokens.
 */
export function usePolling<T>(
  fetcher: (signal: AbortSignal) => Promise<T>,
  intervalMs: number,
  enabled = true,
  resetKey?: string | number | null,
): PollState<T> {
  const generation = useMemo<PollGeneration>(
    () => ({ enabled, key: resetKey }),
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
    let nextRequest = 0;
    let latestApplied = 0;
    const inFlight = new Map<number, AbortController>();

    const abortOlder = (threshold: number): void => {
      for (const [id, ctrl] of [...inFlight.entries()]) {
        if (id < threshold) {
          inFlight.delete(id);
          ctrl.abort();
        }
      }
    };

    const tick = async (): Promise<void> => {
      if (!active || inFlight.size >= MAX_IN_FLIGHT) return;
      const request = ++nextRequest;
      const controller = new AbortController();
      inFlight.set(request, controller);
      try {
        const data = await fetcherRef.current(controller.signal);
        inFlight.delete(request);
        if (active && !controller.signal.aborted && request > latestApplied) {
          latestApplied = request;
          abortOlder(request);
          setState({ generation, data, error: null, loading: false });
        }
      } catch (error) {
        inFlight.delete(request);
        const alreadyAborted = controller.signal.aborted;
        // Abort any sibling sub-requests still running inside a composite fetcher (e.g., Promise.all).
        if (!alreadyAborted) controller.abort();
        if (
          !active ||
          alreadyAborted ||
          isAbortError(error) ||
          request <= latestApplied
        ) {
          return;
        }
        latestApplied = request;
        abortOlder(request);
        setState((previous) => ({
          generation,
          data: previous?.generation === generation ? previous.data : null,
          error: error instanceof Error ? error : new Error(String(error)),
          loading: false,
        }));
      }
    };

    void tick();
    const id = setInterval(() => void tick(), intervalMs);
    return () => {
      active = false;
      clearInterval(id);
      for (const controller of inFlight.values()) {
        controller.abort();
      }
      inFlight.clear();
    };
  }, [intervalMs, generation]);

  if (!enabled) return { data: null, error: null, loading: false };
  if (!state || state.generation !== generation) {
    return { data: null, error: null, loading: true };
  }
  return { data: state.data, error: state.error, loading: state.loading };
}
