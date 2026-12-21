"""W1-S2c tests for DI-decoupled water_planning_core clients, services, and auth."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
import httpx
from pydantic import SecretStr
import pytest


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PACKAGE_ROOT.parents[1]


def _make_settings(**overrides):
    defaults = {
        "service_name": "test-svc",
        "redis_url": "redis://localhost:6379/2",
        "cache_ttl_seconds": 300,
        "external_service_url": "http://flow.test",
        "flow_monitoring_url": "http://flow.test",
        "scheduler_url": "http://scheduler.test",
        "gis_service_url": "http://gis.test",
        "ros_service_url": "http://ros.test",
        "weather_api_url": "http://weather.test",
        "use_mock_server": False,
        "mock_server_url": "http://mock.test",
        "flow_monitoring_internal_auth": SecretStr("s2s-internal-val"),
        "min_demand_m3": 100.0,
        "demand_advance_hours": 24,
        "crop_stage_weight": 0.4,
        "moisture_deficit_weight": 0.3,
        "economic_value_weight": 0.2,
        "stress_indicator_weight": 0.1,
        "flow_monitoring_network_file": None,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


@pytest.mark.asyncio
async def test_integration_client_unified_fail_closed_and_dynamic_headers():
    from water_planning_core.services.integration_client import IntegrationClient

    state = {"settings": _make_settings(use_mock_server=False)}
    captured: list[tuple[str, str, dict | None]] = []

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, **kwargs):
            captured.append(("POST", url, kwargs.get("headers")))
            raise httpx.ConnectError("http://internal-scheduler:9999/secret-detail")

        async def get(self, url, **kwargs):
            captured.append(("GET", url, kwargs.get("headers")))
            return httpx.Response(
                200,
                json={"gates": {"G1": {"max_flow_m3s": 5.0}}},
                request=httpx.Request("GET", url),
            )

    fake_httpx = SimpleNamespace(
        AsyncClient=_FakeAsyncClient,
        Timeout=httpx.Timeout,
        HTTPError=httpx.HTTPError,
    )
    client = IntegrationClient(
        settings_getter=lambda: state["settings"],
        httpx_module_getter=lambda: fake_httpx,
    )

    assert client.base_urls["gis"] == "http://gis.test"
    assert client.base_urls["ros"] == "http://ros.test"
    assert client.ros_client.base_url == "http://ros.test"
    assert client.gis_client.base_url == "http://gis.test"

    with pytest.raises(RuntimeError, match="Failed to submit demands to scheduler"):
        await client.post_scheduler_demands({"week": "2026-W30"})

    verified = await client.verify_hydraulic_schedule([{"gate": "G1"}])
    assert verified == {
        "feasible": False,
        "warnings": ["Schedule verification unavailable"],
        "water_levels": {},
    }

    gates = await client.get_gate_states()
    assert gates == {"G1": {"max_flow_m3s": 5.0}}
    header_name = "X-Munbon-Internal-Token"
    assert captured[-1][2] == {header_name: "s2s-internal-val"}

    state["settings"] = _make_settings(use_mock_server=True)
    await client.get_gate_states()
    assert captured[-1][2] == {}


@pytest.mark.asyncio
async def test_ros_and_gis_clients_ignore_mock_server_url_and_keep_weekly_water_level():
    from water_planning_core.clients.gis_client import GISClient
    from water_planning_core.clients.ros_client import ROSClient

    mock_settings = _make_settings(use_mock_server=True)
    seen_urls: list[str] = []

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, **kwargs):
            seen_urls.append(url)
            return httpx.Response(
                200,
                json={"data": {"waterLevelM": 1.25}},
                request=httpx.Request("GET", url),
            )

    fake_httpx = SimpleNamespace(
        AsyncClient=_FakeAsyncClient,
        Timeout=httpx.Timeout,
        HTTPError=httpx.HTTPError,
    )
    ros = ROSClient(
        settings_getter=lambda: mock_settings,
        httpx_module_getter=lambda: fake_httpx,
    )
    gis = GISClient(
        settings_getter=lambda: mock_settings,
        httpx_module_getter=lambda: fake_httpx,
    )

    assert ros.base_url == "http://ros.test"
    assert gis.base_url == "http://gis.test"

    mock_demand = await ros.calculate_water_demand(
        {"areaId": "S1", "areaRai": 10, "cropType": "rice", "growthStage": "vegetative"}
    )
    assert mock_demand is not None
    assert mock_demand["areaId"] == "S1"

    weekly = await ros.get_weekly_water_level(
        {"areaId": "S1", "calendarWeek": 12, "calendarYear": 2026}
    )
    assert weekly == {"waterLevelM": 1.25}
    assert seen_urls == ["http://ros.test/api/v1/water-levels/weekly"]

    with pytest.raises(ValueError, match="base_url"):
        ROSClient()
    with pytest.raises(ValueError, match="base_url"):
        GISClient()

    # T1 MEDIUM-1 / T2 HIGH-2: mock-only ROSClient without base_url must not crash or hit httpx
    def _forbid_http(*args, **kwargs):
        raise AssertionError("httpx.AsyncClient must not be called without base_url")

    mock_only_ros = ROSClient(
        use_mock=True,
        httpx_module_getter=lambda: SimpleNamespace(
            AsyncClient=_forbid_http,
            Timeout=httpx.Timeout,
            HTTPError=httpx.HTTPError,
        ),
    )
    assert await mock_only_ros.get_weekly_water_level({"areaId": "S1"}) is None
    assert await ROSClient(use_mock=True).get_weekly_water_level(
        {"areaId": "S1", "calendarWeek": 12, "calendarYear": 2026}
    ) is None


@pytest.mark.asyncio
async def test_scheduler_principal_client_di_and_fail_closed():
    from water_planning_core.clients.scheduler_principal_client import (
        SchedulerPrincipalClient,
    )

    with pytest.raises(ValueError, match="base_url"):
        SchedulerPrincipalClient()

    # T1 MEDIUM-2: explicit base_url="" must fail closed instead of falling back to settings_getter
    with pytest.raises(ValueError, match="base_url"):
        SchedulerPrincipalClient(
            base_url="",
            settings_getter=lambda: _make_settings(scheduler_url="http://fallback.test"),
        )

    client = SchedulerPrincipalClient(
        settings_getter=lambda: _make_settings(scheduler_url="http://sched.di:3021/"),
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={"subject": "op-1", "effective_roles": ["field_team", "operator"]},
            )
        ),
    )
    assert client.base_url == "http://sched.di:3021"
    principal = await client.load_effective_principal("opaque-cred")
    assert principal.subject == "op-1"


def test_build_service_auth_dependencies_isolates_services():
    from water_planning_core.api.auth import (
        NoStoreAPIRoute,
        build_service_auth_dependencies,
        extract_bearer_credential,
        load_operator_principal,
        require_graphql_role,
    )
    from water_planning_core.clients.scheduler_principal_client import (
        SchedulerPrincipalClient,
    )
    from water_planning_core.schemas.auth import EffectivePrincipalProjection

    assert extract_bearer_credential("Bearer abc") == "abc"
    assert extract_bearer_credential("Basic abc") is None
    assert callable(load_operator_principal)

    class _CustomPrincipalClient(SchedulerPrincipalClient):
        async def load_effective_principal(self, bearer_credential: str):
            return EffectivePrincipalProjection(
                subject="svc-user",
                effective_roles=["field_team", "operator"],
            )

    deps_a = build_service_auth_dependencies(
        db_unavailable_detail="svc_a_db_unavailable",
        principal_client_cls=_CustomPrincipalClient,
    )
    deps_b = build_service_auth_dependencies(
        db_unavailable_detail="svc_b_db_unavailable",
    )
    assert deps_a.get_database_manager is not deps_b.get_database_manager
    assert deps_a.get_scheduler_principal_client is not deps_b.get_scheduler_principal_client

    app = FastAPI()
    app.router.route_class = NoStoreAPIRoute
    app.state.settings_getter = lambda: _make_settings(scheduler_url="http://svc-a.test")

    @app.get("/db")
    def read_db(_db=Depends(deps_a.get_database_manager)):
        return {"ok": True}

    @app.get("/op")
    def read_op(principal=Depends(deps_a.require_operator_principal)):
        return {"subject": principal.subject}

    tc = TestClient(app)
    r_db = tc.get("/db")
    assert r_db.status_code == 503
    assert r_db.json()["detail"] == "svc_a_db_unavailable"
    assert r_db.headers.get("cache-control") == "no-store"

    r_op = tc.get("/op", headers={"Authorization": "Bearer cred-1"})
    assert r_op.status_code == 200
    assert r_op.json() == {"subject": "svc-user"}

    built_client = deps_a.get_scheduler_principal_client(SimpleNamespace(app=app))
    assert isinstance(built_client, _CustomPrincipalClient)
    assert built_client.base_url == "http://svc-a.test"

    info = SimpleNamespace(context=SimpleNamespace(principal=None))
    with pytest.raises(PermissionError, match="Not authenticated"):
        require_graphql_role(info, "operator")


@pytest.mark.asyncio
async def test_query_optimizer_and_di_service_instantiation():
    from water_planning_core.services.cache_manager import CacheManager
    from water_planning_core.services.delivery_optimizer import DeliveryOptimizer
    from water_planning_core.services.demand_aggregator import DemandAggregatorService
    from water_planning_core.services.feedback_manager import FeedbackService
    from water_planning_core.services.priority_engine import PriorityEngine
    from water_planning_core.services.priority_resolution import (
        PriorityFactor,
        PriorityResolutionService,
    )
    from water_planning_core.services.query_optimizer import QueryOptimizer
    from water_planning_core.services.ros_sync_service import RosSyncService
    from water_planning_core.services.spatial_mapping import SpatialMappingService

    fake_cache = SimpleNamespace(get=AsyncMock(return_value=None), set=AsyncMock())
    opt = QueryOptimizer(cache=fake_cache)
    with pytest.raises(RuntimeError, match="DatabaseManager"):
        opt._require_db()
    with pytest.raises(NotImplementedError):
        await opt._ensure_indexes()
    await opt.initialize()
    assert opt.cache is fake_cache

    settings_getter = lambda: _make_settings(use_mock_server=True)
    cache_mgr = CacheManager(settings_getter=settings_getter)
    assert cache_mgr._generate_key("ns", "id") == "test-svc:ns:id"

    agg = DemandAggregatorService(
        settings_getter=settings_getter,
        cache_manager_getter=AsyncMock(return_value=fake_cache),
    )
    assert agg.query_optimizer is not None

    fb = FeedbackService(integration_client=agg.client)
    assert fb.client is agg.client

    do = DeliveryOptimizer(settings_getter=settings_getter)
    assert do.network is not None

    pe = PriorityEngine(settings_getter=settings_getter)
    assert pe.crop_stage_weight == 0.4

    pr = PriorityResolutionService(optimizer=do)
    assert PriorityFactor.CROP_STAGE in pr.factor_weights

    sync_svc = RosSyncService(
        integration_client=agg.client,
        spatial_mapping_factory=lambda: SpatialMappingService(use_mock=True),
    )
    assert sync_svc.client is agg.client

    sm = SpatialMappingService(use_mock=True)
    assert await sm.get_sections_by_zone(2)

    # T2 MEDIUM-2: analyze_query_performance checks db before cache & releases conn before get_cache_stats
    events: list[str] = []

    class _OrderConn:
        async def fetch(self, sql, *args):
            events.append("fetch")
            return []

    class _OrderDb:
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def get_connection(self):
            events.append("acquire")
            try:
                yield _OrderConn()
            finally:
                events.append("release")

    class _OrderCache:
        async def get_cache_stats(self):
            events.append("cache_stats")
            return {"status": "ok"}

    opt_no_db = QueryOptimizer(cache_manager_getter=AsyncMock(side_effect=AssertionError("must not resolve cache")))
    with pytest.raises(RuntimeError, match="DatabaseManager"):
        await opt_no_db.analyze_query_performance()

    opt_order = QueryOptimizer(db_manager=_OrderDb(), cache=_OrderCache())
    res_order = await opt_order.analyze_query_performance()
    assert res_order["cache_stats"] == {"status": "ok"}
    assert events == ["acquire", "fetch", "release", "cache_stats"]

    # T2 MEDIUM-3 / T1 LOW-3: fail-closed RuntimeError for missing cache / db
    agg_no_cache = DemandAggregatorService(
        settings_getter=settings_getter,
        query_optimizer=QueryOptimizer(cache=fake_cache),
    )
    await agg_no_cache.initialize()
    assert agg_no_cache.cache is fake_cache

    agg_direct_cache = DemandAggregatorService(
        settings_getter=settings_getter,
        cache=fake_cache,
    )
    await agg_direct_cache.initialize()
    assert agg_direct_cache.cache is fake_cache

    agg_missing_cache = DemandAggregatorService(
        settings_getter=settings_getter,
        query_optimizer=SimpleNamespace(initialize=AsyncMock(), cache=None),
    )
    with pytest.raises(RuntimeError, match="cache"):
        await agg_missing_cache.initialize()

    sm_no_db = SpatialMappingService()
    with pytest.raises(RuntimeError, match="DatabaseManager"):
        await sm_no_db.get_section("S1")
    with pytest.raises(RuntimeError, match="DatabaseManager"):
        await sm_no_db.get_sections_by_zone(2)
    with pytest.raises(RuntimeError, match="DatabaseManager"):
        await sm_no_db.get_section_mapping("S1")


def test_w1_s2c_core_modules_pass_tracked_secret_scanner():
    scanner_path = REPO_ROOT / "tools" / "security" / "scan_tracked_secrets.py"
    spec = importlib.util.spec_from_file_location("wpc_s2c_scan", scanner_path)
    assert spec is not None and spec.loader is not None
    scanner = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = scanner
    spec.loader.exec_module(scanner)

    base_ref = subprocess.check_output(
        ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], text=True
    ).strip()
    policy = scanner._load_policy(REPO_ROOT, base_ref, object_id_length=40)

    pkg_src = PACKAGE_ROOT / "src" / "water_planning_core"
    targets = [
        path
        for sub in ("api", "clients", "services")
        for path in sorted((pkg_src / sub).rglob("*.py"))
    ]
    shim_rels = (
        "api/auth.py",
        "clients/gis_client.py",
        "clients/ros_client.py",
        "clients/scheduler_principal_client.py",
        "services/cache_manager.py",
        "services/delivery_optimizer.py",
        "services/demand_aggregator.py",
        "services/feedback_manager.py",
        "services/integration_client.py",
        "services/priority_engine.py",
        "services/priority_resolution.py",
        "services/query_optimizer.py",
        "services/ros_sync_service.py",
        "services/spatial_mapping.py",
    )
    for svc in ("bff-water-planning", "ros-gis-integration"):
        for rel in shim_rels:
            targets.append(REPO_ROOT / "services" / svc / "src" / rel)
    assert targets, "expected api/clients/services modules under water_planning_core"

    blocked: list[str] = []
    for path in targets:
        rel = path.relative_to(REPO_ROOT).as_posix()
        for finding in scanner._classify_blob(rel, path.read_bytes(), policy, frozenset()):
            if finding.status == "blocked":
                blocked.append(f"{rel}:{finding.rule}:L{finding.line}")
    assert blocked == [], f"blocked secret-scan findings: {blocked}"
