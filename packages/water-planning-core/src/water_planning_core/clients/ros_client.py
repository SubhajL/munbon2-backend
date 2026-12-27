"""
ROS Service Client
Handles communication with the ROS (Reservoir Operation Study) service.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Dict, Optional

import httpx
import structlog

logger = structlog.get_logger(__name__)


class ROSClient:
    """DI-decoupled client for interacting with the ROS service."""

    def __init__(
        self,
        *,
        base_url: Optional[str] = None,
        use_mock: Optional[bool] = None,
        settings_getter: Optional[Callable[[], Any]] = None,
        httpx_module_getter: Optional[Callable[[], Any]] = None,
        http_client: Optional[httpx.AsyncClient] = None,
        timeout: Optional[httpx.Timeout] = None,
    ) -> None:
        self._settings_getter = settings_getter
        self._httpx_module_getter = httpx_module_getter or (lambda: httpx)
        self._http_client = http_client
        active_settings = settings_getter() if callable(settings_getter) else None

        resolved_use_mock = (
            bool(use_mock)
            if use_mock is not None
            else bool(getattr(active_settings, "use_mock_server", False))
        )
        resolved_base_url = (
            base_url
            if base_url is not None
            else getattr(active_settings, "ros_service_url", None)
        )
        if not (resolved_base_url or "").strip() and not resolved_use_mock:
            raise ValueError("ROSClient requires base_url or settings_getter")

        self.base_url = (resolved_base_url or "").strip().rstrip("/")
        self.logger = logger.bind(client="ros")
        http_mod = self._httpx_module_getter()
        self.timeout = timeout if timeout is not None else http_mod.Timeout(30.0, connect=5.0)
        self._use_mock = resolved_use_mock

    async def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        if self._http_client is not None:
            return await self._http_client.request(
                method, url, timeout=self.timeout, **kwargs
            )
        http_mod = self._httpx_module_getter()
        async with http_mod.AsyncClient(timeout=self.timeout) as client:
            return await getattr(client, method.lower())(url, **kwargs)

    async def calculate_water_demand(self, demand_input: Dict) -> Optional[Dict]:
        """Calculate water demand for a specific crop week"""
        if self._use_mock:
            return self._mock_water_demand(demand_input)

        http_mod = self._httpx_module_getter()
        try:
            response = await self._request(
                "POST",
                f"{self.base_url}/api/v1/water-demand/calculate",
                json=demand_input,
            )
            response.raise_for_status()
            result = response.json()
            return result.get("data")
        except http_mod.HTTPError as e:
            self.logger.error("Failed to calculate water demand", error_type=type(e).__name__)
            return None

    async def get_seasonal_water_demand(
        self,
        area_id: str,
        area_type: str,
        area_rai: float,
        crop_type: str,
        planting_date: datetime,
    ) -> Optional[Dict]:
        """Get seasonal water demand"""
        if self._use_mock:
            return self._mock_seasonal_demand(area_id, crop_type, area_rai)

        http_mod = self._httpx_module_getter()
        try:
            response = await self._request(
                "POST",
                f"{self.base_url}/api/v1/water-demand/seasonal",
                json={
                    "areaId": area_id,
                    "areaType": area_type,
                    "areaRai": area_rai,
                    "cropType": crop_type,
                    "plantingDate": planting_date.isoformat(),
                    "includeRainfall": True,
                },
            )
            response.raise_for_status()
            result = response.json()
            return result.get("data")
        except http_mod.HTTPError as e:
            self.logger.error("Failed to get seasonal demand", error_type=type(e).__name__)
            return None

    async def get_area_info(self, area_id: str) -> Optional[Dict]:
        """Get area information including AOS station"""
        if self._use_mock:
            return self._mock_area_info(area_id)

        http_mod = self._httpx_module_getter()
        try:
            response = await self._request(
                "GET", f"{self.base_url}/api/v1/areas/{area_id}"
            )
            response.raise_for_status()
            result = response.json()
            return result.get("data")
        except http_mod.HTTPError as e:
            self.logger.error("Failed to get area info", error_type=type(e).__name__)
            return None

    async def get_crop_calendar(self, area_id: str, crop_type: str) -> Optional[Dict]:
        """Get crop calendar for planning"""
        if self._use_mock:
            return self._mock_crop_calendar(area_id, crop_type)

        http_mod = self._httpx_module_getter()
        try:
            response = await self._request(
                "GET",
                f"{self.base_url}/api/v1/crops/calendar",
                params={
                    "areaId": area_id,
                    "cropType": crop_type,
                },
            )
            response.raise_for_status()
            result = response.json()
            return result.get("data")
        except http_mod.HTTPError as e:
            self.logger.error("Failed to get crop calendar", error_type=type(e).__name__)
            return None

    async def get_weekly_water_level(self, water_level_input: Dict) -> Optional[Dict]:
        """Get aggregated weekly water level from ROS service"""
        if not self.base_url:
            self.logger.warning(
                "Skipping weekly water level request without base_url",
                area_id=water_level_input.get("areaId"),
            )
            return None
        http_mod = self._httpx_module_getter()
        try:
            response = await self._request(
                "GET",
                f"{self.base_url}/api/v1/water-levels/weekly",
                params={
                    "areaId": water_level_input.get("areaId"),
                    "areaType": water_level_input.get("areaType", "section"),
                    "calendarWeek": water_level_input.get("calendarWeek"),
                    "calendarYear": water_level_input.get("calendarYear"),
                },
            )
            response.raise_for_status()
            result = response.json()
            return result.get("data")
        except http_mod.HTTPError as e:
            self.logger.warning(
                "Failed to get weekly water level",
                area_id=water_level_input.get("areaId"),
                error_type=type(e).__name__,
            )
            return None

    def _mock_water_demand(self, demand_input: Dict) -> Dict:
        """Mock water demand calculation"""
        crop_type = demand_input.get("cropType", "rice")
        area_rai = demand_input.get("areaRai", 100)

        kc_values = {
            "rice": {"vegetative": 1.1, "reproductive": 1.2, "flowering": 1.35, "maturity": 0.7},
            "corn": {"vegetative": 0.3, "reproductive": 0.8, "flowering": 1.1, "maturity": 0.5},
            "sugarcane": {"vegetative": 0.4, "reproductive": 0.85, "flowering": 1.25, "maturity": 0.6},
        }

        growth_stage = demand_input.get("growthStage", "vegetative")
        kc = kc_values.get(crop_type, {}).get(growth_stage, 1.0)

        eto = 5.0
        crop_water_demand_mm = eto * kc + 3
        crop_water_demand_m3 = crop_water_demand_mm * area_rai * 1.6

        return {
            "areaId": demand_input.get("areaId"),
            "areaType": demand_input.get("areaType"),
            "areaRai": area_rai,
            "cropType": crop_type,
            "cropWeek": demand_input.get("cropWeek", 1),
            "calendarWeek": demand_input.get("calendarWeek", 1),
            "calendarYear": demand_input.get("calendarYear", 2024),
            "monthlyETo": eto * 30,
            "weeklyETo": eto * 7,
            "kcValue": kc,
            "percolation": 3,
            "cropWaterDemandMm": crop_water_demand_mm,
            "cropWaterDemandM3": crop_water_demand_m3,
            "effectiveRainfall": demand_input.get("effectiveRainfall", 0),
            "netWaterDemandMm": max(0, crop_water_demand_mm - demand_input.get("effectiveRainfall", 0)),
            "netWaterDemandM3": max(
                0,
                crop_water_demand_m3 - (demand_input.get("effectiveRainfall", 0) * area_rai * 1.6),
            ),
        }

    def _mock_seasonal_demand(self, area_id: str, crop_type: str, area_rai: float) -> Dict:
        """Mock seasonal water demand"""
        total_weeks = 16 if crop_type == "rice" else 20
        total_demand_mm = 1200 if crop_type == "rice" else 800
        total_demand_m3 = total_demand_mm * area_rai * 1.6

        return {
            "areaId": area_id,
            "areaType": "section",
            "areaRai": area_rai,
            "cropType": crop_type,
            "totalCropWeeks": total_weeks,
            "plantingDate": "2024-01-01T00:00:00Z",
            "harvestDate": f"2024-{4 if crop_type == 'rice' else 5}-01T00:00:00Z",
            "totalWaterDemandMm": total_demand_mm,
            "totalWaterDemandM3": total_demand_m3,
            "totalEffectiveRainfall": 200,
            "totalNetWaterDemandMm": total_demand_mm - 200,
            "totalNetWaterDemandM3": (total_demand_mm - 200) * area_rai * 1.6,
        }

    def _mock_area_info(self, area_id: str) -> Dict:
        """Mock area information"""
        zone = int(area_id.split("_")[1]) if "_" in area_id else 1

        return {
            "areaId": area_id,
            "areaType": "section",
            "areaName": f"Section {area_id}",
            "totalAreaRai": 940.625,
            "parentAreaId": f"Zone_{zone}",
            "aosStation": "Khon Kaen",
            "province": "Khon Kaen",
        }

    def _mock_crop_calendar(self, area_id: str, crop_type: str) -> Dict:
        """Mock crop calendar"""
        return {
            "areaId": area_id,
            "areaType": "section",
            "cropType": crop_type,
            "plantingDate": "2024-01-01T00:00:00Z",
            "expectedHarvestDate": f"2024-{4 if crop_type == 'rice' else 5}-01T00:00:00Z",
            "season": "dry",
            "year": 2024,
            "growthStages": [
                {"week": 1, "stage": "seedling", "waterNeed": "low"},
                {"week": 4, "stage": "vegetative", "waterNeed": "medium"},
                {"week": 8, "stage": "reproductive", "waterNeed": "high"},
                {"week": 12, "stage": "flowering", "waterNeed": "critical"},
                {"week": 15, "stage": "maturity", "waterNeed": "low"},
            ],
        }
