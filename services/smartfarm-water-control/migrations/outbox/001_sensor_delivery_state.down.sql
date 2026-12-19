-- 001_sensor_delivery_state.down.sql
-- Refuses to drop delivery-state evidence once any row exists.
-- Preserves water_control_smartfarm.sensor_readings_outbox and historical events.

DO $$
DECLARE
  delivery_count BIGINT;
BEGIN
  IF to_regclass('water_control_smartfarm.sensor_event_deliveries') IS NOT NULL THEN
    SELECT COUNT(*) INTO delivery_count FROM water_control_smartfarm.sensor_event_deliveries;
    IF delivery_count > 0 THEN
      RAISE EXCEPTION 'Cannot revert 001_sensor_delivery_state: % delivery-state rows exist; use a forward migration', delivery_count;
    END IF;
  END IF;

  IF to_regclass('public.moisture_readings') IS NOT NULL THEN
    DROP TRIGGER IF EXISTS trigger_outbox_moisture_reading ON public.moisture_readings;
  END IF;

  IF to_regclass('public.water_level_readings') IS NOT NULL THEN
    DROP TRIGGER IF EXISTS trigger_outbox_water_level_reading ON public.water_level_readings;
  END IF;

  DROP TABLE IF EXISTS water_control_smartfarm.sensor_event_deliveries;
  DROP FUNCTION IF EXISTS water_control_smartfarm.insert_sensor_reading_to_outbox();
END;
$$;
