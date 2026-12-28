"""Source-level wiring locks for PR 4.1 prediction persistence.

main.py cannot be imported without the settings/db chain, so these lock the
wiring the way the repo's structural guards do: by asserting the source text
carries the exact seams. A missing seam here means the runtime would silently
lack persistence (503s forever) or recreate schema outside the migration."""

from pathlib import Path

SERVICE_ROOT = Path(__file__).resolve().parents[2]
MAIN_PY = (SERVICE_ROOT / "src" / "main.py").read_text(encoding="utf-8")
RUNTIME_PY = (SERVICE_ROOT / "src" / "runtime.py").read_text(encoding="utf-8")
CONTROL_PY = (SERVICE_ROOT / "src" / "api" / "control.py").read_text(encoding="utf-8")
MIGRATIONS_DIR = SERVICE_ROOT / "migrations"


def test_lifespan_wires_migration_probed_repository():
    assert "create_app(" in MAIN_PY
    assert "create_prediction_repository_if_migrated" in RUNTIME_PY
    assert "app.state.prediction_repository" in RUNTIME_PY


def test_lifespan_never_creates_prediction_schema():
    # The ONLY schema owner is the migration runner; the demand store's
    # ensure_schema pattern must not leak into prediction persistence.
    # Check the actual prediction wiring block in runtime.py (non-empty slice).
    start = RUNTIME_PY.index("self.prediction_repository_probe =")
    end = RUNTIME_PY.index("self.hydraulic_service = HydraulicService")
    assert end > start, "prediction wiring slice must be non-empty"
    wiring_block = RUNTIME_PY[start:end]
    for forbidden in ("ensure_schema", "create_schema", "create_all", "CREATE TABLE"):
        assert forbidden not in wiring_block, (
            f"prediction wiring must not carry {forbidden!r} — the migration "
            "runner is the only schema owner"
        )
    assert "CREATE TABLE" not in MAIN_PY
    assert ".ensure_schema(" not in MAIN_PY
    assert "CREATE TABLE" not in RUNTIME_PY
    assert ".ensure_schema(" not in RUNTIME_PY
    src_root = SERVICE_ROOT / "src"
    ensure_callers = [
        p.relative_to(src_root).as_posix()
        for p in src_root.rglob("*.py")
        if "__pycache__" not in p.parts
        and ".ensure_schema(" in p.read_text(encoding="utf-8")
    ]
    assert ensure_callers == []


def test_demand_contract_migration_pair_is_tracked_and_safe():
    up = MIGRATIONS_DIR / "0003_demand_contract_tables.up.sql"
    down = MIGRATIONS_DIR / "0003_demand_contract_tables.down.sql"
    assert up.is_file() and up.stat().st_size > 0
    assert down.is_file() and down.stat().st_size > 0

    up_sql = up.read_text(encoding="utf-8")
    for table in (
        "ros_gis.demand_records",
        "ros_gis.allocation_records",
        "ros_gis.delivery_observations",
        "ros_gis.contract_idempotency_keys",
    ):
        assert table in up_sql

    down_sql = down.read_text(encoding="utf-8")
    assert "DROP SCHEMA" not in down_sql.upper()
    assert "RAISE EXCEPTION" in down_sql
    assert down_sql.index("ACCESS EXCLUSIVE") < down_sql.index("SELECT EXISTS")
    for table in (
        "ros_gis.contract_idempotency_keys",
        "ros_gis.delivery_observations",
        "ros_gis.allocation_records",
        "ros_gis.demand_records",
    ):
        assert f"DROP TABLE IF EXISTS {table}" in down_sql


def test_routes_depend_on_app_state_repository():
    assert 'getattr(request.app.state, "prediction_repository", None)' in (CONTROL_PY)
    assert '"/predictions/{prediction_run_id}"' in CONTROL_PY


def test_migration_pair_is_tracked_and_nonempty():
    up = MIGRATIONS_DIR / "0001_prediction_persistence.up.sql"
    down = MIGRATIONS_DIR / "0001_prediction_persistence.down.sql"
    assert up.is_file() and up.stat().st_size > 0
    assert down.is_file() and down.stat().st_size > 0


def test_engine_identity_v2_migration_pair_is_tracked_and_shaped():
    up = MIGRATIONS_DIR / "0002_prediction_engine_identity_v2.up.sql"
    down = MIGRATIONS_DIR / "0002_prediction_engine_identity_v2.down.sql"
    assert up.is_file() and up.stat().st_size > 0
    assert down.is_file() and down.stat().st_size > 0

    up_sql = up.read_text(encoding="utf-8")
    # Additive nullable engine columns, relaxed identity CHECK, v2-requires-engine.
    for column in (
        "engine_id",
        "semantic_contract_version",
        "build_digest",
        "engine_descriptor_content_hash",
    ):
        assert f"ADD COLUMN {column}" in up_sql, column
    assert "identity_version IN (1, 2)" in up_sql
    assert "prediction_runs_engine_fields_match_identity" in up_sql
    # No fresh table creation or create_all — 0001 owns the tables.
    assert "CREATE TABLE" not in up_sql

    down_sql = down.read_text(encoding="utf-8")
    # Down refuses to run once any identity_version=2 row exists.
    assert "identity_version = 2" in down_sql
    assert "RAISE EXCEPTION" in down_sql
    for column in (
        "engine_id",
        "semantic_contract_version",
        "build_digest",
        "engine_descriptor_content_hash",
    ):
        assert f"DROP COLUMN IF EXISTS {column}" in down_sql, column


def test_behavioral_prediction_repository_probe_reprobes_on_runtime(monkeypatch):
    import asyncio
    from pydantic import SecretStr
    from src.app_factory import create_app
    from src.config.settings import Settings
    from src.runtime import FlowRuntime

    s = Settings.from_monolith_config(
        {
            "service_name": "flow-monitoring",
            "environment": "production",
            "log_level": "INFO",
            "cors_origins": "https://app.example.com",
            "postgres_url": SecretStr("postgresql://postgres:test-password@127.0.0.1:5432/munbon"),
            "timescale_url": SecretStr("postgresql://postgres:test-password@127.0.0.1:5432/munbon_ts"),
            "redis_url": SecretStr("redis://127.0.0.1:6379/3"),
            "pg_pool_max": 4,
            "ts_pool_max": 3,
            "gates_api_enabled": False,
            "flow_monitoring_internal_auth": SecretStr("unit-test-token"),
            "commandability_approval_path": None,
        }
    )
    app = create_app(s)
    runtime: FlowRuntime = app.state.runtime
    sentinel_repo = object()
    calls = {"n": 0}

    async def _connect_all():
        return None

    async def _disconnect_all():
        return None

    async def _probe(_pool):
        calls["n"] += 1
        return None if calls["n"] == 1 else sentinel_repo

    monkeypatch.setattr(runtime.db_manager, "connect_all", _connect_all)
    monkeypatch.setattr(runtime.db_manager, "disconnect_all", _disconnect_all)
    monkeypatch.setattr(
        "src.runtime.create_prediction_repository_if_migrated", _probe
    )

    async def _exercise():
        async with runtime.lifespan(app, bind_module_globals=False):
            assert app.state.prediction_repository is None
            assert callable(app.state.prediction_repository_probe)
            assert await app.state.prediction_repository_probe() is sentinel_repo
        assert app.state.prediction_repository_probe is None
        assert app.state.prediction_repository is None

    asyncio.run(_exercise())
    assert calls["n"] == 2
