import { describe, expect, test, vi } from "vitest";
import { ApiError, createApiClient, type SiteSummary } from "./api";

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
      token: "tok",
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
      token: "t",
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
      token: "static",
      getToken: () => "dynamic",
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
      getToken: () => "stale",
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
      getToken: () => "stale",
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
});
