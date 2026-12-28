from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from uuid import UUID
import structlog

from ..schemas import (
    SensorConfig,
    SensorCalibration,
    CalibrationHistory,
    SensorHealthMetrics,
    APIResponse,
)
from ..services.sensor_service import SensorService
from .dependencies import get_db_manager, resolve_request_metrics
from ..db import DatabaseManager

logger = structlog.get_logger()
router = APIRouter()


# Dependency injection
async def get_sensor_service(
    db_manager: DatabaseManager = Depends(get_db_manager),
) -> SensorService:
    return SensorService(db_manager)


@router.post("/calibrate", response_model=APIResponse[str])
async def calibrate_sensor(
    request: Request,
    calibration: SensorCalibration,
    sensor_service: SensorService = Depends(get_sensor_service)
):
    """Calibrate a flow sensor"""
    metrics = resolve_request_metrics(request)
    with metrics.http_request_duration_seconds.labels(method="POST", endpoint="/sensors/calibrate").time():
        try:
            await sensor_service.calibrate_sensor(calibration)

            metrics.http_requests_total.labels(
                method="POST",
                endpoint="/sensors/calibrate",
                status="200"
            ).inc()

            return APIResponse.success_response(
                data="Sensor calibrated successfully",
                message=f"Sensor {calibration.sensor_id} calibrated"
            )

        except ValueError as e:
            logger.error("Invalid sensor calibration request", error_type=type(e).__name__)
            metrics.http_requests_total.labels(
                method="POST",
                endpoint="/sensors/calibrate",
                status="400"
            ).inc()
            raise HTTPException(status_code=400, detail="Invalid sensor calibration request")
        except Exception as e:
            logger.error("Failed to calibrate sensor", error_type=type(e).__name__)
            metrics.http_requests_total.labels(
                method="POST",
                endpoint="/sensors/calibrate",
                status="500"
            ).inc()
            raise HTTPException(status_code=500, detail="Failed to calibrate sensor")


@router.get("/config/{sensor_id}", response_model=APIResponse[SensorConfig])
async def get_sensor_config(
    request: Request,
    sensor_id: UUID,
    sensor_service: SensorService = Depends(get_sensor_service)
):
    """Get sensor configuration"""
    metrics = resolve_request_metrics(request)
    with metrics.http_request_duration_seconds.labels(method="GET", endpoint="/sensors/config").time():
        try:
            config = await sensor_service.get_sensor_config(sensor_id)

            if not config:
                metrics.http_requests_total.labels(
                    method="GET",
                    endpoint="/sensors/config",
                    status="404"
                ).inc()
                raise HTTPException(status_code=404, detail="Sensor not found")

            metrics.http_requests_total.labels(
                method="GET",
                endpoint="/sensors/config",
                status="200"
            ).inc()

            return APIResponse.success_response(
                data=config,
                message="Sensor configuration retrieved"
            )

        except HTTPException:
            raise
        except Exception as e:
            logger.error("Failed to get sensor config", error_type=type(e).__name__)
            metrics.http_requests_total.labels(
                method="GET",
                endpoint="/sensors/config",
                status="500"
            ).inc()
            raise HTTPException(status_code=500, detail="Failed to retrieve sensor configuration")


@router.get("/health", response_model=APIResponse[List[SensorHealthMetrics]])
async def get_sensor_health(
    request: Request,
    location_id: Optional[UUID] = Query(None, description="Filter by location ID"),
    sensor_service: SensorService = Depends(get_sensor_service)
):
    """Get sensor health metrics"""
    metrics = resolve_request_metrics(request)
    with metrics.http_request_duration_seconds.labels(method="GET", endpoint="/sensors/health").time():
        try:
            health_metrics = await sensor_service.get_sensor_health(location_id)

            metrics.http_requests_total.labels(
                method="GET",
                endpoint="/sensors/health",
                status="200"
            ).inc()

            return APIResponse.success_response(
                data=health_metrics,
                message="Sensor health metrics retrieved"
            )

        except Exception as e:
            logger.error("Failed to get sensor health", error_type=type(e).__name__)
            metrics.http_requests_total.labels(
                method="GET",
                endpoint="/sensors/health",
                status="500"
            ).inc()
            raise HTTPException(status_code=500, detail="Failed to retrieve sensor health metrics")


@router.get("/calibration/history/{sensor_id}", response_model=APIResponse[List[CalibrationHistory]])
async def get_calibration_history(
    request: Request,
    sensor_id: UUID,
    limit: int = Query(10, ge=1, le=100, description="Number of records"),
    sensor_service: SensorService = Depends(get_sensor_service)
):
    """Get sensor calibration history"""
    metrics = resolve_request_metrics(request)
    with metrics.http_request_duration_seconds.labels(method="GET", endpoint="/sensors/calibration/history").time():
        try:
            history = await sensor_service.get_calibration_history(sensor_id, limit)

            metrics.http_requests_total.labels(
                method="GET",
                endpoint="/sensors/calibration/history",
                status="200"
            ).inc()

            return APIResponse.success_response(
                data=history,
                message="Calibration history retrieved"
            )

        except Exception as e:
            logger.error("Failed to get calibration history", error_type=type(e).__name__)
            metrics.http_requests_total.labels(
                method="GET",
                endpoint="/sensors/calibration/history",
                status="500"
            ).inc()
            raise HTTPException(status_code=500, detail="Failed to retrieve calibration history")
