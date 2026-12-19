const logger = require('../src/utils/logger');
const { ZipWatcher } = require('../src/services/zipWatcher');

function main() {
  const dir = process.env.ZIP_WATCH_DIR || '/datauploads';
  const watcher = new ZipWatcher({ dir, logger });
  watcher.start();

  const shutdown = () => {
    watcher.stop();
    process.exit(0);
  };

  process.on('SIGTERM', shutdown);
  process.on('SIGINT', shutdown);
  return watcher;
}

if (require.main === module) {
  main();
}

module.exports = { main };
