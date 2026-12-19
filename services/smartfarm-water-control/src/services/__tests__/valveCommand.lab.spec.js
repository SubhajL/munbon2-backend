const { describe, test, expect } = require('@jest/globals');
const sql = require('mssql');
const { ValveCommandService } = require('../valveCommandService');
const {
  resolveDisposableSqlServerConfig,
  verifyDisposableSqlServerIdentity
} = require('../../config/disposableDbGuard');

describe('ValveCommandService SQLServer command lab (S2.6)', () => {
  test('inserts into explicitly approved disposable loopback SQLServer test table', async () => {
    const lab = resolveDisposableSqlServerConfig(process.env);
    const pool = await sql.connect(lab.mssqlConfig);
    try {
      await verifyDisposableSqlServerIdentity(pool, lab.database);
      const svc = new ValveCommandService({
        mssqlPool: pool,
        timescaleRepository: { updateValveStatus: jest.fn().mockResolvedValue(undefined) },
        valveMapping: new Map([['LAB-P1', 'SV-U1']]),
        tableName: lab.tableName,
        timezone: 'Asia/Bangkok',
        allowValveCommands: true
      });
      const result = await svc.sendValveCommand('LAB-P1', 1, new Date(), 'lab verification');
      expect(result.success).toBe(true);
    } finally {
      await pool.close();
    }
  });
});
