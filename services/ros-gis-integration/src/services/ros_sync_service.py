"""Thin DI shim over water_planning_core.services.ros_sync_service."""

from __future__ import annotations

import httpx
from water_planning_core.services.ros_sync_service import (
    RosSyncService as _CoreRosSyncService,
)

from core import get_logger
from services import spatial_mapping as _spatial_mapping_mod
from services.integration_client import IntegrationClient
from services.spatial_mapping import SpatialMappingService

logger = get_logger(__name__)
_DEFAULT_SPATIAL_MAPPING_CLS = SpatialMappingService


class RosSyncService(_CoreRosSyncService):
    """ROS-GIS RosSyncService bound to service-local IntegrationClient and SpatialMappingService."""

    def __init__(self) -> None:
        super().__init__(
            integration_client_factory=lambda: IntegrationClient(),
            spatial_mapping_factory=lambda: (
                SpatialMappingService
                if SpatialMappingService is not _DEFAULT_SPATIAL_MAPPING_CLS
                else _spatial_mapping_mod.SpatialMappingService
            )(),
            httpx_module_getter=lambda: httpx,
        )
        self.logger = logger.bind(service="ros_sync")


__all__ = ["RosSyncService"]
