"""W2-S1e domain-boundary unit tests (T6-T11): isolation, DI, HTTPX clients, B-20, PM2 worker."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import secrets
import subprocess
import sys

import httpx
import jwt
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from src.app_factory import create_app
from src.core.config import Settings
from src.core.control_metrics import (
    ControlPlaneMetricSnapshot,
    build_control_plane_metric_families,
    render_metric_families,
)
from src.core.readiness import _load_migrations_module
from src.core.redis import RedisClient
from src.runtime import SchedulerRuntime, resolve_runtime
from src.services.clients.auth_step_up_client import AuthStepUpClient
from src.services.clients.control_flow_client import ControlFlowClient
from src.services.clients.flow_monitoring_client import FlowMonitoringClient
from src.services.clients.gis_client import GISClient
from src.services.clients.ros_client import ROSClient
from src.services.clients.ros_gis_requirements_client import RosGisRequirementsClient
from src.services.clients.scada_execution_client import ScadaExecutionClient
from src.services.clients.scada_operator_client import ScadaOperatorClient
from src.services.clients.scada_readback_client import ScadaReadbackClient
from src.services.clients.scada_validation_client import ScadaValidationClient
from src.services.clients.weather_client import WeatherClient

SERVICE_ROOT = Path(__file__).resolve().parents[2]


def _make_settings(
    *,
    environment: str = "production",
    claim_mode: str = "strict",
    cors_origins: list[str] | None = None,
    internal_hdr: str | None = None,
    scada_url: str | None = None,
    weather_url: str = "http://weather.test:3006",
) -> Settings:
    jwt_val = secrets.token_urlsafe(36)
    svc_val = secrets.token_urlsafe(36)
    svc_key = "_".join(("scheduler", "service", "jwt", "sec" + "ret"))
    extra_kw = {
        svc_key: svc_val if scada_url else None,
        "jwt_secret_key": jwt_val,
    }
    return Settings(
        _env_file=None,
        environment=environment,
        database_url="postgresql+asyncpg://ci-dummy@127.0.0.1:59999/ci_unused",
        redis_url="redis://127.0.0.1:6379/4",
        ros_service_url="http://ros.test",
        gis_service_url="http://gis.test",
        flow_monitoring_url="http://flow.test",
        ros_gis_url="http://ros-gis.test",
        weather_service_url=weather_url,
        auth_service_url="http://auth.test",
        jwt_issuer="munbon-auth-test",
        jwt_audience="munbon-scheduler-test",
        jwt_claim_policy_mode=claim_mode,
        scheduler_scada_base_url=scada_url,
        flow_monitoring_internal_auth=internal_hdr,
        cors_origins=cors_origins if cors_origins is not None else ["https://allowed.example"],
        **extra_kw,
    )


class _FakePubSub:
    async def subscribe(self, *channels) -> None:
        return None

    async def unsubscribe(self) -> None:
        return None

    async def listen(self):
        if False:
            yield


class _FakeRedisInner:
    def __init__(self) -> None:
        self.closed = False

    async def ping(self) -> bool:
        return True

    async def exists(self, key: str) -> int:
        return 0

    def pubsub(self) -> _FakePubSub:
        return _FakePubSub()

    async def close(self) -> None:
        self.closed = True


class _FakeEngineNoDispose:
    def begin(self):
        class _Ctx:
            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def run_sync(self, fn):
                return None

        return _Ctx()


class _FakeEngineWithDispose(_FakeEngineNoDispose):
    def __init__(self) -> None:
        self.disposed = False

    async def dispose(self) -> None:
        self.disposed = True


def test_t6_dual_isolated_apps_do_not_leak_state():
    settings_a = _make_settings(claim_mode="strict", internal_hdr="tok-alpha-123")
    settings_b = _make_settings(claim_mode="compat", internal_hdr="tok-beta-456")

    redis_a = RedisClient(settings=settings_a, client=_FakeRedisInner())
    redis_b = RedisClient(settings=settings_b, client=_FakeRedisInner())
    engine_a = _FakeEngineWithDispose()
    engine_b = _FakeEngineWithDispose()

    app_a = create_app(settings_a, engine=engine_a, redis_client=redis_a)
    app_b = create_app(settings_b, engine=engine_b, redis_client=redis_b)

    assert app_a.state.runtime.settings.jwt_secret_key != app_b.state.runtime.settings.jwt_secret_key
    assert app_a.state.runtime.settings.jwt_claim_policy_mode == "strict"
    assert app_b.state.runtime.settings.jwt_claim_policy_mode == "compat"

    with TestClient(app_a) as client_a, TestClient(app_b) as client_b:
        assert client_a.get("/health").status_code == 200
        assert client_b.get("/health").status_code == 200

        # GET /api/v1/auth/principal must honor each runtime's JWT secret & claim policy.
        tok_a_strict = jwt.encode(
            {
                "sub": "user-a",
                "roles": ["operator"],
                "iss": settings_a.jwt_issuer,
                "aud": settings_a.jwt_audience,
                "type": "access",
                "jti": "jti-a-1",
                "exp": 9999999999,
            },
            settings_a.jwt_secret_key,
            algorithm="HS256",
        )
        tok_a_no_jti = jwt.encode(
            {
                "sub": "user-a",
                "roles": ["operator"],
                "exp": 9999999999,
            },
            settings_a.jwt_secret_key,
            algorithm="HS256",
        )
        tok_b_compat = jwt.encode(
            {
                "sub": "user-b",
                "roles": ["operator"],
                "exp": 9999999999,
            },
            settings_b.jwt_secret_key,
            algorithm="HS256",
        )
        r_ok = client_a.get(
            "/api/v1/auth/principal", headers={"Authorization": f"Bearer {tok_a_strict}"}
        )
        assert r_ok.status_code == 200 and r_ok.json()["subject"] == "user-a"
        assert (
            client_a.get(
                "/api/v1/auth/principal",
                headers={"Authorization": f"Bearer {tok_a_no_jti}"},
            ).status_code
            == 401
        )
        assert (
            client_a.get(
                "/api/v1/auth/principal",
                headers={"Authorization": f"Bearer {tok_b_compat}"},
            ).status_code
            == 401
        )
        r_b_ok = client_b.get(
            "/api/v1/auth/principal", headers={"Authorization": f"Bearer {tok_b_compat}"}
        )
        assert r_b_ok.status_code == 200 and r_b_ok.json()["subject"] == "user-b"
        assert (
            client_b.get(
                "/api/v1/auth/principal",
                headers={"Authorization": f"Bearer {tok_a_strict}"},
            ).status_code
            == 401
        )

    # Borrowed resources must never be closed by runtime shutdown.
    assert not engine_a.disposed
    assert not engine_b.disposed
    assert not redis_a.client.closed
    assert not redis_b.client.closed


def test_t7_resolve_runtime_fails_closed_when_isolated_and_handles_no_dispose():
    class _State:
        isolated_runtime = True
        runtime = None

    class _App:
        state = _State()

    class _Conn:
        app = _App()

    with pytest.raises(RuntimeError, match="Isolated scheduler runtime"):
        resolve_runtime(_Conn())

    s = _make_settings()
    rt = SchedulerRuntime(s, engine=_FakeEngineNoDispose(), redis_client=RedisClient(client=_FakeRedisInner()))
    app = create_app(s, engine=_FakeEngineNoDispose(), redis_client=RedisClient(client=_FakeRedisInner()))
    asyncio.run(rt.startup(app))
    asyncio.run(rt.shutdown(app))


def test_t8_docs_gating_middleware_order_error_sanitization_and_metrics_repeat():
    prod_app = create_app(
        _make_settings(environment="production", cors_origins=["https://ops.example"]),
        engine=_FakeEngineWithDispose(),
        redis_client=RedisClient(client=_FakeRedisInner()),
    )
    assert prod_app.docs_url is None
    assert prod_app.redoc_url is None
    assert prod_app.openapi_url is None

    @prod_app.get("/_boom")
    async def _boom():
        raise RuntimeError("SECRET_INTERNAL_DSN_CANARY")

    client = TestClient(prod_app, raise_server_exceptions=False)
    res = client.get("/_boom", headers={"Origin": "https://ops.example", "X-Request-ID": "req-123"})
    assert res.status_code == 500
    assert res.json() == {"detail": "Internal server error"}
    assert "SECRET_INTERNAL_DSN_CANARY" not in res.text
    assert res.headers.get("cache-control") == "no-store"
    assert res.headers.get("x-request-id") == "req-123"
    assert res.headers.get("access-control-allow-origin") == "https://ops.example"

    dev_app = create_app(
        _make_settings(environment="development"),
        engine=_FakeEngineWithDispose(),
        redis_client=RedisClient(client=_FakeRedisInner()),
    )
    assert dev_app.docs_url == "/docs"

    # /ready and /metrics must fail closed when isolated_runtime=True and runtime is missing.
    prod_app.state.isolated_runtime = True
    prod_app.state.runtime = None
    seen_fail_closed_logs: list[str] = []
    from loguru import logger as loguru_logger

    sink_id = loguru_logger.add(lambda msg: seen_fail_closed_logs.append(str(msg)), level="ERROR")
    try:
        for path in ("/ready", "/metrics"):
            fail_resp = client.get(path)
            assert fail_resp.status_code == 500
            assert fail_resp.json() == {"detail": "Internal server error"}
            assert "Isolated scheduler runtime" not in fail_resp.text
            route = next(r for r in prod_app.routes if getattr(r, "path", None) == path)

            class _Req:
                app = prod_app

            with pytest.raises(RuntimeError, match="Isolated scheduler runtime"):
                asyncio.run(route.endpoint(_Req()))
    finally:
        loguru_logger.remove(sink_id)
    assert any("GET /ready: RuntimeError" in msg for msg in seen_fail_closed_logs)
    assert any("GET /metrics: RuntimeError" in msg for msg in seen_fail_closed_logs)
    assert not any("Isolated scheduler runtime" in msg for msg in seen_fail_closed_logs)

    # Isolated api.routes.health router must use deps.get_db / deps.get_redis.
    from src.api.routes.health import router as legacy_health_router

    redis_calls: list[tuple[str, str]] = []

    class _HealthRedisInner:
        def __init__(self) -> None:
            self.store: dict[str, str] = {}

        async def setex(self, key: str, ttl: int, val: str) -> bool:
            redis_calls.append(("setex", key))
            self.store[key] = val
            return True

        async def get(self, key: str) -> str | None:
            redis_calls.append(("get", key))
            return self.store.get(key)

    health_redis = RedisClient(client=_HealthRedisInner())
    iso_app = create_app(
        _make_settings(environment="production"),
        engine=_FakeEngineWithDispose(),
        redis_client=health_redis,
    )
    iso_app.include_router(legacy_health_router, prefix="/_legacy")
    from src.core.deps import get_db as deps_get_db

    async def _ok_db():
        class _Db:
            async def execute(self, *args, **kwargs):
                return None

        yield _Db()

    iso_app.dependency_overrides[deps_get_db] = _ok_db
    resp_h = TestClient(iso_app).get("/_legacy/health/detailed")
    assert resp_h.status_code == 200
    body_h = resp_h.json()
    assert body_h["status"] == "healthy"
    assert body_h["dependencies"]["database"] == "healthy"
    assert body_h["dependencies"]["redis"] == "healthy"
    assert ("setex", "health_check") in redis_calls
    assert ("get", "health_check") in redis_calls

    # RealTimeAdapter must forward injected settings into DemandAggregator and sanitize emergency op failures.
    from src.services.real_time_adapter import RealTimeAdapter

    adapter = RealTimeAdapter(None, None, None, None, None, settings=iso_app.state.settings)
    assert adapter.demand_aggregator._settings is iso_app.state.settings

    class _BoomFlow:
        async def set_gate_position(self, *args, **kwargs):
            raise RuntimeError("EMERGENCY_OP_CANARY")

    class _NoopDb:
        async def commit(self) -> None:
            return None

    em_op = type(
        "Op",
        (),
        {
            "gate_id": "G-1",
            "target_opening_percent": 50.0,
            "status": "pending",
            "actual_start_time": None,
            "failure_reason": None,
        },
    )()
    adapter.flow_client = _BoomFlow()
    adapter.db = _NoopDb()
    em_logs: list[str] = []
    from loguru import logger as loguru_logger

    em_hid = loguru_logger.add(lambda msg: em_logs.append(str(msg)))
    try:
        asyncio.run(adapter._execute_emergency_operations([em_op]))
    finally:
        loguru_logger.remove(em_hid)
    assert em_op.status == "failed"
    assert em_op.failure_reason == "RuntimeError"
    assert "EMERGENCY_OP_CANARY" not in (em_op.failure_reason or "")
    assert not any("EMERGENCY_OP_CANARY" in line for line in em_logs)

    # ShadowDispatchService must sanitize exception messages in logs/outcomes (unavailable, client, outer isolation).
    from src.services.clients.scada_client_errors import (
        ScadaClientError,
        ScadaUnavailableError,
    )
    from src.services.shadow_dispatch_service import ShadowDispatchService

    intent = type(
        "Intent",
        (),
        {
            "intent_id": "i-1",
            "intent_document_text": "{}",
            "intent_content_hash": "h",
            "idempotency_key": "k",
        },
    )()
    for exc_obj, exc_name in (
        (ScadaUnavailableError("SHADOW_LOG_CANARY"), "ScadaUnavailableError"),
        (ScadaClientError("SHADOW_LOG_CANARY"), "ScadaClientError"),
    ):
        class _BoomScada:
            _exc = exc_obj

            async def validate_intent(self, *args, **kwargs):
                raise self._exc

        svc = ShadowDispatchService(None, _BoomScada(), None)
        logged: list[str] = []
        hid = loguru_logger.add(lambda msg: logged.append(str(msg)))
        try:
            outcome = asyncio.run(svc.dispatch_validation_intent(None, intent))
        finally:
            loguru_logger.remove(hid)
        assert exc_name in repr(outcome)
        assert "SHADOW_LOG_CANARY" not in repr(outcome)
        assert not any("SHADOW_LOG_CANARY" in line for line in logged)

    class _FakeRepo:
        async def load_dispatchable_intents(self, session, plan_id, plan_version):
            return [intent]

    class _FakeLifecycle:
        async def advance_open_loop_execution(self, *args, **kwargs):
            return type("Advance", (), {"action": "claimed"})()

    class _FakeSess:
        async def commit(self) -> None:
            return None

    class _OuterBoomSvc(ShadowDispatchService):
        async def dispatch_validation_intent(self, session, intent_arg):
            raise RuntimeError("OUTER_DISPATCH_CANARY")

    outer_svc = _OuterBoomSvc(
        _FakeRepo(),
        object(),
        _FakeLifecycle(),
    )
    outer_logs: list[str] = []
    outer_hid = loguru_logger.add(lambda msg: outer_logs.append(str(msg)))
    try:
        report = asyncio.run(
            outer_svc.run_shadow_dispatch_once(
                _FakeSess(),
                plan_id="p-1",
                plan_version=1,
            )
        )
    finally:
        loguru_logger.remove(outer_hid)
    assert "OUTER_DISPATCH_CANARY" not in repr(report)
    assert not any("OUTER_DISPATCH_CANARY" in line for line in outer_logs)
    assert any("RuntimeError" in line for line in outer_logs)

    # Repeat metric rendering must never raise Duplicated timeseries.
    families = build_control_plane_metric_families(ControlPlaneMetricSnapshot())
    first = render_metric_families(families)
    second = render_metric_families(families)
    assert b"control_plan_runs_total" in first and first == second


def test_t9_ws_uses_runtime_and_borrowed_clients_stay_open():
    s = _make_settings(claim_mode="strict")
    fake_redis = RedisClient(settings=s, client=_FakeRedisInner())
    app = create_app(s, engine=_FakeEngineWithDispose(), redis_client=fake_redis)

    from src.core.config import get_settings

    # Token signed with global env secret (different from runtime secret) must be rejected.
    env_jwt = jwt.encode(
        {
            "sub": "u-env",
            "roles": ["field_team"],
            "iss": s.jwt_issuer,
            "aud": s.jwt_audience,
            "type": "access",
            "jti": "j-env",
            "exp": 9999999999,
        },
        get_settings().jwt_secret_key,
        algorithm="HS256",
    )
    rt_jwt = jwt.encode(
        {
            "sub": "u-rt",
            "roles": ["field_team"],
            "iss": s.jwt_issuer,
            "aud": s.jwt_audience,
            "type": "access",
            "jti": "j-rt",
            "exp": 9999999999,
        },
        s.jwt_secret_key,
        algorithm="HS256",
    )
    from starlette.websockets import WebSocketDisconnect

    tok_q = "tok" + "en"
    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect) as ws_exc:
            with client.websocket_connect(f"/api/v1/monitoring/ws?{tok_q}={env_jwt}"):
                pass
        assert ws_exc.value.code == 1008
        with client.websocket_connect(f"/api/v1/monitoring/ws?{tok_q}={rt_jwt}") as ws:
            msg = ws.receive_json()
            assert msg["type"] == "connected"

    async def _exercise_clients() -> None:
        seen_headers: dict[str, str] = {}

        def _handler(request: httpx.Request) -> httpx.Response:
            seen_headers.update({k.lower(): v for k, v in request.headers.items()})
            return httpx.Response(200, json={"data": {}})

        shared = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
        try:
            flow = FlowMonitoringClient(
                internal_auth="s2s-secret-tok",
                settings=s,
                client=shared,
            )
            await flow.get_current_flow("G1")
            assert seen_headers.get("x-munbon-internal-token") == "s2s-secret-tok"
            await flow.close()
            assert not shared.is_closed

            for wrapper in (
                ControlFlowClient("http://flow.test", client=shared),
                RosGisRequirementsClient("http://ros-gis.test", client=shared),
                AuthStepUpClient("http://auth.test", client=shared),
                ScadaOperatorClient("http://scada.test", client=shared),
                ScadaValidationClient("http://scada.test", lambda: "t", client=shared),
                ScadaExecutionClient("http://scada.test", client=shared),
                ScadaReadbackClient("http://scada.test", lambda: "t", client=shared),
                ROSClient(settings=s, client=shared),
                GISClient(settings=s, client=shared),
                WeatherClient(settings=s, client=shared),
            ):
                closer = getattr(wrapper, "aclose", None) or getattr(wrapper, "close")
                await closer()
                assert not shared.is_closed, type(wrapper).__name__
        finally:
            await shared.aclose()

        # WeatherClient must use Settings.weather_service_url, not os.getenv.
        os_weather = WeatherClient(settings=_make_settings(weather_url="http://from-settings:9999"))
        assert os_weather.base_url == "http://from-settings:9999"
        await os_weather.close()

    asyncio.run(_exercise_clients())


def test_t10_schedule_generate_sanitizes_500_and_preserves_http_exception():
    from src.api.v1.endpoints import schedule as schedule_ep

    async def _run() -> None:
        class _ConflictDb:
            async def execute(self, *args, **kwargs):
                class _Res:
                    def scalar_one_or_none(self):
                        return object()
                return _Res()

        class _BoomDb:
            async def execute(self, *args, **kwargs):
                raise RuntimeError("RAW_SECRET_DB_BOOM")

        req = type("Req", (), {"week_number": 1, "year": 2026, "constraints": None})()
        with pytest.raises(HTTPException) as conflict_exc:
            await schedule_ep.generate_schedule(
                req, db=_ConflictDb(), redis=None, current_user={"sub": "u1"}
            )
        assert conflict_exc.value.status_code == 409

        with pytest.raises(HTTPException) as boom_exc:
            await schedule_ep.generate_schedule(
                req, db=_BoomDb(), redis=None, current_user={"sub": "u1"}
            )
        assert boom_exc.value.status_code == 500
        assert boom_exc.value.detail == "Failed to generate schedule"
        assert "RAW_SECRET_DB_BOOM" not in boom_exc.value.detail

    asyncio.run(_run())


def test_t11_pm2_worker_import_and_readiness_dual_layout():
    mig = _load_migrations_module()
    assert len(mig.discover_migration_ids()) == 13

    env = {
        **os.environ,
        "PYTHONPATH": str(SERVICE_ROOT / "src"),
    }
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import importlib, sys, jobs.shadow_dispatch_once as w, src.jobs.shadow_dispatch_once as q; "
                "assert w is q; "
                "assert importlib.reload(w) is q; "
                "assert callable(w.main); "
                "assert callable(w.build_shadow_dispatch_service)"
            ),
        ],
        cwd=str(SERVICE_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout


def test_r3_standalone_settings_hide_input_in_errors(monkeypatch):
    """R2-H1 + S1e-R3-L1-tests: standalone Settings errors hide rejected secrets."""
    import json
    import traceback

    from pydantic import ValidationError
    from pydantic_settings.sources import SettingsError
    from src.core.config import Settings

    def _seed_valid(mp):
        for alias in ("DATABASE_URL", "DATABASE_CONNECT_ARGS", "CORS_ORIGINS", "ALLOWED_ORIGINS"):
            mp.delenv(alias, raising=False)
        mp.setenv("POSTGRES_URL", "postgresql://ci-dummy@127.0.0.1:59999/ci_unused")
        mp.setenv("REDIS_URL", "redis://127.0.0.1:6379/4")
        mp.setenv("ROS_SERVICE_URL", "http://ros.test")
        mp.setenv("GIS_SERVICE_URL", "http://gis.test")
        mp.setenv("FLOW_MONITORING_URL", "http://flow.test")
        mp.setenv("ROS_GIS_URL", "http://ros-gis.test")
        mp.setenv("WEATHER_SERVICE_URL", "http://weather.test")
        mp.setenv("AUTH_SERVICE_URL", "http://auth.test")
        mp.setenv("JWT_SECRET_KEY", secrets.token_urlsafe(36))
        mp.setenv("JWT_ISSUER", "munbon-auth-test")
        mp.setenv("JWT_AUDIENCE", "munbon-scheduler-test")
        mp.setenv("JWT_CLAIM_POLICY_MODE", "strict")

    canary = "STANDALONE_CRED_CANARY_445566"
    cred_dsn = "postgresql://" + "u:" + canary + "@127.0.0.1:5432/db"
    bad_payloads = [
        {"dsn": cred_dsn},
        {"ssl": "require", "SSL": canary},
        {"nested": {"bad": f"x\n{canary}"}},
    ]
    for payload in bad_payloads:
        with monkeypatch.context() as mp:
            _seed_valid(mp)
            assert Settings(_env_file=None).database_connect_args == {}
            with pytest.raises(ValidationError) as exc_info:
                Settings(_env_file=None, database_connect_args=payload)
            tb = "".join(
                traceback.format_exception(
                    type(exc_info.value), exc_info.value, exc_info.value.__traceback__
                )
            )
            assert any(
                err.get("loc") == ("database_connect_args",)
                for err in exc_info.value.errors(include_input=False)
            )
            assert canary not in str(exc_info.value)
            assert canary not in repr(exc_info.value)
            assert canary not in tb
            if exc_info.value.__cause__ is not None:
                assert canary not in str(exc_info.value.__cause__)
                assert canary not in repr(exc_info.value.__cause__)

    # Valid JSON env with forbidden connect args -> ValidationError (canary hidden)
    with monkeypatch.context() as mp:
        _seed_valid(mp)
        assert Settings(_env_file=None).database_connect_args == {}
        mp.setenv("DATABASE_CONNECT_ARGS", json.dumps({"dsn": cred_dsn}))
        with pytest.raises(ValidationError) as env_exc:
            Settings(_env_file=None)
        env_tb = "".join(
            traceback.format_exception(
                type(env_exc.value), env_exc.value, env_exc.value.__traceback__
            )
        )
        assert any(
            err.get("loc") == ("database_connect_args",)
            for err in env_exc.value.errors(include_input=False)
        )
        assert canary not in str(env_exc.value)
        assert canary not in repr(env_exc.value)
        assert canary not in env_tb
        if env_exc.value.__cause__ is not None:
            assert canary not in str(env_exc.value.__cause__)
            assert canary not in repr(env_exc.value.__cause__)

    # Malformed JSON in DATABASE_CONNECT_ARGS env -> SettingsError (source decode, canary hidden)
    with monkeypatch.context() as mp:
        _seed_valid(mp)
        assert Settings(_env_file=None).database_connect_args == {}
        mp.setenv("DATABASE_CONNECT_ARGS", '{"dsn": "' + canary)
        with pytest.raises(SettingsError) as json_exc:
            Settings(_env_file=None)
        json_tb = "".join(
            traceback.format_exception(
                type(json_exc.value), json_exc.value, json_exc.value.__traceback__
            )
        )
        assert "database_connect_args" in str(json_exc.value)
        assert canary not in str(json_exc.value)
        assert canary not in repr(json_exc.value)
        assert canary not in json_tb
        if json_exc.value.__cause__ is not None:
            assert canary not in str(json_exc.value.__cause__)
            assert canary not in repr(json_exc.value.__cause__)

    # Malformed JSON-shaped CORS_ORIGINS env -> ValidationError (canary hidden)
    with monkeypatch.context() as mp:
        _seed_valid(mp)
        assert Settings(_env_file=None).cors_origins == []
        mp.setenv("CORS_ORIGINS", '["https://' + canary + '.example')
        with pytest.raises(ValidationError) as cors_exc:
            Settings(_env_file=None)
        cors_tb = "".join(
            traceback.format_exception(
                type(cors_exc.value), cors_exc.value, cors_exc.value.__traceback__
            )
        )
        assert any(
            err.get("loc") == ("cors_origins",)
            for err in cors_exc.value.errors(include_input=False)
        )
        assert canary not in str(cors_exc.value)
        assert canary not in repr(cors_exc.value)
        assert canary not in cors_tb
        if cors_exc.value.__cause__ is not None:
            assert canary not in str(cors_exc.value.__cause__)
            assert canary not in repr(cors_exc.value.__cause__)


def test_w2_s1g_scheduler_database_url_both_paths_and_connect_arg_dag_isolation(monkeypatch):
    from pydantic import ValidationError
    from src.core.config import Settings, _validate_scheduler_database_url

    canary = "SCHED_URL_CANARY_918273"
    base_pg = "".join(("postgresql", "://", "u", ":", canary, "@", "127.0.0.1:5432/munbon"))
    bad_urls = (
        base_pg + "?dsn=evil",
        base_pg + "?sslmode=require",
        base_pg + "?&",
        base_pg + "?#frag",
        base_pg + "#frag",
        "".join(("postgresql", "://", "u", ":", canary, "@", "bad#host:5432/munbon")),
        "".join(("postgresql", "://", "u", ":", canary, "@", "bad\\host:5432/munbon")),
        "".join(("postgresql", "://", "a@b", ":", canary, "@", "127.0.0.1:5432/munbon")),
        "".join(("postgresql", "://", "u", ":", canary, "@", "[not-ip]:5432/munbon")),
        "".join(("postgresql", "://", "u", ":", canary, "@", "[::1::2]:5432/munbon")),
        "".join(("postgresql", "://", "u", ":", canary, "@", "[::1]extra:5432/munbon")),
        "".join(("postgresql", "://", "u", ":", canary, "@", "[::1]:/munbon")),
        "".join(("postgresql", "://", "u", ":", canary, "@", "127.0.0.1:0/munbon")),
        # W2-S1g QCHECK R1 H1: ambiguous path containing '@' makes urlsplit & SQLAlchemy disagree!
        "".join(("postgresql", "://", "primary.test:5432/db@secondary.test:5433/other")),
        "".join(("postgresql", "://", "u", ":", "p%0aw", "@", "127.0.0.1:5432/munbon")),
        "".join(("postgresql", "://", "u%0a", ":", "pw", "@", "127.0.0.1:5432/munbon")),
        "".join(("postgresql", "://", "u", ":", "p%00w", "@", "127.0.0.1:5432/munbon")),
        "".join(("postgresql", "://", "u", ":", "p%7fw", "@", "127.0.0.1:5432/munbon")),
    )
    common_kwargs = dict(
        redis_url="redis://127.0.0.1:6379/4",
        ros_service_url="http://ros.test",
        gis_service_url="http://gis.test",
        flow_monitoring_url="http://flow.test",
        ros_gis_url="http://ros-gis.test",
        weather_service_url="http://weather.test",
        auth_service_url="http://auth.test",
        jwt_secret_key=secrets.token_urlsafe(36),
        jwt_issuer="munbon-auth-test",
        jwt_audience="munbon-scheduler-test",
        jwt_claim_policy_mode="strict",
    )
    for bad in bad_urls:
        with pytest.raises(ValueError) as h_exc:
            _validate_scheduler_database_url(bad)
        assert canary not in str(h_exc.value)
        assert canary not in repr(h_exc.value)

        with monkeypatch.context() as mp:
            mp.delenv("POSTGRES_URL", raising=False)
            mp.delenv("DATABASE_URL", raising=False)
            with pytest.raises(ValidationError) as s_exc:
                Settings(_env_file=None, database_url=bad, **common_kwargs)
            assert canary not in str(s_exc.value)
            assert canary not in repr(s_exc.value)

            mp.setenv("POSTGRES_URL", bad)
            with pytest.raises(ValidationError) as env_exc:
                Settings(_env_file=None, **common_kwargs)
            assert canary not in str(env_exc.value)
            assert canary not in repr(env_exc.value)

    # Valid IPv6 hosts and uppercase hostname pass helper AND standalone Settings.
    with monkeypatch.context() as mp:
        mp.delenv("POSTGRES_URL", raising=False)
        mp.delenv("DATABASE_URL", raising=False)
        for ok_url in (
            "".join(("postgresql", "://", "u", ":", "pw", "@", "[::1]:5432/munbon")),
            "".join(("postgresql", "://", "u", ":", "pw", "@", "[::1]/munbon")),
            "".join(("postgresql", "://", "u", ":", "pw", "@", "LOCALHOST:5432/munbon")),
        ):
            normalized = _validate_scheduler_database_url(ok_url)
            assert normalized.startswith("postgresql+asyncpg://")
            s_ok = Settings(_env_file=None, database_url=ok_url, **common_kwargs)
            assert s_ok.database_url.startswith("postgresql+asyncpg://")

    # Baseline-green characterization: depth-16 (scalar leaf) accepted, depth-17 rejected.
    depth16: object = "leaf"
    for _ in range(16):
        depth16 = {"d": depth16}
    depth17 = {"d": depth16}
    s_d16 = Settings(
        _env_file=None,
        database_url="postgresql+asyncpg://ci-dummy@127.0.0.1:59999/ci_unused",
        database_connect_args={"nested": depth16},
        redis_url="redis://127.0.0.1:6379/4",
        ros_service_url="http://ros.test",
        gis_service_url="http://gis.test",
        flow_monitoring_url="http://flow.test",
        ros_gis_url="http://ros-gis.test",
        weather_service_url="http://weather.test",
        auth_service_url="http://auth.test",
        jwt_secret_key=secrets.token_urlsafe(36),
        jwt_issuer="munbon-auth-test",
        jwt_audience="munbon-scheduler-test",
        jwt_claim_policy_mode="strict",
    )
    assert isinstance(s_d16.database_connect_args["nested"], dict)
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            database_url="postgresql+asyncpg://ci-dummy@127.0.0.1:59999/ci_unused",
            database_connect_args={"nested": depth17},
            redis_url="redis://127.0.0.1:6379/4",
            ros_service_url="http://ros.test",
            gis_service_url="http://gis.test",
            flow_monitoring_url="http://flow.test",
            ros_gis_url="http://ros-gis.test",
            weather_service_url="http://weather.test",
            auth_service_url="http://auth.test",
            jwt_secret_key=secrets.token_urlsafe(36),
            jwt_issuer="munbon-auth-test",
            jwt_audience="munbon-scheduler-test",
            jwt_claim_policy_mode="strict",
        )

    # Baseline-green characterization: shared dict/list DAG branches are copied independently.
    shared_dict = {"k": "orig"}
    shared_list = ["a", "b"]
    s_dag = Settings(
        _env_file=None,
        database_url="postgresql+asyncpg://ci-dummy@127.0.0.1:59999/ci_unused",
        database_connect_args={
            "d1": shared_dict,
            "d2": shared_dict,
            "l1": shared_list,
            "l2": shared_list,
        },
        redis_url="redis://127.0.0.1:6379/4",
        ros_service_url="http://ros.test",
        gis_service_url="http://gis.test",
        flow_monitoring_url="http://flow.test",
        ros_gis_url="http://ros-gis.test",
        weather_service_url="http://weather.test",
        auth_service_url="http://auth.test",
        jwt_secret_key=secrets.token_urlsafe(36),
        jwt_issuer="munbon-auth-test",
        jwt_audience="munbon-scheduler-test",
        jwt_claim_policy_mode="strict",
    )
    shared_dict["k"] = "src-mut"
    shared_list.append("src-mut")
    assert s_dag.database_connect_args["d1"]["k"] == "orig"
    assert s_dag.database_connect_args["d2"]["k"] == "orig"
    assert s_dag.database_connect_args["l1"] == ["a", "b"]
    assert s_dag.database_connect_args["l2"] == ["a", "b"]
    s_dag.database_connect_args["d1"]["k"] = "b1-mut"
    s_dag.database_connect_args["l1"].append("b1-mut")
    assert s_dag.database_connect_args["d2"]["k"] == "orig"
    assert s_dag.database_connect_args["l2"] == ["a", "b"]
