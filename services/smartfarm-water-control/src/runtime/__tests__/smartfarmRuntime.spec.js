const { describe, test, expect } = require('@jest/globals');
const fs = require('fs');
const path = require('path');

describe('smartfarmRuntime & dark lifecycle (S2.2, S2.4, S2.5)', () => {
  test('importing src/index.js performs zero runtime side effects and does not throw without env', () => {
    jest.resetModules();
    const origSkip = process.env['SMARTFARM_SKIP_DOTENV'];
    const origHost = process.env['TIMESCALE_HOST'];
    process.env['SMARTFARM_SKIP_DOTENV'] = 'true';
    delete process.env['TIMESCALE_HOST'];
    try {
      const mod = require('../../index');
      expect(typeof mod.SmartFarmWaterControlApp).toBe('function');
      expect(typeof mod.createSmartfarmRuntime).toBe('function');
    } finally {
      if (origSkip === undefined) delete process.env['SMARTFARM_SKIP_DOTENV'];
      else process.env['SMARTFARM_SKIP_DOTENV'] = origSkip;
      if (origHost === undefined) delete process.env['TIMESCALE_HOST'];
      else process.env['TIMESCALE_HOST'] = origHost;
    }
  });

  test('dark mode skips MSSQL initialization, binds 127.0.0.1, suppresses disabled planning timer, and closes both pools', async () => {
    const { createSmartfarmRuntime } = require('../smartfarmRuntime');
    const mockTimescalePool = { query: jest.fn().mockResolvedValue({ rows: [] }), end: jest.fn().mockResolvedValue(undefined) };
    const mockConfigPool = {
      connect: jest.fn().mockResolvedValue({ query: jest.fn().mockResolvedValue({ rows: [] }), release: jest.fn() }),
      query: jest.fn().mockResolvedValue({ rows: [] }),
      end: jest.fn().mockResolvedValue(undefined)
    };
    const mockDb = {
      initializeTimescaleDB: jest.fn().mockResolvedValue(mockTimescalePool),
      initializeMSSQL: jest.fn(),
      close: jest.fn().mockResolvedValue(undefined)
    };
    const mockServer = { close: jest.fn((cb) => cb && cb()) };
    const listenSpy = jest.fn((_port, _host, cb) => {
      if (cb) cb();
      return mockServer;
    });
    const fakeApp = { use: jest.fn(), listen: listenSpy };
    const scheduleSpy = jest.fn(() => ({ stop: jest.fn() }));
    const verifyReadiness = jest.fn().mockResolvedValue({ ok: true });
    const holdUnresolved = jest.fn().mockResolvedValue(0);

    const cfg = {
      service: { port: 3020, host: '127.0.0.1', environment: 'test', logLevel: 'info' },
      timescale: { host: '127.0.0.1', port: 5432, database: 'sensor_data_test', user: 'postgres', schemas: { planning: 'ros_gis_smartfarm', control: 'water_control_smartfarm' } },
      configDb: { host: '127.0.0.1', port: 5432, database: 'munbon_dev_test', user: 'postgres', schema: 'water_control_smartfarm' },
      mssql: { host: '', port: 1433, database: '', user: '', tableName: 'tb_valve_command_v2', timezone: 'Asia/Bangkok' },
      waterPlanning: { mode: 'internal', serviceUrl: '', endpoint: '/api/v1/water-demand/calculate', timeout: 5000 },
      control: { allowValveCommands: false, loopIntervalMinutes: 5, planningIntervalHours: 24, waterFlowRateLPM: 60, moisture: { thresholdLowPercent: 50, thresholdHighPercent: 69 }, awd: { minWaterLevelCm: -10, maxWaterLevelCm: 10, dryingPeriodDays: 7 } },
      sensorData: { serviceUrl: '' },
      listener: { enabled: false, reconnectDelay: 5000, debounceWindow: 5000, moistureFreshnessWindowMs: 300000 },
      outbox: { enabled: false, pollIntervalMs: 5000, batchSize: 100, cleanup: { enabled: false, retentionDays: 7, cleanupIntervalHours: 24 } },
      cron: { control: false, planning: false, progress: false },
      plots: [],
      valveMapping: new Map()
    };

    const runtime = createSmartfarmRuntime(
      {
        mode: 'api',
        appFactory: () => fakeApp,
        db: mockDb,
        configPoolFactory: () => mockConfigPool,
        cronLib: { schedule: scheduleSpy },
        loadPlotConfigs: jest.fn().mockResolvedValue([]),
        loadControlModes: jest.fn().mockResolvedValue(undefined),
        verifyOutboxSchemaReadiness: verifyReadiness,
        holdUnresolvedDeliveries: holdUnresolved,
        logger: { info: jest.fn(), warn: jest.fn(), error: jest.fn(), debug: jest.fn() }
      },
      cfg
    );

    await runtime.startRuntime();

    expect(mockDb.initializeMSSQL).not.toHaveBeenCalled();
    expect(listenSpy).toHaveBeenCalledWith(3020, '127.0.0.1', expect.any(Function));
    expect(runtime.initialPlanningTimer).toBeNull();
    expect(runtime.services.valveCommand.isEnabled()).toBe(false);

    await runtime.stopRuntime();
    await runtime.stopRuntime();

    expect(mockConfigPool.end).toHaveBeenCalledTimes(1);
    expect(mockDb.close).toHaveBeenCalledTimes(1);
    expect(mockServer.close).toHaveBeenCalledTimes(1);
  });

  test('startRuntime cleans up acquired pools on partial startup failure', async () => {
    const { createSmartfarmRuntime } = require('../smartfarmRuntime');
    const mockTimescalePool = { query: jest.fn().mockResolvedValue({ rows: [] }), end: jest.fn().mockResolvedValue(undefined) };
    const mockConfigPool = {
      connect: jest.fn().mockResolvedValue({ query: jest.fn().mockResolvedValue({ rows: [] }), release: jest.fn() }),
      query: jest.fn().mockResolvedValue({ rows: [] }),
      end: jest.fn().mockResolvedValue(undefined)
    };
    const mockDb = {
      initializeTimescaleDB: jest.fn().mockResolvedValue(mockTimescalePool),
      initializeMSSQL: jest.fn(),
      close: jest.fn().mockResolvedValue(undefined)
    };

    const cfg = {
      service: { port: 3020, host: '127.0.0.1', environment: 'test', logLevel: 'info' },
      timescale: { host: '127.0.0.1', port: 5432, database: 'sensor_data_test', user: 'postgres', schemas: { planning: 'ros_gis_smartfarm', control: 'water_control_smartfarm' } },
      configDb: { host: '127.0.0.1', port: 5432, database: 'munbon_dev_test', user: 'postgres', schema: 'water_control_smartfarm' },
      mssql: { host: '', port: 1433, database: '', user: '', tableName: 'tb_valve_command_v2', timezone: 'Asia/Bangkok' },
      waterPlanning: { mode: 'internal', serviceUrl: '', endpoint: '/api/v1/water-demand/calculate', timeout: 5000 },
      control: { allowValveCommands: false, loopIntervalMinutes: 5, planningIntervalHours: 24, waterFlowRateLPM: 60, moisture: { thresholdLowPercent: 50, thresholdHighPercent: 69 }, awd: { minWaterLevelCm: -10, maxWaterLevelCm: 10, dryingPeriodDays: 7 } },
      sensorData: { serviceUrl: '' },
      listener: { enabled: false, reconnectDelay: 5000, debounceWindow: 5000, moistureFreshnessWindowMs: 300000 },
      outbox: { enabled: true, pollIntervalMs: 5000, batchSize: 100, cleanup: { enabled: false, retentionDays: 7, cleanupIntervalHours: 24 } },
      cron: { control: false, planning: false, progress: false },
      plots: [],
      valveMapping: new Map()
    };

    const runtime = createSmartfarmRuntime(
      {
        mode: 'sensor-worker',
        db: mockDb,
        configPoolFactory: () => mockConfigPool,
        loadPlotConfigs: jest.fn().mockResolvedValue([]),
        loadControlModes: jest.fn().mockResolvedValue(undefined),
        verifyOutboxSchemaReadiness: jest.fn().mockRejectedValue(new Error('OUTBOX_TRIGGER_MISSING')),
        logger: { info: jest.fn(), warn: jest.fn(), error: jest.fn(), debug: jest.fn() }
      },
      cfg
    );

    await expect(runtime.startRuntime()).rejects.toThrow('OUTBOX_TRIGGER_MISSING');
    expect(mockConfigPool.end).toHaveBeenCalledTimes(1);
    expect(mockDb.close).toHaveBeenCalledTimes(1);
  });

  test('fails closed if ENABLE_DB_LISTENER=true while ENABLE_OUTBOX_POLLER=false', () => {
    const { validateConfiguration, loadConfiguration } = require('../../config');
    const cfg = loadConfiguration(
      Object.fromEntries([
        ['SMARTFARM_SKIP_DOTENV', 'true'],
        ['TIMESCALE_HOST', '127.0.0.1'],
        ['TIMESCALE_DB', 'sensor_data_test'],
        ['TIMESCALE_USER', 'postgres'],
        ['CONFIG_DB_HOST', '127.0.0.1'],
        ['CONFIG_DB_NAME', 'munbon_dev_test'],
        ['CONFIG_DB_USER', 'postgres'],
        ['SMARTFARM_ALLOW_VALVE_COMMANDS', 'false'],
        ['ENABLE_DB_LISTENER', 'true'],
        ['ENABLE_OUTBOX_POLLER', 'false']
      ])
    );

    expect(() => validateConfiguration(cfg)).toThrow(/outbox/i);
  });

  test('validateConfiguration does not require MSSQL_* when SMARTFARM_ALLOW_VALVE_COMMANDS=false', () => {
    const { validateConfiguration, loadConfiguration } = require('../../config');
    const cfg = loadConfiguration(
      Object.fromEntries([
        ['SMARTFARM_SKIP_DOTENV', 'true'],
        ['TIMESCALE_HOST', '127.0.0.1'],
        ['TIMESCALE_DB', 'sensor_data_test'],
        ['TIMESCALE_USER', 'postgres'],
        ['CONFIG_DB_HOST', '127.0.0.1'],
        ['CONFIG_DB_NAME', 'munbon_dev_test'],
        ['CONFIG_DB_USER', 'postgres']
      ])
    );

    expect(cfg.control.allowValveCommands).toBe(false);
    expect(cfg.service.host).toBe('127.0.0.1');
    expect(() => validateConfiguration(cfg)).not.toThrow();
  });

  test('buildPlanningServiceOptions preserves waterPlanningApiKey and waterPlanningEndpoint', () => {
    const { buildPlanningServiceOptions } = require('../smartfarmRuntime');
    const opts = buildPlanningServiceOptions(
      {
        waterPlanning: {
          mode: 'external',
          serviceUrl: 'http://localhost:3099',
          apiKey: 'REDACTED',
          endpoint: '/custom/demand',
          timeout: 4321
        },
        plots: []
      },
      {}
    );
    expect(opts.waterPlanningApiKey).toBe('REDACTED');
    expect(opts.waterPlanningEndpoint).toBe('/custom/demand');
    expect(opts.timeout).toBe(4321);
  });

  test('createSmartfarmRuntime rejects invalid mode values', () => {
    const { createSmartfarmRuntime } = require('../smartfarmRuntime');
    expect(() => createSmartfarmRuntime({ mode: 'invalid-mode' }, {})).toThrow(/Invalid SMARTFARM_RUNTIME_MODE/);
  });

  test('declared worker entrypoints exist on disk', () => {
    const root = path.resolve(__dirname, '../../..');
    for (const rel of [
      'scripts/start-smartfarm-workers.js',
      'scripts/listen-worker.js',
      'scripts/run-waterlevel-listener.js',
      'scripts/start-zip-watcher.js',
      'scripts/apply-outbox-migrations.js'
    ]) {
      expect(fs.existsSync(path.join(root, rel))).toBe(true);
    }
  });
});
