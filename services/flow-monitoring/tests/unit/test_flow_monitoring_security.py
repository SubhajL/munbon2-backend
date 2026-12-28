"""S4 security, CORS, docs-gating, lifespan DB injection, and retired time-series tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

_FLOW_INTERNAL_HEADER = "X-Munbon-Internal-Token"
_UNSET = object()


@pytest.fixture()
def flow_app(monkeypatch):
    from src import main
    from src.api import control as control_api

    prev_auth = getattr(main.app.state, "flow_monitoring_internal_auth", _UNSET)
    prev_dbm = getattr(main.app.state, "db_manager", _UNSET)
    prev_demand_store = control_api.demand_store

    yield main.app

    if prev_auth is _UNSET:
        if hasattr(main.app.state, "flow_monitoring_internal_auth"):
            delattr(main.app.state, "flow_monitoring_internal_auth")
    else:
        main.app.state.flow_monitoring_internal_auth = prev_auth

    if prev_dbm is _UNSET:
        if hasattr(main.app.state, "db_manager"):
            delattr(main.app.state, "db_manager")
    else:
        main.app.state.db_manager = prev_dbm

    control_api.demand_store = prev_demand_store


class TestRouteInventoryAndAuthPerimeter:
    def test_only_health_and_ready_are_public_and_all_49_api_routes_are_protected(
        self, flow_app
    ):
        from src.api.auth import require_flow_internal_auth

        api_routes: list[APIRoute] = []
        public_paths: set[str] = set()
        for route in flow_app.routes:
            if not isinstance(route, APIRoute):
                continue
            dep_calls = {dep.call for dep in route.dependant.dependencies}
            if route.path in {"/health", "/ready"}:
                assert require_flow_internal_auth not in dep_calls
                public_paths.add(route.path)
            else:
                assert require_flow_internal_auth in dep_calls, (
                    f"Route {route.path} ({sorted(route.methods)}) is missing "
                    "require_flow_internal_auth"
                )
            if route.path.startswith("/api/v1/"):
                api_routes.append(route)

        assert public_paths == {"/health", "/ready"}
        assert len(api_routes) == 49

    def test_unconfigured_auth_returns_503_with_no_store(self, flow_app, monkeypatch):
        from src import main

        monkeypatch.setattr(main.settings, "flow_monitoring_internal_auth", None)
        flow_app.state.flow_monitoring_internal_auth = None
        client = TestClient(flow_app)

        for method, path in (
            ("GET", "/"),
            ("GET", "/metrics"),
            (
                "GET",
                "/api/v1/hydraulics/model?location_id=12345678-1234-5678-1234-567812345678",
            ),
            ("GET", "/api/v1/control/demands"),
        ):
            resp = client.request(
                method,
                path,
                headers={_FLOW_INTERNAL_HEADER: "any-value"},
            )
            assert resp.status_code == 503
            assert resp.headers.get("cache-control") == "no-store"

    def test_whitespace_auth_fails_closed_with_503(self, flow_app, monkeypatch):
        from src import main

        monkeypatch.setattr(main.settings, "flow_monitoring_internal_auth", "   ")
        flow_app.state.flow_monitoring_internal_auth = "   "
        client = TestClient(flow_app)

        resp = client.get(
            "/api/v1/control/demands",
            headers={_FLOW_INTERNAL_HEADER: "   "},
        )
        assert resp.status_code == 503
        assert resp.headers.get("cache-control") == "no-store"

    def test_missing_invalid_and_non_ascii_headers_return_403(
        self, flow_app, monkeypatch
    ):
        from pydantic import SecretStr

        from src import main

        expected_val = "s4-internal-auth-value"
        monkeypatch.setattr(
            main.settings,
            "flow_monitoring_internal_auth",
            SecretStr(expected_val),
        )
        flow_app.state.flow_monitoring_internal_auth = expected_val
        client = TestClient(flow_app, raise_server_exceptions=False)

        missing = client.get("/api/v1/control/demands")
        assert missing.status_code == 403
        assert missing.headers.get("cache-control") == "no-store"

        invalid = client.get(
            "/api/v1/control/demands",
            headers={_FLOW_INTERNAL_HEADER: "wrong-value"},
        )
        assert invalid.status_code == 403
        assert invalid.headers.get("cache-control") == "no-store"

        from fastapi import HTTPException, Response
        from starlette.requests import Request
        from src.api.auth import require_flow_internal_auth

        scope = {
            "type": "http",
            "method": "GET",
            "path": "/api/v1/control/demands",
            "headers": [(b"x-munbon-internal-token", b"bad-\xe9-value")],
            "app": flow_app,
        }
        with pytest.raises(HTTPException) as exc_info:
            require_flow_internal_auth(Request(scope), Response())
        assert exc_info.value.status_code == 403
        assert exc_info.value.headers == {"Cache-Control": "no-store"}

    def test_valid_header_allows_api_root_and_metrics_with_no_store(
        self, flow_app, monkeypatch
    ):
        from src.core.demand_store import InMemoryDemandStore
        from src.api import control as control_api

        expected_val = "s4-internal-auth-value"
        flow_app.state.flow_monitoring_internal_auth = expected_val
        control_api.demand_store = InMemoryDemandStore()
        client = TestClient(flow_app)
        hdrs = {_FLOW_INTERNAL_HEADER: expected_val}

        root_resp = client.get("/", headers=hdrs)
        assert root_resp.status_code == 200
        assert root_resp.headers.get("cache-control") == "no-store"

        metrics_resp = client.get("/metrics", headers=hdrs)
        assert metrics_resp.status_code == 200
        assert metrics_resp.headers.get("cache-control") == "no-store"

        demands_resp = client.get("/api/v1/control/demands", headers=hdrs)
        assert demands_resp.status_code == 200
        assert demands_resp.headers.get("cache-control") == "no-store"

        hydraulics_resp = client.get(
            "/api/v1/hydraulics/model?location_id=12345678-1234-5678-1234-567812345678",
            headers=hdrs,
        )
        assert hydraulics_resp.status_code == 501
        assert hydraulics_resp.headers.get("cache-control") == "no-store"

    def test_health_and_ready_remain_public_without_header(self, flow_app):
        client = TestClient(flow_app)
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["status"] == "healthy"

        ready = client.get("/ready")
        assert ready.status_code in (200, 503)


class TestDocsAndCorsHardening:
    @pytest.mark.parametrize(
        ("environment", "expected"),
        [
            ("development", ("/docs", "/redoc", "/openapi.json")),
            ("DEVELOPMENT", ("/docs", "/redoc", "/openapi.json")),
            ("production", (None, None, None)),
            ("staging", (None, None, None)),
            ("", (None, None, None)),
        ],
    )
    def test_docs_urls_enabled_only_in_development(self, environment, expected):
        from src import main

        assert main._docs_urls(environment) == expected

    def test_cors_defaults_empty_and_rejects_wildcard_or_null(self, monkeypatch):
        from src.config.settings import Settings

        monkeypatch.setenv(
            "POSTGRES_URL",
            "postgresql://postgres:test-password@localhost:5432/postgres",
        )
        monkeypatch.setenv(
            "TIMESCALE_URL",
            "postgresql://postgres:test-password@localhost:5432/sensor_data",
        )
        monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/3")
        monkeypatch.delenv("CORS_ORIGINS", raising=False)

        default_settings = Settings()
        assert default_settings.cors_origins == ""
        assert default_settings.cors_origins_list == []

        for bad in ("*", "null", "NULL", "http://ok.example, *"):
            with pytest.raises(ValueError, match="cors_origins"):
                Settings(cors_origins=bad)

        valid = Settings(cors_origins=" http://a.example , http://b.example ")
        assert valid.cors_origins_list == ["http://a.example", "http://b.example"]


class TestLifespanDbManagerAndRetiredTimeseries:
    def test_only_main_constructs_database_manager_in_src(self):
        import ast

        src_root = Path(__file__).resolve().parents[2] / "src"
        callers = []
        ast_call_count = 0
        for path in sorted(src_root.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            text = path.read_text(encoding="utf-8")
            if "DatabaseManager(" in text:
                callers.append(path.relative_to(src_root).as_posix())
            tree = ast.parse(text, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    func = node.func
                    if (isinstance(func, ast.Name) and func.id == "DatabaseManager") or (
                        isinstance(func, ast.Attribute) and func.attr == "DatabaseManager"
                    ):
                        ast_call_count += 1
        assert callers == ["runtime.py"]
        assert ast_call_count == 1

    def test_api_routers_return_503_when_db_manager_unset_and_use_injected_instance(
        self, flow_app
    ):
        expected_val = "s4-internal-auth-value"
        flow_app.state.flow_monitoring_internal_auth = expected_val
        flow_app.state.db_manager = None
        client = TestClient(flow_app)
        hdrs = {_FLOW_INTERNAL_HEADER: expected_val}
        uid = "12345678-1234-5678-1234-567812345678"

        for method, path in (
            ("GET", f"/api/v1/flow/realtime?location_ids={uid}"),
            (
                "GET",
                f"/api/v1/volume/cumulative?location_id={uid}&start_time=2026-07-01T00:00:00Z&end_time=2026-07-02T00:00:00Z",
            ),
            ("GET", f"/api/v1/level/current?location_ids={uid}"),
            ("GET", f"/api/v1/sensors/config/{uid}"),
            ("GET", f"/api/v1/analytics/efficiency?segment_ids={uid}"),
        ):
            resp = client.request(method, path, headers=hdrs)
            assert resp.status_code == 503, (method, path, resp.text)

    def test_retired_timeseries_store_returns_503_without_leaking_internal_error(
        self, flow_app
    ):
        from src.db.connections import DatabaseManager

        expected_val = "s4-internal-auth-value"
        flow_app.state.flow_monitoring_internal_auth = expected_val
        flow_app.state.db_manager = DatabaseManager()
        client = TestClient(flow_app)
        hdrs = {_FLOW_INTERNAL_HEADER: expected_val}
        uid = "12345678-1234-5678-1234-567812345678"

        for method, path, body in (
            ("GET", f"/api/v1/flow/realtime?location_ids={uid}", None),
            (
                "GET",
                f"/api/v1/volume/cumulative?location_id={uid}&start_time=2026-07-01T00:00:00Z&end_time=2026-07-02T00:00:00Z",
                None,
            ),
            ("GET", f"/api/v1/level/current?location_ids={uid}", None),
            ("GET", f"/api/v1/level/forecast?location_ids={uid}", None),
            ("GET", f"/api/v1/flow/statistics/{uid}", None),
            ("GET", f"/api/v1/volume/daily?location_ids={uid}", None),
            (
                "POST",
                "/api/v1/flow/ingest",
                [
                    {
                        "sensor_id": uid,
                        "location_id": uid,
                        "channel_id": "main",
                        "sensor_type": "flow",
                        "flow_rate": 1.25,
                        "water_level": 2.0,
                        "timestamp": "2026-07-01T00:00:00Z",
                    }
                ],
            ),
        ):
            resp = client.request(method, path, headers=hdrs, json=body)
            assert resp.status_code == 503, (method, path, resp.text)
            assert (
                resp.json()["detail"]
                == "Time-series store is unavailable (legacy InfluxDB backend retired)"
            )

        sensors_resp = client.get(f"/api/v1/sensors/config/{uid}", headers=hdrs)
        assert sensors_resp.status_code == 404

        analytics_resp = client.get(
            f"/api/v1/analytics/efficiency?segment_ids={uid}", headers=hdrs
        )
        assert analytics_resp.status_code == 200

    def test_latest_reading_returns_200_on_redis_hit_and_503_on_redis_miss(
        self, flow_app
    ):
        from types import SimpleNamespace

        expected_val = "s4-internal-auth-value"
        uid = "12345678-1234-5678-1234-567812345678"
        cached_reading = {
            "timestamp": "2026-07-01T00:00:00",
            "flow_rate": 2.5,
            "velocity": 0.4,
            "water_level": 1.8,
            "pressure": 10.0,
        }
        state = {"cached": cached_reading}

        async def _fake_get_latest(_loc_id):
            return state["cached"]

        async def _fake_get_sensors(_loc_id):
            return [
                {
                    "sensor_id": uid,
                    "channel_id": "main",
                    "sensor_type": "ultrasonic",
                }
            ]

        flow_app.state.flow_monitoring_internal_auth = expected_val
        flow_app.state.db_manager = SimpleNamespace(
            redis=SimpleNamespace(get_latest_flow_data=_fake_get_latest),
            postgres=SimpleNamespace(get_location_sensors=_fake_get_sensors),
        )
        client = TestClient(flow_app)
        hdrs = {_FLOW_INTERNAL_HEADER: expected_val}

        hit_resp = client.get(f"/api/v1/flow/latest/{uid}?channel_id=main", headers=hdrs)
        assert hit_resp.status_code == 200, hit_resp.text
        assert hit_resp.json()["data"]["flow_rate"] == 2.5
        assert hit_resp.json()["data"]["sensor_type"] == "ultrasonic"

        state["cached"] = None
        miss_resp = client.get(f"/api/v1/flow/latest/{uid}?channel_id=main", headers=hdrs)
        assert miss_resp.status_code == 503, miss_resp.text
        assert (
            miss_resp.json()["detail"]
            == "Time-series store is unavailable (legacy InfluxDB backend retired)"
        )
