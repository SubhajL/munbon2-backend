"""Runtime-owned Prometheus metrics for flow-monitoring (zero import-time globals)."""

from __future__ import annotations

from typing import Any, Optional

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, Info, REGISTRY


class FlowMetrics:
    """Per-runtime Prometheus collector set bound to an explicit CollectorRegistry."""

    def __init__(self, registry: Optional[CollectorRegistry] = None) -> None:
        self.registry: CollectorRegistry = (
            registry if registry is not None else CollectorRegistry()
        )
        self.service_info = Info(
            "flow_monitoring_service",
            "Flow monitoring service information",
            registry=self.registry,
        )
        self.http_requests_total = Counter(
            "flow_monitoring_http_requests_total",
            "Total HTTP requests",
            ["method", "endpoint", "status"],
            registry=self.registry,
        )
        self.http_request_duration_seconds = Histogram(
            "flow_monitoring_http_request_duration_seconds",
            "HTTP request latency",
            ["method", "endpoint"],
            registry=self.registry,
        )
        self.sensor_readings_total = Counter(
            "flow_monitoring_sensor_readings_total",
            "Total sensor readings processed",
            ["sensor_type", "location_id"],
            registry=self.registry,
        )
        self.sensor_errors_total = Counter(
            "flow_monitoring_sensor_errors_total",
            "Total sensor reading errors",
            ["sensor_type", "error_type"],
            registry=self.registry,
        )
        self.current_flow_rate = Gauge(
            "flow_monitoring_current_flow_rate_cubic_meters_per_second",
            "Current flow rate in m³/s",
            ["location_id", "channel_id"],
            registry=self.registry,
        )
        self.total_volume = Gauge(
            "flow_monitoring_total_volume_cubic_meters",
            "Total volume in m³",
            ["location_id", "period"],
            registry=self.registry,
        )
        self.water_level = Gauge(
            "flow_monitoring_water_level_meters",
            "Current water level in meters",
            ["location_id"],
            registry=self.registry,
        )
        self.anomalies_detected_total = Counter(
            "flow_monitoring_anomalies_detected_total",
            "Total anomalies detected",
            ["anomaly_type", "location_id"],
            registry=self.registry,
        )
        self.model_predictions_total = Counter(
            "flow_monitoring_model_predictions_total",
            "Total model predictions made",
            ["model_type"],
            registry=self.registry,
        )
        self.model_accuracy = Gauge(
            "flow_monitoring_model_accuracy",
            "Model accuracy percentage",
            ["model_type"],
            registry=self.registry,
        )
        self.db_operations_total = Counter(
            "flow_monitoring_db_operations_total",
            "Total database operations",
            ["operation", "database", "status"],
            registry=self.registry,
        )
        self.db_operation_duration_seconds = Histogram(
            "flow_monitoring_db_operation_duration_seconds",
            "Database operation latency",
            ["operation", "database"],
            registry=self.registry,
        )
        self.gate_operations_counter = Counter(
            "flow_monitoring_gate_operations_total",
            "Total gate operations",
            ["gate_id", "operation", "mode"],
            registry=self.registry,
        )
        self.gate_mode_gauge = Gauge(
            "flow_monitoring_gate_mode",
            "Current gate mode (1=automated, 0=manual)",
            ["gate_id"],
            registry=self.registry,
        )
        self.gate_opening_gauge = Gauge(
            "flow_monitoring_gate_opening_percentage",
            "Current gate opening percentage",
            ["gate_id"],
            registry=self.registry,
        )
        self.hydraulic_solver_iterations = Histogram(
            "flow_monitoring_hydraulic_solver_iterations",
            "Number of iterations for hydraulic solver convergence",
            buckets=(5, 10, 20, 50, 100, 200, 500),
            registry=self.registry,
        )
        self.hydraulic_verification_duration = Histogram(
            "flow_monitoring_hydraulic_verification_duration_seconds",
            "Time taken to verify hydraulic schedules",
            registry=self.registry,
        )

    def setup_metrics(self, *, service_name: str = "flow-monitoring", version: str = "1.0.0") -> None:
        self.service_info.info({"version": version, "service": service_name})


_METRIC_ATTRS = frozenset(
    {
        "service_info",
        "http_requests_total",
        "http_request_duration_seconds",
        "sensor_readings_total",
        "sensor_errors_total",
        "current_flow_rate",
        "total_volume",
        "water_level",
        "anomalies_detected_total",
        "model_predictions_total",
        "model_accuracy",
        "db_operations_total",
        "db_operation_duration_seconds",
        "gate_operations_counter",
        "gate_mode_gauge",
        "gate_opening_gauge",
        "hydraulic_solver_iterations",
        "hydraulic_verification_duration",
    }
)

_default_metrics: Optional[FlowMetrics] = None


def create_flow_metrics_registry() -> FlowMetrics:
    """Create a fresh isolated FlowMetrics bound to a new CollectorRegistry."""
    return FlowMetrics(registry=CollectorRegistry())


def get_default_metrics() -> FlowMetrics:
    """Lazily initialize standalone metrics on the global Prometheus REGISTRY."""
    global _default_metrics
    if _default_metrics is None:
        _default_metrics = FlowMetrics(registry=REGISTRY)
    return _default_metrics


def setup_metrics(metrics: Optional[FlowMetrics] = None) -> None:
    """Initialize service info metric on the provided or default FlowMetrics."""
    target = metrics if metrics is not None else get_default_metrics()
    target.setup_metrics()


def __getattr__(name: str) -> Any:
    if name in _METRIC_ATTRS:
        return getattr(get_default_metrics(), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "FlowMetrics",
    "create_flow_metrics_registry",
    "get_default_metrics",
    "setup_metrics",
]
