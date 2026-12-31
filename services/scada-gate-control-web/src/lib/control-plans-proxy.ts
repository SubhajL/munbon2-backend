import { NextResponse, type NextRequest } from "next/server";
import type {
  ControlPlanDetailSnapshot,
  ExecutionState,
  HoldEvent,
  IntentTimeline,
  IntentTimelineEntry,
  LifecycleState,
  PredictionCoverage,
  PredictionMemberStatus,
  ReadbackObservation,
  ReadbackObservations,
} from "./control-plans-api";

const UUID =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const POSITIVE_DECIMAL_INT = /^[1-9]\d*$/;
const ISO_DATETIME =
  /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/;
const UPSTREAM_TIMEOUT_MS = 5_000;
const MAX_RESPONSE_BYTES = 262_144;
const MAX_OBSERVATIONS = 1_000;
const SECURITY_HEADERS = {
  "Cache-Control": "no-store",
  "X-Content-Type-Options": "nosniff",
} as const;

const LIFECYCLE_STATES = new Set<LifecycleState>([
  "draft",
  "under_review",
  "approved_for_shadow",
  "shadow_active",
  "cancelled",
  "superseded",
  "invalidated",
]);
const OPTIMIZER_STATUSES = new Set(["feasible", "infeasible"]);
const PREDICTION_STATUSES = new Set([
  "not_requested",
  "completed",
  "infeasible",
]);
const MEMBER_NAMES = new Set(["lower", "nominal", "upper"]);
const MEMBER_STATUSES = new Set(["completed", "infeasible"]);
const EVENT_KINDS = new Set(["open", "trim", "close"]);
const EXECUTION_STATES = new Set([
  "pending",
  "claimed",
  "missed",
  "invalidated",
]);
const RECEIPT_STATUSES = new Set([
  "validation_accepted",
  "validation_rejected",
]);
const REJECTION_REASONS = new Set([
  "schema_invalid",
  "capability_mismatch",
  "target_invalid",
  "not_before_violation",
  "deadline_expired",
  "lineage_mismatch",
  "freshness_failed",
  "idempotency_conflict",
]);
const VERDICTS = new Set(["ok", "mismatch", "unavailable"]);
const RECONCILIATION_MODES = new Set(["observe", "enforce"]);
const HOLD_EVENT_TYPES = new Set(["held", "resumed"]);

type ErrorStatus = 401 | 403 | 404 | 502 | 503;

type ParsedOutcome<T> =
  | { readonly ok: true; readonly data: T }
  | { readonly ok: false; readonly status: ErrorStatus };

function noStoreJson(body: unknown, status: number): NextResponse {
  return NextResponse.json(body, { status, headers: SECURITY_HEADERS });
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isNullableString(value: unknown): value is string | null {
  return value === null || typeof value === "string";
}

function isIsoDatetime(value: unknown): value is string {
  return (
    typeof value === "string" &&
    ISO_DATETIME.test(value) &&
    !Number.isNaN(Date.parse(value))
  );
}

function isNullableIsoDatetime(value: unknown): value is string | null {
  return value === null || isIsoDatetime(value);
}

function hasControlChar(value: string): boolean {
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (code <= 0x1f || (code >= 0x7f && code <= 0x9f)) return true;
  }
  return false;
}

function accessToken(request: NextRequest): string | null {
  const authorization = request.headers.get("authorization");
  if (!authorization) return null;
  const parts = authorization.split(" ");
  if (parts.length !== 2) return null;
  const [scheme, bearer] = parts;
  if (
    scheme.toLowerCase() !== "bearer" ||
    !bearer ||
    /\s/.test(bearer) ||
    hasControlChar(bearer)
  ) {
    return null;
  }
  return bearer;
}

function mediaTypeEssence(header: string | null): string | null {
  if (!header) return null;
  const essence = header.split(";")[0]?.trim().toLowerCase();
  return essence || null;
}

function contentLengthExceeds(header: string | null, limit: number): boolean {
  if (!header) return false;
  const trimmed = header.trim();
  if (!/^\d+$/.test(trimmed)) return false;
  const parsed = Number(trimmed);
  return !Number.isSafeInteger(parsed) || parsed > limit;
}

function bffBaseUrl(): string {
  const configured =
    process.env.BFF_WATER_PLANNING_URL ??
    process.env.NEXT_PUBLIC_BFF_BASE_URL ??
    "http://localhost:3002";
  if (!/^https?:\/\/[^/?#@\\\s\x00-\x1f\x7f-\x9f]+\/?$/i.test(configured)) {
    throw new Error("BFF_WATER_PLANNING_URL must be host-only");
  }
  const url = new URL(configured);
  if (
    !["http:", "https:"].includes(url.protocol) ||
    url.pathname !== "/" ||
    url.search ||
    url.hash ||
    url.username ||
    url.password
  ) {
    throw new Error("BFF_WATER_PLANNING_URL must be host-only");
  }
  return url.origin;
}

function parseParams(
  rawPlanId: string,
  rawVersion: string,
): { planId: string; planVersion: number } | null {
  if (!UUID.test(rawPlanId) || !POSITIVE_DECIMAL_INT.test(rawVersion)) {
    return null;
  }
  const planVersion = Number(rawVersion);
  if (!Number.isSafeInteger(planVersion) || planVersion <= 0) return null;
  return { planId: rawPlanId.toLowerCase(), planVersion };
}

async function readBoundedBytes(
  response: Response,
  maxBytes: number,
): Promise<Uint8Array | "too_large" | "read_error"> {
  if (contentLengthExceeds(response.headers.get("content-length"), maxBytes)) {
    if (response.body) void response.body.cancel().catch(() => undefined);
    return "too_large";
  }
  if (!response.body) {
    try {
      const bytes = new Uint8Array(await response.arrayBuffer());
      return bytes.byteLength > maxBytes ? "too_large" : bytes;
    } catch {
      return "read_error";
    }
  }
  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  try {
    while (true) {
      const chunk = await reader.read();
      if (chunk.done) break;
      total += chunk.value.byteLength;
      if (total > maxBytes) {
        void reader.cancel().catch(() => undefined);
        return "too_large";
      }
      chunks.push(chunk.value);
    }
  } catch {
    return "read_error";
  } finally {
    reader.releaseLock();
  }
  const merged = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    merged.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return merged;
}

async function fetchBffProjection<T>(
  url: string,
  bearer: string,
  parse: (raw: unknown) => T | null,
  signals: readonly AbortSignal[],
): Promise<ParsedOutcome<T>> {
  const signal = AbortSignal.any([
    ...signals,
    AbortSignal.timeout(UPSTREAM_TIMEOUT_MS),
  ]);
  let response: Response;
  try {
    response = await fetch(url, {
      method: "GET",
      cache: "no-store",
      redirect: "error",
      headers: { authorization: `Bearer ${bearer}` },
      signal,
    });
  } catch {
    return { ok: false, status: 503 };
  }

  if (
    response.status === 401 ||
    response.status === 403 ||
    response.status === 404 ||
    response.status === 502
  ) {
    if (response.body) void response.body.cancel().catch(() => undefined);
    return { ok: false, status: response.status };
  }
  if (!response.ok) {
    if (response.body) void response.body.cancel().catch(() => undefined);
    return { ok: false, status: 503 };
  }
  if (
    mediaTypeEssence(response.headers.get("content-type")) !==
    "application/json"
  ) {
    if (response.body) void response.body.cancel().catch(() => undefined);
    return { ok: false, status: 502 };
  }
  const bytes = await readBoundedBytes(response, MAX_RESPONSE_BYTES);
  if (bytes === "too_large" || bytes === "read_error") {
    return { ok: false, status: 503 };
  }
  let raw: unknown;
  try {
    const decoded = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
    raw = JSON.parse(decoded) as unknown;
  } catch {
    return { ok: false, status: 502 };
  }
  const parsed = parse(raw);
  if (parsed === null) return { ok: false, status: 502 };
  return { ok: true, data: parsed };
}

function matchesIdentity(
  body: Record<string, unknown>,
  planId: string,
  planVersion: number,
): boolean {
  return (
    typeof body.plan_id === "string" &&
    UUID.test(body.plan_id) &&
    body.plan_id.toLowerCase() === planId.toLowerCase() &&
    body.plan_version === planVersion
  );
}

function parseLifecycleState(
  raw: unknown,
  planId: string,
  planVersion: number,
): LifecycleState | null {
  if (!isPlainObject(raw) || !matchesIdentity(raw, planId, planVersion)) {
    return null;
  }
  if (
    typeof raw.lifecycle_state !== "string" ||
    !LIFECYCLE_STATES.has(raw.lifecycle_state as LifecycleState)
  ) {
    return null;
  }
  return raw.lifecycle_state as LifecycleState;
}

function parsePredictionCoverage(
  raw: unknown,
  planId: string,
  planVersion: number,
): PredictionCoverage | null {
  if (!isPlainObject(raw) || !matchesIdentity(raw, planId, planVersion)) {
    return null;
  }
  if (
    typeof raw.optimizer_status !== "string" ||
    !OPTIMIZER_STATUSES.has(raw.optimizer_status) ||
    typeof raw.prediction_status !== "string" ||
    !PREDICTION_STATUSES.has(raw.prediction_status) ||
    !isNullableString(raw.prediction_run_id) ||
    !Array.isArray(raw.prediction_member_statuses)
  ) {
    return null;
  }
  const members: PredictionMemberStatus[] = [];
  for (const entry of raw.prediction_member_statuses) {
    if (
      !isPlainObject(entry) ||
      typeof entry.member !== "string" ||
      !MEMBER_NAMES.has(entry.member) ||
      typeof entry.status !== "string" ||
      !MEMBER_STATUSES.has(entry.status)
    ) {
      return null;
    }
    members.push({
      member: entry.member as PredictionMemberStatus["member"],
      status: entry.status as PredictionMemberStatus["status"],
    });
  }
  return {
    plan_id: (raw.plan_id as string).toLowerCase(),
    plan_version: planVersion,
    optimizer_status:
      raw.optimizer_status as PredictionCoverage["optimizer_status"],
    prediction_status:
      raw.prediction_status as PredictionCoverage["prediction_status"],
    prediction_run_id: raw.prediction_run_id,
    prediction_member_statuses: members,
  };
}

function parseIntentTimeline(
  raw: unknown,
  planId: string,
  planVersion: number,
): IntentTimeline | null {
  if (
    !isPlainObject(raw) ||
    !matchesIdentity(raw, planId, planVersion) ||
    !Array.isArray(raw.intents)
  ) {
    return null;
  }
  const intents: IntentTimelineEntry[] = [];
  for (const entry of raw.intents) {
    if (
      !isPlainObject(entry) ||
      typeof entry.intent_id !== "string" ||
      !UUID.test(entry.intent_id) ||
      typeof entry.canonical_gate_id !== "string" ||
      entry.canonical_gate_id.length === 0 ||
      typeof entry.event_kind !== "string" ||
      !EVENT_KINDS.has(entry.event_kind) ||
      typeof entry.event_sequence !== "number" ||
      !Number.isInteger(entry.event_sequence) ||
      !isIsoDatetime(entry.not_before) ||
      !isIsoDatetime(entry.deadline) ||
      typeof entry.execution_state !== "string" ||
      !EXECUTION_STATES.has(entry.execution_state) ||
      !isNullableIsoDatetime(entry.claimed_at) ||
      !(
        entry.receipt_status === null ||
        (typeof entry.receipt_status === "string" &&
          RECEIPT_STATUSES.has(entry.receipt_status))
      ) ||
      !(
        entry.reason_code === null ||
        (typeof entry.reason_code === "string" &&
          REJECTION_REASONS.has(entry.reason_code))
      ) ||
      !isNullableIsoDatetime(entry.validated_at) ||
      !isNullableIsoDatetime(entry.dispatched_at) ||
      !isNullableString(entry.receipt_content_sha256)
    ) {
      return null;
    }
    intents.push({
      intent_id: entry.intent_id,
      canonical_gate_id: entry.canonical_gate_id,
      event_kind: entry.event_kind as IntentTimelineEntry["event_kind"],
      event_sequence: entry.event_sequence,
      not_before: entry.not_before,
      deadline: entry.deadline,
      execution_state:
        entry.execution_state as IntentTimelineEntry["execution_state"],
      claimed_at: entry.claimed_at,
      receipt_status:
        entry.receipt_status as IntentTimelineEntry["receipt_status"],
      reason_code: entry.reason_code,
      validated_at: entry.validated_at,
      dispatched_at: entry.dispatched_at,
      receipt_content_sha256: entry.receipt_content_sha256,
    });
  }
  return {
    plan_id: (raw.plan_id as string).toLowerCase(),
    plan_version: planVersion,
    intents,
  };
}

function parseReadbackObservations(
  raw: unknown,
  planId: string,
  planVersion: number,
): ReadbackObservations | null {
  if (
    !isPlainObject(raw) ||
    !matchesIdentity(raw, planId, planVersion) ||
    !Array.isArray(raw.observations) ||
    raw.observations.length > MAX_OBSERVATIONS
  ) {
    return null;
  }
  const observations: ReadbackObservation[] = [];
  for (const entry of raw.observations) {
    if (
      !isPlainObject(entry) ||
      typeof entry.canonical_gate_id !== "string" ||
      entry.canonical_gate_id.length === 0 ||
      !(
        entry.observed_level === null ||
        (typeof entry.observed_level === "number" &&
          Number.isInteger(entry.observed_level))
      ) ||
      typeof entry.expected_level !== "number" ||
      !Number.isInteger(entry.expected_level) ||
      typeof entry.quality !== "string" ||
      typeof entry.verdict !== "string" ||
      !VERDICTS.has(entry.verdict) ||
      typeof entry.reconciliation_mode !== "string" ||
      !RECONCILIATION_MODES.has(entry.reconciliation_mode) ||
      !isIsoDatetime(entry.observed_at)
    ) {
      return null;
    }
    observations.push({
      canonical_gate_id: entry.canonical_gate_id,
      observed_level: entry.observed_level,
      expected_level: entry.expected_level,
      quality: entry.quality,
      verdict: entry.verdict as ReadbackObservation["verdict"],
      reconciliation_mode:
        entry.reconciliation_mode as ReadbackObservation["reconciliation_mode"],
      observed_at: entry.observed_at,
    });
  }
  return {
    plan_id: (raw.plan_id as string).toLowerCase(),
    plan_version: planVersion,
    observations,
  };
}

function parseExecutionState(
  raw: unknown,
  planId: string,
  planVersion: number,
): ExecutionState | null {
  if (
    !isPlainObject(raw) ||
    !matchesIdentity(raw, planId, planVersion) ||
    typeof raw.is_held !== "boolean" ||
    !Array.isArray(raw.hold_events)
  ) {
    return null;
  }
  const holdEvents: HoldEvent[] = [];
  for (const entry of raw.hold_events) {
    if (
      !isPlainObject(entry) ||
      typeof entry.event_type !== "string" ||
      !HOLD_EVENT_TYPES.has(entry.event_type) ||
      !isNullableString(entry.worker_id) ||
      !isIsoDatetime(entry.occurred_at)
    ) {
      return null;
    }
    holdEvents.push({
      event_type: entry.event_type as HoldEvent["event_type"],
      worker_id: entry.worker_id,
      occurred_at: entry.occurred_at,
    });
  }
  return {
    plan_id: (raw.plan_id as string).toLowerCase(),
    plan_version: planVersion,
    is_held: raw.is_held,
    hold_events: holdEvents,
  };
}

const ERROR_PRECEDENCE: readonly ErrorStatus[] = [401, 403, 404, 502, 503];

function errorMessage(status: ErrorStatus): string {
  if (status === 401) return "Authentication failed";
  if (status === 403) return "Forbidden";
  if (status === 404) return "Control plan not found";
  if (status === 502) return "Control-plan projection contract violation";
  return "Control-plan service is unavailable";
}

function pickHighestPriorityError(statuses: readonly ErrorStatus[]): ErrorStatus {
  for (const candidate of ERROR_PRECEDENCE) {
    if (statuses.includes(candidate)) return candidate;
  }
  return 503;
}

export async function proxyControlPlanSnapshot(
  request: NextRequest,
  rawPlanId: string,
  rawVersion: string,
): Promise<NextResponse> {
  const bearer = accessToken(request);
  if (!bearer) return noStoreJson({ error: "Bearer token is required" }, 401);

  const params = parseParams(rawPlanId, rawVersion);
  if (!params) {
    return noStoreJson({ error: "Invalid control plan request" }, 400);
  }

  let baseUrl: string;
  try {
    baseUrl = bffBaseUrl();
  } catch {
    return noStoreJson({ error: errorMessage(503) }, 503);
  }

  const basePath = `${baseUrl}/api/v1/control-plans/${encodeURIComponent(params.planId)}/versions/${params.planVersion}`;
  const siblingController = new AbortController();
  const baseSignals = request.signal
    ? [request.signal, siblingController.signal]
    : [siblingController.signal];

  const runProjection = async <T>(
    suffix: string,
    parse: (raw: unknown) => T | null,
  ): Promise<ParsedOutcome<T>> => {
    const outcome = await fetchBffProjection(
      `${basePath}${suffix}`,
      bearer,
      parse,
      baseSignals,
    );
    // Cancel siblings immediately only when highest-priority 401 is established
    // so lower-priority early failures cannot mask a higher-priority sibling error.
    if (!outcome.ok && outcome.status === 401) {
      siblingController.abort();
    }
    return outcome;
  };

  const [historyOut, coverageOut, timelineOut, observationsOut] =
    await Promise.all([
      runProjection("/lifecycle-history", (raw) =>
        parseLifecycleState(raw, params.planId, params.planVersion),
      ),
      runProjection("/prediction-coverage", (raw) =>
        parsePredictionCoverage(raw, params.planId, params.planVersion),
      ),
      runProjection("/intent-timeline", (raw) =>
        parseIntentTimeline(raw, params.planId, params.planVersion),
      ),
      runProjection("/readback-observations", (raw) =>
        parseReadbackObservations(raw, params.planId, params.planVersion),
      ),
    ]);

  const failures = [historyOut, coverageOut, timelineOut, observationsOut]
    .filter(
      (o): o is { readonly ok: false; readonly status: ErrorStatus } => !o.ok,
    )
    .map((o) => o.status);

  if (failures.length > 0) {
    const status = pickHighestPriorityError(failures);
    return noStoreJson({ error: errorMessage(status) }, status);
  }

  const snapshot: ControlPlanDetailSnapshot = {
    plan_id: params.planId,
    plan_version: params.planVersion,
    lifecycle_state: (historyOut as { readonly ok: true; readonly data: LifecycleState }).data,
    coverage: (coverageOut as { readonly ok: true; readonly data: PredictionCoverage }).data,
    timeline: (timelineOut as { readonly ok: true; readonly data: IntentTimeline }).data,
    observations: (observationsOut as { readonly ok: true; readonly data: ReadbackObservations }).data,
  };

  const serialized = JSON.stringify(snapshot);
  if (new TextEncoder().encode(serialized).byteLength > MAX_RESPONSE_BYTES) {
    return noStoreJson({ error: errorMessage(503) }, 503);
  }

  return new NextResponse(serialized, {
    status: 200,
    headers: {
      ...SECURITY_HEADERS,
      "Content-Type": "application/json",
    },
  });
}

export async function proxyControlPlanExecutionState(
  request: NextRequest,
  rawPlanId: string,
  rawVersion: string,
): Promise<NextResponse> {
  const bearer = accessToken(request);
  if (!bearer) return noStoreJson({ error: "Bearer token is required" }, 401);

  const params = parseParams(rawPlanId, rawVersion);
  if (!params) {
    return noStoreJson({ error: "Invalid control plan request" }, 400);
  }

  let baseUrl: string;
  try {
    baseUrl = bffBaseUrl();
  } catch {
    return noStoreJson({ error: errorMessage(503) }, 503);
  }

  const url = `${baseUrl}/api/v1/control-plans/${encodeURIComponent(params.planId)}/versions/${params.planVersion}/execution-state`;
  const signals = request.signal ? [request.signal] : [];
  const outcome = await fetchBffProjection(
    url,
    bearer,
    (raw) => parseExecutionState(raw, params.planId, params.planVersion),
    signals,
  );
  if (!outcome.ok) {
    return noStoreJson({ error: errorMessage(outcome.status) }, outcome.status);
  }
  return noStoreJson(outcome.data, 200);
}
