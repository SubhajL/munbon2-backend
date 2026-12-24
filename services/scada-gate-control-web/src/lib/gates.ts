/**
 * Fixed gate map placement. Coordinates are PLACEHOLDERS until RID provides the
 * real Waste Way lat/lng and the other Phase-2 gate locations.
 */
export type GateCoords = { readonly lng: number; readonly lat: number };

// Placeholder near the Munbon project area (Nakhon Ratchasima). TODO: real coords.
export const GATE_COORDS: Record<string, GateCoords> = {
  "waste-way": { lng: 101.9, lat: 14.9 },
};

export const DEFAULT_MAP_CENTER: GateCoords = { lng: 101.9, lat: 14.9 };
export const DEFAULT_MAP_ZOOM = 12;

/** Resolve configured coordinates before the legacy placement table. */
export function siteCoordinates(site: {
  id: string;
  coords?: GateCoords;
}): GateCoords | undefined {
  if (site.coords) return site.coords;
  return Object.prototype.hasOwnProperty.call(GATE_COORDS, site.id)
    ? GATE_COORDS[site.id]
    : undefined;
}

/** Validate the same gate ID grammar used by scada-gate-control. */
export function validateGateId(value: unknown): string | null {
  if (typeof value !== "string" || value.length === 0 || value.length > 128)
    return null;
  if (/\s/.test(value) || value === "." || value === "..") return null;
  if (/[\\/?#%\x00-\x1f\x7f-\x9f]/.test(value)) return null;
  if (new Set(["__proto__", "constructor", "prototype"]).has(value))
    return null;
  if (/:\/\/|@/.test(value)) return null;
  return value;
}
