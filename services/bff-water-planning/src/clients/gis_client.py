"""Thin DI shim over water_planning_core.clients.gis_client."""

from __future__ import annotations

from typing import Any, Callable, Optional

import httpx
from water_planning_core.clients.gis_client import GISClient as _CoreGISClient

from ..config import get_settings
from ..core import get_logger

logger = get_logger(__name__)


class GISClient(_CoreGISClient):
    """BFF GISClient bound to live service settings, httpx module, and optional client."""

    def __init__(
        self,
        *,
        settings_getter: Optional[Callable[[], Any]] = None,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        super().__init__(
            settings_getter=settings_getter if callable(settings_getter) else get_settings,
            httpx_module_getter=lambda: httpx,
            http_client=http_client,
        )
        self.logger = logger.bind(client="gis")


__all__ = ["GISClient"]
