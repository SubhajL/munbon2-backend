/**
 * Modbus register map for the Waste Way site, transcribed directly from
 * RID_MUNBON_SCADA_APP_SPEC.md. Addresses are used as-is with NO -1 offset.
 */
import { ConfigError } from '../config-error';

export type RegisterKind = 'holdingRegister' | 'coil';

export type RegisterPoint = {
  readonly name: PointName;
  readonly address: number;
  readonly kind: RegisterKind;
};

export type PointName = 'Gate_Level' | 'Door_SW' | 'Horn' | 'Op_gate' | 'GateCF';

export const REGISTERS = {
  Gate_Level: { name: 'Gate_Level', address: 104, kind: 'holdingRegister' },
  Door_SW: { name: 'Door_SW', address: 16, kind: 'coil' },
  Horn: { name: 'Horn', address: 15, kind: 'coil' },
  Op_gate: { name: 'Op_gate', address: 108, kind: 'holdingRegister' },
  GateCF: { name: 'GateCF', address: 17, kind: 'coil' },
} as const satisfies Record<PointName, RegisterPoint>;

export type GateRegisterMap = {
  readonly gateLevel: number;
  readonly doorSw: number;
  readonly horn: number;
  readonly opGate: number;
  readonly gateCf: number;
};

export const DEFAULT_GATE_REGISTERS: GateRegisterMap = {
  gateLevel: REGISTERS.Gate_Level.address,
  doorSw: REGISTERS.Door_SW.address,
  horn: REGISTERS.Horn.address,
  opGate: REGISTERS.Op_gate.address,
  gateCf: REGISTERS.GateCF.address,
};

/** Default Modbus unit id until the vendor confirms the real value (spec). */
export const DEFAULT_UNIT_ID = 1;

const MAX_MODBUS_ADDRESS = 65_535;

function assertValidRegisterAddress(name: keyof GateRegisterMap, value: unknown): number {
  if (
    typeof value !== 'number' ||
    !Number.isInteger(value) ||
    value < 0 ||
    value > MAX_MODBUS_ADDRESS
  ) {
    throw new ConfigError(
      `Register ${name} must be an integer in 0..${MAX_MODBUS_ADDRESS}, got ${String(value)}`,
    );
  }
  return value;
}

export function validateGateRegisterMap(map: GateRegisterMap): GateRegisterMap {
  const gateLevel = assertValidRegisterAddress('gateLevel', map.gateLevel);
  const doorSw = assertValidRegisterAddress('doorSw', map.doorSw);
  const horn = assertValidRegisterAddress('horn', map.horn);
  const opGate = assertValidRegisterAddress('opGate', map.opGate);
  const gateCf = assertValidRegisterAddress('gateCf', map.gateCf);

  if (gateLevel === opGate) {
    throw new ConfigError(
      `gateLevel and opGate holding register addresses must differ (both ${gateLevel})`,
    );
  }
  const coils = [
    ['doorSw', doorSw],
    ['horn', horn],
    ['gateCf', gateCf],
  ] as const;
  const seenCoils = new Set<number>();
  for (const [name, addr] of coils) {
    if (seenCoils.has(addr)) {
      throw new ConfigError(`Duplicate coil register address ${addr} on ${name}`);
    }
    seenCoils.add(addr);
  }
  return { gateLevel, doorSw, horn, opGate, gateCf };
}

export type GateRegisterPlacement = {
  readonly gateId: string;
  readonly modbus: {
    readonly host: string;
    readonly port: number;
    readonly unitId: number;
  };
  readonly registers: GateRegisterMap;
};

/** Reject overlapping holding registers or coils across any gates sharing (host, port, unitId). */
export function assertNoRegisterCollisions(gates: readonly GateRegisterPlacement[]): void {
  const holdingByUnit = new Map<string, Map<number, string>>();
  const coilsByUnit = new Map<string, Map<number, string>>();

  for (const gate of gates) {
    const normalizedHost = gate.modbus.host.trim().toLowerCase();
    const unitKey = JSON.stringify([normalizedHost, gate.modbus.port, gate.modbus.unitId]);

    let holding = holdingByUnit.get(unitKey);
    if (!holding) {
      holding = new Map<number, string>();
      holdingByUnit.set(unitKey, holding);
    }
    for (const addr of [gate.registers.gateLevel, gate.registers.opGate]) {
      const prior = holding.get(addr);
      if (prior !== undefined) {
        throw new ConfigError(
          `Holding register collision on address ${addr} between gates '${prior}' and '${gate.gateId}'`,
        );
      }
      holding.set(addr, gate.gateId);
    }

    let coils = coilsByUnit.get(unitKey);
    if (!coils) {
      coils = new Map<number, string>();
      coilsByUnit.set(unitKey, coils);
    }
    for (const addr of [gate.registers.doorSw, gate.registers.horn, gate.registers.gateCf]) {
      const prior = coils.get(addr);
      if (prior !== undefined) {
        throw new ConfigError(
          `Coil register collision on address ${addr} between gates '${prior}' and '${gate.gateId}'`,
        );
      }
      coils.set(addr, gate.gateId);
    }
  }
}
