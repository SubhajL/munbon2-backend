import { EventEmitter } from 'events';
import type { Pool, PoolClient, QueryResult } from 'pg';
import { describe, expect, it, vi } from 'vitest';

import {
  ReadinessProbeTimeoutError,
  createCoalescedReadinessProbe,
  createDatabaseReadinessProbe,
} from './readiness';

type FakeClient = EventEmitter & {
  query: ReturnType<typeof vi.fn>;
  release: ReturnType<typeof vi.fn>;
};

function makeFakeClient(handler: (sql: string) => Promise<Partial<QueryResult>>): FakeClient {
  const emitter = new EventEmitter() as FakeClient;
  emitter.query = vi.fn((sql: string) => handler(sql));
  emitter.release = vi.fn();
  return emitter;
}

describe('createCoalescedReadinessProbe', () => {
  it('coalesces concurrent readiness probes into one in-flight execution', async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const inner = vi.fn(async () => {
      await gate;
      return true;
    });
    const probe = createCoalescedReadinessProbe(inner);

    const p1 = probe();
    const p2 = probe();
    const p3 = probe();
    expect(inner).toHaveBeenCalledTimes(1);

    release();
    expect(await Promise.all([p1, p2, p3])).toEqual([true, true, true]);
    expect(inner).toHaveBeenCalledTimes(1);

    // Subsequent call after settlement runs fresh
    expect(await probe()).toBe(true);
    expect(inner).toHaveBeenCalledTimes(2);
  });

  it('catches rejected inner probes and returns false', async () => {
    const probe = createCoalescedReadinessProbe(async () => {
      throw new Error('redis down');
    });
    expect(await probe()).toBe(false);
  });
});

describe('createDatabaseReadinessProbe', () => {
  it('immediately destroys PoolClient on SELECT 1 timeout and avoids leaking pool slots', async () => {
    let resolveQuery!: (res: Partial<QueryResult>) => void;
    const hangingClient = makeFakeClient(
      () =>
        new Promise<Partial<QueryResult>>((resolve) => {
          resolveQuery = resolve;
        }),
    );
    const pool = {
      connect: vi.fn(async () => hangingClient as unknown as PoolClient),
    } as unknown as Pool;

    const probe = createDatabaseReadinessProbe(pool, 20);
    const [r1, r2] = await Promise.all([probe(), probe()]);
    expect([r1, r2]).toEqual([false, false]);
    expect(pool.connect).toHaveBeenCalledTimes(1);
    // Destroyed immediately on timeout (before query ever settles)
    expect(hangingClient.release).toHaveBeenCalledTimes(1);
    expect(hangingClient.release).toHaveBeenCalledWith(expect.any(ReadinessProbeTimeoutError));

    resolveQuery({ rows: [{ '?column?': 1 }] });
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(hangingClient.release).toHaveBeenCalledTimes(1);
  });

  it('destroys a late-resolving PoolClient when pool.connect() times out', async () => {
    let resolveConnect!: (client: PoolClient) => void;
    const lateClient = makeFakeClient(async () => ({ rows: [] }));
    const pool = {
      connect: vi.fn(
        () =>
          new Promise<PoolClient>((resolve) => {
            resolveConnect = resolve;
          }),
      ),
    } as unknown as Pool;

    const probe = createDatabaseReadinessProbe(pool, 20);
    expect(await probe()).toBe(false);

    resolveConnect(lateClient as unknown as PoolClient);
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(lateClient.release).toHaveBeenCalledWith(expect.any(ReadinessProbeTimeoutError));
  });

  it('releases client cleanly on healthy SELECT 1 and destroys on client error', async () => {
    const healthyClient = makeFakeClient(async () => ({ rows: [{ '?column?': 1 }] }));
    const healthyPool = {
      connect: vi.fn(async () => healthyClient as unknown as PoolClient),
    } as unknown as Pool;

    const healthyProbe = createDatabaseReadinessProbe(healthyPool, 1_000);
    expect(await healthyProbe()).toBe(true);
    expect(healthyClient.release).toHaveBeenCalledWith();

    let erroredClient!: FakeClient;
    const errorPool = {
      connect: vi.fn(async () => {
        erroredClient = makeFakeClient(async () => {
          erroredClient.emit('error', new Error('socket dropped'));
          return { rows: [{ '?column?': 1 }] };
        });
        return erroredClient as unknown as PoolClient;
      }),
    } as unknown as Pool;

    const errorProbe = createDatabaseReadinessProbe(errorPool, 1_000);
    expect(await errorProbe()).toBe(false);
    expect(erroredClient.release).toHaveBeenCalledWith(expect.any(Error));
  });
});
