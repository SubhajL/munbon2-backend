"""Thin DI shim over water_planning_core.services.feedback_manager."""

from __future__ import annotations

from water_planning_core.services.feedback_manager import (
    FeedbackService as _CoreFeedbackService,
)

from core import get_logger
from db import DatabaseManager
from services.integration_client import IntegrationClient

logger = get_logger(__name__)


class FeedbackService(_CoreFeedbackService):
    """ROS-GIS FeedbackService bound to service-local DatabaseManager and IntegrationClient."""

    def __init__(self) -> None:
        super().__init__(
            db_manager_factory=lambda: DatabaseManager(),
            integration_client_factory=lambda: IntegrationClient(),
        )
        self.logger = logger.bind(service="feedback_manager")


__all__ = ["FeedbackService"]
