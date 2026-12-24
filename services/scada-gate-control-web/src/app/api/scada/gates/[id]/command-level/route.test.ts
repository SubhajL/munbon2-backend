import { NextRequest } from "next/server";
import { afterEach, describe, expect, test, vi } from "vitest";
import * as routeModule from "./route";

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

describe("POST /api/scada/gates/[id]/command-level", () => {
  test("exports POST only", () => {
    expect(Object.keys(routeModule)).toEqual(["POST"]);
  });

  test("fails closed with 503 when kill switch is unset", async () => {
    delete process.env.SCADA_WEB_ALLOW_OPERATOR_COMMANDS;
    const fetchImpl = vi.fn();
    vi.stubGlobal("fetch", fetchImpl);
    const req = new NextRequest(
      "http://localhost/api/scada/gates/waste-way/command-level",
      {
        method: "POST",
        headers: {
          authorization: "Bearer tok",
          "content-type": "application/json",
        },
        body: JSON.stringify({ targetValue: 2, confirmed: true }),
      },
    );
    const res = await routeModule.POST(req, {
      params: Promise.resolve({ id: "waste-way" }),
    });
    expect(res.status).toBe(503);
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  test("forwards valid POST when explicitly enabled", async () => {
    vi.stubEnv("SCADA_WEB_ALLOW_OPERATOR_COMMANDS", "true");
    const fetchImpl = vi.fn(async () =>
      Response.json({ status: "accepted", pending: true }, { status: 202 }),
    );
    vi.stubGlobal("fetch", fetchImpl);
    const req = new NextRequest(
      "http://localhost/api/scada/gates/waste-way/command-level",
      {
        method: "POST",
        headers: {
          authorization: "Bearer tok",
          "content-type": "application/json",
        },
        body: JSON.stringify({ targetValue: 2, confirmed: true }),
      },
    );
    const res = await routeModule.POST(req, {
      params: Promise.resolve({ id: "waste-way" }),
    });
    expect(res.status).toBe(202);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });
});
