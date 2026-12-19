import { execFileSync } from 'child_process';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import { buildProcessConfig, getIrrigationProcesses } from '../build-irrigation-config';

const REPO_ROOT = path.resolve(__dirname, '../../..');

// Credentials are no longer hardcoded in the config (SEC remediation): the builder
// requires these from the host environment and fails closed otherwise.
const REQUIRED_ENV: Record<string, string> = {
  POSTGRES_URL: 'postgresql://user:pw@test-host:5432/munbon_dev',
  TIMESCALE_URL: 'postgresql://user:pw@test-host:5432/sensor_data',
  GIS_DATABASE_URL: 'postgresql://user:pw@test-host:5432/munbon_gis',
  TIMESCALE_PASSWORD: 'test-timescale-pw',
  POSTGRES_PASSWORD: 'test-postgres-pw',
  // Control-plane trust hardening (PR 4.4a-1): the scheduler JWT config is
  // host-required and never hardcoded.
  JWT_SECRET_KEY: 'strong-test-jwt-secret-0123456789abcdef',
  JWT_ISSUER: 'munbon-auth',
  JWT_AUDIENCE: 'munbon-scheduler',
  JWT_CLAIM_POLICY_MODE: 'strict',
  FLOW_MONITORING_INTERNAL_TOKEN: '__REDACTED__',
};

const OPTIONAL_FLOW_ENV_KEYS = [
  'INFLUXDB_ENABLED',
  'INFLUXDB_TOKEN',
  'INFLUXDB_URL',
  'INFLUXDB_ORG',
  'INFLUXDB_BUCKET',
  'KAFKA_BROKERS',
  'KAFKA_TOPIC_SENSORS',
  'KAFKA_TOPIC_ANALYTICS',
  'KAFKA_CONSUMER_GROUP',
] as const;

function withEnvs(values: Record<string, string | undefined>, run: () => void): void {
  const previous = Object.fromEntries(Object.keys(values).map(name => [name, process.env[name]]));
  for (const [name, value] of Object.entries(values)) {
    if (value === undefined) delete process.env[name];
    else process.env[name] = value;
  }
  try {
    run();
  } finally {
    for (const [name, value] of Object.entries(previous)) {
      if (value === undefined) delete process.env[name];
      else process.env[name] = value;
    }
  }
}

function withEnv(name: string, value: string | undefined, run: () => void): void {
  withEnvs({ [name]: value }, run);
}

const NON_LOOPBACK_IPV4 = /\b(?!127\.0\.0\.1\b)(?!0\.0\.0\.0\b)(?:\d{1,3}\.){3}\d{1,3}\b/;

describe('build-irrigation-config', () => {
  const saved: Record<string, string | undefined> = {};

  beforeAll(() => {
    for (const [key, value] of Object.entries(REQUIRED_ENV)) {
      saved[key] = process.env[key];
      process.env[key] = value;
    }
    for (const key of OPTIONAL_FLOW_ENV_KEYS) {
      saved[key] = process.env[key];
      delete process.env[key];
    }
  });

  afterAll(() => {
    for (const key of [...Object.keys(REQUIRED_ENV), ...OPTIONAL_FLOW_ENV_KEYS]) {
      if (saved[key] === undefined) delete process.env[key];
      else process.env[key] = saved[key];
    }
  });

  describe('fail-closed credentials', () => {
    it('throws when a credential env var is missing (no hardcoded default)', () => {
      const prev = process.env.POSTGRES_URL;
      delete process.env.POSTGRES_URL;
      try {
        expect(() => getIrrigationProcesses()).toThrow(/POSTGRES_URL must be set/);
      } finally {
        process.env.POSTGRES_URL = prev;
      }
    });

    it('passes host env credential values through to service env blocks', () => {
      const processes = getIrrigationProcesses();
      const flow = processes.find(p => p.name === 'flow-monitoring');
      expect(flow?.env?.POSTGRES_URL).toBe(REQUIRED_ENV.POSTGRES_URL);
      const awd = processes.find(p => p.name === 'awd-control');
      expect(awd?.env?.POSTGRES_PASSWORD).toBe(REQUIRED_ENV.POSTGRES_PASSWORD);
      expect(awd?.env?.TIMESCALE_PASSWORD).toBe(REQUIRED_ENV.TIMESCALE_PASSWORD);
    });

    it('never hardcodes the scheduler JWT secret and requires it from env', () => {
      const prev = process.env.JWT_SECRET_KEY;
      delete process.env.JWT_SECRET_KEY;
      try {
        expect(() => getIrrigationProcesses()).toThrow(/JWT_SECRET_KEY must be set/);
      } finally {
        process.env.JWT_SECRET_KEY = prev;
      }

      const scheduler = getIrrigationProcesses().find(p => p.name === 'scheduler');
      // The old hardcoded 'change-me' secret is gone; the host value flows through.
      expect(scheduler?.env?.JWT_SECRET_KEY).toBe(REQUIRED_ENV.JWT_SECRET_KEY);
      expect(scheduler?.env?.JWT_SECRET_KEY).not.toBe('change-me');
      expect(scheduler?.env?.JWT_ISSUER).toBe(REQUIRED_ENV.JWT_ISSUER);
      expect(scheduler?.env?.JWT_AUDIENCE).toBe(REQUIRED_ENV.JWT_AUDIENCE);
      expect(scheduler?.env?.JWT_CLAIM_POLICY_MODE).toBe(REQUIRED_ENV.JWT_CLAIM_POLICY_MODE);
      expect(scheduler?.env?.JWT_ACCESS_TOKEN_TYPE).toBe('access');
    });

    it('requires the scheduler claim-policy mode from env (fail-closed)', () => {
      const prev = process.env.JWT_CLAIM_POLICY_MODE;
      delete process.env.JWT_CLAIM_POLICY_MODE;
      try {
        expect(() => getIrrigationProcesses()).toThrow(/JWT_CLAIM_POLICY_MODE must be set/);
      } finally {
        process.env.JWT_CLAIM_POLICY_MODE = prev;
      }
    });
  });

  describe('S01 required host inputs and InfluxDB token', () => {
    it.each(['   ', '\t', '\n'])(
      'rejects a whitespace-only required value (%j) as unset',
      blank => {
        withEnv('POSTGRES_URL', blank, () => {
          expect(() => getIrrigationProcesses()).toThrow(/POSTGRES_URL must be set/);
        });
      },
    );

    it.each([undefined, '', '   ', 'false', 'FALSE', ' false '])(
      'omits InfluxDB connection settings and disables GATES_API_ENABLED when INFLUXDB_ENABLED=%j',
      value => {
        withEnv('INFLUXDB_ENABLED', value, () => {
          const flow = getIrrigationProcesses().find(p => p.name === 'flow-monitoring');
          expect(flow?.env?.INFLUXDB_ENABLED).toBe('false');
          expect(flow?.env?.GATES_API_ENABLED).toBe('false');
          expect(flow?.env?.ENVIRONMENT).toBe('production');
          expect(flow?.env).not.toHaveProperty('INFLUXDB_TOKEN');
          expect(flow?.env).not.toHaveProperty('INFLUXDB_URL');
          expect(flow?.env).not.toHaveProperty('INFLUXDB_ORG');
          expect(flow?.env).not.toHaveProperty('INFLUXDB_BUCKET');
        });
      },
    );

    it.each([undefined, '', '   '])(
      'requires INFLUXDB_TOKEN when INFLUXDB_ENABLED=true (value %j throws)',
      value => {
        withEnvs({ INFLUXDB_ENABLED: 'true' }, () => {
          withEnv('INFLUXDB_TOKEN', value, () => {
            expect(() => getIrrigationProcesses()).toThrow(
              /INFLUXDB_TOKEN must be set in the environment when INFLUXDB_ENABLED=true/,
            );
          });
        });
      },
    );

    it.each(['true', ' TRUE '])(
      'passes InfluxDB settings with defaults when INFLUXDB_ENABLED=%j',
      enabledValue => {
        withEnvs({ INFLUXDB_ENABLED: enabledValue, INFLUXDB_TOKEN: '__REDACTED__' }, () => {
          const flow = getIrrigationProcesses().find(p => p.name === 'flow-monitoring');
          expect(flow?.env?.INFLUXDB_ENABLED).toBe('true');
          expect(flow?.env?.INFLUXDB_TOKEN).toBe('__REDACTED__');
          expect(flow?.env?.INFLUXDB_URL).toBe('http://localhost:8086');
          expect(flow?.env?.INFLUXDB_ORG).toBe('munbon');
          expect(flow?.env?.INFLUXDB_BUCKET).toBe('flow_monitoring');
        });
      },
    );

    it('allows overriding InfluxDB URL, org, and bucket when INFLUXDB_ENABLED=true', () => {
      withEnvs(
        {
          INFLUXDB_ENABLED: 'true',
          INFLUXDB_TOKEN: '__REDACTED__',
          INFLUXDB_URL: 'http://influx.internal:8086',
          INFLUXDB_ORG: 'custom-org',
          INFLUXDB_BUCKET: 'custom-bucket',
        },
        () => {
          const flow = getIrrigationProcesses().find(p => p.name === 'flow-monitoring');
          expect(flow?.env?.INFLUXDB_URL).toBe('http://influx.internal:8086');
          expect(flow?.env?.INFLUXDB_ORG).toBe('custom-org');
          expect(flow?.env?.INFLUXDB_BUCKET).toBe('custom-bucket');
        },
      );
    });

    it.each(['1', '0', 'yes', 'no', 'maybe'])(
      'rejects invalid INFLUXDB_ENABLED value %j',
      invalidValue => {
        withEnv('INFLUXDB_ENABLED', invalidValue, () => {
          expect(() => getIrrigationProcesses()).toThrow(
            /INFLUXDB_ENABLED must be 'true' or 'false' when set/,
          );
        });
      },
    );

    it.each([undefined, '', '   '])(
      'disables Kafka explicitly with empty KAFKA_BROKERS when unset/blank (%j)',
      brokers => {
        withEnv('KAFKA_BROKERS', brokers, () => {
          const flow = getIrrigationProcesses().find(p => p.name === 'flow-monitoring');
          expect(flow?.env?.KAFKA_BROKERS).toBe('');
          expect(flow?.env).not.toHaveProperty('KAFKA_TOPIC_SENSORS');
          expect(flow?.env).not.toHaveProperty('KAFKA_TOPIC_ANALYTICS');
          expect(flow?.env).not.toHaveProperty('KAFKA_CONSUMER_GROUP');
        });
      },
    );

    it('emits Kafka settings with defaults and overrides when KAFKA_BROKERS is configured', () => {
      withEnvs({ KAFKA_BROKERS: 'broker1:9092,broker2:9092' }, () => {
        const flow = getIrrigationProcesses().find(p => p.name === 'flow-monitoring');
        expect(flow?.env?.KAFKA_BROKERS).toBe('broker1:9092,broker2:9092');
        expect(flow?.env?.KAFKA_TOPIC_SENSORS).toBe('sensor-data');
        expect(flow?.env?.KAFKA_TOPIC_ANALYTICS).toBe('flow-analytics');
        expect(flow?.env?.KAFKA_CONSUMER_GROUP).toBe('flow-monitoring-consumer');
      });

      withEnvs(
        {
          KAFKA_BROKERS: 'broker1:9092',
          KAFKA_TOPIC_SENSORS: 'custom-sensors',
          KAFKA_TOPIC_ANALYTICS: 'custom-analytics',
          KAFKA_CONSUMER_GROUP: 'custom-group',
        },
        () => {
          const flow = getIrrigationProcesses().find(p => p.name === 'flow-monitoring');
          expect(flow?.env?.KAFKA_TOPIC_SENSORS).toBe('custom-sensors');
          expect(flow?.env?.KAFKA_TOPIC_ANALYTICS).toBe('custom-analytics');
          expect(flow?.env?.KAFKA_CONSUMER_GROUP).toBe('custom-group');
        },
      );
    });

    it.each([undefined, '', '   '])(
      'requires FLOW_MONITORING_INTERNAL_TOKEN from the host environment (value %j throws)',
      value => {
        withEnv('FLOW_MONITORING_INTERNAL_TOKEN', value, () => {
          expect(() => getIrrigationProcesses()).toThrow(
            /FLOW_MONITORING_INTERNAL_TOKEN must be set/,
          );
        });
      },
    );

    it('passes FLOW_MONITORING_INTERNAL_TOKEN consistently across all irrigation control-plane processes', () => {
      const processes = getIrrigationProcesses();
      for (const name of [
        'flow-monitoring',
        'scheduler',
        'scheduler-control-dispatch',
        'bff-water-planning',
        'ros-gis-integration',
      ]) {
        const proc = processes.find(p => p.name === name);
        expect(proc?.env?.FLOW_MONITORING_INTERNAL_TOKEN).toBe(
          REQUIRED_ENV.FLOW_MONITORING_INTERNAL_TOKEN,
        );
      }
    });

    it('derives awd-control TIMESCALE_HOST and POSTGRES_HOST from the required URLs', () => {
      withEnvs(
        {
          TIMESCALE_URL: 'postgresql://user:<REDACTED>@timescaledb:5432/sensor_data',
          POSTGRES_URL: 'postgresql://user:<REDACTED>@postgres:5432/munbon_dev',
        },
        () => {
          const awd = getIrrigationProcesses().find(p => p.name === 'awd-control');
          expect(awd?.env?.TIMESCALE_HOST).toBe('timescaledb');
          expect(awd?.env?.POSTGRES_HOST).toBe('postgres');
        },
      );
    });

    it.each([
      ['TIMESCALE_URL', 'postgresql:///sensor_data'],
      ['TIMESCALE_URL', 'not a url'],
      ['POSTGRES_URL', 'postgresql:///munbon_dev'],
      ['POSTGRES_URL', 'not a url'],
    ] as const)('fails closed when %s (%j) has no host', (name, value) => {
      withEnv(name, value, () => {
        expect(() => getIrrigationProcesses()).toThrow(
          new RegExp(`${name} must be set to a URL with a host`),
        );
      });
    });

    it.each(['TIMESCALE_PASSWORD', 'POSTGRES_PASSWORD'] as const)(
      'keeps %s fail-closed for a whitespace-only value',
      key => {
        withEnv(key, '   ', () => {
          expect(() => getIrrigationProcesses()).toThrow(new RegExp(`${key} must be set`));
        });
      },
    );

    it('carries no non-loopback IPv4 literal anywhere in a process config', () => {
      const offenders = getIrrigationProcesses()
        .filter(p => NON_LOOPBACK_IPV4.test(JSON.stringify(p)))
        .map(p => p.name);
      expect(offenders).toEqual([]);
    });
  });

  describe('getIrrigationProcesses', () => {
    it('returns 7 services plus the bounded control-dispatch worker', () => {
      const processes = getIrrigationProcesses();

      expect(processes).toHaveLength(8);

      const serviceNames = processes.map(p => p.name);
      expect(serviceNames).toContain('flow-monitoring');
      expect(serviceNames).toContain('scheduler');
      expect(serviceNames).toContain('bff-water-planning');
      expect(serviceNames).toContain('ros-gis-integration');
      expect(serviceNames).toContain('awd-control');
      expect(serviceNames).toContain('gis');
      expect(serviceNames).toContain('water-accounting');
      expect(serviceNames).toContain('scheduler-control-dispatch');
    });

    it('uses bash interpreter and start script wrappers for python apps', () => {
      const processes = getIrrigationProcesses();

      const pythonServices = processes.filter(p =>
        [
          'flow-monitoring',
          'scheduler',
          'bff-water-planning',
          'ros-gis-integration',
          'water-accounting',
        ].includes(p.name),
      );

      pythonServices.forEach(service => {
        expect(service.script).toBe('./start.sh');
        expect(service.interpreter).toBe('bash');
      });
    });

    it('applies working directory and args', () => {
      const processes = getIrrigationProcesses();

      // Check Python service (bff-water-planning)
      const bffService = processes.find(p => p.name === 'bff-water-planning');
      expect(bffService).toBeDefined();
      expect(bffService!.cwd).toContain('services/bff-water-planning');
      expect(bffService!.script).toBe('./start.sh');
      expect(bffService!.interpreter).toBe('bash');

      // Check Node.js service (awd-control)
      const awdService = processes.find(p => p.name === 'awd-control');
      expect(awdService).toBeDefined();
      expect(awdService!.cwd).toContain('services/awd-control');
      expect(awdService!.script).toBe('npm');
      expect(awdService!.args).toBe('start');
      expect(awdService!.interpreter).toBeUndefined();

      // Check Node.js service (gis)
      const gisService = processes.find(p => p.name === 'gis');
      expect(gisService).toBeDefined();
      expect(gisService!.cwd).toContain('services/gis');
      expect(gisService!.script).toBe('npm');
      expect(gisService!.args).toBe('start');
      expect(gisService!.interpreter).toBeUndefined();
    });

    it('injects required environment variables per service', () => {
      const processes = getIrrigationProcesses();

      const flow = processes.find(p => p.name === 'flow-monitoring');
      expect(flow?.env).toMatchObject({
        POSTGRES_URL: expect.any(String),
        TIMESCALE_URL: expect.any(String),
        REDIS_URL: expect.any(String),
        GATES_API_ENABLED: 'false',
        INFLUXDB_ENABLED: 'false',
        KAFKA_BROKERS: '',
      });

      const scheduler = processes.find(p => p.name === 'scheduler');
      expect(scheduler?.env).toMatchObject({
        POSTGRES_URL: expect.any(String),
        REDIS_URL: expect.any(String),
        WEATHER_API_URL: expect.any(String),
        SMS_GATEWAY_URL: expect.any(String),
        CORS_ORIGINS: expect.any(String),
      });

      const rosGis = processes.find(p => p.name === 'ros-gis-integration');
      expect(rosGis?.env).toMatchObject({
        POSTGRES_URL: expect.any(String),
        REDIS_URL: expect.any(String),
        GIS_SERVICE_URL: expect.any(String),
        FLOW_MONITORING_URL: expect.any(String),
        SCHEDULER_URL: expect.any(String),
        CORS_ORIGINS: expect.any(String),
      });

      const bff = processes.find(p => p.name === 'bff-water-planning');
      expect(bff?.env).toMatchObject({
        POSTGRES_URL: expect.any(String),
        REDIS_URL: expect.any(String),
        FLOW_MONITORING_URL: expect.any(String),
        GIS_SERVICE_URL: expect.any(String),
        AWD_CONTROL_URL: expect.any(String),
        CORS_ORIGINS: expect.any(String),
      });

      const gis = processes.find(p => p.name === 'gis');
      expect(gis?.env).toMatchObject({
        DATABASE_URL: expect.any(String),
        REDIS_URL: expect.any(String),
        PORT: expect.any(String),
      });

      const waterAccounting = processes.find(p => p.name === 'water-accounting');
      expect(waterAccounting?.env).toMatchObject({
        POSTGRES_URL: expect.any(String),
        REDIS_URL: expect.any(String),
        TIMESCALE_URL: expect.any(String),
        FLOW_MONITORING_URL: 'http://localhost:3011',
        GIS_SERVICE_URL: 'http://localhost:3007',
        WATER_LEVEL_URL: 'http://localhost:3008',
        WEATHER_API_URL: 'http://localhost:3006',
        WEATHER_SERVICE_URL: 'http://localhost:3006',
        SCHEDULER_URL: 'http://localhost:3021',
      });
    });

    it('clears self-referential ROS_SERVICE_URL on ros-gis-integration and aligns service URLs', () => {
      const processes = getIrrigationProcesses();
      const rosGis = processes.find(p => p.name === 'ros-gis-integration');
      expect(rosGis?.env?.ROS_SERVICE_URL).toBe('');
      expect(rosGis?.env?.ROS_LEGACY_SYNC_ENABLED).toBe('false');

      const scheduler = processes.find(p => p.name === 'scheduler');
      expect(scheduler?.env?.ROS_SERVICE_URL).toBe('http://localhost:3047');
      expect(scheduler?.env?.AUTH_SERVICE_URL).toBe('http://localhost:3005');

      const bff = processes.find(p => p.name === 'bff-water-planning');
      expect(bff?.env?.ROS_SERVICE_URL).toBe('http://localhost:3047');
      expect(bff?.env?.PORT).toBe('3002');

      const awd = processes.find(p => p.name === 'awd-control');
      expect(awd?.env?.FLOW_MONITORING_URL).toBe('http://localhost:3011');
      expect(awd?.env?.WEATHER_SERVICE_URL).toBe('http://localhost:3006');
      expect(awd?.env?.SENSOR_DATA_URL).toBe('http://localhost:3003');
    });

    it('retires the wrong 3014 flow-monitoring port from the config source', () => {
      const source = fs.readFileSync(
        path.join(REPO_ROOT, 'infra', 'pm2', 'build-irrigation-config.ts'),
        'utf-8',
      );
      expect(source).not.toContain('3014');
    });

    it('preserves PM2 env overrides over stale .env entries in ros-gis-integration/start.sh', () => {
      const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'munbon-ros-start-'));
      try {
        const binDir = path.join(tmpDir, 'venv', 'bin');
        fs.mkdirSync(binDir, { recursive: true });
        fs.copyFileSync(
          path.join(REPO_ROOT, 'services', 'ros-gis-integration', 'start.sh'),
          path.join(tmpDir, 'start.sh'),
        );
        const fakeUvicorn = path.join(binDir, 'uvicorn');
        fs.writeFileSync(
          fakeUvicorn,
          [
            '#!/bin/bash',
            'python3 -c \'import json,os; print(json.dumps({k: os.environ.get(k) for k in ["ROS_SERVICE_URL","ROS_LEGACY_SYNC_ENABLED","DAILY_REQUIREMENT_ENABLED","FALLBACK_ONLY"]}))\'',
          ].join('\n'),
          { mode: 0o755 },
        );
        fs.writeFileSync(
          path.join(tmpDir, '.env'),
          [
            '# hostile stale dotenv',
            'ROS_SERVICE_URL=http://localhost:3047',
            'ROS_LEGACY_SYNC_ENABLED=true',
            'DAILY_REQUIREMENT_ENABLED=true',
            'FALLBACK_ONLY=from-dotenv',
          ].join('\n'),
        );
        const output = execFileSync('bash', ['./start.sh'], {
          cwd: tmpDir,
          encoding: 'utf-8',
          env: {
            PATH: process.env.PATH,
            ROS_SERVICE_URL: '',
            ROS_LEGACY_SYNC_ENABLED: 'false',
            DAILY_REQUIREMENT_ENABLED: 'false',
          },
        });
        expect(JSON.parse(output.trim())).toEqual({
          ROS_SERVICE_URL: '',
          ROS_LEGACY_SYNC_ENABLED: 'false',
          DAILY_REQUIREMENT_ENABLED: 'false',
          FALLBACK_ONLY: 'from-dotenv',
        });
      } finally {
        fs.rmSync(tmpDir, { recursive: true, force: true });
      }
    });

    it('preserves PM2 env overrides over stale .env entries in water-accounting/start.sh', () => {
      const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'munbon-wa-start-'));
      try {
        const binDir = path.join(tmpDir, 'venv', 'bin');
        fs.mkdirSync(binDir, { recursive: true });
        fs.copyFileSync(
          path.join(REPO_ROOT, 'services', 'water-accounting', 'start.sh'),
          path.join(tmpDir, 'start.sh'),
        );
        const fakeUvicorn = path.join(binDir, 'uvicorn');
        fs.writeFileSync(
          fakeUvicorn,
          [
            '#!/bin/bash',
            'python3 -c \'import json,os; print(json.dumps({k: os.environ.get(k) for k in ["FLOW_MONITORING_URL","WEATHER_SERVICE_URL","SCHEDULER_URL","FALLBACK_ONLY"]}))\'',
          ].join('\n'),
          { mode: 0o755 },
        );
        fs.writeFileSync(
          path.join(tmpDir, '.env'),
          [
            '# hostile stale dotenv',
            'FLOW_MONITORING_URL=http://localhost:3014',
            'WEATHER_SERVICE_URL=http://localhost:3008',
            'SCHEDULER_URL=http://localhost:3017',
            'FALLBACK_ONLY=from-dotenv',
          ].join('\n'),
        );
        const output = execFileSync('bash', ['./start.sh'], {
          cwd: tmpDir,
          encoding: 'utf-8',
          env: {
            PATH: process.env.PATH,
            FLOW_MONITORING_URL: 'http://localhost:3011',
            WEATHER_SERVICE_URL: 'http://localhost:3006',
            SCHEDULER_URL: 'http://localhost:3021',
          },
        });
        expect(JSON.parse(output.trim())).toEqual({
          FLOW_MONITORING_URL: 'http://localhost:3011',
          WEATHER_SERVICE_URL: 'http://localhost:3006',
          SCHEDULER_URL: 'http://localhost:3021',
          FALLBACK_ONLY: 'from-dotenv',
        });
      } finally {
        fs.rmSync(tmpDir, { recursive: true, force: true });
      }
    });

    it('pins all ros-gis daily-requirement lifecycle flags false', () => {
      const processes = getIrrigationProcesses();

      const rosGis = processes.find(p => p.name === 'ros-gis-integration');
      expect(rosGis?.env).toMatchObject({
        DAILY_REQUIREMENT_ENABLED: 'false',
        DAILY_REQUIREMENT_STARTUP_CATCHUP_ENABLED: 'false',
        DAILY_REQUIREMENT_SCHEDULE_ENABLED: 'false',
      });
    });

    it('registers the recurring bounded dispatch tick with both tracked execution gates dark', () => {
      const processes = getIrrigationProcesses();
      const scheduler = processes.find(p => p.name === 'scheduler');
      const worker = processes.find(p => p.name === 'scheduler-control-dispatch');
      expect(scheduler?.env?.CONTROL_EXECUTION_MODE).toBe('disabled');
      expect(worker).toMatchObject({
        cwd: scheduler?.cwd,
        script: './venv/bin/python',
        args: '-m jobs.shadow_dispatch_once',
        interpreter: 'none',
        autorestart: true,
        restart_delay: 60_000,
      });
      expect(worker?.cron_restart).toBeUndefined();
      expect(worker?.env?.CONTROL_EXECUTION_MODE).toBe('disabled');
      expect(worker?.env?.PYTHONPATH).toBe(`${scheduler?.cwd}/src`);
    });

    it('keeps trust artifacts and service auth optional while dark but passes host values through', () => {
      const names = [
        'HYDRAULIC_COMMANDABILITY_APPROVAL_PATH',
        'SCHEDULER_SCADA_BASE_URL',
        'SCHEDULER_SERVICE_JWT_SECRET',
      ];
      const previous = Object.fromEntries(names.map(name => [name, process.env[name]]));
      try {
        for (const name of names) delete process.env[name];
        const dark = getIrrigationProcesses();
        expect(dark.find(item => item.name === 'flow-monitoring')?.env).not.toHaveProperty(
          'HYDRAULIC_COMMANDABILITY_APPROVAL_PATH',
        );
        expect(dark.find(item => item.name === 'scheduler')?.env).toMatchObject({
          CONTROL_EXECUTION_MODE: 'disabled',
          CONTROL_READBACK_RECONCILIATION_MODE: 'off',
          CONTROL_WORKER_HEALTH_GATES_READINESS: 'false',
        });
        expect(dark.find(item => item.name === 'scheduler')?.env).not.toHaveProperty(
          'SCHEDULER_SERVICE_JWT_SECRET',
        );

        process.env.HYDRAULIC_COMMANDABILITY_APPROVAL_PATH = '/run/approvals/model.json';
        process.env.SCHEDULER_SCADA_BASE_URL = 'http://field-host:3030';
        process.env.SCHEDULER_SERVICE_JWT_SECRET = 'host-service-secret';
        const configured = getIrrigationProcesses();
        expect(configured.find(item => item.name === 'flow-monitoring')?.env).toMatchObject({
          HYDRAULIC_COMMANDABILITY_APPROVAL_PATH: '/run/approvals/model.json',
        });
        expect(configured.find(item => item.name === 'scheduler')?.env).toMatchObject({
          SCHEDULER_SCADA_BASE_URL: 'http://field-host:3030',
          SCHEDULER_SERVICE_JWT_SECRET: 'host-service-secret',
          CONTROL_EXECUTION_MODE: 'disabled',
        });
      } finally {
        for (const name of names) {
          if (previous[name] === undefined) delete process.env[name];
          else process.env[name] = previous[name];
        }
      }
    });

    // PR 4.4a-2: canonical scheduler runtime port is 3021 everywhere. start.sh
    // honors $PORT (default 3021); PM2 must set PORT=3021 and the spec port to
    // 3021, and every consumer URL (BFF, ros-gis) must point at 3021.
    it('uses port 3021 for the scheduler and every consumer that calls it', () => {
      const processes = getIrrigationProcesses();

      const scheduler = processes.find(p => p.name === 'scheduler');
      expect(scheduler?.env?.PORT).toBe('3021');
      // The retired 3012 must not linger anywhere in the scheduler env.
      expect(scheduler?.env?.PORT).not.toBe('3012');

      const bff = processes.find(p => p.name === 'bff-water-planning');
      expect(bff?.env?.SCHEDULER_URL).toBe('http://localhost:3021');

      const rosGis = processes.find(p => p.name === 'ros-gis-integration');
      expect(rosGis?.env?.SCHEDULER_URL).toBe('http://localhost:3021');
    });

    it('retires the hardcoded 3012 scheduler spec port from the config source', () => {
      // The ServiceSpec.port is not surfaced on PM2ProcessConfig, so lock the
      // source: the scheduler spec must declare port 3021 and 3012 is gone.
      const source = fs.readFileSync(
        path.join(REPO_ROOT, 'infra', 'pm2', 'build-irrigation-config.ts'),
        'utf-8',
      );
      expect(source).toContain('port: 3021');
      expect(source).not.toContain('3012');
    });

    // PR 4.4a-2: flow-monitoring must load the committed commandable=false
    // engineering-prior release; PM2 wires its exact repo path and the file must
    // exist (the loader is proven by the flow suite — never invent a filename).
    it('wires the committed non-commandable flow release path', () => {
      const flow = getIrrigationProcesses().find(p => p.name === 'flow-monitoring');
      const releasePath = flow?.env?.HYDRAULIC_MODEL_RELEASE_PATH;
      expect(releasePath).toBe('data/model-releases/engineering-prior-v5-v1.json');

      const absolute = path.join(REPO_ROOT, 'services', 'flow-monitoring', releasePath as string);
      const release = JSON.parse(fs.readFileSync(absolute, 'utf-8'));
      expect(release.commandable).toBe(false);
      expect(release.evidence_class).toBe('engineering_prior');
    });
  });

  describe('deploy topology', () => {
    it('has retired the EC2 docker deploy workflow (PM2 is the topology)', () => {
      const workflow = path.join(REPO_ROOT, '.github', 'workflows', 'deploy-flow-monitoring.yml');
      expect(fs.existsSync(workflow)).toBe(false);
    });
  });

  describe('buildProcessConfig', () => {
    it('normalizes Python service configuration', () => {
      const spec = {
        name: 'test-python-service',
        type: 'python' as const,
        port: 3000,
        script: './start.sh',
      };

      const config = buildProcessConfig(spec);

      expect(config.name).toBe('test-python-service');
      expect(config.interpreter).toBe('bash');
      expect(config.script).toBe('./start.sh');
      expect(config.cwd).toContain('services/test-python-service');
      expect(config.autorestart).toBe(true);
      expect(config.max_memory_restart).toBe('512M');
    });

    it('normalizes Node.js service configuration', () => {
      const spec = {
        name: 'test-node-service',
        type: 'node' as const,
        port: 3010,
        script: 'npm',
        args: 'start',
      };

      const config = buildProcessConfig(spec);

      expect(config.name).toBe('test-node-service');
      expect(config.interpreter).toBeUndefined();
      expect(config.script).toBe('npm');
      expect(config.args).toBe('start');
      expect(config.cwd).toContain('services/test-node-service');
      expect(config.autorestart).toBe(true);
      expect(config.max_memory_restart).toBe('256M');
    });

    it('applies custom log paths', () => {
      const spec = {
        name: 'test-service',
        type: 'python' as const,
        port: 3000,
        script: 'src/main.py',
        args: '',
      };

      const config = buildProcessConfig(spec);

      expect(config.error_file).toContain('logs/test-service-error.log');
      expect(config.out_file).toContain('logs/test-service-out.log');
      expect(config.log_date_format).toBe('YYYY-MM-DD HH:mm:ss Z');
      expect(config.merge_logs).toBe(true);
      expect(config.time).toBe(true);
    });
  });
});
