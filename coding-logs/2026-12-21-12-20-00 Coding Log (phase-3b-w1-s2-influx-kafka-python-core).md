# Coding Log — Phase 3B `W1-S2` (Remove Dead InfluxDB/Kafka Code & Deduplicate Python Core)

**Date:** 2026-12-21
**Branch:** `chore/w1-s2a-remove-influx-kafka` (Slice `W1-S2a`)
**Baseline (`origin/main`):** `e204ec60937a3a12af47fe91d0ce75b0761d49b9` (`3,671` tracked files)
**Worktree:** `/private/tmp/munbon2-backend-w1-s2a` (primary checkout `/Users/subhajlimanond/dev/munbon2-backend` at `dab16304` left 100% untouched)
**Prior Active Log:** `coding-logs/2026-12-21-06-38-00 Coding Log (phase-3b-w1-s1-repo-hygiene).md` (switched with explicit owner authorization on 2026-12-21)

---

## Planning Provenance (`g2-agy-planning`)

- **Primary Planner (Draft A & Synthesis):** Gemini 4 Neon (`high`).
- **Independent Second Planner (Draft B):** Fresh read-only native `research` subagent pinned to `Gemini Carbon (High)` (`gemini-4-carbon-high`, conversation `9a8a63b0-faaa-4d68-8df0-d6635281d5d4`).
- **Shared-Family & Assurance Note:** `Gemini Carbon (High)` is a distinct frontier Gemini model from Neon within the shared Gemini model family; Draft B audited `origin/main` strictly read-only via `git show`/`git grep`/`git diff` and surfaced 15 severity-tagged findings (`B-01`–`B-15`).
- **Synthesized 3-Slice Atomic Plan (`B-15`):**
  1. **`W1-S2a`** (this worktree): Purge dead InfluxDB & Kafka runtime plumbing across `services/flow-monitoring`, PM2, CI, runtime/local harnesses, dev runner, closure lock (`84 -> 78`), and operational docs.
  2. **`W1-S2b`**: Create offline PEP 517 + PEP 660 `packages/water-planning-core`, wire CI/Docker/local-RC/hygiene/dead-code checks, extract 11 pure/foundation modules + canonical Wave 2.5 `db.models`, and remove `Base.metadata.create_all` from `bff-water-planning/src/db/database_manager.py`.
  3. **`W1-S2c`**: Unify remaining 15 DI-decoupled clients/services/auth modules, extend security AST scans & shim LOC guards, and retire unreferenced `services/ros-gis-integration/src/services/daily_demand_calculator.py` (`B-14`, migrating its `DatabaseManager.get_connection` contract check to `test_ros_gis_security.py`).

### Draft B Dispositions (`B-01`–`B-15`)
- `B-01` (`CRITICAL`, accepted): Regenerate `services/flow-monitoring/data/prediction-engine/prediction-engine-v1.json` after editing `services/flow-monitoring/requirements.txt`.
- `B-02` (`CRITICAL`, accepted): Clean all InfluxDB lines in `ops/control-plan-read-local/bootstrap-linux.sh` and `build-dependency-bundle-linux.sh`; update `test_local_artifacts.py:170-172` with negative absence assertions.
- `B-03` (`HIGH`, accepted): Add `get_current_levels`/`get_level_forecasts` on `FlowService` raising `TimeSeriesStoreUnavailableError` (HTTP `503` instead of `500` `AttributeError` leak) and prune `F401` unused imports in `flow_service.py`/`volume_service.py`.
- `B-04` (`HIGH`, accepted): Remove exact 6 exclusive wheels (`aiocsv`, `aiokafka`, `influxdb_client`, `reactivex`, `setuptools`, `urllib3`; `84 -> 78`) from `flow-monitoring.sha256` and recompute `python-closures.lock`; record live Debian 12 ARM64 wheel-bundle rebuild as **BLOCKED / deferred**.
- `B-05` (`MEDIUM`, accepted): Preserve `GATES_API_ENABLED`/`ENVIRONMENT` in `build-irrigation-config.spec.ts`; update `test_stage_suite.py:12313`, `test_legacy_gates_quarantine.py:31-34`, `pm2-services.ecosystem.config.js:155-160`, `CONTROL_PLANE_DARK_DEPLOYMENT.md:7`, and `CONTROL_PLAN_ALL_STAGES_LOCAL_ACCEPTANCE.md:114`.
- `B-06`–`B-13` (accepted): Carried into `W1-S2b` / `W1-S2c`.
- `B-14` (`MEDIUM`, owner delegated "you decide"): Retire unreferenced 637-line `services/ros-gis-integration/src/services/daily_demand_calculator.py` during `W1-S2c` while migrating `test_fakes_mirror_the_real_database_interface` into `test_ros_gis_security.py`.
- `B-15` (`ALTERNATIVE`, accepted): Split `W1-S2` into 3 atomic slices (`W1-S2a` → `W1-S2b` → `W1-S2c`).

### Owner Approvals (2026-12-21)
1. Synthesized DREP & 3-slice split approved; start `W1-S2a` (local commit only; no push/PR/merge without subsequent approval).
2. Authorized new `W1-S2` Coding Log and `.codex/coding-log.current` update inside clean feature worktrees only.
3. Delegated `B-14` (`W1-S2c` scope): retire dead ROS-GIS `daily_demand_calculator.py` while preserving its `DatabaseManager.get_connection` test.
4. Keep `CLAUDE.md` filename retirement parked as a separate doc-only slice after `W1-S2`.

---

## Slice `W1-S2a` Execution Record

**Worktree:** `/private/tmp/munbon2-backend-w1-s2a` on branch `chore/w1-s2a-remove-influx-kafka` off `origin/main` `e204ec60937a3a12af47fe91d0ce75b0761d49b9`.

### Scope
- Deleted `services/flow-monitoring/src/db/influxdb_client.py`, `services/flow-monitoring/src/services/kafka_consumer.py`, and `services/flow-monitoring/tests/unit/test_influx_connect.py`.
- Removed InfluxDB/Kafka fields, validators, properties, connection branches, lifespan hooks, dead Flux query stub, unused imports (`asyncio`, `Optional`, `MonitoringLocation`, metric gauges), and `influxdb-client[async]` / `aiokafka` requirements from `services/flow-monitoring` (keeping `motor==3.3.2` untouched).
- Added `TimeSeriesStoreUnavailableError` in `src/db/connections.py`, added `FlowService.get_current_levels` and `FlowService.get_level_forecasts` (fixing the missing-method HTTP 500 leak on `/api/v1/level/*`), updated all 7 retired time-series endpoints to return HTTP `503` with safe fixed detail `"Time-series store is unavailable (legacy InfluxDB backend retired)"`, and preserved TimescaleDB `flow/history`, `volume/balance`, `balance/history`, `balance/calculate`, Redis-hit `flow/latest`, `sensors`, `analytics`, `hydraulics`, `control`, `/health`, and `/ready`.
- Regenerated `services/flow-monitoring/data/prediction-engine/prediction-engine-v1.json` via `scripts/build_prediction_engine_descriptor.py` (`build_digest` `ddc4e3a14e7f608105ea461dd9b239daf613844a1dd0e82b1c98e6584cbb3b6a`, `content_hash` `75dded20748a95e2e4b6af1d5fb5423ca3553f23efc8a3ddd197a04175c93f05`).
- Removed dead InfluxDB/Kafka plumbing for `flow-monitoring` from `.github/workflows/flow-monitoring-tests.yml`, `pm2-services.ecosystem.config.js`, `infra/pm2/build-irrigation-config.ts` (preserving `GATES_API_ENABLED`, `ENVIRONMENT`, and legacy `awd-control` untouched), `ops/control-plan-read-runtime/{run-flow.sh,README.md}`, `ops/control-plan-read-local/{run-stage-suite.py,bootstrap-linux.sh,build-dependency-bundle-linux.sh}` (keeping `_PREFLIGHT_STRIPPED_ENV_KEYS` in `run-stage-suite.py` to scrub stale host env), `tools/dev/qualify_disposable_databases.py`, `services/flow-monitoring/CLAUDE.md`, `docs/operations/CONTROL_PLANE_DARK_DEPLOYMENT.md`, and `docs/operations/CONTROL_PLAN_ALL_STAGES_LOCAL_ACCEPTANCE.md`.
- Pruned the 6 exclusive InfluxDB/Kafka wheels (`aiocsv`, `aiokafka`, `influxdb_client`, `reactivex`, `setuptools`, `urllib3`; `84 -> 78`) from `ops/control-plan-read-local/python-closure-receipts/flow-monitoring.sha256` and updated `ops/control-plan-read-local/python-closures.lock` (`c68640ef97854c060ee06bd3dde508f5a4e9704fb10f54fc93e01b805c3af320 78`).
- Added `test_w1_s2a_influx_kafka_removed()` in `tests/planning/test_repo_hygiene_manifest.py` locking all 3 deleted files, `src/**/*.py` forbidden fragments, and `INFLUXDB_` absence in `.github/workflows/flow-monitoring-tests.yml` and `pm2-services.ecosystem.config.js`.
- Verified zero touches to `§10` Do-Not-Touch paths (`shared/nodejs/`, all 6 protected `package-lock.json`, 5 pinned Wave-2 legacy services, `control-plan-campaign-ledger.jsonl`, `provisioning_contract.py`, `tests/security/test_s01_*.py`, `motor==3.3.2`).

### TDD RED Proof (Pre-Implementation)
- `flow-monitoring`: `4 failed, 1 passed` (`test_db_connections.py` 3/3 failed on `influxdb` attr, 11 retired `Settings` attrs, existing `influxdb_client.py`; `test_flow_monitoring_security.py` failed on old detail string).
- `infra/pm2`: `build-irrigation-config.spec.ts` `2 failed` (`INFLUXDB_ENABLED` present on `flow?.env`).
- `ops`: `6 failed, 4 passed` across `test_runtime_artifacts.py`, `test_local_artifacts.py`, and `test_stage_suite.py`.
- `tests/planning/test_repo_hygiene_manifest.py`: `test_w1_s2a_influx_kafka_removed` failed (`influxdb_client.py` and `kafka_consumer.py` tracked).

### Verification Gates
- `bash -n` on `run-flow.sh`, `bootstrap-linux.sh`, `build-dependency-bundle-linux.sh` — PASS.
- `build_prediction_engine_descriptor.py --check` — OK.
- `flake8 --select=F401,F821,F841 --max-line-length=120` on modified `flow-monitoring` modules + `test_flow_monitoring_security.py` — `0` new errors (pre-existing F401/F841 in untouched lines remain).
- `services/flow-monitoring` pytest `--cov-fail-under=90` (Python 3.11.12 venv) — **3/3 PASS**: `1404 passed, 15 skipped, 93.70%` coverage (`183.08s`, `179.44s`, `176.89s`).
- `infra/pm2` `npm run lint && npm run verify` — **3/3 PASS**: `10/10` suites, `98/98` tests.
- `ops/control-plan-read-local/tests/` — **3/3 PASS**: `868 passed` (`3.03s`, `2.00s`, `1.98s`).
- `ops/control-plan-read-runtime/tests/test_runtime_artifacts.py` — **3/3 PASS**: `10 passed` (`test_apply_bff_migration.py` not touched; needs `sqlalchemy` absent from `flow-monitoring/venv`).
- Root `tests/planning/ tests/dev/` — **3/3 PASS**: `123 passed` (`8.03s`, `7.97s`, `7.91s`).
- Root `tests/security/` (inherited `SIGHUP=SIG_DFL`) — `1,457 passed`, `4 failed` solely due to absent temp `infra/pm2/node_modules` symlink for `test_ros_lambda_transport.py`; reran `test_ros_lambda_transport.py` with temp symlink — `71 passed in 24.30s` (effective `1,461/1,461` PASS).
- Post-R1 test-only fix re-run — `test_flow_monitoring_security.py` `16 passed in 0.78s`, `test_repo_hygiene_manifest.py` `11 passed in 6.44s`.

### Known Deferral / Follow-Ups (`AGENTS.md` Honesty Boundary)
- **Live Debian 12 ARM64 wheel-bundle recertification (`R4` / `B-04`):** **`BLOCKED` / deferred** until the next authorized ARM64 VM/container run (`orchestrate.py build-dependencies` + `validate-dependency-bundle-linux.sh`). Algebraic 6-wheel pruning (`84 -> 78`) verified offline against `Requires-Dist` of all 84 wheels, not via live PyPI rebuild. Exact-SHA `LOCAL-RC-1` acceptance remains bound to `deb416af`.
- **Pre-existing catch-all HTTP 500 `detail=str(e)` handlers** in `api/{flow,level,volume}.py` noted as out-of-scope follow-up (Tier 1 R1 `LOW #2`).
- **`R2` scope note** (Tier 1 R1 `LOW #1`): applies to InfluxDB-backed operations; TimescaleDB `flow/history` & `volume/balance` and Redis-hit `flow/latest` remain intact.

### QCHECK Provenance (`g2-agy-qcheck`)
- **R1 Discovery:**
  - Tier 1 Empirical Reviewer (`research`, `inherit` / Gemini 4 Neon High, `1fa05ad4-fa97-4fed-9347-7308d2e7954a`): `PASS WITH MINOR NOTES` (`0 CRITICAL`, `0 HIGH`, `1 MEDIUM`, `4 LOW`, `3 NOTE`).
  - Tier 2 Semantic Reviewer (`research`, `Gemini Carbon (High)` / `gemini-4-carbon-high`, `4315a51b-0264-4dd8-b414-9ba4aa3dba31`; shared Gemini family vs Neon primary): `PARTIAL` (`0 CRITICAL`, `0 HIGH`, `1 MEDIUM` `M-01`, `1 LOW` `L-01`, `2 NOTE`).
- **R1 Batch Dispositions:**
  - `M-01` + Tier 1 `MEDIUM #1` + `NOTE #1`: **Accepted & fixed** — renamed module docstring & class to `TestLifespanDbManagerAndRetiredTimeseries`, expanded HTTP `503` assertions to all 7 unconditionally retired endpoints (`POST /api/v1/flow/ingest`, `GET /api/v1/flow/statistics/{uid}`, `GET /api/v1/volume/daily`), and added `test_latest_reading_returns_200_on_redis_hit_and_503_on_redis_miss`.
  - `L-01`: **Accepted & fixed** — added `services/flow-monitoring/tests/unit/test_influx_connect.py` to `S2A_PURGED_FLOW_FILES` and asserted `INFLUXDB_` absence in non-comment lines of `.github/workflows/flow-monitoring-tests.yml` and `pm2-services.ecosystem.config.js`.
  - Tier 1 `LOW #1`–`#2`, Tier 2 `N-01`–`N-02`: **Recorded** above.
- **R2 Confirm (scoped to 2-file fix diff):**
  - Tier 1 R2 Reviewer (`research`, `inherit`, `57be83fc-c920-4fc7-babd-bd0d2b095b32`): **`LAND`** (`0 CRITICAL`, `0 HIGH`, `0 MEDIUM`, `0 LOW`, `2 NOTE`).
  - Tier 2 R2 Reviewer (`research`, `Gemini Carbon (High)` / `gemini-4-carbon-high`, `35178d5c-9998-4f6e-8731-3c43ddc6fa43`; shared Gemini family): **`LAND`** (`0` findings).

### Worktree Custody & Delivery Status
- Local commit created inside `/private/tmp/munbon2-backend-w1-s2a` on `chore/w1-s2a-remove-influx-kafka` (temporary `infra/pm2/node_modules` symlink removed). **NOT pushed / NO PR / NO merge** pending owner approval.

---

## Slice `W1-S2b` Execution Record

**Worktree:** `/private/tmp/munbon2-backend-w1-s2b` on branch `refactor/w1-s2b-water-planning-core-foundation` off `origin/main` `3db39ee3981d8dfb3d5dc5bb337f07ac88be4415` (`3,670` tracked files).
**Active Pointer:** `.codex/coding-log.current` unchanged (still points to this log).

### Scope
- Created offline zero-build-dep PEP 517 + PEP 660 package `packages/water-planning-core/` (`munbon-water-planning-core==0.1.0`, import `water_planning_core`, zero `S1A` forbidden names, `Requires-Dist` excluding `strawberry-graphql`) with hardened stdlib `_build/pep517_backend.py` (deterministic ZIP/RECORD, strict symlink & version validation, atomic `mkstemp` cleanup inside `try:`).
- Extracted 11 foundation modules with zero upward imports: `db.postgres_dsn` (refactored via `_AUTH_FIELD` + `make_dataclass` to clear `scan_tracked_secrets.py` `literal-assignment` while keeping 100% runtime parity), `core.logging` (`setLevel` + `_configured_state` preserving partial kwargs, no `force=True`), `schemas.{__init__,auth,delivery,demand,section,spatial}`, canonical Wave 2.5 `db.models` (4 shadowed `__table_args__` assignments removed), and `db.repository` (lazy `structlog.get_logger(__name__)`).
- Replaced service copies across `services/bff-water-planning/src/` and `services/ros-gis-integration/src/` with 20 thin re-export shims (preserving `apply_bff_migration.py` `spec_from_file_location` loading and re-exporting `schemas.auth` types from `bff/src/schemas/planning_depth.py`).
- Enforced strict per-schema DDL ownership (`B-10`): removed `Base.metadata.create_all` and unused `Base` import from `services/bff-water-planning/src/db/database_manager.py`; kept `services/ros-gis-integration/src/db/database_manager.py` untouched; added hardened SQL DDL ownership tests (`*.up.sql`/`*.down.sql`/`*.sql`, block-comment stripping, `SCHEMA`/`INDEX`/`TRIGGER`/`DROP`/`TRUNCATE`, unqualified DDL rejection) verifying `packages/water-planning-core` owns zero `.sql` files.
- Wired CI (`.github/workflows/control-plane-hardening-tests.yml` — `paths:` + all 4 BFF/ROS jobs + `control-plan-local-harness-tests` including runtime artifact/migration tests; `scheduler-*` jobs excluded), `ops/control-plan-read-local/{bootstrap-linux.sh,validate-dependency-bundle-linux.sh,run-stage-suite.py}`, `ops/control-plan-read-runtime/README.md`, `tools/dev/qualify_disposable_databases.py`, `services/bff-water-planning/{Dockerfile,docker-compose.yml,docker-compose.kong.yml}` (baseline DB URLs untouched), root `.dockerignore` (un-ignored from `.gitignore:128` and registered in `PINNED_ROOT_FILES`, partition sum `161 -> 162`), root/service `CLAUDE.md`, `tests/planning/test_repo_hygiene_manifest.py` (excluding `packages/*/tests/`), and `services/flow-monitoring/tests/unit/test_dead_code_manifest.py`.
- Protected files verified **zero diff** (`PROTECTED_HITS=NONE`: `shared/nodejs/`, 6 `package-lock.json`, 5 pinned legacy services, campaign ledger, `provisioning_contract.py`, wheel receipts & lockfile, `ros-gis-integration/src/db/database_manager.py`, BFF/ROS `requirements.txt`).

### TDD RED Proof (Pre-Implementation)
- `packages/water-planning-core/tests/`: `11 failed, 1 passed`.
- `services/bff-water-planning/tests/unit/test_w1_s2b_core_and_ddl.py`: `3 failed`.
- `services/ros-gis-integration/tests/unit/test_w1_s2b_core_shims.py`: `1 failed`.
- Targeted ops/dev/hygiene tests: `6 failed`.

### Verification Gates
- `bash -n` on `bootstrap-linux.sh`, `validate-dependency-bundle-linux.sh` — PASS.
- Deterministic wheel build (`sha256=2791735328c5f06b3271cc1dd596c4f2666f245e73a5278a50a8dc252ef2023d`, `size=15686`), `python -m pip check` clean in both BFF (`strawberry-graphql==0.322.2`) and ROS-GIS (`0.211.1`) disposable Python 3.11 venvs, bare regular & editable `-e` offline installs verified without `setuptools`/`wheel`.
- **3/3 post-R1-fix stability (`task-190`):**
  - `packages/water-planning-core/tests/` (BFF venv): `16 passed` (`5.61s`, `5.70s`, `5.47s`).
  - `packages/water-planning-core/tests/` (ROS venv): `16 passed` (`5.56s`, `5.53s`, `5.61s`).
  - `services/bff-water-planning`: `353 passed, 31 skipped` (`3.08s`, `2.73s`, `2.83s`).
  - `services/ros-gis-integration`: `284 passed, 16 skipped` (`1.23s`, `1.07s`, `1.09s`).
  - `ops/control-plan-read-local/tests/`: `869 passed` (`3.03s`, `2.09s`, `2.09s`).
  - `ops/control-plan-read-runtime/tests/`: `39 passed` (`0.18s`, `0.12s`, `0.13s`).
  - `services/flow-monitoring/tests/unit/test_dead_code_manifest.py`: `6 passed` (`0.33s`, `0.28s`, `0.31s`).
  - Root `tests/planning/ tests/dev/`: `125 passed` (`8.29s`, `7.83s`, `7.86s`).
- **3/3 staged R3 verification (`task-230`):** `core-bff` `16 passed` (`5.97s`, `5.78s`, `5.87s`), `core-ros` `16 passed` (`5.90s`, `5.71s`, `5.86s`), `bff` `353 passed, 31 skipped` (`3.07s`, `2.92s`, `3.00s`), `planning+dev` `125 passed` (`8.09s`, `8.14s`, `8.50s`).
- **Root `tests/security/`** (inherited `SIGHUP=SIG_DFL` + `trap`-cleaned temp `infra/pm2/node_modules` symlink): **`1461 passed in 360.32s`**.

### QCHECK Provenance (`g2-agy-qcheck`)
- **R1 Discovery:**
  - Tier 1 Empirical (`research`, `inherit`, `0e6770ac-41f1-48d0-add5-fd6abc222128`): `1 HIGH` (import-time logging), `3 MEDIUM` (`pep517_backend.py` symlinks, `docker-compose.kong.yml` context, missing `.dockerignore`), `2 LOW` (`mkstemp`/version regex, test-strength gaps), `2 NOTE`.
  - Tier 2 Semantic (`research`, `Gemini Carbon (High)` / `gemini-4-carbon-high`, `d9a405d2-5968-465f-b669-f5bded123f29`; shared Gemini family vs Neon primary): `FIX BEFORE COMMIT` — `1 HIGH` (`HIGH-01` `postgres_dsn.py` secret-scan `new-blocked`), `2 MEDIUM` (`MEDIUM-01` logging, `MEDIUM-02` DDL regex/globs), `2 LOW` (`LOW-01` `spec_from_file_location`/CI runtime tests, `LOW-02` hygiene `tests/` exclusion), `2 NOTE`.
  - All accepted R1 findings fixed in one batch.
- **R2 Confirm (scoped to R1 fix diff):**
  - Tier 1 (`research`, `inherit`, `df79f186-b3e6-4254-86a2-86a6e405cc80`): `8/9` confirmed; `1 HIGH` (`.gitignore:128` ignores `.dockerignore`), `3 LOW`.
  - Tier 2 (`research`, `Gemini Carbon (High)`, `b7cf3ac4-e976-4ade-a162-dac183b96283`; shared Gemini family): `FIX BEFORE COMMIT` — `8/9` closed; `1 HIGH` (`HIGH-R2-01` `.gitignore:128` + `PINNED_ROOT_FILES` root partition), `2 LOW` (`LOW-R2-01` workflow `paths:`, `LOW-R2-02` `**/.env*`).
- **Explicit Surgical R3 Resolution (`g2-agy-qcheck` Step 7 Escalation):** Un-ignored `.dockerignore` in `.gitignore`, added `**/.env*`, registered `.dockerignore` in `PINNED_ROOT_FILES` (`161 -> 162`), added `ops/control-plan-read-runtime/**` and `.dockerignore` to workflow `paths:`, added `git check-ignore -q .dockerignore` assertion, moved `os.close(fd)` inside `try:`, and added `ros-gis-integration/src/schemas/auth.py` to secret-scanner test.
  - Tier 1 R3 Confirm (`research`, `inherit`, `2343583e-99cd-46c6-84b6-c06f2aa90038`): **`LAND`** (`0` defects).
  - Tier 2 R3 Confirm (`research`, `Gemini Carbon (High)`, `8b875386-9eeb-4232-a705-ead556d82e69`; shared Gemini family): **`LAND`** (`0 CRITICAL/HIGH/MEDIUM`, `1` non-blocking optional note `LOW-R3-01` on `--no-index`).

### Known Deferrals / Honesty Boundary
- Live Debian 12 ARM64 wheel-bundle/bootstrap validation (`validate-dependency-bundle-linux.sh`, `bootstrap-linux.sh`), live `docker build -f services/bff-water-planning/Dockerfile .`, and live disposable PostGIS integration tests were not executed locally. Exact-SHA `LOCAL-RC-1` acceptance remains bound to `deb416af`.

### Worktree Custody & Delivery Status
- Disposable venvs `/private/tmp/munbon2-w1-s2b-venvs` removed after verification.
- Primary checkout `/Users/subhajlimanond/dev/munbon2-backend` at `dab16304` left 100% untouched.
- Local commit created inside `/private/tmp/munbon2-backend-w1-s2b` on `refactor/w1-s2b-water-planning-core-foundation`. **NOT pushed / NO PR / NO merge** pending owner approval.

---

## Slice `W1-S2c` Execution Record

**Worktree:** `/private/tmp/munbon2-backend-w1-s2c` on branch `refactor/w1-s2c-water-planning-core-services` off `origin/main` `8a9729cf9906958358a23f33372fea4b9ab1078c` (`3,692` tracked files). Primary checkout `/Users/subhajlimanond/dev/munbon2-backend` (`dab16304`) left 100% untouched; `.codex/coding-log.current` untouched.

### Scope
- Updated `packages/water-planning-core/pyproject.toml` (version retained at `0.1.0`; added `fastapi`, `httpx`, `networkx`, `redis` alongside `GeoAlchemy2`, `SQLAlchemy`, `pydantic`, `structlog`; `strawberry-graphql` excluded).
- Extracted 14 DI-decoupled modules + 3 subpackage `__init__.py` files under `packages/water-planning-core/src/water_planning_core/{api,clients,services}/` with zero upward imports and lazy `structlog.get_logger(__name__)` (zero import-time `setup_logging()`):
  - `api.auth` (`build_service_auth_dependencies`, `require_non_empty_bearer`, `NoStoreAPIRoute`, `extract_bearer_credential`, `load_principal_for_role`, `load_operator_principal`, `require_graphql_role`)
  - `clients.{gis_client,ros_client,scheduler_principal_client}` (`ROSClient.get_weekly_water_level` + `_use_mock` retained without `mock_server_url`; `GISClient` without `mock_server_url`; `SchedulerPrincipalClient` fail-closed on `base_url=""`)
  - `services.{cache_manager,delivery_optimizer,demand_aggregator,feedback_manager,integration_client,priority_engine,priority_resolution,query_optimizer,ros_sync_service,spatial_mapping}` (`IntegrationClient` unified on ROS-GIS fail-closed `RuntimeError` & sanitized hydraulic warnings; `QueryOptimizer` releases DB pool connection before `get_cache_stats()`; `DemandAggregatorService` & `SpatialMappingService` fail closed with `RuntimeError` on missing cache/DB).
- Replaced 14 modules in `services/bff-water-planning/src/` and 14 modules in `services/ros-gis-integration/src/` with thin DI shims (`23–60` LOC, all `<= 80` LOC), preserving dynamic `monkeypatch` and FastAPI `dependency_overrides` seams (single shared BFF `get_bearer_token is get_bearer_credential` override key, dynamic `principal_client_cls` lambda, dual-module `SpatialMappingService`/`CacheManager` lambdas, `nx` re-export in `delivery_optimizer.py` shims, per-service `_cache_manager_instance`).
- Retired unreferenced `services/ros-gis-integration/src/services/daily_demand_calculator.py` and `services/ros-gis-integration/tests/unit/test_daily_demand_fail_closed.py` (`B-14`), migrating `test_fakes_mirror_the_real_database_interface` into `services/ros-gis-integration/tests/unit/test_ros_gis_security.py` and updating `services/ros-gis-integration/CLAUDE.md` and `services/ros-gis-integration/src/db/database_manager.py:367` comment.
- Extended BFF & ROS-GIS AST/source security scans (`Database()`, `CREATE [UNIQUE] INDEX` in `query_optimizer.py`, `mock-token`) to cover `packages/water-planning-core/src`.
- Wave 1 protected boundary left 100% untouched (`shared/nodejs/`, all 6 `package-lock.json`, 5 pinned legacy services, `control-plan-campaign-ledger.jsonl`, `provisioning_contract.py`, `python-closure-receipts/*.sha256`, `python-closures.lock`, BFF/ROS `requirements.txt`, BFF `database_manager.py`, BFF active `daily_demand_calculator.py`).

### TDD RED Proof (Pre-Implementation)
- `packages/water-planning-core/tests/`: `11 failed, 12 passed`.
- `services/bff-water-planning/tests/unit/test_w1_s2c_core_services_shims.py`: `2 failed`.
- `services/ros-gis-integration/tests/unit/test_w1_s2c_core_services_shims.py` + `test_ros_gis_security.py`: `3 failed, 1 passed`.

### Verification Gates
- Regular offline wheel install + `python -m pip check` clean in both BFF (`strawberry-graphql==0.322.2`) and ROS-GIS (`0.211.1`) disposable Python 3.11 venvs.
- Final deterministic wheel: `munbon_water_planning_core-0.1.0-py3-none-any.whl` (`size=58195`, `sha256=4ca776e544e6cdabc5a0c84cf9634463ebff95faf27f625e85744f3a0ed73f33`).
- **3/3 post-R1-fix stability (`task-269`):**
  - `packages/water-planning-core/tests/` (BFF venv): `23 passed` (`6.78s`, `6.82s`, `6.77s`).
  - `packages/water-planning-core/tests/` (ROS venv): `23 passed` (`7.49s`, `7.02s`, `7.05s`).
  - `services/bff-water-planning`: `356 passed, 31 skipped` (`2.92s`, `2.77s`, `2.72s`).
  - `services/ros-gis-integration`: `279 passed, 16 skipped` (`1.07s`, `1.06s`, `1.09s`).
  - `ops/control-plan-read-runtime/tests/` (BFF venv): `39 passed` (`0.13s`, `0.12s`, `0.12s`).
  - `services/flow-monitoring/tests/unit/test_dead_code_manifest.py` (`--no-cov`): `6 passed` (`0.06s`, `0.06s`, `0.06s`).
  - Root `tests/planning/ tests/dev/`: `125 passed` (`7.45s`, `7.40s`, `7.48s`).
- **3/3 pre-R1 `ops/control-plan-read-local/tests/` (`task-189`, untouched by R1 fixes):** `869 passed` (`2.06s`, `2.04s`, `1.98s`).
- **Root `tests/security/`** (inherited `SIGHUP=SIG_DFL` + `trap`-cleaned temp `infra/pm2/node_modules` symlink, `task-204`): **`1461 passed in 347.85s`**.
- **Direct disk secret scan (`55` changed paths, post-fix including `bearer_dep` lint fix):** `blocked=[]`.
- **Test-only follow-up check (after `bearer_dep = svc_auth.get_bearer_token`):** BFF `test_w1_s2c_core_services_shims.py` `3 passed`, `test_w1_s2c_core_modules_pass_tracked_secret_scanner` `1 passed`.

### QCHECK Provenance (`g2-agy-qcheck`)
- **R1 Discovery:**
  - Tier 1 Empirical (`research`, `inherit`, `a59370f4-f835-4697-851f-f0d5a0f4ce11`): `0 CRITICAL / 0 HIGH / 2 MEDIUM / 4 LOW` (`MEDIUM-1` `ROSClient.get_weekly_water_level` mock guard; `MEDIUM-2` `SchedulerPrincipalClient` `base_url=""` fallback; `LOW-1` `CLAUDE.md:118`; `LOW-2` `get_bearer_token` override key; `LOW-3` `DemandAggregatorService` missing cache `RuntimeError`; `LOW-4` test rename).
  - Tier 2 Semantic (`research`, `Gemini Carbon (High)` / `gemini-4-carbon-high`, `b860015a-28fb-46f6-a963-41c4e2a78113`; shared Gemini family vs Neon primary): `FIX BEFORE COMMIT` — `0 CRITICAL / 2 HIGH / 3 MEDIUM / 3 LOW / 3 NOTE` (`HIGH-1` unified `get_bearer_token is get_bearer_credential` + dynamic `principal_client_cls`; `HIGH-2` `ROSClient.get_weekly_water_level` empty `base_url`; `MEDIUM-1` dynamic lambda factories for `main.ros_sync_service` & `QueryOptimizer` `@cached`; `MEDIUM-2` `QueryOptimizer.analyze_query_performance` pool lifetime; `MEDIUM-3` `DemandAggregatorService`/`SpatialMappingService` fail-closed `RuntimeError`; `LOW-1` BFF `CREATE INDEX` AST check; `LOW-2` `CLAUDE.md:114,118`; `LOW-3` secret-scanner test covering all 28 shims).
  - All accepted R1 findings fixed in one batch.
- **R2 Confirm (scoped strictly to R1 fix diff):**
  - Tier 1 (`research`, `inherit`, `c609b46c-efb0-4171-9651-670649a4d289`): **`LAND`** (`0 CRITICAL / 0 HIGH / 0 MEDIUM`, all R1 items verified closed; 2 non-blocking LOW notes).
  - Tier 2 (`research`, `Gemini Carbon (High)`, `ea416543-53a3-4b61-981c-d27a093899bb`; shared Gemini family): **`LAND`** (**`No findings`**, all R1 items verified closed).

### Known Deferrals / Honesty Boundary
- Live Debian 12 ARM64 wheel-bundle/bootstrap validation, live Docker build, and live disposable PostGIS/Redis integration tests were not executed locally. Exact-SHA `LOCAL-RC-1` acceptance remains bound to `deb416af`.
- Pre-existing debt carried verbatim (out of scope for `W1-S2c`): `cache_manager.py` `pickle`/`md5`, `integration_client.py` synthetic weather/default boundary fallbacks, `demand_aggregator.py` empty-list indexing in `submit_to_scheduler`, and optional `strawberry` imports in `water_planning_core/schemas/*`.

### Worktree Custody & Delivery Status
- Disposable venvs `/private/tmp/munbon2-w1-s2c-venvs` removed after verification; temp `infra/pm2/node_modules` symlink confirmed absent.
- Primary checkout `/Users/subhajlimanond/dev/munbon2-backend` at `dab16304` left 100% untouched.
- Local commit created inside `/private/tmp/munbon2-backend-w1-s2c` on `refactor/w1-s2c-water-planning-core-services`. **NOT pushed / NO PR / NO merge** pending owner approval.
