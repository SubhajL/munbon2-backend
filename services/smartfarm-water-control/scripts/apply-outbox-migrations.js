const { Pool } = require('pg');
const { loadConfiguration } = require('../src/config');
const {
  applyOutboxMigrations,
  getOutboxMigrationStatus,
  verifyOutboxSchemaReadiness
} = require('../src/migrations/outboxMigrationRunner');

async function main() {
  const command = process.argv[2] || 'status';
  if (!['apply', 'status', 'verify'].includes(command)) {
    throw new Error('Usage: apply-outbox-migrations.js <apply|status|verify>');
  }

  const cfg = loadConfiguration(process.env);
  if (!cfg.timescale.host || !cfg.timescale.database || !cfg.timescale.user) {
    throw new Error('TIMESCALE_HOST, TIMESCALE_DB, and TIMESCALE_USER are required');
  }

  const pool = new Pool({ ...cfg.timescale, max: 2 });
  try {
    if (command === 'apply') {
      const result = await applyOutboxMigrations(pool);
      process.stdout.write(`${JSON.stringify(result, null, 2)}\n`);
      return;
    }
    if (command === 'status') {
      const result = await getOutboxMigrationStatus(pool);
      process.stdout.write(`${JSON.stringify(result, null, 2)}\n`);
      return;
    }
    const result = await verifyOutboxSchemaReadiness(pool);
    process.stdout.write(`${JSON.stringify(result, null, 2)}\n`);
  } finally {
    await pool.end();
  }
}

if (require.main === module) {
  main().catch((error) => {
    process.stderr.write(`outbox migration command failed: ${error.message}\n`);
    process.exit(1);
  });
}

module.exports = { main };
