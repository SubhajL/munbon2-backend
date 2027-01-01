# syntax=docker/dockerfile:1.7@sha256:a57df69d0ea827fb7266491f2813635de6f17269be881f696fbfdf2d83dda33e

# Scheduled dashboard screenshot + email-only notifier image (no HTTP server).
# Uses the immutable multi-arch OCI index digest for node:22-bookworm-slim (linux/amd64
# manifest sha256:3f85f6ebae3420802287ac84c5d8f12390b5b594d1348c23940151ea59a2e3e6),
# satisfying package.json engines.node >=18 <23.
FROM node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS builder

ENV PUPPETEER_SKIP_CHROMIUM_DOWNLOAD=true \
    PUPPETEER_SKIP_DOWNLOAD=true

WORKDIR /build

COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts

COPY tsconfig.json ./
COPY scripts/build-clean.mjs ./scripts/build-clean.mjs
COPY src ./src

# Atomic clean email build validating the exact 12-file email-only JS manifest.
RUN npm run build

FROM node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS prod-deps

ENV PUPPETEER_SKIP_CHROMIUM_DOWNLOAD=true \
    PUPPETEER_SKIP_DOWNLOAD=true

WORKDIR /prod

COPY package.json package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts

FROM node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS runtime

ENV NODE_ENV=production \
    HOME=/tmp \
    TZ=Asia/Bangkok \
    RUN_IMMEDIATELY=false \
    PUPPETEER_SKIP_CHROMIUM_DOWNLOAD=true \
    PUPPETEER_SKIP_DOWNLOAD=true \
    PUPPETEER_EXECUTABLE_PATH=/usr/bin/chromium \
    XDG_CACHE_HOME=/tmp/.cache \
    XDG_CONFIG_HOME=/tmp/.config \
    DBUS_SESSION_BUS_ADDRESS=/dev/null

# Install system Chromium, Latin + Thai fonts for dashboard charts, CA certs, and tini
# (PID 1 reaper for Chromium child processes). Keep setuid `chromium-sandbox` uninstalled so
# no setuid-root escalation helper is baked into the image. Note: tracked src/screenshot.ts
# currently launches Chromium with --no-sandbox --disable-setuid-sandbox for unprivileged
# UID 10001 containers without CAP_SYS_ADMIN; re-enabling internal renderer userns/seccomp
# sandboxing requires a separate authorized src/screenshot.ts + Compose seccomp slice.
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates \
    chromium \
    fonts-liberation \
    fonts-thai-tlwg \
    tini \
 && rm -rf /var/lib/apt/lists/* \
 && test -x /usr/bin/chromium \
 && test -x /usr/bin/tini \
 && test ! -e /usr/lib/chromium/chrome-sandbox \
 && groupadd --gid 10001 --system munbon \
 && useradd --uid 10001 --gid 10001 --system --no-create-home --shell /usr/sbin/nologin munbon \
 && mkdir -p /app \
 && chown root:root /app \
 && chmod 0755 /app

WORKDIR /app

COPY --from=prod-deps --chown=root:root /prod/package.json /app/package.json
COPY --from=prod-deps --chown=root:root /prod/node_modules /app/node_modules
COPY --from=builder --chown=root:root /build/dist /app/dist

USER 10001:10001

# Verify inert import of the compiled email-only entrypoint as UID 10001.
RUN node -e "const m = require('/app/dist/index.js'); if (typeof m.main !== 'function' || typeof m.loadConfig !== 'function' || typeof m.createReportScheduler !== 'function') throw new Error('missing expected exports');"

# Background scheduler only: no HTTP server or exposed port.
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["node", "dist/index.js"]
