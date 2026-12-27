"""AWD Control Service client (lazy, borrowed HTTP client never closed)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

import httpx

from ..config import get_settings
from ..core import get_logger

logger = get_logger(__name__)


class AWDControlClient:
    """Client for AWD Control Service integration."""

    def __init__(
        self,
        *,
        base_url: Optional[str] = None,
        http_client: Optional[httpx.AsyncClient] = None,
        settings_getter: Optional[Callable[[], Any]] = None,
    ) -> None:
        self._base_url_override = base_url.rstrip("/") if base_url is not None else None
        self._http_client = http_client
        self._owns_client = http_client is None
        self._settings_getter = settings_getter if callable(settings_getter) else get_settings
        self.client: Optional[httpx.AsyncClient] = http_client
        self.timeout = httpx.Timeout(30.0, connect=5.0)
        self.logger = logger.bind(service="awd_client")

    @property
    def base_url(self) -> str:
        if self._base_url_override is not None:
            return self._base_url_override
        cfg = self._settings_getter()
        if cfg.use_mock_server:
            return f"{cfg.mock_server_url}/awd".rstrip("/")
        return str(cfg.awd_control_url).rstrip("/")

    def _get_client(self) -> httpx.AsyncClient:
        if self.client is None:
            cfg = self._settings_getter()
            self.client = httpx.AsyncClient(
                base_url=self.base_url,
                timeout=self.timeout,
                headers={
                    "Content-Type": "application/json",
                    "User-Agent": f"{cfg.service_name}/1.0",
                },
            )
            self._owns_client = True
        return self.client

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    async def get_plot_status(self, plot_id: str) -> Optional[Dict]:
        try:
            response = await self._get_client().get(
                self._url(f"/api/v1/awd/plots/{plot_id}/status"), timeout=self.timeout
            )
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                self.logger.warning("Plot not found in AWD system", plot_id=plot_id)
                return None
            self.logger.error(
                "Failed to get AWD status for plot",
                plot_id=plot_id,
                error_type=type(e).__name__,
            )
            raise
        except Exception as e:
            self.logger.error(
                "AWD client error for plot",
                plot_id=plot_id,
                error_type=type(e).__name__,
            )
            return None

    async def get_batch_status(self, plot_ids: List[str]) -> Dict[str, Dict]:
        try:
            response = await self._get_client().post(
                self._url("/api/v1/awd/batch-status"),
                json={"plot_ids": plot_ids},
                timeout=self.timeout,
            )
            response.raise_for_status()
            data = response.json()
            return {status["plot_id"]: status for status in data.get("statuses", [])}
        except Exception as e:
            self.logger.error(
                "Failed to get batch AWD status", error_type=type(e).__name__
            )
            return {}

    async def get_zone_summary(self, zone_id: str) -> Optional[Dict]:
        try:
            response = await self._get_client().get(
                self._url(f"/api/v1/awd/zones/{zone_id}/summary"),
                timeout=self.timeout,
            )
            response.raise_for_status()
            return response.json()
        except Exception as e:
            self.logger.error(
                "Failed to get AWD zone summary",
                zone_id=zone_id,
                error_type=type(e).__name__,
            )
            return None

    async def get_recommendations(
        self, plot_ids: List[str], include_weather: bool = True
    ) -> List[Dict]:
        try:
            response = await self._get_client().post(
                self._url("/api/v1/awd/recommendations"),
                json={"plot_ids": plot_ids},
                params={"include_weather": include_weather},
                timeout=self.timeout,
            )
            response.raise_for_status()
            return response.json().get("recommendations", [])
        except Exception as e:
            self.logger.error(
                "Failed to get AWD recommendations", error_type=type(e).__name__
            )
            return []

    async def update_moisture_reading(
        self,
        plot_id: str,
        moisture_level: float,
        timestamp: Optional[datetime] = None,
    ) -> bool:
        try:
            data = {
                "plot_id": plot_id,
                "moisture_level": moisture_level,
                "timestamp": (timestamp or datetime.utcnow()).isoformat(),
            }
            response = await self._get_client().post(
                self._url("/api/v1/awd/moisture-readings"),
                json=data,
                timeout=self.timeout,
            )
            response.raise_for_status()
            return True
        except Exception as e:
            self.logger.error(
                "Failed to update moisture reading",
                plot_id=plot_id,
                error_type=type(e).__name__,
                moisture_level=moisture_level,
            )
            return False

    async def activate_awd(
        self, plot_id: str, parameters: Optional[Dict] = None
    ) -> Optional[Dict]:
        try:
            data = {
                "plot_id": plot_id,
                "parameters": parameters
                or {
                    "dry_threshold": 15,
                    "wet_threshold": 5,
                    "monitoring_interval_hours": 24,
                },
            }
            response = await self._get_client().post(
                self._url(f"/api/v1/awd/plots/{plot_id}/activate"),
                json=data,
                timeout=self.timeout,
            )
            response.raise_for_status()
            return response.json()
        except Exception as e:
            self.logger.error(
                "Failed to activate AWD for plot",
                plot_id=plot_id,
                error_type=type(e).__name__,
            )
            return None

    async def deactivate_awd(self, plot_id: str, reason: str = "") -> bool:
        try:
            response = await self._get_client().post(
                self._url(f"/api/v1/awd/plots/{plot_id}/deactivate"),
                json={"reason": reason},
                timeout=self.timeout,
            )
            response.raise_for_status()
            return True
        except Exception as e:
            self.logger.error(
                "Failed to deactivate AWD for plot",
                plot_id=plot_id,
                error_type=type(e).__name__,
            )
            return False

    async def get_water_savings_report(
        self, zone_id: str, start_date: datetime, end_date: datetime
    ) -> Optional[Dict]:
        try:
            response = await self._get_client().get(
                self._url(f"/api/v1/awd/zones/{zone_id}/savings-report"),
                params={
                    "start_date": start_date.isoformat(),
                    "end_date": end_date.isoformat(),
                },
                timeout=self.timeout,
            )
            response.raise_for_status()
            return response.json()
        except Exception as e:
            self.logger.error(
                "Failed to get savings report for zone",
                zone_id=zone_id,
                error_type=type(e).__name__,
            )
            return None

    async def close(self) -> None:
        """Close owned HTTP client only (never closes borrowed clients)."""
        if not self._owns_client or self.client is None:
            return
        client = self.client
        self.client = None
        await client.aclose()
