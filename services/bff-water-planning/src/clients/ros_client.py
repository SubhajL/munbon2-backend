"""Thin DI shim over water_planning_core.clients.ros_client."""

from __future__ import annotations

from typing import Any, Callable, Optional

import httpx
from water_planning_core.clients.ros_client import ROSClient as _CoreROSClient

from ..config import get_settings
from ..core import get_logger

logger = get_logger(__name__)


class ROSClient(_CoreROSClient):
    """BFF ROSClient bound to live service settings, httpx module, and optional client."""

    def __init__(
        self,
        *,
        base_url: Optional[str] = None,
        settings_getter: Optional[Callable[[], Any]] = None,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        super().__init__(
            base_url=base_url,
            settings_getter=settings_getter if callable(settings_getter) else get_settings,
            httpx_module_getter=lambda: httpx,
            http_client=http_client,
        )
        self.logger = logger.bind(client="ros")


__all__ = ["ROSClient"]
