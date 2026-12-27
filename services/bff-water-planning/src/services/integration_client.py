"""Thin DI shim over water_planning_core.clients.integration_client."""

from __future__ import annotations

from typing import Any, Callable, Mapping, Optional

import httpx
from water_planning_core.services.integration_client import (
    IntegrationClient as _CoreIntegrationClient,
    _FLOW_INTERNAL_HEADER,
)

from ..clients import GISClient, ROSClient
from ..config import get_settings
from ..core import get_logger

logger = get_logger(__name__)


class IntegrationClient(_CoreIntegrationClient):
    """BFF IntegrationClient bound to live settings, httpx, and optional borrowed clients."""

    def __init__(
        self,
        *,
        settings_getter: Optional[Callable[[], Any]] = None,
        http_clients: Optional[Mapping[str, httpx.AsyncClient]] = None,
        ros_client_factory: Optional[Callable[[], ROSClient]] = None,
        gis_client_factory: Optional[Callable[[], GISClient]] = None,
    ) -> None:
        active_getter = settings_getter if callable(settings_getter) else get_settings
        super().__init__(
            settings_getter=active_getter,
            httpx_module_getter=lambda: httpx,
            http_clients=http_clients,
            ros_client_factory=ros_client_factory
            if callable(ros_client_factory)
            else (lambda: ROSClient(settings_getter=active_getter)),
            gis_client_factory=gis_client_factory
            if callable(gis_client_factory)
            else (lambda: GISClient(settings_getter=active_getter)),
        )
        self.logger = logger.bind(service="integration_client")


__all__ = ["IntegrationClient", "_FLOW_INTERNAL_HEADER"]
