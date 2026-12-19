const { describe, test, expect } = require('@jest/globals');
const {
  DisposableTargetError,
  isDisposableDbName,
  isAllowedServerAddress,
  resolveDisposableSmartfarmDbConfigs,
  verifyDisposableDbIdentity,
  resolveDisposableSqlServerConfig,
  verifyDisposableSqlServerIdentity
} = require('../disposableDbGuard');

function makeEnv(entries) {
  return Object.fromEntries(entries);
}

describe('disposableDbGuard (S2.1)', () => {
  test.each([
    'sensor_data_test',
    'munbon_dev_test',
    'smartfarm_lab',
    'disposable_sensor_db'
  ])('accepts disposable DB name %s', (name) => {
    expect(isDisposableDbName(name)).toBe(true);
  });

  test.each([
    '',
    'sensor_data',
    'munbon_dev',
    'postgres',
    'template0',
    'template1',
    'db_scada',
    'prod_smartfarm'
  ])('rejects protected or non-disposable DB name %s', (name) => {
    expect(isDisposableDbName(name)).toBe(false);
  });

  test('fails closed with BLOCKED when SMARTFARM_DISPOSABLE_DB is not true', () => {
    expect(() =>
      resolveDisposableSmartfarmDbConfigs(
        makeEnv([['TIMESCALE_HOST', '127.0.0.1']])
      )
    ).toThrow(/BLOCKED/);
  });

  test('rejects identical sensor and config DB names', () => {
    expect(() =>
      resolveDisposableSmartfarmDbConfigs(
        makeEnv([
          ['SMARTFARM_DISPOSABLE_DB', 'true'],
          ['SMARTFARM_TEST_SENSOR_DB_URL', 'postgres://postgres:REDACTED@127.0.0.1:5432/smartfarm_test'],
          ['SMARTFARM_TEST_CONFIG_DB_URL', 'postgres://postgres:REDACTED@127.0.0.1:5432/smartfarm_test']
        ])
      )
    ).toThrow(DisposableTargetError);
  });

  test('rejects non-loopback host and forbidden URL query overrides', () => {
    expect(() =>
      resolveDisposableSmartfarmDbConfigs(
        makeEnv([
          ['SMARTFARM_DISPOSABLE_DB', 'true'],
          ['SMARTFARM_TEST_SENSOR_DB_URL', 'postgres://postgres:REDACTED@db.example.internal:5432/sensor_data_test'],
          ['SMARTFARM_TEST_CONFIG_DB_URL', 'postgres://postgres:REDACTED@127.0.0.1:5432/munbon_dev_test']
        ])
      )
    ).toThrow(/loopback/);

    expect(() =>
      resolveDisposableSmartfarmDbConfigs(
        makeEnv([
          ['SMARTFARM_DISPOSABLE_DB', 'true'],
          ['SMARTFARM_TEST_SENSOR_DB_URL', 'postgres://postgres:REDACTED@127.0.0.1:5432/sensor_data_test?host=db.example.internal'],
          ['SMARTFARM_TEST_CONFIG_DB_URL', 'postgres://postgres:REDACTED@127.0.0.1:5432/munbon_dev_test']
        ])
      )
    ).toThrow(/forbidden parameter/);
  });

  test('accepts distinct loopback disposable sensor and config DB URLs', () => {
    const { sensorDb, configDb } = resolveDisposableSmartfarmDbConfigs(
      makeEnv([
        ['SMARTFARM_DISPOSABLE_DB', 'true'],
        ['SMARTFARM_TEST_SENSOR_DB_URL', 'postgres://postgres:REDACTED@127.0.0.1:5432/sensor_data_test'],
        ['SMARTFARM_TEST_CONFIG_DB_URL', 'postgres://postgres:REDACTED@localhost:5432/munbon_dev_test']
      ])
    );

    expect(sensorDb.database).toBe('sensor_data_test');
    expect(configDb.database).toBe('munbon_dev_test');
    expect(sensorDb.host).toBe('127.0.0.1');
    expect(configDb.host).toBe('localhost');
  });

  test('verifyDisposableDbIdentity allows loopback/bridge and rejects public IP or wrong DB', async () => {
    await expect(
      verifyDisposableDbIdentity(
        { query: jest.fn().mockResolvedValue({ rows: [{ db: 'sensor_data_test', server_addr: '::ffff:127.0.0.1/128' }] }) },
        'sensor_data_test'
      )
    ).resolves.toBeUndefined();

    await expect(
      verifyDisposableDbIdentity(
        { query: jest.fn().mockResolvedValue({ rows: [{ db: 'sensor_data_test', server_addr: '172.18.0.2/16' }] }) },
        'sensor_data_test'
      )
    ).resolves.toBeUndefined();

    await expect(
      verifyDisposableDbIdentity(
        { query: jest.fn().mockResolvedValue({ rows: [{ db: 'sensor_data', server_addr: '127.0.0.1/32' }] }) },
        'sensor_data_test'
      )
    ).rejects.toThrow(/does not match/);

    await expect(
      verifyDisposableDbIdentity(
        { query: jest.fn().mockResolvedValue({ rows: [{ db: 'sensor_data_test', server_addr: '203.0.113.10/32' }] }) },
        'sensor_data_test'
      )
    ).rejects.toThrow(/not loopback/);
  });

  test('resolveDisposableSqlServerConfig fails closed with BLOCKED when disabled and validates port/identity', async () => {
    expect(() => resolveDisposableSqlServerConfig(makeEnv([]))).toThrow(/BLOCKED/);
    expect(() =>
      resolveDisposableSqlServerConfig(
        makeEnv([
          ['SMARTFARM_DISPOSABLE_SQLSERVER', 'true'],
          ['SMARTFARM_TEST_MSSQL_HOST', '127.0.0.1'],
          ['SMARTFARM_TEST_MSSQL_PORT', 'not-a-port'],
          ['SMARTFARM_TEST_MSSQL_DB', 'scada_test'],
          ['SMARTFARM_TEST_MSSQL_USER', 'sa'],
          ['SMARTFARM_TEST_MSSQL_PASSWORD', 'REDACTED']
        ])
      )
    ).toThrow(/PORT is invalid/);
    expect(isAllowedServerAddress('::ffff:172.18.0.5/128')).toBe(true);
    await expect(
      verifyDisposableSqlServerIdentity(
        { request: () => ({ query: jest.fn().mockResolvedValue({ recordset: [{ db: 'prod_scada' }] }) }) },
        'scada_test'
      )
    ).rejects.toThrow(/does not match/);
  });
});
