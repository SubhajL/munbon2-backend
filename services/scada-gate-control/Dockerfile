# syntax=docker/dockerfile:1.7@sha256:a57df69d0ea827fb7266491f2813635de6f17269be881f696fbfdf2d83dda33e
#
# Munbon SCADA Gate Control Service (linux/amd64, Node 22).
# Build from the repository root with the service directory as context:
#   docker build --platform linux/amd64 -t munbon-scada-gate-control services/scada-gate-control
#
# Runtime notes:
# - Dark-by-default: ALLOW_MACHINE_COMMANDS and ALLOW_IN_MEMORY_AUDIT default
#   to false; optional gate/bundle/anchor paths remain unset so startup fails
#   closed unless explicitly configured at runtime.
# - HEALTHCHECK probes GET /health (200 {"status":"healthy"}); dependency
#   readiness is exposed on GET /ready.
# - Read-only rootfs compatible with --read-only --tmpfs /tmp.

FROM --platform=linux/amd64 node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS deps

WORKDIR /deps

COPY package.json package-lock.json ./

RUN npm ci --omit=dev --no-audit --no-fund

FROM --platform=linux/amd64 node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS builder

WORKDIR /build

COPY package.json package-lock.json tsconfig.json ./

RUN npm ci --no-audit --no-fund

COPY src ./src

RUN npm run build \
 && test -s /build/dist/index.js \
 && node -e "const cfg=require('./dist/config');if(typeof cfg.loadConfig!=='function'){process.exit(1);}"

FROM --platform=linux/amd64 node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS runtime

ENV NODE_ENV=production \
    HOME=/tmp \
    HTTP_HOST=0.0.0.0 \
    PORT=3030 \
    ALLOW_MACHINE_COMMANDS=false \
    ALLOW_IN_MEMORY_AUDIT=false

RUN groupadd --gid 10001 --system munbon \
 && useradd --uid 10001 --gid 10001 --system --no-create-home --shell /usr/sbin/nologin munbon \
 && mkdir -p /app \
 && chown root:root /app \
 && chmod 0755 /app

COPY --from=deps --chown=root:root /deps/package.json /app/package.json
COPY --from=deps --chown=root:root /deps/node_modules /app/node_modules
COPY --from=builder --chown=root:root /build/dist /app/dist

WORKDIR /app
USER 10001:10001
EXPOSE 3030

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["node", "-e", "const http=require('http');const port=Number(process.env.PORT||3030);const req=http.get({host:'127.0.0.1',port,path:'/health',timeout:3000},(res)=>{let body='';res.on('data',(c)=>body+=c);res.on('end',()=>{try{const d=JSON.parse(body);process.exit(res.statusCode===200&&d.status==='healthy'?0:1);}catch{process.exit(1);}});});req.on('error',()=>process.exit(1));req.on('timeout',()=>{req.destroy(new Error('timeout'));});"]

CMD ["node", "dist/index.js"]
