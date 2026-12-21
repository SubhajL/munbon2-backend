/**
 * Two-phase graceful shutdown sequence:
 *   Phase 1 — stop polling, stop accepting HTTP requests, and drain both
 *             in-flight HTTP requests AND active Modbus transactions so any
 *             command whose PLC write completed can persist its terminal audit
 *             row / execution outcome before the DB pool ends.
 *   Phase 2 — only after Phase 1 settles (or hits drainTimeoutMs), close the
 *             revocation store and Postgres pool.
 */
export type ShutdownDeps = {
  readonly markShuttingDown: () => void;
  readonly stopPolling: () => void;
  readonly closeServer: () => Promise<void>;
  readonly closeTransports: () => Promise<void>;
  readonly closeRevocationStore: () => Promise<void>;
  readonly closeStorage: () => Promise<void>;
  readonly drainTimeoutMs?: number;
};

const DEFAULT_DRAIN_TIMEOUT_MS = 10_000;

export async function runGracefulShutdown(deps: ShutdownDeps): Promise<void> {
  deps.markShuttingDown();
  deps.stopPolling();

  const drainTimeoutMs = deps.drainTimeoutMs ?? DEFAULT_DRAIN_TIMEOUT_MS;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const drain = Promise.allSettled([deps.closeServer(), deps.closeTransports()]);
  const timeout = new Promise<void>((resolve) => {
    timer = setTimeout(resolve, drainTimeoutMs);
    timer.unref?.();
  });

  try {
    await Promise.race([drain, timeout]);
  } finally {
    if (timer) clearTimeout(timer);
  }

  await Promise.allSettled([deps.closeRevocationStore(), deps.closeStorage()]);
}
