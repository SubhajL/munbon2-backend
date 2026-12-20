-- Lab-only disposable fixture schema for smartfarm-water-control config DB tests.
-- NEVER apply this fixture to any shared, operator, or production database.
--
-- Satisfies:
--   - services/smartfarm-water-control/src/repository/__tests__/baseline-demand.spec.js
--   - services/smartfarm-water-control/src/migrations/__tests__/plot_configurations_constraint.spec.js

CREATE SCHEMA IF NOT EXISTS ros_gis_smartfarm;
CREATE SCHEMA IF NOT EXISTS water_control_smartfarm;

CREATE TABLE IF NOT EXISTS ros_gis_smartfarm.crop_seasons (
  id SERIAL PRIMARY KEY,
  plot_id VARCHAR(100) NOT NULL,
  crop_type VARCHAR(200) NOT NULL,
  planting_date DATE NOT NULL,
  expected_harvest_date DATE NOT NULL,
  season_name VARCHAR(200),
  active BOOLEAN NOT NULL DEFAULT TRUE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Single-active-season semantics: baseline-demand.spec.js inserts two consecutive
-- active=true rows for the same plot_id without ON CONFLICT and expects the second
-- insert to deactivate the first row.
CREATE OR REPLACE FUNCTION ros_gis_smartfarm.enforce_single_active_crop_season()
RETURNS TRIGGER AS $$
BEGIN
  IF NEW.active IS TRUE THEN
    UPDATE ros_gis_smartfarm.crop_seasons
    SET active = FALSE, updated_at = NOW()
    WHERE plot_id = NEW.plot_id
      AND active IS TRUE
      AND id IS DISTINCT FROM NEW.id;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_single_active_crop_season ON ros_gis_smartfarm.crop_seasons;
CREATE TRIGGER trg_single_active_crop_season
  BEFORE INSERT OR UPDATE ON ros_gis_smartfarm.crop_seasons
  FOR EACH ROW
  EXECUTE FUNCTION ros_gis_smartfarm.enforce_single_active_crop_season();

CREATE UNIQUE INDEX IF NOT EXISTS uq_crop_seasons_one_active_per_plot
  ON ros_gis_smartfarm.crop_seasons (plot_id)
  WHERE active IS TRUE;

CREATE TABLE IF NOT EXISTS ros_gis_smartfarm.daily_water_demands_baseline (
  id SERIAL PRIMARY KEY,
  season_id INTEGER NOT NULL
    REFERENCES ros_gis_smartfarm.crop_seasons (id)
    ON DELETE CASCADE,
  date DATE NOT NULL,
  crop_week INTEGER NOT NULL,
  growth_stage VARCHAR(50) NOT NULL,
  crop_type VARCHAR(200) NOT NULL,
  area_rai NUMERIC(10, 2) NOT NULL,
  et0_mm NUMERIC(10, 2) NOT NULL,
  kc_value NUMERIC(10, 2) NOT NULL,
  percolation_mm NUMERIC(10, 2) NOT NULL,
  gross_demand_mm NUMERIC(10, 2) NOT NULL,
  gross_demand_m3 NUMERIC(10, 2) NOT NULL,
  effective_rainfall_mm NUMERIC(10, 2) NOT NULL,
  effective_rainfall_m3 NUMERIC(10, 2) NOT NULL,
  net_demand_m3 NUMERIC(10, 2) NOT NULL,
  calculation_method VARCHAR(50) NOT NULL,
  notes TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT uq_daily_water_demands_baseline_season_date UNIQUE (season_id, date)
);

CREATE TABLE IF NOT EXISTS water_control_smartfarm.plot_configurations (
  plot_id VARCHAR(100) PRIMARY KEY,
  crop_type VARCHAR(200) NOT NULL,
  control_mode VARCHAR(50) NOT NULL DEFAULT 'MOISTURE',
  planting_date DATE,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_by VARCHAR(100),
  -- Matches production relaxation (MIGRATION_RESULTS.md allows arbitrary multi-crop
  -- Thai names) while keeping 'garden' explicitly present for plot_configurations_constraint.spec.js.
  CONSTRAINT chk_plot_configurations_crop_type
    CHECK (crop_type IN ('rice', 'corn', 'durian', 'banana', 'stevia', 'garden', 'vacant') OR LENGTH(TRIM(crop_type)) > 0)
);
