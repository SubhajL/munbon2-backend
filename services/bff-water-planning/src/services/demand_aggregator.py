"""Thin DI shim over water_planning_core.services.demand_aggregator."""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Optional

from water_planning_core.services.demand_aggregator import (
    DemandAggregatorService as _CoreDemandAggregatorService,
)

from ..config import get_settings
from ..core import get_logger
from .cache_manager import get_cache_manager
from .integration_client import IntegrationClient
from .query_optimizer import QueryOptimizer

logger = get_logger(__name__)


class DemandAggregatorService(_CoreDemandAggregatorService):
    """BFF DemandAggregatorService bound to service-local or injected collaborators."""

    def __init__(
        self,
        db_manager: Optional[Any] = None,
        *,
        cache: Optional[Any] = None,
        integration_client: Optional[Any] = None,
        query_optimizer: Optional[Any] = None,
        settings_getter: Optional[Callable[[], Any]] = None,
        cache_manager_getter: Optional[Callable[[], Awaitable[Any]]] = None,
    ) -> None:
        active_getter = settings_getter if callable(settings_getter) else get_settings
        super().__init__(
            db_manager=db_manager,
            cache=cache,
            integration_client=integration_client,
            query_optimizer=query_optimizer,
            settings_getter=active_getter,
            cache_manager_getter=cache_manager_getter
            if callable(cache_manager_getter)
            else get_cache_manager,
            integration_client_factory=lambda: IntegrationClient(settings_getter=active_getter),
            query_optimizer_factory=lambda mgr: QueryOptimizer(db_manager=mgr, cache=cache),
        )
        self.logger = logger.bind(service="demand_aggregator")


__all__ = ["DemandAggregatorService"]
