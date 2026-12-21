import { describe, expect, test } from 'vitest';
import { runGracefulShutdown } from './shutdown';

describe('runGracefulShutdown', () => {
  test('drains HTTP server and Modbus transports BEFORE closing revocation store or Postgres pool', async () => {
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
    expect(events).not.toContain('closeStorage');
    expect(events).not.toContain('closeRevocationStore');

    releaseTransport();
    await new Promise<void>((resolve) => setTimeout(resolve, 10));
    expect(events).not.toContain('closeStorage');

    releaseServer();
    await shutdown;

    expect(events.indexOf('closeTransports:end')).toBeLessThan(events.indexOf('closeStorage'));
    expect(events.indexOf('closeServer:end')).toBeLessThan(events.indexOf('closeStorage'));
    expect(events).toContain('closeRevocationStore');
  });

  test('bounds drain wait and still closes storage on timeout', async () => {
    let storageClosed = false;
    await runGracefulShutdown({
      markShuttingDown: () => undefined,
      stopPolling: () => undefined,
      closeServer: () => new Promise<void>(() => undefined),
      closeTransports: () => new Promise<void>(() => undefined),
      closeRevocationStore: async () => undefined,
      closeStorage: async () => {
        storageClosed = true;
      },
      drainTimeoutMs: 20,
    });
    expect(storageClosed).toBe(true);
  });
});
