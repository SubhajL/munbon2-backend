const fs = require('fs');
const path = require('path');
const { unzipAndParse } = require('./unzipAndParse');

class ZipWatcher {
  constructor({ dir, logger, watchFactory }) {
    this.dir = dir || '/datauploads';
    this.logger = logger || console;
    this.watchFactory = watchFactory || ((watchDir, options, listener) => fs.watch(watchDir, options, listener));
    this.watcher = null;
    this.pendingTimers = new Set();
    if (!fs.existsSync(this.dir)) fs.mkdirSync(this.dir, { recursive: true });
    this.processedDir = path.join(this.dir, 'processed');
    this.failedDir = path.join(this.dir, 'failed');
    for (const d of [this.processedDir, this.failedDir]) {
      if (!fs.existsSync(d)) fs.mkdirSync(d, { recursive: true });
    }
  }

  start() {
    if (this.watcher) {
      return;
    }
    this.watcher = this.watchFactory(this.dir, { persistent: true }, (_event, filename) => {
      if (!filename) return;
      const match = String(filename).match(/^\d{8}-moisturesensors\.zip$/i);
      if (match) {
        const filePath = path.join(this.dir, filename);
        const timer = setTimeout(() => {
          this.pendingTimers.delete(timer);
          this.onFile(filePath).catch((e) => this.logger.error(e));
        }, 500);
        this.pendingTimers.add(timer);
      }
    });
    this.logger.info(`Watching ${this.dir} for moisture sensor ZIPs`);
  }

  stop() {
    if (this.watcher) {
      this.watcher.close();
      this.watcher = null;
    }
    for (const timer of this.pendingTimers) {
      clearTimeout(timer);
    }
    this.pendingTimers.clear();
    this.logger.info('ZipWatcher stopped');
  }

  async onFile(filePath) {
    try {
      const { count } = await unzipAndParse(filePath, this.logger);
      const dest = path.join(this.processedDir, path.basename(filePath));
      fs.renameSync(filePath, dest);
      this.logger.info(`Imported ${count} moisture sensors from ${path.basename(filePath)}`);
    } catch (e) {
      const dest = path.join(this.failedDir, path.basename(filePath));
      try {
        fs.renameSync(filePath, dest);
      } catch (renameErr) {
        this.logger.error(renameErr);
      }
      throw e;
    }
  }
}

module.exports = { ZipWatcher };
