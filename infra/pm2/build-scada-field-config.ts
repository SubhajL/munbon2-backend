import { buildProcessConfig, requiredEnv, type PM2ProcessConfig } from './build-irrigation-config';

export const LEGACY_SINGLE_GATE_ENV = [
  'MODBUS_HOST',
  'MODBUS_PORT',
  'MODBUS_UNIT_ID',
  'SITE_GATE_ID',
  'SITE_NAME',
  'SCADA_SITE_CANONICAL_GATE_ID',
] as const;

const OPTIONAL_FIELD_ENV = [
  'CORS_ORIGINS',
  'SCADA_SITE_CANONICAL_GATE_ID',
  'SCADA_APPROVED_FIELD_BUNDLE_PATH',
  'REVOCATION_REDIS_URL',
  'REVOCATION_REDIS_TIMEOUT_MS',
  'SCHEDULER_SERVICE_JWT_SECRET',
  'SCHEDULER_SERVICE_JWT_ISSUER',
  'SCHEDULER_SERVICE_JWT_AUDIENCE',
  'SCHEDULER_SERVICE_JWT_MAX_AGE',
] as const;

export function getScadaFieldProcesses(): PM2ProcessConfig[] {
  const rawGatesConfigPath = process.env.SCADA_GATES_CONFIG_PATH;
  const gatesConfigPath = rawGatesConfigPath?.trim() ?? '';
  if (rawGatesConfigPath !== undefined && gatesConfigPath === '') {
    throw new Error('SCADA_GATES_CONFIG_PATH must not be blank');
  }
  const modbusTargetEnv: Record<string, string> =
    gatesConfigPath !== ''
      ? (() => {
          for (const key of LEGACY_SINGLE_GATE_ENV) {
            if (process.env[key] !== undefined && process.env[key] !== '') {
              throw new Error(
                `SCADA_GATES_CONFIG_PATH cannot be combined with legacy single-gate variable ${key}`,
              );
            }
          }
          return { SCADA_GATES_CONFIG_PATH: gatesConfigPath };
        })()
      : { MODBUS_HOST: requiredEnv('MODBUS_HOST') };

  const optionalEnv = Object.fromEntries(
    OPTIONAL_FIELD_ENV.flatMap(name => (process.env[name] ? [[name, process.env[name]]] : [])),
  ) as Record<string, string>;
  const config = buildProcessConfig({
    name: 'scada-gate-control',
    type: 'node',
    port: 3030,
    script: 'dist/index.js',
    env: {
      NODE_ENV: 'production',
      PORT: '3030',
      LOG_LEVEL: 'info',
      TZ: 'Asia/Bangkok',
      DATABASE_URL: requiredEnv('DATABASE_URL'),
      JWT_SECRET: requiredEnv('JWT_SECRET'),
      ...modbusTargetEnv,
      ALLOW_IN_MEMORY_AUDIT: 'false',
      ALLOW_MACHINE_COMMANDS: 'false',
      ...optionalEnv,
    },
  });
  return [{ ...config, restart_delay: 5_000 }];
}
