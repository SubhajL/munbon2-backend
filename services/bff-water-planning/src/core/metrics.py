"""Runtime-owned Prometheus collectors for bff-water-planning (zero global REGISTRY mutation)."""

from __future__ import annotations

from typing import Any, Optional

from prometheus_client import CollectorRegistry, Counter, Histogram, Info, REGISTRY
from water_planning_core.api.http_metrics import classify_http_status


class BffMetrics:
    """Per-runtime Prometheus collector set bound to an explicit isolated CollectorRegistry."""

    def __init__(self, registry: Optional[CollectorRegistry] = None) -> None:
        if registry is REGISTRY:
            raise ValueError("Global Prometheus REGISTRY is forbidden for BffMetrics")
        self.registry: CollectorRegistry = (
            registry if registry is not None else CollectorRegistry()
        )
        registered: list[Any] = []
        try:
            self.service_info = Info(
                "bff_water_planning_service",
                "BFF water planning service information",
                registry=self.registry,
            )
            registered.append(self.service_info)
            self.http_requests_total = Counter(
                "bff_water_planning_http_requests_total",
                "Total HTTP requests handled by bff-water-planning",
                ["method", "route", "status_class"],
                registry=self.registry,
            )
            registered.append(self.http_requests_total)
            self.http_request_duration_seconds = Histogram(
                "bff_water_planning_http_request_duration_seconds",
                "HTTP request latency in bff-water-planning",
                ["method", "route"],
                registry=self.registry,
            )
            registered.append(self.http_request_duration_seconds)
        except Exception:
            for collector in reversed(registered):
                try:
                    self.registry.unregister(collector)
                except KeyError:
                    pass
            raise

    def setup_metrics(
        self, *, service_name: str = "bff-water-planning", version: str = "2.0.0"
    ) -> None:
        self.service_info.info({"service": service_name, "version": version})

    def observe_http_request(
        self,
        method: str,
        route: str,
        status_code: int,
        duration_seconds: float,
    ) -> None:
        status_bucket = classify_http_status(status_code)
        self.http_requests_total.labels(
            method=method,
            route=route,
            status_class=status_bucket,
        ).inc()
        self.http_request_duration_seconds.labels(
            method=method,
            route=route,
        ).observe(max(0.0, duration_seconds))


def create_bff_metrics_registry() -> BffMetrics:
    """Create a fresh isolated BffMetrics bound to a new CollectorRegistry."""
    return BffMetrics(registry=CollectorRegistry())


__all__ = ["BffMetrics", "create_bff_metrics_registry"]
