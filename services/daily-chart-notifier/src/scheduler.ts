import dotenv from "dotenv";
import cron from "node-cron";
import type { Config, JobResult } from "./types";
import { loadConfig } from "./config";
import { runDailyJob } from "./runner";
import { logger, normalizeLogLevel } from "./utils/logger";

export const DAILY_CRON_SCHEDULE = "0 13 * * *";

export type ScheduledTaskLike = {
  stop: () => void;
};

export type SchedulerDeps = {
  schedule?: (
    expression: string,
    task: () => void | Promise<void>,
    options?: { timezone?: string },
  ) => ScheduledTaskLike;
  runJob?: (config: Config) => Promise<JobResult>;
};

export type ReportSchedulerHandle = {
  triggerNow: () => Promise<JobResult | null>;
  stop: () => Promise<void>;
};

export function createReportScheduler(
  config: Config,
  deps: SchedulerDeps = {},
): ReportSchedulerHandle {
  const scheduleFn =
    deps.schedule ??
    ((expression, task, options) => cron.schedule(expression, task, options));
  const runJob = deps.runJob ?? runDailyJob;

  let activeRun: Promise<JobResult> | null = null;
  let stopped = false;

  const triggerNow = async (): Promise<JobResult | null> => {
    if (stopped) {
      return null;
    }
    if (activeRun) {
      logger.warn("Skipping overlapping daily report execution");
      return null;
    }

    const promise = runJob(config);
    activeRun = promise;
    try {
      const result = await promise;
      if (result.success) {
        logger.info("Daily report execution completed successfully");
      } else {
        logger.error(
          { error: result.error, failedStage: result.failedStage },
          "Daily report execution failed",
        );
      }
      return result;
    } catch (error) {
      const errorMessage =
        error instanceof Error ? error.message : String(error);
      logger.error(
        { error: errorMessage },
        "Unexpected daily report rejection",
      );
      return { success: false, error: errorMessage };
    } finally {
      activeRun = null;
    }
  };

  const task = scheduleFn(
    DAILY_CRON_SCHEDULE,
    async () => {
      try {
        logger.info("Scheduled job triggered");
        await triggerNow();
      } catch (error) {
        const errorMessage =
          error instanceof Error ? error.message : String(error);
        logger.error({ error: errorMessage }, "Scheduled callback failed");
      }
    },
    { timezone: config.timezone },
  );

  logger.info(
    { schedule: DAILY_CRON_SCHEDULE, timezone: config.timezone },
    "Daily report scheduler started",
  );

  const stop = async (): Promise<void> => {
    stopped = true;
    task.stop();
    if (activeRun) {
      await activeRun.catch(() => undefined);
    }
  };

  return { triggerNow, stop };
}

export async function main(deps: SchedulerDeps = {}): Promise<void> {
  try {
    dotenv.config();
    if (process.env.LOG_LEVEL !== undefined) {
      logger.level = normalizeLogLevel(process.env.LOG_LEVEL);
    }

    const config = loadConfig();
    logger.info({ timezone: config.timezone }, "Configuration loaded");

    const scheduler = createReportScheduler(config, deps);

    const removeSignalListeners = (): void => {
      process.off("SIGINT", handleSigint);
      process.off("SIGTERM", handleSigterm);
    };

    const handleSignal = (signal: NodeJS.Signals): void => {
      removeSignalListeners();
      logger.info({ signal }, "Shutting down daily report scheduler");
      void scheduler.stop().finally(() => {
        process.exit(0);
      });
    };

    const handleSigint = (): void => handleSignal("SIGINT");
    const handleSigterm = (): void => handleSignal("SIGTERM");

    process.once("SIGINT", handleSigint);
    process.once("SIGTERM", handleSigterm);

    if (process.env.RUN_IMMEDIATELY === "true") {
      logger.info("RUN_IMMEDIATELY enabled, executing job now");
      const result = await scheduler.triggerNow();
      if (!result || !result.success) {
        logger.error(
          { error: result?.error, failedStage: result?.failedStage },
          "Immediate job execution failed",
        );
        removeSignalListeners();
        await scheduler.stop();
        process.exit(1);
      }
    }
  } catch (error) {
    logger.error({ error }, "Failed to start scheduler");
    process.exit(1);
  }
}
