"""Thin DI shim over water_planning_core.clients.gis_client."""

from __future__ import annotations

import httpx
from water_planning_core.clients.gis_client import GISClient as _CoreGISClient

from config import settings
from core import get_logger

logger = get_logger(__name__)


class GISClient(_CoreGISClient):
    """ROS-GIS GISClient bound to live service settings and httpx module."""

    def __init__(self) -> None:
        super().__init__(
            settings_getter=lambda: settings,
            httpx_module_getter=lambda: httpx,
        )
        self.logger = logger.bind(client="gis")


__all__ = ["GISClient"]
