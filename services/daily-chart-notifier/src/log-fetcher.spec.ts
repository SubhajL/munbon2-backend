import { describe, expect, test, vi, beforeEach } from "vitest";
import { EventEmitter } from "events";
import * as fs from "fs";
import type * as FsModule from "fs";
import {
  DEFAULT_MAX_LOG_BYTES,
  LogFetchError,
  buildLogCommand,
  fetchPm2Logs,
  sanitizeLogPath,
  validateByteLimit,
} from "./log-fetcher";
import type { Config } from "./types";

type ExecCallback = (err: Error | null, stream: MockStreamHandle) => void;

type MockConnHandle = EventEmitter & {
  exec: ReturnType<typeof vi.fn<[string, ExecCallback], void>>;
  connect: ReturnType<typeof vi.fn<[], void>>;
  end: ReturnType<typeof vi.fn<[], void>>;
  destroy: ReturnType<typeof vi.fn<[], void>>;
};

let activeConn: MockConnHandle;
let execBehavior: (cmd: string, cb: ExecCallback) => void;

type MockStreamHandle = EventEmitter & {
  stderr: EventEmitter;
};

function createMockStream(
  payload: Buffer | string,
  exitCode: number | undefined,
  stderrText: string = "",
  signal?: string,
): MockStreamHandle {
  const stream = new EventEmitter() as MockStreamHandle;
  stream.stderr = new EventEmitter();
  setTimeout(() => {
    if (payload.length > 0) {
      stream.emit(
        "data",
        Buffer.isBuffer(payload) ? payload : Buffer.from(payload),
      );
    }
    if (stderrText.length > 0) {
      stream.stderr.emit("data", Buffer.from(stderrText));
    }
    if (exitCode !== undefined || signal !== undefined) {
      stream.emit("exit", exitCode, signal);
    }
    stream.emit("close", exitCode, signal);
  }, 5);
  return stream;
}

vi.mock("ssh2", () => {
  return {
    Client: vi.fn(() => activeConn),
  };
});

vi.mock("fs", async () => {
  const actual = await vi.importActual<typeof FsModule>("fs");
  return {
    ...actual,
    readFileSync: vi.fn().mockReturnValue("REDACTED"),
  };
});

const mockConfig: Config = {
  smtp: {
    host: "smtp.gmail.com",
    port: 587,
    user: "test@example.com",
    pass: "REDACTED",
    from: "Test <test@example.com>",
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

const fixedWindow = {
  start: new Date("2024-01-14T06:00:00Z"),
  end: new Date("2024-01-15T06:00:00Z"),
  timezone: "Asia/Bangkok",
};

function makeConn(): MockConnHandle {
  const conn = new EventEmitter() as MockConnHandle;
  conn.exec = vi.fn(
    (
      cmd: string,
      cb: (err: Error | null, stream: MockStreamHandle) => void,
    ) => {
      execBehavior(cmd, cb);
    },
  );
  conn.connect = vi.fn(() => {
    setTimeout(() => conn.emit("ready"), 5);
  });
  conn.end = vi.fn();
  conn.destroy = vi.fn();
  return conn;
}

describe("sanitizeLogPath", () => {
  test("throws LogFetchError for unsafe characters and option injection", () => {
    expect(() => sanitizeLogPath("/var/log/app.log;rm -rf /")).toThrow(
      LogFetchError,
    );
    expect(() => sanitizeLogPath("/var/log/app.log|cat /etc/passwd")).toThrow(
      LogFetchError,
    );
    expect(() => sanitizeLogPath("/var/log/`whoami`.log")).toThrow(
      LogFetchError,
    );
    expect(() => sanitizeLogPath("$(whoami)/logs/app.log")).toThrow(
      LogFetchError,
    );
    expect(() => sanitizeLogPath("-f")).toThrow(LogFetchError);
    expect(() => sanitizeLogPath("~root/.pm2/logs/app.log")).toThrow(
      LogFetchError,
    );
    expect(() => sanitizeLogPath("/var/log/~tmp/app.log")).toThrow(
      LogFetchError,
    );
  });

  test("throws LogFetchError for empty path and path traversal", () => {
    expect(() => sanitizeLogPath("")).toThrow("cannot be empty");
    expect(() => sanitizeLogPath("   ")).toThrow("cannot be empty");
    expect(() => sanitizeLogPath("../../../etc/passwd")).toThrow(
      "path traversal",
    );
  });

  test("allows valid absolute, home-relative, and safe relative Unix paths", () => {
    const validPaths = [
      "~/.pm2/logs/app-out.log",
      "/var/log/app.log",
      "/home/ubuntu/logs/sensor_data.log",
      "logs/app-2024-01-15.log",
    ];

    for (const logPath of validPaths) {
      expect(sanitizeLogPath(logPath)).toBe(logPath);
    }
  });
});

describe("validateByteLimit", () => {
  test("accepts integers within bounds and rejects invalid values", () => {
    expect(validateByteLimit(1)).toBe(1);
    expect(validateByteLimit(512)).toBe(512);
    expect(() => validateByteLimit(0)).toThrow(LogFetchError);
    expect(() => validateByteLimit(-10)).toThrow(LogFetchError);
    expect(() => validateByteLimit(12.5)).toThrow(LogFetchError);
    expect(() => validateByteLimit(Number.NaN)).toThrow(LogFetchError);
    expect(() => validateByteLimit(20 * 1024 * 1024 + 1)).toThrow(
      LogFetchError,
    );
  });
});

describe("buildLogCommand", () => {
  test("builds byte-bounded tail command with +1 truncation probe", () => {
    expect(buildLogCommand("~/.pm2/logs/app-out.log", 1024)).toBe(
      "tail -c 1025 ~/.pm2/logs/app-out.log",
    );
    expect(buildLogCommand("/var/log/app.log")).toBe(
      `tail -c ${DEFAULT_MAX_LOG_BYTES + 1} /var/log/app.log`,
    );
  });

  test("rejects invalid path or limit before building command", () => {
    expect(() => buildLogCommand("/var/log/a;b.log", 100)).toThrow(
      LogFetchError,
    );
    expect(() => buildLogCommand("/var/log/app.log", 0)).toThrow(LogFetchError);
  });
});

describe("fetchPm2Logs", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    activeConn = makeConn();
    execBehavior = (_cmd, cb) => {
      cb(
        null,
        createMockStream(
          [
            "2024-01-14 12:00:00 +07:00: Pre-window record",
            "2024-01-14 14:00:00 +07:00: Log line 1",
            "2024-01-15 10:00:00 +07:00: Log line 2",
          ].join("\n") + "\n",
          0,
        ),
      );
    };
  });

  test("validates path and byte limit BEFORE reading SSH key or connecting", async () => {
    const { Client } = await import("ssh2");

    await expect(
      fetchPm2Logs(
        { ...mockConfig, pm2LogPath: "/var/log/bad;cmd.log" },
        { window: fixedWindow },
      ),
    ).rejects.toThrow(LogFetchError);
    expect(fs.readFileSync).not.toHaveBeenCalled();
    expect(Client).not.toHaveBeenCalled();

    await expect(
      fetchPm2Logs(mockConfig, { maxBytes: 0, window: fixedWindow }),
    ).rejects.toThrow(LogFetchError);
    expect(fs.readFileSync).not.toHaveBeenCalled();
    expect(Client).not.toHaveBeenCalled();
  });

  test("connects to SSH, runs tail -c command, and returns complete LogWindowReport", async () => {
    const report = await fetchPm2Logs(mockConfig, {
      window: fixedWindow,
      maxBytes: 4096,
    });

    expect(activeConn.connect).toHaveBeenCalledWith(
      expect.objectContaining({
        host: mockConfig.ssh.host,
        port: mockConfig.ssh.port,
        username: mockConfig.ssh.user,
      }),
    );
    expect(activeConn.exec).toHaveBeenCalledWith(
      "tail -c 4097 ~/.pm2/logs/app-out.log",
      expect.any(Function),
    );
    expect(report.coverage).toBe("complete");
    expect(report.content).toContain("Log line 1");
    expect(report.content).toContain("Log line 2");
    expect(report.content).not.toContain("Pre-window record");
    expect(activeConn.end).toHaveBeenCalled();
  });

  test("retains newest trailing bytes when a live growing file exceeds maxBytes + 1", async () => {
    const prefix = "x".repeat(400) + "\n";
    const oldLine = "2024-01-14 10:00:00 +07:00: old line before cut\n";
    const latestLine = "2024-01-15 12:59:00 +07:00: newest line kept\n";
    const payload = Buffer.from(prefix + oldLine + latestLine, "utf8");
    execBehavior = (_cmd, cb) => cb(null, createMockStream(payload, 0));

    const report = await fetchPm2Logs(mockConfig, {
      window: fixedWindow,
      maxBytes: 60,
    });

    expect(report.byteTruncated).toBe(true);
    expect(report.coverage).toBe("truncated");
    expect(report.content).toContain("newest line kept");
  });

  test("rejects with LogFetchError on non-zero exit code and includes stderr", async () => {
    const stderrMessage = "tail: cannot open '/var/log/nonexistent.log'";
    execBehavior = (_cmd, cb) =>
      cb(null, createMockStream("", 1, stderrMessage));

    await expect(
      fetchPm2Logs(mockConfig, { window: fixedWindow }),
    ).rejects.toMatchObject({
      name: "LogFetchError",
      exitCode: 1,
      message: expect.stringContaining(stderrMessage),
    });
  });

  test("formats signal-terminated streams cleanly without undefined exit code", async () => {
    execBehavior = (_cmd, cb) =>
      cb(null, createMockStream("", undefined, "", "SIGTERM"));

    await expect(
      fetchPm2Logs(mockConfig, { window: fixedWindow }),
    ).rejects.toThrow("terminated by signal SIGTERM");
  });

  test("rejects cleanly on stream error and early connection close", async () => {
    execBehavior = (_cmd, cb) => {
      const stream = new EventEmitter() as MockStreamHandle;
      stream.stderr = new EventEmitter();
      setTimeout(() => stream.emit("error", new Error("stream boom")), 5);
      cb(null, stream);
    };
    await expect(
      fetchPm2Logs(mockConfig, { window: fixedWindow }),
    ).rejects.toThrow("stream boom");
    expect(activeConn.destroy).toHaveBeenCalled();

    activeConn = makeConn();
    activeConn.connect = vi.fn(() => {
      setTimeout(() => activeConn.emit("close"), 5);
    });
    await expect(
      fetchPm2Logs(mockConfig, { window: fixedWindow }),
    ).rejects.toThrow("SSH connection closed before log fetch completed");
  });

  test("destroys connection and rejects with LogFetchError when hard byte ceiling is exceeded", async () => {
    const huge = Buffer.alloc(1024 * 1024 + 512, "a");
    execBehavior = (_cmd, cb) => cb(null, createMockStream(huge, 0));

    await expect(
      fetchPm2Logs(mockConfig, { window: fixedWindow, maxBytes: 128 }),
    ).rejects.toThrow("exceeded hard safety limit");
    expect(activeConn.destroy).toHaveBeenCalled();
  });

  test("bounds retained stderr output on non-zero exit code", async () => {
    const largeStderr = "E".repeat(64 * 1024);
    execBehavior = (_cmd, cb) => cb(null, createMockStream("", 1, largeStderr));

    await expect(
      fetchPm2Logs(mockConfig, { window: fixedWindow }),
    ).rejects.toSatisfy((err: unknown) => {
      if (!(err instanceof LogFetchError)) {
        return false;
      }
      return (
        err.exitCode === 1 &&
        err.message.includes("...[truncated]") &&
        err.message.length < 18 * 1024
      );
    });
  });

  test("returns unavailable report for empty log file", async () => {
    execBehavior = (_cmd, cb) => cb(null, createMockStream("", 0));

    const report = await fetchPm2Logs(mockConfig, { window: fixedWindow });

    expect(report.coverage).toBe("unavailable");
    expect(report.content).toBe("");
  });
});
