import { hasUnpairedSurrogate } from "./gates";

/**
 * Typed client for the scada-gate-control backend. Mirrors the API contract in
 * services/scada-gate-control. `fetchImpl` is injectable for testing.
 */
export type Quality =
  | "ok"
  | "stale"
  | "offline"
  | "modbus_exception"
  | "decode_error";
export type MarkerColor = "green" | "yellow" | "red";
export type GateLevel = 1 | 2 | 3 | 4;

export type SiteSummary = {
  id: string;
  name: string;
  connection: Quality;
  markerColor: MarkerColor;
  lastUpdated: string | null;
  coords?: { readonly lng: number; readonly lat: number };
};

export type GateLevelValue = {
  level: GateLevel;
  thaiLabel: string;
  technicalLabel: string;
  flowRate: number;
};

export type PointSnapshot<T> = {
  raw: number | null;
  value: T | null;
  quality: Quality;
  lastUpdated: string | null;
  lastError: string | null;
};

export type GateRegisters = {
  readonly gateLevel: number;
  readonly doorSw: number;
  readonly horn: number;
  readonly opGate: number;
  readonly gateCf: number;
};

export type GateStatus = {
  id: string;
  name: string;
  endpoint: { host: string; port: number; unitId: number };
  registers?: GateRegisters;
  connection: Quality;
  markerColor: MarkerColor;
  lastUpdated: string | null;
  lastError: string | null;
  gateLevel: PointSnapshot<GateLevelValue>;
  doorSw: PointSnapshot<{ closed: boolean; thaiLabel: string }>;
  horn: PointSnapshot<{ on: boolean; thaiLabel: string }>;
  gateCf: PointSnapshot<{ confirmed: boolean }>;
};

export type CommandResult =
  | { status: "accepted"; pending: boolean }
  | { status: "rejected"; reason: string }
  | { status: "error"; error: string };

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly knownCommandDenial = false,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export type ApiClientOptions = {
  /** Optional origin override (tests only). Defaults to same-origin `""`. */
  baseUrl?: string;
  token?: string;
  /** Dynamic token source (preferred over `token`); read fresh on every call. */
  getToken?: () => string | undefined;
  /** Refreshes once after a GET 401 or a proven pre-command auth denial. */
  onUnauthorized?: () => Promise<string | null>;
  fetchImpl?: typeof fetch;
};

export type ApiClient = {
  listSites(signal?: AbortSignal): Promise<SiteSummary[]>;
  getGateStatus(id: string, signal?: AbortSignal): Promise<GateStatus>;
  commandLevel(
    id: string,
    targetValue: number,
    confirmed: boolean,
  ): Promise<CommandResult>;
  commandHorn(
    id: string,
    enabled: boolean,
    confirmed: boolean,
  ): Promise<CommandResult>;
};

// Mirrors the backend outcomeStatus mapping for audited write denials.
const REJECTION_STATUS: ReadonlyMap<string, number> = new Map([
  ["not_authenticated", 401],
  ["role_forbidden", 403],
  ["data_stale", 409],
  ["data_offline", 409],
  ["data_unavailable", 409],
  ["not_confirmed", 400],
  ["invalid_target", 400],
]);

const KNOWN_503_DENIALS = new Set([
  "Operator commands are disabled",
  "Operator verification unavailable",
  "token revocation store is unavailable",
]);

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function hasOnlyKeys(
  obj: Record<string, unknown>,
  allowed: ReadonlySet<string>,
): boolean {
  return Object.keys(obj).every((key) => allowed.has(key));
}

function validOptionalSnapshot(obj: Record<string, unknown>): boolean {
  return !("snapshot" in obj) || isPlainObject(obj.snapshot);
}

const ACCEPTED_KEYS = new Set(["status", "pending", "snapshot"]);
const REJECTED_KEYS = new Set(["status", "reason", "snapshot"]);
const ERROR_OUTCOME_KEYS = new Set(["status", "error", "snapshot"]);
const ERROR_ONLY_KEYS = new Set(["error"]);
const BAD_REQUEST_KEYS = new Set(["error", "details"]);

async function readCommandOutcome(
  path: string,
  res: Response,
): Promise<CommandResult | ApiError> {
  const data: unknown = await res.json().catch(() => null);
  if (isPlainObject(data)) {
    if (
      data.status === "accepted" &&
      res.status === 202 &&
      typeof data.pending === "boolean" &&
      hasOnlyKeys(data, ACCEPTED_KEYS) &&
      validOptionalSnapshot(data)
    ) {
      return data as CommandResult;
    }
    if (
      data.status === "rejected" &&
      typeof data.reason === "string" &&
      REJECTION_STATUS.get(data.reason) === res.status &&
      hasOnlyKeys(data, REJECTED_KEYS) &&
      validOptionalSnapshot(data)
    ) {
      return data as CommandResult;
    }
    if (
      data.status === "error" &&
      res.status === 502 &&
      typeof data.error === "string" &&
      hasOnlyKeys(data, ERROR_OUTCOME_KEYS) &&
      validOptionalSnapshot(data)
    ) {
      return data as CommandResult;
    }
    if (
      !("status" in data) &&
      typeof data.error === "string" &&
      data.error.length > 0
    ) {
      // Only an unambiguous, producer-compatible error envelope proves a
      // pre-execution denial (never accept extra contradictory fields like `pending`).
      const exactErrorEnvelope =
        res.status === 400
          ? hasOnlyKeys(data, BAD_REQUEST_KEYS) &&
            (!("details" in data) || Array.isArray(data.details))
          : hasOnlyKeys(data, ERROR_ONLY_KEYS);
      if (exactErrorEnvelope) {
        const knownCommandDenial =
          [400, 401, 403, 404, 408, 409, 413, 415, 429].includes(res.status) ||
          (res.status === 503 && KNOWN_503_DENIALS.has(data.error));
        return new ApiError(data.error, res.status, knownCommandDenial);
      }
    }
  }
  return new ApiError(`POST ${path} failed (${res.status})`, res.status);
}

function encodeSafeGateId(id: string, knownCommandDenial: boolean): string {
  if (!id || hasUnpairedSurrogate(id)) {
    throw new ApiError("Invalid gate ID", 400, knownCommandDenial);
  }
  return encodeURIComponent(id);
}

export function createApiClient(opts: ApiClientOptions = {}): ApiClient {
  const baseUrl = opts.baseUrl ?? "";
  const doFetch = opts.fetchImpl ?? fetch;
  const currentBearer = (): string | undefined =>
    opts.getToken?.() ?? opts.token;
  const authHeader = (bearer: string | undefined): Record<string, string> =>
    bearer ? { authorization: `Bearer ${bearer}` } : {};

  function send(
    path: string,
    init: RequestInit,
    bearer: string | undefined,
  ): Promise<Response> {
    return doFetch(`${baseUrl}${path}`, {
      ...init,
      cache: "no-store",
      headers: { ...init.headers, ...authHeader(bearer) },
    });
  }

  // A read can be retried once after a 401 with refreshed authentication.
  async function withAuth(path: string, init: RequestInit): Promise<Response> {
    const res = await send(path, init, currentBearer());
    if (res.status !== 401 || !opts.onUnauthorized || init.signal?.aborted) {
      return res;
    }
    const refreshed = await opts.onUnauthorized();
    if (!refreshed || init.signal?.aborted) return res;
    return send(path, init, refreshed);
  }

  async function getJson<T>(path: string, signal?: AbortSignal): Promise<T> {
    const init: RequestInit = signal ? { signal } : {};
    const res = await withAuth(path, init);
    if (!res.ok)
      throw new ApiError(`GET ${path} failed (${res.status})`, res.status);
    return (await res.json()) as T;
  }

  async function postCommand(
    path: string,
    body: unknown,
  ): Promise<CommandResult> {
    const init: RequestInit = {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
    };
    const first = await send(path, init, currentBearer());
    let outcome = await readCommandOutcome(path, first);
    const authDenied =
      outcome instanceof ApiError
        ? outcome.knownCommandDenial
        : outcome.status === "rejected" &&
          outcome.reason === "not_authenticated";

    // A command may already have executed. Refresh and resend only when the
    // first response establishes that authentication denied it before writing.
    if (first.status === 401 && authDenied && opts.onUnauthorized) {
      const refreshed = await opts.onUnauthorized();
      if (refreshed) {
        const retry = await send(path, init, refreshed);
        outcome = await readCommandOutcome(path, retry);
      }
    }
    if (outcome instanceof ApiError) throw outcome;
    return outcome;
  }

  return {
    listSites: (signal) => getJson<SiteSummary[]>("/api/scada/sites", signal),
    getGateStatus: (id, signal) =>
      Promise.resolve().then(() =>
        getJson<GateStatus>(
          `/api/scada/gates/${encodeSafeGateId(id, false)}/status`,
          signal,
        ),
      ),
    commandLevel: (id, targetValue, confirmed) =>
      Promise.resolve().then(() =>
        postCommand(
          `/api/scada/gates/${encodeSafeGateId(id, true)}/command-level`,
          {
            targetValue,
            confirmed,
          },
        ),
      ),
    commandHorn: (id, enabled, confirmed) =>
      Promise.resolve().then(() =>
        postCommand(`/api/scada/gates/${encodeSafeGateId(id, true)}/horn`, {
          enabled,
          confirmed,
        }),
      ),
  };
}
