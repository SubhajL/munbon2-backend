# Dark-Release Manifest Draft (`P08-draft`) & Operator Handoff Contract

- **Manifest Stage:** `P08-draft` (**NOT** `P08-final`)
- **Certification Status:** **`DRAFT / BLOCKED`**
- **Release Ready:** `false`
- **Operational Authority:** `false` (no deployment, activation, field command, valve command, external notification, production DB mutation, AWS action, or credential/history mutation is authorized by this document or by any source merge)
- **Status Authority:** [Development completion register](DEVELOPMENT_COMPLETION_REGISTER.md) (snapshot `2026-12-31`, Asia/Bangkok) and [Plan supersession index](PLAN_SUPERSESSION_INDEX.md)
- **Generator & Contract Validator:** `tools/dev/release_manifest.py` (`munbon-p08-release-manifest/v1`, stdlib-only, bound to resolved `HEAD^{commit}`)
- **Sanitization Guarantee:** This handoff contains zero credentials, tokens, private endpoints, or raw URLs.

> **WARNING — DRAFT / BLOCKED:** `P08-draft` defines the service-specific artifact inventory, evidence boundaries, dark-mode invariants, held-outcome visibility requirements, and unresolved blockers required before `P08-final` can ever be evaluated. Passing `P08-draft` structural validation means the manifest is internally consistent and honestly blocked — **never** that a release is certified, CI-accepted, or authorized for deployment or activation.

---

## 1. Evidence & Acceptance Boundaries (Strictly Separated)

| Boundary | Current Status | Exact Identity / Scope | Transfers to Newer SHAs? | Grants Operational Authority? |
| --- | --- | --- | --- | --- |
| **Source GREEN** (`S01`, `P01`, `P02`–`P04`, `P06-L`/`P06-S`, `P07`, `W1-S1`–`W1-S4`, `W2-S1`–`W2-S2`) | Delivered in source (`S01` baseline `0`) | Tracked source & local static/unit gates only | No runtime or CI certification | `false` |
| **Local Runtime `LOCAL-RC-1`** | `local-rc-accepted` (historical exact pair only) | Backend `deb416afb5b5ba72fd05d3839bafe7fd78b45dbb` + Frontend `067b3e22401854f8c6d6db42dc0c5c1872fca6f8` (historical predecessor `a26c0fd000b0b6da443135ffeadb992eded8fb5b`; `campaign_ledger_eligible=false`; `aws_actions_authorized=false`) | **`false` — NEVER transfers** | `false` |
| **Local Runtime `LOCAL-RC-2`** | Disposable GCE certification (`W2-S2`) | Certified runtime commit `4377960a608fdf394555434b35b1e6ef6c7f690f` on GCE `e2-medium` 4 GB Linux x86-64 (`canal-control-api` disposable stack only; Wave 2 register source commit `7a8ce160084d1f0fc4c3b546d1cdbfe6a6686dcf` is distinct; `frontend=None`) | **`false` — NEVER transfers** | `false` |
| **Hosted CI (`O-CI`)** | **`BLOCKED`** (`pending` / `unaccepted`) | GitHub Actions billing lock; admin-bypass merge exception does **not** substitute for live non-zero-step hosted runs | `false` | `false` |
| **Security & History (`O-SEC`, `O-HIST`, `E1`, `E2`, `F-07-security`)** | **`OPEN`** (`E1`/`E2`/`O-SEC`/`O-HIST` `pending`; `F-07-security` `local-gates-passed` source / `unaccepted` production) | `S01` source clearance (`0` baseline) and `F-07-security` local source checks do **not** prove credential rotation or Git history closure (`149` historical refs carry `k3s-kubeconfig.yaml`; GH PAT, Docker Hub, `CRED-S01-BACKLOG` open) | Blocks unqualified completion | `false` |
| **Branch Protection (`O-PROT-1`, `O-PROT-2`)** | **`OPEN`** (`pending` / `unaccepted`) | Backend `main` has `require_code_owner_reviews: true` and `enforce_admins: false`; frontend `main` blocked by GitHub Free-plan HTTP 403 / upstream perms; `O-PROT-2` required checks (`secret-scan.yml`, `ci-required-gate.yml`) unbound pending live `O-CI` | Blocks `P08-final` handoff | `false` |
| **Operational Authority** | **`false`** (all 8 flags default-deny) | Requires a separate, independently authorized operator record outside `P08-draft` and outside any source merge | Never inherited | `false` |

---

## 2. Bound Independently Built Service Artifacts (9 Required Artifacts)

Every artifact below is bound by `create_development_release_manifest()` against the exact resolved `HEAD^{commit}` Git tree (regular committed blobs only; symlinks rejected). Backend dependency hashes reflect committed dependency-input blobs and do **not** claim an already-verified offline closure or built container/dist binary for the current candidate.

| # | Service Artifact | Repo Scope | Primary Dependency Inputs | Schema / Contract & Migration Set | Required `P06-L` DB Suites (3×, 0 Skips) | Dark Runtime / Build Controls & Policy Boundaries | Accepted Environment | Authority Flags |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `canal-control-api` | `backend` | `services/canal-control-api/requirements.txt`, `requirements-dev.txt`, `Dockerfile`, 6 local `pyproject.toml` files | All 9 versioned `contracts/*/*/manifest.json` sets (130 verified members, recomputed `contract_set_sha256`) + `contracts/control-plans/v1` (unmanifested historical surface) + 24 canal migrations (`ros-gis` 4, `bff` 4 manifest-owned, `flow` 3, `scheduler` 13) | `scheduler`, `scheduler-migrations`, `bff`, `ros`, `flow` | `GATES_API_ENABLED=false`, `CONTROL_EXECUTION_MODE=disabled`, `CONTROL_READBACK_RECONCILIATION_MODE=off`, `CONTROL_WORKER_HEALTH_GATES_READINESS=false`, `DAILY_REQUIREMENT_*=false`, `ROS_LEGACY_SYNC_ENABLED=false`, `BFF_LEGACY_SYNC_ENABLED=false`, `BFF_DAILY_DEMAND_SCHEDULER_ENABLED=false`, `PLANNING_DEPTH_WRITES_ENABLED=false`, `HYDRAULIC_COMMANDABILITY_APPROVAL_PATH` unset | `unaccepted` for current candidate (`LOCAL-RC-2` pinned strictly to `4377960a608fdf394555434b35b1e6ef6c7f690f`) | All `false` |
| 2 | `auth` | `backend` | `services/auth/package-lock.json`, `package.json`, `shared/nodejs/package.json` | Central JWT issuance & Redis revocation boundary | None (`P06-L` not required) | `NODE_ENV=production`, `HOST=127.0.0.1` (no actuation switches; external SMTP delivery unauthorized) | `unaccepted` for current candidate | All `false` |
| 3 | `scada-gate-control` | `backend` | `services/scada-gate-control/package-lock.json`, `package.json` | `machine-boundary/v1`, `machine-execution/v1`, `control-commissioning/v1` manifests | `scada` | `ALLOW_MACHINE_COMMANDS=false`, `ALLOW_IN_MEMORY_AUDIT=false`, `SCADA_APPROVED_FIELD_BUNDLE_PATH` unset (manual operator REST routes remain distinct from machine-boundary execution gate) | `unaccepted` for current candidate | All `false` |
| 4 | `scada-gate-control-web` | `backend` | `services/scada-gate-control-web/package-lock.json`, `package.json` | `machine-boundary/v1`, `control-plan-evidence/v1` manifests | None (`P06-L` not required) | `SCADA_WEB_ALLOW_OPERATOR_COMMANDS=false`, `NEXT_PUBLIC_DEV_TOKEN` unset/empty, `NEXT_PUBLIC_API_BASE_URL` unset/empty (same-origin proxy only) | `unaccepted` for current candidate | All `false` |
| 5 | `sensor-data` | `backend` | `services/sensor-data/package-lock.json`, `package.json` | `services/sensor-data/sql/migrations/0001_idempotent_reading_unique_indexes.{up,down}.sql` | `sensor` | `ENABLE_DUAL_WRITE=false` (fail-closed `ADMIN_TOKEN`; AWS SQS/DLQ mutation unauthorized) | `unaccepted` for current candidate (`deb416af` 3× lab does not transfer) | All `false` |
| 6 | `smartfarm-water-control` | `backend` | `services/smartfarm-water-control/package-lock.json`, `package.json` | `services/smartfarm-water-control/migrations/outbox/001_sensor_delivery_state.{up,down}.sql` + `manifest.json` | `smartfarm`, `smartfarm-mssql` | `SMARTFARM_ALLOW_VALVE_COMMANDS=false`, `ENABLE_CONTROL_CRON=false`, `ENABLE_PLANNING_CRON=false`, `ENABLE_PROGRESS_CRON=false` | `unaccepted` for current candidate (`deb416af` 3× lab does not transfer) | All `false` |
| 7 | `daily-chart-notifier` | `backend` | `services/daily-chart-notifier/package-lock.json`, `package.json`, `scripts/build-clean.mjs` | Clean email build source of truth (ignored local Telegram output strictly excluded) | None (`P06-L` not required; loopback integration separate) | `RUN_IMMEDIATELY=false`; scheduled cron execution and external Gmail/EC2 notification remain unauthorized by policy | `unaccepted` for current candidate | All `false` |
| 8 | `smart-cms-app` | `frontend` | `frontend:package-lock.json` (**`external_unverified`** unless externally supplied SHA-256 bound) | `frontend:package.json`, `frontend:scripts/local-fe-ci-all.mjs` (`LOCAL-FE-CI-1`, `LOCAL-FE-CI-2`) | None (`P06-L` not required; pinned container/browser FE gates separate) | Build-time flags: `NEXT_PUBLIC_CONTROL_PLAN_READS=false`, `NEXT_PUBLIC_CONTROL_PLAN_EVIDENCE_READS=false`, `NEXT_PUBLIC_WATER_PLANNING_V2=false`, `NEXT_PUBLIC_WATER_PLANNING_SUBMIT_ENABLED=false` (write path env vars stripped while dark) | `unaccepted` for current candidate (frontend SHA `067b3e22401854f8c6d6db42dc0c5c1872fca6f8` alone cannot transfer `LOCAL-RC-1`) | All `false` |
| 9 | `smartfarm-dark-pm2` (`P02-D`) | `backend` | `infra/pm2/package-lock.json`, `ecosystem-smartfarm.config.js`, `build-smartfarm-config.ts`, `smartfarm-deployment-preflight.ts`, `preflight-smartfarm-cli.ts`, plus all Smart Farm preflight runtime/worker/config scripts (`src/index.js`, `src/runtime/smartfarmRuntime.js`, `src/config/index.js`, `scripts/start-smartfarm-workers.js`, `scripts/listen-worker.js`, `scripts/run-waterlevel-listener.js`, `scripts/start-zip-watcher.js`, `scripts/apply-outbox-migrations.js`) | `services/smartfarm-water-control/migrations/outbox/001_sensor_delivery_state.{up,down}.sql` + `manifest.json` | `smartfarm-preflight` | Independent `P02-D` dark PM2 artifact (Section 3 below); strictly distinct from `ecosystem-irrigation.config.js` and `CONTROL_PLANE_DARK_DEPLOYMENT.md` | `unaccepted` for current candidate (`deb416af` preflight does not transfer; compiled `infra/pm2/dist/build-smartfarm-config.js` absent in clean checkout) | All `false` |

---

## 3. Independent Smart Farm Dark PM2 Contract (`P02-D` — `smartfarm-dark-pm2`)

Smart Farm release requires its own independent `P02-D` dark PM2 artifact and preflight contract (`infra/pm2/ecosystem-smartfarm.config.js` + `infra/pm2/smartfarm-deployment-preflight.ts`). The control-plane PM2 config (`infra/pm2/ecosystem-irrigation.config.js`) and `docs/operations/CONTROL_PLANE_DARK_DEPLOYMENT.md` **never** satisfy Smart Farm release requirements.

- **Two-Process Topology & Single Consumer Ownership:**
  - `smartfarm-api` (`src/index.js`): `SMARTFARM_ALLOW_VALVE_COMMANDS=false`, `SMARTFARM_SKIP_DOTENV=true`, `SMARTFARM_RUNTIME_MODE=api`, `SMARTFARM_HTTP_HOST=127.0.0.1` (loopback only), `ENABLE_OUTBOX_POLLER=false`, `ENABLE_DB_LISTENER=false`, `ENABLE_CONTROL_CRON=false`, `ENABLE_PLANNING_CRON=false`, `ENABLE_PROGRESS_CRON=false`, `OUTBOX_CLEANUP_ENABLED=false`, zero `MSSQL_*` environment keys.
  - `smartfarm-workers` (`scripts/start-smartfarm-workers.js`): `SMARTFARM_ALLOW_VALVE_COMMANDS=false`, `SMARTFARM_SKIP_DOTENV=true`, `ENABLE_OUTBOX_POLLER=true`, `ENABLE_DB_LISTENER=true`, `WL_LISTEN=true`, `OUTBOX_CLEANUP_ENABLED` inherited (defaults to `true` in `services/smartfarm-water-control/src/config/index.js`), zero `MSSQL_*` environment keys. `smartfarm-workers` is the sole outbox consumer owner.
- **Zero Dark MSSQL Contact:** Required invariant (`zero_dark_mssql_contact_required=true`). Historical `deb416afb5b5ba72fd05d3839bafe7fd78b45dbb` `P06-L` verification does **not** transfer; current candidate verification remains `false`.
- **Compiled PM2 Artifact:** `infra/pm2/dist/build-smartfarm-config.js` is not built in a clean source checkout (`compiled_artifact_verified=false`) and remains a mandatory build/preflight prerequisite for `P08-final`.

---

## 4. Held Sensor & Control Outcome Visibility at Handoff

Uncertain or post-send physical outcomes MUST remain visibly `held` for operator reconciliation and MUST NEVER be auto-replayed, hidden, or coerced to `processed` / `completed` / `ignored` / `success`. Unknown held counts MUST remain explicitly unknown.

- **Smart Farm (`smartfarm-water-control`, `smartfarm-dark-pm2`):**
  - Status-based visibility on `water_control_smartfarm.sensor_event_deliveries` (`status='held'`; `sensor_readings_outbox.processed_at` is set only for `completed`/`ignored`).
  - Required held reason codes preserved at handoff:
    - `VALVE_COMMAND_UNCERTAIN`
    - `POST_SEND_BOOKKEEPING_FAILED`
    - `UNRESOLVED_IN_FLIGHT_RESTART`
    - `PRE_SEND_VALIDATION_FAILED`
    - `RETRY_LIMIT_EXCEEDED`
  - Additional retained error codes on retry exhaustion MUST also preserve `held` status (`additional_reason_codes_preserved=true`).
- **Canal Control Plane & SCADA (`canal-control-api`, `scada-gate-control`):**
  - Plan-level `held` (`scheduler.control_command_execution_events`, migration `0009`) and receipt-level `execution_in_doubt` (`scheduler.control_command_execution_receipts`, migration `0013`) remain explicitly distinct and visible; automatic replay is prohibited.
- **Sensor Ingestion (`sensor-data` — `SEN-ACK`):**
  - Persistence failure MUST NOT delete the SQS message (`persistence_failure_deletes_sqs_message=false`).
  - Post-persistence acknowledgement failure relies on idempotent re-delivery via `0001_idempotent_reading_unique_indexes`.
  - AWS SQS/DLQ redrive policy remains explicitly unconfirmed (`aws_sqs_dlq_redrive_policy_confirmed=false`).

---

## 5. Field-Only & Deferred Gates (Visibly Unaccepted)

All ten field-only or deferred gates below remain explicitly `accepted=false` in `P08-draft` and are never silently dropped or promoted as complete:

| Gate ID | Classification | Register Source | Register Production | Accepted? |
| --- | --- | --- | --- | --- |
| `C-FIELD` | `deferred_field_only` | `deferred-by-design` | `unaccepted` | `false` |
| `C-PROD` | `deferred_production_authority` | `deferred-by-design` | `unaccepted` | `false` |
| `C-W4` | `deferred_by_design` | `deferred-by-design` | `unaccepted` | `false` |
| `C-OPT` | `deferred_by_design` | `deferred-by-design` | `unaccepted` | `false` |
| `F-02` | `field_only_unaccepted` | `source-complete` | `unaccepted` | `false` |
| `F-05` | `field_only_unaccepted` | `source-complete` | `unaccepted` | `false` |
| `F-06` | `deferred_legacy_debt` | `source-partial` | `unaccepted` | `false` |
| `F-09` | `deferred_legacy_debt` | `source-partial` | `unaccepted` | `false` |
| `F-08-ingest` | `deferred_scaffold` | `source-partial` | `unaccepted` | `false` |
| `W2-S1g-SENSOR` | `deferred_post_w2_telemetry_schema` | `open_in_wave2_register` | `unaccepted` | `false` |

---

## 6. Mandatory Blockers Preventing `P08-final`

`P08-final` remains **BLOCKED** until every blocker below is closed with independently verified, candidate-bound evidence:

1. **Draft Stage Boundary:** `P08-draft` is documentation and structural contract validation only; `P08-final` requires its own separately authorized certification workflow.
2. **Security & History (`E1`, `E2`, `O-SEC`, `O-HIST`, `F-07-security`):** Owner rotation/revocation receipts and history disposition remain open.
3. **Branch Protection (`O-PROT-1`, `O-PROT-2`):** Effective protection on both backend (`enforce_admins` / full policy) and frontend (HTTP 403 / upstream permissions) plus trusted `app_id`-scoped required-check binding remain open.
4. **Hosted CI (`O-CI`):** Live non-zero-step hosted execution remains blocked by the GitHub Actions billing lock.
5. **Exact-Candidate Runtime Acceptance (`LOCAL-RC-1`, `LOCAL-RC-2`):** Neither `deb416af` + `067b3e22` nor `4377960a` transfers to newer candidate SHAs.
6. **Required Disposable-DB Qualification (10 `P06-L` Suites):** Every required suite (`scheduler`, `scheduler-migrations`, `bff`, `ros`, `flow`, `scada`, `sensor`, `smartfarm`, `smartfarm-mssql`, `smartfarm-preflight`) requires 3 consecutive distinct passing runs with `0` required skips and `0` failures at the exact candidate SHA. Any required DB skip blocks real integration acceptance.
7. **External & Compiled Artifacts:** `smart-cms-app` external lockfile digest (`external_unverified` unless separately verified) and compiled `infra/pm2/dist/build-smartfarm-config.js` remain unverified for the current candidate.
8. **Separate Operator Authority:** All 8 operational authority flags (`deployment_authorized`, `activation_authorized`, `field_command_authorized`, `valve_command_authorized`, `external_notification_authorized`, `production_db_mutation_authorized`, `aws_actions_authorized`, `credential_or_history_mutation_authorized`) remain `false` and require separate named operational grants outside this manifest.

---

## 7. Offline CLI Usage

```bash
# Generate deterministic sanitized P08-draft manifest JSON to stdout
python3 tools/dev/release_manifest.py generate --repo .

# Validate a draft manifest JSON from stdin or file against committed HEAD
python3 tools/dev/release_manifest.py generate --repo . \
  | python3 tools/dev/release_manifest.py validate --repo .
```
