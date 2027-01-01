# syntax=docker/dockerfile:1.7@sha256:a57df69d0ea827fb7266491f2813635de6f17269be881f696fbfdf2d83dda33e

# Multi-entrypoint SmartFarm Water Control image (dark-mode default-deny).
# Uses the immutable multi-arch OCI index digest for node:22-bookworm-slim (linux/amd64
# manifest sha256:3f85f6ebae3420802287ac84c5d8f12390b5b594d1348c23940151ea59a2e3e6).
FROM node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS deps

WORKDIR /build

COPY package.json package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts

FROM node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS runtime

# Canonical dark-mode default-deny image environment:
# - SMARTFARM_ALLOW_VALVE_COMMANDS=false prevents MSSQL initialization and valve actuation.
# - Control, planning, and progress crons are disabled by default (API mode retains only its
#   read-only hourly control-mode cache refresh and suppresses outbox poller/listener/cleanup).
# - ENABLE_DB_LISTENER is intentionally left unset so `scripts/listen-worker.js` retains its
#   durable outbox + LISTEN default when explicitly invoked as a worker role.
# - SMARTFARM_SKIP_DOTENV=true disables implicit .env loading.
# - SMARTFARM_HTTP_HOST=127.0.0.1 stays loopback-bound in dark mode; Compose/operators publishing
#   port 3020 across container bridges must explicitly set SMARTFARM_HTTP_HOST=0.0.0.0.
ENV NODE_ENV=production \
    HOME=/tmp \
    TZ=Asia/Bangkok \
    SMARTFARM_RUNTIME_MODE=api \
    SMARTFARM_HTTP_HOST=127.0.0.1 \
    SMARTFARM_ALLOW_VALVE_COMMANDS=false \
    SMARTFARM_SKIP_DOTENV=true \
    ENABLE_CONTROL_CRON=false \
    ENABLE_PLANNING_CRON=false \
    ENABLE_PROGRESS_CRON=false \
    ZIP_WATCH_DIR=/tmp/datauploads

# /app/logs is writable by UID 10001 for Winston production File transports (src/utils/logger.js).
# Deployments running with --read-only rootfs must mount writable tmpfs/volumes at /app/logs and /tmp.
RUN groupadd --gid 10001 --system munbon \
 && useradd --uid 10001 --gid 10001 --system --no-create-home --shell /usr/sbin/nologin munbon \
 && mkdir -p /app /app/logs \
 && chown root:root /app \
 && chmod 0755 /app \
 && chown 10001:10001 /app/logs \
 && chmod 0750 /app/logs

WORKDIR /app

COPY --from=deps --chown=root:root /build/package.json /app/package.json
COPY --from=deps --chown=root:root /build/node_modules /app/node_modules
COPY --chown=root:root src /app/src
COPY --chown=root:root scripts /app/scripts
COPY --chown=root:root config/device-mapping.json /app/config/device-mapping.json
COPY --chown=root:root public/health-dashboard.html /app/public/health-dashboard.html
COPY --chown=root:root migrations/outbox /app/migrations/outbox

USER 10001:10001

RUN node --check /app/src/index.js \
 && node --check /app/scripts/listen-worker.js \
 && node --check /app/scripts/start-smartfarm-workers.js \
 && node --check /app/scripts/run-waterlevel-listener.js \
 && node --check /app/scripts/start-zip-watcher.js \
 && node --check /app/scripts/apply-outbox-migrations.js

# API listens on PORT (default 3020). Worker/migration overrides (`node scripts/listen-worker.js`,
# `node scripts/start-smartfarm-workers.js`, `node scripts/apply-outbox-migrations.js status`)
# have no HTTP listener, so per-role healthchecks belong in Compose manifests. Note that slim
# images omit `procps` (`ps`), and multi-container workers run in separate PID namespaces.
EXPOSE 3020

CMD ["node", "src/index.js"]
