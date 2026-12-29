"""Application-owned runtime container and lifecycle coordinator for BFF Water Planning."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

import httpx
from prometheus_client import CollectorRegistry

from .clients.awd_client import AWDControlClient
from .clients.flow_monitoring_client import FlowMonitoringClient
from .clients.gis_client import GISClient
from .clients.ros_client import ROSClient
from .clients.scheduler_client import SchedulerClient
from .clients.scheduler_principal_client import SchedulerPrincipalClient
from .clients.water_level_client import WaterLevelClient
from .clients.water_requirement_client import WaterRequirementClient
from .clients.weather_client import WeatherClient
from .config.redis import RedisConfig
from .config.settings import Settings, validate_bff_legacy_sync_url
from .core.logging import get_logger
from .core.metrics import BffMetrics
from .db.database_manager import DatabaseManager
from .services.awd_integration import AWDIntegrationService
from .services.cache_manager import CacheManager
from .services.daily_demand_calculator import DailyDemandCalculator
from .services.daily_demand_scheduler import DailyDemandScheduler
from .services.delivery_optimizer import DeliveryOptimizer
from .services.demand_aggregator import DemandAggregatorService
from .services.demand_event_publisher import DemandEventPublisher
from .services.feedback_manager import FeedbackService
from .services.integration_client import IntegrationClient
from .services.priority_engine import PriorityEngine
from .services.priority_resolution import PriorityResolutionService
from .services.query_optimizer import QueryOptimizer
from .services.ros_sync_service import RosSyncService
from .services.spatial_mapping import SpatialMappingService

logger = get_logger(__name__)


def _validate_gis_sync_url(raw_url: object) -> str:
    if not isinstance(raw_url, str) or any(
        ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw_url
    ):
        raise ValueError("External service URL for 'gis' is not configured")
    stripped = raw_url.strip()
    if not stripped:
        raise ValueError("External service URL for 'gis' is not configured")
    try:
        parsed = urlsplit(stripped)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("External service URL for 'gis' is not configured") from exc
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("External service URL for 'gis' is not configured")
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("External service URL for 'gis' is not configured")
    return stripped.rstrip("/")


class _UnconfiguredLegacyROSClient:
    """Fail-closed placeholder when ROS_UPSTREAM_URL is blank and sync is off."""

    base_url = ""

    def __init__(self, settings_getter: Callable[[], Settings], http_client: Optional[httpx.AsyncClient]) -> None:
        self._settings_getter = settings_getter
        self._http_client = http_client

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)

        async def _fail(*_args: Any, **_kwargs: Any) -> Any:
            resolved = _resolve_legacy_ros_base_url(self._settings_getter)
            if resolved is None:
                client = ROSClient(
                    settings_getter=self._settings_getter,
                    http_client=self._http_client,
                )
            else:
                client = ROSClient(
                    base_url=resolved,
                    settings_getter=self._settings_getter,
                    http_client=self._http_client,
                )
            return await getattr(client, name)(*_args, **_kwargs)

        return _fail


def _build_legacy_ros_client(
    settings_getter: Callable[[], Settings],
    http_client: Optional[httpx.AsyncClient],
) -> Any:
    cfg = settings_getter()
    if cfg.use_mock_server:
        return ROSClient(settings_getter=settings_getter, http_client=http_client)
    raw = (cfg.ros_upstream_url or "").strip()
    if not raw:
        return _UnconfiguredLegacyROSClient(settings_getter, http_client)
    return ROSClient(
        base_url=validate_bff_legacy_sync_url(raw),
        settings_getter=settings_getter,
        http_client=http_client,
    )


def _resolve_legacy_ros_base_url(
    settings_getter: Callable[[], Settings],
) -> Optional[str]:
    """Resolve explicit external legacy ROS base URL without falling back to internal ROS-GIS."""
    cfg = settings_getter()
    if cfg.use_mock_server:
        return None
    raw = (cfg.ros_upstream_url or "").strip()
    if not raw:
        raise ValueError(
            "ROS_UPSTREAM_URL must be explicitly configured for legacy ROS calls"
        )
    return validate_bff_legacy_sync_url(raw)


def validate_and_snapshot_bff_sync_urls(
    settings_getter: Callable[[], Settings],
) -> dict[str, str]:
    """Validate enablement & explicit legacy ROS/GIS URLs for one sync operation."""
    cfg = settings_getter()
    if not cfg.bff_legacy_sync_enabled:
        raise RuntimeError("Legacy ROS sync is disabled")
    raw_ros = (cfg.ros_upstream_url or "").strip()
    if not raw_ros:
        raise ValueError("ROS_UPSTREAM_URL must be explicitly configured for legacy ROS sync")
    ros_url = validate_bff_legacy_sync_url(raw_ros)
    gis_url = _validate_gis_sync_url(cfg.gis_service_url)
    return {"ros": ros_url, "gis": gis_url}


@dataclass(frozen=True)
class BffHttpClients:
    """Caller-owned borrowed HTTP clients (never closed by BFF)."""

    scheduler: Optional[httpx.AsyncClient] = None
    flow_monitoring: Optional[httpx.AsyncClient] = None
    ros: Optional[httpx.AsyncClient] = None
    gis: Optional[httpx.AsyncClient] = None
    awd: Optional[httpx.AsyncClient] = None
    weather: Optional[httpx.AsyncClient] = None
    sensor: Optional[httpx.AsyncClient] = None
    ros_upstream: Optional[httpx.AsyncClient] = None

    def readiness_mapping(self) -> dict[str, httpx.AsyncClient]:
        out: dict[str, httpx.AsyncClient] = {}
        for key in ("scheduler", "flow_monitoring", "ros"):
            client = getattr(self, key)
            if client is not None:
                out[key] = client
        return out


class BffRuntime:
    """Isolated per-application collaborator graph and serialized task coordinator."""

    def __init__(
        self,
        *,
        settings: Settings,
        settings_getter: Optional[Callable[[], Settings]] = None,
        http_clients: Optional[BffHttpClients] = None,
        metrics_registry: Optional[CollectorRegistry] = None,
        db_manager: Optional[DatabaseManager] = None,
        redis_client: Optional[Any] = None,
        cache_redis_client: Optional[Any] = None,
        cache_manager: Optional[CacheManager] = None,
        redis_config: Optional[RedisConfig] = None,
        ros_sync_service: Optional[RosSyncService] = None,
        daily_demand_scheduler: Optional[DailyDemandScheduler] = None,
    ) -> None:
        self.settings = settings
        self._settings_getter: Callable[[], Settings] = (
            settings_getter if callable(settings_getter) else (lambda: self.settings)
        )
        self.http_clients = http_clients if http_clients is not None else BffHttpClients()
        self.metrics_registry: CollectorRegistry = (
            metrics_registry if metrics_registry is not None else CollectorRegistry()
        )
        self.metrics = BffMetrics(registry=self.metrics_registry)
        self.metrics.setup_metrics(
            service_name=self.settings.service_name,
            version="2.0.0",
        )
        self._borrowed_redis_client = redis_client
        self._borrowed_cache_redis_client = cache_redis_client
        self.db_manager: DatabaseManager = (
            db_manager
            if db_manager is not None
            else DatabaseManager(
                settings_getter=self._settings_getter,
                redis_client=redis_client,
            )
        )
        self.cache_manager: CacheManager = (
            cache_manager
            if cache_manager is not None
            else CacheManager(
                settings_getter=self._settings_getter,
                redis_client=cache_redis_client,
            )
        )
        self.redis_config: RedisConfig = (
            redis_config
            if redis_config is not None
            else RedisConfig(
                settings_getter=self._settings_getter,
                redis_client=redis_client,
            )
        )
        self.demand_event_publisher = DemandEventPublisher(
            redis_config_obj=self.redis_config
        )

        # Dual-domain ROS separation: internal ROS-GIS vs external legacy ROS upstream.
        internal_http_map: dict[str, httpx.AsyncClient] = {}
        if self.http_clients.ros is not None:
            internal_http_map["ros"] = self.http_clients.ros
        if self.http_clients.gis is not None:
            internal_http_map["gis"] = self.http_clients.gis
        if self.http_clients.flow_monitoring is not None:
            internal_http_map["flow_monitoring"] = self.http_clients.flow_monitoring
        if self.http_clients.scheduler is not None:
            internal_http_map["scheduler"] = self.http_clients.scheduler
        self.internal_integration_client = IntegrationClient(
            settings_getter=self._settings_getter,
            http_clients=internal_http_map,
            ros_client_factory=lambda: ROSClient(
                settings_getter=self._settings_getter,
                http_client=self.http_clients.ros,
            ),
            gis_client_factory=lambda: GISClient(
                settings_getter=self._settings_getter,
                http_client=self.http_clients.gis,
            ),
        )

        legacy_http_map: dict[str, httpx.AsyncClient] = {}
        if self.http_clients.ros_upstream is not None:
            legacy_http_map["ros"] = self.http_clients.ros_upstream
        if self.http_clients.gis is not None:
            legacy_http_map["gis"] = self.http_clients.gis
        self.legacy_integration_client = IntegrationClient(
            settings_getter=self._settings_getter,
            http_clients=legacy_http_map,
            ros_client_factory=lambda: _build_legacy_ros_client(
                self._settings_getter, self.http_clients.ros_upstream
            ),
            gis_client_factory=lambda: GISClient(
                settings_getter=self._settings_getter,
                http_client=self.http_clients.gis,
            ),
        )

        self.spatial_mapping = SpatialMappingService(
            db_manager=self.db_manager,
            settings_getter=self._settings_getter,
        )
        self.query_optimizer = QueryOptimizer(
            db_manager=self.db_manager,
            cache=self.cache_manager,
            cache_manager_getter=self._ensure_cache_manager,
            cache_factory=lambda: self.cache_manager,
        )
        self.demand_aggregator = DemandAggregatorService(
            db_manager=self.db_manager,
            cache=self.cache_manager,
            integration_client=self.internal_integration_client,
            query_optimizer=self.query_optimizer,
            settings_getter=self._settings_getter,
            cache_manager_getter=self._ensure_cache_manager,
        )
        self.feedback_service = FeedbackService(
            db_manager=self.db_manager,
            integration_client=self.internal_integration_client,
        )
        self.priority_engine = PriorityEngine(settings_getter=self._settings_getter)
        self.delivery_optimizer = DeliveryOptimizer(
            db_manager=self.db_manager,
            settings_getter=self._settings_getter,
        )
        self.priority_resolution = PriorityResolutionService(
            db_manager=self.db_manager,
            optimizer=self.delivery_optimizer,
        )
        self.awd_client = AWDControlClient(
            http_client=self.http_clients.awd,
            settings_getter=self._settings_getter,
        )
        self.awd_integration = AWDIntegrationService(client=self.awd_client)
        self.weather_client = WeatherClient(
            http_client=self.http_clients.weather,
            settings_getter=self._settings_getter,
        )
        self.flow_monitoring_client = FlowMonitoringClient(
            http_client=self.http_clients.flow_monitoring,
            settings_getter=self._settings_getter,
        )
        self.water_requirement_client = WaterRequirementClient(
            http_client=self.http_clients.ros,
            settings_getter=self._settings_getter,
        )
        self.water_level_client = WaterLevelClient(
            db_manager=self.db_manager,
            http_client=self.http_clients.sensor,
            settings_getter=self._settings_getter,
        )
        self.scheduler_principal_client = SchedulerPrincipalClient(
            http_client=self.http_clients.scheduler,
            settings_getter=self._settings_getter,
        )
        self.scheduler_client = SchedulerClient(
            http_client=self.http_clients.scheduler,
            settings_getter=self._settings_getter,
        )
        self.ros_sync_service: RosSyncService = (
            ros_sync_service
            if ros_sync_service is not None
            else RosSyncService(
                integration_client_factory=lambda: self.legacy_integration_client,
                spatial_mapping_factory=lambda: self.spatial_mapping,
                sync_guard=lambda: validate_and_snapshot_bff_sync_urls(
                    self._settings_getter
                ),
            )
        )
        self._daily_demand_calculator: Optional[DailyDemandCalculator] = None
        self._daily_demand_scheduler: Optional[DailyDemandScheduler] = daily_demand_scheduler
        self._sync_lock = asyncio.Lock()
        self._sync_task: Optional[asyncio.Task[Any]] = None
        self._shutdown = False
        self._owned_http_client: Optional[httpx.AsyncClient] = None

    @property
    def daily_demand_calculator(self) -> DailyDemandCalculator:
        if self._daily_demand_calculator is None:
            self._daily_demand_calculator = DailyDemandCalculator(
                db_manager=self.db_manager,
                ros_client=_build_legacy_ros_client(
                    self._settings_getter, self.http_clients.ros_upstream
                ),
                gis_client=GISClient(
                    settings_getter=self._settings_getter,
                    http_client=self.http_clients.gis,
                ),
                water_level_client=self.water_level_client,
                awd_service=self.awd_integration,
                cache=self.cache_manager,
                settings_getter=self._settings_getter,
            )
        return self._daily_demand_calculator

    @property
    def daily_demand_scheduler(self) -> DailyDemandScheduler:
        if self._daily_demand_scheduler is None:
            self._daily_demand_scheduler = DailyDemandScheduler(
                db_manager=self.db_manager,
                calculator=self.daily_demand_calculator,
                publisher=self._publish_demand_update,
                settings_getter=self._settings_getter,
            )
        return self._daily_demand_scheduler

    def active_settings(self) -> Settings:
        return self._settings_getter()

    async def _ensure_cache_manager(self) -> CacheManager:
        if not getattr(self.cache_manager, "_connected", False):
            await self.cache_manager.connect()
        return self.cache_manager

    async def _publish_demand_update(self, **kwargs: Any) -> None:
        from .api.subscriptions import publish_demand_update

        await publish_demand_update(
            **kwargs,
            redis_url=self.active_settings().redis_url,
            redis_client=self._borrowed_redis_client,
        )

    async def start_sync(self) -> None:
        async with self._sync_lock:
            if self._shutdown:
                return
            validate_and_snapshot_bff_sync_urls(self._settings_getter)
            if self._sync_task is not None:
                if not self._sync_task.done():
                    return
                stale = self._sync_task
                self._sync_task = None
                if not stale.cancelled():
                    try:
                        stale.exception()
                    except Exception:
                        pass
                self.ros_sync_service.is_running = False
            self._sync_task = asyncio.create_task(
                self.ros_sync_service.start_periodic_sync()
            )

    async def stop_sync(self) -> None:
        async with self._sync_lock:
            self.ros_sync_service.stop_periodic_sync()
            task = self._sync_task
            self._sync_task = None
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception as exc:
                    logger.error(
                        "Periodic ROS sync task stopped with error",
                        error_type=type(exc).__name__,
                    )

    async def close_resources(self) -> None:
        """Stop background work and close owned resources independently."""
        self._shutdown = True
        try:
            await self.stop_sync()
        except Exception as exc:
            logger.error(
                "Failed to stop ROS sync service",
                error_type=type(exc).__name__,
            )
        if self._daily_demand_scheduler is not None:
            try:
                self._daily_demand_scheduler.stop_scheduler()
            except Exception as exc:
                logger.error(
                    "Failed to stop daily demand scheduler",
                    error_type=type(exc).__name__,
                )

        if self._owned_http_client is not None:
            owned = self._owned_http_client
            self._owned_http_client = None
            try:
                await owned.aclose()
            except Exception as exc:
                logger.error(
                    "Failed to close owned HTTP client",
                    error_type=type(exc).__name__,
                )

        for closer, label in (
            (self.awd_client.close, "awd_client"),
            (self.cache_manager.disconnect, "cache_manager"),
            (self.redis_config.disconnect, "redis_config"),
            (self.db_manager.close, "db_manager"),
        ):
            try:
                await closer()
            except Exception as exc:
                logger.error(
                    "Failed to close runtime resource",
                    resource=label,
                    error_type=type(exc).__name__,
                )


__all__ = [
    "BffHttpClients",
    "BffRuntime",
    "validate_and_snapshot_bff_sync_urls",
]
