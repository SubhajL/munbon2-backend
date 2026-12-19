export class InvalidQueryParameterError extends Error {
  readonly statusCode = 400;
  readonly isOperational = true;

  constructor(message: string) {
    super(message);
    this.name = 'InvalidQueryParameterError';
  }
}

const SAFE_SQL_IDENTIFIER_RE = /^[A-Za-z_][A-Za-z0-9_]*$/;

const TIME_BUCKET_INTERVALS: ReadonlyMap<string, string> = new Map<string, string>([
  ['1m', '1 minute'],
  ['1 minute', '1 minute'],
  ['5m', '5 minutes'],
  ['5 minutes', '5 minutes'],
  ['15m', '15 minutes'],
  ['15 minutes', '15 minutes'],
  ['30m', '30 minutes'],
  ['30 minutes', '30 minutes'],
  ['1h', '1 hour'],
  ['1 hour', '1 hour'],
  ['6h', '6 hours'],
  ['6 hours', '6 hours'],
  ['12h', '12 hours'],
  ['12 hours', '12 hours'],
  ['1d', '1 day'],
  ['1 day', '1 day'],
  ['7d', '7 days'],
  ['7 days', '7 days'],
  ['1w', '1 week'],
  ['1 week', '1 week'],
]);

export function resolveSortOrder(
  raw: unknown,
  defaultOrder: 'ASC' | 'DESC' = 'DESC'
): 'ASC' | 'DESC' {
  if (raw === undefined || raw === null || raw === '') {
    return defaultOrder;
  }
  if (typeof raw !== 'string') {
    throw new InvalidQueryParameterError('Invalid sortOrder. Must be asc or desc');
  }
  const normalized = raw.trim().toLowerCase();
  if (normalized === 'asc') {
    return 'ASC';
  }
  if (normalized === 'desc') {
    return 'DESC';
  }
  throw new InvalidQueryParameterError('Invalid sortOrder. Must be asc or desc');
}

export function resolveAllowlistedColumn(
  raw: unknown,
  allowed: ReadonlyMap<string, string>,
  defaultKey: string,
  paramName = 'sortBy'
): string {
  if (raw === undefined || raw === null || raw === '') {
    const fallback = allowed.get(defaultKey);
    if (!fallback) {
      throw new InvalidQueryParameterError(`Invalid default ${paramName}`);
    }
    return fallback;
  }
  if (typeof raw !== 'string') {
    throw new InvalidQueryParameterError(`Invalid ${paramName}`);
  }
  const key = raw.trim();
  const resolved = allowed.get(key);
  if (!resolved) {
    throw new InvalidQueryParameterError(`Invalid ${paramName}`);
  }
  return resolved;
}

export function resolveTimeBucketInterval(
  raw: unknown,
  defaultInterval?: string
): string {
  if (raw === undefined || raw === null || raw === '') {
    if (defaultInterval !== undefined) {
      const resolvedDefault = TIME_BUCKET_INTERVALS.get(defaultInterval.trim().toLowerCase());
      if (resolvedDefault) {
        return resolvedDefault;
      }
    }
    throw new InvalidQueryParameterError('Invalid interval');
  }
  if (typeof raw !== 'string') {
    throw new InvalidQueryParameterError('Invalid interval');
  }
  const resolved = TIME_BUCKET_INTERVALS.get(raw.trim().toLowerCase());
  if (!resolved) {
    throw new InvalidQueryParameterError('Invalid interval');
  }
  return resolved;
}

export function assertSafeSqlIdentifier(raw: string, label: string): string {
  if (typeof raw !== 'string' || !SAFE_SQL_IDENTIFIER_RE.test(raw)) {
    throw new Error(`Invalid SQL identifier for ${label}`);
  }
  return raw;
}
