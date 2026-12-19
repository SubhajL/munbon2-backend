import type { LogWindowReport, ReportWindow } from "./types";
import { formatForLogTimestamp } from "./utils/time";

export type ParsedTimestampResult =
  | { kind: "valid"; timestamp: Date }
  | { kind: "ambiguous" }
  | { kind: "none" };

export type ParsePm2LogWindowOptions = {
  windowStart: Date;
  windowEnd: Date;
  timezone: string;
  byteLimit: number;
  byteTruncated: boolean;
  bytesFetched?: number;
};

const EXPLICIT_OFFSET_LINE_PATTERN =
  /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,3}))?\s?(Z|([+-])(\d{2}):?(\d{2}))(?=$|[\s:|])/;

const NAIVE_TIMESTAMP_PREFIX_PATTERN =
  /^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}/;

const MAX_OFFSET_MINUTES = 14 * 60;

function isValidLocalCalendarParts(
  year: number,
  month: number,
  day: number,
  hour: number,
  minute: number,
  second: number,
): boolean {
  if (
    month < 1 ||
    month > 12 ||
    day < 1 ||
    day > 31 ||
    hour < 0 ||
    hour > 23 ||
    minute < 0 ||
    minute > 59 ||
    second < 0 ||
    second > 59
  ) {
    return false;
  }
  const probe = new Date(Date.UTC(year, month - 1, day, hour, minute, second));
  return (
    probe.getUTCFullYear() === year &&
    probe.getUTCMonth() === month - 1 &&
    probe.getUTCDate() === day &&
    probe.getUTCHours() === hour &&
    probe.getUTCMinutes() === minute &&
    probe.getUTCSeconds() === second
  );
}

export function parsePm2LogTimestamp(line: string): ParsedTimestampResult {
  const explicitMatch = EXPLICIT_OFFSET_LINE_PATTERN.exec(line);
  if (explicitMatch) {
    const year = Number.parseInt(explicitMatch[1], 10);
    const month = Number.parseInt(explicitMatch[2], 10);
    const day = Number.parseInt(explicitMatch[3], 10);
    const hour = Number.parseInt(explicitMatch[4], 10);
    const minute = Number.parseInt(explicitMatch[5], 10);
    const second = Number.parseInt(explicitMatch[6], 10);
    const msRaw = explicitMatch[7] ?? "0";
    const ms = Number.parseInt(msRaw.padEnd(3, "0"), 10);

    if (!isValidLocalCalendarParts(year, month, day, hour, minute, second)) {
      return { kind: "ambiguous" };
    }

    let offsetMinutes = 0;
    if (explicitMatch[8] !== "Z") {
      const sign = explicitMatch[9] === "+" ? 1 : -1;
      const offsetHours = Number.parseInt(explicitMatch[10], 10);
      const offsetMins = Number.parseInt(explicitMatch[11], 10);
      if (offsetMins > 59) {
        return { kind: "ambiguous" };
      }
      const totalAbs = offsetHours * 60 + offsetMins;
      if (totalAbs > MAX_OFFSET_MINUTES) {
        return { kind: "ambiguous" };
      }
      offsetMinutes = sign * totalAbs;
    }

    const utcMs =
      Date.UTC(year, month - 1, day, hour, minute, second, ms) -
      offsetMinutes * 60_000;
    return { kind: "valid", timestamp: new Date(utcMs) };
  }

  if (NAIVE_TIMESTAMP_PREFIX_PATTERN.test(line)) {
    return { kind: "ambiguous" };
  }

  return { kind: "none" };
}

export function parsePm2LogWindow(
  rawInput: Buffer | string,
  options: ParsePm2LogWindowOptions,
): LogWindowReport {
  const { windowStart, windowEnd, timezone, byteTruncated } = options;
  const startMs = windowStart.getTime();
  const endMs = windowEnd.getTime();
  if (Number.isNaN(startMs) || Number.isNaN(endMs) || startMs > endMs) {
    throw new RangeError(
      "Log window bounds must be valid Dates with windowStart <= windowEnd",
    );
  }
  const window: ReportWindow = {
    start: new Date(startMs),
    end: new Date(endMs),
    timezone,
  };
  const rawBuffer = Buffer.isBuffer(rawInput)
    ? rawInput
    : Buffer.from(rawInput, "utf8");
  const bytesFetched = options.bytesFetched ?? rawBuffer.length;

  if (rawBuffer.length === 0) {
    return {
      coverage: byteTruncated ? "truncated" : "unavailable",
      window,
      content: "",
      bytesFetched,
      byteTruncated,
      matchedRecordCount: 0,
      excludedOldCount: 0,
      excludedFutureCount: 0,
      ambiguousLineCount: 0,
      reason: byteTruncated
        ? "Log tail was truncated before any complete line could be parsed"
        : "Log file was empty",
    };
  }

  let effectiveBuffer = rawBuffer;
  if (byteTruncated) {
    const firstNewline = rawBuffer.indexOf(0x0a);
    if (firstNewline === -1) {
      return {
        coverage: "truncated",
        window,
        content: "",
        bytesFetched,
        byteTruncated: true,
        matchedRecordCount: 0,
        excludedOldCount: 0,
        excludedFutureCount: 0,
        ambiguousLineCount: 0,
        reason: "Truncated log chunk contained no complete line boundary",
      };
    }
    effectiveBuffer = rawBuffer.subarray(firstNewline + 1);
  }

  const text = effectiveBuffer.toString("utf8");
  const lines = text.split(/\r?\n/);
  if (lines.length > 0 && lines[lines.length - 1] === "") {
    lines.pop();
  }

  let firstValidMs: number | null = null;
  let validRecordCount = 0;
  let matchedRecordCount = 0;
  let excludedOldCount = 0;
  let excludedFutureCount = 0;
  let ambiguousLineCount = 0;
  let activeInWindow: boolean | null = null;
  const outputLines: string[] = [];

  for (const line of lines) {
    const parsed = parsePm2LogTimestamp(line);
    if (parsed.kind === "valid") {
      const tsMs = parsed.timestamp.getTime();
      validRecordCount += 1;
      if (firstValidMs === null) {
        firstValidMs = tsMs;
      }

      if (tsMs < startMs) {
        excludedOldCount += 1;
        activeInWindow = false;
      } else if (tsMs > endMs) {
        excludedFutureCount += 1;
        activeInWindow = false;
      } else {
        matchedRecordCount += 1;
        activeInWindow = true;
        outputLines.push(line);
      }
      continue;
    }

    if (parsed.kind === "ambiguous") {
      ambiguousLineCount += 1;
      activeInWindow = null;
      continue;
    }

    if (activeInWindow === true) {
      outputLines.push(line);
    }
  }

  let coverage: LogWindowReport["coverage"];
  let reason: string;

  if (validRecordCount === 0) {
    if (byteTruncated && ambiguousLineCount === 0) {
      coverage = "truncated";
      reason =
        "Truncated log tail contained no valid offset-qualified timestamps";
    } else {
      coverage = "unavailable";
      reason =
        ambiguousLineCount > 0
          ? `Found ${ambiguousLineCount} line(s) with ambiguous or naive timestamps and no valid offset-qualified records`
          : "No valid offset-qualified PM2 timestamps found in log output";
    }
  } else if (ambiguousLineCount > 0) {
    coverage = "truncated";
    reason = `Detected ${ambiguousLineCount} line(s) with ambiguous or naive timestamps alongside valid records`;
  } else if (firstValidMs !== null && firstValidMs < startMs) {
    coverage = "complete";
    reason =
      matchedRecordCount === 0
        ? "Complete 24-hour window verified; 0 matching log records fell inside the interval"
        : "Complete 24-hour window verified from pre-window anchor record";
  } else {
    coverage = "truncated";
    reason = byteTruncated
      ? "Byte limit reached before a pre-window anchor record could prove full 24-hour coverage"
      : "Earliest retained timestamp does not precede the 24-hour window start";
  }

  return {
    coverage,
    window,
    content: outputLines.join("\n"),
    bytesFetched,
    byteTruncated,
    matchedRecordCount,
    excludedOldCount,
    excludedFutureCount,
    ambiguousLineCount,
    reason,
  };
}

export function formatLogAttachmentBanner(report: LogWindowReport): string {
  const startLabel = formatForLogTimestamp(
    report.window.start,
    report.window.timezone,
  );
  const endLabel = formatForLogTimestamp(
    report.window.end,
    report.window.timezone,
  );

  if (report.coverage === "complete" && report.matchedRecordCount > 0) {
    return "";
  }

  const heading =
    report.coverage === "complete"
      ? "PM2 LOG COVERAGE: COMPLETE (0 matching log records in requested 24-hour window)"
      : `PM2 LOG COVERAGE: ${report.coverage.toUpperCase()} (NOT complete 24-hour coverage)`;

  return [
    `# ${heading}`,
    `# Window: ${startLabel} to ${endLabel} (${report.window.timezone})`,
    `# Reason: ${report.reason}`,
    `# Matched: ${report.matchedRecordCount}, Excluded old: ${report.excludedOldCount}, Excluded future: ${report.excludedFutureCount}, Ambiguous lines: ${report.ambiguousLineCount}, Bytes fetched: ${report.bytesFetched}, Byte truncated: ${report.byteTruncated}`,
    "",
  ].join("\n");
}
