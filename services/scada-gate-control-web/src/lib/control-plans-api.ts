/**
 * Read-only client for the water-planning BFF's control-plan projections (PR 6.5c).
 *
 * The operator dashboard inspects the scheduler's NON-COMMANDING shadow plans through the BFF —
 * there is no write/command method here by construction. Types mirror the BFF strict projections
 * (snake_case). Every read is `cache: "no-store"`: control-plane state must never be served stale
 * from a cache (mirrors the BFF's own "must not be cached" rule).
 */
export const BFF_BASE =
  process.env.NEXT_PUBLIC_BFF_BASE_URL ?? "http://localhost:3002";

export type LifecycleState =
  | "draft"
  | "under_review"
  | "approved_for_shadow"
  | "shadow_active"
  | "cancelled"
  | "superseded"
  | "invalidated";

export type ControlPlanSummary = {
  plan_id: string;
  plan_version: number;
  campaign_id: string;
  lifecycle_state: LifecycleState;
  approval_trust: boolean;
  horizon_start: string;
  horizon_end: string;
  requirement_run_id: string;
  requirement_version: number;
  input_content_hash: string;
  model_snapshot_id: string;
  model_release_content_hash: string;
  optimizer_status: "feasible" | "infeasible";
  prediction_status: "not_requested" | "completed" | "infeasible";
  prediction_run_id: string | null;
  prediction_response_sha256: string | null;
  created_by_subject: string;
  created_at: string;
};

export type ControlPlanListPage = {
  items: ControlPlanSummary[];
  next_cursor: string | null;
  projection_schema_version: 2;
};

export type PredictionMemberStatus = {
  member: "lower" | "nominal" | "upper";
  status: "completed" | "infeasible";
};

export type PredictionCoverage = {
  plan_id: string;
  plan_version: number;
  optimizer_status: "feasible" | "infeasible";
  prediction_status: "not_requested" | "completed" | "infeasible";
  prediction_run_id: string | null;
  prediction_member_statuses: PredictionMemberStatus[];
};

export type IntentTimelineEntry = {
  intent_id: string;
  canonical_gate_id: string;
  event_kind: "open" | "trim" | "close";
  event_sequence: number;
  not_before: string;
  deadline: string;
  execution_state: "pending" | "claimed" | "missed" | "invalidated";
  claimed_at: string | null;
  receipt_status: "validation_accepted" | "validation_rejected" | null;
  reason_code: string | null;
  validated_at: string | null;
  dispatched_at: string | null;
  receipt_content_sha256: string | null;
};

export type IntentTimeline = {
  plan_id: string;
  plan_version: number;
  intents: IntentTimelineEntry[];
};

export type ReadbackObservation = {
  canonical_gate_id: string;
  observed_level: number | null;
  expected_level: number;
  quality: string;
  verdict: "ok" | "mismatch" | "unavailable";
  reconciliation_mode: "observe" | "enforce";
  observed_at: string;
};

export type ReadbackObservations = {
  plan_id: string;
  plan_version: number;
  observations: ReadbackObservation[];
};

export type HoldEvent = {
  event_type: "held" | "resumed";
  worker_id: string | null;
  occurred_at: string;
};

export type ExecutionState = {
  plan_id: string;
  plan_version: number;
  is_held: boolean;
  hold_events: HoldEvent[];
};

export type ControlPlanDetailSnapshot = {
  plan_id: string;
  plan_version: number;
  lifecycle_state: LifecycleState;
  coverage: PredictionCoverage;
  timeline: IntentTimeline;
  observations: ReadbackObservations;
};

export class ControlPlanApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = "ControlPlanApiError";
  }
}

export type LifecycleHistory = {
  plan_id: string;
  plan_version: number;
  lifecycle_state: LifecycleState;
};

export type ControlPlansClientOptions = {
  baseUrl?: string;
  getToken?: () => string | undefined;
  /** Invoked once on a 401 to refresh the token; a returned token triggers a single retry. */
  onUnauthorized?: () => Promise<string | null>;
  fetchImpl?: typeof fetch;
};

export type ControlPlansClient = {
  listControlPlans(
    cursor?: string,
    limit?: number,
    signal?: AbortSignal,
  ): Promise<ControlPlanListPage>;
  getLifecycleHistory(
    planId: string,
    version: number,
    signal?: AbortSignal,
  ): Promise<LifecycleHistory>;
  getPredictionCoverage(
    planId: string,
    version: number,
    signal?: AbortSignal,
  ): Promise<PredictionCoverage>;
  getIntentTimeline(
    planId: string,
    version: number,
    signal?: AbortSignal,
  ): Promise<IntentTimeline>;
  getReadbackObservations(
    planId: string,
    version: number,
    signal?: AbortSignal,
  ): Promise<ReadbackObservations>;
  getExecutionState(
    planId: string,
    version: number,
    signal?: AbortSignal,
  ): Promise<ExecutionState>;
  getDetailSnapshot(
    planId: string,
    version: number,
    signal?: AbortSignal,
  ): Promise<ControlPlanDetailSnapshot>;
  getDetailExecutionState(
    planId: string,
    version: number,
    signal?: AbortSignal,
  ): Promise<ExecutionState>;
};

export function createControlPlansClient(
  opts: ControlPlansClientOptions = {},
): ControlPlansClient {
  const baseUrl = opts.baseUrl ?? BFF_BASE;
  const doFetch = opts.fetchImpl ?? fetch;

  const send = (
    url: string,
    bearer: string | undefined,
    signal?: AbortSignal,
  ): Promise<Response> =>
    doFetch(url, {
      // Control-plane reads are never cacheable — always the current shadow state.
      cache: "no-store",
      headers: bearer ? { authorization: `Bearer ${bearer}` } : {},
      ...(signal ? { signal } : {}),
    });

  async function getJson<T>(
    url: string,
    labelPath: string,
    signal?: AbortSignal,
  ): Promise<T> {
    let res = await send(url, opts.getToken?.(), signal);
    // On a 401 (expired in-memory token), refresh ONCE and retry — otherwise a long-open
    // polling dashboard would break permanently at token expiry.
    if (res.status === 401 && opts.onUnauthorized && !signal?.aborted) {
      const refreshed = await opts.onUnauthorized();
      if (refreshed && !signal?.aborted) res = await send(url, refreshed, signal);
    }
    if (!res.ok) {
      throw new ControlPlanApiError(
        `GET ${labelPath} failed (${res.status})`,
        res.status,
      );
    }
    return (await res.json()) as T;
  }

  const versioned = (planId: string, version: number, suffix: string): string =>
    `/api/v1/control-plans/${encodeURIComponent(planId)}/versions/${version}${suffix}`;

  const sameOriginVersioned = (
    planId: string,
    version: number,
    suffix: string,
  ): string =>
    `/api/control-plans/${encodeURIComponent(planId)}/versions/${version}${suffix}`;

  return {
    listControlPlans: (cursor, limit = 25, signal) => {
      const params = new URLSearchParams({ limit: String(limit) });
      if (cursor) params.set("cursor", cursor);
      const path = `/api/v1/control-plans?${params.toString()}`;
      return getJson<ControlPlanListPage>(`${baseUrl}${path}`, path, signal);
    },
    getLifecycleHistory: (planId, version, signal) => {
      const path = versioned(planId, version, "/lifecycle-history");
      return getJson<LifecycleHistory>(`${baseUrl}${path}`, path, signal);
    },
    getPredictionCoverage: (planId, version, signal) => {
      const path = versioned(planId, version, "/prediction-coverage");
      return getJson<PredictionCoverage>(`${baseUrl}${path}`, path, signal);
    },
    getIntentTimeline: (planId, version, signal) => {
      const path = versioned(planId, version, "/intent-timeline");
      return getJson<IntentTimeline>(`${baseUrl}${path}`, path, signal);
    },
    getReadbackObservations: (planId, version, signal) => {
      const path = versioned(planId, version, "/readback-observations");
      return getJson<ReadbackObservations>(`${baseUrl}${path}`, path, signal);
    },
    getExecutionState: (planId, version, signal) => {
      const path = versioned(planId, version, "/execution-state");
      return getJson<ExecutionState>(`${baseUrl}${path}`, path, signal);
    },
    getDetailSnapshot: (planId, version, signal) => {
      const path = sameOriginVersioned(planId, version, "/snapshot");
      return getJson<ControlPlanDetailSnapshot>(path, path, signal);
    },
    getDetailExecutionState: (planId, version, signal) => {
      const path = sameOriginVersioned(planId, version, "/execution-state");
      return getJson<ExecutionState>(path, path, signal);
    },
  };
}
