"""Thin DI shim over water_planning_core.services.feedback_manager."""

from __future__ import annotations

from typing import Any, Callable, Optional

from water_planning_core.services.feedback_manager import (
    FeedbackService as _CoreFeedbackService,
)

from ..core import get_logger
from ..db import DatabaseManager
from .integration_client import IntegrationClient

logger = get_logger(__name__)


class FeedbackService(_CoreFeedbackService):
    """BFF FeedbackService bound to service-local or injected collaborators."""

    def __init__(
        self,
        *,
        db_manager: Optional[Any] = None,
        integration_client: Optional[Any] = None,
        db_manager_factory: Optional[Callable[[], Any]] = None,
        integration_client_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        super().__init__(
            db_manager_factory=(lambda: db_manager)
            if db_manager is not None
            else (db_manager_factory or DatabaseManager),
            integration_client_factory=(lambda: integration_client)
            if integration_client is not None
            else (integration_client_factory or IntegrationClient),
        )
        self.logger = logger.bind(service="feedback_manager")


__all__ = ["FeedbackService"]
