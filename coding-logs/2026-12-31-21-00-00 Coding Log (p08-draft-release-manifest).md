# Coding Log — Wave A, Lane 3: `P08-draft` Dark-Release Manifest & Contract Validator

- **Date:** 2026-12-31, Asia/Bangkok
- **Worktree:** `/private/tmp/munbon2-backend-p08-draft` (clean linked feature worktree; dirty primary checkout untouched)
- **Branch:** `docs/p08-draft-release-manifest`
- **Base (`origin/main`):** `58ab9b9beccba7452d036eb16e932ba3a2b904ef` (PR `#274`)
- **Coding Log Pointer Policy:** `.codex/coding-log.current` left untouched (`coding-logs/2026-12-27-08-30-00 Coding Log (phase-3b-w2-canal-monolith).md`) per exclusive 4-file sandbox.
- **Exclusive 4-File Sandbox:**
  1. `docs/development/DARK_RELEASE_MANIFEST_DRAFT.md`
  2. `tools/dev/release_manifest.py`
  3. `tests/planning/test_release_manifest.py`
  4. `coding-logs/2026-12-31-21-00-00 Coding Log (p08-draft-release-manifest).md`
- **Discovery Coverage (`g2-agy-planning` §0):** `RepoPromptCE` MCP not attached in this session (`rp-cli` not installed); fell back to verified local Git (`git log -1` confirmed `58ab9b9beccba7452d036eb16e932ba3a2b904ef`) and direct `read_file` inspection across `CLAUDE.md`, `DEVELOPMENT_COMPLETION_REGISTER.md`, `PLAN_SUPERSESSION_INDEX.md`, `test_completion_register.py`, `test_repo_hygiene_manifest.py`, `CONTROL_PLANE_DARK_DEPLOYMENT.md`, `CONTROL_PLAN_ALL_STAGES_LOCAL_ACCEPTANCE.md`, `LOCAL_DATABASE_GATES.md`, `smartfarm-deployment-preflight.ts`, `build-smartfarm-config.ts`, `preflight-smartfarm-cli.ts`, `sensorDeliveryOutcome.js`, `contracts/*/*/manifest.json`, `ops/control-plan-read-local/run-stage-suite.py`, `services/bff-water-planning/src/db/migration_runner.py`, `services/auth/src/config/index.js`, and active service `CLAUDE.md` files.

---

## Planning Provenance (`g2-agy-planning`)

- **Primary Planner (Draft A & Synthesis):** Gemini (current session).
- **Independent Second Planner (Draft B — true cross-family):** OpenAI `gpt-6.3-astra` (`high`) via isolated read-only `codex exec` (ChatGPT subscription auth; `START_UTC=2026-12-31T14:12:18Z`, `END_UTC=2026-12-31T14:18:35Z`, duration `6m18s`, `EXIT_CODE=0`, `121` JSONL lines, `32,614` bytes, prompt SHA-256 `78b1cc976e086f1da1f3eb505e66401fe8fd16b3c0e6a1f084875adff638f1c2`, coverage `COMPLETE`).
- **Synthesis:** `15/15` Draft B findings accepted (`2 CRITICAL`, `7 HIGH`, `4 MEDIUM`, `2 LOW`), `0` rejected, `0` omitted:
  - `C1` (strict draft-only validator, reject `P08-final`/authority claims), `C2` (single resolved `HEAD^{commit}` tree via batched `git ls-tree`/`git cat-file --batch`, reject symlinks/non-regular entries), `H1` (`LOCAL-RC-1`/`LOCAL-RC-2`/`W2-S1g-SENSOR` provenance), `H2` (all 9 `contracts/*/*/manifest.json`, 130 verified members, `contracts/control-plans/v1` classified explicitly), `H3` (Smart Farm `P02-D` process-specific config & full preflight bindings), `H4` (5 Smart Farm held codes + `execution_in_doubt` + `SEN-ACK` split), `H5` (immutable 10-suite `P06-L` DB policy), `H6` (dependency inputs vs unverified closures/built artifacts), `H7` (closed allowlisted schema + recursive non-echoing sanitization + 4-file secret scan), `M1` (26 domain-specific migrations), `M2` (exact service dark flags), `M3` (`S01` vs open owner gates + backend/frontend protection + live `O-CI`), `M4` (exact 40-char SHA base-pinned security commands), `L1` (pre-commit repo hygiene check), `L2` (minimal public API).

---

## TDD Execution & Local Verification Gates

- **TDD RED (Pre-Implementation Scaffold):**
  - `pytest -q tests/planning/test_release_manifest.py` against stubbed `tools/dev/release_manifest.py`: **`13 failed in 0.23s`** (`NotImplementedError` across all 8 mandatory V2 `P08` tests + 5 supplementary contract/doc/sanitization/CLI/register tests).
- **Pre-QCHECK GREEN (R1 Candidate):**
  - `ruff check --no-cache tools/dev/release_manifest.py tests/planning/test_release_manifest.py`: `All checks passed!`
  - `pytest -q tests/planning/test_release_manifest.py`: **`13 passed` × 3** (`13.56s` / `13.23s` / `12.76s`).
  - Full `pytest -q tests/planning/`: **`154 passed in 25.35s`** (`0` failed, `0` skipped).
- **Post-R1-Batch-Fix GREEN (R2 Candidate):**
  - `ruff check --no-cache tools/dev/release_manifest.py tests/planning/test_release_manifest.py`: `All checks passed!`
  - `pytest -q tests/planning/test_release_manifest.py`: **`14 passed` × 3** (`21.94s` / `21.81s` / `21.67s`, `0` skipped).
  - Full `pytest -q tests/planning/`: **`155 passed in 32.27s`** (`0` failed, `0` skipped).

- **Post-R2-Surgical-Fix GREEN (R3 Candidate):**
  - `ruff check --no-cache tools/dev/release_manifest.py tests/planning/test_release_manifest.py`: `All checks passed!`
  - `pytest -q tests/planning/test_release_manifest.py`: **`14 passed` × 3** (`21.45s` / `24.27s` / `30.70s`, `0` skipped).
  - Full `pytest -q tests/planning/`: **`155 passed in 33.35s`** (`0` failed, `0` skipped).

---

## Independent Pre-Commit Review (`g2-agy-qcheck`)

### R1 Discovery (Parallel Tier 1 + Tier 2)

- **Tier 1 (`g2-agy-check`, fresh read-only Gemini `research` subagent `8f57afde-6977-4117-8452-7420272500d5`):** `COMPLETE`, `1 CRITICAL` (`F1`), `2 HIGH` (`F2`–`F3`), `3 MEDIUM` (`F4`–`F6`), `2 LOW` (`F7`–`F8`), verdict `FIX_REQUIRED`.
- **Tier 2 (fresh read-only cross-family OpenAI `gpt-6.3-astra`, `high`, via `codex exec`, ChatGPT subscription auth):** `START_UTC=2026-12-31T14:30:35Z`, `END_UTC=2026-12-31T14:35:10Z`, duration `4m35s`, `EXIT_CODE=0`, `101` JSONL lines, `19,578` bytes, prompt SHA-256 `0f7483f7af0ecd4fd336bc8b44b1bdabcf4ef7c32fa16b4354e21e99fb89309b`, technical coverage `COMPLETE`, `0 CRITICAL`, `7 HIGH` (`H1`–`H7`), `4 MEDIUM` (`M1`–`M4`), `1 LOW` (`L1`), verdict `FIX_REQUIRED`.
- **Deduplicated R1 Batch Disposition (`100%` of CRITICAL/HIGH/MEDIUM/LOW fixed in one pass):**
  1. **T1 `F1` (`CRITICAL`) + T2 `H2` (`HIGH`) — ACCEPTED & FIXED:** Eliminated reflection of untrusted JSON keys, CLI arguments, and source-derived identifiers (`_SilentArgumentParser`, fixed parent subjects on `UNKNOWN_FIELD` and `_scan_sanitization`, `_SAFE_IDENT_RE` validation, final sanitization pass before generator return, generic RFC URL scheme matching).
  2. **T1 `F2` (`HIGH`) + T1 `F4` (`MEDIUM`) + T2 `H1` (`HIGH`) — ACCEPTED & FIXED:** Enforced recursive `_strict_equal` (`type(a) is type(b)` defeating `bool`/`int` coercion), closed nested schemas across every mapping (`local_runtime`, `security_and_history`, `gates`, `branch_protection`, `services`, `schema_contract_set`, `test_evidence`, `required_db_suites`, `held_outcome_visibility`), restricted `smartfarm_dark_pm2_contract` strictly to `smartfarm-dark-pm2`, and validated `artifact_kind`, `operator_authority_record` presence, and `test_evidence` fields.
  3. **T1 `F3` (`HIGH`) + T2 `H7` (`HIGH`) — ACCEPTED & FIXED:** Guarded `required_reason_codes` / `held_statuses` element types before `set(...)` (eliminating `TypeError`), enforced complete held-outcome strict parity (`additional_reason_codes_preserved`, `held_statuses`, `sensor-data.applicable`, `operator_reconciliation_required`), and enforced strict DB suite parity even when `accepted=False`.
  4. **T1 `F6` (`MEDIUM`) + T2 `H4` (`HIGH`) — ACCEPTED & FIXED:** Recomputed canonical `contract_set_sha256` for all 9 contract families (exact prefixed-line formula for `machine-boundary/v1` and `machine-execution/v1`, canonical JSON records for the other 7), rejected unlisted JSON files in contract dirs, enforced exact bidirectional keys in `smartfarm` outbox `manifest.json`, enforced strict keys/uniqueness/ordering/no-unmanifested-SQL in BFF migrations, and rejected orphan `.down.sql`/stray `.sql` in paired migration dirs.
  5. **T1 `F7` (`LOW`) + T2 `H3` (`HIGH`) + T2 `M4` (`MEDIUM`) — ACCEPTED & FIXED:** Strict `/` segment canonicalization in `_validate_rel_path`, complete union of `_SERVICE_REGISTER_IDS` in `required_ids`, duplicate snapshot check, `repo:` regular-blob verification, and cross-checks on `LOCAL-RC-1` (`EV-RC`), `W2-S2` (`EV-W2-S2`), and open `W2-S1g-SENSOR`.
  6. **T2 `H5` (`HIGH`) — ACCEPTED & FIXED:** Bound all 4 missing `preflight-smartfarm-cli.ts` worker/runtime files + `src/config/index.js` on `smartfarm-dark-pm2`, and modeled process-specific `OUTBOX_CLEANUP_ENABLED` (`False` on `smartfarm-api`; `inherited_default_true_in_config_index` on `smartfarm-workers`).
  7. **T2 `H6` (`HIGH`) + T1 `F8` (`LOW`) — ACCEPTED & FIXED:** Aligned all dark flags to real source/harness consumers (`NEXT_PUBLIC_CONTROL_PLAN_READS`, `NEXT_PUBLIC_CONTROL_PLAN_EVIDENCE_READS`, `NEXT_PUBLIC_WATER_PLANNING_V2`, `NEXT_PUBLIC_WATER_PLANNING_SUBMIT_ENABLED`, `NEXT_PUBLIC_DEV_TOKEN`, `NEXT_PUBLIC_API_BASE_URL`, `SCADA_APPROVED_FIELD_BUNDLE_PATH`, `HYDRAULIC_COMMANDABILITY_APPROVAL_PATH`) and modeled policy-only prohibitions in dedicated `policy_prohibitions`.
  8. **T2 `M1` (`MEDIUM`) — ACCEPTED & FIXED:** Added optional `frontend_sha` and `frontend_package_lock_sha256` parameters/CLI flags with strict 40/64-hex validation while preserving `external_unverified` default and non-transferable `LOCAL-RC-1`.
  9. **T1 `F5` (`MEDIUM`) + T2 `M2` (`MEDIUM`) — ACCEPTED & FIXED:** Bounded raw-byte manifest reading (`O_NOFOLLOW`, regular-file check, `_MAX_BLOB_BYTES` cap on file and stdin), caught `UnicodeDecodeError`/`RecursionError`/`ValueError` (oversized ints) into fixed non-echoing JSON diagnostics, bounded nesting depth (`<= 32`), and enforced exact non-symlink Git toplevel for explicit `--repo`.
  10. **T2 `M3` (`MEDIUM`) + T2 `L1` (`LOW`) + T1 `F8` (`LOW`) — ACCEPTED & FIXED:** Replaced production-constant test oracles with independent test-side literals/inventories, isolated DB negative tests, fixed `C-W4`/`C-OPT` (`unaccepted`) and `F-07-security` (`local-gates-passed` source vs open owner closure) in `DARK_RELEASE_MANIFEST_DRAFT.md`, added exact doc-table parity check, and added scratch-repo symlink/contract/migration/register drift tests.

### R2 Confirm & Recorded Bounded R3 Escalation Decision (`g2-agy-qcheck` Rule #7)

- **Tier 1 R2 (`g2-agy-check`, fresh read-only Gemini `research` subagent `ba6b637d-b228-4eec-8393-51846b6061b3`):** `COMPLETE`, `9/10` fix groups `FIXED`; surfaced 1 residual `HIGH` (`R2-H1`: `_scan_sanitization()` still echoed `_SAFE_IDENT_RE`-matching unknown JSON keys when paired with dirty values) and 1 `LOW` (`R2-L1`: defensive `schema`/`expected_valid` check before indexing `prefixed_lines:` fixtures).
- **Tier 2 R2 Primary Attempt (OpenAI `gpt-6.3-astra`, `high`, via `codex exec`):** Confirmed ChatGPT usage-limit exhaustion at turn end (`START_UTC=2026-12-31T14:44:03Z`, `END_UTC=2026-12-31T14:47:23Z`, duration `3m20s`, `EXIT_CODE=1`, `105` JSONL lines, `OUT_BYTES=0`, prompt SHA-256 `9b160232d407a76b979cc9f50e4ba353b89a2b2ba5ef8028d77d7bbf43d74691`, child terminated cleanly; error `"You've hit your usage limit... try again at Jan 1st, 2027 2:11 AM"`). Partial pre-limit commentary surfaced two additional edge cases (`R2-M1` conflicting `W2-S1g-SENSOR` / altered `EV-RC` ID; `R2-M2` moving a `prefixed_lines:` fixture into `documents`).
- **Explicit Recorded Bounded R3 Decision:** Authorized bounded R3 Confirm for the 4 surgical security/contract closures (`R2-H1`, `R2-M1`, `R2-M2`, `R2-L1`: `+48/-12` lines in `tools/dev/release_manifest.py`, `+70` lines of regression tests in `tests/planning/test_release_manifest.py`). Per `secondary-routing-gemini.md`, Tier 2 R3 routed via automatic fallback to fresh read-only `Gemini Carbon (High)` after confirmed `gpt-6.3-astra` quota exhaustion.

### R3 Confirm (Final — **`LAND`**)

- **Tier 1 R3 (`g2-agy-check`, fresh read-only Gemini `research` subagent `88efdb44-8146-4cb2-baf8-8bf0efb298bc`):** `COMPLETE`, `4/4` R2 closures (`R2-H1`, `R2-M1`, `R2-M2`, `R2-L1`) **CONFIRMED CLOSED**, `7` independent CLI untrusted-key reflection probes passed with zero leaks, **`0 CRITICAL`, `0 HIGH`, `0 MEDIUM`, `0 LOW`**, verdict **`LAND`**.
- **Tier 2 R3 Semantic Confirm (`Gemini Carbon (High)` automatic fallback, fresh read-only `research` subagent `bf77d3fd-f133-40ee-ab92-2099f2d74de2`):** `COMPLETE`, `15/15` R1+R2 items (`H1`–`H7`, `M1`–`M4`, `L1`, `R2-H1`, `R2-M1`, `R2-M2`, `R2-L1`) **CONFIRMED CLOSED**, exhaustive `261/261` dict closed-schema walk, `417/417` `bool`/`int` leaf type walk, and `45` adversarial non-reflection probes all passed with zero leaks, **`0 CRITICAL`, `0 HIGH`, `0 MEDIUM`, `0 LOW`**, verdict **`LAND`**.
  - **Assurance & Independence Note:** Draft B and R1 Tier 2 ran true cross-family on OpenAI `gpt-6.3-astra` (`high`). R3 Tier 2 ran on fresh read-only `Gemini Carbon (High)` (same Gemini model family as the primary implementer; not cross-family independent) under the automatic fallback policy after confirmed `gpt-6.3-astra` quota exhaustion on R2.

---

## Commit, Base-Pinned Security Gates & Worktree Custody

- **Commit Target:** Local commit on `docs/p08-draft-release-manifest` covering exclusively the 4 authorized sandbox files (zero edits outside sandbox).
- **Mandatory Post-Commit Base-Pinned Security Gates (`BASE=58ab9b9beccba7452d036eb16e932ba3a2b904ef`):**
  1. `python3 tools/security/ci_gate.py diff --repo . --base "$BASE" --head "$CANDIDATE" --event pull_request`
  2. `python3 tools/security/ci_gate.py diff --repo . --base "$BASE" --head "$CANDIDATE" --event push`
  3. `python3 tools/security/ci_gate.py full-tree --repo . --base "$BASE" --head "$CANDIDATE" --event pull_request`
  4. `python3 tools/security/scan_tracked_secrets.py --repo . --policy-ref "$BASE" --mode range --base "$BASE" --head "$CANDIDATE"`
- **Delivery & Worktree Custody:** Local commit only (NO push, NO PR, NO merge without explicit owner authorization). Linked worktree `/private/tmp/munbon2-backend-p08-draft` retained cleanly for owner review and delivery; dirty primary checkout `/Users/subhajlimanond/dev/munbon2-backend` remains completely untouched.
