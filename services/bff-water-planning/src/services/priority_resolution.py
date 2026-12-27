"""Thin DI shim over water_planning_core.services.priority_resolution."""

from __future__ import annotations

from typing import Any, Callable, Optional

from water_planning_core.services.priority_resolution import (
    PriorityFactor,
    PriorityResolutionService as _CorePriorityResolutionService,
)

from ..core import get_logger
from ..db import DatabaseManager
from .delivery_optimizer import DeliveryOptimizer

logger = get_logger(__name__)


class PriorityResolutionService(_CorePriorityResolutionService):
    """BFF PriorityResolutionService bound to service-local or injected collaborators."""

    def __init__(
        self,
        *,
        db_manager: Optional[Any] = None,
        optimizer: Optional[Any] = None,
        optimizer_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        super().__init__(
            db_manager_factory=(lambda: db_manager)
            if db_manager is not None
            else DatabaseManager,
            optimizer_factory=(lambda: optimizer)
            if optimizer is not None
            else (optimizer_factory or DeliveryOptimizer),
        )
        self.logger = logger.bind(service="priority_resolution")


__all__ = ["PriorityFactor", "PriorityResolutionService"]
