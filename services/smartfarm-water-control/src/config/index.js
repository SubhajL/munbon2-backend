const path = require('path');
const fs = require('fs');

function readEnv(env, key) {
  if (!env || typeof env !== 'object') return undefined;
  return Object.prototype.hasOwnProperty.call(env, key) ? env[key] : undefined;
}

if (
  readEnv(process.env, 'NODE_ENV') !== 'test' &&
  readEnv(process.env, 'SMARTFARM_SKIP_DOTENV') !== 'true' &&
  !readEnv(process.env, 'JEST_WORKER_ID')
) {
  require('dotenv').config();
}

function tryLoadDeviceMapping() {
  try {
    const mappingPath = path.resolve(
      __dirname,
      '../../config/device-mapping.json'
    );
    if (!fs.existsSync(mappingPath)) return null;
    const raw = fs.readFileSync(mappingPath, 'utf8');
    const json = JSON.parse(raw);

    const byPlotId = new Map();
    if (json.plot_device_mapping) {
      for (const [plotId, entry] of Object.entries(json.plot_device_mapping)) {
        byPlotId.set(plotId, {
          plotName: entry.plot_name,
          controlMode: entry.control_mode,
          solenoidValve: entry.devices?.solenoid_valve || null,
          flowMeter: entry.devices?.flow_meter || null,
          moistureSensor: entry.devices?.moisture_sensor || null
        });
      }
    }

    return {
      meta: {
        version: json.version || null,
        description: json.description || null,
        last_updated: json.last_updated || null
      },
      byPlotId
    };
  } catch {
    return null;
  }
}

function parseBool(value, defaultVal) {
  if (typeof value !== 'string') return !!defaultVal;
  const v = value.trim().toLowerCase();
  if (v === 'true') return true;
  if (v === 'false') return false;
  return !!defaultVal;
}

function loadCronEnablementFromEnv(env) {
  return {
    control: parseBool(readEnv(env, 'ENABLE_CONTROL_CRON'), false),
    planning: parseBool(readEnv(env, 'ENABLE_PLANNING_CRON'), true),
    progress: parseBool(readEnv(env, 'ENABLE_PROGRESS_CRON'), true)
  };
}

function buildDbSection(env, entries) {
  return Object.fromEntries(entries.map(([key, value]) => [key, value]));
}

function loadConfiguration(env = process.env) {
  const deviceNames =
    readEnv(env, 'USE_DEVICE_MAPPING_JSON') === 'true'
      ? tryLoadDeviceMapping()
      : null;

  const configDbEntries = [
    ['host', readEnv(env, 'CONFIG_DB_HOST') || readEnv(env, 'TIMESCALE_HOST')],
    [
      'port',
      parseInt(
        readEnv(env, 'CONFIG_DB_PORT') || readEnv(env, 'TIMESCALE_PORT') || '5432',
        10
      )
    ],
    ['database', readEnv(env, 'CONFIG_DB_NAME') || 'munbon_dev'],
    ['user', readEnv(env, 'CONFIG_DB_USER') || readEnv(env, 'TIMESCALE_USER')],
    ['password', readEnv(env, 'CONFIG_DB_PASSWORD') || readEnv(env, 'TIMESCALE_PASSWORD')],
    ['schema', readEnv(env, 'CONFIG_DB_SCHEMA') || 'water_control_smartfarm']
  ];

  const timescaleEntries = [
    ['host', readEnv(env, 'TIMESCALE_HOST')],
    ['port', parseInt(readEnv(env, 'TIMESCALE_PORT') || '5432', 10)],
    ['database', readEnv(env, 'TIMESCALE_DB')],
    ['user', readEnv(env, 'TIMESCALE_USER')],
    ['password', readEnv(env, 'TIMESCALE_PASSWORD')],
    [
      'schemas',
      {
        planning: readEnv(env, 'TIMESCALE_SCHEMA_PLANNING') || 'ros_gis_smartfarm',
        control: readEnv(env, 'TIMESCALE_SCHEMA_CONTROL') || 'water_control_smartfarm'
      }
    ]
  ];

  const mssqlEntries = [
    ['host', readEnv(env, 'MSSQL_HOST')],
    ['port', parseInt(readEnv(env, 'MSSQL_PORT') || '1433', 10)],
    ['database', readEnv(env, 'MSSQL_DB')],
    ['user', readEnv(env, 'MSSQL_USER')],
    ['password', readEnv(env, 'MSSQL_PASSWORD')],
    ['tableName', readEnv(env, 'MSSQL_TABLE_VALVE_COMMAND') || 'tb_valve_command_v2'],
    ['timezone', readEnv(env, 'TIMEZONE') || 'Asia/Bangkok']
  ];

  const waterPlanningEntries = [
    ['mode', (readEnv(env, 'WATER_PLANNING_MODE') || 'internal').toLowerCase()],
    ['serviceUrl', readEnv(env, 'WATER_PLANNING_SERVICE_URL') || ''],
    ['apiKey', readEnv(env, 'WATER_PLANNING_API_KEY')],
    ['endpoint', readEnv(env, 'WATER_PLANNING_ENDPOINT') || '/api/v1/water-demand/calculate'],
    ['timeout', parseInt(readEnv(env, 'WATER_PLANNING_TIMEOUT_MS') || '10000', 10)]
  ];

  const sensorDataEntries = [
    ['serviceUrl', readEnv(env, 'SENSOR_DATA_SERVICE_URL')],
    ['apiKey', readEnv(env, 'SENSOR_DATA_API_KEY')]
  ];

  return {
    service: {
      port: parseInt(readEnv(env, 'PORT') || '3020', 10),
      host: (readEnv(env, 'SMARTFARM_HTTP_HOST') || '127.0.0.1').trim() || '127.0.0.1',
      environment: readEnv(env, 'NODE_ENV') || 'development',
      logLevel: readEnv(env, 'LOG_LEVEL') || 'info'
    },

    deviceNames,

    plots: [],
    valveMapping: new Map(),

    configDb: buildDbSection(env, configDbEntries),
    timescale: buildDbSection(env, timescaleEntries),
    mssql: buildDbSection(env, mssqlEntries),
    waterPlanning: buildDbSection(env, waterPlanningEntries),

    control: {
      allowValveCommands: parseBool(readEnv(env, 'SMARTFARM_ALLOW_VALVE_COMMANDS'), false),
      loopIntervalMinutes: parseInt(
        readEnv(env, 'CONTROL_LOOP_INTERVAL_MINUTES') || '5',
        10
      ),
      planningIntervalHours: parseInt(
        readEnv(env, 'PLANNING_INTERVAL_HOURS') || '24',
        10
      ),
      waterFlowRateLPM: parseInt(readEnv(env, 'WATER_FLOW_RATE_LPM') || '60', 10),

      moisture: {
        thresholdLowPercent: parseFloat(
          readEnv(env, 'MOISTURE_THRESHOLD_LOW_PERCENT') || '50'
        ),
        thresholdHighPercent: parseFloat(
          readEnv(env, 'MOISTURE_THRESHOLD_HIGH_PERCENT') || '69'
        )
      },

      awd: {
        minWaterLevelCm: parseFloat(
          readEnv(env, 'AWD_MIN_WATER_LEVEL_CM') || '-10'
        ),
        maxWaterLevelCm: parseFloat(readEnv(env, 'AWD_MAX_WATER_LEVEL_CM') || '10'),
        dryingPeriodDays: parseInt(readEnv(env, 'AWD_DRYING_PERIOD_DAYS') || '7', 10)
      }
    },

    sensorData: buildDbSection(env, sensorDataEntries),

    listener: {
      enabled: parseBool(readEnv(env, 'ENABLE_DB_LISTENER'), false),
      reconnectDelay: parseInt(
        readEnv(env, 'LISTENER_RECONNECT_DELAY_MS') || '5000',
        10
      ),
      debounceWindow: parseInt(
        readEnv(env, 'LISTENER_DEBOUNCE_WINDOW_MS') || '5000',
        10
      ),
      moistureFreshnessWindowMs: parseInt(
        readEnv(env, 'LISTENER_MOISTURE_FRESHNESS_WINDOW_MS') || '300000',
        10
      )
    },

    outbox: {
      enabled: parseBool(readEnv(env, 'ENABLE_OUTBOX_POLLER'), true),
      pollIntervalMs: parseInt(readEnv(env, 'OUTBOX_POLL_INTERVAL_MS') || '5000', 10),
      batchSize: parseInt(readEnv(env, 'OUTBOX_BATCH_SIZE') || '100', 10),
      cleanup: {
        enabled: parseBool(readEnv(env, 'OUTBOX_CLEANUP_ENABLED'), true),
        retentionDays: parseInt(readEnv(env, 'OUTBOX_RETENTION_DAYS') || '7', 10),
        cleanupIntervalHours: parseInt(
          readEnv(env, 'OUTBOX_CLEANUP_INTERVAL_HOURS') || '24',
          10
        )
      }
    },

    cron: loadCronEnablementFromEnv(env)
  };
}

function validateConfiguration(cfg) {
  const required = [
    'timescale.host',
    'timescale.database',
    'timescale.user',
    'configDb.host',
    'configDb.database',
    'configDb.user'
  ];

  if (cfg.control && cfg.control.allowValveCommands === true) {
    required.push('mssql.host', 'mssql.database', 'mssql.user');
  }

  if (cfg.waterPlanning && cfg.waterPlanning.mode === 'external') {
    required.push('waterPlanning.serviceUrl');
  }

  for (const fieldPath of required) {
    const value = fieldPath.split('.').reduce((obj, key) => obj?.[key], cfg);
    if (!value) {
      throw new Error(`Missing required configuration: ${fieldPath}`);
    }
  }

  if (cfg.listener?.enabled && !cfg.outbox?.enabled) {
    throw new Error(
      'Invalid configuration: ENABLE_DB_LISTENER=true requires ENABLE_OUTBOX_POLLER=true (durable outbox is the sole automatic consumer)'
    );
  }
}

const config = loadConfiguration(process.env);

module.exports = Object.assign(config, {
  parseBool,
  loadCronEnablementFromEnv,
  loadConfiguration,
  validateConfiguration
});
