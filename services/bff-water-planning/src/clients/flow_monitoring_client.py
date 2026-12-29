"""Flow Monitoring Service Client (injectable borrowed HTTP client & settings)."""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlsplit

import httpx

from ..config import get_settings
from ..core import get_logger

logger = get_logger(__name__)
_FLOW_INTERNAL_HEADER = "X-Munbon-Internal-Token"


class FlowMonitoringClient:
    """Client for interacting with Flow Monitoring service."""

    def __init__(
        self,
        *,
        base_url: Optional[str] = None,
        http_client: Optional[httpx.AsyncClient] = None,
        settings_getter: Optional[Callable[[], Any]] = None,
    ) -> None:
        self._base_url_override = base_url.rstrip("/") if base_url is not None else None
        self._http_client = http_client
        self._settings_getter = settings_getter if callable(settings_getter) else get_settings
        self.logger = logger.bind(client="flow_monitoring")
        self.timeout = httpx.Timeout(30.0, connect=5.0)

    @property
    def base_url(self) -> str:
        if self._base_url_override is not None:
            return self._base_url_override
        cfg = self._settings_getter()
        if cfg.use_mock_server:
            return f"{cfg.mock_server_url}/flow".rstrip("/")
        return str(cfg.flow_monitoring_url).rstrip("/")

    def _internal_headers(self, base_url: Optional[str] = None) -> Dict[str, str]:
        cfg = self._settings_getter()
        if cfg.use_mock_server:
            return {}
        target = (base_url if base_url is not None else self.base_url).strip()
        parsed = urlsplit(target)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return {}
        internal_auth = getattr(cfg, "flow_monitoring_internal_auth", None)
        if internal_auth is None:
            return {}
        auth_val = internal_auth.get_secret_value().strip()
        if not auth_val:
            return {}
        return {_FLOW_INTERNAL_HEADER: auth_val}

    async def _get(self, path: str, *, params: Optional[Dict[str, Any]] = None) -> httpx.Response:
        base = self.base_url
        url = f"{base}{path}"
        headers = self._internal_headers(base)
        if self._http_client is not None:
            return await self._http_client.get(
                url,
                params=params,
                headers=headers,
                timeout=self.timeout,
                follow_redirects=False,
            )
        async with httpx.AsyncClient(
            timeout=self.timeout, follow_redirects=False
        ) as client:
            return await client.get(
                url, params=params, headers=headers, follow_redirects=False
            )

    async def get_current_flow(self, section_id: str) -> Optional[Dict]:
        try:
            response = await self._get(
                "/api/v1/flow/current", params={"section_id": section_id}
            )
            response.raise_for_status()
            return response.json()
        except httpx.HTTPError as e:
            self.logger.error(
                "Failed to get current flow",
                section_id=section_id,
                error_type=type(e).__name__,
            )
            return None

    async def get_flow_history(
        self,
        section_id: str,
        start_date: str,
        end_date: str,
        interval: str = "hourly",
    ) -> Optional[Dict]:
        try:
            response = await self._get(
                "/api/v1/flow/history",
                params={
                    "section_id": section_id,
                    "start_date": start_date,
                    "end_date": end_date,
                    "interval": interval,
                },
            )
            response.raise_for_status()
            return response.json()
        except httpx.HTTPError as e:
            self.logger.error(
                "Failed to get flow history",
                section_id=section_id,
                error_type=type(e).__name__,
            )
            return None

    async def get_flow_balance(
        self, section_id: str, date: Optional[str] = None
    ) -> Optional[Dict]:
        try:
            params: Dict[str, Any] = {"section_id": section_id}
            if date:
                params["date"] = date
            response = await self._get(
                f"/api/v1/flow/balance/{section_id}", params=params
            )
            response.raise_for_status()
            return response.json()
        except httpx.HTTPError as e:
            self.logger.error(
                "Failed to get flow balance",
                section_id=section_id,
                error_type=type(e).__name__,
            )
            return None

    async def get_flow_sensors(self) -> Optional[List[Dict]]:
        try:
            response = await self._get("/api/v1/sensors/health")
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError, RecursionError) as e:
            self.logger.error(
                "Failed to get flow sensors", error_type=type(e).__name__
            )
            return None
        if not isinstance(payload, dict) or payload.get("success") is not True:
            self.logger.error(
                "Failed to get flow sensors", error_type="InvalidEnvelope"
            )
            return None
        data = payload.get("data")
        if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
            self.logger.error(
                "Failed to get flow sensors", error_type="InvalidPayloadData"
            )
            return None
        return data
