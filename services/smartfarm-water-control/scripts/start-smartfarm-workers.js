const { spawn } = require('child_process');
const path = require('path');

function buildChildEnv(baseEnv, overrides) {
  const allowCommands =
    overrides.SMARTFARM_ALLOW_VALVE_COMMANDS !== undefined
      ? overrides.SMARTFARM_ALLOW_VALVE_COMMANDS
      : baseEnv.SMARTFARM_ALLOW_VALVE_COMMANDS === 'true'
        ? 'true'
        : 'false';
  return {
    ...baseEnv,
    ...overrides,
    SMARTFARM_ALLOW_VALVE_COMMANDS: allowCommands
  };
}

function stopWorkers(children, signal = 'SIGTERM', { timeoutMs = 5000 } = {}) {
  const waitPromises = [];
  for (const child of children) {
    if (!child) continue;
    if (child.exitCode === null && child.signalCode === null && typeof child.on === 'function') {
      waitPromises.push(
        new Promise((resolve) => {
          let settled = false;
          const finish = () => {
            if (!settled) {
              settled = true;
              clearTimeout(timer);
              resolve();
            }
          };
          const timer = setTimeout(() => {
            if (typeof child.kill === 'function') {
              try {
                child.kill('SIGKILL');
              } catch {
                // Ignore already-exited child
              }
            }
            finish();
          }, timeoutMs);
          if (typeof timer.unref === 'function') timer.unref();
          child.on('exit', finish);
          child.on('close', finish);
        })
      );
    }
    if (typeof child.kill === 'function') {
      try {
        child.kill(signal);
      } catch {
        // Ignore already-exited child errors during teardown
      }
    }
  }
  return Promise.all(waitPromises);
}

function startWorkers(options = {}) {
  const baseEnv = options.env || process.env;
  const scriptsDir = __dirname;
  const defaultZipDir =
    baseEnv.ZIP_WATCH_DIR || path.resolve(scriptsDir, '../datauploads');
  const logger = options.logger || console;
  const onFatalExit = options.onFatalExit || ((code) => {
    process.exitCode = code;
  });

  const specs = [
    {
      name: 'zip-watcher',
      script: path.join(scriptsDir, 'start-zip-watcher.js'),
      env: {
        ZIP_WATCH_DIR: defaultZipDir
      }
    },
    {
      name: 'waterlevel-listener',
      script: path.join(scriptsDir, 'run-waterlevel-listener.js'),
      env: {
        WL_LISTEN: 'true'
      }
    },
    {
      name: 'listen-worker',
      script: path.join(scriptsDir, 'listen-worker.js'),
      env: {
        ENABLE_DB_LISTENER: 'true',
        ENABLE_OUTBOX_POLLER: 'true'
      }
    }
  ];

  const children = [];
  let shuttingDown = false;

  const cleanupAll = (signal = 'SIGTERM', exitCode = null) => {
    if (shuttingDown) return Promise.resolve();
    shuttingDown = true;
    if (exitCode !== null) {
      onFatalExit(exitCode);
    }
    return stopWorkers(children, signal);
  };

  try {
    for (const spec of specs) {
      const childEnv = buildChildEnv(baseEnv, spec.env);
      const child = spawn(process.execPath, [spec.script], {
        env: childEnv,
        stdio: ['ignore', 'pipe', 'pipe']
      });
      children.push(child);

      if (child.stdout && typeof child.stdout.on === 'function') {
        child.stdout.on('data', (chunk) => {
          logger.info(`[${spec.name}] ${String(chunk).trimEnd()}`);
        });
      }
      if (child.stderr && typeof child.stderr.on === 'function') {
        child.stderr.on('data', (chunk) => {
          logger.error(`[${spec.name}] ${String(chunk).trimEnd()}`);
        });
      }
      if (typeof child.on === 'function') {
        child.on('error', (error) => {
          logger.error(`[${spec.name}] failed to spawn/run: ${error.message}`);
          cleanupAll('SIGTERM', 1);
        });
        child.on('exit', (code, signal) => {
          if (!shuttingDown) {
            logger.error(`[${spec.name}] exited unexpectedly (code=${code}, signal=${signal || 'none'})`);
            cleanupAll('SIGTERM', code && code !== 0 ? code : 1);
          }
        });
      }
    }
  } catch (error) {
    cleanupAll('SIGTERM', 1);
    throw error;
  }

  return children;
}

if (require.main === module) {
  let shuttingDown = false;
  let children = [];
  const shutdownAndExit = async (code) => {
    if (shuttingDown) return;
    shuttingDown = true;
    await stopWorkers(children, 'SIGTERM');
    process.exit(code);
  };
  children = startWorkers({
    onFatalExit: (code) => {
      shutdownAndExit(code);
    }
  });
  process.on('SIGTERM', () => {
    shutdownAndExit(0);
  });
  process.on('SIGINT', () => {
    shutdownAndExit(0);
  });
}

module.exports = { startWorkers, stopWorkers };
