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
