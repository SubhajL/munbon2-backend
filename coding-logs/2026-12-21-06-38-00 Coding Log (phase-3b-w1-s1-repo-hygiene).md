# Coding Log — Phase 3B Wave 1 `W1-S1` Repo De-Sprawl & Hygiene

**Date:** 2026-12-21 (Asia/Bangkok)  
**Base `origin/main`:** `cdb98505065d88efd52ff76eb5b3e8f158b2764e` (post-PRs `#238`, `#239`, `#240`; `v0.9.1-dark-pm2-hardened`)  
**Worktree:** `/private/tmp/munbon2-backend-w1-s1a` on branch `chore/w1-s1a-repo-hygiene` (dirty primary checkout at `dab16304` and its `.codex/coding-log.current` left 100% untouched)  
**Pointer Update Authorization:** Owner approved creating a Phase 3B Coding Log and updating **only the feature worktree's** `.codex/coding-log.current`.

---

## Planning (`g2-agy-planning`) — `W1-S1` DREP Synthesis

- **Primary planner (Draft A & synthesis):** Gemini Neon (High).
- **Secondary planner (Draft B / adversarial challenge):** Fresh read-only Antigravity `research` subagent pinned to **Gemini Carbon (High)** (`gemini-4-carbon-high`, conversation `df89bd8a-50ca-41c8-a8ed-18bd3108c097`).
  - *Shared-family note:* Primary and secondary share the Gemini model family while using distinct frontier models (`Neon High` vs `Carbon High`); assurance limit recorded.
- **Dispositions of all 14 Draft B findings (`B-F01`–`B-F14`):**
  - `B-F01` (`CRITICAL`): **ACCEPTED** — `test_repo_hygiene_manifest.py` asserts purged tracked absence via `git ls-files` (immune to untracked gitignored `.claude/`/`.cursor/`) and scopes live-reference scanning to executable/config files.
  - `B-F02` (`HIGH`): **ACCEPTED** — Replaced `Makefile` completely with clean `help`, `test-root`, and `check-contracts`, clearing all 3 `blocked` `credential-url` findings on `cdb98505:Makefile:57-59`.
  - `B-F03` (`HIGH`): **ACCEPTED** — Exhaustive 4-way root file partition (adjusted in `W1-S1b` R1 QCHECK to `17 pinned + 12 S01 + 16 archive-hold + 116 purged == 161` after restoring `frontend-config.js`).
  - `B-F04` (`HIGH`): **ACCEPTED** — Expanded `W1-S1a` Oracle to full `control-plane-hardening-tests.yml` local parity (`CLAUDE.md` is in its `paths:` trigger).
  - `B-F05` (`MEDIUM`): **ACCEPTED** — Deleted `guidelines/` (3 files, foreign `BeautifyAI` boilerplate) in `W1-S1a`.
  - `B-F06` (`MEDIUM`): **ACCEPTED** — Reclassified `services/sensor-data/{api/unified.js,patches/*}` to DELETE in `W1-S1b`.
  - `B-F07` (`MEDIUM`): **ACCEPTED** — Deleted `services/bff-water-planning/{start_with_mock.sh,test_mock_integration.py}` alongside `services/mock-server/` in `W1-S1a`.
  - `B-F08` (`MEDIUM`): **ACCEPTED** — Retain `services/sensor-data/deploy-http-server.sh` until `W1-S1c` Track C2; exclude S01-retained `pm2-ecosystem.config.js` from live-code reference scan.
  - `B-F09` (`MEDIUM`): **ACCEPTED** — 30 zero-ref dead `scripts/` files + `.trivyignore` scheduled for DELETE in `W1-S1b`.
  - `B-F10` (`MEDIUM`): **ACCEPTED** — `README.md` left untouched (`CURRENT_GUIDES`); `CLAUDE.md` lines 5, 8, 84–103 updated accurately.
  - `B-F11` (`LOW`): **ACCEPTED** — Remove `test-send-data.js`, `check-data.js`, `check-sqs.js` + `services/sensor-data/package.json` lines 19–21 (at `871c2381`) in `W1-S1b`.
  - `B-F12` (`LOW`): **ACCEPTED** — `services/gis/package.json:33` also consumes `shared/nodejs`; retained in Wave 1.
  - `B-F13` (`LOW`): **ACCEPTED** — Deleted `docs/test-venv/` (5 files) in `W1-S1a`; 18 disabled `.github/workflows/` files (`17 *.disabled` + `disabled-workflows.txt`) deferred to `W1-S1c` Track C2.
  - `B-F14` (`NOTE`): **ACCEPTED** — Recorded 4 QGIS sidecar dirs (8 metadata files) and S01 Track C2 coupling notes.

---

## Slice `W1-S1a` Execution Record

### Scope
- Deleted **605 tracked files** (8 zero-ref dormant services, 2 dead `bff-water-planning` mock-server files, `k8s/`, `infrastructure/`, `shared/python/`, `guidelines/`, `debug-utils/`, `mobile-apps/`, `tasks/`, `templates/`, `.claude/`, `.cursor/`, `.roo/`, `.taskmaster/`, `docs/test-venv/`).
- Rewrote `Makefile` (`help`, `test-root`, `check-contracts`) — clears 3 `blocked` `credential-url` findings.
- Updated `CLAUDE.md` lines 5, 8, 84–103 (18 tracked `services/*` dirs: 10 active + 8 pinned legacy/dormant; `shared/nodejs`).
- Created `tests/planning/test_repo_hygiene_manifest.py` (`T1`–`T4`, `T7`).

### TDD RED Proof (Pre-Implementation)
- `pytest -q tests/planning/test_repo_hygiene_manifest.py` → `4 failed, 1 passed in 1.14s`:
  - `test_w1_s1a_purged_trees_are_not_tracked` (605 tracked files)
  - `test_makefile_is_clean_and_has_zero_blocked_secret_findings` (missing `test-root:`)
  - `test_keepers_and_claude_md_accuracy` (`48 microservices` in `CLAUDE.md`)
  - `test_no_live_code_references_to_w1_s1a_purged_paths` (7 hits: `Makefile:91,95,98`, `services/bff-water-planning/start_with_mock.sh:14,16,41`, `services/bff-water-planning/test_mock_integration.py:172`)
  - `test_tracked_paths_ignores_untracked_gitignored_ide_dirs` (PASS)

### Verification Gates (Initial Pass)
- `ops/control-plan-read-local/tests` + `ops/control-plan-read-runtime/tests`: `918 passed` (Python) + `51/51` (Node).
- `infra/pm2`: `npm run lint && npm run verify` → `10/10` suites, `118/118` tests.
- `services/scada-gate-control`: `typecheck + lint + vitest` → `494 passed, 8 skipped`.
- `services/scada-gate-control-web`: `typecheck + lint + vitest` → `197/197` + Next.js 16 production build.
- `services/flow-monitoring`: `1407 passed, 15 skipped, 93.70%` coverage (`--cov-fail-under=90`).
- `services/scheduler`: `1090 passed, 59 skipped`.
- `services/bff-water-planning`: `348 passed, 31 skipped`.
- `services/ros-gis-integration`: `283 passed, 16 skipped`.
- Machine-boundary contracts: `scheduler` `77/77`, `scada-gate-control` `6/6`.
- `tests/planning/ + tests/dev/`: `117 passed × 3`.
- `tests/security/` (with inherited `SIGHUP=SIG_DFL`; tool runner spawns with `SIGHUP=SIG_IGN`): `1624 passed in 374.13s`.

### QCHECK R1 Discovery (`g2-agy-qcheck`)
- **Tier 1 Empirical Reviewer** (`research`, `inherit` / Gemini Neon High, `6c495a72-157b-47a9-ba72-ee5449581bb6`): `COMPLETE` — 2 `MEDIUM`, 4 `LOW`, 2 `NOTE`.
- **Tier 2 Semantic Reviewer** (`research`, `Gemini Carbon (High)` / `gemini-4-carbon-high`, `cbdd0176-4c18-478e-b42e-58bde4b07487`; shared Gemini family vs Neon primary): `COMPLETE` — 1 `HIGH` (`T2-F01`), 2 `MEDIUM` (`T2-F02`, `T2-F03`), 2 `LOW` (`T2-F04`, `T2-F05`), 1 `NOTE` (`T2-F06`).
- **R1 Batch Dispositions:**
  - `T2-F01` (`HIGH` — **CRITICAL CATCH**): **ACCEPTED** — `tests/planning/test_repo_hygiene_manifest.py` lines 189 & 247 triggered 2 `blocked` `literal-assignment` findings (parameter/prose name matching `SECRET_NAME_SUFFIX` followed by a colon). Renamed to `fragment`/`needle`, isolated module key `w1_s1a_scan_tracked_secrets`, and expanded `T2` to self-scan `("Makefile", "CLAUDE.md", "tests/planning/test_repo_hygiene_manifest.py")`.
  - Tier 1 `MEDIUM #1` + `T2-F02` (`MEDIUM`): **ACCEPTED** — Added `S01_WAVE1C_PINNED_SERVICES`, exact 18-service set equality check + `CLAUDE.md` parity, `services/sensor-data/data` (≥26), and `PROTECTED_LOCKFILES`.
  - Tier 1 `MEDIUM #2`: **ACCEPTED** — Documented `services/scheduler/venv` + `services/scada-gate-control/node_modules` prerequisite in `Makefile` `help`.
  - Tier 1 `LOW #3` + `T2-F03` (`MEDIUM`): **ACCEPTED** — Expanded `_is_live_code_path` (`.sql`, `config/`, `Dockerfile`, `requirements*.txt`, `ecosystem*.config.js`, `tsconfig*.json`, `next.config.*`, `docker-compose*.yml`, root pinned ecosystems), added quote-aware `_strip_comment`, added 8 purged fragments, and added `tmp_path` regression test.
  - `T2-F04` (`LOW`): **ACCEPTED** — Exact Makefile target list assertion `["help", "test-root", "check-contracts"]`.
  - `T2-F05` (`LOW`): **ACCEPTED** — Added `--literal-pathspecs` + `unignored_untracked_paths` check (immune to gitignored `node_modules`/`__pycache__`).
  - Tier 1 `LOW #5`: **ACCEPTED** — Added `services/gis` to `CLAUDE.md` `shared/nodejs` retention rationale.
  - Tier 1 `LOW #6`: **NOTED** — `scan_tracked_secrets.py` offers no public Python classifier API; matches existing repo test pattern (`frozenset()` fail-closed baseline).
  - Tier 1 `NOTE #7`: **DEFERRED** — Pre-existing `CLAUDE.md` lines 10, 98, 127 outside `W1-S1a` scope.
  - `T2-F06` (`NOTE`): **ACCEPTED** — Updated `CLAUDE.md` line range to `84–103`.

### Re-Verification After R1 Fixes
- `make help` → clean output documenting `services/scheduler/venv` + `services/scada-gate-control/node_modules` prereq for `check-contracts`.
- `pytest -q tests/planning/ tests/dev/` → `117 passed × 3` (`3.30s`, `3.18s`, `3.25s`), including `T2` self-scanning `Makefile`, `CLAUDE.md`, and `tests/planning/test_repo_hygiene_manifest.py`.
- Direct `scan_tracked_secrets._classify_blob` check on all 5 modified/created files → `0 blocked` each.

### QCHECK R2 Confirm (`g2-agy-qcheck`) — Cleared to Commit Locally
- **Tier 1 Empirical R2 Confirm** (`research`, `inherit` / Gemini Neon High, `1830e969-bfd0-4979-bd95-17d1316d26b4`): `COMPLETE` — all 8 R1 items `RESOLVED`; 1 doc-only `LOW` (line 25 `84–100` → `84–103`, fixed below).
- **Tier 2 Semantic R2 Confirm** (`research`, `Gemini Carbon (High)` / `gemini-4-carbon-high`, `98850c2b-98d2-43e5-bdf9-7365cd90b60e`; shared Gemini family vs Neon primary): `COMPLETE` — all 6 R1 finding groups `RESOLVED`; `0` new `CRITICAL`/`HIGH`/`MEDIUM`; 1 optional `LOW` (`T2-R2-F01`: mid-word `#` in `requirements*.txt` / YAML / shell — deferred to `W1-S1b`). Raw unstripped scan of all `1,056` `live_code_files(ROOT)` for all 25 forbidden fragments returned `0` hits.

### Delivery Status
- **`W1-S1a` delivered:** PR `#241` merged onto `origin/main` at `871c238129a7b14af914f62d1cf050237e6450ab` (from `a5acfb295d858ddc2ea62e33b7b48c747a4df4cd`). Worktree `/private/tmp/munbon2-backend-w1-s1a` and local branch `chore/w1-s1a-repo-hygiene` removed cleanly.
- **`W1-S1a` 4 post-commit security gates (`cdb98505..a5acfb29`):** `ci_gate.py diff pull_request` PASS (`0` blocking), `ci_gate.py diff push` PASS (`0` blocking), `ci_gate.py full-tree pull_request` PASS (`0` blocking, `2983` non-blocking), `scan_tracked_secrets.py --mode range` clean (`[]`).

---

## Slice `W1-S1b` Execution Record

**Worktree:** `/private/tmp/munbon2-backend-w1-s1b` on branch `chore/w1-s1b-repo-hygiene` off `origin/main` `871c238129a7b14af914f62d1cf050237e6450ab`.

### Scope
- Deleted **303 tracked files**: `116` zero-ref root files (incl. `.trivyignore` and 2 `~$*.xlsx` lockfiles; `frontend-config.js` restored per R1 `T2-F01`), `7` non-S01 `temp_shapefile_check/` files (keeping `test_moisture_e2e.js`), `30` zero-ref Era-0 `scripts/` files (keeping `check-machine-boundary-contracts.sh` + 7 S01-coupled), `141` zero-ref loose top-level files in `services/sensor-data/` (keeping `15` active + `10` S01-coupled incl. `deploy-http-server.sh`), and `9` dead subdir files (`vercel-deployment/` `6`, `api/unified.js` `1`, `patches/` `2`).
- Removed dead scripts `test:send`, `check:data`, `check:sqs` from `services/sensor-data/package.json` lines 19–21 (zero `package-lock.json` diff).
- Fixed `T2-R2-F01` (`LOW` from `W1-S1a` R2): `_strip_comment` requires start-of-line or whitespace before `#` in `Dockerfile`/`.txt`/`.yml`/`.yaml`/`.sh` so `#subdirectory=` in pip VCS URLs is never masked; extended `tmp_path` test fixture across `.txt`, `.sh`, `.yml`.
- Added exhaustive 4-way root partition test (`17 + 12 + 16 + 116 == 161`), `scripts/` + `temp_shapefile_check/` locks + `unignored_untracked_paths` checks, `W1-S1b` live-code reference + pinned HTML `<script src>` guards, and exhaustive `services/sensor-data/` top-level partition test (`15 + 10 + 141 == 166`) + exact 12-script key-set check in `tests/planning/test_repo_hygiene_manifest.py` (`T5`, `T6`, live-ref guard). Added `services/sensor-data/package.json` to `S1A_SLICE_SELF_SCAN_PATHS`.
- Known Track C2 deferrals noted: S01-retained `pm2-ecosystem.config.js:101,107,123,167` still references purged `./services/sensor-data/{auto-update-tunnel.sh,tunnel-external-url.txt}` and `./run-consumer.sh` (per `B-F08`); `services/sensor-data/CLAUDE.md:39` still mentions `"~150 root scripts"`; pinned HTML dashboards retain dead `<a href="frontend-health-dashboard.html">` back-link at line 201 (non-executing).

### TDD RED Proof (Pre-Deletion)
- `pytest -q tests/planning/test_repo_hygiene_manifest.py` → `2 failed, 5 passed in 2.10s`:
  - `test_w1_s1b_root_scripts_and_temp_shapefile_partition` (`117` tracked root files prior to `T2-F01` restoration of `frontend-config.js`)
  - `test_w1_s1b_sensor_data_hygiene_and_package_scripts` (`150` tracked `sensor-data` files)
  - `T1–T4` + `T7` (incl. `T2-R2-F01` and `T2` self-scan) all passed.

### Verification Gates (Initial Pass — Pre-R1-Fix)
- `tests/planning/ + tests/dev/`: `119 passed × 3` (`3.61s`, `3.46s`, `3.70s`).
- `services/sensor-data`: `typecheck + lint (0 errors, 7 pre-existing warnings) + 23/23 suites, 265/265 tests × 3` (zero lockfile diff).
- `infra/pm2`: `npm run lint && npm run verify` → `10/10` suites, `118/118` tests (zero lockfile diff).
- `services/ros-gis-integration`: `283 passed, 16 skipped`.
- `services/flow-monitoring`: `1407 passed, 15 skipped, 93.70%` coverage (`--cov-fail-under=90`).
- `tests/security/` (inherited `SIGHUP=SIG_DFL`): `1624 passed in 378.01s`.

### QCHECK R1 Discovery (`g2-agy-qcheck`)
- **Tier 1 Empirical Reviewer** (`research`, `inherit` / Gemini Neon High, `067185be-ee7d-4d0f-9467-d1d6d7248a90`): `COMPLETE` (`0 CRITICAL`, `0 HIGH`, `2 MEDIUM`, `2 LOW`, `3 NOTE`).
- **Tier 2 Semantic Reviewer** (`research`, `Gemini Carbon (High)` / `gemini-4-carbon-high`, `8b516c16-26bf-4958-944c-fab7d414e944`; shared Gemini family vs Neon primary): `COMPLETE` execution, `PARTIAL` verdict (`1 HIGH` `T2-F01`, `1 MEDIUM` `T2-F02`, `2 LOW` `T2-F03`/`T2-F04`, `1 NOTE` `T2-N01`).
- **R1 Batch Dispositions:**
  - `T2-F01` (`HIGH` — **CRITICAL CATCH**): **ACCEPTED** — Restored `frontend-config.js` (`0` scanner findings) loaded by pinned `frontend-{moisture,water-level}-graphs.html:9,232`. Partition now `17 + 12 + 16 + 116 == 161` (`303` deletions). Added local `<script src>` check on pinned dashboards.
  - `T2-F02` + Tier 1 `MEDIUM #1`: **ACCEPTED** — Added `unignored_untracked_paths` check for purged `scripts/` and `temp_shapefile_check/`, referenced `S1B_SD_PURGED_SUBDIRS_FILES` (9 entries) in `T6`, and added `test_no_live_code_references_to_w1_s1b_purged_paths()`.
  - Tier 1 `MEDIUM #2` + `T2-N01`: **RECORDED** — Documented `pm2-ecosystem.config.js` (`B-F08`) and `services/sensor-data/CLAUDE.md:39` Track C2 deferrals above.
  - `T2-F03` + Tier 1 `LOW #4`: **ACCEPTED** — Moved `import json` to top level, updated docstring/message to `W1-S1a/W1-S1b`, asserted exact 12-script key set on `services/sensor-data/package.json`, and updated `B-F11` note to `lines 19–21`.
  - `T2-F04` + Tier 1 `LOW #3`: **ACCEPTED** — Included `Dockerfile` in mid-word `#` guard and added `.sh`, `.yml`, and `requirements.txt` comment-boundary test lines.

### Re-Verification After R1 Fixes
- `pytest -q tests/planning/ tests/dev/` → `120 passed × 3` (`4.88s`, `4.76s`, `4.81s`).
- Direct `scan_tracked_secrets._classify_blob` check on all 4 slice files (`test_repo_hygiene_manifest.py`, `services/sensor-data/package.json`, `frontend-config.js`, Coding Log) → `0 blocked` each.

### QCHECK R2 Confirm (`g2-agy-qcheck`) — Cleared to Commit Locally
- **Tier 1 Empirical R2 Confirm** (`research`, `inherit` / Gemini Neon High, `56b4bc2c-d309-4c3a-a012-2deca95f1917`): `COMPLETE` — all 5 R1 item groups `RESOLVED` (`8/8` tests in `test_repo_hygiene_manifest.py`, `303` deletions verified, `0` new `CRITICAL`/`HIGH`/`MEDIUM`; 1 optional `LOW` `Dockerfile` fixture deferred to `W1-S1c`).
- **Tier 2 Semantic R2 Confirm** (`research`, `Gemini Carbon (High)` / `gemini-4-carbon-high`, `5db68b75-56ad-4f41-81f7-0771fae8d5c8`; shared Gemini family vs Neon primary): `COMPLETE` — all 5 R1 item groups `RESOLVED`, `0` new `CRITICAL`/`HIGH`/`MEDIUM`; 1 optional `LOW` (`T2-R2-F01`: replace `"patches/simple-http-server"` prefix with its two full stems, deferred to `W1-S1c`).

### Delivery Status (`W1-S1b`)
- Committed locally on `chore/w1-s1b-repo-hygiene` (NO push, NO PR, NO merge without explicit owner authorization). Post-commit 4-gate security results reported in closeout summary.


---

## Slice `W1-S1c` Track C2 Execution Record

**Worktree:** `/private/tmp/munbon2-backend-w1-s1c` on branch `chore/w1-s1c-s01-hygiene` off `origin/main` `e53e6dfb0c41f697214c66d03552a4533cad3c4e` (`PR #242` merged; `W1-S1b` worktree and local branch removed cleanly beforehand).  
**Pointer Status:** `.codex/coding-log.current` on `origin/main` already points to this Coding Log (zero pointer change; dirty primary checkout at `dab16304` left 100% untouched).  
**CODEOWNERS:** Touches `/.github/workflows/` and `/tests/security/` (`@SubhajL` review required on PR).

### Planning (`g2-agy-planning`) — `W1-S1c` Track C2 DREP Synthesis
- **Primary planner (Draft A & synthesis):** Gemini Neon (High).
- **Secondary planner (Draft B / adversarial challenge):** Fresh read-only Antigravity `research` subagent pinned to **Gemini Carbon (High)** (`gemini-4-carbon-high`, conversation `65fc45fa-aa1b-4972-bf86-973e1dddb441`).
  - *Shared-family note:* Primary (`Neon High`) and secondary (`Carbon High`) are distinct frontier models within the Gemini family; assurance limit recorded.
- **Dispositions of all 9 Draft B findings (`B-F01`–`B-F09`):**
  - `B-F01` (`HIGH`): **ACCEPTED** — Sanitized `GIT_*` + `--literal-pathspecs` (`tracked == []` + `unignored_untracked == []`) for retired dirs (never `Path.exists()`); tracked absence + `not os.path.lexists` for concrete retired files (`25` in `F2`, `9` in `F3`, `6` in `F4`).
  - `B-F02` (`HIGH`): **ACCEPTED** — Retained `V2_KEY_DIGESTS` / `V2_KEY_LENGTHS` in `tests/security/test_s01_external_api_keys.py` with repo-wide subset guard against the exact `21` frozen non-C2 historical/Lambda/tunnel carriers (`V2_KEY_FROZEN_HISTORICAL_CARRIERS`).
  - `B-F03` (`HIGH`): **ACCEPTED** — Explicit `18` workflow basenames in `S1C_FORBIDDEN_FRAGMENTS` (no vacuous `.yml.disabled`), omitted bare `test-ec2-connection.py` (collides with `services/bff-water-planning/scripts/deploy-database-ec2.sh`), scoped service paths & extensionless JS stems.
  - `B-F04` (`MEDIUM`): **ACCEPTED** — Authored `F2–F5` atomically in RED phase before `F1 + F6–F8` (avoided `ImportError` on `test_s01_external_api_keys.py:16` and removed `3` pre-existing `blocked` lines in retired `TestExternalApiDeployer`); expanded `HYGIENE_SLICE_SELF_SCAN_PATHS` to all `9` touched non-deleted files.
  - `B-F05` (`MEDIUM`): **ACCEPTED** — Added negative assertions on `CLAUDE.md` and `services/sensor-data/CLAUDE.md:39`.
  - `B-F06` (`MEDIUM`): **ACCEPTED** — Expanded Oracle (`3×` on planning/dev, modified S01, `sensor-data`, and `smartfarm-water-control`; full `tests/security/`; full `control-plane-hardening-tests.yml` parity + `flow-monitoring`; 40-hex OIDs for range secret scan).
  - `B-F07` (`LOW`): **ACCEPTED** — Renamed `test_awd_ts_backup_host_guards`; removed dead helpers/stubs/imports/kwargs across `F2–F4`.
  - `B-F08` (`LOW`): **ACCEPTED** — Placed `Dockerfile` fixture at `services/flow-monitoring/Dockerfile`; asserted `not os.path.lexists("temp_shapefile_check/test_moisture_e2e.js")`.
  - `B-F09` (`NOTE`): **ACCEPTED** — Kept `services/smartfarm-water-control/scripts/{setup-databases.js,test-sensor-integration.js}` and `.gitignore` untouched (preserving `tests/planning/test_completion_register.py:605`).

### Scope
- Deleted **94 tracked files** (`3,765 → 3,671`): `46` across 3 S01-only dormant services (`bff-water-control` `29`, `external-api` `4`, `sensor-location-mapping` `13`), `1` `temp_shapefile_check/test_moisture_e2e.js`, `12` root S01 scripts, `10` `services/sensor-data/` top-level S01 scripts, `7` `scripts/` S01 scripts (leaving only `scripts/check-machine-boundary-contracts.sh`), and `18` `.github/workflows/{*.yml.disabled,disabled-workflows.txt}` files (leaving the `4` active `.yml` workflows).
- Updated `tests/security/test_s01_{required_host,runtime_credentials,external_api_keys}.py` with explicit tracked+filesystem non-existence guards and repo-wide `V2_KEY_DIGESTS` spread guard (`21 == 21` exact match); removed `3` pre-existing `blocked` lines in retired `TestExternalApiDeployer`.
- Updated `tests/planning/test_repo_hygiene_manifest.py` with post-C2 partitions (`15` services, `33` root, `0` `temp_shapefile_check`, `1` `scripts/`, `15` `sensor-data` top, `4` workflows), `S1C_FORBIDDEN_FRAGMENTS` (`53` entries), both `W1-S1b` R2 `LOW` fixes (`services/flow-monitoring/Dockerfile` fixture + `patches/simple-http-server-{accept-empty,validated}`), and `HYGIENE_SLICE_SELF_SCAN_PATHS` (`9` files, `0 blocked`).
- Updated `services/smartfarm-water-control/migrations/run-005-migration.sh:16` (removed stale `source load-credentials.sh` hint), `CLAUDE.md:5,72,84,95,98,103` (`18 → 15` services, `4` active workflows), and `services/sensor-data/CLAUDE.md:39` (removed `"~150 root scripts"`).

### TDD RED Proof (Pre-Deletion, Atomic `F2–F5`)
- `pytest -q tests/planning/test_repo_hygiene_manifest.py` → `5 failed, 5 passed in 5.91s` (self-scan passed on all `9` files with `0 blocked`; `Dockerfile` and `patches/simple-http-server-*` edge-case test passed; `T5` flagged the exact `7` expected live-code offenders: `services/smartfarm-water-control/migrations/run-005-migration.sh:16:load-credentials.sh` + `6` lines in `services/sensor-data/deploy-{moisture-http-complete,to-ec2}.sh`).
- Modified 3 `tests/security/test_s01_*.py` (`SIGHUP=SIG_DFL`) → `4 failed, 60 passed in 10.82s` (`T3a` failed on exact `['lambda-proxy-function.js', 'test-updated-endpoints.sh']`; `T1`/`T2`/`T3b` failed cleanly on still-tracked retired files/dirs).

### Verification Gates (Initial GREEN Pass)
- `tests/planning/ tests/dev/`: `122 passed × 3` (`7.39s`, `7.40s`, `8.04s`).
- Modified 3 `tests/security/test_s01_*.py` (`SIGHUP=SIG_DFL`): `64 passed × 3` (`10.85s`, `10.68s`, `14.17s`).
- Full `tests/security/` (`SIGHUP=SIG_DFL`): `1460 passed in 408.07s`.
- `services/smartfarm-water-control`: `typecheck + lint + test` → `56/56` suites, `344/344 × 3`.
- `services/sensor-data`: `typecheck + lint (0 errors, 7 pre-existing warnings) + test` → `23/23` suites, `265/265 × 3`.
- `infra/pm2`: `npm run lint && npm run verify` → `10/10` suites, `118/118`.
- `services/scada-gate-control`: `typecheck + lint + vitest` → `44 passed | 2 skipped (46)` suites (`494 passed, 8 skipped`).
- `services/scada-gate-control-web`: `typecheck + lint + vitest` (`33/33` suites, `197/197`) + Next.js 16 production build.
- `services/scheduler`: `1090 passed, 59 skipped`; `services/bff-water-planning`: `348 passed, 31 skipped`; `services/ros-gis-integration`: `283 passed, 16 skipped`.
- `ops/control-plan-read-local/tests` + `ops/control-plan-read-runtime/tests`: `918 passed` (Python) + `51/51` (Node) + campaign ledger valid.
- Machine-boundary contracts: `scheduler` `77/77`, `scada-gate-control` `6/6`.
- `services/flow-monitoring`: `1407 passed, 15 skipped, 93.70%` coverage (`--cov-fail-under=90`).
- Protected `package-lock.json` diff: empty.

### QCHECK R1 Discovery (`g2-agy-qcheck`)
- **Tier 1 Empirical Reviewer** (`research`, `inherit` / Gemini Neon High, `64c43281-7790-4cea-b5cc-78b7e80b9f36`): `COMPLETE` (`0 CRITICAL`, `0 HIGH`, `0 MEDIUM`, `2 LOW`, `3 NOTE`).
- **Tier 2 Semantic Reviewer** (`research`, `Gemini Carbon (High)` / `gemini-4-carbon-high`, `3c02c5a7-9b8f-44b0-b0bd-bbda3ff3793a`; shared Gemini family vs Neon primary): `COMPLETE — PASS` (`0 CRITICAL`, `0 HIGH`, `2 MEDIUM` `T2-F01`/`T2-F02`, `2 LOW` `T2-F03`/`T2-F04`, `2 NOTE`).
- **R1 Batch Dispositions:**
  - `T2-F01` (`MEDIUM`): **ACCEPTED** — Added `_clean_git_env()` and `--literal-pathspecs` + `-C` to `_tracked_contents()` / `_git()` (`test_s01_external_api_keys.py`), `_ts_search_paths()` (`test_s01_required_host.py`), and `tracked_paths()` / `unignored_untracked_paths()` / `rev-parse` / scratch-repo `git` calls (`test_repo_hygiene_manifest.py`); added `test_ignores_inherited_git_index_and_glob_pathspecs`.
  - `T2-F02` (`MEDIUM`): **ACCEPTED** — Set `GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=os.devnull`, `GIT_CONFIG_SYSTEM=os.devnull` in `_clean_git_env()`, added `-c core.excludesFile=/dev/null` to `_git_ls_files()` and `unignored_untracked_paths()` (caught by the new `$HOME/.config/git/ignore` regression test on macOS Git), and added explicit `os.path.islink(...)` rejection to all 4 retired-directory guards.
  - `T2-F03` (`LOW`): **ACCEPTED** — Widened `_is_live_code_path()` to include `scripts/`, `tools/`, and `contracts/` (`152` extra live files, `0` hits across `S1A`/`S1B`/`S1C`).
  - `T2-F04` (`LOW`): **ACCEPTED** — Added synthetic positive `S1C_FORBIDDEN_FRAGMENTS` assertion (`scripts/check.sh` + `.github/workflows/ref.yml`) and `S1B_SD_S01_TOP` negative loop on `services/sensor-data/CLAUDE.md`.
  - Tier 1 `LOW #1/#2`, `NOTE #3–#5`, `T2-N01`: **NOTED / DEFERRED** — Root `test-ec2-connection.py` guarded by `actual_top`; `smartfarm-water-control` console hints & `INTEGRATION_GUIDE.md` + pre-existing `CLAUDE.md:127` / `sensor-data/CLAUDE.md:17,22` remain out of Track C2 scope.

### Re-Verification After R1 Fixes
- `tests/planning/ tests/dev/`: `122 passed × 3` (`7.94s`, `7.84s`, `8.04s`).
- Modified 3 `tests/security/test_s01_*.py` (`SIGHUP=SIG_DFL`): `65 passed × 3` (`10.73s`, `10.61s`, `10.48s`).
- Protected `package-lock.json` diff: empty.

### QCHECK R2 Confirm (`g2-agy-qcheck`) — Cleared to Commit Locally
- **Tier 1 Empirical R2 Confirm** (`research`, `inherit` / Gemini Neon High, `3fddb185-2dbb-4840-bc4e-7b581b8e13c0`): `COMPLETE` — all 4 R1 findings (`T2-F01`–`T2-F04`) `RESOLVED`, `0` new defects, `0 blocked` on all 4 modified test files.
- **Tier 2 Semantic R2 Confirm** (`research`, `Gemini Carbon (High)` / `gemini-4-carbon-high`, `4802b308-c487-4677-bf0d-7ca96fc59346`; shared Gemini family vs Neon primary): `COMPLETE — PASS` — all 4 R1 findings `RESOLVED`, `0` new `CRITICAL`/`HIGH`/`MEDIUM`/`LOW`, `1` non-blocking `NOTE` (`T2-R2-N01` meta-test observation on `--literal-pathspecs` sibling fixture).

### Delivery Status (`W1-S1c` Track C2)
- Committed locally on `chore/w1-s1c-s01-hygiene` (NO push, NO PR, NO merge without explicit owner authorization). Post-commit 4-gate security results reported in closeout summary.
