"""Daily Demand Scheduler Service (injectable, fixed asyncpg context & date handling)."""

from __future__ import annotations

import asyncio
from datetime import date, datetime
import math
from typing import Any, Awaitable, Callable, Dict, List, Optional

import aiocron

from ..config import get_settings
from ..core import get_logger
from ..db import DatabaseManager
from .daily_demand_calculator import DailyDemandCalculator

logger = get_logger(__name__)


def _extract_zone_from_section_id(section_id: str) -> Optional[int]:
    """Extract authoritative zone number from canonical 01-ZZ-01-SS or legacy Zone_Z_*."""
    if not isinstance(section_id, str):
        return None
    raw = section_id.strip()
    parts = raw.split("-")
    if len(parts) == 4 and parts[0] == "01" and parts[1].isdigit():
        zone = int(parts[1])
        return zone if 1 <= zone <= 6 else None
    if raw.startswith("Zone_"):
        legacy_parts = raw.split("_")
        if len(legacy_parts) >= 2 and legacy_parts[1].isdigit():
            zone = int(legacy_parts[1])
            return zone if 1 <= zone <= 6 else None
    return None


def _coerce_sql_date(value: Any) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, str):
        return date.fromisoformat(value)
    raise ValueError("daily demand date must be a date or ISO date string")


class DailyDemandScheduler:
    """Schedules and manages daily water demand calculations."""

    def __init__(
        self,
        *,
        db_manager: Optional[Any] = None,
        calculator: Optional[Any] = None,
        publisher: Optional[Callable[..., Awaitable[Any]]] = None,
        settings_getter: Optional[Callable[[], Any]] = None,
    ) -> None:
        self.logger = logger.bind(service="daily_demand_scheduler")
        self._settings_getter = settings_getter if callable(settings_getter) else get_settings
        self.db = (
            db_manager
            if db_manager is not None
            else DatabaseManager(settings_getter=self._settings_getter)
        )
        self.calculator = (
            calculator
            if calculator is not None
            else DailyDemandCalculator(
                db_manager=self.db, settings_getter=self._settings_getter
            )
        )
        self._publisher = publisher
        self.daily_task = None
        self._initial_task: Optional[asyncio.Task[Any]] = None
        self.is_running = False

    async def start_scheduler(self) -> None:
        if self.is_running:
            self.logger.warning("Daily scheduler already running")
            return
        self.daily_task = aiocron.crontab("0 2 * * *", func=self.run_daily_calculation)
        self.is_running = True
        self.logger.info("Daily demand scheduler started (runs at 2:00 AM)")
        if self._settings_getter().environment == "development":
            self.logger.info("Development mode: Running initial calculation")
            self._initial_task = asyncio.create_task(self.run_daily_calculation())

    def stop_scheduler(self) -> None:
        if self.daily_task:
            self.daily_task.stop()
            self.daily_task = None
        self.is_running = False
        if self._initial_task is not None and not self._initial_task.done():
            self._initial_task.cancel()
        self._initial_task = None
        self.logger.info("Daily demand scheduler stopped")

    async def run_daily_calculation(self, target_date: Optional[date] = None) -> None:
        start_time = datetime.now()
        calculation_date = target_date if target_date is not None else date.today()
        try:
            self.logger.info(
                "Starting daily demand calculation",
                date=calculation_date.isoformat(),
            )
            season_config = await self._get_active_season_config()
            if not season_config:
                self.logger.warning("No active crop season found, skipping calculation")
                return
            zones = await self._get_zones_to_calculate(season_config)
            selected_sections: Optional[set[str]] = None
            calc_kwargs: Dict[str, Any] = {"persist": False}
            if season_config.get("coverage_type") == "sections":
                selected_sections = set(season_config.get("selected_sections") or [])
                import inspect

                calc_sig = inspect.signature(self.calculator.calculate_daily_demands)
                if "sections" in calc_sig.parameters:
                    calc_kwargs["sections"] = list(selected_sections)
            # Single persistence owner per scheduled run: scheduler writes once.
            daily_demands = await self.calculator.calculate_daily_demands(
                calculation_date, zones, **calc_kwargs
            )
            if selected_sections is not None:
                daily_demands = {
                    pid: d
                    for pid, d in daily_demands.items()
                    if d.get("section_id") in selected_sections
                }
            if not daily_demands:
                self.logger.warning(
                    "No usable daily demands calculated; skipping persistence and publish",
                    date=calculation_date.isoformat(),
                )
                return
            for pid, entry in daily_demands.items():
                val = entry.get("combined_demand_m3")
                if (
                    not isinstance(val, (int, float))
                    or isinstance(val, bool)
                    or not math.isfinite(val)
                ):
                    raise ValueError(
                        f"Invalid combined_demand_m3 for plot {pid!r} in daily demand batch"
                    )
            stored_count = await self._store_daily_demands_batch(
                daily_demands, season_config["config_id"]
            )
            aggregations = await self._aggregate_spatial_levels(
                daily_demands, calculation_date, season_config["config_id"]
            )
            duration = (datetime.now() - start_time).total_seconds()
            self.logger.info(
                "Daily demand calculation completed",
                date=calculation_date.isoformat(),
                plots_calculated=len(daily_demands),
                stored_count=stored_count,
                duration_seconds=duration,
                aggregations=aggregations,
            )
            await self._store_calculation_summary(
                calculation_date,
                len(daily_demands),
                stored_count,
                aggregations,
                duration,
            )
            await self._publish_calculation_updates(calculation_date, aggregations)
        except Exception as e:
            self.logger.error(
                "Daily calculation failed",
                date=calculation_date.isoformat(),
                error_type=type(e).__name__,
            )
            raise

    async def _get_active_season_config(self) -> Optional[Dict]:
        query = """
            SELECT config_id, season_name, season_year,
                   coverage_type, selected_zones, selected_sections,
                   demand_combination_strategy, awd_integration_enabled
            FROM ros_gis.crop_season_config
            WHERE is_active = true
            LIMIT 1
        """
        async with self.db.get_connection() as conn:
            row = await conn.fetchrow(query)
            return dict(row) if row else None

    async def _get_zones_to_calculate(self, season_config: Dict) -> Optional[List[int]]:
        coverage_type = season_config["coverage_type"]
        if coverage_type == "full_munbon":
            return None
        if coverage_type == "zones":
            return season_config["selected_zones"]
        if coverage_type == "sections":
            sections = season_config.get("selected_sections") or []
            parsed_zones = {
                z
                for section_id in sections
                if (z := _extract_zone_from_section_id(section_id)) is not None
            }
            return sorted(parsed_zones) if parsed_zones else []
        return None

    async def _store_daily_demands_batch(
        self, demands: Dict[str, Dict], season_config_id: str
    ) -> int:
        if not demands:
            return 0
        values = [
            (
                plot_id,
                demand["section_id"],
                _coerce_sql_date(demand["date"]),
                demand.get("ros_demand_m3"),
                demand.get("aquacrop_demand_m3"),
                demand["combined_demand_m3"],
                demand.get("crop_type"),
                demand.get("growth_stage"),
                demand.get("stress_level"),
                demand.get("area_rai"),
                demand.get("source"),
                demand.get("original_demand_m3"),
                demand.get("adjusted_demand_m3", demand["combined_demand_m3"]),
                demand.get("water_level_m"),
                demand.get("adjustment_factor", 1.0),
                demand.get("adjustment_method", "none"),
                demand.get("water_level_data_quality"),
                season_config_id,
            )
            for plot_id, demand in demands.items()
        ]
        query = """
            INSERT INTO ros_gis.daily_demands (
                plot_id, section_id, date,
                ros_demand_m3, aquacrop_demand_m3, combined_demand_m3,
                crop_type, growth_stage, stress_level,
                area_rai, source,
                original_demand_m3, adjusted_demand_m3,
                water_level_m, adjustment_factor, adjustment_method,
                water_level_data_quality,
                season_config_id
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18)
            ON CONFLICT (plot_id, date)
            DO UPDATE SET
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
                season_config_id = EXCLUDED.season_config_id,
                updated_at = CURRENT_TIMESTAMP
        """
        async with self.db.get_connection() as conn:
            await conn.executemany(query, values)
        return len(values)

    async def _aggregate_spatial_levels(
        self,
        plot_demands: Dict[str, Dict],
        calculation_date: date,
        season_config_id: str,
    ) -> Dict[str, Any]:
        section_demands: Dict[str, Dict[str, Any]] = {}
        section_zones: Dict[str, int] = {}
        for demand in plot_demands.values():
            section_id = demand["section_id"]
            bucket = section_demands.setdefault(
                section_id,
                {"total_demand_m3": 0, "total_area_rai": 0, "plot_count": 0},
            )
            bucket["total_demand_m3"] += demand["combined_demand_m3"]
            bucket["total_area_rai"] += demand.get("area_rai", 0)
            bucket["plot_count"] += 1
            raw_zone = demand.get("zone")
            if isinstance(raw_zone, int) and not isinstance(raw_zone, bool) and 1 <= raw_zone <= 6:
                section_zones[section_id] = raw_zone
            else:
                parsed_zone = _extract_zone_from_section_id(section_id)
                if parsed_zone is not None:
                    section_zones[section_id] = parsed_zone

        await self._store_section_aggregations(
            section_demands, calculation_date, season_config_id
        )

        zone_demands: Dict[int, Dict[str, Any]] = {}
        for section_id, section_data in section_demands.items():
            zone = section_zones.get(section_id)
            if zone is None:
                continue
            zbucket = zone_demands.setdefault(
                zone,
                {"total_demand_m3": 0, "total_area_rai": 0, "section_count": 0},
            )
            zbucket["total_demand_m3"] += section_data["total_demand_m3"]
            zbucket["total_area_rai"] += section_data["total_area_rai"]
            zbucket["section_count"] += 1

        await self._store_zone_aggregations(
            zone_demands, calculation_date, season_config_id
        )
        munbon_total = sum(z["total_demand_m3"] for z in zone_demands.values())
        munbon_area = sum(z["total_area_rai"] for z in zone_demands.values())
        await self._store_munbon_aggregation(
            munbon_total,
            munbon_area,
            len(zone_demands),
            calculation_date,
            season_config_id,
        )
        return {
            "sections": len(section_demands),
            "zones": len(zone_demands),
            "zone_totals": {z: zdata["total_demand_m3"] for z, zdata in zone_demands.items()},
            "munbon_total_m3": munbon_total,
        }

    async def _store_section_aggregations(
        self, section_demands: Dict, calculation_date: date, season_config_id: str
    ) -> None:
        if not section_demands:
            return
        query = """
            INSERT INTO ros_gis.daily_demand_aggregations (
                aggregation_level, area_id, date,
                total_demand_m3, total_area_rai, unit_count,
                season_config_id
            ) VALUES ('section', $1, $2, $3, $4, $5, $6)
            ON CONFLICT (aggregation_level, area_id, date)
            DO UPDATE SET
                total_demand_m3 = EXCLUDED.total_demand_m3,
                total_area_rai = EXCLUDED.total_area_rai,
                unit_count = EXCLUDED.unit_count,
                updated_at = CURRENT_TIMESTAMP
        """
        values = [
            (
                section_id,
                calculation_date,
                data["total_demand_m3"],
                data["total_area_rai"],
                data["plot_count"],
                season_config_id,
            )
            for section_id, data in section_demands.items()
        ]
        async with self.db.get_connection() as conn:
            await conn.executemany(query, values)

    async def _store_zone_aggregations(
        self, zone_demands: Dict, calculation_date: date, season_config_id: str
    ) -> None:
        if not zone_demands:
            return
        query = """
            INSERT INTO ros_gis.daily_demand_aggregations (
                aggregation_level, area_id, date,
                total_demand_m3, total_area_rai, unit_count,
                season_config_id
            ) VALUES ('zone', $1, $2, $3, $4, $5, $6)
            ON CONFLICT (aggregation_level, area_id, date)
            DO UPDATE SET
                total_demand_m3 = EXCLUDED.total_demand_m3,
                total_area_rai = EXCLUDED.total_area_rai,
                unit_count = EXCLUDED.unit_count,
                updated_at = CURRENT_TIMESTAMP
        """
        values = [
            (
                str(zone),
                calculation_date,
                data["total_demand_m3"],
                data["total_area_rai"],
                data["section_count"],
                season_config_id,
            )
            for zone, data in zone_demands.items()
        ]
        async with self.db.get_connection() as conn:
            await conn.executemany(query, values)

    async def _store_munbon_aggregation(
        self,
        total_demand_m3: float,
        total_area_rai: float,
        zone_count: int,
        calculation_date: date,
        season_config_id: str,
    ) -> None:
        query = """
            INSERT INTO ros_gis.daily_demand_aggregations (
                aggregation_level, area_id, date,
                total_demand_m3, total_area_rai, unit_count,
                season_config_id
            ) VALUES ('munbon', 'munbon', $1, $2, $3, $4, $5)
            ON CONFLICT (aggregation_level, area_id, date)
            DO UPDATE SET
                total_demand_m3 = EXCLUDED.total_demand_m3,
                total_area_rai = EXCLUDED.total_area_rai,
                unit_count = EXCLUDED.unit_count,
                updated_at = CURRENT_TIMESTAMP
        """
        async with self.db.get_connection() as conn:
            await conn.execute(
                query,
                calculation_date,
                total_demand_m3,
                total_area_rai,
                zone_count,
                season_config_id,
            )

    async def _store_calculation_summary(
        self,
        calculation_date: date,
        plots_calculated: int,
        stored_count: int,
        aggregations: Dict,
        duration_seconds: float,
    ) -> None:
        query = """
            INSERT INTO ros_gis.daily_calculation_summary (
                calculation_date, plots_calculated, records_stored,
                sections_aggregated, zones_aggregated,
                munbon_total_m3, duration_seconds, status
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
        """
        status = "success" if stored_count == plots_calculated else "partial"
        async with self.db.get_connection() as conn:
            await conn.execute(
                query,
                calculation_date,
                plots_calculated,
                stored_count,
                aggregations["sections"],
                aggregations["zones"],
                aggregations["munbon_total_m3"],
                duration_seconds,
                status,
            )

    async def _publish_calculation_updates(
        self, calculation_date: date, aggregations: Dict
    ) -> None:
        if self._publisher is not None:
            publish_fn = self._publisher
        else:
            from ..api.subscriptions import publish_demand_update

            publish_fn = publish_demand_update
        zone_totals = aggregations.get("zone_totals") or {}
        for zone, zone_total in sorted(zone_totals.items()):
            await publish_fn(
                section_id=f"zone_{zone}",
                level_type="zone",
                method="daily_batch",
                gross_demand_m3=0,
                net_demand_m3=zone_total,
                trigger="scheduled",
            )
        await publish_fn(
            section_id="munbon",
            level_type="munbon",
            method="daily_batch",
            gross_demand_m3=0,
            net_demand_m3=aggregations["munbon_total_m3"],
            trigger="scheduled",
        )
        self.logger.info(
            "Published demand updates",
            date=calculation_date.isoformat(),
            zones_notified=len(zone_totals),
            munbon_total=aggregations["munbon_total_m3"],
        )

    async def run_manual_calculation(self, target_date: Optional[date] = None) -> None:
        resolved_date = target_date if target_date is not None else date.today()
        self.logger.info(
            "Running manual daily calculation", date=resolved_date.isoformat()
        )
        await self.run_daily_calculation(target_date=resolved_date)


_scheduler_singleton: Optional[DailyDemandScheduler] = None


def get_daily_demand_scheduler() -> DailyDemandScheduler:
    global _scheduler_singleton
    if _scheduler_singleton is None:
        _scheduler_singleton = DailyDemandScheduler()
    return _scheduler_singleton


def __getattr__(name: str) -> Any:
    if name == "daily_demand_scheduler":
        return get_daily_demand_scheduler()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["DailyDemandScheduler", "get_daily_demand_scheduler"]
