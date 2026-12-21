/**
 * Multi-gate runtime registry. Uses ES Maps (never plain objects indexed by
 * untrusted gate IDs) to prevent prototype-pollution lookups.
 *
 * Scoped strictly to `/api/*` and lifecycle management (`index.ts`). MUST NOT
 * be passed into `/internal/*` (`InternalDeps`) so the internal router retains
 * its compile-time zero-actuator invariant.
 */
import type { GateCoords } from '../domain/gates-config';
import type { GateRegisterMap } from '../domain/registers';
import { isWritableQuality, type MarkerColor, type Quality } from '../domain/quality';
import type { CommandService } from '../services/command-service';
import type { ModbusTransport } from '../transport/types';
import type { GateActuator, GateController } from './gate-controller';
import type { GateSnapshot } from './store';

export type GateEndpoint = {
  readonly host: string;
  readonly port: number;
  readonly unitId: number;
};

export type GateRuntimeEntry = {
  readonly gateId: string;
  readonly name: string;
  readonly canonicalGateId: string | null;
  readonly endpoint: GateEndpoint;
  readonly registers: GateRegisterMap;
  readonly coords?: GateCoords;
  readonly transport: ModbusTransport;
  readonly controller: GateController;
  readonly commandService: CommandService;
};

export type SiteSummary = {
  readonly id: string;
  readonly name: string;
  readonly connection: Quality;
  readonly markerColor: MarkerColor;
  readonly lastUpdated: string | null;
  readonly coords?: GateCoords;
};

export type MachineActuatorEntry = {
  readonly actuator: GateActuator;
  readonly registers: GateRegisterMap;
};

export class GateRegistry {
  private readonly entries: readonly GateRuntimeEntry[];
  private readonly byGateId = new Map<string, GateRuntimeEntry>();
  private readonly byCanonicalGateId = new Map<string, GateRuntimeEntry>();

  constructor(entries: readonly GateRuntimeEntry[]) {
    this.entries = [...entries];
    for (const entry of this.entries) {
      if (this.byGateId.has(entry.gateId)) {
        throw new Error(`Duplicate gateId '${entry.gateId}' in GateRegistry`);
      }
      this.byGateId.set(entry.gateId, entry);
      if (entry.canonicalGateId !== null) {
        if (this.byCanonicalGateId.has(entry.canonicalGateId)) {
          throw new Error(`Duplicate canonicalGateId '${entry.canonicalGateId}' in GateRegistry`);
        }
        this.byCanonicalGateId.set(entry.canonicalGateId, entry);
      }
    }
  }

  get all(): readonly GateRuntimeEntry[] {
    return this.entries;
  }

  getByGateId(gateId: string): GateRuntimeEntry | undefined {
    return this.byGateId.get(gateId);
  }

  getByCanonicalGateId(canonicalGateId: string): GateRuntimeEntry | undefined {
    return this.byCanonicalGateId.get(canonicalGateId);
  }

  listSiteSummaries(): SiteSummary[] {
    return this.entries.map((entry) => {
      const snapshot = entry.controller.snapshot();
      return {
        id: entry.gateId,
        name: entry.name,
        connection: snapshot.connection,
        markerColor: snapshot.markerColor,
        lastUpdated: snapshot.lastUpdated,
        ...(entry.coords ? { coords: entry.coords } : {}),
      };
    });
  }

  snapshotsByCanonicalGateId(): Readonly<Record<string, GateSnapshot>> {
    const pairs: Array<readonly [string, GateSnapshot]> = [];
    for (const [canonicalGateId, entry] of this.byCanonicalGateId.entries()) {
      pairs.push([canonicalGateId, entry.controller.snapshot()]);
    }
    return Object.fromEntries(pairs);
  }

  machineActuatorsMap(): ReadonlyMap<string, MachineActuatorEntry> {
    const map = new Map<string, MachineActuatorEntry>();
    for (const [canonicalGateId, entry] of this.byCanonicalGateId.entries()) {
      map.set(canonicalGateId, { actuator: entry.controller, registers: entry.registers });
    }
    return map;
  }

  /** Touch every gate snapshot (for dark-mode readiness probes). */
  touchAllSnapshots(): void {
    for (const entry of this.entries) {
      entry.controller.snapshot();
    }
  }

  /** True iff >= 1 canonical gate is configured and every canonical gate has writable quality. */
  areMachineGatesReady(): boolean {
    if (this.byCanonicalGateId.size === 0) return false;
    for (const entry of this.byCanonicalGateId.values()) {
      if (!isWritableQuality(entry.controller.snapshot().gateLevel.quality)) {
        return false;
      }
    }
    return true;
  }

  startAll(): void {
    for (const entry of this.entries) {
      entry.controller.start();
    }
  }

  stopAll(): void {
    for (const entry of this.entries) {
      entry.controller.stop();
    }
  }

  async closeTransports(): Promise<void> {
    await Promise.allSettled(this.entries.map((entry) => entry.transport.close()));
  }
}
