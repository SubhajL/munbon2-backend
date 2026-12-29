# Canal Modular Monolith `LOCAL-RC-2` Harness (`W2-S2b`)

Reproducible, digest-pinned Linux x86-64 Docker Compose matrix and disposable TLS verification harness for `services/canal-control-api/`.

## Compose Files
- `docker-compose.yml` — base hardened monolith (`read_only`, `cap_drop: [ALL]`, `no-new-privileges`, UID `10001`, loopback port `127.0.0.1:${CANAL_HOST_PORT:-8000}:8000`, `PGSSLROOTCERT` CA mount, dark-by-default flags, shared image tag, and one-shot `canal-migrate` profile with inherited HTTP healthcheck disabled).
- `docker-compose.gce-4gb.yml` — `e2-medium` 4 GB profile (`POOL_PROFILE=gce-4gb`, `mem_limit: 1536m`, `--workers 1`, DB pool budget `<= 24`).
- `docker-compose.gce-8gb.yml` — `e2-standard-2` 8 GB profile (`POOL_PROFILE=gce-8gb`, `mem_limit: 3072m`, `--workers 1`, DB pool budget `<= 44`).
- `docker-compose.local-rc2.yml` — local disposable PostGIS 16 + TimescaleDB PG15 + Redis 7 with ephemeral TLS (`sslmode=verify-full` + `PGSSLROOTCERT`), no host DB/Redis ports, `ca.key` kept outside DB mount dir, Redis `requirepass` supplied via stdin (never argv), and `timescaledb` starting as `0:0` only to bridge host TLS ownership before dropping to `postgres` via `gosu`.

## Operational TLS Contract
`water_planning_core.db.postgres_dsn.parse_postgres_dsn` rejects `?sslrootcert=` as a DSN query parameter. `asyncpg` reads `PGSSLROOTCERT` (NOT `SSL_CERT_FILE`) for `sslmode=verify-ca` / `verify-full`. Keep `PGSSLROOTCERT=/run/secrets/pg-ca.crt` unless explicitly pointing to an in-image system CA bundle (the Compose bind target is fixed at `/run/secrets/pg-ca.crt:ro`).

## Usage
```bash
# Full disposable end-to-end verification (bootstraps certs/env outside repo, builds linux/amd64,
# runs idempotent migrations twice, verifies TLS/metrics/RBAC/Redis isolation/RSS/pools, tears down)
python3 ops/canal-monolith-local-rc2/local_rc2.py run-all --profile gce-4gb

# Validate Compose syntax without printing interpolated secrets
docker compose \
  -f ops/canal-monolith-local-rc2/docker-compose.yml \
  -f ops/canal-monolith-local-rc2/docker-compose.gce-8gb.yml \
  -f ops/canal-monolith-local-rc2/docker-compose.local-rc2.yml \
  --env-file /path/outside/repo/.env \
  config --quiet
```
