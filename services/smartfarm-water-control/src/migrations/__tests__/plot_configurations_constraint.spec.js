const { describe, it, expect } = require('@jest/globals');
const { Pool } = require('pg');
const {
  resolveDisposableSmartfarmDbConfigs,
  verifyDisposableDbIdentity
} = require('../../config/disposableDbGuard');

describe('plot_configurations crop_type allows garden (disposable DB)', () => {
  it('verifies crop_type constraint on disposable config DB', async () => {
    const { configDb } = resolveDisposableSmartfarmDbConfigs(process.env);
    const pool = new Pool(configDb.poolConfig);
    try {
      const client = await pool.connect();
      try {
        await verifyDisposableDbIdentity(client, configDb.database);
      } finally {
        client.release();
      }
      const res = await pool.query(
        'SELECT pg_get_constraintdef(oid) AS def FROM pg_constraint WHERE conrelid = \'water_control_smartfarm.plot_configurations\'::regclass AND contype = \'c\''
      );
      expect(res.rows.some((r) => String(r.def).toLowerCase().includes('garden'))).toBe(true);
    } finally {
      await pool.end();
    }
  });
});
