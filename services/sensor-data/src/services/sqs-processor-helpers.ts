import { Logger } from 'pino';
import { TimescaleRepository } from '../repository/timescale.repository';
import { DualWriteRepository } from '../repository/dual-write.repository';
import { SensorType } from '../models/sensor.model';

export class InvalidTelemetryError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'InvalidTelemetryError';
  }
}

export const MIN_TELEMETRY_TIMESTAMP_MS = 946684800000; // Jan 1, 2000
export const MAX_TELEMETRY_TIMESTAMP_MS = 4102444800000; // Jan 1, 2100

const ZERO_DATE_RE = /^0{4}[-/]0{2}[-/]0{2}$/;

function parseFiniteStrict(raw: unknown): number | undefined {
  if (typeof raw === 'number') {
    return Number.isFinite(raw) ? raw : undefined;
  }
  if (typeof raw === 'string') {
    const trimmed = raw.trim();
    if (!trimmed) {
      return undefined;
    }
    const parsed = Number(trimmed);
    return Number.isFinite(parsed) ? parsed : undefined;
  }
  return undefined;
}

export function parseRequiredFiniteNumber(raw: unknown, fieldName: string): number {
  const value = parseFiniteStrict(raw);
  if (value === undefined) {
    throw new InvalidTelemetryError(`Missing or invalid numeric field: ${fieldName}`);
  }
  return value;
}

export function parseOptionalFiniteNumber(raw: unknown): number | undefined {
  return parseFiniteStrict(raw);
}

export function parseOptionalBatteryVoltage(raw: unknown): number | undefined {
  const num = parseOptionalFiniteNumber(raw);
  return num === undefined ? undefined : num / 100;
}

export function sanitizeLocation(
  raw: unknown
): { lat: number; lng: number } | undefined {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    return undefined;
  }
  const loc = raw as Record<string, unknown>;
  const lat = parseOptionalFiniteNumber(loc.lat);
  const lng = parseOptionalFiniteNumber(loc.lng);
  if (lat === undefined || lng === undefined) {
    return undefined;
  }
  return { lat, lng };
}

export function normalizeIdPart(value: unknown): string | undefined {
  if (typeof value === 'string') {
    const trimmed = value.trim();
    return trimmed.length > 0 ? trimmed : undefined;
  }
  if (typeof value === 'number' && Number.isInteger(value) && value >= 0) {
    return String(value);
  }
  return undefined;
}

function formatMoistureIdPart(raw: string): string {
  const trimmed = raw.trim();
  return /^\d+$/.test(trimmed) ? trimmed.padStart(4, '0') : trimmed;
}

function isWithinTelemetryBounds(ms: number): boolean {
  return Number.isFinite(ms) && ms >= MIN_TELEMETRY_TIMESTAMP_MS && ms <= MAX_TELEMETRY_TIMESTAMP_MS;
}

// Helper function to parse timestamp from date/time strings; preserves valid 00:00:00 UTC midnight
export function parseTimestamp(date: string, time: string, fallback: string, logger: Logger): Date {
  try {
    if (
      typeof date === 'string' &&
      typeof time === 'string' &&
      date.trim() !== '' &&
      time.trim() !== '' &&
      !ZERO_DATE_RE.test(date.trim())
    ) {
      const dateStr = date.trim().replace(/\//g, '-');
      const timeStr = time.trim();
      const utcDate = new Date(`${dateStr}T${timeStr}Z`);
      if (isWithinTelemetryBounds(utcDate.getTime())) {
        logger.debug({
          dateStr,
          time: timeStr,
          utcDate: utcDate.toISOString(),
        }, 'Parsed timestamp as UTC');
        return utcDate;
      }
    }
  } catch (err) {
    logger.warn({ err, date, time }, 'Failed to parse timestamp, using fallback');
  }

  if (
    fallback === undefined ||
    fallback === null ||
    (typeof fallback !== 'string' && typeof fallback !== 'number' && !(fallback as unknown instanceof Date))
  ) {
    throw new InvalidTelemetryError('Invalid or missing telemetry timestamp');
  }
  if (typeof fallback === 'string' && !fallback.trim()) {
    throw new InvalidTelemetryError('Invalid or missing telemetry timestamp');
  }
  const fallbackDate = new Date(fallback);
  if (!isWithinTelemetryBounds(fallbackDate.getTime())) {
    throw new InvalidTelemetryError('Invalid or out-of-range telemetry timestamp');
  }
  return fallbackDate;
}

export async function processSingleMoistureSensor(
  repo: TimescaleRepository | DualWriteRepository,
  gatewayId: string,
  sensorData: any,
  gatewayLocation: { lat: number; lng: number } | undefined,
  metadata: any,
  timestamp: string,
  logger: Logger
): Promise<void> {
  const normalizedGatewayId = normalizeIdPart(gatewayId);
  if (!normalizedGatewayId) {
    throw new InvalidTelemetryError('Moisture telemetry missing gatewayId');
  }
  const rawSensorId = sensorData && typeof sensorData === 'object'
    ? normalizeIdPart(sensorData.sensor_id)
    : undefined;
  if (!rawSensorId) {
    throw new InvalidTelemetryError('Moisture telemetry missing sensor_id');
  }

  // Validate required fields and timestamp BEFORE any DB write
  const moistureSurfacePct = parseRequiredFiniteNumber(sensorData.humid_hi, 'humid_hi');
  const moistureDeepPct = parseRequiredFiniteNumber(sensorData.humid_low, 'humid_low');
  const tempSurfaceC = parseOptionalFiniteNumber(sensorData.temp_hi);
  const tempDeepC = parseOptionalFiniteNumber(sensorData.temp_low);
  const ambientHumidityPct = parseOptionalFiniteNumber(sensorData.amb_humid);
  const ambientTempC = parseOptionalFiniteNumber(sensorData.amb_temp);
  const rawBattery = parseOptionalFiniteNumber(sensorData.sensor_batt);
  const voltage = rawBattery === undefined ? undefined : rawBattery / 100;

  const sensorTimestamp = parseTimestamp(
    sensorData.sensor_date ?? sensorData.date,
    sensorData.sensor_utc ?? sensorData.time,
    timestamp,
    logger
  );

  const formattedGatewayId = formatMoistureIdPart(normalizedGatewayId);
  const formattedSensorId = formatMoistureIdPart(rawSensorId);
  const sensorId = `${formattedGatewayId}-${formattedSensorId}`;
  const safeLocation = sanitizeLocation(gatewayLocation);
  const qualityScore = calculateMoistureSensorQuality(sensorData);

  await repo.updateSensorRegistry({
    sensorId,
    sensorType: SensorType.MOISTURE,
    manufacturer: 'M2M',
    model: 'Soil Sensor',
    currentLocation: safeLocation,
    lastSeen: sensorTimestamp,
    metadata: {
      ...(metadata || {}),
      gatewayId: formattedGatewayId,
      originalGatewayId: normalizedGatewayId,
      sensorNumber: rawSensorId,
    },
  });

  await repo.saveSensorReading({
    sensorId,
    sensorType: SensorType.MOISTURE,
    timestamp: sensorTimestamp,
    location: safeLocation,
    data: {
      humid_hi: moistureSurfacePct,
      humid_low: moistureDeepPct,
      ...(tempSurfaceC !== undefined ? { temp_hi: tempSurfaceC } : {}),
      ...(tempDeepC !== undefined ? { temp_low: tempDeepC } : {}),
      ...(ambientHumidityPct !== undefined ? { amb_humid: ambientHumidityPct } : {}),
      ...(ambientTempC !== undefined ? { amb_temp: ambientTempC } : {}),
      flood: sensorData.flood,
      ...(rawBattery !== undefined ? { sensor_batt: rawBattery } : {}),
      sensor_msg_type: sensorData.sensor_msg_type ?? sensorData.msg_type,
    },
    metadata: {
      ...(metadata || {}),
      gatewayId: formattedGatewayId,
      originalGatewayId: normalizedGatewayId,
      sensorNumber: rawSensorId,
    },
    qualityScore,
  });

  await repo.saveMoistureReading({
    sensorId,
    timestamp: sensorTimestamp,
    location: safeLocation,
    moistureSurfacePct,
    moistureDeepPct,
    tempSurfaceC,
    tempDeepC,
    ambientHumidityPct,
    ambientTempC,
    floodStatus: sensorData.flood === 'yes',
    voltage,
    qualityScore,
  });

  logger.info({
    sensorId,
    surface: moistureSurfacePct,
    deep: moistureDeepPct,
  }, 'Successfully saved moisture sensor reading');
}

export function calculateMoistureSensorQuality(sensorData: any): number {
  let score = 1.0;

  const humidHi = parseOptionalFiniteNumber(sensorData.humid_hi);
  const humidLow = parseOptionalFiniteNumber(sensorData.humid_low);

  if (humidHi === undefined || humidHi === 0) score -= 0.3;
  if (humidLow === undefined || humidLow === 0) score -= 0.3;

  const tempHi = parseOptionalFiniteNumber(sensorData.temp_hi);
  if (tempHi === undefined || tempHi < -10 || tempHi > 60) score -= 0.2;

  const battery = parseOptionalFiniteNumber(sensorData.sensor_batt);
  if (battery === undefined || battery < 200) score -= 0.1;

  if (!sensorData.flood || sensorData.flood === '') score -= 0.1;

  return Math.max(0, Math.min(1, score));
}
