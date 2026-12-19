const { Pool } = require('pg');
const { loadConfiguration } = require('../src/config');
const logger = require('../src/utils/logger');
const { WaterLevelLocationListener } = require('../src/services/waterLevelLocationListener');

async function main() {
  const cfg = loadConfiguration(process.env);
  const sensorDbPool = new Pool({ ...cfg.timescale, max: 2 });
  const configDbPool = new Pool({ ...cfg.configDb, max: 2 });
  const listener = new WaterLevelLocationListener({
    sensorDbPool,
    configDbPool,
    logger
  });

  let stopping = false;
  const shutdown = async () => {
    if (stopping) return;
    stopping = true;
    await listener.stop();
    await Promise.allSettled([sensorDbPool.end(), configDbPool.end()]);
    process.exit(0);
  };

  process.on('SIGTERM', shutdown);
  process.on('SIGINT', shutdown);

  try {
    await listener.start();
  } catch (error) {
    await listener.stop();
    await Promise.allSettled([sensorDbPool.end(), configDbPool.end()]);
    throw error;
  }
}

if (require.main === module) {
  main().catch((error) => {
    logger.error({ error }, 'run-waterlevel-listener failed');
    process.exit(1);
  });
}

module.exports = { main };
