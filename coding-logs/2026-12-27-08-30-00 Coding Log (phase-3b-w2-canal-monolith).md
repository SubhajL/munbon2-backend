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
