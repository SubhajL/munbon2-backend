"""Thin DI shim over water_planning_core.services.priority_engine."""

from __future__ import annotations

from typing import Any, Callable, Optional

from water_planning_core.services.priority_engine import (
    PriorityEngine as _CorePriorityEngine,
)

from ..config import get_settings
from ..core import get_logger

logger = get_logger(__name__)


def _live_settings():
    return globals()["settings"] if "settings" in globals() else get_settings()


class PriorityEngine(_CorePriorityEngine):
    """ROS-GIS PriorityEngine bound to live service priority weights."""

    def __init__(
        self,
        *,
        settings_getter: Optional[Callable[[], Any]] = None,
    ) -> None:
        super().__init__(settings_getter=settings_getter or _live_settings)
        self.logger = logger.bind(service="priority_engine")


def __getattr__(name: str):
    if name == "settings":
        return get_settings()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["PriorityEngine"]
