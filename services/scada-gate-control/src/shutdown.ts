/**
 * Two-phase graceful shutdown sequence:
 *   Phase 1 — stop polling, drain the HTTP server (`closeServer()`) first, and
 *             only then drain/close Modbus transports (`closeTransports()`)
 *             within a single shared `drainTimeoutMs` budget (always invoking
 *             `closeTransports()` even if `closeServer()` hits the timeout) so
 *             already-accepted HTTP commands in pre-actuation middleware or
 *             reservation cannot race with transport teardown.
 *             Note: by design, if `closeServer()` consumes the full
 *             `drainTimeoutMs` budget, `closeTransports()` is still invoked
 *             synchronously (`remainingMs === 0`) and Phase 2 begins immediately
 *             so total Phase 1 duration never exceeds `drainTimeoutMs`.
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
const MAX_TIMER_MS = 2_147_483_647;

function settleInvoke(fn: () => Promise<void>): Promise<void> {
  try {
    return Promise.resolve(fn()).catch(() => undefined);
  } catch {
    return Promise.resolve();
  }
}

async function awaitWithinBudget(promise: Promise<void>, budgetMs: number): Promise<void> {
  if (budgetMs <= 0) {
    await Promise.race([promise, Promise.resolve()]);
    return;
  }
  let timer: ReturnType<typeof setTimeout> | undefined;
  const timeout = new Promise<void>((resolve) => {
    timer = setTimeout(resolve, budgetMs);
    timer.unref?.();
  });
  try {
    await Promise.race([promise, timeout]);
  } finally {
    if (timer !== undefined) clearTimeout(timer);
  }
}

export async function runGracefulShutdown(deps: ShutdownDeps): Promise<void> {
  deps.markShuttingDown();
  deps.stopPolling();

  const rawTimeout = deps.drainTimeoutMs ?? DEFAULT_DRAIN_TIMEOUT_MS;
  const drainTimeoutMs = Number.isFinite(rawTimeout)
    ? Math.min(Math.max(0, rawTimeout), MAX_TIMER_MS)
    : DEFAULT_DRAIN_TIMEOUT_MS;
  const deadline = Date.now() + drainTimeoutMs;

  await awaitWithinBudget(
    settleInvoke(() => deps.closeServer()),
    drainTimeoutMs,
  );

  const transportsDrain = settleInvoke(() => deps.closeTransports());
  const remainingMs = Math.max(0, deadline - Date.now());
  await awaitWithinBudget(transportsDrain, remainingMs);

  await Promise.allSettled([
    settleInvoke(() => deps.closeRevocationStore()),
    settleInvoke(() => deps.closeStorage()),
  ]);
}
