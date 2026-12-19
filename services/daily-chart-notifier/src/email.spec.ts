import { describe, expect, test, vi, beforeEach } from "vitest";
import { buildEmailHtml, renderReport, sendEmail } from "./email";
import type { Attachment, Config, LogWindowReport } from "./types";

let mockSendMail: ReturnType<typeof vi.fn>;
let mockCreateTransport: ReturnType<typeof vi.fn>;

vi.mock("nodemailer", () => {
  const sendMail = vi.fn().mockResolvedValue({ messageId: "test-123" });
  const createTransport = vi.fn(() => ({ sendMail }));

  return {
    default: { createTransport },
    createTransport,
    __getMocks: () => ({ sendMail, createTransport }),
  };
});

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

const sampleWindow = {
  start: new Date("2024-01-14T06:00:00Z"),
  end: new Date("2024-01-15T06:00:00Z"),
  timezone: "Asia/Bangkok",
};

const completeLogReport: LogWindowReport = {
  coverage: "complete",
  window: sampleWindow,
  content: "2024-01-15 10:00:00 +07:00: healthy\n",
  bytesFetched: 120,
  byteTruncated: false,
  matchedRecordCount: 1,
  excludedOldCount: 1,
  excludedFutureCount: 0,
  ambiguousLineCount: 0,
  reason: "Complete 24-hour window verified",
};

describe("buildEmailHtml", () => {
  test("includes exact Bangkok timestamp and timezone without +14h shift", () => {
    const html = buildEmailHtml(
      new Date("2024-01-15T13:00:00Z"),
      "Asia/Bangkok",
      completeLogReport,
    );

    expect(html).toContain("2024-01-15 20:00:00 +07:00");
    expect(html).toContain("Asia/Bangkok");
    expect(html).toContain("2024-01-14 13:00:00 +07:00");
    expect(html).toContain("2024-01-15 13:00:00 +07:00");
  });

  test("escapes HTML in dynamic log report reason", () => {
    const html = buildEmailHtml(
      new Date("2024-01-15T06:00:00Z"),
      "Asia/Bangkok",
      {
        ...completeLogReport,
        coverage: "truncated",
        reason: "<script>alert(1)</script>",
      },
    );

    expect(html).not.toContain("<script>");
    expect(html).toContain("&lt;script&gt;alert(1)&lt;/script&gt;");
  });
});

describe("renderReport", () => {
  test("renders exact Bangkok subject and complete status when coverage is complete", () => {
    const rendered = renderReport({
      window: sampleWindow,
      logReport: completeLogReport,
    });

    expect(rendered.subject).toBe("Munbon Daily Report - 2024-01-15");
    expect(rendered.html).toContain("Complete 24-hour PM2 log coverage");
    expect(rendered.logAttachmentContent).toBe(completeLogReport.content);
  });

  test("never claims complete 24-hour logs when truncated or unavailable", () => {
    const truncatedReport: LogWindowReport = {
      ...completeLogReport,
      coverage: "truncated",
      byteTruncated: true,
      reason: "Byte limit reached before pre-window anchor",
    };
    const renderedTruncated = renderReport({
      window: sampleWindow,
      logReport: truncatedReport,
    });
    expect(renderedTruncated.html).toContain("TRUNCATED");
    expect(renderedTruncated.html).not.toContain("Last 24 hours of");
    expect(renderedTruncated.logAttachmentContent).toContain("TRUNCATED");

    const unavailableReport: LogWindowReport = {
      ...completeLogReport,
      coverage: "unavailable",
      content: "",
      matchedRecordCount: 0,
      reason: "Log file contained only ambiguous timestamps",
    };
    const renderedUnavailable = renderReport({
      window: sampleWindow,
      logReport: unavailableReport,
    });
    expect(renderedUnavailable.html).toContain("UNAVAILABLE");
    expect(renderedUnavailable.html).not.toContain("Last 24 hours of");
    expect(renderedUnavailable.logAttachmentContent).toContain("UNAVAILABLE");
  });
});

describe("sendEmail", () => {
  beforeEach(async () => {
    vi.clearAllMocks();
    const nodemailer = await import("nodemailer");
    const mocks = (
      nodemailer as unknown as {
        __getMocks: () => {
          sendMail: ReturnType<typeof vi.fn>;
          createTransport: ReturnType<typeof vi.fn>;
        };
      }
    ).__getMocks();
    mockSendMail = mocks.sendMail;
    mockCreateTransport = mocks.createTransport;
  });

  test("creates transporter with SMTP settings", async () => {
    await sendEmail(mockConfig, [], {
      window: sampleWindow,
      logReport: completeLogReport,
    });

    expect(mockCreateTransport).toHaveBeenCalledWith({
      host: "smtp.gmail.com",
      port: 587,
      secure: false,
      auth: {
        user: "sender@example.com",
        pass: "REDACTED",
      },
    });
  });

  test("uses exact Bangkok date from frozen window in subject", async () => {
    await sendEmail(mockConfig, [], {
      window: {
        start: new Date("2024-01-13T17:30:00Z"),
        end: new Date("2024-01-14T17:30:00Z"), // 2024-01-15 00:30:00 +07:00
        timezone: "Asia/Bangkok",
      },
      logReport: completeLogReport,
    });

    expect(mockSendMail).toHaveBeenCalledWith(
      expect.objectContaining({
        subject: "Munbon Daily Report - 2024-01-15",
      }),
    );
  });

  test("preserves empty string attachment content instead of dropping it", async () => {
    const attachments: Attachment[] = [
      { filename: "pm2-logs.txt", content: "" },
    ];

    await sendEmail(mockConfig, attachments, {
      window: sampleWindow,
      logReport: completeLogReport,
    });

    expect(mockSendMail).toHaveBeenCalledWith(
      expect.objectContaining({
        attachments: [{ filename: "pm2-logs.txt", content: "" }],
      }),
    );
  });

  test("throws on SMTP failure", async () => {
    mockSendMail.mockRejectedValueOnce(new Error("SMTP connection failed"));

    await expect(sendEmail(mockConfig, [])).rejects.toThrow(
      "SMTP connection failed",
    );
  });
});
