const express = require('express');
const cron = require('node-cron');
const { Pool: PgPool } = require('pg');
const { scheduleCrons } = require('../utils/cronScheduler');
const { loadConfiguration, validateConfiguration } = require('../config');
const defaultLogger = require('../utils/logger');
const { DatabaseConfig } = require('../config/database');
const { TimescaleRepository } = require('../repository/timescaleRepository');
const { ControlModeService } = require('../services/controlModeService');
const { MoistureControlService } = require('../services/moistureControlService');
const { AWDControlService } = require('../services/awdControlService');
const { ValveCommandService } = require('../services/valveCommandService');
const { WaterPlanningService } = require('../services/waterPlanningService');
const { WaterBalanceService } = require('../services/waterBalanceService');
const { SensorDataService } = require('../services/sensorDataService');
const { SensorUpdateListener } = require('../services/sensorUpdateListener');
const { RealtimeControlService } = require('../services/realtimeControlService');
const { ValveAuditService } = require('../services/valveAuditService');
const OutboxPoller = require('../services/outboxPoller');
const OutboxCleanupService = require('../services/outboxCleanupService');
const GeoSpatialSensorResolver = require('../services/geoSpatialSensorResolver');
const { WaterController } = require('../controllers/waterController');
const createRoutes = require('../routes');
const {
  buildPlotConfigsFromEnriched,
  buildValveMappingFromDb,
  mergeValveMapping
} = require('../utils/plotConfigBuilder');
const { verifyOutboxSchemaReadiness } = require('../migrations/outboxMigrationRunner');

function buildPgPoolOptions(dbConfig, extra) {
  return {
    ...dbConfig,
    ...extra
  };
}

function buildPlanningServiceOptions(cfg, configRepository) {
  return Object.fromEntries([
    ['planningRepository', configRepository],
    ['configRepository', configRepository],
    ['waterPlanningUrl', cfg.waterPlanning.serviceUrl],
    ['waterPlanningApiKey', cfg.waterPlanning.apiKey],
    ['waterPlanningEndpoint', cfg.waterPlanning.endpoint],
    ['timeout', cfg.waterPlanning.timeout],
    ['plotConfigs', cfg.plots],
    ['mode', cfg.waterPlanning.mode]
  ]);
}

async function defaultLoadPlotConfigs(configRepository, cfg, logger) {
  const plots = await configRepository.getEnrichedPlotConfigurations(
    configRepository.pool
  );
  const mappings = await configRepository.getEnrichedSensorMappings(
    configRepository.pool
  );
  const base = buildPlotConfigsFromEnriched({
    plots,
    mappings,
    deviceOverrides: null
  });
  const dbValveMap = await buildValveMappingFromDb(configRepository);
  const merged = mergeValveMapping({ plots: base.plots, dbValveMap });
  cfg.plots = merged.plots;
  cfg.valveMapping = merged.valveMapping;
  logger.info(`Loaded ${merged.plots.length} plot configurations from database`);
  return merged.plots;
}

const VALID_RUNTIME_MODES = new Set(['api', 'sensor-worker', 'combined']);

function createSmartfarmRuntime(deps = {}, runtimeConfig = null) {
  const cfg = runtimeConfig || loadConfiguration(process.env);
  const logger = deps.logger || defaultLogger;
  const mode = deps.mode || 'combined';
  if (!VALID_RUNTIME_MODES.has(mode)) {
    throw new Error(`Invalid SMARTFARM_RUNTIME_MODE: "${mode}". Must be api, sensor-worker, or combined`);
  }
  const db = deps.db || new DatabaseConfig();
  const cronLib = deps.cronLib || cron;
  const configPoolFactory =
    deps.configPoolFactory ||
    ((dbConfig) =>
      new PgPool(
        buildPgPoolOptions(dbConfig, {
          max: 2,
          idleTimeoutMillis: 30000,
          connectionTimeoutMillis: 5000
        })
      ));
  const appFactory = deps.appFactory || (() => express());
  const loadPlotConfigs = deps.loadPlotConfigs || defaultLoadPlotConfigs;
  const loadControlModes =
    deps.loadControlModes || ((svc) => svc.loadModes());
  const verifyReadiness =
    deps.verifyOutboxSchemaReadiness || verifyOutboxSchemaReadiness;
  const holdUnresolved =
    deps.holdUnresolvedDeliveries ||
    ((repo, pool) => repo.holdUnresolvedDeliveriesOnStartup(pool));

  const runtime = {
    mode,
    config: cfg,
    app: null,
    db,
    configPool: null,
    timescalePool: null,
    mssqlPool: null,
    services: {},
    controller: null,
    listener: null,
    outboxPoller: null,
    outboxCleanup: null,
    cronJobs: [],
    server: null,
    initialPlanningTimer: null,
    isStarted: false,
    isStopped: false,

    async startRuntime() {
      validateConfiguration(cfg);

      if (mode === 'sensor-worker' && cfg.outbox.enabled !== true) {
        throw new Error('sensor-worker mode requires ENABLE_OUTBOX_POLLER=true');
      }

      try {
        logger.info({ mode }, 'Initializing Smart Farm Water Control runtime...');

        const timescalePool = await db.initializeTimescaleDB(cfg.timescale, {
          autoCreateSchemas: false
        });
        runtime.timescalePool = timescalePool;

        let mssqlPool = null;
        if (cfg.control.allowValveCommands === true) {
          try {
            mssqlPool = await db.initializeMSSQL(cfg.mssql);
            runtime.mssqlPool = mssqlPool;
          } catch (error) {
            logger.warn(
              { code: error && typeof error.code === 'string' ? error.code : 'MSSQL_INIT_FAILED' },
              'MSSQL connection failed - valve commands will fail closed'
            );
          }
        } else {
          logger.info(
            'SMARTFARM_ALLOW_VALVE_COMMANDS=false: skipping MSSQL initialization (dark mode)'
          );
        }

        const configPool = configPoolFactory(cfg.configDb);
        runtime.configPool = configPool;
        const testClient = await configPool.connect();
        try {
          await testClient.query('SELECT NOW()');
        } finally {
          testClient.release();
        }
        logger.info('Configuration database connected successfully');

        const timescaleRepository = new TimescaleRepository(
          timescalePool,
          cfg.timescale.schemas
        );
        const configRepository = new TimescaleRepository(configPool, {
          control: cfg.configDb.schema,
          planning: cfg.timescale.schemas.planning || 'ros_gis_smartfarm'
        });

        await loadPlotConfigs(configRepository, cfg, logger);

        // Control modes live in munbon_dev (configRepository)
        const controlModeService = new ControlModeService(configRepository);
        await loadControlModes(controlModeService);

        runtime.services = {
          timescaleRepository,
          configRepository,
          controlMode: controlModeService,
          moistureControl: new MoistureControlService(cfg.control.moisture),
          awdControl: new AWDControlService(cfg.control.awd),
          valveCommand: new ValveCommandService({
            mssqlPool,
            timescaleRepository,
            valveMapping: cfg.valveMapping,
            tableName: cfg.mssql.tableName,
            timezone: cfg.mssql.timezone,
            allowValveCommands: cfg.control.allowValveCommands === true
          }),
          waterPlanning: new WaterPlanningService(
            buildPlanningServiceOptions(cfg, configRepository)
          ),
          waterBalance: new WaterBalanceService({
            timescaleRepository,
            flowRateLPM: cfg.control.waterFlowRateLPM
          }),
          sensorData: new SensorDataService({
            timescaleRepository
          }),
          config: cfg
        };

        runtime.services.valveAudit = new ValveAuditService(
          timescalePool,
          cfg.timescale.schemas.control
        );
        runtime.services.geoSpatialResolver = new GeoSpatialSensorResolver({
          repository: configRepository,
          logger,
          enableAutoMapping: true
        });
        runtime.services.realtimeControl = new RealtimeControlService(
          timescaleRepository,
          runtime.services.valveCommand,
          logger,
          {
            moistureFreshnessWindowMs: cfg.listener.moistureFreshnessWindowMs,
            readingsRepository: configRepository,
            geoSpatialResolver: runtime.services.geoSpatialResolver
          },
          runtime.services.valveAudit
        );

        runtime.controller = new WaterController(runtime.services);

        const enableOutbox = mode === 'sensor-worker' || (mode === 'combined' && cfg.outbox.enabled);
        const enableListener = (mode === 'sensor-worker' || mode === 'combined') && cfg.listener.enabled;
        const enableCleanup = enableOutbox && cfg.outbox.cleanup.enabled;

        if (enableOutbox) {
          await verifyReadiness(timescalePool);
          const heldCount = await holdUnresolved(timescaleRepository, timescalePool);
          if (heldCount > 0) {
            logger.warn({ heldCount }, 'Marked unresolved in-flight outbox deliveries as held on startup');
          }

          runtime.outboxPoller = new OutboxPoller({
            repository: timescaleRepository,
            realtimeControlService: runtime.services.realtimeControl,
            pollIntervalMs: cfg.outbox.pollIntervalMs,
            batchSize: cfg.outbox.batchSize,
            logger,
            pool: timescalePool
          });
          runtime.outboxPoller.start();
        }

        if (enableListener) {
          if (!runtime.outboxPoller) {
            throw new Error(
              'Refusing to start direct LISTEN consumer without durable outbox poller'
            );
          }
          runtime.listener = new SensorUpdateListener(
            buildPgPoolOptions(cfg.timescale, {}),
            {
              reconnectDelay: cfg.listener.reconnectDelay,
              debounceWindow: cfg.listener.debounceWindow
            }
          );
          runtime.listener.on('sensor_reading', () => {
            runtime.outboxPoller.triggerWakeup();
          });
          runtime.listener.on('error', (error) => {
            logger.error({ error }, 'Sensor update listener error');
          });
          await runtime.listener.start();
        }

        if (enableCleanup) {
          runtime.outboxCleanup = new OutboxCleanupService({
            repository: timescaleRepository,
            retentionDays: cfg.outbox.cleanup.retentionDays,
            cleanupIntervalHours: cfg.outbox.cleanup.cleanupIntervalHours,
            logger,
            pool: timescalePool
          });
          runtime.outboxCleanup.start();
        }

        if (mode === 'api' || mode === 'combined') {
          const app = appFactory();
          runtime.app = app;
          app.use(express.json());
          app.use(express.urlencoded({ extended: true }));
          app.use(express.static('public'));
          const routes = createRoutes(runtime.controller, runtime.services);
          app.use('/api', routes);

          const { jobs } = scheduleCrons(
            { cronLib, logger },
            runtime.controller,
            runtime.services,
            cfg
          );
          for (const key of Object.keys(jobs)) {
            if (jobs[key]) runtime.cronJobs.push(jobs[key]);
          }
          const controlModeRefreshJob = cronLib.schedule('0 * * * *', async () => {
            try {
              await runtime.services.controlMode.refreshIfStale();
            } catch (error) {
              logger.error({ error }, 'Control mode cache refresh failed');
            }
          });
          runtime.cronJobs.push(controlModeRefreshJob);

          const port = cfg.service.port;
          const host = cfg.service.host || '127.0.0.1';
          runtime.server = await new Promise((resolve, reject) => {
            let srv = null;
            let started = false;
            const onStartError = (listenErr) => {
              reject(listenErr);
            };
            srv = app.listen(port, host, () => {
              started = true;
              if (srv && typeof srv.removeListener === 'function') {
                srv.removeListener('error', onStartError);
              }
              logger.info({ port, host, mode }, 'Smart Farm Water Control Service started');
              if (srv) resolve(srv);
            });
            if (started) {
              resolve(srv);
            } else if (srv && typeof srv.on === 'function') {
              srv.on('error', onStartError);
            }
          });

          if (cfg.cron.planning) {
            runtime.initialPlanningTimer = setTimeout(async () => {
              runtime.initialPlanningTimer = null;
              try {
                logger.info('Running initial planning loop');
                await runtime.controller.runPlanningLoop();
              } catch (error) {
                logger.error({ error }, 'Initial planning loop failed');
              }
            }, 5000);
          }
        }

        runtime.isStarted = true;
        runtime.isStopped = false;
        logger.info({ mode }, 'Smart Farm runtime started successfully');
        return runtime;
      } catch (error) {
        logger.error({ error, mode }, 'Failed to start Smart Farm runtime; cleaning up');
        await runtime.stopRuntime();
        throw error;
      }
    },

    async stopRuntime() {
      if (runtime.isStopped) {
        return;
      }
      runtime.isStopped = true;

      if (runtime.initialPlanningTimer) {
        clearTimeout(runtime.initialPlanningTimer);
        runtime.initialPlanningTimer = null;
      }

      if (runtime.listener) {
        const listener = runtime.listener;
        runtime.listener = null;
        await listener.stop();
      }

      if (runtime.outboxPoller) {
        const poller = runtime.outboxPoller;
        runtime.outboxPoller = null;
        await poller.stop();
      }

      if (runtime.outboxCleanup) {
        const cleanup = runtime.outboxCleanup;
        runtime.outboxCleanup = null;
        cleanup.stop();
      }

      for (const job of runtime.cronJobs) {
        if (job && typeof job.stop === 'function') {
          job.stop();
        }
      }
      runtime.cronJobs = [];

      if (runtime.server) {
        const server = runtime.server;
        runtime.server = null;
        await new Promise((resolve) => server.close(() => resolve()));
      }

      if (runtime.configPool) {
        const pool = runtime.configPool;
        runtime.configPool = null;
        await pool.end();
      }

      await db.close();
      runtime.timescalePool = null;
      runtime.mssqlPool = null;
      logger.info({ mode }, 'Smart Farm runtime shut down');
    }
  };

  return runtime;
}

module.exports = {
  createSmartfarmRuntime,
  buildPgPoolOptions,
  buildPlanningServiceOptions
};
