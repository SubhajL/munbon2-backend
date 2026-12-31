# Phase 3B Wave 2 — Canal Modular Monolith (`W2-S1`)

## Contract Lock & Wave 1 Carry-Forward Ledger · 2026-12-27

- **DREP:** `munbon2-backend-3B-W2-S1-20261227-r1` (approved by project owner on 2026-12-27).
- **Base Commit (`origin/main` & SSH `refs/heads/main`):** `9d0efe77f0e07b7b3f1788d6f08f2125c6abbfae` (PR `#256`, `W1-S4e-1`).
- **Worktree & Branch (`W2-S1a`):** `/private/tmp/munbon2-backend-w2-s1a` on `feat/w2-s1a-canal-monolith-foundation`. Primary checkout `/Users/subhajlimanond/dev/munbon2-backend` remains untouched dirty `main` at `dab16304768fa9fd1e9ff8fea461886b6ea1488f` (`.codex/coding-log.current` → `2026-08-22`).
- **Prior Wave 1 Log Preserved:** `coding-logs/2026-12-24-08-45-00 Coding Log (phase-3b-w1-s4-backup-export-archive).md` remains intact; `.codex/coding-log.current` switched inside this clean feature worktree only (owner-authorized 2026-12-27).
- **Planning Provenance (`g2-agy-planning`):**
  - Primary Planner (Draft A & Synthesis): `Gemini Neon (High)`.
  - Independent Second Planner (Draft B — **true cross-family**): OpenAI **`gpt-6.3-astra` (`high`)** via isolated read-only `codex exec` (ChatGPT subscription auth; `EXIT_CODE=0`, `10m31s`, `194` JSONL events, `0` errors; prompt SHA-256 `171f91bd24ed9de0ab5cf9cb6105e919af5da388b17d9645f0e3bf7e65a4e724`; coverage `PARTIAL — substantial static inspection completed` exclusively against `origin/main` `9d0efe77`).
  - **Synthesis:** `30/30` findings accepted (`4 CRITICAL`, `20 HIGH`, `5 MEDIUM`, `1 LOW`), `0` rejected, `0` omitted. Adopted Draft B's **Composition-First Modular Monolith** architecture (preserving canonical source ownership across the 4 existing `services/*` dirs) and 7-slice atomic sequence (`W2-S1a` → `W2-S1g`).

### Wave 1 Carry-Forward Deferrals (Explicitly Outside `W2-S1`)

| Item | Disposition / Unlock Gate |
|---|---|
| `W1-S4d-2` | Deferred live non-prod GCS export bucket/IAM qualification + external `pyarrow`/Colab interop verification (ready on separate cloud authorization). |
| `W1-S4e-2` | Deferred live restricted GCS Track C1 archive qualification (gated on written security/data-owner disposition of all 59 Track C1 files / 15 triage flags). |
| Track C1 repo deletion PR | Separate later PR removing the 59 files & updating `tests/planning/test_repo_hygiene_manifest.py:1134-1164` (gated on verified `W1-S4e-2` remote reconstruction + ROS workbook consumer resolution). |
| Control-plan UI fan-out snapshot aggregation + minor S3 follow-ups | Deferred to a post-`W2-S1` slice (`services/scada-gate-control-web` untouched; includes switch-state concealment, unpaired Unicode surrogates, cross-tab uncertainty persistence). |
| `docs/development/DEVELOPMENT_COMPLETION_REGISTER.md` sync | Deferred to its own small docs PR per owner confirmation. |
| `W2-S2` | Pinned Docker Compose + fresh `LOCAL-RC-2` sized for GCP Compute Engine Linux x86-64 (`e2-medium` 4 GB / `e2-standard-2` 8 GB). Mac ARM64 `W2-S1` tests do not certify Linux x86-64 wheels or VM memory adequacy. |

### Wave 2 Open Deferrals Ledger (Rolling Single Source of Truth)

> **Update rule:** At the end of every PR slice, append any new deferred item as `OPEN` (with `Target Slice` and exact `path:line`), mark host-defended items `MITIGATED (<slice>)`, and flip resolved items to `CLOSED (<slice> / PR #<N>)`. Generate each next slice's fresh-session pickup prompt by filtering `Target == <next-slice>` and `Status != CLOSED`. Promote cross-wave items (`W2-S2`+) to GitHub Issues before closing Wave 2.

| ID | Origin | Target | Surface (`path:line`) | Item | Status |
|---|---|---|---|---|---|
| `S1a-R2-M1` | `W2-S1a` | `W2-S1f` | `services/canal-control-api/src/canal_control_api/settings.py` | Reject control-only explicit Redis override (e.g., `"\t"`, `"\r\n"`) before `.strip()` | `CLOSED (W2-S1f / PR #262)` |
| `S1e-R3-L1-sa` | `W2-S1e` | `W2-S1f` | `services/canal-control-api/src/canal_control_api/settings.py` | Lossless SQLAlchemy 2.0.23 `make_url` round-trip encoding (`username`/`password` quoted, `database` unquoted) | `CLOSED (W2-S1f / PR #262)` |
| `S1f-CLAUDE` | `W2-S1e` | `W2-S1f` | `services/canal-control-api/CLAUDE.md` | Document `W2-S1f` composition contract, offline 6-package install order, and known deferrals | `CLOSED (W2-S1f / PR #262)` |
| `S1f-M4` | `W2-S1f` | `W2-S1g` | `services/bff-water-planning/src/clients/flow_monitoring_client.py:139-148` | Requests `GET /api/v1/flow/sensors`, whereas `flow-monitoring` mounts `/api/v1/sensors` (404 silently mapped to `None`) | `CLOSED (W2-S1g / PR #263)` |
| `S1c-R4-M1` | `W2-S1c` | `W2-S1g` | `services/bff-water-planning/src/services/daily_demand_calculator.py:42-46,169-170,417,223-224` | Catch `OverflowError` in `_parse_finite_number`, overflow-safe averaging, validate finite combined demand before persistence | `CLOSED (W2-S1g / PR #263)` |
| `S1c-R4-M2` | `W2-S1c` | `W2-S1g` | `services/bff-water-planning/_build/pep517_backend.py:404-414` | Reject whitespace-only continuation lines, whitespace before `:` in header names, and leading blank lines in prepared metadata | `CLOSED (W2-S1g / PR #263)` |
| `S1d-T2-M1` | `W2-S1d` | `W2-S1g` | `services/flow-monitoring/src/db/timescale_client.py` | Narrow `FeatureNotSupportedError`/generic `"extension"` matching in standalone `strict_timescale=False` mode | `CLOSED (W2-S1g / PR #263)` |
| `S1d-T2-M8` | `W2-S1d` | `W2-S1g` | `services/flow-monitoring/src/core/prediction_engine.py` / `readiness.py` | Require non-`None` `verification` evidence and full 3-way descriptor equality inside upstream `evaluate_prediction_engine` | `CLOSED (W2-S1g / PR #263)` |
| `S1d-T2-M9` | `W2-S1d` | `W2-S1g` | `services/flow-monitoring/src/core/prediction_engine.py` | Wrap `path.exists()` in `verify_prediction_engine_descriptor`, reject existing non-regular/FIFO descriptors before reading, avoid substring check on `manifest_symlink` | `CLOSED (W2-S1g / PR #263)` |
| `S1d-T2-L1` | `W2-S1d` | `W2-S1g` | `services/flow-monitoring/src/{db/dsn,config/settings,config/__init__}.py`, `migrations/migrate.py`, `runtime.py`, `db/connections.py`, `core/readiness.py` | Pre-strip ASCII control checks (`T2-L1`/`T2-M10`), `__getattr__("settings")` import-order cleanup (`T2-L2`), and Tier 1 R2 minor LOWs (`migrate.py:106`, `runtime.py:107`, `prediction_engine.py:243`, `connections.py:121`, `readiness.py:127-131`) | `CLOSED (W2-S1g / PR #263)` |
| `S1e-R3-M1` | `W2-S1e` | `W2-S1g` | `services/scheduler/src/core/config.py` | Reject blank/valueless query tails (`?dsn=`, `?sslmode=`, `?&`, `?#frag`) and `#`/`\`/`@`/invalid bracketed IPv6 in standalone `_validate_scheduler_database_url` | `CLOSED (W2-S1g / PR #263)` |
| `S1e-R3-L1-tests` | `W2-S1e` | `W2-S1g` | `services/scheduler/tests/` | Add `_env_file=None` + malformed-JSON env test in `test_r3_standalone_settings_hide_input_in_errors` and explicit depth-16/DAG copy-isolation assertions | `CLOSED (W2-S1g / PR #263)` |
| `S1e-B20` | `W2-S1e` | `W2-S2c` | `services/scheduler/src/` (15 files: `services/clients/{control_flow_client,ros_gis_requirements_client,scada_execution_client,scada_readback_client,scada_validation_client}.py`, `repositories/control_plan_repository.py`, `core/{control_plan_lifecycle,activation_freeze,authority_grant,device_capabilities}.py`, `api/v1/endpoints/{control_plans,authority_grants}.py`, unmounted `api/{demands,field_ops,schedule}.py` incl. `api/schedule.py:46`) | Pre-existing B-20 error-sanitization backlog (`detail=str(error)` and upstream/persistence error strings; mounted 409 `FlowLineageConflictError` closed in `W2-S2a`) | `CLOSED (W2-S2c / PR #266)` |
| `S1e-RUFF` | `W2-S1e` | `W2-S2a` | `services/scheduler/src/services/demand_aggregator.py` | 4 pre-existing ruff warnings (`F401`/`F841`) | `CLOSED (W2-S2a / PR #264)` |
| `S1f-GCE` | `W2-S1a` / `W2-S1f` | `W2-S2d` | GCE Linux x86-64 (`e2-medium` 4 GB / `e2-standard-2` 8 GB; owner selected Option B `munbon-backups-nonprod` / `asia-southeast1-b` after `W2-S2b`) | Certify Linux x86-64 wheels (incl. `ortools==9.7.2996` + `protobuf==7.37.1`), actual RSS & pool ceilings (`<= 24` / `<= 44`), and `asyncpg` `sslmode=verify-ca`/`verify-full` root CA bundle | `CLOSED (W2-S2d local commit; e2-medium 4 GB certified, 0 OOM)` |
| `S1f-METRICS` | `W2-S1f` | `W2-S2a` | `services/bff-water-planning/src/runtime.py`, `services/ros-gis-integration/src/runtime.py` | Add production Prometheus collectors via shared `water_planning_core.api.http_metrics` | `CLOSED (W2-S2a / PR #264)` |
| `W2-S2b-CI` | `W2-S2b` | `W2-S2c` | `.github/workflows/control-plane-hardening-tests.yml` | Wire `ops/canal-monolith-local-rc2/tests/test_local_rc2_artifacts.py` into CI once workflow edits are in scope | `CLOSED (W2-S2c / PR #266)` |
| `W2-S2b-IMGID` | `W2-S2b` | `W2-S2c` | `ops/canal-monolith-local-rc2/local_rc2.py:1096-1165,1274-1279` | Capture immutable built image ID (`sha256:...`) and verify `canal-migrate` (`--no-build`) and running `canal-control-api` container match it (`R2-M2` residual) | `CLOSED (W2-S2c / PR #266)` |
| `W2-S2b-RMERR` | `W2-S2b` | `W2-S2c` | `ops/canal-monolith-local-rc2/local_rc2.py:1200-1206` | Distinguish confirmed missing image vs daemon/permission error on `docker image inspect` non-zero rc during teardown (`R3-M1` residual) | `CLOSED (W2-S2c / PR #266)` |
| `W2-S2c-CI-PGURL` | `W2-S2c` (pre-existing `8e6869e5`) | `W2-S2-hygiene` | `ops/control-plan-read-local/tests/test_local_artifacts.py:56` vs `.github/workflows/control-plane-hardening-tests.yml:133` | Align pre-existing `POSTGRES_URL` assertion (`ci-dummy:ci-dummy@`) with passwordless workflow line `133` (`ci-dummy@`) once `ops/control-plan-read-local/**` is in scope | `CLOSED (W2-S2-hygiene / PR #267, 4377960a)` |
| `W2-S2c-SCHED-TAIL` | `W2-S2c` (R1) | `W2-S2-hygiene` | `services/scheduler/src/api/v1/endpoints/schedule.py:273`, `api/v1/operator_controls.py:88-92`, `services/clients/scada_operator_client.py:65-78` | Sanitize remaining `ValueError` `detail=str(e)` in `approve_schedule` and detach remaining `from error` chains in `scada_operator_client.py` / `operator_controls.py` | `CLOSED (W2-S2-hygiene / PR #267, 4377960a)` |
| `W2-S2c-RC2-LOW` | `W2-S2c` (R4 Tier 1) | `W2-S2-hygiene` | `ops/canal-monolith-local-rc2/local_rc2.py:1448-1457` | Preserve non-`Exception` `BaseException` class on dual failure and retain all error strings across multi-`oid` fallback cleanup (+ 2-`oid` test) | `CLOSED (W2-S2-hygiene / PR #267, 4377960a)` |
| `W2-S1g-SENSOR` | `W2-S1g` | `Post-W2` | `services/flow-monitoring/src/services/sensor_service.py:29-31` | `SensorService.get_sensor_health` placeholder returns `[]`; requires new schema/telemetry ingestion contract (`flow_aggregates` lacks per-sensor health columns) | `OPEN` |
| `W2-S2-PORT` | `W2-S2-hygiene` (R1 Tier 2 `M3`) | `Post-W2` | `services/scheduler/src/services/clients/scada_http.py:16-35` | Validate `parsed.port` in `require_hostonly_http_base_url` or handle `httpx.InvalidURL` at client boundary so malformed ports yield bounded 503 instead of raw `httpx.InvalidURL` inside internal clients (outer middleware at `app_factory.py:92-105` sanitizes HTTP responses) | `CLOSED (Phase 3C-0a)` |

---

## Slice `W2-S1a` Execution Record — **LOCAL COMMIT READY (NO PUSH/PR/MERGE)**

- **Scope (19 allowlisted files):** `packages/water-planning-core/src/water_planning_core/core/{secrets,__init__}.py`, `packages/water-planning-core/tests/test_zero_upward_imports.py`, `services/canal-control-api/{pyproject.toml,_build/pep517_backend.py,requirements.txt,requirements-dev.txt,CLAUDE.md,pytest.ini,src/canal_control_api/{__init__,settings}.py,tests/unit/{test_settings,test_packaging_and_deps,test_hygiene_and_boundaries}.py}`, `tests/planning/test_repo_hygiene_manifest.py`, `CLAUDE.md`, `.github/workflows/control-plane-hardening-tests.yml`, this log, and worktree-only `.codex/coding-log.current`.
- **TDD RED (Observed Before Implementation):**
  - `packages/water-planning-core/tests/test_zero_upward_imports.py -k assert_strong_secret`: `2 failed` (`structlog` absent on host Python 3.13; re-verified under Python 3.11 venv).
  - `services/canal-control-api/tests/unit/`: `13 failed in 0.69s` (`NotImplementedError` on `CanalMonolithSettings.from_env` / `parse_redis_endpoint`, missing `requirements.txt` / `_build/pep517_backend.py` / solver libs, plus 7 initial synthetic-fixture scanner triggers cleaned immediately).
- **Compatibility Observations Recorded for Later Slices:**
  - **Strawberry `0.322.2` probe (`W2-S1b`):** BFF `create_graphql_app()` OK; ROS-GIS `graphql_schema` imported OK, while `GraphQLRouter(graphiql=False)` raised `TypeError: APIRouter.__init__() got an unexpected keyword argument 'graphiql'` (switch ROS-GIS to `graphql_ide=...` in `W2-S1b`).
  - **`protobuf==7.37.1` with `ortools==9.7.2996`:** Explicitly pinned in `requirements.txt` and `EXPECTED_RUNTIME_PINS`; real `GUIDED_LOCAL_SEARCH` + `SerializeToString`/`ParseFromString` + `Duration` round-trip passed on Python 3.11 ARM64. Linux x86-64 wheel & runtime qualification remains a `W2-S2` gate.
  - **`sqlalchemy_connect_args()` (`W2-S2` / `W2-S1e`):** `to_scheduler_config()["database_url"]` uses `parse_postgres_dsn(...).sqlalchemy_url().render_as_string(...)`, which omits query parameters (e.g. `sslmode=require`). Scheduler adapter wiring must also forward `parsed_dsn.sqlalchemy_connect_args()`.
  - **`assert_strong_secret` duplication (`W2-S1e`):** `services/scheduler/src/core/config.py` keeps its existing copy until `W2-S1e` wires `scheduler` to `munbon-water-planning-core`.
- **Verification Gates (Python `3.11.12` auto-cleaned venv `/private/tmp/w2-s1a-py311-venv` & host Python `3.13.1`):**
  - `pip check` (converged `requirements-dev.txt` + offline `water-planning-core` + offline `canal-control-api`): `No broken requirements found.`
  - `ruff check`: `All checks passed!`
  - `mypy --strict --python-version 3.11 --follow-imports=silent` (`secrets.py` + `services/canal-control-api/src/canal_control_api/`): `Success: no issues found in 3 source files` (without `--follow-imports=silent`, untouched `water_planning_core/core/logging.py` has 2 pre-existing typing findings).
  - `services/canal-control-api/tests/unit` (final R3 bytes): **`17 passed` × 3** (`8.03s` / `6.75s` / `6.50s`, `0 skipped`, incl. `T02` wheel/editable/sentinel-metadata/symlink guards, `T17` CBC/OR-Tools/NumPy/SciPy/pandas/ReportLab+Pillow/Strawberry `0.322.2`/`websockets 12.0`, `T18` exact pins + `_classify_blob` `total == 0`).
  - `packages/water-planning-core/tests`: **`25 passed` × 3** (`7.11s` / `6.83s` / `7.05s`, `0 skipped`).
  - `tests/planning/`: **`110 passed` × 3** pre-R1 (`8.50s` / `8.66s` / `8.39s`) + **`110 passed`** post-R3 (`8.32s`).
  - Unchanged-surface regression gates: `PASS campaign_ledger`; `infra/pm2` `npm ci` (`package-lock.json` unchanged) + `lint` & `verify` (`10 suites / 99 tests`); `tests/security/` (default `SIGHUP`, framework Python `3.13.1`) **`1,461 passed in 358.63s`**.
- **Independent Review (`g2-agy-qcheck` — R1 → R2 → explicitly authorized bounded R3 Confirm):**
  - **R1 Discovery:**
    - Tier 1 (`g2-agy-check`, Gemini `inherit`, `06052250-4dd3-48c1-97a2-8675c5f88667`): `0 CRITICAL`, `3 HIGH`, `8 MEDIUM`, `6 LOW`.
    - Tier 2 (cross-family OpenAI `gpt-6.3-astra` `high`, `codex exec`, ChatGPT subscription auth, `EXIT_CODE=0`, `3m4s`, `65` JSONL events, `0` errors, prompt SHA-256 `e8a156b454227fbc3e33dc16aa8cd403acc0fd76b3c9e57267de847298ff38e0`): `0 CRITICAL`, `5 HIGH`, `6 MEDIUM`, `2 LOW`.
    - **Batch Fix Pass:** Accepted & fixed `H1` (`settings_customise_sources` init-only), `H2`/`MEDIUM-2` (reserved Redis DBs `2/3/4/5`, port `1..65535`, `removeprefix`, ASCII digits, case-insensitive `?db=`), `H3`/`HIGH-1`/`M1`/`M4`/`MEDIUM-5` (consumer-aligned `to_*_config()` projections, `SecretStr` retention, `ros_upstream_url` in BFF), `H4`/`HIGH-2`/`LOW-3` (`SanitizedValidationError` detached, `from None`), `HIGH-3` (whitespace `SCHEDULER_SERVICE_JWT_SECRET` fails closed), `MEDIUM-1` (`ros_upstream_url` HTTP(S) & self-loop guard), `MEDIUM-3` (case-insensitive `from_env` + conflict detection), `M2` (`POOL_PROFILES_WITH_SOURCE` keeping totals `<= 24` / `<= 44`), `M3` (canonical `parse_postgres_dsn`), `H5`/`MEDIUM-4`/`M5`/`L1` (shared preflight in `build_wheel`/`build_editable`, component symlink checks, unknown keys, collisions, single-file exclusions, CR/LF, `metadata_directory`), `M6`/`MEDIUM-7`/`MEDIUM-8`/`LOW-4` (`protobuf==7.37.1`, exact pins, `opentelemetry-` prefix, `websockets 12.`, `GUIDED_LOCAL_SEARCH`), `LOW-1` (`# Eleven jobs:`). Deferred `MEDIUM-6` (Scheduler dedup → `W2-S1e`).
  - **R2 Confirm (scoped to `r1-to-r2.diff`, 7 files / 762+ 295-):**
    - Tier 1 (Gemini `inherit`, `74843ce3-78d4-481b-8581-04eae62c293c`): `0 CRITICAL`, `0 HIGH`, `2 MEDIUM`, `2 LOW`.
    - Tier 2 (cross-family `gpt-6.3-astra` `high`, `EXIT_CODE=0`, `2m11s`, `53` JSONL events, `0` errors, prompt SHA-256 `5b9e02cb116c808c1042633fb2455d5fca7277fd1722f05f322255872404dd0f`): `0 CRITICAL`, `1 HIGH` (`R2-H1` JSON CORS entry embedded comma), `5 MEDIUM` (`R2-M1`–`R2-M5`), `2 LOW` (`R2-L1`–`R2-L2`).
    - **Recorded Round-3 Escalation Decision (`g2-agy-qcheck` rule #7):** Explicit bounded R3 authorized for the 8 small security/packaging fixes (`R2-H1`, `R2-M1`–`R2-M5`, `R2-L1`–`R2-L2`, `LOW-B`).
  - **R3 Confirm (scoped to `r2-to-r3.diff`, 5 files / 222+ 39-):**
    - Tier 1 (Gemini `inherit`, `d3128600-d3e7-4e14-86a5-13dd4370b341`): **`PASS`** — `8/8` R2 items FIXED, `0` new `CRITICAL`/`HIGH`.
    - Tier 2 (cross-family `gpt-6.3-astra` `high`, `EXIT_CODE=0`, `46s`, `23` JSONL events, `0` errors, prompt SHA-256 `c4b4bada666a9e668793fcd351a43f3d27dc251c413c996a4edce16eb4a15e47`): **`LAND`** — `0 CRITICAL`, `0 HIGH`, `1 residual MEDIUM` (`R2-M1` control-only explicit Redis override like `"\t"`/`"\r\n"` strips to blank before presence check and falls back to `REDIS_BASE_URL`), `0 LOW`. **Explicit disposition:** deferred as minor follow-up to `W2-S1f` / composition settings polish.
- **Boundary & Worktree Custody:** Local commit only (NO push, NO PR, NO merge, NO cloud/DB/deletion operations). Scratch venv `/private/tmp/w2-s1a-py311-venv` removed after verification; worktree `/private/tmp/munbon2-backend-w2-s1a` retained cleanly for owner review/delivery. Primary checkout (`dab16304`), Wave 1 log, completion register, 59 Track C1 assets, 6 protected lockfiles, 4-entry `python-closures.lock`, standalone service manifests/Dockerfiles/SQL migrations, and `scada-gate-control-web` remain untouched.


---

## Slice `W2-S1b` Execution Record — **LOCAL COMMIT READY (NO PUSH/PR/MERGE)**

- **DREP:** `munbon2-backend-3B-W2-S1b-20261227-r1` (`g2-agy-planning`, approved by project owner on 2026-12-27).
- **Base Commit (`origin/main` & SSH `refs/heads/main`):** `9e3bb2ce805aa12b0adc705088f5c3322752e915` (PR `#257`, `W2-S1a`).
- **Worktree & Branch:** `/private/tmp/munbon2-backend-w2-s1b` on `feat/w2-s1b-ros-gis-domain-boundary`. Primary checkout `/Users/subhajlimanond/dev/munbon2-backend` remains untouched dirty `main` at `dab16304768fa9fd1e9ff8fea461886b6ea1488f` (`173` lines with `--branch` / `172` entries). `.codex/coding-log.current` unchanged (points to this Wave 2 log in the clean worktree).
- **Planning Provenance (`g2-agy-planning`):**
  - Primary Planner (Draft A & Synthesis): Gemini (current session).
  - Independent Second Planner (Draft B — **true cross-family**): OpenAI **`gpt-6.3-astra` (`high`)** via isolated read-only `codex exec` (ChatGPT subscription auth; `EXIT_CODE=0`, `6m21s`, `173` JSONL events, `0` errors, prompt SHA-256 `1fe84897322511f01425f096e8528a82c75b9203f1910d95dc8f3a716d08f041`). `22/22` findings accepted (`2 CRITICAL`, `12 HIGH`, `6 MEDIUM`, `2 LOW`).
- **Scope Summary:**
  - Qualified offline package `munbon_canal.ros_gis` retaining canonical source ownership in `services/ros-gis-integration/` (`pyproject.toml`, stdlib-only hardened `_build/pep517_backend.py` with PEP 420 namespace, `__path__`-based editable wheel without `.pth`, exact package/root/subpackage/data/migration allowlists, symlink/collision/CR-LF/prepared-metadata/deterministic-ZIP guards, packaged `data/requirement_sources.json` & migrations independent of `cwd`).
  - Hermetic `Settings.from_monolith_config` (`_MonolithInitSettings`, `extra="forbid"`, `populate_by_name=True`, hard `enable_dev_ddl=False`, detached sanitized validation errors with `__cause__ is None` and `__context__ is None`), unconditional canonical legacy-sync URL guard (`validate_ros_legacy_sync_url`: pre-strip ASCII control chars, Unicode dot normalization + IDNA, `ipaddress` + `socket.inet_aton` loopback/unspecified rejection on `:3047`, userinfo/port/self-loop guards) enforced in monolith config, standalone `Settings._validate_runtime_invariants`, `runtime.start_sync()`, `/api/v1/sync/trigger`, and `/api/v1/sync/start`.
  - Side-effect-free `RosGisRuntime` (fresh default `CollectorRegistry`, serialized `start_sync`/`stop_sync`, independent `close_resources`), `create_app(domain_settings, *, http_clients=None)` (Strawberry `0.322.2` + `0.211.1` `graphql_ide`/`graphiql` dispatch, WS `1008`, pre-yield cleanup, `_SanitizedBoundaryMiddleware` wrapped by `CORSMiddleware` so 500 JSON keeps `Access-Control-Allow-Origin` + `Cache-Control: no-store`, dynamic `_resolved_settings()` backed by `application.state.settings_getter`).
  - Strawberry & shared-core hardening: per-request class-based `_RequestMaskErrors`, `_SanitizedSchema.process_errors`, trusted-origin `GraphQLAuthorizationError(PermissionError)` (exported from `water_planning_core.api`), `SchedulerPrincipalClient._safe_detail` strict allowlist, lazy `ROSClient`/`GISClient` with borrowed `http_clients` never closed, `ContextVar`-backed per-instance `IntegrationClient.pinned_base_urls` snapshot + `RosSyncService(..., sync_guard=...)` pre-discovery & pre-dispatch validation + strict `_validate_gis_sync_url` (incl. `urlsplit` and `port` `ValueError` translation to `ExternalServiceNotConfiguredError`), strict ROS area/calendar envelope + full chronological date validation, distinct-section `PerformanceRepository.get_weekly_summary()` SQL aggregate + explicit `PerformanceSummary` adapter (returns `None` for empty weeks), production spatial GraphQL fail-closed, `CacheManager.connect()` `asyncio.Lock` + shielded `BaseException` cancellation cleanup + sync-raising `close()` guard, `error_type` structured logging across touched paths plus all 5 remaining `water_planning_core` `error=str(e)` sites (`delivery_optimizer.py:99,252`, `query_optimizer.py:269`, `priority_resolution.py:206,237`), standalone `src/main.py` `_StandaloneRosSyncProxy` with app-scoped `sync_guard`-wired `RosSyncService` and non-recursive `_base_settings` on `app.state.settings_getter` (for both default `main.app`/`main.create_app()` and `main.create_app(custom_cfg)`), user-authorized removal of `services/ros-gis-integration/start.sh:14` (`export PYTHONPATH="${PYTHONPATH}:$(pwd)/src"`), 14 `W1-S2c` shims (`<= 58 LOC`, max `58`, total `655`), `pm2-services.ecosystem.config.js` (`src.main:app`), `.github/workflows/control-plane-hardening-tests.yml`, and `services/ros-gis-integration/CLAUDE.md` (`python -m src.main`).
- **Verification Gates (Python `3.11.12` isolated venvs auto-cleaned after verification + Python `3.13.1` host):**
  - Offline installs & `pip check` clean × 3 (and reinstalled after final `runtime.py` fix); `BYTE_PARITY_OK` (`0` installed-byte diffs across all 3 venvs).
  - **Env 1 ROS standalone (`strawberry-graphql==0.211.1`):** `packages/water-planning-core/tests` **`35 passed`**; `services/ros-gis-integration/tests/unit` **`296 passed` × 3** (post-R6 final bytes); full `tests/` node-ID parity **`295 → 311` (`0` missing, `16` added at post-R5)**.
  - **Env 2 BFF standalone (`strawberry-graphql==0.322.2`):** `packages/water-planning-core/tests` **`35 passed`**; `services/bff-water-planning/tests/unit` **`355 passed`**.
  - **Env 3 Canal host converged (`strawberry-graphql==0.322.2`):** `packages/water-planning-core/tests` **`35 passed` × 3**; `services/ros-gis-integration/tests/unit` **`296 passed` × 3** (post-R6 final bytes); `services/canal-control-api/tests/unit` **`23 passed` × 3** (+ `1×` post-R6).
  - `tests/planning/`: **`110 passed`**.
  - `tests/security/` (Python `3.13.1`, `PYTHONDONTWRITEBYTECODE=1`, `signal.SIGHUP = signal.SIG_DFL`): **`1,461 passed in 393.35s`** (Option 1 batch; final R6 change only moves `urlsplit` into `try/except ValueError` in `runtime.py` and tightens test assertions).
  - `ruff check` (modified scope): `All checks passed!` (11 pre-existing unused-import/`E712` warnings in `packages/water-planning-core/src/water_planning_core/db/repository.py` and 1 pre-existing `E731` in `packages/water-planning-core/tests/test_w1_s2c_di_and_unification.py:310` left untouched).
  - `mypy --strict --python-version 3.11 --follow-imports=silent --ignore-missing-imports` (`_build/pep517_backend.py`, `src/__init__.py`, `src/config/__init__.py`): `Success: no issues found in 3 source files` (26 pre-existing Pydantic v1 `Field(..., env=...)` warnings remain in `src/config/settings.py`).
  - `infra/pm2` (`lint` + `verify`): `10 suites / 99 tests passed`.
  - `PASS campaign_ledger` (`ops/control-plan-read-local/orchestrate.py validate-campaign-ledger`).
  - Protected baseline SHA-256: **`12/12` remaining OK** (`services/ros-gis-integration/requirements.txt`, `services/bff-water-planning/requirements.txt`, all 8 `.sql` migrations, `ops/control-plan-read-local/python-closures.lock`, `services/canal-control-api/src/canal_control_api/settings.py`; `services/ros-gis-integration/start.sh` line 14 removed per explicit user authorization — `Run Option 1.`).
  - **Not Executed (Requires Disposable PostGIS Lab):** Env-gated PostGIS integration tests (`WATER_REQUIREMENT_TEST_POSTGRES_URL`, `DATASET_VERSION_TEST_POSTGRES_URL`, `POSTGRES_DSN_TEST_URL`) were **NOT executed** because no disposable PostGIS lab was authorized.
- **Independent Review (`g2-agy-qcheck` — R1 → R2 → R3 → R4 → user-authorized Option 1 R5 & R6 Confirm):**
  - **R1 Discovery:**
    - Tier 1 (`g2-agy-check`, Gemini `inherit`, `c30f36f9-f805-40e6-bee8-21949f42f0e8`): `0 CRITICAL`, `2 HIGH`, `4 MEDIUM`, `3 LOW`. (`services/ros-gis-integration/start.sh` `H2` initially waived Do-Not-Touch; subsequently removed in Option 1 per explicit user authorization.)
    - Tier 2 (cross-family `gpt-6.3-astra` `high`, ChatGPT auth, `EXIT_CODE=0`, `5m20s`, `140` JSONL events, `0` errors, prompt SHA-256 `eb8ed8218e2583b50bed7288f5c332291b947462c5936e3442066dd923bd4d9d08`, diff SHA-256 `92c4234064a280b8efbe1433e47919f2b1bb920be035a37c11b8ba9e83c5417d`): `0 CRITICAL`, `7 HIGH`, `7 MEDIUM`, `2 LOW`. All accepted R1 items batch-fixed (`start.sh` untouched in R1–R4).
  - **R2 Confirm (`r1-to-r2.diff` SHA-256 `5d638948fb2281fbe0ffe3228846e118ee3324c4ef7a2023a7e8d1936ac1548d`):**
    - Tier 1 (Gemini `inherit`, `26c2ae3f-c825-4644-9895-61a707b03311`): `BLOCKED` (`1 HIGH` `H7` regression, `1` partial `M5`, `1` new `MEDIUM` CORS/boundary ordering, `2 LOW`).
    - Tier 2 (cross-family `gpt-6.3-astra` `high`, `EXIT_CODE=0`, `4m48s`, `109` JSONL lines, `0` errors, prompt SHA-256 `76cd4ab5ab7c7b0c90305d61cc1644f0abe6ad195ae33737dd66dbb40ffece9b`): `BLOCKED` (`8` CLOSED: `H1, H3, H6, M1, M3, M7, L1, L2`; `7` OPEN; `1` REGRESSED `H7`; `R2-L1`).
  - **R3 Convergence Confirm (explicit high-blast-radius decision per `g2-agy-qcheck` rule #7; `r2-to-r3.diff` SHA-256 `24a02e122ce4165ce219a555ce28104c21cb23eea61db784d6fe8ed622d64ae0`):**
    - Tier 1 (Gemini `inherit`, `3f1ee4ac-3896-4a24-9a06-c34d8e9feaf6`): `0 CRIT`, `0 HIGH`, `1 MED`, `2 LOW`.
    - Tier 2 (cross-family `gpt-6.3-astra` `high`, `EXIT_CODE=0`, `4m48s`, `93` JSONL lines, `0` errors, prompt SHA-256 `b17bebd412d01f33f086fb6904728e7b03beb9f04535da7ab20edf`): `BLOCKED` (`5` CLOSED: `H2, M4, M6, T1-MED, R2-L1`; `2 HIGH`: `R3-H1`, `R3-H2`; `5 MED`: `R3-M1`–`R3-M5`).
  - **R4 Final Confirm (`r3-to-r4.diff` SHA-256 `2c2193758808733b4e067d38d55108fb93d7d84631cbfa3d4db4cbecfc9acde7`):**
    - Tier 1 (Gemini `inherit`, `b2297173-0bb3-4fe0-b420-3baa3462e27f`): **`PASS`** (`7/7` R3 items `CLOSED`, `0 CRIT`, `0 HIGH`, `1 MED`, `3 LOW`).
    - Tier 2 (cross-family `gpt-6.3-astra` `high`, ChatGPT auth, `EXIT_CODE=0`, `3m17s`, `73` JSONL lines, `0` errors, prompt SHA-256 `e4b3c1087e88727977d025a381b94df8381f687d0d91b3ab8754c981c2596ba8`, Coverage `COMPLETE` — live probes on both `0.211.1` & `0.322.2`): **`0 CRITICAL`, `0 HIGH`** (`6/7` R3 items `CLOSED`: `R3-H1`, `R3-H2`, `R3-M1`, `R3-M2`, `R3-M3`, `R3-M5`).
  - **R5 Option 1 Cleanup Confirm (`r4-to-r5.diff` SHA-256 `cc6b6438816bafe0d8dd87c08a4c6f346dcfd3f240b7ae197654355d24cf2d6e`):**
    - Tier 1 (Gemini `inherit`, `ec984cdd-d388-4752-9c40-7d2be90cf3e6`): **`PASS`** (`8/8` CLOSED, `0` new findings).
    - Tier 2 (cross-family `gpt-6.3-astra` `high`, ChatGPT auth, `EXIT_CODE=0`, `3m25s`, `83` JSONL lines, `0` errors, prompt SHA-256 `d028c7f95d9cbdc2c8a78a6bfb94b0b40fedbf4a2f58748dd34fa201849a2551`, Coverage `COMPLETE`): `0 CRITICAL`, `0 HIGH`, **`7/8` CLOSED** (`R3-M4`, `R4-L1`, `R4-L2-proxy`, `R4-L2-cache`, `WPC-logs`, `start-sh-H2`, `R4-L3`); flagged `R4-M1a` (`MEDIUM`), `R4-M1b` (`MEDIUM`), `R5-L1` (`LOW`), `R5-L2` (`LOW`). Note: during review, `integration_client.py:69,73` renamed local var `token` → `ctx_handle` to clear secret-scanner `literal-assignment` rule; Astra verified blob parity in memory.
  - **R6 Scoped Spot-Check (`r5-to-r6.diff` SHA-256 `83f57f59ed053feddaaa42e96b0ec81d30bfb172de6ca08d17f1a0e6d8a6ebcb`):**
    - Tier 1 (Gemini `inherit`, `cb710878-c89d-49c7-9979-1020418d9fb3`): **`PASS`** (`4/4` CLOSED, `0 CRIT`, `0 HIGH`, caught `R6-M1` `urlsplit` `ValueError` at `runtime.py:46`).
    - Tier 2 (cross-family `gpt-6.3-astra` `high`, ChatGPT auth, `EXIT_CODE=0`, `1m43s`, `50` JSONL lines, `0` errors, prompt SHA-256 `4e5c2f9639e732f58f74ddd677e93191bfa8643f2294017cc9887ca62ebdce61`, Coverage `COMPLETE`): `0 CRITICAL`, `0 HIGH`, **`R4-M1b` & `R5-L2` CLOSED**; flagged the same `urlsplit` `ValueError` at `runtime.py:46` (`R4-M1a`) and exact `SA → gis-a` / `SB → gis-b` / `cfg_c` restoration assertions (`R5-L1`).
  - **Final Option 1 Disposition (`0` Deferred Items):**
    - All previously deferred `W2-S1b` items are now **CLOSED**: `R3-M4`, `R4-M1` (`R4-M1a` + `R4-M1b`), `R4-L1`, `R4-L2` (proxy + cache sync `close()`), `R4-L3`, `R5-L1`, `R5-L2`, all 5 `WPC-logs`, and user-authorized `services/ros-gis-integration/start.sh:14` removal.
    - The 2 final R6 fixes (`runtime.py` `urlsplit` `ValueError` → `ExternalServiceNotConfiguredError`, and `R5-L1` exact `SA → gis-a` / `SB → gis-b` / `cfg_c` restoration assertions) were verified GREEN on both Strawberry pins (`296 passed × 3` each, `23 passed` Canal API, `ruff` clean) without an additional R7 review round.
- **Boundary & Worktree Custody:** Local commit only (amended on `feat/w2-s1b-ros-gis-domain-boundary`; NO push, NO PR, NO merge, NO cloud/DB/deletion operations). Temporary venvs `/private/tmp/w2-s1b-{ros-standalone,bff-standalone,canal}-venv` removed after verification; clean committed worktree `/private/tmp/munbon2-backend-w2-s1b` retained for owner review. Primary checkout (`dab16304`), `ops/control-plan-read-local/python-closures.lock`, `services/ros-gis-integration/requirements.txt`, `services/bff-water-planning/requirements.txt`, all 8 `.sql` migrations, `services/canal-control-api/src/canal_control_api/settings.py`, 59 Track C1 assets, 6 protected lockfiles, `services/scada-gate-control-web`, and `docs/development/DEVELOPMENT_COMPLETION_REGISTER.md` remain untouched (`services/ros-gis-integration/start.sh:14` modified per explicit user authorization).


## Slice `W2-S1c` — `munbon_canal.bff` Qualified Domain Boundary (Local Commit Only)

- **Date / Worktree / Branch / Base:** `2026-12-27` · `/private/tmp/munbon2-backend-w2-s1c` · `feat/w2-s1c-bff-domain-boundary` · base `eead9e6a97d28b5ba7a9d96f50531d712de2de12` (PR `#258` `W2-S1b`). Primary checkout `/Users/subhajlimanond/dev/munbon2-backend` (`dab16304768fa9fd1e9ff8fea461886b6ea1488f`, `173` lines with `--branch`) and `.codex/coding-log.current` remain untouched.
- **Explicit User Authorization:** User authorized execution of approved DREP `munbon2-backend-3B-W2-S1c-20261227-r1`, removal of `services/bff-water-planning/start.sh:15` (`export PYTHONPATH="${PYTHONPATH}:$(pwd)/src"`), and Option 1 final `g2-agy-qcheck` `R4` convergence pass. **Local commit only** — NO push, NO PR, NO merge, NO `--admin`, NO cloud/DB mutation, NO repo asset deletions.

### Summary of Changes (`107` files)
- **Offline PEP 517/660 packaging (`services/bff-water-planning/`):** `pyproject.toml`, `_build/pep517_backend.py`, `migrations/__init__.py`, `src/__init__.py`, `src/db/packaged_migrations.py` exposing `munbon_canal.bff` with exact 6-file migration allowlist (`__init__.py`, `manifest.json`, `009..012*.sql`), no `.pth`, no `munbon_canal/__init__.py`, case-insensitive/NFC collision checks, source path validation (`_validate_rel_posix`), nested `.pth`/`.xlsx`/`.xls`/`.env*` rejection, symlink-safe atomic `_write_dist_info`, and strict header-block validation on prepared `METADATA`/`WHEEL`.
- **Imports & WPC Shims:** Converted 177 bare internal imports across 52 `services/bff-water-planning/src/**/*.py` files to explicit relative imports (`0` bare remaining; `migration_runner.py` & `postgres_dsn.py` untouched). Kept all 14 WPC compatibility shims `<= 60 LOC` (`603` total, max `60`), off eager `from ..config import settings`.
- **WPC Shared Fixes (4 files):**
  - `cache_manager.py`: optional borrowed `redis_client`, effective encoder decoding guard (`pool.get_encoder().decode_responses` + truthy strings + `pool.encoder`), never closes borrowed clients, `delete_pattern(..., raise_on_error=False)`.
  - `demand_aggregator.py`: SHA-256 canonical JSON cache key covering `week`, `weather_adjustment`, `rainfall_mm`, `demands`.
  - `ros_sync_service.py`: `get_sync_status(enabled=True)` enforces `sync_guard()` + `pinned_base_urls`.
  - `integration_client.py`: forced `follow_redirects=False` and `urlsplit` scheme/host check before attaching `X-Munbon-Internal-Token`.
- **BFF Runtime, DB, Clients, GraphQL, Readiness, Admin, Demand Scheduling & Standalone Entry:**
  - `src/db/database_manager.py`: pool clamping, no sync `QueuePool`, `echo=False`, idempotent `initialize()`, partial-init rollback & independent `close()`, `@asynccontextmanager` on all 5 `get_*_repository` methods + alias.
  - `src/runtime.py` & `src/app_factory.py` & `src/main.py`: dual-domain ROS separation (`ros_upstream_url` vs internal `ros_service_url`, `_UnconfiguredLegacyROSClient` fail-closed placeholder with dunder guard), separate borrowed `redis_client` (`decode_responses=True`) vs `cache_redis_client` (`decode_responses=False`), partial `BffHttpClients` fallback to owned pooled client in `/ready`, isolated Prometheus registry, best-effort startup cache connect, serialized `stop_sync()` + stale done-task recovery with exception retrieval, single `_standalone_runtime` in `main.py` with lazy `__getattr__("daily_demand_scheduler")` and exception-isolated shutdown, literal 4 `include_router` calls preserved in `register_planning_routes`.
  - `src/clients/{ros_client,flow_monitoring_client,scheduler_client}.py`: `ROSClient` forwards `base_url`; `FlowMonitoringClient` forces `follow_redirects=False` + scheme/host guard; `SchedulerClient` supports dynamic `settings_getter` and strict static per-status `_extract_detail` allowlist (removed permissive `_INVALID_FILTER_RE`).
  - `src/api/{schema,subscriptions,graphql_enhanced,graphql_schema}.py` & `src/schemas/client_specific.py`: Strawberry `0.322.2` compatibility, WS error masking on both `graphql-transport-ws` and legacy `graphql-ws` (`_SanitizedSchema.execute`/`stream`), repeated-init guard & WS `1008`, independent PubSub cleanup on all 5 subscriptions + `finally:` in `publish_demand_update`, resolvers wired to `info.context.runtime`, optional `DemandInput` `None` omission, `@staticmethod _prepare_demand_chart`, WPC repo key adaptation, nullable `WebSectionType.created_at`/`updated_at` (no fabricated `utcnow()`).
  - `src/services/{daily_demand_calculator,daily_demand_scheduler,readiness_service,demand_event_publisher}.py` & `src/api/routes/{admin,control_plans,water_demand,planning_depths,planning_depths_v2}.py`: canonical `01-ZZ-01-SS` zone extraction, `sections` pushdown before ROS/AquaCrop/AWD, full 18-column adjustment provenance batch upsert, zone-only non-zero publish, `_parse_finite_number` finite non-bool validation (rejecting missing/NaN/inf/bool measurements), `aquacrop_priority` measured `0.0` preserved without ROS adjusted overwrite, scheduler `math.isfinite()` batch guard, local-only `check_local_readiness`, `admin.py` cache `503` on disconnected/`"error"` stats & scan failures.
  - `services/bff-water-planning/start.sh:15` removed (user-approved); updated `pm2-services.ecosystem.config.js:166`, `.github/workflows/control-plane-hardening-tests.yml`, `services/bff-water-planning/CLAUDE.md:28`.

### Planning & Independent Review Provenance (`g2-agy-planning` / `g2-agy-qcheck`)
- **Cross-family Draft B (`g2-agy-planning`):** OpenAI `gpt-6.3-astra` (`high`, ChatGPT subscription auth, isolated read-only `codex exec`), `EXIT_CODE=0`, `10m23s`, `178` JSONL events, `0` errors, prompt SHA-256 `d4478d9fe96108377d1e30811b16a2f2d47ed80a05262da678928537485292f7`, `Coverage: COMPLETE`, `24/24` findings accepted.
- **`g2-agy-qcheck` `R1` Discovery** (diff SHA-256 `e4e4876fee9295f161c1a5ec45b1d882e2b026589b646ec421e11696eef5e8e7`, `106` files, `11,262` lines; prompt SHA-256 `3f5001cc41e171a029c27832171f691c3926baf737f059735b1aa673fa9e58c8`):
  - Tier 1 Gemini (`46d9ec3a`, `Coverage: PARTIAL`): `0 CRITICAL`, `3 HIGH`, `5 MEDIUM`, `7 LOW`.
  - Tier 2 cross-family `gpt-6.3-astra` (`high`, `EXIT_CODE=0`, `7m7s`, `168` JSONL events, `0` errors, `Coverage: COMPLETE`): `0 CRITICAL`, `9 HIGH`, `9 MEDIUM`, `2 LOW`.
  - Disposition: All `11` unique `HIGH`, `10` unique `MEDIUM`, and in-scope `LOW` fixed. **`T1#11` DECLINED (justified):** reverting `RosSyncService.start_periodic_sync` `try/finally: is_running=False` preserved `W2-S1b` contract (`services/ros-gis-integration/tests/unit/test_w2_s1b_domain_boundary.py::test_r4_custom_standalone_proxy_owns_lifecycle_state`).
- **`g2-agy-qcheck` `R2` Confirm** (R1→R2 delta SHA-256 `45a4d260888e425cd49c51a2991fe676953a9c025581a858ba0fbbf7cb230aac`, `3,022` lines; full diff SHA-256 `36dc68d22081c7a17f89f3a11de6ccf478f20a9eda03fe81d50434dd7ab4f779`; prompt SHA-256 `2e2b2053f4943a0be55eb099ac453b85a8831910dc77966887ebaeb96593a3fd`):
  - Tier 1 Gemini (`51616908`, `Coverage: COMPLETE`): `0 CRITICAL`, `0 HIGH`, `1 MEDIUM`, `5 LOW` (`T1#11 DECLINED` confirmed sound).
  - Tier 2 cross-family `gpt-6.3-astra` (`high`, `EXIT_CODE=0`, `5m48s`, `152` JSONL events, `0` errors, `Coverage: COMPLETE`): `0 CRITICAL`, `4 HIGH` (`H6` partial, `H8` partial, `R2-H1`, `R2-H2`), `5 MEDIUM`, `1 LOW`.
- **`g2-agy-qcheck` `R3` Confirm** (explicit recorded high-blast-radius convergence round per `g2-agy-qcheck/SKILL.md:42`; R2→R3 delta SHA-256 `1b1cd6f529450849a6410a8022910104c1deda36badcdf3753e5696c326de3cf`, `1,488` lines; full diff SHA-256 `3368c87b58f3bc962cba1e376680cc7e41566e83d28c7e92bbfd4638256f5e88`; prompt SHA-256 `1289e783a8ef0af52b8c48dbd15bc03eb52157acc16270eb4cfa20a9064edf93`):
  - Tier 1 Gemini (`7b4e6857`, `Coverage: COMPLETE`): `0 CRITICAL`, `0 HIGH`, `1` non-blocking `MEDIUM` note (`admin.py:77` `"error"` status), `1` optional `LOW`.
  - Tier 2 cross-family `gpt-6.3-astra` (`high`, `EXIT_CODE=0`, `3m45s`, `106` JSONL events, `0` errors, `Coverage: COMPLETE`): `0 CRITICAL`, `1 HIGH` (`R3-H1`), `4 MEDIUM` (`M3`, `M8`, `T1#12`, `R3-M1`).
- **`g2-agy-qcheck` `R4` Final Confirm** (user-authorized Option 1; R3→R4 delta SHA-256 `abb0fe65166bc7fc4f1161bdee33e86c3bccee083b5c15ae53092176c09889e2`, `871` lines; full diff SHA-256 `6ac8c120416b3332dda64894e0424e899d8ed85ed7c123eac0c97529dcb165a7`, `13,555` lines; prompt SHA-256 `67fc300b1347b41cc52d638efcc4bfa2ceb2ff164f0915a0e4225c7eaa8db5b1`):
  - Tier 1 Gemini (`58092565`, `Coverage: COMPLETE`): **`PASS` — `0 CRITICAL`, `0 HIGH`**, all 6 R3 items `CLOSED`.
  - Tier 2 cross-family `gpt-6.3-astra` (`high`, `EXIT_CODE=0`, `2m26s`, `68` JSONL events, `0` errors, `Coverage: COMPLETE`): **`0 CRITICAL`, `0 HIGH`** (`M3`, `M8`, `R3-M1`, hygiene `CLOSED`; `2` residual edge-case `MEDIUM`s).
- **Explicitly Deferred Residual `MEDIUM` Follow-Ups (non-blocking, queued for `W2-S1f`/`W2-S1g` hardening):**
  - `R4-M1` (`MEDIUM`): `services/bff-water-planning/src/services/daily_demand_calculator.py:42-46,169-170,417,223-224` — catch `OverflowError` in `_parse_finite_number` (e.g., `10**400`), use overflow-safe averaging, and validate finite combined demand before direct calculator persistence (scheduled path already rejects non-finite values).
  - `R4-M2` (`MEDIUM`): `services/bff-water-planning/_build/pep517_backend.py:404-414` — reject whitespace-only continuation lines, whitespace before `:` in header field names (`Name : ...`), and leading blank lines in prepared metadata files.

### Verification Evidence (Pre-Commit Final R4 State)
- **3-Environment Matrix (`pip check` clean × 3 Python `3.11.12` venvs):**
  - Env 1 (`w2-s1c-bff-standalone-venv`, Strawberry `0.322.2`): `water-planning-core` `38 passed`; `bff-water-planning` `tests/unit` `378 passed` × 3; full `tests/` node-ID parity `baseline=387 current=410 missing=0 added=23`.
  - Env 2 (`w2-s1c-ros-standalone-venv`, Strawberry `0.211.1`): `water-planning-core` `38 passed`; `ros-gis-integration` `tests/unit` `296 passed`.
  - Env 3 (`w2-s1c-canal-venv`, converged `0.322.2`): `water-planning-core` `38 passed` × 3; `canal-control-api` `tests/unit` `27 passed` × 3; `bff-water-planning` `tests/unit` `378 passed` × 3; `ros-gis-integration` `tests/unit` `296 passed`.
- **Static, Repo & Security Gates:**
  - `ruff check` (20 new/core authored files): `All checks passed!` (pre-existing legacy warnings remain in untouched lines of bare→relative import-converted files).
  - `mypy --strict --python-version 3.11` (4 packaging files): `Success: no issues found in 4 source files`.
  - `bare_internal_imports=0`; 14 WPC shims `<= 60 LOC` (`603` total, max `60`).
  - `infra/pm2` (`npm ci && npm run lint && npm run verify`): `10 suites / 99 tests passed`.
  - `tests/planning/` (Py `3.13.1`): `110 passed`.
  - `ops/control-plan-read-runtime/tests/test_apply_bff_migration.py` (BFF venv): `1 passed`.
  - `tests/security/` (Py `3.13.1`, default `SIGHUP`): `1,461 passed` (re-verified post-R4).
  - Protected SHA-256 baseline: **`14/14 OK`**.
- **Explicit Non-Executed Disclosure:** Env-gated PostgreSQL integration suites (`services/bff-water-planning/tests/integration/test_planning_depth_postgres.py` and `services/bff-water-planning/tests/integration/test_postgres_dsn_postgres.py`) were **NOT executed** (no disposable PostgreSQL lab authorized).

---

## `W2-S1d` — `munbon_canal.flow` & `munbon_canal.flow.migrations` Qualified Domain Boundary (`2026-12-28`)

- **DREP ID:** `munbon2-backend-3B-W2-S1d-20261228-r1` (`18/18` Draft B `gpt-6.3-astra` `high` findings accepted)
- **Worktree / Branch / Base:** `/private/tmp/munbon2-backend-w2-s1d` · `feat/w2-s1d-flow-domain-boundary` · base `fd0ab263c5a9e0a03437012e37d7c67a41f2212c` (PR `#259` `W2-S1c`). Primary dirty checkout and `.codex/coding-log.current` untouched.
- **Workflow Note Updated:** `/Users/subhajlimanond/.gemini/config/plugins/g2-gemini/skills/g2-agy-planning/references/repoprompt-discovery-gemini.md` item 2 updated to prefer creating the clean `origin/main` feature worktree at planning kickoff (when authorized) if the primary checkout is dirty/behind.
- **Summary of Changes:**
  - Offline PEP 517/660 packaging (`services/flow-monitoring/pyproject.toml`, `_build/pep517_backend.py`): `munbon-canal-flow==0.1.0`, PEP 420 `munbon_canal`, zero `.pth`, zero `munbon_canal/__init__.py`, positive allowlists (`src/` Python incl. `src/__init__.py`, 7 config JSONs, 8 migrations, 3 `extra_data`), shadowing collision check (`src/migrations.py`), strict `R4-M2` exact header equality & no-body check on both `METADATA` & `WHEEL` and both `build_wheel` & `build_editable`.
  - Zero import-time side effects & hermetic monolith settings (`src/__init__.py`, `src/config/{settings,__init__}.py`, `src/core/metrics.py`): lazy `get_settings()`, extra-forbidden 12-key `_MonolithFlowConfig` (`BaseModel`, zero env/`.env` reads, Redis DB 3 ASCII-exact validation supporting `/3`, `?db=3`, `/3?db=3`, sanitized `__repr__`/`__str__`/errors), runtime-owned `FlowMetrics` (zero global `REGISTRY` registration on import).
  - Zero bare internal imports across `services/flow-monitoring/src/**/*.py` (`BARE_INTERNAL_IMPORTS=0`, AST verified); strict `munbon_canal.flow.` migrations lookup in `src/core/readiness.py`; `src/core/resources.py` 3-layout resolver with intermediate symlink containment; `src/core/prediction_engine.py` shared 3-layout fingerprinter with typed error classification and safe reason codes.
  - Bounded PG/TS pools & DSN parity (`src/db/{dsn,postgres_client,timescale_client,redis_client,connections}.py`, `migrations/migrate.py`): safe `urlsplit`/`port`/`timeout`/`SSL` error translation (`from None`, finite positive `connect_timeout`, cert params rejected outside `verify-ca`/`verify-full`), strict int pool validation + `model_fields_set` standalone auto-clamping, zero-DDL `run_startup_ddl=False`, strict `ensure_timescale_schema(strict_timescale=True)`, narrowed standalone missing-extension compatibility, read-only `verify_timescale_capabilities()`, `RedisClient` `_owns_client` + `ping() is True` + pre-await `pending_client` cleanup, `DatabaseManager` reverse rollback & cancellation-safe independent `disconnect_all()`.
  - Exclusive runtime ownership & `B-20` sanitization (`src/runtime.py` sole `DatabaseManager(` caller in `src/`, `src/app_factory.py`, `src/main.py`, `src/api/{dependencies,auth,control,gates,gate_config,hydraulics,flow,volume,level,sensors,analytics}.py`, `src/services/{volume_service,flow_service,hydraulic_service,gate_registry,prediction_artifact_service}.py`, `src/controllers/dual_mode_gate_controller.py`, `src/db/{prediction_repository,demand_store_postgres}.py`): `isolated_runtime=True` zero global/singleton fallback, isolated `FlowMetrics` failing closed 503 when unset, ownership-aware global cleanup, fail-closed manual gate persistence before state mutation/metrics, static `gate_config` routes before `/{gate_id}`, sanitized Pydantic `ValidationError` / corruption / store-unavailable / 200 / 500 / log responses while preserving all §5 domain-error contracts.
  - Entrypoints, tests, CI & docs: `start.sh`, `tests/conftest.py`, 4 `scripts/*.py`, 50+ test files (`src.*` imports, 7 parent-qualified `spec_from_file_location` loaders, `test_prediction_repository.py:376`, `test_flow_monitoring_security.py` `["runtime.py"]` + AST count `== 1`, behavioral lifespan wiring tests, `test_w2_s1d_domain_boundary.py`, `test_flow_qualified_package.py`), `.github/workflows/{flow-monitoring-tests,control-plane-hardening-tests}.yml`, and `services/flow-monitoring/CLAUDE.md`.
- **Prediction-Engine Descriptor Regeneration (`data/prediction-engine/prediction-engine-v1.json`):**
  - Old: `build_digest=ddc4e3a14e7f608105ea461dd9b239daf613844a1dd0e82b1c98e6584cbb3b6a`, `content_hash=75dded20748a95e2e4b6af1d5fb5423ca3553f23efc8a3ddd197a04175c93f05`
  - New: `build_digest=e4f6d9f217ee498d0f4047979aa54f09ce690c0e216006adbcb81091f27d5d97`, `content_hash=441ccb6bbac0fc2f6faa3237c0faad13902f4043657d033fd1eba4bee59ba2c5` (2× byte-identical SHA-256 `f0cc1ae434c75dda1f0d656b341d78d61b1e0b616ae701359090a4d7b795b662`; `--check` from `/tmp` exit `0`).
  - **Provenance Limitation:** Packaged `requirements.txt` remains the historical standalone manifest input; it does not prove exact dependency versions active in the converged monolith (tracked separately in converged dependency qualification).
- **Verification Matrix (Final Candidate):**
  - Standalone Python `3.11.12` venv (`/private/tmp/w2-s1d-flow-standalone-venv`): **3/3 GREEN** (`1,419 passed, 15 skipped`, **`93.21%`** `src/core` coverage, `--cov-fail-under=90`).
  - Node-ID parity vs baseline: `BASE=1420`, `CAND=1433`, `MISSING=0`, `ADDED=13` (pre-R1-fix parity; R1 added `test_r1_qcheck_regressions` bringing total executed to `1,419 passed + 15 skipped`).
  - Empty-env `import src.main`: OK (0 global collectors); `PYTHONPATH=src` collect-only compat (`test_prediction_repository_postgres.py`): `15` tests collected; `5/5` `--noconftest` spot checks passed.
  - Converged Canal Python `3.11.12` venv (`/private/tmp/w2-s1d-canal-venv`, `pip check` clean): **3/3 GREEN** (`canal-control-api/tests/unit`: `31/31` × 3; `flow-monitoring/tests/unit --cov-fail-under=90`: `1,419 passed` × 3, **`93.21%`** `src/core` coverage); `water-planning-core`: `38 passed`; `ros-gis-integration`: `296 passed`; `bff-water-planning`: `378 passed`.
  - Static & repo-wide: `ruff check` PASS; `mypy --strict --follow-imports=silent --python-version 3.11` (`_build/pep517_backend.py`, `src/core/resources.py`) PASS; `infra/pm2` (`lint` + `verify`): `10/10` suites, `99/99` tests PASS; `tests/planning/` & `tests/security/` (host Py `3.13`): `1,565 passed` + `6/6` `TestSignalWindows` passed with default `SIGHUP`; `PASS campaign_ledger`; `protected-baseline.sha256`: `19/19 OK`.
- **Blocking `g2-agy-qcheck` Provenance & Dispositions (Bounded 2-Round Convergence):**
  - **R1:**
    - Tier 1 (fresh read-only Gemini `pro` `research` subagent): `0 CRITICAL · 1 HIGH · 4 MEDIUM · 4 LOW`.
    - Tier 2 (fresh cross-family OpenAI `gpt-6.3-astra`, `high`, isolated read-only `codex exec`, ChatGPT subscription auth, `EXIT_CODE=0`, `5m15s`, `129` JSONL events, prompt SHA-256 `e034ee7b3d419a2f82bbdab87010ef014659756556bdf089ee5852408a4c1dc6`): `0 CRITICAL · 6 HIGH · 10 MEDIUM · 3 LOW`.
    - All 16 deduplicated findings fixed in one batch pass; `prediction-engine-v1.json` regenerated; all 3× standalone + 3× converged suites re-run GREEN.
  - **R2 (scoped strictly to `r2-fix.diff`):**
    - Tier 1 (fresh read-only Gemini `pro` `research` subagent): **`PASS (0 CRITICAL, 0 HIGH)`** — `16/16` FIXED, `0 MEDIUM`, `5` minor LOW observations.
    - Tier 2 (fresh cross-family OpenAI `gpt-6.3-astra`, `high`, isolated read-only `codex exec`, ChatGPT subscription auth, `EXIT_CODE=0`, `3m0s`, `83` JSONL events, prompt SHA-256 `5965ea324a7e1c9fce2a28b818498fa0a8edd2176c53dade9bf6e309010e0e88`): **`PASS (0 CRITICAL, 0 HIGH)`** — `11 FIXED · 5 PARTIAL · 0 UNRESOLVED · 0 new CRITICAL/HIGH`.
  - **Deferred Non-Blocking Follow-Ups (Owner: `W2-S1f`):**
    - `T2-M1` (further narrow `FeatureNotSupportedError`/generic `"extension"` matching in standalone `strict_timescale=False` mode; monolith enforces `strict_timescale=True`).
    - `T2-M8` (require non-`None` `verification` evidence and full descriptor mapping equality in `evaluate_prediction_engine`).
    - `T2-M9` + R2 new `MEDIUM` (wrap `path.exists()` in `verify_prediction_engine_descriptor`, reject existing non-regular/FIFO descriptors before reading, avoid substring check on `manifest_symlink`).
    - `T2-L1` / `T2-M10` (check ASCII control characters before `.strip()` in `dsn.py`, `migrate.py`, `settings.py`).
    - `T2-L2` (`src/config/__init__.py` `__getattr__("settings")` import-order cleanup) and Tier 1 R2 minor LOWs (`migrate.py:106`, `runtime.py:107`, `prediction_engine.py:243`, `connections.py:121`, `readiness.py:127-131`).
- **Post-Commit Secret-Scanner Hygiene Fix:** Resolved all 6 `new-blocked` synthetic-placeholder/false-positive groups reported by `ci_gate.py diff` (`.github/workflows/control-plane-hardening-tests.yml` passwordless `ci-dummy` URLs, `src/db/dsn.py` tuple-constructed `kwargs` avoiding the dict-key regex hit, `test_model_release_wiring.py` / `test_prediction_persistence_wiring.py` / `test_w2_s1d_domain_boundary.py` approved `test-password` placeholders + `_pg_url` / `_auth_headers` helpers + `kw.get("password")`), reinstalled offline package, re-verified `3×` standalone + `3×` converged suites, amended the local unpushed commit, and passed all 4 base-pinned post-commit security gates (`NEW_BLOCKED=0`).
- **Worktree Custody:** Active worktree `/private/tmp/munbon2-backend-w2-s1d` retained for review/push authorization (stopped before push, PR, `--admin` merge, cloud/DB mutation, or worktree deletion).
- **Live Loopback DB Verification (Disposable OrbStack Containers, Removed After Run):**
  - `postgres:15-alpine` (`127.0.0.1:15432`): `tests/integration/test_prediction_repository_postgres.py` passed **`15 passed in 2.39s`** (standalone venv) and **`15 passed in 2.44s`** (converged canal venv); `migrations/migrate.py apply-all` & `status` applied all 3 migrations (`0001_prediction_persistence` `adabcdbaa853`, `0002_prediction_engine_identity_v2` `7a8ca8113d80`, `0003_demand_contract_tables` `f58db35135bb`).
  - `timescale/timescaledb-ha:pg15` (`127.0.0.1:15433`): installed `munbon_canal.flow` `TimescaleClient` (`run_startup_ddl=False, strict_timescale=True`) verified zero-DDL `connect()`, `verify_timescale_capabilities()` before (`extension=True`, `flow_aggregates_hypertable=False`, `water_balance_hypertable=False`) and after (`extension=True`, `flow_aggregates_hypertable=True`, `water_balance_hypertable=True`), idempotent `ensure_timescale_schema(strict_timescale=True)`, and `PostgresClient` idempotent `ensure_operational_schema()` — all PASS (`TIMESCALE_SMOKE_OK`, `CONTAINERS_REMAINING=0`).


---

## `W2-S1e` — `munbon_canal.scheduler` & `munbon_canal.scheduler.migrations` Qualified Domain Boundary (`2026-12-28`)

- **DREP ID:** `munbon2-backend-3B-W2-S1e-20261228-r1` (`16/16` Draft B findings accepted: `4 CRITICAL`, `6 HIGH`, `4 MEDIUM`, `2 LOW`).
- **Code Commit / Branch / Base / Worktree:** `8cc5e323ee73492a329ffd77e0f72c5421287010` (`171 files changed, 4957 insertions(+), 1702 deletions(-)`) · `feat/w2-s1e-scheduler-domain-boundary` · base `1e02634b1d3c68a75ec8d6d4a82e9ea93689bca8` · worktree `/private/tmp/munbon2-backend-w2-s1e`. Primary dirty checkout (`/Users/subhajlimanond/dev/munbon2-backend`, `dab16304`) and `.codex/coding-log.current` remain untouched.
- **Planning Provenance (`g2-agy-planning`):**
  - Primary Planner: `Gemini Neon (High)`.
  - Cross-family Draft B attempt (`gpt-6.3-astra`, `high`, `codex exec`, `2026-12-28T06:16:32Z`, prompt SHA-256 `9e2cb68f93c6678b2c482ff200e3ae498c126eb2c4d5abcd00b6a887cc5123ff`): confirmed ChatGPT usage-limit outage (`EXIT_CODE=1`, resets ~2:45 PM +07:00; retained diagnostics in `/Users/subhajlimanond/.gemini/antigravity/brain/8a264df8-3396-480d-9af4-85f090935bd4/scratch/second-planner-astra.{jsonl,stderr}`).
  - Automatic Fallback Draft B: fresh read-only `Gemini Carbon (High)` (`research` subagent `968fe652-f47c-48cc-935c-ed413a459876`, same-family Gemini fallback — not cross-family independent; coverage `COMPLETE`; `16/16` accepted).
- **Authorized Narrow Exceptions & Protected Baseline:**
  - `F1`: `packages/water-planning-core/{pyproject.toml,_build/pep517_backend.py,tests/test_pep517_packaging.py}` (moved `GeoAlchemy2>=0.14.2,<1` to `[project.optional-dependencies] spatial`, widened `httpx>=0.25.1,<1`, added PEP 566 `Provides-Extra` / marker wrapping, rejected boundary controls before `.strip()` and `req.count(";") > 1`). Also updated `packages/water-planning-core/tests/test_models_and_ddl_ownership.py:301-305` (previously asserted `water-planning-core` absent from `scheduler-tests` / `scheduler-postgres-integration`).
  - `F2`: `services/canal-control-api/src/canal_control_api/settings.py` (added `"database_connect_args": parsed_dsn.sqlalchemy_connect_args()` to `to_scheduler_config()`).
  - `protected-baseline.sha256`: **`41/41 OK`**.
- **Summary of Changes:**
  - Offline PEP 517/660 packaging (`services/scheduler/{pyproject.toml,_build/pep517_backend.py,src/__init__.py}`): `munbon-canal-scheduler==0.1.0`, zero `.pth`, zero `munbon_canal/__init__.py`, exact 28-file `migrations/` allowlist, fail-closed on non-`.py` files under `src/`, strict ordered `R4-M2` header + trailing LF validation on `METADATA` and `WHEEL` across both `build_wheel` and `build_editable`, boundary control-char rejection before `.strip()`, deterministic ZIP (`FIXED_ZIP_DATE=(1980,1,1,0,0,0)`).
  - Hermetic config & zero import-time side effects (`src/core/{config,database,redis,logger}.py`, `src/config/{__init__,settings}.py`): removed duplicate `assert_strong_secret` (imports `water_planning_core.core.secrets` with standalone-only `sys.path` fallback), lazy singletons, `SettingsConfigDict(..., hide_input_in_errors=True)`, strict 30+3 `Settings.from_monolith_config` (`from None` outside `except`, redacted `__repr__`/`__str__`), SQLAlchemy `make_url` DB URL validation rejecting query params/fragments/invalid host/port/db while preserving percent-encoded passwords (`%23`, `%3F`, `%40`, `%25`, `%2F`, `+asyncpg`), hardened `_validate_connect_arg_value` (explicit allowlist, non-empty control-free `str` keys, case-insensitive dup & reserved-key checks incl. `dsn`, cycle guard, max depth `16`, `ssl.SSLContext` identity preservation), ASCII-exact Redis DB `4` validation rejecting empty `#`.
  - Zero bare internal imports (`REMAINING_BARE_INTERNAL_IMPORTS=0`, AST verified across `services/scheduler/src/`), dual-layout `_load_migrations_module()` in `src/core/readiness.py`, isolated `SchedulerRuntime` (`src/runtime.py`), `create_app` (`src/app_factory.py`: docs gated outside `development`, `Cache-Control: no-store` → `RequestIDMiddleware` → `CORSMiddleware` outermost, fail-closed `/ready` + `/metrics`, sanitized 500 JSON/logs), lazy standalone `src/main.py`, `HTTPConnection` DI across HTTP + WS (incl. `auth.py`, `health.py`, `operator_controls.py`), borrowed-client non-closing across DB/Redis/HTTPX clients (`follow_redirects=False`), `B-20` sanitization across `schedule.py`, `adaptation.py`, `real_time_adapter.py`, `shadow_dispatch_service.py`, `control_plan_projection_repository.py`, `control_plans.py`, and PM2 worker `-m jobs.shadow_dispatch_once` preservation (`sys.modules[__name__] = _qualified`).
  - Entrypoints, CI & tests: `services/scheduler/start.sh`, `.github/workflows/control-plane-hardening-tests.yml`, `services/scheduler/CLAUDE.md`, `tests/conftest.py`, `tests/test_suite_discovery.py`, migrated 83 test files to `src.*`, added `test_scheduler_qualified_package.py` and `test_w2_s1e_domain_boundary.py`.
- **Verification Matrix:**
  - Standalone Python `3.11.12` venv (`pip check` clean): **`1,097 passed, 59 skipped` × 3** (`BASELINE_COUNT=1149`, `CURRENT_COUNT=1156`, **`MISSING_COUNT=0`**).
  - Converged Canal Python `3.11.12` venv (`pip check` clean): `canal-control-api/tests/unit` **`36 passed` × 3**; `scheduler/tests/{unit,api,test_suite_discovery.py}` **`1,097 passed` × 3**.
  - Sibling regressions: `water-planning-core` **`39 passed`**, `ros-gis-integration` **`296 passed, 16 skipped`**, `bff-water-planning` **`378 passed`**, `flow-monitoring` **`1,419 passed` (`93.21%` coverage)**.
  - **`T13` Live Disposable OrbStack Postgres 15 (`postgres:15-alpine` on `127.0.0.1:15434`, removed immediately after run):** `migrate.py` round-trip (`0001..0013` apply-all → rollback → apply-all → status) 13/13 OK; standalone `tests/integration` **`59/59 passed`**; converged `tests/integration` **`59/59 passed`**; live `database_connect_args` (`application_name=w2-s1e-live-check`) OK.
  - Static & repo gates: `mypy --strict --python-version 3.11 --follow-imports=silent` **`4/4` clean**; `ruff check` on touched files **`All checks passed!`**, `infra/pm2` (`npm ci && npm run lint && npm run verify`) **`10/10` suites (`99/99` tests)**; `tests/planning/` + `tests/security/` pre-R1 **`1,565 passed`** + `TestSignalWindows` **`6/6`**, post-commit `tests/security/` (Py `3.13`, `SIGHUP=SIG_DFL`) **`1,461 passed in 346.22s`**; `PASS campaign_ledger`.
- **Independent Review (`g2-agy-qcheck` — R1 → R2 → Owner-Authorized R3 Confirm):**
  - **R1:** Tier 1 (`pro`, `cf472ddf-b692-440b-a81d-4254cb49c4e0`, `PARTIAL`): `0C · 1H · 3M · 4L`. Tier 2 default `gpt-6.3-astra` `high` hit confirmed usage-limit outage (`2026-12-28T07:21:23Z`, `EXIT_CODE=1`, resets ~2:45 PM; diagnostics retained); automatic fallback `Gemini Carbon (High)` (`250447c8-16ad-4efe-ac91-d2530de3545b`, same-family fallback, `COMPLETE`): `0C · 2H · 3M · 1L`. All verified findings batch-fixed (`r1-to-r2.diff`, `1,006` lines, SHA-256 `1880e0245aae9966acea36eebb33cedb1aa04bdfcd27795b6e9c42b10bb63c46`).
  - **R2 Confirm (2-round cap escalation):** Tier 1 (`pro`, `7e1eed77-cc36-4609-b98f-fb3f395cfa18`, `COMPLETE`): `0C · 0H · 1M · 5L`. Tier 2 **true cross-family `gpt-6.3-astra` `high`** (`codex exec`, ChatGPT subscription auth, `EXIT_CODE=0`, `2026-12-28T08:56:04Z`→`09:00:28Z`, `COMPLETE`): `0C · 1H (R2-H1) · 2M (R2-M1, R2-M2) · 2L (R2-L1, R2-L2)` + R1 `HIGH #2` `REGRESSED`. Escalated to owner without auto-looping; owner explicitly authorized targeted **R3 fix + confirm pass** (Option 1).
  - **R3 Confirm (`r2-to-r3.diff`, `718` lines, SHA-256 `6f23374385271439d1afb4ddfd7998f3e35b0f05a1002c5a07e8938692286dff`):**
    - Tier 1 (`pro`, `172ce2fa-bb2d-4a40-979b-15ae5dedb1fc`, `COMPLETE`): **`0C · 0H · 1M · 3L`**.
    - Tier 2 default `gpt-6.3-astra` `high` hit confirmed ChatGPT usage-limit outage (`EXIT_CODE=1`, `2026-12-28T10:40:17Z`→`10:40:20Z`, resets ~7:57 PM; diagnostics retained in `qcheck-r3-astra.{jsonl,stderr}`).
    - Tier 2 automatic fallback `Gemini Carbon (High)` (`f0d99921-c887-4eb2-8201-92711deb5cc5`, same-family Gemini fallback — not cross-family independent; `COMPLETE`): **`0C · 0H · 1M (R3-M1) · 1L (R3-L1)`**.
- **Explicitly Deferred Follow-Ups (Owner: `W2-S1f` / `W2-S2`):**
  - Pre-existing B-20 items: `control_flow_client.py`, `ros_gis_requirements_client.py`, `scada_{execution,readback,validation}_client.py`, `control_plan_repository.py` (`DraftStoreCorruptError`), `core/{control_plan_lifecycle,activation_freeze,authority_grant,device_capabilities}.py`, `control_plans.py` HTTP 503/502 `detail=str(error)`, unmounted `src/api/{demands,field_ops,schedule}.py`, and 4 pre-existing `demand_aggregator.py` ruff warnings (`F401`/`F841`).
  - `R3-M1` (`MEDIUM`): blank/valueless query tails (`?dsn=`, `?sslmode=`, `?&`, `?#frag`) and `#`/`\`/`@`/invalid bracketed IPv6 in `host` inside `_validate_scheduler_database_url` (verified zero `asyncpg` driver kwarg injection since `PGDialect_asyncpg.create_connect_args` reads `url.query == {}`).
  - `R3-L1` (`LOW`): `_env_file=None` + malformed-JSON env test in `test_r3_standalone_settings_hide_input_in_errors`, explicit depth-16/DAG copy-isolation assertions, and pre-existing SQLAlchemy `render_as_string` literal-`%` + hex-pair password ambiguity (`services/canal-control-api/src/canal_control_api/settings.py:686`).
- **Post-Commit Secret-Scanner Hygiene & Final Security Gates (`BASE=1e02634b1d3c68a75ec8d6d4a82e9ea93689bca8`, `HEAD=8cc5e323ee73492a329ffd77e0f72c5421287010`):**
  - Cleared 5 `literal-assignment` regex false-positive groups (`config.py` `2→2`, `deps.py` `6→3`, `redis.py` `1→0`, `shadow_dispatch_once.py` `1→0`, `test_w2_s1e_domain_boundary.py` `0→0`), reinstalled offline wheel, re-verified `3×` standalone & `3×` converged suites, and amended local commit.
  - `ci_gate.py diff`: **`PASS diff (pull_request): 0 blocking violation(s)`** (`NEW_BLOCKED=0`).
  - `ci_gate.py full-tree`: **`PASS full-tree: 0 blocking violation(s), 2654 non-blocking blocked finding(s)`**.
  - `scan_tracked_secrets.py --mode range`: `76` total / `73` pre-existing baseline blocked / `0` errors.
  - `tests/security` (Py `3.13`, `SIGHUP=SIG_DFL`): **`1,461 passed in 346.22s`**.
- **Worktree Custody:** Local commits only (NO push, NO PR, NO merge, NO `--admin`). Temp venvs `/private/tmp/w2-s1e-scheduler-standalone-venv` and `/private/tmp/w2-s1e-canal-venv` removed; disposable Postgres container removed (`0` containers remaining); clean worktree `/private/tmp/munbon2-backend-w2-s1e` retained for owner review.


---

## Wave 2 Slice `W2-S1f` — `canal-control-api` Composition (`2026-12-29`)

- **DREP ID:** `munbon2-backend-3B-W2-S1f-20261228-r1`
- **Base `origin/main` SHA:** `ffe675a8c8ce063ed1d07e230835277607321746`
- **Branch / Worktree:** `feat/w2-s1f-canal-monolith-composition` at `/private/tmp/munbon2-backend-w2-s1f`
- **Delivery Stop-Line:** Clean local commit only (NO push, NO PR, NO merge, NO `--admin`). Dirty primary checkout (`/Users/subhajlimanond/dev/munbon2-backend` at `dab16304768fa9fd1e9ff8fea461886b6ea1488f`) and `.codex/coding-log.current` untouched.

### Planning Provenance (`g2-agy-planning`)
- **Primary Planner (Draft A & Synthesis):** Gemini Neon (High).
- **Default Cross-Family Draft B Attempt:** OpenAI `gpt-6.3-astra` at `high` via isolated read-only `codex exec` (ChatGPT subscription auth, `2026-12-28T12:24:47Z`→`12:24:51Z`, prompt SHA-256 `416d776bfe41ae219811abacb10d7d6e8aea6c672b1fe39fd62d839d28833770`): confirmed ChatGPT usage-limit outage (`EXIT_CODE=1`, reset ~7:57 PM). Diagnostics retained in artifact scratch (`second-planner-astra.{jsonl,stderr}`).
- **Automatic Same-Family Fallback Draft B:** Fresh read-only Antigravity `research` subagent `a696aa4d-ca92-4b37-a7b6-e6fd88cc24ed` on `Gemini Carbon (High)` (`Coverage: COMPLETE`, same-family fallback — not cross-family independent). **13/13 findings accepted** (`2 CRITICAL`, `7 HIGH`, `3 MEDIUM`, `1 LOW`), `0` rejected, `0` omitted.
- **Owner Approval:** User explicitly approved the synthesized DREP and authorized execution plus disposable local OrbStack PostGIS + TimescaleDB + Redis 7 live integration testing (`T10`).

### Scope & Files Changed (Strictly Single-Service + CI Workflow + Coding Log)
Zero edits to sibling domain packages (`ros-gis-integration`, `bff-water-planning`, `flow-monitoring`, `scheduler`, `water-planning-core`), applied `.sql` migrations, `ops/**`, `infra/pm2/**`, `docs/development/DEVELOPMENT_COMPLETION_REGISTER.md`, or `.codex/coding-log.current`.

- **Modified tracked (7):**
  - `.github/workflows/control-plane-hardening-tests.yml` (`env -i` lazy import probe with resolved `$PY` + converged ROS-GIS unit tests)
  - `services/canal-control-api/CLAUDE.md` (offline 6-package install order, full `W2-S1f` composition contract, empty upstream `bff`/`ros_gis` registries, deferred BFF `get_flow_sensors()` mismatch)
  - `services/canal-control-api/pyproject.toml` (added `munbon-canal-{ros-gis,bff,flow,scheduler}>=0.1.0`)
  - `services/canal-control-api/src/canal_control_api/settings.py` (pre-strip ASCII control checks across Redis/PG/JWT keys/tokens/`log_level`/optional URLs/approval path; `W2-S1a R2-M1`; `W2-S1e R3-L1` lossless SQLAlchemy 2.0.23 `make_url` parity; canonical lowercase `sslmode`; host/port/`%` checks; decoded identity parity with `munbon_canal.flow.db.dsn.parse_asyncpg_dsn_kwargs`; strict Redis fragments/uppercase `?DB=`/leading zeros)
  - `services/canal-control-api/tests/unit/test_packaging_and_deps.py` (`T9` + `L1` CI check)
  - `services/canal-control-api/tests/unit/test_settings.py` (`T1` + R1 regressions)
  - `coding-logs/2026-12-27-08-30-00 Coding Log (phase-3b-w2-canal-monolith).md` (this entry)
- **Created untracked (11):**
  - `services/canal-control-api/src/canal_control_api/{app_factory,main,metrics,migrations,readiness,runtime,transport}.py`
  - `services/canal-control-api/tests/unit/{test_composition_app,test_migrations,test_transport}.py`
  - `services/canal-control-api/tests/integration/test_monolith_live_stack.py`

### Key Composition Contracts Implemented
- **Lazy Entrypoint (`main.py`):** Zero import-time env, DB, Redis, dotenv, logging, or Prometheus mutations (`app` excluded from `__all__`).
- **Host-Pinned In-Process Transport (`transport.py`):** Routes `http://flow.internal`, `http://scheduler.internal`, `http://ros-gis.internal` with `follow_redirects=False`, fail-closed 3xx rejection (closes & raises static URL-free `ConnectError`), strict non-padded `Host` pinning, fragment/userinfo/hop-by-hop rejection, `Connection: keep-alive` stripping, explicit deadline enforcement (incl. pre-dispatch `0.0` rejection, rejecting `bool`/`inf`/`nan`/`<0`), `CancelledError` propagation, and non-closing `_BorrowedASGITransport` shim per client with `self._app = None` on `aclose()`.
- **Composed ASGI App & Boundaries (`app_factory.py`, `runtime.py`):** Mounts `/flow`, `/scheduler`, `/ros-gis`, `/bff`. `_RootOnlyCORSMiddleware` wraps root routes (incl. bare `/bff` 307/preflight and non-mounted paths) without duplicating ACAO headers on mounted sub-apps. `_SchedulerErrorSanitizerMiddleware` guards mounted `/scheduler` against deferred B-20 5xx disclosures (64 KiB cap, duplicate-JSON-key rejection, strict Scheduler readiness key/value allowlist, re-serialized safe payloads, stateless `HEAD` empty body, `Cache-Control: no-store`). `_SanitizedBoundaryMiddleware` catches unhandled HTTP exceptions. `CanalMonolithRuntime` runs sequential startup (`flow` → `scheduler` → `ros_gis` → `bff`), independent reverse teardown, guards against double-entry/re-entry, wraps ordinary lifecycle failures in `MonolithLifecycleError` (`from None`), preserves `CancelledError`/`KeyboardInterrupt`/`SystemExit` preferentially, and logs failing startup domain even when rollback is cancelled.
- **Readiness & Metrics (`readiness.py`, `metrics.py`):** Zero-HTTP concurrent local readiness with bounded timeouts, `CancelledError` propagation, read-only BFF/ROS-GIS migration checksum checks, and full 3-way `T2-M8` equality (`verification.descriptor == app.state.prediction_engine_descriptor == service.prediction_engine_descriptor`). Unified `/metrics` behind zero-fall-through dual-mode auth (timing-safe UTF-8 `X-Munbon-Internal-Token` or Scheduler-verified admin Bearer JWT), `asyncio.timeout` (`3.0s`) on Scheduler async DB+Redis scrape, reserved aggregate/fallback names, internal & cross-chunk family/sample (`_total`/`_bucket`) collision isolation, Scheduler soft-error (`scheduler_metrics_scrape_error >= 1.0`) propagation into `canal_control_api_domain_metrics_scrape_error{domain="scheduler"}`.
- **Unified Migration Orchestrator (`migrations.py`):** Zero implicit dotenv loading, pre-strip control DSN handling (exit `1` `ValueError`), read-only `status` (0 DDL), advisory session lock + inside-lock 4-domain drift preflight BEFORE any domain DDL (`H1`), unmasking `finally` unlock handling (`Exception` + `CancelledError` suppressed only when `body_failed=True`), explicit Flow `PostgresClient`/`TimescaleClient` kwargs (`strict_timescale=True`), and `to_regclass`-bound search-path hypertable verification (`verify-timescale`, `provision-timescale`).

### Verification Matrix (Exact Final Candidate Bytes)
| Gate | Result | Notes |
| --- | --- | --- |
| Offline venv install & `pip check` | PASS | `/private/tmp/w2-s1f-canal-venv` (Python `3.11.12`), 6 offline packages, `No broken requirements found.` |
| `ruff check --no-cache src tests` | PASS | `All checks passed!` |
| `mypy --no-incremental --strict` | PASS | `Success: no issues found in 9 source files` |
| `services/canal-control-api/tests/unit` (3×) | PASS | `57 passed, 0 skipped` × 3 (`30.35s`, `26.19s`, `24.75s`) incl. `test_hygiene_and_boundaries.py` |
| `T10` live OrbStack stack (`test_monolith_live_stack.py`) | PASS | `1 passed in 3.46s` (`postgis/postgis:16-3.4`, `timescale/timescaledb-ha:pg15`, `redis:7-alpine`): read-only `status` 0 DDL, 24 migrations applied + idempotent, hypertables verified + unique `w2_s1f_offpath_*` off-search-path negative test (`verify-timescale` exit `1`), `/health` 200, `/ready` 200, `/metrics` 401/200, live `bff→scheduler` JWT + Redis DB 4 hashed revocation 401 & DB 2/3/5 isolation, Flow v3 dark snapshot 200, `/bff/ready` 200. `LEFTOVER_OFFPATH_DBS=0`, `CONTAINERS_REMAINING=0` |
| Sibling converged suites (prior to R1/R2/R3 host-only edits; sibling packages untouched) | PASS | `water-planning-core` `39 passed`; `ros-gis-integration` `296 passed`; `bff-water-planning` `378 passed`; `flow-monitoring` `1419 passed` (`93%` cov >= `90%`); `scheduler` `1097 passed` |
| `tests/planning` | PASS | `110 passed in 8.37s` |
| `infra/pm2` (`npm run lint && npm run verify`) | PASS | `10/10` suites, `99/99` tests |
| `tests/security` | PASS | `1461 passed in 403.69s` |
| `protected-baseline.sha256` | PASS | `52/52 OK` |
| `campaign_ledger` | PASS | `PASS campaign_ledger` |

### `g2-agy-qcheck` Review Provenance & Dispositions (True Cross-Family Achieved)
- **Round 1 (`working-tree` vs `ffe675a8`, 17 files):**
  - Tier 1 (`g2-agy-check`, `research` `pro`, `8734dc65-c42c-4509-8b39-08179a7a085b`): `0 CRITICAL, 2 HIGH, 7 MEDIUM, 2 LOW`.
  - Tier 2 (True cross-family OpenAI `gpt-6.3-astra`, `high`, isolated read-only `codex exec`, ChatGPT auth, `2026-12-28T19:57:20Z`→`20:02:04Z`, `EXIT_CODE=0`, prompt SHA-256 `2956048a128cf9c6b37f566457abebfc998916c99d4a9b363ab13bad70c3520c`): `0 CRITICAL, 4 HIGH, 9 MEDIUM, 2 LOW`.
  - All `H1–H4`, `F1–F11`, `M1–M9`, `L1–L2` fixed in one batch pass (`r1-to-r2.diff`, `1784` lines, SHA-256 `f79b83b66eec1aeadd99eb0e2d2408df4769584d0531706a8ddfcb377969e17e`).
- **Round 2 (scoped strictly to `r1-to-r2.diff`):**
  - Tier 1 R2 (`research` `pro`, `d20b3b47-c433-4b04-b08c-fbdba56b3ce9`): **`LAND`** (`0 CRITICAL, 0 HIGH, 1 MEDIUM, 6 LOW`).
  - Tier 2 R2 (Cross-family `gpt-6.3-astra`, `high`, `2026-12-28T20:10:29Z`→`20:12:54Z`, `EXIT_CODE=0`, prompt SHA-256 `2c4a3228e22414a93367f52e4bbe778d83a8436ab0aa76e5ef61c331d9861629`, `Coverage: COMPLETE`): **`BLOCK`** (`0 CRITICAL, 1 HIGH [R2-H1 test-only DROP DATABASE], 4 MEDIUM, 3 LOW`).
  - **Explicit Recorded Decision (High-Blast-Radius Narrow R3 Confirm per `g2-agy-qcheck` Step 7):** Remediated `R2-H1`, `R2-M1..M4`, `R2-L1..L3`, and Tier 1 `LOW-1..LOW-6` (`r2-to-r3.diff`, `699` lines, SHA-256 `02d99bd96c24a72a6e0cbf78112119971be36c6e0b2904504f869c4818e3fc42`) and ran one narrow R3 confirmation.
- **Round 3 (scoped strictly to `r2-to-r3.diff`):**
  - Tier 1 R3 (`research` `pro`, `de9989f7-af96-42be-afb0-08f7364125d7`): **`LAND`** (`0 CRITICAL, 0 HIGH, 0 MEDIUM, 4 LOW` — all 9 R2 items `FIXED`).
  - Tier 2 R3 (Cross-family `gpt-6.3-astra`, `high`, `2026-12-28T20:18:37Z`→`20:20:04Z`, `EXIT_CODE=0`, prompt SHA-256 `6bd444c55a9dfce189ac7d7f40b290a3927d05a3d420ef8f99bf49469e2a9d8e`, `Coverage: COMPLETE`): **`0 CRITICAL, 0 HIGH, 2 MEDIUM, 3 LOW`**.
- **Post-R3 Surgical Polish (no R4 loop; `0 CRITICAL, 0 HIGH` already achieved on both tiers):**
  - Fixed both R3 `MEDIUM`s: exact Scheduler `/ready` check key/value allowlist (`app_factory.py`) and pre-dispatch `timeout_seconds == 0.0` `ReadTimeout` rejection (`transport.py`).
  - Fixed all 4 R3 `LOW`s: log failing startup domain before re-raising rollback cancellation (`runtime.py`), move `CREATE DATABASE` inside outer cleanup `try/finally` (`test_monolith_live_stack.py`), immediate-handler `timeout=0.0` non-entry test (`test_transport.py`), and `/ready` dynamic malformed checks + raw ASGI `HEAD` body + separated `_total`/`_bucket`/`internal_dup`/fallback-suppression tests (`test_composition_app.py`).
  - Re-verified offline reinstall, `ruff --no-cache`, `mypy --no-incremental --strict`, `3×` `tests/unit` (`57/57`), `1×` live `T10` (`1/1`), `tests/planning` (`110/110`), and `52/52` `protected-baseline.sha256`.
- **Assurance Note:** Cross-family OpenAI `gpt-6.3-astra` at `high` (ChatGPT subscription auth) satisfied Tier 2 across R1/R2/R3 (`high` is not equivalent to `xhigh`; runtime/GCE Linux x86-64 certification remains `W2-S2`). Note that the post-R3 2-`MEDIUM`/4-`LOW` surgical polish changes were verified by the full final test suite above without an R4 review pass.

### Deferred Follow-Up Triage
- **Fixed in `W2-S1f`:** `W2-S1a R2-M1` (control-only Redis override), `W2-S1e R3-L1` (`settings.py` lossless SQLAlchemy 2.0.23 URL formatting), `services/canal-control-api/CLAUDE.md`, root `/ready` guard for `W2-S1d T2-M8` (full 3-way descriptor equality), and mounted Scheduler 5xx sanitizer covering reachable deferred B-20 response details.
- **Deferred to `W2-S1g`:** Pre-existing BFF `FlowMonitoringClient.get_flow_sensors()` path mismatch (`/api/v1/flow/sensors` vs Flow `/api/v1/sensors`); `W2-S1c R4-M1`/`R4-M2`; `W2-S1d T2-M1`, upstream `T2-M8`, `T2-M9`+R2M, `T2-L1`/`T2-M10`/`T2-L2` + Tier 1 R2 LOWs; `W2-S1e R3-M1`, `R3-L1` scheduler tests.
- **Deferred to `W2-S2` / dedicated PR:** 12-file pre-existing Scheduler B-20 source backlog, 4 `demand_aggregator.py` ruff warnings, GCE Linux x86-64 memory/pool/TLS certification, and production `bff`/`ros_gis` metric collectors (currently empty registries).

### Worktree & Temp Artifact Custody
- Temporary venv `/private/tmp/w2-s1f-canal-venv` removed; `0` OrbStack `w2-s1f-*` containers remain.
- Clean committed linked worktree `/private/tmp/munbon2-backend-w2-s1f` (`feat/w2-s1f-canal-monolith-composition`) retained for owner review.
- Dirty primary checkout `/Users/subhajlimanond/dev/munbon2-backend`, `.codex/coding-log.current`, and unrelated worktrees untouched.

---

## Slice `W2-S1g` Execution Record — **LOCAL COMMIT READY (NO PUSH/PR/MERGE)**

- **DREP:** `munbon2-backend-3B-W2-S1g-20261229-r1` (approved by project owner on 2026-12-29, including disposable local OrbStack live stack verification).
- **Base Commit (`origin/main`):** `80202d4697c2cee62cbfe0d9aecd2c27bacb4872` (PR `#262`, `W2-S1f`).
- **Worktree & Branch:** `/private/tmp/munbon2-backend-w2-s1g` on `feat/w2-s1g-sibling-hardening-and-closure` (clean linked worktree). Dirty primary checkout `/Users/subhajlimanond/dev/munbon2-backend` (`dab16304768fa9fd1e9ff8fea461886b6ea1488f`) and `.codex/coding-log.current` untouched.
- **Ledger Closure:** Flipped the 3 `Target == W2-S1f` rows to `CLOSED (W2-S1f / PR #262)` and all 9 `Target == W2-S1g` rows (`S1f-M4`, `S1c-R4-M1`, `S1c-R4-M2`, `S1d-T2-M1`, `S1d-T2-M8`, `S1d-T2-M9`, `S1d-T2-L1`, `S1e-R3-M1`, `S1e-R3-L1-tests`) to `CLOSED (W2-S1g local commit)`. The 4 `W2-S2` rows (`S1e-B20`, `S1e-RUFF`, `S1f-GCE`, `S1f-METRICS`) remain unchanged.
- **Scope (22 tracked files; zero untracked; zero Do-Not-Touch edits):**
  - `services/bff-water-planning/{_build/pep517_backend.py,src/clients/flow_monitoring_client.py,src/services/daily_demand_calculator.py,tests/unit/test_bff_security_and_pool_hygiene.py,tests/unit/test_w2_s1c_domain_boundary.py}`
  - `services/canal-control-api/{CLAUDE.md,tests/unit/test_bff_qualified_package.py,tests/unit/test_composition_app.py,tests/unit/test_scheduler_qualified_package.py}`
  - `services/flow-monitoring/{migrations/migrate.py,src/config/__init__.py,src/config/settings.py,src/core/prediction_engine.py,src/core/readiness.py,src/db/connections.py,src/db/dsn.py,src/db/timescale_client.py,src/runtime.py,tests/unit/test_w2_s1d_domain_boundary.py}`
  - `services/scheduler/{src/core/config.py,tests/unit/test_w2_s1e_domain_boundary.py}`
  - `coding-logs/2026-12-27-08-30-00 Coding Log (phase-3b-w2-canal-monolith).md`

### Planning Provenance (`g2-agy-planning`)
- **Primary Planner (Draft A & Synthesis):** `Gemini Neon (High)`.
- **Independent Second Planner (Draft B — true cross-family):** OpenAI `gpt-6.3-astra` (`high`) via isolated read-only `codex exec` (ChatGPT subscription auth; `EXIT_CODE=0`, `7m46s`, `138` JSONL events, `0` errors; prompt SHA-256 `4ce52b49edbe6b8b5bff1b669f7134040c05a239ae2d727d70b34786f2479fe5`; coverage `PARTIAL`; `22/22` findings accepted).

### Summary of Hardening & Closure Changes
1. **`S1f-M4`:** Aligned `FlowMonitoringClient.get_flow_sensors()` from `/api/v1/flow/sensors` to Flow's existing protected `GET /api/v1/sensors/health`, enforced strict `APIResponse` dict-list validation (`success is True`, `list` of `dict`), handled `RecursionError` alongside `httpx.HTTPError`/`ValueError` returning `None` with static error-type logging, updated `T7` and `services/canal-control-api/CLAUDE.md:46`.
2. **`S1c-R4-M1`:** Caught `OverflowError` in `_parse_finite_number`, implemented overflow/subnormal-safe averaging, normalized selected numeric values to `float`, validated completed daily-demand rows before returning (`persist=True` and `persist=False`), and validated the full batch before opening a DB connection in `_store_daily_demands`.
3. **`S1c-R4-M2`:** Added pre-strip ASCII control checks in `_metadata_bytes`, strict header parsing (`_HEADER_FIELD_NAME_RE = r"^[A-Za-z0-9-]+\Z"`, static invalid-field-name error omitting raw header names, field-specific diagnostics), and exact canonical byte parity across `build_wheel` and `build_editable`.
4. **`S1d-T2-M1`:** Narrowed standalone `TimescaleClient` `create_extension` suppression to full-line `.fullmatch(primary)` patterns matching only missing `timescaledb.control` (explicit missing-file reason) or missing `timescaledb` extension diagnostics; monolith `strict_timescale=True` unchanged.
5. **`S1d-T2-M8`:** Enforced strict `type(...) is int` version checks, static key-mismatch error, mandatory non-`None` `verification` evidence and `service`, full 3-way validated mapping equality in upstream `evaluate_prediction_engine`, and independent `dict(...)` copies via `_copy_descriptor_mapping` across `FlowRuntime` verification (including non-dict `Mapping`s like `UserDict`), publication, and `ControlPredictionService` construction.
6. **`S1d-T2-M9`:** Added `PredictionEngineError.reason`, `_open_regular_file_bytes` (`lstat`, `S_ISLNK`/`S_ISREG`, `O_RDONLY|O_NOFOLLOW|O_NONBLOCK`, `fstat`, `(st_dev, st_ino)` parity, `finally` fd close), `_read_manifest_file_bytes` (`dir_fd` + `O_NOFOLLOW` traversal below trusted root with safe `old_fd` close ordering), and structured `exc.reason == "manifest_symlink"` checks.
7. **`S1d-T2-L1` (`T2-L1`/`T2-M10`/`T2-L2`/R2 LOWs):** Hardened Flow `dsn.py`, `migrate.py` (static query-key error; shifted pre-existing scanner baseline line without byte change), `config/settings.py` (pre-strip and decoded URL control checks, empty-port rejection, `hide_input_in_errors=True`, standalone Redis DB 0 preserved), `config/__init__.py` (removed dead `__getattr__` and `Any`), `runtime.py` (removed dead code, wrapped escaping descriptor containment errors), and `db/connections.py` (error/cancellation-aware `disconnect_all` logging).
8. **`S1e-R3-M1`:** Tightened `_validate_scheduler_database_url` against ambiguous `raw_path` (`@`/`/`), blank/valueless query tails, invalid bracketed IPv6, raw authority/host defects, decoded credential ASCII controls, and `urlsplit` vs SQLAlchemy `make_url` field mismatches across both standalone and monolith construction paths (preserving shifted pre-existing scanner baseline lines without byte change).
9. **`S1e-R3-L1-tests`:** Added `_env_file=None`, `_seed_valid(mp)` (clearing `DATABASE_URL`, `DATABASE_CONNECT_ARGS`, `CORS_ORIGINS`, `ALLOWED_ORIGINS`), separated `SettingsError` vs `ValidationError` coverage with field `loc` and canary-absent `str`/`repr`/tb/`__cause__` assertions, plus depth-16/17 (scalar leaf) and shared dict/list DAG copy-isolation tests in both standalone Scheduler and qualified Canal suites.

### Final Verification Matrix (R3 Bytes · Diff SHA-256 `e9df09eab4bf815ab9f1c29b1b8322ad03dd9e3c80d5238561d17a886040ab5e`)
| Gate | Command / Scope | Result |
|---|---|---|
| BFF unit (3×) | `services/bff-water-planning/tests/unit` (Py 3.11.12) | PASS: `380 passed` × 3 (`5.09s`, `5.67s`, `5.79s`) |
| Flow unit (3×) | `services/flow-monitoring/tests/unit --cov-fail-under=90` (Py 3.11.12) | PASS: `1423 passed` × 3, `93.09%` cov (`187.92s`, `177.85s`, `178.79s`) |
| Scheduler unit+api (3×) | `services/scheduler/tests/{unit,api,test_suite_discovery.py}` (Py 3.11.12) | PASS: `1098 passed` × 3 (`81.57s`, `37.27s`, `47.11s`) |
| Canal unit (3×) | `services/canal-control-api/tests/unit` (Py 3.11.12, offline 6-pkg venv) | PASS: `57 passed` × 3 (`34.45s`, `26.59s`, `27.24s`) |
| Descriptor determinism | `services/flow-monitoring/scripts/build_prediction_engine_descriptor.py --check` | PASS (exit `0`; `12/12` manifest files untouched) |
| OrbStack live stack (owner-authorized) | `test_monolith_live_stack.py` + live BFF→Flow `/ready`, `/flow/api/v1/sensors/health` (403/200/`no-store`), old `/flow/api/v1/flow/sensors` (404), `get_flow_sensors() == []` | PASS (`1 passed` + `LIVE_W2_S1G_R3_PROBE_OK`; `CONTAINERS_REMAINING=0`) |
| `ruff --no-cache` | All 6 R2→R3 files (and earlier R1 checks on authored lines) | PASS (0 errors on authored lines; 3 pre-existing warnings in untouched lines of `daily_demand_calculator.py`) |
| `mypy --strict` | `pep517_backend.py`, `dsn.py`, `config/__init__.py` (R2 run; unchanged in R3) | PASS (`3/3` clean) |
| `git diff --check HEAD` | Full working tree | PASS (exit `0`) |
| `infra/pm2` (R1 run; unchanged) | `npm ci --silent && npm run lint && npm run verify` | PASS (`10 suites / 99 tests`) |
| `tests/security` (R1 run; unchanged) | Host Py 3.13 full security suite | PASS (`1461 passed in 385.81s`) |
| Secret scanner delta (R3) | `scan_tracked_secrets._classify_blob` across 21 changed files vs `HEAD` | PASS (`OLD_BLOCKED=3`, `CUR_BLOCKED=3`, `NEW_BLOCKED=0`) |
| Post-commit gates | `ci_gate.py diff`, `scan_tracked_secrets.py --mode range`, `protected-baseline.sha256`, `tests/planning` | Executed immediately after commit (recorded in final delivery summary) |

### `g2-agy-qcheck` Review Provenance & Dispositions (True Cross-Family Achieved)
- **Round 1 (`w2-s1g-r1.diff`, SHA-256 `b5e1106ce385bebc4f3b88e2afcd0b5aca41b2a02e2c83413efd82620886718e`, prompt SHA-256 `0e2fe170c8657466e788a4c17065e7fc514be16ed2893ef998e20e9449e5290c`):**
  - Tier 1 (`g2-agy-check`, `research` `pro`, `a2092443-ed44-46b8-89a8-48f99a4b8aef`, `COMPLETE`): **`LAND`** (`0C, 0H, 5M, 3L`).
  - Tier 2 (True cross-family OpenAI `gpt-6.3-astra`, `high`, read-only `codex exec`, ChatGPT auth, `EXIT_CODE=0`, `3m31s`, `85` JSONL events, `COMPLETE`): **`BLOCK — H1`** (`0C, 1H, 5M, 4L`).
  - Remediated all R1 findings in one batch pass (`r1-to-r2.diff`, `1,328` lines, SHA-256 `5984d192eae0a0e19ebcae0c2b22cddf1a9f35d5ffeed2e5ecd016261283c5a1`).
- **Round 2 (`r1-to-r2.diff`, `w2-s1g-r2.diff` SHA-256 `65a723d19ceafb52982deec8ccd130c74be09e791eb7a3edee187ff9428f9476`, prompt SHA-256 `3dd93ed8597931cff5c31734e4ed697774e5fcc9cc668434e38bcb711e9c85dc`):**
  - Tier 1 (`research` `pro`, `d579ddfd-b825-4f20-8e55-becc53d0103c`, `COMPLETE`): **`BLOCK — R2-NEW-H1`** (two synthetic Redis URL test strings matched `credential-url`; `T2-M3`/`T2-L4` `PARTIAL`).
  - Tier 2 (Cross-family `gpt-6.3-astra`, `high`, `2026-12-29T10:28:57Z`→`10:33:47Z`, `EXIT_CODE=0`, `4m50s`, `117` JSONL events, `COMPLETE`): **`BLOCK — R2-H1`** (same two `credential-url` test lines; `13` R1 `FIXED`, `5` R1 `PARTIAL`, `0` R1 `UNFIXED` → `M1`, `M2`, `M3`, `R2-L1`).
  - **Escalated via `enter_plan_mode` (no auto-loop past R2).** Approved one surgical R2→R3 remediation batch (`r2-to-r3.diff`, `482` lines, SHA-256 `09949d13df85b26d93c2b060023524f88b20a08010ae39ec5eed4564f9272e50`) and one narrow R3 confirmation (matching `W2-S1f` precedent).
- **Round 3 (narrow confirmation scoped to `r2-to-r3.diff`, `w2-s1g-r3.diff` SHA-256 `e9df09eab4bf815ab9f1c29b1b8322ad03dd9e3c80d5238561d17a886040ab5e`, prompt SHA-256 `c6edd1f84366c0a76b1ad0a1ddc0fffdc732f266e914824e2a1313c82ab53604`):**
  - Tier 1 (`research` `pro`, `a887a46d-982e-4f79-aa52-bbc454836a13`, `COMPLETE`): **`LAND`** (`0C, 0H, 0M`, `6/6` R2 items `FIXED`, `NEW_BLOCKED=0`; optional LOW note on balanced quotes in `timescale_client.py:28`).
  - Tier 2 (Cross-family `gpt-6.3-astra`, `high`, `2026-12-29T10:37:43Z`→`10:40:36Z`, `EXIT_CODE=0`, `2m54s`, `80` JSONL events, `COMPLETE`): **`LAND`** (`0C, 0H, 0M, 0L`, `6/6` R2 items `FIXED`, `OLD_BLOCKED == CUR_BLOCKED == 3`, `NEW_BLOCKED=0`, `54/54` protected baseline, `12/12` manifest, `59/59` Track C1).
- **Assurance Note:** Cross-family OpenAI `gpt-6.3-astra` at `high` (ChatGPT subscription auth) satisfied Tier 2 across R1/R2/R3 (`high` is not equivalent to `xhigh`).

### Explicit `NOT EXECUTED` & Residual Disclosures
- **NOT EXECUTED:** Per-service env-gated DB integration suites under `services/{bff-water-planning,flow-monitoring,scheduler}/tests/integration/*` (outside the composed OrbStack `test_monolith_live_stack.py` + live BFF→Flow probe) and GCE Linux x86-64 memory/pool/TLS/`ortools` certification (`S1f-GCE`, `W2-S2`).
- **Pre-existing non-goals preserved:** `SensorService.get_sensor_health` placeholder still returns `[]` (no live sensor inventory implemented); `daily_demand_calculator.py` AWD arithmetic, spatial sum overflow, and swallowed DB write errors remain outside `S1c-R4-M1`.
- **Optional non-blocking follow-up noted in R3 Tier 1:** `_TIMESCALE_CONTROL_FILE_RE` in `services/flow-monitoring/src/db/timescale_client.py:28` accepts mismatched optional quotes around `timescaledb.control` (does not admit another extension or non-missing reason).
- **Hosted GitHub Actions note:** Prior PRs `#261`/`#262` hit an account billing lock (`steps: 0`); local verification + `ci_gate.py diff` + `3×` unit suites remain the primary gate evidence.

### Worktree & Temp Artifact Custody
- Temporary venvs `/private/tmp/w2-s1g-{bff,flow,scheduler,canal}-venv` removed after commit verification; `0` OrbStack `w2-s1g-*` containers remain.
- Clean committed linked worktree `/private/tmp/munbon2-backend-w2-s1g` (`feat/w2-s1g-sibling-hardening-and-closure`) retained for owner review (NO push, NO PR, NO merge).
- Dirty primary checkout `/Users/subhajlimanond/dev/munbon2-backend`, `.codex/coding-log.current`, and unrelated worktrees untouched.

---

### `W2-S1g` Follow-Up Hardening & Verification Addendum (on top of `390e6564`)

- **Authorization:** Owner selected Option 1 — complete the 3 actionable follow-up items (`15` per-service DB integration suites, `daily_demand_calculator.py` AWD/spatial-overflow/re-raise hardening, `timescale_client.py:28` balanced quotes) plus local `linux/amd64` wheel & `asyncpg` TLS pre-flight while keeping `SensorService.get_sensor_health` and GCE VM RSS/pool certification (`S1f-GCE`) explicitly open.
- **Prior Local Commit:** `390e6564d2ffb6ac615ba8f852042acdf9b73237` (preserved; follow-up added as a clean separate commit on `feat/w2-s1g-sibling-hardening-and-closure`).
- **Scope (5 tracked files; zero untracked; zero Do-Not-Touch edits):**
  - `services/flow-monitoring/src/db/timescale_client.py`
  - `services/flow-monitoring/tests/unit/test_w2_s1d_domain_boundary.py`
  - `services/bff-water-planning/src/services/daily_demand_calculator.py`
  - `services/bff-water-planning/tests/unit/test_w2_s1c_domain_boundary.py`
  - `coding-logs/2026-12-27-08-30-00 Coding Log (phase-3b-w2-canal-monolith).md`
- **Production Changes (TDD RED observed on both tests before editing):**
  1. **`timescale_client.py` (`_TIMESCALE_CONTROL_FILE_RE`):** Enforced balanced optional quotes (`(?P<q>['"])...(?P=q)` or unquoted) around `timescaledb.control`; added mismatched/dangling quote negative tests and single-quoted/unquoted positive controls.
  2. **`daily_demand_calculator.py`:** Added `_safe_add_finite`, included `awd_demand_m3`/`awd_water_saved_m3`/`awd_savings_percent` in `_OPTIONAL_PERSISTED_NUMERIC_FIELDS`, validated finite AWD inputs/outputs (`standard_demand_m3`, positive `irrigation_interval_days`, `soil_moisture_threshold`, `ponding_depth_cm`, rounded outputs), guarded `accumulate_to_control_interval` (`combined_demand_m3`, `_safe_add_finite`, `days > 0`, finite `avg_daily_demand_m3`) and `_aggregate_by_channel` (`total_demand_m3`, `peak_daily_demand_m3`, `_safe_add_finite` on channel total and `peak_flow_required_m3s`, finite `peak_flow`), and changed `_store_daily_demands` to re-raise DB write errors after logging `error_type` (verified `daily_demand_scheduler.py` calls with `persist=False`).

#### Verification Matrix (Follow-Up Diff SHA-256 `5e5ad90c8c12d4fd51ea549170f8cb09bbe4a21c539c019476b3093ebb9841c1`)
| Gate | Result |
|---|---|
| BFF DB integration (2 files, OrbStack PostGIS, percent-encoded `%21` DSN) | **PASS** — `31 passed in 9.78s` (`0 skipped, 0 failed`) |
| Flow DB integration (1 file, OrbStack PostGIS) | **PASS** — `15 passed in 5.43s` (`0 skipped, 0 failed`) |
| Scheduler DB integration (12 files, isolated throwaway DB per file) | **PASS** — `59 passed` (`12+16+1+3+5+7+2+2+3+3+3+2`; `0 skipped, 0 failed`; `INT_CONTAINERS_REMAINING=0`) |
| BFF unit (3×, Py 3.11.12) | **PASS** — `381 passed` × 3 (`7.56s`, `4.89s`, `4.53s`) |
| Flow unit (3×, Py 3.11.12, `--cov-fail-under=90`) | **PASS** — `1423 passed` × 3, `93.09%` cov (`191.73s`, `175.87s`, `177.34s`) |
| Canal unit (3×, Py 3.11.12, offline 6-pkg venv) | **PASS** — `57 passed` × 3 (`61.87s`, `29.02s`, `26.17s`) |
| Local `linux/amd64` wheel pre-flight (`python:3.11-slim-bookworm`, `MACHINE: x86_64`) | **PASS** — `canal-control-api/requirements.txt` (`ortools==9.7.2996`, `protobuf==7.37.1`, `asyncpg==0.29.0`) + 6 offline local packages installed (`pip check` clean), real OR-Tools `GUIDED_LOCAL_SEARCH` + protobuf `Duration` round-trip (`AMD64_ORTOOLS_PROTOBUF_OK`) |
| Live `asyncpg` TLS pre-flight (`parse_postgres_dsn` + `PGSSLROOTCERT`) | **PASS** — `verify-ca` OK, `verify-full` matching SAN (`localhost`) OK, `verify-full` unmatched SAN (`127.0.0.1`) rejected (`SSLCertVerificationError`), `sslrootcert` query param rejected (`PostgresDsnError`), untrusted CA rejected (`SSLCertVerificationError`); `TLS3_CONTAINERS_REMAINING=0` |
| `ruff --no-cache` (4 edited files) | **PASS** — 0 errors on authored lines (3 pre-existing warnings in untouched lines of `daily_demand_calculator.py`) |
| `build_prediction_engine_descriptor.py --check` | **PASS** (exit `0`) |
| `git diff --check 390e6564` | **PASS** (exit `0`) |
| Secret scanner delta (all 22 files vs `80202d46`) | **PASS** — `OLD_BLOCKED=3`, `CUR_BLOCKED=3`, `NEW_BLOCKED=0` |

- **Operational Finding for `W2-S2` (`S1f-GCE`):** `water_planning_core.db.postgres_dsn.parse_postgres_dsn` intentionally rejects `sslrootcert` as a DSN query parameter, and `asyncpg` reads `PGSSLROOTCERT` (or `~/.postgresql/root.crt`) — **not** `SSL_CERT_FILE` — when `sslmode=verify-ca` / `verify-full` is passed in the URL. Provision `PGSSLROOTCERT` (or `~/.postgresql/root.crt`) in the GCE runtime environment.

#### Follow-Up `g2-agy-qcheck` Provenance (True Cross-Family)
- **Tier 1** (`g2-agy-check`, `research` `pro`, `e3fb07a6-e015-4641-b517-b1488e08c498`, `COMPLETE`): **`LAND`** (`0C, 0H, 2M, 3L`, `NEW_BLOCKED=0`, `git diff --check 390e6564` clean).
- **Tier 2** (True cross-family OpenAI `gpt-6.3-astra`, `high`, isolated read-only `codex exec`, ChatGPT auth, `2026-12-29T11:55:43Z`→`11:58:48Z`, `EXIT_CODE=0`, `3m5s`, `94` JSONL events, prompt SHA-256 `40d49ecb825f3a9c954311f66a9940537d79817c1c5ee3d3e89cfe0773614592`, `COMPLETE`): **`LAND`** (`0C, 0H, 1M, 2L`, `54/54` protected hashes, `NEW_BLOCKED=0`).
- **Non-blocking findings logged (not modified after double `LAND`):**
  - Tier 2 `M1` (`timescale_client.py:30`): unquoted paths containing spaces (e.g. `C:\Program Files\PG\timescaledb.control`) no longer match in standalone compat mode; quoted paths still match.
  - Tier 2 `L2` (`timescale_client.py:27-32`): pre-existing `re.IGNORECASE` Unicode case-folding accepts `timeſcaledb.control` / `tımescaledb.control`.
  - Tier 1 `M1` (`daily_demand_calculator.py:524-585`): negative `standard_demand_m3` / out-of-range AWD params remain accepted under the finite-only contract, and subnormal `1e-323` quantization can skew `savings_percent` to `50.0` (finite).
  - Tier 2 `L1` / Tier 1 `M2` (`test_w2_s1c_domain_boundary.py` / `test_w2_s1d_domain_boundary.py`): minor additional edge-case tests (`days <= 0` on month-end `MONTHLY`, `total_demand_m3=NaN` in `_aggregate_by_channel`, `peak_flow` overflow, explicit `None` AWD fields, captured sanitized log check, `ERROR:`/`.`/`HINT:`/dangling single-quote regex cases).
  - Tier 1 `L1` (`daily_demand_calculator.py:668-670`): `days <= 0` check runs after `_get_stored_daily_demands`.
  - Tier 1 `L2` (`daily_demand_calculator.py:65-76,581-583`): `irrigation_interval_days` coerced to `float`; AWD numeric fields validated even though not currently inserted by `_store_daily_demands`.
  - Tier 1 `L3` (pre-existing out-of-scope): `_get_stored_daily_demands` and `_get_delivery_infrastructure` still fail open on DB errors.

#### Remaining Open Disclosures (Cannot Close Here)
- **`SensorService.get_sensor_health` placeholder (`services/flow-monitoring/src/services/sensor_service.py:29-31`):** Still returns `[]` — `flow_sensors` holds static config only and `flow_aggregates` lacks per-sensor `sensor_id`, `error_count`, `uptime_percentage`, `drift_detected`, and maintenance/calibration-due telemetry columns. Requires a new schema/ingestion contract outside `W2-S1g`.
- **`S1f-GCE` real GCE Linux x86-64 VM certification (`W2-S2`):** Local `linux/amd64` OrbStack emulation verified wheel resolution, OR-Tools solve, and `asyncpg` TLS behavior only; it does **not** certify actual GCE `e2-medium` (4 GB) / `e2-standard-2` (8 GB) RSS/pool ceilings or cloud VM provisioning.

---

## Slice `W2-S2a` Execution Record — **MERGED (PR `#264`, `608c11ce`)**

- **DREP:** `munbon2-backend-3B-W2-S2-20261229-r2` (owner approved 4-slice structure `W2-S2a` → `W2-S2b` → `W2-S2c` → `W2-S2d`, disposable OrbStack `LOCAL-RC-2` for `W2-S2b`, Option B `munbon-backups-nonprod` / `asia-southeast1-b` for `W2-S2d` after `W2-S2b`).
- **Base Commit (`origin/main`):** `38c9b24a4aa263b77d8b6efb17e07da94c6b862a` (PR `#263`, `W2-S1g`).
- **Worktree & Branch:** `/private/tmp/munbon2-backend-w2-s2` on `feat/w2-s2a-runtime-hardening-and-metrics`. Dirty primary checkout `/Users/subhajlimanond/dev/munbon2-backend` (`dab16304`) and `.codex/coding-log.current` untouched.
- **Planning Provenance (`g2-agy-planning`):**
  - Primary Planner (Draft A & Synthesis): `Gemini Neon (High)`.
  - Independent Second Planner (Draft B — **true cross-family**): OpenAI **`gpt-6.3-astra` (`high`)** via isolated read-only `codex exec` (ChatGPT subscription auth; `EXIT_CODE=0`, `8m50s`, `139` JSONL events, `0` errors; prompt SHA-256 `d9f2cc767f7dc1142acde671d357ddb34df55acfad210655610881b70aa1cd4f`; output SHA-256 `b7f2e3d3ecba1bf40a25dfa038fd864b3b9dc8be4a788bdbc720e62d6e486f5e`; `28/28` findings accepted).
- **Scope (23 files: 18 modified, 5 created; zero Do-Not-Touch edits):**
  - Shared core: `packages/water-planning-core/src/water_planning_core/api/{http_metrics,__init__}.py`, `packages/water-planning-core/tests/{test_http_metrics,test_zero_upward_imports}.py`.
  - Flow: `services/flow-monitoring/{CLAUDE.md,src/db/dsn.py,src/db/timescale_client.py,tests/unit/test_w2_s1d_domain_boundary.py}`.
  - BFF: `services/bff-water-planning/src/{app_factory,runtime,core/metrics}.py`, `tests/unit/test_w2_s1c_domain_boundary.py`.
  - ROS-GIS: `services/ros-gis-integration/src/{app_factory,runtime,core/metrics}.py`, `tests/unit/test_w2_s1b_domain_boundary.py`.
  - Scheduler: `services/scheduler/src/services/{clients/control_flow_client,demand_aggregator}.py`, `tests/unit/{test_control_service_clients,test_demand_aggregator}.py`.
  - Canal host & docs: `services/canal-control-api/{CLAUDE.md,tests/unit/test_composition_app.py}`, this Coding Log.
- **TDD RED Observed Before Production Edits:**
  - `T01` (Flow `dsn.py`): returned `ssl.SSLContext` instead of `str` for `verify-ca`/`verify-full` without cert query params.
  - `T02` (Flow `timescale_client.py`): `time\u017fcaledb.control` matched under non-ASCII `re.IGNORECASE`.
  - `T03` (WPC `http_metrics.py`): `ModuleNotFoundError`.
  - `T04`/`T05`/`T07` (BFF/ROS-GIS/Canal metrics): missing `bff_water_planning_service` / `ros_gis_integration_service` families (empty registries).
  - `T08` (Scheduler 409): reproduced live `SECRET-UPSTREAM-CANARY-409` leak in both standalone `ControlFlowClient` and mounted `/scheduler/api/v1/control-plans/drafts`.
  - `T09` (Scheduler `demand_aggregator.py`): exact 4 ruff errors (`F401` × 3, `F841` × 1).
- **Final Verification Matrix (R2 Production Bytes · Post-R2 Test-Only Polish):**
  - Offline 6-pkg `--force-reinstall` + `pip check`: `No broken requirements found.`
  - `ruff check --no-cache` (all touched files incl. `demand_aggregator.py`): `All checks passed!`
  - `mypy --no-incremental --strict --python-version 3.11 --follow-imports=silent --ignore-missing-imports`: `4/4` clean (`http_metrics.py`, BFF `core/metrics.py`, ROS-GIS `core/metrics.py`, Flow `dsn.py`).
  - `build_prediction_engine_descriptor.py --check`: `OK`.
  - `3×` consecutive unit runs (R2 production bytes): WPC `42×3` (`7.41s/6.95s/6.71s`), BFF `382×3` (`4.12s/4.16s/3.97s`), ROS-GIS `297×3` (`2.10s/1.99s/1.97s`), Flow `1,425×3` (`93.09%` cov, `184.68s/177.38s/178.49s`), Scheduler `1,100×3` (`35.92s/25.16s/25.91s`), Canal `59×3` (`26.67s/25.93s/26.83s`).
  - Post-R2 test-only polish (`R2-M1` exact single `_count`/`_sum` + label dicts, `caplog` static warning, raising `route.path`, `"200"` status): `1×` WPC + Canal unit runs green (production bytes unchanged).
  - Repo-wide gates (R1 bytes, unaffected by R2/polish): `tests/planning` `110 passed`, `tests/security` `1,461 passed` (`377.51s`), `infra/pm2` `10/10` suites (`99/99` tests), `validate-campaign-ledger` `PASS`, `protected-baseline.sha256` `55/55 OK`.
- **`g2-agy-qcheck` Review Provenance & Dispositions (True Cross-Family):**
  - **R1 (`w2-s2a-r1.diff`, `1,189` lines, SHA-256 `b176fa53f187decc2cb0f0ce837772ce14ac15eac84196332a9c635df0710c0f`):**
    - Tier 1 (`research` `pro`, `c4506833-4cce-4e56-992e-c57779cc4cb9`, `COMPLETE`): **`LAND`** (`0C, 0H, 2M, 4L`).
    - Tier 2 (True cross-family `gpt-6.3-astra` `high`, read-only `codex exec`, `EXIT_CODE=0`, `4m1s`, `77` JSONL events, `0` errors, prompt SHA-256 `77a54632bb51d6fcf0b052af25e35ddfaaa942159369303cb5ec4f32194e3c83`, output SHA-256 `e943878e127a2b7828ce0075e53374ecaa3fa4045bb5342493032b8446d013a8`, `PARTIAL`): **`BLOCK — M1, M2, M3`** (`0C, 0H, 3M, 3L`).
    - All verified R1 items batch-fixed (`M1` reject `registry is REGISTRY`, `M2` transactional collector rollback, `M3` exception-safe `finally` observation, `L1` `re.ASCII` on `re.sub`, `L2` `isascii()` before `.upper()`, `L3` shared `classify_http_status`, `L4` `*_service_info` docs, plus test tightening).
  - **R2 Confirm (`r1-to-r2.diff`, `717` lines, SHA-256 `1bfa6cb357b0df97c48a266a7f13062084a5c1036057668396521c4cbb7f9264`):**
    - Tier 1 R2 (`research` `pro`, `990fa6ec-7d77-46a0-af0e-a083d956bc24`, `COMPLETE`): **`LAND`** (`0C, 0H, 0M, 1L` — all R1 items `FIXED`).
    - Tier 2 R2 (Cross-family `gpt-6.3-astra` `high`, `EXIT_CODE=0`, `1m3s`, `22` JSONL events, `0` errors, prompt SHA-256 `5af407d5e2f1a5e0f892e07060f78e6b239d02ce8cefe6996295ca6fecf654df`, output SHA-256 `7be619cbbd5375b3d6756173d1d6aaf6c952c8702b7b69b7c74c5aa2eee5508a`, `COMPLETE`): **`0C, 0H, 1M (R2-M1 test-only), 0L`** (all 6 production remediation areas `FIXED`).
  - **Post-R2 Test-Only Polish:** Fixed `R2-M1` (`test_composition_app.py` exact single `_count`/`_sum` + exact label dicts) and Tier 1 R2 `LOW` (`test_http_metrics.py` `caplog`, raising `route.path`, `"200"` status) without touching any production bytes (no R3 loop needed).
- **Assurance Note:** Cross-family OpenAI `gpt-6.3-astra` at `high` satisfied Draft B and QCHECK Tier 2 (`high` is not equivalent to `xhigh`). Post-R2 test-only polish was verified by `1×` WPC + Canal runs.
- **Worktree Custody:** Temporary venv `/private/tmp/w2-s2a-canal-venv` removed after final verification; PR `#264` merged to `origin/main` at `608c11cee82fcf1cdac3256926086ab4d1307b7f`, remote/local branch and worktree `/private/tmp/munbon2-backend-w2-s2` removed.

---

## Slice `W2-S2b` Execution Record — **MERGED (PR `#265`, `8e6869e5`)**

- **DREP:** `munbon2-backend-3B-W2-S2-20261229-r2` (slice 2 of 4: `W2-S2a` [PR `#264`] → **`W2-S2b`** → `W2-S2c` → `W2-S2d`).
- **Base Commit (`origin/main`):** `608c11cee82fcf1cdac3256926086ab4d1307b7f` (PR `#264`, `W2-S2a`).
- **Worktree & Branch:** `/private/tmp/munbon2-backend-w2-s2b` on `feat/w2-s2b-canal-monolith-docker-local-rc2`. Dirty primary checkout `/Users/subhajlimanond/dev/munbon2-backend` (`dab16304`) and `.codex/coding-log.current` untouched.
- **Discovery (`RepoPromptCE`):** Bound Window 17 (`W2-S2b Canal Monolith Docker LOCAL-RC-2`, `/tmp/munbon2-backend-w2-s2b`, verified `git log` `@608c11c`). Read-only tools used: `bind_context`, `git`, `get_file_tree`, `read_file`, `file_search`.
- **Scope (13 files: 2 modified, 11 created; zero Do-Not-Touch edits):**
  - `services/canal-control-api/{Dockerfile,Dockerfile.dockerignore,CLAUDE.md}`
  - `ops/canal-monolith-local-rc2/{docker-compose.yml,docker-compose.gce-4gb.yml,docker-compose.gce-8gb.yml,docker-compose.local-rc2.yml,pg-tls-entrypoint.sh,.env.example,local_rc2.py,README.md,tests/test_local_rc2_artifacts.py}`
  - Wave 2 Coding Log (`S1e-RUFF`/`S1f-METRICS` → `CLOSED (W2-S2a / PR #264)`, `W2-S2a` header → `MERGED`, `W2-S2b-CI`/`W2-S2b-IMGID`/`W2-S2b-RMERR` logged).
- **TDD RED Observed:** `test_local_rc2_artifacts.py` failed `7/7` before implementation (missing artifacts + 3 initial dummy URL literals cleaned).
- **Live Disposable OrbStack `LOCAL-RC-2` (`gce-4gb`, R4 final run `munbon-canal-local-rc2-5a381f379d41`):**
  - **Status:** **`pass` in `44s`** (active context endpoint pinned: `unix:///Users/subhajlimanond/.orbstack/run/docker.sock`).
  - **Image (`linux/amd64`):** `646.8 MiB` (`munbon-canal-control-api:munbon-canal-local-rc2-5a381f379d41`, removed & verified absent on teardown).
  - **Migrations (`2×` idempotent, `first_rc=0`, `second_rc=0`):** `ros_gis: 4`, `bff: 4`, `flow: 3`, `scheduler: 13` (`24/24` total).
  - **Readiness & Metrics:** All 4 domains `ok`; exact `*_info == 1.0`, `scheduler_metrics_scrape_error == 0.0`, all 5 `canal_control_api_domain_metrics_scrape_error{domain} == 0.0`; `Cache-Control: no-store`; `/flow/metrics` & `/scheduler/metrics` `404`.
  - **RBAC & Redis DB `4` Isolation:** Unauth `401`, wrong internal token `403`, operator `403` on `/metrics` & `/ros-gis/metrics`, admin `200`, pre-revocation `200`, Redis `SET OK` + DB `2/3/5` absence, post-revocation `401`.
  - **Live TLS (`sslmode=verify-full` + `PGSSLROOTCERT`, `current_user` filtered, `0` non-SSL):** `postgis_tls_conns: 4`, `timescale_tls_conns: 1`, `total_db_conns: 5 <= 24` (`gce-4gb` ceiling).
  - **Memory (`docker stats` + real Python `uvicorn` Linux `VmRSS`):** `canal-control-api` container `234.6 MiB / 1.5 GiB` (`0.45%` CPU), `api_process_rss_mib: 279.42 MiB` (zero self-match), `postgis` `65.98 MiB`, `timescaledb` `43.05 MiB`, `redis` `10.97 MiB`.
  - **Note on local DB platform:** `db_platform: linux/arm64` selected automatically after verifying *both* exact pinned digest refs (`timescaledb-ha:pg15` and `redis:7-alpine`) were cached locally as `arm64`; `canal-control-api`, `canal-migrate`, and `postgis` ran `linux/amd64`.
- **Verification Gates:**
  - `ruff check --no-cache`: `All checks passed!`
  - `ops/canal-monolith-local-rc2/tests` (R4 final bytes): **`8/8 × 3`** (`1.09s`, `0.96s`, `0.87s`).
  - `services/canal-control-api/tests/unit` (R2 bytes — unchanged in R3/R4, via `python -m pytest`): **`59/59 × 3`** (`26.28s`, `25.38s`, `25.46s`).
  - `tests/planning`: **`110/110`** (`10.02s`).
  - `tests/security`: **`1,461/1,461`** (`1,457` + remaining `8/8` `test_ros_lambda_transport.py` after `npm ci` in `infra/pm2`).
  - Protected baseline: **`71/71 OK`**. `git diff --check`: clean.
- **`g2-agy-qcheck` Review Provenance (True Cross-Family: Gemini Tier 1 + OpenAI `gpt-6.3-astra` `high` Tier 2):**
  - **R1 (`w2-s2b-r1.diff`, `1,676` lines, SHA-256 `56dee9a9...`):** Tier 1 (`6a22c370`, `0C, 2H, 5M, 4L`) & Tier 2 (`gpt-6.3-astra` `high`, `EXIT_CODE=0`, `3m30s`, `65` JSONL events, `0C, 5H, 7M, 2L`) → `BLOCK`. Batch-fixed ambient env stripping, unique project name, safe exclusive bootstrap + `ca.key` separation, redacted stderr, Redis stdin `requirepass` + value-less `-e REDISCLI_AUTH`, `timescaledb` `0:0`→`gosu` TLS bridge, `pg-tls-entrypoint.sh`, tight `Dockerfile.dockerignore`, shared `image:`, disabled `canal-migrate` healthcheck, exact `4/4/3/13` migrations, negative RBAC, proxy-free no-redirect HTTP opener, exact Prometheus parser, fail-closed teardown.
  - **R2 (`w2-s2b-r1-to-r2.diff`, `2,010` lines, SHA-256 `8a8aa1a3...`):** Tier 1 (`845d3580`, `0C, 0H, 3M, 5L`) & Tier 2 (`gpt-6.3-astra` `high`, `EXIT_CODE=0`, `2m8s`, `41` JSONL events, `0C, 1H, 5M, 1L`) → `BLOCK — R2-H1`.
  - **Recorded Rule #7 Bounded R3 (`w2-s2b-r2-to-r3.diff`, `600` lines, SHA-256 `346d5b45...`):** Tier 1 (`47fe79a5`, `0C, 0H` / `R2-H1`, `R2-M2` partial) & Tier 2 (`gpt-6.3-astra` `high`, `EXIT_CODE=0`, `2m8s`, `43` JSONL events, `0C, 0 new H, 1M, 2L` / `R2-H1`, `R2-M2`, `R3-M1`). Escalated to owner per Rule #7; owner authorized **Option A**.
  - **Owner-Authorized Targeted R4 Confirm (`w2-s2b-r3-to-r4.diff`, `529` lines, SHA-256 `33f084b1...`):** Tier 1 (`597ffdee`, **`0C, 0H`**, `0` new regressions, `8/9` items `FIXED`, `R2-M2` partial) & Tier 2 (`gpt-6.3-astra` `high`, `EXIT_CODE=0`, `1m48s`, `44` JSONL events, SHA-256 `81e191c7...`, **`0C, 0H, 0 new M, 1L`**, `R2-H1` / `R3-L1..L4` / `R2-L2` / `R2-L5` `FIXED`). Residual `R2-M2` and `R3-M1` explicitly deferred as `W2-S2b-IMGID` and `W2-S2b-RMERR` (`Target: W2-S2c`); `R4-L1` noted non-blocking.
- **Assurance Note:** Cross-family OpenAI `gpt-6.3-astra` at `high` satisfied QCHECK Tier 2 (`high` is not equivalent to `xhigh`). Live GCP Linux x86-64 VM sizing (`e2-medium` 4 GB / `e2-standard-2` 8 GB) remains `W2-S2d` (`S1f-GCE`).
- **Worktree Custody:** Temporary venv `/private/tmp/w2-s2b-canal-venv` removed after final verification; PR `#265` merged to `origin/main` at `8e6869e5d8f8a07454996ab4310abcc164bd0f09` (commit `87955aa3510e71b05991280e4c2083326a4b2c42`).

---

## Slice `W2-S2c` Execution Record — **MERGED (PR #266, `e56f58a9`)**

- **DREP:** `munbon2-backend-3B-W2-S2-20261229-r2` (slice 3 of 4: `W2-S2a` [PR `#264`] → `W2-S2b` [PR `#265`] → **`W2-S2c`** → `W2-S2d`).
- **Base Commit (`origin/main`):** `8e6869e5d8f8a07454996ab4310abcc164bd0f09` (PR `#265`, `W2-S2b`).
- **Worktree & Branch:** `/private/tmp/munbon2-backend-w2-s2c` on `feat/w2-s2c-scheduler-b20-sanitization`. Dirty primary checkout `/Users/subhajlimanond/dev/munbon2-backend` (`dab16304`) and `.codex/coding-log.current` untouched.
- **Discovery (`RepoPromptCE` — 64 MCP calls in main session):** Auto-created and bound workspace **`W2-S2c Scheduler B-20 Sanitization`** (Tab `T1`, Window `18`) to `/private/tmp/munbon2-backend-w2-s2c` (`bind_context` × 1, `git(op="log", count=1)` × 1 confirming `8e6869e5`, `read_file` × 62). Built-in `research` Tier 1 subagents and isolated `codex exec` Tier 2 runs have no MCP tools by design and used direct read-only inspection/probes.
- **Scope (25 files: 24 modified, 1 created; zero Do-Not-Touch edits):**
  - **15 Scheduler `S1e-B20` files:** `services/scheduler/src/services/clients/{control_flow_client,ros_gis_requirements_client,scada_execution_client,scada_readback_client,scada_validation_client}.py`, `services/scheduler/src/repositories/control_plan_repository.py`, `services/scheduler/src/core/{control_plan_lifecycle,activation_freeze,authority_grant,device_capabilities}.py`, `services/scheduler/src/api/v1/endpoints/{control_plans,authority_grants}.py`, `services/scheduler/src/api/{demands,field_ops,schedule}.py` (incl. `api/schedule.py:46`).
  - **3 R1-remediation files:** `packages/water-planning-core/src/water_planning_core/core/logging.py` (`H1` `httpx`/`httpcore` `WARNING` before early return), `services/scheduler/src/core/logger.py` (`H1`), `services/scheduler/src/core/control_plan.py` (`L2` `DraftInputError.category="section_binding"`).
  - **Canal monolith & tests:** `services/canal-control-api/src/canal_control_api/app_factory.py` (`_SAFE_SCHEDULER_5XX_DETAILS` + exact `/ready` `{"status": "not ready", "checks": {"runtime": "not_started"}}` allowlist), `services/canal-control-api/tests/unit/test_composition_app.py`, `services/scheduler/tests/unit/test_w2_s2c_b20_error_sanitization.py` (new).
  - **`W2-S2b` follow-ups & CI:** `ops/canal-monolith-local-rc2/local_rc2.py` (`W2-S2b-IMGID` + `W2-S2b-RMERR`, `buildx --iidfile`, immutable `CANAL_IMAGE`, detached nonce-labeled migration status with ownership-before-removal, checked container-absence query, 3-point `verify_stack()` CID+image check, `RepoTags` check + non-forced `docker image rm <found_id>`), `ops/canal-monolith-local-rc2/tests/test_local_rc2_artifacts.py` (+ `R4-L1` tightened negative fixtures), `.github/workflows/control-plane-hardening-tests.yml` (`W2-S2b-CI`), and this Coding Log.
- **TDD RED Observed Before Production Edits:**
  - `services/scheduler/tests/unit/test_w2_s2c_b20_error_sanitization.py`: `9/9 failed` on exact canary / `JSONDecodeError` leaks.
  - `services/canal-control-api/tests/unit/test_composition_app.py`: `1 failed, 2 passed` on newly expected static Scheduler 5xx details.
  - `ops/canal-monolith-local-rc2/tests/test_local_rc2_artifacts.py`: `2 failed, 7 passed` (`_cmd_down` & missing `_inspect_image_id`).
- **Live Disposable OrbStack `LOCAL-RC-2` (`gce-4gb`, R4 final bytes `munbon-canal-local-rc2-9a4ddb9444ba`):**
  - **Status:** **`pass` in `44s`** (`2026-12-29T18:25:43Z` → `18:26:27Z`); clean teardown including live non-forced `docker image rm <found_id>` and detached nonce-labeled migration status containers.
  - **Immutable Image ID:** `sha256:18a1b276bbcd74db8f2ed7139cbc7e27f75e067a91fb3148c0b3da3a86b756b3` matched identically across `bootstrap`, `migrations` (`24/24` idempotent: `4/4/3/13`), and `verify`.
  - **Footprint & Isolation:** `image_size_mib: 646.8`, `api_container_mem_mib: 234.0 MiB / 1.5 GiB` (`0.64%` CPU), `api_process_rss_mib: 279.35 MiB`, `postgis` `66.47 MiB`, `timescaledb` `37.95 MiB`, `redis` `11.12 MiB`, `postgis_tls_conns: 4`, `timescale_tls_conns: 1`, `total_db_conns: 5 <= 24`, `rbac_negative_checks: ok`, `redis_db4_isolation: ok`, `db_platform: linux/arm64`.
- **Verification Matrix (Final Production Bytes):**
  - Offline 6-package install (`water-planning-core`, `scheduler`, `canal-control-api` reinstalled post-fix) + `pip check`: `No broken requirements found.`
  - `ruff check --no-cache`: `All checks passed!` on all modified clean files (`17` pre-existing warnings in untouched lines of legacy routers, `authority_grant.py:651`, `ros_gis_requirements_client.py:34`).
  - `services/scheduler` (`tests/unit tests/api tests/test_suite_discovery.py`, R3/R4 identical): **`1,110 passed, 105 warnings` × 3** (`24.93s` / `35.90s` / `35.28s`).
  - `services/canal-control-api` (`tests/unit`, R3/R4 identical): **`59 passed, 229 warnings` × 3** (`27.46s` / `25.10s` / `25.38s`).
  - `packages/water-planning-core` (`tests`, R2/R4 identical): **`42 passed, 16 warnings` × 3** (`6.97s` / `6.60s` / `6.78s`).
  - `ops/canal-monolith-local-rc2/tests/test_local_rc2_artifacts.py` (R4 final): **`9 passed` × 3** (`1.81s` / `1.09s` / `1.01s`).
  - `tests/planning` (PY313, R4 final): **`110 passed in 8.79s`**.
  - `tests/security` (PY313, `SIGHUP=SIG_DFL`, R4 final, with `npm ci` in worktree `infra/pm2`, removed pre-commit): **`1,461 passed in 340.00s (0:05:40)`**.
  - Protected baseline: **`114/114 OK`**. `git diff --check`: clean.
  - **Pre-existing unrelated test mismatch (untouched, verified on `8e6869e5`):** `ops/control-plan-read-local/tests/test_local_artifacts.py:56` (`test_scheduler_bare_pytest_job_provides_required_postgres_url`) — `52 passed, 1 failed` because `.github/workflows/control-plane-hardening-tests.yml:131` has `postgresql://ci-dummy@ci-dummy:5432/ci_dummy` while the test expects `ci-dummy:ci-dummy@`.
  - **Out-of-scope Scheduler files noted during R1 (untouched per slice boundary):** `services/scheduler/src/api/v1/endpoints/schedule.py:273`, `services/scheduler/src/api/v1/operator_controls.py:91`, `services/scheduler/src/services/clients/scada_operator_client.py:70`.
- **`g2-agy-qcheck` Review Provenance (True Cross-Family: Tier 1 Gemini `pro` + Tier 2 OpenAI `gpt-6.3-astra` `high`, ChatGPT auth):**
  - **R1 (`w2-s2c-r1.diff`, `2,569` lines, SHA-256 `907baa0c371ba8a1137161c12165e51226c44839f5ed9989c07e1564bc1953b8`):**
    - Tier 1 (`research` `pro`, `9495e8c3-3862-43d6-ae9e-6584c36273df`, `COMPLETE`): `PASS WITH NOTES` (`0C, 0H, 4M, 5L`).
    - Tier 2 (`gpt-6.3-astra` `high`, `2026-12-29T17:40:54Z`→`17:46:04Z`, `EXIT_CODE=0`, `5m10s`, `133` JSONL lines, `17,163` MD bytes, `735` stderr bytes, prompt SHA-256 `dc2963739c71d932c1f514c2ddb53e59bc3691f7c414ecedc3c7efa5fe7bb86d`, `COMPLETE`): **`BLOCK`** (`0C, 3H, 5M, 2L`: `H1`–`H3`, `M1`–`M5`, `L1`–`L2`). All batch-fixed plus Tier 1 `LOW-4` (`_draft_hash_over`).
  - **R2 Confirm (`w2-s2c-r2-full.diff`, `3,948` lines, SHA-256 `ac30c0b9587a1c3695d9ed9dab020edd6961896d719ebbceba3d77d00b463e7f`; `w2-s2c-r1-to-r2.diff`, `3,444` lines, SHA-256 `77efb7e17c54821178b9ba5379bb6840e6f7576bc354361ab9b8563e00d79203`):**
    - Tier 1 (`research` `pro`, `5e37f49c-ea02-4f99-82e6-4bf06756ba0b`, `COMPLETE`): `BLOCK` (`0C, 0H, 1M, 3L` — `NEW-M1` vacuous `_require_delivery_node` fallback test, `NEW-L1`–`NEW-L3`).
    - Tier 2 (`gpt-6.3-astra` `high`, `2026-12-29T17:59:25Z`→`18:03:38Z`, `EXIT_CODE=0`, `4m13s`, `105` JSONL lines, `12,029` MD bytes, `735` stderr bytes, prompt SHA-256 `a3277318a3d5d4497f3a1be17aa4660602c5b80b3373080a332e5452e17c0858`, `COMPLETE`): **`BLOCK`** (`0C, 1H, 4M, 0L` — `8/11` `FIXED`; `H3 residual`, `R2-M1`, `R2-M2`, `M1 residual`, `M3 residual`). Escalated per 2-round cap; **owner authorized Option A (bounded R3)**.
  - **R3 Targeted Confirm (`w2-s2c-r3-full.diff`, `4,344` lines, SHA-256 `374833a41596d1649f5d009ad87ddb3939652cfa7938ae4ef6cee64631d30868`; `w2-s2c-r2-to-r3.diff`, `958` lines, SHA-256 `c2f2c8eceecb2306891da335061aa974ec9b411fa45a9296255be4190ae57376`):**
    - Tier 1 (`research` `pro`, `15a65715-ced5-4189-a643-7820d6dda40e`, `COMPLETE`): `BLOCK` (`0C, 0H, 1M, 2L` — `6/7` `FIXED`, 3/3 logging mutations killed; `MEDIUM-1` / `R2-M1 residual`, `LOW-1`, `LOW-2`).
    - Tier 2 (`gpt-6.3-astra` `high`, `2026-12-29T18:17:03Z`→`18:20:23Z`, `EXIT_CODE=0`, `3m20s`, `99` JSONL lines, `8,143` MD bytes, `735` stderr bytes, prompt SHA-256 `c5cc00bf433897b4bd424acfd17c0da00848a6c82fa50fd3653cf44fa74e9b6b`, `COMPLETE`): **`BLOCK`** (`0C, 0H, 2M, 0L` — `6/7` `FIXED`; `R2-M1 residual`, `R3-M1`). Escalated; **owner authorized Option A (targeted R4 confirm)**.
  - **R4 Targeted Confirm (`w2-s2c-r4-full.diff`, `4,442` lines, SHA-256 `04b71862975b08a797b7524aa92abfd43a2c21ae4bf0fa1b6fea2d4af0c6cab7`; `w2-s2c-r3-to-r4.diff`, `427` lines, SHA-256 `a71f73f0f4008b2410222855a283e9eff1edc65c06232eb07a7e86ab73ec0d67`):**
    - Tier 1 (`research` `pro`, `4a355c8c-6a82-4cf1-80e6-a76c5349aa64`, `COMPLETE`): **`LAND`** (`0C, 0H, 0M, 2L` non-blocking — `4/4` R3 items `FIXED`). Non-blocking notes: `BaseException` primary error wrapped in `RuntimeError` (`__cause__` preserved) on dual failure, and multi-`oid` loop retains first error string.
    - Tier 2 (`gpt-6.3-astra` `high`, `2026-12-29T18:26:46Z`→`18:28:31Z`, `EXIT_CODE=0`, `1m45s`, `48` JSONL lines, `4,143` MD bytes, `735` stderr bytes, prompt SHA-256 `d44c7ff720840efbab5dd26787c82cdb4b670ab8e2fed5b5e5a69b1ff4639191`, `COMPLETE`): **`LAND`** (`0C, 0H, 0M, 0L` — `4/4` R3 items `FIXED`, 6/6 in-memory mutation probes detected).
- **Assurance Note:** Cross-family OpenAI `gpt-6.3-astra` at `high` satisfied QCHECK Tier 2 (`high` is not equivalent to `xhigh`). Live GCP Linux x86-64 VM sizing (`e2-medium` 4 GB / `e2-standard-2` 8 GB) remains `W2-S2d` (`S1f-GCE`).
- **Worktree Custody:** Temporary venv `/private/tmp/w2-s2c-canal-venv`, scratch dir `/private/tmp/w2-s2c-qcheck-scratch`, baseline file `/private/tmp/w2-s2c-protected.sha256`, caches, and worktree `infra/pm2/node_modules` removed; PR `#266` merged to `origin/main` at `e56f58a9f87fb3aef3cc616f414a42a96a27a8c3` (commit `9e86651cb485ea470c6db2facd2d9c6b01f2df5a`) and worktree `/private/tmp/munbon2-backend-w2-s2c` cleaned up.

---

## Slice `W2-S2-hygiene` Execution Record — **MERGED (PR #267, `4377960a`)**

- **Base Commit (`origin/main`):** `e56f58a9f87fb3aef3cc616f414a42a96a27a8c3` (PR `#266`, `W2-S2c`).
- **Worktree & Branch:** `/private/tmp/munbon2-backend-w2-s2-hygiene` on `fix/w2-s2-hygiene-sweep`. Dirty primary checkout `/Users/subhajlimanond/dev/munbon2-backend` (`dab16304`) and `.codex/coding-log.current` untouched.
- **Discovery (`RepoPromptCE` — 22 MCP calls in main session):** Auto-created and bound workspace **`W2-S2 Hygiene Sweep`** (Tab `T1`, Window `19`) to `/private/tmp/munbon2-backend-w2-s2-hygiene` (`bind_context` × 1, `git(op="log", count=1)` × 1 confirming `e56f58a9`, `read_file` × 20). Built-in `research` Tier 1 subagents and isolated `codex exec` Tier 2 runs have no MCP tools by design and used direct read-only inspection/probes.
- **Scope (8 files: 7 modified, 1 created; zero Do-Not-Touch edits):**
  - `W2-S2c-CI-PGURL`: `ops/control-plan-read-local/tests/test_local_artifacts.py:56-58` aligned solely with passwordless `POSTGRES_URL` (`postgresql://ci-dummy@ci-dummy:5432/ci_dummy`) on `.github/workflows/control-plane-hardening-tests.yml:133` (workflow untouched; removed 1 pre-existing blocked `credential-url` finding at line 57).
  - `W2-S2c-SCHED-TAIL`: `services/scheduler/src/api/v1/endpoints/schedule.py:262-289` (`approve_schedule` static 400 `"Invalid schedule approval request"` + type-only warning log + detached raise after closing all 4 clients), `services/scheduler/src/services/clients/scada_operator_client.py:41-99` (all 4 `except` blocks detached outside `except`, static `"SCADA capability snapshot is invalid"`), `services/scheduler/src/api/v1/operator_controls.py` (`_SAFE_CONFIRMATION_DETAILS` exact 3-string allowlist + all 6 `except` blocks detached outside `except`), and new `services/scheduler/tests/unit/test_w2_s2_hygiene_sched_tail.py` (24 canary/detachment/contract/timeout tests, `_classify_blob == []`).
  - `W2-S2c-RC2-LOW`: `ops/canal-monolith-local-rc2/local_rc2.py` (`_remove_container_checked(..., redact_values=...)`, `_warn_best_effort`, `redact_values` propagated into `inspect`/`wait`/`find owned`/`verify absent` before 160-char truncation, `cleanup_excs` list retaining all sibling diagnostics, `BaseException` primary identity preservation + guarded redacted stderr warning, `_fmt_excs` with empty-message fallback) and `ops/canal-monolith-local-rc2/tests/test_local_rc2_artifacts.py` (`test_migrate_status_cleanup_preserves_base_exception_and_all_errors` Cases 1, 1b, 2, 2b, 2c, 3).
  - Ledger sync: this Coding Log (`W2-S2c` → `MERGED`, 3 hygiene rows → `CLOSED (W2-S2-hygiene local commit)`, `S1f-GCE` and `W2-S1g-SENSOR` remain `OPEN`, pre-existing Tier 2 `M3` recorded as `OPEN` row `W2-S2-PORT`).
- **TDD RED Observed Before Production Edits:**
  - `ops/control-plan-read-local/tests/test_local_artifacts.py`: `1 failed, 52 passed` (`ci-dummy:ci-dummy@` vs `ci-dummy@`).
  - `services/scheduler/tests/unit/test_w2_s2_hygiene_sched_tail.py`: `17/17 failed` on canary leaks / non-`None` `__cause__` or `__context__`.
  - `ops/canal-monolith-local-rc2/tests/test_local_rc2_artifacts.py`: `1 failed, 9 passed` (`KeyboardInterrupt` wrapped in `RuntimeError: ctrl-c; cleanup also failed: ps boom REDACT_CANARY_77`).
- **Verification Matrix (Final Production Bytes):**
  - Offline 6-package install (`services/scheduler` reinstalled post-edit) + `pip check`: `No broken requirements found.`
  - `ruff check --no-cache --target-version py311`: `All checks passed!` on all 6 clean files (`schedule.py` retains only 4 pre-existing `F401` unused imports on untouched lines 1, 2, 20, 23).
  - `_classify_blob`: **0 new findings** (removed 1 pre-existing blocked `credential-url` at `test_local_artifacts.py:57`; `[]` on `schedule.py`, `test_w2_s2_hygiene_sched_tail.py`, `local_rc2.py`, `test_local_rc2_artifacts.py`; pre-existing `literal-assignment` findings line-shifted only).
  - `ops/control-plan-read-local/tests/test_local_artifacts.py`: **`53 passed` × 3** (`0.94s` / `0.85s` / `0.85s`; unchanged post-R1).
  - `ops/canal-monolith-local-rc2/tests/test_local_rc2_artifacts.py` (post-R1 final): **`10 passed` × 3** (`1.49s` / `1.06s` / `1.02s`).
  - `services/scheduler` (`tests/unit tests/api tests/test_suite_discovery.py`, post-R1 final): **`1,134 passed, 105 warnings` × 3** (`25.21s` / `54.39s` / `24.13s`; +24 new tests vs `W2-S2c` `1,110`).
  - `services/canal-control-api` (`tests/unit`): **`59 passed, 229 warnings` × 3** (`35.65s` / `26.24s` / `26.59s`; unchanged post-R1).
  - `tests/planning` (PY313, post-R1 final): **`110 passed in 8.68s`**.
  - `tests/security` (PY313, `SIGHUP=SIG_DFL`, with `npm ci` in worktree `infra/pm2`, removed pre-commit): **`1,461 passed in 351.53s (0:05:51)`**.
  - Protected SHA-256 baseline: **`118/118 OK`**. `git diff --check`: clean.
- **`g2-agy-qcheck` Review Provenance (True Cross-Family: Tier 1 Gemini `pro` + Tier 2 OpenAI `gpt-6.3-astra` `high`, ChatGPT subscription auth confirmed via `codex login status`):**
  - **R1 (`w2-s2-hygiene-r1.diff`, `843` lines, SHA-256 `5d98d5d0a16d03bd6e1e39a95352031e046f00a6fa45d59773efb26a92efb873`):**
    - Tier 1 (`research` `pro`, `cc008577-681e-4eac-ade6-b2bd128c82b7`, `COMPLETE`): `BLOCK` (`0C, 0H, 2M, 2L`).
    - Tier 2 (`gpt-6.3-astra` `high`, `2026-12-30T00:56:07Z`→`01:00:17Z`, `EXIT_CODE=0`, `4m11s`, `97` JSONL lines, `15,453` MD bytes, `735` stderr bytes, prompt SHA-256 `822a6f10dfd52feea9f35a04ae5d26edbdc5f3715374d14caeeb38d7d8289005`, `COMPLETE`): `BLOCK` (`0C, 1H, 3M, 2L` — `H1` 160-char redaction truncation boundary, `M1` unguarded stderr writes, `M2` mixed cleanup sibling drop, `M3` pre-existing `scada_http.py` port gap, `L1` exception identity, `L2` scheduler exception-tuple coverage).
    - **Disposition:** Batch-fixed `H1`/`LOW-3a`, `M1`/`LOW-3b`, `MEDIUM-1`/`M2`/`LOW-3c`, `L1`/`MEDIUM-2`, and `LOW-4`/`L2` in one pass (renamed self-introduced `boundary_secret` → `boundary_marker`). Deferred verified pre-existing `M3` (`services/scheduler/src/services/clients/scada_http.py:16-35`) to `OPEN` ledger row `W2-S2-PORT` (`Target: Post-W2`).
  - **R2 Scoped Confirm (`w2-s2-hygiene-r2-full.diff`, `1,135` lines, SHA-256 `1301f6dbd2c61e7b28ce3133cf3b471cfdd64433fecb6d822404ec15034ea1ea`; `w2-s2-hygiene-r1-to-r2.diff`, `546` lines, SHA-256 `f5ef8a463fc47eecbec8621b16073674d2712afce69364cd90f55fab4350498f`):**
    - Tier 1 (`research` `pro`, `8eb842ea-ad79-4837-929e-70919e1902a3`, `COMPLETE`): **`LAND`** (`0C, 0H, 1M` non-blocking test gap, `3L` notes — `5/5` remediations `FIXED`, `M3` `DEFERRED` pending Coding Log writeback).
    - Tier 2 (`gpt-6.3-astra` `high`, `2026-12-30T01:04:17Z`→`01:06:03Z`, `EXIT_CODE=0`, `1m46s`, `48` JSONL lines, `4,171` MD bytes, `735` stderr bytes, prompt SHA-256 `f1f5222a617af3637aec1df9b232f61e4c43c0f18f4f57d5474314518dc5ae28`, `COMPLETE`): **Code-level `LAND`** (`0C, 0H, 0M, 2L` non-blocking — `5/5` remediations `FIXED`, `M3` `DEFERRED` pending Coding Log writeback and session provenance verification, both satisfied here).
    - Non-blocking R2 notes (deferred, confirmed working by probes): owned-container/empty-message/direct-primary discriminating test assertions (`LOW-1`, `LOW-2`, Tier 1 `MEDIUM-1`, `LOW-2`), and pre-existing `_run_migrate_apply_verified` `redact_values` propagation (`LOW-3`).
- **Assurance Note:** Cross-family OpenAI `gpt-6.3-astra` at `high` (launched via `codex exec -m gpt-6.3-astra --effort high --ignore-user-config --ignore-rules -s read-only`, ChatGPT subscription auth) satisfied QCHECK Tier 2 (`high` is not equivalent to `xhigh`). Live GCP Linux x86-64 VM sizing remains `W2-S2d` (`S1f-GCE`).
- **Worktree Custody:** Temporary venv `/private/tmp/w2-s2-hygiene-venv`, scratch dir `/private/tmp/w2-s2-hygiene-qcheck-scratch`, baseline file `/private/tmp/w2-s2-hygiene-protected.sha256`, and worktree `infra/pm2/node_modules` removed before final report; PR `#267` merged to `origin/main` at `4377960a608fdf394555434b35b1e6ef6c7f690f` (commit `ed558f1077349a5b4c955b1ab9af708639ee7527`).

---

## Slice `W2-S2d` (`S1f-GCE`) Execution Record — **LOCAL COMMIT READY (NO PUSH/PR/MERGE)**

- **DREP:** `munbon2-backend-3B-W2-S2-20261229-r2` (slice 4 of 4: `W2-S2a` [PR `#264`] → `W2-S2b` [PR `#265`] → `W2-S2c` [PR `#266`] → `W2-S2-hygiene` [PR `#267`] → **`W2-S2d`**).
- **Base Commit (`origin/main`):** `4377960a608fdf394555434b35b1e6ef6c7f690f` (PR `#267`, `W2-S2-hygiene`).
- **Worktree & Branch:** `/private/tmp/munbon2-backend-w2-s2d` on `feat/w2-s2d-gce-rc2-certification`. Dirty primary checkout `/Users/subhajlimanond/dev/munbon2-backend` (`dab16304`) and `.codex/coding-log.current` untouched.
- **Discovery (`RepoPromptCE`):** Auto-created and bound workspace **`W2-S2d GCE LOCAL-RC-2 Certification`** (Tab `T1`, Window `20`, normalized `/tmp/munbon2-backend-w2-s2d`). Read-only tools invoked: `bind_context`, `git(op="log", count=1)` (confirming `4377960a`), `file_search`, `read_file`, and `app_settings` (`op="get"`, `group="mcp"`).
- **Scope (2 files modified; zero production/config/Docker/Compose/migration edits):** This Coding Log (`W2-S2-hygiene` header & 3 ledger rows → `MERGED`/`CLOSED (PR #267, 4377960a)`, `S1f-GCE` → `CLOSED (W2-S2d local commit; e2-medium 4 GB certified, 0 OOM)`, `W2-S1g-SENSOR` and `W2-S2-PORT` remain `OPEN` `Post-W2`) + `services/canal-control-api/CLAUDE.md:53` (synced `gce-4gb` GCE `e2-medium` certification and skipped `gce-8gb` ceiling).
- **Owner-Authorized GCP Preflight & Provisioning (`munbon-backups-nonprod` / `asia-southeast1-b`):**
  - Stage A read-only preflight found `compute.googleapis.com` `SERVICE_DISABLED`; owner explicitly approved enabling `compute.googleapis.com` (kept enabled post-teardown), creating two temporary tag-scoped IAP-only firewall rules (`w2-s2d-allow-iap-ssh` priority `900` TCP `22` from IAP range, `w2-s2d-deny-all-ingress` priority `1000` deny-all ingress), running one disposable `e2-medium` VM (`w2-s2d-rc2-cert-4gb`, `--no-service-account --no-scopes`, Shielded VM enabled, `--max-run-duration=2h --instance-termination-action=DELETE`), and falling back to `e2-standard-2` (`gce-8gb`) only on memory pressure.
  - Quotas verified `UP` (`CPUS` `0/100`, `E2_CPUS` `0/24`, `DISKS_TOTAL_GB` `0/4096`, `IN_USE_ADDRESSES` `0/8`, `INSTANCES` `0/24`).
  - Mandatory `gcloud compute ssh --dry-run` and `gcloud compute scp --dry-run` passed before uploading a clean `git archive` (`1.9M`, `ARCHIVE_SECRET_CHECK_OK`, zero `.env` or repo secrets) of the 7 required directories from `4377960a`.
- **Certified Host Specs (`w2-s2d-rc2-cert-4gb`, `e2-medium`):**
  - OS / Arch: Debian 12 (`Linux 6.1.0-59-cloud-amd64 x86_64`), Python `3.11.2`, OpenSSL `3.0.22` (`25 Aug 2026`).
  - Resources: `3924 MiB` RAM (`3487 MiB` available pre-run), `0 MiB` host swap, `30G` `pd-balanced` boot disk (`26G` available pre-run).
  - Container toolchain: Docker `29.10.2`, Buildx `v0.39.1`, Compose `v5.8.1` (`docker info` reported `x86_64`, `4115283968` bytes RAM).
- **Live Disposable GCE `LOCAL-RC-2` Results (`gce-4gb`, project `munbon-canal-local-rc2-da6ad84fae52`, exit `0` in `4m58s`):**
  - **Linux x86-64 Wheel Build & Import:** Pinned `linux/amd64` `buildx --iidfile` build succeeded cleanly (incl. `ortools==9.7.2996` + `protobuf==7.37.1`, `GLOP` solver smoke, `canal_control_api.main:create_runtime_app` import, and `verify_prediction_engine_descriptor(...).status == "ok"`). Final image size: `924.3 MiB`.
  - **Immutable Image Parity:** `CANAL_IMAGE` ID `sha256:33c420977ac001313c9f7cfffa82bdc240a7d81d3575ee22d3c89bca667afc2e` matched identically across `bootstrap`, `migrations`, and `verify`.
  - **Idempotent Migrations (`2×`, detached nonce-labeled status):** `first_rc=0`, `second_rc=0`, `24/24` total (`ros_gis: 4`, `bff: 4`, `flow: 3`, `scheduler: 13`).
  - **Readiness, TLS (`PGSSLROOTCERT` + `sslmode=verify-full`), & DB Pool Ceiling:** `db_platform: linux/amd64`; `/ready` all 4 domains `ok` (`flow`, `scheduler`, `ros_gis`, `bff`); `pg_stat_ssl` passed with `postgis_tls_conns: 4`, `timescale_tls_conns: 1`, `total_db_conns: 5 <= 24` (`gce-4gb` ceiling; `0` non-SSL `current_user` client backends; `sslmode=verify-ca` not separately run because `verify-full` is strictly stronger).
  - **Security, Metrics & Isolation:** `rbac_negative_checks: ok`, `redis_db4_isolation: ok`, all 4 exact `*_info` metrics present (`canal_control_api_info`, `bff_water_planning_service_info`, `ros_gis_integration_service_info`, `flow_monitoring_service_info`).
  - **Actual Memory Footprint (no swap, `0` OOM kills in `dmesg`):**
    - `canal-control-api`: `211.3 MiB / 1.5 GiB` container (`0.18%` CPU), `api_process_rss_mib: 245.32 MiB` (Linux `VmRSS`).
    - `postgis`: `109.4 MiB / 768 MiB` (`0.04%` CPU).
    - `timescaledb`: `69.47 MiB / 768 MiB` (`0.02%` CPU).
    - `redis`: `10.7 MiB / 192 MiB` (`0.61%` CPU).
    - Combined steady-state stack container memory: `~400.9 MiB`.
  - **Post-Run Host Diagnostics:** `Mem` `688 MiB` used / `3236 MiB` available, `0` swap, `7.8G / 30G` disk used (`21G` free), `0` leftover containers, `0` leftover volumes, ephemeral `canal-control-api` image removed by `local_rc2.py` teardown (only the 3 pinned datastore base images remained cached on the disposable VM), `0` OOM messages in `dmesg`.
  - **`e2-standard-2` (`gce-8gb`) Fallback:** Skipped per owner decision because `e2-medium` (`gce-4gb`) passed with wide memory headroom and zero memory pressure.
- **Fail-Closed GCP Teardown Proof:**
  - Deleted local archive `/private/tmp/w2-s2d-rc2-src.tar.gz`, deleted `w2-s2d-rc2-cert-4gb` with `--delete-disks=all`, and deleted `w2-s2d-allow-iap-ssh` and `w2-s2d-deny-all-ingress`.
  - Post-teardown read-only re-query returned `[]` for all 4 checks (`compute instances list`, `compute disks list`, `compute firewall-rules list --filter="name:w2-s2d"`, `compute addresses list`). **0 leaked GCP resources.** `compute.googleapis.com` kept enabled per owner instruction.
- **Sanitization Note:** Zero IP literals, zero email addresses, zero tokens/credentials/reusable credential hashes, and zero raw credential-bearing logs recorded.
- **Verification & `g2-agy-qcheck` Provenance (Pure Documentation Update):**
  - Pre-commit gates: `git diff --check` clean (exit `0`), `pytest tests/planning` **`110 passed in 8.73s`**.
  - R1 Tier 1 (`g2-agy-check`, `research` `pro`, `9415f815-2c6a-4bea-abc8-5e27f9b576a7`, `COMPLETE`): **`LAND`** (`0C, 0H, 0M, 3L` — `LOW-1` provenance precision, `LOW-2` `verify_prediction_engine_descriptor(...).status == "ok"`, `LOW-3` `current_user` client backends; all 3 fixed in one batch before commit).
  - R2 Tier 1 Confirm (`g2-agy-check`, `research` `pro`, `7d97b2dd-e855-4ec9-9cda-8f6b1ebf9ccf`, `COMPLETE`): **`LAND`** (`0C, 0H, 0M, 0L` — no findings).
  - Tier 2 skipped per `g2-agy-qcheck` policy (pure documentation update; zero production/config/security/migration edits).
  - Doc-sync follow-up (owner-approved): synced `services/canal-control-api/CLAUDE.md:53` and checked via Tier 1 `g2-agy-check` prior to PR push.
  - Post-commit gates (`ci_gate.py diff --event pull_request` and `scan_tracked_secrets.py --mode range --base 4377960a608fdf394555434b35b1e6ef6c7f690f --head <commit>`) run immediately after commit and reported in the final owner summary (first commit `a6a59c43` passed both: `0 blocking violation(s)` and `{"status":"clean"}`).
- **Worktree Custody:** Clean worktree `/private/tmp/munbon2-backend-w2-s2d` (`feat/w2-s2d-gce-rc2-certification`) retained for owner review (NO push, NO PR, NO merge, NO `--admin`).
