# daily-chart-notifier — scheduled dashboard report

**TypeScript 5.3 (strict) / Node 18–22 (canonical 22.x)** · Entry: `src/index.ts` (inert on import; node-cron scheduler via `createReportScheduler` / `main`) · **Extends [../../CLAUDE.md](../../CLAUDE.md)** · `@munbon/daily-chart-notifier` (PROPRIETARY)

## Purpose
Current status: [Development completion register](../../docs/development/DEVELOPMENT_COMPLETION_REGISTER.md). Tracked TypeScript email is the source-of-truth channel, explicitly approved on 2026-11-02.

Schedules daily (13:00 Asia/Bangkok): captures Puppeteer screenshots, fetches a byte-bounded timestamp-aware last-24-hour PM2 log window over SSH with explicit `complete` / `truncated` / `unavailable` coverage states, and builds an email report. **No HTTP server** (background scheduler only). No real notification is authorized by source work.

## Commands
```bash
npm ci --ignore-scripts
RUN_IMMEDIATELY=true npm run dev   # ts-node src/index.ts, run once now
npm run build                      # atomic clean build via scripts/build-clean.mjs -> dist/
npm run build:clean                # alias for atomic clean build
npm start                          # node dist/index.js
npm test                           # vitest run (src/**/*.spec.ts)
npm run test:coverage              # vitest run --coverage (@vitest/coverage-v8)
npm run test:artifact              # node --test test/artifact/build-parity.test.mjs
npm run test:integration           # vitest run --config vitest.integration.config.ts (real loopback Chrome/HTTP/SSH/SMTP)
npm run type-check                 # tsc -p tsconfig.typecheck.json --noEmit (covers src/ and test/)
npm run lint                       # eslint src test --ext .ts
npm run format:check               # prettier --check "src/**/*.ts" "test/**/*.ts"
```

## Structure (`src/`)
`index.ts` (inert exports + `require.main === module` guard), `scheduler.ts` (`DAILY_CRON_SCHEDULE`, `createReportScheduler`, `main`), `config.ts` (`loadConfig`, `ConfigError`), `runner.ts` (`runDailyJob`), `screenshot.ts` (Puppeteer 1920x1080 full-page, `headless: "new"`), `log-window.ts` (`parsePm2LogTimestamp`, `parsePm2LogWindow`, `formatLogAttachmentBanner`), `log-fetcher.ts` (ssh2 byte-bounded `tail -c`, pre-transport path/limit validation), `email.ts` (`renderReport`, `buildEmailHtml`, `sendEmail`), `utils/{logger,time,temp}.ts` (aware-instant UTC/Bangkok helpers, temp workspace).

## Tests
- Unit tests: Vitest (`vitest.config.ts`, `include: src/**/*.spec.ts`, v8 coverage). Run `npm test` under both `TZ=UTC` and `TZ=Asia/Bangkok`.
- Artifact parity: `npm run test:artifact` verifies clean atomic build removes stale files, emits only source-owned email files, keeps `dist/index.js` inert on import, and checks declared package scripts resolve local tooling.
- Integration tests: `npm run test:integration` runs real local Chrome (`PUPPETEER_EXECUTABLE_PATH`), loopback HTTP dashboards, loopback `ssh2` server, and loopback TCP SMTP sink. Fails closed (`BLOCKED`) when no Chrome binary is present.

## Config / Env
- Required: `SMTP_USER`, `SMTP_PASS`, `EMAIL_TO`, `SSH_HOST`, `SSH_USER`, `SSH_KEY_PATH`, `DASHBOARD_MOISTURE_URL`, `DASHBOARD_WATER_LEVEL_URL`, `PM2_LOG_PATH`.
- Defaults: `SMTP_HOST`=smtp.gmail.com, `SMTP_PORT`=587, `SSH_PORT`=22, `TZ`=Asia/Bangkok, `RUN_IMMEDIATELY`=false.
- Optional: `PUPPETEER_EXECUTABLE_PATH` (explicit Chromium/Chrome binary path).

## Gotchas / Watch-outs
- **Artifact/source drift:** tracked `src/` implements email/nodemailer; the primary checkout machine may hold an **ignored local** Telegram build under `dist/`, not tracked output, and no tracked `src/telegram.ts`. Preserve that local artifact separately before running any build there — build/clean commands should run in an isolated worktree. Do not copy compiled Telegram code into source, manipulate stashes, or adopt a hidden fallback.
- `scripts/build-clean.mjs` compiles into a sibling staging directory, validates the exact emitted `.js` file manifest, and swaps `dist/` atomically with rollback on error.
- PM2 logs must carry explicit ISO/numeric offsets (`YYYY-MM-DD HH:mm:ss Z` or ISO `Z`/`±HH:MM`). Naive/ambiguous timestamps are rejected and never labeled complete 24-hour coverage.
- `services/daily-chart-notifier/Dockerfile` provides the clean email-only Node 22 build on a digest-pinned multi-arch base (locally tested on `linux/amd64`) with system Chromium, Latin/Thai fonts, `tini`, and `USER 10001:10001` (background scheduler only, zero `EXPOSE`); Chromium renderer namespace/seccomp sandbox hardening remains open under `W3-S1b-H1`; PM2 (`ecosystem.config.js`) remains available.
- The ignored local Telegram artifact is not part of the supported email runtime; do not infer a tracked runtime dependency or channel requirement from it.
