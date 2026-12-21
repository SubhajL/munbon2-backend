"""Thin DI shim over water_planning_core.services.priority_resolution."""

from __future__ import annotations

from water_planning_core.services.priority_resolution import (
    PriorityFactor,
    PriorityResolutionService as _CorePriorityResolutionService,
)

from core import get_logger
from db import DatabaseManager
from services.delivery_optimizer import DeliveryOptimizer

logger = get_logger(__name__)


class PriorityResolutionService(_CorePriorityResolutionService):
    """ROS-GIS PriorityResolutionService bound to service-local DatabaseManager and optimizer."""

    def __init__(self) -> None:
        super().__init__(
            db_manager_factory=lambda: DatabaseManager(),
            optimizer_factory=lambda: DeliveryOptimizer(),
        )
        self.logger = logger.bind(service="priority_resolution")


__all__ = ["PriorityFactor", "PriorityResolutionService"]
