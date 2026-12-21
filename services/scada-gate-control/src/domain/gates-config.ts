/**
 * Multi-gate configuration loader (`SCADA_GATES_CONFIG_PATH`).
 * Reads a capped (1 MiB) JSON file declaring 1..N gates, validates every field
 * fail-closed (rejecting unknown keys so typos never silently fall back to
 * default unit IDs or registers), normalizes Modbus hosts, and checks for
 * register collisions on any shared (host, port, unitId).
 */
import { ConfigError } from '../config-error';
import { readCappedJsonFile } from './capped-json-file';
import { ENDPOINT_OR_CREDENTIAL, RESERVED_GATE_KEYS } from './device-registry';
import {
  DEFAULT_GATE_REGISTERS,
  DEFAULT_UNIT_ID,
  assertNoRegisterCollisions,
  validateGateRegisterMap,
  type GateRegisterMap,
} from './registers';

export type GateCoords = {
  readonly lng: number;
  readonly lat: number;
};

export type ConfiguredGateModbus = {
  readonly host: string;
  readonly port: number;
  readonly unitId: number;
  readonly timeoutMs: number;
  readonly pollIntervalMs: number;
};

export type ConfiguredGate = {
  readonly gateId: string;
  readonly name: string;
  readonly canonicalGateId: string | null;
  readonly modbus: ConfiguredGateModbus;
  readonly registers: GateRegisterMap;
  readonly coords?: GateCoords;
};

const MAX_GATES_CONFIG_BYTES = 1_048_576;
const MIN_POLL_INTERVAL_MS = 2_000;
const MAX_POLL_INTERVAL_MS = 5_000;
const MIN_TIMEOUT_MS = 100;
const MAX_TIMEOUT_MS = 30_000;
const FORBIDDEN_GATE_ID_CHAR = /[\\/?#%]/;

const ROOT_KEYS = new Set(['schema_version', 'gates']);
const GATE_KEYS = new Set(['gateId', 'name', 'canonicalGateId', 'modbus', 'registers', 'coords']);
const MODBUS_KEYS = new Set(['host', 'port', 'unitId', 'timeoutMs', 'pollIntervalMs']);
const REGISTER_KEYS = new Set(['gateLevel', 'doorSw', 'horn', 'opGate', 'gateCf']);
const COORDS_KEYS = new Set(['lng', 'lat']);

function hasControlChar(value: string): boolean {
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (code <= 0x1f || (code >= 0x7f && code <= 0x9f)) return true;
  }
  return false;
}

function assertAllowedKeys(
  obj: Record<string, unknown>,
  allowed: ReadonlySet<string>,
  context: string,
): void {
  for (const key of Object.keys(obj)) {
    if (!allowed.has(key)) {
      throw new ConfigError(`Unknown property '${key}' in ${context}`);
    }
  }
}

export function validateGateId(value: unknown): string {
  if (typeof value !== 'string') {
    throw new ConfigError('gateId must be a non-empty string');
  }
  if (value.length === 0 || value.length > 128) {
    throw new ConfigError('gateId must be between 1 and 128 characters');
  }
  if (/\s/.test(value)) {
    throw new ConfigError('gateId must not contain whitespace');
  }
  if (value === '.' || value === '..') {
    throw new ConfigError(`gateId '${value}' is not permitted`);
  }
  if (FORBIDDEN_GATE_ID_CHAR.test(value) || hasControlChar(value)) {
    throw new ConfigError('gateId contains forbidden path, query, fragment, or control characters');
  }
  if (RESERVED_GATE_KEYS.has(value)) {
    throw new ConfigError(`gateId '${value}' is a reserved property name`);
  }
  if (ENDPOINT_OR_CREDENTIAL.test(value)) {
    throw new ConfigError('gateId must not embed a transport endpoint or credential');
  }
  return value;
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function optionalIntInRange(
  obj: Record<string, unknown>,
  field: string,
  fallback: number,
  min: number,
  max: number,
): number {
  const raw = obj[field];
  if (raw === undefined) return fallback;
  if (typeof raw !== 'number' || !Number.isInteger(raw) || raw < min || raw > max) {
    throw new ConfigError(`Invalid ${field}: expected integer in ${min}..${max}`);
  }
  return raw;
}

function parseModbus(raw: unknown, gateId: string): ConfiguredGateModbus {
  if (!isPlainObject(raw)) {
    throw new ConfigError('gate.modbus must be an object');
  }
  assertAllowedKeys(raw, MODBUS_KEYS, `gate '${gateId}' modbus`);
  if (typeof raw.host !== 'string') {
    throw new ConfigError('gate.modbus.host must be a non-empty string');
  }
  if (hasControlChar(raw.host)) {
    throw new ConfigError(
      'gate.modbus.host must be a clean host literal without whitespace, delimiters, control chars, or credentials',
    );
  }
  const host = raw.host.replace(/^ +| +$/g, '').toLowerCase();
  if (
    host === '' ||
    /\s/.test(host) ||
    FORBIDDEN_GATE_ID_CHAR.test(host) ||
    ENDPOINT_OR_CREDENTIAL.test(host)
  ) {
    throw new ConfigError(
      'gate.modbus.host must be a clean host literal without whitespace, delimiters, control chars, or credentials',
    );
  }
  return {
    host,
    port: optionalIntInRange(raw, 'port', 502, 1, 65_535),
    unitId: optionalIntInRange(raw, 'unitId', DEFAULT_UNIT_ID, 0, 255),
    timeoutMs: optionalIntInRange(raw, 'timeoutMs', 2_000, MIN_TIMEOUT_MS, MAX_TIMEOUT_MS),
    pollIntervalMs: optionalIntInRange(
      raw,
      'pollIntervalMs',
      3_000,
      MIN_POLL_INTERVAL_MS,
      MAX_POLL_INTERVAL_MS,
    ),
  };
}

function parseRegisters(raw: unknown, gateId: string): GateRegisterMap {
  if (raw === undefined) return { ...DEFAULT_GATE_REGISTERS };
  if (!isPlainObject(raw)) {
    throw new ConfigError('gate.registers must be an object');
  }
  assertAllowedKeys(raw, REGISTER_KEYS, `gate '${gateId}' registers`);
  return validateGateRegisterMap({
    gateLevel: raw.gateLevel as number,
    doorSw: raw.doorSw as number,
    horn: raw.horn as number,
    opGate: raw.opGate as number,
    gateCf: raw.gateCf as number,
  });
}

function parseCoords(raw: unknown, gateId: string): GateCoords | undefined {
  if (raw === undefined) return undefined;
  if (!isPlainObject(raw)) {
    throw new ConfigError('gate.coords must be an object');
  }
  assertAllowedKeys(raw, COORDS_KEYS, `gate '${gateId}' coords`);
  const { lng, lat } = raw;
  if (typeof lng !== 'number' || !Number.isFinite(lng) || lng < -180 || lng > 180) {
    throw new ConfigError('gate.coords.lng must be a finite number in -180..180');
  }
  if (typeof lat !== 'number' || !Number.isFinite(lat) || lat < -90 || lat > 90) {
    throw new ConfigError('gate.coords.lat must be a finite number in -90..90');
  }
  return { lng, lat };
}

function parseCanonicalGateId(raw: unknown): string | null {
  if (raw === undefined || raw === null) return null;
  if (typeof raw !== 'string') {
    throw new ConfigError('gate.canonicalGateId must be a non-empty string or null');
  }
  if (raw.length === 0 || raw.length > 128) {
    throw new ConfigError('gate.canonicalGateId must be between 1 and 128 characters');
  }
  if (/\s/.test(raw) || hasControlChar(raw)) {
    throw new ConfigError('gate.canonicalGateId must not contain whitespace or control characters');
  }
  if (RESERVED_GATE_KEYS.has(raw)) {
    throw new ConfigError(`canonicalGateId '${raw}' is a reserved property name`);
  }
  if (ENDPOINT_OR_CREDENTIAL.test(raw)) {
    throw new ConfigError('canonicalGateId must not embed a transport endpoint or credential');
  }
  return raw;
}

export function loadGatesConfigFile(filePath: string): readonly ConfiguredGate[] {
  const parsed = readCappedJsonFile(
    filePath,
    MAX_GATES_CONFIG_BYTES,
    {
      unreadable: 'SCADA_GATES_CONFIG_PATH is set but the gates config file cannot be read',
      tooBig: 'SCADA_GATES_CONFIG_PATH file exceeds the 1 MiB size cap',
      notJson: 'SCADA_GATES_CONFIG_PATH file is not valid JSON',
    },
    (message) => new ConfigError(message),
  );
  if (!isPlainObject(parsed)) {
    throw new ConfigError('gates config must be a JSON object');
  }
  assertAllowedKeys(parsed, ROOT_KEYS, 'gates config');
  if (parsed.schema_version !== 1) {
    throw new ConfigError('gates config schema_version must be 1');
  }
  if (!Array.isArray(parsed.gates) || parsed.gates.length === 0) {
    throw new ConfigError('gates config must contain a non-empty gates array');
  }

  const seenGateIds = new Set<string>();
  const seenCanonicalIds = new Set<string>();
  const gates: ConfiguredGate[] = [];

  for (const item of parsed.gates) {
    if (!isPlainObject(item)) {
      throw new ConfigError('each entry in gates config must be an object');
    }
    assertAllowedKeys(item, GATE_KEYS, 'gate entry');
    const gateId = validateGateId(item.gateId);
    if (seenGateIds.has(gateId)) {
      throw new ConfigError(`Duplicate gateId '${gateId}' in gates config`);
    }
    seenGateIds.add(gateId);

    if (typeof item.name !== 'string' || item.name.trim() === '') {
      throw new ConfigError(`gate '${gateId}' name must be a non-empty string`);
    }
    const name = item.name.trim();

    const canonicalGateId = parseCanonicalGateId(item.canonicalGateId);
    if (canonicalGateId !== null) {
      if (seenCanonicalIds.has(canonicalGateId)) {
        throw new ConfigError(`Duplicate canonicalGateId '${canonicalGateId}' in gates config`);
      }
      seenCanonicalIds.add(canonicalGateId);
    }

    const modbus = parseModbus(item.modbus, gateId);
    const registers = parseRegisters(item.registers, gateId);
    const coords = parseCoords(item.coords, gateId);

    gates.push({
      gateId,
      name,
      canonicalGateId,
      modbus,
      registers,
      ...(coords ? { coords } : {}),
    });
  }

  assertNoRegisterCollisions(gates);
  return gates;
}
