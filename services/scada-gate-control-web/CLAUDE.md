# scada-gate-control-web — SCADA operator UI

**Next.js 16.2.9 / React 19.2.4 / TypeScript** · App Router (`src/app/`) · **Extends [../../CLAUDE.md](../../CLAUDE.md)**

> ⚠️ **This is NOT the Next.js you know.** Next.js **16** has breaking changes vs older versions (and vs most training data) — APIs, conventions, and file structure differ. **Read the relevant guide in `node_modules/next/dist/docs/` before writing any code**, and heed deprecation notices. (This warning is also carried in the service's `AGENTS.md`.)

## Purpose
Operator web UI for `scada-gate-control`: main map, gate detail/control screens, and a `services/auth`-backed login flow. Backend-only slices live in the sibling `scada-gate-control` service.

## Commands
```bash
npm install
npm run dev            # next dev
npm run build          # next build
npm start              # next start
npm test               # vitest run
npm run typecheck      # tsc --noEmit
npm run lint           # eslint
```
Gate before PR: `npm run typecheck && npm run lint && npm test && npm run build`.

## Structure
- `src/app/` — App Router: `api/` (route handlers), `gates/` (map + gate detail/control screens), `login/`, `globals.css`.
- `public/`, `next.config.ts`, `postcss.config.mjs`, `eslint.config.mjs`.

## Tests
Vitest (`npm test`). Add colocated tests alongside components/routes.

## Integration
- Browser screens talk exclusively to same-origin Next.js App Router proxies:
  - `/api/scada/sites` (`GET`)
  - `/api/scada/gates/:id/status` (`GET`)
  - `/api/scada/gates/:id/command-level` (`POST`, default-deny unless `SCADA_WEB_ALLOW_OPERATOR_COMMANDS="true"`)
  - `/api/scada/gates/:id/horn` (`POST`, default-deny unless `SCADA_WEB_ALLOW_OPERATOR_COMMANDS="true"`)
  - `/api/read-only/gates/:id/status` (`GET`, read-only screen — unchanged)
  - `/api/auth/*` (`services/auth` login → JWT used against the backend)
- Browser SCADA requests use the same-origin route handlers. `NEXT_PUBLIC_DEV_TOKEN` is disabled when `NODE_ENV === "production"`.
- The plan authority panel talks only to the same-origin `/api/control-authority`
  route. That server route reads Scheduler applicability/grants and SCADA
  health/capability evidence via fixed paths. It never calls a SCADA command
  endpoint. Scheduler, not the web proxy, re-enforces confirmation, TOTP, RBAC,
  lifecycle state, and live capability matching.
- `SCHEDULER_URL`, `SCADA_GATE_CONTROL_URL`, and `SCADA_WEB_ALLOW_OPERATOR_COMMANDS`
  are server-only.
  Grant/renew/activate/resume fail closed on SCADA evidence; hold/revoke do not
  depend on Auth step-up or SCADA after exact confirmation.

## Gotchas / Watch-outs
- Next.js 16 + React 19 — **verify APIs against `node_modules/next/dist/docs/`**, don't assume older-Next behavior (async params, caching defaults, etc.).
- The frontend slices (map / gate detail / hardening / e2e) are **partially implemented** — confirm what exists before extending.
- `CLAUDE.md` (this file) and `AGENTS.md` coexist; keep the Next-16 warning in sync across both.
