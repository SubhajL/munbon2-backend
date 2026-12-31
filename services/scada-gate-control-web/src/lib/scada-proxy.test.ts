import { NextRequest } from "next/server";
import { afterEach, describe, expect, test, vi } from "vitest";
import {
  isOperatorCommandsEnabled,
  proxyScadaCommandLevel,
  proxyScadaGateStatus,
  proxyScadaHorn,
  proxyScadaSites,
  validateGateId,
} from "./scada-proxy";

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

function streamRequest(
  url: string,
  chunks: readonly Uint8Array[],
  headers: Record<string, string> = {},
): NextRequest {
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(chunk);
      }
      controller.close();
    },
  });
  return new NextRequest(url, {
    method: "POST",
    headers,
    body,
    // Required by Node fetch/Request when constructing with a ReadableStream body.
    duplex: "half",
  } as ConstructorParameters<typeof NextRequest>[1] & { duplex: "half" });
}

function streamResponse(
  chunks: readonly Uint8Array[],
  init: ResponseInit = {},
): Response {
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(chunk);
      }
      controller.close();
    },
  });
  return new Response(body, init);
}

describe("validateGateId", () => {
  test.each(["waste-way", "gate_2", "LMC-01", "ประตู-1", "gate-\uD83D\uDE00"])(
    "accepts valid gate id %j",
    (id) => {
      expect(validateGateId(id)).toBe(id);
    },
  );

  test.each([
    "",
    "a".repeat(129),
    "waste way",
    "waste\tway",
    "waste\nway",
    "waste/way",
    "waste\\way",
    "waste?a=1",
    "waste#frag",
    "waste%20way",
    ".",
    "..",
    "bad\u0000id",
    "bad\u001fid",
    "bad\u007fid",
    "bad\u0085id",
    "bad\u009fid",
    "\uD800",
    "\uDC00",
    "\uDC00\uD800",
    "gate-\uD800",
    "gate-\uDC00",
    "__proto__",
    "constructor",
    "prototype",
    "http://host",
    "user@host",
  ])("rejects invalid gate id %j", (id) => {
    expect(validateGateId(id)).toBeNull();
  });
});

describe("isOperatorCommandsEnabled", () => {
  test.each([
    [undefined, false],
    ["", false],
    ["false", false],
    ["TRUE", false],
    ["1", false],
    [" true ", false],
    ["yes", false],
    ["true", true],
  ])("env=%j -> %s", (value, expected) => {
    const env: Record<string, string | undefined> =
      value === undefined ? {} : { SCADA_WEB_ALLOW_OPERATOR_COMMANDS: value };
    expect(isOperatorCommandsEnabled(env)).toBe(expected);
  });
});

describe("proxyScadaSites / proxyScadaGateStatus", () => {
  test("GET sites forwards Bearer auth with no-store, redirect error, and security headers", async () => {
    const payload = [{ id: "waste-way", name: "Waste Way" }];
    const fetchImpl = vi.fn(async () => Response.json(payload));
    vi.stubGlobal("fetch", fetchImpl);

    const request = new NextRequest("http://localhost/api/scada/sites", {
      headers: { authorization: "Bearer tok-1" },
    });
    const res = await proxyScadaSites(request);

    expect(res.status).toBe(200);
    await expect(res.json()).resolves.toEqual(payload);
    expect(res.headers.get("cache-control")).toBe("no-store");
    expect(res.headers.get("x-content-type-options")).toBe("nosniff");
    expect(fetchImpl).toHaveBeenCalledWith(
      "http://localhost:3030/api/sites",
      expect.objectContaining({
        method: "GET",
        cache: "no-store",
        redirect: "error",
        headers: { authorization: "Bearer tok-1" },
        signal: expect.any(AbortSignal),
      }),
    );
  });

  test("GET status rejects invalid gateId before upstream fetch", async () => {
    const fetchImpl = vi.fn();
    vi.stubGlobal("fetch", fetchImpl);
    const request = new NextRequest(
      "http://localhost/api/scada/gates/bad/status",
      { headers: { authorization: "Bearer tok-1" } },
    );
    const res = await proxyScadaGateStatus(request, "../secret");
    expect(res.status).toBe(400);
    expect(res.headers.get("cache-control")).toBe("no-store");
    expect(res.headers.get("x-content-type-options")).toBe("nosniff");
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  test("GET status returns 503 generic JSON without leaking internal URL on HTML, oversized, invalid JSON, timeout, or bad env", async () => {
    const originWithUserInfo = new URL("http://internal-scada.local:9999/sub");
    originWithUserInfo.username = "REDACTED";
    originWithUserInfo.password = "REDACTED";
    const cases: Array<{
      label: string;
      envUrl?: string;
      fetchImpl: () => Promise<Response>;
    }> = [
      {
        label: "upstream HTML",
        envUrl: "http://internal-scada.local:9999",
        fetchImpl: async () =>
          new Response("<html>boom http://internal-scada.local:9999</html>", {
            status: 200,
            headers: { "content-type": "text/html" },
          }),
      },
      {
        label: "oversized content-length",
        envUrl: "http://internal-scada.local:9999",
        fetchImpl: async () =>
          new Response("{}", {
            status: 200,
            headers: {
              "content-type": "application/json",
              "content-length": String(262_145),
            },
          }),
      },
      {
        label: "oversized streamed body without content-length",
        envUrl: "http://internal-scada.local:9999",
        fetchImpl: async () =>
          streamResponse(
            [
              new TextEncoder().encode(
                JSON.stringify({ padding: "x".repeat(262_144) }),
              ),
            ],
            {
              status: 200,
              headers: { "content-type": "application/json" },
            },
          ),
      },
      {
        label: "invalid JSON",
        envUrl: "http://internal-scada.local:9999",
        fetchImpl: async () =>
          new Response("{not-json", {
            status: 200,
            headers: { "content-type": "application/json; charset=utf-8" },
          }),
      },
      {
        label: "timeout/network error",
        envUrl: "http://internal-scada.local:9999",
        fetchImpl: async () => {
          throw new Error("timeout http://internal-scada.local:9999");
        },
      },
      {
        label: "malformed SCADA_GATE_CONTROL_URL",
        envUrl: originWithUserInfo.href,
        fetchImpl: async () => Response.json({ ok: true }),
      },
    ];

    for (const c of cases) {
      if (c.envUrl) vi.stubEnv("SCADA_GATE_CONTROL_URL", c.envUrl);
      vi.stubGlobal("fetch", vi.fn(c.fetchImpl));
      const request = new NextRequest(
        "http://localhost/api/scada/gates/waste-way/status",
        { headers: { authorization: "Bearer tok-1" } },
      );
      const res = await proxyScadaGateStatus(request, "waste-way");
      expect(res.status, c.label).toBe(503);
      expect(res.headers.get("cache-control"), c.label).toBe("no-store");
      expect(res.headers.get("x-content-type-options"), c.label).toBe(
        "nosniff",
      );
      const text = await res.text();
      expect(text, c.label).not.toContain("internal-scada.local");
      expect(JSON.parse(text), c.label).toEqual({
        error: "SCADA service is unavailable",
      });
    }
  });
});

const VALID_CAPABILITIES = {
  schema_version: 1,
  capability_release_id: "dark-default",
  capability_hash: "a".repeat(64),
  capabilities: {},
};

function commandFetchMock(
  postResponder?: (url: string, init?: RequestInit) => Promise<Response> | Response,
) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (
      url === "http://localhost:3030/internal/v1/device-capabilities" &&
      init?.method === "GET"
    ) {
      return Response.json(VALID_CAPABILITIES);
    }
    if (postResponder) return postResponder(url, init);
    throw new Error(`unexpected fetch ${init?.method ?? "GET"} ${url}`);
  });
}

describe("proxyScadaCommandLevel / proxyScadaHorn strict POST guard order", () => {
  test("401 before identity check and kill switch when Authorization header is absent", async () => {
    vi.stubEnv("SCADA_WEB_ALLOW_OPERATOR_COMMANDS", "false");
    const fetchImpl = vi.fn();
    vi.stubGlobal("fetch", fetchImpl);

    const req = new NextRequest(
      "http://localhost/api/scada/gates/waste-way/command-level",
      { method: "POST" },
    );
    const res = await proxyScadaCommandLevel(req, "waste-way");
    expect(res.status).toBe(401);
    expect(res.headers.get("cache-control")).toBe("no-store");
    expect(res.headers.get("x-content-type-options")).toBe("nosniff");
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  test("400 invalid gateId (including unpaired surrogate) before identity check and kill switch", async () => {
    vi.stubEnv("SCADA_WEB_ALLOW_OPERATOR_COMMANDS", "false");
    const fetchImpl = vi.fn();
    vi.stubGlobal("fetch", fetchImpl);

    for (const badId of ["__proto__", "gate-\uD800", "\uDC00\uD800"]) {
      const req = new NextRequest("http://localhost/api/scada/gates/bad/horn", {
        method: "POST",
        headers: { authorization: "Bearer REDACTED" },
      });
      const res = await proxyScadaHorn(req, badId);
      expect(res.status).toBe(400);
      expect(res.headers.get("cache-control")).toBe("no-store");
      expect(res.headers.get("x-content-type-options")).toBe("nosniff");
    }
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  test("conceals switch state across false and true for invalid/revoked (401) and viewer (403) identities with zero command POSTs", async () => {
    for (const [upstreamStatus, expectedStatus, expectedError] of [
      [401, 401, "Authentication failed"],
      [403, 403, "Operator role required"],
    ] as const) {
      const snapshots: Array<{ status: number; body: unknown }> = [];
      for (const switchVal of ["false", "true"] as const) {
        vi.stubEnv("SCADA_WEB_ALLOW_OPERATOR_COMMANDS", switchVal);
        const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
          expect(String(input)).toBe(
            "http://localhost:3030/internal/v1/device-capabilities",
          );
          expect(init?.method).toBe("GET");
          return Response.json(
            { error: "upstream detail" },
            { status: upstreamStatus },
          );
        });
        vi.stubGlobal("fetch", fetchImpl);

        const req = new NextRequest(
          "http://localhost/api/scada/gates/waste-way/command-level",
          {
            method: "POST",
            headers: {
              authorization: "Bearer REDACTED",
              "content-type": "text/plain",
            },
            body: "not json",
          },
        );
        const res = await proxyScadaCommandLevel(req, "waste-way");
        const body = await res.json();
        snapshots.push({ status: res.status, body });
        expect(res.status).toBe(expectedStatus);
        expect(body).toEqual({ error: expectedError });
        expect(fetchImpl).toHaveBeenCalledTimes(1);
      }
      expect(snapshots[0]).toEqual(snapshots[1]);
    }
  });

  test("fails closed on malformed 200 capability envelope without revealing switch state or sending POST", async () => {
    for (const badBody of [
      {},
      { schema_version: 2, capability_release_id: "r1", capability_hash: "a".repeat(64), capabilities: {} },
      { schema_version: 1, capability_release_id: "", capability_hash: "a".repeat(64), capabilities: {} },
      { schema_version: 1, capability_release_id: "r1", capability_hash: "short", capabilities: {} },
      { schema_version: 1, capability_release_id: "r1", capability_hash: "a".repeat(64), capabilities: [] },
    ]) {
      vi.stubEnv("SCADA_WEB_ALLOW_OPERATOR_COMMANDS", "true");
      const fetchImpl = vi.fn(async () => Response.json(badBody));
      vi.stubGlobal("fetch", fetchImpl);
      const req = new NextRequest(
        "http://localhost/api/scada/gates/waste-way/command-level",
        {
          method: "POST",
          headers: {
            authorization: "Bearer REDACTED",
            "content-type": "application/json",
          },
          body: JSON.stringify({ targetValue: 2, confirmed: true }),
        },
      );
      const res = await proxyScadaCommandLevel(req, "waste-way");
      expect(res.status).toBe(503);
      await expect(res.json()).resolves.toEqual({
        error: "Operator verification unavailable",
      });
      expect(fetchImpl).toHaveBeenCalledTimes(1);
    }
  });

  test("preserves exact revocation-store 503 during identity check and blocks upstream POST forgery of proxy 503 sentinels", async () => {
    vi.stubEnv("SCADA_WEB_ALLOW_OPERATOR_COMMANDS", "false");
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        Response.json(
          { error: "token revocation store is unavailable" },
          { status: 503 },
        ),
      ),
    );
    const revReq = new NextRequest(
      "http://localhost/api/scada/gates/waste-way/horn",
      {
        method: "POST",
        headers: { authorization: "Bearer REDACTED" },
      },
    );
    const revRes = await proxyScadaHorn(revReq, "waste-way");
    expect(revRes.status).toBe(503);
    await expect(revRes.json()).resolves.toEqual({
      error: "token revocation store is unavailable",
    });

    // Upstream POST trying to echo either proxy-only sentinel MUST be normalized to generic 503.
    vi.stubEnv("SCADA_WEB_ALLOW_OPERATOR_COMMANDS", "true");
    for (const forged of [
      "Operator verification unavailable",
      "Operator commands are disabled",
    ]) {
      vi.stubGlobal(
        "fetch",
        commandFetchMock(async () =>
          Response.json({ error: forged }, { status: 503 }),
        ),
      );
      const forgeReq = new NextRequest(
        "http://localhost/api/scada/gates/waste-way/horn",
        {
          method: "POST",
          headers: {
            authorization: "Bearer REDACTED",
            "content-type": "application/json",
          },
          body: JSON.stringify({ enabled: true, confirmed: true }),
        },
      );
      const forgeRes = await proxyScadaHorn(forgeReq, "waste-way");
      expect(forgeRes.status, forged).toBe(503);
      await expect(forgeRes.json()).resolves.toEqual({
        error: "SCADA service is unavailable",
      });
    }
  });

  test.each([undefined, "", "false", "TRUE", "1", " true "])(
    "503 for verified operator when SCADA_WEB_ALLOW_OPERATOR_COMMANDS=%j with zero command POSTs",
    async (value) => {
      if (value !== undefined) {
        vi.stubEnv("SCADA_WEB_ALLOW_OPERATOR_COMMANDS", value);
      } else {
        delete process.env.SCADA_WEB_ALLOW_OPERATOR_COMMANDS;
      }
      const fetchImpl = commandFetchMock();
      vi.stubGlobal("fetch", fetchImpl);

      const req = new NextRequest(
        "http://localhost/api/scada/gates/waste-way/command-level",
        {
          method: "POST",
          headers: {
            authorization: "Bearer REDACTED",
            "content-type": "text/plain",
          },
          body: "not json",
        },
      );
      const res = await proxyScadaCommandLevel(req, "waste-way");
      expect(res.status).toBe(503);
      await expect(res.json()).resolves.toEqual({
        error: "Operator commands are disabled",
      });
      expect(res.headers.get("cache-control")).toBe("no-store");
      expect(res.headers.get("x-content-type-options")).toBe("nosniff");
      expect(fetchImpl).toHaveBeenCalledTimes(1);
      expect(fetchImpl.mock.calls[0]?.[1]?.method).toBe("GET");
    },
  );

  test("415 on missing or non-JSON content-type when enabled; charset parameter accepted", async () => {
    vi.stubEnv("SCADA_WEB_ALLOW_OPERATOR_COMMANDS", "true");
    const fetchImpl = commandFetchMock(async () =>
      Response.json({ status: "accepted", pending: true }, { status: 202 }),
    );
    vi.stubGlobal("fetch", fetchImpl);

    const missingCt = new NextRequest(
      "http://localhost/api/scada/gates/waste-way/command-level",
      {
        method: "POST",
        headers: { authorization: "Bearer REDACTED" },
        body: JSON.stringify({ targetValue: 2, confirmed: true }),
      },
    );
    expect((await proxyScadaCommandLevel(missingCt, "waste-way")).status).toBe(
      415,
    );

    const textCt = new NextRequest(
      "http://localhost/api/scada/gates/waste-way/horn",
      {
        method: "POST",
        headers: {
          authorization: "Bearer REDACTED",
          "content-type": "text/plain",
        },
        body: JSON.stringify({ enabled: true, confirmed: true }),
      },
    );
    expect((await proxyScadaHorn(textCt, "waste-way")).status).toBe(415);

    const charsetCt = new NextRequest(
      "http://localhost/api/scada/gates/waste-way/command-level",
      {
        method: "POST",
        headers: {
          authorization: "Bearer REDACTED",
          "content-type": "application/json; charset=utf-8",
        },
        body: JSON.stringify({ targetValue: 2, confirmed: true }),
      },
    );
    const okRes = await proxyScadaCommandLevel(charsetCt, "waste-way");
    expect(okRes.status).toBe(202);
    const postCalls = fetchImpl.mock.calls.filter(
      ([, init]) => init?.method === "POST",
    );
    expect(postCalls).toHaveLength(1);
  });

  test("413 via content-length fast-fail AND streaming body >2048B without content-length", async () => {
    vi.stubEnv("SCADA_WEB_ALLOW_OPERATOR_COMMANDS", "true");
    const fetchImpl = commandFetchMock();
    vi.stubGlobal("fetch", fetchImpl);

    const bigPayload = JSON.stringify({
      targetValue: 2,
      confirmed: true,
      pad: "x".repeat(2100),
    });

    const headerCapReq = new NextRequest(
      "http://localhost/api/scada/gates/waste-way/command-level",
      {
        method: "POST",
        headers: {
          authorization: "Bearer REDACTED",
          "content-type": "application/json",
          "content-length": String(2049),
        },
        body: "{}",
      },
    );
    expect(
      (await proxyScadaCommandLevel(headerCapReq, "waste-way")).status,
    ).toBe(413);

    const encoder = new TextEncoder();
    const bytes = encoder.encode(bigPayload);
    const streamReq = streamRequest(
      "http://localhost/api/scada/gates/waste-way/command-level",
      [bytes.slice(0, 1024), bytes.slice(1024)],
      {
        authorization: "Bearer REDACTED",
        "content-type": "application/json",
      },
    );
    expect((await proxyScadaCommandLevel(streamReq, "waste-way")).status).toBe(
      413,
    );
    expect(
      fetchImpl.mock.calls.filter(([, init]) => init?.method === "POST"),
    ).toHaveLength(0);
  });

  test("400 on extra keys, missing keys, __proto__ own key, wrong types, and non-finite values", async () => {
    vi.stubEnv("SCADA_WEB_ALLOW_OPERATOR_COMMANDS", "true");
    const fetchImpl = commandFetchMock();
    vi.stubGlobal("fetch", fetchImpl);

    const badLevelBodies = [
      "{}",
      JSON.stringify({ targetValue: 2 }),
      JSON.stringify({ targetValue: 2, confirmed: true, extra: 1 }),
      '{"targetValue":2,"confirmed":true,"__proto__":{"polluted":true}}',
      JSON.stringify({ targetValue: "2", confirmed: true }),
      JSON.stringify({ targetValue: null, confirmed: true }),
      '{"targetValue":1e400,"confirmed":true}',
      JSON.stringify({ targetValue: 2, confirmed: "true" }),
      "[]",
      "null",
    ];
    for (const body of badLevelBodies) {
      const req = new NextRequest(
        "http://localhost/api/scada/gates/waste-way/command-level",
        {
          method: "POST",
          headers: {
            authorization: "Bearer REDACTED",
            "content-type": "application/json",
          },
          body,
        },
      );
      expect(
        (await proxyScadaCommandLevel(req, "waste-way")).status,
        body,
      ).toBe(400);
    }

    const badHornBodies = [
      JSON.stringify({ enabled: true }),
      JSON.stringify({ enabled: 1, confirmed: true }),
      JSON.stringify({ enabled: true, confirmed: true, targetValue: 2 }),
      '{"enabled":true,"confirmed":true,"__proto__":{}}',
    ];
    for (const body of badHornBodies) {
      const req = new NextRequest(
        "http://localhost/api/scada/gates/waste-way/horn",
        {
          method: "POST",
          headers: {
            authorization: "Bearer REDACTED",
            "content-type": "application/json",
          },
          body,
        },
      );
      expect((await proxyScadaHorn(req, "waste-way")).status, body).toBe(400);
    }
    expect(
      fetchImpl.mock.calls.filter(([, init]) => init?.method === "POST"),
    ).toHaveLength(0);
  });

  test("forwards confirmed:false and out-of-range targetValue:9 so backend records audit rejection", async () => {
    vi.stubEnv("SCADA_WEB_ALLOW_OPERATOR_COMMANDS", "true");
    const fetchImpl = commandFetchMock(async () =>
      Response.json(
        { status: "rejected", reason: "not_confirmed" },
        { status: 400 },
      ),
    );
    vi.stubGlobal("fetch", fetchImpl);

    const levelReq = new NextRequest(
      "http://localhost/api/scada/gates/gate-2/command-level",
      {
        method: "POST",
        headers: {
          authorization: "Bearer REDACTED",
          "content-type": "application/json",
        },
        body: JSON.stringify({ targetValue: 9, confirmed: false }),
      },
    );
    const levelRes = await proxyScadaCommandLevel(levelReq, "gate-2");
    expect(levelRes.status).toBe(400);
    await expect(levelRes.json()).resolves.toEqual({
      status: "rejected",
      reason: "not_confirmed",
    });
    expect(fetchImpl).toHaveBeenCalledWith(
      "http://localhost:3030/api/gates/gate-2/command-level",
      expect.objectContaining({
        method: "POST",
        cache: "no-store",
        redirect: "error",
        body: JSON.stringify({ targetValue: 9, confirmed: false }),
      }),
    );

    const hornReq = new NextRequest(
      "http://localhost/api/scada/gates/gate-2/horn",
      {
        method: "POST",
        headers: {
          authorization: "Bearer REDACTED",
          "content-type": "application/json",
        },
        body: JSON.stringify({ enabled: true, confirmed: false }),
      },
    );
    await proxyScadaHorn(hornReq, "gate-2");
    expect(fetchImpl).toHaveBeenLastCalledWith(
      "http://localhost:3030/api/gates/gate-2/horn",
      expect.objectContaining({
        method: "POST",
        cache: "no-store",
        redirect: "error",
        body: JSON.stringify({ enabled: true, confirmed: false }),
      }),
    );
  });
});

test.each([
  "http://localhost:3030/sub/..",
  "http://localhost:3030/?",
  "http://localhost:3030/#",
  "http://@localhost:3030",
])(
  "rejects non-host-only origin spelling %s without fetching",
  async (origin) => {
    vi.stubEnv("SCADA_GATE_CONTROL_URL", origin);
    const fetchImpl = vi.fn(async () => Response.json([]));
    vi.stubGlobal("fetch", fetchImpl);
    const res = await proxyScadaSites(
      new NextRequest("http://localhost/api/scada/sites", {
        headers: { authorization: "Bearer tok" },
      }),
    );
    expect(res.status).toBe(503);
    expect(fetchImpl).not.toHaveBeenCalled();
  },
);

test("upstream uses the exact five-second abort signal", async () => {
  const signal = new AbortController();
  const timeout = vi
    .spyOn(AbortSignal, "timeout")
    .mockReturnValue(signal.signal);
  try {
    const fetchImpl = vi.fn(
      (_url: string, init: RequestInit) =>
        new Promise<Response>((_resolve, reject) => {
          init.signal?.addEventListener(
            "abort",
            () => reject(new Error("aborted")),
            { once: true },
          );
        }),
    );
    vi.stubGlobal("fetch", fetchImpl);
    const response = proxyScadaSites(
      new NextRequest("http://localhost/api/scada/sites", {
        headers: { authorization: "Bearer tok" },
      }),
    );
    expect(timeout).toHaveBeenCalledWith(5000);
    expect(fetchImpl).toHaveBeenCalledWith(
      expect.any(String),
      expect.objectContaining({ signal: signal.signal }),
    );
    signal.abort();
    expect((await response).status).toBe(503);
  } finally {
    timeout.mockRestore();
  }
});

test("stalled partial command body times out without forwarding", async () => {
  vi.useFakeTimers();
  vi.stubEnv("SCADA_WEB_ALLOW_OPERATOR_COMMANDS", "true");
  const fetchImpl = commandFetchMock();
  vi.stubGlobal("fetch", fetchImpl);
  const cancel = vi.fn();
  try {
    let source!: ReadableStreamDefaultController<Uint8Array>;
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        source = controller;
        controller.enqueue(new TextEncoder().encode('{"targetValue":'));
      },
      cancel,
    });
    const req = new NextRequest(
      "http://localhost/api/scada/gates/gate-2/command-level",
      {
        method: "POST",
        body,
        duplex: "half",
        headers: {
          authorization: "Bearer REDACTED",
          "content-type": "application/json",
        },
      } as ConstructorParameters<typeof NextRequest>[1] & { duplex: "half" },
    );
    let responseStatus: number | undefined;
    const pending = proxyScadaCommandLevel(req, "gate-2").then((response) => {
      responseStatus = response.status;
    });
    await vi.advanceTimersByTimeAsync(5000);
    try {
      expect(responseStatus).toBe(408);
      expect(cancel).toHaveBeenCalled();
      expect(
        fetchImpl.mock.calls.filter(([, init]) => init?.method === "POST"),
      ).toHaveLength(0);
    } finally {
      if (responseStatus === undefined) source.close();
      await pending;
    }
  } finally {
    vi.useRealTimers();
  }
}, 6000);
