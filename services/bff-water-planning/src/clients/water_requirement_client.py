"""Canonical water-requirement client (injectable borrowed HTTP client)."""

from __future__ import annotations

from datetime import date
from typing import Any, Callable, Optional
from urllib.parse import quote

import httpx

from ..config import get_settings
from ..core import get_logger

logger = get_logger(__name__)


class WaterRequirementClientError(RuntimeError):
    pass


class WaterRequirementClient:
    def __init__(
        self,
        base_url: str | None = None,
        *,
        http_client: Optional[httpx.AsyncClient] = None,
        settings_getter: Optional[Callable[[], Any]] = None,
    ) -> None:
        self._base_url_override = base_url.rstrip("/") if base_url is not None else None
        self._http_client = http_client
        self._settings_getter = settings_getter if callable(settings_getter) else get_settings
        self.timeout = httpx.Timeout(30.0, connect=5.0)

    @property
    def base_url(self) -> str:
        if self._base_url_override is not None:
            return self._base_url_override
        return str(self._settings_getter().ros_service_url).rstrip("/")

    async def _get(self, path: str, params: dict) -> dict:
        url = f"{self.base_url}{path}"
        try:
            if self._http_client is not None:
                response = await self._http_client.get(
                    url, params=params, timeout=self.timeout
                )
            else:
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    response = await client.get(url, params=params)
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.error(
                "Canonical water requirement request failed",
                path=path,
                error_type=type(exc).__name__,
            )
            raise WaterRequirementClientError(
                "canonical water requirement request failed"
            ) from exc
        if not isinstance(payload, dict):
            raise WaterRequirementClientError(
                "canonical water requirement response must be an object"
            )
        return payload

    async def get_daily_requirements(self, service_date: date, zone: int) -> dict:
        return await self._get(
            "/api/v1/water-requirements/daily",
            {"service_date": service_date.isoformat(), "zone": zone},
        )

    async def get_section_requirement_history(
        self,
        section_id: str,
        from_date: date,
        to_date: date,
    ) -> dict:
        encoded_section_id = quote(section_id, safe="")
        return await self._get(
            f"/api/v1/water-requirements/sections/{encoded_section_id}",
            {"from": from_date.isoformat(), "to": to_date.isoformat()},
        )
