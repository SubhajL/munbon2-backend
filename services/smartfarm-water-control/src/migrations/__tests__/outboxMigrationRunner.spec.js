const { describe, test, expect } = require('@jest/globals');
const fs = require('fs');
const path = require('path');
const {
  computeMigrationChecksum,
  loadOutboxMigrations,
  verifyOutboxSchemaReadiness
} = require('../outboxMigrationRunner');

describe('outboxMigrationRunner (S2.4)', () => {
  test('manifest checksum matches sha256("up\\0" + up + "\\0down\\0" + down)', () => {
    const dir = path.resolve(__dirname, '../../../migrations/outbox');
    const manifest = JSON.parse(fs.readFileSync(path.join(dir, 'manifest.json'), 'utf8'));
    const migrations = loadOutboxMigrations(dir);
    expect(migrations).toHaveLength(1);
    const first = migrations[0];
    expect(first.id).toBe('001_sensor_delivery_state');
    expect(computeMigrationChecksum(first.upSql, first.downSql)).toBe(manifest['001_sensor_delivery_state']);
  });

  test('verifyOutboxSchemaReadiness fails closed when producer trigger is missing', async () => {
    const client = {
      query: jest
        .fn()
        .mockResolvedValueOnce({ rows: [{ migration_id: '001_sensor_delivery_state', checksum: 'abc' }] })
        .mockResolvedValueOnce({ rows: [] })
    };

    await expect(
      verifyOutboxSchemaReadiness(client, { expectedManifest: { '001_sensor_delivery_state': 'abc' } })
    ).rejects.toThrow(/OUTBOX_TRIGGER_MISSING/);
  });
});
