import { describe, expect, test } from "vitest";
import {
  formatLogAttachmentBanner,
  parsePm2LogTimestamp,
  parsePm2LogWindow,
} from "./log-window";

const windowStart = new Date("2024-01-14T06:00:00Z"); // 2024-01-14 13:00:00 +07:00
const windowEnd = new Date("2024-01-15T06:00:00Z"); // 2024-01-15 13:00:00 +07:00

describe("parsePm2LogTimestamp", () => {
  test("parses PM2 format with space and colon after offset", () => {
    const parsed = parsePm2LogTimestamp(
      "2024-01-15 13:00:00 +07:00: sensor reading saved",
    );
    expect(parsed).toEqual({
      kind: "valid",
      timestamp: new Date("2024-01-15T06:00:00.000Z"),
    });
  });

  test("parses ISO format with Z and compact offset without space", () => {
    expect(parsePm2LogTimestamp("2024-01-15T06:00:00.123Z: ok")).toEqual({
      kind: "valid",
      timestamp: new Date("2024-01-15T06:00:00.123Z"),
    });
    expect(parsePm2LogTimestamp("2024-01-15T13:00:00+0700 ok")).toEqual({
      kind: "valid",
      timestamp: new Date("2024-01-15T06:00:00.000Z"),
    });
  });

  test("allows valid Bangkok timestamps that cross UTC midnight on leap day", () => {
    const parsed = parsePm2LogTimestamp("2024-03-01 02:00:00 +07:00: leap ok");
    expect(parsed).toEqual({
      kind: "valid",
      timestamp: new Date("2024-02-29T19:00:00.000Z"),
    });
  });

  test("rejects impossible calendar dates without V8 rollover", () => {
    expect(
      parsePm2LogTimestamp("2024-02-31 13:00:00 +07:00: impossible"),
    ).toEqual({ kind: "ambiguous" });
    expect(
      parsePm2LogTimestamp("2024-13-01 13:00:00 +07:00: bad month"),
    ).toEqual({ kind: "ambiguous" });
  });

  test("rejects out-of-range offsets", () => {
    expect(parsePm2LogTimestamp("2024-01-15 13:00:00 +14:30: bad")).toEqual({
      kind: "ambiguous",
    });
    expect(parsePm2LogTimestamp("2024-01-15 13:00:00 +07:60: bad")).toEqual({
      kind: "ambiguous",
    });
    expect(parsePm2LogTimestamp("2024-01-15 13:00:00 -15:00: bad")).toEqual({
      kind: "ambiguous",
    });
  });

  test("classifies naive, abbreviation, microsecond, short-offset, lowercase-z, and comma-decimal timestamps as ambiguous", () => {
    expect(parsePm2LogTimestamp("2024-01-15 13:00:00: no offset")).toEqual({
      kind: "ambiguous",
    });
    expect(parsePm2LogTimestamp("2024-01-15 13:00:00 ICT: abbrev")).toEqual({
      kind: "ambiguous",
    });
    expect(parsePm2LogTimestamp("2024-01-15T14:00:00.123456Z: future")).toEqual(
      { kind: "ambiguous" },
    );
    expect(
      parsePm2LogTimestamp("2024-01-15T13:00:00+07: short offset"),
    ).toEqual({ kind: "ambiguous" });
    expect(parsePm2LogTimestamp("2024-01-15T13:00:00ICT: compact")).toEqual({
      kind: "ambiguous",
    });
    expect(parsePm2LogTimestamp("2024-01-15T06:00:00z: lower")).toEqual({
      kind: "ambiguous",
    });
    expect(parsePm2LogTimestamp("2024-01-15 13:00:00,123 INFO msg")).toEqual({
      kind: "ambiguous",
    });
  });

  test("classifies continuation lines as none", () => {
    expect(parsePm2LogTimestamp("    at handler (/app/src/a.ts:10:5)")).toEqual(
      { kind: "none" },
    );
    expect(parsePm2LogTimestamp("Error: boom")).toEqual({ kind: "none" });
  });
});

describe("parsePm2LogWindow", () => {
  const baseOptions = {
    windowStart,
    windowEnd,
    timezone: "Asia/Bangkok",
    byteLimit: 2_097_152,
    byteTruncated: false,
  };

  test("excludes records before windowStart and after windowEnd and marks complete when earlier record proves continuity", () => {
    const raw = [
      "2024-01-14 12:59:59 +07:00: before start",
      "  continuation of before start",
      "2024-01-14 13:00:00 +07:00: exact start",
      "2024-01-15 00:30:00 +07:00: bangkok midnight",
      "2024-01-15T06:00:00.000Z: exact end",
      "2024-01-15 13:00:01 +07:00: after end",
      "  continuation of after end",
    ].join("\n");

    const report = parsePm2LogWindow(raw, baseOptions);

    expect(report.coverage).toBe("complete");
    expect(report.matchedRecordCount).toBe(3);
    expect(report.excludedOldCount).toBe(1);
    expect(report.excludedFutureCount).toBe(1);
    expect(report.ambiguousLineCount).toBe(0);
    expect(report.content).toContain("exact start");
    expect(report.content).toContain("bangkok midnight");
    expect(report.content).toContain("exact end");
    expect(report.content).not.toContain("before start");
    expect(report.content).not.toContain("after end");
  });

  test("attaches multiline continuation lines to their preceding parent record", () => {
    const raw = [
      "2024-01-14 12:00:00 +07:00: old parent",
      "  old trace line",
      "2024-01-14 14:00:00 +07:00: error parent",
      "Error: timeout",
      "    at fetchData (/app/index.js:42:9)",
      "2024-01-15 14:00:00 +07:00: future parent",
      "  future trace line",
    ].join("\n");

    const report = parsePm2LogWindow(raw, baseOptions);

    expect(report.coverage).toBe("complete");
    expect(report.matchedRecordCount).toBe(1);
    expect(report.content).toBe(
      [
        "2024-01-14 14:00:00 +07:00: error parent",
        "Error: timeout",
        "    at fetchData (/app/index.js:42:9)",
      ].join("\n"),
    );
  });

  test("matches Bangkok midnight and offset inputs by exact UTC instant", () => {
    const raw = [
      "2024-01-14T05:59:59Z: just before window",
      "2024-01-14T17:00:00Z: bangkok midnight 2024-01-15 00:00",
      "2024-01-14T23:59:59-06:00: inside via negative offset",
    ].join("\n");

    const report = parsePm2LogWindow(raw, baseOptions);

    expect(report.coverage).toBe("complete");
    expect(report.matchedRecordCount).toBe(2);
    expect(report.content).toContain("bangkok midnight");
    expect(report.content).toContain("inside via negative offset");
  });

  test("returns truncated when earliest valid record equals or follows windowStart", () => {
    const raw = [
      "2024-01-14 13:00:00 +07:00: exact boundary without earlier proof",
      "2024-01-15 10:00:00 +07:00: inside",
    ].join("\n");

    const report = parsePm2LogWindow(raw, baseOptions);

    expect(report.coverage).toBe("truncated");
    expect(report.matchedRecordCount).toBe(2);
  });

  test("does not let a later out-of-order pre-window record mark coverage complete", () => {
    const raw = [
      "2024-01-14 14:00:00 +07:00: first record is in-window",
      "2024-01-14 12:00:00 +07:00: out-of-order pre-window record",
    ].join("\n");

    const report = parsePm2LogWindow(raw, baseOptions);

    expect(report.coverage).toBe("truncated");
    expect(report.matchedRecordCount).toBe(1);
    expect(report.excludedOldCount).toBe(1);
  });

  test("drops torn first line when byteTruncated is true and still marks complete when earlier record remains", () => {
    const raw = Buffer.from(
      [
        "runcated partial line 2024-01-14 11:00:00 +07:00: broken",
        "    orphan stack line from dropped parent",
        "2024-01-14 12:30:00 +07:00: intact pre-window record",
        "2024-01-15 09:00:00 +07:00: intact in-window record",
      ].join("\n"),
      "utf8",
    );

    const report = parsePm2LogWindow(raw, {
      ...baseOptions,
      byteTruncated: true,
    });

    expect(report.coverage).toBe("complete");
    expect(report.byteTruncated).toBe(true);
    expect(report.matchedRecordCount).toBe(1);
    expect(report.content).not.toContain("orphan stack line");
    expect(report.content).toContain("intact in-window record");
  });

  test("returns truncated when byteTruncated is true and no pre-window record survives", () => {
    const raw = Buffer.from(
      ["half-cut line", "2024-01-15 08:00:00 +07:00: late record only"].join(
        "\n",
      ),
      "utf8",
    );

    const report = parsePm2LogWindow(raw, {
      ...baseOptions,
      byteTruncated: true,
    });

    expect(report.coverage).toBe("truncated");
    expect(report.matchedRecordCount).toBe(1);
  });

  test("returns unavailable for empty logs or naive-only logs", () => {
    expect(parsePm2LogWindow("", baseOptions).coverage).toBe("unavailable");

    const naive = parsePm2LogWindow(
      "2024-01-15 10:00:00: missing offset\n2024-01-15 11:00:00: also naive\n",
      baseOptions,
    );
    expect(naive.coverage).toBe("unavailable");
    expect(naive.ambiguousLineCount).toBe(2);
    expect(naive.matchedRecordCount).toBe(0);
  });

  test("does not attach naive timestamps as continuation lines and marks mixed logs truncated", () => {
    const raw = [
      "2024-01-14 12:00:00 +07:00: before",
      "2024-01-14 15:00:00 +07:00: valid parent",
      "2024-01-14 15:01:00: naive line should not attach",
    ].join("\n");

    const report = parsePm2LogWindow(raw, baseOptions);

    expect(report.coverage).toBe("truncated");
    expect(report.ambiguousLineCount).toBe(1);
    expect(report.content).toContain("valid parent");
    expect(report.content).not.toContain("naive line should not attach");
  });

  test("does not attach microsecond future timestamps as continuations or report complete", () => {
    const raw = [
      "2024-01-14 12:00:00 +07:00: anchor",
      "2024-01-15 10:00:00 +07:00: valid parent",
      "2024-01-15T14:00:00.123456Z: future non-conforming",
    ].join("\n");

    const report = parsePm2LogWindow(raw, baseOptions);

    expect(report.coverage).toBe("truncated");
    expect(report.ambiguousLineCount).toBe(1);
    expect(report.content).not.toContain("future non-conforming");
  });

  test("throws RangeError for invalid or inverted window bounds", () => {
    expect(() =>
      parsePm2LogWindow("", {
        ...baseOptions,
        windowStart: new Date("invalid"),
      }),
    ).toThrow(RangeError);
    expect(() =>
      parsePm2LogWindow("", {
        ...baseOptions,
        windowStart: windowEnd,
        windowEnd: windowStart,
      }),
    ).toThrow(RangeError);
  });

  test("returns truncated when byteTruncated is true and single truncated chunk has no newline or timestamps", () => {
    const report = parsePm2LogWindow("single-huge-unbroken-line", {
      ...baseOptions,
      byteTruncated: true,
    });
    expect(report.coverage).toBe("truncated");
    expect(report.matchedRecordCount).toBe(0);
  });
});

describe("formatLogAttachmentBanner", () => {
  test("includes truthful banner for truncated, unavailable, and empty complete reports", () => {
    const report = parsePm2LogWindow("2024-01-15 10:00:00 +07:00: inside", {
      windowStart,
      windowEnd,
      timezone: "Asia/Bangkok",
      byteLimit: 512,
      byteTruncated: true,
    });
    const banner = formatLogAttachmentBanner(report);
    expect(banner).toContain("TRUNCATED");
    expect(banner).toContain("NOT complete 24-hour coverage");

    const emptyComplete = parsePm2LogWindow(
      "2024-01-14 12:00:00 +07:00: before only\n",
      {
        windowStart,
        windowEnd,
        timezone: "Asia/Bangkok",
        byteLimit: 512,
        byteTruncated: false,
      },
    );
    expect(emptyComplete.coverage).toBe("complete");
    expect(formatLogAttachmentBanner(emptyComplete)).toContain(
      "0 matching log records",
    );
  });
});
