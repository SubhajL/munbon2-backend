import type { Logger } from 'pino';
import {
  InvalidTelemetryError,
  UnsupportedSensorTypeError,
  processIncomingData,
} from './sqs-processor';

const makeLogger = (): Logger => ({
  info: jest.fn(),
  warn: jest.fn(),
  error: jest.fn(),
  debug: jest.fn(),
} as unknown as Logger);

const makeRepo = () => ({
  updateSensorRegistry: jest.fn().mockResolvedValue(undefined),
  saveSensorReading: jest.fn().mockResolvedValue(undefined),
  saveWaterLevelReading: jest.fn().mockResolvedValue(undefined),
  saveMoistureReading: jest.fn().mockResolvedValue(undefined),
  addLocationHistory: jest.fn().mockResolvedValue(undefined),
});

describe('sqs-processor (validation, timestamps, moisture 3-shape, no swallowed errors)', () => {
  test('rejects unknown sensorType instead of storing unknown', async () => {
    const repo = makeRepo();
    await expect(
      processIncomingData(
        repo as any,
        {
          sensorType: 'barometer',
          sensorId: 'B-1',
          timestamp: '2026-12-19T00:00:00.000Z',
          data: { hpa: 1013 },
        },
        makeLogger()
      )
    ).rejects.toBeInstanceOf(UnsupportedSensorTypeError);
    expect(repo.saveSensorReading).not.toHaveBeenCalled();
  });

  test('preserves Unix-seconds water-level timestamp and omits NaN optional fields', async () => {
    const repo = makeRepo();
    await processIncomingData(
      repo as any,
      {
        sensorType: 'water-level',
        sensorId: 'AWD-0001',
        timestamp: '2026-12-19T00:00:00.000Z',
        location: { lat: 14.5, lng: 102.1 },
        data: { level: -40, timestamp: 1753790586 },
      },
      makeLogger()
    );

    const expectedTs = new Date(1753790586 * 1000);
    expect(repo.updateSensorRegistry).toHaveBeenCalledWith(
      expect.objectContaining({ lastSeen: expectedTs })
    );
    expect(repo.saveSensorReading).toHaveBeenCalledWith(
      expect.objectContaining({ timestamp: expectedTs })
    );
    expect(repo.saveWaterLevelReading).toHaveBeenCalledWith(
      expect.objectContaining({
        timestamp: expectedTs,
        levelCm: -40,
        voltage: undefined,
        rssi: undefined,
      })
    );
    expect(repo.addLocationHistory).toHaveBeenCalledWith(
      expect.objectContaining({ timestamp: expectedTs })
    );
  });

  test.each([null, undefined, '', '   ', '\t\n', 'abc', true, [], [12], {}, NaN, Infinity])(
    'rejects invalid water-level reading %p before any DB write',
    async (level) => {
      const repo = makeRepo();
      await expect(
        processIncomingData(
          repo as any,
          {
            sensorType: 'water-level',
            sensorId: 'AWD-0001',
            timestamp: '2026-12-19T00:00:00.000Z',
            data: { level },
          },
          makeLogger()
        )
      ).rejects.toBeInstanceOf(InvalidTelemetryError);
      expect(repo.updateSensorRegistry).not.toHaveBeenCalled();
    }
  );

  test('sanitizes NaN/null GPS coordinates so addLocationHistory is skipped', async () => {
    const repo = makeRepo();
    await processIncomingData(
      repo as any,
      {
        sensorType: 'water-level',
        sensorId: 'AWD-0001',
        timestamp: '2026-12-19T00:00:00.000Z',
        location: { lat: Number.NaN, lng: null },
        data: { level: 5 },
      },
      makeLogger()
    );
    expect(repo.saveWaterLevelReading).toHaveBeenCalledWith(
      expect.objectContaining({ location: undefined })
    );
    expect(repo.addLocationHistory).not.toHaveBeenCalled();
  });

  test('Shape 2 uses gatewayTimestamp (not envelope arrival time), preserves 00:00:00 UTC, pads sensor_id, and rejects sensor readings without sensor_id', async () => {
    const repo = makeRepo();
    await processIncomingData(
      repo as any,
      {
        sensorType: 'moisture',
        timestamp: '2025-06-11T04:00:00.000Z',
        data: {
          gw_id: '1',
          date: '2025/06/11',
          time: '00:00:00',
          temperature: '30',
          sensor: [
            {
              sensor_id: '3',
              humid_hi: '40',
              humid_low: '55',
              sensor_batt: '230',
            },
          ],
        },
      },
      makeLogger()
    );

    expect(repo.saveMoistureReading).toHaveBeenCalledWith(
      expect.objectContaining({
        sensorId: '0001-0003',
        timestamp: new Date('2025-06-11T00:00:00.000Z'),
        voltage: 2.3,
      })
    );
    expect(repo.saveSensorReading).toHaveBeenLastCalledWith(
      expect.objectContaining({
        data: expect.objectContaining({ sensor_batt: 230 }),
      })
    );

    const repo2 = makeRepo();
    await expect(
      processIncomingData(
        repo2 as any,
        {
          sensorType: 'moisture',
          timestamp: '2025-06-11T04:00:00.000Z',
          data: {
            gw_id: '1',
            date: '2025/06/11',
            time: '00:00:00',
            temperature: '30',
            sensor: [{ humid_hi: '40', humid_low: '55' }],
          },
        },
        makeLogger()
      )
    ).rejects.toBeInstanceOf(InvalidTelemetryError);
  });

  test('Shape 3 strips MS- prefix when resolving gatewayId from telemetryData.sensorId', async () => {
    const repo = makeRepo();
    await processIncomingData(
      repo as any,
      {
        sensorType: 'moisture',
        sensorId: 'MS-00002-00003',
        timestamp: '2025-06-10T23:02:30.000Z',
        data: {
          sensor_id: '00003',
          date: '2025/06/10',
          time: '23:02:30',
          humid_hi: '52',
          humid_low: '60',
        },
      },
      makeLogger()
    );

    expect(repo.saveMoistureReading).toHaveBeenCalledWith(
      expect.objectContaining({ sensorId: '00002-00003' })
    );
  });

  test('Shape 1 (enhanced { gateway, sensor }) propagates DB errors and omits NaN', async () => {
    const repo = makeRepo();
    repo.saveMoistureReading.mockRejectedValueOnce(new Error('moisture write failed'));

    await expect(
      processIncomingData(
        repo as any,
        {
          sensorType: 'moisture',
          timestamp: '2026-12-19T00:00:00.000Z',
          data: {
            gateway: {
              gw_id: '1',
              gateway_date: '2025/06/10',
              gateway_utc: '23:02:30',
              gps_lat: 14.5,
              gps_lng: 102.1,
            },
            sensor: {
              sensor_id: '0001',
              sensor_date: '2025/06/10',
              sensor_utc: '23:02:30',
              humid_hi: '0',
              humid_low: '45',
            },
          },
        },
        makeLogger()
      )
    ).rejects.toThrow('moisture write failed');

    expect(repo.saveMoistureReading).toHaveBeenCalledWith(
      expect.objectContaining({
        sensorId: '0001-0001',
        moistureSurfacePct: 0,
        moistureDeepPct: 45,
        tempSurfaceC: undefined,
        tempDeepC: undefined,
        ambientHumidityPct: undefined,
        ambientTempC: undefined,
        voltage: undefined,
      })
    );
  });

  test('Shape 2 (legacy gateway + sensor[] array) persists gateway and valid sensors and propagates errors', async () => {
    const repo = makeRepo();

    await processIncomingData(
      repo as any,
      {
        sensorType: 'moisture',
        timestamp: '2025-06-10T23:02:30.000Z',
        data: {
          gw_id: '2',
          date: '2025/06/10',
          time: '23:02:30',
          latitude: '14.5',
          longitude: '102.1',
          temperature: '30',
          humidity: '60',
          sensor: [
            {
              sensor_id: '0003',
              humid_hi: '52',
              humid_low: '60',
              temp_hi: '25.5',
              temp_low: '24.0',
              flood: 'no',
              sensor_batt: '385',
            },
          ],
        },
      },
      makeLogger()
    );

    expect(repo.updateSensorRegistry).toHaveBeenCalledWith(
      expect.objectContaining({ sensorId: '2' })
    );
    expect(repo.saveMoistureReading).toHaveBeenCalledWith(
      expect.objectContaining({
        sensorId: '0002-0003',
        moistureSurfacePct: 52,
        moistureDeepPct: 60,
        voltage: 3.85,
      })
    );
  });

  test('Shape 3 (flattened AWS Lambda single-sensor) persists sensor reading and moisture reading', async () => {
    const repo = makeRepo();

    await processIncomingData(
      repo as any,
      {
        sensorType: 'moisture',
        sensorId: '00002-00003',
        timestamp: '2025-06-10T23:02:30.000Z',
        location: { lat: 14.5, lng: 102.1 },
        data: {
          sensor_id: '00003',
          gateway_id: '00002',
          date: '2025/06/10',
          time: '23:02:30',
          humid_hi: '52',
          humid_low: '60',
          temp_hi: '25.50',
          temp_low: '24.00',
          amb_humid: '55',
          amb_temp: '35.00',
          flood: 'no',
          sensor_batt: '385',
          msg_type: 'interval',
        },
      },
      makeLogger()
    );

    expect(repo.saveSensorReading).toHaveBeenCalledWith(
      expect.objectContaining({ sensorId: '00002-00003' })
    );
    expect(repo.saveMoistureReading).toHaveBeenCalledWith(
      expect.objectContaining({
        sensorId: '00002-00003',
        moistureSurfacePct: 52,
        moistureDeepPct: 60,
      })
    );
  });

  test('rejects unrecognized moisture format with InvalidTelemetryError', async () => {
    const repo = makeRepo();
    await expect(
      processIncomingData(
        repo as any,
        {
          sensorType: 'moisture',
          timestamp: '2025-06-10T23:02:30.000Z',
          data: { unexpected: true },
        },
        makeLogger()
      )
    ).rejects.toBeInstanceOf(InvalidTelemetryError);
    expect(repo.saveMoistureReading).not.toHaveBeenCalled();
  });
});
