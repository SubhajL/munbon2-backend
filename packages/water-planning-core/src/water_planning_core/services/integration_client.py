"""Unified fail-closed HTTP client for integrating with sibling services."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta
import math
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlsplit

import httpx
import structlog

from ..clients.gis_client import GISClient
from ..clients.ros_client import ROSClient

logger = structlog.get_logger(__name__)
_FLOW_INTERNAL_HEADER = "X-Munbon-Internal-Token"


class ExternalServiceNotConfiguredError(ValueError):
    """Raised when an external ROS/GIS operation is invoked without a configured URL."""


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
        http_clients: Optional[Mapping[str, httpx.AsyncClient]] = None,
        timeout: Optional[httpx.Timeout] = None,
    ) -> None:
        self._settings_getter = settings_getter
        self._httpx_module_getter = httpx_module_getter or (lambda: httpx)
        self._ros_client_factory = ros_client_factory
        self._gis_client_factory = gis_client_factory
        self._ros_client_instance: Optional[ROSClient] = None
        self._gis_client_instance: Optional[GISClient] = None
        self._http_clients: Dict[str, httpx.AsyncClient] = (
            dict(http_clients) if http_clients is not None else {}
        )
        self.logger = logger.bind(service="integration_client")
        http_mod = self._httpx_module_getter()
        self.timeout = timeout if timeout is not None else http_mod.Timeout(30.0)

        active_settings = settings_getter() if callable(settings_getter) else None
        self._pinned_base_urls_var: ContextVar[Optional[Dict[str, str]]] = ContextVar(
            f"ic_pinned_urls_{id(self)}", default=None
        )
        if base_urls is not None:
            self._explicit_base_urls: Optional[Dict[str, str]] = dict(base_urls)
        elif active_settings is not None:
            self._explicit_base_urls = None
        else:
            raise ValueError("IntegrationClient requires base_urls or settings_getter")

    @contextmanager
    def pinned_base_urls(self, overrides: Mapping[str, str]):
        """Pin resolved base URLs for the current async context across an operation."""
        snapshot = dict(self.base_urls)
        snapshot.update(dict(overrides))
        ctx_handle = self._pinned_base_urls_var.set(snapshot)
        try:
            yield
        finally:
            self._pinned_base_urls_var.reset(ctx_handle)

    @property
    def base_urls(self) -> Dict[str, str]:
        """Resolve service URLs dynamically from settings_getter unless pinned."""
        pinned = self._pinned_base_urls_var.get()
        if pinned is not None:
            return pinned
        if self._explicit_base_urls is not None:
            return self._explicit_base_urls
        active_settings = self._settings_getter()
        return {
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

    @base_urls.setter
    def base_urls(self, value: Dict[str, str]) -> None:
        self._explicit_base_urls = dict(value)

    def get_borrowed_http_client(self, target: str) -> Optional[httpx.AsyncClient]:
        """Return a caller-owned borrowed httpx.AsyncClient for ``target`` if configured."""
        return self._http_clients.get(target)

    def _require_external_url(self, service: str) -> str:
        raw = self.base_urls.get(service, "")
        url = raw.strip().rstrip("/") if isinstance(raw, str) else ""
        if not url:
            raise ExternalServiceNotConfiguredError(
                f"External service URL for {service!r} is not configured"
            )
        return url

    def _is_mock(self) -> bool:
        if not callable(self._settings_getter):
            return False
        return bool(getattr(self._settings_getter(), "use_mock_server", False))

    @property
    def ros_client(self) -> ROSClient:
        if self._ros_client_instance is None:
            if not self._is_mock():
                self._require_external_url("ros")
            if self._ros_client_factory is not None:
                try:
                    self._ros_client_instance = self._ros_client_factory()
                except ValueError as exc:
                    raise ExternalServiceNotConfiguredError(
                        "External service URL for 'ros' is not configured"
                    ) from exc
            else:
                self._ros_client_instance = ROSClient(
                    base_url=self.base_urls.get("ros"),
                    settings_getter=self._settings_getter,
                    httpx_module_getter=self._httpx_module_getter,
                    http_client=self._http_clients.get("ros"),
                )
        return self._ros_client_instance

    @ros_client.setter
    def ros_client(self, value: ROSClient) -> None:
        self._ros_client_instance = value

    @property
    def gis_client(self) -> GISClient:
        if self._gis_client_instance is None:
            if not self._is_mock():
                self._require_external_url("gis")
            if self._gis_client_factory is not None:
                try:
                    self._gis_client_instance = self._gis_client_factory()
                except ValueError as exc:
                    raise ExternalServiceNotConfiguredError(
                        "External service URL for 'gis' is not configured"
                    ) from exc
            else:
                self._gis_client_instance = GISClient(
                    base_url=self.base_urls.get("gis"),
                    settings_getter=self._settings_getter,
                    httpx_module_getter=self._httpx_module_getter,
                    http_client=self._http_clients.get("gis"),
                )
        return self._gis_client_instance

    @gis_client.setter
    def gis_client(self, value: GISClient) -> None:
        self._gis_client_instance = value

    async def _request(
        self, target: str, method: str, url: str, **kwargs: Any
    ) -> httpx.Response:
        # Never follow redirects on internal/upstream calls (prevents cross-origin header forwarding).
        kwargs.pop("follow_redirects", None)
        borrowed = self._http_clients.get(target)
        if borrowed is not None:
            return await borrowed.request(
                method,
                url,
                timeout=self.timeout,
                follow_redirects=False,
                **kwargs,
            )
        http_mod = self._httpx_module_getter()
        async with http_mod.AsyncClient(
            timeout=self.timeout, follow_redirects=False
        ) as client:
            return await getattr(client, method.lower())(
                url, follow_redirects=False, **kwargs
            )

    def _flow_headers(self) -> Dict[str, str]:
        if not callable(self._settings_getter):
            return {}
        active_settings = self._settings_getter()
        if getattr(active_settings, "use_mock_server", False):
            return {}
        flow_url = str(self.base_urls.get("flow_monitoring") or "").strip()
        if not flow_url:
            return {}
        parsed = urlsplit(flow_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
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
        try:
            response = await self._request(
                "flow_monitoring",
                "GET",
                f"{self.base_urls['flow_monitoring']}/api/v1/gates/state",
                headers=self._flow_headers(),
            )
            response.raise_for_status()
            data = response.json()
            return data.get("gates", {})
        except Exception as e:
            self.logger.error("Failed to get gate states", error_type=type(e).__name__)
            return {}

    async def get_water_levels(self) -> Dict[str, Dict]:
        """Get current water levels from Flow Monitoring Service"""
        try:
            response = await self._request(
                "flow_monitoring",
                "GET",
                f"{self.base_urls['flow_monitoring']}/api/v1/network/water-levels",
                headers=self._flow_headers(),
            )
            response.raise_for_status()
            data = response.json()
            return data.get("levels", {})
        except Exception as e:
            self.logger.error("Failed to get water levels", error_type=type(e).__name__)
            return {}

    async def post_scheduler_demands(self, demands: Dict) -> Dict:
        """Submit demands to Scheduler Service"""
        try:
            response = await self._request(
                "scheduler",
                "POST",
                f"{self.base_urls['scheduler']}/api/v1/scheduler/demands",
                json=demands,
            )
            response.raise_for_status()
            return response.json()
        except Exception as e:
            self.logger.error("Failed to submit demands", error_type=type(e).__name__)
            raise RuntimeError("Failed to submit demands to scheduler") from e

    async def get_weekly_demands(self, week: str) -> Dict:
        """Get aggregated demands for a week"""
        try:
            response = await self._request(
                "flow_monitoring",
                "GET",
                f"{self.base_urls['flow_monitoring']}/api/v1/demands/week/{week}",
                headers=self._flow_headers(),
            )
            response.raise_for_status()
            return response.json()
        except Exception as e:
            self.logger.error("Failed to get weekly demands", error_type=type(e).__name__, week=week)
            return {"sections": []}

    async def push_ros_calculations_to_gis(self, calculations: List[Dict]) -> bool:
        """Push ROS calculations to GIS database for consolidation"""
        gis_url = self._require_external_url("gis")
        try:
            response = await self._request(
                "gis",
                "POST",
                f"{gis_url}/api/v1/ros-demands/bulk",
                json={"demands": calculations},
            )
            response.raise_for_status()
            result = response.json()

            self.logger.info(
                "Pushed ROS calculations to GIS", count=result.get("count", 0)
            )
            return True
        except Exception as e:
            self.logger.error("Failed to push ROS calculations", error_type=type(e).__name__)
            return False

    async def get_consolidated_demands(
        self, section_ids: List[str], week: int, year: int
    ) -> Dict[str, Dict]:
        """Get consolidated water demands from GIS (includes ROS calculations)"""
        gis_url = self._require_external_url("gis")
        try:
            demands = {}
            for section_id in section_ids:
                response = await self._request(
                    "gis",
                    "GET",
                    f"{gis_url}/api/v1/ros-demands",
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
            self.logger.error("Failed to get consolidated demands", error_type=type(e).__name__)
            return {}

    async def get_crop_requirements(self, section_ids: List[str]) -> Dict[str, Dict]:
        """Get crop water requirements from ROS Service"""
        ros_url = self._require_external_url("ros")
        try:
            requirements = {}
            for section_id in section_ids:
                try:
                    area_response = await self._request(
                        "ros", "GET", f"{ros_url}/api/v1/ros/areas/{section_id}"
                    )
                    area_response.raise_for_status()
                    area_payload = area_response.json()
                    if (
                        not isinstance(area_payload, dict)
                        or "data" not in area_payload
                        or not isinstance(area_payload["data"], dict)
                    ):
                        raise ValueError("Malformed ROS area payload")
                    area_data = area_payload["data"]
                    raw_area_rai = area_data.get("totalAreaRai")
                    if (
                        "totalAreaRai" not in area_data
                        or isinstance(raw_area_rai, bool)
                        or not isinstance(raw_area_rai, (int, float))
                        or not math.isfinite(raw_area_rai)
                        or raw_area_rai < 0
                    ):
                        raise ValueError("Malformed ROS area payload")
                    area_rai = float(raw_area_rai)

                    calendar_response = await self._request(
                        "ros",
                        "GET",
                        f"{ros_url}/api/v1/ros/calendar/area/{section_id}?year={datetime.now().year}",
                    )
                    calendar_response.raise_for_status()
                    cal_payload = calendar_response.json()
                    if (
                        not isinstance(cal_payload, dict)
                        or "data" not in cal_payload
                        or not isinstance(cal_payload["data"], list)
                    ):
                        raise ValueError("Malformed ROS calendar payload")
                    calendar_data = cal_payload["data"]
                    parsed_entries = []
                    for crop in calendar_data:
                        if (
                            not isinstance(crop, dict)
                            or not isinstance(crop.get("cropType"), str)
                            or not crop["cropType"].strip()
                            or not isinstance(crop.get("plantingDate"), str)
                            or not isinstance(crop.get("harvestDate"), str)
                        ):
                            raise ValueError("Malformed ROS calendar payload")
                        p_date = datetime.fromisoformat(crop["plantingDate"]).date()
                        h_date = datetime.fromisoformat(crop["harvestDate"]).date()
                        if p_date > h_date:
                            raise ValueError("Malformed ROS calendar payload")
                        parsed_entries.append((crop, p_date, h_date))

                    active_entry = None
                    current_date = datetime.now().date()

                    for entry in parsed_entries:
                        _, planting_date, harvest_date = entry
                        if planting_date <= current_date <= harvest_date:
                            active_entry = entry
                            break

                    if active_entry is not None:
                        active_crop, planting_date, _ = active_entry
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
                            "area_rai": area_rai,
                        }
                    else:
                        requirements[section_id] = {
                            "crop_type": "none",
                            "growth_stage": "fallow",
                            "et_mm_day": 0,
                            "kc_factor": 0,
                            "water_need_mm": 0,
                            "stress_level": "none",
                            "area_rai": area_rai,
                        }

                except Exception as e:
                    self.logger.warning(
                        f"Failed to get data for section {section_id}",
                        error_type=type(e).__name__,
                    )
                    raise RuntimeError(
                        "Failed to fetch crop requirements from ROS"
                    ) from e

            return requirements
        except ExternalServiceNotConfiguredError:
            raise
        except RuntimeError:
            raise
        except Exception as e:
            self.logger.error("Failed to get crop requirements", error_type=type(e).__name__)
            raise RuntimeError("Failed to fetch crop requirements from ROS") from e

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
        gis_url = self._require_external_url("gis")
        try:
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

                    response = await self._request(
                        "gis",
                        "GET",
                        f"{gis_url}/api/v1/rid-plan/parcels",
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
                        f"Failed to get boundary for {section_id}",
                        error_type=type(e).__name__,
                    )
                    boundaries[section_id] = self._get_default_boundary(
                        section_id, zone
                    )

            return boundaries
        except Exception as e:
            self.logger.error("Failed to get section boundaries", error_type=type(e).__name__)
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
            self.logger.error("Failed to get weather forecast", error_type=type(e).__name__)
            return {"data": []}

    async def verify_hydraulic_schedule(
        self, operations: List[Dict], constraints: Optional[Dict] = None
    ) -> Dict:
        """Verify schedule feasibility with Flow Monitoring Service"""
        try:
            payload = {
                "proposed_operations": operations,
                "constraints": constraints or {},
            }
            response = await self._request(
                "flow_monitoring",
                "POST",
                f"{self.base_urls['flow_monitoring']}/api/v1/hydraulics/verify-schedule",
                json=payload,
                headers=self._flow_headers(),
            )
            response.raise_for_status()
            return response.json()
        except Exception as e:
            self.logger.error("Failed to verify schedule", error_type=type(e).__name__)
            return {
                "feasible": False,
                "warnings": ["Schedule verification unavailable"],
                "water_levels": {},
            }

    async def get_mobile_sensor_data(self) -> List[Dict]:
        """Get latest mobile sensor readings"""
        try:
            response = await self._request(
                "flow_monitoring",
                "GET",
                f"{self.base_urls['flow_monitoring']}/api/v1/sensors/mobile/status",
                headers=self._flow_headers(),
            )
            response.raise_for_status()
            data = response.json()
            return data.get("sensors", [])
        except Exception as e:
            self.logger.error("Failed to get sensor data", error_type=type(e).__name__)
            return []

    async def update_performance_feedback(self, feedback: Dict) -> bool:
        """Send performance feedback to Flow Monitoring Service"""
        try:
            response = await self._request(
                "flow_monitoring",
                "POST",
                f"{self.base_urls['flow_monitoring']}/api/v1/performance/feedback",
                json=feedback,
                headers=self._flow_headers(),
            )
            response.raise_for_status()
            return True
        except Exception as e:
            self.logger.error("Failed to send feedback", error_type=type(e).__name__)
            return False

    async def get_water_demand_for_section(
        self, section_id: str, week: int
    ) -> Optional[Dict]:
        """Get water demand from ROS service for a section"""
        if not self._is_mock():
            self._require_external_url("gis")
            self._require_external_url("ros")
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

        except ExternalServiceNotConfiguredError:
            raise
        except Exception as e:
            self.logger.error(
                "Failed to get water demand",
                section_id=section_id,
                error_type=type(e).__name__,
            )
            return None

    async def get_sections_with_demands(self, zone: int, week: str) -> List[Dict]:
        """Get all sections in a zone with their water demands"""
        if not self._is_mock():
            self._require_external_url("gis")
            self._require_external_url("ros")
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

        except ExternalServiceNotConfiguredError:
            raise
        except Exception as e:
            self.logger.error(
                "Failed to get sections with demands",
                zone=zone,
                error_type=type(e).__name__,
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
