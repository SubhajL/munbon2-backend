import { subHours } from "date-fns";
import { formatInTimeZone } from "date-fns-tz";
import type { ReportWindow } from "../types";

const DEFAULT_TIMEZONE = "Asia/Bangkok";

export function assertValidTimezone(timezone: string): string {
  if (!timezone || timezone.trim().length === 0) {
    throw new RangeError("Timezone must be a non-empty IANA timezone name");
  }
  const trimmed = timezone.trim();
  Intl.DateTimeFormat("en-US", { timeZone: trimmed });
  return trimmed;
}

export function bangkokNow(timezone: string = DEFAULT_TIMEZONE): Date {
  assertValidTimezone(timezone);
  return new Date();
}

export function twentyFourHoursAgo(
  now: Date,
  timezone: string = DEFAULT_TIMEZONE,
): Date {
  assertValidTimezone(timezone);
  return subHours(new Date(now.getTime()), 24);
}

export function captureReportWindow(
  now: Date = new Date(),
  timezone: string = DEFAULT_TIMEZONE,
): ReportWindow {
  const validTimezone = assertValidTimezone(timezone);
  const end = new Date(now.getTime());
  if (Number.isNaN(end.getTime())) {
    throw new RangeError("Report window timestamp is invalid");
  }
  const start = subHours(end, 24);
  return {
    start,
    end,
    timezone: validTimezone,
  };
}

export function formatBangkokTime(
  date: Date,
  formatStr: string = "yyyy-MM-dd HH:mm:ss",
  timezone: string = DEFAULT_TIMEZONE,
): string {
  const validTimezone = assertValidTimezone(timezone);
  return formatInTimeZone(date, validTimezone, formatStr);
}

export function formatForEmailSubject(
  date: Date,
  timezone: string = DEFAULT_TIMEZONE,
): string {
  const validTimezone = assertValidTimezone(timezone);
  return formatInTimeZone(date, validTimezone, "yyyy-MM-dd");
}

export function formatForLogTimestamp(
  date: Date,
  timezone: string = DEFAULT_TIMEZONE,
): string {
  const validTimezone = assertValidTimezone(timezone);
  return formatInTimeZone(date, validTimezone, "yyyy-MM-dd HH:mm:ss XXX");
}
