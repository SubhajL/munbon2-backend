"""Thin DI shim over water_planning_core.clients.gis_client."""

from __future__ import annotations

from typing import Any, Callable, Optional

import httpx
from water_planning_core.clients.gis_client import GISClient as _CoreGISClient

from ..config import get_settings
from ..core import get_logger

logger = get_logger(__name__)


def _live_settings():
    return globals()["settings"] if "settings" in globals() else get_settings()


class GISClient(_CoreGISClient):
    """ROS-GIS GISClient bound to live service settings and httpx module."""

    def __init__(
        self,
        *,
        settings_getter: Optional[Callable[[], Any]] = None,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        super().__init__(
            settings_getter=settings_getter or _live_settings,
            httpx_module_getter=lambda: httpx,
            http_client=http_client,
        )
        self.logger = logger.bind(client="gis")


def __getattr__(name: str):
    if name == "settings":
        return get_settings()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["GISClient"]
