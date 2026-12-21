"""Thin DI shim over water_planning_core.services.demand_aggregator."""

from __future__ import annotations

from typing import Any, Optional

from water_planning_core.services.demand_aggregator import (
    DemandAggregatorService as _CoreDemandAggregatorService,
)

from config import settings
from core import get_logger
from services.cache_manager import get_cache_manager
from services.integration_client import IntegrationClient
from services.query_optimizer import QueryOptimizer

logger = get_logger(__name__)


class DemandAggregatorService(_CoreDemandAggregatorService):
    """ROS-GIS DemandAggregatorService bound to service-local collaborators."""

    def __init__(self, db_manager: Optional[Any] = None) -> None:
        super().__init__(
            db_manager=db_manager,
            settings_getter=lambda: settings,
            cache_manager_getter=lambda: get_cache_manager(),
            integration_client_factory=lambda: IntegrationClient(),
            query_optimizer_factory=lambda mgr: QueryOptimizer(db_manager=mgr),
        )
        self.logger = logger.bind(service="demand_aggregator")


__all__ = ["DemandAggregatorService"]
