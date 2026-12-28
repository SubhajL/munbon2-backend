"""Zero-HTTP concurrent local readiness aggregation across all four monolith domains."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from munbon_canal.bff.db.packaged_migrations import load_packaged_migration_manifest
from munbon_canal.bff.services.readiness_service import check_local_readiness
from munbon_canal.flow.core.readiness import check_flow_local_readiness
from munbon_canal.ros_gis.migrations import migrate as ros_gis_migrate
from munbon_canal.scheduler.core.readiness import check_scheduler_readiness

if TYPE_CHECKING:
    from .runtime import CanalMonolithRuntime

DEFAULT_READINESS_TIMEOUT_SECONDS = 5.0


@dataclass(frozen=True)
class MonolithReadinessResult:
    """Fail-closed aggregated readiness verdict carrying only safe status strings."""

    ready: bool
    checks: dict[str, dict[str, str]]


async def _check_ros_gis_migrations_read_only(pool: Any) -> str:
    if pool is None:
        return "unreachable"
    try:
        expected = {
            mid: ros_gis_migrate.migration_checksum(mid)
            for mid in ros_gis_migrate.EXPECTED_MIGRATION_IDS
        }
    except Exception:
        return "error"
    try:
        async with pool.acquire() as conn:
            reg = await conn.fetchval("SELECT to_regclass('ros_gis.schema_migrations')")
            if reg is None:
                return "missing"
            rows = await conn.fetch("SELECT migration_id, checksum FROM ros_gis.schema_migrations")
    except Exception:
        return "unreachable"

    applied: dict[str, str] = {}
    for row in rows:
        mid = str(row["migration_id"])
        if not ros_gis_migrate.MIGRATION_ID_PATTERN.match(mid):
            return "drift"
        applied[mid] = str(row["checksum"])

    if set(applied) - set(expected):
        return "drift"
    if set(expected) - set(applied):
        return "missing"
    for mid, digest in expected.items():
        if applied[mid] != digest:
            return "drift"
    return "ok"


async def _check_bff_migrations_read_only(pool: Any) -> str:
    if pool is None:
        return "unreachable"
    try:
        manifest = load_packaged_migration_manifest()
        expected = {item.migration_id: item.sha256 for item in manifest}
    except Exception:
        return "error"
    try:
        async with pool.acquire() as conn:
            reg = await conn.fetchval("SELECT to_regclass('water_planning.schema_migrations')")
            if reg is None:
                return "missing"
            rows = await conn.fetch(
                "SELECT migration_id, checksum FROM water_planning.schema_migrations"
            )
    except Exception:
        return "unreachable"

    applied = {str(row["migration_id"]): str(row["checksum"]) for row in rows}
    if set(applied) - set(expected):
        return "drift"
    if set(expected) - set(applied):
        return "missing"
    for mid, digest in expected.items():
        if applied[mid] != digest:
            return "drift"
    return "ok"


def _flow_t2_m8_engine_ok(flow_app: Any) -> bool:
    """Monolith-boundary defense for W2-S1d T2-M8: require verification evidence & full eq."""
    verification = getattr(flow_app.state, "prediction_engine_verification", None)
    if verification is None or getattr(verification, "status", None) != "ok":
        return False
    verified_descriptor = getattr(verification, "descriptor", None)
    descriptor = getattr(flow_app.state, "prediction_engine_descriptor", None)
    service = getattr(flow_app.state, "control_prediction_service", None)
    if (
        not isinstance(verified_descriptor, Mapping)
        or not isinstance(descriptor, Mapping)
        or service is None
    ):
        return False
    bound = getattr(service, "prediction_engine_descriptor", None)
    if not isinstance(bound, Mapping):
        return False
    verified_map = dict(verified_descriptor)
    return verified_map == dict(descriptor) and verified_map == dict(bound)


async def _probe_flow(runtime: CanalMonolithRuntime, timeout_seconds: float) -> tuple[bool, dict[str, str]]:
    flow_app = runtime.flow_app
    result = await check_flow_local_readiness(
        flow_app,
        getattr(flow_app.state, "db_manager", None),
        postgres_probe_timeout_seconds=timeout_seconds,
    )
    checks = dict(result.checks)
    ready = bool(result.ready)
    if not _flow_t2_m8_engine_ok(flow_app):
        checks["prediction_engine"] = "invalid"
        ready = False
    checks["status"] = "ok" if ready else "unhealthy"
    return ready, checks


async def _probe_scheduler(runtime: CanalMonolithRuntime) -> tuple[bool, dict[str, str]]:
    sched_rt = getattr(runtime.scheduler_app.state, "runtime", None)
    if sched_rt is None:
        return False, {"status": "not_started"}
    active_engine = sched_rt.active_engine()
    active_redis = sched_rt.redis_client
    if active_engine is None or active_redis is None:
        return False, {"status": "not_started"}
    result = await check_scheduler_readiness(
        active_engine,
        active_redis,
        settings=sched_rt.settings,
    )
    checks = dict(result.checks)
    checks["status"] = "ok" if result.ready else "unhealthy"
    return bool(result.ready), checks


async def _probe_ros_gis(runtime: CanalMonolithRuntime) -> tuple[bool, dict[str, str]]:
    ros_rt = getattr(runtime.ros_gis_app.state, "runtime", None)
    if ros_rt is None or getattr(ros_rt, "db_manager", None) is None:
        return False, {"status": "not_started"}
    manager = ros_rt.db_manager
    active_settings = ros_rt.active_settings()
    required_deps = ["postgres", "redis"]
    if getattr(active_settings, "daily_requirement_enabled", False):
        required_deps.append("requirement_source_postgres")
    try:
        health = await manager.check_health()
        if not isinstance(health, dict):
            return False, {"status": "error"}
    except Exception:
        return False, {"status": "unreachable"}

    checks = {
        name: "ok" if health.get(name) is True else "unhealthy"
        for name in required_deps
    }
    pool = getattr(manager, "_pg_pool", None)
    mig_status = await _check_ros_gis_migrations_read_only(pool)
    checks["migrations"] = mig_status
    ready = all(v == "ok" for v in checks.values())
    checks["status"] = "ok" if ready else "unhealthy"
    return ready, checks


async def _probe_bff(runtime: CanalMonolithRuntime, timeout_seconds: float) -> tuple[bool, dict[str, str]]:
    bff_rt = getattr(runtime.bff_app.state, "runtime", None)
    if bff_rt is None or getattr(bff_rt, "db_manager", None) is None:
        return False, {"status": "not_started"}
    manager = bff_rt.db_manager
    local_res = await check_local_readiness(manager, wall_clock_seconds=timeout_seconds)
    checks = dict(local_res.checks)

    redis_client = getattr(manager, "_redis_client", None)
    redis_ok = False
    if redis_client is not None:
        try:
            redis_ok = (await redis_client.ping()) is True
        except Exception:
            redis_ok = False
    checks["redis"] = "ok" if redis_ok else "unreachable"

    pool = getattr(manager, "_pg_pool", None)
    mig_status = await _check_bff_migrations_read_only(pool)
    checks["migrations"] = mig_status

    ready = bool(local_res.ready) and redis_ok and mig_status == "ok"
    checks["status"] = "ok" if ready else "unhealthy"
    return ready, checks


async def _run_bounded(
    coro: Any,
    *,
    timeout_seconds: float,
) -> tuple[bool, dict[str, str]]:
    try:
        async with asyncio.timeout(timeout_seconds):
            return cast(tuple[bool, dict[str, str]], await coro)
    except asyncio.CancelledError:
        raise
    except (asyncio.TimeoutError, TimeoutError):
        return False, {"status": "timeout"}
    except Exception:
        return False, {"status": "error"}


async def evaluate_monolith_readiness(
    runtime: CanalMonolithRuntime,
    *,
    timeout_seconds: float = DEFAULT_READINESS_TIMEOUT_SECONDS,
) -> MonolithReadinessResult:
    """Evaluate all four domains locally and concurrently with per-domain timeouts."""
    if not runtime.started:
        return MonolithReadinessResult(
            ready=False,
            checks={"runtime": {"status": "not_started"}},
        )

    flow_res, sched_res, ros_res, bff_res = await asyncio.gather(
        _run_bounded(_probe_flow(runtime, timeout_seconds), timeout_seconds=timeout_seconds),
        _run_bounded(_probe_scheduler(runtime), timeout_seconds=timeout_seconds),
        _run_bounded(_probe_ros_gis(runtime), timeout_seconds=timeout_seconds),
        _run_bounded(_probe_bff(runtime, timeout_seconds), timeout_seconds=timeout_seconds),
    )
    domain_results = {
        "flow": flow_res,
        "scheduler": sched_res,
        "ros_gis": ros_res,
        "bff": bff_res,
    }
    checks = {name: payload for name, (_, payload) in domain_results.items()}
    ready = all(is_ready for is_ready, _ in domain_results.values())
    return MonolithReadinessResult(ready=ready, checks=checks)


__all__ = [
    "DEFAULT_READINESS_TIMEOUT_SECONDS",
    "MonolithReadinessResult",
    "evaluate_monolith_readiness",
]
