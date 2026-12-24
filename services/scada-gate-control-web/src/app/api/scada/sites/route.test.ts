import { NextRequest } from "next/server";
import { afterEach, describe, expect, test, vi } from "vitest";
import * as routeModule from "./route";

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

describe("GET /api/scada/sites", () => {
  test("exports GET only", () => {
    expect(Object.keys(routeModule)).toEqual(["GET"]);
  });

  test("proxies GET /api/sites with Bearer auth and security headers", async () => {
    const fetchImpl = vi.fn(async () =>
      Response.json([{ id: "waste-way", name: "Waste Way" }]),
    );
    vi.stubGlobal("fetch", fetchImpl);
    const req = new NextRequest("http://localhost/api/scada/sites", {
      headers: { authorization: "Bearer tok" },
    });
    const res = await routeModule.GET(req);
    expect(res.status).toBe(200);
    expect(res.headers.get("cache-control")).toBe("no-store");
    expect(res.headers.get("x-content-type-options")).toBe("nosniff");
    expect(fetchImpl).toHaveBeenCalledWith(
      "http://localhost:3030/api/sites",
      expect.objectContaining({ method: "GET", cache: "no-store" }),
    );
  });
});
