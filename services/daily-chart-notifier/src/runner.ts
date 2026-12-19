import type { Attachment, Config, JobResult, JobStage } from "./types";
import { captureScreenshots } from "./screenshot";
import { fetchPm2Logs } from "./log-fetcher";
import { renderReport, sendEmail } from "./email";
import { createTempWorkspace } from "./utils/temp";
import type { TempWorkspace } from "./utils/temp";
import { captureReportWindow } from "./utils/time";
import { logger } from "./utils/logger";

export type RunDailyJobOptions = {
  now?: Date;
  executablePath?: string;
  renderWaitMs?: number;
  maxLogBytes?: number;
};

export async function runDailyJob(
  config: Config,
  options: RunDailyJobOptions = {},
): Promise<JobResult> {
  const window = captureReportWindow(
    options.now ?? new Date(),
    config.timezone,
  );
  let workspace: TempWorkspace | undefined;
  let stage: JobStage = "screenshot";

  try {
    workspace = createTempWorkspace("munbon-daily-report");
    logger.info(
      {
        windowStart: window.start.toISOString(),
        windowEnd: window.end.toISOString(),
      },
      "Starting daily report job",
    );

    const urls = [
      config.dashboards.moistureUrl,
      config.dashboards.waterLevelUrl,
    ];
    logger.info({ urls }, "Capturing dashboard screenshots");
    const screenshotPaths = await captureScreenshots(
      urls,
      workspace.screenshotDir,
      {
        executablePath: options.executablePath,
        renderWaitMs: options.renderWaitMs,
      },
    );

    stage = "log-fetch";
    logger.info("Fetching PM2 logs from EC2");
    const logReport = await fetchPm2Logs(config, {
      window,
      maxBytes: options.maxLogBytes,
    });

    const rendered = renderReport({ window, logReport });

    const attachments: Attachment[] = [
      { filename: "moisture-dashboard.png", path: screenshotPaths[0] },
      { filename: "water-level-dashboard.png", path: screenshotPaths[1] },
      { filename: "pm2-logs.txt", content: rendered.logAttachmentContent },
    ];

    stage = "email";
    logger.info(
      { attachmentCount: attachments.length, coverage: logReport.coverage },
      "Sending daily report email",
    );
    await sendEmail(config, attachments, { window, logReport });

    logger.info("Daily report job completed successfully");

    return {
      success: true,
      window,
      logReport,
      screenshotPaths,
      logContent: logReport.content,
    };
  } catch (error) {
    const errorMessage = error instanceof Error ? error.message : String(error);
    logger.error(
      { error: errorMessage, failedStage: stage },
      "Daily report job failed",
    );

    return {
      success: false,
      failedStage: stage,
      error: errorMessage,
      window,
    };
  } finally {
    if (workspace) {
      workspace.cleanup();
      logger.info("Cleaned up temp workspace");
    }
  }
}
