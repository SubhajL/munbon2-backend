-- Lab-only disposable fixture schema for smartfarm-water-control sensor DB tests.
-- NEVER apply this fixture to any shared, operator, or production database.
--
-- Satisfies both:
--   - services/smartfarm-water-control/migrations/outbox/001_sensor_delivery_state.up.sql
--     (requires public.moisture_readings.moisture_surface_pct and public.water_level_readings.level_cm)
--   - services/smartfarm-water-control/src/services/__tests__/outbox.integration.spec.js
--     (inserts public.moisture_readings.moisture_deep_pct, eliminating test-ordering race
--      with timescaleRepository.outbox.spec.js)

CREATE TABLE IF NOT EXISTS public.moisture_readings (
  time TIMESTAMPTZ NOT NULL,
  sensor_id TEXT NOT NULL,
  moisture_surface_pct DOUBLE PRECISION,
  moisture_deep_pct DOUBLE PRECISION,
  location_lat DOUBLE PRECISION,
  location_lng DOUBLE PRECISION
);

CREATE TABLE IF NOT EXISTS public.water_level_readings (
  time TIMESTAMPTZ NOT NULL,
  sensor_id TEXT NOT NULL,
  level_cm DOUBLE PRECISION,
  location_lat DOUBLE PRECISION,
  location_lng DOUBLE PRECISION
);
