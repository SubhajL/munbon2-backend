const {
  describe,
  test,
  expect,
  beforeAll,
  afterAll
} = require('@jest/globals');
const { Pool } = require('pg');
const { TimescaleRepository } = require('../../repository/timescaleRepository');
const { applyOutboxMigrations } = require('../../migrations/outboxMigrationRunner');
const {
  resolveDisposableSmartfarmDbConfigs,
  verifyDisposableDbIdentity
} = require('../../config/disposableDbGuard');

describe('Outbox Pattern Integration (disposable loopback DBs)', () => {
  let sensorDataPool;
  let configPool;
  let repository;

  beforeAll(async () => {
    const { sensorDb, configDb } = resolveDisposableSmartfarmDbConfigs(process.env);
    sensorDataPool = new Pool(sensorDb.poolConfig);
    configPool = new Pool(configDb.poolConfig);

    const sensorClient = await sensorDataPool.connect();
    try {
      await verifyDisposableDbIdentity(sensorClient, sensorDb.database);
      await sensorClient.query(`
        CREATE TABLE IF NOT EXISTS public.moisture_readings (
          time TIMESTAMPTZ NOT NULL,
          sensor_id TEXT NOT NULL,
          moisture_surface_pct DOUBLE PRECISION,
          moisture_deep_pct DOUBLE PRECISION,
          location_lat DOUBLE PRECISION,
          location_lng DOUBLE PRECISION
        );
        CREATE TABLE IF NOT EXISTS public.water_level_readings (
          time TIMESTAMPTZ NOT NULL,
          sensor_id TEXT NOT NULL,
          level_cm DOUBLE PRECISION,
          location_lat DOUBLE PRECISION,
          location_lng DOUBLE PRECISION
        );
      `);
    } finally {
      sensorClient.release();
    }

    const configClient = await configPool.connect();
    try {
      await verifyDisposableDbIdentity(configClient, configDb.database);
    } finally {
      configClient.release();
    }

    await applyOutboxMigrations(sensorDataPool);
    repository = new TimescaleRepository(sensorDataPool, {
      control: 'water_control_smartfarm',
      planning: 'ros_gis_smartfarm'
    });
  });

  afterAll(async () => {
    if (sensorDataPool) await sensorDataPool.end();
    if (configPool) await configPool.end();
  });

  test('moisture insert triggers outbox in sensor_data and skips NULL surface rows', async () => {
    await sensorDataPool.query('DELETE FROM water_control_smartfarm.sensor_event_deliveries');
    await sensorDataPool.query('DELETE FROM water_control_smartfarm.sensor_readings_outbox');

    await sensorDataPool.query(
      'INSERT INTO public.moisture_readings (time, sensor_id, moisture_surface_pct, moisture_deep_pct) VALUES (NOW(), $1, NULL, 44.0)',
      ['0001-0097']
    );
    const nullRows = await sensorDataPool.query(
      'SELECT * FROM water_control_smartfarm.sensor_readings_outbox WHERE sensor_id = $1',
      ['00000097']
    );
    expect(nullRows.rows).toHaveLength(0);

    await sensorDataPool.query(
      'INSERT INTO public.moisture_readings (time, sensor_id, moisture_surface_pct, location_lat, location_lng) VALUES (NOW(), $1, $2, 13.7563, 100.5018)',
      ['0001-0099', 67.5]
    );
    const rows = await sensorDataPool.query(
      'SELECT * FROM water_control_smartfarm.sensor_readings_outbox WHERE sensor_id = $1',
      ['00000099']
    );
    expect(rows.rows).toHaveLength(1);
    expect(rows.rows[0].sensor_type).toBe('moisture');
    expect(parseFloat(rows.rows[0].value)).toBe(67.5);
  });

  test('water_level insert using level_cm triggers outbox in sensor_data', async () => {
    await sensorDataPool.query(
      'INSERT INTO public.water_level_readings (time, sensor_id, level_cm, location_lat, location_lng) VALUES (NOW(), $1, $2, 13.7563, 100.5018)',
      ['0001-0098', 15.5]
    );
    const rows = await sensorDataPool.query(
      'SELECT * FROM water_control_smartfarm.sensor_readings_outbox WHERE sensor_id = $1',
      ['00000098']
    );
    expect(rows.rows).toHaveLength(1);
    expect(rows.rows[0].sensor_type).toBe('water_level');
    expect(parseFloat(rows.rows[0].value)).toBe(15.5);
  });

  test('claimOutboxBatch enforces exclusive ownership and deleteProcessedOutboxEntries respects ON DELETE RESTRICT', async () => {
    await sensorDataPool.query('DELETE FROM water_control_smartfarm.sensor_event_deliveries');
    await sensorDataPool.query('DELETE FROM water_control_smartfarm.sensor_readings_outbox');
    await repository.insertOutboxEntry(sensorDataPool, {
      sensorId: '00000088',
      sensorType: 'moisture',
      value: 42.0,
      timestamp: new Date()
    });
    await repository.insertOutboxEntry(sensorDataPool, {
      sensorId: '00000089',
      sensorType: 'water_level',
      value: 12.0,
      timestamp: new Date()
    });

    const [batchA, batchB] = await Promise.all([
      repository.claimOutboxBatch(sensorDataPool, 10, { workerId: 'worker-a' }),
      repository.claimOutboxBatch(sensorDataPool, 10, { workerId: 'worker-b' })
    ]);
    const idsA = new Set(batchA.map((r) => r.id));
    for (const r of batchB) {
      expect(idsA.has(r.id)).toBe(false);
    }

    const claimed = [...batchA, ...batchB];
    expect(claimed.length).toBeGreaterThanOrEqual(1);
    const first = claimed[0];
    await repository.recordDeliveryOutcome(sensorDataPool, {
      outboxId: first.id,
      attemptId: first.attemptId,
      status: 'completed',
      processedAt: new Date(Date.now() - 10 * 24 * 60 * 60 * 1000)
    });
    const deleted = await repository.deleteProcessedOutboxEntries(
      sensorDataPool,
      new Date(Date.now() - 7 * 24 * 60 * 60 * 1000)
    );
    expect(deleted).toBe(1);
  });
});
