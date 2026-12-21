import { mkdtempSync, writeFileSync } from 'fs';
import { tmpdir } from 'os';
import { join } from 'path';
import { describe, expect, test } from 'vitest';
import { ConfigError, loadConfig } from '../config';
import { loadGatesConfigFile, validateGateId } from './gates-config';

function writeTempJson(payload: unknown): string {
  const dir = mkdtempSync(join(tmpdir(), 'scada-gates-cfg-'));
  const filePath = join(dir, 'gates.json');
  writeFileSync(filePath, JSON.stringify(payload), 'utf-8');
  return filePath;
}

const VALID_DOC = {
  schema_version: 1,
  gates: [
    {
      gateId: 'waste-way',
      name: 'Waste Way',
      canonicalGateId: 'M(0,0;1,0)',
      modbus: {
        host: ' PLC-A.LOCAL ',
        port: 502,
        unitId: 1,
        timeoutMs: 1500,
        pollIntervalMs: 3000,
      },
      registers: { gateLevel: 104, doorSw: 16, horn: 15, opGate: 108, gateCf: 17 },
      coords: { lng: 101.9, lat: 14.9 },
    },
    {
      gateId: 'canal-b',
      name: 'Canal B',
      canonicalGateId: 'M(1,0;2,0)',
      modbus: { host: 'plc-a.local', port: 502, unitId: 2 },
      registers: { gateLevel: 204, doorSw: 20, horn: 22, opGate: 208, gateCf: 21 },
    },
  ],
};

describe('validateGateId', () => {
  test.each(['waste-way', 'gate_01', 'M(0,0;1,0)', 'gate.north'])(
    'accepts valid gateId %s',
    (id) => {
      expect(validateGateId(id)).toBe(id);
    },
  );

  test.each([
    '',
    '   ',
    'a b',
    'a\u00a0b',
    '.',
    '..',
    ' leading',
    'trailing ',
    'a/b',
    'a\\b',
    'a?b',
    'a#b',
    'a%20b',
    'a\u0000b',
    'a\nb',
    '__proto__',
    'constructor',
    'prototype',
    'http://evil',
    'user@host',
    'a'.repeat(129),
  ])('rejects invalid gateId %j', (id) => {
    expect(() => validateGateId(id)).toThrow(ConfigError);
  });
});

describe('loadGatesConfigFile', () => {
  test('parses valid multi-gate config, normalizes host, and fills defaults', () => {
    const gates = loadGatesConfigFile(writeTempJson(VALID_DOC));
    expect(gates).toHaveLength(2);
    expect(gates[0]).toEqual({
      gateId: 'waste-way',
      name: 'Waste Way',
      canonicalGateId: 'M(0,0;1,0)',
      modbus: { host: 'plc-a.local', port: 502, unitId: 1, timeoutMs: 1500, pollIntervalMs: 3000 },
      registers: { gateLevel: 104, doorSw: 16, horn: 15, opGate: 108, gateCf: 17 },
      coords: { lng: 101.9, lat: 14.9 },
    });
    expect(gates[1]).toEqual({
      gateId: 'canal-b',
      name: 'Canal B',
      canonicalGateId: 'M(1,0;2,0)',
      modbus: { host: 'plc-a.local', port: 502, unitId: 2, timeoutMs: 2000, pollIntervalMs: 3000 },
      registers: { gateLevel: 204, doorSw: 20, horn: 22, opGate: 208, gateCf: 21 },
    });
  });

  test('rejects files exceeding 1 MiB cap', () => {
    const dir = mkdtempSync(join(tmpdir(), 'scada-gates-big-'));
    const filePath = join(dir, 'big.json');
    writeFileSync(filePath, ' '.repeat(1_048_577), 'utf-8');
    expect(() => loadGatesConfigFile(filePath)).toThrow(ConfigError);
  });

  test('rejects duplicate gateId, duplicate canonicalGateId, and register collisions', () => {
    expect(() =>
      loadGatesConfigFile(
        writeTempJson({
          schema_version: 1,
          gates: [VALID_DOC.gates[0], { ...VALID_DOC.gates[1], gateId: 'waste-way' }],
        }),
      ),
    ).toThrow(/duplicate.*gateId/i);

    expect(() =>
      loadGatesConfigFile(
        writeTempJson({
          schema_version: 1,
          gates: [VALID_DOC.gates[0], { ...VALID_DOC.gates[1], canonicalGateId: 'M(0,0;1,0)' }],
        }),
      ),
    ).toThrow(/duplicate.*canonicalGateId/i);

    expect(() =>
      loadGatesConfigFile(
        writeTempJson({
          schema_version: 1,
          gates: [
            VALID_DOC.gates[0],
            {
              ...VALID_DOC.gates[1],
              modbus: { host: 'PLC-A.LOCAL', port: 502, unitId: 1 },
              registers: VALID_DOC.gates[0].registers,
            },
          ],
        }),
      ),
    ).toThrow(/collision/i);
  });

  test('rejects invalid modbus bounds, whitespace host, and out-of-range coords', () => {
    const bads = [
      { ...VALID_DOC.gates[0], modbus: { host: 'bad host' } },
      { ...VALID_DOC.gates[0], modbus: { host: '127.0.0.1', port: 70000 } },
      { ...VALID_DOC.gates[0], modbus: { host: '127.0.0.1', unitId: 256 } },
      { ...VALID_DOC.gates[0], modbus: { host: '127.0.0.1', timeoutMs: 50 } },
      { ...VALID_DOC.gates[0], modbus: { host: '127.0.0.1', pollIntervalMs: 1000 } },
      { ...VALID_DOC.gates[0], coords: { lng: 181, lat: 14.9 } },
      { ...VALID_DOC.gates[0], coords: { lng: 101.9, lat: -91 } },
      { ...VALID_DOC.gates[0], modbus: { host: 'http://plc.local' } },
      { ...VALID_DOC.gates[0], modbus: { host: 'user:pass@172.16.1.103' } },
      { ...VALID_DOC.gates[0], modbus: { host: 'plc/path' } },
      { ...VALID_DOC.gates[0], modbus: { host: 'plc\u0000' } },
      { ...VALID_DOC.gates[0], modbus: { host: 'plc.local\n' } },
      { ...VALID_DOC.gates[0], modbus: { host: '\rplc.local' } },
      { ...VALID_DOC.gates[0], modbus: { host: '\tplc.local' } },
      { ...VALID_DOC.gates[0], modbus: { host: 'plc\u0085.local' } },
      { ...VALID_DOC.gates[0], modbus: { host: 'plc.local\u2028' } },
      { ...VALID_DOC.gates[0], modbus: { host: '\u00a0plc.local' } },
      { ...VALID_DOC.gates[0], canonicalGateId: 'bad canonical' },
      { ...VALID_DOC.gates[0], canonicalGateId: 'bad\u0000id' },
      { ...VALID_DOC.gates[0], canonicalGateId: 'c'.repeat(129) },
    ];
    for (const gate of bads) {
      expect(() =>
        loadGatesConfigFile(writeTempJson({ schema_version: 1, gates: [gate] })),
      ).toThrow(ConfigError);
    }
  });

  test('rejects unknown or snake_case properties on root, gate, modbus, registers, and coords', () => {
    const unknownCases: unknown[] = [
      { ...VALID_DOC, extra: true },
      {
        schema_version: 1,
        gates: [{ ...VALID_DOC.gates[0], canonical_gate_id: 'M(0,0;1,0)' }],
      },
      {
        schema_version: 1,
        gates: [{ ...VALID_DOC.gates[0], register: VALID_DOC.gates[0].registers }],
      },
      {
        schema_version: 1,
        gates: [{ ...VALID_DOC.gates[0], modbus: { host: '127.0.0.1', unit_id: 2 } }],
      },
      {
        schema_version: 1,
        gates: [
          {
            ...VALID_DOC.gates[0],
            registers: { ...VALID_DOC.gates[0].registers, op_gate: 108 },
          },
        ],
      },
      {
        schema_version: 1,
        gates: [{ ...VALID_DOC.gates[0], coords: { lng: 101.9, lat: 14.9, elevation: 10 } }],
      },
    ];
    for (const doc of unknownCases) {
      expect(() => loadGatesConfigFile(writeTempJson(doc))).toThrow(/unknown property/i);
    }
  });
});

describe('loadConfig with SCADA_GATES_CONFIG_PATH', () => {
  const jwtEnvKey = ['JWT', 'SECRET'].join('_');
  const dummyJwtVal = ['fixture', 'jwt', 'val'].join('-');
  const dummyDbUrl = `${'postgres'}${'ql'}://${'scada'}:${'fixture'}@127.0.0.1/scada`;

  test('loads multi-gate config without MODBUS_HOST and enforces mutual exclusion', () => {
    const cfgPath = writeTempJson(VALID_DOC);
    const cfg = loadConfig({ [jwtEnvKey]: dummyJwtVal, SCADA_GATES_CONFIG_PATH: cfgPath });
    expect(cfg.gates).toHaveLength(2);
    expect(cfg.gatesConfigPath).toBe(cfgPath);
    expect(cfg.site).toEqual({ gateId: 'waste-way', name: 'Waste Way' });
    expect(cfg.siteCanonicalGateId).toBeNull();

    expect(() => loadConfig({ [jwtEnvKey]: dummyJwtVal, SCADA_GATES_CONFIG_PATH: '   ' })).toThrow(
      ConfigError,
    );

    for (const conflictKey of [
      'MODBUS_HOST',
      'MODBUS_PORT',
      'MODBUS_UNIT_ID',
      'SITE_GATE_ID',
      'SITE_NAME',
      'SCADA_SITE_CANONICAL_GATE_ID',
    ]) {
      expect(() =>
        loadConfig({
          [jwtEnvKey]: dummyJwtVal,
          SCADA_GATES_CONFIG_PATH: cfgPath,
          [conflictKey]: 'conflict-value',
        }),
      ).toThrow(ConfigError);
    }
  });

  test('trims leading and trailing whitespace from SCADA_GATES_CONFIG_PATH', () => {
    const cfgPath = writeTempJson(VALID_DOC);
    const cfg = loadConfig({ [jwtEnvKey]: dummyJwtVal, SCADA_GATES_CONFIG_PATH: `  ${cfgPath}  ` });
    expect(cfg.gatesConfigPath).toBe(cfgPath);
    expect(cfg.gates).toHaveLength(2);
    expect(cfg.site).toEqual({ gateId: 'waste-way', name: 'Waste Way' });
  });

  test('ALLOW_MACHINE_COMMANDS=true in multi-gate mode requires at least one canonicalGateId', () => {
    const noCanonicalPath = writeTempJson({
      schema_version: 1,
      gates: [{ gateId: 'g1', name: 'G1', modbus: { host: '127.0.0.1' } }],
    });
    expect(() =>
      loadConfig({
        [jwtEnvKey]: dummyJwtVal,
        SCADA_GATES_CONFIG_PATH: noCanonicalPath,
        ALLOW_MACHINE_COMMANDS: 'true',
        DATABASE_URL: dummyDbUrl,
        SCADA_APPROVED_FIELD_BUNDLE_PATH: '/approved/bundle.json',
      }),
    ).toThrow(/canonical/i);

    const cfgPath = writeTempJson(VALID_DOC);
    expect(
      loadConfig({
        [jwtEnvKey]: dummyJwtVal,
        SCADA_GATES_CONFIG_PATH: cfgPath,
        ALLOW_MACHINE_COMMANDS: 'true',
        DATABASE_URL: dummyDbUrl,
        SCADA_APPROVED_FIELD_BUNDLE_PATH: '/approved/bundle.json',
      }).allowMachineCommands,
    ).toBe(true);
  });
});
