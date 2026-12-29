"""
Daily Demand Calculator Service
Calculates daily water demands from ROS and AquaCrop, accumulating until control interval
"""

from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple
from datetime import datetime, timedelta, date
from enum import Enum
import asyncio
from collections import defaultdict
import math

from ..core import CropActivityState, crop_activity, get_logger
from ..config import get_settings
from ..db import DatabaseManager
from .cache_manager import get_cache_manager
from ..clients import ROSClient, GISClient
from ..clients.water_level_client import WaterLevelClient

logger = get_logger(__name__)


class DemandSource(Enum):
    """Source of water demand calculation"""
    ROS = "ros"
    AQUACROP = "aquacrop"
    AWD = "awd"
    COMBINED = "combined"


class ControlInterval(Enum):
    """Control interval for field operations"""
    WEEKLY = "weekly"
    BIWEEKLY = "biweekly"
    MONTHLY = "monthly"


def _parse_finite_number(value: Any) -> Optional[float]:
    """Parse a real non-bool finite float, returning None for missing/malformed/non-finite."""
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) else None


def _safe_average_finite(a: float, b: float) -> float:
    """Average two finite floats without overflow on max finite values or subnormal underflow."""
    total = a + b
    if math.isfinite(total):
        return total / 2.0
    return (a / 2.0) + (b / 2.0)


def _safe_add_finite(acc: float, delta: float, field_name: str) -> float:
    """Add two finite floats, failing closed with a static field-named ValueError on overflow."""
    total = acc + delta
    if not math.isfinite(total):
        raise ValueError(f"Overflow in {field_name}")
    return total


_OPTIONAL_PERSISTED_NUMERIC_FIELDS = (
    "ros_demand_m3",
    "aquacrop_demand_m3",
    "awd_demand_m3",
    "awd_water_saved_m3",
    "awd_savings_percent",
    "original_demand_m3",
    "adjusted_demand_m3",
    "water_level_m",
    "adjustment_factor",
    "area_rai",
)


def _validate_daily_demand_row(row: Mapping[str, Any]) -> None:
    """Fail closed with static field-named ValueError on non-finite persisted demand values."""
    if _parse_finite_number(row.get("combined_demand_m3")) is None:
        raise ValueError("Invalid combined_demand_m3")
    for field_name in _OPTIONAL_PERSISTED_NUMERIC_FIELDS:
        raw_val = row.get(field_name)
        if raw_val is not None and _parse_finite_number(raw_val) is None:
            raise ValueError(f"Invalid {field_name}")


def _is_demand_source_available(entry: Optional[Dict]) -> bool:
    """Return True iff entry represents a real measured/calculated finite numeric demand."""
    if not isinstance(entry, dict):
        return False
    if _parse_finite_number(entry.get("net_demand_m3")) is None:
        return False
    if "error" in entry:
        return False
    if entry.get("status") in (
        "no_data",
        "invalid_data",
        "missing_area",
        "invalid_area",
        "unavailable",
        "error",
    ):
        return False
    return True


class DailyDemandCalculator:
    """Calculates and accumulates daily water demands"""
    
    def __init__(
        self,
        *,
        db_manager: Optional[Any] = None,
        ros_client: Optional[Any] = None,
        gis_client: Optional[Any] = None,
        water_level_client: Optional[Any] = None,
        awd_service: Optional[Any] = None,
        cache: Optional[Any] = None,
        settings_getter: Optional[Callable[[], Any]] = None,
    ) -> None:
        self.logger = logger.bind(service="daily_demand_calculator")
        self._settings_getter = settings_getter if callable(settings_getter) else get_settings
        self.db = db_manager if db_manager is not None else DatabaseManager(settings_getter=self._settings_getter)
        self.ros_client = ros_client if ros_client is not None else ROSClient(settings_getter=self._settings_getter)
        self.gis_client = gis_client if gis_client is not None else GISClient(settings_getter=self._settings_getter)
        self.water_level_client = (
            water_level_client
            if water_level_client is not None
            else WaterLevelClient(db_manager=self.db, settings_getter=self._settings_getter)
        )
        self.awd_service = awd_service
        self.cache = cache
        self._initialized = False

    async def initialize(self):
        """Initialize service"""
        if not self._initialized:
            if self.cache is None:
                self.cache = await get_cache_manager()
            self._initialized = True

    async def calculate_daily_demands(
        self,
        target_date: date,
        zones: Optional[List[int]] = None,
        *,
        sections: Optional[List[str]] = None,
        persist: bool = True,
    ) -> Dict[str, Dict]:
        """Calculate daily water demands for all active plots/sections."""
        await self.initialize()

        self.logger.info(
            "Calculating daily demands",
            date=target_date.isoformat(),
            zones=zones,
            sections=sections,
        )

        plots = await self._get_active_plots(zones, sections=sections)
        daily_demands: Dict[str, Dict] = {}

        for plot in plots:
            plot_id = plot['plot_id']
            section_id = plot['section_id']

            try:
                activity = crop_activity(
                    plot['planting_date'],
                    plot['expected_harvest_date'],
                    target_date,
                )
            except (KeyError, TypeError, ValueError) as e:
                self.logger.warning(
                    "Skipping plot with invalid crop window",
                    plot_id=plot_id,
                    error_type=type(e).__name__,
                )
                continue

            if activity.state is not CropActivityState.ACTIVE:
                continue

            crop_week = activity.crop_week
            if crop_week is None:
                raise RuntimeError("active crop activity lost its crop week")

            ros_demand = await self._calculate_ros_demand(plot, target_date, crop_week)
            aquacrop_demand = await self._get_aquacrop_demand(
                plot_id, target_date, area_rai=plot.get("area_rai")
            )
            combined_demand = self._combine_demands(ros_demand, aquacrop_demand)
            if combined_demand.get("net_demand_m3") is None:
                self.logger.error(
                    "No usable demand source for plot",
                    plot_id=plot_id,
                    ros_status=ros_demand.get("status"),
                    aquacrop_status=aquacrop_demand.get("status"),
                )
                continue
            selected_daily = _parse_finite_number(combined_demand.get("net_demand_m3"))
            if selected_daily is None:
                raise ValueError("Invalid combined_demand_m3")
            combined_demand["net_demand_m3"] = selected_daily

            if (
                combined_demand.get("source") in ("ros", "ros_only", "ros_maximum", "ros_default")
                and isinstance(ros_demand, dict)
                and "adjustedNetDemandM3" in ros_demand
            ):
                adj_weekly = _parse_finite_number(ros_demand.get("adjustedNetDemandM3"))
                orig_weekly = _parse_finite_number(ros_demand.get("netWaterDemandM3"))
                if adj_weekly is not None and orig_weekly is not None:
                    adj_daily = _parse_finite_number(adj_weekly / 7)
                    orig_daily = _parse_finite_number(orig_weekly / 7)
                else:
                    adj_daily = None
                    orig_daily = None
                if adj_daily is not None and orig_daily is not None:
                    combined_demand["net_demand_m3"] = adj_daily
                    combined_demand["original_demand_m3"] = orig_daily
                    combined_demand["adjusted_demand_m3"] = adj_daily
                    combined_demand["water_level_m"] = ros_demand.get("weeklyAvgWaterLevel")
                    combined_demand["adjustment_factor"] = ros_demand.get(
                        "waterLevelAdjustmentFactor", 1.0
                    )
                    combined_demand["adjustment_method"] = ros_demand.get(
                        "adjustmentMethod", "ros_integrated"
                    )
                    combined_demand["water_level_data_quality"] = ros_demand.get(
                        "waterLevelDataQuality"
                    )
                else:
                    combined_demand["original_demand_m3"] = combined_demand["net_demand_m3"]
                    combined_demand["adjusted_demand_m3"] = combined_demand["net_demand_m3"]
                    combined_demand["adjustment_factor"] = 1.0
                    combined_demand["adjustment_method"] = "no_adjustment"
            else:
                combined_demand["original_demand_m3"] = combined_demand["net_demand_m3"]
                combined_demand["adjusted_demand_m3"] = combined_demand["net_demand_m3"]
                combined_demand["adjustment_factor"] = 1.0
                combined_demand["adjustment_method"] = "no_adjustment"

            awd_demand = await self._calculate_awd_demand(plot, combined_demand['net_demand_m3'], target_date)

            row = {
                "plot_id": plot_id,
                "section_id": section_id,
                "zone": plot.get("zone"),
                "date": target_date,
                "ros_demand_m3": ros_demand.get('net_demand_m3', 0),
                "aquacrop_demand_m3": aquacrop_demand.get('net_demand_m3', 0),
                "awd_demand_m3": awd_demand.get('awd_demand_m3', 0),
                "combined_demand_m3": combined_demand['net_demand_m3'],
                "original_demand_m3": combined_demand.get('original_demand_m3', combined_demand['net_demand_m3']),
                "adjusted_demand_m3": combined_demand.get('adjusted_demand_m3', combined_demand['net_demand_m3']),
                "water_level_m": combined_demand.get('water_level_m'),
                "adjustment_factor": combined_demand.get('adjustment_factor', 1.0),
                "adjustment_method": combined_demand.get('adjustment_method', 'none'),
                "water_level_data_quality": combined_demand.get('water_level_data_quality'),
                "crop_type": plot['crop_type'],
                "growth_stage": combined_demand.get('growth_stage'),
                "stress_level": combined_demand.get('stress_level'),
                "area_rai": plot['area_rai'],
                "source": combined_demand['source'],
                "awd_enabled": awd_demand.get('awd_enabled', False),
                "awd_water_saved_m3": awd_demand.get('water_saved_m3', 0),
                "awd_savings_percent": awd_demand.get('savings_percent', 0),
            }
            _validate_daily_demand_row(row)
            daily_demands[plot_id] = row

        if persist and daily_demands:
            await self._store_daily_demands(daily_demands)

        return daily_demands
    
    async def _calculate_ros_demand(
        self,
        plot: Dict,
        date: date,
        crop_week: int
    ) -> Dict:
        """Calculate water demand using ROS service"""
        try:
            # Get weekly water level if available
            weekly_water_level = None
            if self.water_level_client and plot.get('section_id'):
                try:
                    # Get aggregated weekly water level from ROS
                    weekly_level_data = await self.ros_client.get_weekly_water_level({
                        "areaId": plot['section_id'],
                        "areaType": "section",
                        "calendarWeek": date.isocalendar()[1],
                        "calendarYear": date.year
                    })
                    if weekly_level_data:
                        weekly_water_level = weekly_level_data.get('avgWaterLevelM')
                except Exception as e:
                    self.logger.warning(
                        "Failed to get weekly water level",
                        section_id=plot['section_id'],
                        error_type=type(e).__name__
                    )
            
            # Get water demand with water level
            demand_input = {
                "areaId": plot['plot_id'],
                "cropType": plot['crop_type'],
                "areaType": "plot",
                "areaRai": plot['area_rai'],
                "cropWeek": crop_week,
                "calendarWeek": date.isocalendar()[1],
                "calendarYear": date.year,
                "growthStage": self._get_growth_stage(plot['crop_type'], crop_week)
            }
            
            # Add water level if available
            if weekly_water_level is not None:
                demand_input["waterLevel"] = weekly_water_level
            
            demand = await self.ros_client.calculate_water_demand(demand_input)
            
            if isinstance(demand, dict) and "netWaterDemandM3" in demand:
                raw_net = demand.get("netWaterDemandM3")
                weekly_net = _parse_finite_number(raw_net)
                if weekly_net is None:
                    return {
                        "net_demand_m3": None,
                        "source": "ros",
                        "status": "no_data" if raw_net is None else "invalid_data",
                    }
                # Convert weekly to daily demand
                demand["net_demand_m3"] = weekly_net / 7
                demand["source"] = "ros"
                demand["status"] = "ok"
                return demand

            return {"net_demand_m3": None, "source": "ros", "status": "no_data"}
            
        except Exception as e:
            self.logger.error(
                "Failed to calculate ROS demand",
                plot_id=plot['plot_id'],
                error_type=type(e).__name__
            )
            return {
                "net_demand_m3": None,
                "source": "ros",
                "status": "unavailable",
                "error": type(e).__name__,
            }
    
    async def _get_aquacrop_demand(
        self,
        plot_id: str,
        date: date,
        *,
        area_rai: Optional[Any] = None,
    ) -> Dict:
        """Get AquaCrop demand from processed geopackage data using authoritative plot area."""
        if area_rai is None:
            return {"net_demand_m3": None, "source": "aquacrop", "status": "missing_area"}
        area_val = _parse_finite_number(area_rai)
        if area_val is None:
            return {"net_demand_m3": None, "source": "aquacrop", "status": "invalid_area"}
        try:
            async with self.db.get_connection() as conn:
                query = """
                    SELECT 
                        net_irrigation_mm,
                        gross_irrigation_mm,
                        soil_moisture_percent,
                        crop_stage,
                        water_stress_level,
                        processing_date
                    FROM ros_gis.aquacrop_results
                    WHERE plot_id = $1
                        AND calculation_date = $2
                    ORDER BY processing_date DESC
                    LIMIT 1
                """
                result = await conn.fetchrow(query, plot_id, date)
                if result:
                    net_mm = _parse_finite_number(result["net_irrigation_mm"])
                    gross_mm = _parse_finite_number(result["gross_irrigation_mm"])
                    if net_mm is None or gross_mm is None:
                        return {
                            "net_demand_m3": None,
                            "source": "aquacrop",
                            "status": "invalid_data",
                        }
                    # Convert mm to m³ (1mm on 1 rai = 1.6 m³), normalizing Decimal/numeric.
                    net_demand_m3 = net_mm * area_val * 1.6
                    gross_demand_m3 = gross_mm * area_val * 1.6
                    if not (math.isfinite(net_demand_m3) and math.isfinite(gross_demand_m3)):
                        return {
                            "net_demand_m3": None,
                            "source": "aquacrop",
                            "status": "invalid_data",
                        }
                    return {
                        "net_demand_m3": net_demand_m3,
                        "gross_demand_m3": gross_demand_m3,
                        "soil_moisture": result["soil_moisture_percent"],
                        "growth_stage": result["crop_stage"],
                        "stress_level": result["water_stress_level"],
                        "source": "aquacrop",
                        "status": "ok",
                    }
                return {"net_demand_m3": None, "source": "aquacrop", "status": "no_data"}
        except Exception as e:
            self.logger.error(
                "Failed to get AquaCrop demand",
                plot_id=plot_id,
                error_type=type(e).__name__,
            )
            return {
                "net_demand_m3": None,
                "source": "aquacrop",
                "status": "error",
                "error": type(e).__name__,
            }
    
    def _combine_demands(
        self,
        ros_demand: Dict,
        aquacrop_demand: Dict
    ) -> Dict:
        """Combine ROS and AquaCrop demands using configured strategy"""
        # Strategy options:
        # 1. Use AquaCrop if available (more accurate with actual field data)
        # 2. Average both
        # 3. Use maximum (conservative)
        # 4. Weighted average based on confidence
        
        getter = getattr(self, "_settings_getter", get_settings)
        strategy = getter().demand_combination_strategy  # Default: "aquacrop_priority"
        ros_ok = _is_demand_source_available(ros_demand)
        aqua_ok = _is_demand_source_available(aquacrop_demand)

        if not ros_ok and not aqua_ok:
            return {
                "net_demand_m3": None,
                "source": "unavailable",
                "status": "unavailable",
            }

        ros_val = _parse_finite_number(ros_demand.get("net_demand_m3")) if ros_ok else None
        aqua_val = _parse_finite_number(aquacrop_demand.get("net_demand_m3")) if aqua_ok else None

        if strategy == "aquacrop_priority":
            if aqua_ok and aqua_val is not None:
                return {
                    **aquacrop_demand,
                    "net_demand_m3": aqua_val,
                    "source": "aquacrop",
                    "ros_backup": ros_val,
                }
            return {
                **ros_demand,
                "net_demand_m3": ros_val,
                "source": "ros",
                "aquacrop_status": aquacrop_demand.get("status", "unavailable"),
            }

        elif strategy == "average":
            if ros_ok and aqua_ok and ros_val is not None and aqua_val is not None:
                return {
                    "net_demand_m3": _safe_average_finite(ros_val, aqua_val),
                    "source": "combined_average",
                    "ros_demand_m3": ros_val,
                    "aquacrop_demand_m3": aqua_val,
                    "growth_stage": aquacrop_demand.get("growth_stage") or ros_demand.get("growth_stage"),
                    "stress_level": aquacrop_demand.get("stress_level") or ros_demand.get("stress_level"),
                }
            if ros_ok and ros_val is not None:
                return {**ros_demand, "net_demand_m3": ros_val, "source": "ros_only"}
            return {**aquacrop_demand, "net_demand_m3": aqua_val, "source": "aquacrop_only"}

        elif strategy == "maximum":
            if ros_ok and aqua_ok and ros_val is not None and aqua_val is not None:
                if ros_val >= aqua_val:
                    return {**ros_demand, "net_demand_m3": ros_val, "source": "ros_maximum"}
                return {**aquacrop_demand, "net_demand_m3": aqua_val, "source": "aquacrop_maximum"}
            if ros_ok and ros_val is not None:
                return {**ros_demand, "net_demand_m3": ros_val, "source": "ros_maximum"}
            return {**aquacrop_demand, "net_demand_m3": aqua_val, "source": "aquacrop_maximum"}

        else:
            if ros_ok and ros_val is not None:
                return {**ros_demand, "net_demand_m3": ros_val, "source": "ros_default"}
            return {**aquacrop_demand, "net_demand_m3": aqua_val, "source": "aquacrop_fallback"}
    
    async def _calculate_awd_demand(
        self, 
        plot: Dict,
        standard_demand_m3: float,
        date: date
    ) -> Dict:
        """Calculate AWD (Alternate Wetting and Drying) demand for a plot"""
        from ..services.awd_integration import AWDIntegrationService
        
        awd_service = getattr(self, "awd_service", None)
        owns_awd = awd_service is None
        if owns_awd:
            from ..clients.awd_client import AWDControlClient

            awd_service = AWDIntegrationService(
                client=AWDControlClient(
                    settings_getter=getattr(self, "_settings_getter", get_settings)
                )
            )
        
        try:
            # Check if AWD is enabled for this plot
            awd_status = await awd_service.client.get_plot_status(plot['plot_id'])
        finally:
            if owns_awd:
                await awd_service.close()
        
        standard_val = _parse_finite_number(standard_demand_m3)
        if standard_val is None:
            raise ValueError("Invalid standard_demand_m3")

        if not awd_status or not awd_status.get('is_active'):
            return {
                "awd_enabled": False,
                "awd_demand_m3": standard_val,  # Use standard demand if AWD not enabled
                "water_saved_m3": 0,
                "savings_percent": 0
            }

        # Get and validate AWD parameters
        irrigation_interval = _parse_finite_number(awd_status.get('irrigation_interval_days', 7))
        if irrigation_interval is None or irrigation_interval <= 0:
            raise ValueError("Invalid irrigation_interval_days")
        soil_moisture_threshold = _parse_finite_number(awd_status.get('soil_moisture_threshold', 0.7))
        if soil_moisture_threshold is None:
            raise ValueError("Invalid soil_moisture_threshold")
        ponding_depth = _parse_finite_number(awd_status.get('ponding_depth_cm', 5))
        if ponding_depth is None:
            raise ValueError("Invalid ponding_depth_cm")

        # Calculate reduction factor based on AWD parameters
        # AWD typically saves 15-30% water
        if irrigation_interval <= 5:
            reduction_factor = 0.85  # 15% savings
        elif irrigation_interval <= 7:
            reduction_factor = 0.75  # 25% savings  
        else:
            reduction_factor = 0.70  # 30% savings

        # Adjust for soil moisture threshold
        reduction_factor = reduction_factor + ((1 - soil_moisture_threshold) * 0.1)

        # Ensure reduction factor is within reasonable bounds
        reduction_factor = max(0.6, min(0.9, reduction_factor))

        # Calculate AWD demand
        awd_demand_raw = standard_val * reduction_factor
        water_saved_raw = standard_val - awd_demand_raw
        savings_raw = (water_saved_raw / standard_val) * 100 if standard_val > 0 else 0.0
        awd_demand_m3 = round(awd_demand_raw, 2)
        water_saved_m3 = round(water_saved_raw, 2)
        savings_percent = round(savings_raw, 2)
        if not math.isfinite(awd_demand_m3):
            raise ValueError("Invalid awd_demand_m3")
        if not math.isfinite(water_saved_m3):
            raise ValueError("Invalid awd_water_saved_m3")
        if not math.isfinite(savings_percent):
            raise ValueError("Invalid awd_savings_percent")

        return {
            "awd_enabled": True,
            "awd_demand_m3": awd_demand_m3,
            "water_saved_m3": water_saved_m3,
            "savings_percent": savings_percent,
            "irrigation_interval_days": irrigation_interval,
            "ponding_depth_cm": ponding_depth,
            "soil_moisture_threshold": soil_moisture_threshold,
            "next_irrigation_date": awd_status.get('next_irrigation_date')
        }
    
    async def accumulate_to_control_interval(
        self,
        start_date: date,
        interval: ControlInterval,
        zones: Optional[List[int]] = None
    ) -> Dict[str, Dict]:
        """
        Accumulate daily demands to control interval
        
        Args:
            start_date: Start date of the interval
            interval: Control interval (weekly/biweekly/monthly)
            zones: Specific zones to process
            
        Returns:
            Accumulated demands by section with delivery scheduling info
        """
        # Determine end date based on interval
        if interval == ControlInterval.WEEKLY:
            end_date = start_date + timedelta(days=7)
        elif interval == ControlInterval.BIWEEKLY:
            end_date = start_date + timedelta(days=14)
        elif interval == ControlInterval.MONTHLY:
            # Get last day of month
            next_month = start_date.replace(day=28) + timedelta(days=4)
            end_date = next_month - timedelta(days=next_month.day)
        else:
            end_date = start_date + timedelta(days=7)
        
        self.logger.info(
            "Accumulating demands for control interval",
            start_date=start_date.isoformat(),
            end_date=end_date.isoformat(),
            interval=interval.value
        )
        
        # Get all daily demands for the period
        daily_demands = await self._get_stored_daily_demands(
            start_date,
            end_date,
            zones
        )
        
        # Aggregate by section and irrigation infrastructure
        section_demands = defaultdict(lambda: {
            "total_demand_m3": 0,
            "plots": [],
            "days_with_demand": 0,
            "peak_daily_demand_m3": 0,
            "avg_daily_demand_m3": 0,
            "delivery_gate": None,
            "irrigation_channel": None
        })
        
        # Group by section
        for demand in daily_demands:
            section_id = demand['section_id']
            section = section_demands[section_id]
            combined_val = _parse_finite_number(demand.get('combined_demand_m3'))
            if combined_val is None:
                raise ValueError("Invalid combined_demand_m3")

            section['total_demand_m3'] = _safe_add_finite(
                float(section['total_demand_m3']),
                combined_val,
                "total_demand_m3",
            )
            section['plots'].append(demand['plot_id'])
            section['days_with_demand'] += 1 if combined_val > 0 else 0
            section['peak_daily_demand_m3'] = max(
                float(section['peak_daily_demand_m3']),
                combined_val,
            )

            # Get delivery infrastructure
            if not section['delivery_gate']:
                gate_info = await self._get_delivery_infrastructure(section_id)
                section['delivery_gate'] = gate_info['delivery_gate']
                section['irrigation_channel'] = gate_info['irrigation_channel']

        # Calculate averages and prepare for scheduling
        days = (end_date - start_date).days
        if days <= 0:
            raise ValueError("Invalid accumulation interval")
        for section_id, section in section_demands.items():
            avg_daily = section['total_demand_m3'] / days
            if not math.isfinite(avg_daily):
                raise ValueError("Invalid avg_daily_demand_m3")
            section['avg_daily_demand_m3'] = avg_daily
            section['section_id'] = section_id
            section['control_interval'] = interval.value
            section['start_date'] = start_date.isoformat()
            section['end_date'] = end_date.isoformat()
            
            # Remove duplicates from plots list
            section['plots'] = list(set(section['plots']))
            section['plot_count'] = len(section['plots'])
        
        # Aggregate by irrigation infrastructure
        channel_demands = await self._aggregate_by_channel(dict(section_demands))
        
        return {
            "section_demands": dict(section_demands),
            "channel_demands": channel_demands,
            "interval": {
                "type": interval.value,
                "start": start_date.isoformat(),
                "end": end_date.isoformat(),
                "days": (end_date - start_date).days
            }
        }
    
    async def _aggregate_by_channel(
        self,
        section_demands: Dict[str, Dict]
    ) -> Dict[str, Dict]:
        """Aggregate demands by common irrigation channels"""
        channel_demands = defaultdict(lambda: {
            "total_demand_m3": 0,
            "sections": [],
            "total_plots": 0,
            "peak_flow_required_m3s": 0,
            "delivery_gates": set()
        })
        
        for section_id, demand in section_demands.items():
            channel = demand.get('irrigation_channel', 'unknown')
            gate = demand.get('delivery_gate', 'unknown')
            sec_total = _parse_finite_number(demand.get('total_demand_m3'))
            if sec_total is None:
                raise ValueError("Invalid total_demand_m3")
            sec_peak = _parse_finite_number(demand.get('peak_daily_demand_m3'))
            if sec_peak is None:
                raise ValueError("Invalid peak_daily_demand_m3")

            ch_demand = channel_demands[channel]
            ch_demand['total_demand_m3'] = _safe_add_finite(
                float(ch_demand['total_demand_m3']),
                sec_total,
                "channel_total_demand_m3",
            )
            ch_demand['sections'].append(section_id)
            ch_demand['total_plots'] += demand['plot_count']
            ch_demand['delivery_gates'].add(gate)

            # Calculate peak flow (assuming 8-hour delivery window)
            peak_flow = sec_peak / (8 * 3600)
            if not math.isfinite(peak_flow):
                raise ValueError("Invalid peak_flow_required_m3s")
            ch_demand['peak_flow_required_m3s'] = _safe_add_finite(
                float(ch_demand['peak_flow_required_m3s']),
                peak_flow,
                "peak_flow_required_m3s",
            )
        
        # Convert sets to lists for JSON serialization
        for channel, data in channel_demands.items():
            data['delivery_gates'] = list(data['delivery_gates'])
            data['channel_id'] = channel
            data['section_count'] = len(data['sections'])
        
        return dict(channel_demands)
    
    async def _get_active_plots(
        self,
        zones: Optional[List[int]] = None,
        *,
        sections: Optional[List[str]] = None,
    ) -> List[Dict]:
        """Get all active plots/sections.

        Mock plots are served ONLY under the explicit USE_MOCK_SERVER profile.
        A real-mode dependency failure must abort the run — never fabricate
        demand inputs (WAVE_2-4_PLAN §1.5 finding #10).
        """
        if getattr(self, "_settings_getter", get_settings)().use_mock_server:
            plots = self._get_mock_plots(zones)
            if sections is not None:
                allowed = set(sections)
                plots = [p for p in plots if p.get("section_id") in allowed]
            return plots

        try:
            async with self.db.get_connection() as conn:
                conditions = ["p.status = 'active'"]
                params: list = []

                if zones is not None:
                    params.append(zones)
                    conditions.append(f"p.zone = ANY(${len(params)})")
                if sections is not None:
                    params.append(list(sections))
                    conditions.append(f"p.section_id = ANY(${len(params)})")

                where_clause = " AND ".join(conditions)

                query = f"""
                    SELECT
                        p.plot_id,
                        p.section_id,
                        p.zone,
                        p.area_rai,
                        p.crop_type,
                        p.planting_date,
                        p.expected_harvest_date,
                        s.delivery_gate,
                        s.elevation_m
                    FROM ros_gis.plots p
                    JOIN ros_gis.sections s ON p.section_id = s.section_id
                    WHERE {where_clause}
                    ORDER BY p.zone, p.section_id, p.plot_id
                """

                results = await conn.fetch(query, *params)

                return [dict(row) for row in results]
        except Exception as e:
            self.logger.error("Failed to get active plots", error_type=type(e).__name__)
            raise
    
    def _get_mock_plots(self, zones: Optional[List[int]] = None) -> List[Dict]:
        """Get mock plot data for testing"""
        mock_plots = []
        zones_to_use = zones or [2, 3, 5, 6]
        
        for zone in zones_to_use:
            for section in ['A', 'B', 'C', 'D']:
                for plot in range(1, 6):  # 5 plots per section
                    mock_plots.append({
                        'plot_id': f"Z{zone}S{section}P{plot}",
                        'section_id': f"Zone_{zone}_Section_{section}",
                        'zone': zone,
                        'area_rai': 20 + (plot * 5),  # 20-45 rai per plot
                        'crop_type': 'rice' if zone in [2, 3] else 'sugarcane',
                        'planting_date': (datetime.now() - timedelta(days=30)).date(),
                        'expected_harvest_date': (datetime.now() + timedelta(days=90)).date(),
                        'delivery_gate': f"M(0,{2 if zone in [2,3] else 5})->Zone_{zone}",
                        'elevation_m': 220 - (zone * 0.5)
                    })
        
        return mock_plots
    
    async def _store_daily_demands(self, demands: Dict[str, Dict]) -> None:
        """Store calculated daily demands after full-batch pre-connection validation."""
        for demand in demands.values():
            _validate_daily_demand_row(demand)
        try:
            async with self.db.get_connection() as conn:
                # Prepare bulk insert
                values = []
                for plot_id, demand in demands.items():
                    values.append((
                        plot_id,
                        demand['section_id'],
                        demand['date'],
                        demand['ros_demand_m3'],
                        demand['aquacrop_demand_m3'],
                        demand['combined_demand_m3'],
                        demand['crop_type'],
                        demand['growth_stage'],
                        demand['stress_level'],
                        demand['area_rai'],
                        demand['source'],
                        demand.get('original_demand_m3'),
                        demand.get('adjusted_demand_m3', demand['combined_demand_m3']),  # Use combined if no adjusted
                        demand.get('water_level_m'),
                        demand.get('adjustment_factor', 1.0),
                        demand.get('adjustment_method', 'none'),
                        demand.get('water_level_data_quality')
                    ))
                
                # Bulk insert
                await conn.executemany(
                    """
                    INSERT INTO ros_gis.daily_demands
                    (plot_id, section_id, date, ros_demand_m3, aquacrop_demand_m3,
                     combined_demand_m3, crop_type, growth_stage, stress_level,
                     area_rai, source, original_demand_m3, adjusted_demand_m3,
                     water_level_m, adjustment_factor, adjustment_method,
                     water_level_data_quality)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17)
                    ON CONFLICT (plot_id, date) DO UPDATE SET
                        ros_demand_m3 = EXCLUDED.ros_demand_m3,
                        aquacrop_demand_m3 = EXCLUDED.aquacrop_demand_m3,
                        combined_demand_m3 = EXCLUDED.combined_demand_m3,
                        growth_stage = EXCLUDED.growth_stage,
                        stress_level = EXCLUDED.stress_level,
                        source = EXCLUDED.source,
                        original_demand_m3 = EXCLUDED.original_demand_m3,
                        adjusted_demand_m3 = EXCLUDED.adjusted_demand_m3,
                        water_level_m = EXCLUDED.water_level_m,
                        adjustment_factor = EXCLUDED.adjustment_factor,
                        adjustment_method = EXCLUDED.adjustment_method,
                        water_level_data_quality = EXCLUDED.water_level_data_quality,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    values
                )
                
                self.logger.info(
                    "Stored daily demands",
                    count=len(values)
                )
                
        except Exception as e:
            self.logger.error("Failed to store daily demands", error_type=type(e).__name__)
            raise
    
    async def _get_stored_daily_demands(
        self,
        start_date: date,
        end_date: date,
        zones: Optional[List[int]] = None
    ) -> List[Dict]:
        """Retrieve stored daily demands for a date range"""
        try:
            async with self.db.get_connection() as conn:
                conditions = [
                    "date >= $1",
                    "date < $2"
                ]
                params = [start_date, end_date]
                
                if zones:
                    conditions.append(f"zone = ANY($3)")
                    params.append(zones)
                
                where_clause = " AND ".join(conditions)
                
                query = f"""
                    SELECT 
                        dd.*,
                        s.zone,
                        s.delivery_gate
                    FROM ros_gis.daily_demands dd
                    JOIN ros_gis.sections s ON dd.section_id = s.section_id
                    WHERE {where_clause}
                    ORDER BY dd.date, dd.section_id, dd.plot_id
                """
                
                results = await conn.fetch(query, *params)
                return [dict(row) for row in results]
                
        except Exception as e:
            self.logger.error(
                "Failed to get stored demands",
                error_type=type(e).__name__
            )
            return []
    
    async def _get_delivery_infrastructure(
        self,
        section_id: str
    ) -> Dict[str, str]:
        """Get delivery gate and irrigation channel for a section"""
        try:
            async with self.db.get_connection() as conn:
                query = """
                    SELECT 
                        s.delivery_gate,
                        gm.irrigation_channel,
                        gm.gate_id
                    FROM ros_gis.sections s
                    LEFT JOIN ros_gis.gate_mappings gm ON s.section_id = gm.section_id
                    WHERE s.section_id = $1
                """
                
                result = await conn.fetchrow(query, section_id)
                
                if result:
                    return {
                        "delivery_gate": result['delivery_gate'] or result['gate_id'],
                        "irrigation_channel": result['irrigation_channel'] or 'main'
                    }
                
                # Default based on zone
                zone = int(section_id.split('_')[1]) if '_' in section_id else 1
                return {
                    "delivery_gate": f"M(0,{2 if zone in [2,3] else 5})->Zone_{zone}",
                    "irrigation_channel": f"channel_zone_{zone}"
                }
                
        except Exception as e:
            self.logger.error(
                "Failed to get delivery infrastructure",
                section_id=section_id,
                error_type=type(e).__name__
            )
            return {
                "delivery_gate": "unknown",
                "irrigation_channel": "unknown"
            }
    
    def _get_growth_stage(self, crop_type: str, crop_week: int) -> str:
        """Determine growth stage based on crop type and week"""
        if crop_type == "rice":
            if crop_week <= 3:
                return "seedling"
            elif crop_week <= 7:
                return "tillering"
            elif crop_week <= 11:
                return "flowering"
            elif crop_week <= 14:
                return "grain_filling"
            else:
                return "maturity"
        elif crop_type == "sugarcane":
            if crop_week <= 12:
                return "germination"
            elif crop_week <= 28:
                return "tillering"
            elif crop_week <= 40:
                return "grand_growth"
            elif crop_week <= 48:
                return "ripening"
            else:
                return "maturity"
        else:
            return "vegetative"
