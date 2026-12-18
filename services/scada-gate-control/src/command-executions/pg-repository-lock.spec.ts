import { EventEmitter } from 'events';
import type { Pool, PoolClient, QueryResult } from 'pg';
import { describe, expect, it, vi } from 'vitest';

import { ExecutionLockTimeoutError, KeyedExecutionQueue } from './keyed-lock';
import { PostgresCommandExecutionRepository, advisoryLockKeys } from './pg-repository';

type FakeClient = EventEmitter & {
  query: ReturnType<typeof vi.fn>;
  release: ReturnType<typeof vi.fn>;
};

function makeFakeClient(
  handler: (sql: string, params?: unknown[]) => Promise<Partial<QueryResult>>,
): FakeClient {
  const emitter = new EventEmitter() as FakeClient;
  emitter.query = vi.fn((sql: string, params?: unknown[]) => handler(sql, params));
  emitter.release = vi.fn();
  return emitter;
}

describe('advisoryLockKeys', () => {
  it('derives deterministic signed 32-bit Postgres int4 keys', () => {
    const keysA = advisoryLockKeys('campaign-gate-seq-1');
    const keysB = advisoryLockKeys('campaign-gate-seq-1');
    const keysOther = advisoryLockKeys('campaign-gate-seq-2');
    expect(keysA).toEqual(keysB);
    expect(keysA).not.toEqual(keysOther);
    for (const k of [...keysA, ...keysOther]) {
      expect(Number.isInteger(k)).toBe(true);
      expect(k).toBeGreaterThanOrEqual(-2_147_483_648);
      expect(k).toBeLessThanOrEqual(2_147_483_647);
    }
  });
});

describe('KeyedExecutionQueue', () => {
  it('serializes same-key tasks without blocking different keys', async () => {
    const queue = new KeyedExecutionQueue();
    const events: string[] = [];
    let releaseA!: () => void;
    const gateA = new Promise<void>((resolve) => {
      releaseA = resolve;
    });

    const pA = queue.run('key-1', 1_000, async () => {
      events.push('a-start');
      await gateA;
      events.push('a-end');
      return 'A';
    });
    const pOther = queue.run('key-2', 1_000, async () => {
      events.push('other');
      return 'OTHER';
    });
    const pB = queue.run('key-1', 1_000, async () => {
      events.push('b-start');
      return 'B';
    });

    expect(await pOther).toBe('OTHER');
    expect(events).toEqual(['a-start', 'other']);
    releaseA();
    expect(await Promise.all([pA, pB])).toEqual(['A', 'B']);
    expect(events).toEqual(['a-start', 'other', 'a-end', 'b-start']);
  });

  it('on waiter timeout: rejects without running fn, keeps downstream waiter blocked until active holder finishes', async () => {
    const queue = new KeyedExecutionQueue();
    const events: string[] = [];
    let releaseA!: () => void;
    const gateA = new Promise<void>((resolve) => {
      releaseA = resolve;
    });

    const pA = queue.run('key-1', 1_000, async () => {
      events.push('a-start');
      await gateA;
      events.push('a-end');
      return 'A';
    });

    const waiterBFn = vi.fn(async () => {
      events.push('b-ran-unexpectedly');
      return 'B';
    });
    const pB = queue.run('key-1', 20, waiterBFn);

    const pC = queue.run('key-1', 1_000, async () => {
      events.push('c-start');
      return 'C';
    });

    await expect(pB).rejects.toBeInstanceOf(ExecutionLockTimeoutError);
    // Yield after B timed out — C MUST NOT start while A is still active!
    await new Promise((resolve) => setTimeout(resolve, 25));
    expect(events).toEqual(['a-start']);
    expect(waiterBFn).not.toHaveBeenCalled();

    releaseA();
    expect(await Promise.all([pA, pC])).toEqual(['A', 'C']);
    expect(waiterBFn).not.toHaveBeenCalled();
    expect(events).toEqual(['a-start', 'a-end', 'c-start']);
  });
});

describe('PostgresCommandExecutionRepository.withIdempotencyLock', () => {
  it('retries pg_try_advisory_lock (releasing client between retries), routes repo queries through locked client, and unlocks cleanly', async () => {
    let lockAttempts = 0;
    const clients: FakeClient[] = [];
    const poolQuery = vi.fn();

    const pool = {
      connect: vi.fn(async () => {
        const client = makeFakeClient(async (sql) => {
          if (sql.includes('pg_try_advisory_lock')) {
            lockAttempts += 1;
            return { rows: [{ acquired: lockAttempts >= 2 }] };
          }
          if (sql.includes('pg_advisory_unlock')) {
            return { rows: [{ unlocked: true }] };
          }
          if (sql.includes('FROM scada_command_execution_reservations')) {
            return { rows: [] };
          }
          return { rows: [] };
        });
        clients.push(client);
        return client as unknown as PoolClient;
      }),
      query: poolQuery,
    } as unknown as Pool;

    const repo = new PostgresCommandExecutionRepository(pool, {
      lockTimeoutMs: 1_000,
      lockPollIntervalMs: 5,
    });

    const result = await repo.withIdempotencyLock('idem-key-1', async () => {
      const existing = await repo.getReservation('idem-key-1');
      expect(existing).toBeNull();
      return 'done';
    });

    expect(result).toBe('done');
    expect(lockAttempts).toBe(2);
    expect(clients).toHaveLength(2);
    // First client returned cleanly before sleep
    expect(clients[0]!.release).toHaveBeenCalledWith();
    // Second client ran getReservation AND pg_advisory_unlock, then released cleanly
    expect(clients[1]!.query).toHaveBeenCalledWith(
      expect.stringContaining('FROM scada_command_execution_reservations'),
      ['idem-key-1'],
    );
    expect(clients[1]!.query).toHaveBeenCalledWith(
      'SELECT pg_advisory_unlock($1::int4, $2::int4) AS unlocked',
      [...advisoryLockKeys('idem-key-1')],
    );
    expect(clients[1]!.release).toHaveBeenCalledWith();
    // pool.query was NEVER called while lock was held (prevents pool self-deadlock)
    expect(poolQuery).not.toHaveBeenCalled();
  });

  it('catches checked-out PoolClient error events without crashing and destroys the client on release', async () => {
    let activeClient!: FakeClient;
    const pool = {
      connect: vi.fn(async () => {
        activeClient = makeFakeClient(async (sql) => {
          if (sql.includes('pg_try_advisory_lock')) return { rows: [{ acquired: true }] };
          return { rows: [] };
        });
        return activeClient as unknown as PoolClient;
      }),
      query: vi.fn(),
    } as unknown as Pool;

    const repo = new PostgresCommandExecutionRepository(pool, { lockTimeoutMs: 1_000 });
    await repo.withIdempotencyLock('idem-drop', async () => {
      activeClient.emit('error', new Error('connection terminated unexpectedly'));
    });

    expect(activeClient.release).toHaveBeenCalledWith(expect.any(Error));
    expect(activeClient.query).not.toHaveBeenCalledWith(
      expect.stringContaining('pg_advisory_unlock'),
      expect.anything(),
    );
  });

  it('destroys the PoolClient when pg_advisory_unlock returns false or throws', async () => {
    for (const mode of ['false', 'throw'] as const) {
      let activeClient!: FakeClient;
      const pool = {
        connect: vi.fn(async () => {
          activeClient = makeFakeClient(async (sql) => {
            if (sql.includes('pg_try_advisory_lock')) return { rows: [{ acquired: true }] };
            if (sql.includes('pg_advisory_unlock')) {
              if (mode === 'throw') throw new Error('unlock failed');
              return { rows: [{ unlocked: false }] };
            }
            return { rows: [] };
          });
          return activeClient as unknown as PoolClient;
        }),
        query: vi.fn(),
      } as unknown as Pool;

      const repo = new PostgresCommandExecutionRepository(pool, { lockTimeoutMs: 1_000 });
      await repo.withIdempotencyLock(`idem-unlock-${mode}`, async () => 'ok');
      expect(activeClient.release).toHaveBeenCalledWith(expect.any(Error));
    }
  });

  it('destroys a late-resolving PoolClient when pool.connect() exceeds lockTimeoutMs', async () => {
    let resolveConnect!: (client: PoolClient) => void;
    const lateClient = makeFakeClient(async () => ({ rows: [] }));
    const pool = {
      connect: vi.fn(
        () =>
          new Promise<PoolClient>((resolve) => {
            resolveConnect = resolve;
          }),
      ),
      query: vi.fn(),
    } as unknown as Pool;

    const repo = new PostgresCommandExecutionRepository(pool, { lockTimeoutMs: 20 });
    await expect(repo.withIdempotencyLock('idem-connect-timeout', async () => 'x')).rejects.toThrow(
      ExecutionLockTimeoutError,
    );

    resolveConnect(lateClient as unknown as PoolClient);
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(lateClient.release).toHaveBeenCalledWith(expect.any(ExecutionLockTimeoutError));
  });

  it('immediately destroys the PoolClient when pg_try_advisory_lock exceeds lockTimeoutMs and never double-releases', async () => {
    let resolveLockQuery!: (res: Partial<QueryResult>) => void;
    const hangingClient = makeFakeClient(
      () =>
        new Promise<Partial<QueryResult>>((resolve) => {
          resolveLockQuery = resolve;
        }),
    );
    const pool = {
      connect: vi.fn(async () => hangingClient as unknown as PoolClient),
      query: vi.fn(),
    } as unknown as Pool;

    const repo = new PostgresCommandExecutionRepository(pool, { lockTimeoutMs: 20 });
    let caught: unknown;
    try {
      await repo.withIdempotencyLock('sensitive-key-never-echoed', async () => 'x');
    } catch (error) {
      caught = error;
    }
    expect(caught).toBeInstanceOf(ExecutionLockTimeoutError);
    expect((caught as Error).message).not.toContain('sensitive-key-never-echoed');
    // Immediately destroyed on timeout — before query ever settles
    expect(hangingClient.release).toHaveBeenCalledTimes(1);
    expect(hangingClient.release).toHaveBeenCalledWith(expect.any(ExecutionLockTimeoutError));

    resolveLockQuery({ rows: [{ acquired: true }] });
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(hangingClient.release).toHaveBeenCalledTimes(1);
  });

  it('bounds pg_advisory_unlock in finally so a hung socket destroys the client without wedging the key', async () => {
    let callCount = 0;
    const clients: FakeClient[] = [];
    const pool = {
      connect: vi.fn(async () => {
        callCount += 1;
        const idx = callCount;
        const client = makeFakeClient((sql) => {
          if (sql.includes('pg_try_advisory_lock')) {
            return Promise.resolve({ rows: [{ acquired: true }] });
          }
          if (sql.includes('pg_advisory_unlock')) {
            if (idx === 1) {
              return new Promise<Partial<QueryResult>>(() => undefined); // never settles
            }
            return Promise.resolve({ rows: [{ unlocked: true }] });
          }
          return Promise.resolve({ rows: [] });
        });
        clients.push(client);
        return client as unknown as PoolClient;
      }),
      query: vi.fn(),
    } as unknown as Pool;

    const repo = new PostgresCommandExecutionRepository(pool, {
      lockTimeoutMs: 500,
      unlockTimeoutMs: 25,
    });

    const first = await repo.withIdempotencyLock('idem-unlock-hang', async () => 'committed');
    expect(first).toBe('committed');
    expect(clients[0]!.release).toHaveBeenCalledTimes(1);
    expect(clients[0]!.release).toHaveBeenCalledWith(expect.any(ExecutionLockTimeoutError));

    // Key is NOT wedged: second acquisition succeeds immediately
    const second = await repo.withIdempotencyLock('idem-unlock-hang', async () => 'replayed');
    expect(second).toBe('replayed');
    expect(clients[1]!.release).toHaveBeenCalledWith();
  });
});
