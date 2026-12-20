# Local Disposable-Database Qualification Gates (`P06-L`)

`tools/dev/qualify_disposable_databases.py` is the fail-closed local runner for
disposable-database integration suites across `munbon2-backend`. It executes
against **pre-provisioned, owner-created** local containers only; it never
creates, mutates, or deletes Docker containers, remote databases, or operator
environments.

## Guarantees

- **Candidate & Checkout Purity:** Requires exact 40-char lowercase `HEAD` SHA,
  clean tracked working tree, and zero untracked/gitignored `.env`, `.env.*`, or
  `*.env` files inside `--repo` (only git-tracked `.env.example` / `.env.template`
  files are permitted). All `git` checks strip caller `GIT_*` overrides.
- **Private Evidence Directory:** Refuses existing paths, symlinks, or paths
  overlapping `--repo`. Creates `--evidence-dir` with mode `0o700`. Child process
  `HOME`, `TMPDIR`, `COVERAGE_FILE`, and raw JUnit/Jest report files stay in an
  isolated `0o700` scratch directory outside `--evidence-dir` and are redacted
  (raw, URL-decoded, percent-encoded, XML-escaped, JSON-escaped) before
  persisting and checksumming into `SHA256SUMS`.
- **Two-Step Docker Ownership Proof:** Runs `docker container inspect` (verifying
  running state, `NetworkMode` neither `host` nor `container:*`, matching
  `owner_label_key` value, loopback-only `HostIp` on **all** published bindings,
  and exact `(HostIp, HostPort)` match for the target container port) followed by
  `docker image inspect` on `container["Image"]` (verifying pinned repository
  name + `RepoDigests` and per-target `Os/Architecture`).
- **Live Read-Only Capability Probe:** Connects via `psql --no-psqlrc -X -At`
  using `PGHOST`/`PGPORT`/`PGDATABASE`/`PGUSER` (and `PGSSLMODE` when `sslmode`
  is set in the DSN; never passing DSNs on CLI `argv`), verifying
  `current_database()`, `inet_server_addr()` in `127.0.0.0/8`, `::1`, or
  `172.16.0.0/12` (rejecting OrbStack's default `192.168.215.0/24` bridge and
  any non-local address), plus suite-specific extensions/columns:
  - `sensor`: `timescaledb` installed, non-`apache` license, `add_compression_policy` present
  - `smartfarm` / `smartfarm-preflight`: `timescaledb` installed on `sensor_db` and producer columns `moisture_surface_pct`, `moisture_deep_pct`, `level_cm` present
  - `ros` / `bff`: both `postgis` and `btree_gist` available with superuser privilege
- **Explicit Pinned Interpreters & Clean-Worktree Prerequisites:** `node_bin_dir`
  always precedes `psql`'s parent directory in `PATH` (preventing system Node
  shadowing keg-only `node@22`). Python probes check exact suite dependencies
  (including `dotenv` for `scheduler-migrations`/`ros` and `pytest_cov` for
  `flow`, without requiring `psycopg2` for `scheduler`). Node suites verify
  local `node_modules/.bin/{jest,vitest,tsc}` exists before creating
  `--evidence-dir`; run `npm ci` inside each Node service in the clean worktree
  prior to invoking the runner.
- **Zero Ambient Env Inheritance:** Strips all operator env vars (`TIMESCALE_*`,
  `POSTGRES_*`, `PG*`, `AWS_*`, `MSSQL_*`, `ADMIN_*`, `PM2_HOME`). Injects
  `SMARTFARM_SKIP_DOTENV=true` for every `smartfarm*` subprocess.
- **No Silent Skips:** JUnit XML checks top-level `<testsuite>` counts and
  descendant `<testcase>` / `<skipped>` / `<failure>` / `<error>` nodes (catching
  Vitest 1.1.0 omitting `skipped` on root `<testsuites>`). Jest JSON rejects
  zero tests, pending/todo tests, runtime suite errors, missing required spec
  basenames, and empty `assertionResults`.

## CLI

```bash
python3 tools/dev/qualify_disposable_databases.py \
  --profile /path/to/owner-approved-lab.json \
  --suite <suite> \
  --evidence-dir /path/to/fresh-private-evidence-dir \
  --repo /path/to/clean-candidate-worktree \
  --expected-commit <40-char-sha>
```

## Suite Target Roles & Database Isolation Matrix

Every mutually destructive Postgres target role **must** use its own distinct
disposable database (enforced by `load_and_validate_profile`):

| Suite | Required Target Roles | Engine / Special Requirements |
|---|---|---|
| `scheduler` | `scheduler` | Postgres; `postgres://` is canonicalized to `postgresql://` for asyncpg |
| `scheduler-migrations` | `scheduler_migrations` | Distinct empty Postgres DB; runs `apply-all` -> `rollback 0013..0001` -> `apply-all` -> `status` |
| `bff` | `bff` | PostGIS + `btree_gist` + superuser; DB name must contain `test` |
| `ros` | `ros_publication`, `ros_immutability`, `ros_dsn` | PostGIS + `btree_gist` + superuser; `ros_publication` & `ros_immutability` distinct; `ros_dsn` requires percent-encoded userinfo |
| `flow` | `flow` | Postgres; `INFLUXDB_ENABLED=false` dummy import settings; `COVERAGE_FILE` redirected to scratch |
| `scada` | `scada` | Postgres; Vitest JUnit verifies both `pg-repository.spec.ts` files ran with zero skips |
| `sensor` | `sensor` | TimescaleDB (non-`apache` license + `add_compression_policy`) + isolated `PM2_HOME` & disposable `pm2_target` |
| `smartfarm` | `sensor_db`, `config_db` | Distinct DBs; `sensor_db` requires TimescaleDB + `smartfarm_sensor_lab_schema.sql`; `config_db` requires `smartfarm_config_lab_schema.sql` |
| `smartfarm-mssql` | `mssql` | SQL Server (`linux/amd64` under Rosetta or native ARM64); uses `user_env`, `auth_env`, and safe `mssql_table` (`dbo.tb_valve_command_lab`) |
| `smartfarm-preflight` | `sensor_db`, `config_db` | Distinct DBs on IPv4 `127.0.0.1` (`preflight-smartfarm-cli.ts` passes `URL.hostname` directly to `PGHOST`); non-empty DSN auth required; runs `migrate:outbox`, `npm run build`, and `preflight:smartfarm` with discrete `TIMESCALE_*` & `CONFIG_DB_*` env vars |

> **Important:** `sensor` (`sensor_data_lab`) and `smartfarm` (`smartfarm_sensor_lab`)
> must **not** share a database (incompatible `sensor_registry` FK / `quality_score`
> schemas), and `scheduler` and `scheduler-migrations` must **not** share a database.

## Lab Profile Schema (`munbon-disposable-db-lab/v1`)

Strict key allowlists are enforced on root, `interpreters`, and each target.
Credentials and DSNs are **never** stored in the profile JSON; each target names
private environment variable(s) (`dsn_env`, or `user_env` + `auth_env` for MSSQL)
read directly from the caller's environment.

```json
{
  "schema_version": "munbon-disposable-db-lab/v1",
  "run_id": "p06l-20261220-01",
  "candidate_sha": "<40-char-sha>",
  "owner_marker": "munbon-lab-p06l-20261220-01",
  "interpreters": {
    "python_scheduler": "/abs/path/to/scheduler-venv/bin/python",
    "python_bff": "/abs/path/to/bff-venv/bin/python",
    "python_ros": "/abs/path/to/ros-venv/bin/python",
    "python_flow": "/abs/path/to/flow-venv/bin/python",
    "node_bin_dir": "/opt/homebrew/opt/node@22/bin",
    "psql": "/opt/homebrew/bin/psql",
    "docker": "/Users/<user>/.orbstack/bin/docker",
    "pm2": "/opt/homebrew/bin/pm2"
  },
  "targets": {
    "sensor": {
      "engine": "postgres",
      "container_name": "munbon-lab-ts-01",
      "owner_label_key": "munbon.lab.owner",
      "image_digest": "timescale/timescaledb-ha@sha256:<64-hex>",
      "platform": "linux/arm64",
      "host": "127.0.0.1",
      "port": 15439,
      "container_port": "5432/tcp",
      "database": "sensor_data_lab",
      "dsn_env": "LAB_SENSOR_URL",
      "pm2_home": "/private/tmp/munbon-lab-pm2-01",
      "pm2_target": "sensor-data-lab-dummy"
    }
  }
}
```

Example DSN format (placeholders only — never commit real credentials):
`postgresql://postgres:<REDACTED>@127.0.0.1:15439/sensor_data_lab`

## Lab-Only SQL Fixtures (`tools/dev/fixtures/`)

- `smartfarm_sensor_lab_schema.sql`: creates `public.moisture_readings` (including
  both `moisture_surface_pct` and `moisture_deep_pct`) and
  `public.water_level_readings` (`level_cm`) on `smartfarm_sensor_lab` prior to
  `migrate:outbox`.
- `smartfarm_config_lab_schema.sql`: creates `ros_gis_smartfarm.crop_seasons`
  (with single-active-season trigger), `ros_gis_smartfarm.daily_water_demands_baseline`
  (`DATE`, `NUMERIC(10, 2)`, `ON DELETE CASCADE`), and
  `water_control_smartfarm.plot_configurations` (with `'garden'` `CHECK`
  constraint) on `smartfarm_config_lab`.
- `smartfarm_mssql_lab_schema.sql`: creates `dbo.tb_valve_command_lab` on
  `scada_valve_lab`.

## Isolated PM2 Setup for `sensor`

Before running `--suite sensor`, create and populate a dedicated `PM2_HOME`
outside the repository and outside `~/.pm2` (the runner fails closed if
`PM2_HOME` does not already exist so it never spawns an empty daemon), and remove
that isolated daemon when tearing down the lab:

```bash
export PM2_HOME=/private/tmp/munbon-lab-pm2-01
mkdir -p "$PM2_HOME"
pm2 start /bin/sh --name sensor-data-lab-dummy -- -c 'while :; do sleep 60; done'
# After 3x lab execution completes:
pm2 kill
rm -rf /private/tmp/munbon-lab-pm2-01
```

## Isolated Docker Network Requirement

Because `services/smartfarm-water-control/src/config/disposableDbGuard.js`
accepts `inet_server_addr()` only in `127.0.0.0/8`, `::1`, or `172.16.0.0/12`,
attach disposable lab containers to a dedicated subnet such as `172.28.99.0/24`
with loopback-only port publishes (`-p 127.0.0.1:15439:5432`) and an explicit
ownership label (`--label munbon.lab.owner=<run-id>`).
