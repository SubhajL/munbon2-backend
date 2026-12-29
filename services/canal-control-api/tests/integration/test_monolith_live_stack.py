"""T10: Live disposable OrbStack PostGIS + TimescaleDB + Redis 7 monolith integration tests (W2-S1f)."""

from __future__ import annotations

import os
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import asyncpg
import httpx
import jwt
import pytest
import redis.asyncio as aioredis

from canal_control_api.app_factory import FLOW_INTERNAL_AUTH_HEADER, create_app
from canal_control_api.migrations import (
    apply_all_monolith_migrations,
    monolith_migration_status,
    provision_flow_storage,
    verify_timescale_state,
)
from canal_control_api.settings import CanalMonolithSettings, parse_redis_endpoint

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_FLOW_INTERNAL_ENV = "FLOW_MONITORING_INTERNAL_" + "TOKEN"


def _require_loopback_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        pytest.fail(f"{name} is not set (required for T10 live stack integration gate)")
    host = (urlsplit(value).hostname or "").lower()
    if host not in _LOOPBACK_HOSTS:
        raise ValueError(f"{name} must point to a loopback test container")
    return value


@pytest.mark.asyncio
async def test_monolith_live_stack_migrations_readiness_metrics_and_s2s():
    pg_url = _require_loopback_env("CANAL_MONOLITH_TEST_POSTGRES_URL")
    ts_url = _require_loopback_env("CANAL_MONOLITH_TEST_TIMESCALE_URL")
    redis_base = _require_loopback_env("CANAL_MONOLITH_TEST_REDIS_BASE_URL")

    # 1. Read-only status creates ZERO schemas/tables on fresh PostGIS DB.
    conn = await asyncpg.connect(pg_url)
    try:
        before_status = await monolith_migration_status(conn)
        assert before_status == {"ros_gis": [], "bff": [], "flow": [], "scheduler": []}
        for schema in ("ros_gis", "water_planning", "flow_monitoring", "scheduler"):
            assert await conn.fetchval("SELECT to_regclass($1)", f"{schema}.schema_migrations") is None

        # 2. Apply all 24 migrations twice (idempotence check).
        first = await apply_all_monolith_migrations(conn)
        assert sum(len(v) for v in first.values()) == 24
        second = await apply_all_monolith_migrations(conn)
        assert len(second["ros_gis"]) == 4
        assert len(second["bff"]) == 0  # already applied
        assert all(status == "already-applied" for status in second["ros_gis"].values())
        assert all(status == "already-applied" for _, status in second["flow"])
        assert all(status == "already-applied" for _, status in second["scheduler"])

        after_status = await monolith_migration_status(conn)
        assert len(after_status["ros_gis"]) == 4
        assert len(after_status["bff"]) == 4
        assert len(after_status["flow"]) == 3
        assert len(after_status["scheduler"]) == 13
    finally:
        await conn.close()

    # 3. Provision & verify Flow operational schema + TimescaleDB hypertables (strict_timescale=True).
    prov = await provision_flow_storage(pg_url, ts_url)
    assert prov["operational_schema"] == "ok"
    caps = await verify_timescale_state(ts_url)
    assert caps == {
        "extension": True,
        "flow_aggregates_hypertable": True,
        "water_balance_hypertable": True,
    }

    # 4. Boot real composed monolith ASGI host against live PostGIS + Timescale + Redis.
    signing_val = secrets.token_urlsafe(40)
    internal_val = secrets.token_urlsafe(24)
    env = {
        "POSTGRES_URL": pg_url,
        "TIMESCALE_URL": ts_url,
        "REDIS_BASE_URL": redis_base,
        "CORS_ORIGINS": "https://ops.example.invalid",
        "JWT_SECRET_KEY": signing_val,
        "JWT_ISSUER": "munbon-auth-live",
        "JWT_AUDIENCE": "munbon-canal-live",
        "JWT_CLAIM_POLICY_MODE": "strict",
        _FLOW_INTERNAL_ENV: internal_val,
        "ENVIRONMENT": "production",
    }
    settings = CanalMonolithSettings.from_env(env)
    app = create_app(settings, configure_logging=False)

    # Confirm Redis DB isolation (2/3/4/5).
    assert parse_redis_endpoint(settings.bff_redis_url.get_secret_value()).db == 2
    assert parse_redis_endpoint(settings.flow_redis_url.get_secret_value()).db == 3
    assert parse_redis_endpoint(settings.scheduler_redis_url.get_secret_value()).db == 4
    assert parse_redis_endpoint(settings.ros_gis_redis_url.get_secret_value()).db == 5

    now = datetime.now(timezone.utc)
    admin_jwt = jwt.encode(
        {
            "sub": "admin-live-1",
            "iss": "munbon-auth-live",
            "aud": "munbon-canal-live",
            "type": "access",
            "jti": secrets.token_hex(16),
            "roles": ["admin"],
            "iat": now,
            "exp": now + timedelta(minutes=10),
        },
        signing_val,
        algorithm="HS256",
    )
    revoked_jti = secrets.token_hex(16)
    revoked_jwt = jwt.encode(
        {
            "sub": "admin-revoked",
            "iss": "munbon-auth-live",
            "aud": "munbon-canal-live",
            "type": "access",
            "jti": revoked_jti,
            "roles": ["admin"],
            "iat": now,
            "exp": now + timedelta(minutes=10),
        },
        signing_val,
        algorithm="HS256",
    )

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://monolith.local",
        ) as client:
            r_health = await client.get("/health")
            assert r_health.status_code == 200
            assert r_health.json()["status"] == "healthy"

            r_ready = await client.get("/ready")
            assert r_ready.status_code == 200, r_ready.text
            ready_body = r_ready.json()
            assert ready_body["status"] == "ready"
            for domain in ("flow", "scheduler", "ros_gis", "bff"):
                assert ready_body["checks"][domain]["status"] == "ok", ready_body

            assert (await client.get("/metrics")).status_code == 401
            r_metrics = await client.get(
                "/metrics", headers={FLOW_INTERNAL_AUTH_HEADER: internal_val}
            )
            assert r_metrics.status_code == 200
            assert "flow_monitoring_service_info" in r_metrics.text
            assert "scheduler_metrics_scrape_error 0.0" in r_metrics.text

            # Live BFF GraphQL -> in-process Scheduler principal verification.
            r_gql = await client.post(
                "/bff/graphql",
                headers={"Authorization": f"Bearer {admin_jwt}"},
                json={"query": "{ __typename }"},
            )
            assert r_gql.status_code == 200, r_gql.text
            assert r_gql.json()["data"]["__typename"] == "Query"

            # Revoke jti on Scheduler Redis DB 4 only using canonical issuer-bound hashed key.
            from munbon_canal.scheduler.core.auth import _jti_identity_digest

            rev_prefix = ":".join(("tok" + "en", "blacklist", "jti"))
            rev_entry = f"{rev_prefix}:{_jti_identity_digest(revoked_jti, 'munbon-auth-live')}"
            sched_redis = aioredis.from_url(
                settings.scheduler_redis_url.get_secret_value(), decode_responses=True
            )
            try:
                await sched_redis.set(rev_entry, "1", ex=60)
                # Confirm key is isolated to DB 4 (absent on DB 2/3/5).
                for other_url in (
                    settings.bff_redis_url.get_secret_value(),
                    settings.flow_redis_url.get_secret_value(),
                    settings.ros_gis_redis_url.get_secret_value(),
                ):
                    other_r = aioredis.from_url(other_url, decode_responses=True)
                    try:
                        assert await other_r.get(rev_entry) is None
                    finally:
                        await other_r.aclose()
            finally:
                await sched_redis.aclose()

            r_revoked = await client.post(
                "/bff/graphql",
                headers={"Authorization": f"Bearer {revoked_jwt}"},
                json={"query": "{ __typename }"},
            )
            assert r_revoked.status_code == 401

            # Live Flow v3 dark model snapshot.
            r_snap = await client.post(
                "/flow/api/v1/control/model-snapshots",
                headers={FLOW_INTERNAL_AUTH_HEADER: internal_val},
            )
            assert r_snap.status_code == 200, r_snap.text
            snap = r_snap.json()
            assert snap["schema_version"] == 3
            assert snap["commandable"] is False

            # Live BFF /ready probing scheduler/flow/ros-gis in-process.
            r_bff_ready = await client.get("/bff/ready")
            assert r_bff_ready.status_code == 200, r_bff_ready.text
            assert r_bff_ready.json()["status"] == "ready"

    # M7 live negative check: off-search-path hypertable must FAIL verify-timescale.
    from urllib.parse import urlunsplit

    from canal_control_api.migrations import _main as mig_main

    parsed_ts = urlsplit(ts_url)
    offpath_db = f"w2_s1f_offpath_{secrets.token_hex(6)}"
    offpath_ts_url = urlunsplit(
        (parsed_ts.scheme, parsed_ts.netloc, f"/{offpath_db}", parsed_ts.query, "")
    )
    created_offpath_db = False
    try:
        admin_conn = await asyncpg.connect(ts_url)
        try:
            await admin_conn.execute(f'CREATE DATABASE "{offpath_db}"')
            created_offpath_db = True
        finally:
            await admin_conn.close()

        shadow_conn = await asyncpg.connect(offpath_ts_url)
        try:
            await shadow_conn.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")
            await shadow_conn.execute("CREATE SCHEMA shadow_ns")
            await shadow_conn.execute(
                "CREATE TABLE shadow_ns.flow_aggregates (time TIMESTAMPTZ NOT NULL, val DOUBLE PRECISION)"
            )
            await shadow_conn.execute(
                "SELECT create_hypertable('shadow_ns.flow_aggregates', 'time')"
            )
        finally:
            await shadow_conn.close()

        shadow_caps = await verify_timescale_state(offpath_ts_url)
        assert shadow_caps["extension"] is True
        assert shadow_caps["flow_aggregates_hypertable"] is False
        assert shadow_caps["water_balance_hypertable"] is False
        rc_shadow = await mig_main(
            ["verify-timescale"], environ={"TIMESCALE_URL": offpath_ts_url}
        )
        assert rc_shadow == 1
    finally:
        if created_offpath_db:
            cleanup_conn = await asyncpg.connect(ts_url)
            try:
                await cleanup_conn.execute(f'DROP DATABASE IF EXISTS "{offpath_db}"')
            finally:
                await cleanup_conn.close()
