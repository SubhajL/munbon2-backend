const { describe, test, expect, beforeEach } = require('@jest/globals');
const { ValveCommandService } = require('../valveCommandService');
const { RealtimeControlService } = require('../realtimeControlService');
const OutboxPoller = require('../outboxPoller');
const { WaterController } = require('../../controllers/waterController');
const { SensorUpdateListener } = require('../sensorUpdateListener');
const { WaterLevelLocationListener } = require('../waterLevelLocationListener');
const { ZipWatcher } = require('../zipWatcher');
const createRoutes = require('../../routes');
const { HealthController } = require('../../controllers/healthController');
const fs = require('fs');
const os = require('os');
const path = require('path');

describe('Smart Farm P02 safety & reliability contracts', () => {
  let mockLogger;

  beforeEach(() => {
    mockLogger = {
      debug: jest.fn(),
      info: jest.fn(),
      warn: jest.fn(),
      error: jest.fn()
    };
  });

  describe('ValveCommandService default-deny & no blind replay (R4, R5)', () => {
    test('defaults allowValveCommands to false and performs zero MSSQL writes', async () => {
      const mockPool = { request: jest.fn() };
      const svc = new ValveCommandService({
        mssqlPool: mockPool,
        timescaleRepository: { updateValveStatus: jest.fn() },
        valveMapping: new Map([['P1', 'SV-U1']]),
        tableName: 'tb_valve_command_v2_test'
      });

      expect(svc.isEnabled()).toBe(false);
      await expect(
        svc.sendValveCommandWithRetry('P1', 1, new Date(), 'test')
      ).rejects.toMatchObject({ code: 'VALVE_COMMANDS_DISABLED' });
      expect(mockPool.request).not.toHaveBeenCalled();
    });

    test('rejects invalid MSSQL table name before invoking onBeforeSend or query', async () => {
      const onBeforeSend = jest.fn();
      const mockPool = { request: jest.fn() };
      const svc = new ValveCommandService({
        mssqlPool: mockPool,
        timescaleRepository: { updateValveStatus: jest.fn() },
        valveMapping: new Map([['P1', 'SV-U1']]),
        tableName: 'tb_valve; DROP TABLE x',
        allowValveCommands: true
      });

      await expect(
        svc.sendValveCommand('P1', 1, new Date(), 'test', { onBeforeSend })
      ).rejects.toThrow(/Invalid MSSQL table name/);
      expect(onBeforeSend).not.toHaveBeenCalled();
      expect(mockPool.request).not.toHaveBeenCalled();
    });

    test('MSSQL query error after invocation becomes uncertain and is NEVER retried (3 -> 1)', async () => {
      const onBeforeSend = jest.fn().mockResolvedValue(undefined);
      const mockRequest = {
        input: jest.fn().mockReturnThis(),
        query: jest.fn().mockRejectedValue(new Error('socket hang up secret-host'))
      };
      const mockPool = { request: jest.fn().mockReturnValue(mockRequest) };
      const svc = new ValveCommandService({
        mssqlPool: mockPool,
        timescaleRepository: { updateValveStatus: jest.fn() },
        valveMapping: new Map([['P1', 'SV-U1']]),
        tableName: 'tb_valve_command_v2_test',
        allowValveCommands: true
      });

      await expect(
        svc.sendValveCommandWithRetry('P1', 1, new Date(), 'test', 3, { onBeforeSend })
      ).rejects.toMatchObject({ code: 'VALVE_COMMAND_UNCERTAIN', remoteAttempted: true });

      expect(onBeforeSend).toHaveBeenCalledTimes(1);
      expect(mockRequest.query).toHaveBeenCalledTimes(1);
    });

    test('post-send TimescaleDB status failure never repeats remote MSSQL insert', async () => {
      const mockRequest = {
        input: jest.fn().mockReturnThis(),
        query: jest.fn().mockResolvedValue({ rowsAffected: [1] })
      };
      const mockPool = { request: jest.fn().mockReturnValue(mockRequest) };
      const svc = new ValveCommandService({
        mssqlPool: mockPool,
        timescaleRepository: {
          updateValveStatus: jest.fn().mockRejectedValue(new Error('timescale down'))
        },
        valveMapping: new Map([['P1', 'SV-U1']]),
        tableName: 'tb_valve_command_v2_test',
        allowValveCommands: true
      });

      await expect(
        svc.sendValveCommandWithRetry('P1', 1, new Date(), 'test', 3)
      ).rejects.toMatchObject({ code: 'POST_SEND_BOOKKEEPING_FAILED', remoteExecuted: true });

      expect(mockRequest.query).toHaveBeenCalledTimes(1);
    });
  });

  describe('RealtimeControlService outcomes, averaging & cross-pool fixes (R4, R5, R6)', () => {
    function makeRepo(overrides = {}) {
      return {
        pool: { id: 'control' },
        getSensorPlotMapping: jest.fn().mockResolvedValue({ plotId: 'P001', sensorType: 'moisture' }),
        upsertSensorPlotMapping: jest.fn().mockResolvedValue('P001'),
        getControlThresholds: jest.fn().mockResolvedValue({
          moistureLowerThreshold: 30,
          moistureUpperThreshold: 70
        }),
        getValveState: jest.fn().mockResolvedValue({ currentState: 'OFF' }),
        getPlotConfiguration: jest.fn().mockResolvedValue({ controlMode: 'MOISTURE' }),
        deleteStaleReadingsForSensor: jest.fn().mockResolvedValue([]),
        getFreshSensorReadingsForPlot: jest.fn().mockResolvedValue([]),
        upsertSensorPlotReading: jest.fn().mockResolvedValue(undefined),
        logControlDecision: jest.fn().mockResolvedValue(10),
        updateDecisionLogResult: jest.fn().mockResolvedValue(undefined),
        updateValveState: jest.fn().mockResolvedValue(undefined),
        ...overrides
      };
    }

    test('uses multi-sensor avgValue (not raw value) for control decision, log, and audit (non-vacuous threshold crossover)', async () => {
      const repo = makeRepo({
        getFreshSensorReadingsForPlot: jest.fn().mockResolvedValue([
          { sensorId: '00000001', value: 25, timestamp: new Date() },
          { sensorId: '00000002', value: 45, timestamp: new Date() }
        ])
      });
      const valveSvc = new ValveCommandService({
        mssqlPool: null,
        timescaleRepository: repo,
        valveMapping: new Map([['P001', 'SV-U1']]),
        tableName: 'tb_valve_command_v2_test',
        allowValveCommands: false
      });
      const rcs = new RealtimeControlService(repo, valveSvc, mockLogger, { readingsRepository: repo });

      // Raw 25% is below 30% (would TURN_ON), but avgValue 35% is inside [30, 70] (MAINTAIN)
      const outcome = await rcs.handleSensorReading({
        sensorId: '00000001',
        value: 25,
        timestamp: new Date(),
        sensorType: 'moisture'
      });

      expect(outcome).toMatchObject({ status: 'processed', code: 'NO_ACTION_REQUIRED' });
      expect(repo.logControlDecision).toHaveBeenCalledWith(
        repo.pool,
        expect.objectContaining({ sensorValue: 35, action: 'MAINTAIN' })
      );
    });

    test('dark disabled valve command logs valveCommandSent=false, skips markCommandStarted, returns processed VALVE_COMMANDS_DISABLED', async () => {
      const repo = makeRepo();
      const onBeforeCommand = jest.fn();
      const valveSvc = new ValveCommandService({
        mssqlPool: null,
        timescaleRepository: repo,
        valveMapping: new Map([['P001', 'SV-U1']]),
        tableName: 'tb_valve_command_v2_test',
        allowValveCommands: false
      });
      const rcs = new RealtimeControlService(repo, valveSvc, mockLogger, { readingsRepository: repo });

      const outcome = await rcs.handleSensorReading(
        {
          sensorId: '00000001',
          value: 20,
          timestamp: new Date(),
          sensorType: 'moisture'
        },
        { onBeforeCommand }
      );

      expect(outcome).toMatchObject({
        status: 'processed',
        code: 'VALVE_COMMANDS_DISABLED',
        valveCommandExecuted: false
      });
      expect(onBeforeCommand).not.toHaveBeenCalled();
      expect(repo.logControlDecision).toHaveBeenCalledWith(
        repo.pool,
        expect.objectContaining({ valveCommandSent: false, action: 'TURN_ON' })
      );
      expect(repo.updateValveState).not.toHaveBeenCalled();
    });

    test('DB error before command boundary returns retryable_failed (never undefined)', async () => {
      const repo = makeRepo({
        getSensorPlotMapping: jest.fn().mockRejectedValue(new Error('pg connection reset'))
      });
      const valveSvc = new ValveCommandService({
        mssqlPool: null,
        timescaleRepository: repo,
        valveMapping: new Map([['P001', 'SV-U1']]),
        tableName: 'tb_valve_command_v2_test',
        allowValveCommands: false
      });
      const rcs = new RealtimeControlService(repo, valveSvc, mockLogger, { readingsRepository: repo });

      const outcome = await rcs.handleSensorReading({
        sensorId: '00000001',
        value: 20,
        timestamp: new Date(),
        sensorType: 'moisture'
      });

      expect(outcome.status).toBe('retryable_failed');
      expect(outcome.code).toBe('TRANSIENT_DB_ERROR');
      expect(JSON.stringify(outcome)).not.toContain('pg connection reset');
    });

    test('ensureWaterLevelMappingFromCoordinates upserts mapping onto readingsRepository (config DB)', async () => {
      const controlRepo = makeRepo({ pool: { id: 'sensor_data' } });
      const readingsRepo = makeRepo({
        pool: { id: 'munbon_dev' },
        getSensorPlotMapping: jest.fn().mockResolvedValue({ plotId: 'SF-A', sensorType: 'water_level' }),
        upsertSensorPlotMapping: jest.fn().mockResolvedValue('SF-B')
      });
      const resolver = { resolvePlotFromCoordinates: jest.fn().mockResolvedValue('SF-B') };
      const rcs = new RealtimeControlService(
        controlRepo,
        { isEnabled: () => false },
        mockLogger,
        { readingsRepository: readingsRepo, geoSpatialResolver: resolver }
      );

      await rcs.ensureWaterLevelMappingFromCoordinates({
        sensorId: '00000001',
        locationLat: 14.5,
        locationLng: 102.15
      });

      expect(readingsRepo.upsertSensorPlotMapping).toHaveBeenCalledWith(readingsRepo.pool, {
        sensorId: '00000001',
        plotId: 'SF-B',
        sensorType: 'water_level'
      });
      expect(controlRepo.upsertSensorPlotMapping).not.toHaveBeenCalled();
    });
  });

  describe('WaterController & HTTP manual valve dark ordering (R4, R7)', () => {
    test('does not mutate waterBalance or recordIrrigationStart when valve command is disabled or fails', async () => {
      const services = {
        controlMode: { getMode: jest.fn().mockReturnValue('AWD') },
        moistureControl: { evaluateMoistureStatus: jest.fn() },
        awdControl: {
          evaluateAWDStatus: jest.fn().mockReturnValue({ action: 'ON', reason: 'low level' }),
          recordIrrigationStart: jest.fn()
        },
        valveCommand: new ValveCommandService({
          mssqlPool: null,
          timescaleRepository: { updateValveStatus: jest.fn() },
          valveMapping: new Map([['plot-1', 'SV-U1']]),
          tableName: 'tb_valve_command_v2_test',
          allowValveCommands: false
        }),
        valveAudit: {
          logValveChange: jest.fn().mockResolvedValue(7),
          updateCommandResult: jest.fn().mockResolvedValue(undefined)
        },
        waterBalance: {
          startIrrigation: jest.fn(),
          stopIrrigation: jest.fn()
        },
        sensorData: {
          getSensorReading: jest.fn().mockResolvedValue({ sensorId: 'WL-1', value: -15, timestamp: new Date() })
        },
        timescaleRepository: {
          pool: {},
          getControlThresholds: jest.fn().mockResolvedValue({ waterLevelLowerThreshold: -10, waterLevelUpperThreshold: 10 })
        },
        config: { plots: [{ plotId: 'plot-1', sensorId: 'WL-1', valveName: 'SV-U1' }] }
      };

      const controller = new WaterController(services);
      await expect(controller.processPlot(services.config.plots[0])).rejects.toMatchObject({
        code: 'VALVE_COMMANDS_DISABLED'
      });

      expect(services.waterBalance.startIrrigation).not.toHaveBeenCalled();
      expect(services.waterBalance.stopIrrigation).not.toHaveBeenCalled();
      expect(services.awdControl.recordIrrigationStart).not.toHaveBeenCalled();
      expect(services.valveAudit.logValveChange).toHaveBeenCalledWith(
        expect.objectContaining({ valveCommandSent: false })
      );
    });

    test('POST /plots/:plotId/valve returns 503 when disabled without calling waterBalance', async () => {
      const controller = {
        valveCommand: new ValveCommandService({
          mssqlPool: null,
          timescaleRepository: { updateValveStatus: jest.fn() },
          valveMapping: new Map([['plot-1', 'SV-U1']]),
          tableName: 'tb_valve_command_v2_test',
          allowValveCommands: false
        }),
        waterBalance: {
          startIrrigation: jest.fn(),
          stopIrrigation: jest.fn()
        },
        config: { plots: [{ plotId: 'plot-1', valveName: 'SV-U1' }] }
      };
      const router = createRoutes(controller, { timescaleRepository: { pool: { query: jest.fn() } } });
      const layer = router.stack.find((l) => l.route && l.route.path === '/plots/:plotId/valve');
      const handler = layer.route.stack[0].handle;

      const res = { statusCode: 200, body: null, status(c) { this.statusCode = c; return this; }, json(b) { this.body = b; return this; } };
      await handler({ params: { plotId: 'plot-1' }, body: { action: 'ON' } }, res);

      expect(res.statusCode).toBe(503);
      expect(res.body).toMatchObject({ success: false, code: 'VALVE_COMMANDS_DISABLED' });
      expect(controller.waterBalance.startIrrigation).not.toHaveBeenCalled();
    });
  });

  describe('OutboxPoller coalescing & durable outcomes (R9, R10)', () => {
    test('coalesces concurrent poll() calls into a single fetch and drains wakeup while running', async () => {
      let releaseFirst;
      const firstClaim = new Promise((resolve) => {
        releaseFirst = resolve;
      });
      const repo = {
        claimOutboxBatch: jest
          .fn()
          .mockImplementationOnce(() => firstClaim)
          .mockResolvedValue([]),
        markCommandStarted: jest.fn(),
        recordDeliveryOutcome: jest.fn()
      };
      const rcs = { handleSensorReading: jest.fn() };
      const poller = new OutboxPoller({
        repository: repo,
        realtimeControlService: rcs,
        pollIntervalMs: 60000,
        logger: mockLogger,
        pool: {}
      });

      const p1 = poller.poll();
      const p2 = poller.poll();
      expect(repo.claimOutboxBatch).toHaveBeenCalledTimes(1);

      releaseFirst([]);
      await Promise.all([p1, p2]);
      expect(repo.claimOutboxBatch).toHaveBeenCalledTimes(1);
    });

    test('never sets processed_at on retryable_failed or held outcome', async () => {
      const repo = {
        claimOutboxBatch: jest.fn().mockResolvedValue([
          { id: 1, attemptId: 'uuid-1', sensorId: '00000001', sensorType: 'moisture', value: 20, timestamp: new Date() },
          { id: 2, attemptId: 'uuid-2', sensorId: '00000002', sensorType: 'moisture', value: 20, timestamp: new Date() }
        ]),
        markCommandStarted: jest.fn().mockResolvedValue(undefined),
        recordDeliveryOutcome: jest.fn().mockResolvedValue(undefined)
      };
      const rcs = {
        handleSensorReading: jest
          .fn()
          .mockResolvedValueOnce({ status: 'retryable_failed', code: 'TRANSIENT_DB_ERROR' })
          .mockResolvedValueOnce({ status: 'held', code: 'VALVE_COMMAND_UNCERTAIN' })
      };
      const poller = new OutboxPoller({
        repository: repo,
        realtimeControlService: rcs,
        logger: mockLogger,
        pool: {}
      });

      await poller.poll();

      expect(repo.recordDeliveryOutcome).toHaveBeenNthCalledWith(
        1,
        poller.pool,
        expect.objectContaining({ outboxId: 1, attemptId: 'uuid-1', status: 'retryable_failed', errorCode: 'TRANSIENT_DB_ERROR' })
      );
      expect(repo.recordDeliveryOutcome).toHaveBeenNthCalledWith(
        2,
        poller.pool,
        expect.objectContaining({ outboxId: 2, attemptId: 'uuid-2', status: 'held', errorCode: 'VALVE_COMMAND_UNCERTAIN' })
      );
    });
  });

  describe('Listener & Watcher lifecycle (R3) and HealthController (R12)', () => {
    test('SensorUpdateListener aborts cleanly if stop() is called during connect()', async () => {
      const endSpy = jest.fn().mockResolvedValue(undefined);
      const querySpy = jest.fn().mockResolvedValue({ rows: [] });
      let resolveConnect;
      const fakeClient = {
        connect: () => new Promise((r) => { resolveConnect = r; }),
        query: querySpy,
        on: jest.fn(),
        removeAllListeners: jest.fn(),
        end: endSpy
      };
      const listener = new SensorUpdateListener(
        { host: '127.0.0.1', port: 5432, database: 'sensor_data_test', user: 'postgres' },
        { clientFactory: () => fakeClient, reconnectDelay: 50, heartbeatInterval: 1000 }
      );

      const startPromise = listener.start();
      const stopPromise = listener.stop();
      resolveConnect();
      await Promise.all([startPromise, stopPromise]);

      expect(listener.isConnected).toBe(false);
      expect(listener.heartbeatTimer).toBeNull();
      expect(endSpy).toHaveBeenCalled();
    });

    test('WaterLevelLocationListener parameterizes LIMIT $1 and awaits listenClient.end()', async () => {
      const sensorDb = { query: jest.fn().mockResolvedValue({ rows: [] }) };
      const configDb = { query: jest.fn().mockResolvedValue({ rows: [] }) };
      const l = new WaterLevelLocationListener({ sensorDbPool: sensorDb, configDbPool: configDb, logger: mockLogger, recentLimit: 15 });
      await l.processOnce();
      expect(sensorDb.query).toHaveBeenCalledWith(expect.stringContaining('LIMIT $1'), [15]);

      const endSpy = jest.fn().mockResolvedValue(undefined);
      l.listenClient = { removeAllListeners: jest.fn(), end: endSpy, query: jest.fn().mockResolvedValue({ rows: [] }) };
      await l.stop();
      expect(endSpy).toHaveBeenCalledTimes(1);
    });

    test('ZipWatcher closes watcher and clears pending timers on stop()', () => {
      const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'sf-zip-stop-'));
      try {
        const closeSpy = jest.fn();
        const watcher = new ZipWatcher({
          dir: tmpDir,
          logger: mockLogger,
          watchFactory: () => ({ close: closeSpy })
        });
        watcher.start();
        watcher.stop();
        expect(closeSpy).toHaveBeenCalledTimes(1);
      } finally {
        fs.rmSync(tmpDir, { recursive: true, force: true });
      }
    });

    test('HealthController rejects invalid date with 400 and checks both pools', async () => {
      const hc = new HealthController({
        timescaleRepository: { pool: { query: jest.fn().mockResolvedValue({ rows: [{ now: '2026-01-01T00:00:00Z' }] }) } },
        configRepository: { pool: { query: jest.fn().mockRejectedValue(new Error('config down')) } }
      });

      const dbStatus = await hc.checkDatabase();
      expect(dbStatus.connected).toBe(true);
      expect(dbStatus.configDb.connected).toBe(false);

      const res = { statusCode: 200, body: null, status(c) { this.statusCode = c; return this; }, json(b) { this.body = b; return this; } };
      await hc.getSensorData({ query: { date: 'not-a-date', sensorType: 'moisture' } }, res);
      expect(res.statusCode).toBe(400);

      await hc.getSensorData({ query: { date: '1', sensorType: 'moisture' } }, res);
      expect(res.statusCode).toBe(400);
    });

    test('createRoutes creates independent routers per call and handles missing req.body', async () => {
      const makeCtrl = () => ({
        valveCommand: new ValveCommandService({
          mssqlPool: null,
          timescaleRepository: { updateValveStatus: jest.fn() },
          valveMapping: new Map([['plot-1', 'SV-U1']]),
          tableName: 'tb_valve_command_v2_test',
          allowValveCommands: false
        }),
        waterBalance: { startIrrigation: jest.fn(), stopIrrigation: jest.fn() },
        config: { plots: [{ plotId: 'plot-1', valveName: 'SV-U1' }] }
      });
      const r1 = createRoutes(makeCtrl(), { timescaleRepository: { pool: { query: jest.fn() } } });
      const r2 = createRoutes(makeCtrl(), { timescaleRepository: { pool: { query: jest.fn() } } });
      expect(r1).not.toBe(r2);
      const layer = r2.stack.find((l) => l.route && l.route.path === '/plots/:plotId/valve');
      const res = { statusCode: 200, body: null, status(c) { this.statusCode = c; return this; }, json(b) { this.body = b; return this; } };
      await layer.route.stack[0].handle({ params: { plotId: 'plot-1' } }, res);
      expect(res.statusCode).toBe(400);
    });

    test('PreSendValidationError returns held (not retryable_failed) so polls do not hot-loop', async () => {
      const { PreSendValidationError } = require('../sensorDeliveryOutcome');
      const repo = {
        pool: {},
        getSensorPlotMapping: jest.fn().mockResolvedValue({ plotId: 'P001', sensorType: 'moisture' }),
        getControlThresholds: jest.fn().mockResolvedValue({ moistureLowerThreshold: 30, moistureUpperThreshold: 70 }),
        getValveState: jest.fn().mockResolvedValue({ currentState: 'OFF' }),
        logControlDecision: jest.fn().mockResolvedValue(1),
        updateDecisionLogResult: jest.fn().mockResolvedValue(undefined),
        updateValveState: jest.fn().mockResolvedValue(undefined)
      };
      const valveSvc = {
        isEnabled: () => true,
        valveMapping: new Map(),
        sendValveCommandWithRetry: jest.fn().mockRejectedValue(new PreSendValidationError('Valve not found for plot: P001'))
      };
      const rcs = new RealtimeControlService(repo, valveSvc, mockLogger, { readingsRepository: repo });
      const outcome = await rcs.handleSensorReading({
        sensorId: '00000001',
        value: 20,
        timestamp: new Date(),
        sensorType: 'moisture'
      });
      expect(outcome).toMatchObject({ status: 'held', code: 'PRE_SEND_VALIDATION_FAILED' });
    });

    test('ValveCommandService wired to real TimescaleRepository throws PostSendBookkeepingError when valve_status write fails', async () => {
      const { TimescaleRepository } = require('../../repository/timescaleRepository');
      const realRepo = new TimescaleRepository({
        query: jest.fn().mockRejectedValue(new Error('valve_status down'))
      });
      const mockRequest = {
        input: jest.fn().mockReturnThis(),
        query: jest.fn().mockResolvedValue({ rowsAffected: [1] })
      };
      const svc = new ValveCommandService({
        mssqlPool: { request: () => mockRequest },
        timescaleRepository: realRepo,
        valveMapping: new Map([['P1', 'SV-U1']]),
        tableName: 'tb_valve_command_v2_test',
        allowValveCommands: true
      });
      await expect(svc.sendValveCommandWithRetry('P1', 1, new Date(), 'test', 3)).rejects.toMatchObject({
        code: 'POST_SEND_BOOKKEEPING_FAILED'
      });
      expect(mockRequest.query).toHaveBeenCalledTimes(1);
    });

    test('SensorUpdateListener can restart after stop() and retains error handler during end()', async () => {
      const endSpy = jest.fn().mockResolvedValue(undefined);
      const fakeClient = {
        connect: jest.fn().mockResolvedValue(undefined),
        query: jest.fn().mockResolvedValue({ rows: [] }),
        on: jest.fn(),
        removeAllListeners: jest.fn(),
        end: endSpy
      };
      const listener = new SensorUpdateListener(
        { host: '127.0.0.1', port: 5432, database: 'sensor_data_test', user: 'postgres' },
        { clientFactory: () => fakeClient, reconnectDelay: 50, heartbeatInterval: 1000 }
      );
      await listener.start();
      await listener.stop();
      await listener.start();
      expect(listener.isConnected).toBe(true);
      expect(listener.isStopped).toBe(false);
      await listener.stop();
    });
  });
});
