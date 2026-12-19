import { loadConfig } from "./config";
import { runDailyJob } from "./runner";
import { DAILY_CRON_SCHEDULE, createReportScheduler, main } from "./scheduler";

export {
  DAILY_CRON_SCHEDULE,
  createReportScheduler,
  loadConfig,
  main,
  runDailyJob,
};

if (require.main === module) {
  void main();
}
