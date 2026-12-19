export class ExecutionLockTimeoutError extends Error {
  constructor(message = 'timed out waiting for execution lock') {
    super(message);
    this.name = 'ExecutionLockTimeoutError';
  }
}

function waitWithTimeout(
  promise: Promise<void>,
  timeoutMs: number,
  onTimeout: () => void,
): Promise<void> {
  return new Promise<void>((resolve, reject) => {
    let settled = false;
    const timer = setTimeout(
      () => {
        if (settled) return;
        settled = true;
        onTimeout();
        reject(new ExecutionLockTimeoutError());
      },
      Math.max(0, timeoutMs),
    );
    const onDone = (): void => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      resolve();
    };
    promise.then(onDone, onDone);
  });
}

/**
 * Per-key in-process FIFO async queue with cancellation-safe timeout.
 *
 * If a waiter times out while an earlier holder is still active, the waiter
 * rejects immediately WITHOUT running `fn()` (no orphan Modbus writes) and
 * WITHOUT releasing its tail link early (downstream waiters still wait for
 * the active holder to finish, preventing dual holders).
 */
export class KeyedExecutionQueue {
  private readonly tails = new Map<string, Promise<void>>();

  async run<T>(key: string, timeoutMs: number, fn: () => Promise<T>): Promise<T> {
    const prev = this.tails.get(key) ?? Promise.resolve();
    let releaseNext!: () => void;
    const myTail = new Promise<void>((resolve) => {
      releaseNext = resolve;
    });
    this.tails.set(key, myTail);

    let cancelled = false;

    const cleanupTail = (): void => {
      if (this.tails.get(key) === myTail) {
        this.tails.delete(key);
      }
      releaseNext();
    };

    try {
      await waitWithTimeout(prev, timeoutMs, () => {
        cancelled = true;
      });
    } catch (error) {
      void prev.finally(cleanupTail);
      throw error;
    }

    if (cancelled) {
      cleanupTail();
      throw new ExecutionLockTimeoutError();
    }

    try {
      return await fn();
    } finally {
      cleanupTail();
    }
  }
}
