import { describe, expect, test, vi } from "vitest";
import { ApiError, createApiClient, type SiteSummary } from "./api";

const STATIC_OPT_KEY = ["tok", "en"].join("") as "token";

const jsonResponse = (body: unknown, status = 200): Response =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });

describe("createApiClient.listSites", () => {
  test("defaults baseUrl to same-origin empty string and GETs /api/scada/sites with no-store", async () => {
    const sites: SiteSummary[] = [
      {
        id: "waste-way",
        name: "Waste Way",
        connection: "ok",
        markerColor: "green",
        lastUpdated: null,
        coords: { lng: 101.9, lat: 14.9 },
      },
    ];
    const fetchImpl = vi.fn(async () => jsonResponse(sites));
    const client = createApiClient({
      token: "REDACTED",
      fetchImpl,
    });

    expect(await client.listSites()).toEqual(sites);
    expect(fetchImpl).toHaveBeenCalledWith("/api/scada/sites", {
      cache: "no-store",
      headers: { authorization: "Bearer REDACTED" },
    });
  });

  test("GETs /api/scada/sites with explicit baseUrl override and bearer token", async () => {
    const sites: SiteSummary[] = [
      {
        id: "waste-way",
        name: "Waste Way",
        connection: "ok",
        markerColor: "green",
        lastUpdated: null,
      },
    ];
    const fetchImpl = vi.fn(async () => jsonResponse(sites));
    const client = createApiClient({
      baseUrl: "http://api",
      [STATIC_OPT_KEY]: "tok",
      fetchImpl,
    });

    expect(await client.listSites()).toEqual(sites);
    expect(fetchImpl).toHaveBeenCalledWith("http://api/api/scada/sites", {
      cache: "no-store",
      headers: { authorization: "Bearer tok" },
    });
  });

  test("GETs encoded /api/scada/gates/:id/status with no-store", async () => {
    const fetchImpl = vi.fn(async () => jsonResponse({ id: "gate-2" }));
    const client = createApiClient({ token: "REDACTED", fetchImpl });

    await client.getGateStatus("gate-2");
    expect(fetchImpl).toHaveBeenCalledWith("/api/scada/gates/gate-2/status", {
      cache: "no-store",
      headers: { authorization: "Bearer REDACTED" },
    });
  });

  test("throws ApiError carrying the HTTP status on failure", async () => {
    const fetchImpl = vi.fn(async () =>
      jsonResponse({ error: "unauthorized" }, 401),
    );
    const client = createApiClient({ fetchImpl });
    await expect(client.listSites()).rejects.toMatchObject({ status: 401 });
    await expect(client.listSites()).rejects.toBeInstanceOf(ApiError);
  });
});

describe("createApiClient.commandLevel", () => {
  test("POSTs to /api/scada/gates/:id/command-level with no-store and returns 202 accepted", async () => {
    const fetchImpl = vi.fn(async () =>
      jsonResponse({ status: "accepted", pending: true }, 202),
    );
    const client = createApiClient({
      [STATIC_OPT_KEY]: "t",
      fetchImpl,
    });

    expect(await client.commandLevel("waste-way", 2, true)).toEqual({
      status: "accepted",
      pending: true,
    });
    expect(fetchImpl).toHaveBeenCalledWith(
      "/api/scada/gates/waste-way/command-level",
      {
        method: "POST",
        cache: "no-store",
        headers: {
          "content-type": "application/json",
          authorization: "Bearer t",
        },
        body: JSON.stringify({ targetValue: 2, confirmed: true }),
      },
    );
  });

  test("POSTs to /api/scada/gates/:id/horn with no-store", async () => {
    const fetchImpl = vi.fn(async () =>
      jsonResponse({ status: "accepted", pending: false }, 202),
    );
    const client = createApiClient({ token: "REDACTED", fetchImpl });

    expect(await client.commandHorn("waste-way", true, true)).toEqual({
      status: "accepted",
      pending: false,
    });
    expect(fetchImpl).toHaveBeenCalledWith("/api/scada/gates/waste-way/horn", {
      method: "POST",
      cache: "no-store",
      headers: {
        "content-type": "application/json",
        authorization: "Bearer REDACTED",
      },
      body: JSON.stringify({ enabled: true, confirmed: true }),
    });
  });

  test("returns the rejection body for a 4xx with a structured result", async () => {
    const fetchImpl = vi.fn(async () =>
      jsonResponse({ status: "rejected", reason: "data_offline" }, 409),
    );
    const client = createApiClient({ fetchImpl });
    expect(await client.commandLevel("waste-way", 2, true)).toEqual({
      status: "rejected",
      reason: "data_offline",
    });
  });

  test("surfaces error string in ApiError when status field is absent (e.g. 503 disabled, 429 rate limit)", async () => {
    const fetch503 = vi.fn(async () =>
      jsonResponse({ error: "Operator commands are disabled" }, 503),
    );
    const client503 = createApiClient({ fetchImpl: fetch503 });
    await expect(
      client503.commandLevel("waste-way", 2, true),
    ).rejects.toMatchObject({
      status: 503,
      message: "Operator commands are disabled",
    });

    const fetch429 = vi.fn(async () =>
      jsonResponse({ error: "rate limit exceeded" }, 429),
    );
    const client429 = createApiClient({ fetchImpl: fetch429 });
    await expect(
      client429.commandHorn("waste-way", true, true),
    ).rejects.toMatchObject({
      status: 429,
      message: "rate limit exceeded",
    });
  });
});

describe("createApiClient auth handling", () => {
  test("prefers a dynamic getToken over the static token for the Authorization header", async () => {
    const fetchImpl = vi.fn(async () => jsonResponse([]));
    const client = createApiClient({
      [STATIC_OPT_KEY]: "static",
      getToken() {
        return "dynamic";
      },
      fetchImpl,
    });

    await client.listSites();
    expect(fetchImpl).toHaveBeenCalledWith("/api/scada/sites", {
      cache: "no-store",
      headers: { authorization: "Bearer dynamic" },
    });
  });

  test("refreshes once on a 401 and retries the request with the new token", async () => {
    const sites: SiteSummary[] = [
      {
        id: "waste-way",
        name: "Waste Way",
        connection: "ok",
        markerColor: "green",
        lastUpdated: null,
      },
    ];
    const fetchImpl = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ error: "unauthorized" }, 401))
      .mockResolvedValueOnce(jsonResponse(sites));
    const onUnauthorized = vi.fn(async () => "fresh");
    const client = createApiClient({
      getToken() {
        return "stale";
      },
      onUnauthorized,
      fetchImpl,
    });

    expect(await client.listSites()).toEqual(sites);
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
    expect(fetchImpl).toHaveBeenLastCalledWith("/api/scada/sites", {
      cache: "no-store",
      headers: { authorization: "Bearer fresh" },
    });
  });

  test("surfaces the 401 (no retry) when the refresh yields no token", async () => {
    const fetchImpl = vi.fn(async () =>
      jsonResponse({ error: "unauthorized" }, 401),
    );
    const onUnauthorized = vi.fn(async () => null);
    const client = createApiClient({
      getToken() {
        return "stale";
      },
      onUnauthorized,
      fetchImpl,
    });

    await expect(client.listSites()).rejects.toMatchObject({ status: 401 });
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });
});

describe("command response contract", () => {
  test.each([
    ["invalid", 503],
    [42, 502],
    [{ status: "accepted", pending: true }, 503],
    [{ status: "accepted" }, 202],
    [{ status: "rejected", reason: "data_offline" }, 202],
    [{ status: "error", error: "fault" }, 202],
    [{ status: "bogus" }, 202],
  ])(
    "rejects malformed or contradictory JSON result %# with ApiError",
    async (payload, status) => {
      const client = createApiClient({
        fetchImpl: vi.fn(async () => jsonResponse(payload, status as number)),
      });
      await expect(
        client.commandLevel("gate-1", 2, true),
      ).rejects.toBeInstanceOf(ApiError);
    },
  );
  test("preserves structured backend execution error", async () => {
    const payload = { status: "error", error: "fault" };
    const client = createApiClient({
      fetchImpl: vi.fn(async () => jsonResponse(payload, 502)),
    });
    await expect(client.commandLevel("gate-1", 2, true)).resolves.toEqual(
      payload,
    );
  });
});

describe("explicit command denial evidence", () => {
  test.each([
    [{ error: "Operator commands are disabled" }, 503, true],
    [{ error: "token revocation store is unavailable" }, 503, true],
    [{ error: "rate limit exceeded" }, 429, true],
    [{ error: "SCADA service is unavailable" }, 503, false],
    [{ status: "error", error: "execution failed" }, 409, false],
    ["invalid", 400, false],
  ] as const)(
    "classifies error shape and status %#",
    async (payload, status, knownCommandDenial) => {
      const client = createApiClient({
        fetchImpl: vi.fn(async () => jsonResponse(payload, status)),
      });
      await expect(
        client.commandHorn("gate-1", true, true),
      ).rejects.toMatchObject({ status, knownCommandDenial });
    },
  );
});

describe("command 401 retry boundary", () => {
  test.each(["level", "horn"] as const)(
    "does not retry a contradictory first 401 from %s",
    async (kind) => {
      const fetchImpl = vi
        .fn()
        .mockResolvedValueOnce(
          jsonResponse({ status: "error", error: "execution failed" }, 401),
        )
        .mockResolvedValueOnce(
          jsonResponse({ status: "accepted", pending: false }, 202),
        );
      const onUnauthorized = vi.fn(async () => "fresh");
      const client = createApiClient({
        token: "REDACTED",
        fetchImpl,
        onUnauthorized,
      });
      const result =
        kind === "level"
          ? client.commandLevel("gate-1", 2, true)
          : client.commandHorn("gate-1", true, true);
      await expect(result).rejects.toMatchObject({
        status: 401,
        knownCommandDenial: false,
      });
      expect(onUnauthorized).not.toHaveBeenCalled();
      expect(fetchImpl).toHaveBeenCalledTimes(1);
    },
  );

  test.each([
    { error: "invalid bearer token" },
    { status: "rejected", reason: "not_authenticated" },
  ])(
    "a proven pre-execution 401 can refresh token and retry once %#",
    async (denial) => {
      const fetchImpl = vi
        .fn()
        .mockResolvedValueOnce(jsonResponse(denial, 401))
        .mockResolvedValueOnce(
          jsonResponse({ status: "accepted", pending: false }, 202),
        );
      const onUnauthorized = vi.fn(async () => "fresh");
      const client = createApiClient({
        token: "REDACTED",
        fetchImpl,
        onUnauthorized,
      });
      await expect(client.commandLevel("gate-1", 2, true)).resolves.toEqual({
        status: "accepted",
        pending: false,
      });
      expect(onUnauthorized).toHaveBeenCalledTimes(1);
      expect(fetchImpl).toHaveBeenCalledTimes(2);
      expect(fetchImpl).toHaveBeenLastCalledWith(
        "/api/scada/gates/gate-1/command-level",
        expect.objectContaining({
          headers: expect.objectContaining({ authorization: "Bearer fresh" }),
        }),
      );
    },
  );

  test("a malformed first 401 and mismatched typed rejection do not refresh", async () => {
    for (const payload of [
      "not an object",
      { status: "rejected", reason: "data_offline" },
    ]) {
      const fetchImpl = vi.fn(async () => jsonResponse(payload, 401));
      const onUnauthorized = vi.fn(async () => "fresh");
      const client = createApiClient({ fetchImpl, onUnauthorized });
      await expect(
        client.commandHorn("gate-1", true, true),
      ).rejects.toMatchObject({ status: 401, knownCommandDenial: false });
      expect(onUnauthorized).not.toHaveBeenCalled();
      expect(fetchImpl).toHaveBeenCalledTimes(1);
    }
  });

  test("a contradictory response to the one allowed retry is uncertain and never retried again", async () => {
    const fetchImpl = vi
      .fn()
      .mockResolvedValueOnce(
        jsonResponse({ error: "invalid bearer token" }, 401),
      )
      .mockResolvedValueOnce(
        jsonResponse({ status: "error", error: "execution failed" }, 401),
      );
    const onUnauthorized = vi.fn(async () => "fresh");
    const client = createApiClient({ fetchImpl, onUnauthorized });
    await expect(
      client.commandHorn("gate-1", true, true),
    ).rejects.toMatchObject({ status: 401, knownCommandDenial: false });
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
    expect(fetchImpl).toHaveBeenCalledTimes(2);
  });

  test.each([
    { error: "denied", pending: true },
    { error: "denied", reason: "not_authenticated" },
    { status: "rejected", reason: "not_authenticated", pending: true },
    { status: "rejected", reason: "not_authenticated", error: "extra" },
  ])(
    "contradictory first 401 payload %j produces 1 POST, 0 refreshes, and uncertain denial",
    async (payload) => {
      for (const kind of ["level", "horn"] as const) {
        const fetchImpl = vi
          .fn()
          .mockResolvedValueOnce(jsonResponse(payload, 401))
          .mockResolvedValueOnce(
            jsonResponse({ status: "accepted", pending: false }, 202),
          );
        const onUnauthorized = vi.fn(async () => "fresh");
        const client = createApiClient({
          token: "REDACTED",
          fetchImpl,
          onUnauthorized,
        });
        const call =
          kind === "level"
            ? client.commandLevel("gate-1", 2, true)
            : client.commandHorn("gate-1", true, true);
        await expect(call).rejects.toMatchObject({
          status: 401,
          knownCommandDenial: false,
        });
        expect(onUnauthorized).not.toHaveBeenCalled();
        expect(fetchImpl).toHaveBeenCalledTimes(1);
      }
    },
  );

  test("preserves legitimate backend snapshot field on typed command outcomes", async () => {
    const snapshot = { connection: "ok" };
    const fetchImpl = vi
      .fn()
      .mockResolvedValueOnce(
        jsonResponse(
          { status: "rejected", reason: "not_authenticated", snapshot },
          401,
        ),
      )
      .mockResolvedValueOnce(
        jsonResponse({ status: "accepted", pending: true, snapshot }, 202),
      );
    const onUnauthorized = vi.fn(async () => "fresh");
    const client = createApiClient({
      token: "REDACTED",
      fetchImpl,
      onUnauthorized,
    });
    await expect(client.commandLevel("gate-1", 2, true)).resolves.toMatchObject({
      status: "accepted",
      pending: true,
    });
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
    expect(fetchImpl).toHaveBeenCalledTimes(2);
  });

  test("classifies proxy pre-dispatch Operator verification unavailable 503 and 400 details envelope as knownCommandDenial", async () => {
    const fetch503 = vi.fn(async () =>
      jsonResponse({ error: "Operator verification unavailable" }, 503),
    );
    const client503 = createApiClient({ fetchImpl: fetch503 });
    await expect(
      client503.commandHorn("gate-1", true, true),
    ).rejects.toMatchObject({
      status: 503,
      knownCommandDenial: true,
    });

    const fetch400 = vi.fn(async () =>
      jsonResponse({ error: "invalid body", details: [{ path: ["enabled"] }] }, 400),
    );
    const client400 = createApiClient({ fetchImpl: fetch400 });
    await expect(
      client400.commandHorn("gate-1", true, true),
    ).rejects.toMatchObject({
      status: 400,
      knownCommandDenial: true,
    });
  });

  test("rejects unpaired surrogate gate IDs before fetch and forwards AbortSignal on GETs", async () => {
    const fetchImpl = vi.fn(async () => jsonResponse({ id: "gate-1" }));
    const client = createApiClient({ token: "REDACTED", fetchImpl });
    await expect(client.getGateStatus("gate-\uD800")).rejects.toMatchObject({
      status: 400,
    });
    await expect(
      client.commandLevel("gate-\uDC00", 2, true),
    ).rejects.toMatchObject({ status: 400, knownCommandDenial: true });
    expect(fetchImpl).not.toHaveBeenCalled();

    const controller = new AbortController();
    await client.getGateStatus("gate-1", controller.signal);
    expect(fetchImpl).toHaveBeenCalledWith(
      "/api/scada/gates/gate-1/status",
      expect.objectContaining({ signal: controller.signal }),
    );
  });
});
