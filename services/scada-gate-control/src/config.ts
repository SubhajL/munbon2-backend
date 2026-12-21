/**
 * Configuration loader. All fields have safe defaults so the service boots
 * without a .env (the field PLC just shows as offline until reachable).
 * Validation fails fast on incoherent values.
 */
import type { SchedulerServiceTokenConfig } from './api/service-auth';
import { parseCorsOrigins } from './api/cors';
import { parseRedisUrl } from './api/revocation-store';
import { ConfigError } from './config-error';
import { loadGatesConfigFile, type ConfiguredGate } from './domain/gates-config';
import { DEFAULT_GATE_REGISTERS, DEFAULT_UNIT_ID } from './domain/registers';
import type { FreshnessThresholds } from './state/freshness';
import type { ModbusConnectionConfig } from './transport/modbus-serial-transport';

export { ConfigError };

export const LEGACY_SINGLE_GATE_ENV_KEYS = [
  'MODBUS_HOST',
  'MODBUS_PORT',
  'MODBUS_UNIT_ID',
  'SITE_GATE_ID',
  'SITE_NAME',
  'SCADA_SITE_CANONICAL_GATE_ID',
] as const;

export type AppConfig = {
  readonly logLevel: string;
  readonly timezone: string;
  readonly httpHost: string;
  readonly httpPort: number;
  readonly corsOrigins: readonly string[];
  readonly site: { readonly gateId: string; readonly name: string };
  readonly modbus: ModbusConnectionConfig & { readonly pollIntervalMs: number };
  readonly gates: readonly ConfiguredGate[];
  readonly gatesConfigPath: string | null;
  readonly freshness: FreshnessThresholds;
  readonly auth: {
    readonly jwtSecret: string;
    readonly jwtIssuer: string;
    readonly jwtAudience: string;
  };
  readonly revocation: {
    readonly redisUrl: string | null;
    readonly timeoutMs: number;
  };
  /** Postgres connection string for the audit log; empty -> in-memory (dev only). */
  readonly databaseUrl: string;
  /** Allow the non-persistent in-memory audit sink when DATABASE_URL is unset. */
  readonly allowInMemoryAudit: boolean;
  /** Independent physical-write kill switch. Exact true opts in; default false. */
  readonly allowMachineCommands: boolean;
  readonly rateLimit: { readonly windowMs: number; readonly max: number };
  /**
   * Scheduler service-to-service JWT policy for the machine-boundary validation
   * endpoint (PR 6.2), reusing the verifier's own config type. `null` when
   * `SCHEDULER_SERVICE_JWT_SECRET` is unset — the endpoint then fails closed (503)
   * while the rest of SCADA still boots.
   */
  readonly serviceAuth: (SchedulerServiceTokenConfig & { readonly maxAge: string }) | null;
  /**
   * PR 6.3b — the machine-boundary canonical_gate_id of the ONE polled site gate, so the
   * service-authed readback endpoint can attach the live poll to that gate. `null` (unset) ->
   * every machine-capable gate reads back `unavailable` (no live source). In multi-gate mode
   * with >1 gate, this is `null` and callers read `config.gates`.
   */
  readonly siteCanonicalGateId: string | null;
};

function optionalEnv(env: NodeJS.ProcessEnv, name: string, fallback: string): string {
  const value = env[name];
  return value === undefined || value === '' ? fallback : value;
}

function optionalEnvInt(env: NodeJS.ProcessEnv, name: string, fallback: number): number {
  const raw = env[name];
  if (raw === undefined || raw === '') return fallback;
  const parsed = Number(raw);
  if (!Number.isInteger(parsed)) {
    throw new ConfigError(`Invalid integer for ${name}: "${raw}"`);
  }
  return parsed;
}

function requireEnv(env: NodeJS.ProcessEnv, name: string): string {
  const value = env[name];
  if (value === undefined || value === '') {
    throw new ConfigError(`Missing required environment variable: ${name}`);
  }
  return value;
}

function strictBooleanEnv(env: NodeJS.ProcessEnv, name: string, fallback: boolean): boolean {
  const raw = env[name];
  if (raw === undefined || raw === '') return fallback;
  if (raw === 'true') return true;
  if (raw === 'false') return false;
  throw new ConfigError(`${name} must be exactly "true" or "false"`);
}

/** Spec: poll field equipment every 2-5 seconds. */
const MIN_POLL_INTERVAL_MS = 2_000;
const MAX_POLL_INTERVAL_MS = 5_000;

export function loadConfig(env: NodeJS.ProcessEnv = process.env): AppConfig {
  const staleAfterMs = optionalEnvInt(env, 'MODBUS_STALE_AFTER_MS', 10_000);
  const offlineAfterMs = optionalEnvInt(env, 'MODBUS_OFFLINE_AFTER_MS', 20_000);
  if (staleAfterMs >= offlineAfterMs) {
    throw new ConfigError(
      `MODBUS_STALE_AFTER_MS (${staleAfterMs}) must be less than MODBUS_OFFLINE_AFTER_MS (${offlineAfterMs})`,
    );
  }
  const databaseUrl = optionalEnv(env, 'DATABASE_URL', '');
  const allowMachineCommands = strictBooleanEnv(env, 'ALLOW_MACHINE_COMMANDS', false);
  if (allowMachineCommands && databaseUrl === '') {
    throw new ConfigError('DATABASE_URL is required when ALLOW_MACHINE_COMMANDS=true');
  }

  const rawGatesConfigPath = env.SCADA_GATES_CONFIG_PATH;
  let gatesConfigPath: string | null = null;
  let gates: readonly ConfiguredGate[];
  let site: { readonly gateId: string; readonly name: string };
  let modbus: ModbusConnectionConfig & { readonly pollIntervalMs: number };
  let siteCanonicalGateId: string | null;

  if (rawGatesConfigPath !== undefined) {
    const trimmedPath = rawGatesConfigPath.trim();
    if (trimmedPath === '') {
      throw new ConfigError(
        'SCADA_GATES_CONFIG_PATH is set but blank; unset it to use single-gate env',
      );
    }
    for (const conflictKey of LEGACY_SINGLE_GATE_ENV_KEYS) {
      if (env[conflictKey] !== undefined && env[conflictKey] !== '') {
        throw new ConfigError(
          `SCADA_GATES_CONFIG_PATH cannot be combined with legacy single-gate variable ${conflictKey}`,
        );
      }
    }
    gatesConfigPath = trimmedPath;
    gates = loadGatesConfigFile(trimmedPath);
    const primary = gates[0]!;
    site = { gateId: primary.gateId, name: primary.name };
    modbus = primary.modbus;
    siteCanonicalGateId = gates.length === 1 ? primary.canonicalGateId : null;
    if (allowMachineCommands && !gates.some((gate) => gate.canonicalGateId !== null)) {
      throw new ConfigError(
        'At least one gate with canonicalGateId is required when ALLOW_MACHINE_COMMANDS=true',
      );
    }
  } else {
    const pollIntervalMs = optionalEnvInt(env, 'MODBUS_POLL_INTERVAL_MS', 3_000);
    if (pollIntervalMs < MIN_POLL_INTERVAL_MS || pollIntervalMs > MAX_POLL_INTERVAL_MS) {
      throw new ConfigError(
        `MODBUS_POLL_INTERVAL_MS must be between ${MIN_POLL_INTERVAL_MS} and ${MAX_POLL_INTERVAL_MS} ms (spec: 2-5s), got ${pollIntervalMs}`,
      );
    }
    if (allowMachineCommands && !env.SCADA_SITE_CANONICAL_GATE_ID?.trim()) {
      throw new ConfigError(
        'SCADA_SITE_CANONICAL_GATE_ID is required when ALLOW_MACHINE_COMMANDS=true',
      );
    }
    site = {
      gateId: optionalEnv(env, 'SITE_GATE_ID', 'waste-way'),
      name: optionalEnv(env, 'SITE_NAME', 'Waste Way'),
    };
    modbus = {
      // Required: no default, so a misconfigured deploy fails fast instead of
      // silently polling the wrong host. (Spec lists 172.16.1.110; confirm the
      // actual Tailscale-routed endpoint before go-live.)
      host: requireEnv(env, 'MODBUS_HOST'),
      port: optionalEnvInt(env, 'MODBUS_PORT', 502),
      unitId: optionalEnvInt(env, 'MODBUS_UNIT_ID', DEFAULT_UNIT_ID),
      timeoutMs: optionalEnvInt(env, 'MODBUS_TIMEOUT_MS', 2_000),
      pollIntervalMs,
    };
    siteCanonicalGateId = (() => {
      const v = env.SCADA_SITE_CANONICAL_GATE_ID?.trim();
      return v ? v : null;
    })();
    gates = [
      {
        gateId: site.gateId,
        name: site.name,
        canonicalGateId: siteCanonicalGateId,
        modbus,
        registers: { ...DEFAULT_GATE_REGISTERS },
      },
    ];
  }

  if (allowMachineCommands && !env.SCADA_APPROVED_FIELD_BUNDLE_PATH?.trim()) {
    throw new ConfigError(
      'SCADA_APPROVED_FIELD_BUNDLE_PATH is required when ALLOW_MACHINE_COMMANDS=true',
    );
  }

  return {
    logLevel: optionalEnv(env, 'LOG_LEVEL', 'info'),
    timezone: optionalEnv(env, 'TZ', 'Asia/Bangkok'),
    httpHost: optionalEnv(env, 'HTTP_HOST', '0.0.0.0'),
    httpPort: optionalEnvInt(env, 'PORT', 3030),
    corsOrigins: loadCorsOrigins(env),
    site,
    modbus,
    gates,
    gatesConfigPath,
    freshness: { staleAfterMs, offlineAfterMs },
    auth: {
      jwtSecret: requireEnv(env, 'JWT_SECRET'),
      jwtIssuer: optionalEnv(env, 'JWT_ISSUER', 'munbon-auth'),
      jwtAudience: optionalEnv(env, 'JWT_AUDIENCE', 'munbon-api'),
    },
    revocation: loadRevocationConfig(env),
    databaseUrl,
    allowInMemoryAudit: optionalEnv(env, 'ALLOW_IN_MEMORY_AUDIT', 'false') === 'true',
    allowMachineCommands,
    rateLimit: {
      windowMs: optionalEnvInt(env, 'COMMAND_RATE_WINDOW_MS', 60_000),
      max: optionalEnvInt(env, 'COMMAND_RATE_MAX', 30),
    },
    serviceAuth: loadServiceAuth(env),
    siteCanonicalGateId,
  };
}

/**
 * Machine-boundary service auth is dark unless its DEDICATED secret is set (kept
 * cryptographically separate from the operator JWT_SECRET). Unset -> null -> the
 * validate endpoint fails closed (503) without blocking operator gate control.
 */
function loadCorsOrigins(env: NodeJS.ProcessEnv): readonly string[] {
  try {
    return parseCorsOrigins(env.CORS_ORIGINS);
  } catch (error) {
    throw new ConfigError(error instanceof Error ? error.message : 'Invalid CORS_ORIGINS');
  }
}

function loadRevocationConfig(env: NodeJS.ProcessEnv): AppConfig['revocation'] {
  const rawUrl = env.REVOCATION_REDIS_URL;
  let redisUrl: string | null = null;
  if (rawUrl !== undefined && rawUrl !== '') {
    const trimmed = rawUrl.trim();
    if (trimmed === '') {
      throw new ConfigError('REVOCATION_REDIS_URL must not be whitespace-only');
    }
    try {
      parseRedisUrl(trimmed);
    } catch (error) {
      throw new ConfigError(
        error instanceof Error ? error.message : 'Invalid REVOCATION_REDIS_URL',
      );
    }
    redisUrl = trimmed;
  }
  const timeoutMs = optionalEnvInt(env, 'REVOCATION_REDIS_TIMEOUT_MS', 2_000);
  if (timeoutMs < 100 || timeoutMs > 30_000) {
    throw new ConfigError(
      `REVOCATION_REDIS_TIMEOUT_MS must be between 100 and 30000 ms, got ${timeoutMs}`,
    );
  }
  return { redisUrl, timeoutMs };
}

function loadServiceAuth(env: NodeJS.ProcessEnv): AppConfig['serviceAuth'] {
  const secret = optionalEnv(env, 'SCHEDULER_SERVICE_JWT_SECRET', '');
  if (secret === '') return null;
  return {
    secret,
    issuer: optionalEnv(env, 'SCHEDULER_SERVICE_JWT_ISSUER', 'munbon-scheduler'),
    audience: optionalEnv(env, 'SCHEDULER_SERVICE_JWT_AUDIENCE', 'munbon-scada-machine-boundary'),
    maxAge: requireDuration(env, 'SCHEDULER_SERVICE_JWT_MAX_AGE', '5m'),
  };
}

/**
 * A `jsonwebtoken`/`ms` duration: a positive number of seconds, or a number + unit
 * (`5m`, `30s`, `1.5h`, `2 days`). Fail CLOSED at config load on a garbage value like
 * `abc`, which `ms()` resolves to `undefined` and jsonwebtoken would then treat as "no
 * max-age check" — silently disabling the short-lived-token policy.
 */
const DURATION_PATTERN =
  /^\d+(\.\d+)?\s*(milliseconds?|msecs?|ms|seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h|days?|d|weeks?|w|years?|yrs?|y)?$/i;
function requireDuration(env: NodeJS.ProcessEnv, name: string, fallback: string): string {
  const value = optionalEnv(env, name, fallback);
  if (!DURATION_PATTERN.test(value.trim())) {
    throw new ConfigError(`Invalid duration for ${name}: "${value}"`);
  }
  return value;
}
