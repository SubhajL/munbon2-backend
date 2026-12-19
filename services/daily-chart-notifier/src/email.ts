import nodemailer from "nodemailer";
import type {
  Attachment,
  Config,
  LogWindowReport,
  ReportWindow,
} from "./types";
import { formatLogAttachmentBanner } from "./log-window";
import { logger } from "./utils/logger";
import {
  captureReportWindow,
  formatForEmailSubject,
  formatForLogTimestamp,
} from "./utils/time";

export type RenderReportInput = {
  window: ReportWindow;
  logReport?: LogWindowReport;
};

export type RenderedReport = {
  subject: string;
  html: string;
  logAttachmentContent: string;
};

export type SendEmailOptions = {
  window?: ReportWindow;
  logReport?: LogWindowReport;
};

function escapeHtml(value: string): string {
  return value
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function buildLogListItem(logReport?: LogWindowReport): string {
  if (!logReport) {
    return "<li><strong>PM2 Logs</strong> - Coverage status unavailable (no log report supplied)</li>";
  }
  if (logReport.coverage === "complete") {
    return `<li><strong>PM2 Logs</strong> - Complete 24-hour PM2 log coverage (${logReport.matchedRecordCount} record(s))</li>`;
  }
  return `<li><strong>PM2 Logs</strong> - <strong>${escapeHtml(logReport.coverage.toUpperCase())}</strong> (${escapeHtml(logReport.reason)})</li>`;
}

export function buildEmailHtml(
  date: Date,
  timezone: string,
  logReport?: LogWindowReport,
): string {
  const formattedDate = escapeHtml(formatForLogTimestamp(date, timezone));
  const safeTimezone = escapeHtml(timezone);
  const windowHtml = logReport
    ? `<p>Report window: <strong>${escapeHtml(formatForLogTimestamp(logReport.window.start, timezone))}</strong> to <strong>${escapeHtml(formatForLogTimestamp(logReport.window.end, timezone))}</strong></p>`
    : "";
  const coverageHtml = logReport
    ? `<p>PM2 log coverage: <strong>${escapeHtml(logReport.coverage.toUpperCase())}</strong> &mdash; ${escapeHtml(logReport.reason)}</p>`
    : "";

  return `
<!DOCTYPE html>
<html>
<head>
  <style>
    body { font-family: Arial, sans-serif; line-height: 1.6; color: #333; }
    .header { background-color: #2563eb; color: white; padding: 20px; }
    .content { padding: 20px; }
    .footer { background-color: #f3f4f6; padding: 15px; font-size: 12px; color: #666; }
    h1 { margin: 0; font-size: 24px; }
    ul { margin: 10px 0; padding-left: 20px; }
  </style>
</head>
<body>
  <div class="header">
    <h1>Munbon Daily Report</h1>
  </div>
  <div class="content">
    <p>Report generated: <strong>${formattedDate}</strong></p>
    <p>Timezone: ${safeTimezone}</p>
    ${windowHtml}
    ${coverageHtml}

    <h3>Attachments:</h3>
    <ul>
      <li><strong>Moisture Dashboard</strong> - Screenshot of moisture sensor monitoring</li>
      <li><strong>Water Level Dashboard</strong> - Screenshot of water level monitoring</li>
      ${buildLogListItem(logReport)}
    </ul>

    <p>This is an automated daily report from the Munbon Irrigation System.</p>
  </div>
  <div class="footer">
    <p>Munbon Irrigation Control System - Automated Report</p>
  </div>
</body>
</html>
`.trim();
}

export function renderReport(input: RenderReportInput): RenderedReport {
  const { window, logReport } = input;
  const subject = `Munbon Daily Report - ${formatForEmailSubject(window.end, window.timezone)}`;
  const html = buildEmailHtml(window.end, window.timezone, logReport);
  const banner = logReport ? formatLogAttachmentBanner(logReport) : "";
  const logAttachmentContent = logReport ? `${banner}${logReport.content}` : "";

  return {
    subject,
    html,
    logAttachmentContent,
  };
}

export async function sendEmail(
  config: Config,
  attachments: Attachment[],
  options: SendEmailOptions = {},
): Promise<void> {
  const transporter = nodemailer.createTransport({
    host: config.smtp.host,
    port: config.smtp.port,
    secure: config.smtp.port === 465,
    auth: {
      user: config.smtp.user,
      pass: config.smtp.pass,
    },
  });

  const window =
    options.window ?? captureReportWindow(new Date(), config.timezone);
  const { subject, html } = renderReport({
    window,
    logReport: options.logReport,
  });

  const mailOptions = {
    from: config.smtp.from,
    to: config.email.to,
    subject,
    html,
    attachments: attachments.map((att) => ({
      filename: att.filename,
      ...(att.path !== undefined ? { path: att.path } : {}),
      ...(att.content !== undefined ? { content: att.content } : {}),
    })),
  };

  logger.info({ to: config.email.to, subject }, "Sending email");

  const result = await transporter.sendMail(mailOptions);

  logger.info({ messageId: result.messageId }, "Email sent successfully");
}
