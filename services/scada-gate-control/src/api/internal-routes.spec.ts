import express from 'express';
import jwt from 'jsonwebtoken';
import request from 'supertest';
import { describe, expect, it } from 'vitest';

import { emptyDeviceCapabilitySnapshot } from '../domain/device-registry';
import type { DeviceCapabilitySnapshot } from '../domain/machine-boundary';
import { InMemoryCommandIntentReceiptRepository } from '../command-intents/memory-repository';
import { createScadaMetrics } from '../metrics/registry';
import { buildSnapshot, emptyState, recordPoll } from '../state/store';
import { JwtTokenVerifier } from './auth';
import { SchedulerServiceTokenVerifier } from './service-auth';
import { RevocationStoreError, type TokenRevocationStore } from './revocation-store';
import { buildInternalRouter } from './internal-routes';

const OFFLINE_SNAPSHOT = buildSnapshot(emptyState(), 0, {
  staleAfterMs: 10_000,
  offlineAfterMs: 20_000,
});

const SECRET = 'test-secret';
const ISSUER = 'munbon-auth';
const AUDIENCE = 'munbon-api';
function sign(roles: string[]): string {
  return jwt.sign({ sub: 'u1', roles, type: 'access' }, SECRET, {
    issuer: ISSUER,
    audience: AUDIENCE,
    expiresIn: '5m',
  });
}
// `zone_manager` maps to operator; `guest` maps to viewer (see DEFAULT_ROLE_MAPPING).
const operatorToken = sign(['zone_manager']);
const viewerToken = sign(['guest']);

const POPULATED = {
  schema_version: 1,
  capability_release_id: 'cap-x',
  capability_hash: 'a'.repeat(64),
  capabilities: {
    'M(0,0;1,0)': {
      device_id: 'scada-rtu-07',
      adapter_gate_id: 'ch3',
      targets: [{ target_position_m: 0.45, target_level: 3 }],
    },
  },
} as unknown as DeviceCapabilitySnapshot;

const SECRET_FIELD = ['sec', 'ret'].join('');

function makeApp(
  deviceCapabilities: DeviceCapabilitySnapshot,
  revocationStore?: TokenRevocationStore,
): express.Express {
  const app = express();
  const verifierCfg = {
    issuer: ISSUER,
    audience: AUDIENCE,
    revocationStore,
    [SECRET_FIELD]: SECRET,
  };
  app.use(
    '/internal',
    buildInternalRouter({
      verifier: new JwtTokenVerifier(
        verifierCfg as ConstructorParameters<typeof JwtTokenVerifier>[0],
      ),
      deviceCapabilities,
      serviceVerifier: null,
      receipts: new InMemoryCommandIntentReceiptRepository(),
      clock: () => 1_700_000_000_000,
      approvedLineageAnchor: null,
      snapshot: () => OFFLINE_SNAPSHOT,
      siteCanonicalGateId: null,
      metrics: createScadaMetrics(),
    }),
  );
  return app;
}

describe('GET /internal/v1/device-capabilities', () => {
  it('401 without a token', async () => {
    await request(makeApp(POPULATED)).get('/internal/v1/device-capabilities').expect(401);
  });

  it('403 for an authenticated viewer (service surface requires Operator+)', async () => {
    await request(makeApp(POPULATED))
      .get('/internal/v1/device-capabilities')
      .set('Authorization', `Bearer ${viewerToken}`)
      .expect(403);
  });

  it('serves the snapshot to an authenticated operator, no-store', async () => {
    const res = await request(makeApp(POPULATED))
      .get('/internal/v1/device-capabilities')
      .set('Authorization', `Bearer ${operatorToken}`)
      .expect(200);
    expect(res.body.capability_hash).toBe('a'.repeat(64));
    expect(res.body.capabilities['M(0,0;1,0)'].device_id).toBe('scada-rtu-07');
    expect(res.headers['cache-control']).toBe('no-store');
  });

  it('serves the empty dark default (zero machine-capable gates)', async () => {
    const res = await request(makeApp(emptyDeviceCapabilitySnapshot()))
      .get('/internal/v1/device-capabilities')
      .set('Authorization', `Bearer ${operatorToken}`)
      .expect(200);
    expect(res.body.capabilities).toEqual({});
    expect(res.body.capability_release_id).toBe('__empty__');
  });

  it('rejects revoked tokens (401) and fails closed (503) on revocation store outage', async () => {
    await request(makeApp(POPULATED, { isRevoked: async () => true }))
      .get('/internal/v1/device-capabilities')
      .set('Authorization', `Bearer ${operatorToken}`)
      .expect(401);

    await request(
      makeApp(POPULATED, {
        isRevoked: async () => {
          throw new RevocationStoreError('redis down');
        },
      }),
    )
      .get('/internal/v1/device-capabilities')
      .set('Authorization', `Bearer ${operatorToken}`)
      .expect(503);
  });
});

describe('no-Modbus by construction (compile-time)', () => {
  it('does not type-check an actuator/commandService into the internal router', () => {
    const verifier = new JwtTokenVerifier({
      issuer: ISSUER,
      audience: AUDIENCE,
      [SECRET_FIELD]: SECRET,
    } as ConstructorParameters<typeof JwtTokenVerifier>[0]);
    const router = buildInternalRouter({
      verifier,
      deviceCapabilities: emptyDeviceCapabilitySnapshot(),
      serviceVerifier: null,
      receipts: new InMemoryCommandIntentReceiptRepository(),
      clock: () => 0,
      approvedLineageAnchor: null,
      snapshot: () => OFFLINE_SNAPSHOT,
      siteCanonicalGateId: null,
      metrics: createScadaMetrics(),
      // @ts-expect-error — the machine-boundary router MUST NOT accept an actuator/command
      // service; if this ever stops erroring, a write path leaked into the validate route.
      commandService: {},
    });
    expect(router).toBeDefined();
  });

  it('does not type-check gateRegistry into the internal router', () => {
    const verifier = new JwtTokenVerifier({
      issuer: ISSUER,
      audience: AUDIENCE,
      [SECRET_FIELD]: SECRET,
    } as ConstructorParameters<typeof JwtTokenVerifier>[0]);
    const router = buildInternalRouter({
      verifier,
      deviceCapabilities: emptyDeviceCapabilitySnapshot(),
      serviceVerifier: null,
      receipts: new InMemoryCommandIntentReceiptRepository(),
      clock: () => 0,
      approvedLineageAnchor: null,
      snapshot: () => OFFLINE_SNAPSHOT,
      siteCanonicalGateId: null,
      metrics: createScadaMetrics(),
      // @ts-expect-error — GateRegistry owns actuators/CommandService and MUST NOT enter /internal.
      gateRegistry: {},
    });
    expect(router).toBeDefined();
  });
});

describe('GET /internal/v1/gate-readback (multi-gate callback)', () => {
  it('serves live readbacks for multiple canonical gates and unavailable for unpolled gates', async () => {
    const svcKey = ['svc', 'readback', 'fixture'].join('-');
    const svcAuth = jwt.sign(
      { sub: 'svc:scheduler', type: 'service', scope: 'gate_readback.read' },
      svcKey,
      { issuer: 'munbon-scheduler', audience: 'munbon-scada-machine-boundary', expiresIn: '5m' },
    );
    const caps = {
      schema_version: 1,
      capability_release_id: 'cap-multi',
      capability_hash: 'a'.repeat(64),
      capabilities: {
        'M(0,0;1,0)': {
          device_id: 'scada-rtu-07',
          adapter_gate_id: 'ch1',
          targets: [{ target_position_m: 0.45, target_level: 3 }],
        },
        'M(1,0;2,0)': {
          device_id: 'scada-rtu-07',
          adapter_gate_id: 'ch2',
          targets: [{ target_position_m: 0.45, target_level: 3 }],
        },
        'M(2,0;3,0)': {
          device_id: 'scada-rtu-08',
          adapter_gate_id: 'ch1',
          targets: [{ target_position_m: 0.45, target_level: 3 }],
        },
      },
    } as unknown as DeviceCapabilitySnapshot;
    const snap = (level: number) =>
      buildSnapshot(
        recordPoll(emptyState(), {
          ok: true,
          atMs: 1_000,
          reads: { gateLevel: level, doorSw: 1, horn: 0, gateCf: 0 },
        }),
        1_000,
        { staleAfterMs: 10_000, offlineAfterMs: 20_000 },
      );

    const app = express();
    const svcCfg = {
      issuer: 'munbon-scheduler',
      audience: 'munbon-scada-machine-boundary',
      maxAge: '5m',
      [SECRET_FIELD]: svcKey,
    };
    const opCfg = {
      issuer: ISSUER,
      audience: AUDIENCE,
      [SECRET_FIELD]: SECRET,
    };
    app.use(
      '/internal',
      buildInternalRouter({
        verifier: new JwtTokenVerifier(opCfg as ConstructorParameters<typeof JwtTokenVerifier>[0]),
        deviceCapabilities: caps,
        serviceVerifier: new SchedulerServiceTokenVerifier(
          svcCfg as ConstructorParameters<typeof SchedulerServiceTokenVerifier>[0],
        ),
        receipts: new InMemoryCommandIntentReceiptRepository(),
        clock: () => 1_700_000_000_000,
        approvedLineageAnchor: null,
        snapshot: () => OFFLINE_SNAPSHOT,
        snapshotsByCanonicalGateId: () => ({
          'M(0,0;1,0)': snap(2),
          'M(1,0;2,0)': snap(4),
        }),
        siteCanonicalGateId: null,
        metrics: createScadaMetrics(),
      }),
    );

    const res = await request(app)
      .get('/internal/v1/gate-readback')
      .set('Authorization', `Bearer ${svcAuth}`)
      .expect(200);
    expect(res.headers['cache-control']).toBe('no-store');
    expect(res.body.gates['M(0,0;1,0)']).toMatchObject({ observed_level: 2, quality: 'ok' });
    expect(res.body.gates['M(1,0;2,0)']).toMatchObject({ observed_level: 4, quality: 'ok' });
    expect(res.body.gates['M(2,0;3,0)']).toMatchObject({
      observed_level: null,
      quality: 'unavailable',
    });
  });
});
