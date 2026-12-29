"""Application-owned runtime container and serialized lifecycle coordination for ROS-GIS."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

import httpx
from prometheus_client import CollectorRegistry

from .clients.gis_client import GISClient
from .clients.ros_client import ROSClient
from .config.settings import Settings, validate_ros_legacy_sync_url
from .core.logging import get_logger
from .core.metrics import RosGisMetrics
from .db.database_manager import DatabaseManager
from .services.cache_manager import CacheManager
from .services.daily_requirement_job import DailyRequirementJob
from .services.demand_aggregator import DemandAggregatorService
from .services.feedback_manager import FeedbackService
from .services.integration_client import (
    ExternalServiceNotConfiguredError,
    IntegrationClient,
)
from .services.priority_engine import PriorityEngine
from .services.query_optimizer import QueryOptimizer
from .services.ros_sync_service import RosSyncService
from .services.spatial_mapping import SpatialMappingService

logger = get_logger(__name__)


def _validate_gis_sync_url(raw_url: object) -> str:
    if not isinstance(raw_url, str) or any(
        ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw_url
    ):
        raise ExternalServiceNotConfiguredError(
            "External service URL for 'gis' is not configured"
        )
    stripped = raw_url.strip()
    if not stripped:
        raise ExternalServiceNotConfiguredError(
            "External service URL for 'gis' is not configured"
        )
    try:
        parsed = urlsplit(stripped)
        port = parsed.port
    except ValueError as exc:
        raise ExternalServiceNotConfiguredError(
            "External service URL for 'gis' is not configured"
        ) from exc
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ExternalServiceNotConfiguredError(
            "External service URL for 'gis' is not configured"
        )
    if port is not None and not (1 <= port <= 65535):
        raise ExternalServiceNotConfiguredError(
            "External service URL for 'gis' is not configured"
        )
    return stripped.rstrip("/")


def validate_and_snapshot_sync_urls(
    settings_getter: Callable[[], Settings],
) -> dict[str, str]:
    """Atomically validate enablement and ROS/GIS endpoints for one sync operation."""
    cfg = settings_getter()
    if not cfg.ros_legacy_sync_enabled:
        raise ExternalServiceNotConfiguredError("Legacy ROS sync is disabled")
    try:
        validate_ros_legacy_sync_url(cfg.ros_service_url)
    except ValueError as exc:
        raise ExternalServiceNotConfiguredError(
            "Legacy ROS sync is not configured"
        ) from exc
    gis_url = _validate_gis_sync_url(cfg.gis_service_url)
    return {"ros": cfg.ros_service_url.strip().rstrip("/"), "gis": gis_url}


@dataclass(frozen=True)
class RosGisHttpClients:
    """Caller-owned borrowed HTTP clients (never closed by ROS-GIS)."""

    scheduler: Optional[httpx.AsyncClient] = None
    flow_monitoring: Optional[httpx.AsyncClient] = None
    ros: Optional[httpx.AsyncClient] = None
    gis: Optional[httpx.AsyncClient] = None
    weather: Optional[httpx.AsyncClient] = None

    def as_mapping(self) -> dict[str, httpx.AsyncClient]:
        out: dict[str, httpx.AsyncClient] = {}
        for key in ("scheduler", "flow_monitoring", "ros", "gis", "weather"):
            client = getattr(self, key)
            if client is not None:
                out[key] = client
        return out


class RosGisRuntime:
    """Isolated per-application collaborator graph and task coordinator."""

    def __init__(
        self,
        *,
        settings: Settings,
        settings_getter: Optional[Callable[[], Settings]] = None,
        http_clients: Optional[RosGisHttpClients] = None,
        metrics_registry: Optional[CollectorRegistry] = None,
        db_manager: Optional[DatabaseManager] = None,
        ros_sync_service: Optional[RosSyncService] = None,
    ) -> None:
        self.settings = settings
        self._settings_getter: Callable[[], Settings] = (
            settings_getter if callable(settings_getter) else (lambda: self.settings)
        )
        self.http_clients = http_clients if http_clients is not None else RosGisHttpClients()
        self.metrics_registry: CollectorRegistry = (
            metrics_registry if metrics_registry is not None else CollectorRegistry()
        )
        self.metrics = RosGisMetrics(registry=self.metrics_registry)
        self.metrics.setup_metrics(
            service_name=self.settings.service_name,
            version="1.0.0",
        )
        self.db_manager: DatabaseManager = (
            db_manager
            if db_manager is not None
            else DatabaseManager(settings_getter=self._settings_getter)
        )
        self.cache_manager: CacheManager = CacheManager(
            settings_getter=self._settings_getter
        )
        self._borrowed_map = self.http_clients.as_mapping()
        self.integration_client: IntegrationClient = IntegrationClient(
            settings_getter=self._settings_getter,
            http_clients=self._borrowed_map,
            ros_client_factory=lambda: ROSClient(
                settings_getter=self._settings_getter,
                http_client=self._borrowed_map.get("ros"),
            ),
            gis_client_factory=lambda: GISClient(
                settings_getter=self._settings_getter,
                http_client=self._borrowed_map.get("gis"),
            ),
        )
        self.ros_sync_service: RosSyncService = (
            ros_sync_service
            if ros_sync_service is not None
            else RosSyncService(
                integration_client=self.integration_client,
                spatial_mapping_factory=self.make_spatial_mapping_service,
                sync_guard=lambda: validate_and_snapshot_sync_urls(
                    self._settings_getter
                ),
            )
        )
        self.daily_requirement_job: Optional[DailyRequirementJob] = None
        self.sync_task: Optional[asyncio.Task[Any]] = None
        self._sync_lock = asyncio.Lock()

    def active_settings(self) -> Settings:
        return self._settings_getter()

    def make_spatial_mapping_service(self) -> SpatialMappingService:
        return SpatialMappingService(
            db_manager=self.db_manager,
            settings_getter=self._settings_getter,
        )

    def make_feedback_service(self) -> FeedbackService:
        return FeedbackService(
            db_manager=self.db_manager,
            integration_client=self.integration_client,
        )

    def make_priority_engine(self) -> PriorityEngine:
        return PriorityEngine(settings_getter=self._settings_getter)

    def make_query_optimizer(self) -> QueryOptimizer:
        return QueryOptimizer(
            db_manager=self.db_manager,
            cache=self.cache_manager,
            cache_factory=lambda: self.cache_manager,
        )

    def make_demand_aggregator_service(self) -> DemandAggregatorService:
        async def _get_cache() -> CacheManager:
            if not self.cache_manager._connected:
                await self.cache_manager.connect()
            return self.cache_manager

        return DemandAggregatorService(
            db_manager=self.db_manager,
            settings_getter=self._settings_getter,
            cache_manager_getter=_get_cache,
            integration_client=self.integration_client,
            query_optimizer=self.make_query_optimizer(),
        )

    def _clear_finished_sync_task(self) -> None:
        task = self.sync_task
        if task is not None and task.done():
            if not task.cancelled():
                exc = task.exception()
                if exc is not None:
                    logger.error(
                        "ROS sync background task exited with error",
                        error_type=type(exc).__name__,
                    )
            self.sync_task = None
            self.ros_sync_service.is_running = False

    async def start_sync(self) -> dict[str, str]:
        """Serialize periodic ROS sync startup and record task identity before yielding."""
        async with self._sync_lock:
            self._clear_finished_sync_task()
            if self.sync_task is not None or self.ros_sync_service.is_running:
                return {
                    "status": "already_running",
                    "message": "Sync service is already running",
                }
            # Validate ROS URL configuration before spawning background task.
            cfg = self.active_settings()
            validate_ros_legacy_sync_url(cfg.ros_service_url)
            self.sync_task = asyncio.create_task(
                self.ros_sync_service.start_periodic_sync()
            )
            return {"status": "started", "message": "Periodic sync service started"}

    async def stop_sync(self) -> dict[str, str]:
        """Serialize stop, cancel sleeping sync task, await completion, and reset state."""
        async with self._sync_lock:
            self.ros_sync_service.stop_periodic_sync()
            task = self.sync_task
            if task is not None:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception as exc:
                    logger.error(
                        "ROS sync task failed during shutdown",
                        error_type=type(exc).__name__,
                    )
                self.sync_task = None
            self.ros_sync_service.is_running = False
            return {"status": "stopped", "message": "Periodic sync service stopped"}

    async def close_resources(self) -> None:
        """Independently stop background work and close all runtime-owned handles."""
        if self.daily_requirement_job is not None:
            try:
                await self.daily_requirement_job.stop()
            except Exception as exc:
                logger.error(
                    "Failed stopping daily requirement job",
                    error_type=type(exc).__name__,
                )
        try:
            await self.stop_sync()
        except Exception as exc:
            logger.error(
                "Failed stopping ROS sync task",
                error_type=type(exc).__name__,
            )
        if getattr(self.cache_manager, "redis_client", None) is not None:
            try:
                await self.cache_manager.redis_client.close()
            except Exception as exc:
                logger.warning(
                    "Failed closing cache manager Redis client",
                    error_type=type(exc).__name__,
                )
            finally:
                self.cache_manager.redis_client = None
                self.cache_manager._connected = False
        try:
            await self.db_manager.close()
        except Exception as exc:
            logger.error(
                "Failed closing database manager",
                error_type=type(exc).__name__,
            )
