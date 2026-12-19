const {
  OUTCOME_CODES,
  OUTCOME_STATUS,
  isValidOutcome
} = require('./sensorDeliveryOutcome');

class OutboxPoller {
  constructor({
    repository,
    realtimeControlService,
    pollIntervalMs = 5000,
    batchSize = 100,
    logger = console,
    pool = null,
    workerId = 'smartfarm-worker'
  }) {
    this.repository = repository;
    this.realtimeControlService = realtimeControlService;
    this.pollIntervalMs = pollIntervalMs;
    this.batchSize = batchSize;
    this.logger = logger;
    this.pool = pool || (repository && repository.pool) || null;
    this.workerId = workerId;
    this.pollTimer = null;
    this.isStopped = false;
    this.inFlightPoll = null;
    this.pendingWakeup = false;

    // Metrics
    this.processedCount = 0;
    this.ignoredCount = 0;
    this.retryableFailureCount = 0;
    this.heldCount = 0;
    this.errorCount = 0;
    this.lastPollTime = null;
  }

  start() {
    if (this.pollTimer) {
      return;
    }

    this.isStopped = false;

    this.pollTimer = setInterval(() => {
      if (!this.isStopped) {
        this.triggerWakeup();
      }
    }, this.pollIntervalMs);

    this.logger.info(
      { pollIntervalMs: this.pollIntervalMs, batchSize: this.batchSize },
      'Outbox poller started'
    );
  }

  triggerWakeup() {
    if (this.isStopped) {
      return Promise.resolve();
    }
    if (this.inFlightPoll) {
      this.pendingWakeup = true;
      return this.inFlightPoll;
    }
    return this.poll();
  }

  async stop() {
    this.isStopped = true;
    this.pendingWakeup = false;

    if (this.pollTimer) {
      clearInterval(this.pollTimer);
      this.pollTimer = null;
    }

    if (this.inFlightPoll) {
      await this.inFlightPoll;
    }

    this.logger.info('Outbox poller stopped');
  }

  async poll() {
    if (this.inFlightPoll) {
      return this.inFlightPoll;
    }

    const run = async () => {
      try {
        do {
          this.pendingWakeup = false;
          await this._pollOnce();
        } while (this.pendingWakeup && !this.isStopped);
      } finally {
        this.inFlightPoll = null;
      }
    };

    this.inFlightPoll = run();
    return this.inFlightPoll;
  }

  async _pollOnce() {
    try {
      this.lastPollTime = new Date();

      const usesDurableProtocol =
        typeof this.repository.claimOutboxBatch === 'function' &&
        typeof this.repository.recordDeliveryOutcome === 'function';

      if (usesDurableProtocol) {
        await this._pollDurable();
      } else {
        await this._pollLegacy();
      }
    } catch (error) {
      this.logger.error({ error }, 'Error during outbox polling');
    }
  }

  async _pollDurable() {
    const entries = await this.repository.claimOutboxBatch(
      this.pool,
      this.batchSize,
      { workerId: this.workerId }
    );

    if (!entries || entries.length === 0) {
      return;
    }

    this.logger.debug({ count: entries.length }, 'Processing claimed outbox entries');

    for (const entry of entries) {
      const event = {
        sensorId: entry.sensorId,
        sensorType: entry.sensorType,
        value: entry.value,
        timestamp: entry.timestamp,
        locationLat: entry.locationLat,
        locationLng: entry.locationLng
      };

      const context = {
        outboxId: entry.id,
        attemptId: entry.attemptId,
        onBeforeCommand:
          typeof this.repository.markCommandStarted === 'function'
            ? async () => {
                await this.repository.markCommandStarted(this.pool, {
                  outboxId: entry.id,
                  attemptId: entry.attemptId
                });
              }
            : undefined
      };

      let outcome;
      try {
        const rawOutcome = await this.realtimeControlService.handleSensorReading(
          event,
          context
        );
        if (isValidOutcome(rawOutcome)) {
          outcome = rawOutcome;
        } else {
          outcome = {
            status: OUTCOME_STATUS.RETRYABLE_FAILED,
            code: OUTCOME_CODES.INVALID_HANDLER_OUTCOME
          };
        }
      } catch (error) {
        this.logger.error(
          { error, outboxId: entry.id, sensorId: entry.sensorId, sensorType: entry.sensorType },
          'Failed to process claimed outbox entry'
        );
        outcome = {
          status: OUTCOME_STATUS.RETRYABLE_FAILED,
          code: OUTCOME_CODES.TRANSIENT_DB_ERROR
        };
      }

      const dbStatus =
        outcome.status === OUTCOME_STATUS.PROCESSED ? 'completed' : outcome.status;
      const errorCode =
        outcome.code && outcome.code !== OUTCOME_CODES.OK ? outcome.code : null;

      try {
        await this.repository.recordDeliveryOutcome(this.pool, {
          outboxId: entry.id,
          attemptId: entry.attemptId,
          status: dbStatus,
          errorCode,
          processedAt: new Date()
        });
      } catch (recordErr) {
        this.errorCount++;
        this.logger.error(
          { error: recordErr, outboxId: entry.id, status: dbStatus },
          'Failed to persist outbox delivery outcome'
        );
        continue;
      }

      if (outcome.status === OUTCOME_STATUS.PROCESSED) {
        this.processedCount++;
      } else if (outcome.status === OUTCOME_STATUS.IGNORED) {
        this.ignoredCount++;
      } else if (outcome.status === OUTCOME_STATUS.HELD) {
        this.heldCount++;
        this.errorCount++;
      } else {
        this.retryableFailureCount++;
        this.errorCount++;
      }
    }
  }

  async _pollLegacy() {
    const entries = await this.repository.fetchUnprocessedOutboxEntries(
      this.pool,
      this.batchSize
    );

    if (entries.length === 0) {
      return;
    }

    this.logger.debug({ count: entries.length }, 'Processing outbox entries');

    for (const entry of entries) {
      try {
        const result = await this.realtimeControlService.handleSensorReading({
          sensorId: entry.sensorId,
          sensorType: entry.sensorType,
          value: entry.value,
          timestamp: entry.timestamp,
          locationLat: entry.locationLat,
          locationLng: entry.locationLng
        });

        if (
          result &&
          (result.status === OUTCOME_STATUS.RETRYABLE_FAILED ||
            result.status === OUTCOME_STATUS.HELD)
        ) {
          this.errorCount++;
          if (result.status === OUTCOME_STATUS.HELD) this.heldCount++;
          else this.retryableFailureCount++;
          continue;
        }

        await this.repository.markOutboxEntryProcessed(
          this.pool,
          entry.id,
          new Date()
        );

        if (result && result.status === OUTCOME_STATUS.IGNORED) {
          this.ignoredCount++;
        } else {
          this.processedCount++;
        }

        this.logger.debug(
          { outboxId: entry.id, sensorId: entry.sensorId },
          'Outbox entry processed successfully'
        );
      } catch (error) {
        this.errorCount++;

        this.logger.error(
          {
            error,
            outboxId: entry.id,
            sensorId: entry.sensorId,
            sensorType: entry.sensorType
          },
          'Failed to process outbox entry'
        );
      }
    }
  }

  getMetrics() {
    return {
      processedCount: this.processedCount,
      ignoredCount: this.ignoredCount,
      retryableFailureCount: this.retryableFailureCount,
      heldCount: this.heldCount,
      errorCount: this.errorCount,
      lastPollTime: this.lastPollTime
    };
  }

  resetMetrics() {
    this.processedCount = 0;
    this.ignoredCount = 0;
    this.retryableFailureCount = 0;
    this.heldCount = 0;
    this.errorCount = 0;
    this.lastPollTime = null;
  }
}

module.exports = OutboxPoller;
