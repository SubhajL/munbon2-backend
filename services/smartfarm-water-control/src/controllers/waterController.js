const logger = require('../utils/logger');

class WaterController {
  constructor(services) {
    this.controlMode = services.controlMode;
    this.moistureControl = services.moistureControl;
    this.awdControl = services.awdControl;
    this.valveCommand = services.valveCommand;
    this.valveAudit = services.valveAudit || null;
    this.waterPlanning = services.waterPlanning;
    this.waterBalance = services.waterBalance;
    this.sensorData = services.sensorData;
    this.repository = services.timescaleRepository;
    this.configRepository = services.configRepository || services.timescaleRepository;
    this.config = services.config;
  }

  async processPlot(plotConfig) {
    try {
      const { plotId, sensorId } = plotConfig;

      const controlMode = this.controlMode.getMode(plotId);
      if (!controlMode || String(controlMode).trim() === '' || String(controlMode).toLowerCase() === 'none') {
        logger.info({ plotId }, 'Skipping plot without control_mode');
        return null;
      }

      logger.info({ plotId, controlMode }, 'Processing plot');

      const thresholds = await this.configRepository.getControlThresholds(
        this.configRepository.pool,
        plotId
      );

      let sensorReading;
      if (controlMode === 'MOISTURE') {
        sensorReading = await this.sensorData.getSensorReading(sensorId, {
          moistureLayer: thresholds?.moistureLayer || 'surface'
        });
      } else {
        sensorReading = await this.sensorData.getSensorReading(sensorId);
      }

      if (!sensorReading) {
        logger.warn({ plotId, sensorId }, 'No sensor reading available');
        return null;
      }

      const currentValveStatus = await this.valveCommand.getValveStatus(plotId);

      if (!thresholds) {
        logger.warn({ plotId }, 'No thresholds configured for plot');
        return {
          action: 'MAINTAIN',
          reason: 'No thresholds configured'
        };
      }

      let decision;
      if (controlMode === 'MOISTURE') {
        decision = await this.processMoistureControl(
          plotConfig,
          sensorReading,
          currentValveStatus,
          thresholds
        );
      } else if (controlMode === 'AWD') {
        decision = await this.processAWDControl(
          plotConfig,
          sensorReading,
          currentValveStatus,
          thresholds
        );
      } else {
        throw new Error(`Unknown control mode: ${controlMode}`);
      }

      if (decision.action !== 'MAINTAIN') {
        await this.executeValveCommand(plotConfig, decision, {
          controlMode,
          sensorReading,
          thresholds,
          valveState: currentValveStatus
        });

        await this.recordCycleTransition(
          plotConfig,
          controlMode,
          decision,
          sensorReading,
          currentValveStatus
        );
      }

      return decision;
    } catch (error) {
      logger.error(
        { error, plotId: plotConfig.plotId },
        'Failed to process plot'
      );
      throw error;
    }
  }

  async recordCycleTransition(
    plotConfig,
    controlMode,
    decision,
    sensorReading,
    currentValveStatus
  ) {
    const { plotId } = plotConfig;
    const value = sensorReading.value;

    if (decision.action === 'ON' && currentValveStatus.status !== 'ON') {
      this.waterBalance.startIrrigation(
        plotId,
        plotConfig.valveName,
        controlMode,
        value
      );
      if (controlMode === 'AWD') {
        this.awdControl.recordIrrigationStart(plotId);
      }
    } else if (
      decision.action === 'OFF' &&
      currentValveStatus.status === 'ON'
    ) {
      await this.waterBalance.stopIrrigation(plotId);
    }
  }

  async processMoistureControl(
    plotConfig,
    sensorReading,
    _currentValveStatus,
    thresholds
  ) {
    const { plotId } = plotConfig;
    const moisturePercent = sensorReading.value;

    return this.moistureControl.evaluateMoistureStatus(
      plotId,
      moisturePercent,
      thresholds.moistureLowerThreshold,
      thresholds.moistureUpperThreshold
    );
  }

  async processAWDControl(
    plotConfig,
    sensorReading,
    _currentValveStatus,
    thresholds
  ) {
    const { plotId } = plotConfig;
    const waterLevelCm = sensorReading.value;

    const thresholdOverrides = {
      minWaterLevelCm: thresholds.waterLevelLowerThreshold,
      maxWaterLevelCm: thresholds.waterLevelUpperThreshold
    };

    return this.awdControl.evaluateAWDStatus(
      plotId,
      waterLevelCm,
      thresholdOverrides
    );
  }

  async executeValveCommand(plotConfig, decision, context = {}) {
    const { plotId } = plotConfig;
    const level = decision.action === 'ON' ? 1 : 0;
    const timestamp = new Date();

    let auditId = null;
    const auditService = this.valveAudit;
    const controlMode = context.controlMode || 'MOISTURE';
    const sensorReading = context.sensorReading || {};
    const thresholds = context.thresholds || {};
    const valveState = context.valveState || {};
    const commandsEnabled =
      typeof this.valveCommand.isEnabled === 'function'
        ? this.valveCommand.isEnabled()
        : true;
    const valveName =
      plotConfig.valveName ||
      (this.valveCommand.valveMapping
        ? this.valveCommand.valveMapping.get(plotId)
        : undefined) ||
      'UNKNOWN';
    const auditAction =
      decision.action === 'ON'
        ? 'TURN_ON'
        : decision.action === 'OFF'
          ? 'TURN_OFF'
          : decision.action;

    if (auditService) {
      try {
        auditId = await auditService.logValveChange({
          plotId,
          valveName,
          changedAt: timestamp,
          previousState: valveState.status || 'UNKNOWN',
          newState: decision.action === 'ON' ? 'ON' : 'OFF',
          moistureValue:
            controlMode === 'MOISTURE' ? sensorReading.value ?? null : null,
          waterLevelValue:
            controlMode === 'AWD' ? sensorReading.value ?? null : null,
          sensorId: plotConfig.sensorId || sensorReading.sensorId || null,
          sensorTimestamp: sensorReading.timestamp || timestamp,
          controlMode,
          moistureLowerThreshold: thresholds.moistureLowerThreshold || null,
          moistureUpperThreshold: thresholds.moistureUpperThreshold || null,
          waterLevelLowerThreshold:
            thresholds.waterLevelLowerThreshold || null,
          waterLevelUpperThreshold:
            thresholds.waterLevelUpperThreshold || null,
          action: auditAction,
          reason: decision.reason,
          valveCommandSent: commandsEnabled,
          mssqlTableUsed: this.valveCommand.tableName || null,
          triggeredBy: 'SCHEDULED'
        });
      } catch (auditError) {
        logger.error(
          { error: auditError, plotId, valveName },
          'Failed to log valve change for cron command'
        );
      }
    }

    try {
      await this.valveCommand.sendValveCommand(
        plotId,
        level,
        timestamp,
        decision.reason
      );
    } catch (error) {
      if (auditService && auditId) {
        try {
          await auditService.updateCommandResult(
            auditId,
            false,
            error.code || 'VALVE_COMMAND_FAILED'
          );
        } catch (auditErr) {
          logger.error({ error: auditErr, plotId, auditId }, 'Failed to update audit failure result');
        }
      }
      throw error;
    }

    if (auditService && auditId) {
      try {
        await auditService.updateCommandResult(auditId, true, null);
      } catch (auditErr) {
        logger.error({ error: auditErr, plotId, auditId }, 'Failed to update audit success result');
      }
    }

    logger.info(
      {
        plotId,
        action: decision.action,
        reason: decision.reason
      },
      'Valve command executed'
    );
  }

  async runControlLoop() {
    logger.info('Starting control loop');

    for (const plotConfig of this.config.plots) {
      try {
        await this.processPlot(plotConfig);
      } catch (error) {
        logger.error(
          { error, plotId: plotConfig.plotId },
          'Failed to process plot in control loop'
        );
      }
    }

    logger.info('Control loop completed');
  }

  async runPlanningLoop() {
    logger.info('Starting planning loop');

    try {
      const today = new Date();
      today.setHours(0, 0, 0, 0);

      const demands = await this.waterPlanning.calculateAllPlotsDemand(today);
      await this.waterPlanning.syncToTimescale(demands);

      for (const d of demands) {
        try {
          await this.waterPlanning.updateDailyProgress(d.plotId, 0, today);
        } catch (e) {
          logger.warn({ error: e, plotId: d.plotId }, 'Failed to seed daily_progress');
        }
      }

      logger.info(
        { count: demands.length },
        'Water demands calculated and synced'
      );
    } catch (error) {
      logger.error({ error }, 'Failed to run planning loop');
      throw error;
    }
  }

  async updateDailyProgress() {
    const today = new Date();
    today.setHours(0, 0, 0, 0);

    for (const plotConfig of this.config.plots) {
      try {
        const balance = await this.waterBalance.calculateDailyBalance(
          plotConfig.plotId,
          today
        );

        const actualUsageM3 = balance.totalUsageLiters / 1000;

        await this.waterPlanning.updateDailyProgress(
          plotConfig.plotId,
          actualUsageM3,
          today
        );
      } catch (error) {
        logger.error(
          { error, plotId: plotConfig.plotId },
          'Failed to update daily progress'
        );
      }
    }
  }

  async getPlotStatus(plotId) {
    const plotConfig = this.config.plots.find((p) => p.plotId === plotId);
    if (!plotConfig) {
      throw new Error(`Plot not found: ${plotId}`);
    }

    const [valveStatus, sensorReading, todayBalance] = await Promise.all([
      this.valveCommand.getValveStatus(plotId),
      this.sensorData.getSensorReading(plotConfig.sensorId),
      this.waterBalance.calculateDailyBalance(plotId, new Date())
    ]);

    return {
      plotId,
      controlMode: plotConfig.controlMode,
      valve: valveStatus,
      sensor: sensorReading,
      todayUsage: todayBalance
    };
  }
}

module.exports = { WaterController };
