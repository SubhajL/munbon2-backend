from datetime import datetime
from typing import List, Optional, Dict, Any
from uuid import UUID
import structlog

from ..db import DatabaseManager, TimeSeriesStoreUnavailableError
from ..schemas import (
    FlowReading,
    FlowReadingCreate,
    FlowHistory,
    FlowAggregate,
    RealtimeFlowResponse,
    WaterLevel,
    FlowForecast,
)

logger = structlog.get_logger()

_RETIRED_TIMESERIES_MESSAGE = "Legacy InfluxDB time-series store has been retired"


class FlowService:
    """Service for flow data operations."""

    def __init__(self, db_manager: DatabaseManager):
        self.db = db_manager

    async def get_realtime_flow(
        self, location_ids: List[UUID]
    ) -> List[RealtimeFlowResponse]:
        """Real-time flow reads backed by retired InfluxDB fail closed (503)."""
        raise TimeSeriesStoreUnavailableError(_RETIRED_TIMESERIES_MESSAGE)

    async def get_current_levels(
        self, location_ids: List[UUID]
    ) -> List[WaterLevel]:
        """Current water-level reads backed by retired InfluxDB fail closed (503)."""
        raise TimeSeriesStoreUnavailableError(_RETIRED_TIMESERIES_MESSAGE)

    async def get_level_forecasts(
        self, location_ids: List[UUID], horizon_hours: int = 24
    ) -> List[FlowForecast]:
        """Water-level forecasts backed by retired InfluxDB fail closed (503)."""
        raise TimeSeriesStoreUnavailableError(_RETIRED_TIMESERIES_MESSAGE)

    async def get_flow_history(
        self,
        location_id: UUID,
        start_time: datetime,
        end_time: datetime,
        interval: str,
        aggregation: str,
    ) -> FlowHistory:
        """Get historical flow data with aggregation."""
        try:
            data = await self.db.timescale.get_flow_history(
                location_id=str(location_id),
                start_time=start_time,
                end_time=end_time,
                interval=interval,
            )

            aggregates = [
                FlowAggregate(
                    time=record["bucket"],
                    location_id=location_id,
                    channel_id=record["channel_id"],
                    avg_flow_rate=float(record["avg_flow_rate"] or 0),
                    max_flow_rate=float(record["max_flow_rate"] or 0),
                    min_flow_rate=float(record["min_flow_rate"] or 0),
                    total_volume=float(record["total_volume"] or 0),
                    avg_water_level=float(record["avg_water_level"] or 0),
                    quality_score=1.0,
                )
                for record in data
            ]

            if aggregates:
                flow_rates = [a.avg_flow_rate for a in aggregates]
                volumes = [a.total_volume for a in aggregates]
                statistics = {
                    "avg_flow_rate": sum(flow_rates) / len(flow_rates),
                    "max_flow_rate": max(a.max_flow_rate for a in aggregates),
                    "min_flow_rate": min(a.min_flow_rate for a in aggregates),
                    "total_volume": sum(volumes),
                    "data_points": len(aggregates),
                }
            else:
                statistics = {
                    "avg_flow_rate": 0,
                    "max_flow_rate": 0,
                    "min_flow_rate": 0,
                    "total_volume": 0,
                    "data_points": 0,
                }

            return FlowHistory(
                location_id=location_id,
                channel_id=aggregates[0].channel_id if aggregates else "main",
                start_time=start_time,
                end_time=end_time,
                interval=interval,
                data=aggregates,
                statistics=statistics,
            )

        except Exception as e:
            logger.error("Failed to get flow history", error_type=type(e).__name__)
            raise

    async def ingest_flow_data(self, readings: List[FlowReadingCreate]) -> int:
        """Flow ingestion backed by retired InfluxDB fails closed (503)."""
        raise TimeSeriesStoreUnavailableError(_RETIRED_TIMESERIES_MESSAGE)

    async def get_latest_reading(
        self, location_id: UUID, channel_id: str
    ) -> Optional[FlowReading]:
        """Return cached latest flow reading from Redis; fail closed on miss."""
        try:
            cached_data = await self.db.redis.get_latest_flow_data(str(location_id))
            if cached_data:
                sensors = await self.db.postgres.get_location_sensors(location_id)
                sensor = next(
                    (s for s in sensors if s["channel_id"] == channel_id),
                    sensors[0] if sensors else None,
                )
                if sensor:
                    return FlowReading(
                        sensor_id=sensor["sensor_id"],
                        location_id=location_id,
                        channel_id=channel_id,
                        timestamp=datetime.fromisoformat(cached_data["timestamp"]),
                        flow_rate=cached_data["flow_rate"],
                        velocity=cached_data.get("velocity", 0),
                        water_level=cached_data.get("water_level", 0),
                        pressure=cached_data.get("pressure", 0),
                        quality_flag=1,
                        sensor_type=sensor["sensor_type"],
                    )
        except Exception as e:
            logger.error("Failed to get latest reading", error_type=type(e).__name__)
            raise

        raise TimeSeriesStoreUnavailableError(_RETIRED_TIMESERIES_MESSAGE)

    async def get_flow_statistics(
        self, location_id: UUID, start_time: datetime, end_time: datetime
    ) -> Dict[str, Any]:
        """Flow statistics backed by retired InfluxDB fail closed (503)."""
        raise TimeSeriesStoreUnavailableError(_RETIRED_TIMESERIES_MESSAGE)
