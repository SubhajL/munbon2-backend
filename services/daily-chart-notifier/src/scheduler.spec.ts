import { describe, expect, test, vi, beforeEach, afterEach } from "vitest";
import type { MockInstance } from "vitest";
import { DAILY_CRON_SCHEDULE, createReportScheduler, main } from "./scheduler";
import { normalizeLogLevel } from "./utils/logger";
import type { Config, JobResult } from "./types";

const mockConfig: Config = {
  smtp: {
    host: "smtp.gmail.com",
    port: 587,
    user: "sender@example.com",
    pass: "REDACTED",
    from: "Munbon Daily Report <sender@example.com>",
  },
  email: { to: "recipient@example.com" },
  ssh: {
    host: "192.0.2.1",
    port: 22,
    user: "ubuntu",
    keyPath: "/path/to/key.pem",
  },
  dashboards: {
    moistureUrl: "http://127.0.0.1:8080/moisture.html",
    waterLevelUrl: "http://127.0.0.1:8080/water.html",
  },
  pm2LogPath: "~/.pm2/logs/app-out.log",
  timezone: "Asia/Bangkok",
};

describe("normalizeLogLevel", () => {
  test("normalizes valid levels and defaults empty or invalid values to info", () => {
    expect(normalizeLogLevel("INFO")).toBe("info");
    expect(normalizeLogLevel("  Debug ")).toBe("debug");
    expect(normalizeLogLevel("   ")).toBe("info");
    expect(normalizeLogLevel(undefined)).toBe("info");
    expect(normalizeLogLevel("bogus-level")).toBe("info");
  });
});

describe("createReportScheduler", () => {
  test("importing index.ts is inert even with whitespace-only or uppercase LOG_LEVEL", async () => {
    const prevLevel = process.env.LOG_LEVEL;
    process.env.LOG_LEVEL = "   ";
    const exitSpy = vi
      .spyOn(process, "exit")
      .mockImplementation((() => undefined) as never);

    try {
      const mod = await import("./index");
      expect(mod.DAILY_CRON_SCHEDULE).toBe("0 13 * * *");
      expect(typeof mod.createReportScheduler).toBe("function");
      expect(exitSpy).not.toHaveBeenCalled();
    } finally {
      if (prevLevel === undefined) {
        delete process.env.LOG_LEVEL;
      } else {
        process.env.LOG_LEVEL = prevLevel;
      }
      exitSpy.mockRestore();
    }
  });

  test("registers a single 13:00 Asia/Bangkok cron job and stops cleanly", async () => {
    const stopTask = vi.fn();
    let capturedSchedule = "";
    let capturedTz = "";
    const schedule = vi.fn(
      (expr: string, _fn: () => void, opts?: { timezone?: string }) => {
        capturedSchedule = expr;
        capturedTz = opts?.timezone ?? "";
        return { stop: stopTask };
      },
    );
    const runJob = vi.fn().mockResolvedValue({ success: true } as JobResult);

    const handle = createReportScheduler(mockConfig, { schedule, runJob });

    expect(schedule).toHaveBeenCalledTimes(1);
    expect(capturedSchedule).toBe(DAILY_CRON_SCHEDULE);
    expect(capturedTz).toBe("Asia/Bangkok");
    expect(runJob).not.toHaveBeenCalled();

    await handle.stop();
    expect(stopTask).toHaveBeenCalledTimes(1);
  });

  test("catches unexpected runJob rejection in cron callback and clears activeRun", async () => {
    const stopTask = vi.fn();
    let cronCallback: (() => void | Promise<void>) | undefined;
    const schedule = vi.fn((_expr: string, fn: () => void | Promise<void>) => {
      cronCallback = fn;
      return { stop: stopTask };
    });
    const runJob = vi
      .fn()
      .mockRejectedValueOnce(new Error("unexpected rejection"))
      .mockResolvedValueOnce({ success: true } as JobResult);

    const handle = createReportScheduler(mockConfig, { schedule, runJob });
    await expect(cronCallback?.()).resolves.toBeUndefined();

    const retry = await handle.triggerNow();
    expect(retry).toEqual({ success: true });
    await handle.stop();
  });

  test("prevents overlapping executions and drains in-flight job on stop()", async () => {
    let resolveRun: ((r: JobResult) => void) | undefined;
    const stopTask = vi.fn();
    const runJob = vi.fn(
      () =>
        new Promise<JobResult>((resolve) => {
          resolveRun = resolve;
        }),
    );
    const schedule = vi.fn(() => ({ stop: stopTask }));

    const handle = createReportScheduler(mockConfig, { schedule, runJob });

    const first = handle.triggerNow();
    const second = handle.triggerNow();
    expect(runJob).toHaveBeenCalledTimes(1);

    let stopResolved = false;
    const stopPromise = handle.stop().then(() => {
      stopResolved = true;
    });
    expect(stopTask).toHaveBeenCalledTimes(1);
    expect(stopResolved).toBe(false);

    resolveRun?.({ success: true });
    await first;
    await second;
    await stopPromise;
    expect(stopResolved).toBe(true);
  });
});

describe("main", () => {
  const originalEnv = process.env;
  const validEnv = {
    SMTP_USER: "sender@example.com",
    SMTP_PASS: "REDACTED",
    EMAIL_TO: "recipient@example.com",
    SSH_HOST: "192.0.2.1",
    SSH_USER: "ubuntu",
    SSH_KEY_PATH: "/path/to/key.pem",
    DASHBOARD_MOISTURE_URL: "http://127.0.0.1:8080/moisture.html",
    DASHBOARD_WATER_LEVEL_URL: "http://127.0.0.1:8080/water.html",
    PM2_LOG_PATH: "~/.pm2/logs/app-out.log",
    LOG_LEVEL: "   INFO   ",
  };

  let exitSpy: MockInstance<[code?: string | number | null | undefined], never>;

  beforeEach(() => {
    process.env = { ...originalEnv };
    delete process.env.RUN_IMMEDIATELY;
    exitSpy = vi
      .spyOn(process, "exit")
      .mockImplementation((() => undefined) as never);
  });

  afterEach(() => {
    process.env = originalEnv;
    exitSpy.mockRestore();
  });

  test("exits with code 1 when required configuration is missing", async () => {
    delete process.env.SMTP_PASS;
    await main({
      schedule: vi.fn(() => ({ stop: vi.fn() })),
      runJob: vi.fn(),
    });
    expect(exitSpy).toHaveBeenCalledWith(1);
  });

  test("normalizes LOG_LEVEL, stops scheduler, and exits 1 when RUN_IMMEDIATELY fails", async () => {
    Object.assign(process.env, validEnv, { RUN_IMMEDIATELY: "true" });
    const stopTask = vi.fn();
    const runJob = vi.fn().mockResolvedValue({
      success: false,
      failedStage: "log-fetch",
      error: "boom",
    } as JobResult);

    await main({
      schedule: vi.fn(() => ({ stop: stopTask })),
      runJob,
    });

    expect(runJob).toHaveBeenCalledTimes(1);
    expect(stopTask).toHaveBeenCalledTimes(1);
    expect(exitSpy).toHaveBeenCalledWith(1);
  });

  test("drains cleanly and removes signal listeners on RUN_IMMEDIATELY success + SIGTERM", async () => {
    Object.assign(process.env, validEnv, { RUN_IMMEDIATELY: "true" });
    const stopTask = vi.fn();
    const runJob = vi.fn().mockResolvedValue({ success: true } as JobResult);
    const beforeSigint = process.listenerCount("SIGINT");
    const beforeSigterm = process.listenerCount("SIGTERM");

    await main({
      schedule: vi.fn(() => ({ stop: stopTask })),
      runJob,
    });

    expect(runJob).toHaveBeenCalledTimes(1);
    expect(exitSpy).not.toHaveBeenCalled();

    process.emit("SIGTERM", "SIGTERM");
    await new Promise((resolve) => setTimeout(resolve, 10));

    expect(stopTask).toHaveBeenCalledTimes(1);
    expect(exitSpy).toHaveBeenCalledWith(0);
    expect(process.listenerCount("SIGINT")).toBe(beforeSigint);
    expect(process.listenerCount("SIGTERM")).toBe(beforeSigterm);
  });
});
