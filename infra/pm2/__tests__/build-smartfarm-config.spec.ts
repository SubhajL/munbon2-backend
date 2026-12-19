import { describe, expect, test, afterEach } from '@jest/globals';
import * as path from 'path';
import { getSmartfarmProcesses } from '../build-smartfarm-config';

describe('build-smartfarm-config (P02-D)', () => {
  const originalEnv = { ...process.env };

  afterEach(() => {
    process.env = { ...originalEnv };
  });

  function seedEnv(overrides: Record<string, string> = {}): void {
    const entries: Array<[string, string]> = [
      ['TIMESCALE_HOST', '127.0.0.1'],
      ['TIMESCALE_PORT', '5432'],
      ['TIMESCALE_DB', 'sensor_data'],
      ['TIMESCALE_USER', 'postgres'],
      ['TIMESCALE_PASSWORD', 'REDACTED'],
      ['CONFIG_DB_HOST', '127.0.0.1'],
      ['CONFIG_DB_PORT', '5432'],
      ['CONFIG_DB_NAME', 'munbon_dev'],
      ['CONFIG_DB_USER', 'postgres'],
      ['CONFIG_DB_PASSWORD', 'REDACTED'],
      ...Object.entries(overrides),
    ];
    for (const [k, v] of entries) {
      process.env[k] = v;
    }
  }

  test('produces exactly two dark processes with loopback API and single worker supervisor', () => {
    seedEnv({
      SMARTFARM_ALLOW_VALVE_COMMANDS: 'true',
      SMARTFARM_HTTP_HOST: '0.0.0.0',
      ENABLE_CONTROL_CRON: 'true',
      ENABLE_DB_LISTENER: 'true',
      ENABLE_OUTBOX_POLLER: 'true',
      MSSQL_HOST: '10.0.0.5',
      MSSQL_DB: 'db_scada',
      MSSQL_USER: 'sa',
      MSSQL_PASSWORD: 'REDACTED',
    });

    const apps = getSmartfarmProcesses({
      releaseRoot: path.resolve('/opt/munbon/release-abc'),
    });

    expect(apps.map(a => a.name)).toEqual(['smartfarm-api', 'smartfarm-workers']);

    const [api, workers] = apps;
    expect(api.cwd).toBe('/opt/munbon/release-abc/services/smartfarm-water-control');
    expect(api.script).toBe('src/index.js');
    expect(api.env?.SMARTFARM_ALLOW_VALVE_COMMANDS).toBe('false');
    expect(api.env?.SMARTFARM_HTTP_HOST).toBe('127.0.0.1');
    expect(api.env?.SMARTFARM_SKIP_DOTENV).toBe('true');
    expect(api.env?.ENABLE_CONTROL_CRON).toBe('false');
    expect(api.env?.ENABLE_OUTBOX_POLLER).toBe('false');
    expect(api.env?.ENABLE_DB_LISTENER).toBe('false');
    expect(api.env?.MSSQL_HOST).toBeUndefined();
    expect(api.env?.MSSQL_PASSWORD).toBeUndefined();

    expect(workers.cwd).toBe('/opt/munbon/release-abc/services/smartfarm-water-control');
    expect(workers.script).toBe('scripts/start-smartfarm-workers.js');
    expect(workers.env?.SMARTFARM_ALLOW_VALVE_COMMANDS).toBe('false');
    expect(workers.env?.SMARTFARM_SKIP_DOTENV).toBe('true');
    expect(workers.env?.ENABLE_OUTBOX_POLLER).toBe('true');
    expect(workers.env?.MSSQL_HOST).toBeUndefined();
  });
});
