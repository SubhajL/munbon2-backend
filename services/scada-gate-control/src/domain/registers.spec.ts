import { describe, expect, test } from 'vitest';
import {
  DEFAULT_GATE_REGISTERS,
  DEFAULT_UNIT_ID,
  REGISTERS,
  assertNoRegisterCollisions,
  validateGateRegisterMap,
} from './registers';

describe('REGISTERS', () => {
  test('maps every spec point to its address and Modbus kind with no offset', () => {
    expect(REGISTERS).toEqual({
      Gate_Level: { name: 'Gate_Level', address: 104, kind: 'holdingRegister' },
      Door_SW: { name: 'Door_SW', address: 16, kind: 'coil' },
      Horn: { name: 'Horn', address: 15, kind: 'coil' },
      Op_gate: { name: 'Op_gate', address: 108, kind: 'holdingRegister' },
      GateCF: { name: 'GateCF', address: 17, kind: 'coil' },
    });
  });
});

describe('DEFAULT_UNIT_ID', () => {
  test('defaults to 1 until vendor confirms', () => {
    expect(DEFAULT_UNIT_ID).toBe(1);
  });
});

describe('validateGateRegisterMap', () => {
  test('accepts DEFAULT_GATE_REGISTERS and valid custom maps', () => {
    expect(validateGateRegisterMap(DEFAULT_GATE_REGISTERS)).toEqual({
      gateLevel: 104,
      doorSw: 16,
      horn: 15,
      opGate: 108,
      gateCf: 17,
    });
    const custom = { gateLevel: 204, doorSw: 20, horn: 22, opGate: 208, gateCf: 21 };
    expect(validateGateRegisterMap(custom)).toEqual(custom);
  });

  test('rejects out-of-range or non-integer register addresses', () => {
    expect(() => validateGateRegisterMap({ ...DEFAULT_GATE_REGISTERS, opGate: -1 })).toThrow(
      /0\.\.65535|integer/i,
    );
    expect(() => validateGateRegisterMap({ ...DEFAULT_GATE_REGISTERS, gateLevel: 65536 })).toThrow(
      /0\.\.65535|integer/i,
    );
    expect(() => validateGateRegisterMap({ ...DEFAULT_GATE_REGISTERS, horn: 15.5 })).toThrow(
      /integer/i,
    );
  });

  test('rejects shared gateLevel and opGate holding register', () => {
    expect(() => validateGateRegisterMap({ ...DEFAULT_GATE_REGISTERS, opGate: 104 })).toThrow(
      /gateLevel.*opGate|holding register/i,
    );
  });

  test('rejects duplicate coil addresses', () => {
    expect(() => validateGateRegisterMap({ ...DEFAULT_GATE_REGISTERS, gateCf: 15 })).toThrow(
      /coil/i,
    );
    expect(() => validateGateRegisterMap({ ...DEFAULT_GATE_REGISTERS, doorSw: 17 })).toThrow(
      /coil/i,
    );
  });
});

describe('assertNoRegisterCollisions', () => {
  test('allows distinct registers on the same normalized (host, port, unitId)', () => {
    expect(() =>
      assertNoRegisterCollisions([
        {
          gateId: 'g1',
          modbus: { host: '172.16.1.103', port: 502, unitId: 1 },
          registers: DEFAULT_GATE_REGISTERS,
        },
        {
          gateId: 'g2',
          modbus: { host: '172.16.1.103', port: 502, unitId: 1 },
          registers: { gateLevel: 204, doorSw: 26, horn: 25, opGate: 208, gateCf: 27 },
        },
      ]),
    ).not.toThrow();
  });

  test('allows identical registers on different unitIds or hosts', () => {
    expect(() =>
      assertNoRegisterCollisions([
        {
          gateId: 'g1',
          modbus: { host: '172.16.1.103', port: 502, unitId: 1 },
          registers: DEFAULT_GATE_REGISTERS,
        },
        {
          gateId: 'g2',
          modbus: { host: '172.16.1.103', port: 502, unitId: 2 },
          registers: DEFAULT_GATE_REGISTERS,
        },
        {
          gateId: 'g3',
          modbus: { host: '172.16.1.104', port: 502, unitId: 1 },
          registers: DEFAULT_GATE_REGISTERS,
        },
      ]),
    ).not.toThrow();
  });

  test('rejects holding register or coil collisions on normalized host/port/unitId', () => {
    expect(() =>
      assertNoRegisterCollisions([
        {
          gateId: 'g1',
          modbus: { host: 'PLC.LOCAL', port: 502, unitId: 1 },
          registers: DEFAULT_GATE_REGISTERS,
        },
        {
          gateId: 'g2',
          modbus: { host: ' plc.local ', port: 502, unitId: 1 },
          registers: { gateLevel: 108, doorSw: 26, horn: 25, opGate: 208, gateCf: 27 },
        },
      ]),
    ).toThrow(/collision|holding/i);

    expect(() =>
      assertNoRegisterCollisions([
        {
          gateId: 'g1',
          modbus: { host: '172.16.1.103', port: 502, unitId: 1 },
          registers: DEFAULT_GATE_REGISTERS,
        },
        {
          gateId: 'g2',
          modbus: { host: '172.16.1.103', port: 502, unitId: 1 },
          registers: { gateLevel: 204, doorSw: 17, horn: 25, opGate: 208, gateCf: 27 },
        },
      ]),
    ).toThrow(/collision|coil/i);
  });
});
