const sql = require('mssql');
const logger = require('../utils/logger');
const {
  convertUTCToLocalTime,
  formatDateForMSSQL
} = require('../utils/timezone');
const {
  OUTCOME_CODES,
  ValveCommandDisabledError,
  ValveCommandUncertainError,
  PostSendBookkeepingError,
  PreSendValidationError,
  isNonRetryableCommandError
} = require('./sensorDeliveryOutcome');

const TABLE_NAME_PATTERN = /^[a-zA-Z_][a-zA-Z0-9_]*$/;

function parseAllowValveCommands(value) {
  if (typeof value === 'boolean') return value;
  if (typeof value === 'string') return value.trim().toLowerCase() === 'true';
  return false;
}

class ValveCommandService {
  constructor(config = {}) {
    this.mssqlPool = config.mssqlPool || null;
    this.timescaleRepository = config.timescaleRepository;
    this.valveMapping = config.valveMapping || new Map();
    this.tableName = config.tableName;
    this.timezone = config.timezone || 'Asia/Bangkok';
    this.allowValveCommands =
      config.allowValveCommands !== undefined
        ? config.allowValveCommands === true
        : parseAllowValveCommands(process.env.SMARTFARM_ALLOW_VALVE_COMMANDS);
    this.valveStates = new Map();

    // SCADA valve name mapping: smartfarm -> SCADA
    this.scadaNameMapping = new Map([
      ['SV-U1', 'SV_C1_L'],
      ['SV-U2', 'SV_C1_R'],
      ['SV-U3', 'SV_C2_L'],
      ['SV-U4', 'SV_C2_R'],
      ['SV-U5', 'SV_C3_L'],
      ['SV-U6', 'SV_C3_R'],
      ['SV-U7', 'SV_C4_L'],
      ['SV-U8', 'SV_C4_R'],
      ['SV-L1', 'SV_L'],
      ['SV-L5', 'SV_M'],
      ['SV-L2', 'SV_N'],
      ['SV-L3', 'SV_O'],
      ['SV-L6', 'SV_P'],
      ['SV-L4', 'SV_Q']
    ]);
  }

  isEnabled() {
    return this.allowValveCommands === true;
  }

  async sendValveCommand(plotId, level, timestamp, reason, options = {}) {
    if (!this.isEnabled()) {
      throw new ValveCommandDisabledError();
    }

    const smartfarmValveName = this.valveMapping.get(plotId);
    if (!smartfarmValveName) {
      throw new PreSendValidationError(`Valve not found for plot: ${plotId}`);
    }

    if (typeof this.tableName !== 'string' || !TABLE_NAME_PATTERN.test(this.tableName)) {
      throw new PreSendValidationError('Invalid MSSQL table name');
    }

    if (!this.mssqlPool) {
      throw new PreSendValidationError('MSSQL unavailable for valve commands');
    }

    const scadaValveName =
      this.scadaNameMapping.get(smartfarmValveName) || smartfarmValveName;

    const localTime = convertUTCToLocalTime(timestamp, this.timezone);
    const formattedTime = formatDateForMSSQL(localTime);

    const query = `
      INSERT INTO ${this.tableName}
      (valve_name, valve_level, startdatetime)
      VALUES (@valve_name, @valve_level, @startdatetime)
    `;

    if (options && typeof options.onBeforeSend === 'function') {
      await options.onBeforeSend();
    }

    try {
      await this.mssqlPool
        .request()
        .input('valve_name', sql.VarChar(50), scadaValveName)
        .input('valve_level', sql.Int, level)
        .input('startdatetime', sql.VarChar(50), formattedTime)
        .query(query);
    } catch (error) {
      logger.error(
        { plotId, level, code: OUTCOME_CODES.VALVE_COMMAND_UNCERTAIN },
        'Valve command query failed after invocation; holding without automatic retry'
      );
      throw new ValveCommandUncertainError(error);
    }

    const remoteResult = {
      success: true,
      smartfarmValveName,
      scadaValveName,
      valveName: smartfarmValveName,
      level,
      timestamp
    };

    try {
      logger.info(
        {
          plotId,
          smartfarmValveName,
          scadaValveName,
          level,
          reason,
          timestamp: timestamp instanceof Date ? timestamp.toISOString() : String(timestamp)
        },
        'Valve command sent to MSSQL'
      );
    } catch {
      // Never throw logging errors after remote command succeeded
    }

    try {
      await this.updateValveStatus(
        plotId,
        level === 1 ? 'ON' : 'OFF',
        timestamp
      );
    } catch (error) {
      logger.error(
        { plotId, level, code: OUTCOME_CODES.POST_SEND_BOOKKEEPING_FAILED },
        'Post-send valve status update failed; holding without repeating MSSQL command'
      );
      throw new PostSendBookkeepingError(error, remoteResult);
    }

    return remoteResult;
  }

  async updateValveStatus(plotId, status, timestamp) {
    const valveName = this.valveMapping.get(plotId);
    if (!valveName) {
      return;
    }

    this.valveStates.set(plotId, {
      status,
      valveName,
      lastChanged: timestamp
    });

    await this.timescaleRepository.updateValveStatus(
      plotId,
      valveName,
      status,
      timestamp
    );
  }

  calculateWaterUsage(onTime, offTime, flowRateLPM) {
    if (offTime <= onTime) {
      return 0;
    }

    const durationMinutes = (offTime - onTime) / (1000 * 60);
    return Math.round(durationMinutes * flowRateLPM);
  }

  async recordIrrigationCycle(cycle) {
    const valveName = this.valveMapping.get(cycle.plotId);
    if (!valveName) {
      return;
    }

    const volumeLiters = this.calculateWaterUsage(
      cycle.startTime,
      cycle.endTime,
      cycle.flowRate
    );

    try {
      await this.timescaleRepository.recordIrrigationCycle({
        ...cycle,
        valveName,
        volumeLiters,
        controlMode: cycle.controlMode || 'UNKNOWN'
      });

      logger.info(
        {
          plotId: cycle.plotId,
          volumeLiters,
          duration: (cycle.endTime - cycle.startTime) / 1000 / 60
        },
        'Irrigation cycle recorded'
      );
    } catch (error) {
      logger.error({ error, cycle }, 'Failed to record irrigation cycle');
      throw error;
    }
  }

  async getValveStatus(plotId) {
    const valveName = this.valveMapping.get(plotId);
    const state = this.valveStates.get(plotId) || { status: 'UNKNOWN' };

    return {
      plotId,
      valveName: valveName || 'UNKNOWN',
      status: state.status,
      lastChanged: state.lastChanged
    };
  }

  formatDateForMSSQL(date) {
    const pad = (num) => String(num).padStart(2, '0');

    return (
      `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ` +
      `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
    );
  }

  sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  recordValveMetric(plotId, attempt, success, error = null) {
    const logData = {
      plotId,
      attempt,
      success
    };

    if (error) {
      logData.error = error;
    }

    if (success) {
      logger.info(logData, 'Valve command metric: success');
    } else {
      logger.warn(logData, 'Valve command metric: failure');
    }
  }

  async sendValveCommandWithRetry(
    plotId,
    level,
    timestamp,
    reason,
    maxRetries = 3,
    options = {}
  ) {
    let lastError;
    const attempts = Math.max(1, maxRetries);

    for (let attempt = 1; attempt <= attempts; attempt++) {
      try {
        const result = await this.sendValveCommand(
          plotId,
          level,
          timestamp,
          reason,
          options
        );

        this.recordValveMetric(plotId, attempt, true, null);
        return result;
      } catch (error) {
        lastError = error;

        this.recordValveMetric(plotId, attempt, false, error.code || error.message);

        if (isNonRetryableCommandError(error)) {
          throw error;
        }

        if (attempt < attempts) {
          const delayMs = Math.pow(2, attempt - 1) * 1000;
          logger.warn(
            { plotId, attempt, delayMs },
            'Pre-send valve command attempt failed, retrying...'
          );
          await this.sleep(delayMs);
        }
      }
    }

    logger.error(
      { plotId, maxRetries: attempts },
      'Valve command failed after all retries'
    );
    throw lastError;
  }
}

module.exports = { ValveCommandService };
