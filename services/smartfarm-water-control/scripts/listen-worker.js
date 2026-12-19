const { loadConfiguration } = require('../src/config');
const logger = require('../src/utils/logger');
const { createSmartfarmRuntime } = require('../src/runtime/smartfarmRuntime');

async function main() {
  const cfg = loadConfiguration(process.env);
  cfg.outbox.enabled = true;
  if (process.env.ENABLE_DB_LISTENER === undefined) {
    cfg.listener.enabled = true;
  }

  const runtime = createSmartfarmRuntime({ mode: 'sensor-worker', logger }, cfg);

  const shutdown = async () => {
    await runtime.stopRuntime();
    process.exit(0);
  };

  process.on('SIGTERM', shutdown);
  process.on('SIGINT', shutdown);

  await runtime.startRuntime();
}

if (require.main === module) {
  main().catch((error) => {
    logger.error({ error }, 'listen-worker failed');
    process.exit(1);
  });
}

module.exports = { main };
