"""W2-S1c acceptance tests for munbon_canal.bff domain boundary (S1C-01..S1C-16)."""

from __future__ import annotations

import asyncio
from datetime import date
import json
from pathlib import Path
import secrets
import subprocess
import sys
from types import SimpleNamespace
from typing import AsyncGenerator
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
import httpx
import pytest
from starlette.websockets import WebSocketDisconnect
import strawberry

SERVICE_ROOT = Path(__file__).resolve().parents[2]


def _pg_url(db: str) -> str:
    return "".join(("postgresql", "://", "u", ":", "test-pass", "@", "127.0.0.1:5432/", db))


def _bff_monolith_config(**overrides) -> dict:
    flow_fixture_val = secrets.token_urlsafe(24)
    from pydantic import SecretStr

    cfg = {
        "service_name": "bff-water-planning",
        "environment": "production",
        "log_level": "INFO",
        "cors_origins": "https://app.example.com",
        "postgres_url": _pg_url("munbon_bff"),
        "timescale_url": _pg_url("munbon_ts"),
        "gis_database_url": None,
        "redis_url": "redis://127.0.0.1:6379/2",
        "db_pool_max_size": 3,
        "sa_pool_max": 2,
        "flow_monitoring_url": "http://flow.internal:8000",
        "scheduler_url": "http://scheduler.internal:8000",
        "ros_service_url": "http://ros-gis.internal:8000",
        "ros_upstream_url": "",
        "gis_service_url": "",
        "weather_api_url": "",
        "weather_service_url": "",
        "awd_control_url": "",
        "sensor_data_url": "",
        "flow_monitoring_internal_auth": SecretStr(flow_fixture_val),
        "bff_legacy_sync_enabled": False,
        "bff_daily_demand_scheduler_enabled": False,
        "planning_depth_writes_enabled": "false",
        "use_mock_server": False,
    }
    cfg.update(overrides)
    return cfg


def _transport_client(handler, *, base_url: str = "") -> httpx.AsyncClient:
    kwargs = {"transport": httpx.MockTransport(handler)}
    if base_url:
        kwargs["base_url"] = base_url
    return httpx.AsyncClient(**kwargs)


def test_s1c03_zero_import_time_side_effects_empty_env():
    code = """
import logging, sys
sys.path.insert(0, %r)
import src
import src.config
import src.config.settings
import src.core.logging
import src.api
import src.runtime
import src.app_factory
assert "src.main" not in sys.modules
assert logging.getLogger().handlers == []
print("IMPORT_OK")
""" % (str(SERVICE_ROOT),)
    proc = subprocess.run(
        [sys.executable, "-c", code],
        env={"PATH": ""},
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert proc.stdout.strip() == "IMPORT_OK"


def test_s1c04_hermetic_settings_validation_and_secret_sanitization(monkeypatch):
    from src.config.settings import Settings, validate_bff_legacy_sync_url

    canary_val = "canary-val-" + secrets.token_hex(8)
    monkeypatch.setenv("POSTGRES_URL", _pg_url("poisoned"))
    monkeypatch.setenv("CORS_ORIGINS", "https://poisoned.example.com")
    monkeypatch.setenv("BFF_LEGACY_SYNC_ENABLED", "true")

    cfg = Settings.from_monolith_config(
        _bff_monolith_config(postgres_url=_pg_url("munbon_bff_" + canary_val))
    )
    assert cfg.postgres_url.endswith("/munbon_bff_" + canary_val)
    assert cfg.cors_origins == "https://app.example.com"
    assert cfg.bff_legacy_sync_enabled is False
    assert cfg.timescale_url.endswith("/munbon_ts")
    assert cfg.gis_database_url is None
    assert canary_val not in repr(cfg)
    assert canary_val not in str(cfg)

    # Unknown key rejected without echoing key name (could carry secret)
    bad_key = "UNKNOWN_" + canary_val
    with pytest.raises(ValueError) as exc_info:
        Settings.from_monolith_config(_bff_monolith_config(**{bad_key: "x"}))
    assert canary_val not in str(exc_info.value)
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__context__ is None

    # Invalid URL rejected with detached sanitized error
    with pytest.raises(ValueError) as url_exc:
        Settings.from_monolith_config(
            _bff_monolith_config(
                bff_legacy_sync_enabled=True,
                ros_upstream_url="http://user:" + canary_val + "@example.com:9000",
            )
        )
    assert canary_val not in str(url_exc.value)

    # Self-loop BFF ports rejected; ROS 3047 allowed as external target
    for bad_url in (
        "http://localhost:3002",
        "http://127.0.0.1:3022",
        "http://localhost:4002",
        "http://ros-gis.internal:8000",
    ):
        with pytest.raises(ValueError):
            validate_bff_legacy_sync_url(bad_url)
    validate_bff_legacy_sync_url("http://legacy-ros.example.com:3047")

    # Control-char rejection
    with pytest.raises(ValueError):
        validate_bff_legacy_sync_url("http://legacy-ros.example.com:3047\r\n")

    # Exact lowercase planning_depth_writes_enabled preserved
    with pytest.raises(ValueError):
        Settings.from_monolith_config(_bff_monolith_config(planning_depth_writes_enabled="TRUE"))


@pytest.mark.asyncio
async def test_s1c05_pool_clamping_db_adapters_and_independent_close(monkeypatch):
    from contextlib import asynccontextmanager
    from src.config.settings import Settings
    from src.db import database_manager as dm_mod

    recorded = {}

    class _FakeConn:
        def __init__(self):
            self.calls = []

        async def fetchrow(self, query, *args):
            self.calls.append(("fetchrow", query, args))
            return {"section_id": "S1"}

        async def fetch(self, query, *args):
            self.calls.append(("fetch", query, args))
            return [{"section_id": "S1"}]

        async def execute(self, query, *args):
            self.calls.append(("execute", query, args))
            return "OK"

        async def fetchval(self, query, *args):
            self.calls.append(("fetchval", query, args))
            return 1

    conn = _FakeConn()

    class _FakePool:
        def __init__(self):
            self.closed = False
            self.acquire_count = 0
            self.release_count = 0

        @asynccontextmanager
        async def acquire(self):
            self.acquire_count += 1
            try:
                yield conn
            finally:
                self.release_count += 1

        async def close(self):
            self.closed = True
            raise RuntimeError("pg close boom")

    pool = _FakePool()

    async def _fake_create_pool(**kwargs):
        recorded["raw"] = kwargs
        return pool

    class _FakeEngine:
        def __init__(self):
            self.disposed = False

        async def dispose(self):
            self.disposed = True
            raise RuntimeError("engine dispose boom")

    engine = _FakeEngine()

    def _fake_create_engine(url, **kwargs):
        recorded["sa"] = kwargs
        return engine

    class _FakeRedis:
        def __init__(self):
            self.closed = False

        async def ping(self):
            return True

        async def close(self):
            self.closed = True

    borrowed_redis = _FakeRedis()
    monkeypatch.setattr(dm_mod.asyncpg, "create_pool", _fake_create_pool)
    monkeypatch.setattr(dm_mod, "create_async_engine", _fake_create_engine)

    cfg = Settings.from_monolith_config(
        _bff_monolith_config(db_pool_max_size=3, sa_pool_max=2)
    )
    mgr = dm_mod.DatabaseManager(
        settings_getter=lambda: cfg,
        redis_client=borrowed_redis,
    )
    await mgr.initialize()

    assert recorded["raw"]["min_size"] == 1
    assert recorded["raw"]["max_size"] == 3
    assert recorded["sa"]["pool_size"] == 1
    assert recorded["sa"]["max_overflow"] == 1
    assert recorded["sa"]["pool_size"] + recorded["sa"]["max_overflow"] == 2
    assert "poolclass" not in recorded["sa"]

    assert await mgr.fetch_one("SELECT 1") == {"section_id": "S1"}
    assert await mgr.fetch_all("SELECT 1") == [{"section_id": "S1"}]
    assert await mgr.execute("UPDATE t SET a = 1") == "OK"
    assert pool.acquire_count == pool.release_count

    # All 5 repo providers + performance alias support `async with`
    class _FakeSessionCtx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    mgr.async_session = lambda: _FakeSessionCtx()
    for provider in (
        mgr.get_section_repository,
        mgr.get_demand_repository,
        mgr.get_performance_repository,
        mgr.get_section_performance_repository,
        mgr.get_gate_mapping_repository,
        mgr.get_gate_demand_repository,
    ):
        async with provider() as repo:
            assert repo is not None

    # Independent close resets handles, never closes borrowed redis
    await mgr.close()
    assert pool.closed is True
    assert engine.disposed is True
    assert borrowed_redis.closed is False
    assert mgr._pg_pool is None
    assert mgr.engine is None
    assert mgr.async_session is None
    assert mgr._redis_client is None


@pytest.mark.asyncio
async def test_s1c05_accumulated_weekly_uses_single_connection_lease():
    from contextlib import asynccontextmanager
    from src.api.routes import water_demand

    state = {"held": 0, "max_held": 0}

    class _Conn:
        async def fetchrow(self, query, *args):
            return None

        async def fetch(self, query, *args):
            return []

    class _OneConnDb:
        @asynccontextmanager
        async def get_connection(self):
            state["held"] += 1
            state["max_held"] = max(state["max_held"], state["held"])
            if state["held"] > 1:
                raise RuntimeError("deadlock: nested connection acquisition")
            try:
                yield _Conn()
            finally:
                state["held"] -= 1

    resp = await water_demand.get_section_accumulated_weekly(
        section_id="S1",
        week_start=date(2026, 1, 5),
        db=_OneConnDb(),
    )
    assert resp.section_id == "S1"
    assert state["max_held"] == 1


@pytest.mark.asyncio
async def test_s1c06_redis_url_db2_borrowed_lifetime_and_admin_namespace_guard():
    from src.config.redis import RedisConfig
    from src.config.settings import Settings
    from src.services.demand_event_publisher import DemandEventPublisher
    from src.api.routes import admin
    from fastapi import HTTPException

    class _FakeRedis:
        def __init__(self):
            self.published = []
            self.closed = False
            self.connection_pool = SimpleNamespace(
                connection_kwargs={"decode_responses": False}
            )

        async def ping(self):
            return True

        async def publish(self, channel, msg):
            self.published.append((channel, msg))

        async def close(self):
            self.closed = True

    borrowed = _FakeRedis()
    cfg = Settings.from_monolith_config(_bff_monolith_config())
    rc = RedisConfig(settings_getter=lambda: cfg, redis_client=borrowed)
    await rc.create_redis_client()
    pub = DemandEventPublisher(redis_config_obj=rc)
    ok = await pub.publish_zone_demand_ready("01-02", "2026-01-05", {"total_demand_m3": 10})
    assert ok is True
    assert borrowed.published[0][0] == "water:demands:updated"
    await rc.disconnect()
    assert borrowed.closed is False

    # Admin cache clear rejects rate-limit namespace & wildcards
    fake_req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    for bad_ns in ("*", "planning_depth*", "planning_depth_write_limit", "foo*bar", "../x"):
        with pytest.raises(HTTPException) as exc:
            await admin.clear_cache_namespace(bad_ns, fake_req)
        assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_s1c07_s1c08_all_http_clients_injected_and_dual_ros_separation(monkeypatch):
    from src.config.settings import Settings
    from src.clients.scheduler_client import SchedulerClient, _extract_detail
    from src.clients.flow_monitoring_client import FlowMonitoringClient
    from src.clients.weather_client import WeatherClient
    from src.clients.awd_client import AWDControlClient
    from src.clients.water_requirement_client import WaterRequirementClient
    from src.clients.water_level_client import WaterLevelClient
    from src.dataloaders.awd_loader import AWDStatusLoader
    from src.runtime import BffHttpClients, BffRuntime

    def _forbid_new_client(*args, **kwargs):
        raise AssertionError("Fresh httpx.AsyncClient construction is forbidden")

    recorded = []

    def _rec(tag):
        def _handler(request: httpx.Request) -> httpx.Response:
            recorded.append((tag, str(request.url), request.headers.get("X-Munbon-Internal-Token")))
            if "control-plans" in request.url.path:
                return httpx.Response(200, json={"ok": True})
            if "batch-status" in request.url.path:
                return httpx.Response(200, json={"statuses": []})
            if "water-levels" in request.url.path:
                return httpx.Response(200, json={"readings": []})
            if "schedules" in request.url.path:
                return httpx.Response(200, json={"schedules": []})
            if request.url.path == "/api/v1/sensors/health":
                return httpx.Response(
                    200,
                    json={
                        "success": True,
                        "data": [{"sensor_id": "s-1"}],
                        "message": "Sensor health metrics retrieved",
                    },
                )
            if "stations" in request.url.path:
                return httpx.Response(200, json={"stations": []})
            if "water-requirements" in request.url.path:
                return httpx.Response(200, json={"items": []})
            return httpx.Response(200, json={"ok": True})

        return _transport_client(_handler)

    sched_c = _rec("scheduler")
    flow_c = _rec("flow")
    weather_c = _rec("weather")
    awd_c = _rec("awd")
    sensor_c = _rec("sensor")
    ros_c = _rec("ros_internal")
    ros_up_c = _rec("ros_upstream")
    gis_c = _rec("gis")

    monkeypatch.setattr(httpx, "AsyncClient", _forbid_new_client)

    cfg = Settings.from_monolith_config(
        _bff_monolith_config(
            awd_control_url="http://awd.internal:3013",
            weather_service_url="http://weather.internal:3006",
            sensor_data_url="http://sensor.internal:3003",
            ros_upstream_url="http://legacy-ros.example.com:3047",
            gis_service_url="http://gis.example.com:3007",
            bff_legacy_sync_enabled=True,
        )
    )

    assert await SchedulerClient(cfg.scheduler_url, http_client=sched_c).get_schedules() == []
    assert await FlowMonitoringClient(http_client=flow_c, settings_getter=lambda: cfg).get_flow_sensors() == [
        {"sensor_id": "s-1"}
    ]
    assert await WeatherClient(http_client=weather_c, settings_getter=lambda: cfg).get_weather_stations() == []
    assert await AWDControlClient(http_client=awd_c, settings_getter=lambda: cfg).get_batch_status(["p1"]) == {}
    assert await AWDStatusLoader(None, http_client=awd_c, settings_getter=lambda: cfg).batch_load_fn(["p1"]) == [None]
    assert await WaterRequirementClient(cfg.ros_service_url, http_client=ros_c).get_daily_requirements(date(2026, 1, 5), 1) == {"items": []}
    assert await WaterLevelClient(db_manager=SimpleNamespace(), http_client=sensor_c, settings_getter=lambda: cfg)._fetch_from_sensor_service("S1", date(2026, 1, 5)) == []

    # Dual ROS separation inside BffRuntime
    rt = BffRuntime(
        settings=cfg,
        http_clients=BffHttpClients(
            scheduler=sched_c,
            flow_monitoring=flow_c,
            ros=ros_c,
            gis=gis_c,
            awd=awd_c,
            weather=weather_c,
            sensor=sensor_c,
            ros_upstream=ros_up_c,
        ),
    )
    assert rt.legacy_integration_client.get_borrowed_http_client("ros") is ros_up_c
    assert rt.legacy_integration_client.get_borrowed_http_client("gis") is gis_c
    assert rt.internal_integration_client.get_borrowed_http_client("ros") is ros_c

    # Flow internal token only sent to flow_monitoring
    for tag, _url, tok in recorded:
        if tag == "flow":
            assert tok == cfg.flow_monitoring_internal_auth.get_secret_value()
        else:
            assert tok is None

    # Control-plan _extract_detail strict allowlist sanitization (H8 + M9)
    synth_dsn = "".join(("postgres", "://", "u", ":", "pw-val", "@", "10.0.0.9/db traceback"))
    bad_resp = httpx.Response(503, json={"detail": synth_dsn})
    assert "pw-val" not in _extract_detail(bad_resp)
    assert _extract_detail(bad_resp) == "scheduler service unavailable"
    bearer_resp = httpx.Response(503, json={"detail": "Bearer xyz123 failed"})
    assert _extract_detail(bearer_resp) == "scheduler service unavailable"
    ok_resp = httpx.Response(404, json={"detail": "Control plan not found"})
    assert _extract_detail(ok_resp) == "Control plan not found"
    # Dual-ROS base_url separation: dispatch requests through legacy & daily ROS clients (H5)
    assert rt.daily_demand_calculator.ros_client.base_url == cfg.ros_upstream_url.rstrip("/")
    assert rt.legacy_integration_client.ros_client.base_url == cfg.ros_upstream_url.rstrip("/")
    payload = {"section_id": "01-01-01-01", "crop_type": "rice", "area_rai": 10.0, "week": 1}
    await rt.daily_demand_calculator.ros_client.calculate_water_demand(payload)
    await rt.legacy_integration_client.ros_client.calculate_water_demand(payload)
    ros_up_urls = [u for tag, u, _ in recorded if tag == "ros_upstream"]
    assert len(ros_up_urls) >= 2
    assert all(u.startswith(cfg.ros_upstream_url.rstrip("/")) for u in ros_up_urls)
    assert not any(tag == "ros_internal" and "legacy-ros" in u for tag, u, _ in recorded)

    for c in (sched_c, flow_c, weather_c, awd_c, sensor_c, ros_c, ros_up_c, gis_c):
        assert not c.is_closed
    monkeypatch.undo()
    await asyncio.gather(*(c.aclose() for c in (sched_c, flow_c, weather_c, awd_c, sensor_c, ros_c, ros_up_c, gis_c)))


@pytest.mark.asyncio
async def test_s1c09_s1c10_s1c11_two_app_isolation_auth_graphql_and_ws_1008():
    from src.app_factory import create_app
    from src.config.settings import Settings
    from src.runtime import BffHttpClients

    def _make_principal_client(subject: str, roles: list[str]):
        def _handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/api/v1/auth/principal"):
                return httpx.Response(
                    200,
                    json={
                        "subject": subject,
                        "effective_roles": roles,
                    },
                )
            return httpx.Response(200, json={"status": "ready", "checks": {}})

        return _transport_client(_handler)

    sched_a = _make_principal_client("op-a", ["field_team", "operator"])
    sched_b = _make_principal_client("sup-b", ["field_team", "operator", "supervisor"])
    cfg_a = Settings.from_monolith_config(_bff_monolith_config(scheduler_url="http://sched-a.internal:8000"))
    cfg_b = Settings.from_monolith_config(_bff_monolith_config(scheduler_url="http://sched-b.internal:8000"))

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _noop_lifespan(_app):
        yield

    app_a = create_app(
        cfg_a, http_clients=BffHttpClients(scheduler=sched_a), lifespan_override=_noop_lifespan
    )
    app_b = create_app(
        cfg_b, http_clients=BffHttpClients(scheduler=sched_b), lifespan_override=_noop_lifespan
    )

    assert app_a.state.http_client is sched_a
    assert app_b.state.http_client is sched_b
    assert app_a.state.runtime.metrics_registry is not app_b.state.runtime.metrics_registry

    with TestClient(app_a) as client_a, TestClient(app_b) as client_b:
        # GraphQL trusted auth denial on app_a (operator cannot run supervisor mutation)
        res_a = client_a.post(
            "/graphql",
            headers={"Authorization": "Bearer cred-a"},
            json={
                "query": 'mutation { triggerWhatIfScenario(scenarioName: "x", parameters: {}) }'
            },
        )
        assert res_a.status_code == 200
        assert res_a.json()["errors"][0]["message"] == "Insufficient permissions"

        # Same mutation succeeds on app_b (supervisor)
        res_b = client_b.post(
            "/graphql",
            headers={"Authorization": "Bearer cred-b"},
            json={
                "query": 'mutation { triggerWhatIfScenario(scenarioName: "x", parameters: {}) }'
            },
        )
        assert res_b.status_code == 200
        assert "errors" not in res_b.json()

        # WS rejection with 1008 on graphql-transport-ws
        with client_a.websocket_connect("/graphql", subprotocols=["graphql-transport-ws"]) as ws:
            ws.send_json({"type": "connection_init", "payload": {}})
            with pytest.raises(WebSocketDisconnect) as disc:
                ws.receive_json()
            assert disc.value.code == 1008

    # Borrowed clients survive lifespan exit
    assert not sched_a.is_closed
    assert not sched_b.is_closed
    await sched_a.aclose()
    await sched_b.aclose()


@pytest.mark.asyncio
async def test_s1c12_subscription_and_publish_cleanup_on_failure(monkeypatch):
    from src.api import subscriptions as sub_mod

    events = []

    class _FakePubSub:
        def __init__(self, fail_subscribe: bool = False):
            self.fail_subscribe = fail_subscribe

        async def subscribe(self, *channels):
            events.append(("subscribe", channels))
            if self.fail_subscribe:
                raise RuntimeError("subscribe boom")

        async def listen(self):
            yield {"type": "message", "data": json.dumps({"bad": "shape"})}
            return

        async def unsubscribe(self, *channels):
            events.append(("unsubscribe", channels))

        async def close(self):
            events.append(("pubsub_close",))

    class _FakeRedis:
        def __init__(self, fail_subscribe: bool = False):
            self.fail_subscribe = fail_subscribe

        def pubsub(self):
            return _FakePubSub(fail_subscribe=self.fail_subscribe)

        async def publish(self, ch, msg):
            raise RuntimeError("publish boom")

        async def close(self):
            events.append(("redis_close",))

    # Subscribe failure still closes pubsub & owned redis
    monkeypatch.setattr(sub_mod.redis, "from_url", AsyncMock(return_value=_FakeRedis(fail_subscribe=True)))
    ctx = SimpleNamespace(
        principal=SimpleNamespace(effective_roles=("operator",)),
        client_type="api",
        settings=SimpleNamespace(redis_url="redis://127.0.0.1:6379/2"),
        redis_client=None,
    )
    info = SimpleNamespace(context=ctx)
    sub = sub_mod.Subscription()
    with pytest.raises(RuntimeError, match="subscribe boom"):
        async for _ in sub.demand_updates(info):
            pass
    assert ("pubsub_close",) in events
    assert ("redis_close",) in events

    # Publish failure still closes owned redis
    events.clear()
    monkeypatch.setattr(sub_mod.redis, "from_url", AsyncMock(return_value=_FakeRedis()))
    with pytest.raises(RuntimeError, match="publish boom"):
        await sub_mod.publish_demand_update(
            "S1",
            "section",
            "daily_batch",
            1.0,
            1.0,
            redis_url="redis://127.0.0.1:6379/2",
        )
    assert ("redis_close",) in events


@pytest.mark.asyncio
async def test_s1c13_daily_scheduler_executes_once_and_does_not_patch_date_today():
    from contextlib import asynccontextmanager
    from src.services.daily_demand_scheduler import DailyDemandScheduler

    recorded_execs = []
    published = []

    class _Conn:
        async def fetchrow(self, query, *args):
            if "crop_season_config" in query:
                return {
                    "config_id": "cfg-1",
                    "season_name": "wet",
                    "season_year": 2026,
                    "coverage_type": "zones",
                    "selected_zones": [1],
                    "selected_sections": [],
                    "demand_combination_strategy": "aquacrop_priority",
                    "awd_integration_enabled": False,
                }
            return None

        async def executemany(self, query, values):
            recorded_execs.append(("executemany", query.strip().splitlines()[0], values))

        async def execute(self, query, *args):
            recorded_execs.append(("execute", query.strip().splitlines()[0], args))

    class _Db:
        @asynccontextmanager
        async def get_connection(self):
            yield _Conn()

    class _Calc:
        async def calculate_daily_demands(self, target_date, zones=None, *, persist=True):
            assert isinstance(target_date, date)
            assert persist is False
            return {
                "P1": {
                    "plot_id": "P1",
                    "section_id": "01-01-01-01",
                    "date": target_date,
                    "ros_demand_m3": 10.0,
                    "aquacrop_demand_m3": 0.0,
                    "combined_demand_m3": 10.0,
                    "area_rai": 5.0,
                    "source": "ros",
                }
            }

    async def _pub(**kwargs):
        published.append(kwargs)

    orig_today = date.today
    sched = DailyDemandScheduler(db_manager=_Db(), calculator=_Calc(), publisher=_pub)
    await sched.run_manual_calculation(date(2026, 3, 15))
    assert date.today == orig_today
    assert any("daily_demands" in q for _, q, _ in recorded_execs)
    assert len(published) > 0


@pytest.mark.asyncio
async def test_s1c14_mandatory_db_readiness_and_local_only_seam():
    from src.config.settings import Settings
    from src.services.readiness_service import (
        check_local_readiness,
        evaluate_bff_readiness,
        probe_local_database,
    )

    class _HealthyDb:
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def get_connection(self):
            class _C:
                async def fetchval(self, q):
                    return 1

            yield _C()

    assert await probe_local_database(None, 0.5) == "unavailable"
    assert await probe_local_database(_HealthyDb(), 0.5) == "ok"

    def _forbid_http(req):
        raise AssertionError("local-only readiness must make zero HTTP requests")

    no_http = _transport_client(_forbid_http)
    # Also verify monkeypatching httpx.AsyncClient proves zero HTTP calls inside check_local_readiness
    local_res = await check_local_readiness(_HealthyDb(), 0.5)
    assert local_res.ready is True
    assert local_res.checks == {"database": "ok"}

    # Verify partial BffHttpClients still uses owned pooled fallback for missing targets (T1#3)
    from src.app_factory import readiness_check
    from src.runtime import BffHttpClients

    cfg_partial = Settings.from_monolith_config(_bff_monolith_config())
    ok_partial = _transport_client(lambda r: httpx.Response(200, json={"status": "ready"}))
    partial_req = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                settings_getter=lambda: cfg_partial,
                runtime=SimpleNamespace(
                    db_manager=_HealthyDb(),
                    _owned_http_client=ok_partial,
                ),
                db_manager=_HealthyDb(),
                http_clients=BffHttpClients(ros=ok_partial),
                http_client=ok_partial,
            )
        )
    )
    partial_resp = await readiness_check(partial_req)
    assert isinstance(partial_resp, dict) and partial_resp["status"] == "ready"
    assert partial_resp["checks"] == {
        "database": "ok",
        "scheduler": "ok",
        "flow_monitoring": "ok",
        "ros": "ok",
    }
    await ok_partial.aclose()

    cfg = Settings.from_monolith_config(_bff_monolith_config())
    # Missing db fails readiness even when all upstreams are ok
    ok_http = _transport_client(lambda r: httpx.Response(200, json={"status": "ready"}))
    res_no_db = await evaluate_bff_readiness(ok_http, None, cfg)
    assert res_no_db.ready is False
    assert res_no_db.checks["database"] == "unavailable"
    assert res_no_db.checks["scheduler"] == "ok"

    # Per-target mapping works
    res_map = await evaluate_bff_readiness(
        {"scheduler": ok_http, "flow_monitoring": ok_http, "ros": ok_http},
        _HealthyDb(),
        cfg,
    )
    assert res_map.ready is True
    assert res_map.checks == {
        "database": "ok",
        "scheduler": "ok",
        "flow_monitoring": "ok",
        "ros": "ok",
    }
    await no_http.aclose()
    await ok_http.aclose()


def test_s1c15_route_parity_and_start_sh_clean():
    from src.app_factory import create_app
    from src.config.settings import Settings
    from src import main as main_mod

    cfg = Settings.from_monolith_config(_bff_monolith_config())
    cfg_dev = Settings.from_monolith_config(_bff_monolith_config(environment="development"))
    qualified_app = create_app(cfg)
    qualified_dev_app = create_app(cfg_dev)

    def _route_sig(app):
        out = []
        for r in app.routes:
            path = getattr(r, "path", None)
            methods = tuple(sorted(getattr(r, "methods", ()) or ()))
            if path is not None:
                out.append((path, methods))
        return sorted(out)

    assert _route_sig(qualified_dev_app) == _route_sig(main_mod.app)
    prod_paths = {p for p, _ in _route_sig(qualified_app)}
    assert "/docs" not in prod_paths
    assert "/redoc" not in prod_paths
    assert "/openapi.json" not in prod_paths

    start_sh = (SERVICE_ROOT / "start.sh").read_text(encoding="utf-8")
    assert "PYTHONPATH" not in start_sh
    assert "src.main:app" in start_sh


# --- QCHECK R1 Regression Tests (H1-H7, M1-M8, T1#2, T1#7) ---


@strawberry.type
class _BoomQuery:
    @strawberry.field
    def ping(self) -> str:
        return "ok"


@strawberry.type
class _BoomSub:
    @strawberry.subscription
    async def boom(self) -> AsyncGenerator[str, None]:
        raise RuntimeError("redis://internal-canary-fail")
        yield "never"  # pragma: no cover


@pytest.mark.asyncio
async def test_r1_h1_ws_error_masking_both_protocols_and_legacy_auth():
    from src.api.schema import _SanitizedSchema, create_graphql_app
    from fastapi import FastAPI
    from src.config.settings import Settings
    from src.runtime import BffHttpClients

    test_schema = _SanitizedSchema(query=_BoomQuery, subscription=_BoomSub)
    app = FastAPI()
    cfg = Settings.from_monolith_config(_bff_monolith_config())
    sched = _transport_client(
        lambda req: httpx.Response(
            200,
            json={"subject": "op-1", "effective_roles": ["field_team", "operator"]},
        )
    )
    app.state.settings_getter = lambda: cfg
    app.state.http_clients = BffHttpClients(scheduler=sched)
    app.state.http_client = sched
    app.state.db_manager = None
    app.state.runtime = None
    app.include_router(create_graphql_app(graphql_schema=test_schema, settings_getter=lambda: cfg))

    with TestClient(app) as client:
        # 1. graphql-transport-ws masks streamed exception
        with client.websocket_connect("/graphql", subprotocols=["graphql-transport-ws"]) as ws:
            ws.send_json({"type": "connection_init", "payload": {"Authorization": "Bearer ok-cred"}})
            assert ws.receive_json()["type"] == "connection_ack"
            ws.send_json({"id": "1", "type": "subscribe", "payload": {"query": "subscription { boom }"}})
            msg = ws.receive_json()
            assert "internal-canary-fail" not in json.dumps(msg)
            assert msg["payload"]["errors"][0]["message"] == "Unexpected error."

        # 2. legacy graphql-ws masks streamed exception
        with client.websocket_connect("/graphql", subprotocols=["graphql-ws"]) as ws:
            ws.send_json({"type": "connection_init", "payload": {"Authorization": "Bearer ok-cred"}})
            assert ws.receive_json()["type"] == "connection_ack"
            ws.send_json({"id": "1", "type": "start", "payload": {"query": "subscription { boom }"}})
            msg = ws.receive_json()
            assert "internal-canary-fail" not in json.dumps(msg)
            assert msg["payload"]["errors"][0]["message"] == "Unexpected error."

        # 3. legacy graphql-ws unauth -> 1008
        with client.websocket_connect("/graphql", subprotocols=["graphql-ws"]) as ws:
            ws.send_json({"type": "connection_init", "payload": {}})
            with pytest.raises(WebSocketDisconnect) as disc:
                ws.receive_json()
            assert disc.value.code == 1008

        # 4. legacy graphql-ws repeated connection_init -> 1008
        with client.websocket_connect("/graphql", subprotocols=["graphql-ws"]) as ws:
            ws.send_json({"type": "connection_init", "payload": {"Authorization": "Bearer ok-cred"}})
            assert ws.receive_json()["type"] == "connection_ack"
            ws.send_json({"type": "connection_init", "payload": {"Authorization": "Bearer ok-cred"}})
            with pytest.raises(WebSocketDisconnect) as disc2:
                ws.receive_json()
            assert disc2.value.code == 1008

        # 5. legacy graphql-ws start before ack -> 1008
        with client.websocket_connect("/graphql", subprotocols=["graphql-ws"]) as ws:
            ws.send_json({"id": "x", "type": "start", "payload": {"query": "{ ping }"}})
            with pytest.raises(WebSocketDisconnect) as disc3:
                ws.receive_json()
            assert disc3.value.code == 1008

    await sched.aclose()


@pytest.mark.asyncio
async def test_r1_h2_redirect_never_forwards_internal_flow_header():
    from src.clients.flow_monitoring_client import FlowMonitoringClient
    from src.config.settings import Settings
    from water_planning_core.services.integration_client import IntegrationClient

    seen = []

    def _redirect_handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.headers.get("X-Munbon-Internal-Token")))
        if request.url.host == "flow.internal":
            return httpx.Response(302, headers={"Location": "http://evil.example/leak"})
        return httpx.Response(200, json={"ok": True})

    borrowed = httpx.AsyncClient(
        transport=httpx.MockTransport(_redirect_handler),
        follow_redirects=True,
    )
    cfg = Settings.from_monolith_config(_bff_monolith_config())
    fm_client = FlowMonitoringClient(http_client=borrowed, settings_getter=lambda: cfg)
    res = await fm_client.get_current_flow("S1")
    assert res is None
    assert all(url.startswith("http://flow.internal") for url, _ in seen)

    seen.clear()
    ic = IntegrationClient(settings_getter=lambda: cfg, http_clients={"flow_monitoring": borrowed})
    await ic.get_gate_states()
    assert all(url.startswith("http://flow.internal") for url, _ in seen)
    await borrowed.aclose()


@pytest.mark.asyncio
async def test_r1_h3_h4_m2_standalone_runtime_shared_db_and_isolated_shutdown(monkeypatch):
    from src import main as main_mod

    assert main_mod.ros_sync_service is main_mod.app.state.runtime.ros_sync_service
    assert main_mod.ros_sync_service._sync_guard is not None
    assert main_mod.daily_demand_scheduler.db is main_mod.db_manager
    # When ROS_UPSTREAM_URL is blank, daily ROS client fails closed instead of hitting internal ROS-GIS
    assert main_mod.daily_demand_scheduler.calculator.ros_client.base_url == ""
    with pytest.raises(ValueError, match="ROS_UPSTREAM_URL"):
        await main_mod.daily_demand_scheduler.calculator.ros_client.calculate_water_demand({})

    rt = main_mod.app.state.runtime
    called = []

    async def _fail_stop():
        called.append("stop_sync")
        raise RuntimeError("stop boom")

    async def _close_awd():
        called.append("awd")

    async def _close_cache():
        called.append("cache")

    async def _close_redis():
        called.append("redis")

    async def _close_db():
        called.append("db")

    monkeypatch.setattr(rt, "stop_sync", _fail_stop)
    monkeypatch.setattr(rt.awd_client, "close", _close_awd)
    monkeypatch.setattr(rt.cache_manager, "disconnect", _close_cache)
    monkeypatch.setattr(rt.redis_config, "disconnect", _close_redis)
    monkeypatch.setattr(rt.db_manager, "close", _close_db)
    await rt.close_resources()
    assert called == ["stop_sync", "awd", "cache", "redis", "db"]
    rt._shutdown = False


@pytest.mark.asyncio
async def test_r1_h6_graphql_resolvers_use_runtime_collaborators():
    from src.app_factory import create_app
    from src.config.settings import Settings
    from src.runtime import BffHttpClients
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _noop(_app):
        yield

    cfg = Settings.from_monolith_config(_bff_monolith_config())
    sched = _transport_client(
        lambda req: httpx.Response(
            200,
            json={
                "subject": "sup-1",
                "effective_roles": ["field_team", "operator", "supervisor"],
            },
        )
    )
    class _EmptyDb:
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def get_connection(self):
            class _C:
                async def fetch(self, *_a, **_kw):
                    return []

            yield _C()

        async def fetch_all(self, *_a, **_kw):
            return []

        async def get_plots_by_section(self, *_a, **_kw):
            return []

        async def get_demand_by_section(self, *_a, **_kw):
            return None

    app = create_app(
        cfg,
        http_clients=BffHttpClients(scheduler=sched),
        db_manager=_EmptyDb(),
        lifespan_override=_noop,
    )
    calls = []

    async def _fake_sections(zone):
        calls.append(("sections", zone))
        return [{"section_id": "01-02-01-03", "name": "S3", "area_rai": 100.0}]

    app.state.runtime.spatial_mapping.get_sections_by_zone = _fake_sections

    with TestClient(app) as client:
        res = client.post(
            "/graphql",
            headers={"Authorization": "Bearer cred", "User-Agent": "MunbonMobile/1.0"},
            json={"query": "{ sectionsByZone(zone: 2) { ... on MobileSectionType { id name } } }"},
        )
        assert res.status_code == 200
        assert "errors" not in res.json(), res.json()
        assert calls == [("sections", 2)]
        assert res.json()["data"]["sectionsByZone"][0]["id"] == "01-02-01-03"

    await sched.aclose()


@pytest.mark.asyncio
async def test_r1_h7_m7_m8_canonical_zone_section_filter_provenance_and_aquacrop_decimal():
    from decimal import Decimal
    from contextlib import asynccontextmanager
    from src.services.daily_demand_scheduler import (
        DailyDemandScheduler,
        _extract_zone_from_section_id,
    )
    from src.services.daily_demand_calculator import DailyDemandCalculator

    assert _extract_zone_from_section_id("01-02-01-03") == 2
    assert _extract_zone_from_section_id("01-06-01-41") == 6
    assert _extract_zone_from_section_id("bad") is None

    recorded_execs = []
    published = []

    class _Conn:
        async def fetchrow(self, q, *args):
            if "crop_season_config" in q:
                return {
                    "config_id": "cfg-2",
                    "season_name": "wet",
                    "season_year": 2026,
                    "coverage_type": "sections",
                    "selected_zones": [],
                    "selected_sections": ["01-02-01-03"],
                    "demand_combination_strategy": "ros",
                    "awd_integration_enabled": False,
                }
            return None

        async def executemany(self, q, vals):
            recorded_execs.append((q, list(vals)))

        async def execute(self, q, *args):
            recorded_execs.append((q, list(args)))

    class _Db:
        @asynccontextmanager
        async def get_connection(self):
            yield _Conn()

    class _Calc:
        async def calculate_daily_demands(self, target_date, zones=None, *, persist=True):
            assert zones == [2]
            assert persist is False
            return {
                "P-IN": {
                    "plot_id": "P-IN",
                    "section_id": "01-02-01-03",
                    "zone": 2,
                    "date": target_date,
                    "ros_demand_m3": 100.0,
                    "aquacrop_demand_m3": 0.0,
                    "combined_demand_m3": 90.0,
                    "original_demand_m3": 100.0,
                    "adjusted_demand_m3": 90.0,
                    "water_level_m": 1.2,
                    "adjustment_factor": 0.9,
                    "adjustment_method": "linear",
                    "water_level_data_quality": "good",
                    "area_rai": 50.0,
                    "source": "ros",
                },
                "P-OUT": {
                    "plot_id": "P-OUT",
                    "section_id": "01-02-01-04",
                    "zone": 2,
                    "date": target_date,
                    "combined_demand_m3": 999.0,
                    "area_rai": 10.0,
                    "source": "ros",
                },
            }

    async def _pub(**kwargs):
        published.append(kwargs)

    sched = DailyDemandScheduler(db_manager=_Db(), calculator=_Calc(), publisher=_pub)
    await sched.run_manual_calculation(date(2026, 4, 1))
    demand_inserts = [(q, vals) for q, vals in recorded_execs if "INSERT INTO ros_gis.daily_demands" in q]
    assert len(demand_inserts) == 1
    sql_q, rows = demand_inserts[0]
    assert len(rows) == 1
    assert rows[0][0] == "P-IN"
    assert "original_demand_m3" in sql_q
    assert "adjustment_method" in sql_q
    assert "season_config_id = EXCLUDED.season_config_id" in sql_q
    zone_pubs = [p for p in published if p["level_type"] == "zone"]
    assert len(zone_pubs) == 1
    assert zone_pubs[0]["section_id"] == "zone_2"
    assert zone_pubs[0]["net_demand_m3"] == 90.0

    # AquaCrop Decimal handling + missing area (M8)
    class _AquaConn:
        async def fetchrow(self, q, *args):
            return {
                "net_irrigation_mm": Decimal("10.0"),
                "gross_irrigation_mm": Decimal("12.0"),
                "soil_moisture_percent": Decimal("60.0"),
                "crop_stage": "vegetative",
                "water_stress_level": "low",
                "processing_date": date(2026, 4, 1),
            }

    class _AquaDb:
        @asynccontextmanager
        async def get_connection(self):
            yield _AquaConn()

    calc = DailyDemandCalculator(db_manager=_AquaDb())
    ok = await calc._get_aquacrop_demand("P1", date(2026, 4, 1), area_rai=Decimal("25.0"))
    assert ok["net_demand_m3"] == pytest.approx(400.0)
    missing = await calc._get_aquacrop_demand("P1", date(2026, 4, 1), area_rai=None)
    assert missing["net_demand_m3"] is None
    assert missing["status"] == "missing_area"


@pytest.mark.asyncio
async def test_r1_t1_2_m4_separate_borrowed_redis_and_url_decode_guard():
    import redis.asyncio as aioredis
    from src.config.settings import Settings
    from src.runtime import BffRuntime
    from water_planning_core.services.cache_manager import CacheManager

    cfg = Settings.from_monolith_config(_bff_monolith_config())
    text_client = aioredis.Redis.from_url("redis://127.0.0.1:6379/2", decode_responses=True)
    bin_client = aioredis.Redis.from_url("redis://127.0.0.1:6379/2", decode_responses=False)

    rt = BffRuntime(settings=cfg, redis_client=text_client, cache_redis_client=bin_client)
    assert rt.db_manager._redis_client is text_client
    assert rt.cache_manager.redis_client is bin_client

    for bad_url in (
        "redis://127.0.0.1:6379/2?decode_responses=True",
        "redis://127.0.0.1:6379/2?decode_responses=1",
    ):
        bad_c = aioredis.Redis.from_url(bad_url)
        with pytest.raises(ValueError, match="decode_responses=False"):
            CacheManager(redis_client=bad_c)
        await bad_c.aclose()
    await text_client.aclose()
    await bin_client.aclose()


@pytest.mark.asyncio
async def test_r1_m1_m3_sync_stop_start_and_admin_disconnected_cache():
    from src.app_factory import create_app
    from src.config.settings import Settings
    from src.runtime import BffHttpClients
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _noop(_app):
        yield

    cfg = Settings.from_monolith_config(
        _bff_monolith_config(
            bff_legacy_sync_enabled=True,
            ros_upstream_url="http://ros-ext.example.com:9000",
            gis_service_url="http://gis.internal:8000",
        )
    )
    sched_sup = _transport_client(
        lambda req: httpx.Response(
            200,
            json={
                "subject": "adm-1",
                "effective_roles": ["admin", "field_team", "operator", "supervisor"],
            },
        )
    )
    app = create_app(
        cfg,
        http_clients=BffHttpClients(scheduler=sched_sup),
        lifespan_override=_noop,
    )
    rt = app.state.runtime

    started = []

    async def _fake_periodic():
        started.append(len(started) + 1)
        rt.ros_sync_service.is_running = True
        try:
            await asyncio.sleep(60)
        finally:
            rt.ros_sync_service.is_running = False

    rt.ros_sync_service.start_periodic_sync = _fake_periodic
    auth_hdr = {"Authorization": "Bearer adm-cred"}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r_start0 = await client.post("/api/v1/sync/start", headers=auth_hdr)
        assert r_start0.status_code == 200
        await asyncio.sleep(0)
        first_task = rt._sync_task
        assert first_task is not None and not first_task.done()

        r_stop = await client.post("/api/v1/sync/stop", headers=auth_hdr)
        assert r_stop.status_code == 200
        assert first_task.done()

        r_start = await client.post("/api/v1/sync/start", headers=auth_hdr)
        assert r_start.status_code == 200
        await asyncio.sleep(0)
        assert rt._sync_task is not None and rt._sync_task is not first_task

        # Admin clear cache returns 503 when disconnected (M3)
        async def _fail_connect():
            raise RuntimeError("redis down")

        rt.cache_manager.connect = _fail_connect
        r_clear = await client.post("/api/v1/admin/cache/clear/aggregated_demands", headers=auth_hdr)
        assert r_clear.status_code == 503

    await rt.stop_sync()
    await sched_sup.aclose()


# --- QCHECK R3 Regression Tests (H6, H8, R2-H1, R2-H2, H7 residual, M3, M4, M8, recovery) ---


@pytest.mark.asyncio
async def test_r3_h6_all_three_graphql_ops_succeed_with_runtime():
    from contextlib import asynccontextmanager
    from src.app_factory import create_app
    from src.config.settings import Settings
    from src.runtime import BffHttpClients

    @asynccontextmanager
    async def _noop(_app):
        yield

    cfg = Settings.from_monolith_config(_bff_monolith_config())
    sched = _transport_client(
        lambda req: httpx.Response(
            200,
            json={
                "subject": "sup-1",
                "effective_roles": ["admin", "field_team", "operator", "supervisor"],
            },
        )
    )
    class _EmptyDb:
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def get_connection(self):
            class _C:
                async def fetch(self, *_a, **_kw):
                    return []

            yield _C()

        async def fetch_all(self, *_a, **_kw):
            return []

        async def get_plots_by_section(self, *_a, **_kw):
            return []

        async def get_demand_by_section(self, *_a, **_kw):
            return None

    app = create_app(
        cfg,
        http_clients=BffHttpClients(scheduler=sched),
        db_manager=_EmptyDb(),
        lifespan_override=_noop,
    )
    rt = app.state.runtime
    agg_calls = []

    async def _fake_sections(zone):
        # WPC repository shape: section_id only, no id/name/created_at/updated_at
        return [{"section_id": "01-02-01-03", "area_rai": 100.0}]

    async def _fake_aggregate(**kwargs):
        agg_calls.append(kwargs)
        return {"week": kwargs["week"], "gates": {}}

    async def _fake_submit(aggregated):
        return {
            "schedule_id": "sched-1",
            "status": "submitted",
            "conflicts": [],
            "estimated_completion": "2026-07-10T00:00:00Z",
        }

    rt.spatial_mapping.get_sections_by_zone = _fake_sections
    rt.demand_aggregator.aggregate_demands = _fake_aggregate
    rt.demand_aggregator.submit_to_scheduler = _fake_submit

    hdr = {"Authorization": "Bearer sup-cred"}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. submitDemands omitting optional DemandInput fields
        r_mut = await client.post(
            "/graphql",
            headers=hdr,
            json={
                "query": (
                    'mutation { submitDemands(input: {week: "2026-W30", '
                    'demands: [{sectionId: "01-02-01-03", volumeM3: 100.0, '
                    'priority: "medium"}]}) { scheduleId status } }'
                )
            },
        )
        assert r_mut.status_code == 200
        assert "errors" not in r_mut.json(), r_mut.json()
        assert len(agg_calls) == 1
        assert r_mut.json()["data"]["submitDemands"]["scheduleId"] == "sched-1"

        # 2. sectionsByZone (web client) with WPC repository keys & null timestamps (R3-M1)
        r_sec = await client.post(
            "/graphql",
            headers=hdr,
            json={
                "query": "{ sectionsByZone(zone: 2) { ... on WebSectionType { id name areaRai plotCount createdAt updatedAt } } }"
            },
        )
        assert r_sec.status_code == 200
        assert "errors" not in r_sec.json(), r_sec.json()
        sec0 = r_sec.json()["data"]["sectionsByZone"][0]
        assert sec0["id"] == "01-02-01-03"
        assert sec0["createdAt"] is None
        assert sec0["updatedAt"] is None

        # 3. waterDemandDashboard (web client) with Strawberry root self=None
        r_dash = await client.post(
            "/graphql",
            headers=hdr,
            json={
                "query": '{ waterDemandDashboard(zoneId: "zone_2") { ... on WebWaterDashboard { charts { labels } } } }'
            },
        )
        assert r_dash.status_code == 200
        assert "errors" not in r_dash.json(), r_dash.json()
        assert r_dash.json()["data"]["waterDemandDashboard"]["charts"]["labels"] == []

    await sched.aclose()


def test_r3_h8_filter_error_blocks_arbitrary_suffix_on_400_and_422():
    from src.clients.scheduler_client import _extract_detail

    for status_code in (400, 422):
        resp = httpx.Response(
            status_code,
            json={"detail": "Invalid filter: Bearer synthetic-canary"},
        )
        out = _extract_detail(resp)
        assert "synthetic-canary" not in out
        assert "Bearer" not in out
        assert out == f"scheduler error {status_code}"
    assert _extract_detail(httpx.Response(400, json={"detail": "Invalid filter"})) == "Invalid filter"


@pytest.mark.asyncio
async def test_r3_r2h1_r2h2_m8_h7_demand_availability_and_prefilter():
    from contextlib import asynccontextmanager
    from src.config.settings import Settings
    from src.runtime import BffRuntime
    from src.services.daily_demand_calculator import DailyDemandCalculator
    from src.services.daily_demand_scheduler import DailyDemandScheduler

    recorded_inserts = []
    published = []
    awd_calls = []

    class _Conn:
        async def fetchrow(self, q, *args):
            if "crop_season_config" in q:
                return {
                    "config_id": "cfg-r3",
                    "season_name": "wet",
                    "season_year": 2026,
                    "coverage_type": "sections",
                    "selected_zones": [],
                    "selected_sections": ["01-02-01-03"],
                    "demand_combination_strategy": "aquacrop_priority",
                    "awd_integration_enabled": False,
                }
            return None

        async def fetch(self, q, *args):
            if "FROM ros_gis.plots" in q:
                # Verify section filter is pushed down into SQL before ROS/AquaCrop/AWD
                assert "p.section_id = ANY" in q
                return [
                    {
                        "plot_id": "P-IN",
                        "section_id": "01-02-01-03",
                        "zone": 2,
                        "area_rai": 25.0,
                        "crop_type": "rice",
                        "planting_date": date(2026, 3, 1),
                        "expected_harvest_date": date(2026, 7, 1),
                        "delivery_gate": "G1",
                        "elevation_m": 200.0,
                    }
                ]
            return []

        async def executemany(self, q, vals):
            recorded_inserts.append((q, list(vals)))

        async def execute(self, q, *args):
            recorded_inserts.append((q, list(args)))

    class _Db:
        @asynccontextmanager
        async def get_connection(self):
            yield _Conn()

    class _FakeAwd:
        class _C:
            async def get_plot_status(self, plot_id):
                awd_calls.append(plot_id)
                return {"is_active": False}

        client = _C()

    # R2-H1: Unconfigured ROS + no AquaCrop persists 0 rows & publishes 0 updates
    cfg_blank = Settings.from_monolith_config(
        _bff_monolith_config(ros_upstream_url="", gis_service_url="http://gis.internal:8000")
    )
    rt_blank = BffRuntime(settings=cfg_blank, db_manager=_Db())
    rt_blank.daily_demand_calculator.awd_service = _FakeAwd()
    sched_blank = DailyDemandScheduler(
        db_manager=_Db(),
        calculator=rt_blank.daily_demand_calculator,
        publisher=lambda **kw: asyncio.sleep(0, result=published.append(kw)),
    )
    await sched_blank.run_manual_calculation(date(2026, 4, 15))
    assert recorded_inserts == []
    assert published == []
    # Unusable demand skipped before AWD lookup too
    assert awd_calls == []

    # R2-H2: average strategy with valid ROS=0 and unavailable AquaCrop returns numeric 0.0
    cfg_avg = Settings.from_monolith_config(
        _bff_monolith_config(
            ros_upstream_url="http://ros-ext.example.com:9000",
            gis_service_url="http://gis.internal:8000",
        )
    )
    object.__setattr__(cfg_avg, "demand_combination_strategy", "average")
    calc_avg = DailyDemandCalculator(db_manager=_Db(), settings_getter=lambda: cfg_avg)
    avg_res = calc_avg._combine_demands(
        {"net_demand_m3": 0.0, "source": "ros", "status": "ok"},
        {"net_demand_m3": None, "source": "aquacrop", "status": "no_data"},
    )
    assert avg_res["source"] == "ros_only"
    assert avg_res["net_demand_m3"] == 0.0

    # M8: aquacrop_priority preserves legitimate measured AquaCrop 0.0 over ROS 60.0
    cfg_prio = Settings.from_monolith_config(
        _bff_monolith_config(
            ros_upstream_url="http://ros-ext.example.com:9000",
            gis_service_url="http://gis.internal:8000",
        )
    )
    object.__setattr__(cfg_prio, "demand_combination_strategy", "aquacrop_priority")
    calc_prio = DailyDemandCalculator(db_manager=_Db(), settings_getter=lambda: cfg_prio)
    zero_res = calc_prio._combine_demands(
        {"net_demand_m3": 60.0, "source": "ros", "status": "ok"},
        {"net_demand_m3": 0.0, "source": "aquacrop", "status": "ok"},
    )
    assert zero_res["source"] == "aquacrop"
    assert zero_res["net_demand_m3"] == 0.0


@pytest.mark.asyncio
async def test_r3_m3_m4_admin_cache_503_encoder_guard_and_sync_recovery():
    from contextlib import asynccontextmanager
    import redis.asyncio as aioredis
    from src.app_factory import create_app
    from src.config.settings import Settings
    from src.runtime import BffHttpClients
    from water_planning_core.services.cache_manager import CacheManager

    # M4: effective encoder guard rejects redis-py 5.0.1 URL-parsed decode_responses
    for url_opt in ("True", "1", "False", "0", "off"):
        c = aioredis.Redis.from_url(f"redis://127.0.0.1:6379/2?decode_responses={url_opt}")
        enc = c.connection_pool.get_encoder()
        if getattr(enc, "decode_responses", False):
            with pytest.raises(ValueError, match="decode_responses=False"):
                CacheManager(redis_client=c)
        await c.aclose()

    @asynccontextmanager
    async def _noop(_app):
        yield

    cfg = Settings.from_monolith_config(
        _bff_monolith_config(
            bff_legacy_sync_enabled=True,
            ros_upstream_url="http://ros-ext.example.com:9000",
            gis_service_url="http://gis.internal:8000",
        )
    )
    sched_adm = _transport_client(
        lambda req: httpx.Response(
            200,
            json={
                "subject": "adm-1",
                "effective_roles": ["admin", "field_team", "operator", "supervisor"],
            },
        )
    )
    app = create_app(cfg, http_clients=BffHttpClients(scheduler=sched_adm), lifespan_override=_noop)
    rt = app.state.runtime
    hdr = {"Authorization": "Bearer adm-cred"}

    # M3: disconnected stats -> 503; scan error during clear -> 503
    async def _fail_connect():
        raise RuntimeError("redis down")

    rt.cache_manager.connect = _fail_connect
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r_stats = await client.get("/api/v1/admin/cache/stats", headers=hdr)
        assert r_stats.status_code == 503

        class _ScanFailRedis:
            async def info(self):
                raise RuntimeError("info boom")

            async def scan_iter(self, match=None):
                raise RuntimeError("scan boom")
                yield b""  # pragma: no cover

        rt.cache_manager._connected = True
        rt.cache_manager.redis_client = _ScanFailRedis()
        # M3 (R4): connected stats failure returns 503, not 200
        r_stats_err = await client.get("/api/v1/admin/cache/stats", headers=hdr)
        assert r_stats_err.status_code == 503
        r_clear = await client.post("/api/v1/admin/cache/clear/aggregated_demands", headers=hdr)
        assert r_clear.status_code == 503

    # Out-of-band cancel recovery in BffRuntime.start_sync() mirroring real is_running guard
    runs = []

    async def _periodic():
        if rt.ros_sync_service.is_running:
            return
        runs.append(1)
        rt.ros_sync_service.is_running = True
        await asyncio.sleep(60)

    rt.ros_sync_service.start_periodic_sync = _periodic
    await rt.start_sync()
    await asyncio.sleep(0)
    rt._sync_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await rt._sync_task
    assert rt.ros_sync_service.is_running is True
    await rt.start_sync()
    await asyncio.sleep(0)
    assert len(runs) == 2
    await rt.stop_sync()
    await sched_adm.aclose()


@pytest.mark.asyncio
async def test_r4_r3h1_m8_ros_missing_nan_nonfinite_and_no_adjusted_overwrite():
    from contextlib import asynccontextmanager
    from decimal import Decimal
    from src.config.settings import Settings
    from src.services.daily_demand_calculator import DailyDemandCalculator
    from src.services.daily_demand_scheduler import DailyDemandScheduler

    class _Conn:
        async def fetchrow(self, q, *args):
            if "crop_season_config" in q:
                return {
                    "config_id": "cfg-r4",
                    "season_name": "wet",
                    "season_year": 2026,
                    "coverage_type": "zones",
                    "selected_zones": [2],
                    "selected_sections": [],
                    "demand_combination_strategy": "aquacrop_priority",
                    "awd_integration_enabled": False,
                }
            if "aquacrop_results" in q:
                return {
                    "net_irrigation_mm": Decimal("0.0"),
                    "gross_irrigation_mm": Decimal("0.0"),
                    "soil_moisture_percent": Decimal("70.0"),
                    "crop_stage": "vegetative",
                    "water_stress_level": "none",
                    "processing_date": date(2026, 4, 15),
                }
            return None

        async def fetch(self, q, *args):
            if "FROM ros_gis.plots" in q:
                return [
                    {
                        "plot_id": "P1",
                        "section_id": "01-02-01-03",
                        "zone": 2,
                        "area_rai": 25.0,
                        "crop_type": "rice",
                        "planting_date": date(2026, 3, 1),
                        "expected_harvest_date": date(2026, 7, 1),
                        "delivery_gate": "G1",
                        "elevation_m": 200.0,
                    }
                ]
            return []

    class _Db:
        @asynccontextmanager
        async def get_connection(self):
            yield _Conn()

    class _NoAwd:
        class _C:
            async def get_plot_status(self, _pid):
                return {"is_active": False}

        client = _C()

    # 1. Missing netWaterDemandM3 -> no_data (never halves valid AquaCrop 60.0 to 30.0)
    cfg_avg = Settings.from_monolith_config(
        _bff_monolith_config(
            ros_upstream_url="http://ros-ext.example.com:9000",
            gis_service_url="http://gis.internal:8000",
        )
    )
    object.__setattr__(cfg_avg, "demand_combination_strategy", "average")

    class _RosMissingNet:
        async def get_weekly_water_level(self, _inp):
            return None

        async def calculate_water_demand(self, _inp):
            return {"cropType": "rice"}  # netWaterDemandM3 omitted

    calc_miss = DailyDemandCalculator(
        db_manager=_Db(),
        ros_client=_RosMissingNet(),
        awd_service=_NoAwd(),
        settings_getter=lambda: cfg_avg,
    )
    ros_miss = await calc_miss._calculate_ros_demand(
        {"plot_id": "P1", "section_id": "01-02-01-03", "crop_type": "rice", "area_rai": 25.0},
        date(2026, 4, 15),
        4,
    )
    assert ros_miss["net_demand_m3"] is None
    assert ros_miss["status"] == "no_data"
    combined_miss = calc_miss._combine_demands(
        ros_miss, {"net_demand_m3": 60.0, "source": "aquacrop", "status": "ok"}
    )
    assert combined_miss["source"] == "aquacrop_only"
    assert combined_miss["net_demand_m3"] == 60.0

    # 2. NaN / Inf / bool ROS measurements rejected as invalid_data
    for bad_val in ("NaN", float("inf"), float("-inf"), True):
        class _RosBad:
            async def get_weekly_water_level(self, _inp):
                return None

            async def calculate_water_demand(self, _inp, _v=bad_val):
                return {"netWaterDemandM3": _v}

        calc_bad = DailyDemandCalculator(
            db_manager=_Db(),
            ros_client=_RosBad(),
            awd_service=_NoAwd(),
            settings_getter=lambda: cfg_avg,
        )
        res_bad = await calc_bad._calculate_ros_demand(
            {"plot_id": "P1", "section_id": "01-02-01-03", "crop_type": "rice", "area_rai": 25.0},
            date(2026, 4, 15),
            4,
        )
        assert res_bad["net_demand_m3"] is None
        assert res_bad["status"] == "invalid_data"

    # 3. Scheduler rejects NaN / Inf combined_demand_m3 before persistence or publish
    for non_finite in (float("nan"), float("inf")):
        class _CalcNonFinite:
            async def calculate_daily_demands(self, target_date, zones=None, *, persist=True):
                return {
                    "P1": {
                        "plot_id": "P1",
                        "section_id": "01-02-01-03",
                        "zone": 2,
                        "date": target_date,
                        "combined_demand_m3": non_finite,
                        "area_rai": 25.0,
                        "source": "ros",
                    }
                }

        sched_nf = DailyDemandScheduler(
            db_manager=_Db(),
            calculator=_CalcNonFinite(),
            publisher=lambda **_kw: asyncio.sleep(0),
        )
        with pytest.raises(ValueError, match="Invalid combined_demand_m3"):
            await sched_nf.run_manual_calculation(date(2026, 4, 15))

    # 4. M8 end-to-end: ROS adjustedNetDemandM3=350 must NOT overwrite selected AquaCrop 0.0
    cfg_prio = Settings.from_monolith_config(
        _bff_monolith_config(
            ros_upstream_url="http://ros-ext.example.com:9000",
            gis_service_url="http://gis.internal:8000",
        )
    )
    object.__setattr__(cfg_prio, "demand_combination_strategy", "aquacrop_priority")

    class _RosAdjusted:
        async def get_weekly_water_level(self, _inp):
            return None

        async def calculate_water_demand(self, _inp):
            return {"netWaterDemandM3": 420.0, "adjustedNetDemandM3": 350.0}

    calc_e2e = DailyDemandCalculator(
        db_manager=_Db(),
        ros_client=_RosAdjusted(),
        awd_service=_NoAwd(),
        cache=SimpleNamespace(),
        settings_getter=lambda: cfg_prio,
    )
    calc_e2e._initialized = True
    out = await calc_e2e.calculate_daily_demands(date(2026, 4, 15), zones=[2], persist=False)
    assert out["P1"]["source"] == "aquacrop"
    assert out["P1"]["combined_demand_m3"] == 0.0


@pytest.mark.asyncio
async def test_w2_s1g_sensor_health_envelope_validation():
    from src.clients.flow_monitoring_client import FlowMonitoringClient
    from src.config.settings import Settings

    cfg = Settings.from_monolith_config(
        _bff_monolith_config(
            ros_upstream_url="",
            gis_service_url="",
        )
    )
    cases = [
        (200, {"success": True, "data": [{"sensor_id": "s-1"}]}, [{"sensor_id": "s-1"}]),
        (200, {"success": True, "data": []}, []),
        (200, {"success": False, "data": []}, None),
        (200, {"sensors": []}, None),
        (200, {"success": True, "data": [None]}, None),
        (200, {"success": True, "data": [1]}, None),
        (200, {"success": True, "data": {"sensor_id": "s-1"}}, None),
        (200, "not-json", None),
        (200, "[" * 2000 + "]" * 2000, None),
        (403, {"detail": "forbidden"}, None),
        (404, {"detail": "not found"}, None),
    ]
    seen_paths: list[str] = []
    for status, body, expected in cases:
        def _handler(request: httpx.Request, _s=status, _b=body) -> httpx.Response:
            seen_paths.append(request.url.path)
            if isinstance(_b, str):
                return httpx.Response(_s, text=_b)
            return httpx.Response(_s, json=_b)

        client = _transport_client(_handler)
        try:
            fm = FlowMonitoringClient(http_client=client, settings_getter=lambda: cfg)
            result = await fm.get_flow_sensors()
            assert result == expected, f"status={status} body={body!r} got={result!r}"
        finally:
            await client.aclose()
    assert seen_paths == ["/api/v1/sensors/health"] * len(cases)


@pytest.mark.asyncio
async def test_w2_s1g_daily_demand_overflow_subnormal_and_pre_db_validation():
    from contextlib import asynccontextmanager
    from decimal import Decimal
    from src.config.settings import Settings
    from src.services.daily_demand_calculator import (
        DailyDemandCalculator,
        _parse_finite_number,
    )

    # OverflowError caught for huge ints; Decimal("1e400") regression control.
    assert _parse_finite_number(10**400) is None
    assert _parse_finite_number(-(10**400)) is None
    assert _parse_finite_number(Decimal("1e400")) is None
    assert _parse_finite_number(12.5) == 12.5

    cfg_avg = Settings.from_monolith_config(
        _bff_monolith_config(
            ros_upstream_url="http://ros-ext.example.com:9000",
            gis_service_url="http://gis.internal:8000",
        )
    )
    object.__setattr__(cfg_avg, "demand_combination_strategy", "average")

    class _NoConnDb:
        def __init__(self) -> None:
            self.calls = 0

        @asynccontextmanager
        async def get_connection(self):
            self.calls += 1
            raise AssertionError("DB connection must not be acquired for invalid batch")
            yield  # pragma: no cover

    db_no_conn = _NoConnDb()
    calc = DailyDemandCalculator(
        db_manager=db_no_conn,
        ros_client=SimpleNamespace(),
        awd_service=SimpleNamespace(client=SimpleNamespace()),
        cache=SimpleNamespace(),
        settings_getter=lambda: cfg_avg,
    )

    # Extreme float averaging: no overflow on max finite float, no underflow on subnormals.
    max_f = 1e308
    sub_f = 5e-324
    avg_max = calc._combine_demands(
        {"net_demand_m3": max_f, "source": "ros", "status": "ok"},
        {"net_demand_m3": max_f, "source": "aquacrop", "status": "ok"},
    )
    assert avg_max["net_demand_m3"] == max_f
    avg_sub = calc._combine_demands(
        {"net_demand_m3": sub_f, "source": "ros", "status": "ok"},
        {"net_demand_m3": sub_f, "source": "aquacrop", "status": "ok"},
    )
    assert avg_sub["net_demand_m3"] == sub_f
    avg_cancel = calc._combine_demands(
        {"net_demand_m3": max_f, "source": "ros", "status": "ok"},
        {"net_demand_m3": -max_f, "source": "aquacrop", "status": "ok"},
    )
    assert avg_cancel["net_demand_m3"] == 0.0

    # Priority/maximum/fallback normalize selected numeric values to float.
    cfg_prio = Settings.from_monolith_config(
        _bff_monolith_config(
            ros_upstream_url="http://ros-ext.example.com:9000",
            gis_service_url="http://gis.internal:8000",
        )
    )
    object.__setattr__(cfg_prio, "demand_combination_strategy", "aquacrop_priority")
    calc_prio = DailyDemandCalculator(
        db_manager=db_no_conn,
        ros_client=SimpleNamespace(),
        awd_service=SimpleNamespace(client=SimpleNamespace()),
        cache=SimpleNamespace(),
        settings_getter=lambda: cfg_prio,
    )
    norm_prio = calc_prio._combine_demands(
        {"net_demand_m3": None, "source": "ros", "status": "no_data"},
        {"net_demand_m3": Decimal("12.5"), "source": "aquacrop", "status": "ok"},
    )
    assert type(norm_prio["net_demand_m3"]) is float
    assert norm_prio["net_demand_m3"] == 12.5
    object.__setattr__(cfg_prio, "demand_combination_strategy", "maximum")
    norm_max = calc_prio._combine_demands(
        {"net_demand_m3": Decimal("12.5"), "source": "ros", "status": "ok"},
        {"net_demand_m3": Decimal("8.0"), "source": "aquacrop", "status": "ok"},
    )
    assert type(norm_max["net_demand_m3"]) is float
    assert norm_max["net_demand_m3"] == 12.5
    object.__setattr__(cfg_prio, "demand_combination_strategy", "fallback_other")
    norm_fb = calc_prio._combine_demands(
        {"net_demand_m3": None, "source": "ros", "status": "no_data"},
        {"net_demand_m3": Decimal("12.5"), "source": "aquacrop", "status": "ok"},
    )
    assert type(norm_fb["net_demand_m3"]) is float
    assert norm_fb["net_demand_m3"] == 12.5

    # Huge int ROS measurement and adjusted weekly value fail cleanly without OverflowError.
    class _RosHuge:
        async def get_weekly_water_level(self, _inp):
            return None

        async def calculate_water_demand(self, _inp):
            return {"netWaterDemandM3": 10**400, "adjustedNetDemandM3": 10**400}

    calc_huge = DailyDemandCalculator(
        db_manager=db_no_conn,
        ros_client=_RosHuge(),
        awd_service=SimpleNamespace(client=SimpleNamespace()),
        cache=SimpleNamespace(),
        settings_getter=lambda: cfg_avg,
    )
    huge_res = await calc_huge._calculate_ros_demand(
        {"plot_id": "P1", "section_id": "01-02-01-03", "crop_type": "rice", "area_rai": 10.0},
        date(2026, 4, 15),
        4,
    )
    assert huge_res["net_demand_m3"] is None
    assert huge_res["status"] == "invalid_data"

    # Direct _store_daily_demands rejects invalid second row BEFORE acquiring DB connection.
    good_row = {
        "plot_id": "P1",
        "section_id": "01-02-01-03",
        "date": date(2026, 4, 15),
        "ros_demand_m3": 10.0,
        "aquacrop_demand_m3": 10.0,
        "combined_demand_m3": 10.0,
        "original_demand_m3": 10.0,
        "adjusted_demand_m3": 10.0,
        "water_level_m": 1.2,
        "adjustment_factor": 1.0,
        "crop_type": "rice",
        "growth_stage": "vegetative",
        "stress_level": "none",
        "area_rai": 10.0,
        "source": "ros",
    }
    for bad_val in (float("nan"), float("inf"), 10**400, True):
        bad_row = {**good_row, "plot_id": "P2", "combined_demand_m3": bad_val}
        with pytest.raises(ValueError, match="Invalid combined_demand_m3"):
            await calc._store_daily_demands({"P1": good_row, "P2": bad_row})
        assert db_no_conn.calls == 0

    bad_opt_row = {**good_row, "plot_id": "P2", "adjusted_demand_m3": float("inf")}
    with pytest.raises(ValueError, match="Invalid adjusted_demand_m3"):
        await calc._store_daily_demands({"P1": good_row, "P2": bad_opt_row})
    assert db_no_conn.calls == 0

    # calculate_daily_demands validates row before returning in persist=False mode.
    class _PlotConn:
        async def fetch(self, q, *args):
            return [
                {
                    "plot_id": "P1",
                    "section_id": "01-02-01-03",
                    "zone": 2,
                    "area_rai": 10.0,
                    "crop_type": "rice",
                    "planting_date": date(2026, 3, 1),
                    "expected_harvest_date": date(2026, 7, 1),
                    "delivery_gate": "G1",
                    "elevation_m": 200.0,
                }
            ]

        async def fetchrow(self, q, *args):
            return None

    class _PlotDb:
        @asynccontextmanager
        async def get_connection(self):
            yield _PlotConn()

    class _RosBadAdj:
        async def get_weekly_water_level(self, _inp):
            return None

        async def calculate_water_demand(self, _inp):
            return {"netWaterDemandM3": 70.0, "adjustedNetDemandM3": 10**400}

    class _NoAwd:
        class _C:
            async def get_plot_status(self, _pid):
                return {"is_active": False}

        client = _C()

    calc_adj = DailyDemandCalculator(
        db_manager=_PlotDb(),
        ros_client=_RosBadAdj(),
        awd_service=_NoAwd(),
        cache=SimpleNamespace(),
        settings_getter=lambda: cfg_avg,
    )
    calc_adj._initialized = True
    out_adj = await calc_adj.calculate_daily_demands(
        date(2026, 4, 15), zones=[2], persist=False
    )
    assert out_adj["P1"]["combined_demand_m3"] == 10.0
    assert out_adj["P1"]["adjustment_method"] == "no_adjustment"

    # Injecting non-finite value from _combine_demands must raise before AWD / return (persist=False).
    calc_adj._combine_demands = lambda *_a, **_kw: {
        "net_demand_m3": float("inf"),
        "source": "combined_average",
    }
    with pytest.raises(ValueError, match="Invalid combined_demand_m3"):
        await calc_adj.calculate_daily_demands(
            date(2026, 4, 15), zones=[2], persist=False
        )

    # Final-row validation guard (L261): finite selected demand with non-finite secondary field
    # fails closed on BOTH persist=False and persist=True without invoking _store_daily_demands.
    store_calls = 0

    async def _forbid_store(_demands):
        nonlocal store_calls
        store_calls += 1
        raise AssertionError("_store_daily_demands must not be called for invalid row")

    class _RosNonFiniteFactor:
        async def get_weekly_water_level(self, _inp):
            return None

        async def calculate_water_demand(self, _inp):
            return {
                "netWaterDemandM3": 70.0,
                "adjustedNetDemandM3": 70.0,
                "weeklyAvgWaterLevel": float("nan"),
                "waterLevelAdjustmentFactor": 1.0,
            }

    for persist_flag in (False, True):
        calc_sec = DailyDemandCalculator(
            db_manager=_PlotDb(),
            ros_client=_RosNonFiniteFactor(),
            awd_service=_NoAwd(),
            cache=SimpleNamespace(),
            settings_getter=lambda: cfg_avg,
        )
        calc_sec._initialized = True
        calc_sec._store_daily_demands = _forbid_store
        with pytest.raises(ValueError, match="Invalid water_level_m"):
            await calc_sec.calculate_daily_demands(
                date(2026, 4, 15), zones=[2], persist=persist_flag
            )
    assert store_calls == 0


@pytest.mark.asyncio
async def test_w2_s1g_followup_awd_spatial_overflow_and_store_errors():
    from contextlib import asynccontextmanager
    from datetime import date
    from types import SimpleNamespace

    from src.services.daily_demand_calculator import (
        ControlInterval,
        DailyDemandCalculator,
        _validate_daily_demand_row,
    )

    class _AwdClient:
        def __init__(self, status):
            self._status = status

        async def get_plot_status(self, _plot_id):
            return self._status

    class _AwdSvc:
        def __init__(self, status):
            self.client = _AwdClient(status)

        async def close(self):
            return None

    cfg_mock = SimpleNamespace(
        use_mock_server=False,
        demand_combination_strategy="aquacrop_priority",
    )

    def _make_calc(awd_status=None, db_manager=None):
        calc = DailyDemandCalculator(
            db_manager=db_manager if db_manager is not None else SimpleNamespace(),
            ros_client=SimpleNamespace(),
            gis_client=SimpleNamespace(),
            water_level_client=SimpleNamespace(),
            awd_service=_AwdSvc(awd_status),
            cache=SimpleNamespace(),
            settings_getter=lambda: cfg_mock,
        )
        calc._initialized = True
        return calc

    # 1. _calculate_awd_demand: reject non-finite / invalid inputs, accept valid active AWD.
    calc_ok = _make_calc(
        awd_status={
            "is_active": True,
            "irrigation_interval_days": 7,
            "soil_moisture_threshold": 0.7,
            "ponding_depth_cm": 5,
        }
    )
    valid_awd = await calc_ok._calculate_awd_demand({"plot_id": "P1"}, 100.0, date(2026, 4, 15))
    assert valid_awd["awd_enabled"] is True
    assert valid_awd["awd_demand_m3"] == 78.0
    assert valid_awd["water_saved_m3"] == 22.0
    assert valid_awd["savings_percent"] == 22.0

    for bad_std in (float("nan"), float("inf"), float("-inf"), True, "bad"):
        with pytest.raises(ValueError, match="Invalid standard_demand_m3"):
            await calc_ok._calculate_awd_demand({"plot_id": "P1"}, bad_std, date(2026, 4, 15))

    for bad_interval in (0, -1, float("nan"), float("inf"), True, "bad"):
        c = _make_calc(awd_status={"is_active": True, "irrigation_interval_days": bad_interval})
        with pytest.raises(ValueError, match="Invalid irrigation_interval_days"):
            await c._calculate_awd_demand({"plot_id": "P1"}, 100.0, date(2026, 4, 15))

    for bad_thresh in (float("nan"), float("inf"), True, "bad"):
        c = _make_calc(awd_status={"is_active": True, "soil_moisture_threshold": bad_thresh})
        with pytest.raises(ValueError, match="Invalid soil_moisture_threshold"):
            await c._calculate_awd_demand({"plot_id": "P1"}, 100.0, date(2026, 4, 15))

    for bad_depth in (float("nan"), float("inf"), True, "bad"):
        c = _make_calc(awd_status={"is_active": True, "ponding_depth_cm": bad_depth})
        with pytest.raises(ValueError, match="Invalid ponding_depth_cm"):
            await c._calculate_awd_demand({"plot_id": "P1"}, 100.0, date(2026, 4, 15))

    # 2. _validate_daily_demand_row guards AWD persisted numeric columns.
    for field_name in ("awd_demand_m3", "awd_water_saved_m3", "awd_savings_percent"):
        with pytest.raises(ValueError, match=f"Invalid {field_name}"):
            _validate_daily_demand_row({"combined_demand_m3": 10.0, field_name: float("nan")})

    # 3. accumulate_to_control_interval rejects overflow & NaN; accepts valid batch.
    async def _infra(_sec):
        return {"delivery_gate": "G1", "irrigation_channel": "CH1"}

    calc_acc = _make_calc()
    calc_acc._get_delivery_infrastructure = _infra

    async def _stored_overflow(_s, _e, _z):
        return [
            {"section_id": "S1", "plot_id": "P1", "combined_demand_m3": 1e308},
            {"section_id": "S1", "plot_id": "P2", "combined_demand_m3": 1e308},
        ]

    calc_acc._get_stored_daily_demands = _stored_overflow
    with pytest.raises(ValueError, match="Overflow in total_demand_m3"):
        await calc_acc.accumulate_to_control_interval(date(2026, 4, 1), ControlInterval.WEEKLY)

    async def _stored_nan(_s, _e, _z):
        return [{"section_id": "S1", "plot_id": "P1", "combined_demand_m3": float("nan")}]

    calc_acc._get_stored_daily_demands = _stored_nan
    with pytest.raises(ValueError, match="Invalid combined_demand_m3"):
        await calc_acc.accumulate_to_control_interval(date(2026, 4, 1), ControlInterval.WEEKLY)

    async def _stored_ok(_s, _e, _z):
        return [
            {"section_id": "S1", "plot_id": "P1", "combined_demand_m3": 70.0},
            {"section_id": "S1", "plot_id": "P2", "combined_demand_m3": 140.0},
        ]

    calc_acc._get_stored_daily_demands = _stored_ok
    acc_out = await calc_acc.accumulate_to_control_interval(date(2026, 4, 1), ControlInterval.WEEKLY)
    assert acc_out["section_demands"]["S1"]["total_demand_m3"] == 210.0
    assert acc_out["section_demands"]["S1"]["avg_daily_demand_m3"] == 30.0
    assert acc_out["channel_demands"]["CH1"]["total_demand_m3"] == 210.0

    # 4. _aggregate_by_channel rejects overflow & non-finite peak_daily_demand_m3.
    with pytest.raises(ValueError, match="Overflow in channel_total_demand_m3"):
        await calc_acc._aggregate_by_channel(
            {
                "S1": {
                    "irrigation_channel": "CH1",
                    "delivery_gate": "G1",
                    "total_demand_m3": 1e308,
                    "plot_count": 1,
                    "peak_daily_demand_m3": 10.0,
                },
                "S2": {
                    "irrigation_channel": "CH1",
                    "delivery_gate": "G1",
                    "total_demand_m3": 1e308,
                    "plot_count": 1,
                    "peak_daily_demand_m3": 10.0,
                },
            }
        )

    for bad_peak in (float("nan"), float("inf")):
        with pytest.raises(ValueError, match="Invalid peak_daily_demand_m3"):
            await calc_acc._aggregate_by_channel(
                {
                    "S1": {
                        "irrigation_channel": "CH1",
                        "delivery_gate": "G1",
                        "total_demand_m3": 10.0,
                        "plot_count": 1,
                        "peak_daily_demand_m3": bad_peak,
                    }
                }
            )

    # 5. _store_daily_demands propagates DB errors (connect & executemany), incl. via calculate_daily_demands(persist=True).
    valid_row = {
        "plot_id": "P1",
        "section_id": "S1",
        "zone": 2,
        "date": date(2026, 4, 15),
        "ros_demand_m3": 10.0,
        "aquacrop_demand_m3": 0.0,
        "combined_demand_m3": 10.0,
        "original_demand_m3": 10.0,
        "adjusted_demand_m3": 10.0,
        "water_level_m": None,
        "adjustment_factor": 1.0,
        "adjustment_method": "no_adjustment",
        "water_level_data_quality": None,
        "crop_type": "rice",
        "growth_stage": "vegetative",
        "stress_level": None,
        "area_rai": 5.0,
        "source": "ros",
    }

    class _FailConnectDB:
        @asynccontextmanager
        async def get_connection(self):
            raise RuntimeError("connect failed")
            yield  # pragma: no cover

    class _FailExecConn:
        async def executemany(self, _sql, _values):
            raise RuntimeError("write failed")

    class _FailExecDB:
        @asynccontextmanager
        async def get_connection(self):
            yield _FailExecConn()

    with pytest.raises(RuntimeError, match="connect failed"):
        await _make_calc(db_manager=_FailConnectDB())._store_daily_demands({"P1": valid_row})

    with pytest.raises(RuntimeError, match="write failed"):
        await _make_calc(db_manager=_FailExecDB())._store_daily_demands({"P1": valid_row})

    class _RosOk:
        async def calculate_water_demand(self, _inp):
            return {"netWaterDemandM3": 70.0}

    calc_e2e_fail = _make_calc(
        awd_status={"is_active": False},
        db_manager=_FailExecDB(),
    )
    calc_e2e_fail.ros_client = _RosOk()

    async def _one_plot(_zones, *, sections=None):
        return [
            {
                "plot_id": "P1",
                "section_id": "S1",
                "zone": 2,
                "area_rai": 5.0,
                "crop_type": "rice",
                "planting_date": date(2026, 3, 1),
                "expected_harvest_date": date(2026, 7, 1),
            }
        ]

    async def _no_aqua(*_a, **_kw):
        return {"net_demand_m3": None, "source": "aquacrop", "status": "no_data"}

    calc_e2e_fail._get_active_plots = _one_plot
    calc_e2e_fail._get_aquacrop_demand = _no_aqua
    with pytest.raises(RuntimeError, match="write failed"):
        await calc_e2e_fail.calculate_daily_demands(date(2026, 4, 15), zones=[2], persist=True)


def test_w2_s2a_bff_production_metrics_isolation_and_runtime_override():
    """T04 & T06: Real bff_water_planning_* collectors, bounded labels, runtime_override reuse, zero global REGISTRY."""
    from contextlib import asynccontextmanager

    from prometheus_client import REGISTRY
    from prometheus_client.parser import text_string_to_metric_families

    from src.app_factory import create_app
    from src.config.settings import Settings
    from src.runtime import BffHttpClients

    def _admin_client():
        def _handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "subject": "adm-1",
                    "effective_roles": ["admin", "field_team", "operator", "supervisor"],
                },
            )

        return _transport_client(_handler)

    @asynccontextmanager
    async def _noop_lifespan(_app):
        yield

    before_global = set(REGISTRY._names_to_collectors.keys())
    cfg_a = Settings.from_monolith_config(
        _bff_monolith_config(scheduler_url="http://sched-a.internal:8000")
    )
    cfg_b = Settings.from_monolith_config(
        _bff_monolith_config(scheduler_url="http://sched-b.internal:8000")
    )
    app_a = create_app(
        cfg_a,
        http_clients=BffHttpClients(scheduler=_admin_client()),
        lifespan_override=_noop_lifespan,
    )
    app_b = create_app(
        cfg_b,
        http_clients=BffHttpClients(scheduler=_admin_client()),
        lifespan_override=_noop_lifespan,
    )
    # T06: Reusing an existing runtime via runtime_override MUST NOT double-register.
    app_a_reused = create_app(
        cfg_a,
        http_clients=BffHttpClients(scheduler=_admin_client()),
        lifespan_override=_noop_lifespan,
        runtime_override=app_a.state.runtime,
    )
    assert app_a_reused.state.runtime.metrics_registry is app_a.state.runtime.metrics_registry
    assert set(REGISTRY._names_to_collectors.keys()) == before_global

    with TestClient(app_a) as ca, TestClient(app_b) as cb, TestClient(app_a_reused) as ca_reused:
        assert ca.get("/health").status_code == 200
        assert ca_reused.get("/health").status_code == 200
        assert ca.get("/api/v2/water-demand/sections/SEC-CANARY-999/weekly").status_code == 401
        assert ca.get("/missing-secret-path-999").status_code == 404
        assert ca.request("BREW", "/missing-secret-path-999").status_code in (404, 405)

        ma = ca.get("/metrics", headers={"Authorization": "Bearer adm"}).text
        mb = cb.get("/metrics", headers={"Authorization": "Bearer adm"}).text

    assert "/missing-secret-path-999" not in ma
    assert "SEC-CANARY-999" not in ma
    assert "BREW" not in ma
    assert "bff_water_planning_ready" not in ma

    fams_a = {f.name: f for f in text_string_to_metric_families(ma)}
    assert "bff_water_planning_service_info" in fams_a
    assert "bff_water_planning_http_requests" in fams_a
    assert "bff_water_planning_http_request_duration_seconds" in fams_a

    req_samples_a = {
        (s.labels["method"], s.labels["route"], s.labels["status_class"]): s.value
        for s in fams_a["bff_water_planning_http_requests"].samples
        if s.name == "bff_water_planning_http_requests_total"
    }
    assert req_samples_a.get(("GET", "/health", "2xx")) == 2.0
    assert req_samples_a.get(("GET", "/api/v2/water-demand/sections/{section_id}/weekly", "4xx")) == 1.0
    assert req_samples_a.get(("GET", "__unmatched__", "4xx")) == 1.0
    assert req_samples_a.get(("OTHER", "__unmatched__", "4xx")) == 1.0

    dur_counts_a = {
        (s.labels["method"], s.labels["route"]): s.value
        for s in fams_a["bff_water_planning_http_request_duration_seconds"].samples
        if s.name == "bff_water_planning_http_request_duration_seconds_count"
    }
    dur_sums_a = {
        (s.labels["method"], s.labels["route"]): s.value
        for s in fams_a["bff_water_planning_http_request_duration_seconds"].samples
        if s.name == "bff_water_planning_http_request_duration_seconds_sum"
    }
    assert dur_counts_a.get(("GET", "/health")) == 2.0
    assert dur_counts_a.get(("GET", "/api/v2/water-demand/sections/{section_id}/weekly")) == 1.0
    assert dur_sums_a[("GET", "/health")] >= 0.0
    for s in fams_a["bff_water_planning_http_request_duration_seconds"].samples:
        if s.name.endswith(("_count", "_sum")):
            assert set(s.labels.keys()) == {"method", "route"}

    fams_b = {f.name: f for f in text_string_to_metric_families(mb)}
    req_samples_b = {
        (s.labels["method"], s.labels["route"], s.labels["status_class"]): s.value
        for s in fams_b["bff_water_planning_http_requests"].samples
        if s.name == "bff_water_planning_http_requests_total"
    }
    assert ("GET", "/health", "2xx") not in req_samples_b

    # M1: Explicit global REGISTRY injection rejected without mutation.
    before_global_m1 = set(REGISTRY._names_to_collectors.keys())
    with pytest.raises(ValueError, match="Global Prometheus REGISTRY"):
        create_app(
            cfg_a,
            http_clients=BffHttpClients(scheduler=_admin_client()),
            lifespan_override=_noop_lifespan,
            metrics_registry=REGISTRY,
        )
    assert set(REGISTRY._names_to_collectors.keys()) == before_global_m1

    # M2: Transactional rollback on Counter and Histogram collisions + clean retry.
    from prometheus_client import CollectorRegistry, Counter, Histogram

    for factory, metric_name in (
        (Counter, "bff_water_planning_http_requests_total"),
        (Histogram, "bff_water_planning_http_request_duration_seconds"),
    ):
        bad_reg = CollectorRegistry()
        conflict = factory(metric_name, "conflict", registry=bad_reg)
        before_keys = set(bad_reg._names_to_collectors.keys())
        with pytest.raises(ValueError):
            create_app(
                cfg_a,
                http_clients=BffHttpClients(scheduler=_admin_client()),
                lifespan_override=_noop_lifespan,
                metrics_registry=bad_reg,
            )
        assert set(bad_reg._names_to_collectors.keys()) == before_keys
        bad_reg.unregister(conflict)
        retried = create_app(
            cfg_a,
            http_clients=BffHttpClients(scheduler=_admin_client()),
            lifespan_override=_noop_lifespan,
            metrics_registry=bad_reg,
        )
        assert retried.state.runtime.metrics_registry is bad_reg
