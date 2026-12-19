export type Config = {
  smtp: {
    host: string;
    port: number;
    user: string;
    pass: string;
    from: string;
  };
  email: {
    to: string;
  };
  ssh: {
    host: string;
    port: number;
    user: string;
    keyPath: string;
  };
  dashboards: {
    moistureUrl: string;
    waterLevelUrl: string;
  };
  pm2LogPath: string;
  timezone: string;
};

export type Attachment = {
  filename: string;
  path?: string;
  content?: string | Buffer;
};

export type LogCoverageStatus = "complete" | "truncated" | "unavailable";

export type ReportWindow = {
  start: Date;
  end: Date;
  timezone: string;
};

export type LogWindowReport = {
  coverage: LogCoverageStatus;
  window: ReportWindow;
  content: string;
  bytesFetched: number;
  byteTruncated: boolean;
  matchedRecordCount: number;
  excludedOldCount: number;
  excludedFutureCount: number;
  ambiguousLineCount: number;
  reason: string;
};

export type JobStage = "screenshot" | "log-fetch" | "email";

export type JobResult = {
  success: boolean;
  error?: string;
  failedStage?: JobStage;
  window?: ReportWindow;
  logReport?: LogWindowReport;
  screenshotPaths?: string[];
  logContent?: string;
};
