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


@pytest.mark.asyncio
async def test_w2_s1b_lazy_external_clients_and_fail_closed_guards():
    from water_planning_core.services.integration_client import (
        ExternalServiceNotConfiguredError,
        IntegrationClient,
    )
    from water_planning_core.services.ros_sync_service import RosSyncService

    empty_settings = _make_settings(
        ros_service_url="",
        gis_service_url="   ",
        use_mock_server=False,
    )
    ic = IntegrationClient(
        settings_getter=lambda: empty_settings,
        httpx_module_getter=lambda: SimpleNamespace(
            AsyncClient=lambda *a, **kw: (_ for _ in ()).throw(
                AssertionError("must not construct httpx.AsyncClient without URL")
            ),
            Timeout=httpx.Timeout,
            HTTPError=httpx.HTTPError,
        ),
    )

    with pytest.raises(ExternalServiceNotConfiguredError):
        _ = ic.ros_client
    with pytest.raises(ExternalServiceNotConfiguredError):
        _ = ic.gis_client
    with pytest.raises(ExternalServiceNotConfiguredError):
        await ic.get_crop_requirements(["S1"])
    with pytest.raises(ExternalServiceNotConfiguredError):
        await ic.push_ros_calculations_to_gis([{"sectionId": "S1"}])
    with pytest.raises(ExternalServiceNotConfiguredError):
        await ic.get_section_boundaries(["Zone_1_Section_A"])

    factory_calls = 0

    def _make_ic():
        nonlocal factory_calls
        factory_calls += 1
        return ic

    sync = RosSyncService(integration_client_factory=_make_ic)
    assert factory_calls == 0

    with pytest.raises(ExternalServiceNotConfiguredError):
        await sync.sync_ros_calculations(["S1"])
    assert factory_calls == 1

    # Accessing lazy client repeatedly returns identical instance
    assert sync.client is ic
    assert factory_calls == 1

    # Disabled sync status is strictly local/non-network
    disabled_status = await sync.get_sync_status(enabled=False)
    assert disabled_status["is_running"] is False
    assert "error" not in disabled_status

    with pytest.raises(ExternalServiceNotConfiguredError):
        await ic.get_water_demand_for_section("S1", 1)
    with pytest.raises(ExternalServiceNotConfiguredError):
        await ic.get_sections_with_demands(1, "2026-W30")

    # ROS 503 fails closed instead of fabricating "unknown" crop rows
    ros_503 = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: httpx.Response(503))
    )
    try:
        ic_503 = IntegrationClient(
            settings_getter=lambda: _make_settings(use_mock_server=False),
            http_clients={"ros": ros_503},
        )
        with pytest.raises(RuntimeError, match="crop requirements"):
            await ic_503.get_crop_requirements(["S1"])
    finally:
        await ros_503.aclose()

    # Missing GIS URL fails closed even when section list is empty
    no_gis = IntegrationClient(
        settings_getter=lambda: _make_settings(gis_service_url="", use_mock_server=False)
    )
    sync_no_gis = RosSyncService(integration_client=no_gis)
    with pytest.raises(ExternalServiceNotConfiguredError):
        await sync_no_gis.sync_ros_calculations([])

    # H4: malformed area/calendar envelopes fail closed with 0 GIS POSTs
    for case_name, area_json, cal_json in (
        ("missing_area_data", {}, {"data": []}),
        ("missing_total_area", {"data": {}}, {"data": []}),
        ("missing_cal_data", {"data": {"totalAreaRai": 50}}, {}),
        (
            "bad_cal_entry",
            {"data": {"totalAreaRai": 50}},
            {"data": [{"cropType": ""}]},
        ),
    ):
        gis_posts: list[str] = []

        def _make_ros_handler(a_json, c_json):
            def _h(req: httpx.Request):
                if "/areas/" in req.url.path:
                    return httpx.Response(200, json=a_json)
                return httpx.Response(200, json=c_json)

            return _h

        def _gis_handler(req: httpx.Request):
            gis_posts.append(str(req.url))
            return httpx.Response(200, json={"success": True})

        r_cli = httpx.AsyncClient(
            transport=httpx.MockTransport(_make_ros_handler(area_json, cal_json))
        )
        g_cli = httpx.AsyncClient(transport=httpx.MockTransport(_gis_handler))
        try:
            ic_bad = IntegrationClient(
                settings_getter=lambda: _make_settings(use_mock_server=False),
                http_clients={"ros": r_cli, "gis": g_cli},
            )
            sync_bad = RosSyncService(integration_client=ic_bad)
            res = await sync_bad.sync_ros_calculations(["S1"])
            assert res["success"] is False, case_name
            assert gis_posts == [], case_name
        finally:
            await r_cli.aclose()
            await g_cli.aclose()

    # Valid fallow calendar ({"data": []}) with valid area succeeds with 0 GIS POSTs
    fallow_posts: list[str] = []
    r_fallow = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={"data": {"totalAreaRai": 50}}
                if "/areas/" in req.url.path
                else {"data": []},
            )
        )
    )
    g_fallow = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda req: (fallow_posts.append(str(req.url)), httpx.Response(200, json={}))[1]
        )
    )
    try:
        ic_fallow = IntegrationClient(
            settings_getter=lambda: _make_settings(use_mock_server=False),
            http_clients={"ros": r_fallow, "gis": g_fallow},
        )
        sync_fallow = RosSyncService(integration_client=ic_fallow)
        res_fallow = await sync_fallow.sync_ros_calculations(["S1"])
        assert res_fallow["success"] is True
        assert fallow_posts == []
    finally:
        await r_fallow.aclose()
        await g_fallow.aclose()

    # R3-H1: mixed two-section sync with trailing malformed date or reversed range -> False & 0 GIS POSTs
    from datetime import date, timedelta

    today = date.today()
    active_entry = {
        "cropType": "rice",
        "plantingDate": (today - timedelta(days=7)).isoformat(),
        "harvestDate": (today + timedelta(days=30)).isoformat(),
    }
    for case_name, s2_cal in (
        (
            "trailing_bad_date",
            [
                active_entry,
                {
                    "cropType": "rice",
                    "plantingDate": "not-a-date",
                    "harvestDate": (today + timedelta(days=60)).isoformat(),
                },
            ],
        ),
        (
            "reversed_date_range",
            [
                {
                    "cropType": "rice",
                    "plantingDate": (today + timedelta(days=20)).isoformat(),
                    "harvestDate": (today + timedelta(days=5)).isoformat(),
                }
            ],
        ),
    ):
        r3_posts: list[str] = []

        def _make_r3_ros(s2_entries):
            def _h(req: httpx.Request):
                if "/areas/" in req.url.path:
                    return httpx.Response(200, json={"data": {"totalAreaRai": 50}})
                if req.url.path.endswith("/S1"):
                    return httpx.Response(200, json={"data": [active_entry]})
                return httpx.Response(200, json={"data": s2_entries})

            return _h

        def _r3_gis(req: httpx.Request):
            r3_posts.append(str(req.url))
            return httpx.Response(200, json={"success": True})

        r_cli = httpx.AsyncClient(transport=httpx.MockTransport(_make_r3_ros(s2_cal)))
        g_cli = httpx.AsyncClient(transport=httpx.MockTransport(_r3_gis))
        try:
            ic_r3 = IntegrationClient(
                settings_getter=lambda: _make_settings(use_mock_server=False),
                http_clients={"ros": r_cli, "gis": g_cli},
            )
            res_r3 = await RosSyncService(integration_client=ic_r3).sync_ros_calculations(
                ["S1", "S2"]
            )
            assert res_r3["success"] is False, case_name
            assert r3_posts == [], case_name
        finally:
            await r_cli.aclose()
            await g_cli.aclose()


@pytest.mark.asyncio
async def test_r3_cache_connect_cancellation_closes_handle():
    import asyncio
    from water_planning_core.services.cache_manager import CacheManager

    entered = asyncio.Event()
    gate = asyncio.Event()
    closed = 0
    attempt = 0

    class _CancelThenOkClient:
        def __init__(self, first: bool):
            self._first = first

        async def ping(self):
            if self._first:
                entered.set()
                await gate.wait()
            return True

        async def close(self):
            nonlocal closed
            closed += 1

    def _from_url(*a, **kw):
        nonlocal attempt
        attempt += 1
        return _CancelThenOkClient(first=(attempt == 1))

    cm = CacheManager(
        redis_url="redis://localhost:6379/5",
        redis_module_getter=lambda: SimpleNamespace(from_url=_from_url),
    )
    task = asyncio.create_task(cm.connect())
    await asyncio.wait_for(entered.wait(), timeout=5.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed == 1
    assert cm.redis_client is None
    assert cm._connected is False
    # Subsequent connect succeeds cleanly
    assert await cm.connect() is True
    await cm.disconnect()
    assert closed == 2


@pytest.mark.asyncio
async def test_r4_cache_connect_cancel_during_close_propagates():
    import asyncio
    from water_planning_core.services.cache_manager import CacheManager

    close_entered = asyncio.Event()
    close_release = asyncio.Event()
    close_calls = 0
    close_completed = False
    attempt = 0

    class _PingFailCancelCloseClient:
        def __init__(self, first: bool):
            self._first = first

        async def ping(self):
            if self._first:
                raise ConnectionError("redis down")
            return True

        async def close(self):
            nonlocal close_calls, close_completed
            close_calls += 1
            if self._first:
                close_entered.set()
                await close_release.wait()
                close_completed = True

    def _from_url(*a, **kw):
        nonlocal attempt
        attempt += 1
        return _PingFailCancelCloseClient(first=(attempt == 1))

    cm = CacheManager(
        redis_url="redis://localhost:6379/5",
        redis_module_getter=lambda: SimpleNamespace(from_url=_from_url),
    )
    task = asyncio.create_task(cm.connect())
    await asyncio.wait_for(close_entered.wait(), timeout=5.0)
    task.cancel()
    await asyncio.sleep(0.01)
    close_release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert close_calls == 1
    assert close_completed is True
    assert cm.redis_client is None
    assert cm._connected is False
    assert await cm.connect() is True
    await cm.disconnect()
    assert close_calls == 2


def test_r4_weekly_summary_counts_distinct_sections():
    import asyncio
    from sqlalchemy import Column, Float, Integer, String, create_engine
    from sqlalchemy.orm import Session, declarative_base
    from water_planning_core.db.repository import PerformanceRepository

    # Mirror SectionPerformance columns on sqlite in-memory (no PostGIS geometry type).
    TempBase = declarative_base()

    class _SP(TempBase):
        __tablename__ = "section_performance_test"
        performance_id = Column(Integer, primary_key=True)
        section_id = Column(String)
        week = Column(String)
        planned_m3 = Column(Float)
        delivered_m3 = Column(Float)
        efficiency = Column(Float)
        deficit_m3 = Column(Float)

    eng = create_engine("sqlite:///:memory:")
    TempBase.metadata.create_all(eng)
    with Session(eng) as sync_sess:
        sync_sess.add_all(
            [
                _SP(
                    performance_id=1,
                    section_id="A",
                    week="2026-W30",
                    planned_m3=100.0,
                    delivered_m3=80.0,
                    efficiency=0.8,
                    deficit_m3=20.0,
                ),
                _SP(
                    performance_id=2,
                    section_id="A",
                    week="2026-W30",
                    planned_m3=50.0,
                    delivered_m3=40.0,
                    efficiency=0.8,
                    deficit_m3=10.0,
                ),
                _SP(
                    performance_id=3,
                    section_id="B",
                    week="2026-W30",
                    planned_m3=60.0,
                    delivered_m3=60.0,
                    efficiency=1.0,
                    deficit_m3=0.0,
                ),
                _SP(
                    performance_id=4,
                    section_id="C",
                    week="2026-W30",
                    planned_m3=80.0,
                    delivered_m3=80.0,
                    efficiency=1.0,
                    deficit_m3=0.0,
                ),
                _SP(
                    performance_id=5,
                    section_id="C",
                    week="2026-W30",
                    planned_m3=80.0,
                    delivered_m3=65.0,
                    efficiency=0.8125,
                    deficit_m3=15.0,
                ),
            ]
        )
        sync_sess.commit()

        class _AsyncAdapter:
            async def execute(self, stmt):
                compiled = str(
                    stmt.compile(
                        dialect=eng.dialect, compile_kwargs={"literal_binds": True}
                    )
                ).replace("ros_gis.section_performance", "section_performance_test")
                from sqlalchemy import text

                return sync_sess.execute(text(compiled))

        repo = PerformanceRepository(_AsyncAdapter())  # type: ignore[arg-type]
        pop = asyncio.run(repo.get_weekly_summary("2026-W30"))
        assert pop["total_sections"] == 3
        assert pop["sections_with_deficit"] == 2
        empty = asyncio.run(repo.get_weekly_summary("2026-W99"))
        assert empty["total_sections"] == 0
        assert empty["sections_with_deficit"] == 0


@pytest.mark.asyncio
async def test_r5_cache_connect_sync_raising_close_preserves_error():
    import asyncio
    from water_planning_core.services.cache_manager import CacheManager

    calls = 0

    class _SyncCloseBoom:
        def __init__(self, exc: BaseException):
            self._exc = exc

        async def ping(self):
            raise self._exc

        def close(self):
            nonlocal calls
            calls += 1
            raise RuntimeError("sync close boom")

    # ConnectionError -> returns False without letting sync close() escape
    cm_conn = CacheManager(
        redis_url="redis://localhost:6379/5",
        redis_module_getter=lambda: SimpleNamespace(
            from_url=lambda *a, **kw: _SyncCloseBoom(ConnectionError("down"))
        ),
    )
    assert await cm_conn.connect() is False
    assert calls == 1
    assert cm_conn.redis_client is None
    assert cm_conn._connected is False

    # CancelledError -> propagates CancelledError without letting sync close() mask it
    cm_cancel = CacheManager(
        redis_url="redis://localhost:6379/5",
        redis_module_getter=lambda: SimpleNamespace(
            from_url=lambda *a, **kw: _SyncCloseBoom(asyncio.CancelledError())
        ),
    )
    with pytest.raises(asyncio.CancelledError):
        await cm_cancel.connect()
    assert calls == 2
    assert cm_cancel.redis_client is None
    assert cm_cancel._connected is False


@pytest.mark.asyncio
async def test_w2_s1b_cache_connect_serialized_and_closes_failed_handle():
    import asyncio
    from water_planning_core.services.cache_manager import CacheManager

    closed = 0

    class _FailRedisClient:
        async def ping(self):
            await asyncio.sleep(0.01)
            raise RuntimeError("redis failure marker")

        async def close(self):
            nonlocal closed
            closed += 1

    created = 0

    def _from_url(*a, **kw):
        nonlocal created
        created += 1
        return _FailRedisClient()

    # Case 1: Concurrent cold-cache connect() on failure closes every acquired handle
    cm = CacheManager(
        redis_url="redis://localhost:6379/5",
        redis_module_getter=lambda: SimpleNamespace(from_url=_from_url),
    )
    r1, r2 = await asyncio.gather(cm.connect(), cm.connect())
    assert r1 is False and r2 is False
    assert created == closed
    assert created >= 1
    assert cm.redis_client is None
    assert cm._connected is False

    # Case 2: Concurrent cold-cache connect() on success creates exactly 1 handle
    ok_created = 0
    ok_closed = 0

    class _OkRedisClient:
        async def ping(self):
            await asyncio.sleep(0.01)
            return True

        async def close(self):
            nonlocal ok_closed
            ok_closed += 1

    def _ok_from_url(*a, **kw):
        nonlocal ok_created
        ok_created += 1
        return _OkRedisClient()

    cm_ok = CacheManager(
        redis_url="redis://localhost:6379/5",
        redis_module_getter=lambda: SimpleNamespace(from_url=_ok_from_url),
    )
    ok1, ok2 = await asyncio.gather(cm_ok.connect(), cm_ok.connect())
    assert ok1 is True and ok2 is True
    assert ok_created == 1
    assert ok_closed == 0
    await cm_ok.disconnect()
    assert ok_closed == 1
    assert cm_ok.redis_client is None
    assert cm_ok._connected is False


def test_w2_s1b_scheduler_safe_detail_allowlist():
    from water_planning_core.clients.scheduler_principal_client import _safe_detail

    for unsafe in (
        "Invalid Bearer eyJhbGciOi",
        "api_" + "key=abc123",
        "failed for u:pw@db.internal",
        "Role revoked\nInjected",
    ):
        assert _safe_detail(httpx.Response(403, json={"detail": unsafe})) == "authentication failed"
    assert _safe_detail(httpx.Response(403, json={"detail": "Role revoked"})) == "Role revoked"


@pytest.mark.asyncio
async def test_w2_s1b_borrowed_http_clients_are_never_closed():
    from water_planning_core.services.integration_client import IntegrationClient

    closed: list[str] = []
    seen_urls: list[str] = []

    def _make_borrowed(label: str, payload: dict):
        async def _handler(req: httpx.Request) -> httpx.Response:
            seen_urls.append(f"{label}:{req.method}:{req.url.path}")
            return httpx.Response(200, json=payload)

        client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
        orig_aclose = client.aclose

        async def _guarded_aclose():
            closed.append(label)
            await orig_aclose()

        client.aclose = _guarded_aclose  # type: ignore[method-assign]
        return client

    flow_client = _make_borrowed("flow", {"gates": {"G1": {"max_flow_m3s": 3.0}}})
    ros_client = _make_borrowed("ros", {"data": {"waterLevelM": 2.5}})
    gis_client = _make_borrowed("gis", {"data": [{"id": "P1"}]})
    try:
        ic = IntegrationClient(
            settings_getter=lambda: _make_settings(use_mock_server=False),
            http_clients={
                "flow_monitoring": flow_client,
                "ros": ros_client,
                "gis": gis_client,
            },
            httpx_module_getter=lambda: SimpleNamespace(
                AsyncClient=lambda *a, **kw: (_ for _ in ()).throw(
                    AssertionError("borrowed client must be reused")
                ),
                Timeout=httpx.Timeout,
                HTTPError=httpx.HTTPError,
            ),
        )
        assert await ic.get_gate_states() == {"G1": {"max_flow_m3s": 3.0}}
        assert await ic.ros_client.get_weekly_water_level({"areaId": "S1"}) == {
            "waterLevelM": 2.5
        }
        assert await ic.gis_client.get_parcels() == [{"id": "P1"}]
        assert closed == []
        assert "flow:GET:/api/v1/gates/state" in seen_urls
        assert "ros:GET:/api/v1/water-levels/weekly" in seen_urls
        assert "gis:GET:/api/v1/parcels" in seen_urls
    finally:
        await flow_client.__class__.aclose(flow_client)
        await ros_client.__class__.aclose(ros_client)
        await gis_client.__class__.aclose(gis_client)


@pytest.mark.asyncio
async def test_w2_s1b_spatial_mapping_releases_session_before_nested_read():
    from contextlib import asynccontextmanager
    from water_planning_core.services.spatial_mapping import SpatialMappingService

    in_use = 0
    max_in_use = 0

    class _SingleConnDb:
        @asynccontextmanager
        async def _slot(self):
            nonlocal in_use, max_in_use
            in_use += 1
            max_in_use = max(max_in_use, in_use)
            assert in_use <= 1, "nested SQLAlchemy session checkout deadlocks 1-conn pool"
            try:
                yield
            finally:
                in_use -= 1

        @asynccontextmanager
        async def get_gate_mapping_repository(self):
            async with self._slot():
                yield SimpleNamespace(
                    get_section_mapping=AsyncMock(
                        return_value={"section_id": "S1", "gate_id": "G1"}
                    )
                )

        @asynccontextmanager
        async def get_section_repository(self):
            async with self._slot():
                yield SimpleNamespace(
                    get_section=AsyncMock(return_value={"section_id": "S1", "zone": 2})
                )

    sm = SpatialMappingService(db_manager=_SingleConnDb())
    mapping = await sm.get_section_mapping("S1")
    assert mapping is not None
    assert mapping["delivery_path"] == ["G1", "Zone_2_Node", "S1"]
    assert max_in_use == 1


@pytest.mark.asyncio
async def test_w2_s1b_cache_manager_dynamic_db_stats_and_sanitized_error():
    from water_planning_core.services.cache_manager import CacheManager

    class _FakeRedis:
        async def info(self):
            return {"used_memory_human": "1M", "db5": {"keys": 7}, "db2": {"keys": 99}}

        async def scan_iter(self, match=None):
            if False:
                yield match

    cm = CacheManager(
        redis_url=SecretStr("redis://localhost:6379/5"),
        service_name="ros-gis-integration",
    )
    cm._connected = True
    cm.redis_client = _FakeRedis()
    stats = await cm.get_cache_stats()
    assert stats["total_keys"] == 7

    class _ExplodingRedis:
        async def info(self):
            parts = ("redis", "://", "user", ":", "canary-pw", "@", "internal-redis", ":6379/5")
            raise RuntimeError("".join(parts))

    cm.redis_client = _ExplodingRedis()
    err_stats = await cm.get_cache_stats()
    assert err_stats["status"] == "error"
    assert "canary-pw" not in str(err_stats)
    assert "internal-redis" not in str(err_stats)


@pytest.mark.asyncio
async def test_w2_s1c_cache_manager_borrowed_binary_client_never_closed():
    from water_planning_core.services.cache_manager import CacheManager

    class _TextClient:
        connection_pool = SimpleNamespace(connection_kwargs={"decode_responses": True})

        async def ping(self):
            return True

        async def close(self):
            raise AssertionError("must never close borrowed")

    with pytest.raises(ValueError, match="decode_responses"):
        CacheManager(redis_url="redis://127.0.0.1:6379/2", redis_client=_TextClient())

    class _BinaryClient:
        def __init__(self):
            self.connection_pool = SimpleNamespace(
                connection_kwargs={"decode_responses": False}
            )
            self.closed = False
            self.pings = 0

        async def ping(self):
            self.pings += 1
            return True

        async def close(self):
            self.closed = True

    borrowed = _BinaryClient()
    cm = CacheManager(redis_url="redis://127.0.0.1:6379/2", redis_client=borrowed)
    assert await cm.connect() is True
    assert borrowed.pings == 1
    await cm.disconnect()
    assert borrowed.closed is False
    assert cm.redis_client is borrowed


@pytest.mark.asyncio
async def test_w2_s1c_demand_aggregator_cache_key_prevents_equal_length_collision():
    from water_planning_core.services.demand_aggregator import DemandAggregatorService

    store: dict = {}

    class _MemCache:
        async def get(self, ns, ident):
            return store.get((ns, ident))

        async def set(self, ns, ident, val, ttl=None):
            store[(ns, ident)] = val
            return True

    class _Opt:
        cache = _MemCache()

        async def initialize(self):
            return None

        async def get_sections_batch(self, section_ids):
            return {
                sid: {
                    "section_id": sid,
                    "zone": 1,
                    "area_rai": 10.0,
                    "delivery_gate": f"G-{sid}",
                }
                for sid in section_ids
            }

    svc = DemandAggregatorService(
        query_optimizer=_Opt(),
        cache=_MemCache(),
        integration_client_factory=lambda: SimpleNamespace(),
    )
    res_a = await svc.aggregate_demands(
        "2026-W01",
        [{"section_id": "S1", "volume_m3": 100.0, "area_rai": 10.0}],
    )
    res_b = await svc.aggregate_demands(
        "2026-W01",
        [{"section_id": "S2", "volume_m3": 250.0, "area_rai": 20.0}],
    )
    assert res_a[0].delivery_gate == "G-S1"
    assert res_b[0].delivery_gate == "G-S2"
    assert res_b[0].total_demand_m3 != res_a[0].total_demand_m3


@pytest.mark.asyncio
async def test_w2_s1c_ros_sync_get_sync_status_enforces_sync_guard():
    from water_planning_core.services.ros_sync_service import RosSyncService

    guard_calls = 0

    def _guard():
        nonlocal guard_calls
        guard_calls += 1
        raise RuntimeError("guard blocked status")

    svc = RosSyncService(
        integration_client_factory=lambda: SimpleNamespace(base_urls={"gis": "http://gis.invalid"}),
        spatial_mapping_factory=lambda: SimpleNamespace(),
        sync_guard=_guard,
    )
    with pytest.raises(RuntimeError, match="guard blocked status"):
        await svc.get_sync_status(enabled=True)
    assert guard_calls == 1
    disabled = await svc.get_sync_status(enabled=False)
    assert disabled["enabled"] is False
    assert guard_calls == 1
