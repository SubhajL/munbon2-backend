import express from 'express';
import request from 'supertest';
import type { Logger } from 'pino';
import { createWaterLevelRoutes } from './water-level.routes';
import { createMoistureRoutes } from './moisture.routes';
import { createSensorRoutes } from './sensors.routes';
import { createExternalRoutes } from './external.routes';
import { createServiceManagementRoutes } from './service-management.routes';
import { setupRoutes } from './index';
import { errorHandler } from '../middleware/error-handler';
import type { TimescaleRepository } from '../repository/timescale.repository';
import { SensorDataService } from '../services/sensor-data.service';

const mockLogger = {
  info: jest.fn(),
  error: jest.fn(),
  warn: jest.fn(),
  debug: jest.fn(),
} as unknown as Logger;

function setEnvVar(key: string, value: string | undefined): void {
  if (value === undefined) delete process.env[key];
  else process.env[key] = value;
}

describe('SQL safety & admin/token auth fail-closed routes', () => {
  const originalAdminEnv = process.env.ADMIN_TOKEN;
  const originalRidMsEnv = process.env.RID_MS_API_KEY;
  const originalValidTokensEnv = process.env.VALID_TOKENS;

  let repo: jest.Mocked<Pick<TimescaleRepository, 'query' | 'getSensorReadings' | 'getActiveSensors' | 'getSensorsByLocation'>>;
  let service: jest.Mocked<Pick<SensorDataService, 'processSensorData' | 'getSensorData' | 'getActiveSensors' | 'getSensorsByLocation'>>;
  let app: express.Express;
  let bareRouterApp: express.Express;

  beforeEach(() => {
    jest.clearAllMocks();
    delete process.env.ADMIN_TOKEN;
    delete process.env.VALID_TOKENS;
    setEnvVar('RID_MS_API_KEY', 'REDACTED');

    repo = {
      query: jest.fn().mockResolvedValue({ rows: [{ count: '0' }], rowCount: 0 }),
      getSensorReadings: jest.fn().mockResolvedValue([]),
      getActiveSensors: jest.fn().mockResolvedValue([]),
      getSensorsByLocation: jest.fn().mockResolvedValue([]),
    };

    service = {
      processSensorData: jest.fn().mockResolvedValue(undefined),
      getSensorData: jest.fn().mockResolvedValue([]),
      getActiveSensors: jest.fn().mockResolvedValue([]),
      getSensorsByLocation: jest.fn().mockResolvedValue([]),
    };

    app = express();
    app.use(express.json());
    setupRoutes(app, {
      sensorDataService: service as unknown as SensorDataService,
      timescaleRepo: repo as unknown as TimescaleRepository,
      logger: mockLogger,
    });
    app.use(errorHandler);

    // Standalone routers without errorHandler (matches existing route specs)
    bareRouterApp = express();
    bareRouterApp.use(express.json());
    bareRouterApp.use('/api/v1', createWaterLevelRoutes({ repository: repo as unknown as TimescaleRepository, logger: mockLogger }));
    bareRouterApp.use('/api/v1', createMoistureRoutes({ repository: repo as unknown as TimescaleRepository, logger: mockLogger }));
    bareRouterApp.use('/api/v1', createSensorRoutes({
      repository: repo as unknown as TimescaleRepository,
      sensorDataService: service as unknown as SensorDataService,
      logger: mockLogger,
    }));
    bareRouterApp.use('/api/v1/external', createExternalRoutes({ repository: repo as unknown as TimescaleRepository, logger: mockLogger }));
    bareRouterApp.use('/api/v1', createServiceManagementRoutes({ repository: repo as unknown as TimescaleRepository }));
  });

  afterAll(() => {
    setEnvVar('ADMIN_TOKEN', originalAdminEnv);
    setEnvVar('RID_MS_API_KEY', originalRidMsEnv);
    setEnvVar('VALID_TOKENS', originalValidTokensEnv);
  });

  describe('GET /api/v1/water-levels', () => {
    test.each([
      'desc; DROP TABLE water_level_readings;--',
      'asc NULLS FIRST',
      'invalid',
    ])('rejects unsafe sortOrder "%s" with 400 and zero DB calls', async (sortOrder) => {
      const res = await request(bareRouterApp).get('/api/v1/water-levels').query({ sortOrder });
      expect(res.status).toBe(400);
      expect(res.body.error).toMatch(/sortOrder/i);
      expect(repo.query).not.toHaveBeenCalled();
    });

    test('rejects repeated sortOrder array param with 400 and zero DB calls', async () => {
      const res = await request(bareRouterApp).get('/api/v1/water-levels?sortOrder=asc&sortOrder=desc');
      expect(res.status).toBe(400);
      expect(repo.query).not.toHaveBeenCalled();
    });

    test('accepts valid sortOrder asc and emits canonical ASC', async () => {
      repo.query
        .mockResolvedValueOnce({ rows: [] })
        .mockResolvedValueOnce({ rows: [{ count: '0' }] });

      const res = await request(bareRouterApp).get('/api/v1/water-levels').query({ sortOrder: 'asc' });
      expect(res.status).toBe(200);
      const [sql] = repo.query.mock.calls[0];
      expect(sql).toContain('ORDER BY time ASC');
    });
  });

  describe('GET /api/v1/water-levels/aggregated & /comparison', () => {
    test.each(['toString', 'constructor', '__proto__', 'avg; SELECT 1'])(
      'rejects prototype or invalid aggregation "%s" with 400 and zero DB calls',
      async (aggregation) => {
        const res = await request(bareRouterApp)
          .get('/api/v1/water-levels/aggregated')
          .query({ aggregation });
        expect(res.status).toBe(400);
        expect(res.body.error).toMatch(/aggregation/i);
        expect(repo.query).not.toHaveBeenCalled();
      }
    );

    test.each(['1us', '0s', '-1h', '1h; DROP TABLE x'])(
      'rejects unsafe interval "%s" on /water-levels/aggregated with 400 and zero DB calls',
      async (interval) => {
        const res = await request(bareRouterApp)
          .get('/api/v1/water-levels/aggregated')
          .query({ interval });
        expect(res.status).toBe(400);
        expect(res.body.error).toMatch(/interval/i);
        expect(repo.query).not.toHaveBeenCalled();
      }
    );

    test('normalizes valid interval "1h" to bound "1 hour" on /water-levels/aggregated', async () => {
      repo.query.mockResolvedValueOnce({ rows: [] });
      const res = await request(bareRouterApp)
        .get('/api/v1/water-levels/aggregated')
        .query({ interval: '1h', aggregation: 'max' });
      expect(res.status).toBe(200);
      const [sql, params] = repo.query.mock.calls[0];
      expect(sql).toContain('time_bucket($1::interval, time)');
      expect(sql).toContain('MAX(level_cm)');
      expect(params[0]).toBe('1 hour');
    });

    test('rejects unsafe interval on /water-levels/comparison with 400 and zero DB calls', async () => {
      const res = await request(bareRouterApp)
        .get('/api/v1/water-levels/comparison')
        .query({ sensorIds: 'AWD-0001', interval: '1us' });
      expect(res.status).toBe(400);
      expect(repo.query).not.toHaveBeenCalled();
    });
  });

  describe('GET /api/v1/moisture & /aggregated', () => {
    test('rejects SQLi sortOrder with 400 and zero DB calls', async () => {
      const res = await request(bareRouterApp)
        .get('/api/v1/moisture')
        .query({ sortOrder: 'desc; SELECT pg_sleep(5);--' });
      expect(res.status).toBe(400);
      expect(repo.query).not.toHaveBeenCalled();
    });

    test('rejects unsafe interval on /moisture/aggregated with 400 and zero DB calls', async () => {
      const res = await request(bareRouterApp)
        .get('/api/v1/moisture/aggregated')
        .query({ interval: '1us' });
      expect(res.status).toBe(400);
      expect(repo.query).not.toHaveBeenCalled();
    });
  });

  describe('GET /api/v1/sensors & readings & statistics', () => {
    test.each([
      'name',
      'description',
      'last_seen; DROP TABLE sensor_registry;--',
      '__proto__',
    ])('rejects unallowlisted sortBy "%s" with 400 and zero DB calls', async (sortBy) => {
      const res = await request(bareRouterApp).get('/api/v1/sensors').query({ sortBy });
      expect(res.status).toBe(400);
      expect(res.body.error).toMatch(/sortBy/i);
      expect(repo.query).not.toHaveBeenCalled();
    });

    test('rejects repeated sortBy array param with 400 and zero DB calls', async () => {
      const res = await request(bareRouterApp).get('/api/v1/sensors?sortBy=last_seen&sortBy=sensor_id');
      expect(res.status).toBe(400);
      expect(repo.query).not.toHaveBeenCalled();
    });

    test('accepts SELECT alias sortBy "total_readings" without s. prefix', async () => {
      repo.query
        .mockResolvedValueOnce({ rows: [] })
        .mockResolvedValueOnce({ rows: [{ count: '0' }] });

      const res = await request(bareRouterApp)
        .get('/api/v1/sensors')
        .query({ sortBy: 'total_readings', sortOrder: 'asc' });
      expect(res.status).toBe(200);
      const [sql] = repo.query.mock.calls[0];
      expect(sql).toContain('ORDER BY total_readings ASC');
    });

    test('rejects unsafe interval on /sensors/:sensorId/readings with 400 and zero DB calls', async () => {
      const res = await request(bareRouterApp)
        .get('/api/v1/sensors/AWD-0001/readings')
        .query({ aggregation: 'avg', interval: '1us' });
      expect(res.status).toBe(400);
      expect(repo.query).not.toHaveBeenCalled();
    });

    test('rejects prototype period "toString" on /sensors/:sensorId/statistics with 400 and zero DB calls', async () => {
      const res = await request(bareRouterApp)
        .get('/api/v1/sensors/AWD-0001/statistics')
        .query({ period: 'toString' });
      expect(res.status).toBe(400);
      expect(repo.query).not.toHaveBeenCalled();
    });

    test('parameterizes period interval on /sensors/:sensorId/statistics', async () => {
      repo.query.mockResolvedValueOnce({ rows: [] });
      const res = await request(bareRouterApp)
        .get('/api/v1/sensors/AWD-0001/statistics')
        .query({ period: '7d' });
      expect(res.status).toBe(404);
      const [sql, params] = repo.query.mock.calls[0];
      expect(sql).toContain('NOW() - $2::interval');
      expect(sql).not.toContain("'7 days'");
      expect(params).toEqual(['AWD-0001', '7 days']);
    });
  });

  describe('GET /api/v1/external/rid-ms/readings', () => {
    test('rejects unsafe interval with 400 and zero DB calls', async () => {
      const res = await request(bareRouterApp)
        .get('/api/v1/external/rid-ms/readings')
        .set('x-api-key', 'REDACTED')
        .query({ interval: '1us' });
      expect(res.status).toBe(400);
      expect(repo.query).not.toHaveBeenCalled();
    });
  });

  describe('Admin & device-route auth hardening', () => {
    test('POST /api/v1/admin/query fails closed when ADMIN_TOKEN is unset', async () => {
      const res = await request(app)
        .post('/api/v1/admin/query')
        .send({ query: 'SELECT 1' });
      expect(res.status).toBe(401);
      expect(repo.query).not.toHaveBeenCalled();
    });

    test('GET /api/v1/admin/smoothing/params fails closed when ADMIN_TOKEN is unset', async () => {
      const res = await request(bareRouterApp).get('/api/v1/admin/smoothing/params');
      expect(res.status).toBe(401);
      expect(repo.query).not.toHaveBeenCalled();
    });

    test('POST /api/v1/admin/smoothing/params fails closed when ADMIN_TOKEN is unset or blank', async () => {
      setEnvVar('ADMIN_TOKEN', '   ');
      const res = await request(bareRouterApp)
        .post('/api/v1/admin/smoothing/params')
        .set('x-admin-token', '   ')
        .send({ sensorId: '*', w: 12, kx: 3, kv: 4, alpha: 0.25 });
      expect(res.status).toBe(401);
      expect(repo.query).not.toHaveBeenCalled();
    });

    test('POST /api/v1/admin/query rejects missing or non-string query with 400', async () => {
      setEnvVar('ADMIN_TOKEN', 'REDACTED');
      const missingRes = await request(app)
        .post('/api/v1/admin/query')
        .set('x-admin-token', 'REDACTED');
      expect(missingRes.status).toBe(400);

      const numRes = await request(app)
        .post('/api/v1/admin/query')
        .set('x-admin-token', 'REDACTED')
        .send({ query: 123 });
      expect(numRes.status).toBe(400);
      expect(repo.query).not.toHaveBeenCalled();
    });

    test('POST /api/v1/admin/query accepts matching configured header via constant-time check', async () => {
      setEnvVar('ADMIN_TOKEN', 'REDACTED');
      repo.query.mockResolvedValueOnce({ rows: [{ ok: 1 }], rowCount: 1 });
      const res = await request(app)
        .post('/api/v1/admin/query')
        .set('x-admin-token', 'REDACTED')
        .send({ query: 'SELECT 1 AS ok' });
      expect(res.status).toBe(200);
      expect(res.body.rowCount).toBe(1);
    });

    test('POST /api/v1/toString/telemetry cannot bypass VALID_TOKENS via Object.prototype', async () => {
      const res = await request(app)
        .post('/api/v1/toString/telemetry')
        .send({ deviceID: 'AWD-0001', level: 10 });
      expect(res.status).toBe(401);
      expect(service.processSensorData).not.toHaveBeenCalled();
    });

    test('GET /api/v1/:token/attributes ignores whitespace-only VALID_TOKENS and prototype/array sharedKeys', async () => {
      setEnvVar('VALID_TOKENS', '  :group,tok:  ,valid-key:grp');
      const blankRes = await request(app).get('/api/v1/tok/attributes');
      expect(blankRes.status).toBe(401);

      const protoRes = await request(app)
        .get('/api/v1/valid-key/attributes')
        .query({ sharedKeys: 'toString' });
      expect(protoRes.status).toBe(200);
      expect(protoRes.body).toEqual({});

      const arrRes = await request(app).get('/api/v1/valid-key/attributes?sharedKeys=interval&sharedKeys=thresholds');
      expect(arrRes.status).toBe(200);
      expect(arrRes.body).toEqual({});
    });

    test('GET /api/v1/sensors/:id/data surfaces InvalidQueryParameterError as 400 JSON via errorHandler', async () => {
      const { InvalidQueryParameterError } = await import('../utils/sql-validation');
      service.getSensorData.mockRejectedValueOnce(new InvalidQueryParameterError('Invalid interval'));
      const res = await request(app)
        .get('/api/v1/sensors/AWD-0001/data')
        .query({ aggregation: "1h'); DROP TABLE sensor_readings;--" });
      expect(res.status).toBe(400);
      expect(res.body.error.statusCode).toBe(400);
    });
  });
});
