import { Logger } from 'pino';
import { TimescaleRepository } from '../repository/timescale.repository';
import { DualWriteRepository } from '../repository/dual-write.repository';
import { SensorType } from '../models/sensor.model';
import {
  InvalidTelemetryError,
  normalizeIdPart,
  parseOptionalFiniteNumber,
  parseRequiredFiniteNumber,
  parseTimestamp,
  processSingleMoistureSensor,
  sanitizeLocation,
} from './sqs-processor-helpers';

function resolveLocation(
  source: Record<string, any> | undefined,
  fallbackLocation: unknown
): { lat: number; lng: number } | undefined {
  const lat = parseOptionalFiniteNumber(source?.gps_lat ?? source?.latitude);
  const lng = parseOptionalFiniteNumber(source?.gps_lng ?? source?.longitude);
  if (lat !== undefined && lng !== undefined) {
    return { lat, lng };
  }
  return sanitizeLocation(fallbackLocation);
}

function hasMoistureReadings(entry: Record<string, any>): boolean {
  const hi = entry.humid_hi;
  const lo = entry.humid_low;
  return (hi !== undefined && hi !== null && String(hi).trim() !== '') ||
    (lo !== undefined && lo !== null && String(lo).trim() !== '');
}

function validateSingleSensorBeforeWrite(
  sensorData: any,
  fallbackTimestamp: string,
  logger: Logger
): void {
  if (!sensorData || typeof sensorData !== 'object' || Array.isArray(sensorData)) {
    throw new InvalidTelemetryError('Moisture sensor entry must be an object');
  }
  if (!normalizeIdPart(sensorData.sensor_id)) {
    throw new InvalidTelemetryError('Moisture sensor entry missing sensor_id');
  }
  parseRequiredFiniteNumber(sensorData.humid_hi, 'humid_hi');
  parseRequiredFiniteNumber(sensorData.humid_low, 'humid_low');
  parseTimestamp(
    sensorData.sensor_date ?? sensorData.date,
    sensorData.sensor_utc ?? sensorData.time,
    fallbackTimestamp,
    logger
  );
}

// Handles all 3 canonical moisture payload shapes without swallowing errors:
// 1) Enhanced single-sensor: { gateway: {...}, sensor: {...} }
// 2) Legacy gateway + array: { gw_id | gateway_id, sensor: [...] }
// 3) Flattened AWS Lambda single-sensor: { sensor_id, gateway_id | gw_id, ... }
export async function processMoistureDataEnhanced(
  repo: TimescaleRepository | DualWriteRepository,
  telemetryData: any,
  logger: Logger
): Promise<void> {
  const { data, location, metadata, timestamp } = telemetryData || {};
  if (!data || typeof data !== 'object' || Array.isArray(data)) {
    throw new InvalidTelemetryError('Moisture telemetry data must be a non-null object');
  }

  // Shape 1: Enhanced single-sensor object
  if (data.gateway && typeof data.gateway === 'object' && data.sensor && typeof data.sensor === 'object' && !Array.isArray(data.sensor)) {
    const gatewayData = data.gateway;
    const sensorData = data.sensor;
    const gatewayId = normalizeIdPart(gatewayData.gw_id ?? gatewayData.gateway_id ?? telemetryData.gatewayId);
    if (!gatewayId) {
      throw new InvalidTelemetryError('Enhanced moisture telemetry missing gateway ID');
    }
    const gatewayTimestamp = parseTimestamp(
      gatewayData.gateway_date ?? gatewayData.date,
      gatewayData.gateway_utc ?? gatewayData.time,
      timestamp,
      logger
    );
    const gatewayTimestampIso = gatewayTimestamp.toISOString();
    validateSingleSensorBeforeWrite(sensorData, gatewayTimestampIso, logger);

    const gatewayLocation = resolveLocation(gatewayData, location);
    await repo.updateSensorRegistry({
      sensorId: gatewayId,
      sensorType: SensorType.MOISTURE,
      manufacturer: 'M2M',
      model: 'Gateway',
      currentLocation: gatewayLocation,
      lastSeen: gatewayTimestamp,
      metadata: {
        ...(metadata || {}),
        isGateway: true,
      },
    });

    const gwTemp = parseOptionalFiniteNumber(gatewayData.gw_temp ?? gatewayData.temperature);
    const gwHumid = parseOptionalFiniteNumber(gatewayData.gw_humid ?? gatewayData.humidity);
    const gwBatt = parseOptionalFiniteNumber(gatewayData.gw_batt ?? gatewayData.batt);
    await repo.saveSensorReading({
      sensorId: gatewayId,
      sensorType: SensorType.MOISTURE,
      timestamp: gatewayTimestamp,
      location: gatewayLocation,
      data: {
        ...(gwTemp !== undefined ? { temperature: gwTemp } : {}),
        ...(gwHumid !== undefined ? { humidity: gwHumid } : {}),
        ...(gwBatt !== undefined ? { battery: gwBatt } : {}),
        sensorCount: 1,
      },
      metadata: {
        ...(metadata || {}),
        isGateway: true,
      },
      qualityScore: 0.9,
    });

    await processSingleMoistureSensor(
      repo,
      gatewayId,
      sensorData,
      gatewayLocation,
      metadata,
      gatewayTimestampIso,
      logger
    );
    return;
  }

  // Shape 2: Legacy gateway + sensor[] array
  if (Array.isArray(data.sensor)) {
    const gatewayId = normalizeIdPart(
      data.gw_id ?? data.gateway_id ?? telemetryData.gatewayId ?? telemetryData.sensorId
    );
    if (!gatewayId) {
      throw new InvalidTelemetryError('Legacy array moisture telemetry missing gateway ID');
    }
    const gatewayTimestamp = parseTimestamp(
      data.date ?? data.gateway_date,
      data.time ?? data.gateway_utc,
      timestamp,
      logger
    );
    const gatewayTimestampIso = gatewayTimestamp.toISOString();

    const validSensors: any[] = [];
    for (const entry of data.sensor) {
      if (!entry || typeof entry !== 'object' || Array.isArray(entry)) {
        throw new InvalidTelemetryError('Legacy moisture sensor array contains a non-object entry');
      }
      const entryId = normalizeIdPart(entry.sensor_id);
      if (!entryId) {
        if (hasMoistureReadings(entry)) {
          throw new InvalidTelemetryError('Legacy moisture sensor entry has readings without sensor_id');
        }
        // Truly empty placeholder slot sent by M2M gateway
        continue;
      }
      validateSingleSensorBeforeWrite(entry, gatewayTimestampIso, logger);
      validSensors.push(entry);
    }

    const gwTemp = parseOptionalFiniteNumber(data.temperature ?? data.gw_temp);
    const gwHumid = parseOptionalFiniteNumber(data.humidity ?? data.gw_humid);
    const gwHeadIndex = parseOptionalFiniteNumber(data.head_index);
    const gwBatt = parseOptionalFiniteNumber(data.batt ?? data.gw_batt);
    const hasGatewayEnv = gwTemp !== undefined || gwHumid !== undefined || gwBatt !== undefined;

    if (validSensors.length === 0 && !hasGatewayEnv) {
      throw new InvalidTelemetryError('Legacy moisture payload contains neither valid sensors nor gateway readings');
    }

    const gatewayLocation = resolveLocation(data, location);
    await repo.updateSensorRegistry({
      sensorId: gatewayId,
      sensorType: SensorType.MOISTURE,
      manufacturer: 'M2M',
      model: 'Gateway',
      currentLocation: gatewayLocation,
      lastSeen: gatewayTimestamp,
      metadata: {
        ...(metadata || {}),
        isGateway: true,
        msgType: data.msg_type,
      },
    });

    await repo.saveSensorReading({
      sensorId: gatewayId,
      sensorType: SensorType.MOISTURE,
      timestamp: gatewayTimestamp,
      location: gatewayLocation,
      data: {
        ...(gwTemp !== undefined ? { temperature: gwTemp } : {}),
        ...(gwHumid !== undefined ? { humidity: gwHumid } : {}),
        ...(gwHeadIndex !== undefined ? { headIndex: gwHeadIndex } : {}),
        ...(gwBatt !== undefined ? { battery: gwBatt } : {}),
        msgType: data.msg_type,
        sensorCount: validSensors.length,
      },
      metadata: {
        ...(metadata || {}),
        isGateway: true,
      },
      qualityScore: 0.9,
    });

    for (const sensorData of validSensors) {
      await processSingleMoistureSensor(
        repo,
        gatewayId,
        sensorData,
        gatewayLocation,
        metadata,
        gatewayTimestampIso,
        logger
      );
    }
    return;
  }

  // Shape 3: Flattened AWS Lambda single-sensor payload
  if (!data.gateway && normalizeIdPart(data.sensor_id)) {
    let gatewayId = normalizeIdPart(
      data.gw_id ?? data.gateway_id ?? telemetryData.gatewayId ?? telemetryData.metadata?.gatewayId
    );
    if (!gatewayId && typeof telemetryData.sensorId === 'string') {
      const stripped = telemetryData.sensorId.trim().replace(/^MS-/i, '');
      const match = stripped.match(/^([^-]+)-(.+)$/);
      if (match) {
        gatewayId = normalizeIdPart(match[1]);
      }
    }
    if (!gatewayId) {
      throw new InvalidTelemetryError('Flattened moisture telemetry missing gateway ID');
    }

    validateSingleSensorBeforeWrite(data, timestamp, logger);
    const sensorLocation = resolveLocation(data, location);

    await processSingleMoistureSensor(
      repo,
      gatewayId,
      data,
      sensorLocation,
      metadata,
      timestamp,
      logger
    );
    return;
  }

  throw new InvalidTelemetryError('Unsupported moisture telemetry payload format');
}
