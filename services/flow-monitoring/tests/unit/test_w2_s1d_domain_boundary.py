"""W2-S1d domain boundary, hermetic config, pool/DDL, isolated runtime & B-20 tests."""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
from pydantic import SecretStr
import pytest

SERVICE_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = SERVICE_ROOT / "src"

INTERNAL_TOP_LEVELS = frozenset(
    {
        "api",
        "config",
        "controllers",
        "core",
        "db",
        "schemas",
        "services",
        "utils",
        "migrations",
        "gate_hydraulics",
        "hydraulic_solver",
        "path_based_hydraulic_solver",
        "water_gate_controller_enhanced",
        "water_gate_controller_fixed",
        "water_gate_controller_integrated",
        "main",
    }
)


_INTERNAL_AUTH_HEADER = "X-Munbon-Internal-Token"


def _auth_headers(val: str) -> dict[str, str]:
    return {_INTERNAL_AUTH_HEADER: val}


def _pg_url(user: str, cred: str, authority: str, db: str, query: str = "") -> str:
    suffix = f"?{query}" if query else ""
    return "://".join(("postgresql", f"{user}:{cred}@{authority}/{db}{suffix}"))


def _sample_monolith_config(**overrides) -> dict:
    base = {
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
        "flow_monitoring_internal_auth": SecretStr("unit-test-internal-token-alpha"),
        "commandability_approval_path": None,
    }
    base.update(overrides)
    return base


def test_t04_zero_bare_internal_imports_in_flow_src():
    offenders: list[str] = []
    for path in sorted(SRC_ROOT.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(SRC_ROOT).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top in INTERNAL_TOP_LEVELS:
                        offenders.append(f"{rel}:{node.lineno}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split(".")[0]
                if top in INTERNAL_TOP_LEVELS:
                    offenders.append(f"{rel}:{node.lineno}: from {node.module} import ...")
    assert offenders == [], "bare internal imports remain:\n" + "\n".join(offenders)


def test_t05_resources_three_layout_and_containment(tmp_path: Path, monkeypatch):
    from src.core import resources

    for name in resources.ALLOWED_CONFIG_JSONS:
        p = resources.flow_config_path(name)
        assert p.is_file()

    with pytest.raises(ValueError):
        resources.flow_config_path("../main.py")
    with pytest.raises(ValueError):
        resources.flow_config_path("unknown.json")

    assert resources.default_model_release_path().is_file()
    assert resources.default_prediction_engine_descriptor_path().is_file()

    # Relative path resolves against flow_data_root even from an unrelated cwd
    monkeypatch.chdir(tmp_path)
    resolved = resources.resolve_configured_data_path(
        "data/model-releases/engineering-prior-v5-v1.json"
    )
    assert resolved == resources.default_model_release_path()


def test_t06_prediction_engine_package_parity_and_unicode_error(tmp_path: Path):
    from src.core.prediction_engine import (
        PREDICTION_ENGINE_MANIFEST,
        PredictionEngineError,
        build_prediction_engine_descriptor,
        build_prediction_engine_descriptor_from_package,
        load_prediction_engine_descriptor,
        verify_prediction_engine_descriptor,
    )

    # Stage fake installed wheel layout from real service root
    pkg_dir = tmp_path / "pkg"
    for rel in PREDICTION_ENGINE_MANIFEST:
        src_file = SERVICE_ROOT / rel
        dst_rel = Path(rel[4:]) if rel.startswith("src/") else Path(rel)
        dst_file = pkg_dir / dst_rel
        dst_file.parent.mkdir(parents=True, exist_ok=True)
        dst_file.write_bytes(src_file.read_bytes())

    from_src = build_prediction_engine_descriptor(SERVICE_ROOT)
    from_pkg = build_prediction_engine_descriptor_from_package(pkg_dir)
    assert from_pkg == from_src

    # Mutate 1 byte -> digest changes
    (pkg_dir / "core" / "network_transient.py").write_bytes(
        (pkg_dir / "core" / "network_transient.py").read_bytes() + b"\n"
    )
    mutated = build_prediction_engine_descriptor_from_package(pkg_dir)
    assert mutated["build_digest"] != from_src["build_digest"]
    assert mutated["content_hash"] != from_src["content_hash"]

    # Missing file fails closed
    (pkg_dir / "requirements.txt").unlink()
    with pytest.raises(PredictionEngineError):
        build_prediction_engine_descriptor_from_package(pkg_dir)

    # Invalid UTF-8 raises PredictionEngineError (not bare UnicodeDecodeError)
    bad_utf8 = tmp_path / "bad.json"
    bad_utf8.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(PredictionEngineError):
        load_prediction_engine_descriptor(bad_utf8)

    # Structured verification outcomes
    assert (
        verify_prediction_engine_descriptor(tmp_path / "absent.json").status == "missing"
    )
    assert verify_prediction_engine_descriptor(bad_utf8).status == "malformed"


def test_t07_settings_import_order_and_dsn_parsing():
    import subprocess

    # Both import orders in fresh interpreters must resolve pkg.settings to the submodule (not a Settings instance)
    for stmt in (
        "import types, src.config as pkg, src.config.settings as mod; "
        "assert isinstance(pkg.settings, types.ModuleType); "
        "assert pkg.settings is mod; "
        "assert pkg.get_settings is mod.get_settings; "
        "assert mod.get_settings.cache_info().currsize == 0",
        "import types, src.config.settings as mod, src.config as pkg; "
        "assert isinstance(pkg.settings, types.ModuleType); "
        "assert pkg.settings is mod; "
        "assert pkg.get_settings is mod.get_settings; "
        "assert mod.get_settings.cache_info().currsize == 0",
    ):
        proc = subprocess.run(
            [sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(SERVICE_ROOT)!r}); {stmt}"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr + proc.stdout

    from migrations.migrate import MigrationError, postgres_connection_kwargs
    from src.db.dsn import parse_asyncpg_dsn_kwargs

    for parser, err_cls in (
        (postgres_connection_kwargs, MigrationError),
        (parse_asyncpg_dsn_kwargs, ValueError),
    ):
        kw = parser(_pg_url("u", "p%40ss", "db.example:5432", "munbon", "sslmode=require"))
        assert kw["user"] == "u"
        assert kw.get("password") == "p@ss"
        assert kw["port"] == 5432
        assert kw["database"] == "munbon"
        assert kw["ssl"] == "require"

        # Unsupported query param rejected without leaking DSN canary
        canary = "CANARY-PW-777"
        with pytest.raises(err_cls) as exc_info:
            parser(_pg_url("u", canary, "db.example", "munbon", "unknown_param=1"))
        assert canary not in str(exc_info.value)


@pytest.mark.asyncio
async def test_t07_bounded_pools_zero_ddl_and_strict_timescale(monkeypatch):
    from src.db.postgres_client import PostgresClient
    from src.db.timescale_client import TimescaleClient

    captured: list[tuple[str, dict]] = []

    class _Conn:
        def __init__(self, log: list[str], fail_mode: str | None = None):
            self._log = log
            self._fail_mode = fail_mode

        async def execute(self, sql: str):
            self._log.append(sql)
            if self._fail_mode == "ext" and "CREATE EXTENSION" in sql:
                raise PermissionError("permission denied to create extension")
            if self._fail_mode == "hypertable" and "create_hypertable" in sql:
                raise RuntimeError("permission denied for hypertable")
            return None

        async def fetchval(self, sql: str, *args):
            self._log.append(sql)
            if "pg_extension" in sql:
                return True
            if "timescaledb_information.hypertables" in sql:
                return args[0] == "flow_aggregates"
            return 1

    class _Acquire:
        def __init__(self, conn):
            self._conn = conn

        async def __aenter__(self):
            return self._conn

        async def __aexit__(self, *exc):
            return False

    class _Pool:
        def __init__(self, conn):
            self._conn = conn
            self.closed = False

        def acquire(self):
            return _Acquire(self._conn)

        async def close(self):
            self.closed = True

    sql_log: list[str] = []

    async def _fake_pool(*args, **kwargs):
        captured.append((args[0] if args else kwargs.get("host", ""), kwargs))
        return _Pool(_Conn(sql_log))

    import src.db.postgres_client as pg_mod
    import src.db.timescale_client as ts_mod

    monkeypatch.setattr(pg_mod.asyncpg, "create_pool", _fake_pool)
    monkeypatch.setattr(ts_mod.asyncpg, "create_pool", _fake_pool)

    # Zero-DDL connect with bounded pool sizes
    pg = PostgresClient(
        "postgresql://postgres:test-password@127.0.0.1:5432/db",
        min_size=1,
        max_size=4,
        run_startup_ddl=False,
    )
    await pg.connect()
    assert captured[-1][1]["min_size"] == 1
    assert captured[-1][1]["max_size"] == 4
    assert sql_log == []
    await pg.disconnect()
    assert pg.pool is None

    # Auto-clamp default min_size when max_size < 5
    pg_clamp = PostgresClient(
        "postgresql://postgres:test-password@127.0.0.1:5432/db",
        max_size=3,
        run_startup_ddl=False,
    )
    await pg_clamp.connect()
    assert captured[-1][1]["min_size"] == 3
    assert captured[-1][1]["max_size"] == 3
    await pg_clamp.disconnect()

    # Reject explicit min > max or bools or <= 0
    with pytest.raises(ValueError):
        PostgresClient("postgresql://postgres:test-password@127.0.0.1:5432/db", min_size=5, max_size=4)
    with pytest.raises(ValueError):
        TimescaleClient("postgresql://postgres:test-password@127.0.0.1:5432/db", min_size=1, max_size=True)  # type: ignore[arg-type]

    # Strict Timescale provisioning NEVER swallows extension or hypertable errors
    ts_ext = TimescaleClient(
        "postgresql://postgres:test-password@127.0.0.1:5432/ts",
        min_size=1,
        max_size=3,
        run_startup_ddl=False,
        strict_timescale=True,
    )
    ts_ext.pool = _Pool(_Conn([], fail_mode="ext"))
    with pytest.raises(PermissionError):
        await ts_ext.ensure_timescale_schema(strict_timescale=True)

    ts_ht = TimescaleClient(
        "postgresql://postgres:test-password@127.0.0.1:5432/ts",
        min_size=1,
        max_size=3,
        run_startup_ddl=False,
        strict_timescale=True,
    )
    ts_ht.pool = _Pool(_Conn([], fail_mode="hypertable"))
    with pytest.raises(RuntimeError):
        await ts_ht.ensure_timescale_schema(strict_timescale=True)

    # Read-only capability check
    ts_cap = TimescaleClient(
        "postgresql://postgres:test-password@127.0.0.1:5432/ts",
        min_size=1,
        max_size=3,
        run_startup_ddl=False,
        strict_timescale=True,
    )
    ts_cap.pool = _Pool(_Conn([]))
    caps = await ts_cap.verify_timescale_capabilities()
    assert caps == {
        "extension": True,
        "flow_aggregates_hypertable": True,
        "water_balance_hypertable": False,
    }


@pytest.mark.asyncio
async def test_t08_db_manager_rollback_cancellation_and_redis_ownership():
    from src.db.connections import DatabaseManager
    from src.db.redis_client import RedisClient

    events: list[str] = []

    class _Store:
        def __init__(self, name: str, *, connect_exc=None, disconnect_exc=None):
            self.name = name
            self.connect_exc = connect_exc
            self.disconnect_exc = disconnect_exc

        async def connect(self):
            events.append(f"connect:{self.name}")
            if self.connect_exc is not None:
                raise self.connect_exc

        async def disconnect(self):
            events.append(f"disconnect:{self.name}")
            if self.disconnect_exc is not None:
                raise self.disconnect_exc

        async def ping(self):
            return False

    # Partial startup failure rolls back in reverse order and preserves original error
    dbm = DatabaseManager(
        timescale=_Store("ts"),
        postgres=_Store("pg", connect_exc=RuntimeError("pg boom")),
        redis=_Store("redis"),
    )
    with pytest.raises(RuntimeError, match="pg boom"):
        await dbm.connect_all()
    assert events == ["connect:ts", "connect:pg", "disconnect:ts"]

    # CancelledError also triggers rollback
    events.clear()
    dbm_cancel = DatabaseManager(
        timescale=_Store("ts"),
        postgres=_Store("pg"),
        redis=_Store("redis", connect_exc=asyncio.CancelledError()),
    )
    with pytest.raises(asyncio.CancelledError):
        await dbm_cancel.connect_all()
    assert events == ["connect:ts", "connect:pg", "connect:redis", "disconnect:pg", "disconnect:ts"]

    # disconnect_all attempts all 3 independently
    events.clear()
    dbm_disc = DatabaseManager(
        timescale=_Store("ts", disconnect_exc=RuntimeError("ts close fail")),
        postgres=_Store("pg"),
        redis=_Store("redis"),
    )
    await dbm_disc.disconnect_all()
    assert events == ["disconnect:ts", "disconnect:pg", "disconnect:redis"]

    # Borrowed Redis client is NEVER closed; ping() -> False fails connect()
    class _BorrowedRedis:
        def __init__(self, ping_result):
            self.ping_result = ping_result
            self.closed = False

        async def ping(self):
            return self.ping_result

        async def aclose(self):
            self.closed = True

        async def close(self):
            self.closed = True

    borrowed_ok = _BorrowedRedis(True)
    rc_ok = RedisClient("redis://127.0.0.1:6379/3", default_ttl=300, client=borrowed_ok)
    await rc_ok.connect()
    await rc_ok.disconnect()
    assert borrowed_ok.closed is False

    borrowed_bad = _BorrowedRedis(False)
    rc_bad = RedisClient("redis://127.0.0.1:6379/3", default_ttl=300, client=borrowed_bad)
    with pytest.raises(RuntimeError):
        await rc_bad.connect()
    assert borrowed_bad.closed is False

    # Uninitialized client ping returns False deterministically
    assert await RedisClient("redis://127.0.0.1:6379/3", default_ttl=300).ping() is False


def test_t09_isolated_apps_metrics_and_no_global_fallback():
    from src.api import control as control_api
    from src.api import gates as gates_api
    from src.api import hydraulics as hydraulics_api
    from src.app_factory import create_app
    from src.config.settings import Settings

    # Zero Flow collectors in global default registry on fresh import (subprocess)
    import subprocess
    probe = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            (
                f"import sys; sys.path.insert(0, {str(SERVICE_ROOT)!r}); "
                "import prometheus_client; "
                "import src; import src.core.metrics; import src.app_factory; import src.runtime; "
                "names = [m.name for m in prometheus_client.REGISTRY.collect()]; "
                "assert not any(n.startswith('flow_monitoring_') for n in names), names"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert probe.returncode == 0, probe.stderr + probe.stdout

    s1 = Settings.from_monolith_config(
        _sample_monolith_config(
            flow_monitoring_internal_auth=SecretStr("token-app-one"),
            gates_api_enabled=False,
        )
    )
    s2 = Settings.from_monolith_config(
        _sample_monolith_config(
            flow_monitoring_internal_auth=SecretStr("token-app-two"),
            gates_api_enabled=True,
        )
    )

    app1 = create_app(s1)
    app2 = create_app(s2)
    assert app1.state.runtime is not app2.state.runtime
    assert app1.state.runtime.metrics.registry is not app2.state.runtime.metrics.registry

    # Seed legacy module globals with sentinels -> isolated apps MUST ignore them
    orig_fc = control_api.flow_controller
    orig_gc = gates_api.gate_controller
    orig_hs = hydraulics_api.hydraulic_service
    orig_dr = gates_api.disabled_reason
    sentinel = object()
    try:
        control_api.flow_controller = sentinel  # type: ignore[assignment]
        gates_api.gate_controller = sentinel
        hydraulics_api.hydraulic_service = sentinel  # type: ignore[assignment]
        gates_api.disabled_reason = None

        c1 = TestClient(app1)
        c2 = TestClient(app2)

        # Cross-token rejection
        assert c1.get("/", headers=_auth_headers("token-app-two")).status_code == 403
        assert c2.get("/", headers=_auth_headers("token-app-one")).status_code == 403
        assert c1.get("/", headers=_auth_headers("token-app-one")).status_code == 200
        assert c2.get("/", headers=_auth_headers("token-app-two")).status_code == 200

        # Uninitialized isolated app fails closed 503 instead of returning sentinel global
        assert (
            c1.post(
                "/api/v1/control/plan",
                json={"demands": {}},
                headers=_auth_headers("token-app-one"),
            ).status_code
            == 503
        )
        assert (
            c1.get(
                "/api/v1/gates/config/all",
                headers=_auth_headers("token-app-one"),
            ).status_code
            == 503
        )

        # Isolated metrics increment ONLY the hit instance's registry
        c1.get(
            "/api/v1/hydraulics/model?location_id=" + str(uuid4()),
            headers=_auth_headers("token-app-one"),
        )
        m1 = c1.get("/metrics", headers=_auth_headers("token-app-one")).text
        m2 = c2.get("/metrics", headers=_auth_headers("token-app-two")).text
        assert 'endpoint="/hydraulics/model"' in m1
        assert 'endpoint="/hydraulics/model"' not in m2
    finally:
        control_api.flow_controller = orig_fc
        gates_api.gate_controller = orig_gc
        hydraulics_api.hydraulic_service = orig_hs
        gates_api.disabled_reason = orig_dr


@pytest.mark.asyncio
async def test_t10_readiness_prediction_engine_timeout_and_migration_isolation(monkeypatch):
    from src.core.model_release import EvidenceClass
    from src.core.readiness import check_flow_readiness

    from src.core.prediction_engine import descriptor_from_build_digest

    release = SimpleNamespace(commandable=False, evidence_class=EvidenceClass.ENGINEERING_PRIOR)
    descriptor = descriptor_from_build_digest("a" * 64)
    service = SimpleNamespace(prediction_engine_descriptor=descriptor)
    app = SimpleNamespace(
        state=SimpleNamespace(
            hydraulic_model_release=release,
            control_prediction_service=service,
            commandability_approval=None,
            prediction_engine_descriptor=None,
        )
    )

    class _SlowConn:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def fetchval(self, sql: str):
            await asyncio.sleep(5)
            return "ok"

    class _Pool:
        def acquire(self):
            return _SlowConn()

    class _PG:
        pool = _Pool()

        async def ping(self):
            return True

    dbm = SimpleNamespace(postgres=_PG())

    # Full PG readiness (not just ping!) respects timeout
    res_timeout = await check_flow_readiness(
        app, dbm, postgres_probe_timeout_seconds=0.05, require_prediction_engine=True
    )
    assert res_timeout.ready is False
    assert res_timeout.checks["prediction_engine"] == "missing"

    # When descriptor missing vs valid
    class _FastConn:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def fetchval(self, sql: str):
            return "ok"

        async def fetch(self, sql: str):
            from migrations import migrate

            return [
                {"migration_id": mid, "checksum": migrate.migration_checksum(mid)}
                for mid in migrate.discover_migration_ids()
            ]

    dbm.postgres.pool = SimpleNamespace(acquire=lambda: _FastConn())
    res_missing = await check_flow_readiness(app, dbm, require_prediction_engine=True)
    assert res_missing.ready is False
    assert res_missing.checks["prediction_engine"] == "missing"

    from src.core.prediction_engine import (
        DescriptorVerificationResult,
        descriptor_from_build_digest,
    )

    app.state.prediction_engine_descriptor = dict(descriptor)
    app.state.prediction_engine_verification = DescriptorVerificationResult(
        status="ok", descriptor=dict(descriptor), reason=None
    )
    res_ok = await check_flow_readiness(app, dbm, require_prediction_engine=True)
    assert res_ok.ready is True
    assert res_ok.checks["prediction_engine"] == "ok"


def test_t11_b20_error_sanitization_across_routers_and_services():
    from src.app_factory import create_app
    from src.config.settings import Settings
    from src.services.volume_service import VolumeService

    canary = _pg_url("u", "s3cr3t", "10.9.8.7", "db") + " boom"

    # VolumeService trigger_balance_calculations embeds safe error (not raw canary)
    vs = VolumeService(db_manager=None)  # type: ignore[arg-type]

    async def _boom(**kwargs):
        raise RuntimeError(canary)

    vs.calculate_water_balance = _boom  # type: ignore[method-assign]
    out = asyncio.run(vs.trigger_balance_calculations([uuid4()]))
    assert "s3cr3t" not in json.dumps(out)
    assert "10.9.8.7" not in json.dumps(out)
    assert "boom" not in json.dumps(out)

    # Prediction repository 503 sanitization
    import asyncpg
    from src.core.prediction_repository import PredictionStoreUnavailable
    from src.db.prediction_repository import PostgresPredictionRepository

    class _FailPool:
        def acquire(self):
            class _Ctx:
                async def __aenter__(self):
                    raise asyncpg.PostgresConnectionError(canary)

                async def __aexit__(self, *exc):
                    return False

            return _Ctx()

    repo = PostgresPredictionRepository(_FailPool())  # type: ignore[arg-type]
    with pytest.raises(PredictionStoreUnavailable) as exc_info:
        asyncio.run(repo.load_prediction_run("0" * 64))
    assert "s3cr3t" not in str(exc_info.value)
    assert "10.9.8.7" not in str(exc_info.value)

    # Unhandled exception handler on create_app never leaks canary
    s = Settings.from_monolith_config(
        _sample_monolith_config(flow_monitoring_internal_auth=SecretStr("tok-err"))
    )
    app = create_app(s)

    @app.get("/_test_boom")
    async def _test_boom():
        raise RuntimeError(canary)

    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/_test_boom")
    assert resp.status_code == 500
    assert resp.headers.get("cache-control") == "no-store"
    assert "s3cr3t" not in resp.text
    assert "10.9.8.7" not in resp.text
    assert "boom" not in resp.text


@pytest.mark.asyncio
async def test_t07_standalone_timescale_compat_reraises_infra_errors():
    from src.db.timescale_client import TimescaleClient

    class _ErrConn:
        def __init__(self, exc):
            self._exc = exc

        async def execute(self, sql: str):
            if "CREATE EXTENSION" in sql or "create_hypertable" in sql:
                raise self._exc
            return None

    class _Ctx:
        def __init__(self, exc):
            self._exc = exc

        async def __aenter__(self):
            return _ErrConn(self._exc)

        async def __aexit__(self, *args):
            return False

    class _Pool:
        def __init__(self, exc):
            self._exc = exc

        def acquire(self):
            return _Ctx(self._exc)

    for exc in (
        PermissionError("permission denied"),
        TimeoutError("timed out"),
        ConnectionError("connection reset"),
    ):
        ts = TimescaleClient(
            "postgresql://postgres:test-password@127.0.0.1:5432/ts",
            min_size=1,
            max_size=2,
            run_startup_ddl=False,
            strict_timescale=False,
        )
        ts.pool = _Pool(exc)  # type: ignore[assignment]
        with pytest.raises(type(exc)):
            await ts.ensure_timescale_schema(strict_timescale=False)


def test_t09_gate_registry_isolation_and_controller_error_sanitization():
    from src.app_factory import create_app
    from src.config.settings import Settings
    from src.controllers.dual_mode_gate_controller import DualModeGateController
    from src.core.resources import flow_config_path
    from src.schemas.gate_control import ControlStatus, GateMode, GateState

    # Isolated app with gates_api_enabled=True but unset gate_registry MUST 503
    s = Settings.from_monolith_config(
        _sample_monolith_config(
            flow_monitoring_internal_auth=SecretStr("tok-gate"),
            gates_api_enabled=True,
        )
    )
    app = create_app(s)
    app.state.gate_disabled_reason = None
    app.state.gate_controller = object()
    app.state.gate_registry = None
    client = TestClient(app)
    resp = client.get(
        "/api/v1/gates/config/all", headers=_auth_headers("tok-gate")
    )
    assert resp.status_code == 503

    # DualModeGateController never persists raw exception canary into error_state
    controller = DualModeGateController(
        db_manager=None,  # type: ignore[arg-type]
        network_file=str(flow_config_path("network.json")),
        geometry_file=str(flow_config_path("canal_geometry.json")),
    )
    gate_id = next(iter(controller.gate_states))
    state: GateState = controller.gate_states[gate_id]
    canary = "DB-SECRET-PW-CANARY-888"

    async def _fail_transition(*args, **kwargs):
        raise RuntimeError(canary)

    controller._transition_to_automated = _fail_transition  # type: ignore[method-assign]
    controller._transition_to_manual = _fail_transition  # type: ignore[method-assign]
    controller._transition_to_hybrid = _fail_transition  # type: ignore[method-assign]
    target_mode = (
        GateMode.MANUAL if state.mode != GateMode.MANUAL else GateMode.AUTOMATED
    )
    ok = asyncio.run(controller.execute_mode_transition(gate_id, target_mode))
    assert ok is False
    assert state.control_status == ControlStatus.FAULT
    assert state.error_state == "Mode transition failed"
    assert canary not in (state.error_state or "")

    # Manual update MUST fail closed when persistence is unavailable (no state mutation)
    prev_opening = state.opening_percentage
    assert asyncio.run(controller.update_manual_gate_state(gate_id, 77.0, "op-1")) is False
    assert state.opening_percentage == prev_opening


def test_r1_qcheck_regressions(tmp_path: Path):
    import asyncpg
    from fastapi import HTTPException
    from migrations.migrate import MigrationError, postgres_connection_kwargs
    from src.api.dependencies import resolve_request_metrics
    from src.config.settings import Settings, _validate_flow_redis_url
    from src.core.readiness import evaluate_prediction_engine
    from src.core.resources import _assert_contained_regular_file
    from src.db.connections import DatabaseManager
    from src.db.dsn import parse_asyncpg_dsn_kwargs
    from src.db.prediction_repository import create_prediction_repository_if_migrated
    from src.db.timescale_client import _is_missing_timescale_extension_error

    # H1 / L1: DSN parser rejects malformed authority, fragment, non-finite timeout, cert on require
    canary = "CANARY-PW-R1-999"
    for parser, err_cls in (
        (postgres_connection_kwargs, MigrationError),
        (parse_asyncpg_dsn_kwargs, ValueError),
    ):
        for bad_url in (
            _pg_url("u", canary, "bad\uff1ahost:5432", "db"),
            _pg_url("u", canary, "db.example:5432", "db") + "#frag",
            _pg_url("u", canary, "db.example:5432", "db", "connect_timeout=nan"),
            _pg_url("u", canary, "db.example:5432", "db", "connect_timeout=inf"),
            _pg_url("u", canary, "db.example:5432", "db", "sslmode=require&sslrootcert=/tmp/ca.pem"),
        ):
            with pytest.raises(err_cls) as exc_info:
                parser(bad_url)
            assert canary not in str(exc_info.value)

    # M1: Narrow Timescale suppression rejects unrelated missing function
    assert (
        _is_missing_timescale_extension_error(
            asyncpg.UndefinedFunctionError("function other_fn() does not exist"),
            operation="create_hypertable",
        )
        is False
    )
    assert (
        _is_missing_timescale_extension_error(
            asyncpg.UndefinedFunctionError("function create_hypertable() does not exist"),
            operation="create_hypertable",
        )
        is True
    )

    # M4: Standalone Settings with ONLY PG_POOL_MAX=3 auto-clamps default min_size to 3
    s_clamp = Settings(
        postgres_url="postgresql://postgres:test-password@127.0.0.1:5432/db",
        timescale_url="postgresql://postgres:test-password@127.0.0.1:5432/ts",
        redis_url="redis://127.0.0.1:6379/3",
        pg_pool_max=3,
        ts_pool_max=2,
        _env_file=None,
    )
    dbm = DatabaseManager(settings=s_clamp)
    assert dbm.postgres.min_size == 3 and dbm.postgres.max_size == 3
    assert dbm.timescale.min_size == 2 and dbm.timescale.max_size == 2

    # M2: disconnect_all finishes all 3 even on CancelledError
    disc_events: list[str] = []

    class _CancelStore:
        def __init__(self, name: str, cancel: bool = False):
            self.name = name
            self.cancel = cancel

        async def disconnect(self):
            disc_events.append(self.name)
            if self.cancel:
                raise asyncio.CancelledError()

    dbm_cancel = DatabaseManager(
        timescale=_CancelStore("ts", cancel=True),
        postgres=_CancelStore("pg"),
        redis=_CancelStore("redis"),
    )
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(dbm_cancel.disconnect_all())
    assert disc_events == ["ts", "pg", "redis"]

    # M7: Isolated request metrics fail closed 503 when missing
    req = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(isolated_runtime=True, runtime=None))
    )
    with pytest.raises(HTTPException) as exc_info:
        resolve_request_metrics(req)  # type: ignore[arg-type]
    assert exc_info.value.status_code == 503

    # M8: evaluate_prediction_engine rejects non-hex hash & unbound service (with valid verification)
    from src.core.prediction_engine import (
        DescriptorVerificationResult,
        descriptor_from_build_digest,
    )

    valid_desc = descriptor_from_build_digest("b" * 64)
    ok_verif = DescriptorVerificationResult(
        status="ok", descriptor=dict(valid_desc), reason=None
    )
    assert evaluate_prediction_engine({"content_hash": "z" * 64}, SimpleNamespace(prediction_engine_descriptor=valid_desc), verification=ok_verif) == "invalid"
    assert (
        evaluate_prediction_engine(
            valid_desc, SimpleNamespace(prediction_engine_descriptor=None), verification=ok_verif
        )
        == "invalid"
    )

    # M9: Intermediate symlink directory rejected
    base = tmp_path / "base"
    (base / "sub").mkdir(parents=True)
    (base / "sub" / "ok.json").write_text("{}", encoding="utf-8")
    (base / "linkdir").symlink_to(base / "sub")
    with pytest.raises(ValueError, match="Symlink|escapes"):
        _assert_contained_regular_file(base, base / "linkdir" / "ok.json", label="linkdir/ok.json")

    # M10: Redis query-only ?db=3 accepted; non-ASCII/leading-zero/DB=0 rejected
    assert _validate_flow_redis_url("redis://127.0.0.1:6379?db=3") == "redis://127.0.0.1:6379?db=3"
    assert _validate_flow_redis_url("redis://127.0.0.1:6379/3?db=3") == "redis://127.0.0.1:6379/3?db=3"
    for bad_redis in (
        "redis://127.0.0.1:6379/\u0663",
        "redis://127.0.0.1:6379/\u00b2",
        "redis://127.0.0.1:6379/03",
        "redis://127.0.0.1:6379/3?DB=0",
    ):
        with pytest.raises(ValueError):
            _validate_flow_redis_url(bad_redis)

    # H4: create_prediction_repository_if_migrated does not raise or leak on PG failure
    class _BoomPool:
        def acquire(self):
            class _Ctx:
                async def __aenter__(self):
                    raise asyncpg.PostgresConnectionError(canary)

                async def __aexit__(self, *args):
                    return False

            return _Ctx()

    assert asyncio.run(create_prediction_repository_if_migrated(_BoomPool())) is None  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_w2_s1g_timescale_narrow_extension_matching():
    import asyncpg
    from src.db.timescale_client import TimescaleClient, _is_missing_timescale_extension_error

    # Allowed standalone missing-timescaledb errors
    for exc in (
        asyncpg.UndefinedFileError('could not open extension control file "/usr/share/pgsql/extension/timescaledb.control": No such file or directory'),
        asyncpg.UndefinedFileError("could not open extension control file '/usr/share/pgsql/extension/timescaledb.control': No such file or directory"),
        asyncpg.UndefinedFileError('could not open extension control file timescaledb.control: No such file or directory'),
        asyncpg.FeatureNotSupportedError('extension "timescaledb" is not available'),
        Exception('timescaledb extension does not exist'),
    ):
        assert _is_missing_timescale_extension_error(exc, operation="create_extension") is True, repr(exc)

    # Disallowed errors MUST propagate
    for exc in (
        asyncpg.UndefinedFileError('could not open extension control file "/usr/share/pgsql/extension/postgis.control": No such file or directory'),
        asyncpg.UndefinedFileError('could not open extension control file "/usr/share/pgsql/extension/postgis.control": required by timescaledb'),
        asyncpg.UndefinedFileError('could not open extension control file "/usr/share/pgsql/extension/timescaledb_toolkit.control": No such file or directory'),
        asyncpg.UndefinedFileError('could not open extension control file "/usr/share/pgsql/extension/timescaledb--2.13.0.sql": No such file or directory'),
        asyncpg.UndefinedFileError('could not access file "timescaledb_custom.so": No such file or directory'),
        asyncpg.UndefinedFileError('could not load library "timescaledb.so" required by extension "timescaledb": no such file'),
        asyncpg.FeatureNotSupportedError('timescaledb_toolkit extension is not available'),
        asyncpg.FeatureNotSupportedError('timescaledb compression feature is not available'),
        asyncpg.FeatureNotSupportedError('extension "timescaledb" compression feature is not available'),
        asyncpg.FeatureNotSupportedError("other_timescaledb extension is not available"),
        asyncpg.FeatureNotSupportedError('extension "timescaledb" is not available for this server version'),
        asyncpg.UndefinedFileError('could not open extension control file "timescaledb.control": Input/output error'),
        asyncpg.UndefinedFileError("""could not open extension control file 'timescaledb.control": No such file or directory"""),
        asyncpg.UndefinedFileError("""could not open extension control file "timescaledb.control': No such file or directory"""),
        asyncpg.UndefinedFileError('could not open extension control file "timescaledb.control: No such file or directory'),
        asyncpg.UndefinedFileError('could not open extension control file timescaledb.control": No such file or directory'),
        asyncpg.FeatureNotSupportedError('extension loading disabled by policy'),
        PermissionError("permission denied"),
        TimeoutError("timed out"),
        ConnectionError("connection reset"),
    ):
        assert _is_missing_timescale_extension_error(exc, operation="create_extension") is False, repr(exc)

    # ensure_timescale_schema propagates unrelated UndefinedFileError in standalone compat mode
    class _Conn:
        def __init__(self, exc, log):
            self._exc = exc
            self._log = log

        async def execute(self, sql: str):
            self._log.append(sql)
            if "CREATE EXTENSION" in sql:
                raise self._exc
            return None

    class _Ctx:
        def __init__(self, exc, log):
            self._exc = exc
            self._log = log

        async def __aenter__(self):
            return _Conn(self._exc, self._log)

        async def __aexit__(self, *args):
            return False

    class _Pool:
        def __init__(self, exc, log):
            self._exc = exc
            self._log = log

        def acquire(self):
            return _Ctx(self._exc, self._log)

    for bad_exc in (
        asyncpg.UndefinedFileError('could not open extension control file "postgis.control"'),
        asyncpg.UndefinedFileError('could not open extension control file "/usr/share/pgsql/extension/timescaledb--2.13.0.sql": No such file'),
        asyncpg.FeatureNotSupportedError('timescaledb_toolkit extension is not available'),
        asyncpg.FeatureNotSupportedError('extension "timescaledb" compression feature is not available'),
        asyncpg.FeatureNotSupportedError("other_timescaledb extension is not available"),
        asyncpg.FeatureNotSupportedError('extension "timescaledb" is not available for this server version'),
        asyncpg.UndefinedFileError('could not open extension control file "timescaledb.control": Input/output error'),
    ):
        bad_log: list[str] = []
        ts_bad = TimescaleClient(
            "postgresql://postgres:test-password@127.0.0.1:5432/ts",
            min_size=1,
            max_size=2,
            run_startup_ddl=False,
            strict_timescale=False,
        )
        ts_bad.pool = _Pool(bad_exc, bad_log)  # type: ignore[assignment]
        with pytest.raises(type(bad_exc)):
            await ts_bad.ensure_timescale_schema(strict_timescale=False)
        assert len(bad_log) == 1

    ok_log: list[str] = []
    ts_ok = TimescaleClient(
        "postgresql://postgres:test-password@127.0.0.1:5432/ts",
        min_size=1,
        max_size=2,
        run_startup_ddl=False,
        strict_timescale=False,
    )
    ts_ok.pool = _Pool(
        asyncpg.UndefinedFileError('could not open extension control file "timescaledb.control": No such file or directory'),
        ok_log,
    )  # type: ignore[assignment]
    await ts_ok.ensure_timescale_schema(strict_timescale=False)
    assert any("CREATE TABLE IF NOT EXISTS flow_aggregates" in s for s in ok_log)


def test_w2_s1g_prediction_engine_three_way_and_schema_validation():
    from src.core.demand_contract import content_hash
    from src.core.prediction_engine import (
        DescriptorVerificationResult,
        PREDICTION_ENGINE_ID,
        PredictionEngineError,
        descriptor_from_build_digest,
        validate_prediction_engine_descriptor,
    )
    from src.core.readiness import evaluate_prediction_engine

    # Boolean and float schema_version rejected even with recomputed content_hash
    for bad_sv in (True, 1.0):
        fields = {
            "schema_version": bad_sv,
            "engine_id": PREDICTION_ENGINE_ID,
            "semantic_contract_version": 1,
            "build_digest": "a" * 64,
        }
        bad_desc = {**fields, "content_hash": content_hash(fields)}
        with pytest.raises(PredictionEngineError, match="schema_version"):
            validate_prediction_engine_descriptor(bad_desc)

    # Heterogeneous keys do not crash with TypeError or echo untrusted keys
    with pytest.raises(PredictionEngineError, match="keys must be exactly") as het_exc:
        validate_prediction_engine_descriptor({1: "x", "SECRET_KEY_CANARY": "y"})
    assert "SECRET_KEY_CANARY" not in str(het_exc.value)

    desc_a = descriptor_from_build_digest("a" * 64)
    desc_b = descriptor_from_build_digest("b" * 64)
    desc_same_hash_diff_digest = {**desc_a, "build_digest": "c" * 64}
    svc_a = SimpleNamespace(prediction_engine_descriptor=dict(desc_a))
    svc_drift = SimpleNamespace(prediction_engine_descriptor=desc_same_hash_diff_digest)
    ok_a = DescriptorVerificationResult(status="ok", descriptor=dict(desc_a), reason=None)
    ok_b = DescriptorVerificationResult(status="ok", descriptor=dict(desc_b), reason=None)
    ok_none = DescriptorVerificationResult(status="ok", descriptor=None, reason=None)
    missing_v = DescriptorVerificationResult(status="missing", descriptor=None, reason="descriptor_missing")

    assert evaluate_prediction_engine(None, None, verification=None) == "missing"
    assert evaluate_prediction_engine(desc_a, svc_a, verification=missing_v) == "missing"
    assert evaluate_prediction_engine(desc_a, svc_a, verification=None) == "invalid"
    assert evaluate_prediction_engine(None, svc_a, verification=ok_a) == "invalid"
    assert evaluate_prediction_engine(desc_a, None, verification=ok_a) == "invalid"
    assert evaluate_prediction_engine(desc_a, svc_a, verification=ok_none) == "invalid"
    assert evaluate_prediction_engine(desc_a, svc_a, verification=ok_b) == "invalid"
    assert evaluate_prediction_engine(desc_a, svc_drift, verification=ok_a) == "invalid"
    assert evaluate_prediction_engine(desc_a, svc_a, verification=ok_a) == "ok"


def test_w2_s1g_descriptor_filesystem_safety_and_fifo_subprocess(tmp_path: Path):
    import os
    import subprocess
    from src.core.prediction_engine import (
        PREDICTION_ENGINE_MANIFEST,
        PredictionEngineError,
        build_prediction_engine_descriptor,
        load_prediction_engine_descriptor,
        verify_prediction_engine_descriptor,
    )

    # Symlink, dangling symlink, directory -> unreadable
    target = tmp_path / "real.json"
    target.write_text("{}", encoding="utf-8")
    sym = tmp_path / "sym.json"
    sym.symlink_to(target)
    dangling = tmp_path / "dangling.json"
    dangling.symlink_to(tmp_path / "nope.json")
    sub_dir = tmp_path / "dir.json"
    sub_dir.mkdir()
    for non_reg in (sym, dangling, sub_dir):
        res = verify_prediction_engine_descriptor(non_reg)
        assert res.status == "unreadable", non_reg
        with pytest.raises(PredictionEngineError):
            load_prediction_engine_descriptor(non_reg)

    # FIFO inside bounded subprocess (must NOT hang)
    fifo = tmp_path / "desc.fifo"
    os.mkfifo(fifo)
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys\n"
                f"sys.path.insert(0, {str(SERVICE_ROOT)!r})\n"
                "from pathlib import Path\n"
                "from src.core.prediction_engine import (\n"
                "    PredictionEngineError,\n"
                "    load_prediction_engine_descriptor,\n"
                "    verify_prediction_engine_descriptor,\n"
                ")\n"
                f"r = verify_prediction_engine_descriptor(Path({str(fifo)!r}))\n"
                "assert r.status == 'unreadable', r\n"
                "try:\n"
                f"    load_prediction_engine_descriptor(Path({str(fifo)!r}))\n"
                "except PredictionEngineError:\n"
                "    pass\n"
                "else:\n"
                "    raise AssertionError('expected PredictionEngineError for FIFO')\n"
            ),
        ],
        timeout=5,
        capture_output=True,
        text=True,
        check=False,
    )
    assert probe.returncode == 0, probe.stderr + probe.stdout

    # Intermediate manifest symlink resolving INSIDE root -> structured manifest_symlink
    tree = tmp_path / "tree"
    for rel in PREDICTION_ENGINE_MANIFEST:
        fp = tree / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(f"data-{rel}\n", encoding="utf-8")
    real_desc = build_prediction_engine_descriptor(tree)
    desc_path = tmp_path / "engine.json"
    desc_path.write_text(json.dumps(real_desc), encoding="utf-8")

    # Replace src/schemas dir with symlink to in-root src/_schemas_real
    real_schemas = tree / "src" / "_schemas_real"
    (tree / "src" / "schemas").rename(real_schemas)
    (tree / "src" / "schemas").symlink_to(real_schemas)
    res_sym = verify_prediction_engine_descriptor(desc_path, root=tree)
    assert res_sym.status == "unreadable"
    assert res_sym.reason == "manifest_symlink"

    # OSError containing text "manifest_symlink" MUST map to "manifest_unreadable"
    def _boom_oserror(_root: Path):
        raise OSError("/tmp/manifest_symlink/missing")

    res_os = verify_prediction_engine_descriptor(desc_path, builder=_boom_oserror)
    assert res_os.status == "unreadable"
    assert res_os.reason == "manifest_unreadable"

    # Unreasoned PredictionEngineError("manifest_symlink") MUST map to "manifest_unreadable"
    def _boom_unreasoned(_root: Path):
        raise PredictionEngineError("manifest_symlink")

    res_unr = verify_prediction_engine_descriptor(desc_path, builder=_boom_unreasoned)
    assert res_unr.status == "unreadable"
    assert res_unr.reason == "manifest_unreadable"

    # Manifest leaf symlink & FIFO rejected cleanly
    (tree / "src" / "schemas").unlink()
    real_schemas.rename(tree / "src" / "schemas")
    leaf_file = tree / "src" / "schemas" / "control.py"
    leaf_bak = tmp_path / "control_bak.py"
    leaf_bak.write_bytes(leaf_file.read_bytes())
    leaf_file.unlink()
    leaf_file.symlink_to(leaf_bak)
    res_leaf_sym = verify_prediction_engine_descriptor(desc_path, root=tree)
    assert res_leaf_sym.status == "unreadable"
    assert res_leaf_sym.reason == "manifest_symlink"
    leaf_file.unlink()
    os.mkfifo(leaf_file)
    fifo_m_probe = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys\n"
                f"sys.path.insert(0, {str(SERVICE_ROOT)!r})\n"
                "from pathlib import Path\n"
                "from src.core.prediction_engine import verify_prediction_engine_descriptor\n"
                f"r = verify_prediction_engine_descriptor(Path({str(desc_path)!r}), root=Path({str(tree)!r}))\n"
                "assert r.status == 'unreadable' and r.reason == 'manifest_unreadable', r\n"
            ),
        ],
        timeout=5,
        capture_output=True,
        text=True,
        check=False,
    )
    assert fifo_m_probe.returncode == 0, fifo_m_probe.stderr + fifo_m_probe.stdout

    # PermissionError during lstat -> unreadable (not uncaught)
    locked_dir = tmp_path / "locked"
    locked_dir.mkdir()
    locked_file = locked_dir / "engine.json"
    locked_file.write_text("{}", encoding="utf-8")
    locked_dir.chmod(0o000)
    try:
        if os.geteuid() != 0:
            assert verify_prediction_engine_descriptor(locked_file).status == "unreadable"
    finally:
        locked_dir.chmod(0o755)


def test_w2_s1g_dsn_settings_runtime_and_disconnect_logging(monkeypatch, tmp_path: Path):
    from migrations.migrate import MigrationError, postgres_connection_kwargs
    from src.config.settings import Settings, _validate_flow_redis_url
    from src.db.connections import DatabaseManager
    from src.db.dsn import parse_asyncpg_dsn_kwargs
    from src.runtime import FlowRuntime

    canary = "FLOW_CTRL_CANARY_667788"
    for parser, err_cls in (
        (postgres_connection_kwargs, MigrationError),
        (parse_asyncpg_dsn_kwargs, ValueError),
    ):
        for bad_url in (
            _pg_url("u", canary, "db.example:5432", "db") + "\r",
            _pg_url("u", canary, "db.example:5432", "db") + "\t",
            _pg_url("u", canary, "db.example:5432", "db") + "#",
            _pg_url("u", canary, "db.example:0", "db"),
            _pg_url("u", canary, "db.example:", "db"),
            _pg_url("u", canary, "db%0a.example:5432", "db"),
            _pg_url("u", canary, "db%00.example:5432", "db"),
            _pg_url("u", canary, "db%7f.example:5432", "db"),
            _pg_url("u", canary, "db.example:5432", "db", "application_name=ok%0abad"),
            _pg_url("u", canary, "db.example:5432", "db", "options=ok%7fbad"),
            _pg_url("u", canary, "db.example:5432", "db", "connect_timeout=%095"),
        ):
            with pytest.raises(err_cls) as exc_info:
                parser(bad_url)
            assert canary not in str(exc_info.value)

        # Positive encoded punctuation and valid options preserved
        ok_kw = parser(
            _pg_url(
                "u",
                "p%40ss",
                "db.example:5432",
                "munbon",
                "options=-c+statement_timeout%3D5000",
            )
        )
        assert ok_kw["server_settings"]["options"] == "-c statement_timeout=5000"

    # migrate.py:106 must not interpolate query parameter key name
    with pytest.raises(MigrationError) as key_exc:
        postgres_connection_kwargs(
            _pg_url("u", canary, "db.example:5432", "db", "application_name=&application_name=b")
        )
    assert "application_name" not in str(key_exc.value)

    # _validate_flow_redis_url & _validate_pg_url_value reject pre-strip & decoded controls, empty #, empty/0 port
    from src.config.settings import _validate_pg_url_value

    for bad_r in (
        "redis://127.0.0.1:6379/3\r",
        "redis://127.0.0.1:6379/3\t",
        "redis://127.0.0.1:6379/3#",
        "redis://127.0.0.1:0/3",
        "redis://127.0.0.1:/3",
        "redis://127.0.0.1:6379/3?db=3&x=%0a",
        "".join(("redis", "://", "u", ":", "p%0aw", "@", "127.0.0.1:6379/3")),
    ):
        with pytest.raises(ValueError):
            _validate_flow_redis_url(bad_r)

    for bad_pg in (
        _pg_url("u", canary, "127.0.0.1:5432", "db") + "\r",
        _pg_url("u", canary, "127.0.0.1:5432", "db") + "#",
        _pg_url("u", canary, "127.0.0.1:0", "db"),
        _pg_url("u", canary, "127.0.0.1:", "db"),
        _pg_url("u", "p%0aw", "127.0.0.1:5432", "db"),
    ):
        with pytest.raises(ValueError) as pg_exc:
            _validate_pg_url_value(bad_pg, "postgres_url")
        assert canary not in str(pg_exc.value)

    # Standalone Flow Settings keeps DB 0 allowed while rejecting control chars without leak
    with monkeypatch.context() as mp:
        mp.delenv("POSTGRES_URL", raising=False)
        mp.delenv("TIMESCALE_URL", raising=False)
        mp.delenv("REDIS_URL", raising=False)
        s_standalone = Settings(
            _env_file=None,
            postgres_url=_pg_url("u", "test-password", "127.0.0.1:5432", "db"),
            timescale_url=_pg_url("u", "test-password", "127.0.0.1:5432", "ts"),
            redis_url="redis://127.0.0.1:6379/0",
        )
        assert s_standalone.redis_url.endswith("/0")

        from pydantic import ValidationError

        for bad_field_kw in (
            {"postgres_url": _pg_url("u", canary, "127.0.0.1:5432", "db") + "\n"},
            {"timescale_url": _pg_url("u", canary, "127.0.0.1:5432", "ts") + "\r"},
            {"redis_url": "".join(("redis", "://", "u", ":", canary, "@", "127.0.0.1:6379/0\t"))},
            {"flow_monitoring_internal_auth": f"{canary}\n"},
            {"cors_origins": f"https://{canary}.example\r"},
        ):
            base_kw = {
                "postgres_url": _pg_url("u", "test-password", "127.0.0.1:5432", "db"),
                "timescale_url": _pg_url("u", "test-password", "127.0.0.1:5432", "ts"),
                "redis_url": "redis://127.0.0.1:6379/0",
            }
            base_kw.update(bad_field_kw)
            with pytest.raises(ValidationError) as sf_exc:
                Settings(_env_file=None, **base_kw)
            assert canary not in str(sf_exc.value)
            assert canary not in repr(sf_exc.value)

    # FlowRuntime descriptor copy isolation across verification, runtime, app.state & service
    from collections import UserDict
    from fastapi import FastAPI
    from src.core.prediction_engine import descriptor_from_build_digest
    from src.core.readiness import evaluate_prediction_engine

    sample_d = descriptor_from_build_digest("a" * 64)
    raw_ud = UserDict(sample_d)
    s_copy = Settings.from_monolith_config(
        _sample_monolith_config(flow_monitoring_internal_auth=SecretStr("tok-copy"))
    )
    rt_copy = FlowRuntime(s_copy, descriptor_loader=lambda _p, _r: raw_ud)
    rt_copy.prediction_engine_descriptor, rt_copy.prediction_engine_verification = (
        rt_copy._verify_descriptor()
    )
    rt_copy.control_prediction_service = SimpleNamespace(
        prediction_engine_descriptor=rt_copy._control_prediction_service_descriptor()
    )
    pub_app = FastAPI()
    rt_copy._publish_state(pub_app, bind_module_globals=False)
    assert rt_copy.prediction_engine_verification is not None
    all_refs = [
        rt_copy.prediction_engine_descriptor,
        rt_copy.prediction_engine_verification.descriptor,
        pub_app.state.prediction_engine_descriptor,
        pub_app.state.prediction_engine_verification.descriptor,
        pub_app.state.control_prediction_service.prediction_engine_descriptor,
    ]
    assert all(type(ref) is dict for ref in all_refs)
    assert len({id(ref) for ref in all_refs}) == 5
    assert all(ref is not raw_ud for ref in all_refs)
    assert (
        evaluate_prediction_engine(
            pub_app.state.prediction_engine_descriptor,
            pub_app.state.control_prediction_service,
            verification=pub_app.state.prediction_engine_verification,
        )
        == "ok"
    )
    raw_ud["build_digest"] = "c" * 64
    rt_copy.prediction_engine_descriptor["build_digest"] = "f" * 64
    assert all(
        ref["build_digest"] == "a" * 64
        for ref in (
            rt_copy.prediction_engine_verification.descriptor,
            pub_app.state.prediction_engine_descriptor,
            pub_app.state.prediction_engine_verification.descriptor,
            pub_app.state.control_prediction_service.prediction_engine_descriptor,
        )
    )
    assert (
        evaluate_prediction_engine(
            pub_app.state.prediction_engine_descriptor,
            pub_app.state.control_prediction_service,
            verification=pub_app.state.prediction_engine_verification,
        )
        == "ok"
    )
    pub_app.state.prediction_engine_descriptor["build_digest"] = "b" * 64
    assert (
        evaluate_prediction_engine(
            pub_app.state.prediction_engine_descriptor,
            pub_app.state.control_prediction_service,
            verification=pub_app.state.prediction_engine_verification,
        )
        == "invalid"
    )
    pub_app.state.prediction_engine_descriptor["build_digest"] = "a" * 64
    pub_app.state.control_prediction_service.prediction_engine_descriptor["build_digest"] = "d" * 64
    assert (
        evaluate_prediction_engine(
            pub_app.state.prediction_engine_descriptor,
            pub_app.state.control_prediction_service,
            verification=pub_app.state.prediction_engine_verification,
        )
        == "invalid"
    )
    assert pub_app.state.prediction_engine_verification.descriptor["build_digest"] == "a" * 64

    rt_bad_loader = FlowRuntime(s_copy, descriptor_loader=lambda _p, _r: ["not", "a", "mapping"])
    bad_desc, bad_verif = rt_bad_loader._verify_descriptor()
    assert bad_desc is None
    assert bad_verif is not None and bad_verif.status == "unreadable"

    # runtime._verify_descriptor catches escaping configured path cleanly
    s_escape = Settings.from_monolith_config(
        _sample_monolith_config(flow_monitoring_internal_auth=SecretStr("tok-esc"))
    )
    object.__setattr__(s_escape, "prediction_engine_descriptor_path", "../../etc/passwd")
    rt = FlowRuntime(s_escape)
    desc, verif = rt._verify_descriptor()
    assert desc is None
    assert verif is not None and verif.status == "unreadable"
    assert verif.reason == "descriptor_containment_failed"

    # disconnect_all logs warning (NOT "Disconnected from all databases") on failure or cancel
    import src.db.connections as conn_mod

    events: list[tuple[str, str]] = []

    class _CapLog:
        def info(self, msg, **_kw):
            events.append(("info", msg))

        def error(self, msg, **_kw):
            events.append(("error", msg))

        def warning(self, msg, **_kw):
            events.append(("warning", msg))

    monkeypatch.setattr(conn_mod, "logger", _CapLog())

    class _OkStore:
        async def disconnect(self):
            return None

    class _FailStore:
        def __init__(self, exc):
            self._exc = exc

        async def disconnect(self):
            raise self._exc

    dbm_err = DatabaseManager(
        timescale=_FailStore(RuntimeError("boom")),
        postgres=_OkStore(),
        redis=_OkStore(),
    )
    asyncio.run(dbm_err.disconnect_all())
    assert not any(lvl == "info" and msg == "Disconnected from all databases" for lvl, msg in events)
    assert any(lvl == "warning" for lvl, _ in events)

    events.clear()
    dbm_cancel = DatabaseManager(
        timescale=_FailStore(asyncio.CancelledError()),
        postgres=_OkStore(),
        redis=_OkStore(),
    )
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(dbm_cancel.disconnect_all())
    assert not any(lvl == "info" and msg == "Disconnected from all databases" for lvl, msg in events)
    assert any(lvl == "warning" for lvl, _ in events)

    events.clear()
    dbm_ok = DatabaseManager(timescale=_OkStore(), postgres=_OkStore(), redis=_OkStore())
    asyncio.run(dbm_ok.disconnect_all())
    assert any(lvl == "info" and msg == "Disconnected from all databases" for lvl, msg in events)


def test_w2_s2a_flow_dsn_delegates_sslmode_without_cert_params(tmp_path: Path):
    """T01: Without sslrootcert/sslcert/sslkey, verify-ca/verify-full return str for asyncpg PGSSLROOTCERT."""
    import ssl

    from src.db.dsn import parse_asyncpg_dsn_kwargs

    for mode in ("verify-ca", "verify-full"):
        url = _pg_url("u", "test-pass", "db.example.invalid:5432", "db", f"sslmode={mode}")
        kw = parse_asyncpg_dsn_kwargs(url)
        assert isinstance(kw["ssl"], str), f"expected str sslmode for {mode}, got {type(kw['ssl'])}"
        assert kw["ssl"] == mode

    # Standalone explicit ?sslrootcert= MUST retain ssl.SSLContext behavior.
    ca_src = tmp_path / "ca.pem"
    import subprocess

    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(tmp_path / "ca.key"),
            "-out",
            str(ca_src),
            "-days",
            "1",
            "-subj",
            "/CN=munbon-test-ca",
        ],
        check=True,
        capture_output=True,
    )
    for mode, expected_check_hostname in (("verify-ca", False), ("verify-full", True)):
        url_with_ca = _pg_url(
            "u",
            "test-pass",
            "db.example.invalid:5432",
            "db",
            f"sslmode={mode}&sslrootcert={ca_src}",
        )
        kw = parse_asyncpg_dsn_kwargs(url_with_ca)
        assert isinstance(kw["ssl"], ssl.SSLContext)
        assert kw["ssl"].check_hostname is expected_check_hostname


def test_w2_s2a_timescale_regex_rejects_unicode_case_folding():
    """T02: re.ASCII prevents Unicode case-folding (long-s / dotless-i) from matching timescaledb.control."""
    import asyncpg
    from src.db.timescale_client import _is_missing_timescale_extension_error

    for spoofed in (
        "could not open extension control file 'time\u017fcaledb.control': No such file or directory",
        "could not open extension control file 't\u0131mescaledb.control': No such file or directory",
        "error:\xa0could not open extension control file 'timescaledb.control': No such file or directory",
    ):
        assert (
            _is_missing_timescale_extension_error(
                asyncpg.UndefinedFileError(spoofed),
                operation="create_extension",
            )
            is False
        )

    assert (
        _is_missing_timescale_extension_error(
            asyncpg.UndefinedFileError(
                "could not open extension control file '/usr/share/postgresql/15/extension/timescaledb.control': No such file or directory"
            ),
            operation="create_extension",
        )
        is True
    )
