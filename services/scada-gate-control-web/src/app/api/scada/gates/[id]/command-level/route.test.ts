import { NextRequest } from "next/server";
import { afterEach, describe, expect, test, vi } from "vitest";
import * as routeModule from "./route";

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

const VALID_CAPABILITIES = {
  schema_version: 1,
  capability_release_id: "dark-default",
  capability_hash: "a".repeat(64),
  capabilities: {},
};

describe("POST /api/scada/gates/[id]/command-level", () => {
  test("exports POST only", () => {
    expect(Object.keys(routeModule)).toEqual(["POST"]);
  });

  test("fails closed with 503 when kill switch is unset for verified operator with zero command POSTs", async () => {
    delete process.env.SCADA_WEB_ALLOW_OPERATOR_COMMANDS;
    const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (
        String(input) ===
          "http://localhost:3030/internal/v1/device-capabilities" &&
        init?.method === "GET"
      ) {
        return Response.json(VALID_CAPABILITIES);
      }
      throw new Error(`unexpected fetch ${init?.method ?? "GET"} ${String(input)}`);
    });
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
    const res = await routeModule.POST(req, {
      params: Promise.resolve({ id: "waste-way" }),
    });
    expect(res.status).toBe(503);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(fetchImpl.mock.calls[0]?.[1]?.method).toBe("GET");
  });

  test("forwards valid POST when explicitly enabled after read-only identity check", async () => {
    vi.stubEnv("SCADA_WEB_ALLOW_OPERATOR_COMMANDS", "true");
    const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (
        String(input) ===
          "http://localhost:3030/internal/v1/device-capabilities" &&
        init?.method === "GET"
      ) {
        return Response.json(VALID_CAPABILITIES);
      }
      return Response.json({ status: "accepted", pending: true }, { status: 202 });
    });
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
    const res = await routeModule.POST(req, {
      params: Promise.resolve({ id: "waste-way" }),
    });
    expect(res.status).toBe(202);
    expect(
      fetchImpl.mock.calls.map(([u, i]) => `${i?.method ?? "GET"} ${String(u)}`),
    ).toEqual([
      "GET http://localhost:3030/internal/v1/device-capabilities",
      "POST http://localhost:3030/api/gates/waste-way/command-level",
    ]);
  });
});
