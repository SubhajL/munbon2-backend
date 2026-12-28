import json
from typing import Any, Dict, List, Optional

import httpx
import websockets

from ...core.config import Settings, get_settings
from ...core.logger import get_logger
from .base_client import BaseServiceClient

logger = get_logger(__name__)

_FLOW_INTERNAL_HEADER = "X-Munbon-Internal-Token"


class FlowMonitoringClient(BaseServiceClient):
    """Client for Flow Monitoring Service"""

    def __init__(
        self,
        internal_auth: Optional[str] = None,
        *,
        settings: Optional[Settings] = None,
        client: Optional[httpx.AsyncClient] = None,
    ):
        active_settings = (
            settings
            if settings is not None
            else globals().get("settings") or get_settings()
        )
        if internal_auth is None:
            auth_cfg = getattr(active_settings, "flow_monitoring_internal_auth", None)
            raw_auth = auth_cfg.get_secret_value() if auth_cfg is not None else None
        else:
            raw_auth = internal_auth
        stripped = raw_auth.strip() if isinstance(raw_auth, str) else ""
        self._internal_auth: Optional[str] = stripped or None
        super().__init__(
            active_settings.flow_monitoring_url,
            "FlowMonitoring",
            client=client,
            settings=active_settings,
        )
        self.ws_url = active_settings.flow_monitoring_url.replace(
            "http://", "ws://"
        ).replace("https://", "wss://")

    def _get_default_headers(self) -> Dict[str, str]:
        headers = super()._get_default_headers()
        if self._internal_auth is not None:
            headers[_FLOW_INTERNAL_HEADER] = self._internal_auth
        return headers

    async def calculate_gate_flow(
        self,
        gate_id: str,
        opening_percent: float,
        upstream_level: float,
        downstream_level: float,
    ) -> Dict[str, Any]:
        data = {
            "gateId": gate_id,
            "openingPercent": opening_percent,
            "upstreamLevel": upstream_level,
            "downstreamLevel": downstream_level,
        }
        response = await self.post("/api/v1/flow/calculate", data)
        return response.get("data", {})

    async def get_current_flow(self, location_id: str) -> Dict[str, Any]:
        response = await self.get(f"/api/v1/flow/latest/{location_id}")
        return response.get("data", {})

    async def get_network_efficiency(
        self,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
    ) -> Dict[str, Any]:
        params = {}
        if start_time:
            params["startTime"] = start_time
        if end_time:
            params["endTime"] = end_time
        response = await self.get("/api/v1/analytics/efficiency", params)
        return response.get("data", {})

    async def get_anomalies(self, limit: int = 10) -> List[Dict[str, Any]]:
        params = {"limit": limit}
        response = await self.get("/api/v1/alerts/anomalies", params)
        return response.get("data", [])

    async def subscribe_gate_states(self, callback):
        ws_endpoint = f"{self.ws_url}/ws/gate-states"
        try:
            async with websockets.connect(ws_endpoint) as websocket:
                logger.info("Connected to Flow Monitoring WebSocket")
                while True:
                    try:
                        message = await websocket.recv()
                        data = json.loads(message)
                        await callback(data)
                    except websockets.ConnectionClosed:
                        logger.warning("WebSocket connection closed")
                        break
                    except Exception as e:
                        logger.error(
                            "Error processing WebSocket message: {}",
                            type(e).__name__,
                        )
        except Exception as e:
            logger.error("Failed to connect to WebSocket: {}", type(e).__name__)
            raise

    async def get_gate_positions(self) -> Dict[str, float]:
        response = await self.get("/api/v1/gates/positions")
        return response.get("data", {})

    async def get_travel_time(
        self,
        from_gate: str,
        to_gate: str,
        flow_rate: float,
    ) -> float:
        params = {
            "fromGate": from_gate,
            "toGate": to_gate,
            "flowRate": flow_rate,
        }
        response = await self.get("/api/v1/hydraulics/travel-time", params)
        return response.get("data", {}).get("travelTimeHours", 0.0)


def __getattr__(name: str) -> Any:
    if name == "settings":
        return get_settings()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
