# Coding Log — Phase 3B `W1-S3` (Multi-Gate `scada-gate-control` & Proxy-Only `scada-gate-control-web`)

**Date:** 2026-12-21
**Branch:** `feat/w1-s3a-scada-multigate-backend` (Slice `W1-S3a`)
**Baseline (`origin/main`):** `ca41eba41880549011c0757f209e0838283dd9bb` (`3,710` tracked files)
**Worktree:** `/private/tmp/munbon2-backend-w1-s3a` (primary checkout `/Users/subhajlimanond/dev/munbon2-backend` at `dab16304` left 100% untouched)
**Prior Active Log:** `coding-logs/2026-12-21-12-20-00 Coding Log (phase-3b-w1-s2-influx-kafka-python-core).md` (switched with explicit owner authorization on 2026-12-21: "Both yes.")

---

## Planning Provenance (`g2-agy-planning`)

- **Primary Planner (Draft A & Synthesis):** Gemini 4 Neon (`high`).
- **Independent Second Planner (Draft B):** Fresh read-only native `research` subagent pinned to `Gemini Carbon (High)` (conversation `ed2ca559-4ca4-4c4a-800c-cda528948389`).
- **Shared-Family & Assurance Note:** `Gemini Carbon (High)` is a distinct frontier Gemini model from Neon within the shared Gemini model family; Draft B audited `origin/main` strictly read-only via `git show`/`git grep`/`git ls-tree` and produced 12 severity-ordered findings (`B-01`–`B-12`: 2 `CRITICAL`, 5 `HIGH`, 3 `MEDIUM`, 2 `LOW`). All 12 findings were **ACCEPTED** and incorporated into the approved DREP.
- **Synthesized 2-Slice Atomic Plan (`B-12`):**
  1. **`W1-S3a`** (this worktree): Multi-gate `services/scada-gate-control` backend (`F1`–`F17`), `infra/pm2` lockstep (`F18`), `GO_READ_FORBIDDEN_SCADA_ENV` + backend docs (`F19`).
  2. **`W1-S3b`** (separate PR after `W1-S3a` merges): Proxy-only multi-gate `services/scada-gate-control-web` UI (`F20`–`F27`) + `LOCAL-GO-READ-1` `gate_web` lockstep & web docs (`F28`).

---

## Slice `W1-S3a` — Multi-Gate `scada-gate-control` Backend + PM2/Ops Lockstep

### Scope & Protected Boundaries
- Implemented `F1`–`F19` (plus leaf `services/scada-gate-control/src/config-error.ts` to eliminate circular imports, and `services/scada-gate-control/src/shutdown.ts` extracted from `index.ts` for testable two-phase graceful shutdown).
- `T14` protected-boundary diff against `origin/main` (`services/scada-gate-control/package-lock.json`, `services/scada-gate-control-web/`, `shared/nodejs/`, `ops/control-plan-read-local/provisioning_contract.py`, `ops/control-plan-read-local/python-closures.lock`, `ops/control-plan-read-local/python-closure-receipts/`, `docs/operations/control-plan-campaign-ledger.jsonl`): **empty (`T14_CLEAN=true`)**.
- Zero DB schema changes or migrations required; `ALLOW_MACHINE_COMMANDS=false` default preserved.

### TDD RED Proof (Pre-Implementation)
- `services/scada-gate-control` (`T1`–`T5`): `12 failed | 1 passed (13)` files, `16 failed | 71 passed (87)` tests (including `Mutex` reentrancy deadlock timeout and missing `gates-config.ts` / `gate-registry.ts` / `SharedModbusEndpoint` / `projectMultiGateReadback`).
- `infra/pm2` (`T6`): `2 failed, 2 total` suites (`2 failed, 13 passed, 15 total`).
- `ops/control-plan-read-local/tests/test_stage_suite.py` (`T7`): `2 failed, 557 deselected`.

### Verification Gates (Post-R1 Candidate Tree)
- **3/3 consecutive stability runs:**
  - `services/scada-gate-control` (`typecheck && lint && format:check && test && build`): `47 passed | 2 skipped (49)` files, `552 passed | 8 skipped (560)` tests (`811ms`, `781ms`, `770ms`); `tsc --noEmit`, `eslint` (`0` errors/`0` warnings), `prettier --check`, `tsc` build all PASS. (The 2 skipped files / 8 tests are the live-Postgres `pg-repository.spec.ts` integration tests.)
  - `infra/pm2` (`lint && verify`): `10/10` suites, `99/99` tests (`2.326s`, `1.691s`, `1.454s`).
  - `ops/control-plan-read-local` (`test_stage_suite.py`, `test_local_artifacts.py`): `612 passed` (`2.34s`, `1.50s`, `1.48s`).
- **Root `tests/planning/ tests/dev/`:** `125 passed in 7.91s`.
- **Root `tests/security/` (inherited `SIGHUP=SIG_DFL`):** `1461 passed in 376.07s`.

### QCHECK Provenance (`g2-agy-qcheck`)
- **R1 Discovery:**
  - Tier 1 (`research`, `inherit`, `cb652b7d-2729-45f3-b8d8-6edc489a6920`): `0 CRITICAL / 0 HIGH / 3 MEDIUM / 9 LOW` (`M1` throttled rate-limit pruning + single filter; `M2` `parseModbus` host delimiter/credential/control-char hygiene; `M3` integration tests for `/internal/v1/gate-readback`, multi-gate `/horn`, and 2 shared-endpoint `GateController`s; `L1`–`L9`).
  - Tier 2 (`research`, `Gemini Carbon (High)`, `5146227d-c78e-41e2-8612-50355963d749`; shared Gemini family vs Neon primary): `FIX BEFORE COMMIT` — `0 CRITICAL / 3 HIGH / 2 MEDIUM / 1 LOW` (`#1` `HIGH` strict `assertAllowedKeys` on all 5 objects in `gates-config.ts`; `#2` `HIGH` two-phase `runGracefulShutdown` draining HTTP + Modbus transports before closing Redis/PG pool; `#3` `HIGH` `validateGateId` rejecting internal whitespace + `parseCanonicalGateId` hygiene; `#4` `MEDIUM` per-frame child sub-queue in `Mutex` + depth-3/CoW tests; `#5` `MEDIUM` HTTP supertest on multi-gate `/internal/v1/gate-readback`; `#6` `LOW` PM2 trimmed `SCADA_GATES_CONFIG_PATH` + runbook wording).
  - All accepted R1 findings fixed in one batch, followed by 3/3 stability gates and post-R1 `tests/security/`.
- **R2 Confirm (scoped strictly to R1 fix diff):**
  - Tier 1 (`research`, `inherit`, `09bb710c-a06e-4641-82e4-b1c0d4c4c457`): **`LAND`** (`0 CRITICAL / 0 HIGH / 0 MEDIUM`; all 12 R1 Tier 1 findings confirmed closed; 5 non-blocking `LOW` notes below).
  - Tier 2 (`research`, `Gemini Carbon (High)`, `8ee31537-7004-4079-8cb7-a3c5d5f5f02b`; shared Gemini family): **`LAND`** (`0 CRITICAL / 0 HIGH`; all 6 R1 Tier 2 findings confirmed closed; 1 non-blocking `MEDIUM` intra-Phase-1 shutdown note below).

### Deferred Follow-Up Items (Post-R2, Non-Blocking)
- **`R2-T2-M1` [MEDIUM, follow-up owner: `scada-gate-control` maintainer / post-`W1-S3b` polish]:** `services/scada-gate-control/src/shutdown.ts:28` runs `closeServer()` and `closeTransports()` concurrently in Phase 1; sequencing `closeServer()` before `closeTransports()` within the shared `drainTimeoutMs` budget avoids an already-accepted HTTP command in pre-actuation middleware/reservation hitting `'Modbus transport closed'` (fails closed today with zero unrecorded actuation).
- **`R2-T1-LOW-1..5` [LOW, optional polish]:** `rate-limit.ts:44-46` skip redundant filter on prune ticks; `gates-config.ts:126,131` check `hasControlChar(raw.host)` before `.trim()`; `modbus-serial-transport.spec.ts:420-423` assert `firstU1 >= 0` & `u2:` presence; `modbus-serial-transport.ts:187,194` direct test for `distinctCoils === false`; `gates-config.spec.ts:201-212` direct `loadConfig` trim test.

### Known Deferrals / Honesty Boundary
- Live PostgreSQL DDL/locking tests (`pg-repository.spec.ts`, 2 files / 8 tests skipped without disposable PG URL), live Tailscale PLC hardware (`172.16.1.103:502`), and live PM2 host execution were not executed locally. Exact-SHA `LOCAL-RC-1` acceptance remains strictly bound to `deb416af`.

### Worktree Custody & Delivery Status
- Primary checkout `/Users/subhajlimanond/dev/munbon2-backend` at `dab16304` left 100% untouched.
- Local commit created inside `/private/tmp/munbon2-backend-w1-s3a` on `feat/w1-s3a-scada-multigate-backend`. **NOT pushed / NO PR / NO merge** pending explicit owner approval.

---

## Slice `W1-S3a` Polish (`fix/w1-s3a-shutdown-drain-polish`)

**Date:** 2026-12-21
**Branch:** `fix/w1-s3a-shutdown-drain-polish`
**Baseline (`origin/main`):** `369cee830bf2a273db987d3b9a93bec24c056e54` (PR `#247` merged)
**Worktree:** `/private/tmp/munbon2-backend-w1-s3a-polish` (primary checkout `/Users/subhajlimanond/dev/munbon2-backend` at `dab16304` left 100% untouched; `.codex/coding-log.current` unchanged)

### Scope — 6 Closed Deferred Items (`+271 / -29` across 7 code/test files)
1. **`R2-T2-M1` [MEDIUM] (`src/shutdown.ts`, `src/shutdown.spec.ts`):** Sequenced Phase 1 so `deps.closeServer()` drains before `deps.closeTransports()` is invoked within a single shared `drainTimeoutMs` deadline (clamped `0..2_147_483_647` with `Number.isFinite` fallback to `10_000 ms`, `this`-preserving `settleInvoke` across Phase 1 & Phase 2 preventing unhandled rejections and sync-throw skips, and all timers `.unref?.()`-ed and cleared in `finally`). Even when `closeServer()` exhausts the budget (`remainingMs === 0`), `closeTransports()` is still invoked synchronously before Phase 2 starts (explicit single-deadline trade-off documented in header JSDoc).
2. **`R2-T1-LOW-1` (`src/api/rate-limit.ts`, `src/api/rate-limit.spec.ts`):** `pruneExpired(current, cutoff)` returns `boolean`; `check(key)` reuses `existing` directly when `didPrune === true`. Added regression test covering both prune-tick reuse (`now = 1_001`) and throttled-tick expiry (`now = 1_600`, `didPrune === false`).
3. **`R2-T1-LOW-2` (`src/domain/gates-config.ts`, `src/domain/gates-config.spec.ts`):** Moved `hasControlChar(raw.host)` before trimming, expanded `hasControlChar` to cover C1 controls (`0x7f..0x9f`), and trimmed ASCII spaces only (`replace(/^ +| +$/g, '')`) so leading/trailing `\n`, `\r`, `\t`, `\u0085`, `\u2028`, and `\u00a0` are rejected while `' PLC-A.LOCAL '` still normalizes.
4. **`R2-T1-LOW-3` (`src/transport/modbus-serial-transport.spec.ts`):** Added non-vacuous assertions `firstU1 >= 0`, `lastU1 > firstU1`, and `ops.some((entry) => entry.startsWith('u2:'))` to the shared-endpoint 2-controller serialization test.
5. **`R2-T1-LOW-4` (`src/transport/modbus-serial-transport.spec.ts`):** Added direct `distinctCoils === false` test (`{ gateLevel: 104, horn: 15, doorSw: 15, opGate: 108, gateCf: 17 }`) asserting 3 single-coil reads (`[15, 1]`, `[15, 1]`, `[17, 1]`) and decoded values.
6. **`R2-T1-LOW-5` (`src/domain/gates-config.spec.ts`):** Added direct `loadConfig` trim test passing `` `  ${cfgPath}  ` `` into `SCADA_GATES_CONFIG_PATH`.

### TDD RED Proof (Pre-Implementation)
- `src/shutdown.spec.ts`, `src/domain/gates-config.spec.ts`, `src/transport/modbus-serial-transport.spec.ts`, `src/api/rate-limit.spec.ts`: `Test Files 2 failed | 2 passed (4)`, `Tests 2 failed | 54 passed (56)` (concurrent `closeTransports:start` before `closeServer:end`, and control-whitespace `modbus.host` not throwing `ConfigError`).

### Verification Gates (Post-R1 Candidate Tree)
- **3/3 consecutive stability runs (`services/scada-gate-control`):** `npm run typecheck && npm run lint && npm run format:check && npm test && npm run build` — `47 passed | 2 skipped (49)` files, `558 passed | 8 skipped (566)` tests (`785ms`, `740ms`, `757ms`; 2 skipped files / 8 tests are live-Postgres `pg-repository.spec.ts`).
- **Protected-boundary diff vs `origin/main`** (`services/scada-gate-control/package-lock.json`, `services/scada-gate-control-web/`, `infra/pm2/`, `ops/`, `shared/nodejs/`): **empty**.

### QCHECK Provenance (`g2-agy-qcheck`)
- **R1 Discovery:**
  - Tier 1 (`research`, `inherit`, `afa02020-0401-40e8-a697-15a20bbeb39a`): `FIX BEFORE COMMIT` — `0 CRITICAL / 0 HIGH / 2 MEDIUM / 3 LOW` (`MEDIUM-1` single-deadline starvation trade-off documented; `MEDIUM-2` missing `remainingMs`/error-isolation/`budgetMs <= 0` tests; `LOW-1` `NaN`/`Infinity` timeout guard; `LOW-2` C1 control chars & Unicode whitespace trim; `LOW-3` informational).
  - Tier 2 (`research`, `Gemini Carbon (High)`, `fe8bcbfb-b9b1-4893-abc2-e9e472663d02`; shared Gemini family vs Neon primary): **`LAND`** — `0 CRITICAL / 0 HIGH / 0 MEDIUM / 3 LOW` (`LOW-1` `didPrune === false` expiry test; `LOW-2` non-finite timeout, `this`-binding, Phase 2 sync-throw isolation; `LOW-3` C1 control chars & ASCII-only trim).
  - Batch-fixed all accepted items in one pass and re-ran 3/3 stability gates.
- **R2 Confirm (scoped strictly to R1 fix diff):**
  - Tier 1 (`research`, `inherit`, `21b57076-236c-46c1-b0c6-eaabcd3abf6a`): **`LAND`** — `0 CRITICAL / 0 HIGH / 0 MEDIUM` (3 files / 43 targeted tests re-verified green; all 5 R1 items PASS).
  - Tier 2 (`research`, `Gemini Carbon (High)`, `c438ac76-c4c6-4217-9d33-1a20b9e826be`; shared Gemini family): **`LAND`** — No findings (`0 CRITICAL / 0 HIGH / 0 MEDIUM / 0 LOW`).

### Worktree Custody & Delivery Status
- Primary checkout `/Users/subhajlimanond/dev/munbon2-backend` at `dab16304` left 100% untouched.
- Local commit created inside `/private/tmp/munbon2-backend-w1-s3a-polish` on `fix/w1-s3a-shutdown-drain-polish`. **NOT pushed / NO PR / NO merge** pending explicit owner approval.
