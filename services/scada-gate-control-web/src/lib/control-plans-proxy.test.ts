import { NextRequest } from "next/server";
import { afterEach, describe, expect, test, vi } from "vitest";
import {
  proxyControlPlanExecutionState,
  proxyControlPlanSnapshot,
} from "./control-plans-proxy";

const PLAN_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const OTHER_PLAN_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";

function validLifecycle(planId = PLAN_ID, planVersion = 3) {
  return {
    plan_id: planId,
    plan_version: planVersion,
    lifecycle_state: "shadow_active",
    created_by_subject: "operator-1",
    created_at: "2026-07-20T00:00:00Z",
    transitions: [],
  };
}

function validCoverage(planId = PLAN_ID, planVersion = 3) {
  return {
    plan_id: planId,
    plan_version: planVersion,
    // Extra BFF lineage fields MUST be tolerated (not rejected by exact-key check).
    campaign_id: "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
    requirement_run_id: "dddddddd-dddd-4ddd-8ddd-dddddddddddd",
    requirement_version: 2,
    model_snapshot_id: "snap-1",
    model_release_id: "rel-1",
    model_release_content_hash: "a".repeat(64),
    input_content_hash: "b".repeat(64),
    draft_content_hash: "c".repeat(64),
    optimizer_status: "feasible",
    prediction_status: "completed",
    prediction_run_id: "run-1",
    prediction_member_statuses: [
      { member: "lower", status: "completed" },
      { member: "nominal", status: "completed" },
      { member: "upper", status: "infeasible" },
    ],
  };
}

function validTimeline(planId = PLAN_ID, planVersion = 3) {
  return {
    plan_id: planId,
    plan_version: planVersion,
    intents: [
      {
        intent_id: "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee",
        canonical_gate_id: "M(0,0;1,0)",
        event_kind: "open",
        event_sequence: 1,
        not_before: "2026-07-20T06:00:00Z",
        deadline: "2026-07-20T12:00:00Z",
        execution_state: "claimed",
        claimed_at: "2026-07-20T06:05:00Z",
        receipt_status: "validation_accepted",
        reason_code: null,
        validated_at: "2026-07-20T06:05:01Z",
        dispatched_at: "2026-07-20T06:05:00Z",
        receipt_content_sha256: "d".repeat(64),
      },
    ],
  };
}

function validObservations(planId = PLAN_ID, planVersion = 3) {
  return {
    plan_id: planId,
    plan_version: planVersion,
    observations: [
      {
        canonical_gate_id: "M(0,0;1,0)",
        observed_level: null,
        expected_level: 3,
        quality: "unavailable",
        verdict: "unavailable",
        reconciliation_mode: "observe",
        observed_at: "2026-07-20T06:10:00Z",
      },
    ],
  };
}

function validExecutionState(planId = PLAN_ID, planVersion = 3) {
  return {
    plan_id: planId,
    plan_version: planVersion,
    is_held: true,
    hold_events: [
      {
        event_type: "held",
        worker_id: "readback-reconciler",
        occurred_at: "2026-07-20T06:12:00Z",
      },
    ],
  };
}

function streamJsonResponse(chunks: readonly Uint8Array[]): Response {
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(chunk);
      controller.close();
    },
  });
  return new Response(body, {
    status: 200,
    headers: { "content-type": "application/json" },
  });
}

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

describe("proxyControlPlanSnapshot", () => {
  test("aggregates exactly the four fixed informational BFF GETs with no-store and nosniff", async () => {
    vi.stubEnv("BFF_WATER_PLANNING_URL", "http://bff.internal:3002");
    const fetchImpl = vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) => {
      void _init;
      const url = String(input);
      if (url.endsWith("/lifecycle-history"))
        return Response.json(validLifecycle());
      if (url.endsWith("/prediction-coverage"))
        return Response.json(validCoverage());
      if (url.endsWith("/intent-timeline"))
        return Response.json(validTimeline());
      if (url.endsWith("/readback-observations"))
        return Response.json(validObservations());
      throw new Error(`unexpected fetch ${url}`);
    });
    vi.stubGlobal("fetch", fetchImpl);

    const req = new NextRequest(
      `http://localhost/api/control-plans/${PLAN_ID}/versions/3/snapshot`,
      { headers: { authorization: "Bearer REDACTED" } },
    );
    const res = await proxyControlPlanSnapshot(req, PLAN_ID, "3");

    expect(res.status).toBe(200);
    expect(res.headers.get("cache-control")).toBe("no-store");
    expect(res.headers.get("x-content-type-options")).toBe("nosniff");
    expect(fetchImpl).toHaveBeenCalledTimes(4);

    const calledUrls = fetchImpl.mock.calls.map(([u]) => String(u)).sort();
    expect(calledUrls).toEqual([
      `http://bff.internal:3002/api/v1/control-plans/${PLAN_ID}/versions/3/intent-timeline`,
      `http://bff.internal:3002/api/v1/control-plans/${PLAN_ID}/versions/3/lifecycle-history`,
      `http://bff.internal:3002/api/v1/control-plans/${PLAN_ID}/versions/3/prediction-coverage`,
      `http://bff.internal:3002/api/v1/control-plans/${PLAN_ID}/versions/3/readback-observations`,
    ]);
    for (const [, init] of fetchImpl.mock.calls) {
      expect(init).toMatchObject({
        method: "GET",
        cache: "no-store",
        redirect: "error",
        headers: { authorization: "Bearer REDACTED" },
        signal: expect.any(AbortSignal),
      });
    }

    const body = await res.json();
    expect(body).toEqual({
      plan_id: PLAN_ID,
      plan_version: 3,
      lifecycle_state: "shadow_active",
      coverage: {
        plan_id: PLAN_ID,
        plan_version: 3,
        optimizer_status: "feasible",
        prediction_status: "completed",
        prediction_run_id: "run-1",
        prediction_member_statuses: [
          { member: "lower", status: "completed" },
          { member: "nominal", status: "completed" },
          { member: "upper", status: "infeasible" },
        ],
      },
      timeline: validTimeline(),
      observations: validObservations(),
    });
  });

  test("rejects missing bearer (401) and malformed planId or raw version (400) before fetching", async () => {
    const fetchImpl = vi.fn();
    vi.stubGlobal("fetch", fetchImpl);

    const noAuth = new NextRequest(
      `http://localhost/api/control-plans/${PLAN_ID}/versions/3/snapshot`,
    );
    expect((await proxyControlPlanSnapshot(noAuth, PLAN_ID, "3")).status).toBe(
      401,
    );

    for (const [id, ver] of [
      ["not-a-uuid", "3"],
      [PLAN_ID, "0"],
      [PLAN_ID, "-1"],
      [PLAN_ID, "1.5"],
      [PLAN_ID, "0x1"],
      [PLAN_ID, "1e2"],
      [PLAN_ID, "03"],
      [PLAN_ID, "9007199254740993"],
    ] as const) {
      const req = new NextRequest(
        `http://localhost/api/control-plans/${id}/versions/${ver}/snapshot`,
        { headers: { authorization: "Bearer REDACTED" } },
      );
      expect((await proxyControlPlanSnapshot(req, id, ver)).status).toBe(400);
    }
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  test("rejects mismatched plan identity or malformed nested projection with 502", async () => {
    const cases: Array<{
      label: string;
      overridePath: string;
      body: unknown;
    }> = [
      {
        label: "mismatched plan_id in observations",
        overridePath: "/readback-observations",
        body: validObservations(OTHER_PLAN_ID, 3),
      },
      {
        label: "mismatched plan_version in timeline",
        overridePath: "/intent-timeline",
        body: validTimeline(PLAN_ID, 4),
      },
      {
        label: "missing intents array",
        overridePath: "/intent-timeline",
        body: { plan_id: PLAN_ID, plan_version: 3, intents: null },
      },
      {
        label: "invalid lifecycle_state",
        overridePath: "/lifecycle-history",
        body: {
          plan_id: PLAN_ID,
          plan_version: 3,
          lifecycle_state: "bogus_state",
        },
      },
      {
        label: "malformed observation entry",
        overridePath: "/readback-observations",
        body: {
          plan_id: PLAN_ID,
          plan_version: 3,
          observations: [{ canonical_gate_id: "G1", verdict: "unknown" }],
        },
      },
      {
        label: "malformed prediction member",
        overridePath: "/prediction-coverage",
        body: {
          ...validCoverage(),
          prediction_member_statuses: [{ member: "bogus", status: "completed" }],
        },
      },
      {
        label: "fractional observed_level",
        overridePath: "/readback-observations",
        body: {
          plan_id: PLAN_ID,
          plan_version: 3,
          observations: [
            {
              ...validObservations().observations[0],
              observed_level: 2.5,
            },
          ],
        },
      },
      {
        label: "invalid observation timestamp",
        overridePath: "/readback-observations",
        body: {
          plan_id: PLAN_ID,
          plan_version: 3,
          observations: [
            {
              ...validObservations().observations[0],
              observed_at: "not-a-timestamp",
            },
          ],
        },
      },
      {
        label: "non-UUID intent_id",
        overridePath: "/intent-timeline",
        body: {
          plan_id: PLAN_ID,
          plan_version: 3,
          intents: [
            {
              ...validTimeline().intents[0],
              intent_id: "not-a-uuid",
            },
          ],
        },
      },
      {
        label: "arbitrary reason_code",
        overridePath: "/intent-timeline",
        body: {
          plan_id: PLAN_ID,
          plan_version: 3,
          intents: [
            {
              ...validTimeline().intents[0],
              reason_code: "bogus_reason",
            },
          ],
        },
      },
      {
        label: "observations exceeding 1000 cap",
        overridePath: "/readback-observations",
        body: {
          plan_id: PLAN_ID,
          plan_version: 3,
          observations: Array.from({ length: 1001 }, () => ({
            ...validObservations().observations[0],
          })),
        },
      },
    ];

    for (const c of cases) {
      vi.stubGlobal(
        "fetch",
        vi.fn(async (input: RequestInfo | URL) => {
          const url = String(input);
          if (url.endsWith(c.overridePath)) return Response.json(c.body);
          if (url.endsWith("/lifecycle-history"))
            return Response.json(validLifecycle());
          if (url.endsWith("/prediction-coverage"))
            return Response.json(validCoverage());
          if (url.endsWith("/intent-timeline"))
            return Response.json(validTimeline());
          return Response.json(validObservations());
        }),
      );
      const req = new NextRequest(
        `http://localhost/api/control-plans/${PLAN_ID}/versions/3/snapshot`,
        { headers: { authorization: "Bearer REDACTED" } },
      );
      const res = await proxyControlPlanSnapshot(req, PLAN_ID, "3");
      expect(res.status, c.label).toBe(502);
    }
  });

  test("rejects oversized streamed response, invalid UTF-8, and bad BFF URL without leaking origin", async () => {
    vi.stubEnv("BFF_WATER_PLANNING_URL", "http://secret-bff.internal:3002");

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/readback-observations")) {
          return streamJsonResponse([
            new TextEncoder().encode(
              JSON.stringify({ pad: "x".repeat(262_144) }),
            ),
          ]);
        }
        if (url.endsWith("/lifecycle-history"))
          return Response.json(validLifecycle());
        if (url.endsWith("/prediction-coverage"))
          return Response.json(validCoverage());
        return Response.json(validTimeline());
      }),
    );
    const req1 = new NextRequest(
      `http://localhost/api/control-plans/${PLAN_ID}/versions/3/snapshot`,
      { headers: { authorization: "Bearer REDACTED" } },
    );
    const res1 = await proxyControlPlanSnapshot(req1, PLAN_ID, "3");
    expect(res1.status).toBe(503);
    expect(await res1.text()).not.toContain("secret-bff.internal");

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/intent-timeline")) {
          return streamJsonResponse([new Uint8Array([0xff, 0xfe])]);
        }
        if (url.endsWith("/lifecycle-history"))
          return Response.json(validLifecycle());
        if (url.endsWith("/prediction-coverage"))
          return Response.json(validCoverage());
        return Response.json(validObservations());
      }),
    );
    const req2 = new NextRequest(
      `http://localhost/api/control-plans/${PLAN_ID}/versions/3/snapshot`,
      { headers: { authorization: "Bearer REDACTED" } },
    );
    expect((await proxyControlPlanSnapshot(req2, PLAN_ID, "3")).status).toBe(
      502,
    );

    vi.stubEnv("BFF_WATER_PLANNING_URL", "http://bff.internal:3002/path");
    const fetchBadEnv = vi.fn();
    vi.stubGlobal("fetch", fetchBadEnv);
    const req3 = new NextRequest(
      `http://localhost/api/control-plans/${PLAN_ID}/versions/3/snapshot`,
      { headers: { authorization: "Bearer REDACTED" } },
    );
    expect((await proxyControlPlanSnapshot(req3, PLAN_ID, "3")).status).toBe(
      503,
    );
    expect(fetchBadEnv).not.toHaveBeenCalled();
  });

  test("applies deterministic error precedence regardless of staggered arrival order and preserves upstream 502", async () => {
    const wait = (ms: number, signal?: AbortSignal | null) =>
      new Promise<void>((resolve, reject) => {
        if (signal?.aborted) {
          reject(new DOMException("Aborted", "AbortError"));
          return;
        }
        const t = setTimeout(resolve, ms);
        signal?.addEventListener(
          "abort",
          () => {
            clearTimeout(t);
            reject(new DOMException("Aborted", "AbortError"));
          },
          { once: true },
        );
      });

    // 503 arrives immediately, 401 arrives later -> 401 MUST still win.
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/lifecycle-history"))
          return Response.json({ error: "down" }, { status: 503 });
        if (url.endsWith("/prediction-coverage")) {
          await wait(15, init?.signal);
          return Response.json({ error: "unauthorized" }, { status: 401 });
        }
        await wait(25, init?.signal);
        return Response.json({ error: "down" }, { status: 503 });
      }),
    );
    const req1 = new NextRequest(
      `http://localhost/api/control-plans/${PLAN_ID}/versions/3/snapshot`,
      { headers: { authorization: "Bearer REDACTED" } },
    );
    expect((await proxyControlPlanSnapshot(req1, PLAN_ID, "3")).status).toBe(
      401,
    );

    // 404 arrives immediately, 403 arrives later -> 403 MUST win.
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/lifecycle-history"))
          return Response.json({ error: "missing" }, { status: 404 });
        if (url.endsWith("/prediction-coverage")) {
          await wait(15, init?.signal);
          return Response.json({ error: "forbidden" }, { status: 403 });
        }
        return Response.json(
          url.endsWith("/intent-timeline")
            ? validTimeline()
            : validObservations(),
        );
      }),
    );
    const req2 = new NextRequest(
      `http://localhost/api/control-plans/${PLAN_ID}/versions/3/snapshot`,
      { headers: { authorization: "Bearer REDACTED" } },
    );
    expect((await proxyControlPlanSnapshot(req2, PLAN_ID, "3")).status).toBe(
      403,
    );

    // Upstream 502 preserved over 503.
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/lifecycle-history"))
          return Response.json({ error: "bad gateway" }, { status: 502 });
        return Response.json({ error: "down" }, { status: 503 });
      }),
    );
    const req3 = new NextRequest(
      `http://localhost/api/control-plans/${PLAN_ID}/versions/3/snapshot`,
      { headers: { authorization: "Bearer REDACTED" } },
    );
    expect((await proxyControlPlanSnapshot(req3, PLAN_ID, "3")).status).toBe(
      502,
    );
  });

  test("rejects aggregate snapshot exceeding 262,144 UTF-8 bytes even when each upstream response fits", async () => {
    const bigQuality = "q".repeat(150);
    const manyObservations = Array.from({ length: 900 }, (_, i) => ({
      canonical_gate_id: `M(0,${i};1,${i})`,
      observed_level: 1,
      expected_level: 2,
      quality: bigQuality,
      verdict: "ok",
      reconciliation_mode: "observe",
      observed_at: "2026-07-20T06:10:00Z",
    }));
    const manyIntents = Array.from({ length: 400 }, (_, i) => ({
      ...validTimeline().intents[0],
      event_sequence: i + 1,
    }));

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/lifecycle-history"))
          return Response.json(validLifecycle());
        if (url.endsWith("/prediction-coverage"))
          return Response.json(validCoverage());
        if (url.endsWith("/intent-timeline"))
          return Response.json({
            plan_id: PLAN_ID,
            plan_version: 3,
            intents: manyIntents,
          });
        return Response.json({
          plan_id: PLAN_ID,
          plan_version: 3,
          observations: manyObservations,
        });
      }),
    );
    const req = new NextRequest(
      `http://localhost/api/control-plans/${PLAN_ID}/versions/3/snapshot`,
      { headers: { authorization: "Bearer REDACTED" } },
    );
    expect((await proxyControlPlanSnapshot(req, PLAN_ID, "3")).status).toBe(
      503,
    );
  });
});

describe("proxyControlPlanExecutionState", () => {
  test("proxies execution-state from the same BFF origin and validates plan identity", async () => {
    vi.stubEnv("BFF_WATER_PLANNING_URL", "http://bff.internal:3002");
    const fetchImpl = vi.fn(async () => Response.json(validExecutionState()));
    vi.stubGlobal("fetch", fetchImpl);

    const req = new NextRequest(
      `http://localhost/api/control-plans/${PLAN_ID}/versions/3/execution-state`,
      { headers: { authorization: "Bearer REDACTED" } },
    );
    const res = await proxyControlPlanExecutionState(req, PLAN_ID, "3");

    expect(res.status).toBe(200);
    expect(res.headers.get("cache-control")).toBe("no-store");
    expect(res.headers.get("x-content-type-options")).toBe("nosniff");
    expect(fetchImpl).toHaveBeenCalledWith(
      `http://bff.internal:3002/api/v1/control-plans/${PLAN_ID}/versions/3/execution-state`,
      expect.objectContaining({
        method: "GET",
        cache: "no-store",
        redirect: "error",
      }),
    );
    await expect(res.json()).resolves.toEqual(validExecutionState());
  });

  test("rejects mismatched execution-state identity and invalid hold_events timestamp with 502", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => Response.json(validExecutionState(OTHER_PLAN_ID, 3))),
    );
    const req = new NextRequest(
      `http://localhost/api/control-plans/${PLAN_ID}/versions/3/execution-state`,
      { headers: { authorization: "Bearer REDACTED" } },
    );
    expect(
      (await proxyControlPlanExecutionState(req, PLAN_ID, "3")).status,
    ).toBe(502);

    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        Response.json({
          ...validExecutionState(),
          hold_events: [
            {
              event_type: "held",
              worker_id: "w1",
              occurred_at: "invalid-date",
            },
          ],
        }),
      ),
    );
    expect(
      (await proxyControlPlanExecutionState(req, PLAN_ID, "3")).status,
    ).toBe(502);
  });
});
