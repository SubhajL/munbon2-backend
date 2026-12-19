import type { Logger } from 'pino';
import * as pg from 'pg';
import { TimescaleRepository } from './timescale.repository';
import { DualWriteRepository } from './dual-write.repository';
import { SmartFarmRepository } from './smartfarm.repository';
import { SensorType } from '../models/sensor.model';
import { InvalidQueryParameterError } from '../utils/sql-validation';

jest.mock('pg', () => {
  const actual = jest.requireActual('pg');
  const query = jest.fn().mockResolvedValue({ rows: [] });
  const connect = jest.fn().mockResolvedValue({ query, release: jest.fn() });
  const end = jest.fn().mockResolvedValue(undefined);
  const instances: any[] = [];
  class MockPool {
    config: any;
    query = query;
    connect = connect;
    end = end;
    on = jest.fn();
    constructor(cfg: any) {
      this.config = cfg;
      instances.push(this);
    }
  }
  return { ...actual, Pool: MockPool, __mock: { query, connect, end, instances } };
});

const getPgMock = () => (pg as any).__mock as {
  query: jest.Mock;
  connect: jest.Mock;
  end: jest.Mock;
  instances: any[];
};

const makeLogger = (): Logger => ({
  info: jest.fn(),
  warn: jest.fn(),
  error: jest.fn(),
  debug: jest.fn(),
  child: jest.fn().mockReturnThis(),
} as unknown as Logger);

describe('TimescaleRepository, SmartFarmRepository & DualWriteRepository', () => {
  const origSchema = process.env.TIMESCALE_SCHEMA;
  const origConfigSchema = process.env.CONFIG_DB_SCHEMA;

  beforeEach(() => {
    const mock = getPgMock();
    mock.query.mockReset().mockResolvedValue({ rows: [] });
    mock.connect.mockReset().mockResolvedValue({ query: mock.query, release: jest.fn() });
    mock.end.mockReset().mockResolvedValue(undefined);
    mock.instances.length = 0;
    delete process.env.TIMESCALE_SCHEMA;
    delete process.env.CONFIG_DB_SCHEMA;
  });

  afterAll(() => {
    if (origSchema === undefined) delete process.env.TIMESCALE_SCHEMA;
    else process.env.TIMESCALE_SCHEMA = origSchema;
    if (origConfigSchema === undefined) delete process.env.CONFIG_DB_SCHEMA;
    else process.env.CONFIG_DB_SCHEMA = origConfigSchema;
  });

  test('TimescaleRepository validates TIMESCALE_SCHEMA identifier', () => {
    process.env.TIMESCALE_SCHEMA = 'public; DROP TABLE x;--';
    expect(() => new TimescaleRepository({ host: '127.0.0.1', port: 5432, database: 'sensor_data_test' })).toThrow();
  });

  test('SmartFarmRepository validates CONFIG_DB_SCHEMA identifier', async () => {
    process.env.CONFIG_DB_SCHEMA = 'bad;schema';
    const repo = new SmartFarmRepository({ host: '127.0.0.1', port: 5432, database: 'sensor_data_test' });
    await expect(repo.getPlotMappingsBySensorIds(['0001-0001'])).rejects.toThrow();
  });

  test('TimescaleRepository.getSensorReadings parameterizes time_bucket and rejects SQLi', async () => {
    const repo = new TimescaleRepository({ host: '127.0.0.1', port: 5432, database: 'sensor_data_test' });
    const start = new Date('2026-12-18T00:00:00.000Z');
    const end = new Date('2026-12-19T00:00:00.000Z');

    await expect(
      repo.getSensorReadings('AWD-0001', start, end, "1 hour'); DROP TABLE sensor_readings;--")
    ).rejects.toBeInstanceOf(InvalidQueryParameterError);
    expect(getPgMock().query).not.toHaveBeenCalled();

    await repo.getSensorReadings('AWD-0001', start, end, '15m');
    const [sql, params] = getPgMock().query.mock.calls[0];
    expect(sql).toContain('time_bucket($4::interval, time)');
    expect(params).toEqual(['AWD-0001', start, end, '15 minutes']);
  });

  test('TimescaleRepository writes are idempotent with ON CONFLICT and UTC timestamps', async () => {
    const repo = new TimescaleRepository({ host: '127.0.0.1', port: 5432, database: 'sensor_data_test' });
    const ts = new Date('2026-12-19T01:02:03.000Z');

    await repo.saveSensorReading({
      sensorId: 'AWD-0001',
      sensorType: SensorType.WATER_LEVEL,
      timestamp: ts,
      data: { level: 10 },
      qualityScore: 1,
    });
    await repo.saveWaterLevelReading({
      sensorId: 'AWD-0001',
      timestamp: ts,
      levelCm: 10,
      qualityScore: 1,
    });
    await repo.saveMoistureReading({
      sensorId: '0001-0001',
      timestamp: ts,
      moistureSurfacePct: 50,
      moistureDeepPct: 60,
      qualityScore: 1,
    });
    await repo.addLocationHistory({
      sensorId: 'AWD-0001',
      timestamp: ts,
      location: { lat: 14.5, lng: 102.1 },
    });
    await repo.updateSensorRegistry({
      sensorId: 'AWD-0001',
      sensorType: SensorType.WATER_LEVEL,
      lastSeen: ts,
    });

    const calls = getPgMock().query.mock.calls;
    for (let i = 0; i < 4; i++) {
      expect(calls[i][0]).toContain('ON CONFLICT (sensor_id, time) DO NOTHING');
    }
    expect(calls[3][1][1]).toBe('2026-12-19T01:02:03.000');
    expect(calls[4][0]).toContain('COALESCE(EXCLUDED.location_lat, sensor_registry.location_lat)');
    expect(calls[4][0]).toContain('GREATEST(sensor_registry.last_seen, EXCLUDED.last_seen)');
    expect(calls[4][0]).toContain("COALESCE(sensor_registry.metadata, '{}'::jsonb)");
  });

  test('TimescaleRepository.ensureIdempotentIndexes creates all 4 named unique indexes', async () => {
    const repo = new TimescaleRepository({ host: '127.0.0.1', port: 5432, database: 'sensor_data_test' });
    await repo.ensureIdempotentIndexes();
    const sqlAll = getPgMock().query.mock.calls.map((c) => c[0]).join('\n');
    expect(sqlAll).toContain('uq_sensor_readings_sensor_time');
    expect(sqlAll).toContain('uq_water_level_readings_sensor_time');
    expect(sqlAll).toContain('uq_moisture_readings_sensor_time');
    expect(sqlAll).toContain('uq_sensor_location_history_sensor_time');
  });

  test('DualWriteRepository does not allocate ec2 Pool when disabled', () => {
    new DualWriteRepository(
      {
        local: { host: '127.0.0.1', port: 5432, database: 'sensor_data_test' },
        ec2: { host: '127.0.0.1', port: 5432, database: 'ec2_test' },
        enableDualWrite: false,
      },
      makeLogger()
    );
    expect(getPgMock().instances).toHaveLength(1);
  });

  test('DualWriteRepository throws on local failure and on EC2 failure when failOnEc2Error defaults true', async () => {
    const repo = new DualWriteRepository(
      {
        local: { host: '127.0.0.1', port: 5432, database: 'sensor_data_test' },
        ec2: { host: '127.0.0.1', port: 5432, database: 'ec2_test' },
        enableDualWrite: true,
        retryAttempts: 2,
        retryDelay: 1,
        ec2WriteTimeout: 500,
      },
      makeLogger()
    );

    const localInstance = getPgMock().instances[0];
    const ec2Instance = getPgMock().instances[1];
    localInstance.query = jest.fn().mockRejectedValueOnce(new Error('local boom'));
    ec2Instance.query = jest.fn().mockResolvedValue({ rows: [] });

    await expect(
      repo.saveWaterLevelReading({
        sensorId: 'AWD-0001',
        timestamp: new Date('2026-12-19T00:00:00.000Z'),
        levelCm: 10,
        qualityScore: 1,
      })
    ).rejects.toThrow('local boom');

    localInstance.query = jest.fn().mockResolvedValue({ rows: [] });
    ec2Instance.query = jest.fn().mockRejectedValue(new Error('ec2 boom'));

    await expect(
      repo.saveWaterLevelReading({
        sensorId: 'AWD-0001',
        timestamp: new Date('2026-12-19T00:00:00.000Z'),
        levelCm: 10,
        qualityScore: 1,
      })
    ).rejects.toThrow(/EC2 write failed/i);
  });

  test('DualWriteRepository.initialize runs read-only index verification on ec2Repo (no DDL) and fails closed if missing', async () => {
    const repo = new DualWriteRepository(
      {
        local: { host: '127.0.0.1', port: 5432, database: 'sensor_data_test' },
        ec2: { host: '127.0.0.1', port: 5432, database: 'ec2_test' },
        enableDualWrite: true,
      },
      makeLogger()
    );

    const ec2Query = jest.fn()
      .mockResolvedValueOnce({ rows: [{ '?column?': 1 }] })
      .mockResolvedValueOnce({
        rows: [
          { indexname: 'uq_sensor_readings_sensor_time' },
          { indexname: 'uq_water_level_readings_sensor_time' },
          { indexname: 'uq_moisture_readings_sensor_time' },
        ],
      });
    getPgMock().instances[1].query = ec2Query;

    await expect(repo.initialize()).rejects.toThrow(/uq_sensor_location_history_sensor_time/);
    const ec2Sql = ec2Query.mock.calls.map((c) => c[0]).join('\n');
    expect(ec2Sql).toContain('pg_indexes');
    expect(ec2Sql).not.toContain('CREATE UNIQUE INDEX');
  });

  test('DualWriteRepository.ensureSensorRegistered uses reading.timestamp instead of wall-clock Date and swallows late timeout rejection', async () => {
    const repo = new DualWriteRepository(
      {
        local: { host: '127.0.0.1', port: 5432, database: 'sensor_data_test' },
        ec2: { host: '127.0.0.1', port: 5432, database: 'ec2_test' },
        enableDualWrite: true,
        retryAttempts: 1,
        ec2WriteTimeout: 10,
      },
      makeLogger()
    );

    const localInstance = getPgMock().instances[0];
    const ec2Instance = getPgMock().instances[1];
    localInstance.query = jest.fn().mockResolvedValue({ rows: [] });
    ec2Instance.query = jest.fn().mockResolvedValue({ rows: [] });

    await repo.saveWaterLevelReading({
      sensorId: 'AWD-0001',
      timestamp: new Date('2025-06-10T00:00:00.000Z'),
      levelCm: 10,
      qualityScore: 1,
    });
    expect(ec2Instance.query.mock.calls[0][1][5]).toBe('2025-06-10T00:00:00.000');

    // Late rejection after timeout must not emit unhandledRejection
    let rejectLate!: (err: Error) => void;
    ec2Instance.query = jest.fn()
      .mockResolvedValueOnce({ rows: [] })
      .mockImplementationOnce(
        () =>
          new Promise((_, reject) => {
            rejectLate = reject;
          })
      );

    const unhandled: unknown[] = [];
    const onUnhandled = (reason: unknown) => unhandled.push(reason);
    process.on('unhandledRejection', onUnhandled);
    try {
      await expect(
        repo.saveWaterLevelReading({
          sensorId: 'AWD-0001',
          timestamp: new Date('2025-06-10T00:05:00.000Z'),
          levelCm: 11,
          qualityScore: 1,
        })
      ).rejects.toThrow(/EC2 write timeout/i);
      rejectLate(new Error('late socket reset'));
      await new Promise((resolve) => setTimeout(resolve, 15));
      expect(unhandled).toHaveLength(0);
    } finally {
      process.off('unhandledRejection', onUnhandled);
    }
  });
});
