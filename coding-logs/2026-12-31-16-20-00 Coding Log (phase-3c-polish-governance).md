# Coding Log — Phase 3C (`3C-0a`: Polish, CI Aggregator & Wave 1–2 Register Sync)

**Date:** 2026-12-31 (Asia/Bangkok)
**Branch:** `feat/p3c-0-polish-ci-aggregator-register-sync`
**Base (`origin/main`):** `a97bb881fb407133b4752035e538a02a2c241bcd` (`PR #273`, Gate 3 register sync)
**Worktree:** `/private/tmp/munbon2-backend-p3c-0` (dirty primary checkout left untouched; primary `.codex/coding-log.current` untouched)

---

## Owner Decisions Locked Before Execution

1. Split `3C-0` into two PRs: **PR 1 (`3C-0a`)** covers Python/CI/register scope (`W2-S2-PORT`, Gate 3 R2 test polish, always-running CI aggregator workflow, Wave 1–2 register sync); **PR 2 (`3C-0b`)** covers `scada-gate-control-web` UI follow-ups in a separate clean worktree.
2. Keep `P08-draft` `planned`/`pending` and omit it from `3C-0a`.
3. Create this Phase 3C Coding Log inside the clean worktree and mark `W2-S2-PORT` `CLOSED (Phase 3C-0a)` in the Wave 2 Coding Log (`W2-S1g-SENSOR` remains `OPEN` `Post-W2`).

---

## Discovery Provenance (`RepoPromptCE`)

- Auto-created and bound workspace `Phase 3C-0 Polish & CI Aggregator` (Tab `T1`) to `/private/tmp/munbon2-backend-p3c-0`.
- Verified `git(op="log", count=1)` matched `a97bb881`.
- Read-only tools invoked: `bind_context`, `git`, `file_search`, `read_file`.

---

## Scope

1. **`W2-S2-PORT` (`services/scheduler/src/services/clients/scada_http.py`, `services/scheduler/tests/unit/test_scada_http.py`):**
   - Hardened `require_hostonly_http_base_url` to reject non-string/empty/whitespace/ASCII-and-C1-control input, raw `?`/`#`/`;`/`\\` delimiters, trailing `//`, embedded userinfo (without echoing raw URLs or credentials), bad scheme / missing `hostname`, path/`params`/query/fragment, invalid `%` in hostname (preserving bracketed IPv6 `%25`), trailing bare `:`, invalid or out-of-range `parsed.port` (`1..65535`), and `httpx.InvalidURL`, raising detached `ValueError` (`__cause__ is None` and `__context__ is None`, clean message and ordinary traceback; `capture_locals=True` in callers' own frames is outside constructor scope).
   - All 5 client constructors raise detached `ValueError`; both FastAPI boundary dependencies (`get_auth_step_up_client`, `get_scada_operator_client`) translate those `ValueError`s into detached HTTP `503` responses with static details.
2. **Always-Running CI Aggregator (`O-PROT-2` Source Prerequisite):**
   - Added stdlib-only `tools/ci/detect_changed_suites.py` with strict POSIX relative path matching, leading-`-` ref rejection, `--no-replace-objects`, `--end-of-options`, `--no-renames -z` diff handling, and fail-closed base/head/commit validation.
   - Residual trust boundary: `ci-required-gate.yml` runs `detect_changed_suites.py` from the PR checkout (guarded by `/tools/ci/` in `.github/CODEOWNERS` once `O-PROT-1` is enforced); `tests/planning/` is not yet wired into any hosted workflow (pre-existing repo gap, noted as a post-`O-CI` follow-up).
   - Added `.github/workflows/ci-required-gate.yml` (unfiltered `pull_request` trigger, `permissions: contents: read`, `workflow_call` delegation to `control-plane-hardening-tests.yml` and `flow-monitoring-tests.yml`, fail-closed `if: always()` gate).
   - Replaced `on.pull_request` with `on.workflow_call` in `control-plane-hardening-tests.yml` and `flow-monitoring-tests.yml` (keeping `push.paths` aligned with `detect_changed_suites.py`). Kept `secret-scan.yml` untouched.
   - Added `/tools/ci/` to `.github/CODEOWNERS` and added `tests/planning/test_ci_required_gate.py`.
   - Updated lockstep guards in `tests/planning/test_repo_hygiene_manifest.py`, `CLAUDE.md`, `ops/control-plan-read-local/tests/test_local_artifacts.py`, and `ops/canal-monolith-local-rc2/tests/test_local_rc2_artifacts.py`.
   - Hosted execution remains blocked on `O-CI` (zero hosted CI pass claimed).
3. **Gate 3 R2 Test Polish & Wave 1–2 Register Sync:**
   - Updated `tests/planning/test_completion_register.py`: pinned `LC_ALL=C` and `GIT_CONFIG_SYSTEM=os.devnull` (`LOW #2`), switched canary to canonically decomposable `café` with `NFD != NFC` assertion (`NEW-1`), added the second OAuth credential-prefix negative payload + dynamic non-echo assertions across both `getrepr(showlocals=True)` and `TracebackException(..., capture_locals=True)` including `exc_script` and `exc_man` (`NEW-2`).
   - Updated `docs/development/DEVELOPMENT_COMPLETION_REGISTER.md` with `W1-S1`, `W1-S2`, `W1-S3`, `W2-S1`, `W2-S2`, matching `EV-*` rows, `P01`/`EV-P01` sync base `a97bb881`, and `O-PROT-2`/`EV-GOV` aggregator note. Preserved `LOCAL-RC-1` (`deb416af` + `067b3e22`), `F-06`/`F-09` (`source-partial`), `P08-draft` (`planned`/`pending`), and all open `O-*`/`E1`/`E2`/`P08-final` rows.
4. **Coding Logs:**
   - Marked `W2-S2-PORT` `CLOSED (Phase 3C-0a)` in `coding-logs/2026-12-27-08-30-00 Coding Log (phase-3b-w2-canal-monolith).md`.

---

## TDD RED Proof (Pre-Implementation)

- `services/scheduler/tests/unit/test_scada_http.py`: `39 failed, 23 passed` (invalid ports accepted or raw URLs/credentials echoed).
- `tests/planning/test_ci_required_gate.py`: `26 failed` (missing aggregator workflow, detector script, and `/tools/ci/` CODEOWNERS entry).
- `tests/planning/test_completion_register.py`: `5 failed, 95 passed` (new Wave 1/2 rows and `P01` sync base missing; `NEW-2` caught literal fixture strings in pytest long-style source rendering, converted to dynamic runtime sentinels).

---

## Verification & QCHECK Provenance

### Verification Matrix (Post-R1 Batch Fixes)
- `git diff --check a97bb881fb407133b4752035e538a02a2c241bcd`: clean.
- `ruff check --no-cache`: `All checks passed!` across all 9 touched Python files.
- `infra/pm2` (`npm ci && npm run lint && npm run verify`, pre-R1; workflow/pm2 files unchanged in R1-to-R2; temp `node_modules` removed): `10/10` suites, `99/99` tests.
- `PY313` `tests/planning/ tests/dev/test_w1_s4e2_live_gcs_lab.py`: `146 passed` x3 (`11.84s` / `11.90s` / `11.61s`).
- `Py3.11` venv (`pip check` clean):
  - `packages/water-planning-core/tests`: `42 passed` x3 (`7.19s` / `6.93s` / `8.61s`).
  - `ops/control-plan-read-local/tests/test_local_artifacts.py`: `53 passed` x3 (`1.63s` / `0.88s` / `0.96s`).
  - `ops/canal-monolith-local-rc2/tests/test_local_rc2_artifacts.py`: `10 passed` x3 (`1.56s` / `1.35s` / `1.87s`).
  - `services/canal-control-api/tests/unit`: `59 passed` x3 (`28.78s` / `26.46s` / `32.25s`).
  - `services/scheduler` (`tests/unit tests/api tests/test_suite_discovery.py`): `1210 passed` x3 (`45.00s` / `80.74s` / `106.26s`).
- Hosted GitHub Actions execution: **BLOCKED** (`O-CI` billing lock; zero hosted pass claimed).

### Two-Tier Cross-Family `g2-agy-qcheck` (2-Round Convergence)
- **R1 Discovery (`r1.diff`, 1575 lines, sha256 prefix `01bfc2a2059b`):**
  - Tier 1 (`research`, `pro`, `6ae8910b-f266-49ad-83f2-fa44089428f2`): `FIX BEFORE COMMIT` (`0C / 0H / 2M / 4L`).
  - Tier 2 (cross-family OpenAI `gpt-6.3-astra` `high`, ChatGPT subscription auth, `thread_id: 01a2cb74-4d3c-7690-95e9-7c7047a793a4`, exit `0`, `4m17s`, `101` JSONL lines, `0` errors, `COMPLETE`): `FIX BEFORE COMMIT` (`0C / 1H / 4M / 1L` — `H1` in `packages/water-planning-core/tests/test_models_and_ddl_ownership.py:275`).
  - All accepted findings (`H1`, Tier 1 `#1`–`#5`, Tier 2 `M1`–`M4`, `L1`) batch-fixed in one pass (`#6` pre-existing `tests/planning/` CI gap deferred post-`O-CI`).
- **R2 Scoped Confirm (`r1-to-r2.diff`, 655 lines, sha256 prefix `8e8fe2d8c15c`; `r2-full.diff`, 1809 lines, sha256 prefix `44d814277289`):**
  - Tier 1 (`research`, `pro`, `68ae6687-affb-4787-b65a-dda58e2c8665`): **`LAND`** (`0C / 0H / 0M / 2L` test-strength notes).
  - Tier 2 (cross-family OpenAI `gpt-6.3-astra` `high`, ChatGPT subscription auth, `thread_id: 01a2cb80-9a75-7b12-9cfe-f067f8075524`, exit `0`, `2m25s`, `57` JSONL lines, `0` errors, `COMPLETE`): `0C / 0H / 2M` (all R1 production fixes confirmed `FIXED`; two test-only MEDIUM refinements: `R2-M1` structural parse/lookup redaction in `test_completion_register.py`, `R2-M2` `--base=`/direct-call option-rejection assertions in `test_ci_required_gate.py`).
  - **R2 test-only disposition (no production bytes changed; 2-round cap honored, no R3 needed):** Applied `R2-M1`, `R2-M2`/Tier 1 `LOW-1`, and Tier 1 `LOW-2` (bracketed IPv6 zone ID + non-`%00` `%` hostname tests in `test_scada_http.py`), then re-ran `ruff` and the 3 affected test files (`test_completion_register.py`, `test_ci_required_gate.py`, `test_scada_http.py`) cleanly.
- **Assurance note:** Cross-family OpenAI `gpt-6.3-astra` at `high` satisfied Tier 2 (`high` is not equivalent to `xhigh`).

## Worktree Custody & Delivery Status
- Clean worktree `/private/tmp/munbon2-backend-p3c-0` on `feat/p3c-0-polish-ci-aggregator-register-sync`.
- Local commit + 4 base-pinned post-commit security gates run immediately after this log update; **NOT pushed / NO PR / NO merge** pending explicit owner authorization.
