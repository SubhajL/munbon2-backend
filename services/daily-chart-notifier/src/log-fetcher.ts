import { Client } from "ssh2";
import * as fs from "fs";
import type { Config, LogWindowReport, ReportWindow } from "./types";
import { parsePm2LogWindow } from "./log-window";
import { logger } from "./utils/logger";
import { captureReportWindow } from "./utils/time";

export const DEFAULT_MAX_LOG_BYTES = 2 * 1024 * 1024;
export const MAX_ALLOWED_LOG_BYTES = 20 * 1024 * 1024;
const MAX_STDERR_BYTES = 16 * 1024;
const SSH_TIMEOUT_MS = 30000;
const SAFE_PATH_PATTERN = /^(?:~\/|\/)?[a-zA-Z0-9_.-]+(?:\/[a-zA-Z0-9_.-]+)*$/;

export class LogFetchError extends Error {
  constructor(
    message: string,
    public readonly exitCode?: number,
  ) {
    super(message);
    this.name = "LogFetchError";
  }
}

export type FetchPm2LogsOptions = {
  maxBytes?: number;
  window?: ReportWindow;
};

export function sanitizeLogPath(logPath: string): string {
  if (!logPath || logPath.trim().length === 0) {
    throw new LogFetchError("Log path cannot be empty");
  }
  if (logPath.startsWith("-")) {
    throw new LogFetchError("Invalid log path: cannot start with '-'");
  }
  if (logPath.includes("..")) {
    throw new LogFetchError("Invalid log path: path traversal not allowed");
  }
  if (!SAFE_PATH_PATTERN.test(logPath)) {
    throw new LogFetchError("Invalid log path: contains unsafe characters");
  }
  return logPath;
}

export function validateByteLimit(
  maxBytes: number = DEFAULT_MAX_LOG_BYTES,
): number {
  if (
    !Number.isInteger(maxBytes) ||
    maxBytes < 1 ||
    maxBytes > MAX_ALLOWED_LOG_BYTES
  ) {
    throw new LogFetchError(
      `Invalid byte limit: expected integer between 1 and ${MAX_ALLOWED_LOG_BYTES}`,
    );
  }
  return maxBytes;
}

export function buildLogCommand(
  logPath: string,
  maxBytes: number = DEFAULT_MAX_LOG_BYTES,
): string {
  const safePath = sanitizeLogPath(logPath);
  const safeLimit = validateByteLimit(maxBytes);
  return `tail -c ${safeLimit + 1} ${safePath}`;
}

function appendTrailingBytes(
  chunks: Buffer[],
  currentBytes: number,
  incoming: Buffer,
  maxBytes: number,
): number {
  chunks.push(incoming);
  let total = currentBytes + incoming.length;
  while (total > maxBytes && chunks.length > 0) {
    const excess = total - maxBytes;
    const head = chunks[0];
    if (head.length <= excess) {
      chunks.shift();
      total -= head.length;
    } else {
      chunks[0] = head.subarray(excess);
      total -= excess;
    }
  }
  return total;
}

export async function fetchPm2Logs(
  config: Config,
  options: FetchPm2LogsOptions = {},
): Promise<LogWindowReport> {
  const safeLimit = validateByteLimit(options.maxBytes);
  const command = buildLogCommand(config.pm2LogPath, safeLimit);
  const window =
    options.window ?? captureReportWindow(new Date(), config.timezone);
  const hardCeilingBytes = Math.max(safeLimit * 4, safeLimit + 1024 * 1024);
  const privateKey = fs.readFileSync(config.ssh.keyPath);

  return new Promise((resolve, reject) => {
    const conn = new Client();
    const trailingChunks: Buffer[] = [];
    const stderrChunks: Buffer[] = [];
    let retainedBytes = 0;
    let totalBytesReceived = 0;
    let stderrBytesRetained = 0;
    let stderrTruncated = false;
    let exitCode: number | null | undefined;
    let exitSignal: string | undefined;
    let settled = false;

    const finishResolve = (report: LogWindowReport): void => {
      if (settled) {
        return;
      }
      settled = true;
      clearTimeout(timeout);
      conn.end();
      resolve(report);
    };

    const finishReject = (err: Error, destroyConn: boolean): void => {
      if (settled) {
        return;
      }
      settled = true;
      clearTimeout(timeout);
      if (destroyConn) {
        conn.destroy();
      } else {
        conn.end();
      }
      reject(err);
    };

    const timeout = setTimeout(() => {
      finishReject(new Error("SSH connection timeout"), true);
    }, SSH_TIMEOUT_MS);

    conn.on("ready", () => {
      logger.info({ host: config.ssh.host }, "SSH connection established");
      logger.info({ command }, "Executing log fetch command");

      conn.exec(command, (err, stream) => {
        if (err) {
          finishReject(err, true);
          return;
        }

        stream.on("data", (data: Buffer) => {
          if (settled) {
            return;
          }
          totalBytesReceived += data.length;
          if (totalBytesReceived > hardCeilingBytes) {
            finishReject(
              new LogFetchError(
                `Log stream exceeded hard safety limit of ${hardCeilingBytes} bytes`,
              ),
              true,
            );
            return;
          }
          retainedBytes = appendTrailingBytes(
            trailingChunks,
            retainedBytes,
            data,
            safeLimit,
          );
        });

        stream.stderr.on("data", (data: Buffer) => {
          if (settled) {
            return;
          }
          const remaining = MAX_STDERR_BYTES - stderrBytesRetained;
          if (remaining <= 0) {
            stderrTruncated = true;
            return;
          }
          if (data.length > remaining) {
            stderrChunks.push(data.subarray(0, remaining));
            stderrBytesRetained += remaining;
            stderrTruncated = true;
          } else {
            stderrChunks.push(data);
            stderrBytesRetained += data.length;
          }
        });

        stream.on("exit", (code: number | null, signal?: string) => {
          exitCode = code;
          exitSignal = signal;
        });

        stream.on("error", (streamErr: Error) => {
          finishReject(streamErr, true);
        });

        stream.on("close", (code?: number | null, signal?: string) => {
          if (settled) {
            return;
          }
          const finalCode = code ?? exitCode;
          const finalSignal = signal ?? exitSignal;

          if (finalSignal) {
            finishReject(
              new LogFetchError(
                `Log fetch terminated by signal ${finalSignal}`,
              ),
              false,
            );
            return;
          }

          if (finalCode !== 0) {
            const rawStderr = Buffer.concat(stderrChunks)
              .toString("utf8")
              .trim();
            const suffix = stderrTruncated ? "...[truncated]" : "";
            const detail = rawStderr
              ? `${rawStderr}${suffix}`
              : stderrTruncated
                ? "...[truncated]"
                : "Unknown error";
            finishReject(
              new LogFetchError(
                `Log fetch failed with exit code ${finalCode}: ${detail}`,
                typeof finalCode === "number" ? finalCode : undefined,
              ),
              false,
            );
            return;
          }

          const rawBuffer = Buffer.concat(trailingChunks);
          const byteTruncated = totalBytesReceived > safeLimit;
          const report = parsePm2LogWindow(rawBuffer, {
            windowStart: window.start,
            windowEnd: window.end,
            timezone: window.timezone,
            byteLimit: safeLimit,
            byteTruncated,
            bytesFetched: totalBytesReceived,
          });

          logger.info(
            {
              bytesReceived: totalBytesReceived,
              coverage: report.coverage,
              matchedRecordCount: report.matchedRecordCount,
            },
            "Log fetch complete",
          );
          finishResolve(report);
        });
      });
    });

    conn.on("error", (err: Error) => {
      logger.error({ err }, "SSH connection error");
      finishReject(err, true);
    });

    conn.on("close", () => {
      if (!settled) {
        finishReject(
          new LogFetchError("SSH connection closed before log fetch completed"),
          false,
        );
      }
    });

    conn.connect({
      host: config.ssh.host,
      port: config.ssh.port,
      username: config.ssh.user,
      privateKey,
    });
  });
}
