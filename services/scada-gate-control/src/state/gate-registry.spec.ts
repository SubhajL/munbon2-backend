import { describe, expect, test, vi } from 'vitest';
import { DEFAULT_GATE_REGISTERS } from '../domain/registers';
import { InMemoryAuditRepository } from '../audit/memory-repository';
import { CommandService } from '../services/command-service';
import { GateController, noopWriteMeter } from './gate-controller';
import { GateRegistry } from './gate-registry';
import type { ModbusTransport, PointReads } from '../transport/types';

function fakeTransport(reads: PointReads): ModbusTransport {
  return {
    connect: vi.fn(async () => undefined),
    readAll: vi.fn(async () => reads),
    writeHoldingRegister: vi.fn(async () => undefined),
    writeCoil: vi.fn(async () => undefined),
    close: vi.fn(async () => undefined),
  };
}

describe('GateRegistry', () => {
  test('manages multi-gate lookups, site summaries, canonical snapshots, and readiness', async () => {
    const thresholds = { staleAfterMs: 10_000, offlineAfterMs: 20_000 };
    const t1 = fakeTransport({ gateLevel: 2, doorSw: 1, horn: 0, gateCf: 0 });
    const t2 = fakeTransport({ gateLevel: 3, doorSw: 0, horn: 1, gateCf: 0 });
    const c1 = new GateController({
      transport: t1,
      thresholds,
      intervalMs: 3_000,
      now: () => 1_000,
      writeMeter: noopWriteMeter,
    });
    const c2 = new GateController({
      transport: t2,
      thresholds,
      intervalMs: 3_000,
      now: () => 1_000,
      writeMeter: noopWriteMeter,
    });
    const audit = new InMemoryAuditRepository();
    const customRegs = { gateLevel: 204, doorSw: 20, horn: 22, opGate: 208, gateCf: 21 };

    const registry = new GateRegistry([
      {
        gateId: 'waste-way',
        name: 'Waste Way',
        canonicalGateId: 'M(0,0;1,0)',
        endpoint: { host: '127.0.0.1', port: 502, unitId: 1 },
        registers: DEFAULT_GATE_REGISTERS,
        coords: { lng: 101.9, lat: 14.9 },
        transport: t1,
        controller: c1,
        commandService: new CommandService({
          actuator: c1,
          audit,
          now: () => 1_000,
          endpoint: { host: '127.0.0.1', port: 502, unitId: 1 },
          site: { gateId: 'waste-way', name: 'Waste Way' },
          registers: DEFAULT_GATE_REGISTERS,
        }),
      },
      {
        gateId: 'canal-b',
        name: 'Canal B',
        canonicalGateId: 'M(1,0;2,0)',
        endpoint: { host: '127.0.0.1', port: 502, unitId: 2 },
        registers: customRegs,
        transport: t2,
        controller: c2,
        commandService: new CommandService({
          actuator: c2,
          audit,
          now: () => 1_000,
          endpoint: { host: '127.0.0.1', port: 502, unitId: 2 },
          site: { gateId: 'canal-b', name: 'Canal B' },
          registers: customRegs,
        }),
      },
    ]);

    expect(registry.areMachineGatesReady()).toBe(false);
    await c1.poll();
    expect(registry.areMachineGatesReady()).toBe(false);
    await c2.poll();
    expect(registry.areMachineGatesReady()).toBe(true);

    expect(registry.getByGateId('__proto__')).toBeUndefined();
    expect(registry.getByGateId('canal-b')?.registers).toEqual(customRegs);
    expect(registry.getByCanonicalGateId('M(1,0;2,0)')?.gateId).toBe('canal-b');

    const summaries = registry.listSiteSummaries();
    expect(summaries[0]).toHaveProperty('coords', { lng: 101.9, lat: 14.9 });
    expect(summaries[1]).not.toHaveProperty('coords');

    const byCanonical = registry.snapshotsByCanonicalGateId();
    expect(byCanonical['M(0,0;1,0)']?.gateLevel.raw).toBe(2);
    expect(byCanonical['M(1,0;2,0)']?.gateLevel.raw).toBe(3);

    const actuators = registry.machineActuatorsMap();
    expect(actuators.get('M(1,0;2,0)')?.registers).toEqual(customRegs);

    await registry.closeTransports();
    expect(t1.close).toHaveBeenCalledOnce();
    expect(t2.close).toHaveBeenCalledOnce();
  });
});
