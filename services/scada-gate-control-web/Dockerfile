# syntax=docker/dockerfile:1.7@sha256:a57df69d0ea827fb7266491f2813635de6f17269be881f696fbfdf2d83dda33e
#
# Munbon SCADA Gate Control Web UI (linux/amd64, Node 22, Next.js 16).
# Build from the repository root with the service directory as context:
#   docker build --platform linux/amd64 -t munbon-scada-gate-control-web services/scada-gate-control-web
#
# Runtime notes:
# - Dark-by-default: SCADA_WEB_ALLOW_OPERATOR_COMMANDS defaults to false;
#   dev escape-hatch token is never set at build or runtime.
# - Copies locked typescript package into runtime node_modules so Next.js 16
#   can load immutable next.config.ts without mutating package-lock.json.
# - Read-only rootfs compatible with:
#   --read-only --tmpfs /tmp --tmpfs /app/.next/cache:uid=10001,gid=10001,mode=0750

FROM --platform=linux/amd64 node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS deps

WORKDIR /deps

COPY package.json package-lock.json ./

RUN npm ci --omit=dev --no-audit --no-fund

FROM --platform=linux/amd64 node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS builder

WORKDIR /build

COPY package.json package-lock.json next.config.ts postcss.config.mjs tsconfig.json ./

RUN npm ci --no-audit --no-fund

COPY public ./public
COPY src ./src

RUN NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 npm run build \
 && rm -rf /build/.next/cache \
 && test -s /build/.next/BUILD_ID

FROM --platform=linux/amd64 node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS runtime

ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    HOSTNAME=0.0.0.0 \
    PORT=3000 \
    HOME=/tmp \
    SCADA_WEB_ALLOW_OPERATOR_COMMANDS=false

RUN groupadd --gid 10001 --system munbon \
 && useradd --uid 10001 --gid 10001 --system --no-create-home --shell /usr/sbin/nologin munbon \
 && mkdir -p /app \
 && chown root:root /app \
 && chmod 0755 /app

COPY --from=deps --chown=root:root /deps/package.json /app/package.json
COPY --from=deps --chown=root:root /deps/node_modules /app/node_modules
COPY --from=builder --chown=root:root /build/node_modules/typescript /app/node_modules/typescript
COPY --from=builder --chown=root:root /build/next.config.ts /app/next.config.ts
COPY --from=builder --chown=root:root /build/public /app/public
COPY --from=builder --chown=root:root /build/.next /app/.next

RUN mkdir -p /app/.next/cache \
 && chown 10001:10001 /app/.next/cache \
 && chmod 0750 /app/.next/cache

WORKDIR /app
USER 10001:10001
EXPOSE 3000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["node", "-e", "const http=require('http');const port=Number(process.env.PORT||3000);const req=http.get({host:'127.0.0.1',port,path:'/login',timeout:3000},(res)=>{res.resume();process.exit(res.statusCode===200?0:1);});req.on('error',()=>process.exit(1));req.on('timeout',()=>{req.destroy(new Error('timeout'));});"]

CMD ["node", "./node_modules/next/dist/bin/next", "start", "-H", "0.0.0.0"]
