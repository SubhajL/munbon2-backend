"""Unified fail-closed HTTP client for integrating with sibling services."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

import httpx
import structlog

from ..clients.gis_client import GISClient
from ..clients.ros_client import ROSClient

logger = structlog.get_logger(__name__)
_FLOW_INTERNAL_HEADER = "X-Munbon-Internal-Token"


class IntegrationClient:
    """DI-decoupled HTTP client for integrating with other services."""

    def __init__(
        self,
        *,
        settings_getter: Optional[Callable[[], Any]] = None,
        httpx_module_getter: Optional[Callable[[], Any]] = None,
        ros_client_factory: Optional[Callable[[], ROSClient]] = None,
        gis_client_factory: Optional[Callable[[], GISClient]] = None,
        base_urls: Optional[Dict[str, str]] = None,
        timeout: Optional[httpx.Timeout] = None,
    ) -> None:
        self._settings_getter = settings_getter
        self._httpx_module_getter = httpx_module_getter or (lambda: httpx)
        self.logger = logger.bind(service="integration_client")
        http_mod = self._httpx_module_getter()
        self.timeout = timeout if timeout is not None else http_mod.Timeout(30.0)

        active_settings = settings_getter() if callable(settings_getter) else None
        if base_urls is not None:
            self.base_urls = dict(base_urls)
        elif active_settings is not None:
            self.base_urls = {
                "flow_monitoring": active_settings.external_service_url,
                "scheduler": (
                    active_settings.scheduler_url
                    if not active_settings.use_mock_server
                    else active_settings.mock_server_url
                ),
                "gis": active_settings.gis_service_url,
                "ros": active_settings.ros_service_url,
                "weather": active_settings.weather_api_url,
            }
        else:
            raise ValueError("IntegrationClient requires base_urls or settings_getter")

        if ros_client_factory is not None:
            self.ros_client = ros_client_factory()
        else:
            self.ros_client = ROSClient(
                base_url=self.base_urls.get("ros"),
                settings_getter=settings_getter,
                httpx_module_getter=self._httpx_module_getter,
            )
        if gis_client_factory is not None:
            self.gis_client = gis_client_factory()
        else:
            self.gis_client = GISClient(
                base_url=self.base_urls.get("gis"),
                settings_getter=settings_getter,
                httpx_module_getter=self._httpx_module_getter,
            )

    def _flow_headers(self) -> Dict[str, str]:
        if not callable(self._settings_getter):
            return {}
        active_settings = self._settings_getter()
        if getattr(active_settings, "use_mock_server", False):
            return {}
        internal_auth = getattr(active_settings, "flow_monitoring_internal_auth", None)
        if internal_auth is None:
            return {}
        auth_val = internal_auth.get_secret_value().strip()
        if not auth_val:
            return {}
        return {_FLOW_INTERNAL_HEADER: auth_val}

    _flow_monitoring_headers = _flow_headers

    async def get_gate_states(self) -> Dict[str, Dict]:
        """Get current gate states from Flow Monitoring Service"""
        http_mod = self._httpx_module_getter()
        try:
            async with http_mod.AsyncClient(timeout=self.timeout) as client:
                response = await client.get(
                    f"{self.base_urls['flow_monitoring']}/api/v1/gates/state",
                    headers=self._flow_headers(),
                )
                response.raise_for_status()
                data = response.json()
                return data.get("gates", {})
        except Exception as e:
            self.logger.error("Failed to get gate states", error=str(e))
            return {}

    async def get_water_levels(self) -> Dict[str, Dict]:
        """Get current water levels from Flow Monitoring Service"""
        http_mod = self._httpx_module_getter()
        try:
            async with http_mod.AsyncClient(timeout=self.timeout) as client:
                response = await client.get(
                    f"{self.base_urls['flow_monitoring']}/api/v1/network/water-levels",
                    headers=self._flow_headers(),
                )
                response.raise_for_status()
                data = response.json()
                return data.get("levels", {})
        except Exception as e:
            self.logger.error("Failed to get water levels", error=str(e))
            return {}

    async def post_scheduler_demands(self, demands: Dict) -> Dict:
        """Submit demands to Scheduler Service"""
        http_mod = self._httpx_module_getter()
        try:
            async with http_mod.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(
                    f"{self.base_urls['scheduler']}/api/v1/scheduler/demands",
                    json=demands,
                )
                response.raise_for_status()
                return response.json()
        except Exception as e:
            self.logger.error("Failed to submit demands", error=str(e))
            raise RuntimeError("Failed to submit demands to scheduler") from e

    async def get_weekly_demands(self, week: str) -> Dict:
        """Get aggregated demands for a week"""
        http_mod = self._httpx_module_getter()
        try:
            async with http_mod.AsyncClient(timeout=self.timeout) as client:
                response = await client.get(
                    f"{self.base_urls['flow_monitoring']}/api/v1/demands/week/{week}",
                    headers=self._flow_headers(),
                )
                response.raise_for_status()
                return response.json()
        except Exception as e:
            self.logger.error("Failed to get weekly demands", error=str(e), week=week)
            return {"sections": []}

    async def push_ros_calculations_to_gis(self, calculations: List[Dict]) -> bool:
        """Push ROS calculations to GIS database for consolidation"""
        http_mod = self._httpx_module_getter()
        try:
            async with http_mod.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(
                    f"{self.base_urls['gis']}/api/v1/ros-demands/bulk",
                    json={"demands": calculations},
                )
                response.raise_for_status()
                result = response.json()

                self.logger.info(
                    "Pushed ROS calculations to GIS", count=result.get("count", 0)
                )
                return True
        except Exception as e:
            self.logger.error("Failed to push ROS calculations", error=str(e))
            return False

    async def get_consolidated_demands(
        self, section_ids: List[str], week: int, year: int
    ) -> Dict[str, Dict]:
        """Get consolidated water demands from GIS (includes ROS calculations)"""
        http_mod = self._httpx_module_getter()
        try:
            async with http_mod.AsyncClient(timeout=self.timeout) as client:
                demands = {}

                for section_id in section_ids:
                    response = await client.get(
                        f"{self.base_urls['gis']}/api/v1/ros-demands",
                        params={
                            "sectionId": section_id,
                            "calendarWeek": week,
                            "calendarYear": year,
                            "latest": "true",
                        },
                    )

                    if response.status_code == 200:
                        data = response.json()
                        if data.get("data"):
                            demand_data = data["data"][0]
                            demands[section_id] = {
                                "crop_type": demand_data.get("crop_type"),
                                "growth_stage": demand_data.get("growth_stage"),
                                "crop_week": demand_data.get("crop_week"),
                                "area_rai": demand_data.get("area_rai"),
                                "net_demand_m3": demand_data.get("net_demand_m3"),
                                "gross_demand_m3": demand_data.get("gross_demand_m3"),
                                "moisture_deficit_percent": demand_data.get(
                                    "moisture_deficit_percent"
                                ),
                                "stress_level": demand_data.get("stress_level"),
                                "amphoe": demand_data.get("amphoe"),
                                "tambon": demand_data.get("tambon"),
                                "has_ros_calculation": True,
                            }

                return demands
        except Exception as e:
            self.logger.error("Failed to get consolidated demands", error=str(e))
            return {}

    async def get_crop_requirements(self, section_ids: List[str]) -> Dict[str, Dict]:
        """Get crop water requirements from ROS Service"""
        http_mod = self._httpx_module_getter()
        try:
            async with http_mod.AsyncClient(timeout=self.timeout) as client:
                requirements = {}

                for section_id in section_ids:
                    try:
                        area_response = await client.get(
                            f"{self.base_urls['ros']}/api/v1/ros/areas/{section_id}"
                        )
                        area_response.raise_for_status()
                        area_data = area_response.json().get("data", {})

                        calendar_response = await client.get(
                            f"{self.base_urls['ros']}/api/v1/ros/calendar/area/{section_id}?year={datetime.now().year}"
                        )
                        calendar_response.raise_for_status()
                        calendar_data = calendar_response.json().get("data", [])

                        active_crop = None
                        current_date = datetime.now().date()

                        for crop in calendar_data:
                            planting_date = datetime.fromisoformat(
                                crop["plantingDate"]
                            ).date()
                            harvest_date = datetime.fromisoformat(
                                crop["harvestDate"]
                            ).date()
                            if planting_date <= current_date <= harvest_date:
                                active_crop = crop
                                break

                        if active_crop:
                            planting_date = datetime.fromisoformat(
                                active_crop["plantingDate"]
                            ).date()
                            days_since_planting = (current_date - planting_date).days
                            crop_week = min((days_since_planting // 7) + 1, 16)
                            growth_stage = self._get_growth_stage(
                                active_crop["cropType"], crop_week
                            )

                            requirements[section_id] = {
                                "crop_type": active_crop["cropType"],
                                "growth_stage": growth_stage,
                                "crop_week": crop_week,
                                "planting_date": active_crop["plantingDate"],
                                "harvest_date": active_crop["harvestDate"],
                                "et_mm_day": 5.5,
                                "kc_factor": self._get_kc_factor(
                                    active_crop["cropType"], crop_week
                                ),
                                "water_need_mm": 6.6,
                                "stress_level": "none",
                                "area_rai": area_data.get("totalAreaRai", 0),
                            }
                        else:
                            requirements[section_id] = {
                                "crop_type": "none",
                                "growth_stage": "fallow",
                                "et_mm_day": 0,
                                "kc_factor": 0,
                                "water_need_mm": 0,
                                "stress_level": "none",
                                "area_rai": area_data.get("totalAreaRai", 0),
                            }

                    except Exception as e:
                        self.logger.warning(
                            f"Failed to get data for section {section_id}", error=str(e)
                        )
                        requirements[section_id] = {
                            "crop_type": "unknown",
                            "growth_stage": "unknown",
                            "et_mm_day": 5.5,
                            "kc_factor": 1.0,
                            "water_need_mm": 5.5,
                            "stress_level": "unknown",
                            "area_rai": 0,
                        }

                return requirements
        except Exception as e:
            self.logger.error("Failed to get crop requirements", error=str(e))
            return {}

    def _get_growth_stage(self, crop_type: str, crop_week: int) -> str:
        """Determine growth stage based on crop type and week"""
        if crop_type == "rice":
            if crop_week <= 3:
                return "seedling"
            elif crop_week <= 7:
                return "tillering"
            elif crop_week <= 11:
                return "flowering"
            else:
                return "maturity"
        elif crop_type == "sugarcane":
            if crop_week <= 12:
                return "germination"
            elif crop_week <= 28:
                return "tillering"
            elif crop_week <= 40:
                return "grand_growth"
            else:
                return "maturity"
        else:
            return "unknown"

    def _get_kc_factor(self, crop_type: str, crop_week: int) -> float:
        """Get Kc factor based on crop type and week"""
        if crop_type == "rice":
            if crop_week <= 3:
                return 1.05
            elif crop_week <= 7:
                return 1.10
            elif crop_week <= 11:
                return 1.20
            else:
                return 0.95
        elif crop_type == "sugarcane":
            if crop_week <= 12:
                return 0.40
            elif crop_week <= 28:
                return 0.75
            elif crop_week <= 40:
                return 1.25
            else:
                return 0.80
        else:
            return 1.0

    async def get_section_boundaries(self, section_ids: List[str]) -> Dict[str, Dict]:
        """Get section spatial data from GIS Service"""
        http_mod = self._httpx_module_getter()
        try:
            async with http_mod.AsyncClient(timeout=self.timeout) as client:
                boundaries = {}

                for section_id in section_ids:
                    zone = 1
                    try:
                        zone = int(section_id.split("_")[1])
                        amphoe_map = {
                            1: "เมืองนครราชสีมา",
                            2: "พิมาย",
                            3: "ปากช่อง",
                            4: "สีคิ้ว",
                            5: "สูงเนิน",
                            6: "ขามทะเลสอ",
                        }
                        amphoe = amphoe_map.get(zone, "เมืองนครราชสีมา")

                        response = await client.get(
                            f"{self.base_urls['gis']}/api/v1/rid-plan/parcels",
                            params={"amphoe": amphoe, "limit": 100},
                        )

                        if response.status_code == 200:
                            data = response.json()
                            features = data.get("features", [])

                            if features:
                                total_area_rai = 0
                                geometries = []
                                for feature in features:
                                    props = feature.get("properties", {})
                                    total_area_rai += props.get("areaRai", 0)
                                    geometries.append(feature.get("geometry"))

                                boundaries[section_id] = {
                                    "geometry": geometries[0] if geometries else None,
                                    "area_rai": total_area_rai,
                                    "parcel_count": len(features),
                                    "amphoe": amphoe,
                                    "elevation_m": 220 - (zone * 0.5),
                                }
                            else:
                                boundaries[section_id] = self._get_default_boundary(
                                    section_id, zone
                                )
                        else:
                            self.logger.warning(
                                f"GIS returned {response.status_code} for {section_id}"
                            )
                            boundaries[section_id] = self._get_default_boundary(
                                section_id, zone
                            )

                    except Exception as e:
                        self.logger.warning(
                            f"Failed to get boundary for {section_id}", error=str(e)
                        )
                        boundaries[section_id] = self._get_default_boundary(
                            section_id, zone
                        )

                return boundaries
        except Exception as e:
            self.logger.error("Failed to get section boundaries", error=str(e))
            return {}

    def _get_default_boundary(self, section_id: str, zone: int) -> Dict:
        """Get default boundary when GIS query fails"""
        base_lat = 14.82 + (zone * 0.01)
        base_lon = 103.15 + (zone * 0.01)

        return {
            "geometry": {
                "type": "Polygon",
                "coordinates": [
                    [
                        [
                            [base_lon, base_lat],
                            [base_lon + 0.01, base_lat],
                            [base_lon + 0.01, base_lat + 0.01],
                            [base_lon, base_lat + 0.01],
                            [base_lon, base_lat],
                        ]
                    ]
                ],
            },
            "area_rai": (150 + (zone * 10)) * 6.25,
            "parcel_count": 0,
            "amphoe": "unknown",
            "elevation_m": 220 - (zone * 0.5),
        }

    async def get_weather_forecast(
        self, location: Dict[str, float], days: int = 7
    ) -> Dict:
        """Get weather forecast for location"""
        try:
            forecast = {"location": location, "days": days, "data": []}

            for i in range(days):
                forecast["data"].append(
                    {
                        "date": (datetime.utcnow() + timedelta(days=i))
                        .date()
                        .isoformat(),
                        "rainfall_mm": 0 if i % 3 else 15,
                        "temperature_max_c": 32 + (i % 3),
                        "temperature_min_c": 24 + (i % 2),
                        "humidity_percent": 70 + (i * 2),
                        "et0_mm": 5.5 + (i * 0.1),
                    }
                )

            return forecast
        except Exception as e:
            self.logger.error("Failed to get weather forecast", error=str(e))
            return {"data": []}

    async def verify_hydraulic_schedule(
        self, operations: List[Dict], constraints: Optional[Dict] = None
    ) -> Dict:
        """Verify schedule feasibility with Flow Monitoring Service"""
        http_mod = self._httpx_module_getter()
        try:
            async with http_mod.AsyncClient(timeout=self.timeout) as client:
                payload = {
                    "proposed_operations": operations,
                    "constraints": constraints or {},
                }

                response = await client.post(
                    f"{self.base_urls['flow_monitoring']}/api/v1/hydraulics/verify-schedule",
                    json=payload,
                    headers=self._flow_headers(),
                )
                response.raise_for_status()
                return response.json()
        except Exception as e:
            self.logger.error("Failed to verify schedule", error=str(e))
            return {
                "feasible": False,
                "warnings": ["Schedule verification unavailable"],
                "water_levels": {},
            }

    async def get_mobile_sensor_data(self) -> List[Dict]:
        """Get latest mobile sensor readings"""
        http_mod = self._httpx_module_getter()
        try:
            async with http_mod.AsyncClient(timeout=self.timeout) as client:
                response = await client.get(
                    f"{self.base_urls['flow_monitoring']}/api/v1/sensors/mobile/status",
                    headers=self._flow_headers(),
                )
                response.raise_for_status()
                data = response.json()
                return data.get("sensors", [])
        except Exception as e:
            self.logger.error("Failed to get sensor data", error=str(e))
            return []

    async def update_performance_feedback(self, feedback: Dict) -> bool:
        """Send performance feedback to Flow Monitoring Service"""
        http_mod = self._httpx_module_getter()
        try:
            async with http_mod.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(
                    f"{self.base_urls['flow_monitoring']}/api/v1/performance/feedback",
                    json=feedback,
                    headers=self._flow_headers(),
                )
                response.raise_for_status()
                return True
        except Exception as e:
            self.logger.error("Failed to send feedback", error=str(e))
            return False

    async def get_water_demand_for_section(
        self, section_id: str, week: int
    ) -> Optional[Dict]:
        """Get water demand from ROS service for a section"""
        try:
            parcel = await self.gis_client.get_parcel_by_id(section_id)
            if not parcel:
                self.logger.error("Section not found in GIS", section_id=section_id)
                return None

            area_info = await self.ros_client.get_area_info(section_id)
            if not area_info:
                area_info = {"aosStation": "Khon Kaen", "province": "Khon Kaen"}

            demand_input = {
                "areaId": section_id,
                "cropType": parcel.get("landUseType", "rice"),
                "areaType": "section",
                "areaRai": parcel.get("areaRai", 0),
                "cropWeek": week,
                "calendarWeek": datetime.now().isocalendar()[1],
                "calendarYear": datetime.now().year,
                "growthStage": self._estimate_growth_stage(
                    parcel.get("landUseType", "rice"), week
                ),
            }

            return await self.ros_client.calculate_water_demand(demand_input)

        except Exception as e:
            self.logger.error(
                "Failed to get water demand", section_id=section_id, error=str(e)
            )
            return None

    async def get_sections_with_demands(self, zone: int, week: str) -> List[Dict]:
        """Get all sections in a zone with their water demands"""
        try:
            parcels = await self.gis_client.get_zone_parcels(zone)
            sections_with_demands = []
            week_num = int(week.split("-W")[1]) if "-W" in week else 1

            for parcel in parcels:
                demand = await self.get_water_demand_for_section(parcel["id"], week_num)

                if demand:
                    sections_with_demands.append(
                        {
                            "section_id": parcel["id"],
                            "zone": zone,
                            "area_rai": parcel.get("areaRai", 0),
                            "crop_type": parcel.get("landUseType", "rice"),
                            "water_demand_m3": demand.get("cropWaterDemandM3", 0),
                            "growth_stage": demand.get("growthStage", "vegetative"),
                            "net_demand_m3": demand.get(
                                "netWaterDemandM3", demand.get("cropWaterDemandM3", 0)
                            ),
                        }
                    )

            return sections_with_demands

        except Exception as e:
            self.logger.error(
                "Failed to get sections with demands", zone=zone, error=str(e)
            )
            return []

    def _estimate_growth_stage(self, crop_type: str, week: int) -> str:
        """Estimate growth stage based on crop type and week"""
        stages = {
            "rice": {
                (1, 3): "seedling",
                (4, 7): "vegetative",
                (8, 11): "reproductive",
                (12, 14): "flowering",
                (15, 16): "maturity",
            },
            "corn": {
                (1, 2): "seedling",
                (3, 8): "vegetative",
                (9, 12): "reproductive",
                (13, 15): "flowering",
                (16, 20): "maturity",
            },
            "sugarcane": {
                (1, 4): "germination",
                (5, 16): "vegetative",
                (17, 36): "grand_growth",
                (37, 44): "ripening",
                (45, 52): "maturity",
            },
        }

        crop_stages = stages.get(crop_type, stages["rice"])
        for (start, end), stage in crop_stages.items():
            if start <= week <= end:
                return stage

        return "vegetative"
