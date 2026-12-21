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
  - `B-F03` (`HIGH`): **ACCEPTED** — Exhaustive 4-way root file partition (`16 pinned + 12 S01 + 16 archive-hold + 117 purged == 161`) scheduled for `W1-S1b`.
  - `B-F04` (`HIGH`): **ACCEPTED** — Expanded `W1-S1a` Oracle to full `control-plane-hardening-tests.yml` local parity (`CLAUDE.md` is in its `paths:` trigger).
  - `B-F05` (`MEDIUM`): **ACCEPTED** — Deleted `guidelines/` (3 files, foreign `BeautifyAI` boilerplate) in `W1-S1a`.
  - `B-F06` (`MEDIUM`): **ACCEPTED** — Reclassified `services/sensor-data/{api/unified.js,patches/*}` to DELETE in `W1-S1b`.
  - `B-F07` (`MEDIUM`): **ACCEPTED** — Deleted `services/bff-water-planning/{start_with_mock.sh,test_mock_integration.py}` alongside `services/mock-server/` in `W1-S1a`.
  - `B-F08` (`MEDIUM`): **ACCEPTED** — Retain `services/sensor-data/deploy-http-server.sh` until `W1-S1c` Track C2; exclude S01-retained `pm2-ecosystem.config.js` from live-code reference scan.
  - `B-F09` (`MEDIUM`): **ACCEPTED** — 30 zero-ref dead `scripts/` files + `.trivyignore` scheduled for DELETE in `W1-S1b`.
  - `B-F10` (`MEDIUM`): **ACCEPTED** — `README.md` left untouched (`CURRENT_GUIDES`); `CLAUDE.md` lines 5, 8, 84–103 updated accurately.
  - `B-F11` (`LOW`): **ACCEPTED** — Remove `test-send-data.js`, `check-data.js`, `check-sqs.js` + `services/sensor-data/package.json` lines 21–23 in `W1-S1b`.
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
- Committed locally on `chore/w1-s1a-repo-hygiene` (NO push, NO PR, NO merge without explicit owner authorization). Post-commit 4-gate security results recorded in closeout summary.
