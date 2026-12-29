"""Runtime-owned Prometheus collectors for ros-gis-integration (zero global REGISTRY mutation)."""

from __future__ import annotations

from typing import Any, Optional

from prometheus_client import CollectorRegistry, Counter, Histogram, Info, REGISTRY
from water_planning_core.api.http_metrics import classify_http_status


class RosGisMetrics:
    """Per-runtime Prometheus collector set bound to an explicit isolated CollectorRegistry."""

    def __init__(self, registry: Optional[CollectorRegistry] = None) -> None:
        if registry is REGISTRY:
            raise ValueError("Global Prometheus REGISTRY is forbidden for RosGisMetrics")
        self.registry: CollectorRegistry = (
            registry if registry is not None else CollectorRegistry()
        )
        registered: list[Any] = []
        try:
            self.service_info = Info(
                "ros_gis_integration_service",
                "ROS/GIS integration service information",
                registry=self.registry,
            )
            registered.append(self.service_info)
            self.http_requests_total = Counter(
                "ros_gis_integration_http_requests_total",
                "Total HTTP requests handled by ros-gis-integration",
                ["method", "route", "status_class"],
                registry=self.registry,
            )
            registered.append(self.http_requests_total)
            self.http_request_duration_seconds = Histogram(
                "ros_gis_integration_http_request_duration_seconds",
                "HTTP request latency in ros-gis-integration",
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
        self, *, service_name: str = "ros-gis-integration", version: str = "1.0.0"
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


def create_ros_gis_metrics_registry() -> RosGisMetrics:
    """Create a fresh isolated RosGisMetrics bound to a new CollectorRegistry."""
    return RosGisMetrics(registry=CollectorRegistry())


__all__ = ["RosGisMetrics", "create_ros_gis_metrics_registry"]
