import { describe, expect, test } from "vitest";
import {
  assertValidTimezone,
  bangkokNow,
  captureReportWindow,
  formatBangkokTime,
  formatForEmailSubject,
  formatForLogTimestamp,
  twentyFourHoursAgo,
} from "./time";

describe("assertValidTimezone", () => {
  test("accepts valid IANA timezones", () => {
    expect(assertValidTimezone("Asia/Bangkok")).toBe("Asia/Bangkok");
    expect(assertValidTimezone("UTC")).toBe("UTC");
    expect(assertValidTimezone("America/New_York")).toBe("America/New_York");
  });

  test("throws RangeError for empty or invalid timezones", () => {
    expect(() => assertValidTimezone("")).toThrow(RangeError);
    expect(() => assertValidTimezone("   ")).toThrow(RangeError);
    expect(() => assertValidTimezone("Mars/Olympus")).toThrow(RangeError);
  });
});

describe("bangkokNow", () => {
  test("returns the true current UTC instant without shifting by +7h", () => {
    const before = Date.now();
    const result = bangkokNow("Asia/Bangkok");
    const after = Date.now();

    expect(result).toBeInstanceOf(Date);
    expect(result.getTime()).toBeGreaterThanOrEqual(before);
    expect(result.getTime()).toBeLessThanOrEqual(after);
  });

  test("rejects an invalid timezone", () => {
    expect(() => bangkokNow("Invalid/Timezone")).toThrow(RangeError);
  });
});

describe("twentyFourHoursAgo", () => {
  test("returns an instant exactly 24 hours before input", () => {
    const now = new Date("2024-01-15T13:00:00Z");
    const result = twentyFourHoursAgo(now, "Asia/Bangkok");

    expect(result.toISOString()).toBe("2024-01-14T13:00:00.000Z");
    expect(now.getTime() - result.getTime()).toBe(24 * 60 * 60 * 1000);
  });
});

describe("captureReportWindow", () => {
  test("captures a frozen [now-24h, now] aware interval for the timezone", () => {
    const frozenNow = new Date("2024-01-15T06:00:00Z");
    const window = captureReportWindow(frozenNow, "Asia/Bangkok");

    expect(window.start.toISOString()).toBe("2024-01-14T06:00:00.000Z");
    expect(window.end.toISOString()).toBe("2024-01-15T06:00:00.000Z");
    expect(window.timezone).toBe("Asia/Bangkok");
  });

  test("returns a defensive copy of the provided Date", () => {
    const input = new Date("2024-01-15T06:00:00Z");
    const window = captureReportWindow(input, "Asia/Bangkok");
    input.setUTCFullYear(2099);

    expect(window.end.toISOString()).toBe("2024-01-15T06:00:00.000Z");
  });
});

describe("formatBangkokTime", () => {
  test("formats UTC instant into exact Asia/Bangkok local time", () => {
    const date = new Date("2024-01-15T06:30:00Z");
    expect(formatBangkokTime(date)).toBe("2024-01-15 13:30:00");
  });

  test("formats Bangkok midnight boundary correctly", () => {
    const justAfterBangkokMidnight = new Date("2024-01-14T17:30:00Z");
    const justBeforeBangkokMidnight = new Date("2024-01-14T16:59:59Z");

    expect(formatBangkokTime(justAfterBangkokMidnight)).toBe(
      "2024-01-15 00:30:00",
    );
    expect(formatBangkokTime(justBeforeBangkokMidnight)).toBe(
      "2024-01-14 23:59:59",
    );
  });

  test("formats date with custom format and non-Bangkok timezone", () => {
    const date = new Date("2024-01-15T06:30:00Z");
    expect(formatBangkokTime(date, "dd/MM/yyyy", "Asia/Bangkok")).toBe(
      "15/01/2024",
    );
    expect(
      formatBangkokTime(date, "yyyy-MM-dd HH:mm:ss", "America/New_York"),
    ).toBe("2024-01-15 01:30:00");
  });
});

describe("formatForEmailSubject", () => {
  test("returns exact Bangkok calendar date across UTC midnight without +14h rollover", () => {
    expect(formatForEmailSubject(new Date("2024-01-15T13:00:00Z"))).toBe(
      "2024-01-15",
    );
    expect(formatForEmailSubject(new Date("2024-01-14T17:30:00Z"))).toBe(
      "2024-01-15",
    );
    expect(formatForEmailSubject(new Date("2024-01-14T16:59:59Z"))).toBe(
      "2024-01-14",
    );
  });
});

describe("formatForLogTimestamp", () => {
  test("formats instant with deterministic ISO numeric offset", () => {
    expect(
      formatForLogTimestamp(new Date("2024-01-15T13:00:00Z"), "Asia/Bangkok"),
    ).toBe("2024-01-15 20:00:00 +07:00");
    expect(formatForLogTimestamp(new Date("2024-01-15T13:00:00Z"), "UTC")).toBe(
      "2024-01-15 13:00:00 Z",
    );
  });

  test("round-trips bangkokNow through formatForLogTimestamp with zero +7h double shift", () => {
    const before = new Date();
    const now = bangkokNow("Asia/Bangkok");
    const formatted = formatForLogTimestamp(now, "Asia/Bangkok");
    const parsed = new Date(formatted.replace(" ", "T").replace(" +", "+"));

    expect(Math.abs(parsed.getTime() - before.getTime())).toBeLessThan(5_000);
  });
});
