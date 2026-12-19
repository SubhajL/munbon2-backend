const crypto = require('crypto');
const fs = require('fs');
const path = require('path');

const DEFAULT_MIGRATIONS_DIR = path.resolve(__dirname, '../../migrations/outbox');
const REQUIRED_TRIGGERS = [
  { table: 'moisture_readings', trigger: 'trigger_outbox_moisture_reading' },
  { table: 'water_level_readings', trigger: 'trigger_outbox_water_level_reading' }
];
const REQUIRED_COLUMNS = [
  { table: 'moisture_readings', column: 'moisture_surface_pct' },
  { table: 'water_level_readings', column: 'level_cm' }
];

function computeMigrationChecksum(upSql, downSql) {
  return crypto
    .createHash('sha256')
    .update(`up\0${upSql}\0down\0${downSql}`)
    .digest('hex');
}

function loadOutboxMigrations(migrationsDir = DEFAULT_MIGRATIONS_DIR) {
  const files = fs.readdirSync(migrationsDir);
  const ids = files
    .filter((name) => name.endsWith('.up.sql'))
    .map((name) => name.slice(0, -'.up.sql'.length))
    .sort();

  return ids.map((id) => {
    const upPath = path.join(migrationsDir, `${id}.up.sql`);
    const downPath = path.join(migrationsDir, `${id}.down.sql`);
    if (!fs.existsSync(downPath)) {
      throw new Error(`Incomplete outbox migration pair for ${id}: missing .down.sql`);
    }
    const upSql = fs.readFileSync(upPath, 'utf8');
    const downSql = fs.readFileSync(downPath, 'utf8');
    return {
      id,
      upSql,
      downSql,
      checksum: computeMigrationChecksum(upSql, downSql)
    };
  });
}

function readOutboxManifest(migrationsDir = DEFAULT_MIGRATIONS_DIR) {
  const manifestPath = path.join(migrationsDir, 'manifest.json');
  const raw = fs.readFileSync(manifestPath, 'utf8');
  return JSON.parse(raw);
}

function buildExpectedManifest(migrationsDir = DEFAULT_MIGRATIONS_DIR) {
  const migrations = loadOutboxMigrations(migrationsDir);
  return Object.fromEntries(migrations.map((m) => [m.id, m.checksum]));
}

async function applyOutboxMigrations(pool, options = {}) {
  const migrationsDir = options.migrationsDir || DEFAULT_MIGRATIONS_DIR;
  const migrations = loadOutboxMigrations(migrationsDir);
  const manifest = readOutboxManifest(migrationsDir);
  const computedEntries = migrations
    .map((m) => [m.id, m.checksum])
    .sort(([a], [b]) => a.localeCompare(b));
  const manifestEntries = Object.entries(manifest).sort(([a], [b]) => a.localeCompare(b));
  if (JSON.stringify(computedEntries) !== JSON.stringify(manifestEntries)) {
    throw new Error('Outbox migration manifest.json drift');
  }

  const client = await pool.connect();
  try {
    await client.query('BEGIN');
    await client.query('CREATE SCHEMA IF NOT EXISTS water_control_smartfarm');
    await client.query(`
      CREATE TABLE IF NOT EXISTS water_control_smartfarm.outbox_schema_migrations (
        migration_id TEXT PRIMARY KEY,
        checksum TEXT NOT NULL CHECK (checksum ~ '^[0-9a-f]{64}$'),
        applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
      )
    `);

    const appliedResult = await client.query(
      'SELECT migration_id, checksum FROM water_control_smartfarm.outbox_schema_migrations ORDER BY migration_id'
    );
    const appliedById = new Map(
      (appliedResult.rows || []).map((row) => [row.migration_id, row.checksum])
    );

    const applied = [];
    for (const migration of migrations) {
      const existingChecksum = appliedById.get(migration.id);
      if (existingChecksum) {
        if (existingChecksum !== migration.checksum) {
          throw new Error(`Applied outbox migration checksum drift for ${migration.id}`);
        }
        continue;
      }
      await client.query(migration.upSql);
      await client.query(
        'INSERT INTO water_control_smartfarm.outbox_schema_migrations (migration_id, checksum) VALUES ($1, $2)',
        [migration.id, migration.checksum]
      );
      applied.push(migration.id);
    }

    await client.query('COMMIT');
    return { applied, total: migrations.length };
  } catch (error) {
    try {
      await client.query('ROLLBACK');
    } catch {
      // Preserve original failure
    }
    throw error;
  } finally {
    client.release();
  }
}

async function getOutboxMigrationStatus(pool, options = {}) {
  const migrationsDir = options.migrationsDir || DEFAULT_MIGRATIONS_DIR;
  const expected = buildExpectedManifest(migrationsDir);
  const result = await pool.query(
    'SELECT migration_id, checksum FROM water_control_smartfarm.outbox_schema_migrations ORDER BY migration_id'
  );
  const applied = Object.fromEntries(
    (result.rows || []).map((row) => [row.migration_id, row.checksum])
  );
  return { expected, applied };
}

async function verifyOutboxSchemaReadiness(client, options = {}) {
  const migrationsDir = options.migrationsDir || DEFAULT_MIGRATIONS_DIR;
  let expectedManifest = options.expectedManifest;
  if (!expectedManifest) {
    const computed = buildExpectedManifest(migrationsDir);
    const manifest = readOutboxManifest(migrationsDir);
    const computedEntries = Object.entries(computed).sort(([a], [b]) => a.localeCompare(b));
    const manifestEntries = Object.entries(manifest).sort(([a], [b]) => a.localeCompare(b));
    if (JSON.stringify(computedEntries) !== JSON.stringify(manifestEntries)) {
      throw new Error('OUTBOX_SCHEMA_MISMATCH: tracked manifest.json drift');
    }
    expectedManifest = computed;
  }

  const migrationsResult = await client.query(
    'SELECT migration_id, checksum FROM water_control_smartfarm.outbox_schema_migrations ORDER BY migration_id'
  );
  const appliedEntries = (migrationsResult.rows || [])
    .map((row) => [row.migration_id, row.checksum])
    .sort(([a], [b]) => a.localeCompare(b));
  const expectedEntries = Object.entries(expectedManifest).sort(([a], [b]) => a.localeCompare(b));

  if (expectedEntries.length === 0 || JSON.stringify(appliedEntries) !== JSON.stringify(expectedEntries)) {
    throw new Error('OUTBOX_SCHEMA_MISMATCH: applied outbox migrations do not match tracked manifest');
  }

  const triggerNames = REQUIRED_TRIGGERS.map((item) => item.trigger);
  const triggerResult = await client.query(
    `
      SELECT tgname
      FROM pg_trigger
      WHERE (
        (tgrelid = to_regclass('public.moisture_readings') AND tgname = 'trigger_outbox_moisture_reading')
        OR (tgrelid = to_regclass('public.water_level_readings') AND tgname = 'trigger_outbox_water_level_reading')
      )
        AND NOT tgisinternal
        AND tgenabled <> 'D'
    `
  );
  const presentTriggers = new Set((triggerResult.rows || []).map((row) => row.tgname));
  for (const required of REQUIRED_TRIGGERS) {
    if (!presentTriggers.has(required.trigger)) {
      throw new Error(`OUTBOX_TRIGGER_MISSING: required enabled trigger ${required.trigger} on public.${required.table} is absent`);
    }
  }

  return { ok: true, appliedCount: appliedEntries.length, triggers: triggerNames };
}

module.exports = {
  DEFAULT_MIGRATIONS_DIR,
  REQUIRED_TRIGGERS,
  REQUIRED_COLUMNS,
  computeMigrationChecksum,
  loadOutboxMigrations,
  readOutboxManifest,
  buildExpectedManifest,
  applyOutboxMigrations,
  getOutboxMigrationStatus,
  verifyOutboxSchemaReadiness
};
