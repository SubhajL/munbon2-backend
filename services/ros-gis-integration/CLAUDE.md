# ros-gis-integration — demand pipeline (ROS/Excel → ros_gis)

**Python 3.11 / FastAPI + Strawberry GraphQL** · Qualified package: `munbon_canal.ros_gis` (`munbon-canal-ros-gis`) · Standalone entry: `src.main:app` · **Extends [../../CLAUDE.md](../../CLAUDE.md)**

## Purpose
Bridges agricultural water demand (ROS / AquaCrop / Excel) with hydraulic delivery: calculates & aggregates per-section demands, syncs ROS→GIS, and submits prioritized weekly demands to the Scheduler. This is the **single operational demand lineage** (ROS/`ros_gis`).

## Commands
```bash
python3.11 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
pip install --no-index --no-build-isolation --no-deps ../../packages/water-planning-core
./start.sh                    # venv uvicorn src.main:app --port 3047
python -m src.main            # dev (reload when environment=development)
pytest                        # unit + integration (DB contract skips without its URL)
```
No Dockerfile, README, or Makefile in this service. Offline PEP 517/660 packaging lives in `pyproject.toml` + `_build/pep517_backend.py` (exposing `munbon_canal.ros_gis`, `munbon_canal.ros_gis.migrations`, and `data/requirement_sources.json`; standalone `requirements.txt` remains pinned to Strawberry `0.211.1`). Monolith hosts instantiate isolated apps via `munbon_canal.ros_gis.create_app(Settings.from_monolith_config(...), http_clients=RosGisHttpClients(...))`, with `enable_dev_ddl=False` hard-forced. Note: migrations `0001`–`0004` do not create legacy `sections`/`demands` tables; routes touching legacy tables require pre-provisioned schema prerequisites.
The runtime manifest owns `networkx==3.2.1`, which
`services/delivery_optimizer.py` imports for graph construction and routing; do not
replace it with a host-level package overlay.

## Structure (`src/`)
`main.py` (REST + scheduled-job lifecycle), `config/settings.py`, `api/graphql_schema.py` + `api/routes/admin.py`, `services/` (`daily_requirement_producer.py`, `daily_requirement_job.py`, `requirement_source_loader.py`, `flow_monitoring_publisher.py`, legacy sync/calculation services), `clients/` (`ros_client.py`, `gis_client.py`, both mock-capable), `db/database_manager.py` (local/source asyncpg + SQLAlchemy async + redis), `db/water_requirement_repository.py` and `db/daily_requirement_run_store.py` (append-only canonical requirement runs), `schemas/`.

## Tests
pytest + pytest-asyncio. `tests/conftest.py` puts the service root on `sys.path` (`src.*` package-relative imports, matching installed `munbon_canal.ros_gis.*`);
suite = `pytest` (settings + the `DatabaseManager.get_connection` interface check
migrated to `test_ros_gis_security.py` after retiring dead `daily_demand_calculator.py`
in `W1-S2c` + the 2.5 dataset-version and requirement-publication
schema/repository locks). The PostgreSQL contract tests under `tests/integration/` skip
unless their gate env vars name a disposable migrated database
(`WATER_REQUIREMENT_TEST_POSTGRES_URL` for the repository contract suite,
`DATASET_VERSION_TEST_POSTGRES_URL` for the immutability/rollback suite).

## Migrations (Wave 2.5)
Tracked DDL pairs in `migrations/` (`<id>.up.sql`/`<id>.down.sql`; tracked normally;
`*dump*.sql` and `*snapshot*.sql` remain ignored). Commands:
`python migrations/migrate.py apply|rollback <id>` and `status` — one transaction per
migration, pair checksum registry in `ros_gis.schema_migrations`, drift refuses on apply
or rollback, and out-of-order rollback refuses while a later migration is still
registered (latest-first only, #155) — fail closed. Ids require unique ASCII
`NNNN_` prefixes; both directions refuse unorderable registry states. The runner loads the service `.env`, parses reserved password
characters into asyncpg keyword arguments, and keeps `status` read-only.
`0001_dataset_version_parent`: dataset_versions parent + effective-dated
section_master_history / gate_mapping_history (gist exclusions reject overlapping
validity; primary-exclusivity scoped per dataset+section+interval) + `*_current` views +
additive current-table hardening. Version tables use separate migration-owned SQLAlchemy
metadata, so development `Base.metadata.create_all` cannot bypass the registry or require
`btree_gist`. Rollback removes owned version objects but deliberately retains additive
legacy-table columns/defaults/geometry widening because ownership-safe reversal is not
possible. Canonical `M(i,j)` validation applies to versioned crosswalk rows; the legacy
table still carries path-like IDs. NOT yet applied to the remote DB (E1 credential
rotation first).

`0002_water_requirement_publication` adds append-only `water_requirement_runs`,
`daily_water_requirements`, and `water_requirement_contributions`. Run lineage uses the
integer/composite dataset-version keys created by `0001`; run and requirement identities
are UUIDs. Publication, correction supersession, failure, horizon/quality/volume checks,
and immutable item rows are enforced both in PostgreSQL and by
`db/water_requirement_repository.py`. Apply `0001` before `0002`; test the pair with
apply, rollback, reapply on disposable PostGIS before shipping.

`0003_daily_requirement_producer` adds append-only, section-level FE crop settings
and a database uniqueness guard for non-failed runs with the same operational day and
input hash. The runtime source manifest in `data/requirement_sources.json` pins the
approved SCADA V5 crosswalk and section-area overlay, the GIS RMC/4L-RMC tail, the
45,204-rai hybrid section master contract, and corrected annual-plan sheet/hash/unit.
The source loader reads `gis.zone` and
`water_planning.zone_planting_dates` from the separately configured `postgres`
database, activates immutable local section/crosswalk datasets, and fails a run when
crop, planting-date, area, mapping, ET0, Kc, or rainfall inputs are incomplete.
V5 authority is currently limited to the section-master overlay: Excel Sheet1
sections 03–34 and GIS sections 35–43. Flow-monitoring hydraulic configuration
remains pinned to V3 because V5 contains text-typed `q_max` cells that the
fail-closed generator rejects; do not describe V5 sill/FSL/calibration as active.

`0004_dataset_version_identity_immutable` makes dataset-version identity and
activated lineage append-only. Apply migrations in numeric order through `0004`;
the disposable PostGIS gate must exercise the complete set.

The BFF planning-depth roster reads `ros_gis.sections_current`, so its
`POSTGRES_URL` must resolve to the same database as this service's local
`POSTGRES_URL`, not the separate `REQUIREMENT_SOURCE_POSTGRES_URL`. Before a
planning-depth rollout, follow
`docs/operations/V5_HYBRID_SECTION_MASTER_ACTIVATION.md`; an inactive or
incomplete section dataset deliberately makes BFF writes unavailable.

Canonical reads are served by `GET /api/v1/water-requirements/daily` and
`GET /api/v1/water-requirements/sections/{section_id}`. Daily reads select the
latest published run whose horizon covers the requested service date; section
reads include immutable published and superseded versions. A published run is
reported as stale after the next 02:00 Bangkok publication boundary. Missing rows return
`dataStatus=no_publication` with an empty requirement list, never a zero demand.
`POST /api/v1/water-requirements/crop-settings/{section_id}` appends an FE/operator
crop configuration after checking planted area against the active D1/D3 section.
`POST /api/v1/water-requirements/runs` invokes the same advisory-locked,
idempotent path used by the scheduled job, but only for the current Bangkok
operational date. A different date returns the exact
`operational_date_mismatch` 409 contract. Published runs may deduplicate;
superseded lineage returns the exact `superseded_lineage` 409 contract and is
never republished. Configuration and programming errors remain 500-class.

## Config / Ports / Env
- Port: settings default 3022 but `.env`/`start.sh` force **3047** (effective). Endpoints: `/graphql`, process-only `/health`, dependency-backed `/ready`, `/metrics`, `/api/v1/*` (sections/zones/sync trigger), `/api/v1/admin/*`.
- `POSTGRES_URL` (`.env` → remote `<EC2_HOST>:5432/munbon_dev`), `REDIS_URL`, `USE_MOCK_SERVER`, `DEMAND_COMBINATION_STRATEGY=aquacrop_priority`, service URLs (`FLOW_MONITORING_URL`, `SCHEDULER_URL`, `ROS_SERVICE_URL`, `GIS_SERVICE_URL`).
- Canonical producer: `DAILY_REQUIREMENT_ENABLED=false`, `DAILY_REQUIREMENT_CRON="0 2 * * *"`, `DAILY_REQUIREMENT_TIMEZONE=Asia/Bangkok`, `DAILY_REQUIREMENT_HORIZON_DAYS=7`, `DAILY_REQUIREMENT_INPUT_MAX_AGE_HOURS=4320`. Enabling it requires `REQUIREMENT_SOURCE_POSTGRES_URL` to point at the database containing `gis.zone` and `water_planning.zone_planting_dates`.
- Lifecycle split (PR 0.3a): `DAILY_REQUIREMENT_ENABLED=true` alone is **manual-only** (job constructed in lifespan, `POST /api/v1/water-requirements/runs` available; no startup calculation, no 02:00 loop). Startup catch-up needs `DAILY_REQUIREMENT_STARTUP_CATCHUP_ENABLED=true`; the recurring loop needs `DAILY_REQUIREMENT_SCHEDULE_ENABLED=true` (both default false; pinned `'false'` in both tracked PM2 surfaces). `GET /api/v1/status` reports the actual `daily_requirement` lifecycle state (flags, cron, timezone, `schedule_running`). A manual run against incomplete authoritative sources returns HTTP 409 `{"detail": {"status": "failed_incomplete_source", "reason": ..., "asOfDate": ...}}` (declared in OpenAPI) instead of an opaque 500. Source selection uses `source_effective_date` for civil-date meaning and an inclusive aware-UTC `input_cutoff_at` bound on every timestamped authoritative source.
- Schemas: `ros_gis` (`aquacrop_results`, `sections`, `plots`, `daily_demands`, `gate_mappings`).

## Integration
ROS Service (REST) → demand calc → `_combine_demands()` (strategy-driven) → upsert `ros_gis.daily_demands` → aggregate by section/gate → submit to **Scheduler** (`POST /api/v1/scheduler/demands`). Syncs ROS→GIS (`POST /api/v1/ros-demands/bulk`). Consumes **flow-monitoring** for gate/level state.

## Gotchas / Watch-outs
- `IntegrationClient.base_urls` includes `flow_monitoring`, `scheduler`, `gis`, `ros`, and `weather` (unified in `water_planning_core.services.integration_client` during `W1-S2c`).
- **AquaCrop demand is effectively empty**: `ros_gis.aquacrop_results` is **READ but written by nothing in-repo** (only the mock-server embeds a randomized dict in an HTTP response). With default `aquacrop_priority`, the strategy **silently falls back to ROS** (remediation F-06). Log the source.
- Mock/real split by `USE_MOCK_SERVER`: in mock mode the ROS clients return hardcoded data and the periodic sync loop does **not** start.
- Many hardcoded "real-path" constants: `et_mm_day=5.5`, `water_need_mm=6.6`, `percolation_mm=14`, `moistureDeficitPercent=20`, area factor `×1.6`, hardcoded Kc/zone maps, `Authorization: Bearer mock-token`, synthetic delivery paths. Treat outputs as provisional.
- **Fail-closed rule (Wave 2.6b / `W1-S2c` `B-14`)**: Dead `services/ros-gis-integration/src/services/daily_demand_calculator.py` and `tests/unit/test_daily_demand_fail_closed.py` were retired in `W1-S2c`; the `DatabaseManager.get_connection` interface check now lives in `tests/unit/test_ros_gis_security.py`. (BFF retains its active `daily_demand_calculator.py` and `test_daily_demand_fail_closed.py`.) Client `except` paths still degrade to empty (`[]`/`None`) — silent-empty debt for the 2.6 producer PR.
- Port collision: `ROS_SERVICE_URL` default `:3047` equals this service's own effective port.
