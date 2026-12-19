-- 001_sensor_delivery_state.up.sql
-- Owned outbox schema and durable delivery-state table in sensor_data database.

CREATE SCHEMA IF NOT EXISTS water_control_smartfarm;

CREATE TABLE IF NOT EXISTS water_control_smartfarm.outbox_schema_migrations (
  migration_id TEXT PRIMARY KEY,
  checksum TEXT NOT NULL CHECK (checksum ~ '^[0-9a-f]{64}$'),
  applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS water_control_smartfarm.sensor_readings_outbox (
  id SERIAL PRIMARY KEY,
  sensor_id TEXT NOT NULL,
  sensor_type TEXT NOT NULL CHECK (sensor_type IN ('moisture', 'water_level')),
  value DOUBLE PRECISION NOT NULL,
  timestamp TIMESTAMPTZ NOT NULL,
  location_lat DOUBLE PRECISION,
  location_lng DOUBLE PRECISION,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  processed_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_outbox_unprocessed
  ON water_control_smartfarm.sensor_readings_outbox (created_at, id)
  WHERE processed_at IS NULL;

CREATE TABLE IF NOT EXISTS water_control_smartfarm.sensor_event_deliveries (
  outbox_id INTEGER PRIMARY KEY
    REFERENCES water_control_smartfarm.sensor_readings_outbox (id)
    ON DELETE RESTRICT,
  attempt_id UUID NOT NULL,
  status TEXT NOT NULL CHECK (
    status IN (
      'claimed',
      'command_started',
      'completed',
      'ignored',
      'retryable_failed',
      'held'
    )
  ),
  error_code TEXT,
  attempt_count INTEGER NOT NULL DEFAULT 1 CHECK (attempt_count >= 1),
  claimed_by TEXT,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_sensor_event_deliveries_status
  ON water_control_smartfarm.sensor_event_deliveries (status, updated_at);

CREATE OR REPLACE FUNCTION water_control_smartfarm.insert_sensor_reading_to_outbox()
RETURNS TRIGGER AS $$
DECLARE
  normalized_sensor_id TEXT;
  sensor_value DOUBLE PRECISION;
  outbox_row_id INTEGER;
BEGIN
  IF NEW.sensor_id ~ '^\d{4}-\d{4}$' THEN
    normalized_sensor_id := LPAD(SUBSTRING(NEW.sensor_id FROM '^\d{4}-(\d{4})$'), 8, '0');
  ELSE
    normalized_sensor_id := NEW.sensor_id;
  END IF;

  IF TG_ARGV[0] = 'moisture' THEN
    sensor_value := NEW.moisture_surface_pct;
  ELSIF TG_ARGV[0] = 'water_level' THEN
    sensor_value := NEW.level_cm;
  ELSE
    RETURN NEW;
  END IF;

  IF sensor_value IS NULL THEN
    RETURN NEW;
  END IF;

  INSERT INTO water_control_smartfarm.sensor_readings_outbox
    (sensor_id, sensor_type, value, timestamp, location_lat, location_lng)
  VALUES
    (normalized_sensor_id, TG_ARGV[0], sensor_value, NEW.time, NEW.location_lat, NEW.location_lng)
  RETURNING id INTO outbox_row_id;

  PERFORM pg_notify(
    'sensor_evaluation_needed',
    json_build_object(
      'outbox_id', outbox_row_id,
      'sensor_id', normalized_sensor_id,
      'sensor_type', TG_ARGV[0],
      'value', sensor_value,
      'timestamp', NEW.time
    )::text
  );

  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = 'moisture_readings' AND column_name = 'moisture_surface_pct'
  ) THEN
    RAISE EXCEPTION 'Required column public.moisture_readings.moisture_surface_pct is missing';
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = 'water_level_readings' AND column_name = 'level_cm'
  ) THEN
    RAISE EXCEPTION 'Required column public.water_level_readings.level_cm is missing';
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_trigger
    WHERE tgname = 'trigger_outbox_moisture_reading'
      AND tgrelid = 'public.moisture_readings'::regclass
  ) THEN
    CREATE TRIGGER trigger_outbox_moisture_reading
      AFTER INSERT ON public.moisture_readings
      FOR EACH ROW
      EXECUTE FUNCTION water_control_smartfarm.insert_sensor_reading_to_outbox('moisture');
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_trigger
    WHERE tgname = 'trigger_outbox_water_level_reading'
      AND tgrelid = 'public.water_level_readings'::regclass
  ) THEN
    CREATE TRIGGER trigger_outbox_water_level_reading
      AFTER INSERT ON public.water_level_readings
      FOR EACH ROW
      EXECUTE FUNCTION water_control_smartfarm.insert_sensor_reading_to_outbox('water_level');
  END IF;
END;
$$;
