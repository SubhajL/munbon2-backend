"""W2-S1b acceptance tests for munbon_canal.ros_gis domain boundary."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi.testclient import TestClient
import httpx
from prometheus_client import CollectorRegistry, Counter
from pydantic import SecretStr
import pytest
from starlette.websockets import WebSocketDisconnect

SERVICE_ROOT = Path(__file__).resolve().parents[2]
CANONICAL_MARKER = "CANARY_SECRET_TOKEN_XYZ"


def _url(scheme: str, user: str, cred: str, host_path: str) -> str:
    return "".join((scheme, "://", user, ":", cred, "@", host_path))


def _make_monolith_like_config(**overrides):
    cfg = {
        "service_name": "ros-gis-integration",
        "environment": "production",
        "log_level": "INFO",
        "cors_origins": "https://app.example.com",
        "postgres_url": SecretStr(_url("postgresql", "u", CANONICAL_MARKER, "db.internal:5432/munbon")),
        "requirement_source_postgres_url": None,
        "gis_database_url": SecretStr(_url("postgresql", "g", CANONICAL_MARKER, "gis.internal:5432/gis")),
        "redis_url": SecretStr(_url("redis", "", CANONICAL_MARKER, "redis.internal:6379/5")),
        "raw_pool_max": 3,
        "sa_pool_max": 2,
        "source_pool_max": 0,
        "flow_monitoring_url": "http://flow.internal",
        "scheduler_url": "http://scheduler.internal",
        "scheduler_service_url": "http://scheduler.internal",
        "ros_service_url": "",
        "gis_service_url": "",
        "weather_api_url": "",
        "flow_monitoring_internal_auth": SecretStr("flow-internal-test-val"),
        "ros_legacy_sync_enabled": False,
        "daily_requirement_enabled": False,
        "daily_requirement_startup_catchup_enabled": False,
        "daily_requirement_schedule_enabled": False,
        "use_mock_server": False,
    }
    cfg.update(overrides)
    return cfg


def _make_scheduler_transport(role_by_cred: dict[str, str]) -> httpx.MockTransport:
    role_map = {
        "operator": ["field_team", "operator"],
        "supervisor": ["field_team", "operator", "supervisor"],
        "admin": ["admin", "field_team", "operator", "supervisor"],
    }

    async def _handler(req: httpx.Request) -> httpx.Response:
        auth = req.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return httpx.Response(401, json={"detail": "Not authenticated"})
        cred = auth.removeprefix("Bearer ").strip()
        role = role_by_cred.get(cred)
        if role is None:
            return httpx.Response(401, json={"detail": "Invalid token"})
        return httpx.Response(
            200,
            json={"subject": f"sub-{role}", "effective_roles": role_map[role]},
        )

    return httpx.MockTransport(_handler)


def test_t1_import_graph_has_zero_side_effects_in_isolated_python(tmp_path: Path):
    code = (
        "import logging, sys\n"
        f"sys.path.insert(0, {str(SERVICE_ROOT)!r})\n"
        "import src.app_factory, src.config.settings, src.core.logging, "
        "src.db.database_manager, src.api.graphql_schema, src.runtime\n"
        "assert logging.getLogger().handlers == [], logging.getLogger().handlers\n"
        "assert 'settings' not in vars(src.config.settings), 'eager Settings() created'\n"
        "print('OK')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-c", code],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert proc.stdout.strip() == "OK"


def test_t2_from_monolith_config_is_hermetic_and_redacted(monkeypatch):
    from src.config.settings import Settings

    monkeypatch.setenv("DAILY_REQUIREMENT_MANUAL_TOKEN", "ambient-manual-leak")
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ROS_LEGACY_SYNC_ENABLED", "true")
    monkeypatch.setenv("ROS_SERVICE_URL", "http://ambient-ros.example")
    monkeypatch.setenv("FLOW_MONITORING_INTERNAL_TOKEN", "ambient-flow-leak")

    cfg = Settings.from_monolith_config(_make_monolith_like_config())
    assert cfg.environment == "production"
    assert cfg.daily_requirement_manual_token is None
    assert cfg.ros_legacy_sync_enabled is False
    assert cfg.ros_service_url == ""
    assert cfg.flow_monitoring_internal_auth is not None
    assert cfg.flow_monitoring_internal_auth.get_secret_value() == "flow-internal-test-val"
    assert cfg.effective_enable_dev_ddl is False
    assert cfg.raw_pool_max == 3
    assert cfg.sa_pool_max == 2
    assert cfg.source_pool_max == 0
    assert CANONICAL_MARKER not in repr(cfg)
    assert CANONICAL_MARKER not in str(cfg)
    assert "db.internal" not in repr(cfg)

    with pytest.raises(ValueError):
        bad = _make_monolith_like_config(unexpected_key="boom")
        Settings.from_monolith_config(bad)

    with pytest.raises(ValueError):
        Settings.from_monolith_config(
            _make_monolith_like_config(
                ros_legacy_sync_enabled=True, ros_service_url="", use_mock_server=True
            )
        )

    with pytest.raises(ValueError):
        Settings.from_monolith_config(
            _make_monolith_like_config(
                ros_legacy_sync_enabled=True,
                ros_service_url="http://127.0.0.1:3047",
            )
        )


@pytest.mark.asyncio
async def test_t3_database_manager_bounded_pools_ddl_gate_and_mid_init_cleanup(monkeypatch):
    from src.config.settings import Settings
    from src.db import database_manager as dm_mod
    from src.db.database_manager import DatabaseManager

    cfg = Settings.from_monolith_config(
        _make_monolith_like_config(
            environment="development",
            raw_pool_max=2,
            sa_pool_max=1,
            source_pool_max=2,
            daily_requirement_enabled=True,
            requirement_source_postgres_url=SecretStr(
                _url("postgresql", "src", CANONICAL_MARKER, "src.internal:5432/source")
            ),
        )
    )
    assert cfg.effective_enable_dev_ddl is False

    pools_created: list[Mock] = []
    create_pool_calls: list[dict] = []

    async def _fake_create_pool(**kwargs):
        create_pool_calls.append(kwargs)
        p = Mock()
        p.close = AsyncMock()
        p.acquire = lambda: _FakeAcquire(1)
        pools_created.append(p)
        return p

    class _FakeAcquire:
        def __init__(self, val):
            self._val = val

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def fetchval(self, sql):
            return self._val

    engine_mock = Mock()
    engine_mock.dispose = AsyncMock()
    engine_mock.begin = Mock(side_effect=AssertionError("create_all must not run"))
    create_engine_mock = Mock(return_value=engine_mock)

    redis_mock = Mock()
    redis_mock.ping = AsyncMock(return_value=True)
    redis_mock.close = AsyncMock()
    redis_mock.aclose = AsyncMock()

    monkeypatch.setattr(dm_mod.asyncpg, "create_pool", _fake_create_pool)
    monkeypatch.setattr(dm_mod, "create_async_engine", create_engine_mock)
    monkeypatch.setattr(dm_mod.redis, "from_url", AsyncMock(return_value=redis_mock))

    mgr = DatabaseManager(app_settings=cfg)
    await mgr.initialize()

    assert len(create_pool_calls) == 2
    assert create_pool_calls[0]["max_size"] == 2
    assert create_pool_calls[1]["max_size"] == 2
    ek = create_engine_mock.call_args.kwargs
    assert ek.get("pool_size") == 1
    assert ek.get("max_overflow") == 0
    assert "poolclass" not in ek

    await mgr.close()
    assert mgr._pg_pool is None
    assert mgr._requirement_source_pool is None
    assert mgr.engine is None
    assert mgr.async_session is None
    assert mgr._redis_client is None
    assert pools_created[0].close.await_count == 1
    assert pools_created[1].close.await_count == 1
    assert engine_mock.dispose.await_count == 1

    # Mid-init failure (Redis ping raises) cleans up all prior handles
    pools_created.clear()
    engine_mock.dispose.reset_mock()
    redis_mock.close.reset_mock()
    redis_mock.ping = AsyncMock(side_effect=RuntimeError(f"redis://{CANONICAL_MARKER}"))
    mgr2 = DatabaseManager(app_settings=cfg)
    with pytest.raises(RuntimeError):
        await mgr2.initialize()
    assert pools_created[0].close.await_count == 1
    assert pools_created[1].close.await_count == 1
    assert engine_mock.dispose.await_count == 1
    assert redis_mock.close.await_count == 1
    assert mgr2.async_session is None


@pytest.mark.asyncio
async def test_t4_multi_instance_isolation_pre_yield_cleanup_and_sync_serialization(
    monkeypatch,
):
    from src.app_factory import create_app
    from src.config.settings import Settings
    from src.runtime import RosGisHttpClients

    cfg_a = Settings.from_monolith_config(
        _make_monolith_like_config(
            environment="production",
            cors_origins="https://a.example.com",
            raw_pool_max=3,
            sa_pool_max=2,
            ros_service_url="http://ros-external.example",
        )
    )
    cfg_b = Settings.from_monolith_config(
        _make_monolith_like_config(
            environment="development",
            cors_origins="https://b.example.com",
            raw_pool_max=6,
            sa_pool_max=4,
        )
    )
    reg_a = CollectorRegistry()
    reg_b = CollectorRegistry()
    Counter("ros_gis_test_total", "test", registry=reg_a).inc(3)
    Counter("ros_gis_test_total", "test", registry=reg_b).inc(9)

    sched_client = httpx.AsyncClient(
        transport=_make_scheduler_transport({"adm": "admin"})
    )
    try:
        app_a = create_app(
            cfg_a,
            http_clients=RosGisHttpClients(scheduler=sched_client),
            metrics_registry=reg_a,
        )
        app_b = create_app(
            cfg_b,
            http_clients=RosGisHttpClients(scheduler=sched_client),
            metrics_registry=reg_b,
        )
        assert app_a.state.runtime is not app_b.state.runtime
        assert app_a.state.db_manager is not app_b.state.db_manager
        app_a.state.runtime.db_manager.initialize = AsyncMock(return_value=None)
        app_a.state.runtime.db_manager.close = AsyncMock(return_value=None)
        app_b.state.runtime.db_manager.initialize = AsyncMock(return_value=None)
        app_b.state.runtime.db_manager.close = AsyncMock(return_value=None)

        with TestClient(app_a) as ca, TestClient(app_b) as cb:
            assert ca.get("/api/v1/status").json()["environment"] == "production"
            assert cb.get("/api/v1/status").json()["environment"] == "development"
            ma = ca.get("/metrics", headers={"Authorization": "Bearer adm"}).text
            mb = cb.get("/metrics", headers={"Authorization": "Bearer adm"}).text
            assert "ros_gis_test_total 3.0" in ma
            assert "ros_gis_test_total 9.0" in mb

        # Pre-yield failure closes db_manager cleanly
        app_fail = create_app(cfg_a)
        app_fail.state.runtime.db_manager.initialize = AsyncMock(return_value=None)
        app_fail.state.runtime.db_manager.close = AsyncMock(return_value=None)
        monkeypatch.setattr(
            "src.app_factory.start_daily_requirement_lifecycle",
            AsyncMock(side_effect=RuntimeError("boom pre-yield")),
        )
        with pytest.raises(RuntimeError, match="boom pre-yield"):
            async with app_fail.router.lifespan_context(app_fail):
                pass
        assert app_fail.state.runtime.db_manager.close.await_count == 1

        # Serialized sync start/stop cancels sleeping task
        started = asyncio.Event()

        async def _sleeping_sync():
            app_a.state.runtime.ros_sync_service.is_running = True
            started.set()
            try:
                await asyncio.sleep(3600)
            finally:
                app_a.state.runtime.ros_sync_service.is_running = False

        monkeypatch.setattr(
            app_a.state.runtime.ros_sync_service,
            "start_periodic_sync",
            _sleeping_sync,
        )
        r1, r2 = await asyncio.gather(
            app_a.state.runtime.start_sync(),
            app_a.state.runtime.start_sync(),
        )
        assert {r1["status"], r2["status"]} == {"started", "already_running"}
        await started.wait()
        await app_a.state.runtime.stop_sync()
        assert app_a.state.runtime.sync_task is None
    finally:
        await sched_client.aclose()


def test_t7_graphql_auth_rbac_masking_ide_suppression_and_ws_1008():
    from src.app_factory import create_app
    from src.config.settings import Settings
    from src.runtime import RosGisHttpClients

    cfg = Settings.from_monolith_config(_make_monolith_like_config())
    sched_client = httpx.AsyncClient(
        transport=_make_scheduler_transport(
            {"op": "operator", "sup": "supervisor", "adm": "admin"}
        )
    )
    app = create_app(cfg, http_clients=RosGisHttpClients(scheduler=sched_client))
    app.state.runtime.db_manager.get_section_repository = _fake_section_repo()

    try:
        client = TestClient(app)
        assert client.post("/graphql", json={"query": "{ __typename }"}).status_code == 401
        r_html = client.get(
            "/graphql",
            headers={"Authorization": "Bearer op", "Accept": "text/html"},
        )
        assert r_html.status_code == 404
        assert r_html.headers.get("cache-control") == "no-store"

        # Realistic repo-shaped dict (extra fields ignored cleanly by adapter)
        r_sec = client.post(
            "/graphql",
            headers={"Authorization": "Bearer op"},
            json={"query": '{ section(id: "S1") { sectionId zone areaRai } }'},
        )
        assert r_sec.status_code == 200
        assert r_sec.json()["data"]["section"] == {
            "sectionId": "S1",
            "zone": 2,
            "areaRai": 100.0,
        }

        # Operator denied on mutation (trusted RBAC message preserved)
        r_mut = client.post(
            "/graphql",
            headers={"Authorization": "Bearer op"},
            json={
                "query": 'mutation { recalculatePriorities(week: "2026-W30") }'
            },
        )
        assert r_mut.status_code == 200
        assert "Insufficient permissions" in r_mut.json()["errors"][0]["message"]

        # Arbitrary PermissionError is masked (only trusted RBAC messages pass through)
        @asynccontextmanager
        async def _perm_repo():
            raise PermissionError(f"denied reading /etc/{CANONICAL_MARKER}")
            yield

        app.state.runtime.db_manager.get_section_repository = _perm_repo
        r_perm = client.post(
            "/graphql",
            headers={"Authorization": "Bearer op"},
            json={"query": '{ section(id: "S1") { sectionId } }'},
        )
        assert r_perm.status_code == 200
        assert r_perm.json().get("errors")
        assert CANONICAL_MARKER not in r_perm.text

        # Unexpected error masked
        @asynccontextmanager
        async def _boom_repo():
            raise RuntimeError(_url("postgresql", "u", CANONICAL_MARKER, "db.internal/x"))
            yield

        app.state.runtime.db_manager.get_section_repository = _boom_repo
        r_err = client.post(
            "/graphql",
            headers={"Authorization": "Bearer op"},
            json={"query": '{ section(id: "S1") { sectionId } }'},
        )
        assert r_err.status_code == 200
        assert r_err.json().get("errors")
        assert CANONICAL_MARKER not in r_err.text

        # Production performance returns empty (no fabricated 15000/14250)
        r_perf = client.post(
            "/graphql",
            headers={"Authorization": "Bearer op"},
            json={"query": '{ sectionPerformance(sectionId: "NOPE") { plannedM3 } }'},
        )
        assert r_perf.status_code == 200
        assert r_perf.json()["data"]["sectionPerformance"] == []

        # Production mock-only delivery_points fails closed (masked error)
        r_dp = client.post(
            "/graphql",
            headers={"Authorization": "Bearer op"},
            json={"query": "{ deliveryPoints { gateId } }"},
        )
        assert r_dp.status_code == 200
        assert r_dp.json().get("errors")

        # WebSocket rejected with 1008 on both subprotocols
        for subprotocols in ([], ["graphql-transport-ws"], ["graphql-ws"]):
            with pytest.raises(WebSocketDisconnect) as ws_exc:
                with client.websocket_connect("/graphql", subprotocols=subprotocols):
                    pass
            assert ws_exc.value.code == 1008
    finally:
        asyncio.run(sched_client.aclose())


def _fake_section_repo():
    @asynccontextmanager
    async def _repo():
        yield SimpleNamespace(
            get_section=AsyncMock(
                return_value={
                    "section_id": "S1",
                    "zone": 2,
                    "area_rai": 100.0,
                    "crop_type": "rice",
                    "soil_type": "clay",
                    "elevation_m": 210.0,
                    "delivery_gate": "G1",
                    "area_hectares": 16.0,
                    "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
                }
            )
        )

    return _repo


def test_t14_manifest_and_migration_inventory_cwd_independent(tmp_path: Path, monkeypatch):
    from migrations import migrate
    from src.services.requirement_source_loader import load_requirement_source_manifest

    # Place a decoy manifest in cwd to prove loader never reads cwd
    decoy_dir = tmp_path / "data"
    decoy_dir.mkdir()
    (decoy_dir / "requirement_sources.json").write_text('{"decoy": true}', encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    manifest = load_requirement_source_manifest()
    assert manifest["project_key"] == "mun-bon"
    assert len(manifest["crosswalk"]) == 41

    inventory = migrate.verify_migrations_inventory()
    assert list(inventory.keys()) == list(migrate.EXPECTED_MIGRATION_IDS)
    assert len(inventory) == 4

    # Negative migration inventory: unexpected extra SQL rejected before any DDL
    bad_mig_dir = tmp_path / "bad_migs"
    bad_mig_dir.mkdir()
    (bad_mig_dir / "9999_extra.up.sql").write_text("SELECT 1;", encoding="utf-8")
    monkeypatch.setattr(migrate, "MIGRATIONS_DIR", bad_mig_dir)
    with pytest.raises(migrate.MigrationError, match="inventory mismatch"):
        migrate.verify_migrations_inventory()


@pytest.mark.asyncio
async def test_t7_concurrent_same_schema_mask_errors_barrier():
    from src.app_factory import create_app
    from src.config.settings import Settings
    from src.runtime import RosGisHttpClients

    cfg = Settings.from_monolith_config(_make_monolith_like_config())
    sched_client = httpx.AsyncClient(
        transport=_make_scheduler_transport({"op": "operator"})
    )
    app = create_app(cfg, http_clients=RosGisHttpClients(scheduler=sched_client))

    a_entered = asyncio.Event()
    b_done = asyncio.Event()
    calls = 0

    canary_raised = False

    @asynccontextmanager
    async def _barrier_repo():
        nonlocal calls, canary_raised
        calls += 1
        my_id = calls
        if my_id == 1:
            a_entered.set()
            await asyncio.wait_for(b_done.wait(), timeout=5.0)
            canary_raised = True
            raise RuntimeError(f"boom-{CANONICAL_MARKER}")
        try:
            yield SimpleNamespace(
                get_section=AsyncMock(
                    return_value={
                        "section_id": "OK_B",
                        "zone": 1,
                        "area_rai": 10.0,
                        "crop_type": "rice",
                        "soil_type": "clay",
                        "elevation_m": 200.0,
                        "delivery_gate": "G1",
                    }
                )
            )
        finally:
            b_done.set()

    app.state.runtime.db_manager.get_section_repository = _barrier_repo
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://gql.test"
        ) as c:
            task_a = asyncio.create_task(
                c.post(
                    "/graphql",
                    headers={"Authorization": "Bearer op"},
                    json={"query": '{ section(id: "A") { sectionId } }'},
                )
            )
            await asyncio.wait_for(a_entered.wait(), timeout=5.0)
            rb = await c.post(
                "/graphql",
                headers={"Authorization": "Bearer op"},
                json={"query": '{ section(id: "B") { sectionId } }'},
            )
            ra = await task_a
        assert canary_raised is True
        assert rb.json()["data"]["section"]["sectionId"] == "OK_B"
        assert ra.json()["errors"][0]["message"] == "Unexpected error."
        assert CANONICAL_MARKER not in ra.text
        assert CANONICAL_MARKER not in rb.text
    finally:
        await sched_client.aclose()


def test_r1_default_metrics_registry_isolation_and_url_validation():
    from src.app_factory import create_app
    from src.config.settings import Settings

    cfg = Settings.from_monolith_config(_make_monolith_like_config())
    app1 = create_app(cfg)
    app2 = create_app(cfg)
    assert app1.state.runtime.metrics_registry is not app2.state.runtime.metrics_registry

    for bad_url in (
        "http://ros-gis.internal.",
        "http://0.0.0.0:3047",
        "http://ros.example:99999",
        "http://ros.example:abc",
    ):
        with pytest.raises(ValueError):
            Settings.from_monolith_config(
                _make_monolith_like_config(
                    ros_legacy_sync_enabled=True, ros_service_url=bad_url
                )
            )

    # ValidationError must not leak canary credentials
    with pytest.raises(ValueError) as exc_info:
        Settings.from_monolith_config(
            _make_monolith_like_config(
                daily_requirement_enabled=True,
                source_pool_max=0,
            )
        )
    assert CANONICAL_MARKER not in str(exc_info.value)
    assert exc_info.value.__cause__ is None


def test_r1_sync_endpoints_return_503_when_gis_unconfigured():
    from src.app_factory import create_app
    from src.config.settings import Settings
    from src.runtime import RosGisHttpClients

    cfg = Settings.from_monolith_config(
        _make_monolith_like_config(
            ros_legacy_sync_enabled=True,
            ros_service_url="http://ros-ext.example",
            gis_service_url="",
        )
    )
    sched_client = httpx.AsyncClient(
        transport=_make_scheduler_transport({"adm": "admin"})
    )
    try:
        app = create_app(cfg, http_clients=RosGisHttpClients(scheduler=sched_client))
        client = TestClient(app)
        rs = client.get("/api/v1/sync/status", headers={"Authorization": "Bearer adm"})
        rt = client.post(
            "/api/v1/sync/trigger",
            headers={"Authorization": "Bearer adm"},
            json=["S1"],
        )
        assert rs.status_code == 503 and rs.headers.get("cache-control") == "no-store"
        assert rt.status_code == 503 and rt.headers.get("cache-control") == "no-store"
    finally:
        asyncio.run(sched_client.aclose())


def test_t8_sanitized_errors_across_admin_global_handler_and_principal_detail(monkeypatch):
    from src.app_factory import create_app
    from src.config.settings import Settings
    from src.runtime import RosGisHttpClients
    from water_planning_core.clients.scheduler_principal_client import _safe_detail

    cfg = Settings.from_monolith_config(_make_monolith_like_config())
    sched_client = httpx.AsyncClient(
        transport=_make_scheduler_transport({"adm": "admin", "op": "operator"})
    )
    app = create_app(cfg, http_clients=RosGisHttpClients(scheduler=sched_client))

    class _ExplodingDb:
        async def get_section(self, section_id: str):
            raise RuntimeError(_url("postgresql", "u", CANONICAL_MARKER, "db.internal/x"))

    app.state.db_manager = _ExplodingDb()
    try:
        client = TestClient(app, raise_server_exceptions=False)
        r = client.get("/api/v1/sections/S1", headers={"Authorization": "Bearer op"})
        assert r.status_code == 500
        assert r.headers.get("cache-control") == "no-store"
        assert CANONICAL_MARKER not in r.text
        assert "db.internal" not in r.text

        # Admin endpoint error sanitization
        app.state.runtime.cache_manager._connected = True
        app.state.runtime.cache_manager.get_cache_stats = AsyncMock(
            side_effect=RuntimeError(_url("redis", "u", CANONICAL_MARKER, "redis.internal/5"))
        )
        ra = client.get("/api/v1/admin/cache/stats", headers={"Authorization": "Bearer adm"})
        assert ra.status_code == 500
        assert CANONICAL_MARKER not in ra.text
        assert "redis.internal" not in ra.text

        bad_resp = httpx.Response(
            403, json={"detail": f"Role revoked: {_url('postgresql', 'u', CANONICAL_MARKER, 'db/x')}"}
        )
        assert _safe_detail(bad_resp) == "authentication failed"
        long_resp = httpx.Response(403, json={"detail": "x" * 250})
        assert _safe_detail(long_resp) == "authentication failed"
        bearer_resp = httpx.Response(403, json={"detail": "Invalid Bearer eyJabc"})
        assert _safe_detail(bearer_resp) == "authentication failed"
        ok_resp = httpx.Response(403, json={"detail": "Role revoked"})
        assert _safe_detail(ok_resp) == "Role revoked"
    finally:
        asyncio.run(sched_client.aclose())


@pytest.mark.asyncio
async def test_t10_concurrent_interleaved_two_app_graphql_and_manual_token_absent():
    from src.app_factory import create_app
    from src.config.settings import Settings
    from src.runtime import RosGisHttpClients

    cfg_a = Settings.from_monolith_config(
        _make_monolith_like_config(environment="production")
    )
    cfg_b = Settings.from_monolith_config(
        _make_monolith_like_config(environment="development")
    )
    sched_client = httpx.AsyncClient(
        transport=_make_scheduler_transport({"op": "operator"})
    )
    app_a = create_app(cfg_a, http_clients=RosGisHttpClients(scheduler=sched_client))
    app_b = create_app(cfg_b, http_clients=RosGisHttpClients(scheduler=sched_client))

    @asynccontextmanager
    async def _repo_for(label: str):
        yield SimpleNamespace(
            get_section=AsyncMock(
                return_value={
                    "section_id": label,
                    "zone": 1,
                    "area_rai": 10.0,
                    "crop_type": "rice",
                    "soil_type": "clay",
                    "elevation_m": 200.0,
                    "delivery_gate": "G1",
                }
            )
        )

    app_a.state.runtime.db_manager.get_section_repository = lambda: _repo_for("APP_A")
    app_b.state.runtime.db_manager.get_section_repository = lambda: _repo_for("APP_B")

    async with (
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app_a), base_url="http://a.test") as ca,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app_b), base_url="http://b.test") as cb,
    ):
        ra, rb, rm = await asyncio.gather(
            ca.post(
                "/graphql",
                headers={"Authorization": "Bearer op"},
                json={"query": '{ section(id: "S") { sectionId } }'},
            ),
            cb.post(
                "/graphql",
                headers={"Authorization": "Bearer op"},
                json={"query": '{ section(id: "S") { sectionId } }'},
            ),
            ca.post("/api/v1/water-requirements/runs", json={"asOfDate": "2026-07-16"}),
        )
        assert ra.json()["data"]["section"]["sectionId"] == "APP_A"
        assert rb.json()["data"]["section"]["sectionId"] == "APP_B"
        assert rm.status_code == 503
    await sched_client.aclose()


@pytest.mark.asyncio
async def test_r3_weekly_summary_adapter_and_trusted_auth_error():
    from src.app_factory import create_app
    from src.config.settings import Settings
    from src.runtime import RosGisHttpClients

    cfg = Settings.from_monolith_config(_make_monolith_like_config())
    sched_client = httpx.AsyncClient(
        transport=_make_scheduler_transport({"op": "operator"})
    )
    app = create_app(cfg, http_clients=RosGisHttpClients(scheduler=sched_client))

    summary_payload = {
        "week": "2026-W30",
        "total_sections": 4,
        "total_planned_m3": 1000.0,
        "total_delivered_m3": 850.0,
        "average_efficiency": 0.85,
        "total_deficit_m3": 150.0,
        "sections_with_deficit": 2,
    }

    @asynccontextmanager
    async def _perf_repo():
        yield SimpleNamespace(get_weekly_summary=AsyncMock(return_value=summary_payload))

    @asynccontextmanager
    async def _empty_perf_repo():
        yield SimpleNamespace(
            get_weekly_summary=AsyncMock(
                return_value={
                    "week": "2026-W31",
                    "total_sections": 0,
                    "total_planned_m3": 0.0,
                    "total_delivered_m3": 0.0,
                    "average_efficiency": 0.0,
                    "total_deficit_m3": 0.0,
                    "sections_with_deficit": 0,
                }
            )
        )

    @asynccontextmanager
    async def _spoofed_perm_repo():
        err = PermissionError("Insufficient permissions")
        err.extensions = {"leak": CANONICAL_MARKER}  # type: ignore[attr-defined]
        raise err
        yield  # pragma: no cover

    app.state.runtime.db_manager.async_session = object()
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://gql.test"
        ) as c:
            app.state.runtime.db_manager.get_performance_repository = _perf_repo
            r_ok = await c.post(
                "/graphql",
                headers={"Authorization": "Bearer op"},
                json={
                    "query": '{ weeklyPerformanceSummary(week: "2026-W30") { week totalPlannedM3 totalDeliveredM3 overallEfficiency sectionsServed sectionsWithDeficit } }'
                },
            )
            assert not r_ok.json().get("errors")
            assert r_ok.json()["data"]["weeklyPerformanceSummary"] == {
                "week": "2026-W30",
                "totalPlannedM3": 1000.0,
                "totalDeliveredM3": 850.0,
                "overallEfficiency": 0.85,
                "sectionsServed": 4,
                "sectionsWithDeficit": 2,
            }

            app.state.runtime.db_manager.get_performance_repository = _empty_perf_repo
            r_empty = await c.post(
                "/graphql",
                headers={"Authorization": "Bearer op"},
                json={
                    "query": '{ weeklyPerformanceSummary(week: "2026-W31") { week } }'
                },
            )
            assert not r_empty.json().get("errors")
            assert r_empty.json()["data"]["weeklyPerformanceSummary"] is None

            # H2: unrelated PermissionError with allowlisted message + private extensions is masked
            app.state.runtime.db_manager.get_section_repository = _spoofed_perm_repo
            r_spoof = await c.post(
                "/graphql",
                headers={"Authorization": "Bearer op"},
                json={"query": '{ section(id: "S1") { sectionId } }'},
            )
            assert r_spoof.json()["errors"][0]["message"] == "Unexpected error."
            assert CANONICAL_MARKER not in r_spoof.text
            assert "leak" not in r_spoof.text

            # Genuine RBAC denial from require_graphql_role remains intact
            r_rbac = await c.post(
                "/graphql",
                headers={"Authorization": "Bearer op"},
                json={"query": 'mutation { recalculatePriorities(week: "2026-W30") }'},
            )
            assert r_rbac.json()["errors"][0]["message"] == "Insufficient permissions"
    finally:
        await sched_client.aclose()


def test_r3_legacy_sync_url_guards_m6_context_and_cors_500(monkeypatch):
    from src.app_factory import create_app
    from src.config.settings import Settings, validate_ros_legacy_sync_url
    from src.runtime import RosGisHttpClients

    for bad_url in (
        "http://[0:0:0:0:0:0:0:1]:3047",
        "http://127.0.0.2:3047",
        "http://127.1:3047",
        "http://2130706433:3047",
        "http://0x7f000001:3047",
        "http://0177.0.0.1:3047",
        "http://0:3047",
        "http://ros-gis\u3002internal:3047",
        "http://custom-ros.internal:3998\n",
        "http://custom-ros.internal\x01:3998",
        "http://localhost:3047",
        "http://ros-gis.internal.:3998",
    ):
        with pytest.raises(ValueError):
            validate_ros_legacy_sync_url(bad_url)

    # Standalone rejects self-loop even when use_mock_server=True
    with pytest.raises(ValueError):
        Settings(
            _env_file=None,
            ros_legacy_sync_enabled=True,
            use_mock_server=True,
            ros_service_url="http://localhost:3047",
        )

    # M6: both __cause__ and __context__ are None
    bad_cfg = _make_monolith_like_config(
        postgres_url=_url("postgresql", "svc", CANONICAL_MARKER, "db.internal/munbon"),
        raw_pool_max=0,
    )
    with pytest.raises(ValueError) as exc_info:
        Settings.from_monolith_config(bad_cfg)
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__context__ is None
    assert CANONICAL_MARKER not in str(exc_info.value)

    # Runtime-mutated self-loop URL fails closed with 503 and 0 outbound calls on /sync/trigger
    cfg = Settings.from_monolith_config(
        _make_monolith_like_config(
            cors_origins="https://ops.example.com",
            ros_legacy_sync_enabled=True,
            ros_service_url="http://custom-ros.internal:3998",
            gis_service_url="http://custom-gis.internal:3997",
        )
    )
    outbound = []

    def _boom_transport(req: httpx.Request):
        outbound.append(str(req.url))
        if "/ros/areas/" in req.url.path:
            return httpx.Response(200, json={"data": {"totalAreaRai": 50.0}})
        if "/ros/calendar/area/" in req.url.path:
            return httpx.Response(200, json={"data": []})
        return httpx.Response(200, json={})

    sched_client = httpx.AsyncClient(
        transport=_make_scheduler_transport({"adm": "admin", "op": "operator"})
    )
    ros_client = httpx.AsyncClient(transport=httpx.MockTransport(_boom_transport))
    try:
        app = create_app(
            cfg, http_clients=RosGisHttpClients(scheduler=sched_client, ros=ros_client)
        )
        sync_spy = 0
        orig_sync = app.state.runtime.ros_sync_service.sync_ros_calculations

        async def _spied_sync(section_ids):
            nonlocal sync_spy
            sync_spy += 1
            return await orig_sync(section_ids)

        app.state.runtime.ros_sync_service.sync_ros_calculations = _spied_sync
        client = TestClient(app, raise_server_exceptions=False)

        # Positive control: valid ROS + GIS URLs reach the controlled transport
        r_ok = client.post(
            "/api/v1/sync/trigger",
            headers={"Authorization": "Bearer adm"},
            json=["S1"],
        )
        assert r_ok.status_code == 200
        assert sync_spy == 1
        assert any("http://custom-ros.internal:3998" in u for u in outbound)

        # Mutate to noncanonical/loopback URLs -> 503 BEFORE calling sync_ros_calculations
        for bad_mut in (
            "http://127.0.0.2:3047",
            "http://127.1:3047",
            "http://2130706433:3047",
            "http://0x7f000001:3047",
            "http://ros-gis\u3002internal:3047",
        ):
            outbound.clear()
            sync_spy = 0
            mutated = cfg.model_copy(update={"ros_service_url": bad_mut})
            app.state.settings_getter = lambda m=mutated: m
            r_trig = client.post(
                "/api/v1/sync/trigger",
                headers={"Authorization": "Bearer adm"},
                json=["S1"],
            )
            assert r_trig.status_code == 503, bad_mut
            assert sync_spy == 0, bad_mut
            assert outbound == [], bad_mut

        # R3-M4: disabled (localhost) -> enabled (valid external URL) dispatches to NEW URL
        outbound.clear()
        disabled_cfg = Settings.from_monolith_config(
            _make_monolith_like_config(
                cors_origins="https://ops.example.com",
                ros_legacy_sync_enabled=False,
                ros_service_url="http://localhost:3047",
                gis_service_url="http://custom-gis.internal:3997",
            )
        )
        app_dyn = create_app(
            disabled_cfg,
            http_clients=RosGisHttpClients(scheduler=sched_client, ros=ros_client),
        )
        enabled_cfg = disabled_cfg.model_copy(
            update={
                "ros_legacy_sync_enabled": True,
                "ros_service_url": "http://new-ros.internal:4001",
            }
        )
        app_dyn.state.settings_getter = lambda: enabled_cfg
        r_dyn = TestClient(app_dyn).post(
            "/api/v1/sync/trigger",
            headers={"Authorization": "Bearer adm"},
            json=["S1"],
        )
        assert r_dyn.status_code == 200
        assert any("http://new-ros.internal:4001" in u for u in outbound)
        assert not any("localhost:3047" in u for u in outbound)

        # Restore valid getter for CORS 500 check
        app.state.settings_getter = lambda: cfg

        # CORS headers preserved on unhandled 500 JSON emitted by _SanitizedBoundaryMiddleware
        class _BoomDb:
            async def get_section(self, section_id: str):
                raise RuntimeError(f"db-boom-{CANONICAL_MARKER}")

        app.state.db_manager = _BoomDb()
        r_500 = client.get(
            "/api/v1/sections/S1",
            headers={
                "Authorization": "Bearer op",
                "Origin": "https://ops.example.com",
            },
        )
        assert r_500.status_code == 500
        assert r_500.headers.get("cache-control") == "no-store"
        assert r_500.headers.get("access-control-allow-origin") == "https://ops.example.com"
        assert CANONICAL_MARKER not in r_500.text
    finally:
        asyncio.run(sched_client.aclose())
        asyncio.run(ros_client.aclose())


@pytest.mark.asyncio
async def test_r3_custom_standalone_app_uses_custom_settings_not_process_globals(
    monkeypatch,
):
    from src import main as standalone_main
    from src.config.settings import Settings

    seen_urls: list[str] = []

    async def _fake_request(self, service, method, url, **kwargs):
        seen_urls.append(f"{service}:{method}:{url}")
        req = httpx.Request(method, url)
        if "/ros/areas/" in url:
            return httpx.Response(200, json={"data": {"totalAreaRai": 100.0}}, request=req)
        if "/ros/calendar/area/" in url:
            return httpx.Response(200, json={"data": []}, request=req)
        return httpx.Response(200, json={"data": {}}, request=req)

    from water_planning_core.services.integration_client import IntegrationClient

    monkeypatch.setattr(IntegrationClient, "_request", _fake_request)
    monkeypatch.setattr(standalone_main.settings, "use_mock_server", True)
    monkeypatch.setattr(
        standalone_main.settings, "ros_service_url", "http://localhost:3047"
    )
    monkeypatch.setattr(
        standalone_main.settings, "gis_service_url", "http://global-gis.internal:9999"
    )
    custom_cfg = Settings(
        _env_file=None,
        ros_legacy_sync_enabled=True,
        use_mock_server=False,
        ros_service_url="http://custom-ros.internal:3998",
        gis_service_url="http://custom-gis.internal:3997",
    )
    custom_app = standalone_main.create_app(custom_cfg)
    sm = custom_app.state.runtime.ros_sync_service._spatial_mapping_factory()
    assert sm.db is standalone_main.db_manager
    assert sm._use_mock is False
    res = await custom_app.state.runtime.ros_sync_service.sync_ros_calculations(["S1"])
    assert res["success"] is True
    assert any("http://custom-ros.internal:3998" in u for u in seen_urls)
    assert not any("localhost:3047" in u for u in seen_urls)


@pytest.mark.asyncio
async def test_r4_custom_standalone_proxy_owns_lifecycle_state(monkeypatch):
    from src import main as standalone_main
    from src.config.settings import Settings
    from water_planning_core.services import ros_sync_service as core_rss

    sync_runs = 0
    started_evt = asyncio.Event()
    gate_evt = asyncio.Event()

    async def _fake_sync_all():
        nonlocal sync_runs
        sync_runs += 1
        started_evt.set()
        return {"success": True, "synced_count": 0}

    async def _fake_sleep(_seconds):
        await gate_evt.wait()

    custom_cfg = Settings(
        _env_file=None,
        ros_legacy_sync_enabled=True,
        use_mock_server=False,
        ros_service_url="http://custom-ros.internal:3998",
        gis_service_url="http://custom-gis.internal:3997",
    )
    custom_app = standalone_main.create_app(custom_cfg)
    rt = custom_app.state.runtime
    delegate = object.__getattribute__(rt.ros_sync_service, "_delegate")
    # Exercise real start_periodic_sync/stop_periodic_sync; stub only work & sleep.
    monkeypatch.setattr(delegate, "sync_all_sections", _fake_sync_all)
    monkeypatch.setattr(core_rss.asyncio, "sleep", _fake_sleep)

    # 1. Singleton is_running=True must NOT block custom app start_sync()
    monkeypatch.setattr(standalone_main.ros_sync_service, "is_running", True)
    assert delegate.is_running is False
    r1 = await rt.start_sync()
    assert r1["status"] == "started"
    await asyncio.wait_for(started_evt.wait(), timeout=5.0)
    assert sync_runs == 1
    assert delegate.is_running is True
    assert rt.ros_sync_service.is_running is True

    # 2. Normal stop + restart resets delegate.is_running via proxy (no shadow attr)
    r_stop = await rt.stop_sync()
    assert r_stop["status"] == "stopped"
    assert rt.ros_sync_service.is_running is False
    assert delegate.is_running is False
    assert "is_running" not in object.__getattribute__(rt.ros_sync_service, "__dict__")

    started_evt.clear()
    gate_evt.clear()
    monkeypatch.setattr(standalone_main.ros_sync_service, "is_running", False)
    r2 = await rt.start_sync()
    assert r2["status"] == "started"
    await asyncio.wait_for(started_evt.wait(), timeout=5.0)
    assert sync_runs == 2
    assert delegate.is_running is True

    # 3. Unexpected task cancellation leaves delegate.is_running True until rt.start_sync clears it
    rt.sync_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await rt.sync_task
    assert delegate.is_running is True
    started_evt.clear()
    gate_evt.clear()
    r3 = await rt.start_sync()
    assert r3["status"] == "started"
    await asyncio.wait_for(started_evt.wait(), timeout=5.0)
    assert sync_runs == 3
    assert delegate.is_running is True
    await rt.stop_sync()
    assert delegate.is_running is False


@pytest.mark.asyncio
async def test_r5_default_standalone_swap_wrapping_mid_sync_and_start_sh(monkeypatch):
    from pathlib import Path
    from src import main as standalone_main
    from src.api.auth import require_admin_principal
    from src.app_factory import create_app
    from src.config.settings import Settings
    from src.runtime import RosGisHttpClients
    from water_planning_core.services import ros_sync_service as core_rss
    from water_planning_core.services.integration_client import IntegrationClient

    seen_urls: list[str] = []

    async def _fake_request(self, service, method, url, **kwargs):
        seen_urls.append(f"{service}:{method}:{url}")
        req = httpx.Request(method, url)
        if "/ros/areas/" in url:
            return httpx.Response(200, json={"data": {"totalAreaRai": 50.0}}, request=req)
        if "/ros/calendar/area/" in url:
            return httpx.Response(200, json={"data": []}, request=req)
        return httpx.Response(200, json={}, request=req)

    monkeypatch.setattr(IntegrationClient, "_request", _fake_request)
    monkeypatch.setattr(standalone_main.settings, "ros_legacy_sync_enabled", False)
    monkeypatch.setattr(standalone_main.settings, "ros_service_url", "http://localhost:3047")
    monkeypatch.setattr(standalone_main.settings, "gis_service_url", "http://custom-gis.internal:3997")

    enabled_cfg = standalone_main.settings.model_copy(
        update={
            "ros_legacy_sync_enabled": True,
            "ros_service_url": "http://new-ros.internal:4001",
            "gis_service_url": "http://custom-gis.internal:3997",
        }
    )

    # R3-M4: both main.app and main.create_app() follow swapped app.state.settings_getter
    for target_app in (standalone_main.app, standalone_main.create_app()):
        seen_urls.clear()
        orig_getter = target_app.state.settings_getter
        target_app.dependency_overrides[require_admin_principal] = lambda: None
        try:
            target_app.state.settings_getter = lambda: enabled_cfg
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=target_app), base_url="http://test"
            ) as c:
                r = await c.post("/api/v1/sync/trigger", json=["S1"])
            assert r.status_code == 200
            assert any("http://new-ros.internal:4001" in u for u in seen_urls)
            assert not any("localhost:3047" in u for u in seen_urls)
        finally:
            target_app.state.settings_getter = orig_getter
            target_app.dependency_overrides.pop(require_admin_principal, None)

    # R4-L1: wrapping original settings_getter on default and custom standalone apps has zero recursion
    custom_cfg = Settings(
        _env_file=None,
        ros_legacy_sync_enabled=True,
        use_mock_server=False,
        ros_service_url="http://custom-ros.internal:3998",
        gis_service_url="http://custom-gis.internal:3997",
    )
    for target_app in (standalone_main.create_app(), standalone_main.create_app(custom_cfg)):
        seen_urls.clear()
        orig_getter = target_app.state.settings_getter
        target_app.state.settings_getter = lambda o=orig_getter: o().model_copy(
            update={
                "ros_legacy_sync_enabled": True,
                "ros_service_url": "http://wrapped-ros.internal:4002",
                "gis_service_url": "http://custom-gis.internal:3997",
            }
        )
        assert target_app.state.runtime.active_settings().ros_service_url == "http://wrapped-ros.internal:4002"
        res = await target_app.state.runtime.ros_sync_service.sync_ros_calculations(["S1"])
        assert res["success"] is True
        assert any("http://wrapped-ros.internal:4002" in u for u in seen_urls)

    # R4-M1 (a): mid-operation config flip during section discovery -> 503 & 0 ROS calls
    seen_urls.clear()
    cfg = Settings.from_monolith_config(
        _make_monolith_like_config(
            ros_legacy_sync_enabled=True,
            ros_service_url="http://custom-ros.internal:3998",
            gis_service_url="http://custom-gis.internal:3997",
        )
    )
    disabled_cfg = cfg.model_copy(
        update={
            "ros_legacy_sync_enabled": False,
            "ros_service_url": "http://localhost:3047",
        }
    )
    sched_cli = httpx.AsyncClient(transport=_make_scheduler_transport({"adm": "admin"}))
    try:
        app_mid = create_app(cfg, http_clients=RosGisHttpClients(scheduler=sched_cli))
        state_holder = {"cfg": cfg}
        app_mid.state.settings_getter = lambda: state_holder["cfg"]

        class _FlippingSpatial:
            async def get_sections_by_zone(self, zone: int):
                state_holder["cfg"] = disabled_cfg
                return [{"section_id": "S1"}] if zone == 1 else []

        app_mid.state.runtime.ros_sync_service._spatial_mapping_factory = (
            lambda: _FlippingSpatial()
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_mid), base_url="http://mid.test"
        ) as c:
            r_mid = await c.post(
                "/api/v1/sync/trigger",
                headers={"Authorization": "Bearer adm"},
            )
        assert r_mid.status_code == 503
        assert seen_urls == []

        # R4-M1 (b) + R5-L2: disabled iteration 2 performs 0 zone lookups & 0 ROS calls; assert outside loop
        state_holder["cfg"] = cfg
        seen_urls.clear()
        iter_urls: list[list[str]] = []
        iter_zones: list[int] = []
        zone_count = 0
        sleep_args: list[float] = []
        done_evt = asyncio.Event()

        class _OneSectionSpatial:
            async def get_sections_by_zone(self, zone: int):
                nonlocal zone_count
                zone_count += 1
                return [{"section_id": "S1"}] if zone == 1 else []

        app_mid.state.runtime.ros_sync_service._spatial_mapping_factory = (
            lambda: _OneSectionSpatial()
        )

        async def _two_iter_sleep(seconds):
            sleep_args.append(seconds)
            iter_urls.append(list(seen_urls))
            iter_zones.append(zone_count)
            seen_urls.clear()
            if len(sleep_args) == 1:
                state_holder["cfg"] = disabled_cfg
                return
            app_mid.state.runtime.ros_sync_service.stop_periodic_sync()
            done_evt.set()

        monkeypatch.setattr(core_rss.asyncio, "sleep", _two_iter_sleep)
        task = asyncio.create_task(
            app_mid.state.runtime.ros_sync_service.start_periodic_sync()
        )
        await asyncio.wait_for(done_evt.wait(), timeout=5.0)
        await task
        assert sleep_args == [3600, 60]
        assert len(iter_urls) == 2
        assert any("http://custom-ros.internal:3998" in u for u in iter_urls[0])
        assert iter_zones[0] == 6
        assert iter_urls[1] == []
        assert iter_zones[1] == 6

        # R5-L1: overlapping active-crop sync A/B keep isolated ROS & GIS snapshots
        from datetime import date, timedelta

        today = date.today()
        active_cal = [
            {
                "cropType": "rice",
                "plantingDate": (today - timedelta(days=7)).isoformat(),
                "harvestDate": (today + timedelta(days=30)).isoformat(),
            }
        ]
        a_paused = asyncio.Event()
        release_a = asyncio.Event()
        overlap_events: list[tuple[str, str, object]] = []

        async def _overlap_request(self, service, method, url, **kwargs):
            overlap_events.append((service, url, kwargs.get("json")))
            req = httpx.Request(method, url)
            if "ros-a.internal" in url and "/ros/areas/" in url:
                a_paused.set()
                await asyncio.wait_for(release_a.wait(), timeout=5.0)
            if "/ros/areas/" in url:
                return httpx.Response(200, json={"data": {"totalAreaRai": 25.0}}, request=req)
            if "/ros/calendar/area/" in url:
                return httpx.Response(200, json={"data": active_cal}, request=req)
            return httpx.Response(200, json={"success": True}, request=req)

        monkeypatch.setattr(IntegrationClient, "_request", _overlap_request)
        cfg_a = cfg.model_copy(
            update={
                "ros_service_url": "http://ros-a.internal:4101",
                "gis_service_url": "http://gis-a.internal:4201",
            }
        )
        cfg_b = cfg.model_copy(
            update={
                "ros_service_url": "http://ros-b.internal:4102",
                "gis_service_url": "http://gis-b.internal:4202",
            }
        )
        cfg_c = cfg.model_copy(
            update={
                "ros_service_url": "http://ros-c.internal:4103",
                "gis_service_url": "http://gis-c.internal:4203",
            }
        )
        state_holder["cfg"] = cfg_a
        app_ov = create_app(cfg_a, http_clients=RosGisHttpClients(scheduler=sched_cli))
        app_ov.state.settings_getter = lambda: state_holder["cfg"]
        task_a = asyncio.create_task(
            app_ov.state.runtime.ros_sync_service.sync_ros_calculations(["SA"])
        )
        await asyncio.wait_for(a_paused.wait(), timeout=5.0)
        state_holder["cfg"] = cfg_b
        res_b = await app_ov.state.runtime.ros_sync_service.sync_ros_calculations(["SB"])
        release_a.set()
        res_a = await task_a
        assert res_a["success"] is True and res_b["success"] is True
        gis_posts = [(u, body) for s, u, body in overlap_events if s == "gis"]
        assert len(gis_posts) == 2
        by_section = {
            row["sectionId"]: u
            for u, body in gis_posts
            for row in (body.get("demands", []) if isinstance(body, dict) else [])
        }
        assert "http://gis-a.internal:4201" in by_section["SA"]
        assert "http://gis-b.internal:4202" in by_section["SB"]
        # Verify ContextVar pinning was restored after both calls finished
        state_holder["cfg"] = cfg_c
        assert app_ov.state.runtime.integration_client.base_urls["gis"] == "http://gis-c.internal:4203"
    finally:
        await sched_cli.aclose()

    # start.sh H2: no PYTHONPATH .../src export, still runs uvicorn src.main:app
    start_sh = (Path(__file__).resolve().parents[2] / "start.sh").read_text(encoding="utf-8")
    assert "PYTHONPATH" not in start_sh
    assert "uvicorn src.main:app" in start_sh


@pytest.mark.asyncio
async def test_r6_malformed_gis_urls_rejected_with_sentinel_borrowed_client():
    from src.app_factory import create_app
    from src.config.settings import Settings
    from src.runtime import RosGisHttpClients

    cfg = Settings.from_monolith_config(
        _make_monolith_like_config(
            ros_legacy_sync_enabled=True,
            ros_service_url="http://custom-ros.internal:3998",
            gis_service_url="http://custom-gis.internal:3997",
        )
    )
    gis_calls: list[str] = []
    ros_calls: list[str] = []

    def _sentinel_gis(req: httpx.Request):
        gis_calls.append(str(req.url))
        return httpx.Response(200, json={"success": True})

    def _sentinel_ros(req: httpx.Request):
        ros_calls.append(str(req.url))
        if "/ros/areas/" in req.url.path:
            return httpx.Response(200, json={"data": {"totalAreaRai": 50.0}})
        return httpx.Response(200, json={"data": []})

    sched_cli = httpx.AsyncClient(transport=_make_scheduler_transport({"adm": "admin"}))
    bad_gis_client = httpx.AsyncClient(
        base_url="http://client-default.invalid",
        transport=httpx.MockTransport(_sentinel_gis),
    )
    ok_ros_client = httpx.AsyncClient(transport=httpx.MockTransport(_sentinel_ros))
    try:
        app_gis = create_app(
            cfg,
            http_clients=RosGisHttpClients(
                scheduler=sched_cli, ros=ok_ros_client, gis=bad_gis_client
            ),
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_gis), base_url="http://gis.test"
        ) as c:
            r_pos = await c.post(
                "/api/v1/sync/trigger",
                headers={"Authorization": "Bearer adm"},
                json=["S1"],
            )
            assert r_pos.status_code == 200
            assert any("http://custom-ros.internal:3998" in u for u in ros_calls)

            for bad_gis in (
                "",
                "gis-relative",
                "http://bad:99999",
                "http://[::1",
                "http://[invalid",
                "http://gis.internal\n:3007",
                _url("http", "u", "p", "gis.internal:3007"),
            ):
                ros_calls.clear()
                gis_calls.clear()
                bad_cfg = cfg.model_copy(update={"gis_service_url": bad_gis})
                app_gis.state.settings_getter = lambda bc=bad_cfg: bc
                r_bad = await c.post(
                    "/api/v1/sync/trigger",
                    headers={"Authorization": "Bearer adm"},
                    json=["S1"],
                )
                assert r_bad.status_code == 503, bad_gis
                assert ros_calls == [], bad_gis
                assert gis_calls == [], bad_gis
                r_bad_all = await c.post(
                    "/api/v1/sync/trigger",
                    headers={"Authorization": "Bearer adm"},
                )
                assert r_bad_all.status_code == 503, bad_gis
                assert ros_calls == [], bad_gis
                assert gis_calls == [], bad_gis
    finally:
        await bad_gis_client.aclose()
        await ok_ros_client.aclose()
        await sched_cli.aclose()


def test_w2_s2a_ros_gis_production_metrics_isolation_and_collision():
    """T05: Real ros_gis_integration_* collectors, custom registry preservation, collision fail-closed."""
    from prometheus_client import CollectorRegistry, Counter, REGISTRY
    from prometheus_client.parser import text_string_to_metric_families

    from src.app_factory import create_app
    from src.config.settings import Settings
    from src.runtime import RosGisHttpClients

    before_global = set(REGISTRY._names_to_collectors.keys())
    cfg = Settings.from_monolith_config(
        _make_monolith_like_config(
            environment="production",
            cors_origins="https://a.example.com",
            raw_pool_max=3,
            sa_pool_max=2,
        )
    )
    reg_custom = CollectorRegistry()
    Counter("ros_gis_custom_marker", "custom", registry=reg_custom).inc(7)

    sched_cli = httpx.AsyncClient(
        transport=_make_scheduler_transport({"adm": "admin"})
    )
    try:
        app = create_app(
            cfg,
            http_clients=RosGisHttpClients(scheduler=sched_cli),
            metrics_registry=reg_custom,
        )
        assert set(REGISTRY._names_to_collectors.keys()) == before_global
        app.state.runtime.db_manager.initialize = AsyncMock(return_value=None)
        app.state.runtime.db_manager.close = AsyncMock(return_value=None)

        with TestClient(app) as client:
            assert client.get("/health").status_code == 200
            assert client.get("/api/v1/sections/SEC-CANARY-999").status_code == 401
            assert client.get("/missing-secret-path-999").status_code == 404
            assert client.request("BREW", "/missing-secret-path-999").status_code in (404, 405)
            body = client.get("/metrics", headers={"Authorization": "Bearer adm"}).text

        assert "/missing-secret-path-999" not in body
        assert "SEC-CANARY-999" not in body
        assert "BREW" not in body
        assert "ros_gis_integration_ready" not in body
        assert "ros_gis_custom_marker_total 7.0" in body

        fams = {f.name: f for f in text_string_to_metric_families(body)}
        assert "ros_gis_integration_service_info" in fams
        assert "ros_gis_integration_http_requests" in fams
        assert "ros_gis_integration_http_request_duration_seconds" in fams
        req_samples = {
            (s.labels["method"], s.labels["route"], s.labels["status_class"]): s.value
            for s in fams["ros_gis_integration_http_requests"].samples
            if s.name == "ros_gis_integration_http_requests_total"
        }
        assert req_samples.get(("GET", "/health", "2xx")) == 1.0
        assert req_samples.get(("GET", "/api/v1/sections/{section_id}", "4xx")) == 1.0
        assert req_samples.get(("GET", "__unmatched__", "4xx")) == 1.0
        assert req_samples.get(("OTHER", "__unmatched__", "4xx")) == 1.0

        dur_counts = {
            (s.labels["method"], s.labels["route"]): s.value
            for s in fams["ros_gis_integration_http_request_duration_seconds"].samples
            if s.name == "ros_gis_integration_http_request_duration_seconds_count"
        }
        dur_sums = {
            (s.labels["method"], s.labels["route"]): s.value
            for s in fams["ros_gis_integration_http_request_duration_seconds"].samples
            if s.name == "ros_gis_integration_http_request_duration_seconds_sum"
        }
        assert dur_counts.get(("GET", "/health")) == 1.0
        assert dur_counts.get(("GET", "/api/v1/sections/{section_id}")) == 1.0
        assert dur_sums[("GET", "/health")] >= 0.0
        for s in fams["ros_gis_integration_http_request_duration_seconds"].samples:
            if s.name.endswith(("_count", "_sum")):
                assert set(s.labels.keys()) == {"method", "route"}

        # M1: Explicit global REGISTRY injection rejected without mutation.
        before_global_m1 = set(REGISTRY._names_to_collectors.keys())
        with pytest.raises(ValueError, match="Global Prometheus REGISTRY"):
            create_app(
                cfg,
                http_clients=RosGisHttpClients(scheduler=sched_cli),
                metrics_registry=REGISTRY,
            )
        assert set(REGISTRY._names_to_collectors.keys()) == before_global_m1

        # M2: Transactional rollback on Counter and Histogram collisions + clean retry.
        from prometheus_client import Histogram

        for factory, metric_name in (
            (Counter, "ros_gis_integration_http_requests_total"),
            (Histogram, "ros_gis_integration_http_request_duration_seconds"),
        ):
            bad_reg = CollectorRegistry()
            conflict = factory(metric_name, "conflict", registry=bad_reg)
            before_keys = set(bad_reg._names_to_collectors.keys())
            with pytest.raises(ValueError):
                create_app(
                    cfg,
                    http_clients=RosGisHttpClients(scheduler=sched_cli),
                    metrics_registry=bad_reg,
                )
            assert set(bad_reg._names_to_collectors.keys()) == before_keys
            bad_reg.unregister(conflict)
            retried = create_app(
                cfg,
                http_clients=RosGisHttpClients(scheduler=sched_cli),
                metrics_registry=bad_reg,
            )
            assert retried.state.runtime.metrics_registry is bad_reg
    finally:
        asyncio.run(sched_cli.aclose())
