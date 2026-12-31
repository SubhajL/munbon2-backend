# Coding Log — Phase 3C-0b (`scada-gate-control-web` UI Follow-Ups)

**Date:** 2026-12-31
**Branch:** `feat/p3c-0b-scada-web-ui-followups`
**Baseline (`origin/main`):** `58ab9b9beccba7452d036eb16e932ba3a2b904ef` (PR `#274`)
**Worktree:** `/private/tmp/munbon2-backend-p3c-0b` (dirty primary checkout `/Users/subhajlimanond/dev/munbon2-backend` left 100% untouched; `.codex/coding-log.current` left untouched)
**Exclusive File Sandbox:** `services/scada-gate-control-web/src/**` and this dedicated Coding Log only. Zero edits to `package-lock.json`, `services/scada-gate-control/`, `docs/development/DEVELOPMENT_COMPLETION_REGISTER.md`, `tests/planning/`, `.github/workflows/`, `infra/pm2/`, or `ops/`.

---

## Discovery & Planning Provenance (`g2-agy-planning`)

- **Discovery coverage:** `RepoPromptCE` MCP was not attached in this Antigravity CLI session; per `repoprompt-discovery-gemini.md` §6, fell back immediately to `read_file`, exact-identifier `rg`, and local `git log` verification (`58ab9b9b`). Inspected Next.js 16 route-handler docs (`services/scada-gate-control-web/node_modules/next/dist/docs/01-app/01-getting-started/15-route-handlers.md`), all affected web source/test files, and read-only backend contracts (`services/scada-gate-control/src/{domain/gates-config.ts,api/{server,routes,internal-routes,middleware,auth}.ts,services/command-service.ts}`, `services/bff-water-planning/src/schemas/control_plan.py`).
- **Primary Planner (Draft A & Synthesis):** Active Antigravity Gemini session (`Gemini Neon (High)`).
- **Independent Second Planner (Draft B):** Fresh read-only cross-family OpenAI `gpt-6.3-astra` at `high` via `codex exec --ignore-user-config --ignore-rules --ephemeral --no-subagents --no-read-memories --web-search disabled -s read-only` (ChatGPT subscription auth; exit `0`, 0 errors, 98 JSONL events, prompt SHA-256 `1facf5d7c200267890dbd50a169d14284b8d51de1dd3c3a77dbdbf7ba511c6b1`).
- **Draft B Findings & Synthesis:** Returned 2 `CRITICAL`, 8 `HIGH`, and 4 `MEDIUM` findings — all 14 accepted into the synthesized DREP (per-gate Web Locks + live-owner lock recovery, tightened contradictory-401 classifier in `api.ts`, strict BFF projection & capability envelope validation, aligned same-origin `execution-state` preserving independent authority polling, raw UUID/decimal param validation, real-`usePolling` detail page tests).
- **Explicit Owner Joint-Contract Sign-Off (Prior to Implementation):**
  - **Item (2) Unpaired UTF-16 surrogates — Approved Option 2A (Web-only):** Enforce narrower UTF-8 URL-encodability boundary across web validators, routes, clients, and UI links; leave `services/scada-gate-control/src/domain/gates-config.ts` untouched and record backend JSON-config surrogate parity as a future backend follow-up.
  - **Item (3) Switch-state concealment — Approved Option 3A (Web-only):** Verify cryptographic caller identity & `operator`/`admin` role via SCADA's existing read-only `GET /internal/v1/device-capabilities` endpoint (`requireAuth` + `requireRole('operator')`) before evaluating `SCADA_WEB_ALLOW_OPERATOR_COMMANDS` or body/media-type checks; accept proxy-level `403` for web-proxied `viewer` attempts without backend `CommandService` audit rows when commands are enabled, while keeping full backend auth & audit for all verified operator/admin POSTs.

---

## Implemented Scope (`3C-0b` — 36 Files Under `services/scada-gate-control-web/src/**`)

1. **Control-plan detail polling & fan-out hardening:**
   - Added server-only `src/lib/control-plans-proxy.ts` and GET-only Next.js 16 Route Handlers `src/app/api/control-plans/[planId]/versions/[version]/snapshot/route.ts` and `.../execution-state/route.ts` (collapsing 4 direct browser BFF fetches/tick to 1 same-origin snapshot GET, aligning `execution-state` to the same host-only BFF origin resolver while keeping `authorityPoll` independent so Hold/Revoke survive informational failures).
   - Validated consumed BFF projection fields/nested entries (integer levels, UUID `intent_id`, exact 8-code `_REJECTION_REASON` vocabulary, timezone-aware ISO datetimes, `observations.length <= 1000`, tolerating extra BFF lineage fields), deterministic error precedence (`401 > 403 > 404 > 502 > 503`, aborting siblings immediately only on `401`), per-upstream and aggregate `262,144`-byte UTF-8 caps, `no-store` + `nosniff`, and lowercase UUID canonicalization across `ControlPlanDetailPage`, `control-plans-proxy.ts`, and `control-authority-proxy.ts`.
   - Hardened `src/hooks/usePolling.ts` (immutable `useMemo` generation token, effect-local request counters, `MAX_IN_FLIGHT = 2` backpressure without evicting live slow requests, `AbortSignal` propagation across all polling GET clients and composite `Promise.all` failure cleanup).
2. **Unpaired UTF-16 surrogate rejection (Option 2A):**
   - Added `hasUnpairedSurrogate` in `src/lib/gates.ts` and wired it into `validateGateId`, `src/lib/scada-proxy.ts`, `src/lib/api.ts`, `src/app/api/read-only/gates/[id]/status/route.ts`, `src/lib/read-only-gate-status.ts`, `src/components/SystemPanel.tsx`, and `src/app/page.tsx` while preserving `"gate 7/ฝาย"` on read-only paths and `"gate 2"` on `SystemPanel`.
3. **Identity-based switch-state concealment (Option 3A):**
   - Hardened `src/lib/scada-proxy.ts` `proxyCommand` with `verifyOperatorIdentity` (`GET /internal/v1/device-capabilities`, strict `schema_version === 1` / `capability_release_id` / 64-hex `capability_hash` / plain-object `capabilities` envelope) before `isOperatorCommandsEnabled()` and body/media-type checks; identical `401`/`403` responses across `SCADA_WEB_ALLOW_OPERATOR_COMMANDS=false` and `"true"` with zero upstream POSTs on disabled/denied paths; normalized upstream POST 503 forgery of proxy-only sentinels (`Operator commands are disabled`, `Operator verification unavailable`) to generic `SCADA service is unavailable`.
   - **Deployment prerequisite:** Revoked-identity rejection requires `services/scada-gate-control` to run with its Redis revocation store configured (otherwise backend readiness reports `revocation_store: "not_configured"`).
4. **Cross-tab & reload gate command uncertainty persistence + contradictory-401 hardening:**
   - Tightened `src/lib/api.ts` `readCommandOutcome` to exact producer-compatible key sets (`ACCEPTED_KEYS`, `REJECTED_KEYS`, `ERROR_OUTCOME_KEYS`, `ERROR_ONLY_KEYS`, `BAD_REQUEST_KEYS`), preserving optional plain-object `snapshot` and `400` `details`, blocking refresh/replay on contradictory 401 envelopes (`{ error, pending: true }`, `{ status: "rejected", reason: "not_authenticated", pending: true }`, etc.).
   - Upgraded `src/lib/gate-command-interlock.ts` and `src/app/gates/[id]/page.tsx` to a testable factory + browser singleton with per-gate Web Locks transaction serialization (`txLock`), dual per-gate + per-attempt live owner Web Locks (surviving storage wipes and live commands past 30s, recovering immediately on crashed-owner lock release), fail-closed behavior when Web Locks or `localStorage` are unavailable/reject/corrupt, `pagehide` immediate uncertainty promotion (removed tentative `beforeunload` release), `canProceed` revalidation inside `txLock` + `cancelGateCommand` before dispatch, watermark rebinding on every entry into `uncertain` (including remote `pending -> uncertain`), minimal non-sensitive persisted metadata (zero diagnostics or credentials in `localStorage`), and command-capable role enforcement on acknowledgement.

---

## TDD RED Proof & Verification Gates

- **Pre-implementation RED Proof (16 affected test files):** `15 failed | 1 passed (16)` files, `61 failed | 152 passed (213)` tests — failing strictly for the expected unimplemented behaviors (501 route stubs, 503 instead of 400 on unpaired surrogates, missing capability preflight GET, contradictory-401 replay, missing cross-tab interlock factory/persistence, missing `usePolling` `AbortSignal`/backpressure).
- **Post-R1 Stability Runs (3/3 consecutive):** `cd services/scada-gate-control-web && npm run typecheck && npm run lint && npm test && npm run build` — **48/48 test files, 398/398 tests**, 0 TypeScript errors, 0 ESLint errors/warnings, Next.js 16.2.9 Turbopack production build green with both new dynamic App Router routes registered.
- **Browser static bundle scan (`.next/static`):** `BUNDLE_CLEAN` (zero server env vars, upstream URLs, or Modbus client symbols).
- **Regression sanity (`pytest`):** `tests/planning/test_repo_hygiene_manifest.py` + `ops/control-plan-read-local/tests/test_local_artifacts.py` — **67 passed**.
- **Working-tree secret-scanner preflight (vs base `58ab9b9b` policy, empty baseline):** `0` blocked findings across all 36 candidate files (down from `29` inherited blocked findings in base tree; zero policy/baseline edits).

---

## QCHECK Provenance (`g2-agy-qcheck` — Bounded 2-Round Convergence)

### R1 Discovery
- **Tier 1 (Empirical — `g2-agy-check`):** Fresh read-only Gemini `research` subagent (`inherit`, conversation `f0a23fb4-9686-4680-9bcd-ea0d61932feb`) — **`FIX BEFORE COMMIT`** (`0 CRITICAL / 2 HIGH / 2 MEDIUM / 1 LOW`): `[H-1]` 4 new secret-scanner matches, `[H-2]` failed storage write/delete in `settleGateCommand` reverting own-tab pending, `[M-1]` unguarded `locks.request` rejection, `[M-2]` `sitesPoll` missing `AbortSignal`, `[L-1]` minor cleanup.
- **Tier 2 (Semantic — Cross-Family):** Fresh read-only OpenAI `gpt-6.3-astra` (`high`) via `codex exec` (ChatGPT auth; exit `0`, 0 errors, 134 JSONL events, prompt SHA-256 `36fce8e423e8d653abc0462495e3e9d27e47d25bac778e067647c18a41e1d3a2`) — **`FIX BEFORE COMMIT`** (`0 CRITICAL / 6 HIGH / 6 MEDIUM / 2 LOW`): `H1` fail-closed missing Web Locks, `H2` `beforeunload` premature owner release, `H3` async acquisition/ack evidence revalidation, `H4` storage wipe bypassing live owner lock, `H5` backend revocation-store deployment prerequisite under Option 3A, `H6` secret-scanner matches (including inherited lines in modified postimages), `M1` staggered snapshot error precedence, `M2` strict nested BFF validation, `M3` aggregate 262,144-byte cap, `M4` failed settlement recovery + readiness notifications, `M5` full `AbortSignal` propagation & composite sibling abort, `M6` uppercase UUID normalization, `L1`–`L2` hygiene/test strength.
- **R1 Batch Fix:** Resolved all verified R1 Tier 1 and Tier 2 findings in one pass (reducing candidate blocked secret-scan findings to `0` across all 36 files and passing 3/3 web stability runs + pytest sanity).

### R2 Scoped Confirmation
- **Tier 1 (Empirical — `g2-agy-check`):** Fresh read-only Gemini `research` subagent (`inherit`, conversation `88807af8-62ab-43a5-9ed4-64619e9f90d2`) — **`LAND`** (`0 CRITICAL / 0 HIGH / 0 MEDIUM / 2 LOW`; all 12 R1 finding groups verified `CLOSED`, 0 blocked secret-scan findings across all 36 files).
- **Tier 2 (Semantic — Automatic Fallback):** Primary `codex exec` (`gpt-6.3-astra`, `high`, prompt SHA-256 `c772f07e480fedc7cbbc00c36bc060833908192360c2448437904974a4690d97`) failed at `2026-12-31T14:53:22Z` (`EXIT=1`, `turn.failed`: `"You’ve hit your usage limit... try again at Jan 1st, 2027 2:11 AM"`, zero remaining child processes). Per `secondary-routing-gemini.md`, automatically dispatched one fresh read-only `research` subagent pinned to **`Gemini Carbon (High)`** (conversation `4cf8698a-4c50-4cd9-bc43-283456f6048d`; **same-family fallback relative to Gemini primary — reduced cross-family assurance for R2 confirmation; Draft B and R1 Tier 2 were true cross-family on `gpt-6.3-astra`/`high`**) — **`LAND`** (`0 CRITICAL / 0 HIGH / 1 MEDIUM / 2 LOW`; all 13 R1 findings verified `CLOSED`).

### Deferred Post-R2 Non-Blocking Follow-Ups
- **`R2-T2-M1` [MEDIUM, owner: `scada-gate-control-web` maintainer]:** In `src/lib/gate-command-interlock.ts:740-755`, `cancelGateCommand` falls through to `applySnapshot(gateId, null)` if `readStorage` is `blocked`/`corrupt`/non-matching (no physical actuation bypass because `beginGateCommand` re-reconciles inside `txLock`, only transient UI store staleness before next reconcile). Fix: delegate to `await reconcileGateLocked(gateId, locks); return false;`.
- **`R2-L1..L3` [LOW, owner: `scada-gate-control-web` maintainer]:** (1) Check `prevReady !== isReady(gateId)` on non-null `handleStorageEvent` (`gate-command-interlock.ts:528-532`); (2) re-check `disposed || pageHidden || (canProceed && !canProceed())` after `acquireOwnerLocks` (`gate-command-interlock.ts:697-716`); (3) case-insensitive `grant_id` comparison in pre-existing `renew` branch (`control-authority-proxy.ts:595`).
- **Backend Parity Follow-Up (Option 2A, owner: `scada-gate-control` maintainer):** Add matching unpaired UTF-16 surrogate rejection to `services/scada-gate-control/src/domain/gates-config.ts` in a future backend hygiene pass if JSON-file parity is desired.

---

## Worktree Custody & Delivery Status

- Worktree `/private/tmp/munbon2-backend-p3c-0b` on `feat/p3c-0b-scada-web-ui-followups` retained for owner review and authorized delivery (dirty primary checkout `/Users/subhajlimanond/dev/munbon2-backend` untouched; `.codex/coding-log.current` untouched).
- **Stopped after verified local commit + `g2-agy-qcheck` `LAND` + all 4 base-pinned security gates. NOT pushed, NO PR opened, NO merge** pending explicit owner authorization (serialized merge order after `P08-draft` if applicable).
