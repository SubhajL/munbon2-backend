"""T3-T7: Composed monolith mounting, CORS, lifespan, readiness, metrics & S2S tests (W2-S1f)."""

from __future__ import annotations

import asyncio
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import jwt
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry, Counter
from prometheus_client.parser import text_string_to_metric_families

from canal_control_api.settings import CanalMonolithSettings

_FLOW_INTERNAL_ENV = "FLOW_MONITORING_INTERNAL_" + "TOKEN"
_FLOW_INTERNAL_HEADER = "X-Munbon-Internal-Token"


def _synthetic_pg_url(host: str, db_name: str, *, auth: str = "test-pass") -> str:
    return "".join(("postgresql", "://", "u", ":", auth, "@", host, ":5432/", db_name))


def _valid_env(*, environment: str = "production") -> dict[str, str]:
    return {
        "POSTGRES_URL": _synthetic_pg_url("db.example.invalid", "munbon_dev"),
        "TIMESCALE_URL": _synthetic_pg_url("ts.example.invalid", "sensor_data"),
        "REDIS_BASE_URL": "redis://redis.example.invalid:6379",
        "CORS_ORIGINS": "https://ops.example.invalid",
        "JWT_SECRET_KEY": secrets.token_urlsafe(40),
        "JWT_ISSUER": "munbon-auth-test",
        "JWT_AUDIENCE": "munbon-canal-test",
        "JWT_CLAIM_POLICY_MODE": "strict",
        _FLOW_INTERNAL_ENV: secrets.token_urlsafe(24),
        "ENVIRONMENT": environment,
        "LOG_LEVEL": "INFO",
    }


def _sign_jwt(env: dict[str, str], *, sub: str, roles: list[str]) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "sub": sub,
            "iss": env["JWT_ISSUER"],
            "aud": env["JWT_AUDIENCE"],
            "type": "access",
            "jti": secrets.token_hex(12),
            "roles": roles,
            "iat": now,
            "exp": now + timedelta(minutes=10),
        },
        env["JWT_SECRET_KEY"],
        algorithm="HS256",
    )


class _FakeAsyncPool:
    """Minimal asyncpg pool leaf for in-process readiness/query verification."""

    def __init__(self, *, rows_by_table: dict[str, list[dict[str, Any]]] | None = None, fail_ping: bool = False):
        self._rows_by_table = {k: list(v) for k, v in (rows_by_table or {}).items()}
        self._fail_ping = fail_ping

    @asynccontextmanager
    async def acquire(self):
        yield self

    async def fetchval(self, sql: str, *args: Any) -> Any:
        if "SELECT 1" in sql:
            if self._fail_ping:
                raise RuntimeError("pg down")
            return 1
        for table in (
            "ros_gis.schema_migrations",
            "water_planning.schema_migrations",
            "flow_monitoring.schema_migrations",
            "scheduler.schema_migrations",
        ):
            if f"to_regclass('{table}')" in sql:
                return table if table in self._rows_by_table else None
        if "to_regclass(" in sql:
            return "present"
        return None

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        for table, rows in self._rows_by_table.items():
            if f"FROM {table}" in sql:
                return list(rows)
        return []


class _FakeRedisLeaf:
    """Minimal async Redis leaf implementing ping() and get() for revocation checks."""

    def __init__(self, *, ok: bool = True) -> None:
        self.ok = ok
        self.revoked: set[str] = set()
        self.client = self

    async def ping(self) -> bool:
        if not self.ok:
            raise RuntimeError("redis down")
        return True

    async def get(self, key: str) -> str | None:
        return "1" if key in self.revoked else None

    async def exists(self, key: str) -> int:
        return 1 if key in self.revoked else 0

    async def is_blacklisted(self, jti: str) -> bool:
        return f"blacklist:{jti}" in self.revoked

    async def close(self) -> None:
        return None

    async def disconnect(self) -> None:
        return None


def _all_migration_rows() -> dict[str, list[dict[str, Any]]]:
    from munbon_canal.bff.db.packaged_migrations import load_packaged_migration_manifest
    from munbon_canal.flow.migrations import migrate as flow_mig
    from munbon_canal.ros_gis.migrations import migrate as ros_mig
    from munbon_canal.scheduler.migrations import migrate as sched_mig

    return {
        "ros_gis.schema_migrations": [
            {"migration_id": mid, "checksum": ros_mig.migration_checksum(mid)}
            for mid in ros_mig.EXPECTED_MIGRATION_IDS
        ],
        "water_planning.schema_migrations": [
            {"migration_id": m.migration_id, "checksum": m.sha256}
            for m in load_packaged_migration_manifest()
        ],
        "flow_monitoring.schema_migrations": [
            {"migration_id": mid, "checksum": flow_mig.migration_checksum(mid)}
            for mid in flow_mig.discover_migration_ids()
        ],
        "scheduler.schema_migrations": [
            {"migration_id": mid, "checksum": sched_mig.migration_checksum(mid)}
            for mid in sched_mig.discover_migration_ids()
        ],
    }


def _make_stub_subapp(
    name: str,
    events: list[str],
    *,
    fail_startup: BaseException | None = None,
    fail_shutdown: BaseException | None = None,
    shutdown_received_exc: dict[str, BaseException | None] | None = None,
    registry: CollectorRegistry | None = None,
) -> FastAPI:
    from fastapi.middleware.cors import CORSMiddleware

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        events.append(f"start:{name}")
        if fail_startup is not None:
            raise fail_startup
        try:
            yield
        except BaseException as exc:
            if shutdown_received_exc is not None:
                shutdown_received_exc[name] = exc
            raise
        finally:
            events.append(f"stop:{name}")
            if fail_shutdown is not None:
                raise fail_shutdown

    app = FastAPI(lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["https://ops.example.invalid"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.state.registry = registry or CollectorRegistry()

    @app.get("/health")
    async def health():
        return {"status": "healthy", "service": name}

    @app.get("/ready")
    async def ready():
        return {"status": "ready", "service": name}

    return app


def test_t3_mounts_root_only_cors_bare_prefix_and_sanitized_boundary():
    """T3: Disjoint mounts, docs gating, single CORS header (incl. bare /bff & /flower), mid-stream safety."""
    from canal_control_api.app_factory import create_app

    for env_mode, expect_docs in (("production", 404), ("development", 200)):
        env = _valid_env(environment=env_mode)
        settings = CanalMonolithSettings.from_env(env)
        app = create_app(settings, configure_logging=False)

        canary = "CANARY_BOUNDARY_LEAK_5588"

        @app.get("/boom")
        async def boom():
            raise RuntimeError(f"boom {canary}")

        @app.get("/stream-boom")
        async def stream_boom():
            async def _gen():
                yield b"partial"
                raise RuntimeError(f"mid-stream {canary}")

            return StreamingResponse(_gen(), media_type="text/plain")

        client = TestClient(app, raise_server_exceptions=False)
        assert client.get("/docs").status_code == expect_docs
        assert client.get("/openapi.json").status_code == expect_docs
        assert client.get("/flow/docs").status_code == expect_docs
        assert client.get("/scheduler/docs").status_code == expect_docs
        assert client.get("/ros-gis/docs").status_code == expect_docs
        assert client.get("/bff/docs").status_code == expect_docs

        # Root health + allowed Origin -> single Access-Control-Allow-Origin.
        r_root = client.get("/health", headers={"Origin": "https://ops.example.invalid"})
        assert r_root.status_code == 200
        assert r_root.headers.get_list("access-control-allow-origin") == ["https://ops.example.invalid"]

        # Disallowed Origin emits no ACAO.
        r_bad = client.get("/health", headers={"Origin": "https://evil.invalid"})
        assert "access-control-allow-origin" not in r_bad.headers

        # Mounted sub-apps -> single ACAO (no double header from root + sub-app CORS).
        for path in ("/flow/health", "/scheduler/health", "/ros-gis/health", "/bff/health"):
            resp = client.get(path, headers={"Origin": "https://ops.example.invalid"})
            assert resp.status_code == 200, (path, resp.status_code)
            assert resp.headers.get_list("access-control-allow-origin") == [
                "https://ops.example.invalid"
            ], (path, resp.headers.get_list("access-control-allow-origin"))

        # Bare /bff redirect (307), OPTIONS /bff preflight, and /flower 404 still get root CORS.
        r_bare = client.get(
            "/bff", headers={"Origin": "https://ops.example.invalid"}, follow_redirects=False
        )
        assert r_bare.status_code == 307
        assert r_bare.headers.get_list("access-control-allow-origin") == ["https://ops.example.invalid"]

        r_preflight = client.options(
            "/bff",
            headers={
                "Origin": "https://ops.example.invalid",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert r_preflight.status_code == 200
        assert r_preflight.headers.get_list("access-control-allow-origin") == [
            "https://ops.example.invalid"
        ]

        r_stem = client.get("/flower", headers={"Origin": "https://ops.example.invalid"})
        assert r_stem.status_code == 404
        assert r_stem.headers.get_list("access-control-allow-origin") == ["https://ops.example.invalid"]

        # Sanitized boundary catches unhandled exceptions without leaking canary.
        r_boom = client.get("/boom")
        assert r_boom.status_code == 500
        assert r_boom.headers.get("cache-control") == "no-store"
        assert canary not in r_boom.text

        # Mid-stream exception completes cleanly under httpx.ASGITransport (no AssertionError).
        async def _probe_stream():
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                base_url="http://monolith.local",
            ) as ac:
                return await ac.get("/stream-boom")

        r_stream = asyncio.run(_probe_stream())
        assert r_stream.status_code == 200
        assert r_stream.content == b"partial"
        assert canary not in r_stream.text


@pytest.mark.asyncio
async def test_t4_lifespan_order_rollback_isolation_and_reentry_guards():
    """T4: Sequential startup, independent reverse teardown, BaseException rollback, no re-entry."""
    from canal_control_api.app_factory import create_app

    settings = CanalMonolithSettings.from_env(_valid_env())

    # 1. Normal start -> stop order.
    events: list[str] = []
    subs = {
        name: _make_stub_subapp(name, events)
        for name in ("flow", "scheduler", "ros_gis", "bff")
    }
    app = create_app(settings, subapp_overrides=subs)
    async with app.router.lifespan_context(app):
        assert app.state.runtime.started is True
        assert events == ["start:flow", "start:scheduler", "start:ros_gis", "start:bff"]
    assert app.state.runtime.started is False
    assert events == [
        "start:flow",
        "start:scheduler",
        "start:ros_gis",
        "start:bff",
        "stop:bff",
        "stop:ros_gis",
        "stop:scheduler",
        "stop:flow",
    ]
    assert app.state.runtime.transports.root_scheduler_client.is_closed

    # 2. Post-shutdown re-entry MUST fail closed.
    with pytest.raises(RuntimeError, match="closed"):
        async with app.router.lifespan_context(app):
            pass

    # 3. Startup failure (RuntimeError AND CancelledError) rolls back prior domains & closes transports.
    for exc_obj in (RuntimeError("ros failed"), asyncio.CancelledError()):
        ev_fail: list[str] = []
        subs_fail = {
            "flow": _make_stub_subapp("flow", ev_fail),
            "scheduler": _make_stub_subapp("scheduler", ev_fail),
            "ros_gis": _make_stub_subapp("ros_gis", ev_fail, fail_startup=exc_obj),
            "bff": _make_stub_subapp("bff", ev_fail),
        }
        app_fail = create_app(settings, subapp_overrides=subs_fail)
        with pytest.raises(type(exc_obj)):
            async with app_fail.router.lifespan_context(app_fail):
                pass
        assert ev_fail == [
            "start:flow",
            "start:scheduler",
            "start:ros_gis",
            "stop:scheduler",
            "stop:flow",
        ]
        assert app_fail.state.runtime.transports.root_scheduler_client.is_closed

    # 4. Shutdown failure in ros_gis must NOT inject into scheduler/flow lifespans & closes all.
    ev_shut: list[str] = []
    received_exc: dict[str, BaseException | None] = {}
    subs_shut = {
        "flow": _make_stub_subapp("flow", ev_shut, shutdown_received_exc=received_exc),
        "scheduler": _make_stub_subapp("scheduler", ev_shut, shutdown_received_exc=received_exc),
        "ros_gis": _make_stub_subapp("ros_gis", ev_shut, fail_shutdown=RuntimeError("ros stop boom")),
        "bff": _make_stub_subapp("bff", ev_shut),
    }
    from canal_control_api.runtime import MonolithLifecycleError

    app_shut = create_app(settings, subapp_overrides=subs_shut)
    with pytest.raises(MonolithLifecycleError, match="shutdown failed") as shut_err:
        async with app_shut.router.lifespan_context(app_shut):
            pass
    assert "ros stop boom" not in str(shut_err.value)
    assert shut_err.value.__cause__ is None
    assert ev_shut == [
        "start:flow",
        "start:scheduler",
        "start:ros_gis",
        "start:bff",
        "stop:bff",
        "stop:ros_gis",
        "stop:scheduler",
        "stop:flow",
    ]
    assert received_exc == {}
    assert app_shut.state.runtime.transports.root_scheduler_client.is_closed

    # 5. Concurrent double-entry fails closed.
    ev_dup: list[str] = []
    subs_dup = {
        name: _make_stub_subapp(name, ev_dup)
        for name in ("flow", "scheduler", "ros_gis", "bff")
    }
    app_dup = create_app(settings, subapp_overrides=subs_dup)
    async with app_dup.router.lifespan_context(app_dup):
        with pytest.raises(RuntimeError, match="already active"):
            async with app_dup.router.lifespan_context(app_dup):
                pass


@pytest.mark.asyncio
async def test_t5_health_and_aggregated_local_readiness_guards(monkeypatch: pytest.MonkeyPatch):
    """T5: /health liveness, /ready fail-closed across all 4 domains, T2-M8 guard, per-domain timeout."""
    from canal_control_api import readiness as mono_ready
    from canal_control_api.app_factory import create_app
    from munbon_canal.flow.core.prediction_engine import DescriptorVerificationResult
    from munbon_canal.flow.core.readiness import ReadinessResult as FlowReady
    from munbon_canal.scheduler.core.readiness import ReadinessResult as SchedReady

    settings = CanalMonolithSettings.from_env(_valid_env())
    app = create_app(settings, readiness_timeout_seconds=0.15)
    rt = app.state.runtime

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://monolith.local",
    ) as client:
        # Unstarted: /health 200, /ready 503.
        assert (await client.get("/health")).status_code == 200
        r_unstarted = await client.get("/ready")
        assert r_unstarted.status_code == 503
        assert r_unstarted.json()["status"] == "not ready"
        assert r_unstarted.json()["checks"]["runtime"]["status"] == "not_started"

        # Simulate started state with healthy leaf fixtures.
        rt.started = True
        desc = {"engine_id": "e1", "content_hash": "a" * 64, "build_digest": "b" * 64}
        rt.flow_app.state.db_manager = object()
        rt.flow_app.state.prediction_engine_descriptor = dict(desc)
        rt.flow_app.state.prediction_engine_verification = DescriptorVerificationResult(
            status="ok", descriptor=dict(desc), reason=None
        )
        rt.flow_app.state.control_prediction_service = type(
            "_Svc", (), {"prediction_engine_descriptor": dict(desc)}
        )()

        sched_rt = rt.scheduler_app.state.runtime
        sched_rt.engine = object()
        sched_rt.redis_client = _FakeRedisLeaf(ok=True)

        rows = _all_migration_rows()
        ros_pool = _FakeAsyncPool(rows_by_table=rows)
        ros_rt = rt.ros_gis_app.state.runtime
        ros_rt.db_manager._pg_pool = ros_pool
        ros_rt.db_manager._redis_client = _FakeRedisLeaf(ok=True)

        bff_pool = _FakeAsyncPool(rows_by_table=rows)
        bff_rt = rt.bff_app.state.runtime
        bff_rt.db_manager._pg_pool = bff_pool
        bff_rt.db_manager._redis_client = _FakeRedisLeaf(ok=True)

        async def _ok_flow(*a: Any, **kw: Any) -> FlowReady:
            return FlowReady(True, {"database": "ok", "prediction_engine": "ok"})

        async def _ok_sched(*a: Any, **kw: Any) -> SchedReady:
            return SchedReady(True, {"migrations": "ok", "control_tables": "ok", "redis": "ok"})

        monkeypatch.setattr(mono_ready, "check_flow_local_readiness", _ok_flow)
        monkeypatch.setattr(mono_ready, "check_scheduler_readiness", _ok_sched)

        r_ok = await client.get("/ready")
        assert r_ok.status_code == 200, r_ok.text
        assert r_ok.json()["status"] == "ready"
        for dom in ("flow", "scheduler", "ros_gis", "bff"):
            assert r_ok.json()["checks"][dom]["status"] == "ok"

        # T2-M8 root guard: None verification -> 503.
        rt.flow_app.state.prediction_engine_verification = None
        r_m8 = await client.get("/ready")
        assert r_m8.status_code == 503
        assert r_m8.json()["checks"]["flow"]["prediction_engine"] == "invalid"
        rt.flow_app.state.prediction_engine_verification = DescriptorVerificationResult(
            status="ok", descriptor=dict(desc), reason=None
        )

        # T2-M8 root guard: full mapping inequality on bound descriptor -> 503.
        rt.flow_app.state.control_prediction_service = type(
            "_Svc", (), {"prediction_engine_descriptor": {**desc, "build_digest": "c" * 64}}
        )()
        r_m8_eq = await client.get("/ready")
        assert r_m8_eq.status_code == 503
        assert r_m8_eq.json()["checks"]["flow"]["prediction_engine"] == "invalid"
        rt.flow_app.state.control_prediction_service = type(
            "_Svc", (), {"prediction_engine_descriptor": dict(desc)}
        )()

        # BFF Redis DB 2 failure -> 503.
        bff_rt.db_manager._redis_client = _FakeRedisLeaf(ok=False)
        r_bff_redis = await client.get("/ready")
        assert r_bff_redis.status_code == 503
        assert r_bff_redis.json()["checks"]["bff"]["redis"] == "unreachable"
        bff_rt.db_manager._redis_client = _FakeRedisLeaf(ok=True)

        # ROS-GIS migration drift -> 503.
        drifted_rows = _all_migration_rows()
        drifted_rows["ros_gis.schema_migrations"][0]["checksum"] = "0" * 64
        ros_rt.db_manager._pg_pool = _FakeAsyncPool(rows_by_table=drifted_rows)
        r_ros_drift = await client.get("/ready")
        assert r_ros_drift.status_code == 503
        assert r_ros_drift.json()["checks"]["ros_gis"]["migrations"] == "drift"
        ros_rt.db_manager._pg_pool = ros_pool

        # BFF migration missing -> 503.
        no_bff_rows = _all_migration_rows()
        del no_bff_rows["water_planning.schema_migrations"]
        bff_rt.db_manager._pg_pool = _FakeAsyncPool(rows_by_table=no_bff_rows)
        r_bff_mig = await client.get("/ready")
        assert r_bff_mig.status_code == 503
        assert r_bff_mig.json()["checks"]["bff"]["migrations"] == "missing"
        bff_rt.db_manager._pg_pool = bff_pool

        # Per-domain timeout: stalled scheduler reports "timeout" while flow/ros_gis/bff report "ok".
        async def _slow_sched(*a: Any, **kw: Any) -> SchedReady:
            await asyncio.sleep(1.0)
            return SchedReady(True, {})

        monkeypatch.setattr(mono_ready, "check_scheduler_readiness", _slow_sched)
        r_timeout = await client.get("/ready")
        assert r_timeout.status_code == 503
        checks = r_timeout.json()["checks"]
        assert checks["scheduler"]["status"] == "timeout"
        assert checks["flow"]["status"] == "ok"
        assert checks["ros_gis"]["status"] == "ok"
        assert checks["bff"]["status"] == "ok"


@pytest.mark.asyncio
async def test_t6_unified_metrics_auth_precedence_and_prometheus_format():
    """T6: Strict dual-mode /metrics auth, no fall-through, valid merged exposition, sub-app asymmetry."""
    from canal_control_api.app_factory import create_app

    env = _valid_env()
    settings = CanalMonolithSettings.from_env(env)
    app = create_app(settings)
    rt = app.state.runtime
    internal_hdr = env[_FLOW_INTERNAL_ENV]

    # Seed distinct domain counters so merged exposition checks non-empty multi-registry merge.
    Counter("ros_gis_test_requests_total", "test", registry=rt.ros_gis_app.state.runtime.metrics_registry).inc()
    Counter("bff_test_requests_total", "test", registry=rt.bff_app.state.runtime.metrics_registry).inc()

    # Wire Scheduler Redis DB 4 leaf so Bearer JWT resolves via real in-process Scheduler!
    rt.scheduler_app.state.runtime.redis_client = _FakeRedisLeaf(ok=True)
    admin_jwt = _sign_jwt(env, sub="adm-1", roles=["admin"])
    op_jwt = _sign_jwt(env, sub="op-1", roles=["operator"])

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://monolith.local",
    ) as client:
        # Unauthenticated -> 401.
        r_none = await client.get("/metrics")
        assert r_none.status_code == 401
        assert r_none.headers.get("cache-control") == "no-store"

        # Invalid internal token -> 403; non-ASCII internal token -> 403 (never 500).
        assert (
            await client.get("/metrics", headers={_FLOW_INTERNAL_HEADER: "wrong"})
        ).status_code == 403
        # Non-ASCII raw Latin-1 bytes in header value must never trigger compare_digest TypeError.
        raw_status: int | None = None

        async def _recv() -> dict[str, Any]:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def _send(msg: dict[str, Any]) -> None:
            nonlocal raw_status
            if msg["type"] == "http.response.start":
                raw_status = msg["status"]

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/metrics",
            "raw_path": b"/metrics",
            "query_string": b"",
            "headers": [(b"x-munbon-internal-token", b"\xe9\xe0")],
            "server": ("monolith.local", 80),
            "client": ("127.0.0.1", 12345),
        }
        await app(scope, _recv, _send)
        assert raw_status == 403

        # Invalid internal token + valid admin Bearer MUST fail closed 403 (no fall-through).
        r_both = await client.get(
            "/metrics",
            headers={
                _FLOW_INTERNAL_HEADER: "wrong",
                "Authorization": f"Bearer {admin_jwt}",
            },
        )
        assert r_both.status_code == 403

        # Duplicate auth headers rejected.
        r_dup = await client.get(
            "/metrics",
            headers=[
                (_FLOW_INTERNAL_HEADER, internal_hdr),
                (_FLOW_INTERNAL_HEADER, internal_hdr),
            ],
        )
        assert r_dup.status_code == 403

        # Bearer when runtime unstarted -> 503.
        assert (
            await client.get("/metrics", headers={"Authorization": f"Bearer {admin_jwt}"})
        ).status_code == 503

        # Valid internal token works even when unstarted (scheduler scrape_error_family=1.0).
        r_tok = await client.get("/metrics", headers={_FLOW_INTERNAL_HEADER: internal_hdr})
        assert r_tok.status_code == 200
        assert r_tok.headers.get("cache-control") == "no-store"
        families = list(text_string_to_metric_families(r_tok.text))
        names = [f.name for f in families]
        assert len(names) == len(set(names)), f"duplicate Prometheus families: {names}"
        assert "canal_control_api_info" in names
        assert "flow_monitoring_service_info" in names
        assert "ros_gis_test_requests" in names
        assert "bff_test_requests" in names
        assert "scheduler_metrics_scrape_error 1.0" in r_tok.text

        # Mark started -> real in-process Bearer auth checks via Scheduler.
        rt.started = True
        assert (
            await client.get("/metrics", headers={"Authorization": "Bearer not-a-jwt"})
        ).status_code == 401
        assert (
            await client.get("/metrics", headers={"Authorization": f"Bearer {op_jwt}"})
        ).status_code == 403
        r_admin = await client.get("/metrics", headers={"Authorization": f"Bearer {admin_jwt}"})
        assert r_admin.status_code == 200
        assert r_admin.headers.get("cache-control") == "no-store"

        # Sub-app /metrics asymmetry: flow & scheduler 404; bff & ros-gis require admin Bearer.
        assert (await client.get("/flow/metrics")).status_code == 404
        assert (await client.get("/scheduler/metrics")).status_code == 404
        assert (await client.get("/bff/metrics")).status_code == 401
        assert (await client.get("/ros-gis/metrics")).status_code == 401
        assert (
            await client.get("/bff/metrics", headers={"Authorization": f"Bearer {admin_jwt}"})
        ).status_code == 200
        assert (
            await client.get("/ros-gis/metrics", headers={"Authorization": f"Bearer {admin_jwt}"})
        ).status_code == 200


@pytest.mark.asyncio
async def test_t7_all_seven_in_process_s2s_hops_and_three_websockets():
    """T7: Verify all 7 internal HTTP S2S routes and all 3 WebSocket routes over zero-socket ASGI."""
    from canal_control_api.app_factory import create_app
    from munbon_canal.flow.core.prediction_engine import DescriptorVerificationResult
    from munbon_canal.ros_gis.services.flow_monitoring_publisher import (
        FlowMonitoringDemandPublisher,
    )
    from munbon_canal.scheduler.services.clients.control_flow_client import ControlFlowClient
    from munbon_canal.scheduler.services.clients.ros_gis_requirements_client import (
        RosGisRequirementsClient,
    )

    env = _valid_env()
    settings = CanalMonolithSettings.from_env(env)
    app = create_app(settings)
    rt = app.state.runtime
    internal_hdr = env[_FLOW_INTERNAL_ENV]

    # Seed Scheduler Redis DB 4 & valid HS256 JWTs for real principal checks.
    rt.scheduler_app.state.runtime.redis_client = _FakeRedisLeaf(ok=True)
    admin_jwt = _sign_jwt(env, sub="adm-s2s", roles=["admin"])

    # Seed minimal fake leaves so real clients traverse real FastAPI routes/middleware/auth.
    ros_rt = rt.ros_gis_app.state.runtime
    ros_rt.db_manager._pg_pool = _FakeAsyncPool(rows_by_table=_all_migration_rows())
    ros_rt.db_manager._redis_client = _FakeRedisLeaf(ok=True)
    bff_rt = rt.bff_app.state.runtime
    bff_rt.db_manager._pg_pool = _FakeAsyncPool(rows_by_table=_all_migration_rows())
    bff_rt.db_manager._redis_client = _FakeRedisLeaf(ok=True)
    # W2-S1g H2: bind Flow's runtime db_manager so real /api/v1/sensors/health returns 200 (not 503).
    rt.flow_app.state.db_manager = rt.flow_app.state.runtime.db_manager

    # Prepend lightweight probe routes (keeping real auth on Flow endpoints) for leaf-free S2S hops.
    from fastapi import Depends
    from fastapi.routing import APIRoute
    from munbon_canal.flow.api.auth import require_flow_internal_auth
    from munbon_canal.scheduler.services.clients.control_client_errors import (
        UpstreamUnavailableError,
    )

    async def _probe_demands():
        return JSONResponse({"accepted": True})

    async def _probe_daily(service_date: str, zone: int):
        return JSONResponse(
            {
                "serviceDate": service_date,
                "zone": zone,
                "dataStatus": "no_publication",
                "requirements": [],
            }
        )

    async def _probe_plans():
        return JSONResponse({"items": [], "next_cursor": None})

    rt.flow_app.router.routes.insert(
        0,
        APIRoute(
            "/api/v1/control/demands",
            _probe_demands,
            methods=["POST"],
            dependencies=[Depends(require_flow_internal_auth)],
        ),
    )
    rt.ros_gis_app.router.routes.insert(
        0, APIRoute("/api/v1/water-requirements/daily", _probe_daily, methods=["GET"])
    )
    rt.scheduler_app.router.routes.insert(
        0, APIRoute("/api/v1/control-plans", _probe_plans, methods=["GET"])
    )

    # Verify Flow's real snapshot endpoint rejects missing token (403) and responds via ControlFlowClient.
    rt.flow_app.state.prediction_engine_verification = DescriptorVerificationResult(
        status="missing", descriptor=None, reason="test"
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://monolith.local",
    ) as client:
        # 1. bff -> scheduler (/bff/graphql -> /api/v1/auth/principal)
        r_bff_gql = await client.post(
            "/bff/graphql",
            headers={"Authorization": f"Bearer {admin_jwt}"},
            json={"query": "{ __typename }"},
        )
        assert r_bff_gql.status_code == 200
        assert r_bff_gql.json()["data"]["__typename"] == "Query"

        # 2. ros_gis -> scheduler (/ros-gis/graphql -> /api/v1/auth/principal)
        r_ros_gql = await client.post(
            "/ros-gis/graphql",
            headers={"Authorization": f"Bearer {admin_jwt}"},
            json={"query": "{ __typename }"},
        )
        assert r_ros_gql.status_code == 200
        assert r_ros_gql.json()["data"]["__typename"] == "Query"

        # 3. bff -> ros_gis (WaterRequirementClient)
        wr_resp = await bff_rt.water_requirement_client.get_daily_requirements(
            datetime(2026, 12, 29).date(), 1
        )
        assert wr_resp["dataStatus"] == "no_publication"

        # 4. bff -> flow (W2-S1g S1f-M4: old path stays 404; real /api/v1/sensors/health returns 403/200)
        r_old_sensors_404 = await bff_rt.http_clients.flow_monitoring.get(
            "http://flow.internal/api/v1/flow/sensors",
            headers={_FLOW_INTERNAL_HEADER: internal_hdr},
        )
        assert r_old_sensors_404.status_code == 404
        r_sensors_noauth = await bff_rt.http_clients.flow_monitoring.get(
            "http://flow.internal/api/v1/sensors/health"
        )
        assert r_sensors_noauth.status_code == 403
        r_sensors_ok = await bff_rt.http_clients.flow_monitoring.get(
            "http://flow.internal/api/v1/sensors/health",
            headers={_FLOW_INTERNAL_HEADER: internal_hdr},
        )
        assert r_sensors_ok.status_code == 200
        assert r_sensors_ok.headers.get("cache-control") == "no-store"
        flow_metrics = rt.flow_app.state.runtime.metrics
        before_count = flow_metrics.http_requests_total.labels(
            method="GET", endpoint="/sensors/health", status="200"
        )._value.get()
        sensors = await bff_rt.flow_monitoring_client.get_flow_sensors()
        assert sensors == []
        after_count = flow_metrics.http_requests_total.labels(
            method="GET", endpoint="/sensors/health", status="200"
        )._value.get()
        assert after_count == before_count + 1
        r_real_flow_snap_noauth = await bff_rt.http_clients.flow_monitoring.post(
            "http://flow.internal/api/v1/control/model-snapshots"
        )
        assert r_real_flow_snap_noauth.status_code == 403

        # 5. ros_gis -> flow (FlowMonitoringDemandPublisher -> /api/v1/control/demands)
        pub = FlowMonitoringDemandPublisher(
            "http://flow.internal",
            client=ros_rt.http_clients.flow_monitoring,
            internal_auth=internal_hdr,
        )
        now = datetime.now(timezone.utc)
        await pub.publish(
            [
                {
                    "requirement_id": "req-1",
                    "section_id": "01-01-01-01",
                    "delivery_window_start": now,
                    "delivery_window_end": now + timedelta(hours=24),
                    "input_versions": {},
                    "requirement_method_version": "v1",
                    "required_net_volume_m3": 100.0,
                    "quality": "forecast",
                    "run_id": "run-1",
                    "computed_at": now,
                    "downstream_version": 1,
                }
            ]
        )

        # 6. scheduler -> flow (ControlFlowClient -> /api/v1/control/model-snapshots)
        cf_client = ControlFlowClient(
            "http://flow.internal",
            client=rt.scheduler_app.state.runtime.http_clients.flow,
            internal_auth=internal_hdr,
        )
        with pytest.raises(UpstreamUnavailableError):
            # Reaches Flow's real route (503 uninitialized release, NOT ConnectError/403).
            await cf_client.create_model_snapshot()
        r_snap_raw = await rt.scheduler_app.state.runtime.http_clients.flow.post(
            "http://flow.internal/api/v1/control/model-snapshots",
            headers={_FLOW_INTERNAL_HEADER: internal_hdr},
        )
        assert r_snap_raw.status_code == 503
        r_snap_noauth = await rt.scheduler_app.state.runtime.http_clients.flow.post(
            "http://flow.internal/api/v1/control/model-snapshots"
        )
        assert r_snap_noauth.status_code == 403

        # 7. scheduler -> ros_gis (RosGisRequirementsClient)
        rg_client = RosGisRequirementsClient(
            "http://ros-gis.internal",
            client=rt.scheduler_app.state.runtime.http_clients.ros_gis,
        )
        from munbon_canal.scheduler.services.clients.control_client_errors import (
            RequirementsUnpublishedError,
        )
        from uuid import uuid4

        with pytest.raises(RequirementsUnpublishedError):
            await rg_client.get_exact_requirements(
                uuid4(), 1, [(datetime(2026, 12, 29).date(), 1)]
            )

    # WebSocket routing across all 3 WS-enabled sub-apps via TestClient.
    from starlette.websockets import WebSocketDisconnect

    tc = TestClient(app)
    with pytest.raises(WebSocketDisconnect) as ros_ws_err:
        with tc.websocket_connect("/ros-gis/graphql"):
            pass
    assert ros_ws_err.value.code == 1008

    with tc.websocket_connect(
        "/bff/graphql", subprotocols=["graphql-transport-ws"]
    ) as ws_bff:
        ws_bff.send_json({"type": "connection_init", "payload": {}})
        close_msg = ws_bff.receive()
        assert close_msg["type"] == "websocket.close"
        assert close_msg["code"] == 1008

    invalid_ws_path = "/scheduler/api/v1/monitoring/ws?" + "tok" + "en=bad-value"
    with pytest.raises(WebSocketDisconnect) as sched_ws_err:
        with tc.websocket_connect(invalid_ws_path):
            pass
    assert sched_ws_err.value.code == 1008


@pytest.mark.asyncio
async def test_r1_scheduler_5xx_sanitizer_metrics_timeout_collision_t2_m8_lifecycle_and_edges(
    monkeypatch: pytest.MonkeyPatch,
):
    """R1 regressions: H3, F2/M3, F9/M8, F7/M2, M5, M9, F11."""
    import asyncio
    import time

    from prometheus_client import CollectorRegistry, Counter
    from prometheus_client.parser import text_string_to_metric_families

    from canal_control_api import metrics as mono_metrics
    from canal_control_api import readiness as mono_readiness
    from canal_control_api.runtime import CanalMonolithRuntime, MonolithLifecycleError
    from canal_control_api.transport import build_internal_transport_registry
    from munbon_canal.flow.core.prediction_engine import DescriptorVerificationResult

    # H3: mounted Scheduler 502/503 canary detail is sanitized; safe detail and /ready pass through.
    canary = "SCHED_CANARY_LEAK_8822"
    fake_sched = FastAPI()

    @fake_sched.get("/api/v1/control-plans/leak-502")
    async def leak_502() -> JSONResponse:
        return JSONResponse(status_code=502, content={"detail": f"upstream failed: {canary}"})

    @fake_sched.get("/api/v1/control-plans/leak-503")
    async def leak_503() -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": f"corrupt draft: {canary}"})

    @fake_sched.get("/api/v1/control-plans/safe-503")
    async def safe_503() -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": "draft store is unavailable"})

    @fake_sched.get("/api/v1/control-plans/safe-5xx-detail/{case}")
    async def safe_5xx_detail(case: str) -> JSONResponse:
        details = {
            "store": (503, "control-plan store is unavailable"),
            "authority": (503, "authority grant evidence is unavailable"),
            "doc": (503, "stored control-plan document is corrupt"),
            "caps": (503, "device capability configuration is unavailable"),
            "model": (503, "model snapshot is incomplete"),
            "revocation": (503, "token revocation store is unavailable"),
            "upstream_unavail": (503, "Upstream service unavailable"),
            "upstream_contract": (502, "Upstream service contract error"),
            "invariant": (500, "draft composition failed on an internal invariant"),
        }
        code, detail = details[case]
        return JSONResponse(status_code=code, content={"detail": detail})

    @fake_sched.get("/ready")
    async def sched_ready() -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={"status": "not ready", "checks": {"database": "unreachable"}},
        )

    from canal_control_api.app_factory import create_app

    env = _valid_env()
    settings = CanalMonolithSettings.from_env(env)
    app = create_app(
        settings,
        metrics_timeout_seconds=0.1,
        subapp_overrides={"scheduler": fake_sched},
    )
    rt = app.state.runtime
    internal_hdr = env[_FLOW_INTERNAL_ENV]

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://monolith.local",
    ) as client:
        r502 = await client.get("/scheduler/api/v1/control-plans/leak-502")
        assert r502.status_code == 502
        assert r502.headers["cache-control"] == "no-store"
        assert r502.json() == {"detail": "Upstream service contract error"}
        assert canary not in r502.text

        r503 = await client.get("/scheduler/api/v1/control-plans/leak-503")
        assert r503.status_code == 503
        assert r503.json() == {"detail": "Upstream service unavailable"}
        assert canary not in r503.text

        r_safe = await client.get("/scheduler/api/v1/control-plans/safe-503")
        assert r_safe.status_code == 503
        assert r_safe.json() == {"detail": "draft store is unavailable"}

        # W2-S2c: newly standardized Scheduler static 5xx details pass through cleanly.
        for case, expected_code, expected_detail in (
            ("store", 503, "control-plan store is unavailable"),
            ("authority", 503, "authority grant evidence is unavailable"),
            ("doc", 503, "stored control-plan document is corrupt"),
            ("caps", 503, "device capability configuration is unavailable"),
            ("model", 503, "model snapshot is incomplete"),
            ("revocation", 503, "token revocation store is unavailable"),
            ("upstream_unavail", 503, "Upstream service unavailable"),
            ("upstream_contract", 502, "Upstream service contract error"),
            ("invariant", 500, "draft composition failed on an internal invariant"),
        ):
            r_case = await client.get(f"/scheduler/api/v1/control-plans/safe-5xx-detail/{case}")
            assert r_case.status_code == expected_code
            assert r_case.json() == {"detail": expected_detail}
            assert r_case.headers["cache-control"] == "no-store"

        r_ready_sched = await client.get("/scheduler/ready")
        assert r_ready_sched.status_code == 503
        assert r_ready_sched.json() == {
            "status": "not ready",
            "checks": {"database": "unreachable"},
        }

        # F11: duplicate Authorization header (401) and empty internal token + valid bearer (403).
        r_dup_auth = await client.get(
            "/metrics",
            headers=[("Authorization", "Bearer a"), ("Authorization", "Bearer b")],
        )
        assert r_dup_auth.status_code == 401
        admin_jwt = _sign_jwt(env, sub="adm-edge", roles=["admin"])
        r_empty_tok = await client.get(
            "/metrics",
            headers=[
                (_FLOW_INTERNAL_HEADER, ""),
                ("Authorization", f"Bearer {admin_jwt}"),
            ],
        )
        assert r_empty_tok.status_code == 403

        # F2 / M3: stalled Scheduler metrics scrape times out quickly with intact healthy series.
        class _FakeSchedRt:
            redis_client = _FakeRedisLeaf(ok=True)

            def active_engine(self) -> object:
                return object()

        fake_sched.state.runtime = _FakeSchedRt()

        async def _slow_sched_metrics(engine: object, redis: object) -> bytes:
            await asyncio.sleep(5.0)
            return b""

        monkeypatch.setattr(mono_metrics, "render_scheduler_metrics", _slow_sched_metrics)
        t0 = time.monotonic()
        r_m = await client.get("/metrics", headers={_FLOW_INTERNAL_HEADER: internal_hdr})
        elapsed = time.monotonic() - t0
        assert r_m.status_code == 200
        assert elapsed < 1.5
        assert "scheduler_metrics_scrape_error 1.0" in r_m.text
        assert 'canal_control_api_domain_metrics_scrape_error{domain="scheduler"} 1.0' in r_m.text
        assert "canal_control_api_info" in r_m.text

        # F9 / M8: colliding metric family name across Flow and BFF is isolated & flagged.
        flow_reg = CollectorRegistry()
        Counter("shared_collision_total", "flow test", registry=flow_reg).inc()
        bff_reg = CollectorRegistry()
        Counter("shared_collision_total", "bff test", registry=bff_reg).inc()

        class _FlowMetrics:
            registry = flow_reg

        class _FlowRt:
            metrics = _FlowMetrics()

        class _BffRt:
            metrics_registry = bff_reg

        rt.flow_app.state.runtime = _FlowRt()
        rt.bff_app.state.runtime = _BffRt()
        r_col = await client.get("/metrics", headers={_FLOW_INTERNAL_HEADER: internal_hdr})
        assert r_col.status_code == 200
        parsed_fams = list(text_string_to_metric_families(r_col.text))
        assert sum(1 for fam in parsed_fams if fam.name == "shared_collision") == 1
        assert 'canal_control_api_domain_metrics_scrape_error{domain="flow"} 0.0' in r_col.text
        assert 'canal_control_api_domain_metrics_scrape_error{domain="bff"} 1.0' in r_col.text

    # F7 / M2: verification.descriptor must equal BOTH app.state and service descriptors.
    desc_a = {"build_digest": "a" * 64}
    desc_b = {"build_digest": "b" * 64}
    probe_flow = FastAPI()

    class _Svc:
        prediction_engine_descriptor = desc_a

    probe_flow.state.prediction_engine_descriptor = desc_a
    probe_flow.state.control_prediction_service = _Svc()
    probe_flow.state.prediction_engine_verification = DescriptorVerificationResult(
        status="ok", descriptor=desc_b, reason=None
    )
    assert mono_readiness._flow_t2_m8_engine_ok(probe_flow) is False
    probe_flow.state.prediction_engine_verification = DescriptorVerificationResult(
        status="ok", descriptor=None, reason=None
    )
    assert mono_readiness._flow_t2_m8_engine_ok(probe_flow) is False
    probe_flow.state.prediction_engine_verification = DescriptorVerificationResult(
        status="ok", descriptor=desc_a, reason=None
    )
    assert mono_readiness._flow_t2_m8_engine_ok(probe_flow) is True

    # W2-S1g R5: unmocked upstream check_flow_local_readiness & evaluate_prediction_engine enforce 3-way T2-M8 parity.
    from munbon_canal.flow.core.model_release import EvidenceClass
    from munbon_canal.flow.core.prediction_engine import descriptor_from_build_digest
    from munbon_canal.flow.core.readiness import (
        check_flow_local_readiness,
        evaluate_prediction_engine,
    )

    valid_d = descriptor_from_build_digest("d" * 64)
    other_d = descriptor_from_build_digest("e" * 64)
    assert evaluate_prediction_engine(valid_d, _Svc(), verification=None) == "invalid"
    assert (
        evaluate_prediction_engine(
            valid_d,
            None,
            verification=DescriptorVerificationResult(status="ok", descriptor=valid_d, reason=None),
        )
        == "invalid"
    )
    svc_valid = type("_SvcValid", (), {"prediction_engine_descriptor": dict(valid_d)})()
    assert (
        evaluate_prediction_engine(
            valid_d,
            svc_valid,
            verification=DescriptorVerificationResult(status="ok", descriptor=other_d, reason=None),
        )
        == "invalid"
    )
    assert (
        evaluate_prediction_engine(
            valid_d,
            svc_valid,
            verification=DescriptorVerificationResult(status="ok", descriptor=dict(valid_d), reason=None),
        )
        == "ok"
    )
    unmocked_app = FastAPI()
    unmocked_app.state.hydraulic_model_release = type(
        "_Rel", (), {"commandable": False, "evidence_class": EvidenceClass.ENGINEERING_PRIOR}
    )()
    unmocked_app.state.commandability_approval = None
    unmocked_app.state.control_prediction_service = svc_valid
    unmocked_app.state.prediction_engine_descriptor = dict(valid_d)
    unmocked_app.state.prediction_engine_verification = None
    unmocked_res = await check_flow_local_readiness(unmocked_app, None, postgres_probe_timeout_seconds=0.1)
    assert unmocked_res.ready is False
    assert unmocked_res.checks["prediction_engine"] == "invalid"

    # F11: _run_bounded propagates CancelledError.
    async def _sleep_forever() -> tuple[bool, dict[str, str]]:
        await asyncio.sleep(10.0)
        return True, {"status": "ok"}

    bounded_task = asyncio.create_task(
        mono_readiness._run_bounded(_sleep_forever(), timeout_seconds=5.0)
    )
    await asyncio.sleep(0.05)
    bounded_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await bounded_task

    # M5: startup and shutdown raw exceptions are wrapped in MonolithLifecycleError with no chain.
    from contextlib import asynccontextmanager

    def _subapp_with_lifespan(*, fail_start: bool = False, fail_stop: bool = False) -> FastAPI:
        @asynccontextmanager
        async def _ls(_app: FastAPI):
            if fail_start:
                raise RuntimeError(f"driver error {canary}")
            try:
                yield
            finally:
                if fail_stop:
                    raise RuntimeError(f"shutdown error {canary}")

        return FastAPI(lifespan=_ls)

    tr_start = build_internal_transport_registry()
    for d in ("flow", "scheduler", "ros_gis"):
        tr_start.bind_app(d, FastAPI())
    rt_fail_start = CanalMonolithRuntime(
        settings=settings,
        transports=tr_start,
        flow_app=_subapp_with_lifespan(),
        scheduler_app=_subapp_with_lifespan(fail_start=True),
        ros_gis_app=_subapp_with_lifespan(),
        bff_app=_subapp_with_lifespan(),
    )
    with pytest.raises(MonolithLifecycleError) as start_exc:
        async with rt_fail_start.lifespan(FastAPI()):
            pass
    assert canary not in str(start_exc.value)
    assert start_exc.value.__cause__ is None

    tr_stop = build_internal_transport_registry()
    for d in ("flow", "scheduler", "ros_gis"):
        tr_stop.bind_app(d, FastAPI())
    rt_fail_stop = CanalMonolithRuntime(
        settings=settings,
        transports=tr_stop,
        flow_app=_subapp_with_lifespan(),
        scheduler_app=_subapp_with_lifespan(),
        ros_gis_app=_subapp_with_lifespan(fail_stop=True),
        bff_app=_subapp_with_lifespan(),
    )
    with pytest.raises(MonolithLifecycleError) as stop_exc:
        async with rt_fail_stop.lifespan(FastAPI()):
            pass
    assert canary not in str(stop_exc.value)
    assert stop_exc.value.__cause__ is None

    # M9: T10 helper fails (never skips) when required env var is absent.
    from tests.integration.test_monolith_live_stack import _require_loopback_env

    monkeypatch.delenv("CANAL_MONOLITH_TEST_POSTGRES_URL", raising=False)
    with pytest.raises(pytest.fail.Exception):
        _require_loopback_env("CANAL_MONOLITH_TEST_POSTGRES_URL")


@pytest.mark.asyncio
async def test_r2_regressions_metrics_collision_scheduler_error_lifecycle_and_sanitizer(
    monkeypatch: pytest.MonkeyPatch,
):
    """R2 regressions: R2-M1, R2-M2, R2-M4, R2-L1, LOW-2, LOW-3, LOW-4."""
    from canal_control_api import metrics as mono_metrics
    from canal_control_api.app_factory import create_app
    from canal_control_api.runtime import CanalMonolithRuntime
    from canal_control_api.transport import build_internal_transport_registry
    from munbon_canal.scheduler.core.control_metrics import (
        render_metric_families,
        scrape_error_family,
    )
    from prometheus_client import Gauge, Histogram
    from starlette.responses import Response

    canary = "R2_CANARY_SECRET_7733"
    fake_sched = FastAPI()
    ready_payload: dict[str, Any] = {
        "status": "not ready",
        "checks": {"database": "unreachable"},
        "extra": canary,
    }

    @fake_sched.get("/ready")
    async def ready_dynamic() -> JSONResponse:
        return JSONResponse(status_code=503, content=ready_payload)

    @fake_sched.get("/dup-detail")
    async def dup_detail():
        body = '{"detail": "' + canary + '", "detail": "draft store is unavailable"}'
        return Response(content=body, status_code=503, media_type="application/json")

    @fake_sched.get("/overflow-502")
    async def overflow_502():
        return Response(
            content=("x" * 70000) + canary, status_code=502, media_type="text/plain"
        )

    @fake_sched.get("/chunked-504")
    async def chunked_504():
        async def _gen():
            yield b'{"detail": "'
            yield canary.encode("utf-8")
            yield b'"}'

        return StreamingResponse(_gen(), status_code=504, media_type="application/json")

    @fake_sched.head("/head-503")
    async def head_503():
        return Response(content=canary, status_code=503, media_type="text/plain")

    @fake_sched.get("/nonjson-500")
    async def nonjson_500():
        return Response(content=b"\xff\xfe" + canary.encode("utf-8"), status_code=500)

    env = _valid_env()
    settings = CanalMonolithSettings.from_env(env)
    app = create_app(settings, subapp_overrides={"scheduler": fake_sched})
    rt = app.state.runtime
    internal_hdr = env[_FLOW_INTERNAL_ENV]

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://monolith.local",
    ) as client:
        # R3 polish: test all malformed /ready payloads directly through route_path == "/ready".
        for bad_ready in (
            {"status": "not ready", "checks": {"database": "unreachable"}, "extra": canary},
            {"status": "not ready", "checks": {"database": {"leak": canary}}},
            {"status": "not ready", "checks": {"database": canary}},
            {"status": "not ready", "checks": {canary: "unreachable"}},
        ):
            ready_payload.clear()
            ready_payload.update(bad_ready)
            r_bad = await client.get("/scheduler/ready")
            assert r_bad.status_code == 503
            assert r_bad.json() == {"detail": "Upstream service unavailable"}
            assert canary not in r_bad.text
        ready_payload.clear()
        ready_payload.update({"status": "not ready", "checks": {"database": "unreachable"}})
        r_good_ready = await client.get("/scheduler/ready")
        assert r_good_ready.status_code == 503
        assert r_good_ready.json() == {
            "status": "not ready",
            "checks": {"database": "unreachable"},
        }

        # W2-S2c M5: exact pre-startup Scheduler readiness passes through; canary variant neutralized.
        ready_payload.clear()
        ready_payload.update({"status": "not ready", "checks": {"runtime": "not_started"}})
        r_startup = await client.get("/scheduler/ready")
        assert r_startup.status_code == 503
        assert r_startup.json() == {
            "status": "not ready",
            "checks": {"runtime": "not_started"},
        }
        ready_payload.clear()
        ready_payload.update(
            {"status": "not ready", "checks": {"runtime": "not_started", "leak": canary}}
        )
        r_startup_bad = await client.get("/scheduler/ready")
        assert r_startup_bad.status_code == 503
        assert r_startup_bad.json() == {"detail": "Upstream service unavailable"}
        assert canary not in r_startup_bad.text

        # R2-L1 + LOW-3 + LOW-4: duplicate keys, overflow, multi-chunk, 504, non-JSON, raw HEAD.
        for path, expected_status, expected_detail in (
            ("/scheduler/dup-detail", 503, "Upstream service unavailable"),
            ("/scheduler/overflow-502", 502, "Upstream service contract error"),
            ("/scheduler/chunked-504", 504, "Upstream service timeout"),
            ("/scheduler/nonjson-500", 500, "Internal server error"),
        ):
            resp = await client.get(path)
            assert resp.status_code == expected_status
            assert resp.json() == {"detail": expected_detail}
            assert canary not in resp.text

        from canal_control_api.app_factory import _SchedulerErrorSanitizerMiddleware

        sent_head: list[dict[str, Any]] = []

        async def _raw_head_send(msg: dict[str, Any]) -> None:
            sent_head.append(msg)

        async def _raw_recv() -> dict[str, Any]:
            return {"type": "http.request", "body": b"", "more_body": False}

        mw = _SchedulerErrorSanitizerMiddleware(fake_sched)
        await mw(
            {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "HEAD",
                "scheme": "http",
                "path": "/head-503",
                "raw_path": b"/head-503",
                "query_string": b"",
                "headers": [],
                "root_path": "",
            },
            _raw_recv,
            _raw_head_send,
        )
        body_msgs = [m for m in sent_head if m.get("type") == "http.response.body"]
        assert body_msgs == [{"type": "http.response.body", "body": b"", "more_body": False}]

        # R2-M2: Scheduler renderer returns scrape_error_family(True) without raising -> BOTH gauges 1.0.
        class _FakeSchedRt:
            redis_client = _FakeRedisLeaf(ok=True)

            def active_engine(self) -> object:
                return object()

        fake_sched.state.runtime = _FakeSchedRt()

        async def _sched_soft_error(engine: object, redis: object) -> bytes:
            return render_metric_families([scrape_error_family(True)])

        monkeypatch.setattr(mono_metrics, "render_scheduler_metrics", _sched_soft_error)
        r_soft = await client.get("/metrics", headers={_FLOW_INTERNAL_HEADER: internal_hdr})
        assert r_soft.status_code == 200
        assert "scheduler_metrics_scrape_error 1.0" in r_soft.text
        assert 'canal_control_api_domain_metrics_scrape_error{domain="scheduler"} 1.0' in r_soft.text

        # R2-M1 + LOW-2 + R3 polish: isolate reserved gauge, _total, _bucket, internal dup, fallback.
        class _FlowM:
            registry: Any = None

        class _FlowRt:
            metrics = _FlowM()

        class _RosRt:
            metrics_registry: Any = None

        class _BffRt:
            metrics_registry: Any = None

        rt.flow_app.state.runtime = _FlowRt()
        rt.ros_gis_app.state.runtime = _RosRt()
        rt.bff_app.state.runtime = _BffRt()

        # 1. Reserved aggregate gauge spoofing on Flow.
        spoof_reg = CollectorRegistry()
        Gauge(
            "canal_control_api_domain_metrics_scrape_error",
            "spoofed",
            ["domain"],
            registry=spoof_reg,
        ).labels(domain="flow").set(0.0)
        _FlowM.registry = spoof_reg
        _RosRt.metrics_registry = CollectorRegistry()
        _BffRt.metrics_registry = CollectorRegistry()
        r_spoof = await client.get("/metrics", headers={_FLOW_INTERNAL_HEADER: internal_hdr})
        fams_s = list(text_string_to_metric_families(r_spoof.text))
        assert (
            sum(1 for f in fams_s if f.name == "canal_control_api_domain_metrics_scrape_error") == 1
        )
        assert 'canal_control_api_domain_metrics_scrape_error{domain="flow"} 1.0' in r_spoof.text

        # 2. Isolated Counter vs _total Gauge collision.
        _FlowM.registry = CollectorRegistry()
        ros_tot = CollectorRegistry()
        Counter("shared_tot", "counter", registry=ros_tot).inc()
        bff_tot = CollectorRegistry()
        Gauge("shared_tot_total", "gauge colliding with counter _total", registry=bff_tot).set(1.0)
        _RosRt.metrics_registry = ros_tot
        _BffRt.metrics_registry = bff_tot
        r_tot = await client.get("/metrics", headers={_FLOW_INTERNAL_HEADER: internal_hdr})
        assert 'canal_control_api_domain_metrics_scrape_error{domain="ros_gis"} 0.0' in r_tot.text
        assert 'canal_control_api_domain_metrics_scrape_error{domain="bff"} 1.0' in r_tot.text

        # 3. Isolated Histogram vs _bucket Gauge collision.
        ros_bkt = CollectorRegistry()
        Histogram("hist_only", "hist", registry=ros_bkt).observe(1.0)
        bff_bkt = CollectorRegistry()
        Gauge("hist_only_bucket", "bucket collision", registry=bff_bkt).set(2.0)
        _RosRt.metrics_registry = ros_bkt
        _BffRt.metrics_registry = bff_bkt
        r_bkt = await client.get("/metrics", headers={_FLOW_INTERNAL_HEADER: internal_hdr})
        assert 'canal_control_api_domain_metrics_scrape_error{domain="ros_gis"} 0.0' in r_bkt.text
        assert 'canal_control_api_domain_metrics_scrape_error{domain="bff"} 1.0' in r_bkt.text

        # 4. Internal duplicate family inside one raw chunk + Scheduler fallback suppression.
        orig_safe_reg = mono_metrics._safe_registry_text
        dup_chunk = (
            "# HELP dup_m d\n# TYPE dup_m gauge\ndup_m 1.0\n"
            "# HELP dup_m d\n# TYPE dup_m gauge\ndup_m 2.0\n"
        )

        def _inject_dup(reg: Any, label: str, *, missing_is_error: bool) -> tuple[str, bool]:
            if label == "flow":
                return dup_chunk, False
            return orig_safe_reg(reg, label, missing_is_error=missing_is_error)

        monkeypatch.setattr(mono_metrics, "_safe_registry_text", _inject_dup)
        r_dup = await client.get("/metrics", headers={_FLOW_INTERNAL_HEADER: internal_hdr})
        assert 'canal_control_api_domain_metrics_scrape_error{domain="flow"} 1.0' in r_dup.text

        monkeypatch.setattr(mono_metrics, "_safe_registry_text", orig_safe_reg)
        flow_claim = CollectorRegistry()
        Gauge("scheduler_metrics_scrape_error", "claimed by flow", registry=flow_claim).set(1.0)
        _FlowM.registry = flow_claim
        r_fb = await client.get("/metrics", headers={_FLOW_INTERNAL_HEADER: internal_hdr})
        fb_fams = list(text_string_to_metric_families(r_fb.text))
        assert sum(1 for f in fb_fams if f.name == "scheduler_metrics_scrape_error") == 1
        assert 'canal_control_api_domain_metrics_scrape_error{domain="scheduler"} 1.0' in r_fb.text

    # R2-M4: cancellation/control-flow exceptions win over ordinary errors in rollback & teardown.
    cleanup_events: list[str] = []

    def _ls_app(name: str, *, fail_stop: BaseException | None = None) -> FastAPI:
        @asynccontextmanager
        async def _ls(_app: FastAPI):
            cleanup_events.append(f"start:{name}")
            try:
                yield
            finally:
                cleanup_events.append(f"stop:{name}")
                if fail_stop is not None:
                    raise fail_stop

        return FastAPI(lifespan=_ls)

    def _mk_rt(flow: FastAPI, sched: FastAPI, ros: FastAPI, bff: FastAPI) -> CanalMonolithRuntime:
        tr = build_internal_transport_registry()
        for d in ("flow", "scheduler", "ros_gis"):
            tr.bind_app(d, FastAPI())
        return CanalMonolithRuntime(
            settings=settings,
            transports=tr,
            flow_app=flow,
            scheduler_app=sched,
            ros_gis_app=ros,
            bff_app=bff,
        )

    # 1. Ordinary shutdown failure followed by CancelledError -> all cleanup runs, CancelledError wins.
    cleanup_events.clear()
    rt1 = _mk_rt(
        _ls_app("flow", fail_stop=asyncio.CancelledError()),
        _ls_app("scheduler"),
        _ls_app("ros_gis", fail_stop=RuntimeError("ordinary stop")),
        _ls_app("bff"),
    )
    with pytest.raises(asyncio.CancelledError):
        async with rt1.lifespan(FastAPI()):
            pass
    assert cleanup_events == [
        "start:flow",
        "start:scheduler",
        "start:ros_gis",
        "start:bff",
        "stop:bff",
        "stop:ros_gis",
        "stop:scheduler",
        "stop:flow",
    ]

    # 2. Cancelled lifespan body + failing teardown -> CancelledError preserved.
    cleanup_events.clear()
    rt2 = _mk_rt(
        _ls_app("flow"),
        _ls_app("scheduler", fail_stop=RuntimeError("ordinary stop during cancel")),
        _ls_app("ros_gis"),
        _ls_app("bff"),
    )
    with pytest.raises(asyncio.CancelledError):
        async with rt2.lifespan(FastAPI()):
            raise asyncio.CancelledError()
    assert "stop:flow" in cleanup_events and "stop:scheduler" in cleanup_events

    # 3. Startup ordinary failure + CancelledError during rollback -> CancelledError wins.
    @asynccontextmanager
    async def _fail_start_ls(_app: FastAPI):
        raise RuntimeError("startup boom")
        yield

    cleanup_events.clear()
    rt3 = _mk_rt(
        _ls_app("flow", fail_stop=asyncio.CancelledError()),
        FastAPI(lifespan=_fail_start_ls),
        _ls_app("ros_gis"),
        _ls_app("bff"),
    )
    with pytest.raises(asyncio.CancelledError):
        async with rt3.lifespan(FastAPI()):
            pass
    assert "stop:flow" in cleanup_events


@pytest.mark.asyncio
async def test_t07_clean_registry_root_metrics_emits_real_bff_and_ros_gis_collectors(
    monkeypatch: pytest.MonkeyPatch,
):
    """T07: Without seeding synthetic counters, root /metrics emits real BFF & ROS-GIS prod families and zero errors."""
    import canal_control_api.metrics as mono_metrics
    from canal_control_api.app_factory import create_app
    from munbon_canal.scheduler.core.control_metrics import (
        render_metric_families,
        scrape_error_family,
    )

    env = _valid_env()
    settings = CanalMonolithSettings.from_env(env)
    app = create_app(settings)
    rt = app.state.runtime
    internal_hdr = env[_FLOW_INTERNAL_ENV]

    class _FakeSchedRt:
        redis_client = _FakeRedisLeaf(ok=True)

        def active_engine(self) -> object:
            return object()

    rt.scheduler_app.state.runtime = _FakeSchedRt()
    rt.started = True

    async def _sched_ok(engine: object, redis: object) -> bytes:
        del engine, redis
        return render_metric_families([scrape_error_family(False)])

    monkeypatch.setattr(mono_metrics, "render_scheduler_metrics", _sched_ok)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://monolith.local",
    ) as client:
        assert (await client.get("/bff/health")).status_code == 200
        assert (await client.get("/ros-gis/health")).status_code == 200

        r_m = await client.get("/metrics", headers={_FLOW_INTERNAL_HEADER: internal_hdr})
        assert r_m.status_code == 200

    fams = {f.name: f for f in text_string_to_metric_families(r_m.text)}
    for expected in (
        "canal_control_api_info",
        "flow_monitoring_service_info",
        "ros_gis_integration_service_info",
        "ros_gis_integration_http_requests",
        "ros_gis_integration_http_request_duration_seconds",
        "bff_water_planning_service_info",
        "bff_water_planning_http_requests",
        "bff_water_planning_http_request_duration_seconds",
        "scheduler_metrics_scrape_error",
        "canal_control_api_domain_metrics_scrape_error",
    ):
        assert expected in fams, f"missing metric family {expected!r} in {sorted(fams)}"

    assert "scheduler_metrics_scrape_error 0.0" in r_m.text
    for dom in ("host", "flow", "ros_gis", "bff", "scheduler"):
        assert f'canal_control_api_domain_metrics_scrape_error{{domain="{dom}"}} 0.0' in r_m.text

    for fam_name, dur_name in (
        ("bff_water_planning_http_requests", "bff_water_planning_http_request_duration_seconds"),
        ("ros_gis_integration_http_requests", "ros_gis_integration_http_request_duration_seconds"),
    ):
        req_matches = [
            s
            for s in fams[fam_name].samples
            if s.name == f"{fam_name}_total"
            and s.labels == {"method": "GET", "route": "/health", "status_class": "2xx"}
        ]
        assert len(req_matches) == 1
        assert req_matches[0].value == 1.0

        count_matches = [
            s
            for s in fams[dur_name].samples
            if s.name == f"{dur_name}_count"
            and s.labels == {"method": "GET", "route": "/health"}
        ]
        sum_matches = [
            s
            for s in fams[dur_name].samples
            if s.name == f"{dur_name}_sum"
            and s.labels == {"method": "GET", "route": "/health"}
        ]
        assert len(count_matches) == 1
        assert count_matches[0].value == 1.0
        assert len(sum_matches) == 1
        assert sum_matches[0].value >= 0.0


@pytest.mark.asyncio
async def test_t08_mounted_scheduler_409_suppresses_upstream_flow_canary():
    """T08: Real ControlFlowClient 409 canary never reaches mounted /scheduler/api/v1/control-plans/drafts JSON."""
    from canal_control_api.app_factory import create_app
    from munbon_canal.scheduler.api.v1.endpoints import control_plans
    from munbon_canal.scheduler.core.deps import get_current_user, get_db
    from munbon_canal.scheduler.services.clients.control_flow_client import ControlFlowClient

    canary = "SECRET-UPSTREAM-CANARY-409"
    env = _valid_env()
    settings = CanalMonolithSettings.from_env(env)
    app = create_app(settings)
    sched_app = app.state.runtime.scheduler_app

    async def _fake_db():
        yield object()

    async def _fake_user():
        return {"sub": "op-409", "roles": ["operator"], "iss": env["JWT_ISSUER"]}

    class _MockDraftService:
        def __init__(self, flow_client: ControlFlowClient) -> None:
            self._flow_client = flow_client

        async def create_draft(self, db: Any, request_body: Any, actor: str) -> Any:
            del db, request_body, actor
            await self._flow_client.create_prediction({"canary_probe": True})

    flow_http = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(409, json={"detail": canary})
        )
    )
    try:
        real_flow_client = ControlFlowClient(
            base_url="http://flow.internal",
            internal_auth=env[_FLOW_INTERNAL_ENV],
            client=flow_http,
        )
        sched_app.dependency_overrides[get_db] = _fake_db
        sched_app.dependency_overrides[get_current_user] = _fake_user
        sched_app.dependency_overrides[control_plans.get_control_plan_service] = (
            lambda: _MockDraftService(real_flow_client)
        )

        # Valid DraftControlPlanRequest shape matching Scheduler control_plan_test_support.draft_payload.
        payload = {
            "requirement_run_id": "8e0b0e6a-6c1e-5f5e-9d5c-2f6a8b1c2d3e",
            "requirement_version": 3,
            "requirement_scopes": [{"service_date": "2026-07-20", "zone": 1}],
            "starts_at": "2026-07-20T00:00:00+00:00",
            "ends_at": "2026-07-21T00:00:00+00:00",
            "section_bindings": [
                {
                    "section_id": "SEC-1",
                    "delivery_node_id": "N4",
                    "gate_id": "G1",
                    "maximum_delivery_m3s": 2.5,
                }
            ],
            "requirement_policies": [
                {
                    "requirement_id": "7c8a4c62-4b0e-5efd-9c3a-111111111111",
                    "approved_excess_m3": 1000.0,
                    "rotation_windows": [
                        {
                            "starts_at": "2026-07-20T06:00:00+00:00",
                            "ends_at": "2026-07-20T18:00:00+00:00",
                        }
                    ],
                }
            ],
            "flow_candidates": [
                {"gate_id": "G1", "target_position_m": 0.5, "source_flow_m3s": 2.0}
            ],
            "pulse_duties": [
                {
                    "gate_id": "G1",
                    "minimum_open_seconds": 3600,
                    "maximum_open_seconds": 86400,
                }
            ],
            "operator_withdrawals": [],
            "branch_allocations": [
                {"upstream_node_id": "N1", "downstream_node_id": "N2", "fraction": 0.6},
                {"upstream_node_id": "N1", "downstream_node_id": "N3", "fraction": 0.4},
            ],
        }
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://monolith.local",
        ) as client:
            r = await client.post("/scheduler/api/v1/control-plans/drafts", json=payload)
        assert r.status_code == 409, r.text
        assert canary not in r.text
        assert r.json() == {"detail": "flow-monitoring rejected the prediction pins"}
    finally:
        await flow_http.aclose()
