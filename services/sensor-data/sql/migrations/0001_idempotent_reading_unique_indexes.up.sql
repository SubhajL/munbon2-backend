BEGIN;

DO $$
DECLARE
  dup_count bigint;
BEGIN
  SELECT COUNT(*) INTO dup_count
  FROM (
    SELECT sensor_id, time FROM sensor_readings GROUP BY sensor_id, time HAVING COUNT(*) > 1
  ) d;
  IF dup_count > 0 THEN
    RAISE EXCEPTION 'Cannot create uq_sensor_readings_sensor_time: % duplicate (sensor_id, time) groups exist in sensor_readings', dup_count;
  END IF;

  SELECT COUNT(*) INTO dup_count
  FROM (
    SELECT sensor_id, time FROM water_level_readings GROUP BY sensor_id, time HAVING COUNT(*) > 1
  ) d;
  IF dup_count > 0 THEN
    RAISE EXCEPTION 'Cannot create uq_water_level_readings_sensor_time: % duplicate (sensor_id, time) groups exist in water_level_readings', dup_count;
  END IF;

  SELECT COUNT(*) INTO dup_count
  FROM (
    SELECT sensor_id, time FROM moisture_readings GROUP BY sensor_id, time HAVING COUNT(*) > 1
  ) d;
  IF dup_count > 0 THEN
    RAISE EXCEPTION 'Cannot create uq_moisture_readings_sensor_time: % duplicate (sensor_id, time) groups exist in moisture_readings', dup_count;
  END IF;

  SELECT COUNT(*) INTO dup_count
  FROM (
    SELECT sensor_id, time FROM sensor_location_history GROUP BY sensor_id, time HAVING COUNT(*) > 1
  ) d;
  IF dup_count > 0 THEN
    RAISE EXCEPTION 'Cannot create uq_sensor_location_history_sensor_time: % duplicate (sensor_id, time) groups exist in sensor_location_history', dup_count;
  END IF;
END
$$;

CREATE UNIQUE INDEX IF NOT EXISTS uq_sensor_readings_sensor_time
  ON sensor_readings (sensor_id, time);

CREATE UNIQUE INDEX IF NOT EXISTS uq_water_level_readings_sensor_time
  ON water_level_readings (sensor_id, time);

CREATE UNIQUE INDEX IF NOT EXISTS uq_moisture_readings_sensor_time
  ON moisture_readings (sensor_id, time);

CREATE UNIQUE INDEX IF NOT EXISTS uq_sensor_location_history_sensor_time
  ON sensor_location_history (sensor_id, time);

COMMIT;
