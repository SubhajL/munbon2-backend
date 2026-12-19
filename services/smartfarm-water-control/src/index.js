const { loadConfiguration } = require('./config');
const logger = require('./utils/logger');
const { createSmartfarmRuntime } = require('./runtime/smartfarmRuntime');

class SmartFarmWaterControlApp {
  constructor(deps = {}, runtimeConfig = null) {
    this.runtime = createSmartfarmRuntime(deps, runtimeConfig || loadConfiguration(process.env));
  }

  get app() {
    return this.runtime.app;
  }

  get services() {
    return this.runtime.services;
  }

  get controller() {
    return this.runtime.controller;
  }

  async start() {
    return this.runtime.startRuntime();
  }

  async shutdown() {
    return this.runtime.stopRuntime();
  }
}

function runFromCli() {
  const mode = process.env.SMARTFARM_RUNTIME_MODE || 'api';
  const app = new SmartFarmWaterControlApp({ mode });

  const handleSignal = async () => {
    await app.shutdown();
    process.exit(0);
  };

  process.on('SIGTERM', handleSignal);
  process.on('SIGINT', handleSignal);

  process.on('unhandledRejection', (reason, promise) => {
    logger.error({ reason, promise }, 'Unhandled rejection');
  });

  process.on('uncaughtException', (error) => {
    logger.error({ error }, 'Uncaught exception');
    process.exit(1);
  });

  app.start().catch((error) => {
    logger.error({ error }, 'Failed to start application');
    process.exit(1);
  });
}

if (require.main === module) {
  runFromCli();
}

module.exports = {
  SmartFarmWaterControlApp,
  createSmartfarmRuntime
};
