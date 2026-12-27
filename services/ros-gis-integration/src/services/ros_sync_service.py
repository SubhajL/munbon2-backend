"""Thin DI shim over water_planning_core.services.ros_sync_service."""

from __future__ import annotations

from typing import Any, Callable, Optional

import httpx
from water_planning_core.services.ros_sync_service import (
    RosSyncService as _CoreRosSyncService,
)

from ..core import get_logger
from . import spatial_mapping as _spatial_mapping_mod
from .integration_client import IntegrationClient
from .spatial_mapping import SpatialMappingService

logger = get_logger(__name__)
_DEFAULT_SPATIAL_MAPPING_CLS = SpatialMappingService


class RosSyncService(_CoreRosSyncService):
    """ROS-GIS RosSyncService bound to service-local IntegrationClient and SpatialMappingService."""

    def __init__(
        self,
        *,
        integration_client: Optional[Any] = None,
        spatial_mapping_factory: Optional[Callable[[], Any]] = None,
        sync_guard: Optional[Callable[[], Any]] = None,
    ) -> None:
        super().__init__(
            integration_client=integration_client,
            integration_client_factory=(
                None if integration_client is not None else lambda: IntegrationClient()
            ),
            spatial_mapping_factory=spatial_mapping_factory
            or (
                lambda: (
                    SpatialMappingService
                    if SpatialMappingService is not _DEFAULT_SPATIAL_MAPPING_CLS
                    else _spatial_mapping_mod.SpatialMappingService
                )()
            ),
            httpx_module_getter=lambda: httpx,
            sync_guard=sync_guard,
        )
        self.logger = logger.bind(service="ros_sync")


__all__ = ["RosSyncService"]
