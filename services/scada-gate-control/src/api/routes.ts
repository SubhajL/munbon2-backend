/**
 * REST routes per the spec's API surface:
 *   GET  /api/sites
 *   GET  /api/gates/:id/status
 *   POST /api/gates/:id/command-level   { targetValue, confirmed }
 *   POST /api/gates/:id/horn            { enabled, confirmed }
 * All routes require authentication (Viewer can read); writes are additionally
 * gated by the command service's safety planner.
 */
import express, { Router, type Request, type Response } from 'express';
import { z } from 'zod';
import type { CommandOutcome, CommandService } from '../services/command-service';
import type { GateRegistry, GateRuntimeEntry } from '../state/gate-registry';
import type { GateSnapshot } from '../state/store';
import type { WriteDenyReason } from '../domain/write-safety';
import type { DeviceCapabilitySnapshot } from '../domain/machine-boundary';
import type { ApprovedLineageAnchor } from '../domain/approved-field-artifact';
import type { CommandIntentReceiptRepository } from '../command-intents/types';
import type { ScadaMetrics } from '../metrics/registry';
import type { MachineExecutionService } from '../services/machine-execution-service';
import type { TokenVerifier } from './auth';
import type { ServiceTokenVerifier } from './service-auth';
import { requireAuth } from './middleware';
import { commandRateLimit, SlidingWindowRateLimiter, type RateLimitConfig } from './rate-limit';

export type ReadinessDependencyStatus = 'ok' | 'unready' | 'not_configured';

export type ReadinessCheck = () => Promise<boolean> | boolean;

export type ReadinessChecks = {
  readonly database?: ReadinessCheck;
  readonly revocationStore?: ReadinessCheck;
  readonly actuator?: ReadinessCheck;
  readonly isShuttingDown?: () => boolean;
};

export type ApiDeps = {
  readonly verifier: TokenVerifier;
  readonly commandService: CommandService;
  readonly snapshot: () => GateSnapshot;
  readonly site: { readonly gateId: string; readonly name: string };
  readonly endpoint: { readonly host: string; readonly port: number; readonly unitId: number };
  readonly rateLimit: RateLimitConfig;
  // PR 6.1a — the content-hashed device-capability snapshot, loaded once at
  // startup and served read-only via the internal capability endpoint.
  readonly deviceCapabilities: DeviceCapabilitySnapshot;
  // PR 6.2 — the machine-boundary validate endpoint's deps. serviceVerifier is null
  // when SCHEDULER_SERVICE_JWT_SECRET is unset (the endpoint then fails closed 503).
  readonly serviceVerifier: ServiceTokenVerifier | null;
  readonly receipts: CommandIntentReceiptRepository;
  readonly clock: () => number;
  // PR 6.1b — the approved lineage anchor for the reserved `lineage_mismatch` check, or null
  // (dark) when SCADA_APPROVED_LINEAGE_ANCHOR_PATH is unset (then validation is 6.2-identical).
  readonly approvedLineageAnchor: ApprovedLineageAnchor | null;
  // PR 6.3b — the canonical_gate_id of the polled site gate for the readback projection, or null.
  readonly siteCanonicalGateId: string | null;
  // PR 6.4 — the per-build Prometheus registry served at GET /metrics and incremented at the
  // write chokepoint (writeMeter) and the validate route (schema_invalid rejections).
  readonly metrics: ScadaMetrics;
  /** Absent keeps the physical endpoint mounted but dark (503). */
  readonly machineExecutionService?: Pick<MachineExecutionService, 'executeCommandIntent'>;
  /** Strict CORS origin allowlist for browser-facing `/api/*` routes. Default: deny-all (`[]`). */
  readonly corsOrigins?: readonly string[];
  /** Optional dependency probes evaluated by `GET /ready`. */
  readonly readinessChecks?: ReadinessChecks;
  /** Optional multi-gate runtime registry (scoped strictly to `/api/*`, never `/internal/*`). */
  readonly gateRegistry?: GateRegistry;
  /** Optional read-only canonical snapshot projection callback (safe for `/internal/*`). */
  readonly snapshotsByCanonicalGateId?: () => Readonly<Record<string, GateSnapshot>>;
};

const commandLevelSchema = z.object({ targetValue: z.number(), confirmed: z.boolean() });
const hornSchema = z.object({ enabled: z.boolean(), confirmed: z.boolean() });

const DENY_STATUS: Record<WriteDenyReason, number> = {
  not_authenticated: 401,
  role_forbidden: 403,
  data_stale: 409,
  data_offline: 409,
  data_unavailable: 409,
  not_confirmed: 400,
  invalid_target: 400,
};

function outcomeStatus(outcome: CommandOutcome): number {
  if (outcome.status === 'accepted') return 202;
  if (outcome.status === 'error') return 502;
  return DENY_STATUS[outcome.reason];
}

export function buildRouter(deps: ApiDeps): Router {
  const router = Router();
  router.use(express.json({ limit: '2kb' })); // command bodies are tiny (scoped here, not global)
  const auth = requireAuth(deps.verifier);
  const limiter = new SlidingWindowRateLimiter(deps.rateLimit);
  const rateLimit = commandRateLimit(
    limiter,
    (req) => `${req.auth?.userId ?? 'anon'}:${req.params.id}`,
  );

  const resolveGate = (
    req: Request,
    res: Response,
  ): {
    readonly gateId: string;
    readonly name: string;
    readonly endpoint: ApiDeps['endpoint'];
    readonly registers?: GateRuntimeEntry['registers'];
    readonly snapshot: () => GateSnapshot;
    readonly commandService: CommandService;
  } | null => {
    if (deps.gateRegistry) {
      const entry = deps.gateRegistry.getByGateId(req.params.id ?? '');
      if (!entry) {
        res.status(404).json({ error: 'unknown gate' });
        return null;
      }
      return {
        gateId: entry.gateId,
        name: entry.name,
        endpoint: entry.endpoint,
        registers: entry.registers,
        snapshot: () => entry.controller.snapshot(),
        commandService: entry.commandService,
      };
    }
    if (req.params.id !== deps.site.gateId) {
      res.status(404).json({ error: 'unknown gate' });
      return null;
    }
    return {
      gateId: deps.site.gateId,
      name: deps.site.name,
      endpoint: deps.endpoint,
      snapshot: deps.snapshot,
      commandService: deps.commandService,
    };
  };

  router.get(
    '/sites',
    (_req, res, next) => {
      res.set('Cache-Control', 'no-store');
      next();
    },
    auth,
    (_req, res) => {
      if (deps.gateRegistry) {
        res.json(deps.gateRegistry.listSiteSummaries());
        return;
      }
      const snapshot = deps.snapshot();
      res.json([
        {
          id: deps.site.gateId,
          name: deps.site.name,
          connection: snapshot.connection,
          markerColor: snapshot.markerColor,
          lastUpdated: snapshot.lastUpdated,
        },
      ]);
    },
  );

  router.get(
    '/gates/:id/status',
    (_req, res, next) => {
      res.set('Cache-Control', 'no-store');
      next();
    },
    auth,
    (req, res) => {
      const gate = resolveGate(req, res);
      if (!gate) return;
      res.json({
        id: gate.gateId,
        name: gate.name,
        endpoint: gate.endpoint,
        ...(gate.registers ? { registers: gate.registers } : {}),
        ...gate.snapshot(),
      });
    },
  );

  router.post(
    '/gates/:id/command-level',
    auth,
    (req, res, next) => {
      const gate = resolveGate(req, res);
      if (!gate) return;
      res.locals.resolvedGate = gate;
      next();
    },
    rateLimit,
    async (req, res, next) => {
      const gate = res.locals.resolvedGate as NonNullable<ReturnType<typeof resolveGate>>;
      const user = req.auth;
      if (!user) {
        res.status(401).json({ error: 'unauthenticated' });
        return;
      }
      const parsed = commandLevelSchema.safeParse(req.body);
      if (!parsed.success) {
        res.status(400).json({ error: 'invalid body', details: parsed.error.issues });
        return;
      }
      try {
        const outcome = await gate.commandService.commandGateLevel(
          user,
          parsed.data.targetValue,
          parsed.data.confirmed,
        );
        res.status(outcomeStatus(outcome)).json(outcome);
      } catch (error) {
        next(error);
      }
    },
  );

  router.post(
    '/gates/:id/horn',
    auth,
    (req, res, next) => {
      const gate = resolveGate(req, res);
      if (!gate) return;
      res.locals.resolvedGate = gate;
      next();
    },
    rateLimit,
    async (req, res, next) => {
      const gate = res.locals.resolvedGate as NonNullable<ReturnType<typeof resolveGate>>;
      const user = req.auth;
      if (!user) {
        res.status(401).json({ error: 'unauthenticated' });
        return;
      }
      const parsed = hornSchema.safeParse(req.body);
      if (!parsed.success) {
        res.status(400).json({ error: 'invalid body', details: parsed.error.issues });
        return;
      }
      try {
        const outcome = await gate.commandService.commandHorn(
          user,
          parsed.data.enabled,
          parsed.data.confirmed,
        );
        res.status(outcomeStatus(outcome)).json(outcome);
      } catch (error) {
        next(error);
      }
    },
  );

  return router;
}
