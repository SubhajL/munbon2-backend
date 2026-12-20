-- Lab-only disposable T-SQL fixture schema for smartfarm-water-control SQL Server command lab.
-- NEVER apply this fixture to any shared, operator, or production SCADA database.
--
-- Satisfies:
--   - services/smartfarm-water-control/src/services/__tests__/valveCommand.lab.spec.js
--   - services/smartfarm-water-control/src/services/valveCommandService.js
--     (INSERT INTO <tableName> (valve_name, valve_level, startdatetime) VALUES (...))

IF OBJECT_ID('dbo.tb_valve_command_lab', 'U') IS NULL
BEGIN
  CREATE TABLE dbo.tb_valve_command_lab (
    id INT IDENTITY(1, 1) PRIMARY KEY,
    valve_name VARCHAR(50) NOT NULL,
    valve_level INT NOT NULL,
    startdatetime VARCHAR(50) NOT NULL,
    created_at DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME()
  );
END;
