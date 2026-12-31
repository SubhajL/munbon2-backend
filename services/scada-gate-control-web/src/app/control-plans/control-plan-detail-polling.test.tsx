import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

const PLAN_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";

const h = vi.hoisted(() => ({
  planId: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
  version: "3",
  role: "admin" as "viewer" | "admin",
  fetchMock: vi.fn<typeof fetch>(),
}));

vi.mock("next/navigation", () => ({
  useParams: () => ({ planId: h.planId, version: h.version }),
}));
vi.mock("@/components/RequireAuth", () => ({
  RequireAuth: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock("@/components/AuthProvider", () => ({
  useAuth: () => ({
    getToken() {
      return "REDACTED";
    },
    refresh: async () => null,
    session: { user: { email: "admin@example.test", role: h.role } },
  }),
}));

import ControlPlanDetailPage from "./[planId]/versions/[version]/page";

const snapshotPayload = {
  plan_id: PLAN_ID,
  plan_version: 3,
  lifecycle_state: "shadow_active",
  coverage: {
    plan_id: PLAN_ID,
    plan_version: 3,
    optimizer_status: "feasible",
    prediction_status: "completed",
    prediction_run_id: null,
    prediction_member_statuses: [],
  },
  timeline: { plan_id: PLAN_ID, plan_version: 3, intents: [] },
  observations: { plan_id: PLAN_ID, plan_version: 3, observations: [] },
};

const executionStatePayload = {
  plan_id: PLAN_ID,
  plan_version: 3,
  is_held: false,
  hold_events: [],
};

const authorityPayload = {
  applicability: {
    plan_id: PLAN_ID,
    plan_version: 3,
    evaluated_at: "2026-07-21T02:00:00Z",
    lifecycle_state: "shadow_active",
    model_release_id: "model-r1",
    model_release_content_hash: "a".repeat(64),
    engine_descriptor_content_hash: "b".repeat(64),
    model_release_commandable: false,
    capability_release_id: "unconfigured",
    capability_hash: "0".repeat(64),
    capability_configured: false,
    capability_matches_outbox: false,
    scope: { schema_version: 1, gate_paths: [] },
    flow_lower_exclusive_m3s: 0,
    flow_upper_inclusive_m3s: 0,
    initialization: { kind: "dry" },
    maximum_continuous_open_seconds: 1,
    maximum_intermediate_trims: 0,
    outbox_intent_count: 0,
    accepted_receipt_intent_count: 0,
    matching_receipt_intent_count: 0,
    receipt_coverage_complete: false,
    existing_grant_status: "active",
    existing_grant_id: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
    blockers: ["noncommandable_release"],
    can_grant: false,
  },
  grant: {
    grant_id: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
    plan_id: PLAN_ID,
    plan_version: 3,
    status: "active",
    effective_expires_at: "2026-07-21T12:00:00Z",
    model_release_id: "model-r1",
    model_release_content_hash: "a".repeat(64),
    engine_descriptor_content_hash: "b".repeat(64),
    capability_release_id: "unconfigured",
    capability_hash: "0".repeat(64),
    grant_content_sha256: "d".repeat(64),
    events: [
      {
        event_sequence: 1,
        event_type: "granted",
        effective_expires_at: "2026-07-21T12:00:00Z",
        actor_subject: "admin-1",
        reason: "pilot",
        occurred_at: "2026-07-21T02:00:00Z",
      },
    ],
  },
  scada: {
    available: false,
    healthy: false,
    capability_release_id: null,
    capability_hash: null,
    matches_scheduler: false,
  },
};

beforeEach(() => {
  vi.useFakeTimers();
  h.planId = PLAN_ID;
  h.version = "3";
  h.role = "admin";
  h.fetchMock.mockReset();
  vi.stubGlobal("fetch", h.fetchMock);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("ControlPlanDetailPage real polling and fan-out collapse", () => {
  test("polls one same-origin snapshot GET instead of four direct BFF projections per tick", async () => {
    h.fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url === `/api/control-plans/${PLAN_ID}/versions/3/snapshot`)
        return Response.json(snapshotPayload);
      if (url === `/api/control-plans/${PLAN_ID}/versions/3/execution-state`)
        return Response.json(executionStatePayload);
      if (url === `/api/control-authority?planId=${PLAN_ID}&planVersion=3`)
        return Response.json(authorityPayload);
      throw new Error(`unexpected request ${url}`);
    });

    render(<ControlPlanDetailPage />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(screen.getByTestId("lifecycle-state")).toHaveTextContent(
      "shadow_active",
    );
    const urls = h.fetchMock.mock.calls.map(([u]) => String(u)).sort();
    expect(urls).toEqual([
      `/api/control-authority?planId=${PLAN_ID}&planVersion=3`,
      `/api/control-plans/${PLAN_ID}/versions/3/execution-state`,
      `/api/control-plans/${PLAN_ID}/versions/3/snapshot`,
    ]);

    // Advancing one full poll interval fires exactly one more snapshot, execution-state, and authority GET.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(h.fetchMock).toHaveBeenCalledTimes(6);
  });

  test("normalizes valid uppercase route UUID so authority panel and Hold/Revoke remain enabled", async () => {
    h.planId = PLAN_ID.toUpperCase();
    h.fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url === `/api/control-plans/${PLAN_ID}/versions/3/snapshot`)
        return Response.json(snapshotPayload);
      if (url === `/api/control-plans/${PLAN_ID}/versions/3/execution-state`)
        return Response.json(executionStatePayload);
      if (url === `/api/control-authority?planId=${PLAN_ID}&planVersion=3`)
        return Response.json(authorityPayload);
      throw new Error(`unexpected request ${url}`);
    });

    render(<ControlPlanDetailPage />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(screen.getByRole("button", { name: /hold plan/i })).toBeEnabled();
    expect(
      screen.getByRole("button", { name: /revoke authority/i }),
    ).toBeEnabled();
  });

  test("aborts stalled execution-state sibling when authority read fails in the composite poll", async () => {
    let executionSignal: AbortSignal | undefined;
    h.fetchMock.mockImplementation((input, init) => {
      const url = String(input);
      if (url === `/api/control-plans/${PLAN_ID}/versions/3/snapshot`)
        return Promise.resolve(Response.json(snapshotPayload));
      if (url === `/api/control-authority?planId=${PLAN_ID}&planVersion=3`)
        return Promise.resolve(
          Response.json({ error: "scheduler unavailable" }, { status: 503 }),
        );
      if (url === `/api/control-plans/${PLAN_ID}/versions/3/execution-state`) {
        executionSignal = init?.signal ?? undefined;
        return new Promise<Response>(() => {});
      }
      throw new Error(`unexpected request ${url}`);
    });

    render(<ControlPlanDetailPage />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(executionSignal?.aborted).toBe(true);
  });

  test("informational snapshot failure preserves Hold and Revoke controls from independent authority polling", async () => {
    h.fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url === `/api/control-plans/${PLAN_ID}/versions/3/snapshot`)
        return Response.json({ error: "readback failed" }, { status: 503 });
      if (url === `/api/control-plans/${PLAN_ID}/versions/3/execution-state`)
        return Response.json(executionStatePayload);
      if (url === `/api/control-authority?planId=${PLAN_ID}&planVersion=3`)
        return Response.json(authorityPayload);
      throw new Error(`unexpected request ${url}`);
    });

    render(<ControlPlanDetailPage />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(screen.getByRole("button", { name: /hold plan/i })).toBeEnabled();
    expect(
      screen.getByRole("button", { name: /revoke authority/i }),
    ).toBeEnabled();
  });

  test.each([
    ["not-a-uuid", "3"],
    [PLAN_ID, "0"],
    [PLAN_ID, "-1"],
    [PLAN_ID, "1.5"],
    [PLAN_ID, "0x1"],
    [PLAN_ID, "1e2"],
    [PLAN_ID, "03"],
  ])(
    "invalid route parameters (%s, %s) disable both polls with zero requests",
    async (planId, version) => {
      h.planId = planId;
      h.version = version;
      render(<ControlPlanDetailPage />);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10_000);
      });
      expect(screen.getByRole("alert")).toBeInTheDocument();
      expect(h.fetchMock).not.toHaveBeenCalled();
    },
  );

  test("unmounting aborts in-flight snapshot, execution-state, and authority requests", async () => {
    const signals: AbortSignal[] = [];
    h.fetchMock.mockImplementation((_input, init) => {
      if (init?.signal) signals.push(init.signal);
      return new Promise<Response>(() => {});
    });

    const { unmount } = render(<ControlPlanDetailPage />);
    expect(signals).toHaveLength(3);
    expect(signals.every((s) => !s.aborted)).toBe(true);

    unmount();
    expect(signals.every((s) => s.aborted)).toBe(true);
  });
});
