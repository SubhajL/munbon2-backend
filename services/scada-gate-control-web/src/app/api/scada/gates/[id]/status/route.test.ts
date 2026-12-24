import { NextRequest } from "next/server";
import { afterEach, describe, expect, test, vi } from "vitest";
import * as routeModule from "./route";

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

describe("GET /api/scada/gates/[id]/status", () => {
  test("exports GET only", () => {
    expect(Object.keys(routeModule)).toEqual(["GET"]);
  });

  test("proxies encoded gateId status GET with async params", async () => {
    const fetchImpl = vi.fn(async () => Response.json({ id: "gate-2" }));
    vi.stubGlobal("fetch", fetchImpl);
    const req = new NextRequest(
      "http://localhost/api/scada/gates/gate-2/status",
      { headers: { authorization: "Bearer tok" } },
    );
    const res = await routeModule.GET(req, {
      params: Promise.resolve({ id: "gate-2" }),
    });
    expect(res.status).toBe(200);
    expect(res.headers.get("cache-control")).toBe("no-store");
    expect(res.headers.get("x-content-type-options")).toBe("nosniff");
    expect(fetchImpl).toHaveBeenCalledWith(
      "http://localhost:3030/api/gates/gate-2/status",
      expect.objectContaining({ method: "GET", cache: "no-store" }),
    );
  });
});
