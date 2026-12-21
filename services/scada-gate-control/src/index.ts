import 'dotenv/config';
import { randomUUID } from 'crypto';
import { Pool } from 'pg';
import { loadConfig, type AppConfig } from './config';
import { ModbusSerialTransport, SharedModbusEndpoint } from './transport/modbus-serial-transport';
import { GateController } from './state/gate-controller';
import { GateRegistry, type GateRuntimeEntry } from './state/gate-registry';
import { JwtTokenVerifier } from './api/auth';
import { RedisRevocationStore } from './api/revocation-store';
import { createCoalescedReadinessProbe, createDatabaseReadinessProbe } from './api/readiness';
import { buildServer } from './api/server';
import { loadDeviceCapabilitySnapshot } from './domain/device-registry';
import { loadApprovedLineageAnchor } from './domain/approved-field-artifact';
import {
  loadApprovedFieldBundle,
  type ApprovedFieldRuntimeRegisters,
} from './domain/approved-field-bundle';
import { CommandService } from './services/command-service';
import { InMemoryAuditRepository } from './audit/memory-repository';
import { PostgresAuditRepository } from './audit/pg-repository';
import type { AuditRepository } from './audit/types';
import { InMemoryCommandIntentReceiptRepository } from './command-intents/memory-repository';
import { PostgresCommandIntentReceiptRepository } from './command-intents/pg-repository';
import type { CommandIntentReceiptRepository } from './command-intents/types';
import { InMemoryCommandExecutionRepository } from './command-executions/memory-repository';
import { PostgresCommandExecutionRepository } from './command-executions/pg-repository';
import type { CommandExecutionRepository } from './command-executions/types';
import { MachineExecutionService } from './services/machine-execution-service';
import { SchedulerServiceTokenVerifier, type ServiceTokenVerifier } from './api/service-auth';
import { createScadaMetrics } from './metrics/registry';
import { logger } from './utils/logger';
import { runGracefulShutdown } from './shutdown';

const PG_CONNECTION_TIMEOUT_MS = 5_000;
const PG_READINESS_TIMEOUT_MS = 2_000;

type Storage = {
  readonly audit: AuditRepository;
  readonly receipts: CommandIntentReceiptRepository;
  readonly executions: CommandExecutionRepository;
  readonly checkReady?: () => Promise<boolean>;
  readonly close: () => Promise<void>;
};

/**
 * Durable audit + validation-receipt stores share one Postgres pool. Both are mandatory
 * unless explicitly opted out for development (ALLOW_IN_MEMORY_AUDIT).
 */
async function resolveStorage(config: AppConfig): Promise<Storage> {
  if (config.databaseUrl) {
    const pool = new Pool({
      connectionString: config.databaseUrl,
      connectionTimeoutMillis: PG_CONNECTION_TIMEOUT_MS,
    });
    // An idle pooled client dropping (DB restart / network blip) emits 'error' on the
    // Pool; with no listener Node rethrows it as an uncaught exception and kills the
    // process — which also runs the Modbus poll loop + operator gate control. Log and
    // survive: only the receipt/audit path degrades (fails closed), not gate control.
    pool.on('error', (err) => logger.error({ err: err.message }, 'audit/receipt pg pool error'));
    const audit = new PostgresAuditRepository(pool);
    const receipts = new PostgresCommandIntentReceiptRepository(pool);
    const executions = new PostgresCommandExecutionRepository(pool);
    // Independent DDLs — provision both in parallel (max round-trip, not sum).
    await Promise.all([audit.ensureSchema(), receipts.ensureSchema(), executions.ensureSchema()]);
    return {
      audit,
      receipts,
      executions,
      checkReady: createDatabaseReadinessProbe(pool, PG_READINESS_TIMEOUT_MS),
      close: () => pool.end(),
    };
  }
  if (!config.allowInMemoryAudit) {
    throw new Error(
      'DATABASE_URL is required for durable audit + validation-receipt logs; set ALLOW_IN_MEMORY_AUDIT=true only for development',
    );
  }
  logger.warn('using NON-PERSISTENT in-memory audit + receipt stores (ALLOW_IN_MEMORY_AUDIT=true)');
  return {
    audit: new InMemoryAuditRepository(),
    receipts: new InMemoryCommandIntentReceiptRepository(),
    executions: new InMemoryCommandExecutionRepository(),
    close: async () => undefined,
  };
}

async function main(): Promise<void> {
  const config = loadConfig();
  const endpoint = {
    host: config.modbus.host,
    port: config.modbus.port,
    unitId: config.modbus.unitId,
  };

  // One per-process metrics registry, shared by the write chokepoint and the /metrics route.
  const metrics = createScadaMetrics();

  const storage = await resolveStorage(config);
  const { audit, receipts, executions } = storage;

  // Gates sharing the same normalized (host, port) share ONE lazy TCP socket + reentrant Mutex.
  const sharedEndpoints = new Map<string, SharedModbusEndpoint>();
  const runtimeEntries: GateRuntimeEntry[] = config.gates.map((gate) => {
    const endpointKey = JSON.stringify([gate.modbus.host, gate.modbus.port]);
    let sharedEndpoint = sharedEndpoints.get(endpointKey);
    if (!sharedEndpoint) {
      sharedEndpoint = new SharedModbusEndpoint({ host: gate.modbus.host, port: gate.modbus.port });
      sharedEndpoints.set(endpointKey, sharedEndpoint);
    }
    const transport = new ModbusSerialTransport(
      gate.modbus,
      undefined,
      gate.registers,
      sharedEndpoint,
    );
    const controller = new GateController({
      transport,
      thresholds: config.freshness,
      intervalMs: gate.modbus.pollIntervalMs,
      queue: sharedEndpoint.mutex,
      writeMeter: metrics,
      onError: (error) =>
        logger.warn(
          { gateId: gate.gateId, err: error instanceof Error ? error.message : String(error) },
          'poll error',
        ),
    });
    const gateEndpoint = {
      host: gate.modbus.host,
      port: gate.modbus.port,
      unitId: gate.modbus.unitId,
    };
    const commandService = new CommandService({
      actuator: controller,
      audit,
      now: () => Date.now(),
      endpoint: gateEndpoint,
      site: { gateId: gate.gateId, name: gate.name },
      registers: gate.registers,
    });
    return {
      gateId: gate.gateId,
      name: gate.name,
      canonicalGateId: gate.canonicalGateId,
      endpoint: gateEndpoint,
      registers: gate.registers,
      ...(gate.coords ? { coords: gate.coords } : {}),
      transport,
      controller,
      commandService,
    };
  });

  const gateRegistry = new GateRegistry(runtimeEntries);
  const primaryEntry = runtimeEntries[0]!;

  const expectedApprovedGateIds = new Set<string>();
  const runtimeRegistersByGate = new Map<string, ApprovedFieldRuntimeRegisters>();
  for (const gate of config.gates) {
    if (gate.canonicalGateId !== null) {
      expectedApprovedGateIds.add(gate.canonicalGateId);
      runtimeRegistersByGate.set(gate.canonicalGateId, {
        unitId: gate.modbus.unitId,
        commandRegister: gate.registers.opGate,
        readbackRegister: gate.registers.gateLevel,
      });
    }
  }
  const approvedFieldBundle = loadApprovedFieldBundle(
    process.env,
    expectedApprovedGateIds,
    runtimeRegistersByGate,
  );
  const deviceCapabilities = approvedFieldBundle
    ? approvedFieldBundle.deviceCapabilities
    : loadDeviceCapabilitySnapshot();
  const approvedLineageAnchor = approvedFieldBundle
    ? approvedFieldBundle.approvedLineageAnchor
    : loadApprovedLineageAnchor();
  if (!approvedLineageAnchor) {
    logger.warn(
      'SCADA_APPROVED_LINEAGE_ANCHOR_PATH is unset — the lineage_mismatch check is DARK (6.2-identical validation)',
    );
  } else {
    // Surface the anchor↔registry binding so a release-A registry paired with a release-B
    // anchor (fail-closed, but otherwise silent 100% lineage_mismatch) is visible at startup.
    logger.info(
      {
        capability_release_id: deviceCapabilities.capability_release_id,
        anchor_model_release_id: approvedLineageAnchor.model_release_id,
      },
      'lineage_mismatch check is ARMED — validating intents against the approved lineage anchor',
    );
  }

  // PR 6.2 — service verifier for the machine-boundary validate endpoint. Null (dark,
  // 503) unless a DEDICATED service secret is configured, kept separate from operator auth.
  const serviceVerifier: ServiceTokenVerifier | null = config.serviceAuth
    ? new SchedulerServiceTokenVerifier(config.serviceAuth)
    : null;
  if (!serviceVerifier) {
    logger.warn(
      'SCHEDULER_SERVICE_JWT_SECRET is unset — POST /internal/v1/command-intents/validate is DARK (503)',
    );
  }

  const machineExecutionService = new MachineExecutionService({
    gateActuators: gateRegistry.machineActuatorsMap(),
    repository: executions,
    capabilities: deviceCapabilities,
    approvedLineageAnchor,
    siteCanonicalGateId: config.siteCanonicalGateId,
    allowMachineCommands: config.allowMachineCommands,
    clock: () => Date.now(),
    randomId: randomUUID,
  });

  const revocationStore = config.revocation.redisUrl
    ? new RedisRevocationStore(config.revocation.redisUrl, config.revocation.timeoutMs)
    : undefined;
  if (revocationStore) {
    logger.info(
      {
        host: revocationStore.endpoint.host,
        port: revocationStore.endpoint.port,
        db: revocationStore.endpoint.db,
        tls: revocationStore.endpoint.tls,
      },
      'operator JWT revocation store is ARMED',
    );
  } else {
    logger.warn('REVOCATION_REDIS_URL is unset — operator JWT revocation checks are disabled');
  }

  let shuttingDown = false;
  const app = buildServer({
    verifier: new JwtTokenVerifier({
      secret: config.auth.jwtSecret,
      issuer: config.auth.jwtIssuer,
      audience: config.auth.jwtAudience,
      revocationStore,
    }),
    commandService: primaryEntry.commandService,
    snapshot: () => primaryEntry.controller.snapshot(),
    site: config.site,
    endpoint,
    rateLimit: config.rateLimit,
    deviceCapabilities,
    serviceVerifier,
    receipts,
    clock: () => Date.now(),
    approvedLineageAnchor,
    siteCanonicalGateId: config.siteCanonicalGateId,
    metrics,
    machineExecutionService,
    corsOrigins: config.corsOrigins,
    gateRegistry,
    snapshotsByCanonicalGateId: () => gateRegistry.snapshotsByCanonicalGateId(),
    readinessChecks: {
      database: storage.checkReady,
      revocationStore: revocationStore
        ? createCoalescedReadinessProbe(() =>
            revocationStore.ping().then(
              () => true,
              () => false,
            ),
          )
        : undefined,
      actuator: config.allowMachineCommands
        ? () => gateRegistry.areMachineGatesReady()
        : () => {
            gateRegistry.touchAllSnapshots();
            return true;
          },
      isShuttingDown: () => shuttingDown,
    },
  });

  gateRegistry.startAll();
  const server = app.listen(config.httpPort, config.httpHost, () => {
    const baseLog = {
      gateCount: runtimeEntries.length,
      host: config.httpHost,
      port: config.httpPort,
    };
    if (runtimeEntries.length > 1) {
      logger.info(
        { ...baseLog, gateIds: runtimeEntries.map((entry) => entry.gateId) },
        'scada-gate-control started',
      );
      return;
    }
    logger.info(
      { ...baseLog, site: config.site, endpoint, intervalMs: config.modbus.pollIntervalMs },
      'scada-gate-control started',
    );
  });

  const shutdown = (signal: string): void => {
    if (shuttingDown) return;
    logger.info({ signal }, 'shutting down');
    void runGracefulShutdown({
      markShuttingDown: () => {
        shuttingDown = true;
      },
      stopPolling: () => gateRegistry.stopAll(),
      closeServer: () =>
        new Promise<void>((resolve) => {
          server.close(() => resolve());
          server.closeIdleConnections?.();
        }),
      closeTransports: () => gateRegistry.closeTransports(),
      closeRevocationStore: () => (revocationStore ? revocationStore.close() : Promise.resolve()),
      closeStorage: () => storage.close(),
    }).finally(() => process.exit(0));
  };
  process.on('SIGINT', () => shutdown('SIGINT'));
  process.on('SIGTERM', () => shutdown('SIGTERM'));
}

void main().catch((error) => {
  logger.error({ err: error instanceof Error ? error.message : String(error) }, 'failed to start');
  process.exit(1);
});
