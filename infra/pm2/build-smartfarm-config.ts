import * as path from 'path';
import type { PM2ProcessConfig } from './build-irrigation-config';

const DEFAULT_REPO_ROOT = path.resolve(
  __dirname,
  path.basename(__dirname) === 'dist' ? '../../..' : '../..',
);

const ALLOWED_SMARTFARM_RUNTIME_KEYS = [
  'TIMESCALE_HOST',
  'TIMESCALE_PORT',
  'TIMESCALE_DB',
  'TIMESCALE_USER',
  'TIMESCALE_PASSWORD',
  'TIMESCALE_SCHEMA_PLANNING',
  'TIMESCALE_SCHEMA_CONTROL',
  'CONFIG_DB_HOST',
  'CONFIG_DB_PORT',
  'CONFIG_DB_NAME',
  'CONFIG_DB_USER',
  'CONFIG_DB_PASSWORD',
  'CONFIG_DB_SCHEMA',
  'TIMEZONE',
  'LOG_LEVEL',
  'PORT',
  'MOISTURE_THRESHOLD_LOW_PERCENT',
  'MOISTURE_THRESHOLD_HIGH_PERCENT',
  'AWD_MIN_WATER_LEVEL_CM',
  'AWD_MAX_WATER_LEVEL_CM',
  'AWD_DRYING_PERIOD_DAYS',
  'OUTBOX_POLL_INTERVAL_MS',
  'OUTBOX_BATCH_SIZE',
  'OUTBOX_CLEANUP_ENABLED',
  'OUTBOX_RETENTION_DAYS',
  'OUTBOX_CLEANUP_INTERVAL_HOURS',
  'LISTENER_RECONNECT_DELAY_MS',
  'LISTENER_DEBOUNCE_WINDOW_MS',
  'LISTENER_MOISTURE_FRESHNESS_WINDOW_MS',
  'ZIP_WATCH_DIR',
] as const;

function requiredHostEnv(name: string): string {
  const value = process.env[name];
  if (!value || value.trim() === '') {
    throw new Error(
      `${name} must be set in the environment to build the dark smartfarm PM2 config`,
    );
  }
  return value;
}

function requiredEnvEntries(names: readonly string[]): Record<string, string> {
  return Object.fromEntries(names.map(name => [name, requiredHostEnv(name)]));
}

function optionalEnvEntries(names: readonly string[]): Record<string, string> {
  return Object.fromEntries(
    names.flatMap(name => {
      const value = process.env[name];
      return value !== undefined && value !== '' ? [[name, value]] : [];
    }),
  );
}

export type SmartfarmConfigOptions = {
  readonly releaseRoot?: string;
};

export function getSmartfarmProcesses(options: SmartfarmConfigOptions = {}): PM2ProcessConfig[] {
  const releaseRoot =
    options.releaseRoot || process.env.SMARTFARM_RELEASE_ROOT || DEFAULT_REPO_ROOT;
  const serviceDir = path.join(releaseRoot, 'services', 'smartfarm-water-control');
  const logsDir = path.join(releaseRoot, 'logs');

  const sharedBaseEnv: Record<string, string> = {
    ...optionalEnvEntries(ALLOWED_SMARTFARM_RUNTIME_KEYS),
    ...requiredEnvEntries([
      'TIMESCALE_HOST',
      'TIMESCALE_DB',
      'TIMESCALE_USER',
      'TIMESCALE_PASSWORD',
      'CONFIG_DB_HOST',
      'CONFIG_DB_NAME',
      'CONFIG_DB_USER',
      'CONFIG_DB_PASSWORD',
    ]),
  };

  // Dark safety invariants are applied AFTER host env spread so inherited env cannot override them.
  const apiEnv: Record<string, string> = {
    ...sharedBaseEnv,
    NODE_ENV: 'production',
    PORT: sharedBaseEnv.PORT || '3020',
    LOG_LEVEL: sharedBaseEnv.LOG_LEVEL || 'info',
    TZ: sharedBaseEnv.TIMEZONE || 'Asia/Bangkok',
    SMARTFARM_RUNTIME_MODE: 'api',
    SMARTFARM_HTTP_HOST: '127.0.0.1',
    SMARTFARM_ALLOW_VALVE_COMMANDS: 'false',
    SMARTFARM_SKIP_DOTENV: 'true',
    ENABLE_CONTROL_CRON: 'false',
    ENABLE_PLANNING_CRON: 'false',
    ENABLE_PROGRESS_CRON: 'false',
    ENABLE_OUTBOX_POLLER: 'false',
    ENABLE_DB_LISTENER: 'false',
    OUTBOX_CLEANUP_ENABLED: 'false',
  };

  const workersEnv: Record<string, string> = {
    ...sharedBaseEnv,
    NODE_ENV: 'production',
    LOG_LEVEL: sharedBaseEnv.LOG_LEVEL || 'info',
    TZ: sharedBaseEnv.TIMEZONE || 'Asia/Bangkok',
    SMARTFARM_ALLOW_VALVE_COMMANDS: 'false',
    SMARTFARM_SKIP_DOTENV: 'true',
    ENABLE_OUTBOX_POLLER: 'true',
    ENABLE_DB_LISTENER: 'true',
    WL_LISTEN: 'true',
    ZIP_WATCH_DIR: sharedBaseEnv.ZIP_WATCH_DIR || path.join(serviceDir, 'datauploads'),
  };

  const apiProcess: PM2ProcessConfig = {
    name: 'smartfarm-api',
    script: 'src/index.js',
    cwd: serviceDir,
    autorestart: true,
    max_memory_restart: '256M',
    restart_delay: 5_000,
    env: apiEnv,
    error_file: path.join(logsDir, 'smartfarm-api-error.log'),
    out_file: path.join(logsDir, 'smartfarm-api-out.log'),
    log_date_format: 'YYYY-MM-DD HH:mm:ss Z',
    merge_logs: true,
    time: true,
  };

  const workersProcess: PM2ProcessConfig = {
    name: 'smartfarm-workers',
    script: 'scripts/start-smartfarm-workers.js',
    cwd: serviceDir,
    autorestart: true,
    max_memory_restart: '256M',
    restart_delay: 5_000,
    env: workersEnv,
    error_file: path.join(logsDir, 'smartfarm-workers-error.log'),
    out_file: path.join(logsDir, 'smartfarm-workers-out.log'),
    log_date_format: 'YYYY-MM-DD HH:mm:ss Z',
    merge_logs: true,
    time: true,
  };

  return [apiProcess, workersProcess];
}
