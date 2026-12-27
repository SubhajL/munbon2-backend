"""Thin DI shim over water_planning_core.clients.scheduler_principal_client."""

from __future__ import annotations

from typing import Optional

import httpx
from water_planning_core.clients.scheduler_principal_client import (
    SchedulerPrincipalAuthError,
    SchedulerPrincipalClient as _CoreSchedulerPrincipalClient,
    SchedulerPrincipalContractError,
    SchedulerPrincipalError,
    SchedulerPrincipalUnavailableError,
    _safe_detail,
)

from ..config import get_settings


def _live_settings():
    return globals()["settings"] if "settings" in globals() else get_settings()


class SchedulerPrincipalClient(_CoreSchedulerPrincipalClient):
    """ROS-GIS SchedulerPrincipalClient bound to live service settings and httpx module."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        *,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        super().__init__(
            base_url=base_url,
            transport=transport,
            http_client=http_client,
            settings_getter=_live_settings,
            httpx_module_getter=lambda: httpx,
        )


def __getattr__(name: str):
    if name == "settings":
        return get_settings()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "SchedulerPrincipalAuthError",
    "SchedulerPrincipalClient",
    "SchedulerPrincipalContractError",
    "SchedulerPrincipalError",
    "SchedulerPrincipalUnavailableError",
    "_safe_detail",
]
