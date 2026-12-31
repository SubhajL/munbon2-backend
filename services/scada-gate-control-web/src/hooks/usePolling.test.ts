import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { usePolling } from "./usePolling";

type Deferred<T> = {
  promise: Promise<T>;
  resolve: (value: T) => void;
  reject: (err: unknown) => void;
};

function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void;
  let reject!: (err: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("usePolling resetKey", () => {
  test("resets synchronously on resetKey change with zero stale Gate A flash", async () => {
    const reqs: Record<string, Deferred<string>> = {
      "gate-a": deferred<string>(),
      "gate-b": deferred<string>(),
    };
    const { result, rerender } = renderHook(
      ({ gateId }: { gateId: string }) =>
        usePolling(() => reqs[gateId].promise, 3000, true, gateId),
      { initialProps: { gateId: "gate-a" } },
    );

    expect(result.current).toEqual({ data: null, error: null, loading: true });

    await act(async () => {
      reqs["gate-a"].resolve("DATA-A");
      await reqs["gate-a"].promise;
    });
    expect(result.current).toEqual({
      data: "DATA-A",
      error: null,
      loading: false,
    });

    rerender({ gateId: "gate-b" });
    // Immediate render-derived reset (no 1-frame stale Gate A data).
    expect(result.current).toEqual({ data: null, error: null, loading: true });

    await act(async () => {
      reqs["gate-b"].resolve("DATA-B");
      await reqs["gate-b"].promise;
    });
    expect(result.current).toEqual({
      data: "DATA-B",
      error: null,
      loading: false,
    });
  });

  test("ignores late Gate A resolution after switching to Gate B", async () => {
    const reqA = deferred<string>();
    const reqB = deferred<string>();
    const { result, rerender } = renderHook(
      ({ gateId }: { gateId: string }) =>
        usePolling(
          () => (gateId === "gate-a" ? reqA.promise : reqB.promise),
          3000,
          true,
          gateId,
        ),
      { initialProps: { gateId: "gate-a" } },
    );

    rerender({ gateId: "gate-b" });
    expect(result.current).toEqual({ data: null, error: null, loading: true });

    await act(async () => {
      reqA.resolve("LATE-A");
      await Promise.resolve();
    });
    expect(result.current).toEqual({ data: null, error: null, loading: true });

    await act(async () => {
      reqB.resolve("FRESH-B");
      await reqB.promise;
    });
    expect(result.current).toEqual({
      data: "FRESH-B",
      error: null,
      loading: false,
    });
  });

  test("does not leak Gate A data when Gate B first fetch rejects", async () => {
    const reqA = deferred<string>();
    const reqB = deferred<string>();
    const { result, rerender } = renderHook(
      ({ gateId }: { gateId: string }) =>
        usePolling(
          () => (gateId === "gate-a" ? reqA.promise : reqB.promise),
          3000,
          true,
          gateId,
        ),
      { initialProps: { gateId: "gate-a" } },
    );

    await act(async () => {
      reqA.resolve("DATA-A");
      await reqA.promise;
    });
    expect(result.current.data).toBe("DATA-A");

    rerender({ gateId: "gate-b" });
    await act(async () => {
      reqB.reject(new Error("gate-b offline"));
      await Promise.resolve();
    });
    expect(result.current.data).toBeNull();
    expect(result.current.error?.message).toBe("gate-b offline");
    expect(result.current.loading).toBe(false);
  });

  test("returns idle empty state when enabled is false", () => {
    const fetcher = vi.fn(async () => "ignored");
    const { result } = renderHook(() =>
      usePolling(fetcher, 3000, false, "gate-a"),
    );
    expect(result.current).toEqual({ data: null, error: null, loading: false });
    expect(fetcher).not.toHaveBeenCalled();
  });
});

test("resets on A to B to A before B resolves, including first render", async () => {
  const first = deferred<string>();
  const second = deferred<string>();
  const third = deferred<string>();
  const pending = [first, second, third];
  const fetcher = vi.fn(() => pending.shift()!.promise);
  const observed: Array<{
    key: string;
    data: string | null;
    loading: boolean;
  }> = [];
  const { result, rerender } = renderHook(
    ({ key }: { key: string }) => {
      const state = usePolling(fetcher, 3000, true, key);
      observed.push({ key, data: state.data, loading: state.loading });
      return state;
    },
    { initialProps: { key: "A" } },
  );
  await act(async () => {
    first.resolve("OLD-A");
    await first.promise;
  });
  observed.length = 0;
  rerender({ key: "B" });
  expect(observed[0]).toEqual({ key: "B", data: null, loading: true });
  observed.length = 0;
  rerender({ key: "A" });
  expect(observed[0]).toEqual({ key: "A", data: null, loading: true });
  await act(async () => {
    second.resolve("LATE-B");
    await second.promise;
  });
  expect(result.current).toEqual({ data: null, error: null, loading: true });
  await act(async () => {
    third.resolve("NEW-A");
    await third.promise;
  });
  expect(result.current.data).toBe("NEW-A");
});

test("starts in loading state when an initially disabled same-key poll is enabled", () => {
  const pending = deferred<string>();
  const { result, rerender } = renderHook(
    ({ enabled }: { enabled: boolean }) =>
      usePolling(() => pending.promise, 3000, enabled, "A"),
    { initialProps: { enabled: false } },
  );
  expect(result.current.loading).toBe(false);
  rerender({ enabled: true });
  expect(result.current).toEqual({ data: null, error: null, loading: true });
});

test("an older in-flight poll cannot overwrite a newer completion in the same generation", async () => {
  const first = deferred<string>();
  const second = deferred<string>();
  const fetcher = vi
    .fn()
    .mockReturnValueOnce(first.promise)
    .mockReturnValueOnce(second.promise);
  const { result } = renderHook(() =>
    usePolling<string>(fetcher, 3000, true, "A"),
  );
  await act(async () => {
    await vi.advanceTimersByTimeAsync(3000);
  });
  await act(async () => {
    second.resolve("newer");
    await second.promise;
  });
  expect(result.current.data).toBe("newer");
  await act(async () => {
    first.resolve("older");
    await first.promise;
  });
  expect(result.current.data).toBe("newer");
});

describe("usePolling cancellation and bounded concurrency", () => {
  test("passes an AbortSignal and aborts in-flight requests on unmount and resetKey change", async () => {
    const signals: AbortSignal[] = [];
    const fetcher = vi.fn((signal?: AbortSignal) => {
      if (signal) signals.push(signal);
      return new Promise<string>(() => {});
    });
    const { rerender, unmount } = renderHook(
      ({ key }: { key: string }) => usePolling(fetcher, 3000, true, key),
      { initialProps: { key: "A" } },
    );

    expect(signals).toHaveLength(1);
    expect(signals[0].aborted).toBe(false);

    rerender({ key: "B" });
    expect(signals[0].aborted).toBe(true);
    expect(signals).toHaveLength(2);
    expect(signals[1].aborted).toBe(false);

    unmount();
    expect(signals[1].aborted).toBe(true);
  });

  test("caps concurrent overlapping requests at 2 via backpressure without evicting live requests", async () => {
    const first = deferred<string>();
    const second = deferred<string>();
    const third = deferred<string>();
    const signals: AbortSignal[] = [];
    const queue = [first, second, third];
    const fetcher = vi.fn((signal?: AbortSignal) => {
      if (signal) signals.push(signal);
      return queue.shift()!.promise;
    });

    const { result } = renderHook(() => usePolling(fetcher, 3000, true, "A"));
    expect(fetcher).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(signals[0].aborted).toBe(false);
    expect(signals[1].aborted).toBe(false);

    // At capacity (2 in flight): 3rd interval tick is skipped, NOT evicting live requests.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(signals[0].aborted).toBe(false);
    expect(signals[1].aborted).toBe(false);

    // When request 2 completes, superseded request 1 is aborted and capacity opens up.
    await act(async () => {
      second.resolve("fresh-2");
      await second.promise;
    });
    expect(result.current.data).toBe("fresh-2");
    expect(signals[0].aborted).toBe(true);

    // Next interval fires request 3 cleanly.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(fetcher).toHaveBeenCalledTimes(3);
  });

  test("ignores abort rejections from superseded requests without clobbering good data", async () => {
    const first = deferred<string>();
    const second = deferred<string>();
    const fetcher = vi
      .fn()
      .mockImplementationOnce((signal?: AbortSignal) => {
        signal?.addEventListener("abort", () =>
          first.reject(new DOMException("Aborted", "AbortError")),
        );
        return first.promise;
      })
      .mockImplementationOnce(() => second.promise);

    const { result } = renderHook(() => usePolling(fetcher, 3000, true, "A"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    await act(async () => {
      second.resolve("good");
      await second.promise;
      await Promise.resolve();
    });
    expect(result.current).toEqual({
      data: "good",
      error: null,
      loading: false,
    });
  });
});
