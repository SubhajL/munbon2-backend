"""Thin DI shim over water_planning_core.services.priority_engine."""

from __future__ import annotations

from water_planning_core.services.priority_engine import (
    PriorityEngine as _CorePriorityEngine,
)

from config import settings
from core import get_logger

logger = get_logger(__name__)


class PriorityEngine(_CorePriorityEngine):
    """ROS-GIS PriorityEngine bound to live service priority weights."""

    def __init__(self) -> None:
        super().__init__(settings_getter=lambda: settings)
        self.logger = logger.bind(service="priority_engine")


__all__ = ["PriorityEngine"]
