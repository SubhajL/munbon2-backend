"""Thin DI shim over water_planning_core.services.demand_aggregator."""

from __future__ import annotations

from typing import Any, Callable, Optional

from water_planning_core.services.demand_aggregator import (
    DemandAggregatorService as _CoreDemandAggregatorService,
)

from ..config import get_settings
from ..core import get_logger
from .cache_manager import get_cache_manager
from .integration_client import IntegrationClient
from .query_optimizer import QueryOptimizer

logger = get_logger(__name__)


def _live_settings():
    return globals()["settings"] if "settings" in globals() else get_settings()


class DemandAggregatorService(_CoreDemandAggregatorService):
    """ROS-GIS DemandAggregatorService bound to service-local collaborators."""

    def __init__(
        self,
        db_manager: Optional[Any] = None,
        *,
        settings_getter: Optional[Callable[[], Any]] = None,
        cache_manager_getter: Optional[Callable[[], Any]] = None,
        integration_client: Optional[Any] = None,
        query_optimizer: Optional[Any] = None,
    ) -> None:
        super().__init__(
            db_manager=db_manager,
            settings_getter=settings_getter or _live_settings,
            cache_manager_getter=cache_manager_getter or (lambda: get_cache_manager()),
            integration_client=integration_client,
            integration_client_factory=(
                None if integration_client is not None else lambda: IntegrationClient()
            ),
            query_optimizer=query_optimizer,
            query_optimizer_factory=(
                None if query_optimizer is not None else lambda mgr: QueryOptimizer(db_manager=mgr)
            ),
        )
        self.logger = logger.bind(service="demand_aggregator")


def __getattr__(name: str):
    if name == "settings":
        return get_settings()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["DemandAggregatorService"]
