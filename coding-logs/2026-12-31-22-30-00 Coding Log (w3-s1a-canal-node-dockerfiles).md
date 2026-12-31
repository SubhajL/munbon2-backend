# Coding Log — W3-S1a Canal-Adjacent Node Dockerfiles (`feat/w3-s1a-canal-node-dockerfiles`)

- **Date (Asia/Bangkok):** 2026-12-31 22:30 (+07:00)
- **Lane / Slice:** Wave B — Lane B2 (`W3-S1a`: Pinned `linux/amd64` Dockerfiles & Smoke Tests for Canal-Adjacent Node Services)
- **Worktree:** `/private/tmp/munbon2-backend-w3-s1a` (clean linked worktree; dirty primary checkout `/Users/subhajlimanond/dev/munbon2-backend` untouched)
- **Branch:** `feat/w3-s1a-canal-node-dockerfiles`
- **Base (`origin/main`):** `27900e96c3375ac6d862a46fefabb62de347b518` (PR #276)
- **Coding-Log Pointer:** `.codex/coding-log.current` left untouched (`coding-logs/2026-12-27-08-30-00 Coding Log (phase-3b-w2-canal-monolith).md`); this new log was authorized by the Wave B Lane B2 brief.

---

## 1. Discovery & Planning (`g2-agy-planning`)

- **RepoPromptCE Binding:** Bound to `/private/tmp/munbon2-backend-w3-s1a` (`tab_name="W3-S1a Canal Node Dockerfiles"`, window 46, workspace created; verified `git(op="log", count=1)` matched `27900e96`). Ran read-only `context_builder(response_type="clarify")` selecting 44 files across `services/auth`, `services/scada-gate-control`, `services/scada-gate-control-web`, `shared/nodejs`, `services/canal-control-api/Dockerfile`, `ops/canal-monolith-local-rc2/tests/test_local_rc2_artifacts.py`, and `tests/planning/test_repo_hygiene_manifest.py`.
- **Pinned Base Digests:**
  - BuildKit frontend: `# syntax=docker/dockerfile:1.7@sha256:a57df69d0ea827fb7266491f2813635de6f17269be881f696fbfdf2d83dda33e`
  - Runtime/builder base: `node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e` (multi-arch OCI index whose `linux/amd64` manifest digest is `sha256:3f85f6ebae3420802287ac84c5d8f12390b5b594d1348c23940151ea59a2e3e6`), explicitly pinned with `--platform=linux/amd64` on every `FROM` line.
- **Draft B Adversarial Planning Provenance:**
  - Primary secondary route attempted: read-only `codex exec` pinned to `gpt-6.3-astra` at `high` (`thread_id: 01a2ccbb-4b89-7201-ab31-86be4e182b26`).
  - Outage diagnostic: `turn.failed` — ChatGPT Codex subscription usage limit hit (`try again at Jan 1st, 2027 2:11 AM`).
  - Automatic fallback per `g2-agy-planning/references/secondary-routing-gemini.md`: fresh read-only `research` subagent on `Gemini Carbon (High)` (`cd64a786-20c5-4af5-b5ff-0c1f5e42f78a`, `COMPLETE`).
  - Model-family note: Same-family Gemini fallback (`Gemini Carbon (High)` vs Gemini primary; not cross-family independent).
  - Draft B findings (`P0-B1..P0-B6`, `P1-B7..P1-B10`, `P2-B11`): All 11 accepted and incorporated into the locked DREP before coding:
    - `P0-B1`: Copy self-contained locked `/build/node_modules/typescript` into `scada-gate-control-web` runtime so Next.js 16 loads immutable `next.config.ts` without mutating `package-lock.json`.
    - `P0-B2`: Allowlist `!postcss.config.mjs` and `!public/**` in `scada-gate-control-web/.dockerignore`; keep `NODE_ENV` unset before `npm ci` in `builder` stages.
    - `P0-B3`: Strip `/build/.next/cache` in builder; create `10001:10001`-owned `/app/.next/cache` (`0750`, no `/tmp` symlink) and document `--read-only --tmpfs /tmp --tmpfs /app/.next/cache:uid=10001,gid=10001,mode=0750`.
    - `P0-B4`: Use direct exec-form `CMD ["node", "./node_modules/next/dist/bin/next", "start", "-H", "0.0.0.0"]` (honors `PORT` env var, overrides Docker's container-id `HOSTNAME`).
    - `P0-B5`: Keep all Dockerfiles, tests, and this Coding Log free of secret-scanner-blocked literal assignments/URLs; pass ephemeral smoke values via bare `-e VAR` flags only.
    - `P0-B6`: Zero `pytest.skip` anywhere in `tests/dev/test_w3_s1a_canal_node_dockerfiles.py`; all `T1..T8` tests run unconditionally in pytest, while `--live-docker-smoke` CLI runs real OrbStack `linux/amd64` builds + air-gapped smoke checks.
    - `P1-B7`: Preserve `/app/shared/nodejs` alongside `/app/services/auth` so `node_modules/@munbon/shared` symlink resolves cleanly; verify `@munbon/shared/package.json` and `bcrypt.hashSync` in builder.
    - `P1-B8`: `services/auth` uses `CMD ["node", "src/index.js"]` and `HEALTHCHECK` on `/health/live` (`200 {"status":"alive"}`); smoke verifies empty-env Joi fail-closed, loopback DB fail-closed, and `/health/live` probe.
    - `P1-B9`: `scada-gate-control` sets `ALLOW_MACHINE_COMMANDS` and `ALLOW_IN_MEMORY_AUDIT` to `false`, leaves optional blank-path-fail-fast env vars unset, and excludes `src/domain/__fixtures__`.
    - `P1-B10`: Pin `--platform=linux/amd64` on every `FROM` and wire `req.on('timeout', () => req.destroy(...))` in every `HEALTHCHECK`.
    - `P2-B11`: Verify zero `S1A`/`S1B`/`S1C` forbidden fragments across all Dockerfiles.

---

## 2. Exclusive Sandbox Deliverables

1. `services/auth/Dockerfile` — 2-stage (`builder`, `runtime`) repo-root build (`docker build --platform linux/amd64 -f services/auth/Dockerfile -t munbon-auth .`), `USER 10001:10001`, `NODE_ENV=production`, `CMD ["node", "src/index.js"]`, `HEALTHCHECK` on `/health/live`.
2. `services/auth/Dockerfile.dockerignore` — deny-by-default allowlist for `shared/nodejs` + `services/auth` runtime files, excluding `src_typescript_backup`, `typescript_config_backup`, tests, `.d.ts`, `.map`, `.env*`, keys/certs.
3. `services/scada-gate-control/Dockerfile` — 3-stage (`deps`, `builder`, `runtime`), `USER 10001:10001`, `NODE_ENV=production`, dark defaults (`ALLOW_MACHINE_COMMANDS=false`, `ALLOW_IN_MEMORY_AUDIT=false`), `CMD ["node", "dist/index.js"]`, `HEALTHCHECK` on `/health`.
4. `services/scada-gate-control/.dockerignore` — deny-by-default allowlist excluding `__fixtures__`, specs, tests, `dist`, `.env*`, keys/certs.
5. `services/scada-gate-control-web/Dockerfile` — 3-stage (`deps`, `builder`, `runtime`), `USER 10001:10001`, `NODE_ENV=production`, `NEXT_TELEMETRY_DISABLED=1`, dark default (`SCADA_WEB_ALLOW_OPERATOR_COMMANDS=false`), zero dev escape-hatch token, `CMD ["node", "./node_modules/next/dist/bin/next", "start", "-H", "0.0.0.0"]`, `HEALTHCHECK` on `/login`.
6. `services/scada-gate-control-web/.dockerignore` — deny-by-default allowlist including `postcss.config.mjs` & `public/**`, excluding tests, vitest/eslint configs, `.next`, `.env*`, keys/certs.
7. `tests/dev/test_w3_s1a_canal_node_dockerfiles.py` — 8 unconditional contract/hygiene/unit tests (`T1..T8`, `0 skipped`) plus `--live-docker-smoke` CLI harness.
8. `coding-logs/2026-12-31-22-30-00 Coding Log (w3-s1a-canal-node-dockerfiles).md` — this log.

All protected lockfiles (`services/auth/package-lock.json`, `services/scada-gate-control/package-lock.json`, `services/scada-gate-control-web/package-lock.json`), service manifests, service `src/`, docs, CI workflows, and sibling services remained untouched.

---

## 3. Verification & Live OrbStack `linux/amd64` Smoke Results

- **TDD RED:** Initial `pytest -q tests/dev/test_w3_s1a_canal_node_dockerfiles.py` failed as expected (`7 failed, 1 passed`) before authoring Dockerfiles and `.dockerignore` files.
- **Live OrbStack `linux/amd64` Build + Air-Gapped (`--network none`, `--read-only`) Smoke (`python3 tests/dev/test_w3_s1a_canal_node_dockerfiles.py --live-docker-smoke`):**
  - `auth`: `sha256:0015b2b621600d1061165d780b41bbb633f0a8d1e6f14b2e707979a63b91076e` — `linux/amd64`, `uid=10001`, `gid=10001`, `0` baked secrets/env/certs, empty-env fail-closed on `DATABASE_URL`, loopback-env fail-closed on `Database connection failed`, non-dangling `@munbon/shared/package.json` symlink + native `linux-x64` `bcrypt.hashSync` + `/health/live` `HEALTHCHECK` exit `0`.
  - `scada-gate-control`: `sha256:c54ebb15e82994609d17cfbbf85f38d56513041981ff0e0a74fe5416b06b5971` — `linux/amd64`, `uid=10001`, `gid=10001`, `0` baked secrets/env/certs, empty-env fail-closed on `MODBUS_HOST`, default `ALLOW_IN_MEMORY_AUDIT=false` fail-closed on missing `DATABASE_URL`, loopback dark-mode boot serving `HEALTHCHECK` (`/health`) exit `0`, `GET /ready` `200 ready`, `POST /internal/v1/command-intents/validate` `503` (dark), `GET /api/sites` `401`.
  - `scada-gate-control-web`: `sha256:e9f7150f3cf30bf4ef01a3cf6ba7810f81ccde7f78815ae8e2ac6ad76cdd6459` — `linux/amd64`, `uid=10001`, `gid=10001`, `0` baked secrets/env/certs, `--read-only --tmpfs /tmp --tmpfs /app/.next/cache:uid=10001,gid=10001,mode=0750` boot serving `HEALTHCHECK` (`/login`) exit `0`, `GET /login` `200`, unauthed `POST /api/scada/gates/waste-way/command-level` `401`, Bearer-authed `POST /api/scada/gates/waste-way/command-level` `503` with `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`, writable `/app/.next/cache`.
  - **Cleanup Verified:** All temporary containers and all 3 built ephemeral images removed cleanly; post-run `docker images` confirmed `no-leftover-images`.
- **Lint & Test Gates (post-R1 fixes):**
  - `ruff check --no-cache tests/dev/test_w3_s1a_canal_node_dockerfiles.py`: `All checks passed!`
  - `ruff format --check --no-cache tests/dev/test_w3_s1a_canal_node_dockerfiles.py`: `1 file already formatted`
  - `pytest -q tests/dev/test_w3_s1a_canal_node_dockerfiles.py` (**3 consecutive runs**): `8 passed in 12.47s`, `8 passed in 12.49s`, `8 passed in 12.45s` (`0 skipped`).
  - `pytest -q tests/planning/test_repo_hygiene_manifest.py`: `14 passed in 8.07s`.

---

## 4. `g2-agy-qcheck` Provenance & Dispositions

- **R1 Tier 1 (Empirical — `g2-agy-check`, fresh read-only `research` `inherit`, `550fc3b1-e244-4bf8-bbef-fc3ac30fad19`, `COMPLETE`):**
  - Verdict: **`LAND`** (`0C, 0H, 3M, 2L`; zero findings in all 6 Dockerfiles/`.dockerignore` files).
  - Findings (all 5 accepted and fixed in one batch):
    - `M-1`: Replace `test_t06` `disk == HEAD` check with durable manifest/lockfile contract assertions.
    - `M-2`: Fix `_is_ignored` `**/.../**` handling and add standalone assertion in `test_t05`.
    - `M-3`: Wrap each `runner(...)` call inside `_cleanup_docker_resources` in `try/except` and verify with `TimeoutExpired` in `test_t08`.
    - `L-1`: Add Bearer-authed `503` + security-headers probe to `_smoke_scada_gate_control_web_image`.
    - `L-2`: Format test file with `ruff format`.
- **R1 Tier 2 (Semantic):**
  - Primary route attempted: fresh read-only `codex exec` (`gpt-6.3-astra`, `high`, `thread_id: 01a2cccd-23b0-78f3-8768-d1650a4491b5`).
  - Outage diagnostic: `turn.failed` — ChatGPT Codex usage limit hit (`try again at Jan 1st, 2027 2:11 AM`).
  - Automatic fallback: fresh read-only `research` subagent on `Gemini Carbon (High)` (`0fa3a782-56d5-4b5f-a926-04785d463653`, `COMPLETE`).
  - Model-family & assurance note: Same-family Gemini fallback (`Gemini Carbon (High)` vs Gemini implementer; not cross-family independent; satisfied under standing owner fallback policy after confirmed Codex outage).
  - Verdict: **`LAND`** (`0C, 0H, 2M, 2L`; zero findings in all 6 Dockerfiles/`.dockerignore` files).
  - Findings (all 4 accepted and fixed in the same batch):
    - `M-1` (merged with Tier 1 `M-2`): Compile BuildKit globs so single `*` never crosses `/`, verified in `test_t05`.
    - `M-2`: Parse both `ENV K=V` and two-arg `ENV K V` via `shlex.split` and check forbidden/public env vars across all stages + inline `RUN` assignments in `test_t03`.
    - `L-3`: Assert `USER 10001:10001` is the sole final `USER` before `CMD` with zero `RUN` after `USER` in `test_t03`.
    - `L-4`: Guard `DOCKER_CONTEXT` and non-empty `unix://` authority in `_assert_local_docker_host`, verified in `test_t08`.
- **R2 Confirm (Scoped to R1->R2 fix batch — `g2-agy-check`, fresh read-only `research` `inherit`, `30a0ec73-235b-4e1f-9e91-cc97c20c16da`, `COMPLETE`):**
  - Verdict: **`LAND`** (`0C, 0H, 0M, 0L` — `No findings`).

---

## 5. Commit, Base-Pinned Security Gates & Worktree Custody

- Local commit created on `feat/w3-s1a-canal-node-dockerfiles` after R2 `LAND`.
- All 4 base-pinned security gates (`ci_gate.py diff pull_request`, `ci_gate.py diff push`, `ci_gate.py full-tree pull_request`, `scan_tracked_secrets.py --mode range`) executed against base `27900e96c3375ac6d862a46fefabb62de347b518` and verified clean in the final owner report.
- **Worktree Custody:** Clean worktree `/private/tmp/munbon2-backend-w3-s1a` (`feat/w3-s1a-canal-node-dockerfiles`) retained for owner review. **STOPPED before push, PR creation, or merge** awaiting explicit owner authorization.
