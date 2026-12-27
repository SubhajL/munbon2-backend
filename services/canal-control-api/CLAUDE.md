# canal-control-api — Python Canal Modular Monolith

**Python 3.11** · Offline PEP 517/660 package (`munbon-canal-control-api`) · **Extends [../../CLAUDE.md](../../CLAUDE.md)**

## Purpose
Composition-first modular monolith host composing `bff-water-planning`, `ros-gis-integration`, `flow-monitoring`, and `scheduler` on `packages/water-planning-core` (`W2-S1`). Slice `W2-S1a` establishes the offline package backend, converged Python 3.11 dependency closure, and fail-closed `CanalMonolithSettings` (sub-domain mounting, migration orchestration, and ASGI composition land in `W2-S1b`–`W2-S1g`).

## Commands
```bash
python3.11 -m venv /tmp/canal-venv && source /tmp/canal-venv/bin/activate
pip install -r requirements-dev.txt
pip install --no-index --no-build-isolation --no-deps ../../packages/water-planning-core
pip install --no-index --no-build-isolation --no-deps .
python -m pip check
python -m pytest -q tests/unit
```

## Guardrails (MUST / MUST NOT)
- **Implicit dotenv loading is disabled** (`env_file=None`); supply explicit env via `CanalMonolithSettings.from_env`.
- **Redis logical DB isolation is mandatory**: `bff=2`, `flow=3`, `scheduler=4` (revocation store), `ros_gis=5`. Never share Scheduler DB `4` with any other domain.
- **GCE pool budgets** (`gce-4gb` `<= 24` connections, `gce-8gb` `<= 44`) are initial engineering ceilings; actual memory/load adequacy on GCE Linux x86-64 remains a `W2-S2` qualification gate (macOS ARM64 local tests do not certify Linux x86-64 wheels or VM sizing).
- **Dark-by-default**: `GATES_API_ENABLED=false`, `CONTROL_EXECUTION_MODE=disabled`, `CONTROL_READBACK_RECONCILIATION_MODE=off`, `DAILY_REQUIREMENT_*=false`, `ROS_LEGACY_SYNC_ENABLED=false`, `BFF_LEGACY_SYNC_ENABLED=false`, `HYDRAULIC_COMMANDABILITY_APPROVAL_PATH` unset.
- **Disambiguated external ROS**: `ROS_UPSTREAM_URL` defaults to `""` and is distinct from internal `http://ros-gis.internal` routing.
