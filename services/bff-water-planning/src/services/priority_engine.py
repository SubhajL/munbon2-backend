"""Thin DI shim over water_planning_core.services.priority_engine."""

from __future__ import annotations

from typing import Any, Callable, Optional

from water_planning_core.services.priority_engine import (
    PriorityEngine as _CorePriorityEngine,
)

from ..config import get_settings
from ..core import get_logger

logger = get_logger(__name__)


class PriorityEngine(_CorePriorityEngine):
    """BFF PriorityEngine bound to live service priority weights."""

    def __init__(self, *, settings_getter: Optional[Callable[[], Any]] = None) -> None:
        super().__init__(
            settings_getter=settings_getter if callable(settings_getter) else get_settings
        )
        self.logger = logger.bind(service="priority_engine")


__all__ = ["PriorityEngine"]
