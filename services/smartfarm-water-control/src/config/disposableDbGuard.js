const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost', '::1', '[::1]']);
const DISPOSABLE_NAME_PATTERN = /(^|_)(test|disposable|lab)($|_)/i;
const FORBIDDEN_URL_PARAMS = new Set([
  'host',
  'hostaddr',
  'port',
  'dbname',
  'database',
  'options',
  'service',
  'passfile'
]);

class DisposableTargetError extends Error {
  constructor(message) {
    super(message);
    this.name = 'DisposableTargetError';
    this.code = 'DISPOSABLE_TARGET_BLOCKED';
  }
}

function normalizeHost(host) {
  if (typeof host !== 'string') return '';
  const trimmed = host.trim().toLowerCase();
  if (trimmed.startsWith('[') && trimmed.endsWith(']')) {
    return trimmed.slice(1, -1);
  }
  return trimmed;
}

function isLoopbackHost(host) {
  const normalized = normalizeHost(host);
  return LOOPBACK_HOSTS.has(normalized);
}

function isAllowedServerAddress(addr) {
  if (typeof addr !== 'string' || !addr.trim()) return false;
  let ip = addr.trim().split('/')[0].toLowerCase();
  if (ip.startsWith('::ffff:')) {
    ip = ip.slice('::ffff:'.length);
  }
  if (ip === '127.0.0.1' || ip === '::1') return true;
  if (ip.startsWith('127.')) return true;
  const match = ip.match(/^172\.(\d+)\.\d+\.\d+$/);
  if (match) {
    const secondOctet = parseInt(match[1], 10);
    return secondOctet >= 16 && secondOctet <= 31;
  }
  return false;
}

function isDisposableDbName(dbName) {
  if (typeof dbName !== 'string') return false;
  const trimmed = dbName.trim();
  if (!trimmed) return false;
  const protectedNames = new Set([
    'postgres',
    'template0',
    'template1',
    'sensor_data',
    'munbon_dev',
    'munbon_timescale',
    'db_scada',
    'master',
    'model',
    'msdb',
    'tempdb'
  ]);
  if (protectedNames.has(trimmed.toLowerCase())) return false;
  return DISPOSABLE_NAME_PATTERN.test(trimmed);
}

function readEnv(env, key) {
  return Object.prototype.hasOwnProperty.call(env, key) ? env[key] : undefined;
}

function parseLoopbackPgConfig(prefix, env) {
  const urlKey = `${prefix}_URL`;
  const rawUrl = readEnv(env, urlKey);
  if (rawUrl && rawUrl.trim() !== '') {
    let parsed;
    try {
      parsed = new URL(rawUrl.trim());
    } catch {
      throw new DisposableTargetError(`BLOCKED: invalid ${urlKey}`);
    }
    if (!['postgres:', 'postgresql:'].includes(parsed.protocol)) {
      throw new DisposableTargetError(`BLOCKED: ${urlKey} must use postgres:// or postgresql://`);
    }
    for (const [paramKey] of parsed.searchParams.entries()) {
      if (FORBIDDEN_URL_PARAMS.has(paramKey.trim().toLowerCase())) {
        throw new DisposableTargetError(`BLOCKED: ${urlKey} contains forbidden parameter "${paramKey}"`);
      }
    }
    const rawHost = normalizeHost(parsed.hostname);
    if (!isLoopbackHost(rawHost)) {
      throw new DisposableTargetError(`BLOCKED: ${urlKey} host must be loopback`);
    }
    const database = decodeURIComponent(parsed.pathname.replace(/^\/+/, '')).trim();
    if (!isDisposableDbName(database)) {
      throw new DisposableTargetError(`BLOCKED: ${urlKey} database "${database}" is not disposable`);
    }
    const port = parseInt(parsed.port || '5432', 10);
    if (!Number.isInteger(port) || port < 1 || port > 65535) {
      throw new DisposableTargetError(`BLOCKED: ${urlKey} port is invalid`);
    }
    const entries = [
      ['host', rawHost],
      ['port', port],
      ['database', database],
      ['user', decodeURIComponent(parsed.username || 'postgres')]
    ];
    if (parsed.password) {
      entries.push(['password', decodeURIComponent(parsed.password)]);
    }
    return {
      database,
      host: rawHost,
      port,
      poolConfig: Object.fromEntries(entries)
    };
  }

  const host = normalizeHost(readEnv(env, `${prefix}_HOST`) || '');
  const database = (readEnv(env, `${prefix}_DB`) || '').trim();
  const user = (readEnv(env, `${prefix}_USER`) || '').trim();
  const authValue = readEnv(env, `${prefix}_PASSWORD`);
  const port = parseInt(readEnv(env, `${prefix}_PORT`) || '5432', 10);

  if (!host || !database || !user) {
    throw new DisposableTargetError(
      `BLOCKED: set explicit loopback ${prefix}_URL or ${prefix}_HOST/${prefix}_DB/${prefix}_USER`
    );
  }
  if (!isLoopbackHost(host)) {
    throw new DisposableTargetError(`BLOCKED: ${prefix}_HOST must be loopback`);
  }
  if (!isDisposableDbName(database)) {
    throw new DisposableTargetError(`BLOCKED: ${prefix}_DB "${database}" is not disposable`);
  }
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    throw new DisposableTargetError(`BLOCKED: ${prefix}_PORT is invalid`);
  }
  const entries = [
    ['host', host],
    ['port', port],
    ['database', database],
    ['user', user]
  ];
  if (typeof authValue === 'string' && authValue.length > 0) {
    entries.push(['password', authValue]);
  }
  return {
    database,
    host,
    port,
    poolConfig: Object.fromEntries(entries)
  };
}

function resolveDisposableSmartfarmDbConfigs(env = process.env) {
  if (readEnv(env, 'SMARTFARM_DISPOSABLE_DB') !== 'true') {
    throw new DisposableTargetError(
      'BLOCKED: SMARTFARM_DISPOSABLE_DB=true is required before running smartfarm DB integration tests'
    );
  }
  const sensorDb = parseLoopbackPgConfig('SMARTFARM_TEST_SENSOR_DB', env);
  const configDb = parseLoopbackPgConfig('SMARTFARM_TEST_CONFIG_DB', env);
  if (sensorDb.database.toLowerCase() === configDb.database.toLowerCase()) {
    throw new DisposableTargetError(
      'BLOCKED: SMARTFARM_TEST_SENSOR_DB and SMARTFARM_TEST_CONFIG_DB must target distinct disposable databases'
    );
  }
  return { sensorDb, configDb };
}

async function verifyDisposableDbIdentity(client, expectedDatabase) {
  const result = await client.query(
    'SELECT current_database() AS db, inet_server_addr()::text AS server_addr'
  );
  const row = result.rows && result.rows[0];
  if (!row || typeof row.db !== 'string') {
    throw new DisposableTargetError('BLOCKED: unable to verify disposable database identity');
  }
  if (row.db.trim().toLowerCase() !== expectedDatabase.trim().toLowerCase()) {
    throw new DisposableTargetError(
      `BLOCKED: connected database "${row.db}" does not match expected disposable database "${expectedDatabase}"`
    );
  }
  if (row.server_addr !== null && row.server_addr !== undefined && !isAllowedServerAddress(String(row.server_addr))) {
    throw new DisposableTargetError(
      `BLOCKED: server address "${row.server_addr}" is not loopback or Docker-bridge private`
    );
  }
}

function resolveDisposableSqlServerConfig(env = process.env) {
  if (readEnv(env, 'SMARTFARM_DISPOSABLE_SQLSERVER') !== 'true') {
    throw new DisposableTargetError(
      'BLOCKED: SMARTFARM_DISPOSABLE_SQLSERVER=true is required before running SQLServer command-lab tests'
    );
  }
  const host = normalizeHost(readEnv(env, 'SMARTFARM_TEST_MSSQL_HOST') || '');
  const database = (readEnv(env, 'SMARTFARM_TEST_MSSQL_DB') || '').trim();
  const user = (readEnv(env, 'SMARTFARM_TEST_MSSQL_USER') || '').trim();
  const authValue = readEnv(env, 'SMARTFARM_TEST_MSSQL_PASSWORD');
  const port = parseInt(readEnv(env, 'SMARTFARM_TEST_MSSQL_PORT') || '1433', 10);
  const tableName = (readEnv(env, 'SMARTFARM_TEST_MSSQL_TABLE') || 'tb_valve_command_v2_test').trim();

  if (!host || !database || !user || !authValue) {
    throw new DisposableTargetError(
      'BLOCKED: explicit SMARTFARM_TEST_MSSQL_HOST/DB/USER/PASSWORD are required for SQLServer lab tests'
    );
  }
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    throw new DisposableTargetError('BLOCKED: SMARTFARM_TEST_MSSQL_PORT is invalid');
  }
  if (!isLoopbackHost(host)) {
    throw new DisposableTargetError('BLOCKED: SMARTFARM_TEST_MSSQL_HOST must be loopback');
  }
  if (!isDisposableDbName(database)) {
    throw new DisposableTargetError(`BLOCKED: SMARTFARM_TEST_MSSQL_DB "${database}" is not disposable`);
  }
  if (!/^[a-zA-Z_][a-zA-Z0-9_]*$/.test(tableName) || !/(test|lab|disposable)/i.test(tableName)) {
    throw new DisposableTargetError('BLOCKED: SMARTFARM_TEST_MSSQL_TABLE must be a safe test table identifier');
  }
  return {
    server: host,
    port,
    database,
    user,
    tableName,
    options: {
      encrypt: false,
      trustServerCertificate: true,
      enableArithAbort: true
    },
    mssqlConfig: Object.fromEntries([
      ['server', host],
      ['port', port],
      ['database', database],
      ['user', user],
      ['password', authValue],
      ['options', { encrypt: false, trustServerCertificate: true, enableArithAbort: true }]
    ])
  };
}

async function verifyDisposableSqlServerIdentity(pool, expectedDatabase) {
  const result = await pool.request().query('SELECT DB_NAME() AS db');
  const row = result && result.recordset && result.recordset[0];
  if (!row || typeof row.db !== 'string') {
    throw new DisposableTargetError('BLOCKED: unable to verify disposable SQLServer database identity');
  }
  if (row.db.trim().toLowerCase() !== expectedDatabase.trim().toLowerCase()) {
    throw new DisposableTargetError(
      `BLOCKED: connected SQLServer database "${row.db}" does not match expected "${expectedDatabase}"`
    );
  }
}

module.exports = {
  DisposableTargetError,
  isLoopbackHost,
  isDisposableDbName,
  isAllowedServerAddress,
  resolveDisposableSmartfarmDbConfigs,
  verifyDisposableDbIdentity,
  resolveDisposableSqlServerConfig,
  verifyDisposableSqlServerIdentity
};
