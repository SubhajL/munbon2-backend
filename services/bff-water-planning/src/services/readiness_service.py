"""BFF dependency-truth readiness (local DB + bounded upstream probes)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Mapping, Union

import httpx


@dataclass(frozen=True)
class ProbeTarget:
    name: str
    url: str
    expected_status: str


@dataclass(frozen=True)
class UpstreamProbe:
    name: str
    ok: bool
    status: str


@dataclass(frozen=True)
class ReadinessResult:
    ready: bool
    checks: dict[str, str]


async def probe_local_database(db_manager: Any, wall_clock_seconds: float) -> str:
    """Bounded local BFF planning DB probe returning only safe status labels."""
    if db_manager is None:
        return "unavailable"
    get_conn = getattr(db_manager, "get_connection", None)
    if not callable(get_conn):
        return "unavailable"
    try:
        async with asyncio.timeout(wall_clock_seconds):
            async with get_conn() as conn:
                value = await conn.fetchval("SELECT 1")
                return "ok" if value == 1 else "unavailable"
    except asyncio.CancelledError:
        raise
    except (asyncio.TimeoutError, TimeoutError):
        return "timeout"
    except Exception:
        return "unavailable"


async def check_local_readiness(
    runtime_or_db: Any, wall_clock_seconds: float = 5.0
) -> ReadinessResult:
    """Local-only DB snapshot for monolith root composition (zero HTTP calls)."""
    db_manager = getattr(runtime_or_db, "db_manager", runtime_or_db)
    db_status = await probe_local_database(db_manager, wall_clock_seconds)
    return ReadinessResult(db_status == "ok", {"database": db_status})


async def probe_upstream(
    client: httpx.AsyncClient,
    target: ProbeTarget,
    timeout: httpx.Timeout,
    wall_clock_seconds: float,
) -> UpstreamProbe:
    try:
        async with asyncio.timeout(wall_clock_seconds):
            response = await client.get(target.url, timeout=timeout)
    except asyncio.CancelledError:
        raise
    except (asyncio.TimeoutError, TimeoutError):
        return UpstreamProbe(target.name, False, "timeout")
    except httpx.TimeoutException:
        return UpstreamProbe(target.name, False, "timeout")
    except Exception:
        return UpstreamProbe(target.name, False, "unreachable")

    if response.status_code != 200:
        return UpstreamProbe(target.name, False, "unhealthy")
    try:
        body = response.json()
    except ValueError:
        return UpstreamProbe(target.name, False, "malformed")
    if not isinstance(body, dict):
        return UpstreamProbe(target.name, False, "malformed")
    if body.get("status") != target.expected_status:
        return UpstreamProbe(target.name, False, "unhealthy")
    return UpstreamProbe(target.name, True, "ok")


async def _probe_target_with_client(
    client: httpx.AsyncClient | None,
    target: ProbeTarget,
    timeout: httpx.Timeout,
    wall_clock_seconds: float,
) -> UpstreamProbe:
    if client is None or getattr(client, "is_closed", False):
        return UpstreamProbe(target.name, False, "unreachable")
    return await probe_upstream(client, target, timeout, wall_clock_seconds)


async def probe_required_upstreams(
    client_or_mapping: Union[httpx.AsyncClient, Mapping[str, httpx.AsyncClient | None], None],
    targets: list[ProbeTarget],
    timeout: httpx.Timeout,
    wall_clock_seconds: float,
) -> ReadinessResult:
    """Probe every required upstream concurrently using a shared client or per-target map."""
    if isinstance(client_or_mapping, Mapping):
        probes = await asyncio.gather(
            *(
                _probe_target_with_client(
                    client_or_mapping.get(target.name),
                    target,
                    timeout,
                    wall_clock_seconds,
                )
                for target in targets
            )
        )
    else:
        if client_or_mapping is None or getattr(client_or_mapping, "is_closed", False):
            return ReadinessResult(
                False, {target.name: "unreachable" for target in targets}
            )
        probes = await asyncio.gather(
            *(
                probe_upstream(client_or_mapping, target, timeout, wall_clock_seconds)
                for target in targets
            )
        )
    checks = {probe.name: probe.status for probe in probes}
    return ReadinessResult(all(probe.ok for probe in probes), checks)


async def evaluate_bff_readiness(
    client_or_mapping: Union[httpx.AsyncClient, Mapping[str, httpx.AsyncClient | None], None],
    db_manager: Any,
    settings: Any,
    *,
    targets: list[ProbeTarget] | None = None,
    timeout: httpx.Timeout | None = None,
    wall_clock_seconds: float | None = None,
    include_upstreams: bool = True,
) -> ReadinessResult:
    """Evaluate local DB readiness and (optionally) required upstreams concurrently."""
    effective_wall_clock = (
        wall_clock_seconds
        if wall_clock_seconds is not None
        else build_probe_wall_clock_seconds(settings)
    )
    if not include_upstreams:
        return await check_local_readiness(db_manager, effective_wall_clock)

    effective_targets = targets if targets is not None else build_required_targets(settings)
    effective_timeout = timeout if timeout is not None else build_probe_timeout(settings)
    db_status, upstream_result = await asyncio.gather(
        probe_local_database(db_manager, effective_wall_clock),
        probe_required_upstreams(
            client_or_mapping, effective_targets, effective_timeout, effective_wall_clock
        ),
    )
    checks = {"database": db_status, **upstream_result.checks}
    return ReadinessResult(db_status == "ok" and upstream_result.ready, checks)


def build_probe_timeout(settings: Any) -> httpx.Timeout:
    return httpx.Timeout(
        settings.upstream_probe_total_timeout_seconds,
        connect=settings.upstream_probe_connect_timeout_seconds,
        read=settings.upstream_probe_read_timeout_seconds,
    )


def build_probe_wall_clock_seconds(settings: Any) -> float:
    return settings.upstream_probe_total_timeout_seconds


def build_required_targets(settings: Any) -> list[ProbeTarget]:
    return [
        ProbeTarget(
            "scheduler",
            f"{settings.scheduler_url.rstrip('/')}/ready",
            expected_status="ready",
        ),
        ProbeTarget(
            "flow_monitoring",
            f"{settings.flow_monitoring_url.rstrip('/')}/ready",
            expected_status="ready",
        ),
        ProbeTarget(
            "ros",
            f"{settings.ros_service_url.rstrip('/')}/ready",
            expected_status="ready",
        ),
    ]
