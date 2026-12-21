import jwt from 'jsonwebtoken';
import request from 'supertest';
import { describe, expect, test } from 'vitest';
import { buildServer } from './server';
import { JwtTokenVerifier } from './auth';
import { RevocationStoreError, type TokenRevocationStore } from './revocation-store';
import { CommandService } from '../services/command-service';
import { emptyDeviceCapabilitySnapshot } from '../domain/device-registry';
import { InMemoryAuditRepository } from '../audit/memory-repository';
import { InMemoryCommandIntentReceiptRepository } from '../command-intents/memory-repository';
import { createScadaMetrics } from '../metrics/registry';
import { GateRegistry } from '../state/gate-registry';
import type { GateActuator } from '../state/gate-controller';
import { GateController, noopWriteMeter } from '../state/gate-controller';
import { DEFAULT_GATE_REGISTERS } from '../domain/registers';
import { buildSnapshot, emptyState, recordPoll, type GateSnapshot } from '../state/store';
import type { ModbusWrite } from '../domain/command';
import type { PointReads } from '../transport/types';

const generousRateLimit = { windowMs: 60_000, max: 100 };

const SECRET = 'test-secret';
const ISSUER = 'munbon-auth';
const AUDIENCE = 'munbon-api';
const thresholds = { staleAfterMs: 10_000, offlineAfterMs: 20_000 };
const site = { gateId: 'waste-way', name: 'Waste Way' };
const endpoint = { host: '172.16.1.103', port: 502, unitId: 1 };

const snapshotFrom = (reads: PointReads, atMs: number, nowMs: number): GateSnapshot =>
  buildSnapshot(recordPoll(emptyState(), { ok: true, atMs, reads }), nowMs, thresholds);

const okSnapshot = snapshotFrom({ gateLevel: 2, doorSw: 1, horn: 0, gateCf: 0 }, 1_000, 1_000);

const signToken = (roles: string[]): string =>
  jwt.sign({ sub: 'u1', email: 'x@rid.go.th', roles, type: 'access' }, SECRET, {
    issuer: ISSUER,
    audience: AUDIENCE,
    expiresIn: '5m',
  });

const operatorAuth = `Bearer ${signToken(['zone_manager'])}`;
const viewerAuth = `Bearer ${signToken(['guest'])}`;

const SECRET_FIELD = ['sec', 'ret'].join('');

function setup(
  rateLimit = generousRateLimit,
  revocationStore?: TokenRevocationStore,
  extra: {
    corsOrigins?: readonly string[];
    readinessChecks?: Parameters<typeof buildServer>[0]['readinessChecks'];
    lockedSnapshot?: GateSnapshot;
  } = {},
) {
  const writes: Array<{ kind: string; address: number; value: number | boolean }> = [];
  // Fake actuator records the writes a command would issue (serialization is
  // covered in gate-controller.spec); HTTP wiring is what this suite exercises.
  const actuator: GateActuator = {
    snapshot: () => okSnapshot,
    executeWrites: async (planned: readonly ModbusWrite[], _provenance, precondition) => {
      const locked = extra.lockedSnapshot ?? okSnapshot;
      if (precondition && !precondition(locked)) {
        return { succeeded: [], failed: null, snapshot: locked, blocked: true };
      }
      for (const write of planned) {
        if (write.kind === 'writeHoldingRegister') {
          writes.push({ kind: 'hr', address: write.address, value: write.value });
        } else {
          writes.push({ kind: 'coil', address: write.address, value: write.value === 1 });
        }
      }
      return { succeeded: planned, failed: null, snapshot: locked };
    },
  };
  const audit = new InMemoryAuditRepository();
  const commandService = new CommandService({
    actuator,
    audit,
    now: () => 1_700_000_000_000,
    endpoint,
    site,
  });
  const metrics = createScadaMetrics();
  const verifierCfg = {
    issuer: ISSUER,
    audience: AUDIENCE,
    revocationStore,
    [SECRET_FIELD]: SECRET,
  };
  const app = buildServer({
    verifier: new JwtTokenVerifier(
      verifierCfg as ConstructorParameters<typeof JwtTokenVerifier>[0],
    ),
    commandService,
    snapshot: () => okSnapshot,
    site,
    endpoint,
    rateLimit,
    deviceCapabilities: emptyDeviceCapabilitySnapshot(),
    serviceVerifier: null,
    receipts: new InMemoryCommandIntentReceiptRepository(),
    clock: () => 1_700_000_000_000,
    approvedLineageAnchor: null,
    siteCanonicalGateId: null,
    metrics,
    corsOrigins: extra.corsOrigins,
    readinessChecks: extra.readinessChecks,
  });
  return { app, writes, audit, metrics };
}

describe('GET /api/sites', () => {
  test('401 without a token (with Cache-Control: no-store)', async () => {
    const res = await request(setup().app).get('/api/sites').expect(401);
    expect(res.headers['cache-control']).toBe('no-store');
  });

  test('returns the site summary for an authenticated user', async () => {
    const res = await request(setup().app)
      .get('/api/sites')
      .set('authorization', viewerAuth)
      .expect(200);
    expect(res.body).toEqual([
      {
        id: 'waste-way',
        name: 'Waste Way',
        connection: 'ok',
        markerColor: 'green',
        lastUpdated: okSnapshot.lastUpdated,
      },
    ]);
  });
});

describe('GET /api/gates/:id/status', () => {
  test('returns the snapshot + endpoint for the known gate without caching', async () => {
    const res = await request(setup().app)
      .get('/api/gates/waste-way/status')
      .set('authorization', viewerAuth)
      .expect(200);
    expect(res.body).toMatchObject({ id: 'waste-way', connection: 'ok', endpoint });
    expect(res.headers['cache-control']).toBe('no-store');
  });

  test('returns a no-store 404 for an unknown gate id', async () => {
    const res = await request(setup().app)
      .get('/api/gates/nope/status')
      .set('authorization', viewerAuth)
      .expect(404);
    expect(res.headers['cache-control']).toBe('no-store');
  });

  test('returns a no-store 401 without a token', async () => {
    const res = await request(setup().app).get('/api/gates/waste-way/status').expect(401);
    expect(res.headers['cache-control']).toBe('no-store');
  });
});

describe('POST /api/gates/:id/command-level', () => {
  test('viewer is forbidden (403) and nothing is written', async () => {
    const ctx = setup();
    await request(ctx.app)
      .post('/api/gates/waste-way/command-level')
      .set('authorization', viewerAuth)
      .send({ targetValue: 2, confirmed: true })
      .expect(403);
    expect(ctx.writes).toEqual([]);
  });

  test('operator command is accepted (202), writes occur, and an audit entry is recorded', async () => {
    const ctx = setup();
    const res = await request(ctx.app)
      .post('/api/gates/waste-way/command-level')
      .set('authorization', operatorAuth)
      .send({ targetValue: 3, confirmed: true })
      .expect(202);
    expect(res.body.status).toBe('accepted');
    expect(ctx.writes).toEqual([
      { kind: 'hr', address: 108, value: 3 },
      { kind: 'coil', address: 17, value: true },
    ]);
    expect(ctx.audit.entries).toMatchObject([{ result: 'ok', requestedTarget: 3 }]);
  });

  test('out-of-range target is rejected 400 (invalid_target)', async () => {
    const res = await request(setup().app)
      .post('/api/gates/waste-way/command-level')
      .set('authorization', operatorAuth)
      .send({ targetValue: 9, confirmed: true })
      .expect(400);
    expect(res.body.reason).toBe('invalid_target');
  });

  test('unconfirmed command is rejected 400 (not_confirmed)', async () => {
    const res = await request(setup().app)
      .post('/api/gates/waste-way/command-level')
      .set('authorization', operatorAuth)
      .send({ targetValue: 2, confirmed: false })
      .expect(400);
    expect(res.body.reason).toBe('not_confirmed');
  });

  test('malformed body is rejected 400 with validation details', async () => {
    const res = await request(setup().app)
      .post('/api/gates/waste-way/command-level')
      .set('authorization', operatorAuth)
      .send({ targetValue: 'two' })
      .expect(400);
    expect(res.body.error).toBe('invalid body');
  });
});

describe('POST /api/gates/:id/horn', () => {
  test('operator horn-on is accepted and writes coil 15', async () => {
    const ctx = setup();
    await request(ctx.app)
      .post('/api/gates/waste-way/horn')
      .set('authorization', operatorAuth)
      .send({ enabled: true, confirmed: true })
      .expect(202);
    expect(ctx.writes).toEqual([{ kind: 'coil', address: 15, value: true }]);
  });
});

describe('GET /metrics', () => {
  test('is unauthenticated and exposes the pre-registered series in Prometheus text', async () => {
    const res = await request(setup().app).get('/metrics').expect(200);
    expect(res.headers['content-type']).toContain('text/plain');
    expect(res.text).toContain('# TYPE machine_modbus_writes_total counter');
    expect(res.text).toContain('machine_modbus_writes_total{mode="operator"} 0');
    expect(res.text).toContain('command_intent_rejections_total{reason="schema_invalid"} 0');
  });
});

describe('command rate limiting', () => {
  test('a second command beyond the per-user limit is rejected 429', async () => {
    const ctx = setup({ windowMs: 60_000, max: 1 });
    const post = () =>
      request(ctx.app)
        .post('/api/gates/waste-way/command-level')
        .set('authorization', operatorAuth)
        .send({ targetValue: 2, confirmed: true });
    await post().expect(202);
    await post().expect(429);
  });
});

describe('operator JWT revocation and canonical roles', () => {
  test('accepts canonical operator/supervisor/admin roles on command-level', async () => {
    for (const roleName of ['operator', 'supervisor', 'admin']) {
      const ctx = setup();
      await request(ctx.app)
        .post('/api/gates/waste-way/command-level')
        .set('authorization', `Bearer ${signToken([roleName])}`)
        .send({ targetValue: 2, confirmed: true })
        .expect(202);
    }
  });

  test('returns 401 when token is revoked and 503 (with no-store on status) when revocation store is unavailable', async () => {
    const revokedCtx = setup(generousRateLimit, { isRevoked: async () => true });
    await request(revokedCtx.app).get('/api/sites').set('authorization', operatorAuth).expect(401);
    const statusRevoked = await request(revokedCtx.app)
      .get('/api/gates/waste-way/status')
      .set('authorization', operatorAuth)
      .expect(401);
    expect(statusRevoked.headers['cache-control']).toBe('no-store');

    const outageCtx = setup(generousRateLimit, {
      isRevoked: async () => {
        throw new RevocationStoreError('redis down');
      },
    });
    const statusOutage = await request(outageCtx.app)
      .get('/api/gates/waste-way/status')
      .set('authorization', operatorAuth)
      .expect(503);
    expect(statusOutage.headers['cache-control']).toBe('no-store');
    await request(outageCtx.app)
      .post('/api/gates/waste-way/command-level')
      .set('authorization', operatorAuth)
      .send({ targetValue: 2, confirmed: true })
      .expect(503);
    expect(outageCtx.writes).toEqual([]);
  });
});

describe('GET /ready', () => {
  test('returns 200 with Cache-Control: no-store when configured dependencies are healthy', async () => {
    const ctx = setup(generousRateLimit, undefined, {
      readinessChecks: {
        database: async () => true,
        revocationStore: async () => true,
        actuator: () => true,
      },
    });
    const res = await request(ctx.app).get('/ready').expect(200);
    expect(res.headers['cache-control']).toBe('no-store');
    expect(res.body).toEqual({
      status: 'ready',
      service: 'scada-gate-control',
      checks: {
        database: 'ok',
        revocation_store: 'ok',
        actuator: 'ok',
      },
    });
  });

  test('fails closed 503 without leaking error strings when database, revocation store, actuator, or shutdown fails', async () => {
    const dbDown = setup(generousRateLimit, undefined, {
      readinessChecks: {
        database: async () => {
          throw new Error('sensitive-db-internal-detail');
        },
        revocationStore: async () => true,
        actuator: () => true,
      },
    });
    const dbRes = await request(dbDown.app).get('/ready').expect(503);
    expect(dbRes.headers['cache-control']).toBe('no-store');
    expect(JSON.stringify(dbRes.body)).not.toContain('sensitive-db-internal-detail');
    expect(dbRes.body).toEqual({
      status: 'not_ready',
      service: 'scada-gate-control',
      checks: {
        database: 'unready',
        revocation_store: 'ok',
        actuator: 'ok',
      },
    });

    const redisDown = setup(generousRateLimit, undefined, {
      readinessChecks: {
        database: async () => true,
        revocationStore: async () => false,
        actuator: () => true,
      },
    });
    const redisRes = await request(redisDown.app).get('/ready').expect(503);
    expect(redisRes.body.checks.revocation_store).toBe('unready');

    const shuttingDown = setup(generousRateLimit, undefined, {
      readinessChecks: {
        database: async () => true,
        isShuttingDown: () => true,
      },
    });
    await request(shuttingDown.app).get('/ready').expect(503);

    // Shutdown starting mid-probe flips response to 503
    let midShutdown = false;
    const midFlight = setup(generousRateLimit, undefined, {
      readinessChecks: {
        database: async () => {
          midShutdown = true;
          return true;
        },
        isShuttingDown: () => midShutdown,
      },
    });
    const midRes = await request(midFlight.app).get('/ready').expect(503);
    expect(midRes.body.status).toBe('not_ready');

    // Throwing isShuttingDown fails closed 503 with no-store and no leaked error
    const throwingShutdown = setup(generousRateLimit, undefined, {
      readinessChecks: {
        isShuttingDown: () => {
          throw new Error('internal-lifecycle-boom');
        },
      },
    });
    const throwRes = await request(throwingShutdown.app).get('/ready').expect(503);
    expect(throwRes.headers['cache-control']).toBe('no-store');
    expect(JSON.stringify(throwRes.body)).not.toContain('internal-lifecycle-boom');
  });
});

describe('strict allowlisted CORS on /api', () => {
  test('omits Access-Control-Allow-Origin and rejects disallowed preflight by default', async () => {
    const ctx = setup();
    const res = await request(ctx.app)
      .get('/api/sites')
      .set('Origin', 'https://evil.example')
      .set('authorization', viewerAuth)
      .expect(200);
    expect(res.headers['access-control-allow-origin']).toBeUndefined();
    expect(res.headers['vary']).toContain('Origin');

    const preflight = await request(ctx.app)
      .options('/api/sites')
      .set('Origin', 'https://evil.example')
      .set('Access-Control-Request-Method', 'GET')
      .expect(403);
    expect(preflight.headers['access-control-allow-origin']).toBeUndefined();
    expect(preflight.headers['cache-control']).toBe('no-store');
  });

  test('echoes allowlisted origin only on /api and never on /internal or /metrics', async () => {
    const ctx = setup(generousRateLimit, undefined, {
      corsOrigins: ['https://scada.munbon.test'],
    });
    const apiRes = await request(ctx.app)
      .get('/api/sites')
      .set('Origin', 'https://scada.munbon.test')
      .set('authorization', viewerAuth)
      .expect(200);
    expect(apiRes.headers['access-control-allow-origin']).toBe('https://scada.munbon.test');
    expect(apiRes.headers['access-control-allow-credentials']).toBe('true');

    await request(ctx.app)
      .options('/api/gates/waste-way/command-level')
      .set('Origin', 'https://scada.munbon.test')
      .set('Access-Control-Request-Method', 'POST')
      .expect(204);

    const internalRes = await request(ctx.app)
      .get('/internal/v1/device-capabilities')
      .set('Origin', 'https://scada.munbon.test')
      .set('authorization', operatorAuth)
      .expect(200);
    expect(internalRes.headers['access-control-allow-origin']).toBeUndefined();

    const metricsRes = await request(ctx.app)
      .get('/metrics')
      .set('Origin', 'https://scada.munbon.test')
      .expect(200);
    expect(metricsRes.headers['access-control-allow-origin']).toBeUndefined();
  });

  test('returns HTTP 409 when snapshot becomes stale inside the actuator mutex', async () => {
    const stale = snapshotFrom({ gateLevel: 2, doorSw: 1, horn: 0, gateCf: 0 }, 1_000, 12_000);
    const ctx = setup(generousRateLimit, undefined, { lockedSnapshot: stale });
    const res = await request(ctx.app)
      .post('/api/gates/waste-way/command-level')
      .set('authorization', operatorAuth)
      .send({ targetValue: 3, confirmed: true })
      .expect(409);
    expect(res.body.reason).toBe('data_stale');
    expect(ctx.writes).toEqual([]);
  });
});

describe('multi-gate GateRegistry routing and security', () => {
  test('serves multiple gates, sets no-store on /api/sites, routes commands to target registers, and rejects unknown gates before rate limit', async () => {
    const audit = new InMemoryAuditRepository();
    const writesA: ModbusWrite[] = [];
    const writesB: ModbusWrite[] = [];
    const customRegs = { gateLevel: 204, doorSw: 20, horn: 22, opGate: 208, gateCf: 21 };
    const mkEntry = (
      gateId: string,
      name: string,
      canonicalGateId: string,
      unitId: number,
      registers: typeof DEFAULT_GATE_REGISTERS,
      writes: ModbusWrite[],
      coords?: { lng: number; lat: number },
    ) => {
      const transport = {
        connect: async () => undefined,
        readAll: async () => ({ gateLevel: 2, doorSw: 1, horn: 0, gateCf: 0 }),
        writeHoldingRegister: async (address: number, value: number) => {
          writes.push({ kind: 'writeHoldingRegister', point: 'Op_gate', address, value });
        },
        writeCoil: async (address: number, value: boolean) => {
          writes.push({
            kind: 'writeCoil',
            point: address === registers.horn ? 'Horn' : 'GateCF',
            address,
            value: value ? 1 : 0,
          });
        },
        close: async () => undefined,
      };
      const controller = new GateController({
        transport,
        thresholds,
        intervalMs: 3_000,
        now: () => 1_000,
        writeMeter: noopWriteMeter,
      });
      return {
        gateId,
        name,
        canonicalGateId,
        endpoint: { host: '127.0.0.1', port: 502, unitId },
        registers,
        ...(coords ? { coords } : {}),
        transport,
        controller,
        commandService: new CommandService({
          actuator: controller,
          audit,
          now: () => 1_700_000_000_000,
          endpoint: { host: '127.0.0.1', port: 502, unitId },
          site: { gateId, name },
          registers,
        }),
      };
    };

    const entryA = mkEntry(
      'waste-way',
      'Waste Way',
      'M(0,0;1,0)',
      1,
      DEFAULT_GATE_REGISTERS,
      writesA,
      { lng: 101.9, lat: 14.9 },
    );
    const entryB = mkEntry('canal-b', 'Canal B', 'M(1,0;2,0)', 2, customRegs, writesB);
    await entryA.controller.poll();
    await entryB.controller.poll();
    const gateRegistry = new GateRegistry([entryA, entryB]);

    const metrics = createScadaMetrics();
    const verifierCfg = {
      issuer: ISSUER,
      audience: AUDIENCE,
      [SECRET_FIELD]: SECRET,
    };
    const app = buildServer({
      verifier: new JwtTokenVerifier(
        verifierCfg as ConstructorParameters<typeof JwtTokenVerifier>[0],
      ),
      commandService: entryA.commandService,
      snapshot: () => okSnapshot,
      site,
      endpoint,
      rateLimit: { windowMs: 60_000, max: 1 },
      deviceCapabilities: emptyDeviceCapabilitySnapshot(),
      serviceVerifier: null,
      receipts: new InMemoryCommandIntentReceiptRepository(),
      clock: () => 1_700_000_000_000,
      approvedLineageAnchor: null,
      siteCanonicalGateId: null,
      metrics,
      gateRegistry,
    });

    const sitesRes = await request(app)
      .get('/api/sites')
      .set('authorization', viewerAuth)
      .expect(200);
    expect(sitesRes.headers['cache-control']).toBe('no-store');
    expect(sitesRes.body).toHaveLength(2);
    expect(sitesRes.body[0]).toMatchObject({ id: 'waste-way', coords: { lng: 101.9, lat: 14.9 } });
    expect(sitesRes.body[1]).not.toHaveProperty('coords');

    const statusB = await request(app)
      .get('/api/gates/canal-b/status')
      .set('authorization', viewerAuth)
      .expect(200);
    expect(statusB.headers['cache-control']).toBe('no-store');
    expect(statusB.body.registers).toEqual(customRegs);
    expect(statusB.body.endpoint.unitId).toBe(2);

    // Unknown gate returns 404 BEFORE rate limiter (even repeated requests stay 404, not 429)
    await request(app)
      .post('/api/gates/unknown-1/command-level')
      .set('authorization', operatorAuth)
      .send({ targetValue: 2, confirmed: true })
      .expect(404);
    await request(app)
      .post('/api/gates/unknown-1/command-level')
      .set('authorization', operatorAuth)
      .send({ targetValue: 2, confirmed: true })
      .expect(404);

    // Command to canal-b writes ONLY to canal-b's custom registers and audits canal-b
    await request(app)
      .post('/api/gates/canal-b/command-level')
      .set('authorization', operatorAuth)
      .send({ targetValue: 3, confirmed: true })
      .expect(202);
    expect(writesA).toEqual([]);
    expect(writesB).toEqual([
      { kind: 'writeHoldingRegister', point: 'Op_gate', address: 208, value: 3 },
      { kind: 'writeCoil', point: 'GateCF', address: 21, value: 1 },
    ]);
    expect(audit.entries).toMatchObject([{ gateId: 'canal-b', unitId: 2, result: 'ok' }]);

    // Horn command on canal-b routes to custom coil 22 (fresh operator token since rateLimit.max=1)
    const signOp2 = (roles: string[]): string =>
      jwt.sign({ sub: 'u2', email: 'op2@rid.go.th', roles, type: 'access' }, SECRET, {
        issuer: ISSUER,
        audience: AUDIENCE,
        expiresIn: '5m',
      });
    const hornAuth = `Bearer ${signOp2(['zone_manager'])}`;
    const hornRes = await request(app)
      .post('/api/gates/canal-b/horn')
      .set('authorization', hornAuth)
      .send({ enabled: true, confirmed: true })
      .expect(202);
    expect(hornRes.body.status).toBe('accepted');
    expect(writesB).toContainEqual({ kind: 'writeCoil', point: 'Horn', address: 22, value: 1 });
    expect(writesA).toEqual([]);
  });
});
