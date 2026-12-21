import { afterEach, beforeEach, describe, expect, test } from 'vitest';
import { createServer } from 'node:net';
import {
  ModbusSerialTransport,
  SharedModbusEndpoint,
  mapPointReads,
  type ModbusClientLike,
} from './modbus-serial-transport';
import { GateController, noopWriteMeter } from '../state/gate-controller';
import { startSimulator, type Simulator } from './simulator';

type FakeClient = ModbusClientLike & { closed: boolean; destroyed: boolean };

/** A controllable in-memory client used to test the socket lifecycle deterministically. */
function makeFakeClient(opts: { failReadOnce?: boolean; hangConnect?: boolean }): FakeClient {
  let failRead = opts.failReadOnce ?? false;
  const client: FakeClient = {
    closed: false,
    destroyed: false,
    connectTCP: () => (opts.hangConnect ? new Promise<void>(() => undefined) : Promise.resolve()),
    setID: () => undefined,
    setTimeout: () => undefined,
    readHoldingRegisters: async () => {
      if (failRead) {
        failRead = false;
        throw new Error('read fail');
      }
      return { data: [3] };
    },
    readCoils: async () => ({ data: [true, false, true] }),
    writeRegister: async () => undefined,
    writeCoil: async () => undefined,
    close: (cb: () => void) => {
      client.closed = true;
      cb();
    },
    destroy: (cb: () => void) => {
      client.closed = true;
      client.destroyed = true;
      cb();
    },
  };
  return client;
}

const cfg = { host: 'fake', port: 1, unitId: 1, timeoutMs: 100 };

describe('mapPointReads', () => {
  test('maps holding-register + coil block onto the four points', () => {
    expect(mapPointReads([3], [true, false, true])).toEqual({
      gateLevel: 3,
      horn: 1,
      doorSw: 0,
      gateCf: 1,
    });
  });

  test('throws "short Modbus read" when the holding register is missing', () => {
    expect(() => mapPointReads([], [true, false, true])).toThrow('short Modbus read');
  });

  test('throws "short Modbus read" when fewer than three coils came back', () => {
    expect(() => mapPointReads([3], [true, false])).toThrow('short Modbus read');
  });
});

describe('ModbusSerialTransport against an in-process Modbus simulator', () => {
  let sim: Simulator;
  let transport: ModbusSerialTransport;

  beforeEach(async () => {
    // Device state: Gate_Level(104)=3, Horn(15)=on, Door_SW(16)=open, GateCF(17)=on.
    sim = await startSimulator({
      holdingRegisters: { 104: 3, 108: 0 },
      coils: { 15: true, 16: false, 17: true },
      unitId: 1,
    });
    transport = new ModbusSerialTransport({
      host: '127.0.0.1',
      port: sim.port,
      unitId: 1,
      timeoutMs: 1_000,
    });
  });

  afterEach(async () => {
    await transport.close();
    await sim.close();
  });

  test('readAll maps holding register + coil block onto the four points', async () => {
    await transport.connect();
    expect(await transport.readAll()).toEqual({ gateLevel: 3, horn: 1, doorSw: 0, gateCf: 1 });
  });

  test('writeHoldingRegister actuates Op_gate (108) on the device', async () => {
    await transport.connect();
    await transport.writeHoldingRegister(108, 2);
    expect(sim.state.holdingRegisters.get(108)).toBe(2);
  });

  test('writeCoil actuates Horn (15) on the device', async () => {
    await transport.connect();
    await transport.writeCoil(15, false);
    expect(sim.state.coils.get(15)).toBe(false);
  });

  test('readAll auto-connects if connect() was not called explicitly', async () => {
    const fresh = new ModbusSerialTransport({
      host: '127.0.0.1',
      port: sim.port,
      unitId: 1,
      timeoutMs: 1_000,
    });
    try {
      expect((await fresh.readAll()).gateLevel).toBe(3);
    } finally {
      await fresh.close();
    }
  });
});

describe('ModbusSerialTransport socket lifecycle', () => {
  test('a refused TCP connection rejects instead of hanging during cleanup', async () => {
    const server = createServer();
    await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
    const address = server.address();
    if (!address || typeof address === 'string') {
      throw new Error('test TCP port unavailable');
    }
    await new Promise<void>((resolve, reject) =>
      server.close((error) => (error ? reject(error) : resolve())),
    );
    const transport = new ModbusSerialTransport({
      host: '127.0.0.1',
      port: address.port,
      unitId: 1,
      timeoutMs: 100,
    });

    let cleanupTimer: ReturnType<typeof setTimeout> | undefined;
    const result = await Promise.race([
      transport.readAll().then(
        () => 'unexpected-success',
        (error: unknown) => error,
      ),
      new Promise<string>((resolve) => {
        cleanupTimer = setTimeout(() => resolve('cleanup-timeout'), 2_000);
      }),
    ]).finally(() => clearTimeout(cleanupTimer));

    expect(result).toBeInstanceOf(Error);
  });

  test('destroys the client on a read failure and creates a fresh one next time', async () => {
    const created: FakeClient[] = [];
    const factory = (): ModbusClientLike => {
      const client = makeFakeClient({ failReadOnce: created.length === 0 });
      created.push(client);
      return client;
    };
    const transport = new ModbusSerialTransport(cfg, factory);

    await expect(transport.readAll()).rejects.toThrow('read fail');
    expect(created).toHaveLength(1);
    expect(created[0]?.closed).toBe(true);
    expect(created[0]?.destroyed).toBe(true);

    expect(await transport.readAll()).toEqual({ gateLevel: 3, horn: 1, doorSw: 0, gateCf: 1 });
    expect(created).toHaveLength(2); // a fresh client was created for the retry
  });

  test('reuses the same client across successful reads', async () => {
    const created: FakeClient[] = [];
    const transport = new ModbusSerialTransport(cfg, () => {
      const client = makeFakeClient({});
      created.push(client);
      return client;
    });

    await transport.readAll();
    await transport.readAll();
    expect(created).toHaveLength(1);
  });

  test('a hanging connect is bounded by the connect timeout', async () => {
    const created: FakeClient[] = [];
    const transport = new ModbusSerialTransport({ ...cfg, timeoutMs: 50 }, () => {
      const client = makeFakeClient({ hangConnect: true });
      created.push(client);
      return client;
    });

    await expect(transport.readAll()).rejects.toThrow('Modbus connect timeout');
    expect(created[0]?.closed).toBe(true);
    expect(created[0]?.destroyed).toBe(true);
  });
});

describe('ModbusSerialTransport multi-gate coils and SharedModbusEndpoint', () => {
  test('decodes permuted contiguous coils by address offset and non-contiguous coils via 3 single reads', async () => {
    const coilCalls: Array<[number, number]> = [];
    const client: ModbusClientLike = {
      connectTCP: async () => undefined,
      setID: () => undefined,
      setTimeout: () => undefined,
      readHoldingRegisters: async (addr) => ({ data: [addr === 204 ? 4 : 2] }),
      readCoils: async (addr, len) => {
        coilCalls.push([addr, len]);
        if (addr === 20 && len === 3) return { data: [false, true, true] }; // 20=doorSw(0), 21=gateCf(1), 22=horn(1)
        if (addr === 15 && len === 1) return { data: [true] }; // horn
        if (addr === 30 && len === 1) return { data: [false] }; // doorSw
        if (addr === 45 && len === 1) return { data: [true] }; // gateCf
        throw new Error(`unexpected readCoils(${addr}, ${len})`);
      },
      writeRegister: async () => undefined,
      writeCoil: async () => undefined,
      close: (cb) => cb(),
      destroy: (cb) => cb(),
    };

    const permuted = new ModbusSerialTransport(cfg, () => client, {
      gateLevel: 204,
      doorSw: 20,
      horn: 22,
      opGate: 208,
      gateCf: 21,
    });
    expect(await permuted.readAll()).toEqual({ gateLevel: 4, doorSw: 0, gateCf: 1, horn: 1 });
    expect(coilCalls).toEqual([[20, 3]]);

    coilCalls.length = 0;
    const sparse = new ModbusSerialTransport(cfg, () => client, {
      gateLevel: 104,
      horn: 15,
      doorSw: 30,
      opGate: 108,
      gateCf: 45,
    });
    expect(await sparse.readAll()).toEqual({ gateLevel: 2, horn: 1, doorSw: 0, gateCf: 1 });
    expect(coilCalls).toEqual([
      [15, 1],
      [30, 1],
      [45, 1],
    ]);
  });

  test('SharedModbusEndpoint sets unitId and timeoutMs per op, shares one socket, and drains on close()', async () => {
    const events: string[] = [];
    let destroyed = 0;
    let releaseWrite!: () => void;
    const writeBlocked = new Promise<void>((resolve) => {
      releaseWrite = resolve;
    });
    const client: ModbusClientLike = {
      connectTCP: async () => {
        events.push('connect');
      },
      setID: (id) => events.push(`id:${id}`),
      setTimeout: (ms) => events.push(`timeout:${ms}`),
      readHoldingRegisters: async () => {
        events.push('readHR');
        return { data: [2] };
      },
      readCoils: async () => ({ data: [false, true, false] }),
      writeRegister: async () => {
        events.push('write:start');
        await writeBlocked;
        events.push('write:end');
      },
      writeCoil: async () => undefined,
      close: (cb) => cb(),
      destroy: (cb) => {
        destroyed += 1;
        events.push('destroy');
        cb();
      },
    };

    const endpoint = new SharedModbusEndpoint({ host: '127.0.0.1', port: 502 }, () => client);
    const t1 = new ModbusSerialTransport(
      { host: '127.0.0.1', port: 502, unitId: 1, timeoutMs: 800 },
      undefined,
      undefined,
      endpoint,
    );
    const t2 = new ModbusSerialTransport(
      { host: '127.0.0.1', port: 502, unitId: 2, timeoutMs: 3500 },
      undefined,
      undefined,
      endpoint,
    );

    const writePromise = t1.writeHoldingRegister(108, 3);
    await new Promise<void>((resolve) => setTimeout(resolve, 10));
    const closePromise = Promise.all([t1.close(), t2.close()]);
    expect(destroyed).toBe(0);
    releaseWrite();
    await writePromise;
    await closePromise;

    expect(destroyed).toBe(1);
    expect(events.indexOf('write:end')).toBeLessThan(events.indexOf('destroy'));
    expect(events).toContain('id:1');
    expect(events).toContain('timeout:800');
    await expect(t2.readAll()).rejects.toThrow('Modbus transport closed');
  });

  test('SharedModbusEndpoint applies caller unitId and timeoutMs across alternating gates', async () => {
    const events: string[] = [];
    const client: ModbusClientLike = {
      connectTCP: async () => undefined,
      setID: (id) => events.push(`id:${id}`),
      setTimeout: (ms) => events.push(`timeout:${ms}`),
      readHoldingRegisters: async () => ({ data: [2] }),
      readCoils: async () => ({ data: [false, true, false] }),
      writeRegister: async () => undefined,
      writeCoil: async () => undefined,
      close: (cb) => cb(),
      destroy: (cb) => cb(),
    };
    const endpoint = new SharedModbusEndpoint({ host: '127.0.0.1', port: 502 }, () => client);
    const t1 = new ModbusSerialTransport(
      { host: '127.0.0.1', port: 502, unitId: 1, timeoutMs: 800 },
      undefined,
      undefined,
      endpoint,
    );
    const t2 = new ModbusSerialTransport(
      { host: '127.0.0.1', port: 502, unitId: 2, timeoutMs: 3500 },
      undefined,
      undefined,
      endpoint,
    );
    await t1.readAll();
    await t2.readAll();
    expect(events).toContain('id:1');
    expect(events).toContain('timeout:800');
    expect(events).toContain('id:2');
    expect(events).toContain('timeout:3500');
  });

  test('two GateControllers sharing one SharedModbusEndpoint serialize writes + polls without deadlocking or interleaving', async () => {
    const ops: string[] = [];
    let currentUnit = 0;
    const wait = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));
    const client: ModbusClientLike = {
      connectTCP: async () => undefined,
      setID: (id) => {
        currentUnit = id;
      },
      setTimeout: () => undefined,
      readHoldingRegisters: async (addr) => {
        ops.push(`u${currentUnit}:readHR:${addr}:start`);
        await wait(2);
        ops.push(`u${currentUnit}:readHR:${addr}:end`);
        return { data: [2] };
      },
      readCoils: async (addr) => {
        ops.push(`u${currentUnit}:readCoils:${addr}:start`);
        await wait(2);
        ops.push(`u${currentUnit}:readCoils:${addr}:end`);
        return { data: [false, true, false] };
      },
      writeRegister: async (addr, val) => {
        ops.push(`u${currentUnit}:writeHR:${addr}=${val}:start`);
        await wait(2);
        ops.push(`u${currentUnit}:writeHR:${addr}=${val}:end`);
      },
      writeCoil: async (addr, val) => {
        ops.push(`u${currentUnit}:writeCoil:${addr}=${val}:start`);
        await wait(2);
        ops.push(`u${currentUnit}:writeCoil:${addr}=${val}:end`);
      },
      close: (cb) => cb(),
      destroy: (cb) => cb(),
    };
    const shared = new SharedModbusEndpoint({ host: '127.0.0.1', port: 502 }, () => client);
    const t1 = new ModbusSerialTransport(
      { host: '127.0.0.1', port: 502, unitId: 1, timeoutMs: 1_000 },
      undefined,
      { gateLevel: 104, doorSw: 16, horn: 15, opGate: 108, gateCf: 17 },
      shared,
    );
    const t2 = new ModbusSerialTransport(
      { host: '127.0.0.1', port: 502, unitId: 2, timeoutMs: 1_000 },
      undefined,
      { gateLevel: 204, doorSw: 20, horn: 22, opGate: 208, gateCf: 21 },
      shared,
    );
    const thresholds = { staleAfterMs: 10_000, offlineAfterMs: 20_000 };
    const c1 = new GateController({
      transport: t1,
      thresholds,
      intervalMs: 3_000,
      now: () => 1_000,
      queue: shared.mutex,
      writeMeter: noopWriteMeter,
    });
    const c2 = new GateController({
      transport: t2,
      thresholds,
      intervalMs: 3_000,
      now: () => 1_000,
      queue: shared.mutex,
      writeMeter: noopWriteMeter,
    });

    await Promise.all([
      c1.executeWrites(
        [
          { kind: 'writeHoldingRegister', point: 'Op_gate', address: 108, value: 3 },
          { kind: 'writeCoil', point: 'GateCF', address: 17, value: 1 },
        ],
        'operator',
      ),
      c2.poll(),
    ]);

    const firstU1 = ops.findIndex((entry) => entry.startsWith('u1:'));
    const lastU1 = ops.reduce((idx, entry, i) => (entry.startsWith('u1:') ? i : idx), -1);
    expect(firstU1).toBeGreaterThanOrEqual(0);
    expect(lastU1).toBeGreaterThan(firstU1);
    expect(ops.some((entry) => entry.startsWith('u2:'))).toBe(true);
    const betweenU1 = ops.slice(firstU1, lastU1 + 1);
    expect(betweenU1.every((entry) => entry.startsWith('u1:'))).toBe(true);
    await shared.close();
  });

  test('falls back to 3 single-coil reads when distinctCoils is false even if maxCoil - minCoil === 2', async () => {
    const coilCalls: Array<[number, number]> = [];
    const client: ModbusClientLike = {
      connectTCP: async () => undefined,
      setID: () => undefined,
      setTimeout: () => undefined,
      readHoldingRegisters: async () => ({ data: [3] }),
      readCoils: async (address, length) => {
        coilCalls.push([address, length]);
        return { data: [address === 15] };
      },
      writeRegister: async () => undefined,
      writeCoil: async () => undefined,
      close: (cb) => cb(),
      destroy: (cb) => cb(),
    };
    const transport = new ModbusSerialTransport(
      { host: '127.0.0.1', port: 502, unitId: 1, timeoutMs: 1_000 },
      () => client,
      { gateLevel: 104, horn: 15, doorSw: 15, opGate: 108, gateCf: 17 },
    );
    try {
      const reading = await transport.readAll();
      expect(coilCalls).toEqual([
        [15, 1],
        [15, 1],
        [17, 1],
      ]);
      expect(reading).toEqual({ gateLevel: 3, horn: 1, doorSw: 1, gateCf: 0 });
    } finally {
      await transport.close();
    }
  });
});
