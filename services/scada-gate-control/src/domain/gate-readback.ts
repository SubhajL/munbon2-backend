/**
 * PR 6.3b — pure projection from live GateSnapshot(s) onto the machine-boundary
 * capabilities map. NOTHING here actuates or writes.
 */
import type { GateSnapshot } from '../state/store';
import type { DeviceCapability, DeviceCapabilitySnapshot } from './machine-boundary';

export type MachineGateReadback = {
  readonly device_id: string;
  readonly adapter_gate_id: string;
  /** The raw holding-register level (1..4 for the Waste Way gate), or null when unavailable. */
  readonly observed_level: number | null;
  readonly quality: string;
};

export type GateReadbackSnapshot = {
  readonly capability_release_id: string;
  readonly capability_hash: string;
  readonly observed_at: string;
  readonly gates: Readonly<Record<string, MachineGateReadback>>;
};

export function projectMultiGateReadback(
  snapshot: DeviceCapabilitySnapshot,
  liveByCanonicalGateId: Readonly<Record<string, GateSnapshot>>,
  observedAtIso: string,
): GateReadbackSnapshot {
  const capabilities = snapshot.capabilities as Readonly<Record<string, DeviceCapability>>;
  const entries = Object.entries(capabilities).map(([gateId, capability]) => {
    const live = Object.prototype.hasOwnProperty.call(liveByCanonicalGateId, gateId)
      ? liveByCanonicalGateId[gateId]
      : undefined;
    const readback: MachineGateReadback = live
      ? {
          device_id: capability.device_id,
          adapter_gate_id: capability.adapter_gate_id,
          observed_level: live.gateLevel.raw,
          quality: live.gateLevel.quality,
        }
      : {
          device_id: capability.device_id,
          adapter_gate_id: capability.adapter_gate_id,
          observed_level: null,
          quality: 'unavailable',
        };
    return [gateId, readback] as const;
  });
  return {
    capability_release_id: snapshot.capability_release_id,
    capability_hash: snapshot.capability_hash,
    observed_at: observedAtIso,
    // Object.fromEntries writes OWN properties — a hostile gate id (already rejected by the
    // 6.1a loader) cannot pollute the prototype.
    gates: Object.fromEntries(entries),
  };
}

export function projectGateReadback(
  snapshot: DeviceCapabilitySnapshot,
  gate: GateSnapshot,
  siteCanonicalGateId: string | null,
  observedAtIso: string,
): GateReadbackSnapshot {
  const liveByCanonicalGateId = siteCanonicalGateId !== null ? { [siteCanonicalGateId]: gate } : {};
  return projectMultiGateReadback(snapshot, liveByCanonicalGateId, observedAtIso);
}
