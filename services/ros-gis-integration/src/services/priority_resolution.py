"""Thin DI shim over water_planning_core.services.priority_resolution."""

from __future__ import annotations

from typing import Any, Optional

from water_planning_core.services.priority_resolution import (
    PriorityFactor,
    PriorityResolutionService as _CorePriorityResolutionService,
)

from ..core import get_logger
from ..db import DatabaseManager
from .delivery_optimizer import DeliveryOptimizer

logger = get_logger(__name__)


class PriorityResolutionService(_CorePriorityResolutionService):
    """ROS-GIS PriorityResolutionService bound to service-local DatabaseManager and optimizer."""

    def __init__(
        self,
        *,
        db_manager: Optional[Any] = None,
        optimizer: Optional[Any] = None,
    ) -> None:
        super().__init__(
            db_manager=db_manager,
            db_manager_factory=(None if db_manager is not None else lambda: DatabaseManager()),
            optimizer=optimizer,
            optimizer_factory=(None if optimizer is not None else lambda: DeliveryOptimizer()),
        )
        self.logger = logger.bind(service="priority_resolution")


__all__ = ["PriorityFactor", "PriorityResolutionService"]
