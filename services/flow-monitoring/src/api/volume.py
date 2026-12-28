from datetime import datetime, timedelta
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from uuid import UUID
import structlog

from ..schemas import (
    VolumeData,
    WaterBalance,
    APIResponse,
    TimeRange,
    PaginatedResponse,
    PaginationParams
)
from ..services.volume_service import VolumeService
from .dependencies import get_db_manager, resolve_request_metrics
from ..db import DatabaseManager, TimeSeriesStoreUnavailableError

logger = structlog.get_logger()
router = APIRouter()

_RETIRED_TS_DETAIL = "Time-series store is unavailable (legacy InfluxDB backend retired)"


# Dependency injection
async def get_volume_service(
    db_manager: DatabaseManager = Depends(get_db_manager),
) -> VolumeService:
    return VolumeService(db_manager)


@router.get("/cumulative", response_model=APIResponse[VolumeData])
async def get_cumulative_volume(
    request: Request,
    location_id: UUID,
    start_time: datetime,
    end_time: datetime,
    channel_id: Optional[str] = Query("main", description="Channel ID"),
    volume_service: VolumeService = Depends(get_volume_service)
):
    """Get cumulative volume for a location over a time period"""
    metrics = resolve_request_metrics(request)
    with metrics.http_request_duration_seconds.labels(method="GET", endpoint="/volume/cumulative").time():
        try:
            time_range = TimeRange(start_time=start_time, end_time=end_time)
            time_range.validate_range()

            data = await volume_service.calculate_cumulative_volume(
                location_id=location_id,
                start_time=start_time,
                end_time=end_time,
                channel_id=channel_id
            )

            metrics.http_requests_total.labels(
                method="GET",
                endpoint="/volume/cumulative",
                status="200"
            ).inc()

            return APIResponse.success_response(
                data=data,
                message="Cumulative volume calculated successfully"
            )

        except ValueError as e:
            logger.error("Invalid cumulative volume request", error_type=type(e).__name__)
            metrics.http_requests_total.labels(
                method="GET",
                endpoint="/volume/cumulative",
                status="400"
            ).inc()
            raise HTTPException(status_code=400, detail="Invalid cumulative volume request")
        except TimeSeriesStoreUnavailableError:
            metrics.http_requests_total.labels(
                method="GET",
                endpoint="/volume/cumulative",
                status="503"
            ).inc()
            raise HTTPException(status_code=503, detail=_RETIRED_TS_DETAIL)
        except Exception as e:
            logger.error("Failed to calculate cumulative volume", error_type=type(e).__name__)
            metrics.http_requests_total.labels(
                method="GET",
                endpoint="/volume/cumulative",
                status="500"
            ).inc()
            raise HTTPException(status_code=500, detail="Failed to calculate cumulative volume")


@router.get("/balance", response_model=APIResponse[WaterBalance])
async def get_water_balance(
    request: Request,
    segment_id: UUID,
    time_period: str = Query("1d", regex="^\\d+[hd]$", description="Time period (e.g., 1h, 1d)"),
    volume_service: VolumeService = Depends(get_volume_service)
):
    """Calculate water balance for a network segment"""
    metrics = resolve_request_metrics(request)
    with metrics.http_request_duration_seconds.labels(method="GET", endpoint="/volume/balance").time():
        try:
            end_time = datetime.utcnow()
            if time_period.endswith('h'):
                hours = int(time_period[:-1])
                start_time = end_time - timedelta(hours=hours)
            else:
                days = int(time_period[:-1])
                start_time = end_time - timedelta(days=days)

            data = await volume_service.calculate_water_balance(
                segment_id=segment_id,
                start_time=start_time,
                end_time=end_time
            )

            metrics.http_requests_total.labels(
                method="GET",
                endpoint="/volume/balance",
                status="200"
            ).inc()

            return APIResponse.success_response(
                data=data,
                message="Water balance calculated successfully"
            )

        except ValueError as e:
            logger.error("Invalid water balance request", error_type=type(e).__name__)
            metrics.http_requests_total.labels(
                method="GET",
                endpoint="/volume/balance",
                status="400"
            ).inc()
            raise HTTPException(status_code=400, detail="Invalid water balance request")
        except TimeSeriesStoreUnavailableError:
            metrics.http_requests_total.labels(
                method="GET",
                endpoint="/volume/balance",
                status="503"
            ).inc()
            raise HTTPException(status_code=503, detail=_RETIRED_TS_DETAIL)
        except Exception as e:
            logger.error("Failed to calculate water balance", error_type=type(e).__name__)
            metrics.http_requests_total.labels(
                method="GET",
                endpoint="/volume/balance",
                status="500"
            ).inc()
            raise HTTPException(status_code=500, detail="Failed to calculate water balance")


@router.get("/daily", response_model=APIResponse[List[VolumeData]])
async def get_daily_volumes(
    request: Request,
    location_ids: List[UUID] = Query(..., description="List of location IDs"),
    days: int = Query(7, ge=1, le=365, description="Number of days"),
    volume_service: VolumeService = Depends(get_volume_service)
):
    """Get daily volume totals for multiple locations"""
    metrics = resolve_request_metrics(request)
    with metrics.http_request_duration_seconds.labels(method="GET", endpoint="/volume/daily").time():
        try:
            end_time = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
            start_time = end_time - timedelta(days=days)

            data = await volume_service.get_daily_volumes(
                location_ids=location_ids,
                start_time=start_time,
                end_time=end_time
            )

            metrics.http_requests_total.labels(
                method="GET",
                endpoint="/volume/daily",
                status="200"
            ).inc()

            return APIResponse.success_response(
                data=data,
                message=f"Daily volumes for {days} days retrieved successfully"
            )

        except TimeSeriesStoreUnavailableError:
            metrics.http_requests_total.labels(
                method="GET",
                endpoint="/volume/daily",
                status="503"
            ).inc()
            raise HTTPException(status_code=503, detail=_RETIRED_TS_DETAIL)
        except Exception as e:
            logger.error("Failed to get daily volumes", error_type=type(e).__name__)
            metrics.http_requests_total.labels(
                method="GET",
                endpoint="/volume/daily",
                status="500"
            ).inc()
            raise HTTPException(status_code=500, detail="Failed to retrieve daily volumes")


@router.get("/balance/history", response_model=APIResponse[PaginatedResponse[WaterBalance]])
async def get_balance_history(
    request: Request,
    segment_id: UUID,
    start_time: datetime,
    end_time: datetime,
    pagination: PaginationParams = Depends(),
    volume_service: VolumeService = Depends(get_volume_service)
):
    """Get historical water balance records for a segment"""
    metrics = resolve_request_metrics(request)
    with metrics.http_request_duration_seconds.labels(method="GET", endpoint="/volume/balance/history").time():
        try:
            time_range = TimeRange(start_time=start_time, end_time=end_time)
            time_range.validate_range()

            data, total = await volume_service.get_balance_history(
                segment_id=segment_id,
                start_time=start_time,
                end_time=end_time,
                offset=pagination.offset,
                limit=pagination.page_size
            )

            response = PaginatedResponse.from_query(
                items=data,
                total=total,
                pagination=pagination
            )

            metrics.http_requests_total.labels(
                method="GET",
                endpoint="/volume/balance/history",
                status="200"
            ).inc()

            return APIResponse.success_response(
                data=response,
                message="Balance history retrieved successfully"
            )

        except ValueError as e:
            logger.error("Invalid balance history request", error_type=type(e).__name__)
            metrics.http_requests_total.labels(
                method="GET",
                endpoint="/volume/balance/history",
                status="400"
            ).inc()
            raise HTTPException(status_code=400, detail="Invalid balance history request")
        except Exception as e:
            logger.error("Failed to get balance history", error_type=type(e).__name__)
            metrics.http_requests_total.labels(
                method="GET",
                endpoint="/volume/balance/history",
                status="500"
            ).inc()
            raise HTTPException(status_code=500, detail="Failed to retrieve balance history")


@router.post("/balance/calculate")
async def trigger_balance_calculation(
    request: Request,
    segment_ids: List[UUID],
    volume_service: VolumeService = Depends(get_volume_service)
):
    """Trigger water balance calculation for multiple segments"""
    metrics = resolve_request_metrics(request)
    with metrics.http_request_duration_seconds.labels(method="POST", endpoint="/volume/balance/calculate").time():
        try:
            results = await volume_service.trigger_balance_calculations(segment_ids)

            metrics.http_requests_total.labels(
                method="POST",
                endpoint="/volume/balance/calculate",
                status="200"
            ).inc()

            return APIResponse.success_response(
                data=results,
                message=f"Balance calculation triggered for {len(segment_ids)} segments",
                metadata={"segment_count": len(segment_ids)}
            )

        except Exception as e:
            logger.error("Failed to trigger balance calculation", error_type=type(e).__name__)
            metrics.http_requests_total.labels(
                method="POST",
                endpoint="/volume/balance/calculate",
                status="500"
            ).inc()
            raise HTTPException(status_code=500, detail="Failed to trigger balance calculation")
