const { describe, test, expect, beforeAll, beforeEach, afterAll } = require('@jest/globals');
const fs = require('fs');
const path = require('path');
const { Pool } = require('pg');
const { TimescaleRepository } = require('../timescaleRepository');
const { applyOutboxMigrations } = require('../../migrations/outboxMigrationRunner');
const {
  resolveDisposableSmartfarmDbConfigs,
  verifyDisposableDbIdentity
} = require('../../config/disposableDbGuard');

describe('TimescaleRepository - Outbox (disposable DB)', () => {
  let pool;
  let repository;

  beforeAll(async () => {
    const { sensorDb } = resolveDisposableSmartfarmDbConfigs(process.env);
    pool = new Pool(sensorDb.poolConfig);
    const client = await pool.connect();
    try {
      await verifyDisposableDbIdentity(client, sensorDb.database);
      await client.query(`
        CREATE TABLE IF NOT EXISTS public.moisture_readings (
          time TIMESTAMPTZ NOT NULL,
          sensor_id TEXT NOT NULL,
          moisture_surface_pct DOUBLE PRECISION,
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
      client.release();
    }
    await applyOutboxMigrations(pool);
    repository = new TimescaleRepository(pool, {
      control: 'water_control_smartfarm',
      planning: 'ros_gis_smartfarm'
    });
  });

  beforeEach(async () => {
    await pool.query('DELETE FROM water_control_smartfarm.sensor_event_deliveries');
    await pool.query('DELETE FROM water_control_smartfarm.sensor_readings_outbox');
  });

  afterAll(async () => {
    if (pool) await pool.end();
  });

  describe('fetchUnprocessedOutboxEntries', () => {
    test('returns unprocessed rows only', async () => {
      await pool.query(`
        INSERT INTO water_control_smartfarm.sensor_readings_outbox
          (sensor_id, sensor_type, value, timestamp, processed_at)
        VALUES
          ('00000001', 'moisture', 45.5, NOW(), NOW()),
          ('00000002', 'moisture', 50.0, NOW(), NULL),
          ('00000003', 'water_level', 30.0, NOW(), NULL)
      `);
      const entries = await repository.fetchUnprocessedOutboxEntries(pool);
      expect(entries).toHaveLength(2);
      expect(entries.every((e) => e.processedAt === null)).toBe(true);
      expect(entries.map((e) => e.sensorId).sort()).toEqual(['00000002', '00000003']);
    });

    test('respects limit parameter', async () => {
      const values = Array.from(
        { length: 150 },
        (_, i) => `('sensor${i.toString().padStart(8, '0')}', 'moisture', ${40 + i}, NOW(), NULL)`
      ).join(',');
      await pool.query(`
        INSERT INTO water_control_smartfarm.sensor_readings_outbox
          (sensor_id, sensor_type, value, timestamp, processed_at)
        VALUES ${values}
      `);
      const entries = await repository.fetchUnprocessedOutboxEntries(pool, 100);
      expect(entries).toHaveLength(100);
    });

    test('returns oldest entries first', async () => {
      await pool.query(`
        INSERT INTO water_control_smartfarm.sensor_readings_outbox
          (sensor_id, sensor_type, value, timestamp, created_at, processed_at)
        VALUES
          ('00000001', 'moisture', 45.5, NOW(), NOW() - INTERVAL '3 minutes', NULL),
          ('00000002', 'moisture', 50.0, NOW(), NOW() - INTERVAL '1 minute', NULL),
          ('00000003', 'water_level', 30.0, NOW(), NOW() - INTERVAL '2 minutes', NULL)
      `);
      const entries = await repository.fetchUnprocessedOutboxEntries(pool);
      expect(entries.map((e) => e.sensorId)).toEqual(['00000001', '00000003', '00000002']);
    });

    test('returns empty array when no unprocessed entries', async () => {
      await pool.query(`
        INSERT INTO water_control_smartfarm.sensor_readings_outbox
          (sensor_id, sensor_type, value, timestamp, processed_at)
        VALUES ('00000001', 'moisture', 45.5, NOW(), NOW())
      `);
      expect(await repository.fetchUnprocessedOutboxEntries(pool)).toEqual([]);
    });
  });

  describe('markOutboxEntryProcessed', () => {
    test('sets processed_at timestamp and is idempotent', async () => {
      const id = await repository.insertOutboxEntry(pool, {
        sensorId: '00000001',
        sensorType: 'moisture',
        value: 45.5,
        timestamp: new Date('2025-10-23T10:00:00Z')
      });
      const processedAt = new Date('2025-10-23T10:05:00Z');
      await repository.markOutboxEntryProcessed(pool, id, processedAt);
      await expect(repository.markOutboxEntryProcessed(pool, id, processedAt)).resolves.not.toThrow();
      const res = await pool.query(
        'SELECT processed_at FROM water_control_smartfarm.sensor_readings_outbox WHERE id = $1',
        [id]
      );
      expect(res.rows[0].processed_at).toEqual(processedAt);
    });

    test('uses current time when processedAt not provided', async () => {
      const id = await repository.insertOutboxEntry(pool, {
        sensorId: '00000002',
        sensorType: 'moisture',
        value: 46.0,
        timestamp: new Date()
      });
      const before = new Date();
      await repository.markOutboxEntryProcessed(pool, id);
      const after = new Date();
      const res = await pool.query(
        'SELECT processed_at FROM water_control_smartfarm.sensor_readings_outbox WHERE id = $1',
        [id]
      );
      expect(res.rows[0].processed_at.getTime()).toBeGreaterThanOrEqual(before.getTime());
      expect(res.rows[0].processed_at.getTime()).toBeLessThanOrEqual(after.getTime());
    });
  });

  describe('insertOutboxEntry', () => {
    test('creates new outbox row with null processed_at', async () => {
      const ts = new Date('2025-10-23T10:00:00Z');
      const id = await repository.insertOutboxEntry(pool, {
        sensorId: '00000001',
        sensorType: 'moisture',
        value: 45.5,
        timestamp: ts
      });
      expect(id).toBeGreaterThan(0);
      const res = await pool.query(
        'SELECT * FROM water_control_smartfarm.sensor_readings_outbox WHERE id = $1',
        [id]
      );
      expect(res.rows[0].sensor_id).toBe('00000001');
      expect(res.rows[0].processed_at).toBeNull();
    });
  });

  describe('deleteProcessedOutboxEntries', () => {
    test('deletes only processed entries older than threshold and protects non-terminal deliveries', async () => {
      const oldDate = new Date('2025-10-15T10:00:00Z');
      const recentDate = new Date('2025-10-22T10:00:00Z');
      await pool.query(
        `
        INSERT INTO water_control_smartfarm.sensor_readings_outbox
          (sensor_id, sensor_type, value, timestamp, processed_at)
        VALUES
          ('00000001', 'moisture', 45.5, NOW(), $1),
          ('00000002', 'moisture', 50.0, NOW(), $2),
          ('00000003', 'moisture', 55.0, NOW(), NULL),
          ('00000004', 'water_level', 30.0, NOW(), $1)
        `,
        [oldDate, recentDate]
      );
      const deletedCount = await repository.deleteProcessedOutboxEntries(pool, new Date('2025-10-20T00:00:00Z'));
      expect(deletedCount).toBe(2);
      const remaining = await pool.query(
        'SELECT sensor_id FROM water_control_smartfarm.sensor_readings_outbox ORDER BY sensor_id'
      );
      expect(remaining.rows.map((r) => r.sensor_id)).toEqual(['00000002', '00000003']);
    });

    test('succeeds under ON DELETE RESTRICT when invoked with a PoolClient', async () => {
      const id = await repository.insertOutboxEntry(pool, {
        sensorId: '00000055',
        sensorType: 'moisture',
        value: 35.0,
        timestamp: new Date()
      });
      const [claimed] = await repository.claimOutboxBatch(pool, 10);
      expect(claimed.id).toBe(id);
      await repository.recordDeliveryOutcome(pool, {
        outboxId: claimed.id,
        attemptId: claimed.attemptId,
        status: 'completed',
        processedAt: new Date('2025-01-01T00:00:00Z')
      });
      const client = await pool.connect();
      try {
        const deleted = await repository.deleteProcessedOutboxEntries(client, new Date('2025-02-01T00:00:00Z'));
        expect(deleted).toBe(1);
      } finally {
        client.release();
      }
    });
  });

  describe('getOutboxBacklogCount', () => {
    test('counts only unprocessed rows', async () => {
      await pool.query(`
        INSERT INTO water_control_smartfarm.sensor_readings_outbox
          (sensor_id, sensor_type, value, timestamp, processed_at)
        VALUES
          ('00000001', 'moisture', 45.5, NOW(), NULL),
          ('00000002', 'moisture', 50.0, NOW(), NOW()),
          ('00000003', 'water_level', 30.0, NOW(), NULL)
      `);
      expect(await repository.getOutboxBacklogCount(pool)).toBe(2);
    });
  });

  describe('durable delivery lifecycle & crash hold', () => {
    test('holds unresolved in-flight deliveries on startup and refuses down migration', async () => {
      const id = await repository.insertOutboxEntry(pool, {
        sensorId: '00000077',
        sensorType: 'moisture',
        value: 41.2,
        timestamp: new Date()
      });
      const [target] = await repository.claimOutboxBatch(pool, 10);
      expect(target.id).toBe(id);
      await repository.markCommandStarted(pool, { outboxId: target.id, attemptId: target.attemptId });
      const heldCount = await repository.holdUnresolvedDeliveriesOnStartup(pool);
      expect(heldCount).toBe(1);
      const res = await pool.query(
        'SELECT status, error_code FROM water_control_smartfarm.sensor_event_deliveries WHERE outbox_id = $1',
        [target.id]
      );
      expect(res.rows[0]).toEqual({
        status: 'held',
        error_code: 'UNRESOLVED_IN_FLIGHT_RESTART'
      });

      const downSql = fs.readFileSync(
        path.resolve(__dirname, '../../../migrations/outbox/001_sensor_delivery_state.down.sql'),
        'utf8'
      );
      await expect(pool.query(downSql)).rejects.toThrow(/Cannot revert 001_sensor_delivery_state/);
    });
  });
});
