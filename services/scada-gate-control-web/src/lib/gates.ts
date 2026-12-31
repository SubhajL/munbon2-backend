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

/** Return true when a UTF-16 string contains any lone high or low surrogate. */
export function hasUnpairedSurrogate(value: string): boolean {
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (code >= 0xd800 && code <= 0xdbff) {
      const next = i + 1 < value.length ? value.charCodeAt(i + 1) : 0;
      if (next < 0xdc00 || next > 0xdfff) return true;
      i += 1;
    } else if (code >= 0xdc00 && code <= 0xdfff) {
      return true;
    }
  }
  return false;
}

/**
 * Validate gate IDs at the web URL-encodability boundary (mirrors the
 * scada-gate-control grammar and additionally rejects unpaired UTF-16
 * surrogates so `encodeURIComponent` can never throw `URIError`).
 */
export function validateGateId(value: unknown): string | null {
  if (typeof value !== "string" || value.length === 0 || value.length > 128)
    return null;
  if (hasUnpairedSurrogate(value)) return null;
  if (/\s/.test(value) || value === "." || value === "..") return null;
  if (/[\\/?#%\x00-\x1f\x7f-\x9f]/.test(value)) return null;
  if (new Set(["__proto__", "constructor", "prototype"]).has(value))
    return null;
  if (/:\/\/|@/.test(value)) return null;
  return value;
}
