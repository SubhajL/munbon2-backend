import { describe, expect, test, vi, beforeEach } from "vitest";
import { runDailyJob } from "./runner";
import type * as EmailModule from "./email";
import type { Config, LogWindowReport } from "./types";

const mockWindow = {
  start: new Date("2024-01-14T06:00:00Z"),
  end: new Date("2024-01-15T06:00:00Z"),
  timezone: "Asia/Bangkok",
};

const mockLogReport: LogWindowReport = {
  coverage: "complete",
  window: mockWindow,
  content: "2024-01-15 10:00:00 +07:00: Log line 1\n",
  bytesFetched: 42,
  byteTruncated: false,
  matchedRecordCount: 1,
  excludedOldCount: 1,
  excludedFutureCount: 0,
  ambiguousLineCount: 0,
  reason: "Complete 24-hour window verified",
};

const mockCleanup = vi.fn();
const mockCaptureScreenshots = vi
  .fn()
  .mockResolvedValue(["/tmp/screenshot-0.png", "/tmp/screenshot-1.png"]);
const mockFetchPm2Logs = vi.fn().mockResolvedValue(mockLogReport);
const mockSendEmail = vi.fn().mockResolvedValue(undefined);
const mockCreateTempWorkspace = vi.fn().mockReturnValue({
  dir: "/tmp/test-workspace",
  screenshotDir: "/tmp/test-workspace/screenshots",
  cleanup: mockCleanup,
});

vi.mock("./screenshot", () => ({
  captureScreenshots: (...args: unknown[]) => mockCaptureScreenshots(...args),
}));

vi.mock("./log-fetcher", () => ({
  fetchPm2Logs: (...args: unknown[]) => mockFetchPm2Logs(...args),
}));

vi.mock("./email", async () => {
  const actual = await vi.importActual<typeof EmailModule>("./email");
  return {
    ...actual,
    sendEmail: (...args: unknown[]) => mockSendEmail(...args),
  };
});

vi.mock("./utils/temp", () => ({
  createTempWorkspace: (...args: unknown[]) => mockCreateTempWorkspace(...args),
}));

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

describe("runDailyJob", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockCaptureScreenshots.mockResolvedValue([
      "/tmp/screenshot-0.png",
      "/tmp/screenshot-1.png",
    ]);
    mockFetchPm2Logs.mockResolvedValue(mockLogReport);
    mockSendEmail.mockResolvedValue(undefined);
    mockCreateTempWorkspace.mockReturnValue({
      dir: "/tmp/test-workspace",
      screenshotDir: "/tmp/test-workspace/screenshots",
      cleanup: mockCleanup,
    });
  });

  test("passes a single frozen window to fetchPm2Logs and sendEmail and returns success result", async () => {
    const result = await runDailyJob(mockConfig, { now: mockWindow.end });

    expect(mockCaptureScreenshots).toHaveBeenCalledWith(
      [mockConfig.dashboards.moistureUrl, mockConfig.dashboards.waterLevelUrl],
      "/tmp/test-workspace/screenshots",
      expect.any(Object),
    );
    expect(mockFetchPm2Logs).toHaveBeenCalledWith(
      mockConfig,
      expect.objectContaining({ window: mockWindow }),
    );
    expect(mockSendEmail).toHaveBeenCalledWith(
      mockConfig,
      expect.arrayContaining([
        expect.objectContaining({ filename: "moisture-dashboard.png" }),
        expect.objectContaining({ filename: "water-level-dashboard.png" }),
        expect.objectContaining({
          filename: "pm2-logs.txt",
          content: mockLogReport.content,
        }),
      ]),
      expect.objectContaining({ window: mockWindow, logReport: mockLogReport }),
    );
    expect(mockCleanup).toHaveBeenCalledTimes(1);
    expect(result).toEqual({
      success: true,
      window: mockWindow,
      logReport: mockLogReport,
      screenshotPaths: ["/tmp/screenshot-0.png", "/tmp/screenshot-1.png"],
      logContent: mockLogReport.content,
    });
  });

  test("reports failedStage=screenshot and cleans up temp workspace", async () => {
    mockCaptureScreenshots.mockRejectedValueOnce(new Error("Browser error"));

    const result = await runDailyJob(mockConfig, { now: mockWindow.end });

    expect(mockCleanup).toHaveBeenCalledTimes(1);
    expect(result).toMatchObject({
      success: false,
      failedStage: "screenshot",
      error: "Browser error",
      window: mockWindow,
    });
  });

  test("reports failedStage=log-fetch and cleans up temp workspace", async () => {
    mockFetchPm2Logs.mockRejectedValueOnce(new Error("SSH failed"));

    const result = await runDailyJob(mockConfig, { now: mockWindow.end });

    expect(mockCleanup).toHaveBeenCalledTimes(1);
    expect(result).toMatchObject({
      success: false,
      failedStage: "log-fetch",
      error: "SSH failed",
      window: mockWindow,
    });
  });

  test("reports failedStage=email and cleans up temp workspace", async () => {
    mockSendEmail.mockRejectedValueOnce(new Error("SMTP error"));

    const result = await runDailyJob(mockConfig, { now: mockWindow.end });

    expect(mockCleanup).toHaveBeenCalledTimes(1);
    expect(result).toMatchObject({
      success: false,
      failedStage: "email",
      error: "SMTP error",
      window: mockWindow,
    });
  });

  test("returns failedStage=screenshot when createTempWorkspace throws", async () => {
    mockCreateTempWorkspace.mockImplementationOnce(() => {
      throw new Error("ENOSPC: no space left on device");
    });

    const result = await runDailyJob(mockConfig, { now: mockWindow.end });

    expect(mockCleanup).not.toHaveBeenCalled();
    expect(result).toMatchObject({
      success: false,
      failedStage: "screenshot",
      error: "ENOSPC: no space left on device",
      window: mockWindow,
    });
  });

  test("prefixes pm2-logs.txt with truthful banner when log report is truncated", async () => {
    mockFetchPm2Logs.mockResolvedValueOnce({
      ...mockLogReport,
      coverage: "truncated",
      byteTruncated: true,
      reason: "Byte limit reached",
    });

    await runDailyJob(mockConfig, { now: mockWindow.end });

    const attachments = mockSendEmail.mock.calls[0]?.[1] as Array<{
      filename: string;
      content?: string;
    }>;
    const logAttachment = attachments.find(
      (a) => a.filename === "pm2-logs.txt",
    );
    expect(logAttachment?.content).toContain("TRUNCATED");
  });
});
