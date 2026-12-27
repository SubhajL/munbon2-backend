"""Thin DI shim over water_planning_core.services.integration_client."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Callable, Optional

import httpx
from water_planning_core.services.integration_client import (
    ExternalServiceNotConfiguredError,
    IntegrationClient as _CoreIntegrationClient,
    _FLOW_INTERNAL_HEADER,
)

from ..clients import GISClient, ROSClient
from ..config import get_settings
from ..core import get_logger

logger = get_logger(__name__)


def _live_settings():
    return globals()["settings"] if "settings" in globals() else get_settings()


class IntegrationClient(_CoreIntegrationClient):
    """ROS-GIS IntegrationClient bound to live service settings, httpx, and clients."""

    def __init__(
        self,
        *,
        settings_getter: Optional[Callable[[], Any]] = None,
        http_clients: Optional[Mapping[str, httpx.AsyncClient]] = None,
        ros_client_factory: Optional[Callable[[], ROSClient]] = None,
        gis_client_factory: Optional[Callable[[], GISClient]] = None,
    ) -> None:
        getter = settings_getter or _live_settings
        borrowed = dict(http_clients) if http_clients is not None else {}
        super().__init__(
            settings_getter=getter,
            httpx_module_getter=lambda: httpx,
            http_clients=borrowed,
            ros_client_factory=ros_client_factory or (lambda: ROSClient(settings_getter=getter, http_client=borrowed.get("ros"))),
            gis_client_factory=gis_client_factory or (lambda: GISClient(settings_getter=getter, http_client=borrowed.get("gis"))),
        )
        self.logger = logger.bind(service="integration_client")


def __getattr__(name: str):
    if name == "settings":
        return get_settings()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["ExternalServiceNotConfiguredError", "IntegrationClient", "_FLOW_INTERNAL_HEADER"]
