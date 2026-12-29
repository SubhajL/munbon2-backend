# canal-control-api — Python Canal Modular Monolith

**Python 3.11** · Offline PEP 517/660 package (`munbon-canal-control-api`) · **Extends [../../CLAUDE.md](../../CLAUDE.md)**

## Purpose
Composition-first modular monolith host composing `munbon_canal.flow`, `munbon_canal.scheduler`, `munbon_canal.ros_gis`, and `munbon_canal.bff` on `packages/water-planning-core` (`W2-S1f`).

## Commands
```bash
python3.11 -m venv /tmp/canal-venv && source /tmp/canal-venv/bin/activate
pip install -r requirements-dev.txt
pip install --no-index --no-build-isolation --no-deps ../../packages/water-planning-core
pip install --no-index --no-build-isolation --no-deps ../ros-gis-integration
pip install --no-index --no-build-isolation --no-deps ../bff-water-planning
pip install --no-index --no-build-isolation --no-deps ../flow-monitoring
pip install --no-index --no-build-isolation --no-deps ../scheduler
pip install --no-index --no-build-isolation --no-deps .
python -m pip check
python -m pytest -q tests/unit
```

### Runtime & Migration Entrypoints
```bash
# Lazy side-effect-free ASGI host (zero import-time env/DB/logging/Prometheus mutation)
uvicorn canal_control_api.main:create_runtime_app --factory
uvicorn canal_control_api.main:app

# Unified 4-domain migration CLI (zero implicit dotenv loading)
python -m canal_control_api.migrations status
python -m canal_control_api.migrations apply-all
python -m canal_control_api.migrations verify-timescale
python -m canal_control_api.migrations provision-timescale
```

## Composition Contract (`W2-S1f`)
- **Mounts:** `/flow`, `/scheduler`, `/ros-gis`, `/bff`. Root docs (`/docs`, `/redoc`, `/openapi.json`) are disabled outside `environment=development`.
- **Internal Transport:** Host-pinned zero-socket `InternalASGITransport` routes `http://flow.internal`, `http://scheduler.internal`, and `http://ros-gis.internal` in-process with `follow_redirects=False`, static URL-free `ConnectError` messages, and `raise_app_exceptions=False`.
- **Lifespan:** Sequential dependency-ordered startup (`flow` → `scheduler` → `ros_gis` → `bff`), independent reverse teardown (`bff` → `ros_gis` → `scheduler` → `flow` → close borrowed transports), and fail-closed guards against concurrent double-entry and post-shutdown re-entry.
- **Health & Readiness:**
  - `GET /health` — process liveness only (never probes DB/Redis).
  - `GET /ready` — zero-HTTP concurrent local readiness across all 4 domains with per-domain timeouts, BFF Redis DB 2 ping, read-only `ros_gis.schema_migrations` / `water_planning.schema_migrations` checksum parity, and root-level `T2-M8` verification check for Flow's prediction engine.
- **Metrics:**
  - `GET /metrics` — merges host (`canal_control_api_*`), Flow, ROS-GIS (`ros_gis_integration_*`), BFF (`bff_water_planning_*`), and Scheduler metrics, emitting `canal_control_api_domain_metrics_scrape_error{domain}` (`0.0`/`1.0`) for all five labels (`host`, `flow`, `ros_gis`, `bff`, `scheduler`). Bounds Scheduler's async DB+Redis scrape (`DEFAULT_METRICS_TIMEOUT_SECONDS = 3.0`) and isolates corrupt/colliding domain metric families. BFF and ROS-GIS emit runtime-owned `*_service_info`, `*_http_requests_total`, and `*_http_request_duration_seconds` collectors using the shared zero-dep `water_planning_core.api.http_metrics.HttpMetricsMiddleware` (`W2-S2a`). Strict dual-mode auth with zero fall-through: duplicate headers rejected; `X-Munbon-Internal-Token` checked via UTF-8 constant-time `hmac.compare_digest` (`403` on mismatch); otherwise Scheduler-verified `admin` `Bearer` JWT (`401`/`403`/`503`/`502`). All responses carry `Cache-Control: no-store`.
  - `/flow/metrics` and `/scheduler/metrics` return `404` (`include_metrics_route=False`); `/bff/metrics` and `/ros-gis/metrics` remain mounted behind admin `Bearer` auth.
- **CORS, Scheduler 5xx Sanitization & Boundary:** `_RootOnlyCORSMiddleware` wraps root routes (including bare `/bff` 307/preflight and non-mounted paths) while passing mounted `<prefix>/...` traffic straight through to avoid duplicate `Access-Control-Allow-Origin` headers. `_SchedulerErrorSanitizerMiddleware` wraps the mounted `scheduler` app to replace untrusted 5xx `detail` strings (deferred B-20) with static error codes while preserving safe readiness payloads. `_SanitizedBoundaryMiddleware` emits sanitized 500 JSON (`Cache-Control: no-store`) and terminates incomplete streams cleanly.
- **BFF→Flow Sensor Health Contract (`W2-S1g`):** `munbon_canal.bff.clients.flow_monitoring_client.FlowMonitoringClient.get_flow_sensors()` calls Flow's protected `GET /api/v1/sensors/health` and strictly validates the `APIResponse` dict-list envelope (`success is True` and list of dicts). Flow keeps its locked 49 routes; backing `SensorService.get_sensor_health()` is currently a placeholder returning `[]`, so this establishes the protected S2S transport contract rather than a certified live sensor inventory.

## Guardrails (MUST / MUST NOT)
- **Implicit dotenv loading is disabled** (`env_file=None`); supply explicit env via `CanalMonolithSettings.from_env`.
- **Pre-strip ASCII control checks** apply to all Redis URLs, PostgreSQL URLs (required and optional), `FLOW_MONITORING_INTERNAL_TOKEN`, `LOG_LEVEL`, JWT claims, and optional external URLs.
- **4-domain PG/TS DSN query policy:** allow only single-valued non-empty `sslmode`, `application_name`, and `options`.
- **Redis logical DB isolation is mandatory**: `bff=2`, `flow=3`, `scheduler=4` (revocation store), `ros_gis=5`. Never share Scheduler DB `4` with any other domain.
- **GCE pool budgets** (`gce-4gb` `<= 24` connections, `gce-8gb` `<= 44`) are initial engineering ceilings; actual memory/load adequacy on GCE Linux x86-64 remains a `W2-S2` qualification gate.
- **Dark-by-default**: `GATES_API_ENABLED=false`, `CONTROL_EXECUTION_MODE=disabled`, `CONTROL_READBACK_RECONCILIATION_MODE=off`, `DAILY_REQUIREMENT_*=false`, `ROS_LEGACY_SYNC_ENABLED=false`, `BFF_LEGACY_SYNC_ENABLED=false`, `HYDRAULIC_COMMANDABILITY_APPROVAL_PATH` unset.
- **Disambiguated external ROS**: `ROS_UPSTREAM_URL` defaults to `""` and is distinct from internal `http://ros-gis.internal` routing.
