# Wave B — Lane B3 (`W3-S1b`): Pinned `linux/amd64` IoT / SmartFarm / Notifier Node Dockerfiles

- **Date:** 2026-12-31 – 2027-01-01 (Asia/Bangkok)
- **Worktree:** `/private/tmp/munbon2-backend-w3-s1b` (linked clean worktree; dirty primary checkout `/Users/subhajlimanond/dev/munbon2-backend` untouched)
- **Branch:** `feat/w3-s1b-iot-node-dockerfiles`
- **Base (`origin/main`):** `27900e96c3375ac6d862a46fefabb62de347b518` (PR `#276`)
- **Coding-Log Pointer Custody:** `.codex/coding-log.current` (`coding-logs/2026-12-27-08-30-00 Coding Log (phase-3b-w2-canal-monolith).md`) was read before work and left **untouched**; this log was created per explicit Wave B Lane B3 prompt authorization.
- **Discovery Coverage:** `RepoPromptCE` MCP was not attached in this CLI session (`rp-cli` absent); fell back per `g2-agy-planning` Phase 1 to direct `read_file`, `rg`, and `docker buildx imagetools inspect` across `AGENTS.md`, `CLAUDE.md`, `services/canal-control-api/{Dockerfile,Dockerfile.dockerignore}`, `services/{sensor-data,smartfarm-water-control,daily-chart-notifier}/{CLAUDE.md,package.json,package-lock.json,tsconfig.json,src/**,scripts/**}`, `tools/dev/release_manifest.py`, `tests/planning/test_repo_hygiene_manifest.py`, and `.github/workflows/secret-scan.yml`.
- **Owner-Authorized Sandbox Exception (2026-12-31):** Because `tests/planning/test_repo_hygiene_manifest.py:1322-1331` asserts an exact top-level tracked file set (`S1B_SD_KEEP_TOP`) for `services/sensor-data/`, committing `services/sensor-data/{Dockerfile,.dockerignore}` would fail the mandatory `pytest -q tests/planning/test_repo_hygiene_manifest.py` gate. The project owner explicitly authorized a surgical update adding `W3_S1B_SD_ADDED_TOP = (".dockerignore", "Dockerfile")` to `expected_sd_top` while preserving the 166-file `W1-S1b` partition (`15 kept + 10 S01 + 141 purged = 166`).

---

## 1. Delivered Scope (9 Files — Strict Sandbox Compliance)

| File | Action | Summary |
|---|---|---|
| `services/sensor-data/Dockerfile` | CREATE | 3-stage (`builder` -> `prod-deps` -> `runtime`), digest-pinned `node:22-bookworm-slim@sha256:c88745c2...` (`linux/amd64` manifest `sha256:3f85f6eb...`), `# syntax=docker/dockerfile:1.7@sha256:a57df69d...`, `npm ci --ignore-scripts`, `npm run build` (`tsc`), lockfile-BFS runtime closure copying only `dayjs` + `pm2` transitive deps without mutating `PROTECTED_LOCKFILES` `package-lock.json`, fail-closed root-owned `0555` `/usr/local/bin/sensor-data-entrypoint.sh` validating required non-blank env vars before `exec "$@"` for both server (`dist/cmd/server/main.js`) and consumer (`dist/cmd/consumer/main.js`) roles (preserving IAM AWS creds), `USER 10001:10001`, `ENV NODE_ENV=production HOME=/tmp ENABLE_DUAL_WRITE=false`. |
| `services/sensor-data/.dockerignore` | CREATE | Deny-by-default (`*`), allows only `package.json`, `package-lock.json`, `tsconfig.json`, `src/**/*.ts`; re-excludes dead legacy files (`main-fixed.ts`, `main-original.ts`, `simple-http-server*.ts`, `sqs-processor-helpers-fixed*.ts`, `sqs-processor-helpers.backup.ts`), tests, `.env*`, `.npmrc`, `*credentials*`, `*secret*`, certs/keys, `dist/`, `node_modules/`. |
| `services/smartfarm-water-control/Dockerfile` | CREATE | 2-stage (`deps` -> `runtime`), digest-pinned `node:22-bookworm-slim@sha256:c88745c2...`, `npm ci --omit=dev --ignore-scripts`, canonical dark-mode `ENV` (`NODE_ENV=production`, `HOME=/tmp`, `TZ=Asia/Bangkok`, `SMARTFARM_RUNTIME_MODE=api`, `SMARTFARM_HTTP_HOST=127.0.0.1`, `SMARTFARM_ALLOW_VALVE_COMMANDS=false`, `SMARTFARM_SKIP_DOTENV=true`, `ENABLE_CONTROL_CRON=false`, `ENABLE_PLANNING_CRON=false`, `ENABLE_PROGRESS_CRON=false`, `ZIP_WATCH_DIR=/tmp/datauploads`), writable `10001:10001` (`0750`) `/app/logs` for Winston production File transports, root-owned immutable app code, `USER 10001:10001`, default `CMD ["node", "src/index.js"]` with worker/migration overrides. |
| `services/smartfarm-water-control/.dockerignore` | CREATE | Deny-by-default (`*`), allows only `package.json`, `package-lock.json`, `src/**/*.js`, the 5 runtime/ops scripts (`start-smartfarm-workers.js`, `listen-worker.js`, `run-waterlevel-listener.js`, `start-zip-watcher.js`, `apply-outbox-migrations.js`), `config/device-mapping.json`, `public/health-dashboard.html`, `migrations/outbox/*.sql`, `migrations/outbox/manifest.json`; excludes `scripts/setup-databases.js`, tests, `.env*`, `.npmrc`, `*credentials*`, `*secret*`, certs/keys, `logs/`, `datauploads/`. |
| `services/daily-chart-notifier/Dockerfile` | CREATE | 3-stage (`builder` -> `prod-deps` -> `runtime`), digest-pinned `node:22-bookworm-slim@sha256:c88745c2...` (satisfies `engines.node >=18 <23`), `npm ci --ignore-scripts`, atomic `npm run build` (`scripts/build-clean.mjs` validating exact 12-file email-only JS manifest), `DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ca-certificates chromium fonts-liberation fonts-thai-tlwg tini`, verifies `test ! -e /usr/lib/chromium/chrome-sandbox` (no setuid-root escalation helper), `ENV NODE_ENV=production HOME=/tmp TZ=Asia/Bangkok RUN_IMMEDIATELY=false PUPPETEER_SKIP_CHROMIUM_DOWNLOAD=true PUPPETEER_SKIP_DOWNLOAD=true PUPPETEER_EXECUTABLE_PATH=/usr/bin/chromium XDG_CACHE_HOME=/tmp/.cache XDG_CONFIG_HOME=/tmp/.config DBUS_SESSION_BUS_ADDRESS=/dev/null`, `USER 10001:10001`, `ENTRYPOINT ["/usr/bin/tini", "--"]`, `CMD ["node", "dist/index.js"]`, zero `EXPOSE`. |
| `services/daily-chart-notifier/.dockerignore` | CREATE | Deny-by-default (`*`), allows only `package.json`, `package-lock.json`, `tsconfig.json`, `scripts/build-clean.mjs`, `src/**/*.ts`; strictly excludes `dist/`, `.dist-*`, ignored local Telegram artifacts, tests, `.env*`, `.npmrc`, `*credentials*`, `*secret*`, certs/keys. |
| `tests/dev/test_w3_s1b_iot_node_dockerfiles.py` | CREATE | 20 tests covering per-instruction Dockerfile contracts (`T1`), BuildKit-faithful `.dockerignore` matcher + canary exclusions (`T2`), secret-scanner self-check (`T3`), real `docker build --platform linux/amd64 --iidfile` + `x64` Node 22 (`T4`), recursive `lstatSync` ownership + baked-artifact hygiene (`T5`), `sensor-data` entrypoint fail-closed validation + dual-write + real server/consumer isolated startup (`T6`), `smartfarm-water-control` dark-mode API + durable-outbox worker component smoke with real `DatabaseConfig`/`mssql` spies + deterministic `start-zip-watcher.js` SIGTERM probe (`T7`), `daily-chart-notifier` email-only manifest + inert import + fail-closed `find -perm /6000` + real `--network=none` headless Chromium PNG capture with Latin+Thai IHDR check (`T8`), and fail-closed `--iidfile` teardown + sanitized diagnostic redaction (`T9`). |
| `tests/planning/test_repo_hygiene_manifest.py` | MODIFY | Owner-authorized addition of `W3_S1B_SD_ADDED_TOP = (".dockerignore", "Dockerfile")` disjoint from `S1B_SD_KEEP_TOP`/`S1B_SD_S01_TOP`/`S1B_SD_PURGED_TOP` while preserving the 166-file `W1-S1b` partition. |
| `coding-logs/2026-12-31-22-30-00 Coding Log (w3-s1b-iot-node-dockerfiles).md` | CREATE | This execution, review provenance, and gate record. |

**Protected Surfaces Confirmed Untouched:** All `package-lock.json` files (including `PROTECTED_LOCKFILES` `services/sensor-data/package-lock.json`), all service `package.json`/`src/`/`scripts/`/`CLAUDE.md`, `docs/development/DEVELOPMENT_COMPLETION_REGISTER.md`, `tests/planning/test_completion_register.py`, `.github/workflows/`, `services/auth/`, `services/scada-gate-control/`, `services/scada-gate-control-web/`, `ops/`, and `.codex/coding-log.current`.

---

## 2. Planning Provenance (`g2-agy-planning`)

- **Primary Planner (Draft A & Synthesis):** Active Antigravity Gemini session (`Gemini Neon (High)`).
- **Secondary Planner (Draft B):**
  - Primary route attempt: OpenAI `gpt-6.3-astra` (`high`) via read-only `codex exec` (ChatGPT subscription auth; prompt SHA-256 `c94470a751d56d22a748558c2de121cd9a7f554f92c0b4dc3dd5f08beebdac6b`, 2026-12-31T15:42:14Z–15:42:18Z, `EXIT_CODE=1`) — confirmed unavailability: `You’ve hit your usage limit... try again at Jan 1st, 2027 2:11 AM.` (reaped cleanly).
  - First fallback attempt: `Gemini Carbon (High)` (`8e459d26-dabf-4dc2-8c38-6b4d06259d20`) — confirmed unavailability: `NOT_FOUND (code 404)`.
  - Executed fallback: Fresh read-only `research` subagent on **`Gemini Neon (XHigh)`** (`af459dfc-0a61-46f0-8a96-2ed593b38952`, same-family fallback — not cross-family independent; coverage `COMPLETE`).
  - **Synthesis:** `10/10` findings accepted (`1 CRITICAL`, `4 HIGH`, `4 MEDIUM`, `1 LOW`), `0` rejected, `0` omitted — driving canonical dark-mode `ENV` parity across all 3 images, lockfile-exact `sensor-data` `dayjs`+`pm2` pruning, narrowed 5-script SmartFarm `.dockerignore`, `tini` PID 1 reaper on `daily-chart-notifier`, omitted baked multi-role `HEALTHCHECK`, and staged hygiene ordering.

---

## 3. TDD RED Proof & Verification Gates

- **TDD RED (Observed Before Implementation):**
  - `ruff check --no-cache tests/dev/test_w3_s1b_iot_node_dockerfiles.py`: `All checks passed!`
  - `pytest -q tests/dev/test_w3_s1b_iot_node_dockerfiles.py`: `9 failed, 10 errors in 0.36s` (all failing strictly on missing Dockerfiles and `.dockerignore` files).
- **Final Pre-Commit Verification Gates (Post-R2 Final Bytes):**
  - `ruff check --no-cache tests/dev/test_w3_s1b_iot_node_dockerfiles.py tests/planning/test_repo_hygiene_manifest.py`: **`All checks passed!`**
  - `pytest -q tests/dev/test_w3_s1b_iot_node_dockerfiles.py` (**3 consecutive runs** on OrbStack `linux/amd64` with `--network=none`):
    - Run 1/3: **`20 passed in 39.83s`**
    - Run 2/3: **`20 passed in 36.60s`**
    - Run 3/3: **`20 passed in 39.82s`**
  - `pytest -q tests/planning/test_repo_hygiene_manifest.py`: **`14 passed in 7.91s`**
  - Docker resource teardown verification (`docker ps -a --filter "name=munbon-w3s1b"` and `docker images "munbon-w3-s1b-*"`): **0 leftover containers, 0 leftover images**.
  - **Not Executed (Separately Gated):** Live disposable TimescaleDB/MSSQL integration qualification (`P06-L`) was intentionally NOT run in this `--network=none` dark-mode container smoke lane and remains separately gated.

---

## 4. Independent Pre-Commit Review Provenance (`g2-agy-qcheck`)

### R1 Discovery (Prior Day Quota Outage -> Resumed 2027-01-01 with True Cross-Family Astra)
- Initial 2026-12-31 R1 attempts hit quota exhaustion on Codex (`01a2ccdb-c28e-7053-8200-ce88d6c28692`, usage limit) and Gemini (`5b6ff794`, `a37a0819`, `3f762c1b`, HTTP 429). Resumed cleanly on 2027-01-01 after quota reset:
- **Tier 1 R1 (`g2-agy-check`, fresh read-only Gemini `inherit` `research` subagent, `095d783e-9cb3-4539-a03b-69e525730bac`):** Coverage `COMPLETE`. `0 CRITICAL`, `0 HIGH`, `4 MEDIUM` (`M1` matcher fidelity, `M2` per-file ownership & per-instruction Dockerfile parser, `M3` vacuous server exit check, `M4` `start-smartfarm-workers.js` startup race), `2 LOW` (`L1` BFS missing required deps, `L2` teardown error surfacing) + `DEBIAN_FRONTEND=noninteractive`.
- **Tier 2 R1 (true cross-family OpenAI `gpt-6.3-astra` at `high`, isolated read-only `codex exec`, ChatGPT subscription auth, prompt SHA-256 `448d601bba5754cc08dbd1b7d2eddd9d2c5b06e087212db369d8e833bfcd89de`, 2027-01-01T07:46:07Z–07:50:06Z, `3m59s`, `EXIT_CODE=0`, `75` JSONL events, `0` errors):** Coverage `COMPLETE` for semantic source review. `0 CRITICAL`, `3 HIGH` (`H1` Chromium `--no-sandbox` in `src/screenshot.ts`, `H2` `sensor-data` fail-closed env validation, `H3` SmartFarm zero-MSSQL integration scope), `4 MEDIUM` (`M1` broad `.dockerignore` subtrees, `M2` Swagger `./src/routes/*.ts`, `M3` fixture teardown registry, `M4` unsanitized diagnostics), `2 LOW` (`L1` SmartFarm comment parity, `L2` service `CLAUDE.md` updates).
- **Batch Fix Pass:** Fixed `H2`, `H3` (scoped honestly as dual-mode API + durable-outbox dark component smoke with real `DatabaseConfig`/`mssql` spies, with `P06-L` live DB integration recorded separately), Tier 2 `M1`/`M3`/`M4`/`L1`, Tier 1 `M1`/`M2`/`M3`/`M4`/`L1`/`L2`/`DEBIAN_FRONTEND`; mitigated `H1` within sandbox (`test ! -e /usr/lib/chromium/chrome-sandbox` + runtime setuid audit) and deferred out-of-sandbox source/doc changes (`H1` `src/screenshot.ts`, `M2` `src/config/swagger.ts`, `L2` service `CLAUDE.md`).

### R2 Confirm (Scoped to `r1-to-r2.diff`, 7 files, 682+ / 240-)
- **Tier 1 R2 (`g2-agy-check`, fresh read-only Gemini `inherit` `research` subagent, `dd0a6a86-896b-4747-b38a-c79f6a730bf`):** Coverage `COMPLETE`. Verdict: **`LAND`** (`0 CRITICAL`, `0 HIGH`, `0 MEDIUM`, `2 LOW`: BFS optional→required re-walk and Node flag argv scanning).
- **Tier 2 R2 (true cross-family OpenAI `gpt-6.3-astra` at `high`, isolated read-only `codex exec`, ChatGPT subscription auth, prompt SHA-256 `71f1593dd0ef292a325cc0c232be84437c6b34987bdf311408e102ad3701f4df`, 2027-01-01T07:59:49Z–08:01:58Z, `2m09s`, `EXIT_CODE=0`, `55` JSONL events, `0` errors):** **0 new CRITICAL, 0 new HIGH**, `3 MEDIUM` (`R2-M1` unverified empty-ID placeholder during cleanup, `R2-M2` `2>/dev/null || true` in Chromium setuid check, `R2-M3` restored consumer startup + dual-write config check) + minor polish (`TimeoutExpired` in `_teardown_run_resources`, JSON/Basic redaction in `_sanitize_diagnostic`, BFS optional→required re-walk, Node flag argv scanning).
- **Post-R2 Final Polish & Disposition:** All 3 R2 MEDIUM findings and all 4 polish items were implemented immediately (`docker build --iidfile`, fail-closed `find /usr/lib/chromium /usr/bin/chromium -perm /6000`, restored `getDualWriteConfig()`/`validateEc2Config()` + full `dist/cmd/consumer/main.js` startup probe + `--enable-source-maps` flag test, `TimeoutExpired` handling in `_teardown_run_resources`, JSON+Basic auth redaction in `_sanitize_diagnostic`, BFS optional→required re-walk, and `node|*/node` + flag scanning in `sensor-data-entrypoint.sh`) and re-verified with `ruff` + `20 passed × 3` + `test_repo_hygiene_manifest.py` `14 passed` + 0 Docker leftovers.

---

## 5. Open Out-of-Sandbox Follow-Ups (Tracked for Later Slices)

| ID | Surface (`path:line`) | Disposition & Target |
|---|---|---|
| `W3-S1b-H1` | `services/daily-chart-notifier/src/screenshot.ts:35-40` | **DEFERRED (out of W3-S1b sandbox):** Tracked source unconditionally passes `--no-sandbox --disable-setuid-sandbox`; verified unprivileged UID `10001` Chromium without `--no-sandbox` fails under default Docker seccomp without `CAP_SYS_ADMIN` and image has zero setuid/setgid Chromium binaries (`test ! -e /usr/lib/chromium/chrome-sandbox` + `T8` `find -perm /6000`). Re-enable Chromium renderer namespace sandboxing via an explicit seccomp profile + authorized `src/screenshot.ts` change in Wave 3 Compose hardening. |
| `W3-S1b-H3` | `services/smartfarm-water-control` live DB integration | **SEPARATELY GATED (`P06-L`):** W3-S1b verifies dual-mode API + durable-outbox dark-mode container component behavior under `--network=none` with zero MSSQL init/connect; live disposable TimescaleDB integration against the built container belongs in Wave 3 Compose / `P06-L` qualification. |
| `W3-S1b-M2` | `services/sensor-data/src/config/swagger.ts:132` | **DEFERRED (out of W3-S1b sandbox):** `swagger-jsdoc` globs `./src/routes/*.ts` (absent in runtime `/app/dist`-only image, serving empty `paths: {}` without crashing). Generate build-time OpenAPI JSON or update `swagger.ts` in a dedicated `sensor-data` source slice. |
| `W3-S1b-L2` | `services/sensor-data/CLAUDE.md:40`, `services/daily-chart-notifier/CLAUDE.md:43` | **DEFERRED (out of W3-S1b sandbox):** Update service `CLAUDE.md` files (which still say "No Dockerfile") during the Wave B docs/register sync PR. |

---

## 6. Worktree Custody & Delivery Status

- **Local Commit Only:** Committed on `feat/w3-s1b-iot-node-dockerfiles` in `/private/tmp/munbon2-backend-w3-s1b`; **NO push, NO PR, NO merge** until explicitly authorized by the project owner.
- **Post-Commit Base-Pinned Security Gates (`27900e96c3375ac6d862a46fefabb62de347b518`):** Executed immediately after commit (`ci_gate.py diff --event pull_request`, `ci_gate.py diff --event push`, `ci_gate.py full-tree --event pull_request`, `scan_tracked_secrets.py --mode range`, plus post-commit `pytest -q tests/planning/test_repo_hygiene_manifest.py`) and reported in the final owner summary.
- **Worktree Custody:** Linked worktree `/private/tmp/munbon2-backend-w3-s1b` retained cleanly for owner review/delivery; primary checkout `/Users/subhajlimanond/dev/munbon2-backend` remains completely untouched.
