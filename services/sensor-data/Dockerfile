# syntax=docker/dockerfile:1.7@sha256:a57df69d0ea827fb7266491f2813635de6f17269be881f696fbfdf2d83dda33e

# Multi-entrypoint IoT sensor-data image (HTTP server default + SQS consumer CMD override).
# Uses the immutable multi-arch OCI index digest for node:22-bookworm-slim (linux/amd64
# manifest sha256:3f85f6ebae3420802287ac84c5d8f12390b5b594d1348c23940151ea59a2e3e6).
FROM node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS builder

WORKDIR /build

COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts

COPY tsconfig.json ./
COPY src ./src

RUN npm run build \
 && test -f /build/dist/cmd/server/main.js \
 && test -f /build/dist/cmd/consumer/main.js

# Install production dependencies from the untouched protected lockfile, then copy only the
# lockfile-resolved transitive closure of runtime-imported `dayjs` and `pm2` (currently
# declared in devDependencies while package-lock.json is in PROTECTED_LOCKFILES).
FROM node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS prod-deps

WORKDIR /prod

COPY package.json package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts

RUN --mount=from=builder,source=/build/node_modules,target=/builder_nm,readonly \
    node -e " \
      const fs = require('fs'); \
      const path = require('path'); \
      const lock = JSON.parse(fs.readFileSync('/prod/package-lock.json', 'utf8')); \
      const pkgs = lock.packages || {}; \
      const seen = new Map(); \
      const queue = [ \
        { key: 'node_modules/dayjs', required: true }, \
        { key: 'node_modules/pm2', required: true }, \
      ]; \
      function resolveDep(parentKey, depName) { \
        const parts = parentKey.split('/'); \
        for (let i = parts.length; i >= 0; i--) { \
          const prefix = i > 0 ? parts.slice(0, i).join('/') + '/' : ''; \
          const cand = prefix + 'node_modules/' + depName; \
          if (Object.prototype.hasOwnProperty.call(pkgs, cand)) return cand; \
        } \
        return null; \
      } \
      while (queue.length > 0) { \
        const { key, required } = queue.shift(); \
        if (!Object.prototype.hasOwnProperty.call(pkgs, key)) { \
          if (required) throw new Error('Missing required lockfile package: ' + key); \
          continue; \
        } \
        const entry = pkgs[key] || {}; \
        const isRequired = required && entry.optional !== true; \
        const prevRequired = seen.get(key); \
        if (prevRequired !== undefined && (prevRequired || !isRequired)) { \
          continue; \
        } \
        seen.set(key, isRequired); \
        for (const dep of Object.keys(entry.dependencies || {})) { \
          const target = resolveDep(key, dep); \
          if (!target) { \
            if (isRequired) throw new Error('Unresolved required dependency ' + dep + ' from ' + key); \
            continue; \
          } \
          queue.push({ key: target, required: isRequired }); \
        } \
        for (const dep of Object.keys(entry.optionalDependencies || {})) { \
          const target = resolveDep(key, dep); \
          if (target) queue.push({ key: target, required: false }); \
        } \
      } \
      for (const [key, isRequired] of Array.from(seen.entries()).sort(([a], [b]) => a.localeCompare(b))) { \
        const rel = key.slice('node_modules/'.length); \
        const src = path.join('/builder_nm', rel); \
        const dst = path.join('/prod/node_modules', rel); \
        if (!fs.existsSync(src)) { \
          if (isRequired) throw new Error('Missing required package in builder node_modules: ' + key); \
          continue; \
        } \
        if (fs.existsSync(dst)) continue; \
        fs.mkdirSync(path.dirname(dst), { recursive: true }); \
        fs.cpSync(src, dst, { recursive: true, verbatimSymlinks: true }); \
      } \
      require.resolve('dayjs/plugin/utc', { paths: ['/prod'] }); \
      require.resolve('dayjs/plugin/timezone', { paths: ['/prod'] }); \
      require.resolve('pm2', { paths: ['/prod'] }); \
    "

FROM node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS runtime

ENV NODE_ENV=production \
    HOME=/tmp \
    ENABLE_DUAL_WRITE=false

# Fail-closed startup validator enforcing role-specific required environment variables before
# invoking Node (preventing silent localhost/password fallbacks or empty-queue consumer loops
# while preserving IAM-based AWS credentials and PID 1 signal delivery via exec).
RUN groupadd --gid 10001 --system munbon \
 && useradd --uid 10001 --gid 10001 --system --no-create-home --shell /usr/sbin/nologin munbon \
 && mkdir -p /app \
 && chown root:root /app \
 && chmod 0755 /app \
 && cat <<'EOF' > /usr/local/bin/sensor-data-entrypoint.sh
#!/bin/sh
set -eu

is_blank() {
  [ -z "$(printf '%s' "${1:-}" | tr -d ' \t\r\n')" ]
}

require_vars() {
  missing=""
  for var_name in "$@"; do
    eval "var_val=\${$var_name:-}"
    if is_blank "$var_val"; then
      missing="${missing:+$missing, }$var_name"
    fi
  done
  if [ -n "$missing" ]; then
    printf 'CONFIG_ERROR: missing required environment variable(s): %s\n' "$missing" >&2
    exit 1
  fi
}

case "${1:-}" in
  node|*/node)
    script_arg=""
    skip_next=0
    shift_idx=0
    for arg in "$@"; do
      shift_idx=$((shift_idx + 1))
      [ "$shift_idx" -eq 1 ] && continue
      if [ "$skip_next" -eq 1 ]; then
        skip_next=0
        continue
      fi
      case "$arg" in
        -e|--eval|-p|--print|-r|--require|--import|--loader|--conditions|-C)
          skip_next=1
          ;;
        --)
          continue
          ;;
        -*)
          continue
          ;;
        *)
          script_arg="$arg"
          break
          ;;
      esac
    done
    case "$script_arg" in
      dist/cmd/server/main.js|/app/dist/cmd/server/main.js|./dist/cmd/server/main.js)
        require_vars TIMESCALE_HOST TIMESCALE_DB TIMESCALE_USER TIMESCALE_PASSWORD
        ;;
      dist/cmd/consumer/main.js|/app/dist/cmd/consumer/main.js|./dist/cmd/consumer/main.js)
        require_vars TIMESCALE_HOST TIMESCALE_DB TIMESCALE_USER TIMESCALE_PASSWORD SQS_QUEUE_URL
        if [ "${ENABLE_DUAL_WRITE:-false}" = "true" ]; then
          if is_blank "${EC2_DB_HOST:-}" && is_blank "${EC2_HOST:-}"; then
            printf 'CONFIG_ERROR: missing required environment variable(s): EC2_DB_HOST or EC2_HOST\n' >&2
            exit 1
          fi
          require_vars EC2_DB_PASSWORD
        fi
        ;;
    esac
    ;;
esac

exec "$@"
EOF
RUN sh -n /usr/local/bin/sensor-data-entrypoint.sh \
 && chown root:root /usr/local/bin/sensor-data-entrypoint.sh \
 && chmod 0555 /usr/local/bin/sensor-data-entrypoint.sh

WORKDIR /app

COPY --from=prod-deps --chown=root:root /prod/package.json /app/package.json
COPY --from=prod-deps --chown=root:root /prod/node_modules /app/node_modules
COPY --from=builder --chown=root:root /build/dist /app/dist

USER 10001:10001

RUN node --check /app/dist/cmd/server/main.js \
 && node --check /app/dist/cmd/consumer/main.js \
 && node -e "require('cors'); require('pino-pretty'); require('dayjs/plugin/utc'); require('dayjs/plugin/timezone'); require('pm2'); require('/app/dist/routes/index.js'); require('/app/dist/cmd/consumer/main.js');"

# HTTP API listens on PORT (default 3001); SQS consumer override (`node dist/cmd/consumer/main.js`)
# listens on CONSUMER_PORT (default 3004). Per-role healthchecks belong in Compose manifests.
EXPOSE 3001 3004

ENTRYPOINT ["/usr/local/bin/sensor-data-entrypoint.sh"]
CMD ["node", "dist/cmd/server/main.js"]
