"""Security, RBAC, CORS, GraphQL, and client-hygiene tests for ros-gis-integration."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
import pytest
from starlette.websockets import WebSocketDisconnect

from src import main
from src.config.settings import Settings
from src.db.database_manager import DatabaseManager
from src.services.flow_monitoring_publisher import FlowMonitoringDemandPublisher
from src.services.integration_client import IntegrationClient
from src.services.query_optimizer import QueryOptimizer
from src.services.ros_sync_service import RosSyncService

SERVICE_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = SERVICE_ROOT.parent.parent
_FLOW_INTERNAL_HEADER = "X-Munbon-Internal-Token"

ROLE_MAP = {
    "field_team": ("field_team",),
    "operator": ("field_team", "operator"),
    "supervisor": ("field_team", "operator", "supervisor"),
    "admin": ("admin", "field_team", "operator", "supervisor"),
}


def _make_principal(role_key: str):
    from src.schemas.auth import EffectivePrincipalProjection

    return EffectivePrincipalProjection(
        subject=f"user-{role_key}",
        effective_roles=list(ROLE_MAP[role_key]),
    )


def _patch_scheduler_verifier(monkeypatch, *, role_by_cred=None, error=None):
    from src.clients.scheduler_principal_client import SchedulerPrincipalClient

    mapping = role_by_cred or {}

    async def _fake_load(self, bearer_credential: str):
        if error is not None:
            raise error
        if bearer_credential not in mapping:
            from src.clients.scheduler_principal_client import SchedulerPrincipalAuthError

            raise SchedulerPrincipalAuthError(401, "Invalid credential")
        return _make_principal(mapping[bearer_credential])

    monkeypatch.setattr(
        SchedulerPrincipalClient, "load_effective_principal", _fake_load
    )


def _mock_cache(monkeypatch):
    cache = SimpleNamespace(
        _connected=True,
        get_cache_stats=AsyncMock(return_value={"hits": 1, "misses": 0}),
        delete_pattern=AsyncMock(return_value=2),
        invalidate_zone_cache=AsyncMock(return_value=None),
    )

    async def _get_cache():
        return cache

    import src.api.routes.admin as admin_routes
    import src.services.query_optimizer as qo_mod

    monkeypatch.setattr(admin_routes, "get_cache_manager", _get_cache)
    monkeypatch.setattr(qo_mod, "get_cache_manager", _get_cache)
    return cache


class _FakeConn:
    def __init__(self, row=None):
        self.row = row

    async def fetchval(self, sql, *args):
        return 1

    async def fetchrow(self, sql, *args):
        if "sections_current" in sql:
            return {"area_rai": Decimal("953")}
        if "INSERT INTO ros_gis.section_crop_settings" in sql:
            return {
                "setting_id": args[0],
                "section_id": args[1],
                "crop_type": args[2],
                "planted_area_rai": args[3],
                "expected_harvest_date": args[4],
                "source": args[5],
                "as_of_date": args[6],
                "updated_by": args[7],
            }
        return self.row

    async def fetch(self, sql, *args):
        return []


class _FakeDbManager:
    def __init__(self, healthy: bool = True, fail_conn: bool = False):
        self.healthy = healthy
        self.fail_conn = fail_conn
        self.section_calls = []
        self.zone_calls = []

    async def check_health(self):
        return {"postgres": self.healthy, "redis": self.healthy}

    @asynccontextmanager
    async def get_connection(self):
        if self.fail_conn:
            raise RuntimeError(
                "postgresql://operator:test-password@internal-db.example/munbon"
            )
        yield _FakeConn()

    async def get_section(self, section_id: str):
        self.section_calls.append(section_id)
        if section_id == "missing":
            return None
        return {"section_id": section_id, "zone": 1}

    async def get_sections_by_zone(self, zone: int):
        self.zone_calls.append(zone)
        return [{"section_id": f"01-01-01-0{zone}", "zone": zone}]


def test_settings_cors_and_flags_fail_closed(monkeypatch):
    monkeypatch.delenv("CORS_ORIGINS", raising=False)
    monkeypatch.delenv("ROS_LEGACY_SYNC_ENABLED", raising=False)
    monkeypatch.delenv("FLOW_MONITORING_INTERNAL_TOKEN", raising=False)

    default_settings = Settings(_env_file=None)
    assert default_settings.cors_origins == ""
    assert default_settings.cors_origins_list == []
    assert default_settings.ros_legacy_sync_enabled is False
    assert default_settings.flow_monitoring_internal_auth is None

    csv_settings = Settings(
        _env_file=None,
        cors_origins=" https://app.example.com , , http://localhost:3000 ",
    )
    assert csv_settings.cors_origins_list == [
        "https://app.example.com",
        "http://localhost:3000",
    ]

    monkeypatch.setenv("FLOW_MONITORING_INTERNAL_TOKEN", " " * 3)
    ws_auth_settings = Settings(_env_file=None)
    assert ws_auth_settings.flow_monitoring_internal_auth is None
    monkeypatch.delenv("FLOW_MONITORING_INTERNAL_TOKEN", raising=False)

    for env_name in ("development", "production"):
        for bad_origin in ("*", "null", "NULL", "https://a.example,*"):
            with pytest.raises(ValueError):
                Settings(_env_file=None, environment=env_name, cors_origins=bad_origin)


def test_pm2_ecosystem_does_not_default_ros_gis_cors_to_wildcard():
    source = (REPO_ROOT / "pm2-services.ecosystem.config.js").read_text(
        encoding="utf-8"
    )
    start = source.index("munbon-ros-gis-integration")
    following = source[start:]
    match = re.search(r"\n\s*name: ", following)
    block = following if match is None else following[: match.start()]
    assert "CORS_ORIGINS: pick('CORS_ORIGINS') || '*'" not in block
    assert "http://localhost:3000,http://127.0.0.1:3000" in block


def test_production_app_disables_docs_and_graphiql(monkeypatch):
    prod_settings = Settings(
        _env_file=None,
        environment="production",
        cors_origins="https://app.example.com",
        ros_legacy_sync_enabled=True,
        ros_service_url="http://custom-ros.internal:3998",
    )
    _patch_scheduler_verifier(
        monkeypatch, role_by_cred={"cred-op": "operator", "cred-adm": "admin"}
    )
    prod_app = main.create_app(prod_settings)
    client = TestClient(prod_app)

    assert prod_app.docs_url is None
    assert prod_app.redoc_url is None
    assert prod_app.openapi_url is None
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404

    assert client.get("/api/v1/status").json()["environment"] == "production"

    unauth_gql = client.get("/graphql", headers={"Accept": "text/html"})
    assert unauth_gql.status_code == 401
    assert unauth_gql.headers.get("cache-control") == "no-store"

    # With valid operator auth, production mode disables GraphiQL HTML (returns 404)
    op_gql = client.get(
        "/graphql",
        headers={"Authorization": "Bearer cred-op", "Accept": "text/html"},
    )
    assert op_gql.status_code == 404
    assert "GraphiQL" not in op_gql.text
    assert op_gql.headers.get("cache-control") == "no-store"

    # Admin sync stop endpoint remains accessible when admin authenticated
    r_stop = client.post(
        "/api/v1/sync/stop", headers={"Authorization": "Bearer cred-adm"}
    )
    assert r_stop.status_code == 200


def test_public_endpoints_and_manual_run_token_remain_intact(monkeypatch):
    fake_db = _FakeDbManager()
    monkeypatch.setattr(main.app.state, "db_manager", fake_db)
    client = TestClient(main.app)

    assert client.get("/health").status_code == 200
    assert client.get("/ready").status_code == 200
    assert client.get("/api/v1/status").status_code == 200

    # Manual runs endpoint keeps X-Munbon-Internal-Token (no Bearer JWT required)
    monkeypatch.setattr(
        main.app.state, "daily_requirement_manual_token", "manual-secret-1"
    )
    job = SimpleNamespace(
        cron="0 2 * * *",
        timezone_name="Asia/Bangkok",
        run_once=AsyncMock(
            return_value=SimpleNamespace(
                status="published",
                run_id=uuid4(),
                as_of_date=date(2026, 8, 12),
                requirement_count=10,
            )
        ),
    )
    monkeypatch.setattr(main.app.state, "daily_requirement_job", job)

    from src.api.routes import water_requirements as wr_routes

    main.app.dependency_overrides[wr_routes.get_current_time] = lambda: datetime(
        2026, 8, 11, 23, 59, 16, tzinfo=timezone.utc
    )
    try:
        forbidden = client.post(
            "/api/v1/water-requirements/runs", json={"asOfDate": "2026-08-12"}
        )
        assert forbidden.status_code == 403

        accepted = client.post(
            "/api/v1/water-requirements/runs",
            headers={_FLOW_INTERNAL_HEADER: "manual-secret-1"},
            json={"asOfDate": "2026-08-12"},
        )
        assert accepted.status_code == 200
    finally:
        main.app.dependency_overrides.pop(wr_routes.get_current_time, None)


@pytest.mark.asyncio
async def test_public_read_routes_do_not_require_bearer_auth(monkeypatch):
    import src.api.routes.water_requirements as wr_routes

    monkeypatch.setattr(wr_routes, "get_daily_requirements", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        wr_routes, "get_section_requirement_history", AsyncMock(return_value=[])
    )
    monkeypatch.setattr(main.app.state, "db_manager", _FakeDbManager())

    client = TestClient(main.app)
    r_daily = client.get(
        "/api/v1/water-requirements/daily?service_date=2026-08-12&zone=1"
    )
    r_sec = client.get(
        "/api/v1/water-requirements/sections/01-01-01-03?from=2026-08-01&to=2026-08-12"
    )
    assert r_daily.status_code == 200
    assert r_sec.status_code == 200


def test_operator_routes_and_crop_settings_rbac_fail_closed(monkeypatch):
    from src.clients.scheduler_principal_client import (
        SchedulerPrincipalContractError,
        SchedulerPrincipalUnavailableError,
    )

    fake_db = _FakeDbManager()
    monkeypatch.setattr(main.app.state, "db_manager", fake_db)
    client = TestClient(main.app)

    _patch_scheduler_verifier(
        monkeypatch,
        role_by_cred={"cred-ft": "field_team", "cred-op": "operator"},
    )

    crop_payload = {
        "cropType": "rice",
        "plantedAreaRai": "900",
        "expectedHarvestDate": "2026-11-01",
        "source": "operator-fe",
        "asOfDate": "2026-07-16",
        "updatedBy": "rid-operator",
    }

    for method, path, kwargs in [
        ("GET", "/", {}),
        ("GET", "/api/v1/sections/01-01-01-01", {}),
        ("GET", "/api/v1/zones/1/sections", {}),
        (
            "POST",
            "/api/v1/water-requirements/crop-settings/01-01-01-03",
            {"json": crop_payload},
        ),
    ]:
        r_unauth = client.request(method, path, **kwargs)
        assert r_unauth.status_code == 401
        assert r_unauth.headers.get("cache-control") == "no-store"

        r_ft = client.request(
            method,
            path,
            headers={"Authorization": "Bearer cred-ft"},
            **kwargs,
        )
        assert r_ft.status_code == 403
        assert r_ft.headers.get("cache-control") == "no-store"

        r_op = client.request(
            method,
            path,
            headers={"Authorization": "Bearer cred-op"},
            **kwargs,
        )
        assert r_op.status_code == 200
        assert r_op.headers.get("cache-control") == "no-store"

    assert fake_db.section_calls == ["01-01-01-01"]
    assert fake_db.zone_calls == [1]

    _patch_scheduler_verifier(
        monkeypatch, error=SchedulerPrincipalUnavailableError("down")
    )
    r_503 = client.post(
        "/api/v1/water-requirements/crop-settings/01-01-01-03",
        headers={"Authorization": "Bearer cred-op"},
        json=crop_payload,
    )
    assert r_503.status_code == 503
    assert r_503.headers.get("cache-control") == "no-store"

    _patch_scheduler_verifier(
        monkeypatch, error=SchedulerPrincipalContractError("bad payload")
    )
    r_502 = client.get("/", headers={"Authorization": "Bearer cred-op"})
    assert r_502.status_code == 502
    assert r_502.headers.get("cache-control") == "no-store"


def test_admin_sync_and_metrics_require_admin_and_gate_sync_and_ddl(monkeypatch):
    _mock_cache(monkeypatch)
    fake_db = _FakeDbManager(healthy=True)
    monkeypatch.setattr(main.app.state, "db_manager", fake_db)
    monkeypatch.setattr(main.settings, "ros_legacy_sync_enabled", False)
    _patch_scheduler_verifier(
        monkeypatch,
        role_by_cred={
            "cred-op": "operator",
            "cred-sup": "supervisor",
            "cred-adm": "admin",
        },
    )
    client = TestClient(main.app)

    admin_routes = [
        ("GET", "/metrics"),
        ("GET", "/api/v1/admin/cache/stats"),
        ("POST", "/api/v1/admin/cache/clear/test"),
        ("POST", "/api/v1/admin/cache/invalidate/zone/1"),
        ("GET", "/api/v1/admin/query/stats"),
        ("POST", "/api/v1/admin/optimize/indexes"),
        ("GET", "/api/v1/admin/health/detailed"),
        ("POST", "/api/v1/sync/trigger"),
        ("GET", "/api/v1/sync/status"),
        ("POST", "/api/v1/sync/start"),
        ("POST", "/api/v1/sync/stop"),
    ]

    for method, path in admin_routes:
        r_unauth = client.request(method, path)
        assert r_unauth.status_code == 401
        assert r_unauth.headers.get("cache-control") == "no-store"

        r_sup = client.request(
            method, path, headers={"Authorization": "Bearer cred-sup"}
        )
        assert r_sup.status_code == 403
        assert r_sup.headers.get("cache-control") == "no-store"

    adm_headers = {"Authorization": "Bearer cred-adm"}
    assert client.get("/metrics", headers=adm_headers).status_code == 200
    assert (
        client.get("/api/v1/admin/cache/stats", headers=adm_headers).status_code == 200
    )

    # optimize/indexes must fail closed 501 (no runtime DDL)
    r_opt = client.post("/api/v1/admin/optimize/indexes", headers=adm_headers)
    assert r_opt.status_code == 501
    assert r_opt.headers.get("cache-control") == "no-store"

    # Legacy sync mutating triggers are disabled by default -> 503 even for admin
    assert client.post("/api/v1/sync/trigger", headers=adm_headers).status_code == 503
    assert client.post("/api/v1/sync/start", headers=adm_headers).status_code == 503

    # /health/detailed uses app.state.db_manager and returns 503 + no exception leakage on DB failure
    unhealthy_db = _FakeDbManager(healthy=False, fail_conn=True)
    monkeypatch.setattr(main.app.state, "db_manager", unhealthy_db)
    r_health = client.get("/api/v1/admin/health/detailed", headers=adm_headers)
    assert r_health.status_code == 503
    assert r_health.headers.get("cache-control") == "no-store"
    assert "test-password" not in r_health.text
    assert "internal-db" not in r_health.text


@pytest.mark.asyncio
async def test_lifespan_skips_legacy_sync_when_disabled(monkeypatch):
    async def _noop():
        return None

    sync_mock = AsyncMock()
    monkeypatch.setattr(main.db_manager, "initialize", _noop)
    monkeypatch.setattr(main.db_manager, "close", _noop)
    monkeypatch.setattr(main.settings, "use_mock_server", False)
    monkeypatch.setattr(main.settings, "ros_legacy_sync_enabled", False)
    monkeypatch.setattr(main.settings, "daily_requirement_enabled", False)
    monkeypatch.setattr(main.ros_sync_service, "start_periodic_sync", sync_mock)

    async with main.lifespan(main.app):
        pass

    sync_mock.assert_not_awaited()


def test_lifespan_and_principal_client_respect_custom_create_app_settings(monkeypatch):
    async def _noop():
        return None

    sync_calls = []

    async def _fake_sync():
        sync_calls.append("started")

    monkeypatch.setattr(main.db_manager, "initialize", _noop)
    monkeypatch.setattr(main.db_manager, "close", _noop)
    monkeypatch.setattr(main.settings, "ros_legacy_sync_enabled", False)
    monkeypatch.setattr(main.ros_sync_service, "start_periodic_sync", _fake_sync)
    monkeypatch.setattr(main.ros_sync_service, "stop_periodic_sync", lambda: None)

    custom_settings = Settings(
        _env_file=None,
        ros_legacy_sync_enabled=True,
        use_mock_server=False,
        ros_service_url="http://custom-ros.internal:3998",
        scheduler_url="http://custom-scheduler.internal:3999",
    )
    custom_app = main.create_app(custom_settings)

    from src.api.auth import get_scheduler_principal_client

    with TestClient(custom_app):
        client_obj = get_scheduler_principal_client(SimpleNamespace(app=custom_app))
        assert client_obj.base_url == "http://custom-scheduler.internal:3999"

    assert sync_calls == ["started"]


@pytest.mark.asyncio
async def test_query_optimizer_and_database_manager_hygiene(monkeypatch):
    _mock_cache(monkeypatch)
    opt_uninit = QueryOptimizer()
    with pytest.raises(RuntimeError, match="DatabaseManager"):
        await opt_uninit.analyze_query_performance()
    with pytest.raises(NotImplementedError):
        await opt_uninit._ensure_indexes()

    fake_db = _FakeDbManager()
    opt = QueryOptimizer(db_manager=fake_db)
    await opt.initialize()  # must NOT call _ensure_indexes()

    mgr = DatabaseManager()
    for method_name in (
        "get_section_repository",
        "get_demand_repository",
        "get_performance_repository",
        "get_section_performance_repository",
        "get_gate_mapping_repository",
        "get_gate_demand_repository",
    ):
        with pytest.raises(RuntimeError, match="not initialized"):
            async with getattr(mgr, method_name)():
                pass


def test_graphql_http_and_websocket_security(monkeypatch):
    _patch_scheduler_verifier(
        monkeypatch,
        role_by_cred={
            "cred-ft": "field_team",
            "cred-op": "operator",
            "cred-sup": "supervisor",
        },
    )
    monkeypatch.setattr(main.app.state, "db_manager", _FakeDbManager())
    client = TestClient(main.app)

    r_unauth = client.post("/graphql", json={"query": "{ __typename }"})
    assert r_unauth.status_code == 401
    assert r_unauth.headers.get("cache-control") == "no-store"

    r_ft = client.post(
        "/graphql",
        headers={"Authorization": "Bearer cred-ft"},
        json={"query": "{ __typename }"},
    )
    assert r_ft.status_code == 403
    assert r_ft.headers.get("cache-control") == "no-store"

    r_op = client.post(
        "/graphql",
        headers={"Authorization": "Bearer cred-op"},
        json={"query": "{ __typename }"},
    )
    assert r_op.status_code == 200
    assert r_op.headers.get("cache-control") == "no-store"
    assert r_op.json()["data"]["__typename"] == "Query"

    mutations = [
        (
            "submitDemands",
            'mutation { submitDemands(input: {week: "2026-W30", demands: []}) { scheduleId status totalSections totalVolumeM3 estimatedCompletion } }',
        ),
        (
            "updateDeliveryFeedback",
            'mutation { updateDeliveryFeedback(week: "2026-W30", sectionId: "S1", deliveredM3: 10.0, efficiency: 0.9) }',
        ),
        (
            "recalculatePriorities",
            'mutation { recalculatePriorities(week: "2026-W30") }',
        ),
        (
            "updateSectionMapping",
            'mutation { updateSectionMapping(sectionId: "S1", newGateId: "G1") }',
        ),
    ]
    for _name, query_text in mutations:
        r_mut_op = client.post(
            "/graphql",
            headers={"Authorization": "Bearer cred-op"},
            json={"query": query_text},
        )
        assert r_mut_op.status_code == 200
        errors = r_mut_op.json().get("errors", [])
        assert errors and "Insufficient permissions" in errors[0]["message"]

    # Supervisor passes RBAC guard cleanly into service layer
    import src.api.graphql_schema as gql_mod

    fake_feedback = SimpleNamespace(
        update_section_delivery=AsyncMock(return_value=True)
    )
    monkeypatch.setattr(gql_mod, "FeedbackService", lambda: fake_feedback)
    r_mut_sup = client.post(
        "/graphql",
        headers={"Authorization": "Bearer cred-sup"},
        json={"query": mutations[1][1]},
    )
    assert r_mut_sup.status_code == 200
    assert r_mut_sup.json()["data"]["updateDeliveryFeedback"] is True

    # GraphQL MaskErrors sanitizes unhandled exceptions while keeping PermissionError
    import src.services.spatial_mapping as sm_mod

    monkeypatch.setattr(
        sm_mod.SpatialMappingService,
        "get_section",
        AsyncMock(side_effect=RuntimeError("internal SQL leak detail")),
    )
    r_gql_err = client.post(
        "/graphql",
        headers={"Authorization": "Bearer cred-op"},
        json={"query": '{ section(id: "S1") { sectionId } }'},
    )
    assert r_gql_err.status_code == 200
    gql_errors = r_gql_err.json().get("errors", [])
    assert gql_errors and "internal SQL leak detail" not in gql_errors[0]["message"]

    # Supervisor submitDemands receives info.context.db in DemandAggregatorService
    aggregator_seen = {}
    orig_agg_cls = gql_mod.DemandAggregatorService

    class _SpyAggregator(orig_agg_cls):
        def __init__(self, db_manager=None):
            super().__init__(db_manager=db_manager)
            aggregator_seen["db"] = self.query_optimizer.db

        async def aggregate_demands(self, **kwargs):
            self.query_optimizer._require_db()
            return []

        async def submit_to_scheduler(self, aggregated):
            return {
                "schedule_id": "SCH-1",
                "status": "scheduled",
                "conflicts": [],
                "estimated_completion": datetime(2026, 8, 12, tzinfo=timezone.utc),
            }

    import src.services.priority_engine as pe_mod

    monkeypatch.setattr(gql_mod, "DemandAggregatorService", _SpyAggregator)
    monkeypatch.setattr(
        pe_mod.PriorityEngine, "prioritize_demands", AsyncMock(return_value=[])
    )
    r_sub_sup = client.post(
        "/graphql",
        headers={"Authorization": "Bearer cred-sup"},
        json={"query": mutations[0][1]},
    )
    assert r_sub_sup.status_code == 200
    assert r_sub_sup.json()["data"]["submitDemands"]["scheduleId"] == "SCH-1"
    assert aggregator_seen["db"] is main.app.state.db_manager

    # WebSocket is rejected fail-closed with 1008
    with pytest.raises(WebSocketDisconnect) as ws_exc:
        with client.websocket_connect("/graphql"):
            pass
    assert ws_exc.value.code == 1008


def test_global_exception_handler_no_secret_leak_and_no_store(monkeypatch):
    _patch_scheduler_verifier(monkeypatch, role_by_cred={"cred-op": "operator"})

    class _ExplodingDb:
        async def get_section(self, section_id: str):
            raise RuntimeError(
                "postgresql://operator:test-password@internal-db.example/munbon"
            )

    monkeypatch.setattr(main.app.state, "db_manager", _ExplodingDb())
    client = TestClient(main.app, raise_server_exceptions=False)
    resp = client.get(
        "/api/v1/sections/S1",
        headers={"Authorization": "Bearer cred-op"},
    )
    assert resp.status_code == 500
    assert resp.headers.get("cache-control") == "no-store"
    assert "test-password" not in resp.text
    assert "internal-db" not in resp.text


@pytest.mark.asyncio
async def test_integration_client_publisher_and_sync_hygiene(monkeypatch):
    # No Bearer mock-token or mock-token anywhere in src/ or water_planning_core/src/
    wpc_src = REPO_ROOT / "packages" / "water-planning-core" / "src"
    for scan_root in (SERVICE_ROOT / "src", wpc_src):
        for path in sorted(scan_root.rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            assert "Bearer mock-token" not in text, f"mock-token found in {path}"
            assert "mock-token" not in text, f"mock-token found in {path}"

    from pydantic import SecretStr
    from src.services import integration_client as ic_mod

    client_obj = IntegrationClient()
    assert "gis" in client_obj.base_urls
    assert "ros" in client_obj.base_urls

    forecast = await client_obj.get_weather_forecast(
        {"lat": 14.8, "lon": 103.1}, days=2
    )
    assert len(forecast["data"]) == 2

    # Mock HTTPError in post_scheduler_demands -> fails closed (raises RuntimeError)
    monkeypatch.setattr(
        ic_mod.settings,
        "flow_monitoring_internal_auth",
        SecretStr("flow-s2s-val-1"),
    )
    monkeypatch.setattr(ic_mod.settings, "use_mock_server", False)

    seen_headers = []

    class _MockAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, **kwargs):
            seen_headers.append(kwargs.get("headers"))
            raise httpx.ConnectError("upstream://bad-scheduler-probe")

        async def get(self, url, **kwargs):
            seen_headers.append(kwargs.get("headers"))
            return httpx.Response(
                200,
                json={"gates": {"G1": {}}},
                request=httpx.Request("GET", url),
            )

    monkeypatch.setattr(ic_mod.httpx, "AsyncClient", _MockAsyncClient)
    with pytest.raises(RuntimeError, match="Failed to submit demands"):
        await client_obj.post_scheduler_demands({"week": "2026-W30"})

    gates = await client_obj.get_gate_states()
    assert gates == {"G1": {}}
    assert seen_headers[-1] == {_FLOW_INTERNAL_HEADER: "flow-s2s-val-1"}

    # use_mock_server=True skips S2S internal auth header
    monkeypatch.setattr(ic_mod.settings, "use_mock_server", True)
    await client_obj.get_gate_states()
    assert seen_headers[-1] == {}

    # RosSyncService error redaction
    sync_svc = RosSyncService()
    monkeypatch.setattr(
        sync_svc.client,
        "get_crop_requirements",
        AsyncMock(
            side_effect=RuntimeError("postgresql://user:test-password@db.internal/ros")
        ),
    )
    res = await sync_svc.sync_ros_calculations(["S1"])
    assert res["success"] is False
    assert "test-password" not in res["error"]
    assert "db.internal" not in res["error"]

    # FlowMonitoringDemandPublisher sends header only when internal_auth is provided
    class _SpyClient:
        def __init__(self):
            self.calls = []

        async def post(self, url, json, **kwargs):
            self.calls.append((url, json, kwargs))
            return SimpleNamespace(raise_for_status=lambda: None)

    spy = _SpyClient()
    pub = FlowMonitoringDemandPublisher(
        "http://flow:3011", client=spy, internal_auth="flow-s2s-val-2"
    )
    rec = {
        "requirement_id": uuid4(),
        "run_id": uuid4(),
        "section_id": "01-01-01-03",
        "required_net_volume_m3": Decimal("10"),
        "delivery_window_start": datetime(2026, 7, 15, 19, tzinfo=timezone.utc),
        "delivery_window_end": datetime(2026, 7, 16, 19, tzinfo=timezone.utc),
        "quality": "estimated",
        "input_versions": {},
        "requirement_method_version": "v1",
        "computed_at": datetime(2026, 7, 15, 19, tzinfo=timezone.utc),
        "downstream_version": 1,
    }
    await pub.publish([rec])
    assert spy.calls[0][2]["headers"] == {_FLOW_INTERNAL_HEADER: "flow-s2s-val-2"}


def test_crop_settings_checks_auth_before_db_and_sync_opt_in_works(monkeypatch):
    from src.api.routes import water_requirements as wr_routes

    async def _fail_db():
        raise AssertionError("DB must not be touched for unauthenticated requests")
        yield  # pragma: no cover

    main.app.dependency_overrides[wr_routes.get_requirement_connection] = _fail_db
    try:
        resp = TestClient(main.app).post(
            "/api/v1/water-requirements/crop-settings/01-01-01-03",
            json={
                "cropType": "rice",
                "plantedAreaRai": "900",
                "expectedHarvestDate": "2026-11-01",
                "source": "operator-fe",
                "asOfDate": "2026-07-16",
                "updatedBy": "rid-operator",
            },
        )
        assert resp.status_code == 401
    finally:
        main.app.dependency_overrides.pop(wr_routes.get_requirement_connection, None)

    _patch_scheduler_verifier(monkeypatch, role_by_cred={"cred-adm": "admin"})
    enabled_settings = Settings(
        _env_file=None,
        ros_legacy_sync_enabled=True,
        ros_service_url="http://custom-ros.internal:3998",
    )
    enabled_app = main.create_app(enabled_settings)
    monkeypatch.setattr(
        main.ros_sync_service,
        "sync_ros_calculations",
        AsyncMock(return_value={"success": True, "synced_count": 1}),
    )
    r_trig = TestClient(enabled_app).post(
        "/api/v1/sync/trigger",
        headers={"Authorization": "Bearer cred-adm"},
        json=["S1"],
    )
    assert r_trig.status_code == 200
    assert r_trig.json()["synced_count"] == 1


@pytest.mark.asyncio
async def test_scheduler_principal_client_and_schema_validation():
    from pydantic import ValidationError

    from src.clients.scheduler_principal_client import (
        SchedulerPrincipalAuthError,
        SchedulerPrincipalClient,
        SchedulerPrincipalContractError,
        SchedulerPrincipalUnavailableError,
    )
    from src.schemas.auth import EffectivePrincipalProjection

    with pytest.raises(ValidationError):
        EffectivePrincipalProjection(
            subject="u1", effective_roles=["operator", "admin"]
        )
    with pytest.raises(ValidationError):
        EffectivePrincipalProjection(
            subject="u1", effective_roles=["field_team"], extra="bad"
        )

    def _make_client(handler):
        return SchedulerPrincipalClient(
            base_url="http://scheduler.test",
            transport=httpx.MockTransport(handler),
        )

    ok_client = _make_client(
        lambda req: httpx.Response(
            200,
            json={"subject": "op-1", "effective_roles": ["field_team", "operator"]},
        )
    )
    principal = await ok_client.load_effective_principal("cred-ok")
    assert principal.subject == "op-1"

    bad_contract_client = _make_client(
        lambda req: httpx.Response(
            200, json={"subject": "op-1", "effective_roles": ["bogus"]}
        )
    )
    with pytest.raises(SchedulerPrincipalContractError):
        await bad_contract_client.load_effective_principal("cred-ok")

    auth_err_client = _make_client(
        lambda req: httpx.Response(403, json={"detail": "Role revoked"})
    )
    with pytest.raises(SchedulerPrincipalAuthError) as auth_exc:
        await auth_err_client.load_effective_principal("cred-ok")
    assert (auth_exc.value.status_code, auth_exc.value.detail) == (403, "Role revoked")

    unavail_client = _make_client(lambda req: httpx.Response(503))
    with pytest.raises(SchedulerPrincipalUnavailableError):
        await unavail_client.load_effective_principal("cred-ok")

    def _raise_connect(_req):
        raise httpx.ConnectError("connection refused")

    conn_err_client = _make_client(_raise_connect)
    with pytest.raises(SchedulerPrincipalUnavailableError):
        await conn_err_client.load_effective_principal("cred-ok")

    unexpected_client = _make_client(lambda req: httpx.Response(500))
    with pytest.raises(SchedulerPrincipalContractError):
        await unexpected_client.load_effective_principal("cred-ok")


def test_fakes_mirror_the_real_database_interface():
    # Migrated from retired tests/unit/test_daily_demand_fail_closed.py (W1-S2c B-14)
    assert callable(getattr(DatabaseManager, "get_connection", None)), (
        "DatabaseManager.get_connection is missing"
    )
    retired = SERVICE_ROOT / "src" / "services" / "daily_demand_calculator.py"
    assert not retired.exists(), f"{retired} must be retired in W1-S2c"


def test_no_bare_database_calls_or_runtime_create_index_across_src_and_core():
    import ast

    wpc_src = REPO_ROOT / "packages" / "water-planning-core" / "src"
    db_offenders: list[str] = []
    ddl_offenders: list[str] = []

    for scan_root in (SERVICE_ROOT / "src", wpc_src):
        for py_file in sorted(scan_root.rglob("*.py")):
            source = py_file.read_text(encoding="utf-8")
            rel = py_file.relative_to(REPO_ROOT).as_posix()
            tree = ast.parse(source, filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and not node.args and not node.keywords:
                    is_bare_db = (
                        isinstance(node.func, ast.Name) and node.func.id == "Database"
                    )
                    is_attr_db = (
                        isinstance(node.func, ast.Attribute)
                        and node.func.attr == "Database"
                    )
                    if is_bare_db or is_attr_db:
                        db_offenders.append(f"{rel}:{node.lineno}")
            if py_file.name == "query_optimizer.py":
                for node in ast.walk(tree):
                    if isinstance(node, ast.Constant) and isinstance(node.value, str):
                        if re.search(r"\bCREATE\s+(?:UNIQUE\s+)?INDEX\b", node.value, re.I):
                            ddl_offenders.append(f"{rel}:{node.lineno}")

    assert db_offenders == [], f"bare Database() calls found: {db_offenders}"
    assert ddl_offenders == [], f"runtime CREATE INDEX DDL found: {ddl_offenders}"
