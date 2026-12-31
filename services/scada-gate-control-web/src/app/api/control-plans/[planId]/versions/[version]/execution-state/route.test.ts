import { NextRequest } from "next/server";
import { afterEach, describe, expect, test, vi } from "vitest";
import * as routeModule from "./route";

const PLAN_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

describe("GET /api/control-plans/[planId]/versions/[version]/execution-state", () => {
  test("exports GET only", () => {
    expect(Object.keys(routeModule)).toEqual(["GET"]);
  });

  test("rejects unauthenticated requests with 401 and no-store", async () => {
    const fetchImpl = vi.fn();
    vi.stubGlobal("fetch", fetchImpl);
    const req = new NextRequest(
      `http://localhost/api/control-plans/${PLAN_ID}/versions/3/execution-state`,
    );
    const res = await routeModule.GET(req, {
      params: Promise.resolve({ planId: PLAN_ID, version: "3" }),
    });
    expect(res.status).toBe(401);
    expect(res.headers.get("cache-control")).toBe("no-store");
    expect(res.headers.get("x-content-type-options")).toBe("nosniff");
    expect(fetchImpl).not.toHaveBeenCalled();
  });
});
