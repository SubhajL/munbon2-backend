import { describe, test, expect, beforeAll, beforeEach, afterAll } from '@jest/globals';
import { Client } from 'pg';
import * as fs from 'fs';
import * as path from 'path';
import { TimescaleRepository } from '../../src/repository/timescale.repository';
import { SensorType } from '../../src/models/sensor.model';
import {
  resolveDisposableDbConfig,
  verifyDisposableDbIdentity,
} from '../../src/config/disposable-db-guard';

const TEST_SENSOR_IDS = ['IDEMP-WL-0001', 'IDEMP-MS-0001'];

describe('TimescaleDB Idempotency & Migration Integration (P06-S)', () => {
  let client: Client;
  let repo: TimescaleRepository;
  let dbReady = false;
  const upSqlPath = path.join(
    __dirname,
    '../../sql/migrations/0001_idempotent_reading_unique_indexes.up.sql'
  );
  const downSqlPath = path.join(
    __dirname,
    '../../sql/migrations/0001_idempotent_reading_unique_indexes.down.sql'
  );

  const cleanupTestRows = async () => {
    await client.query('DELETE FROM sensor_location_history WHERE sensor_id = ANY($1)', [TEST_SENSOR_IDS]);
    await client.query('DELETE FROM water_level_readings WHERE sensor_id = ANY($1)', [TEST_SENSOR_IDS]);
    await client.query('DELETE FROM moisture_readings WHERE sensor_id = ANY($1)', [TEST_SENSOR_IDS]);
    await client.query('DELETE FROM sensor_readings WHERE sensor_id = ANY($1)', [TEST_SENSOR_IDS]);
    await client.query('DELETE FROM sensor_registry WHERE sensor_id = ANY($1)', [TEST_SENSOR_IDS]);
  };

  beforeAll(async () => {
    const resolved = resolveDisposableDbConfig(process.env);
    client = new Client(resolved.poolConfig);
    await client.connect();
    await verifyDisposableDbIdentity(client, resolved.database);
    repo = new TimescaleRepository(resolved.poolConfig);
    await repo.initialize();
    dbReady = true;
  });

  beforeEach(async () => {
    await cleanupTestRows();
  });

  afterAll(async () => {
    const errors: unknown[] = [];
    if (client && dbReady) {
      try {
        await client.query('ROLLBACK').catch(() => undefined);
        await cleanupTestRows();
      } catch (err) {
        errors.push(err);
      }
    }
    if (repo) {
      try {
        await repo.close();
      } catch (err) {
        errors.push(err);
      }
    }
    if (client) {
      try {
        await client.end();
      } catch (err) {
        errors.push(err);
      }
    }
    if (errors.length === 1) {
      throw errors[0];
    }
    if (errors.length > 1) {
      const details = errors.map((e) => (e instanceof Error ? e.message : String(e))).join('; ');
      throw new Error(`Teardown failed with multiple errors: ${details}`);
    }
  });

  test('migration 0001 applies down and up cleanly and rejects duplicate rows', async () => {
    const downSql = fs.readFileSync(downSqlPath, 'utf8');
    const upSql = fs.readFileSync(upSqlPath, 'utf8');
    await client.query(downSql);
    await client.query(upSql);

    const idxRes = await client.query(`
      SELECT indexname
      FROM pg_indexes
      WHERE schemaname = current_schema()
        AND indexname IN (
          'uq_sensor_readings_sensor_time',
          'uq_water_level_readings_sensor_time',
          'uq_moisture_readings_sensor_time',
          'uq_sensor_location_history_sensor_time'
        )
      ORDER BY indexname;
    `);
    expect(idxRes.rows).toHaveLength(4);

    // Duplicate precheck must fail closed when duplicates exist
    await client.query(downSql);
    try {
      const ts = '2026-12-19T00:00:00.000';
      await repo.updateSensorRegistry({
        sensorId: 'IDEMP-WL-0001',
        sensorType: SensorType.WATER_LEVEL,
        lastSeen: new Date(`${ts}Z`),
      });
      await client.query(
        'INSERT INTO sensor_readings (time, sensor_id, sensor_type, value, quality_score) VALUES ($1, $2, $3, $4, $5)',
        [ts, 'IDEMP-WL-0001', 'water-level', { level: 12 }, 1]
      );
      await client.query(
        'INSERT INTO sensor_readings (time, sensor_id, sensor_type, value, quality_score) VALUES ($1, $2, $3, $4, $5)',
        [ts, 'IDEMP-WL-0001', 'water-level', { level: 12 }, 1]
      );
      await expect(client.query(upSql)).rejects.toThrow(/uq_sensor_readings_sensor_time/);
    } finally {
      await client.query('ROLLBACK').catch(() => undefined);
      await cleanupTestRows();
      await client.query(upSql);
    }
  });

  test('duplicate redelivery after partial write keeps exactly one row per (sensor_id, time) across all 4 tables', async () => {
    const ts = new Date('2026-12-19T00:00:00.000Z');
    const wlId = 'IDEMP-WL-0001';
    const msId = 'IDEMP-MS-0001';

    await repo.updateSensorRegistry({
      sensorId: wlId,
      sensorType: SensorType.WATER_LEVEL,
      lastSeen: ts,
      currentLocation: { lat: 14.5, lng: 102.1 },
    });
    await repo.updateSensorRegistry({
      sensorId: msId,
      sensorType: SensorType.MOISTURE,
      lastSeen: ts,
      currentLocation: { lat: 14.5, lng: 102.1 },
    });

    await repo.saveSensorReading({ sensorId: wlId, sensorType: SensorType.WATER_LEVEL, timestamp: ts, data: { level: 12 }, qualityScore: 1 });
    await repo.saveSensorReading({ sensorId: wlId, sensorType: SensorType.WATER_LEVEL, timestamp: ts, data: { level: 12 }, qualityScore: 1 });
    await repo.saveWaterLevelReading({ sensorId: wlId, timestamp: ts, levelCm: 12, qualityScore: 1 });
    await repo.saveWaterLevelReading({ sensorId: wlId, timestamp: ts, levelCm: 12, qualityScore: 1 });
    await repo.saveMoistureReading({ sensorId: msId, timestamp: ts, moistureSurfacePct: 40, moistureDeepPct: 55, qualityScore: 1 });
    await repo.saveMoistureReading({ sensorId: msId, timestamp: ts, moistureSurfacePct: 40, moistureDeepPct: 55, qualityScore: 1 });
    await repo.addLocationHistory({ sensorId: wlId, timestamp: ts, location: { lat: 14.5, lng: 102.1 } });
    await repo.addLocationHistory({ sensorId: wlId, timestamp: ts, location: { lat: 14.5, lng: 102.1 } });

    const counts = await Promise.all([
      client.query('SELECT COUNT(*)::int AS cnt FROM sensor_readings WHERE sensor_id = $1 AND time = $2', [wlId, '2026-12-19T00:00:00.000']),
      client.query('SELECT COUNT(*)::int AS cnt FROM water_level_readings WHERE sensor_id = $1 AND time = $2', [wlId, '2026-12-19T00:00:00.000']),
      client.query('SELECT COUNT(*)::int AS cnt FROM moisture_readings WHERE sensor_id = $1 AND time = $2', [msId, '2026-12-19T00:00:00.000']),
      client.query('SELECT COUNT(*)::int AS cnt FROM sensor_location_history WHERE sensor_id = $1 AND time = $2', [wlId, '2026-12-19T00:00:00.000']),
    ]);
    for (const res of counts) {
      expect(res.rows[0].cnt).toBe(1);
    }
  });

  test('parameterized time_bucket aggregates seeded readings accurately on disposable TimescaleDB', async () => {
    const wlId = 'IDEMP-WL-0001';
    const ts = new Date('2026-12-19T00:00:00.000Z');
    await repo.updateSensorRegistry({ sensorId: wlId, sensorType: SensorType.WATER_LEVEL, lastSeen: ts });
    await repo.saveSensorReading({ sensorId: wlId, sensorType: SensorType.WATER_LEVEL, timestamp: ts, data: { level: 12 }, qualityScore: 1 });

    const rows = await repo.getSensorReadings(
      wlId,
      new Date('2026-12-18T00:00:00.000Z'),
      new Date('2026-12-20T00:00:00.000Z'),
      '1h'
    );
    expect(rows).toHaveLength(1);
    expect(Number(rows[0].avg_value)).toBe(12);
  });
});
