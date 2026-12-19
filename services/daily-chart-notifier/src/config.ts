import type { Config } from "./types";
import { assertValidTimezone } from "./utils/time";

export class ConfigError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ConfigError";
  }
}

const STRICT_DIGITS_PATTERN = /^\d+$/;
const MIN_PORT = 1;
const MAX_PORT = 65535;

function requireEnv(name: string): string {
  const value = process.env[name];
  if (!value || value.trim().length === 0) {
    throw new ConfigError(`Missing required environment variable: ${name}`);
  }
  return value.trim();
}

function optionalEnv(name: string, defaultValue: string): string {
  const value = process.env[name];
  if (!value || value.trim().length === 0) {
    return defaultValue;
  }
  return value.trim();
}

function parsePortStrict(value: string, envName: string): number {
  if (!STRICT_DIGITS_PATTERN.test(value)) {
    throw new ConfigError(`Invalid numeric value for ${envName}: "${value}"`);
  }
  const parsed = Number.parseInt(value, 10);
  if (!Number.isSafeInteger(parsed) || parsed < MIN_PORT || parsed > MAX_PORT) {
    throw new ConfigError(
      `Invalid numeric value for ${envName}: "${value}" (expected ${MIN_PORT}-${MAX_PORT})`,
    );
  }
  return parsed;
}

function optionalEnvPort(name: string, defaultValue: number): number {
  const value = process.env[name];
  if (!value || value.trim().length === 0) {
    return defaultValue;
  }
  return parsePortStrict(value.trim(), name);
}

function validateTimezone(timezone: string): string {
  try {
    return assertValidTimezone(timezone);
  } catch {
    throw new ConfigError(`Invalid timezone for TZ: "${timezone}"`);
  }
}

export function loadConfig(): Config {
  const smtpUser = requireEnv("SMTP_USER");
  const smtpPass = requireEnv("SMTP_PASS");
  const emailTo = requireEnv("EMAIL_TO");
  const sshHost = requireEnv("SSH_HOST");
  const sshUser = requireEnv("SSH_USER");
  const sshKeyPath = requireEnv("SSH_KEY_PATH");
  const dashboardMoistureUrl = requireEnv("DASHBOARD_MOISTURE_URL");
  const dashboardWaterLevelUrl = requireEnv("DASHBOARD_WATER_LEVEL_URL");
  const pm2LogPath = requireEnv("PM2_LOG_PATH");
  const timezone = validateTimezone(optionalEnv("TZ", "Asia/Bangkok"));

  return {
    smtp: {
      host: optionalEnv("SMTP_HOST", "smtp.gmail.com"),
      port: optionalEnvPort("SMTP_PORT", 587),
      user: smtpUser,
      pass: smtpPass,
      from: optionalEnv("EMAIL_FROM", `Munbon Daily Report <${smtpUser}>`),
    },
    email: {
      to: emailTo,
    },
    ssh: {
      host: sshHost,
      port: optionalEnvPort("SSH_PORT", 22),
      user: sshUser,
      keyPath: sshKeyPath,
    },
    dashboards: {
      moistureUrl: dashboardMoistureUrl,
      waterLevelUrl: dashboardWaterLevelUrl,
    },
    pm2LogPath,
    timezone,
  };
}
