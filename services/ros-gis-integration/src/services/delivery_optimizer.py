"""Thin DI shim over water_planning_core.services.delivery_optimizer."""

from __future__ import annotations

from typing import Any, Callable, Optional

from water_planning_core.services.delivery_optimizer import (
    DeliveryOptimizer as _CoreDeliveryOptimizer,
    Edge,
    Node,
    nx,
)

from ..config import get_settings
from ..core import get_logger
from ..db import DatabaseManager

logger = get_logger(__name__)


def _live_settings():
    return globals()["settings"] if "settings" in globals() else get_settings()


class DeliveryOptimizer(_CoreDeliveryOptimizer):
    """ROS-GIS DeliveryOptimizer bound to live DatabaseManager and settings."""

    def __init__(
        self,
        *,
        db_manager: Optional[Any] = None,
        settings_getter: Optional[Callable[[], Any]] = None,
    ) -> None:
        super().__init__(
            db_manager=db_manager,
            db_manager_factory=(None if db_manager is not None else lambda: DatabaseManager()),
            settings_getter=settings_getter or _live_settings,
        )
        self.logger = logger.bind(service="delivery_optimizer")


def __getattr__(name: str):
    if name == "settings":
        return get_settings()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["DeliveryOptimizer", "Edge", "Node", "nx"]
