import { describe, expect, test, vi } from 'vitest';
import { runGracefulShutdown } from './shutdown';

describe('runGracefulShutdown', () => {
  test('drains HTTP server BEFORE closing Modbus transports, and both BEFORE closing revocation store or Postgres pool', async () => {
    const events: string[] = [];
    let releaseTransport!: () => void;
    let releaseServer!: () => void;
    const transportDone = new Promise<void>((resolve) => {
      releaseTransport = resolve;
    });
    const serverDone = new Promise<void>((resolve) => {
      releaseServer = resolve;
    });

    const shutdown = runGracefulShutdown({
      markShuttingDown: () => events.push('markShuttingDown'),
      stopPolling: () => events.push('stopPolling'),
      closeServer: async () => {
        events.push('closeServer:start');
        await serverDone;
        events.push('closeServer:end');
      },
      closeTransports: async () => {
        events.push('closeTransports:start');
        await transportDone;
        events.push('closeTransports:end');
      },
      closeRevocationStore: async () => {
        events.push('closeRevocationStore');
      },
      closeStorage: async () => {
        events.push('closeStorage');
      },
      drainTimeoutMs: 5_000,
    });

    await new Promise<void>((resolve) => setTimeout(resolve, 10));
    expect(events).toContain('closeServer:start');
    expect(events).not.toContain('closeTransports:start');
    expect(events).not.toContain('closeStorage');
    expect(events).not.toContain('closeRevocationStore');

    releaseServer();
    await new Promise<void>((resolve) => setTimeout(resolve, 10));
    expect(events).toContain('closeServer:end');
    expect(events).toContain('closeTransports:start');
    expect(events).not.toContain('closeStorage');
    expect(events).not.toContain('closeRevocationStore');

    releaseTransport();
    await shutdown;

    expect(events.indexOf('closeServer:end')).toBeLessThan(events.indexOf('closeTransports:start'));
    expect(events.indexOf('closeTransports:end')).toBeLessThan(events.indexOf('closeStorage'));
    expect(events.indexOf('closeTransports:end')).toBeLessThan(
      events.indexOf('closeRevocationStore'),
    );
  });

  test('bounds drain wait and still invokes closeTransports and closes storage on closeServer timeout', async () => {
    let transportsCalled = false;
    let storageClosed = false;
    const start = Date.now();
    await runGracefulShutdown({
      markShuttingDown: () => undefined,
      stopPolling: () => undefined,
      closeServer: () => new Promise<void>(() => undefined),
      closeTransports: () => {
        transportsCalled = true;
        return new Promise<void>(() => undefined);
      },
      closeRevocationStore: async () => undefined,
      closeStorage: async () => {
        storageClosed = true;
      },
      drainTimeoutMs: 20,
    });
    expect(transportsCalled).toBe(true);
    expect(storageClosed).toBe(true);
    expect(Date.now() - start).toBeLessThan(500);
  });

  test('shares remaining drainTimeoutMs budget with closeTransports after partial closeServer wait', async () => {
    vi.useFakeTimers();
    try {
      let storageClosed = false;
      let transportsStarted = false;
      const start = Date.now();
      const shutdown = runGracefulShutdown({
        markShuttingDown: () => undefined,
        stopPolling: () => undefined,
        closeServer: () => new Promise<void>((resolve) => setTimeout(resolve, 60)),
        closeTransports: () => {
          transportsStarted = true;
          return new Promise<void>(() => undefined);
        },
        closeRevocationStore: async () => undefined,
        closeStorage: async () => {
          storageClosed = true;
        },
        drainTimeoutMs: 100,
      });

      await vi.advanceTimersByTimeAsync(59);
      expect(transportsStarted).toBe(false);
      await vi.advanceTimersByTimeAsync(1);
      expect(transportsStarted).toBe(true);
      expect(storageClosed).toBe(false);

      // Only 40 ms remain on the shared 100 ms budget (not another 100 ms).
      await vi.advanceTimersByTimeAsync(39);
      expect(storageClosed).toBe(false);
      await vi.advanceTimersByTimeAsync(1);
      await shutdown;
      expect(storageClosed).toBe(true);
      expect(Date.now() - start).toBe(100);
    } finally {
      vi.useRealTimers();
    }
  });

  test('isolates sync throws and async rejections (including post-timeout) while preserving method binding', async () => {
    let rejectLate!: (err: Error) => void;
    let transportsCalled = false;
    let storageClosed = false;
    const deps = {
      tag: 'ok',
      markShuttingDown: () => undefined,
      stopPolling: () => undefined,
      closeServer() {
        if (this.tag !== 'ok') throw new Error('lost this binding');
        return new Promise<void>((_, reject) => {
          rejectLate = reject;
        });
      },
      closeTransports() {
        transportsCalled = this.tag === 'ok';
        throw new Error('sync transport error');
      },
      closeRevocationStore() {
        throw new Error('sync revocation error');
      },
      async closeStorage() {
        storageClosed = true;
      },
      drainTimeoutMs: 10,
    };

    await runGracefulShutdown(deps);
    rejectLate(new Error('late server rejection'));
    await new Promise<void>((resolve) => setTimeout(resolve, 10));

    expect(transportsCalled).toBe(true);
    expect(storageClosed).toBe(true);
  });

  test('handles zero, negative, and non-finite drainTimeoutMs safely', async () => {
    for (const drainTimeoutMs of [0, -5]) {
      let transportsCalled = false;
      let storageClosed = false;
      await runGracefulShutdown({
        markShuttingDown: () => undefined,
        stopPolling: () => undefined,
        closeServer: () => new Promise<void>(() => undefined),
        closeTransports: () => {
          transportsCalled = true;
          return new Promise<void>(() => undefined);
        },
        closeRevocationStore: async () => undefined,
        closeStorage: async () => {
          storageClosed = true;
        },
        drainTimeoutMs,
      });
      expect(transportsCalled).toBe(true);
      expect(storageClosed).toBe(true);
    }

    vi.useFakeTimers();
    try {
      let storageClosed = false;
      const shutdown = runGracefulShutdown({
        markShuttingDown: () => undefined,
        stopPolling: () => undefined,
        closeServer: () => new Promise<void>(() => undefined),
        closeTransports: () => new Promise<void>(() => undefined),
        closeRevocationStore: async () => undefined,
        closeStorage: async () => {
          storageClosed = true;
        },
        drainTimeoutMs: Number.NaN,
      });
      await vi.advanceTimersByTimeAsync(9_999);
      expect(storageClosed).toBe(false);
      await vi.advanceTimersByTimeAsync(1);
      await shutdown;
      expect(storageClosed).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });
});
