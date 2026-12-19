import { describe, expect, test, vi, beforeEach, afterEach } from "vitest";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { captureScreenshots } from "./screenshot";

const { mockPage, mockBrowser, mockLaunch } = vi.hoisted(() => {
  const page = {
    goto: vi.fn().mockResolvedValue(undefined),
    screenshot: vi.fn().mockResolvedValue(Buffer.from("fake-image")),
    close: vi.fn().mockResolvedValue(undefined),
    setViewport: vi.fn().mockResolvedValue(undefined),
  };
  const browser = {
    newPage: vi.fn().mockResolvedValue(page),
    close: vi.fn().mockResolvedValue(undefined),
  };
  const launch = vi.fn().mockResolvedValue(browser);
  return { mockPage: page, mockBrowser: browser, mockLaunch: launch };
});

vi.mock("puppeteer", () => ({
  default: { launch: mockLaunch },
}));

describe("captureScreenshots", () => {
  let tempDir: string;

  beforeEach(() => {
    tempDir = fs.mkdtempSync(path.join(os.tmpdir(), "screenshot-test-"));
    vi.clearAllMocks();
    mockPage.goto.mockResolvedValue(undefined);
    mockPage.screenshot.mockResolvedValue(Buffer.from("fake-image"));
    mockPage.close.mockResolvedValue(undefined);
    mockBrowser.close.mockResolvedValue(undefined);
    mockBrowser.newPage.mockResolvedValue(mockPage);
    mockLaunch.mockResolvedValue(mockBrowser);
  });

  afterEach(() => {
    fs.rmSync(tempDir, { recursive: true, force: true });
  });

  test("returns array of screenshot file paths and launches browser once", async () => {
    const urls = [
      "http://127.0.0.1:8080/page1.html",
      "http://127.0.0.1:8080/page2.html",
    ];

    const result = await captureScreenshots(urls, tempDir, { renderWaitMs: 0 });

    expect(mockLaunch).toHaveBeenCalledTimes(1);
    expect(result).toEqual([
      path.join(tempDir, "screenshot-0.png"),
      path.join(tempDir, "screenshot-1.png"),
    ]);
  });

  test("launches browser with headless new and optional executablePath", async () => {
    await captureScreenshots(["http://127.0.0.1:8080/page.html"], tempDir, {
      executablePath: "/opt/chrome/chrome",
      renderWaitMs: 0,
    });

    expect(mockLaunch).toHaveBeenCalledWith(
      expect.objectContaining({
        headless: "new",
        executablePath: "/opt/chrome/chrome",
        args: expect.arrayContaining([
          "--no-sandbox",
          "--disable-setuid-sandbox",
        ]),
      }),
    );
  });

  test("visits each URL and waits for network idle", async () => {
    const urls = [
      "http://127.0.0.1:8080/page1.html",
      "http://127.0.0.1:8080/page2.html",
    ];

    await captureScreenshots(urls, tempDir, { renderWaitMs: 0 });

    expect(mockPage.goto).toHaveBeenCalledTimes(2);
    expect(mockPage.goto).toHaveBeenNthCalledWith(
      1,
      urls[0],
      expect.objectContaining({ waitUntil: "networkidle0" }),
    );
    expect(mockPage.goto).toHaveBeenNthCalledWith(
      2,
      urls[1],
      expect.objectContaining({ waitUntil: "networkidle0" }),
    );
  });

  test("takes full page screenshots", async () => {
    await captureScreenshots(["http://127.0.0.1:8080/page.html"], tempDir, {
      renderWaitMs: 0,
    });

    expect(mockPage.screenshot).toHaveBeenCalledWith({
      fullPage: true,
      path: path.join(tempDir, "screenshot-0.png"),
    });
  });

  test("closes page and browser on error and never lets page.close mask the original error", async () => {
    mockPage.goto.mockRejectedValueOnce(new Error("Navigation failed"));
    mockPage.close.mockRejectedValueOnce(new Error("Target closed"));

    await expect(
      captureScreenshots(["http://127.0.0.1:8080/page.html"], tempDir, {
        renderWaitMs: 0,
      }),
    ).rejects.toThrow("Navigation failed");

    expect(mockPage.close).toHaveBeenCalledTimes(1);
    expect(mockBrowser.close).toHaveBeenCalledTimes(1);
  });
});
