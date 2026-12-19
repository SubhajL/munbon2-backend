import type { RequestHandler } from 'express';

const AUTHORITY_ORIGIN_PATTERN = /^https?:\/\/[^/]+$/i;
// eslint-disable-next-line no-control-regex
const CONTROL_CHARS = /[\u0000-\u001f\u007f]/;
// eslint-disable-next-line no-control-regex
const FORBIDDEN_ORIGIN_CHARS = /[\s\u0000-\u001f\u007f@?#\\]/;

/**
 * Strictly parses a comma-separated `CORS_ORIGINS` allowlist.
 *
 * - Unset or empty string -> `[]` (cross-origin deny-all).
 * - Whitespace-only, control chars, or empty comma entries -> throws.
 * - Wildcard `*`, `'null'`, userinfo (`@`), paths/trailing slashes, query/fragment,
 *   or non-http(s) schemes -> throws without echoing raw values.
 */
export function parseCorsOrigins(raw: string | undefined): string[] {
  if (raw === undefined || raw === '') return [];
  if (CONTROL_CHARS.test(raw)) {
    throw new Error('CORS_ORIGINS contains an invalid origin');
  }
  if (raw.trim() === '') {
    throw new Error('CORS_ORIGINS must not be whitespace-only');
  }
  const seen = new Set<string>();
  const origins: string[] = [];
  for (const part of raw.split(',')) {
    const entry = part.trim();
    if (entry === '') {
      throw new Error('CORS_ORIGINS contains an empty origin entry');
    }
    if (entry === '*' || entry.toLowerCase() === 'null') {
      throw new Error('CORS_ORIGINS must not allow wildcard or null origins');
    }
    if (
      FORBIDDEN_ORIGIN_CHARS.test(entry) ||
      entry.endsWith(':') ||
      !AUTHORITY_ORIGIN_PATTERN.test(entry)
    ) {
      throw new Error('CORS_ORIGINS contains an invalid origin');
    }
    let parsed: URL;
    try {
      parsed = new URL(entry);
    } catch {
      throw new Error('CORS_ORIGINS contains an invalid origin');
    }
    if (
      (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') ||
      parsed.username !== '' ||
      parsed.password !== '' ||
      parsed.pathname !== '/' ||
      parsed.search !== '' ||
      parsed.hash !== '' ||
      parsed.origin === 'null'
    ) {
      throw new Error('CORS_ORIGINS contains an invalid origin');
    }
    if (!seen.has(parsed.origin)) {
      seen.add(parsed.origin);
      origins.push(parsed.origin);
    }
  }
  return origins;
}

/**
 * Zero-dependency strict allowlisted CORS middleware scoped to browser-facing routes.
 * Never echoes untrusted origins, never emits `*`, and rejects disallowed preflights (403).
 */
export function createCorsMiddleware(allowedOrigins: readonly string[]): RequestHandler {
  const allowed = new Set(
    allowedOrigins.filter((origin) => origin !== '*' && origin.toLowerCase() !== 'null'),
  );

  return (req, res, next) => {
    res.vary('Origin');
    const origin = req.headers.origin;
    if (typeof origin !== 'string' || origin === '') {
      next();
      return;
    }

    const isPreflight =
      req.method === 'OPTIONS' && typeof req.headers['access-control-request-method'] === 'string';

    if (allowed.has(origin)) {
      res.set('Access-Control-Allow-Origin', origin);
      res.set('Access-Control-Allow-Credentials', 'true');
      if (isPreflight) {
        res.vary('Access-Control-Request-Method');
        res.vary('Access-Control-Request-Headers');
        res.set('Access-Control-Allow-Methods', 'GET, POST, OPTIONS');
        res.set('Access-Control-Allow-Headers', 'Authorization, Content-Type');
        res.set('Access-Control-Max-Age', '600');
        res.status(204).end();
        return;
      }
      next();
      return;
    }

    if (isPreflight) {
      res.set('Cache-Control', 'no-store');
      res.status(403).json({ error: 'origin not allowed' });
      return;
    }

    next();
  };
}
