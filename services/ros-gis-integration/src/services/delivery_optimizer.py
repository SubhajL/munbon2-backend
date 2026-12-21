"""Thin DI shim over water_planning_core.services.delivery_optimizer."""

from __future__ import annotations

from water_planning_core.services.delivery_optimizer import (
    DeliveryOptimizer as _CoreDeliveryOptimizer,
    Edge,
    Node,
    nx,
)

from config import settings
from core import get_logger
from db import DatabaseManager

logger = get_logger(__name__)


class DeliveryOptimizer(_CoreDeliveryOptimizer):
    """ROS-GIS DeliveryOptimizer bound to live DatabaseManager and settings."""

    def __init__(self) -> None:
        super().__init__(
            db_manager_factory=lambda: DatabaseManager(),
            settings_getter=lambda: settings,
        )
        self.logger = logger.bind(service="delivery_optimizer")


__all__ = ["DeliveryOptimizer", "Edge", "Node", "nx"]
