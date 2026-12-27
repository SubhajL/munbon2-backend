"""Thin DI shim over water_planning_core.services.spatial_mapping."""

from __future__ import annotations

from typing import Any, Callable, Optional

from water_planning_core.services.spatial_mapping import (
    SpatialMappingService as _CoreSpatialMappingService,
)

from ..config import get_settings
from ..core import get_logger
from ..db import DatabaseManager

logger = get_logger(__name__)


class SpatialMappingService(_CoreSpatialMappingService):
    """BFF SpatialMappingService bound to live DatabaseManager and settings."""

    def __init__(
        self,
        *,
        db_manager: Optional[Any] = None,
        settings_getter: Optional[Callable[[], Any]] = None,
    ) -> None:
        active_getter = settings_getter if callable(settings_getter) else get_settings
        super().__init__(
            db_manager_factory=(lambda: db_manager)
            if db_manager is not None
            else (lambda: DatabaseManager(settings_getter=active_getter)),
            settings_getter=active_getter,
        )
        self.logger = logger.bind(service="spatial_mapping")


__all__ = ["SpatialMappingService"]
