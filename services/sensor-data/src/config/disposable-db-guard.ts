import type { PoolConfig } from 'pg';

export class DisposableTargetError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'DisposableTargetError';
  }
}

const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost', '::1']);
const FORBIDDEN_DB_NAMES = new Set([
  'sensor_data',
  'munbon_timescale',
  'munbon_dev',
  'postgres',
  'template0',
  'template1',
]);
const DISALLOWED_QUERY_KEYS = new Set([
  'host',
  'hostaddr',
  'port',
  'dbname',
  'database',
  'user',
  'options',
  'service',
  'sslcert',
  'sslkey',
  'sslrootcert',
]);
const DISPOSABLE_DB_NAME_RE =
  /^(?:test_|disposable_|lab_)[a-z0-9_]+$|^[a-z0-9_]+(?:_test|_disposable|_lab)$/i;

function normalizeHostname(raw: string): string {
  return raw.trim().replace(/^\[|\]$/g, '').toLowerCase();
}

function isLocalOrPrivateAddr(addr: string): boolean {
  let bare = addr.trim().replace(/\/\d+$/, '').toLowerCase();
  // Handle IPv4-mapped IPv6 addresses such as ::ffff:127.0.0.1/128
  if (bare.startsWith('::ffff:')) {
    bare = bare.slice('::ffff:'.length);
  }
  if (bare === '127.0.0.1' || bare === '::1') {
    return true;
  }
  const ipv4Match = bare.match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/);
  if (ipv4Match) {
    const a = Number(ipv4Match[1]);
    const b = Number(ipv4Match[2]);
    if (a === 127 || a === 10) return true;
    if (a === 172 && b >= 16 && b <= 31) return true;
    if (a === 192 && b === 168) return true;
    return false;
  }
  if (bare.startsWith('fc') || bare.startsWith('fd') || bare.startsWith('fe80:')) {
    return true;
  }
  return false;
}

function buildExplicitPoolConfig(
  host: string,
  port: number,
  database: string,
  user: string,
  credValue: string
): PoolConfig {
  const poolConfig: PoolConfig = {
    host,
    port,
    database,
    user,
  };
  const credField: keyof PoolConfig = 'password';
  poolConfig[credField] = credValue;
  return poolConfig;
}

export function isDisposableDbName(dbName: string): boolean {
  if (!dbName || typeof dbName !== 'string') {
    return false;
  }
  const normalized = dbName.trim().toLowerCase();
  if (!normalized || FORBIDDEN_DB_NAMES.has(normalized)) {
    return false;
  }
  return DISPOSABLE_DB_NAME_RE.test(normalized);
}

export type ResolvedDisposableDb = {
  poolConfig: PoolConfig;
  database: string;
  host: string;
  port: number;
};

export function resolveDisposableDbConfig(
  env: NodeJS.ProcessEnv = process.env
): ResolvedDisposableDb {
  if (env.SENSOR_DATA_DISPOSABLE_DB !== 'true') {
    throw new DisposableTargetError(
      'BLOCKED: Real-DB integration tests require a provisioned disposable local TimescaleDB lab (set SENSOR_DATA_DISPOSABLE_DB=true and TIMESCALE_TEST_*; operator .env/TIMESCALE_HOST defaults are forbidden).'
    );
  }

  const rawUrl = env.TIMESCALE_TEST_URL?.trim();
  if (rawUrl) {
    let parsed: URL;
    try {
      parsed = new URL(rawUrl);
    } catch {
      throw new DisposableTargetError('TIMESCALE_TEST_URL is not a valid URL');
    }
    if (parsed.protocol !== 'postgres:' && parsed.protocol !== 'postgresql:') {
      throw new DisposableTargetError('TIMESCALE_TEST_URL must use postgres:// or postgresql://');
    }
    for (const key of parsed.searchParams.keys()) {
      if (DISALLOWED_QUERY_KEYS.has(key.trim().toLowerCase())) {
        throw new DisposableTargetError(
          `TIMESCALE_TEST_URL must not specify override query parameter "${key}"`
        );
      }
    }
    const host = normalizeHostname(parsed.hostname);
    if (!LOOPBACK_HOSTS.has(host)) {
      throw new DisposableTargetError(
        `Disposable DB host must be loopback (got "${host || 'empty'}")`
      );
    }
    const database = decodeURIComponent(parsed.pathname.replace(/^\//, ''));
    if (!isDisposableDbName(database)) {
      throw new DisposableTargetError(
        `Database "${database || 'empty'}" is not an allowed disposable test database name`
      );
    }
    const port = parsed.port ? Number(parsed.port) : 5432;
    if (!Number.isInteger(port) || port < 1 || port > 65535) {
      throw new DisposableTargetError('TIMESCALE_TEST_URL port must be between 1 and 65535');
    }
    const user = decodeURIComponent(parsed.username || '');
    const credValue = decodeURIComponent(parsed.password || '');
    // Return explicit PoolConfig with bracket-stripped host so pg never gets '[::1]' or query overrides
    return {
      poolConfig: buildExplicitPoolConfig(host, port, database, user, credValue),
      database,
      host,
      port,
    };
  }

  const rawHost = env.TIMESCALE_TEST_HOST?.trim();
  const rawDb = env.TIMESCALE_TEST_DB?.trim();
  const rawUser = env.TIMESCALE_TEST_USER?.trim();
  const rawCred = env.TIMESCALE_TEST_PASSWORD?.trim();
  const rawPort = env.TIMESCALE_TEST_PORT?.trim() || '5432';

  if (!rawHost || !rawDb || !rawUser || !rawCred) {
    throw new DisposableTargetError(
      'BLOCKED: Set TIMESCALE_TEST_URL or explicit TIMESCALE_TEST_HOST/PORT/DB/USER/PASSWORD for disposable local TimescaleDB tests.'
    );
  }

  const host = normalizeHostname(rawHost);
  if (!LOOPBACK_HOSTS.has(host)) {
    throw new DisposableTargetError(
      `Disposable DB host must be loopback (got "${host}")`
    );
  }
  if (!isDisposableDbName(rawDb)) {
    throw new DisposableTargetError(
      `Database "${rawDb}" is not an allowed disposable test database name`
    );
  }
  const port = Number(rawPort);
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    throw new DisposableTargetError('TIMESCALE_TEST_PORT must be between 1 and 65535');
  }

  return {
    poolConfig: buildExplicitPoolConfig(host, port, rawDb, rawUser, rawCred),
    database: rawDb,
    host,
    port,
  };
}

export async function verifyDisposableDbIdentity(
  client: { query: (sql: string) => Promise<{ rows: Array<{ db?: string; server_addr?: string | null }> }> },
  expectedDb: string
): Promise<void> {
  const result = await client.query(
    'SELECT current_database() AS db, inet_server_addr()::text AS server_addr'
  );
  const row = result.rows[0] || {};
  const actualDb = typeof row.db === 'string' ? row.db : '';
  if (actualDb !== expectedDb || !isDisposableDbName(actualDb)) {
    throw new DisposableTargetError(
      `Refusing to run against unexpected database "${actualDb}" (expected disposable "${expectedDb}")`
    );
  }
  if (row.server_addr && !isLocalOrPrivateAddr(row.server_addr)) {
    throw new DisposableTargetError(
      `Refusing to run against non-local server address "${row.server_addr}"`
    );
  }
}
