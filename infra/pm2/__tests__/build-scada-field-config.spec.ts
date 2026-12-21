import * as path from 'path';
import { getScadaFieldProcesses } from '../build-scada-field-config';

const repoRoot = path.resolve(__dirname, '../../..');

describe('getScadaFieldProcesses', () => {
  const requiredEnv = {
    DATABASE_URL: 'postgresql://operator:secret@db.test/munbon',
    JWT_SECRET: 'operator-jwt-secret',
    MODBUS_HOST: 'field-plc.test',
  };
  const saved: Record<string, string | undefined> = {};

  beforeAll(() => {
    for (const [name, value] of Object.entries(requiredEnv)) {
      saved[name] = process.env[name];
      process.env[name] = value;
    }
  });

  afterAll(() => {
    for (const name of Object.keys(requiredEnv)) {
      if (saved[name] === undefined) delete process.env[name];
      else process.env[name] = saved[name];
    }
  });

  test('registers only the dedicated SCADA gate-control process with machine commands dark', () => {
    expect(getScadaFieldProcesses()).toEqual([
      expect.objectContaining({
        name: 'scada-gate-control',
        script: 'dist/index.js',
        cwd: path.join(repoRoot, 'services', 'scada-gate-control'),
        autorestart: true,
        env: expect.objectContaining({
          ALLOW_MACHINE_COMMANDS: 'false',
          DATABASE_URL: requiredEnv.DATABASE_URL,
          JWT_SECRET: requiredEnv.JWT_SECRET,
          MODBUS_HOST: requiredEnv.MODBUS_HOST,
          PORT: '3030',
        }),
      }),
    ]);
    expect(getScadaFieldProcesses().map(process => process.name)).not.toContain('scada-service');
  });

  test.each(Object.keys(requiredEnv))('fails closed when %s is absent', name => {
    const previous = process.env[name];
    delete process.env[name];
    try {
      expect(() => getScadaFieldProcesses()).toThrow(`${name} must be set`);
    } finally {
      process.env[name] = previous;
    }
  });

  test('forwards REVOCATION_REDIS_URL and REVOCATION_REDIS_TIMEOUT_MS only when set', () => {
    const baseProc = getScadaFieldProcesses()[0]!;
    expect(baseProc.env).not.toHaveProperty('REVOCATION_REDIS_URL');
    expect(baseProc.env).not.toHaveProperty('REVOCATION_REDIS_TIMEOUT_MS');

    const prevUrl = process.env.REVOCATION_REDIS_URL;
    const prevTimeout = process.env.REVOCATION_REDIS_TIMEOUT_MS;
    process.env.REVOCATION_REDIS_URL = 'redis://127.0.0.1:6379/4';
    process.env.REVOCATION_REDIS_TIMEOUT_MS = '1500';
    try {
      const configuredProc = getScadaFieldProcesses()[0]!;
      expect(configuredProc.env?.REVOCATION_REDIS_URL).toBe('redis://127.0.0.1:6379/4');
      expect(configuredProc.env?.REVOCATION_REDIS_TIMEOUT_MS).toBe('1500');
    } finally {
      if (prevUrl === undefined) delete process.env.REVOCATION_REDIS_URL;
      else process.env.REVOCATION_REDIS_URL = prevUrl;
      if (prevTimeout === undefined) delete process.env.REVOCATION_REDIS_TIMEOUT_MS;
      else process.env.REVOCATION_REDIS_TIMEOUT_MS = prevTimeout;
    }
  });

  test('forwards CORS_ORIGINS only when set', () => {
    const baseProc = getScadaFieldProcesses()[0]!;
    expect(baseProc.env).not.toHaveProperty('CORS_ORIGINS');

    const prevCors = process.env.CORS_ORIGINS;
    process.env.CORS_ORIGINS = 'https://scada.munbon.test';
    try {
      const configuredProc = getScadaFieldProcesses()[0]!;
      expect(configuredProc.env?.CORS_ORIGINS).toBe('https://scada.munbon.test');
    } finally {
      if (prevCors === undefined) delete process.env.CORS_ORIGINS;
      else process.env.CORS_ORIGINS = prevCors;
    }
  });

  test('supports SCADA_GATES_CONFIG_PATH without MODBUS_HOST and rejects conflicting env', () => {
    const prevHost = process.env.MODBUS_HOST;
    const prevGates = process.env.SCADA_GATES_CONFIG_PATH;
    const prevSite = process.env.SITE_GATE_ID;
    try {
      delete process.env.MODBUS_HOST;
      process.env.SCADA_GATES_CONFIG_PATH = '  /etc/munbon/gates.json  ';
      const proc = getScadaFieldProcesses()[0]!;
      expect(proc.env?.SCADA_GATES_CONFIG_PATH).toBe('/etc/munbon/gates.json');
      expect(proc.env).not.toHaveProperty('MODBUS_HOST');
      expect(proc.env?.ALLOW_MACHINE_COMMANDS).toBe('false');

      process.env.MODBUS_HOST = 'field-plc.test';
      expect(() => getScadaFieldProcesses()).toThrow(/SCADA_GATES_CONFIG_PATH/);

      delete process.env.MODBUS_HOST;
      process.env.SITE_GATE_ID = 'waste-way';
      expect(() => getScadaFieldProcesses()).toThrow(/SCADA_GATES_CONFIG_PATH/);
    } finally {
      if (prevHost === undefined) delete process.env.MODBUS_HOST;
      else process.env.MODBUS_HOST = prevHost;
      if (prevGates === undefined) delete process.env.SCADA_GATES_CONFIG_PATH;
      else process.env.SCADA_GATES_CONFIG_PATH = prevGates;
      if (prevSite === undefined) delete process.env.SITE_GATE_ID;
      else process.env.SITE_GATE_ID = prevSite;
    }
  });
});
