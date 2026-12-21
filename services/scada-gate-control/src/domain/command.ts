/**
 * Translates an operator intent into the concrete Modbus writes required by the
 * spec's "Control Behavior" section. Pure: produces a plan, performs no I/O.
 */
import type { GateLevel } from './gate-level';
import { DEFAULT_GATE_REGISTERS, type GateRegisterMap, type PointName } from './registers';

export type CoilValue = 0 | 1;

export type ModbusWrite =
  | {
      readonly kind: 'writeHoldingRegister';
      readonly point: PointName;
      readonly address: number;
      readonly value: number;
    }
  | {
      readonly kind: 'writeCoil';
      readonly point: PointName;
      readonly address: number;
      readonly value: CoilValue;
    };

/**
 * Gate command: Write Holding Register Op_gate = targetValue, then Write Coil GateCF = 1.
 * Order is significant — the target is staged before the confirmation bit.
 * No GateCF reset is required; the PLC handles confirmation behaviour (spec).
 */
export function buildGateLevelCommand(
  target: GateLevel,
  registers: GateRegisterMap = DEFAULT_GATE_REGISTERS,
): ModbusWrite[] {
  return [
    {
      kind: 'writeHoldingRegister',
      point: 'Op_gate',
      address: registers.opGate,
      value: target,
    },
    { kind: 'writeCoil', point: 'GateCF', address: registers.gateCf, value: 1 },
  ];
}

/** Siren command: Write Coil Horn = 1 (เปิดไซเรน) or 0 (ปิดไซเรน). No confirmation bit. */
export function buildHornCommand(
  enabled: boolean,
  registers: GateRegisterMap = DEFAULT_GATE_REGISTERS,
): ModbusWrite[] {
  return [{ kind: 'writeCoil', point: 'Horn', address: registers.horn, value: enabled ? 1 : 0 }];
}
