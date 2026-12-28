from typing import List
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from uuid import UUID
import structlog

from ..schemas import WaterLevel, APIResponse, FlowForecast
from ..services.flow_service import FlowService as LevelService
from .dependencies import get_db_manager, resolve_request_metrics
from ..db import DatabaseManager, TimeSeriesStoreUnavailableError

logger = structlog.get_logger()
router = APIRouter()

_RETIRED_TS_DETAIL = "Time-series store is unavailable (legacy InfluxDB backend retired)"


# Dependency injection
async def get_level_service(
    db_manager: DatabaseManager = Depends(get_db_manager),
) -> LevelService:
    return LevelService(db_manager)


@router.get("/current", response_model=APIResponse[List[WaterLevel]])
async def get_current_levels(
    request: Request,
    location_ids: List[UUID] = Query(..., description="List of location IDs"),
    level_service: LevelService = Depends(get_level_service)
):
    """Get current water levels for multiple locations"""
    metrics = resolve_request_metrics(request)
    with metrics.http_request_duration_seconds.labels(method="GET", endpoint="/level/current").time():
        try:
            data = await level_service.get_current_levels(location_ids)

            metrics.http_requests_total.labels(
                method="GET",
                endpoint="/level/current",
                status="200"
            ).inc()

            return APIResponse.success_response(
                data=data,
                message="Current water levels retrieved successfully"
            )

        except TimeSeriesStoreUnavailableError:
            metrics.http_requests_total.labels(
                method="GET",
                endpoint="/level/current",
                status="503"
            ).inc()
            raise HTTPException(status_code=503, detail=_RETIRED_TS_DETAIL)
        except Exception as e:
            logger.error("Failed to get current levels", error_type=type(e).__name__)
            metrics.http_requests_total.labels(
                method="GET",
                endpoint="/level/current",
                status="500"
            ).inc()
            raise HTTPException(status_code=500, detail="Failed to retrieve current water levels")


@router.get("/forecast", response_model=APIResponse[List[FlowForecast]])
async def get_level_forecast(
    request: Request,
    location_ids: List[UUID] = Query(..., description="List of location IDs"),
    horizon_hours: int = Query(24, ge=1, le=168, description="Forecast horizon in hours"),
    level_service: LevelService = Depends(get_level_service)
):
    """Get water level forecasts for multiple locations"""
    metrics = resolve_request_metrics(request)
    with metrics.http_request_duration_seconds.labels(method="GET", endpoint="/level/forecast").time():
        try:
            data = await level_service.get_level_forecasts(location_ids, horizon_hours)

            metrics.http_requests_total.labels(
                method="GET",
                endpoint="/level/forecast",
                status="200"
            ).inc()

            return APIResponse.success_response(
                data=data,
                message=f"{horizon_hours}-hour forecasts retrieved successfully"
            )

        except TimeSeriesStoreUnavailableError:
            metrics.http_requests_total.labels(
                method="GET",
                endpoint="/level/forecast",
                status="503"
            ).inc()
            raise HTTPException(status_code=503, detail=_RETIRED_TS_DETAIL)
        except Exception as e:
            logger.error("Failed to get level forecast", error_type=type(e).__name__)
            metrics.http_requests_total.labels(
                method="GET",
                endpoint="/level/forecast",
                status="500"
            ).inc()
            raise HTTPException(status_code=500, detail="Failed to retrieve water level forecasts")
