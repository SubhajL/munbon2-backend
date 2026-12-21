"""Thin DI shim over water_planning_core.services.integration_client."""

from __future__ import annotations

import httpx
from water_planning_core.services.integration_client import (
    IntegrationClient as _CoreIntegrationClient,
    _FLOW_INTERNAL_HEADER,
)

from clients import GISClient, ROSClient
from config import settings
from core import get_logger

logger = get_logger(__name__)


class IntegrationClient(_CoreIntegrationClient):
    """ROS-GIS IntegrationClient bound to live service settings, httpx, and clients."""

    def __init__(self) -> None:
        super().__init__(
            settings_getter=lambda: settings,
            httpx_module_getter=lambda: httpx,
            ros_client_factory=lambda: ROSClient(),
            gis_client_factory=lambda: GISClient(),
        )
        self.logger = logger.bind(service="integration_client")


__all__ = ["IntegrationClient", "_FLOW_INTERNAL_HEADER"]
