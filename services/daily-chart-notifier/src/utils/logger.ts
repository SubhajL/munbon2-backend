import pino from "pino";

const VALID_LOG_LEVELS = new Set([
  "trace",
  "debug",
  "info",
  "warn",
  "error",
  "fatal",
  "silent",
]);

export function normalizeLogLevel(rawLevel: string | undefined): string {
  const normalized = rawLevel?.trim().toLowerCase() ?? "";
  if (normalized.length === 0 || !VALID_LOG_LEVELS.has(normalized)) {
    return "info";
  }
  return normalized;
}

export const logger = pino({
  name: "daily-chart-notifier",
  level: normalizeLogLevel(process.env.LOG_LEVEL),
});
