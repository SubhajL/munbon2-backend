import type { Pool, PoolClient } from 'pg';

export class ReadinessProbeTimeoutError extends Error {
  constructor(message = 'readiness probe timed out') {
    super(message);
    this.name = 'ReadinessProbeTimeoutError';
  }
}

/**
 * Wraps an async readiness probe in single-flight coalescing so concurrent `/ready`
 * requests share one in-flight probe instead of opening unbounded sockets/queries.
 */
export function createCoalescedReadinessProbe(
  probe: () => Promise<boolean>,
): () => Promise<boolean> {
  let inFlight: Promise<boolean> | null = null;
  return () => {
    if (inFlight) return inFlight;
    const run = probe()
      .catch(() => false)
      .finally(() => {
        inFlight = null;
      });
    inFlight = run;
    return run;
  };
}

function connectClientWithDeadline(pool: Pool, timeoutMs: number): Promise<PoolClient> {
  if (timeoutMs <= 0) {
    return Promise.reject(new ReadinessProbeTimeoutError());
  }
  return new Promise<PoolClient>((resolve, reject) => {
    let settled = false;
    const timer = setTimeout(() => {
      if (settled) return;
      settled = true;
      reject(new ReadinessProbeTimeoutError());
    }, timeoutMs);

    pool.connect().then(
      (client) => {
        if (settled) {
          client.on('error', () => undefined);
          client.release(new ReadinessProbeTimeoutError());
          return;
        }
        settled = true;
        clearTimeout(timer);
        resolve(client);
      },
      (err) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        reject(err);
      },
    );
  });
}

function runSelectOneWithDeadline(
  client: PoolClient,
  timeoutMs: number,
  onTimeout: () => void,
): Promise<boolean> {
  if (timeoutMs <= 0) {
    onTimeout();
    return Promise.resolve(false);
  }
  return new Promise<boolean>((resolve) => {
    let settled = false;
    const timer = setTimeout(() => {
      if (settled) return;
      settled = true;
      onTimeout();
      resolve(false);
    }, timeoutMs);

    client.query('SELECT 1').then(
      () => {
        if (settled) {
          onTimeout();
          return;
        }
        settled = true;
        clearTimeout(timer);
        resolve(true);
      },
      () => {
        if (settled) {
          onTimeout();
          return;
        }
        settled = true;
        clearTimeout(timer);
        resolve(false);
      },
    );
  });
}

/**
 * Bounded, single-flight Postgres readiness probe that destroys timed-out clients
 * immediately (`client.release(err)` -> `stream.destroy()`), preventing public `/ready`
 * scrapes from leaking pool slots or exhausting the shared Postgres pool during DB stalls.
 */
export function createDatabaseReadinessProbe(
  pool: Pool,
  timeoutMs: number,
): () => Promise<boolean> {
  return createCoalescedReadinessProbe(async () => {
    const deadlineMs = Date.now() + timeoutMs;
    let client: PoolClient;
    try {
      client = await connectClientWithDeadline(pool, deadlineMs - Date.now());
    } catch {
      return false;
    }

    let clientError: Error | null = null;
    let released = false;
    const onClientError = (err: Error): void => {
      clientError = err;
    };
    client.on('error', onClientError);

    const releaseHealthy = (): void => {
      if (released) return;
      released = true;
      client.off('error', onClientError);
      client.release();
    };

    const destroyClient = (err: Error): void => {
      if (released) return;
      released = true;
      client.off('error', onClientError);
      client.on('error', () => undefined);
      client.release(err);
    };

    const ok = await runSelectOneWithDeadline(client, deadlineMs - Date.now(), () =>
      destroyClient(new ReadinessProbeTimeoutError()),
    );

    if (ok && !clientError) {
      releaseHealthy();
      return true;
    }
    destroyClient(clientError ?? new ReadinessProbeTimeoutError());
    return false;
  });
}
