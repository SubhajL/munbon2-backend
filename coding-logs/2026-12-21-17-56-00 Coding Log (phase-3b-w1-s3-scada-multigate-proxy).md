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


---

## Slice `W1-S3b` — Codex continuation (2026-12-22, R2 review blocked)

- Worktree: `/private/tmp/munbon2-backend-w1-s3b`; branch `feat/w1-s3b-scada-web-proxy-multigate`; base `570ed30bf1a2a6516af43fafb3c56a1de9197f4e` (merged PR #248 after #247). `git ls-remote origin refs/heads/main` confirmed this base during the continuation. The dirty primary checkout remained at `dab16304768fa9fd1e9ff8fea461886b6ea1488f`.
- Scope: existing owner-approved F20–F28/T8–T14, with the recovered Antigravity Gemini-family production implementation and original RED evidence. No plan or pointer switch. All new production remediation in this continuation used `terra_implementer` / `gpt-6.1-terra` / `max` only; acceptance tests, contract, dispositions and gates owned by the primary.
- Frozen inherited candidate fingerprint `83cb34bcf98f23a50b1af877759b2e46b139f67e51680acf7cbd831d8a3eadb1` (32 changed files). R1 independent replay: web typecheck/lint/272 tests/build 3/3; ops 612 pytest + 5 Node inventory tests 3/3; root planning/dev 125/125; root security 1461/1461. Four built routes registered and browser static artifact scan clean.

### QCHECK R1 discovery and disposition

- Tier 1 fresh read-only Pi-Bolt `openai-codex/gpt-6.1-terra`, requested `max`, clean process completion, complete source review (3 HIGH, 6 MEDIUM). Direct Claude Code subscription Opus 5.5/xhigh attempt failed with an expired non-renewable subscription login; no authentication changes. Standing fallback Tier 2 `openai-codex/gpt-6.2-astra/high` returned a complete source review (3 HIGH, 4 MEDIUM, 1 LOW; product coverage labelled PARTIAL due findings). JSONL confirmed model, high thinking, normal stop and zero tool errors. Cross-family relative to the inherited Gemini production; later Terra fixes require the same-family standing Tier 2 assurance substitution.
- Fixed HIGH items: register confirmation unavailable until a matching status is received; configured register evidence invalidates open confirmation on change; encoded non-ASCII gate IDs decoded once and validated; own-property coordinate resolution consistently used for markers/popups/dock; generic post-command uncertainty enters a fresh matching status + operator acknowledgement interlock in the mounted gate view.
- Fixed MEDIUM items: generation-based polling reset including ABA/disable-reenable; retained site links remain selectable during poll failures; five-second incoming body-read limit and cancellation; typed command-result validation; stronger T8/T9/T10 regression oracles, including valid oversized JSON, exact timeout signal, literal numeric overflow, first-render and import/constructor syntax coverage. Fixed LOW normalized non-origin host spellings.
- The syntactic Bearer check precedes the switch as explicitly specified; backend JWT/permission verification remains authoritative. Narrowed misleading fingerprint documentation. Identity-based switch concealment is a separately scoped owner/backend-web security follow-up. Unpaired surrogate encodability remains a joint backend/web gate-ID contract follow-up to preserve the explicit parity contract.
- Primary integration review found a same-generation completion-order regression affecting current register evidence; fixed by sequencing successful/error completions in the polling hook and gate-detail command evidence refs.

### RED/GREEN ownership and independent verification

- Primary locked R1 remediation regression RED: 23 failures / 84 passes (8 files), then scoped Terra GREEN 107/107, typecheck/lint pass. GREEN snapshot SHA-256 `226a933fd6e945e050c97fbab05bbef40f89fe0d01137fda5e135db54e5ab1d4`, receipt SHA-256 `fbae2c29f6a4340ccb469d10e27190d1bef4886be9626fe41493351d525008ce`, ownership validator PASS (8 exact production paths, protected hashes and HEAD unchanged). `src/lib/gates.ts` added to the remediation allowlist for shared pure coordinate and gate-ID behavior.
- Primary locked ordering RED: 2 failures / 14 passes; scoped Terra GREEN 16/16, typecheck/lint pass. Second snapshot SHA-256 `b1d921959bb53b11fcb7b98f6701d6ec7ae1ce326f7abb52299b55d056910034`, receipt SHA-256 `987434f2bf1e9751f1c669ce7451acf520fb25e4fca09d2b7d09f487b6023777`, ownership validator PASS (2 exact production paths).
- Remediated source/test/docs content identity before this log entry: `6aaaebde2cca9a0f16f5694c6fd624751ec8afcc8d5edb8291c03b878c6b0d1e` (35 changed files). Primary independently reran all three web typecheck/lint/tests/build stability gates (43 files, 309/309 tests each), all three ops gates (612/612 Python + 5/5 Node each), root planning/dev 125/125, root security 1461/1461. Temporary PM2 dependency symlink removed. Built loopback smoke with inert HTTP responder passed Thai gate ID single encoding, both default-disabled POST routes, auth-first 401, no-store/nosniff, and zero upstream POST. No PLC or field actuation was exercised. Protected read-only/provisioning/PM2/backend/shared/lockfile boundaries unchanged.

### QCHECK R2 confirmation — BLOCKED

- Fresh read-only Tier 2 standing fallback `openai-codex/gpt-6.2-astra/high` (same OpenAI family as Terra; reduced cross-family assurance) returned `COMPLETE` review process and `PARTIAL` product compliance, no CRITICAL, 2 HIGH. Model/effective `high`, normal stop and zero tool errors verified in JSONL.
- **HIGH 1 (confirmed):** Backend `services/scada-gate-control/src/services/command-service.ts:151–161` can return typed `status: "error"` after succeeded + failed writes; route maps this to HTTP 502. The detail handlers currently display the error and release commands without an uncertainty acknowledgement. Existing backend partial-write audit test confirms the producer contract. Required fix: both level and horn typed execution errors enter interlock while preserving the backend error diagnostic.
- **HIGH 2 (confirmed UI behavior):** Keyed detail subtree discards pending/uncertain state during navigation. A → B → A can bypass an unresolved command acknowledgement. Required fix if owner authorizes the expanded safety scope: retain command pending/uncertain state by logical gate across navigation, including late completions after unmount; independent gates stay independent, fresh read and acknowledgement required before reopening the affected gate controls. Preserve keyed modal/message presentation reset.
- Tier 1 R2 fresh `openai-codex/gpt-6.1-terra/max` read-only process returned `stopReason: error`, `Codex error: The usage limit has been reached` despite exit 0; no qualified reviewer result. Required Tier 1 confirmation remains unavailable.
- Under the `g2-qcheck` two-round limit, the new verified HIGH findings require an explicit owner decision before another scoped remediation/review round. Owner decision requested during the continuation. Local commit is withheld; all four post-commit security gates remain pending. Feature worktree retained for authorized resumption, with exact content and review/gate evidence under `/private/tmp/w1-s3b-codex.qq1UcB/`.

## Review (2026-12-22, local) — `W1-S3b` working tree, formal `g-check` disposition

Reviewed the 35-file remediated candidate against F20–F28/T8–T14, both GREEN receipts, source requirements, route/build wiring, ordered polling, command consent and error handling, and protected boundaries. The independent R2 semantic findings above are source-confirmed. The structured 502 ambiguity and cross-navigation uncertainty prevent a clean delivery verdict; Tier 1 R2 is incomplete. No CRITICAL finding. Replanning the original product scope is unnecessary; the requested owner decision is a bounded SCADA safety remediation and additional independent review round. No commit, push, PR, merge, deployment or activation has occurred.


### Owner-authorized R3 — 2026-12-23

- Owner authorized the two R2 safety fixes and another independent QCHECK round. Primary locked six expected regression failures (10 passing tests). Terra-Max scoped GREEN 16/16, typecheck/lint pass, validated snapshot `54bc2cbf801294527af05530052e166757d542ff3b0c9c99b5ae6e75d94f79f2` and receipt `c8b3ad14b2cf2468050732b88f8a3c4e57e6793bef3e45336a7405c8e6321da5`, exact page and gate-interlock module only.
- R3 candidate `ede98cf562b205e326c20ba2792cc051208726995e42c385fcb0403608005c4b` (37 changed files including lifecycle log). Primary 3/3 web stability runs: 316 tests per run + typecheck/lint/build; 3/3 ops: 612 pytest + 5 Node tests per run; root planning/dev 125/125, root security 1461/1461; T14 zero protected/lockfile diff and loopback built Thai route/default-deny/both command POST guards PASS. Temporary audit dependency symlink removed.
- R3 Tier 1 fresh `openai-codex/gpt-6.2-sol/max`, JSONL stopped normally. Three optional path probes reported nonexistent files; the reviewer inspected the valid adjacent call sites and returned a substantive adverse report, with no clean-review claim. R2 empirical quota failure retained. R3 Tier 2 fresh `openai-codex/gpt-6.2-astra/high`, normal stop and zero tool errors; current Claude auth confirmed loggedIn=false, method none. Both tiers confirmed the two original R2 HIGHs corrected for the owner-approved tab lifetime and reported a further HIGH: an authenticated viewer can acknowledge the gate-wide uncertainty record. Verified at `page.tsx` (acknowledgement lacks command-capable role) and `RequireAuth` (authenticated viewers admitted). Tier 2 MEDIUM: malformed/contradictory 4xx result raises `ApiError` but the page guesses known denial by bare HTTP status; reject this classification. Tier 1 MEDIUM: the backend auth middleware's exact `503 token revocation store is unavailable` is a pre-write denial and should retain its diagnostic and release the lock. These defects are in the same command-safety scope.
- In response to the R4 remediation question, the owner directed current-session implementation, requested the Codex g2 skill update, and supplied replacement AGENTS policy. All new remediation henceforth uses the current session model directly; independent review, RED and repository gates are retained. The prior three Terra receipts remain valid for the earlier authored scope. Further R4 fix scope is limited to operator acknowledgement and known-denial classification, with a fresh scoped review of those changes before commit.


### R4 current-session remediation and verification

- The user changed Codex g2 writer ownership from external Terra to the current Codex session and provided updated AGENTS policy. Codex g2 coding/planning/check/qcheck, discovery aliases, DREP and metadata were updated and validated. The current primary session authored the R4 production changes directly after RED 10 failed/35 passed; scoped GREEN 45/45. Previous Terra-Max receipts apply only to earlier authored changes. Fine-grained primary model ID/effort is not exposed; the actual active Codex session is the author.
- R4 candidate `0e7c053ef749078e5924bddb1833ab7cf76af243d7a901544184efe13d161fb0` (37 files). Primary web 3x 326 tests/typecheck/lint/build, ops 3x 612 Python + 5 Node, root planning/dev 125/125, root security 1461/1461; T14 and loopback built Thai route/default-deny/bundle checks passed.
- R4 Tier 2 `gpt-6.2-astra/high` COMPLETE with scoped PASS, no new findings. R4 Tier 1 fresh `gpt-6.2-sol/max` source review COMPLETE, verified normal stop, actual model/effort and zero tool errors. Both confirmed viewer role acknowledgement, contradictory 409 classification and known revocation-store denial fixed; Tier 1 identified one additional HIGH: `api.ts:119–143` POST auth retry happens on bare 401 before response classification, so a contradictory execution-error 401 can be retried and the initial unknown effect hidden. The actual producer contract does not emit this combination, but the proxy can forward valid JSON/status and the safety invariant requires classified pre-execution denial before any automatic POST retry.
- **Explicit scoped additional confirmation decision:** the primary proceeds with a single R5 corrective pass under the user's current-session g2 policy and authorized completion scope, because this concrete command retry boundary concerns potential duplicate physical actuation. Confine production changes to `src/lib/api.ts` and new primary-owned regression tests, preserve valid single auth-401 retry and all previous gates, and perform a fresh narrowly scoped independent confirmation before local commit. No broader operational/activation changes.

### W1-S3b R5 command retry remediation

- The current Codex session authored the scoped fix in `services/scada-gate-control-web/src/lib/api.ts` and updated its API and detail-page tests and README. The session's finer model ID and effort are unavailable. Earlier Gemini and Terra contributions remain as recorded. Current-session ownership requires no further production writer or receipt.
- Both commands parse the first response before any retry. One refresh and resend is possible only for a recognized pre-write authentication denial. A contradictory or malformed 401 remains uncertain and locks both controls pending a fresh connected status read and command-capable acknowledgement. Both attempts use the same outcome parser and the GET refresh path remains separate.
- Primary regression run showed five expected failures and 48 passes before the fix, then 53/53 passed. The R5 manifest fingerprint was `5ca9531be1b68035a678c312e2c21a28c078aa21c69a8b33efcff8c0b79becef` before this final log append. All 37 paths and contents matched on resumption, including untracked files. The base was `570ed30bf1a2a6516af43fafb3c56a1de9197f4e`.
- Three consecutive web runs passed typecheck, lint, 334 tests and build. Three consecutive ops runs passed 612 Python and 5 Node tests each. Root planning/dev passed 125/125 and security passed 1461/1461. The temporary PM2 dependency link is absent. T14 passed with no changes to protected paths, lockfiles or the log pointer.
- The built four-route proxy passed the loopback check again on resumption. Thai gate IDs were encoded once, authenticated GETs reached the inert backend, both POSTs returned 503 while disabled, and missing authorization returned 401 first. Headers were no-store and nosniff. The upstream received zero POSTs. Compiled browser JavaScript contained no checked backend URL, server flag or Modbus markers. No field command or live deployment was exercised.

### QCHECK R5 scoped confirmation

- Two fresh read-only Pi-Bolt contexts reviewed the exact R4 to R5 diff, regression assertions, guard and outcome producers, and the level and horn callers. The packet SHA-256 was `a67ef0b7aa469c4128d893328347a9cc5f2d336675a79923f7a0da752eca4f67`. Both processes exited zero with the requested effective model and effort, normal terminal assistant stop and non-aborted settled state. Neither reviewer ran the primary gates. Reports and execution evidence are retained locally under `/private/tmp/w1-s3b-codex.qq1UcB/r5/`.
- Tier 1 `openai-codex/gpt-6.2-sol/max` completed the scoped source review and passed with no findings. One optional policy lookup found no `services/AGENTS.md`. The applicable root and service instructions were available and the primary confirmed the optional file is absent. All required source and review angles were covered.
- Tier 2 was mandatory for production, command safety and authentication. Isolated Claude Code subscription preflight returned loggedIn=false and authMethod=none. The standing Astra substitution ran once using existing OpenAI subscription authentication. Tier 2 `openai-codex/gpt-6.2-astra/high` completed with no tool errors or findings. It shares the OpenAI family with the later authors, limiting cross-family assurance.
- Both reviewers verified the seven rejection mappings against the backend and confirmed the R4 HIGH closed. The earlier reviews cover unchanged scope. The original R2 findings and R3 acknowledgement and denial findings are resolved as recorded in the subsequent rounds.

## Review (2026-12-24 07:24:35 +0700) - W1-S3b final working tree

### Reviewed
- Repo `/private/tmp/munbon2-backend-w1-s3b` on `feat/w1-s3b-scada-web-proxy-multigate` at the above base. Scope includes F20–F28, T8–T14 and the recorded command safety fixes. RepoPrompt was unavailable. Direct reads, `rg`, `git status`, `git diff`, manifest hashes and `git diff --check` covered the changed set and callers.
- Commands included `npm run typecheck && npm run lint && npm test && npm run build`, `pytest -q tests/test_stage_suite.py tests/test_local_artifacts.py`, `node --test tests/test_go_read_browser_inventory.js`, `pytest -q tests/planning/ tests/dev/`, `pytest -q tests/security/` with default SIGHUP and the loopback smoke check.

### Findings
- CRITICAL and HIGH — None open. The primary confirms the first command response is classified at `src/lib/api.ts:190–208` before any retry. The paired authentication guard returns before dispatch. The level and horn tests at `src/app/gates/[id]/page.test.tsx:752` prove one POST, no refresh and a locked uncertain state for contradictory 401s.
- MEDIUM and LOW — No new findings. The earlier identity-based switch concealment and unpaired-surrogate follow-ups stay with the backend and web maintainers. Changing either contract requires joint review. The approved proxy checks Bearer syntax and leaves identity and authorization to the backend.

### Open Questions / Assumptions
- The paired producers reserve the statusless 401 error envelope for pre-write denials. The gate interlock persists within the current application tab across client navigation. Hard reload and coordination between tabs are outside this guarantee.

### Recommended Tests / Validation
- The above primary gates and both independent reviews pass. Proceed with the staged scan and local commit, then verify the exact commit with both diff events, the full-tree PR gate and the range scan. Retain the results alongside the local review evidence.

### Rollout Notes
- LOCAL-GO-READ-1 pins `SCADA_WEB_ALLOW_OPERATOR_COMMANDS=false`. The default remains disabled. This disposition covers local source delivery only. Preserve the existing feature worktree for owner review. Push, PR and merge remain subject to explicit owner approval. No deployment or activation is authorized.

### Pre-commit scan and scoped R6 decision

The R5 staged index scanner reported 2678 blocked rows against 2660 at the base. The 18 additions are an executable failing oracle for this delivery gate. The primary inspected the seven affected files and confirmed that the new matches concern symbol identifiers, header parsing variables, authentication fixtures and one credential-shaped negative URL fixture. No change to scanner rules, policy, baseline or required assertions is allowed.

The primary explicitly selects one additional scoped independent confirmation for this security gate change because the renames touch command ownership and Bearer forwarding. Restrict production edits to the detail page, gate-command-interlock and scada-proxy under the web service. Preserve symbol identity, header validation, forwarding, guard order and all response behavior. Adjust only the four affected web test files. Rerun the complete local gates and compare the actual staged findings before commit.

### R6 local verification

- The current Codex session renamed the per-command symbol to `attemptId` and the validated Bearer value to `bearer`. The primary compared the three production files with the R5 staged tree and confirmed identifier substitutions only. Four test files use inert authentication placeholders and a URL constructed with explicit placeholder user information and the same invalid path. The exact header, denial, retry count and uncertainty assertions remain in place.
- Candidate manifest `0d2c8da3767def85baf97cd085aefe9c7d1fa71afd5b92de72c6cfdfc53e333f` covers 37 paths before this closing entry. The staged scanner returned to 2660 baseline blocked rows with six additional allowed sentinel rows and no errors. All 63 blocked rows in affected paths matched the base by file, rule, classification and line content. No scanner, policy, baseline or protected path changed.
- Primary GREEN passed 109/109 focused tests. Each of three web runs passed typecheck, lint, 334 tests and build. Each of three ops runs passed 612 Python and 5 Node tests. Planning/dev passed 125/125 and security passed 1461/1461 with default SIGHUP. Temporary PM2 link removed. Repeated loopback smoke passed with no upstream POST. All 22 browser JavaScript chunks passed the static scan. The complete file inventory, T14 and staged whitespace checks passed.

## Review (2026-12-24 07:34:02 +0700) - W1-S3b R6 final staged changes

### Reviewed
- The same feature worktree and branch as R5, staged change from tree `98b7ec9f62b8a7cfaa8c372bb4cfe60ecd6567a0` to `c5b1184ff1efbb54da23c5167b411512fd0055a4` before this log entry. Inspected `git diff --cached`, staged hashes, command and proxy consumers, and reran the R5 validation commands above plus the base-pinned index scan.
- Fresh read-only Tier 1 `openai-codex/gpt-6.2-sol/max` and mandatory Tier 2 `openai-codex/gpt-6.2-astra/high` each completed with no findings on the seven-file change and its direct callers. Isolated Claude subscription status again showed loggedIn=false and authMethod=none. The standing single Astra fallback used existing OpenAI subscription authentication, with the same family limitation as R5. Both reviewers used packet `ad737a88fe8f3f9dfd58c086d50ee67a35e04a5b6114cc5e70bdfd11541148ce`. Confirmed effective models and efforts, normal stops, non-aborted settled states, zero tool errors and successful exits. The reviewers performed static inspection. The primary completed the security replay independently.

### Findings
- No findings. No verified CRITICAL or HIGH remains open. The primary confirms attempt matching at `src/lib/gate-command-interlock.ts:47–89` and unchanged Bearer checks and forwarding at `src/lib/scada-proxy.ts:34–49,200–308`. Both exact header and retry assertions remain effective.

### Open Questions / Assumptions
- The R5 scope and limits remain in force. All earlier nonblocking follow-ups retain their owners.

### Recommended Tests / Validation
- QCHECK and primary review pass for local commit. Verify the staged scan again after this entry and run the four security gates on the resulting exact commit. Preserve receipts under `/private/tmp/w1-s3b-codex.qq1UcB/`.

### Rollout Notes
- Operator commands remain disabled by default. Retain the unmerged feature worktree. Stop before push, PR or merge for explicit owner approval.
