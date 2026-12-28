from datetime import datetime, timedelta, timezone
from uuid import uuid4

import jwt
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute, APIWebSocketRoute
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from src.api.v1.endpoints import adaptation
from src.api.v1.routes import api_router
from src.core.config import settings
from src.core.deps import (
    RoleChecker,
    get_current_user,
    get_db,
    get_redis,
    require_admin,
    require_field_team,
    require_operator,
    require_supervisor,
)

SAMPLE_UUID = str(uuid4())


class _FakeResult:
    def scalar_one_or_none(self):
        return None

    def scalars(self):
        return self

    def all(self):
        return []

    def one(self):
        class _Row:
            total = 0
            completed = 0
            in_progress = 0

        return _Row()

    def scalar(self):
        return 0

    def __iter__(self):
        return iter(())


class _FakeAsyncSession:
    async def execute(self, *args, **kwargs):
        return _FakeResult()

    async def commit(self):
        return None

    async def refresh(self, obj):
        return None

    async def delete(self, obj):
        return None

    def add(self, obj):
        return None


class _FakePubSub:
    async def listen(self):
        if False:
            yield {}  # pragma: no cover

    async def unsubscribe(self):
        return None


class _FakeRedis:
    def __init__(self):
        self.client = object()
        self.revoked = False

    async def exists(self, key):
        return self.revoked

    async def get_json(self, key):
        return None

    async def set_json(self, key, value, expire=None):
        return True

    async def get_list(self, key):
        return []

    async def add_to_list(self, key, value):
        return 1

    async def publish(self, channel, message):
        return 1

    async def expire(self, key, ttl):
        return True

    async def subscribe(self, channels):
        return _FakePubSub()


def _build_app(roles: list[str]) -> FastAPI:
    app = FastAPI()
    app.include_router(api_router, prefix="/api/v1")

    async def _db_override():
        yield _FakeAsyncSession()

    app.dependency_overrides[get_current_user] = lambda: {
        "sub": "test-user",
        "username": "test-user",
        "roles": roles,
    }
    app.dependency_overrides[get_db] = _db_override
    app.dependency_overrides[get_redis] = lambda: _FakeRedis()
    return app


def _mint_ws_token(roles: object) -> str:
    payload = {
        "sub": "ws-user",
        "username": "ws-user",
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "type": settings.jwt_access_token_type,
        "jti": f"ws-{uuid4()}",
        "roles": roles,
        "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
    }
    return jwt.encode(payload, settings.jwt_secret_key, algorithm="HS256")


EXPECTED_HTTP_ROUTE_ROLES = [
    # schedule.py (9)
    ("GET", "/api/v1/schedule/", require_field_team, None),
    ("GET", f"/api/v1/schedule/{SAMPLE_UUID}", require_field_team, None),
    ("GET", "/api/v1/schedule/week/1/2026", require_field_team, None),
    (
        "POST",
        "/api/v1/schedule/generate",
        require_operator,
        {"week_number": 1, "year": 2026},
    ),
    ("PATCH", f"/api/v1/schedule/{SAMPLE_UUID}", require_operator, {}),
    (
        "POST",
        f"/api/v1/schedule/{SAMPLE_UUID}/clone?target_week=2&target_year=2026",
        require_operator,
        None,
    ),
    ("POST", f"/api/v1/schedule/{SAMPLE_UUID}/approve", require_supervisor, None),
    ("POST", f"/api/v1/schedule/{SAMPLE_UUID}/activate", require_supervisor, None),
    ("DELETE", f"/api/v1/schedule/{SAMPLE_UUID}", require_supervisor, None),
    # adaptation.py (7)
    ("GET", "/api/v1/adaptation/adaptation-history", require_operator, None),
    ("GET", "/api/v1/adaptation/recommendations", require_operator, None),
    (
        "POST",
        "/api/v1/adaptation/gate-failure",
        require_supervisor,
        {"gate_id": "G1", "failure_type": "stuck"},
    ),
    (
        "POST",
        "/api/v1/adaptation/weather-change",
        require_supervisor,
        {"rainfall_mm": 12.0, "temperature_change": 0.0},
    ),
    (
        "POST",
        "/api/v1/adaptation/demand-change",
        require_supervisor,
        {"zone_id": "Z1", "additional_demand_m3": 100.0, "reason": "dry"},
    ),
    (
        "POST",
        "/api/v1/adaptation/reoptimize",
        require_supervisor,
        {"schedule_id": SAMPLE_UUID, "from_date": "2026-07-01", "reason": "drift"},
    ),
    (
        "POST",
        "/api/v1/adaptation/emergency-override",
        require_admin,
        {
            "gate_id": "G1",
            "target_opening": 50.0,
            "override_safety_checks": False,
            "reason": "test",
        },
    ),
    # operations.py (8)
    ("GET", f"/api/v1/operations/schedule/{SAMPLE_UUID}", require_field_team, None),
    ("GET", f"/api/v1/operations/{SAMPLE_UUID}", require_field_team, None),
    (
        "PATCH",
        f"/api/v1/operations/{SAMPLE_UUID}/status",
        require_field_team,
        {"status": "in_progress"},
    ),
    ("PATCH", f"/api/v1/operations/{SAMPLE_UUID}", require_admin, {}),
    ("GET", "/api/v1/operations/gate/G1/history", require_field_team, None),
    ("GET", "/api/v1/operations/today", require_field_team, None),
    (
        "POST",
        f"/api/v1/operations/{SAMPLE_UUID}/reschedule?new_date=2026-07-02&new_time=08:00:00&reason=rain",
        require_operator,
        None,
    ),
    ("GET", "/api/v1/operations/performance/summary", require_field_team, None),
    # teams.py (10)
    (
        "POST",
        "/api/v1/teams/",
        require_admin,
        {"team_code": "T1", "team_name": "Team 1"},
    ),
    ("GET", "/api/v1/teams/", require_field_team, None),
    ("GET", "/api/v1/teams/T1", require_field_team, None),
    ("PATCH", "/api/v1/teams/T1", require_admin, {}),
    ("GET", "/api/v1/teams/T1/instructions/2026-07-01", require_field_team, None),
    ("GET", "/api/v1/teams/T1/assignments", require_field_team, None),
    ("GET", "/api/v1/teams/T1/performance", require_field_team, None),
    (
        "POST",
        "/api/v1/teams/T1/location",
        require_field_team,
        {
            "latitude": 14.5,
            "longitude": 102.1,
            "accuracy": 5.0,
            "timestamp": "2026-07-01T00:00:00Z",
        },
    ),
    ("GET", "/api/v1/teams/T1/location", require_field_team, None),
    ("POST", "/api/v1/teams/T1/photo", require_field_team, None),
    # monitoring.py (7 HTTP)
    ("GET", "/api/v1/monitoring/active-schedule", require_field_team, None),
    ("GET", "/api/v1/monitoring/operations/progress", require_field_team, None),
    ("GET", "/api/v1/monitoring/teams/status", require_field_team, None),
    ("GET", "/api/v1/monitoring/alerts", require_field_team, None),
    (
        "POST",
        "/api/v1/monitoring/alerts",
        require_operator,
        {"severity": "warning", "title": "test", "message": "test"},
    ),
    ("GET", "/api/v1/monitoring/performance/realtime", require_field_team, None),
    ("GET", "/api/v1/monitoring/deviations", require_field_team, None),
]

ROLE_RANKS = {"viewer": 0, "field_team": 1, "operator": 2, "supervisor": 3, "admin": 4}
CHECKER_MIN_RANK = {
    require_field_team: 1,
    require_operator: 2,
    require_supervisor: 3,
    require_admin: 4,
}


def test_every_legacy_http_route_has_expected_role_checker_and_ws_has_no_db():
    legacy_prefixes = (
        "/api/v1/schedule",
        "/api/v1/adaptation",
        "/api/v1/operations",
        "/api/v1/teams",
        "/api/v1/monitoring",
    )
    app = FastAPI()
    app.include_router(api_router, prefix="/api/v1")

    http_routes = []
    ws_routes = []
    for route in app.routes:
        if not isinstance(route, (APIRoute, APIWebSocketRoute)):
            continue
        if not route.path.startswith(legacy_prefixes):
            continue
        if isinstance(route, APIWebSocketRoute):
            ws_routes.append(route)
        else:
            http_routes.append(route)

    assert len(http_routes) == 41
    assert len(ws_routes) == 1

    expected_checker_by_route = {
        ("GET", "/api/v1/schedule/"): require_field_team,
        ("GET", "/api/v1/schedule/{schedule_id}"): require_field_team,
        ("GET", "/api/v1/schedule/week/{week_number}/{year}"): require_field_team,
        ("POST", "/api/v1/schedule/generate"): require_operator,
        ("PATCH", "/api/v1/schedule/{schedule_id}"): require_operator,
        ("POST", "/api/v1/schedule/{schedule_id}/clone"): require_operator,
        ("POST", "/api/v1/schedule/{schedule_id}/approve"): require_supervisor,
        ("POST", "/api/v1/schedule/{schedule_id}/activate"): require_supervisor,
        ("DELETE", "/api/v1/schedule/{schedule_id}"): require_supervisor,
        ("GET", "/api/v1/adaptation/adaptation-history"): require_operator,
        ("GET", "/api/v1/adaptation/recommendations"): require_operator,
        ("POST", "/api/v1/adaptation/gate-failure"): require_supervisor,
        ("POST", "/api/v1/adaptation/weather-change"): require_supervisor,
        ("POST", "/api/v1/adaptation/demand-change"): require_supervisor,
        ("POST", "/api/v1/adaptation/reoptimize"): require_supervisor,
        ("POST", "/api/v1/adaptation/emergency-override"): require_admin,
        ("GET", "/api/v1/operations/schedule/{schedule_id}"): require_field_team,
        ("GET", "/api/v1/operations/{operation_id}"): require_field_team,
        ("PATCH", "/api/v1/operations/{operation_id}/status"): require_field_team,
        ("PATCH", "/api/v1/operations/{operation_id}"): require_admin,
        ("GET", "/api/v1/operations/gate/{gate_id}/history"): require_field_team,
        ("GET", "/api/v1/operations/today"): require_field_team,
        ("POST", "/api/v1/operations/{operation_id}/reschedule"): require_operator,
        ("GET", "/api/v1/operations/performance/summary"): require_field_team,
        ("POST", "/api/v1/teams/"): require_admin,
        ("GET", "/api/v1/teams/"): require_field_team,
        ("GET", "/api/v1/teams/{team_id}"): require_field_team,
        ("PATCH", "/api/v1/teams/{team_id}"): require_admin,
        ("GET", "/api/v1/teams/{team_id}/instructions/{date}"): require_field_team,
        ("GET", "/api/v1/teams/{team_id}/assignments"): require_field_team,
        ("GET", "/api/v1/teams/{team_id}/performance"): require_field_team,
        ("POST", "/api/v1/teams/{team_id}/location"): require_field_team,
        ("GET", "/api/v1/teams/{team_id}/location"): require_field_team,
        ("POST", "/api/v1/teams/{team_id}/photo"): require_field_team,
        ("GET", "/api/v1/monitoring/active-schedule"): require_field_team,
        ("GET", "/api/v1/monitoring/operations/progress"): require_field_team,
        ("GET", "/api/v1/monitoring/teams/status"): require_field_team,
        ("GET", "/api/v1/monitoring/alerts"): require_field_team,
        ("POST", "/api/v1/monitoring/alerts"): require_operator,
        ("GET", "/api/v1/monitoring/performance/realtime"): require_field_team,
        ("GET", "/api/v1/monitoring/deviations"): require_field_team,
    }

    seen_route_keys = set()
    for route in http_routes:
        calls = [d.call for d in route.dependant.dependencies]
        checkers = [call for call in calls if isinstance(call, RoleChecker)]
        assert (
            len(checkers) == 1
        ), f"Route {route.methods} {route.path} lacks unique RoleChecker"
        for method in route.methods:
            key = (method, route.path)
            seen_route_keys.add(key)
            assert (
                checkers[0] is expected_checker_by_route[key]
            ), f"Route {key} bound wrong RoleChecker"
            if key == ("POST", "/api/v1/adaptation/emergency-override"):
                assert get_db not in calls and get_redis not in calls

    assert seen_route_keys == set(expected_checker_by_route.keys())

    ws_calls = [d.call for d in ws_routes[0].dependant.dependencies]
    assert get_db not in ws_calls, "WS /ws must not hold an unused get_db session"


def test_minimum_allowed_roles_pass_rbac_and_unauthenticated_rejected():
    unauth_app = FastAPI()
    unauth_app.include_router(api_router, prefix="/api/v1")
    unauth_client = TestClient(unauth_app)
    assert unauth_client.get("/api/v1/schedule/").status_code == 403
    assert (
        unauth_client.post("/api/v1/adaptation/emergency-override").status_code == 403
    )

    ft_client = TestClient(_build_app(["field_team"]))
    assert ft_client.get("/api/v1/monitoring/alerts").status_code == 200

    op_client = TestClient(_build_app(["operator"]))
    assert op_client.get("/api/v1/adaptation/adaptation-history").status_code == 200


@pytest.mark.parametrize("role", ["viewer", "field_team", "operator", "supervisor"])
def test_insufficient_roles_receive_403_across_all_legacy_routes(role: str):
    role_rank = ROLE_RANKS[role]
    app = _build_app([role])
    client = TestClient(app)

    for method, url, required_checker, body in EXPECTED_HTTP_ROUTE_ROLES:
        if role_rank >= CHECKER_MIN_RANK[required_checker]:
            continue
        kwargs = {"json": body} if body is not None else {}
        resp = client.request(method, url, **kwargs)
        assert (
            resp.status_code == 403
        ), f"Expected 403 for role={role} on {method} {url}, got {resp.status_code}: {resp.text}"
        assert "insufficient" in resp.json()["detail"].lower()


def test_emergency_override_fails_closed_501_for_admin_without_calling_flow_client(
    monkeypatch: pytest.MonkeyPatch,
):
    class _ExplodingFlowClient:
        def __init__(self, *args, **kwargs):
            raise AssertionError("FlowMonitoringClient must not be constructed")

    monkeypatch.setattr(adaptation, "FlowMonitoringClient", _ExplodingFlowClient)

    for forbidden_role in ("viewer", "field_team", "operator", "supervisor"):
        client = TestClient(_build_app([forbidden_role]))
        resp = client.post(
            "/api/v1/adaptation/emergency-override",
            json={
                "gate_id": "GATE-001",
                "target_opening": 50.0,
                "override_safety_checks": False,
                "reason": "test",
            },
        )
        assert resp.status_code == 403
        assert "insufficient" in resp.json()["detail"].lower()

    admin_client = TestClient(_build_app(["admin"]))
    admin_resp = admin_client.post(
        "/api/v1/adaptation/emergency-override",
        json={
            "gate_id": "GATE-001",
            "target_opening": 50.0,
            "override_safety_checks": False,
            "reason": "test",
        },
    )
    assert admin_resp.status_code == 501
    assert "disabled" in admin_resp.json()["detail"].lower()


def test_monitoring_websocket_enforces_field_team_role():
    ws_param = "token"
    fake_redis = _FakeRedis()
    app = FastAPI()
    app.include_router(api_router, prefix="/api/v1")
    app.dependency_overrides[get_redis] = lambda: fake_redis
    client = TestClient(app)

    for denied_roles in ([], ["viewer"], ["government_official"], "field_team"):
        ws_jwt = _mint_ws_token(denied_roles)
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with client.websocket_connect(f"/api/v1/monitoring/ws?{ws_param}={ws_jwt}"):
                pass
        assert exc_info.value.code == 1008

    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect(f"/api/v1/monitoring/ws?{ws_param}=not-a-jwt"):
            pass
    assert exc_info.value.code == 1008

    fake_redis.client = None
    valid_ws_jwt = _mint_ws_token(["field_team"])
    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect(
            f"/api/v1/monitoring/ws?{ws_param}={valid_ws_jwt}"
        ):
            pass
    assert exc_info.value.code == 1008

    fake_redis.client = object()
    fake_redis.revoked = True
    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect(
            f"/api/v1/monitoring/ws?{ws_param}={valid_ws_jwt}"
        ):
            pass
    assert exc_info.value.code == 1008

    fake_redis.revoked = False
    with client.websocket_connect(
        f"/api/v1/monitoring/ws?{ws_param}={valid_ws_jwt}"
    ) as ws:
        msg = ws.receive_json()
        assert msg["type"] == "connected"
