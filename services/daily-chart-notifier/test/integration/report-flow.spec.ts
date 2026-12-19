import { describe, expect, test, beforeAll, afterAll } from "vitest";
import * as crypto from "crypto";
import * as fs from "fs";
import * as http from "http";
import * as net from "net";
import * as os from "os";
import * as path from "path";
import type { AddressInfo } from "net";
import { Server as SshServer } from "ssh2";
import { runDailyJob } from "../../src/runner";
import { formatForEmailSubject } from "../../src/utils/time";
import type { Config } from "../../src/types";

const DEFAULT_MAC_CHROME =
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";

function resolveChromeExecutable(): string {
  const configured = process.env.PUPPETEER_EXECUTABLE_PATH?.trim();
  if (configured) {
    if (!fs.existsSync(configured)) {
      throw new Error(
        `BLOCKED: PUPPETEER_EXECUTABLE_PATH does not exist: ${configured}`,
      );
    }
    return configured;
  }
  if (fs.existsSync(DEFAULT_MAC_CHROME)) {
    return DEFAULT_MAC_CHROME;
  }
  throw new Error(
    "BLOCKED: No local Chromium/Chrome binary available. Set PUPPETEER_EXECUTABLE_PATH to run real integration tests.",
  );
}

type CapturedMessage = {
  from: string;
  to: string;
  rawData: string;
};

type LoopbackSmtpSink = {
  port: number;
  messages: CapturedMessage[];
  rejectData: boolean;
  close: () => Promise<void>;
};

async function startSmtpSink(): Promise<LoopbackSmtpSink> {
  const messages: CapturedMessage[] = [];
  const state = { rejectData: false };

  const server = net.createServer((socket) => {
    let buffer = "";
    let inData = false;
    let inAuthPlainPayload = false;
    let currentFrom = "";
    let currentTo = "";
    let dataLines: string[] = [];

    const write = (line: string) => {
      if (!socket.destroyed) {
        socket.write(`${line}\r\n`);
      }
    };

    write("220 localhost ESMTP ready");

    socket.on("data", (chunk: Buffer) => {
      buffer += chunk.toString("utf8");
      while (buffer.includes("\r\n")) {
        const idx = buffer.indexOf("\r\n");
        const line = buffer.slice(0, idx);
        buffer = buffer.slice(idx + 2);

        if (inAuthPlainPayload) {
          inAuthPlainPayload = false;
          write("235 2.7.0 Authentication successful");
          continue;
        }

        if (inData) {
          if (line === ".") {
            inData = false;
            if (state.rejectData) {
              write("550 Message rejected by loopback sink");
            } else {
              messages.push({
                from: currentFrom,
                to: currentTo,
                rawData: dataLines.join("\r\n"),
              });
              write("250 2.0.0 OK queued");
            }
            dataLines = [];
          } else {
            dataLines.push(line.startsWith("..") ? line.slice(1) : line);
          }
          continue;
        }

        const upper = line.toUpperCase();
        if (upper.startsWith("EHLO") || upper.startsWith("HELO")) {
          write("250-localhost");
          write("250-AUTH PLAIN LOGIN");
          write("250 OK");
        } else if (upper.startsWith("AUTH PLAIN")) {
          const rest = line.slice("AUTH PLAIN".length).trim();
          if (rest.length > 0) {
            write("235 2.7.0 Authentication successful");
          } else {
            inAuthPlainPayload = true;
            write("334 ");
          }
        } else if (upper.startsWith("MAIL FROM:")) {
          currentFrom = line.slice(10).trim();
          write("250 2.1.0 OK");
        } else if (upper.startsWith("RCPT TO:")) {
          currentTo = line.slice(8).trim();
          write("250 2.1.5 OK");
        } else if (upper === "DATA") {
          inData = true;
          dataLines = [];
          write("354 End data with <CR><LF>.<CR><LF>");
        } else if (upper === "QUIT") {
          write("221 2.0.0 Bye");
          socket.end();
        } else {
          write("250 OK");
        }
      }
    });
  });

  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address() as AddressInfo;

  return {
    port,
    messages,
    get rejectData() {
      return state.rejectData;
    },
    set rejectData(value: boolean) {
      state.rejectData = value;
    },
    close: () =>
      new Promise<void>((resolve, reject) =>
        server.close((err) => (err ? reject(err) : resolve())),
      ),
  };
}

type LoopbackDashboard = {
  baseUrl: string;
  close: () => Promise<void>;
};

async function startDashboardServer(): Promise<LoopbackDashboard> {
  const server = http.createServer((req, res) => {
    res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
    const title = req.url?.includes("water")
      ? "Water Level Dashboard"
      : "Moisture Dashboard";
    res.end(
      `<!DOCTYPE html><html><body style="font-family:sans-serif;padding:40px"><h1>${title}</h1><div style="width:400px;height:120px;background:#2563eb;color:white;padding:16px">Fixture OK</div></body></html>`,
    );
  });

  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address() as AddressInfo;

  return {
    baseUrl: `http://127.0.0.1:${port}`,
    close: () =>
      new Promise<void>((resolve, reject) =>
        server.close((err) => (err ? reject(err) : resolve())),
      ),
  };
}

type LoopbackSshServer = {
  port: number;
  setResponse: (resp: {
    stdout: string;
    stderr?: string;
    exitCode?: number;
  }) => void;
  close: () => Promise<void>;
};

async function startSshServer(
  hostPrivateKey: Buffer,
): Promise<LoopbackSshServer> {
  let response: { stdout: string; stderr?: string; exitCode?: number } = {
    stdout: "",
    stderr: "",
    exitCode: 0,
  };

  const server = new SshServer({ hostKeys: [hostPrivateKey] }, (client) => {
    client.on("authentication", (ctx) => ctx.accept());
    client.on("ready", () => {
      client.on("session", (accept) => {
        const session = accept();
        session.on("exec", (acceptExec) => {
          const stream = acceptExec();
          if (response.stdout) {
            stream.write(response.stdout);
          }
          if (response.stderr) {
            stream.stderr.write(response.stderr);
          }
          stream.exit(response.exitCode ?? 0);
          stream.end();
        });
      });
    });
    client.on("error", () => undefined);
  });

  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address() as AddressInfo;

  return {
    port,
    setResponse: (next) => {
      response = next;
    },
    close: () =>
      new Promise<void>((resolve, reject) =>
        server.close((err) => (err ? reject(err) : resolve())),
      ),
  };
}

function listReportTempDirs(): string[] {
  return fs
    .readdirSync(os.tmpdir())
    .filter((name) => name.startsWith("munbon-daily-report-"))
    .sort();
}

function decodeMimeAttachmentText(rawData: string, filename: string): string {
  const escapedName = filename.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const marker = new RegExp(`filename=${escapedName}(?:[;\\r\\n]|$)`, "i");
  const match = marker.exec(rawData);
  if (!match) {
    return "";
  }
  const partStart = rawData.lastIndexOf("\r\n--", match.index);
  const afterBoundary =
    partStart === -1 ? rawData : rawData.slice(partStart + 2);
  const bodyStart = afterBoundary.indexOf("\r\n\r\n");
  if (bodyStart === -1) {
    return "";
  }
  const headers = afterBoundary.slice(0, bodyStart);
  const rest = afterBoundary.slice(bodyStart + 4);
  const boundaryIdx = rest.indexOf("\r\n--");
  const encodedBody = (
    boundaryIdx === -1 ? rest : rest.slice(0, boundaryIdx)
  ).trim();
  if (/Content-Transfer-Encoding:\s*base64/i.test(headers)) {
    return Buffer.from(encodedBody.replace(/\s+/g, ""), "base64").toString(
      "utf8",
    );
  }
  return encodedBody;
}

describe("real loopback report-flow integration", () => {
  let executablePath: string;
  let tempKeyDir: string;
  let clientKeyPath: string;
  let dashboard: LoopbackDashboard;
  let sshServer: LoopbackSshServer;
  let smtpSink: LoopbackSmtpSink;
  let baseConfig: Config;
  const frozenNow = new Date("2024-01-15T06:00:00Z"); // 2024-01-15 13:00:00 +07:00

  beforeAll(async () => {
    executablePath = resolveChromeExecutable();
    tempKeyDir = fs.mkdtempSync(path.join(os.tmpdir(), "notifier-int-keys-"));

    const hostPair = crypto.generateKeyPairSync("rsa", {
      modulusLength: 2048,
      privateKeyEncoding: { type: "pkcs1", format: "pem" },
      publicKeyEncoding: { type: "pkcs1", format: "pem" },
    });
    const clientPair = crypto.generateKeyPairSync("rsa", {
      modulusLength: 2048,
      privateKeyEncoding: { type: "pkcs1", format: "pem" },
      publicKeyEncoding: { type: "pkcs1", format: "pem" },
    });

    clientKeyPath = path.join(tempKeyDir, "client-rsa.pem");
    fs.writeFileSync(clientKeyPath, clientPair.privateKey, { mode: 0o600 });

    dashboard = await startDashboardServer();
    sshServer = await startSshServer(Buffer.from(hostPair.privateKey, "utf8"));
    smtpSink = await startSmtpSink();

    baseConfig = {
      smtp: {
        host: "127.0.0.1",
        port: smtpSink.port,
        user: "sender@example.local",
        pass: "REDACTED",
        from: "Munbon Daily Report <sender@example.local>",
      },
      email: { to: "ops@example.local" },
      ssh: {
        host: "127.0.0.1",
        port: sshServer.port,
        user: "ubuntu",
        keyPath: clientKeyPath,
      },
      dashboards: {
        moistureUrl: `${dashboard.baseUrl}/moisture.html`,
        waterLevelUrl: `${dashboard.baseUrl}/water.html`,
      },
      pm2LogPath: "/var/log/munbon/moisture-out.log",
      timezone: "Asia/Bangkok",
    };
  });

  afterAll(async () => {
    await Promise.all([
      dashboard?.close(),
      sshServer?.close(),
      smtpSink?.close(),
    ]);
    if (tempKeyDir) {
      fs.rmSync(tempKeyDir, { recursive: true, force: true });
    }
  });

  test("delivers screenshots and complete 24h filtered PM2 logs over real loopback transports", async () => {
    smtpSink.messages.length = 0;
    smtpSink.rejectData = false;
    sshServer.setResponse({
      stdout:
        [
          "2024-01-14 12:00:00 +07:00: OLD RECORD SHOULD BE EXCLUDED",
          "2024-01-14 14:30:00 +07:00: IN WINDOW SENSOR OK",
          "    stack detail attached",
          "2024-01-15 12:59:59 +07:00: LATEST RECORD OK",
          "2024-01-15 14:00:00 +07:00: FUTURE RECORD EXCLUDED",
        ].join("\n") + "\n",
      exitCode: 0,
    });

    const beforeTempDirs = listReportTempDirs();
    const result = await runDailyJob(baseConfig, {
      now: frozenNow,
      executablePath,
      renderWaitMs: 0,
    });

    expect(result.success).toBe(true);
    expect(result.logReport?.coverage).toBe("complete");
    expect(result.logReport?.matchedRecordCount).toBe(2);
    expect(smtpSink.messages).toHaveLength(1);

    const raw = smtpSink.messages[0].rawData;
    const unfoldedRaw = raw.replace(/=\r\n/g, "");
    expect(raw).toContain(
      `Subject: Munbon Daily Report - ${formatForEmailSubject(frozenNow, "Asia/Bangkok")}`,
    );
    expect(raw).toContain("moisture-dashboard.png");
    expect(raw).toContain("water-level-dashboard.png");
    expect(raw).toContain("pm2-logs.txt");
    expect(unfoldedRaw).toContain("Complete 24-hour PM2 log coverage");

    const logAttachment = decodeMimeAttachmentText(raw, "pm2-logs.txt");
    expect(logAttachment).toContain("IN WINDOW SENSOR OK");
    expect(logAttachment).toContain("stack detail attached");
    expect(logAttachment).toContain("LATEST RECORD OK");
    expect(logAttachment).not.toContain("OLD RECORD SHOULD BE EXCLUDED");
    expect(logAttachment).not.toContain("FUTURE RECORD EXCLUDED");
    expect(listReportTempDirs()).toEqual(beforeTempDirs);
  });

  test("reports truncated and unavailable coverage truthfully in SMTP MIME output", async () => {
    smtpSink.messages.length = 0;
    smtpSink.rejectData = false;
    sshServer.setResponse({
      stdout:
        "x".repeat(600) + "\n2024-01-15 12:00:00 +07:00: ONLY RECENT RECORD\n",
      exitCode: 0,
    });

    const truncated = await runDailyJob(baseConfig, {
      now: frozenNow,
      executablePath,
      renderWaitMs: 0,
      maxLogBytes: 512,
    });
    expect(truncated.success).toBe(true);
    expect(truncated.logReport?.coverage).toBe("truncated");
    const truncatedUnfolded = smtpSink.messages[0].rawData.replace(
      /=\r\n/g,
      "",
    );
    expect(truncatedUnfolded).toContain("TRUNCATED");
    expect(truncatedUnfolded).not.toContain("Last 24 hours of");

    sshServer.setResponse({
      stdout: "2024-01-15 12:00:00: NAIVE NO OFFSET RECORD\n",
      exitCode: 0,
    });
    const unavailable = await runDailyJob(baseConfig, {
      now: frozenNow,
      executablePath,
      renderWaitMs: 0,
    });
    expect(unavailable.success).toBe(true);
    expect(unavailable.logReport?.coverage).toBe("unavailable");
    const unavailableUnfolded = smtpSink.messages[1].rawData.replace(
      /=\r\n/g,
      "",
    );
    expect(unavailableUnfolded).toContain("UNAVAILABLE");
    expect(unavailableUnfolded).not.toContain("Last 24 hours of");
  });

  test("attributes screenshot, log-fetch, and email failures and cleans temp dirs", async () => {
    const beforeTempDirs = listReportTempDirs();

    const screenshotFail = await runDailyJob(
      {
        ...baseConfig,
        dashboards: {
          moistureUrl: "http://127.0.0.1:1/unreachable.html",
          waterLevelUrl: "http://127.0.0.1:1/unreachable.html",
        },
      },
      { now: frozenNow, executablePath, renderWaitMs: 0 },
    );
    expect(screenshotFail.success).toBe(false);
    expect(screenshotFail.failedStage).toBe("screenshot");
    expect(listReportTempDirs()).toEqual(beforeTempDirs);

    sshServer.setResponse({
      stdout: "",
      stderr: "tail: permission denied",
      exitCode: 1,
    });
    const logFetchFail = await runDailyJob(baseConfig, {
      now: frozenNow,
      executablePath,
      renderWaitMs: 0,
    });
    expect(logFetchFail.success).toBe(false);
    expect(logFetchFail.failedStage).toBe("log-fetch");
    expect(logFetchFail.error).toContain("permission denied");
    expect(listReportTempDirs()).toEqual(beforeTempDirs);

    sshServer.setResponse({
      stdout:
        "2024-01-14 12:00:00 +07:00: anchor\n2024-01-15 10:00:00 +07:00: ok\n",
      exitCode: 0,
    });
    smtpSink.rejectData = true;
    const emailFail = await runDailyJob(baseConfig, {
      now: frozenNow,
      executablePath,
      renderWaitMs: 0,
    });
    expect(emailFail.success).toBe(false);
    expect(emailFail.failedStage).toBe("email");
    expect(emailFail.error).toContain("550");
    expect(listReportTempDirs()).toEqual(beforeTempDirs);
    smtpSink.rejectData = false;
  });
});
