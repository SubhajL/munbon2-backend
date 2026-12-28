"""Unified Prometheus exposition merger across host and all four monolith domains."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, cast

from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Info, generate_latest
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.parser import text_string_to_metric_families
import structlog

from munbon_canal.scheduler.api.metrics import render_metrics as render_scheduler_metrics
from munbon_canal.scheduler.core.control_metrics import (
    render_metric_families,
    scrape_error_family,
)

from . import __version__

if TYPE_CHECKING:
    from .runtime import CanalMonolithRuntime

logger = structlog.get_logger(__name__)

DEFAULT_METRICS_TIMEOUT_SECONDS: float = 3.0
_DOMAIN_LABELS: tuple[str, ...] = ("host", "flow", "ros_gis", "bff", "scheduler")


def build_host_metrics_registry(*, service_name: str = "canal-control-api") -> CollectorRegistry:
    """Create a dedicated CollectorRegistry for host-level ``canal_control_api_*`` metrics."""
    registry = CollectorRegistry()
    info = Info(
        "canal_control_api",
        "Canal modular monolith host metadata",
        registry=registry,
    )
    info.info({"service": service_name, "version": __version__})
    return registry


def _safe_registry_text(
    registry: Any,
    label: str,
    *,
    missing_is_error: bool,
) -> tuple[str, bool]:
    if registry is None:
        if missing_is_error:
            logger.warning("Missing domain metrics registry", domain=label)
            return "", True
        return "", False
    try:
        return generate_latest(registry).decode("utf-8"), False
    except Exception as exc:
        logger.warning(
            "Failed rendering domain metrics registry",
            domain=label,
            error_type=type(exc).__name__,
        )
        return "", True


async def _safe_scheduler_text(
    runtime: CanalMonolithRuntime,
    *,
    timeout_seconds: float,
) -> tuple[str, bool]:
    sched_rt = getattr(runtime.scheduler_app.state, "runtime", None)
    if sched_rt is None:
        return (
            cast(bytes, render_metric_families([scrape_error_family(True)])).decode("utf-8"),
            True,
        )
    try:
        async with asyncio.timeout(timeout_seconds):
            active_engine = sched_rt.active_engine()
            active_redis = sched_rt.redis_client
            if active_engine is None or active_redis is None:
                return (
                    cast(bytes, render_metric_families([scrape_error_family(True)])).decode(
                        "utf-8"
                    ),
                    True,
                )
            payload = await render_scheduler_metrics(active_engine, active_redis)
            return cast(bytes, payload).decode("utf-8"), False
    except asyncio.CancelledError:
        raise
    except (asyncio.TimeoutError, TimeoutError) as exc:
        logger.warning(
            "Timed out rendering scheduler metrics",
            error_type=type(exc).__name__,
        )
        return (
            cast(bytes, render_metric_families([scrape_error_family(True)])).decode("utf-8"),
            True,
        )
    except Exception as exc:
        logger.warning(
            "Failed rendering scheduler metrics",
            error_type=type(exc).__name__,
        )
        return (
            cast(bytes, render_metric_families([scrape_error_family(True)])).decode("utf-8"),
            True,
        )


def _domain_error_family(errors: dict[str, bool]) -> GaugeMetricFamily:
    family = GaugeMetricFamily(
        "canal_control_api_domain_metrics_scrape_error",
        "1 when rendering or merging metrics for a domain failed during the latest scrape",
        labels=["domain"],
    )
    for label in _DOMAIN_LABELS:
        family.add_metric([label], 1.0 if errors.get(label, False) else 0.0)
    return family


async def render_monolith_metrics(
    runtime: CanalMonolithRuntime,
    *,
    timeout_seconds: float = DEFAULT_METRICS_TIMEOUT_SECONDS,
) -> tuple[bytes, str]:
    """Merge Prometheus text exposition from host + all 4 domain registries.

    Bounds Scheduler's async DB+Redis scrape, isolates colliding/corrupt domain
    chunks, and emits ``canal_control_api_domain_metrics_scrape_error{domain}``.
    """
    flow_rt = getattr(runtime.flow_app.state, "runtime", None)
    flow_metrics = getattr(flow_rt, "metrics", None)
    ros_rt = getattr(runtime.ros_gis_app.state, "runtime", None)
    bff_rt = getattr(runtime.bff_app.state, "runtime", None)

    started = bool(runtime.started)
    raw_chunks: list[tuple[str, str, bool]] = []
    host_text, host_err = _safe_registry_text(
        runtime.metrics_registry, "host", missing_is_error=True
    )
    raw_chunks.append(("host", host_text, host_err))
    flow_text, flow_err = _safe_registry_text(
        getattr(flow_metrics, "registry", None), "flow", missing_is_error=started
    )
    raw_chunks.append(("flow", flow_text, flow_err))
    ros_text, ros_err = _safe_registry_text(
        getattr(ros_rt, "metrics_registry", None), "ros_gis", missing_is_error=started
    )
    raw_chunks.append(("ros_gis", ros_text, ros_err))
    bff_text, bff_err = _safe_registry_text(
        getattr(bff_rt, "metrics_registry", None), "bff", missing_is_error=started
    )
    raw_chunks.append(("bff", bff_text, bff_err))
    sched_text, sched_err = await _safe_scheduler_text(
        runtime, timeout_seconds=timeout_seconds
    )
    raw_chunks.append(("scheduler", sched_text, sched_err))

    errors: dict[str, bool] = {label: False for label in _DOMAIN_LABELS}
    seen_families: set[str] = {"canal_control_api_domain_metrics_scrape_error"}
    seen_samples: set[str] = {"canal_control_api_domain_metrics_scrape_error"}
    accepted_chunks: list[str] = []

    for label, text, had_error in raw_chunks:
        if had_error:
            errors[label] = True
        stripped = text.strip()
        if not stripped:
            continue
        try:
            families = list(text_string_to_metric_families(text))
        except Exception as exc:
            logger.warning(
                "Failed parsing domain metrics exposition",
                domain=label,
                error_type=type(exc).__name__,
            )
            errors[label] = True
            if label == "scheduler" and (
                "scheduler_metrics_scrape_error" not in (seen_families | seen_samples)
            ):
                fallback = cast(
                    bytes, render_metric_families([scrape_error_family(True)])
                ).decode("utf-8")
                seen_families.add("scheduler_metrics_scrape_error")
                seen_samples.add("scheduler_metrics_scrape_error")
                accepted_chunks.append(fallback.rstrip("\n"))
            continue

        chunk_family_names = {fam.name for fam in families}
        sample_identities = [
            (s.name, tuple(sorted(s.labels.items())))
            for fam in families
            for s in fam.samples
        ]
        chunk_sample_names = {name for name, _ in sample_identities}
        internal_dup = (
            len(chunk_family_names) != len(families)
            or len(set(sample_identities)) != len(sample_identities)
        )
        cross_collision = bool(
            (seen_families & chunk_family_names)
            or (seen_samples & chunk_sample_names)
            or (seen_families & chunk_sample_names)
            or (seen_samples & chunk_family_names)
        )
        if internal_dup or cross_collision:
            logger.warning(
                "Rejected colliding domain metrics exposition",
                domain=label,
                collision=True,
            )
            errors[label] = True
            if label == "scheduler" and (
                "scheduler_metrics_scrape_error" not in (seen_families | seen_samples)
            ):
                fallback = cast(
                    bytes, render_metric_families([scrape_error_family(True)])
                ).decode("utf-8")
                seen_families.add("scheduler_metrics_scrape_error")
                seen_samples.add("scheduler_metrics_scrape_error")
                accepted_chunks.append(fallback.rstrip("\n"))
            continue

        if label == "scheduler":
            for fam in families:
                for sample in fam.samples:
                    if sample.name == "scheduler_metrics_scrape_error" and float(sample.value) >= 1.0:
                        errors["scheduler"] = True
                        break

        seen_families.update(chunk_family_names)
        seen_samples.update(chunk_sample_names)
        accepted_chunks.append(text.rstrip("\n"))

    error_chunk = cast(
        bytes, render_metric_families([_domain_error_family(errors)])
    ).decode("utf-8").rstrip("\n")
    accepted_chunks.append(error_chunk)

    merged = "\n".join(accepted_chunks) + "\n"
    return merged.encode("utf-8"), CONTENT_TYPE_LATEST


__all__ = [
    "DEFAULT_METRICS_TIMEOUT_SECONDS",
    "build_host_metrics_registry",
    "render_monolith_metrics",
]
