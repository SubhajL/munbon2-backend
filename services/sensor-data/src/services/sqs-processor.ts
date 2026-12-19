import { Logger } from 'pino';
import { TimescaleRepository } from '../repository/timescale.repository';
import { DualWriteRepository } from '../repository/dual-write.repository';
import { SensorType } from '../models/sensor.model';
import { extractWaterLevelSensorId } from '../utils/sensor-id-formatter';
import { processMoistureDataEnhanced } from './sqs-processor-moisture-fix';
import {
  InvalidTelemetryError,
  MAX_TELEMETRY_TIMESTAMP_MS,
  MIN_TELEMETRY_TIMESTAMP_MS,
  parseOptionalBatteryVoltage,
  parseOptionalFiniteNumber,
  parseRequiredFiniteNumber,
  sanitizeLocation,
} from './sqs-processor-helpers';

export { InvalidTelemetryError };

export class UnsupportedSensorTypeError extends Error {
  constructor(sensorType: unknown) {
    super(`Unsupported sensor type: ${String(sensorType)}`);
    this.name = 'UnsupportedSensorTypeError';
  }
}

function normalizeWaterLevelTimestamp(
  dataTimestamp: unknown,
  fallbackTimestamp: unknown,
  logger: Logger
): Date {
  if (dataTimestamp !== undefined && dataTimestamp !== null && dataTimestamp !== '') {
    const rawNum = typeof dataTimestamp === 'string' ? Number(dataTimestamp) : dataTimestamp;
    if (typeof rawNum === 'number' && Number.isFinite(rawNum)) {
      // Normalize Unix seconds (< 1e10) to milliseconds BEFORE bounds checking
      const ms = rawNum > 0 && rawNum < 10_000_000_000 ? rawNum * 1000 : rawNum;
      if (ms >= MIN_TELEMETRY_TIMESTAMP_MS && ms <= MAX_TELEMETRY_TIMESTAMP_MS) {
        return new Date(ms);
      }
      logger.warn({ originalTimestamp: dataTimestamp, normalizedMs: ms }, 'Out-of-range device timestamp, using telemetry timestamp');
    } else {
      logger.warn({ originalTimestamp: dataTimestamp }, 'Non-numeric device timestamp, using telemetry timestamp');
    }
  }

  if (fallbackTimestamp === undefined || fallbackTimestamp === null || fallbackTimestamp === '') {
    throw new InvalidTelemetryError('Water level telemetry missing valid timestamp');
  }
  const fallbackDate = new Date(fallbackTimestamp as string | number | Date);
  if (Number.isNaN(fallbackDate.getTime())) {
    throw new InvalidTelemetryError('Water level telemetry has invalid fallback timestamp');
  }
  return fallbackDate;
}

// Calculate data quality score
function calculateQualityScore(data: any, sensorType: string): number {
  let score = 1.0;

  switch (sensorType) {
    case 'water-level': {
      const level = parseOptionalFiniteNumber(data.level);
      const voltage = parseOptionalFiniteNumber(data.voltage);
      const rssi = parseOptionalFiniteNumber(data.RSSI);
      if (level === undefined || level < 0 || level > 30) score -= 0.3;
      if (voltage !== undefined && (voltage < 300 || voltage > 500)) score -= 0.2;
      if (rssi !== undefined && rssi < -100) score -= 0.1;
      break;
    }

    case 'moisture': {
      const humidHi = parseOptionalFiniteNumber(data.humid_hi);
      const humidLow = parseOptionalFiniteNumber(data.humid_low);
      const batt = parseOptionalFiniteNumber(data.sensor_batt);
      if (humidHi === undefined || humidHi < 0 || humidHi > 100) score -= 0.2;
      if (humidLow === undefined || humidLow < 0 || humidLow > 100) score -= 0.2;
      if (batt !== undefined && batt < 360) score -= 0.2;
      break;
    }
  }

  return Math.max(0, score);
}

// Process water level sensor data
async function processWaterLevelData(
  repo: TimescaleRepository | DualWriteRepository,
  telemetryData: any,
  logger: Logger
): Promise<void> {
  const { data, location, metadata, timestamp } = telemetryData;
  if (!data || typeof data !== 'object' || Array.isArray(data)) {
    throw new InvalidTelemetryError('Water level telemetry data must be a non-null object');
  }

  // Validate required numeric value (accepting 0 and negative AWD levels like -40) and timestamp BEFORE any DB write
  const levelCm = parseRequiredFiniteNumber(data.level, 'level');
  const readingTimestamp = normalizeWaterLevelTimestamp(data.timestamp, timestamp, logger);
  const safeLocation = sanitizeLocation(location);
  const voltage = parseOptionalBatteryVoltage(data.voltage);
  const rssi = parseOptionalFiniteNumber(data.RSSI);
  const temperature = parseOptionalFiniteNumber(data.temperature);

  let formattedSensorId: string;
  try {
    formattedSensorId = extractWaterLevelSensorId(telemetryData);
  } catch (error) {
    if (typeof telemetryData.sensorId === 'string' && telemetryData.sensorId.trim()) {
      logger.warn({ error, sensorId: telemetryData.sensorId }, 'Failed to format water level sensor ID, using original');
      formattedSensorId = telemetryData.sensorId.trim();
    } else {
      throw new InvalidTelemetryError('Water level telemetry missing sensorId/macAddress');
    }
  }

  const qualityScore = calculateQualityScore(data, 'water-level');

  await repo.updateSensorRegistry({
    sensorId: formattedSensorId,
    sensorType: SensorType.WATER_LEVEL,
    manufacturer: 'RID-R',
    currentLocation: safeLocation,
    lastSeen: readingTimestamp,
    metadata: metadata || {},
  });

  await repo.saveSensorReading({
    sensorId: formattedSensorId,
    sensorType: SensorType.WATER_LEVEL,
    timestamp: readingTimestamp,
    location: safeLocation,
    data: { ...data, level: levelCm, unit: 'cm' },
    metadata: { ...(metadata || {}) },
    qualityScore,
  });

  await repo.saveWaterLevelReading({
    sensorId: formattedSensorId,
    timestamp: readingTimestamp,
    location: safeLocation,
    levelCm,
    voltage,
    rssi,
    temperature,
    qualityScore,
  });

  if (safeLocation) {
    try {
      await repo.addLocationHistory({
        sensorId: formattedSensorId,
        timestamp: readingTimestamp,
        location: safeLocation,
        reason: 'Regular update',
      });
    } catch (error) {
      logger.warn({ error, sensorId: formattedSensorId }, 'Failed to add location history');
    }
  }
}

// Main processing function - backwards-compatible 3-arg signature for legacy consumer files
export async function processIncomingData(
  repo: TimescaleRepository | DualWriteRepository,
  telemetryData: any,
  logger: Logger
): Promise<void> {
  if (!telemetryData || typeof telemetryData !== 'object' || Array.isArray(telemetryData)) {
    throw new InvalidTelemetryError('Telemetry payload must be a non-null object');
  }

  logger.debug({
    sensorType: telemetryData.sensorType,
    sensorId: telemetryData.sensorId,
  }, 'Processing sensor data');

  switch (telemetryData.sensorType) {
    case 'water-level':
      await processWaterLevelData(repo, telemetryData, logger);
      break;

    case 'moisture':
      await processMoistureDataEnhanced(repo, telemetryData, logger);
      break;

    default:
      throw new UnsupportedSensorTypeError(telemetryData.sensorType);
  }

  logger.info({
    sensorType: telemetryData.sensorType,
    sensorId: telemetryData.sensorId,
  }, 'Successfully processed sensor data');
}
