BEGIN;

DROP INDEX IF EXISTS uq_sensor_location_history_sensor_time;
DROP INDEX IF EXISTS uq_moisture_readings_sensor_time;
DROP INDEX IF EXISTS uq_water_level_readings_sensor_time;
DROP INDEX IF EXISTS uq_sensor_readings_sensor_time;

COMMIT;
