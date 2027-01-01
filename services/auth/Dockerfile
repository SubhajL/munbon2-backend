# syntax=docker/dockerfile:1.7@sha256:a57df69d0ea827fb7266491f2813635de6f17269be881f696fbfdf2d83dda33e
#
# Munbon Auth Service (linux/amd64, Node 22).
# Build from the repository root so @munbon/shared (file:../../shared/nodejs)
# resolves cleanly without modifying services/auth/package-lock.json:
#   docker build --platform linux/amd64 -f services/auth/Dockerfile -t munbon-auth .
#
# Runtime notes:
# - Entrypoint is src/index.js (package.json main); scripts.start is legacy.
# - HEALTHCHECK probes GET /health/live (200 {"status":"alive"}); readiness is
#   exposed on GET /health/ready (PostgreSQL check).
# - Read-only rootfs compatible with --read-only --tmpfs /tmp.

FROM --platform=linux/amd64 node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS builder

WORKDIR /build

COPY shared/nodejs/package.json /build/shared/nodejs/package.json
COPY shared/nodejs/src /build/shared/nodejs/src
COPY services/auth/package.json services/auth/package-lock.json /build/services/auth/

WORKDIR /build/services/auth

RUN npm ci --omit=dev --no-audit --no-fund \
 && node -e "const fs=require('fs'),bcrypt=require('bcrypt');if(require('@munbon/shared/package.json').name!=='@munbon/shared'){process.exit(1);}if(fs.realpathSync('node_modules/@munbon/shared/package.json')!=='/build/shared/nodejs/package.json'){process.exit(1);}if(!bcrypt.compareSync('smoke',bcrypt.hashSync('smoke',4))){process.exit(1);}require('express');require('pg');require('redis');require('typeorm');"

FROM --platform=linux/amd64 node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS runtime

ENV NODE_ENV=production \
    HOME=/tmp \
    HOST=0.0.0.0 \
    PORT=3001

RUN groupadd --gid 10001 --system munbon \
 && useradd --uid 10001 --gid 10001 --system --no-create-home --shell /usr/sbin/nologin munbon \
 && mkdir -p /app/services/auth /app/shared/nodejs \
 && chown -R root:root /app \
 && chmod 0755 /app /app/services /app/services/auth /app/shared /app/shared/nodejs

COPY --from=builder --chown=root:root /build/shared/nodejs /app/shared/nodejs
COPY --from=builder --chown=root:root /build/services/auth/node_modules /app/services/auth/node_modules
COPY --chown=root:root services/auth/package.json /app/services/auth/package.json
COPY --chown=root:root services/auth/src /app/services/auth/src

WORKDIR /app/services/auth
USER 10001:10001
EXPOSE 3001

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["node", "-e", "const http=require('http');const port=Number(process.env.PORT||3001);const req=http.get({host:'127.0.0.1',port,path:'/health/live',timeout:3000},(res)=>{let body='';res.on('data',(c)=>body+=c);res.on('end',()=>{try{const d=JSON.parse(body);process.exit(res.statusCode===200&&d.status==='alive'?0:1);}catch{process.exit(1);}});});req.on('error',()=>process.exit(1));req.on('timeout',()=>{req.destroy(new Error('timeout'));});"]

CMD ["node", "src/index.js"]
