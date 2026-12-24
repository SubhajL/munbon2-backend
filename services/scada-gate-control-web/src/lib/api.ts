/**
 * Typed client for the scada-gate-control backend. Mirrors the API contract in
 * services/scada-gate-control. `fetchImpl` is injectable for testing.
 */
export type Quality =
  "ok" | "stale" | "offline" | "modbus_exception" | "decode_error";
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
  listSites(): Promise<SiteSummary[]>;
  getGateStatus(id: string): Promise<GateStatus>;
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

async function readCommandOutcome(
  path: string,
  res: Response,
): Promise<CommandResult | ApiError> {
  const data: unknown = await res.json().catch(() => null);
  if (typeof data === "object" && data !== null && !Array.isArray(data)) {
    const result = data as Record<string, unknown>;
    if (
      (result.status === "accepted" &&
        res.status === 202 &&
        typeof result.pending === "boolean") ||
      (result.status === "rejected" &&
        typeof result.reason === "string" &&
        REJECTION_STATUS.get(result.reason) === res.status) ||
      (result.status === "error" &&
        res.status === 502 &&
        typeof result.error === "string")
    )
      return data as CommandResult;
    if (
      !("status" in result) &&
      typeof result.error === "string" &&
      result.error.length > 0
    ) {
      // Only a valid error envelope can establish a pre-execution denial.
      const knownCommandDenial =
        [400, 401, 403, 404, 408, 409, 413, 415, 429].includes(res.status) ||
        (res.status === 503 &&
          (result.error === "Operator commands are disabled" ||
            result.error === "token revocation store is unavailable"));
      return new ApiError(result.error, res.status, knownCommandDenial);
    }
  }
  return new ApiError(`POST ${path} failed (${res.status})`, res.status);
}

export function createApiClient(opts: ApiClientOptions = {}): ApiClient {
  const baseUrl = opts.baseUrl ?? "";
  const doFetch = opts.fetchImpl ?? fetch;
  const currentToken = (): string | undefined =>
    opts.getToken?.() ?? opts.token;
  const authHeader = (token: string | undefined): Record<string, string> =>
    token ? { authorization: `Bearer ${token}` } : {};

  function send(
    path: string,
    init: RequestInit,
    token: string | undefined,
  ): Promise<Response> {
    return doFetch(`${baseUrl}${path}`, {
      ...init,
      cache: "no-store",
      headers: { ...init.headers, ...authHeader(token) },
    });
  }

  // A read can be retried once after a 401 with refreshed authentication.
  async function withAuth(path: string, init: RequestInit): Promise<Response> {
    const res = await send(path, init, currentToken());
    if (res.status !== 401 || !opts.onUnauthorized) return res;
    const refreshed = await opts.onUnauthorized();
    return refreshed ? send(path, init, refreshed) : res;
  }

  async function getJson<T>(path: string): Promise<T> {
    const res = await withAuth(path, {});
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
    const first = await send(path, init, currentToken());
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
    listSites: () => getJson<SiteSummary[]>("/api/scada/sites"),
    getGateStatus: (id) =>
      getJson<GateStatus>(`/api/scada/gates/${encodeURIComponent(id)}/status`),
    commandLevel: (id, targetValue, confirmed) =>
      postCommand(`/api/scada/gates/${encodeURIComponent(id)}/command-level`, {
        targetValue,
        confirmed,
      }),
    commandHorn: (id, enabled, confirmed) =>
      postCommand(`/api/scada/gates/${encodeURIComponent(id)}/horn`, {
        enabled,
        confirmed,
      }),
  };
}
