"""Thin DI shim over water_planning_core.services.feedback_manager."""

from __future__ import annotations

from typing import Any, Optional

from water_planning_core.services.feedback_manager import (
    FeedbackService as _CoreFeedbackService,
)

from ..core import get_logger
from ..db import DatabaseManager
from .integration_client import IntegrationClient

logger = get_logger(__name__)


class FeedbackService(_CoreFeedbackService):
    """ROS-GIS FeedbackService bound to service-local DatabaseManager and IntegrationClient."""

    def __init__(
        self,
        *,
        db_manager: Optional[Any] = None,
        integration_client: Optional[Any] = None,
    ) -> None:
        super().__init__(
            db_manager=db_manager,
            db_manager_factory=(None if db_manager is not None else lambda: DatabaseManager()),
            integration_client=integration_client,
            integration_client_factory=(
                None if integration_client is not None else lambda: IntegrationClient()
            ),
        )
        self.logger = logger.bind(service="feedback_manager")


__all__ = ["FeedbackService"]
