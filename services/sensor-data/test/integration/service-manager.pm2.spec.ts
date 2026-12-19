import {
  getServicesList,
  getServiceStatus,
  startService,
  stopService,
  calculateUptime,
} from '../../src/services/service-manager.service';

const requirePm2Integration = (): string => {
  if (process.env.SENSOR_DATA_PM2_INTEGRATION !== 'true') {
    throw new Error(
      'BLOCKED: Live PM2 integration tests require explicit opt-in (SENSOR_DATA_PM2_INTEGRATION=true and SENSOR_DATA_PM2_TARGET=<disposable-app-name>).'
    );
  }
  const target = process.env.SENSOR_DATA_PM2_TARGET?.trim();
  if (!target) {
    throw new Error(
      'BLOCKED: SENSOR_DATA_PM2_TARGET must name a disposable PM2 process (never mutate arbitrary host services).'
    );
  }
  return target;
};

describe('service-manager live PM2 integration', () => {
  let targetAppName: string;

  beforeAll(() => {
    targetAppName = requirePm2Integration();
  });

  describe('calculateUptime', () => {
    test('formats zero uptime', () => {
      expect(calculateUptime(0)).toBe('0d 0h 0m');
    });
  });

  describe('PM2 lifecycle on explicit disposable target', () => {
    test('lists services and reads status of configured target', async () => {
      const services = await getServicesList();
      expect(Array.isArray(services)).toBe(true);
      const status = await getServiceStatus(targetAppName);
      expect(status.name).toBe(targetAppName);
      expect(typeof status.status).toBe('string');
      expect(typeof status.cpu).toBe('number');
      expect(typeof status.memory).toBe('number');
    });

    test('throws error for non-existent service', async () => {
      await expect(
        getServiceStatus('non-existent-service-xyz123')
      ).rejects.toThrow('Service not found');
    });

    test('stops and restarts the explicit disposable target', async () => {
      await stopService(targetAppName);
      await new Promise((resolve) => setTimeout(resolve, 1000));
      expect((await getServiceStatus(targetAppName)).status).toBe('stopped');

      await startService(targetAppName);
      await new Promise((resolve) => setTimeout(resolve, 1000));
      expect((await getServiceStatus(targetAppName)).status).toBe('online');
    }, 15000);
  });
});
