"""Weather Service Client (injectable borrowed HTTP client & settings)."""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

import httpx

from ..config import get_settings
from ..core import get_logger

logger = get_logger(__name__)


class WeatherClient:
    """Client for interacting with Weather service."""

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
        self.logger = logger.bind(client="weather")
        self.timeout = httpx.Timeout(30.0, connect=5.0)

    @property
    def base_url(self) -> str:
        if self._base_url_override is not None:
            return self._base_url_override
        cfg = self._settings_getter()
        if cfg.use_mock_server:
            return f"{cfg.mock_server_url}/weather".rstrip("/")
        return str(getattr(cfg, "weather_service_url", "http://localhost:3006")).rstrip("/")

    async def _get(self, path: str, *, params: Optional[Dict[str, Any]] = None) -> httpx.Response:
        url = f"{self.base_url}{path}"
        if self._http_client is not None:
            return await self._http_client.get(url, params=params, timeout=self.timeout)
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            return await client.get(url, params=params)

    async def get_current_weather(
        self,
        location: str = "munbon",
        lat: Optional[float] = None,
        lon: Optional[float] = None,
    ) -> Optional[Dict]:
        try:
            params: Dict[str, Any] = {"location": location}
            if lat is not None:
                params["lat"] = lat
            if lon is not None:
                params["lon"] = lon
            response = await self._get("/api/v1/weather/current", params=params)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPError as e:
            self.logger.error(
                "Failed to get current weather",
                location=location,
                error_type=type(e).__name__,
            )
            return None

    async def get_weather_forecast(
        self, location: str = "munbon", days: int = 7
    ) -> Optional[Dict]:
        try:
            response = await self._get(
                "/api/v1/weather/forecast",
                params={"location": location, "days": days},
            )
            response.raise_for_status()
            return response.json()
        except httpx.HTTPError as e:
            self.logger.error(
                "Failed to get weather forecast",
                location=location,
                error_type=type(e).__name__,
            )
            return None

    async def get_historical_weather(
        self, location: str, start_date: str, end_date: str
    ) -> Optional[Dict]:
        try:
            response = await self._get(
                "/api/v1/weather/historical",
                params={
                    "location": location,
                    "start_date": start_date,
                    "end_date": end_date,
                },
            )
            response.raise_for_status()
            return response.json()
        except httpx.HTTPError as e:
            self.logger.error(
                "Failed to get historical weather",
                location=location,
                error_type=type(e).__name__,
            )
            return None

    async def calculate_et0(
        self,
        temperature: float,
        humidity: float,
        wind_speed: float,
        solar_radiation: float,
        latitude: Optional[float] = None,
        elevation: Optional[float] = None,
    ) -> Optional[Dict]:
        try:
            params: Dict[str, Any] = {
                "temperature": temperature,
                "humidity": humidity,
                "wind_speed": wind_speed,
                "solar_radiation": solar_radiation,
            }
            if latitude is not None:
                params["latitude"] = latitude
            if elevation is not None:
                params["elevation"] = elevation
            response = await self._get("/api/v1/weather/et0/calculate", params=params)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPError as e:
            self.logger.error("Failed to calculate ET0", error_type=type(e).__name__)
            return None

    async def get_weather_alerts(self, location: str = "munbon") -> Optional[List[Dict]]:
        try:
            response = await self._get(
                "/api/v1/weather/alerts", params={"location": location}
            )
            response.raise_for_status()
            return response.json().get("alerts", [])
        except httpx.HTTPError as e:
            self.logger.error(
                "Failed to get weather alerts",
                location=location,
                error_type=type(e).__name__,
            )
            return None

    async def get_weather_stations(self) -> Optional[List[Dict]]:
        try:
            response = await self._get("/api/v1/weather/stations")
            response.raise_for_status()
            return response.json().get("stations", [])
        except httpx.HTTPError as e:
            self.logger.error(
                "Failed to get weather stations", error_type=type(e).__name__
            )
            return None
