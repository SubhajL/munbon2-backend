import { NextResponse, type NextRequest } from "next/server";
import { validateGateId } from "./gates";

export { validateGateId } from "./gates";

const UPSTREAM_TIMEOUT_MS = 5_000;
const MAX_REQUEST_BYTES = 2_048;
const REQUEST_READ_TIMEOUT_MS = 5_000;
const MAX_RESPONSE_BYTES = 262_144;
const SHA256_HEX = /^[0-9a-f]{64}$/i;
const PROXY_ONLY_503_ERRORS = new Set([
  "Operator commands are disabled",
  "Operator verification unavailable",
]);
const SECURITY_HEADERS = {
  "Cache-Control": "no-store",
  "X-Content-Type-Options": "nosniff",
} as const;

type ReadResult =
  | { readonly ok: true; readonly bytes: Uint8Array }
  | {
      readonly ok: false;
      readonly reason: "too_large" | "read_error" | "timeout";
    };

function hasControlChar(value: string): boolean {
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (code <= 0x1f || (code >= 0x7f && code <= 0x9f)) return true;
  }
  return false;
}

function noStoreJson(body: unknown, status: number): NextResponse {
  return NextResponse.json(body, { status, headers: SECURITY_HEADERS });
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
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

function scadaBaseUrl(): string {
  const configured =
    process.env.SCADA_GATE_CONTROL_URL ?? "http://localhost:3030";
  if (!/^https?:\/\/[^/?#@\\\s\x00-\x1f\x7f-\x9f]+\/?$/i.test(configured)) {
    throw new Error("SCADA_GATE_CONTROL_URL must be host-only");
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
    throw new Error("SCADA_GATE_CONTROL_URL must be host-only");
  }
  return url.origin;
}

/** Default-deny operator command kill switch. Only exact `"true"` enables POSTs. */
export function isOperatorCommandsEnabled(
  env: Readonly<Record<string, string | undefined>> = process.env,
): boolean {
  return env.SCADA_WEB_ALLOW_OPERATOR_COMMANDS === "true";
}

async function readBoundedBytes(
  source: Request | Response,
  maxBytes: number,
  timeoutMs?: number,
): Promise<ReadResult> {
  if (contentLengthExceeds(source.headers.get("content-length"), maxBytes)) {
    if (source.body) void source.body.cancel().catch(() => undefined);
    return { ok: false, reason: "too_large" };
  }
  if (!source.body) {
    try {
      const bytes = new Uint8Array(await source.arrayBuffer());
      return bytes.byteLength > maxBytes
        ? { ok: false, reason: "too_large" }
        : { ok: true, bytes };
    } catch {
      return { ok: false, reason: "read_error" };
    }
  }

  const reader = source.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const deadline =
    timeoutMs === undefined
      ? null
      : new Promise<"timeout">((resolve) => {
          timer = setTimeout(() => resolve("timeout"), timeoutMs);
        });
  try {
    while (true) {
      const result = deadline
        ? await Promise.race([reader.read(), deadline])
        : await reader.read();
      if (result === "timeout") {
        void reader.cancel().catch(() => undefined);
        return { ok: false, reason: "timeout" };
      }
      if (result.done) break;
      total += result.value.byteLength;
      if (total > maxBytes) {
        void reader.cancel().catch(() => undefined);
        return { ok: false, reason: "too_large" };
      }
      chunks.push(result.value);
    }
  } catch {
    return { ok: false, reason: "read_error" };
  } finally {
    if (timer !== undefined) clearTimeout(timer);
    reader.releaseLock();
  }

  const merged = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    merged.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return { ok: true, bytes: merged };
}

async function readBoundedJson(response: Response): Promise<unknown | null> {
  if (
    mediaTypeEssence(response.headers.get("content-type")) !==
    "application/json"
  ) {
    if (response.body) void response.body.cancel().catch(() => undefined);
    return null;
  }
  const read = await readBoundedBytes(response, MAX_RESPONSE_BYTES);
  if (!read.ok) return null;
  try {
    const decoded = new TextDecoder("utf-8", { fatal: true }).decode(
      read.bytes,
    );
    return JSON.parse(decoded) as unknown;
  } catch {
    return null;
  }
}

function isValidCapabilityEnvelope(value: unknown): boolean {
  if (!isPlainObject(value)) return false;
  return (
    value.schema_version === 1 &&
    typeof value.capability_release_id === "string" &&
    value.capability_release_id.trim().length > 0 &&
    typeof value.capability_hash === "string" &&
    SHA256_HEX.test(value.capability_hash) &&
    isPlainObject(value.capabilities)
  );
}

/**
 * Cryptographically verify the caller's Bearer identity and operator/admin role
 * via SCADA's read-only `/internal/v1/device-capabilities` endpoint before
 * revealing whether `SCADA_WEB_ALLOW_OPERATOR_COMMANDS` is enabled or disabled.
 * Deployment prerequisite: revoked-token rejection requires `scada-gate-control`
 * to run with its Redis revocation store configured (otherwise backend readiness
 * reports `revocation_store: "not_configured"`).
 * Returns `null` when verified, or an immediate fail-closed `NextResponse`.
 */
async function verifyOperatorIdentity(
  bearer: string,
): Promise<NextResponse | null> {
  try {
    const baseUrl = scadaBaseUrl();
    const response = await fetch(`${baseUrl}/internal/v1/device-capabilities`, {
      method: "GET",
      cache: "no-store",
      redirect: "error",
      headers: { authorization: `Bearer ${bearer}` },
      signal: AbortSignal.timeout(UPSTREAM_TIMEOUT_MS),
    });

    if (response.status === 401) {
      if (response.body) void response.body.cancel().catch(() => undefined);
      return noStoreJson({ error: "Authentication failed" }, 401);
    }
    if (response.status === 403) {
      if (response.body) void response.body.cancel().catch(() => undefined);
      return noStoreJson({ error: "Operator role required" }, 403);
    }
    if (response.status === 503) {
      const data = await readBoundedJson(response);
      if (
        isPlainObject(data) &&
        Object.keys(data).length === 1 &&
        data.error === "token revocation store is unavailable"
      ) {
        return noStoreJson(
          { error: "token revocation store is unavailable" },
          503,
        );
      }
      return noStoreJson({ error: "Operator verification unavailable" }, 503);
    }
    if (response.status !== 200) {
      if (response.body) void response.body.cancel().catch(() => undefined);
      return noStoreJson({ error: "Operator verification unavailable" }, 503);
    }

    const data = await readBoundedJson(response);
    if (!isValidCapabilityEnvelope(data)) {
      return noStoreJson({ error: "Operator verification unavailable" }, 503);
    }
    return null;
  } catch {
    return noStoreJson({ error: "Operator verification unavailable" }, 503);
  }
}

function parseExactKeys(
  raw: unknown,
  expected: readonly string[],
): Record<string, unknown> | null {
  if (!isPlainObject(raw)) {
    return null;
  }
  if (Object.prototype.hasOwnProperty.call(raw, "__proto__")) {
    return null;
  }
  const keys = Object.keys(raw);
  if (keys.length !== expected.length) return null;
  for (const key of expected) {
    if (!Object.prototype.hasOwnProperty.call(raw, key)) return null;
  }
  return raw;
}

function parseCommandLevelBody(
  raw: unknown,
): { targetValue: number; confirmed: boolean } | null {
  const obj = parseExactKeys(raw, ["targetValue", "confirmed"]);
  if (!obj) return null;
  if (
    typeof obj.targetValue !== "number" ||
    !Number.isFinite(obj.targetValue) ||
    typeof obj.confirmed !== "boolean"
  ) {
    return null;
  }
  return { targetValue: obj.targetValue, confirmed: obj.confirmed };
}

function parseHornBody(
  raw: unknown,
): { enabled: boolean; confirmed: boolean } | null {
  const obj = parseExactKeys(raw, ["enabled", "confirmed"]);
  if (!obj) return null;
  if (typeof obj.enabled !== "boolean" || typeof obj.confirmed !== "boolean") {
    return null;
  }
  return { enabled: obj.enabled, confirmed: obj.confirmed };
}

async function forwardJson(
  method: "GET" | "POST",
  upstreamPath: string,
  bearer: string,
  body?: unknown,
): Promise<NextResponse> {
  try {
    const baseUrl = scadaBaseUrl();
    const headers: Record<string, string> = {
      authorization: `Bearer ${bearer}`,
    };
    const init: RequestInit = {
      method,
      cache: "no-store",
      redirect: "error",
      headers,
      signal: AbortSignal.timeout(UPSTREAM_TIMEOUT_MS),
    };
    if (method === "POST") {
      headers["content-type"] = "application/json";
      init.body = JSON.stringify(body);
    }

    const response = await fetch(`${baseUrl}${upstreamPath}`, init);
    if (
      response.status < 200 ||
      response.status > 599 ||
      response.status === 204 ||
      mediaTypeEssence(response.headers.get("content-type")) !==
        "application/json"
    ) {
      if (response.body) void response.body.cancel().catch(() => undefined);
      return noStoreJson({ error: "SCADA service is unavailable" }, 503);
    }

    const read = await readBoundedBytes(response, MAX_RESPONSE_BYTES);
    if (!read.ok) {
      return noStoreJson({ error: "SCADA service is unavailable" }, 503);
    }

    const decoded = new TextDecoder("utf-8", { fatal: true }).decode(
      read.bytes,
    );
    const data: unknown = JSON.parse(decoded);

    // Prevent an upstream POST 503 from spoofing proxy-only pre-dispatch sentinels.
    if (
      method === "POST" &&
      response.status === 503 &&
      isPlainObject(data) &&
      typeof data.error === "string" &&
      PROXY_ONLY_503_ERRORS.has(data.error)
    ) {
      return noStoreJson({ error: "SCADA service is unavailable" }, 503);
    }

    return noStoreJson(data, response.status);
  } catch {
    return noStoreJson({ error: "SCADA service is unavailable" }, 503);
  }
}

async function proxyCommand<T>(
  request: NextRequest,
  rawGateId: string,
  endpointSuffix: "command-level" | "horn",
  parseBody: (raw: unknown) => T | null,
): Promise<NextResponse> {
  // 1. Require a syntactically valid Bearer header before any upstream call.
  const bearer = accessToken(request);
  if (!bearer) return noStoreJson({ error: "Bearer token is required" }, 401);

  // 2. Validate gate ID (including unpaired surrogates) before upstream calls.
  const gateId = validateGateId(rawGateId);
  if (!gateId) return noStoreJson({ error: "Invalid gate ID" }, 400);

  // 3. Verify cryptographic caller identity & operator/admin role before
  //    revealing switch state or validating command payloads.
  const denied = await verifyOperatorIdentity(bearer);
  if (denied) return denied;

  // 4. Default-deny operator command kill switch (zero upstream POSTs).
  if (!isOperatorCommandsEnabled()) {
    return noStoreJson({ error: "Operator commands are disabled" }, 503);
  }

  // 5. Require JSON media-type essence.
  if (
    mediaTypeEssence(request.headers.get("content-type")) !== "application/json"
  ) {
    return noStoreJson({ error: "Content-Type must be application/json" }, 415);
  }

  // 6. Enforce bounded request body (2048 bytes max, header fast-fail + streaming).
  const read = await readBoundedBytes(
    request,
    MAX_REQUEST_BYTES,
    REQUEST_READ_TIMEOUT_MS,
  );
  if (!read.ok) {
    if (read.reason === "too_large")
      return noStoreJson({ error: "Request body too large" }, 413);
    if (read.reason === "timeout")
      return noStoreJson({ error: "Request body read timed out" }, 408);
    return noStoreJson({ error: "Invalid request body" }, 400);
  }

  let parsedJson: unknown;
  try {
    const text = new TextDecoder("utf-8", { fatal: true }).decode(read.bytes);
    parsedJson = JSON.parse(text);
  } catch {
    return noStoreJson({ error: "Invalid JSON body" }, 400);
  }

  // 7. Strict exact-key primitive schema (forwards confirmed:false & numeric range).
  const validated = parseBody(parsedJson);
  if (validated === null) {
    return noStoreJson({ error: "Invalid command payload" }, 400);
  }

  return forwardJson(
    "POST",
    `/api/gates/${encodeURIComponent(gateId)}/${endpointSuffix}`,
    bearer,
    validated,
  );
}

export async function proxyScadaSites(
  request: NextRequest,
): Promise<NextResponse> {
  const bearer = accessToken(request);
  if (!bearer) return noStoreJson({ error: "Bearer token is required" }, 401);
  return forwardJson("GET", "/api/sites", bearer);
}

export async function proxyScadaGateStatus(
  request: NextRequest,
  rawGateId: string,
): Promise<NextResponse> {
  const bearer = accessToken(request);
  if (!bearer) return noStoreJson({ error: "Bearer token is required" }, 401);
  const gateId = validateGateId(rawGateId);
  if (!gateId) return noStoreJson({ error: "Invalid gate ID" }, 400);
  return forwardJson(
    "GET",
    `/api/gates/${encodeURIComponent(gateId)}/status`,
    bearer,
  );
}

export async function proxyScadaCommandLevel(
  request: NextRequest,
  rawGateId: string,
): Promise<NextResponse> {
  return proxyCommand(
    request,
    rawGateId,
    "command-level",
    parseCommandLevelBody,
  );
}

export async function proxyScadaHorn(
  request: NextRequest,
  rawGateId: string,
): Promise<NextResponse> {
  return proxyCommand(request, rawGateId, "horn", parseHornBody);
}
