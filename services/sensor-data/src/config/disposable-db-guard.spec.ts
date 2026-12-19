import { Client } from 'pg';
import {
  DisposableTargetError,
  isDisposableDbName,
  resolveDisposableDbConfig,
  verifyDisposableDbIdentity,
} from './disposable-db-guard';

describe('disposable-db-guard (P06-L)', () => {
  test.each([
    'sensor_data_test',
    'test_sensor_data',
    'disposable_munbon',
    'lab_timescale',
    'munbon_lab',
  ])('accepts disposable DB name "%s"', (name) => {
    expect(isDisposableDbName(name)).toBe(true);
  });

  test.each([
    '',
    'sensor_data',
    'munbon_timescale',
    'munbon_dev',
    'postgres',
    'template0',
    'template1',
    'prod_db',
  ])('rejects non-disposable DB name "%s"', (name) => {
    expect(isDisposableDbName(name)).toBe(false);
  });

  test('fails closed with BLOCKED when SENSOR_DATA_DISPOSABLE_DB is not true', () => {
    expect(() =>
      resolveDisposableDbConfig({
        TIMESCALE_HOST: 'remote.example.internal',
      })
    ).toThrow(/BLOCKED/);
  });

  test('ignores operator TIMESCALE_HOST and requires explicit TIMESCALE_TEST_*', () => {
    expect(() =>
      resolveDisposableDbConfig({
        SENSOR_DATA_DISPOSABLE_DB: 'true',
        TIMESCALE_HOST: '127.0.0.1',
        TIMESCALE_DB: 'sensor_data_test',
      })
    ).toThrow(DisposableTargetError);
  });

  test.each([
    'postgres://postgres:REDACTED@ec2.example.internal:5432/sensor_data_test',
    'postgres://postgres:REDACTED@10.0.0.5:5432/sensor_data_test',
    'postgres://postgres:REDACTED@127.0.0.1:5432/sensor_data_test?host=ec2.example.internal',
    'postgres://postgres:REDACTED@127.0.0.1:5432/sensor_data_test?HOST=ec2.example.internal',
    'postgres://postgres:REDACTED@127.0.0.1:5432/sensor_data_test?port=9999',
    'postgres://postgres:REDACTED@127.0.0.1:5432/sensor_data_test?dbname=sensor_data',
    'postgres://postgres:REDACTED@127.0.0.1:5432/sensor_data_test?options=-csearch_path%3Dpublic',
    'postgres://postgres:REDACTED@127.0.0.1:5432/sensor_data',
  ])('rejects unsafe TIMESCALE_TEST_URL "%s"', (rawUrl) => {
    expect(() =>
      resolveDisposableDbConfig({
        SENSOR_DATA_DISPOSABLE_DB: 'true',
        TIMESCALE_TEST_URL: rawUrl,
      })
    ).toThrow(DisposableTargetError);
  });

  test.each([
    ['127.0.0.1', '127.0.0.1'],
    ['localhost', 'localhost'],
    ['[::1]', '::1'],
  ])(
    'accepts loopback TIMESCALE_TEST_URL host %s and passes unbracketed host to pg Client',
    (urlHost, expectedHost) => {
      const cfg = resolveDisposableDbConfig({
        SENSOR_DATA_DISPOSABLE_DB: 'true',
        TIMESCALE_TEST_URL: `postgres://postgres:REDACTED@${urlHost}:5432/sensor_data_test`,
      });
      expect(cfg.database).toBe('sensor_data_test');
      expect(cfg.port).toBe(5432);
      const client = new Client(cfg.poolConfig);
      expect((client as any).connectionParameters.host).toBe(expectedHost);
    }
  );

  test('verifyDisposableDbIdentity allows loopback, ::ffff: loopback, and Docker-bridge private IPs and rejects public IPs or wrong DB', async () => {
    const okClient = {
      query: jest.fn().mockResolvedValue({ rows: [{ db: 'sensor_data_test', server_addr: '172.18.0.2/16' }] }),
    };
    await expect(verifyDisposableDbIdentity(okClient, 'sensor_data_test')).resolves.toBeUndefined();

    const ipv4Mapped = {
      query: jest.fn().mockResolvedValue({ rows: [{ db: 'sensor_data_test', server_addr: '::ffff:127.0.0.1/128' }] }),
    };
    await expect(verifyDisposableDbIdentity(ipv4Mapped, 'sensor_data_test')).resolves.toBeUndefined();

    const wrongDb = {
      query: jest.fn().mockResolvedValue({ rows: [{ db: 'sensor_data', server_addr: '127.0.0.1/32' }] }),
    };
    await expect(verifyDisposableDbIdentity(wrongDb, 'sensor_data_test')).rejects.toThrow(DisposableTargetError);

    const publicIp = {
      query: jest.fn().mockResolvedValue({ rows: [{ db: 'sensor_data_test', server_addr: '54.169.10.20/32' }] }),
    };
    await expect(verifyDisposableDbIdentity(publicIp, 'sensor_data_test')).rejects.toThrow(DisposableTargetError);
  });
});
