const {
  OUTCOME_CODES,
  ValveCommandDisabledError,
  ValveCommandUncertainError,
  PostSendBookkeepingError,
  PreSendValidationError,
  processedOutcome,
  ignoredOutcome,
  retryableFailedOutcome,
  heldOutcome
} = require('./sensorDeliveryOutcome');

class RealtimeControlService {
  constructor(
    repository,
    valveCommandService,
    logger,
    options = {},
    valveAuditService = null
  ) {
    this.repository = repository;
    this.valveCommandService = valveCommandService;
    this.logger = logger;
    this.valveAuditService = valveAuditService;

    // Optional separate repository for writing sensor_plot_readings / config reads (e.g., munbon_dev)
    this.readingsRepository = options.readingsRepository || repository;

    // Optional geo-spatial resolver for water level sensors
    this.geoSpatialResolver = options.geoSpatialResolver || null;

    const configuredWindow = options.moistureFreshnessWindowMs ?? 300000;

    if (Number.isNaN(configuredWindow) || configuredWindow < 0) {
      this.logger.warn(
        { configuredWindow },
        'Invalid moistureFreshnessWindowMs, using default 300000ms'
      );
      this.moistureFreshnessWindowMs = 300000;
    } else {
      this.moistureFreshnessWindowMs = configuredWindow;
    }
  }

  normalizeSensorId(sensorId) {
    if (!sensorId || typeof sensorId !== 'string') return sensorId;
    const match = sensorId.match(/^\d{4}-(\d{4})$/);
    if (match) {
      const sensorPart = match[1];
      return sensorPart.padStart(8, '0');
    }
    return sensorId;
  }

  getReadingAge(timestamp) {
    const timestampDate =
      timestamp instanceof Date ? timestamp : new Date(timestamp);
    const timestampMs = timestampDate.getTime();

    if (Number.isNaN(timestampMs)) {
      return NaN;
    }

    return Date.now() - timestampMs;
  }

  isReadingFresh(timestamp) {
    return this.getReadingAge(timestamp) <= this.moistureFreshnessWindowMs;
  }

  evaluateControlDecision({ value, sensorType, thresholds, currentState }) {
    if (!thresholds) {
      throw new Error('Thresholds required');
    }

    if (!['moisture', 'water_level'].includes(sensorType)) {
      throw new Error(`Invalid sensor type: ${sensorType}`);
    }

    let lower, upper;

    if (sensorType === 'moisture') {
      lower = thresholds.moistureLowerThreshold;
      upper = thresholds.moistureUpperThreshold;
    } else {
      lower = thresholds.waterLevelLowerThreshold;
      upper = thresholds.waterLevelUpperThreshold;
    }

    if (lower >= upper) {
      throw new Error('Invalid thresholds: lower must be less than upper');
    }

    if (sensorType === 'moisture' && (value < 0 || value > 100)) {
      return {
        action: 'MAINTAIN',
        newState: currentState || 'OFF',
        reason: `Invalid sensor reading: ${value}%`,
        value,
        thresholds: { lower, upper }
      };
    }

    if (sensorType === 'water_level' && value < 0) {
      return {
        action: 'MAINTAIN',
        newState: currentState || 'OFF',
        reason: `Invalid sensor reading: ${value} cm`,
        value,
        thresholds: { lower, upper }
      };
    }

    if (sensorType === 'water_level' && value > 100) {
      return {
        action: 'TURN_OFF',
        newState: 'OFF',
        reason: `Water level overflow detected: ${value} cm`,
        value,
        thresholds: { lower, upper }
      };
    }

    let action, newState, reason;

    if (value <= lower) {
      action = 'TURN_ON';
      newState = 'ON';
      reason = `${sensorType === 'moisture' ? 'Moisture' : 'Water level'} ${value}${sensorType === 'moisture' ? '%' : ' cm'} below lower threshold ${lower}${sensorType === 'moisture' ? '%' : ' cm'}`;
    } else if (value >= upper) {
      action = 'TURN_OFF';
      newState = 'OFF';
      reason = `${sensorType === 'moisture' ? 'Moisture' : 'Water level'} ${value}${sensorType === 'moisture' ? '%' : ' cm'} above upper threshold ${upper}${sensorType === 'moisture' ? '%' : ' cm'}`;
    } else {
      action = 'MAINTAIN';
      newState = currentState || 'OFF';
      reason = `${sensorType === 'moisture' ? 'Moisture' : 'Water level'} ${value}${sensorType === 'moisture' ? '%' : ' cm'} within acceptable range (${lower}-${upper})`;
    }

    return {
      action,
      newState,
      reason,
      value,
      thresholds: { lower, upper }
    };
  }

  async ensureWaterLevelMappingFromCoordinates({ sensorId, locationLat, locationLng }) {
    if (
      typeof locationLat !== 'number' ||
      typeof locationLng !== 'number' ||
      Number.isNaN(locationLat) ||
      Number.isNaN(locationLng)
    ) {
      return { changed: false, plotId: null, previousPlotId: null };
    }

    const existing = await this.readingsRepository.getSensorPlotMapping(
      this.readingsRepository.pool,
      sensorId
    );

    const resolvedPlotId = await this.geoSpatialResolver.resolvePlotFromCoordinates(
      locationLng,
      locationLat,
      'water_level'
    );

    if (!resolvedPlotId) {
      return {
        changed: false,
        plotId: existing ? existing.plotId : null,
        previousPlotId: existing ? existing.plotId : null
      };
    }

    if (existing && existing.plotId === resolvedPlotId) {
      return { changed: false, plotId: resolvedPlotId, previousPlotId: existing.plotId };
    }

    const mappingTargetRepo =
      typeof this.readingsRepository.upsertSensorPlotMapping === 'function'
        ? this.readingsRepository
        : this.repository;

    await mappingTargetRepo.upsertSensorPlotMapping(mappingTargetRepo.pool, {
      sensorId,
      plotId: resolvedPlotId,
      sensorType: 'water_level'
    });

    return {
      changed: true,
      plotId: resolvedPlotId,
      previousPlotId: existing ? existing.plotId : null
    };
  }

  async handleSensorReading(
    {
      sensorId,
      value,
      timestamp,
      sensorType,
      locationLat,
      locationLng
    },
    context = {}
  ) {
    const configPool = this.readingsRepository.pool;
    const controlPool = this.repository.pool;

    try {
      const normalizedSensorId = this.normalizeSensorId(sensorId);
      if (normalizedSensorId !== sensorId && typeof this.logger.debug === 'function') {
        this.logger.debug(
          { rawSensorId: sensorId, normalizedSensorId },
          'Normalized sensor ID for DB lookup'
        );
      }

      if (sensorType === 'moisture') {
        const ageMs = this.getReadingAge(timestamp);

        if (Number.isNaN(ageMs)) {
          this.logger.warn(
            { sensorId, timestamp },
            'Invalid moisture timestamp: unable to determine age'
          );
          return ignoredOutcome(OUTCOME_CODES.INVALID_TIMESTAMP);
        }

        if (!this.isReadingFresh(timestamp)) {
          this.logger.warn(
            { sensorId, ageMs },
            'Stale moisture reading ignored: data too old for control decision'
          );
          return ignoredOutcome(OUTCOME_CODES.STALE_READING);
        }
      }

      if (sensorType === 'water_level' && this.geoSpatialResolver) {
        try {
          await this.ensureWaterLevelMappingFromCoordinates({
            sensorId: normalizedSensorId,
            locationLat,
            locationLng
          });
        } catch (e) {
          this.logger.warn({ error: e }, 'Auto-relocation attempt failed');
        }
      }

      let mapping = await this.readingsRepository.getSensorPlotMapping(
        configPool,
        normalizedSensorId
      );

      if (!mapping && sensorType === 'water_level' && this.geoSpatialResolver) {
        if (
          typeof locationLat === 'number' &&
          typeof locationLng === 'number'
        ) {
          this.logger.info(
            { sensorId: normalizedSensorId, locationLat, locationLng },
            'Water level sensor not mapped: attempting geo-spatial resolution'
          );

          const resolution = await this.geoSpatialResolver.resolveAndMapSensor({
            sensorId: normalizedSensorId,
            longitude: locationLng,
            latitude: locationLat,
            sensorType
          });

          if (resolution) {
            this.logger.info(
              {
                sensorId: normalizedSensorId,
                plotId: resolution.plotId,
                wasCreated: resolution.wasCreated
              },
              'Geo-spatial resolution successful'
            );

            mapping = await this.readingsRepository.getSensorPlotMapping(
              configPool,
              normalizedSensorId
            );
          }
        }
      }

      if (!mapping) {
        this.logger.warn(
          { sensorId, normalizedSensorId, sensorType },
          'Sensor not mapped to any plot'
        );
        return ignoredOutcome(OUTCOME_CODES.SENSOR_UNMAPPED);
      }

      const thresholds = await this.readingsRepository.getControlThresholds(
        configPool,
        mapping.plotId
      );

      if (!thresholds) {
        this.logger.warn(
          { plotId: mapping.plotId },
          'Plot has no configured thresholds'
        );
        return ignoredOutcome(OUTCOME_CODES.THRESHOLDS_MISSING, {
          plotId: mapping.plotId
        });
      }

      const valveState = await this.readingsRepository.getValveState(
        configPool,
        mapping.plotId
      );

      let effectiveValue = value;
      const hasSnapshotOps =
        typeof this.readingsRepository.deleteStaleReadingsForSensor === 'function' &&
        typeof this.readingsRepository.getFreshSensorReadingsForPlot === 'function' &&
        typeof this.readingsRepository.upsertSensorPlotReading === 'function';

      if (hasSnapshotOps) {
        try {
          const stalePlots =
            await this.readingsRepository.deleteStaleReadingsForSensor(
              this.readingsRepository.pool,
              {
                sensorId: normalizedSensorId,
                sensorType,
                currentPlotId: mapping.plotId
              }
            );

          if (stalePlots.length > 0) {
            this.logger.info(
              {
                sensorId: normalizedSensorId,
                stalePlots,
                currentPlot: mapping.plotId
              },
              'Cleaned up stale sensor readings from previous plots'
            );
          }

          const freshReadings =
            await this.readingsRepository.getFreshSensorReadingsForPlot(
              this.readingsRepository.pool,
              {
                plotId: mapping.plotId,
                sensorType,
                moistureLayer:
                  sensorType === 'moisture'
                    ? (thresholds && thresholds.moistureLayer) || 'surface'
                    : undefined
              },
              this.repository.pool
            );

          let readingToStore;

          if (freshReadings.length >= 2) {
            const sensorIds = freshReadings.map((r) => r.sensorId);
            const values = freshReadings.map((r) => r.value);
            const avgValue =
              values.reduce((sum, v) => sum + v, 0) / values.length;
            effectiveValue = avgValue;

            readingToStore = {
              plotId: mapping.plotId,
              sensorId: `AVG_${freshReadings.length}_sensors`,
              sensorType,
              value: avgValue,
              units: sensorType === 'moisture' ? '%' : 'cm',
              timestamp,
              contributingSensorIds: sensorIds
            };

            this.logger.info(
              {
                plotId: mapping.plotId,
                sensorType,
                contributingSensors: sensorIds,
                individualValues: values,
                averageValue: avgValue
              },
              'Computed average from multiple sensors'
            );
          } else {
            const preferredId =
              sensorType === 'water_level' && freshReadings.length === 1
                ? freshReadings[0].sensorId
                : normalizedSensorId;

            readingToStore = {
              plotId: mapping.plotId,
              sensorId: preferredId,
              sensorType,
              value,
              units: sensorType === 'moisture' ? '%' : 'cm',
              timestamp,
              contributingSensorIds: [preferredId]
            };
          }

          await this.readingsRepository.upsertSensorPlotReading(
            this.readingsRepository.pool,
            readingToStore
          );
        } catch (e) {
          this.logger.warn(
            {
              error: e,
              rawSensorId: sensorId,
              normalizedSensorId,
              plotId: mapping.plotId
            },
            'Failed to upsert sensor_plot_readings'
          );
          return retryableFailedOutcome(OUTCOME_CODES.TRANSIENT_DB_ERROR, {
            plotId: mapping.plotId
          });
        }
      }

      const decision = this.evaluateControlDecision({
        value: effectiveValue,
        sensorType,
        thresholds,
        currentState: valveState.currentState
      });

      const commandsEnabled =
        typeof this.valveCommandService.isEnabled === 'function'
          ? this.valveCommandService.isEnabled()
          : true;

      const logId = await this.repository.logControlDecision(controlPool, {
        plotId: mapping.plotId,
        sensorId: normalizedSensorId,
        sensorType,
        action: decision.action,
        reason: decision.reason,
        sensorValue: effectiveValue,
        lowerThreshold: decision.thresholds.lower,
        upperThreshold: decision.thresholds.upper,
        previousState: valveState.currentState,
        newState: decision.newState,
        valveCommandSent: decision.action !== 'MAINTAIN' && commandsEnabled
      });

      if (decision.action !== 'MAINTAIN') {
        let auditId = null;
        let remoteCommandSucceeded = false;

        try {
          if (this.valveAuditService) {
            const valveName = this.valveCommandService.valveMapping.get(
              mapping.plotId
            );
            const configRepo =
              typeof this.readingsRepository.getPlotConfiguration === 'function'
                ? this.readingsRepository
                : this.repository;
            const plotConfig = await configRepo.getPlotConfiguration(
              mapping.plotId
            );

            const controlMode =
              plotConfig?.controlMode ||
              (sensorType === 'moisture' ? 'MOISTURE' : 'AWD');

            auditId = await this.valveAuditService.logValveChange({
              plotId: mapping.plotId,
              valveName: valveName || 'UNKNOWN',
              changedAt: new Date(),
              previousState: valveState.currentState || 'UNKNOWN',
              newState: decision.newState,
              moistureValue: sensorType === 'moisture' ? effectiveValue : null,
              waterLevelValue: sensorType === 'water_level' ? effectiveValue : null,
              sensorId: normalizedSensorId,
              sensorTimestamp: timestamp,
              controlMode,
              moistureLowerThreshold: thresholds.moistureLowerThreshold,
              moistureUpperThreshold: thresholds.moistureUpperThreshold,
              waterLevelLowerThreshold: thresholds.waterLevelLowerThreshold,
              waterLevelUpperThreshold: thresholds.waterLevelUpperThreshold,
              action: decision.action,
              reason: decision.reason,
              valveCommandSent: commandsEnabled,
              mssqlTableUsed: this.valveCommandService.tableName,
              triggeredBy: 'AUTO'
            });
          }

          await this.executeValveCommandWithRetry(
            configPool,
            mapping.plotId,
            decision,
            timestamp,
            logId,
            context && typeof context.onBeforeCommand === 'function'
              ? { onBeforeSend: context.onBeforeCommand }
              : undefined,
            () => {
              remoteCommandSucceeded = true;
            }
          );

          try {
            await this.repository.updateDecisionLogResult(
              controlPool,
              logId,
              true
            );
          } catch (logErr) {
            this.logger.error({ error: logErr, plotId: mapping.plotId }, 'Failed to update decision log success result');
          }

          if (this.valveAuditService && auditId) {
            try {
              await this.valveAuditService.updateCommandResult(auditId, true);
            } catch (auditErr) {
              this.logger.error({ error: auditErr, plotId: mapping.plotId, auditId }, 'Failed to update audit success result');
            }
          }

          this.logger.info(
            {
              plotId: mapping.plotId,
              action: decision.action,
              value: effectiveValue,
              sensorType,
              auditId
            },
            'Control action executed successfully'
          );

          return processedOutcome(OUTCOME_CODES.VALVE_COMMAND_EXECUTED, {
            plotId: mapping.plotId,
            decision,
            valveCommandExecuted: true
          });
        } catch (error) {
          const isDisabled =
            error instanceof ValveCommandDisabledError ||
            error.code === OUTCOME_CODES.VALVE_COMMANDS_DISABLED;
          const isUncertain =
            error instanceof ValveCommandUncertainError ||
            error.code === OUTCOME_CODES.VALVE_COMMAND_UNCERTAIN;
          const isPostSend =
            remoteCommandSucceeded ||
            error instanceof PostSendBookkeepingError ||
            error.code === OUTCOME_CODES.POST_SEND_BOOKKEEPING_FAILED;
          const isPreSendValidation =
            error instanceof PreSendValidationError ||
            error.code === OUTCOME_CODES.PRE_SEND_VALIDATION_FAILED;

          const safeMessage = isDisabled
            ? OUTCOME_CODES.VALVE_COMMANDS_DISABLED
            : isUncertain
              ? OUTCOME_CODES.VALVE_COMMAND_UNCERTAIN
              : isPostSend
                ? OUTCOME_CODES.POST_SEND_BOOKKEEPING_FAILED
                : isPreSendValidation
                  ? OUTCOME_CODES.PRE_SEND_VALIDATION_FAILED
                  : (error && typeof error.code === 'string' ? error.code : OUTCOME_CODES.TRANSIENT_DB_ERROR);

          try {
            await this.repository.updateDecisionLogResult(
              controlPool,
              logId,
              false,
              safeMessage
            );
          } catch (logErr) {
            this.logger.error({ error: logErr, plotId: mapping.plotId }, 'Failed to update decision log result');
          }

          if (this.valveAuditService && auditId) {
            try {
              await this.valveAuditService.updateCommandResult(
                auditId,
                false,
                safeMessage
              );
            } catch (auditErr) {
              this.logger.error({ error: auditErr, plotId: mapping.plotId, auditId }, 'Failed to update audit result');
            }
          }

          if (isDisabled) {
            this.logger.info(
              { plotId: mapping.plotId, action: decision.action, code: OUTCOME_CODES.VALVE_COMMANDS_DISABLED },
              'Valve command suppressed by dark default-deny gate'
            );
            return processedOutcome(OUTCOME_CODES.VALVE_COMMANDS_DISABLED, {
              plotId: mapping.plotId,
              decision,
              valveCommandExecuted: false
            });
          }

          this.logger.error(
            {
              error,
              plotId: mapping.plotId,
              action: decision.action,
              auditId
            },
            'Failed to execute control action'
          );

          if (isUncertain) {
            return heldOutcome(OUTCOME_CODES.VALVE_COMMAND_UNCERTAIN, {
              plotId: mapping.plotId,
              decision,
              valveCommandExecuted: false
            });
          }

          if (isPostSend) {
            return heldOutcome(OUTCOME_CODES.POST_SEND_BOOKKEEPING_FAILED, {
              plotId: mapping.plotId,
              decision,
              valveCommandExecuted: true
            });
          }

          if (isPreSendValidation) {
            return heldOutcome(OUTCOME_CODES.PRE_SEND_VALIDATION_FAILED, {
              plotId: mapping.plotId,
              decision,
              valveCommandExecuted: false
            });
          }

          return retryableFailedOutcome(OUTCOME_CODES.TRANSIENT_DB_ERROR, {
            plotId: mapping.plotId,
            decision,
            valveCommandExecuted: false
          });
        }
      } else {
        this.logger.info(
          {
            plotId: mapping.plotId,
            value: effectiveValue,
            sensorType,
            currentState: valveState.currentState
          },
          'No action required'
        );
        return processedOutcome(OUTCOME_CODES.NO_ACTION_REQUIRED, {
          plotId: mapping.plotId,
          decision,
          valveCommandExecuted: false
        });
      }
    } catch (error) {
      this.logger.error(
        {
          error,
          sensorId,
          value,
          timestamp
        },
        'Failed to handle sensor reading'
      );
      return retryableFailedOutcome(OUTCOME_CODES.TRANSIENT_DB_ERROR);
    }
  }

  async executeValveCommandWithRetry(
    pool,
    plotId,
    decision,
    timestamp,
    _logId,
    commandOptions = undefined,
    onRemoteSuccess = undefined
  ) {
    const level = decision.action === 'TURN_ON' ? 1 : 0;

    if (commandOptions) {
      await this.valveCommandService.sendValveCommandWithRetry(
        plotId,
        level,
        timestamp,
        decision.reason,
        3,
        commandOptions
      );
    } else {
      await this.valveCommandService.sendValveCommandWithRetry(
        plotId,
        level,
        timestamp,
        decision.reason
      );
    }

    if (typeof onRemoteSuccess === 'function') {
      onRemoteSuccess();
    }

    const stateTargetRepo =
      typeof this.readingsRepository.updateValveState === 'function'
        ? this.readingsRepository
        : this.repository;

    await stateTargetRepo.updateValveState(
      pool,
      plotId,
      decision.newState,
      decision.reason
    );
  }
}

module.exports = { RealtimeControlService };
