"""Thin DI shim over water_planning_core.services.spatial_mapping."""

from __future__ import annotations

from water_planning_core.services.spatial_mapping import (
    SpatialMappingService as _CoreSpatialMappingService,
)

from config import settings
from core import get_logger
from db import DatabaseManager

logger = get_logger(__name__)


class SpatialMappingService(_CoreSpatialMappingService):
    """ROS-GIS SpatialMappingService bound to live DatabaseManager and settings."""

    def __init__(self) -> None:
        super().__init__(
            db_manager_factory=lambda: DatabaseManager(),
            settings_getter=lambda: settings,
        )
        self.logger = logger.bind(service="spatial_mapping")


__all__ = ["SpatialMappingService"]
