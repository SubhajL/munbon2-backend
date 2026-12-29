import ast
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from src.config.settings import Settings
from src.schemas.planning_depth import EffectivePrincipalProjection

SERVICE_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = SERVICE_ROOT / "src"

FIELD_TEAM_HDR = {"Authorization": "Bearer field-cred"}
OPERATOR_HDR = {"Authorization": "Bearer operator-cred"}
SUPERVISOR_HDR = {"Authorization": "Bearer supervisor-cred"}
ADMIN_HDR = {"Authorization": "Bearer admin-cred"}

ROLE_MAP = {
    "field-cred": EffectivePrincipalProjection(
        subject="field-1", effective_roles=["field_team"]
    ),
    "operator-cred": EffectivePrincipalProjection(
        subject="operator-1", effective_roles=["field_team", "operator"]
    ),
    "supervisor-cred": EffectivePrincipalProjection(
        subject="supervisor-1",
        effective_roles=["field_team", "operator", "supervisor"],
    ),
    "admin-cred": EffectivePrincipalProjection(
        subject="admin-1",
        effective_roles=["admin", "field_team", "operator", "supervisor"],
    ),
}


class _StubPrincipalClient:
    def __init__(self, reject_error: Exception | None = None):
        self.calls = []
        self.reject_error = reject_error

    async def load_effective_principal(self, bearer_credential: str):
        self.calls.append(bearer_credential)
        if self.reject_error is not None:
            raise self.reject_error
        if bearer_credential not in ROLE_MAP:
            from src.clients.scheduler_principal_client import SchedulerPrincipalAuthError

            raise SchedulerPrincipalAuthError(401, "Invalid credential")
        return ROLE_MAP[bearer_credential]


class _FakeConn:
    def __init__(self, fetchrow_result=None, fetch_result=None, fetchval_result=1):
        self.fetchrow_result = fetchrow_result
        self.fetch_result = fetch_result if fetch_result is not None else []
        self.fetchval_result = fetchval_result
        self.executed = []
        self.fetched = []

    async def execute(self, query, *args):
        self.executed.append((query, args))
        return "OK"

    async def fetchrow(self, query, *args):
        self.fetched.append((query, args))
        return self.fetchrow_result

    async def fetch(self, query, *args):
        self.fetched.append((query, args))
        return self.fetch_result

    async def fetchval(self, query, *args):
        self.fetched.append((query, args))
        return self.fetchval_result

    @asynccontextmanager
    async def transaction(self):
        yield self


class _FakeDbManager:
    def __init__(
        self, conn: _FakeConn | None = None, fail_get_conn: Exception | None = None
    ):
        self.conn = conn or _FakeConn()
        self.fail_get_conn = fail_get_conn
        self.get_connection_calls = 0

    @asynccontextmanager
    async def get_connection(self):
        self.get_connection_calls += 1
        if self.fail_get_conn is not None:
            raise self.fail_get_conn
        yield self.conn

    async def get_section(self, section_id: str):
        return {"section_id": section_id, "zone": 1}

    async def get_sections_by_zone(self, zone: int):
        return [{"section_id": f"{zone}-1", "zone": zone}]


def _build_main_client(
    monkeypatch,
    *,
    db_manager=None,
    principal_client=None,
):
    import src.main as main_mod
    from src.api import auth as auth_mod

    db = db_manager if db_manager is not None else _FakeDbManager()
    p_client = (
        principal_client if principal_client is not None else _StubPrincipalClient()
    )

    monkeypatch.setattr(main_mod.app.state, "db_manager", db, raising=False)
    main_mod.app.dependency_overrides[auth_mod.get_database_manager] = lambda: db
    main_mod.app.dependency_overrides[
        auth_mod.get_scheduler_principal_client
    ] = lambda: p_client
    client = TestClient(main_mod.app)
    return client, main_mod, db, p_client


def _clear_overrides():
    import src.main as main_mod

    main_mod.app.dependency_overrides.clear()


def test_public_health_and_ready_remain_accessible_without_auth(monkeypatch):
    from fastapi.routing import APIRoute

    client, main_mod, _, _ = _build_main_client(monkeypatch)
    try:
        health_resp = client.get("/health")
        assert health_resp.status_code == 200
        assert health_resp.json()["status"] == "healthy"

        monkeypatch.setattr(
            "src.services.readiness_service.probe_required_upstreams",
            AsyncMock(
                return_value=SimpleNamespace(
                    ready=True,
                    checks={"scheduler": "ready"},
                )
            ),
        )
        ready_resp = client.get("/ready")
        assert ready_resp.status_code == 200
        assert ready_resp.json()["status"] == "ready"

        # /metrics requires admin and emits Cache-Control: no-store on all responses
        unauth_metrics = client.get("/metrics")
        assert unauth_metrics.status_code == 401
        assert unauth_metrics.headers["cache-control"] == "no-store"

        forbidden_metrics = client.get("/metrics", headers=SUPERVISOR_HDR)
        assert forbidden_metrics.status_code == 403
        assert forbidden_metrics.headers["cache-control"] == "no-store"

        metrics_ok = client.get("/metrics", headers=ADMIN_HDR)
        assert metrics_ok.status_code == 200
        assert metrics_ok.headers["cache-control"] == "no-store"

        # Non-development app disables /docs, /redoc, and /openapi.json
        from src.config import get_settings
        settings = get_settings()

        monkeypatch.setattr(settings, "environment", "production")
        prod_client = TestClient(main_mod.create_app())
        for doc_path in ("/docs", "/redoc", "/openapi.json"):
            assert prod_client.get(doc_path).status_code == 404, doc_path

        # Every non-public APIRoute must enforce auth dependencies (directly or via GraphQL context_getter)
        public_paths = {"/health", "/ready"}
        dev_doc_paths = {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}
        for route in main_mod.app.routes:
            if not isinstance(route, APIRoute):
                continue
            if route.path in public_paths or route.path in dev_doc_paths:
                continue
            has_dep = bool(route.dependencies) or bool(route.dependant.dependencies)
            assert has_dep, f"Unprotected APIRoute found: {route.path}"
    finally:
        _clear_overrides()


def test_main_operator_routes_require_operator_and_reuse_db_manager(monkeypatch):
    client, _, db, _ = _build_main_client(monkeypatch)
    try:
        for path in (
            "/",
            "/api/v1/status",
            "/api/v1/sections/sec-1",
            "/api/v1/zones/1/sections",
        ):
            unauth = client.get(path)
            assert unauth.status_code == 401, path
            assert unauth.headers["cache-control"] == "no-store", path

            forbidden = client.get(path, headers=FIELD_TEAM_HDR)
            assert forbidden.status_code == 403, path
            assert forbidden.headers["cache-control"] == "no-store", path

            ok = client.get(path, headers=OPERATOR_HDR)
            assert ok.status_code == 200, path
            assert ok.headers["cache-control"] == "no-store", path
    finally:
        _clear_overrides()


def test_admin_and_sync_routes_require_admin_and_harden_handlers(monkeypatch):
    client, main_mod, db, _ = _build_main_client(monkeypatch)
    fake_cache = SimpleNamespace(
        _connected=True,
        get_cache_stats=AsyncMock(return_value={"hits": 1}),
        delete_pattern=AsyncMock(return_value=2),
        invalidate_zone_cache=AsyncMock(return_value=None),
    )
    monkeypatch.setattr(
        "src.api.routes.admin.get_cache_manager", AsyncMock(return_value=fake_cache)
    )
    monkeypatch.setattr(
        main_mod.ros_sync_service,
        "get_sync_status",
        AsyncMock(return_value={"is_running": False}),
    )
    monkeypatch.setattr(
        main_mod.ros_sync_service,
        "sync_all_sections",
        AsyncMock(return_value={"success": True}),
    )
    monkeypatch.setattr(main_mod.ros_sync_service, "stop_periodic_sync", lambda: None)

    admin_routes = [
        ("GET", "/api/v1/admin/cache/stats"),
        ("POST", "/api/v1/admin/cache/clear/test"),
        ("POST", "/api/v1/admin/cache/invalidate/zone/1"),
        ("GET", "/api/v1/admin/query/stats"),
        ("POST", "/api/v1/admin/optimize/indexes"),
        ("GET", "/api/v1/admin/health/detailed"),
    ]
    sync_routes = [
        ("POST", "/api/v1/sync/trigger"),
        ("GET", "/api/v1/sync/status"),
        ("POST", "/api/v1/sync/start"),
        ("POST", "/api/v1/sync/stop"),
    ]
    try:
        for method, path in admin_routes + sync_routes:
            unauth = client.request(method, path)
            assert unauth.status_code == 401, (method, path)
            assert unauth.headers["cache-control"] == "no-store"

            forbidden = client.request(method, path, headers=SUPERVISOR_HDR)
            assert forbidden.status_code == 403, (method, path)
            assert forbidden.headers["cache-control"] == "no-store"

        # POST /optimize/indexes fails closed with 501 (no runtime DDL)
        opt_resp = client.post("/api/v1/admin/optimize/indexes", headers=ADMIN_HDR)
        assert opt_resp.status_code == 501
        assert opt_resp.headers["cache-control"] == "no-store"

        # GET /query/stats injects app.state.db_manager and cache
        qstats_resp = client.get("/api/v1/admin/query/stats", headers=ADMIN_HDR)
        assert qstats_resp.status_code == 200
        assert db.get_connection_calls >= 1

        # GET /health/detailed checks DB via injected db_manager and returns 503 on failure without str(e)
        ok_health = client.get("/api/v1/admin/health/detailed", headers=ADMIN_HDR)
        assert ok_health.status_code == 200
        assert ok_health.json()["status"] == "healthy"

        db.fail_get_conn = RuntimeError("internal-pg-secret-dsn")
        bad_health = client.get("/api/v1/admin/health/detailed", headers=ADMIN_HDR)
        assert bad_health.status_code == 503
        assert "internal-pg-secret-dsn" not in bad_health.text
        assert bad_health.json()["status"] == "unhealthy"

        # Default-off BFF_LEGACY_SYNC_ENABLED blocks admin /sync/trigger and /sync/start with 503
        assert client.post("/api/v1/sync/trigger", headers=ADMIN_HDR).status_code == 503
        assert client.post("/api/v1/sync/start", headers=ADMIN_HDR).status_code == 503
    finally:
        _clear_overrides()


def test_crop_season_rbac_and_created_by_and_error_sanitization(monkeypatch):
    conn = _FakeConn(
        fetchrow_result={
            "config_id": "cfg-1",
            "season_name": "Wet 2026",
            "season_year": 2026,
            "start_date": date(2026, 6, 1),
            "end_date": date(2026, 10, 31),
            "coverage_type": "full_munbon",
            "selected_zones": None,
            "selected_sections": None,
            "result_display_period": "weekly",
            "accumulation_period": "monthly",
            "demand_display_method": "both_separate",
            "demand_combination_strategy": "aquacrop_priority",
            "map_default_view": "zones",
            "is_active": False,
        },
        fetch_result=[],
    )
    db = _FakeDbManager(conn=conn)
    client, _, _, _ = _build_main_client(monkeypatch, db_manager=db)
    init_body = {
        "season_name": "Wet 2026",
        "season_year": 2026,
        "start_date": "2026-06-01",
        "end_date": "2026-10-31",
        "coverage_type": "full_munbon",
    }
    try:
        # Read requires operator
        assert client.get("/api/v1/crop-season/active").status_code == 401
        assert (
            client.get("/api/v1/crop-season/active", headers=FIELD_TEAM_HDR).status_code
            == 403
        )
        assert (
            client.get("/api/v1/crop-season/active", headers=OPERATOR_HDR).status_code
            == 200
        )
        assert (
            client.get("/api/v1/crop-season/list", headers=OPERATOR_HDR).status_code
            == 200
        )
        assert (
            client.get("/api/v1/crop-season/cfg-1", headers=OPERATOR_HDR).status_code
            == 200
        )

        # Mutations require supervisor
        for method, path, kwargs in (
            ("POST", "/api/v1/crop-season/initialize", {"json": init_body}),
            ("PUT", "/api/v1/crop-season/cfg-1", {"json": {"season_name": "Updated"}}),
            ("POST", "/api/v1/crop-season/cfg-1/activate", {}),
            ("DELETE", "/api/v1/crop-season/cfg-1", {}),
        ):
            assert client.request(method, path, **kwargs).status_code == 401
            assert (
                client.request(method, path, headers=OPERATOR_HDR, **kwargs).status_code
                == 403
            )

        # Supervisor initialize uses principal.subject (never 'api_user')
        resp = client.post(
            "/api/v1/crop-season/initialize",
            headers=SUPERVISOR_HDR,
            json=init_body,
        )
        assert resp.status_code == 200
        _, args = conn.executed[0]
        assert args[19] == "supervisor-1"
        assert "api_user" not in args

        # Validation 400 stays 400 (not swallowed into 500)
        bad_dates = dict(init_body, end_date="2026-05-01")
        bad_resp = client.post(
            "/api/v1/crop-season/initialize",
            headers=SUPERVISOR_HDR,
            json=bad_dates,
        )
        assert bad_resp.status_code == 400

        # DB error returns 500 without leaking raw exception and keeps Cache-Control: no-store
        db.fail_get_conn = RuntimeError("sensitive-db-err")
        err_resp = client.post(
            "/api/v1/crop-season/initialize",
            headers=SUPERVISOR_HDR,
            json=init_body,
        )
        assert err_resp.status_code == 500
        assert err_resp.headers["cache-control"] == "no-store"
        assert "sensitive-db-err" not in err_resp.text

        unhandled_client = TestClient(client.app, raise_server_exceptions=False)
        unhandled_err = unhandled_client.get(
            "/api/v1/crop-season/active",
            headers=OPERATOR_HDR,
        )
        assert unhandled_err.status_code == 500
        assert unhandled_err.headers["cache-control"] == "no-store"
        assert "sensitive-db-err" not in unhandled_err.text
    finally:
        _clear_overrides()


def test_water_demand_v1_and_v2_routes_require_operator_and_reuse_db(monkeypatch):
    conn = _FakeConn(
        fetchrow_result={
            "id": "1",
            "week_start_date": date(2026, 7, 13),
            "week_end_date": date(2026, 7, 19),
            "area_id": "sec-1",
            "area_type": "section",
            "calculation_method": "ros",
            "area_rai": 100.0,
            "active_plots": 5,
            "et0_mm": 35.0,
            "avg_kc_factor": 1.1,
            "gross_demand_mm": 52.5,
            "net_demand_mm": 50.0,
            "gross_demand_m3": 8400.0,
            "net_demand_m3": 8000.0,
            "effective_rainfall_mm": 0.0,
            "effective_rainfall_m3": 0.0,
            "sensor_adjustment_factor": 1.0,
            "adjusted_demand_m3": 8000.0,
            "final_demand_m3": 8000.0,
            "adjustment_percentage": 0.0,
            "data_source": "ros",
            "calculation_timestamp": datetime(2026, 7, 13, 0, 0),
            "updated_at": datetime(2026, 7, 13, 0, 0),
            "config_id": "cfg-1",
            "season_name": "Wet 2026",
            "start_date": date(2026, 6, 1),
            "end_date": date(2026, 10, 31),
            "total_plots": 1,
            "awd_plots": 0,
            "total_sections": 1,
            "awd_sections": 0,
            "total_standard_demand": 100.0,
            "total_awd_demand": 90.0,
            "total_water_saved": 10.0,
            "avg_savings": 10.0,
            "zone_count": 1,
            "section_count": 1,
            "plot_count": 1,
            "total_area": 10.0,
            "total_ros": 100.0,
            "total_rid_ms": 100.0,
            "total_combined": 100.0,
            "ros_total": 100.0,
            "ros_avg": 100.0,
            "ros_peak": 100.0,
            "rid_ms_total": 100.0,
            "rid_ms_avg": 100.0,
            "rid_ms_peak": 100.0,
        },
        fetch_result=[],
    )
    db = _FakeDbManager(conn=conn)
    client, _, _, _ = _build_main_client(monkeypatch, db_manager=db)

    v1_paths = [
        ("GET", "/api/v1/water-demand/daily?date=2026-07-16&zone=1"),
        ("GET", "/api/v1/water-demand/sections/sec-1/daily?date=2026-07-16"),
        ("GET", "/api/v1/water-demand/legacy/sections/sec-1/daily?date=2026-07-16"),
        ("GET", "/api/v1/water-demand/sections/sec-1/weekly?week_start=2026-07-13"),
        (
            "GET",
            "/api/v1/water-demand/sections/sec-1/accumulated-weekly?week_start=2026-07-13",
        ),
        ("GET", "/api/v1/water-demand/sections/sec-1/seasonal"),
        ("GET", "/api/v1/water-demand/zones/1/daily?date=2026-07-16"),
        ("GET", "/api/v1/water-demand/zones/1/weekly?week_start=2026-07-13"),
        ("GET", "/api/v1/water-demand/zones/1/seasonal"),
        ("GET", "/api/v1/water-demand/munbon/daily?date=2026-07-16"),
        ("GET", "/api/v1/water-demand/munbon/weekly?week_start=2026-07-13"),
        ("GET", "/api/v1/water-demand/munbon/seasonal"),
        ("GET", "/api/v1/water-demand/spatial/map-data?date=2026-07-16"),
        (
            "GET",
            "/api/v1/water-demand/compare/sec-1?start_date=2026-07-01&end_date=2026-07-16",
        ),
        ("GET", "/api/v1/water-demand/sections/sec-1/awd-status?date=2026-07-16"),
        (
            "GET",
            "/api/v1/water-demand/zones/1/awd-summary?start_date=2026-07-01&end_date=2026-07-16",
        ),
        ("GET", "/api/v1/water-demand/munbon/awd-impact"),
    ]
    v2_paths = [
        ("GET", "/api/v2/water-demand/sections/sec-1/weekly"),
        (
            "GET",
            "/api/v2/water-demand/sections/sec-1/historical?start_date=2026-07-01&end_date=2026-07-16",
        ),
        ("GET", "/api/v2/water-demand/sections/sec-1/compare-methods"),
        ("GET", "/api/v2/water-demand/sections/sec-1/season-progress"),
        ("GET", "/api/v2/water-demand/zones/1/weekly"),
        ("GET", "/api/v2/water-demand/zones/1/sections"),
        ("GET", "/api/v2/water-demand/zones/1/season-progress"),
        ("GET", "/api/v2/water-demand/munbon/weekly"),
        ("GET", "/api/v2/water-demand/munbon/current-summary"),
        ("GET", "/api/v2/water-demand/current-week/sections"),
        ("GET", "/api/v2/water-demand/current-week/zones"),
        ("GET", "/api/v2/water-demand/stressed-areas"),
        (
            "POST",
            "/api/v2/water-demand/delivery-update?area_id=sec-1&area_type=section&week_date=2026-07-16&delivered_m3=10&scheduled_m3=10",
        ),
        (
            "GET",
            "/api/v2/water-demand/sections/sec-1/daily-estimate?target_date=2026-07-16",
        ),
        ("GET", "/api/v2/water-demand/zones/1/daily-estimate?target_date=2026-07-16"),
        ("GET", "/api/v2/water-demand/health"),
    ]
    try:
        for method, path in v1_paths + v2_paths:
            unauth = client.request(method, path)
            assert unauth.status_code == 401, (method, path)
            assert unauth.headers["cache-control"] == "no-store"

            forbidden = client.request(method, path, headers=FIELD_TEAM_HDR)
            assert forbidden.status_code == 403, (method, path)
            assert forbidden.headers["cache-control"] == "no-store"

        # Verify internal multi-day/AWD helpers reuse injected db_manager without Database() crash
        for path in (
            "/api/v1/water-demand/zones/1/weekly?week_start=2026-07-13",
            "/api/v1/water-demand/munbon/weekly?week_start=2026-07-13",
            "/api/v1/water-demand/munbon/awd-impact",
            "/api/v2/water-demand/sections/sec-1/weekly?week_date=2026-07-16",
            "/api/v2/water-demand/health",
        ):
            ok = client.get(path, headers=OPERATOR_HDR)
            assert ok.status_code == 200, (path, ok.text)
            assert ok.headers["cache-control"] == "no-store"

        # v2 health fails closed 503 without str(e)
        db.fail_get_conn = RuntimeError("db-password-leak-check")
        v2_health = client.get("/api/v2/water-demand/health", headers=OPERATOR_HDR)
        assert v2_health.status_code == 503
        assert "db-password-leak-check" not in v2_health.text
        assert v2_health.json()["status"] == "unhealthy"
    finally:
        _clear_overrides()


def test_graphql_http_auth_ide_gating_and_mutation_rbac(monkeypatch):
    import src.api.schema as schema_mod
    from src.config import get_settings
    settings = get_settings()

    # IDE enabled only in development
    monkeypatch.setattr(settings, "environment", "production")
    prod_router = schema_mod.create_graphql_app()
    assert prod_router.graphql_ide is None

    monkeypatch.setattr(settings, "environment", "development")
    dev_router = schema_mod.create_graphql_app()
    assert dev_router.graphql_ide == "graphiql"

    db = _FakeDbManager()
    client, _, _, _ = _build_main_client(monkeypatch, db_manager=db)
    try:
        unauth_post = client.post("/graphql", json={"query": "{ __typename }"})
        assert unauth_post.status_code == 401
        assert unauth_post.headers["cache-control"] == "no-store"

        unauth_get = client.get("/graphql")
        assert unauth_get.status_code == 401
        assert unauth_get.headers["cache-control"] == "no-store"

        forbidden = client.post(
            "/graphql",
            headers=FIELD_TEAM_HDR,
            json={"query": "{ __typename }"},
        )
        assert forbidden.status_code == 403
        assert forbidden.headers["cache-control"] == "no-store"

        ok_query = client.post(
            "/graphql",
            headers=OPERATOR_HDR,
            json={"query": "{ __typename }"},
        )
        assert ok_query.status_code == 200
        assert ok_query.json()["data"] == {"__typename": "Query"}

        # Operator cannot run supervisor-only mutations
        mutation_queries = [
            'mutation { triggerWhatIfScenario(scenarioName: "x", parameters: {}) }',
            'mutation { overrideDemandCalculation(sectionId: "s1", overrideValue: 1.0, reason: "r", validUntil: "2026-07-20T00:00:00Z") }',
            'mutation { updateDeliveryFeedback(week: "2026-W30", sectionId: "s1", deliveredM3: 10.0, efficiency: 0.9) }',
            'mutation { recalculatePriorities(week: "2026-W30") }',
            'mutation { updateSectionMapping(sectionId: "s1", newGateId: "g1") }',
            'mutation { deactivateAwdMode(plotId: "p1", reason: "test") }',
            'mutation { activateAwdMode(input: {plotId: "p1"}) { success } }',
            'mutation { updateAwdMonitoring(input: {plotId: "p1", moistureLevel: 10.0}) { plotId } }',
            'mutation { batchUpdateAwdMonitoring(updates: [{plotId: "p1", moistureLevel: 10.0}]) { plotId } }',
            'mutation { cropSeason { activateCropSeason(configId: "c1") { success } } }',
            'mutation { cropSeason { updateCropSeasonConfig(configId: "c1", updates: {seasonName: "s", seasonYear: 2026, startDate: "2026-06-01", endDate: "2026-10-01", coverageType: "full_munbon"}) { success } } }',
            'mutation { cropSeason { initializeCropSeason(config: {seasonName: "s", seasonYear: 2026, startDate: "2026-06-01", endDate: "2026-10-01", coverageType: "full_munbon"}) { success } } }',
            'mutation { submitDemands(input: {week: "2026-W30", demands: []}) { scheduleId } }',
        ]
        for query in mutation_queries:
            op_resp = client.post(
                "/graphql",
                headers=OPERATOR_HDR,
                json={"query": query},
            )
            assert op_resp.status_code == 200, query
            body = op_resp.json()
            assert body.get("errors"), f"Expected RBAC error for {query}, got {body}"
            assert "Insufficient permissions" in body["errors"][0]["message"], body

        # Supervisor succeeds and created_by reflects principal.subject
        sup_resp = client.post(
            "/graphql",
            headers=SUPERVISOR_HDR,
            json={
                "query": 'mutation { overrideDemandCalculation(sectionId: "s1", overrideValue: 1.0, reason: "r", validUntil: "2026-07-20T00:00:00Z") }'
            },
        )
        assert sup_resp.status_code == 200
        sup_body = sup_resp.json()
        assert not sup_body.get("errors"), sup_body
        assert (
            sup_body["data"]["overrideDemandCalculation"]["created_by"]
            == "supervisor-1"
        )

        # AWD activate mutation uses runtime-owned service and sanitizes exceptions
        from src import main as main_mod

        activate_mock = AsyncMock(side_effect=RuntimeError("internal-awd-err"))
        orig_awd = main_mod.app.state.runtime.awd_integration
        main_mod.app.state.runtime.awd_integration = SimpleNamespace(
            client=SimpleNamespace(activate_awd=activate_mock),
            close=AsyncMock(return_value=None),
        )
        try:
            awd_err = client.post(
                "/graphql",
                headers=SUPERVISOR_HDR,
                json={
                    "query": 'mutation { activateAwdMode(input: {plotId: "p1"}) { success message } }'
                },
            )
            assert awd_err.status_code == 200
            awd_payload = awd_err.json()["data"]["activateAwdMode"]
            assert awd_payload["success"] is False
            assert "internal-awd-err" not in awd_payload["message"]
            assert activate_mock.await_count == 1
        finally:
            main_mod.app.state.runtime.awd_integration = orig_awd
    finally:
        _clear_overrides()


def test_graphql_websocket_auth_and_cleanup(monkeypatch):
    import src.api.schema as schema_mod

    cleanup_calls = []

    async def record_cleanup(ctx):
        cleanup_calls.append(ctx)

    monkeypatch.setattr(schema_mod, "cleanup_context", record_cleanup)

    client, _, _, _ = _build_main_client(monkeypatch)
    try:
        # Missing auth in graphql-transport-ws closes with 1008
        with client.websocket_connect(
            "/graphql", subprotocols=["graphql-transport-ws"]
        ) as ws:
            ws.send_json({"type": "connection_init", "payload": {}})
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_json()
            assert exc_info.value.code == 1008

        # field_team-only credential in legacy graphql-ws closes with 1008
        with client.websocket_connect("/graphql", subprotocols=["graphql-ws"]) as ws:
            ws.send_json(
                {
                    "type": "connection_init",
                    "payload": {"Authorization": FIELD_TEAM_HDR["Authorization"]},
                }
            )
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_json()
            assert exc_info.value.code == 1008

        # Legacy graphql-ws start without connection_init closes with 1008
        with client.websocket_connect("/graphql", subprotocols=["graphql-ws"]) as ws:
            ws.send_json(
                {
                    "id": "1",
                    "type": "start",
                    "payload": {"query": "subscription { systemAlerts { alertId } }"},
                }
            )
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_json()
            assert exc_info.value.code == 1008

        # Valid operator credential in connection_params succeeds and cleans up context
        cleanup_calls.clear()
        with client.websocket_connect(
            "/graphql", subprotocols=["graphql-transport-ws"]
        ) as ws:
            ws.send_json(
                {
                    "type": "connection_init",
                    "payload": {"Authorization": OPERATOR_HDR["Authorization"]},
                }
            )
            ack = ws.receive_json()
            assert ack["type"] == "connection_ack"
        assert len(cleanup_calls) == 1
        assert cleanup_calls[0].user_id == "operator-1"

        # Header fallback also works
        cleanup_calls.clear()
        with client.websocket_connect(
            "/graphql",
            headers=OPERATOR_HDR,
            subprotocols=["graphql-transport-ws"],
        ) as ws:
            ws.send_json({"type": "connection_init", "payload": {}})
            ack = ws.receive_json()
            assert ack["type"] == "connection_ack"
        assert len(cleanup_calls) == 1
        assert cleanup_calls[0].user_id == "operator-1"
    finally:
        _clear_overrides()


@pytest.mark.asyncio
async def test_database_adapter_fail_closed_and_no_standalone_database_calls_in_src(
    monkeypatch,
):
    from src.database import Database
    from src.db.weekly_demand_repository import WeeklyDemandRepository
    from src.services.query_optimizer import QueryOptimizer
    from src.services.ros_sync_service import RosSyncService

    with pytest.raises(RuntimeError):
        Database()

    with pytest.raises(RuntimeError):
        WeeklyDemandRepository()._require_db()

    with pytest.raises(RuntimeError):
        QueryOptimizer()._require_db()

    with pytest.raises(RuntimeError):
        await QueryOptimizer().get_sections_batch(["s1"])

    # QueryOptimizer.initialize() must NOT run runtime CREATE INDEX DDL
    conn = _FakeConn()
    fake_db = _FakeDbManager(conn=conn)
    monkeypatch.setattr(
        "src.services.query_optimizer.get_cache_manager",
        AsyncMock(return_value=SimpleNamespace()),
    )
    opt = QueryOptimizer(db_manager=fake_db)
    await opt.initialize()
    assert conn.executed == []
    with pytest.raises(NotImplementedError):
        await opt._ensure_indexes()

    # RosSyncService sanitizes sync failure payloads
    sync_svc = RosSyncService()
    monkeypatch.setattr(
        sync_svc.client,
        "get_crop_requirements",
        AsyncMock(side_effect=RuntimeError("internal-ros-secret")),
    )
    sync_err = await sync_svc.sync_ros_calculations(["sec-1"])
    assert sync_err["success"] is False
    assert "internal-ros-secret" not in sync_err["error"]

    adapter = Database(fake_db)
    assert adapter._db_manager is fake_db

    # AST guard: no Database() with 0 args and no runtime CREATE INDEX DDL in query_optimizer.py
    import re

    wpc_src = SERVICE_ROOT.parents[1] / "packages" / "water-planning-core" / "src"
    offenders = []
    ddl_offenders = []
    for scan_root in (SRC_ROOT, wpc_src):
        for py_file in sorted(scan_root.rglob("*.py")):
            rel = py_file.relative_to(SERVICE_ROOT.parents[1]).as_posix()
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and not node.args and not node.keywords:
                    is_bare_db = isinstance(node.func, ast.Name) and node.func.id == "Database"
                    is_attr_db = (
                        isinstance(node.func, ast.Attribute) and node.func.attr == "Database"
                    )
                    if is_bare_db or is_attr_db:
                        offenders.append(f"{rel}:{node.lineno}")
            if py_file.name == "query_optimizer.py":
                for node in ast.walk(tree):
                    if isinstance(node, ast.Constant) and isinstance(node.value, str):
                        if re.search(r"\bCREATE\s+(?:UNIQUE\s+)?INDEX\b", node.value, re.I):
                            ddl_offenders.append(f"{rel}:{node.lineno}")
    assert offenders == []
    assert ddl_offenders == []


def test_background_jobs_default_off_and_lifespan_respects_flags(monkeypatch):
    import src.main as main_mod

    s = Settings(CORS_ORIGINS="http://localhost:3000")
    assert s.bff_legacy_sync_enabled is False
    assert s.bff_daily_demand_scheduler_enabled is False
    assert s.flow_monitoring_internal_auth is None

    monkeypatch.setenv("FLOW_MONITORING_INTERNAL_TOKEN", "   ")
    s_blank = Settings(CORS_ORIGINS="http://localhost:3000")
    assert s_blank.flow_monitoring_internal_auth is None

    for bad_env, bad_origins in (
        ("development", "null"),
        ("development", " , "),
        ("staging", "*"),
        ("production", "https://app.example.com, *"),
    ):
        with pytest.raises(ValueError):
            _ = Settings(
                environment=bad_env, cors_origins=bad_origins
            ).cors_origins_list

    # Lifespan with default-off flags must not start ros_sync_service or daily_demand_scheduler
    sync_mock = AsyncMock()
    sched_mock = AsyncMock()
    monkeypatch.setattr(main_mod.db_manager, "initialize", AsyncMock())
    monkeypatch.setattr(main_mod.db_manager, "close", AsyncMock())
    monkeypatch.setattr(main_mod.ros_sync_service, "start_periodic_sync", sync_mock)
    monkeypatch.setattr(main_mod.ros_sync_service, "stop_periodic_sync", lambda: None)
    monkeypatch.setattr(main_mod.daily_demand_scheduler, "start_scheduler", sched_mock)
    monkeypatch.setattr(main_mod.daily_demand_scheduler, "stop_scheduler", lambda: None)
    monkeypatch.setattr(main_mod.redis_config, "create_redis_client", AsyncMock())
    monkeypatch.setattr(main_mod.redis_config, "disconnect", AsyncMock())

    with TestClient(main_mod.app):
        pass

    assert sync_mock.call_count == 0
    assert sched_mock.call_count == 0


@pytest.mark.asyncio
async def test_s2s_flow_internal_headers_and_no_mock_tokens(monkeypatch):
    from src.clients.flow_monitoring_client import FlowMonitoringClient
    from src.config import get_settings
    settings = get_settings()
    from src.services.integration_client import IntegrationClient

    captured_headers = []

    class _FakeResp:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "success": True,
                "data": [{"sensor_id": "s-1"}],
                "gates": {},
                "levels": {},
                "sections": [],
                "feasible": True,
            }

    class _FakeAsyncClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def get(self, url, **kwargs):
            captured_headers.append(("GET", url, kwargs.get("headers")))
            return _FakeResp()

        async def post(self, url, **kwargs):
            captured_headers.append(("POST", url, kwargs.get("headers")))
            return _FakeResp()

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)

    # Configured secret sends X-Munbon-Internal-Token
    from pydantic import SecretStr

    monkeypatch.setattr(
        settings, "flow_monitoring_internal_auth", SecretStr("s2s-secret-val")
    )
    fm_client = FlowMonitoringClient()
    await fm_client.get_current_flow("sec-1")
    sensors = await fm_client.get_flow_sensors()
    assert sensors == [{"sensor_id": "s-1"}]
    assert any(u.endswith("/api/v1/sensors/health") for _, u, _ in captured_headers)

    ic = IntegrationClient()
    assert "gis" in ic.base_urls
    assert "ros" in ic.base_urls
    await ic.get_gate_states()
    await ic.verify_hydraulic_schedule([])
    forecast = await ic.get_weather_forecast({"lat": 14.8, "lon": 103.1}, days=2)
    assert len(forecast["data"]) == 2

    for _, _, hdrs in captured_headers:
        assert hdrs is not None
        actual_header = hdrs.get("X-Munbon-Internal-Token")
        assert actual_header == "s2s-secret-val"

    # Unset secret omits header
    captured_headers.clear()
    monkeypatch.setattr(settings, "flow_monitoring_internal_auth", None)
    await fm_client.get_current_flow("sec-1")
    await ic.get_water_levels()
    for _, _, hdrs in captured_headers:
        assert "X-Munbon-Internal-Token" not in (hdrs or {})

    # Mock server mode skips internal header even when secret is configured
    captured_headers.clear()
    monkeypatch.setattr(
        settings, "flow_monitoring_internal_auth", SecretStr("s2s-secret-val")
    )
    monkeypatch.setattr(settings, "use_mock_server", True)
    await FlowMonitoringClient().get_current_flow("sec-1")
    await IntegrationClient().get_gate_states()
    for _, _, hdrs in captured_headers:
        assert "X-Munbon-Internal-Token" not in (hdrs or {})

    # Zero mock-token literals anywhere in src/ or water_planning_core/src/
    wpc_src = SERVICE_ROOT.parents[1] / "packages" / "water-planning-core" / "src"
    mock_hits = [
        str(p.relative_to(SERVICE_ROOT.parents[1]))
        for scan_root in (SRC_ROOT, wpc_src)
        for p in sorted(scan_root.rglob("*.py"))
        if "mock-token" in p.read_text(encoding="utf-8")
    ]
    assert mock_hits == []
