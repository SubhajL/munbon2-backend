import asyncio
from contextlib import asynccontextmanager
from typing import List, Optional

from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    HTTPException,
    Request,
    Response,
    WebSocket,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from starlette.routing import WebSocketRoute
from strawberry.fastapi import GraphQLRouter
import uvicorn

from api import schema
from api.auth import (
    NoStoreAPIRoute,
    get_database_manager,
    require_admin_principal,
    require_operator_principal,
)
from api.graphql_schema import GraphQLContext
from api.routes import admin, water_requirements
from config import settings
from config.settings import Settings
from core import get_logger
from db import DatabaseManager
from db.daily_requirement_run_store import PostgresDailyRequirementRunStore
from schemas.auth import EffectivePrincipalProjection
from services.daily_requirement_job import DailyRequirementJob
from services.flow_monitoring_publisher import FlowMonitoringDemandPublisher
from services.requirement_source_loader import AuthoritativeRequirementSourceLoader
from services.ros_sync_service import RosSyncService

# Configure logging
logger = get_logger(__name__)

# Database manager instance
db_manager = DatabaseManager()

# ROS sync service instance
ros_sync_service = RosSyncService()


def build_daily_requirement_job(
    job_settings: Settings, manager: DatabaseManager
) -> DailyRequirementJob | None:
    if not job_settings.daily_requirement_enabled:
        return None
    internal_auth = (
        None
        if job_settings.use_mock_server
        or job_settings.flow_monitoring_internal_auth is None
        else job_settings.flow_monitoring_internal_auth.get_secret_value()
    )
    return DailyRequirementJob(
        run_store=PostgresDailyRequirementRunStore(manager),
        source_loader=AuthoritativeRequirementSourceLoader(
            manager.get_requirement_source_connection,
            max_input_age_hours=job_settings.daily_requirement_input_max_age_hours,
        ),
        publisher=FlowMonitoringDemandPublisher(
            job_settings.flow_monitoring_url,
            internal_auth=internal_auth,
        ),
        cron=job_settings.daily_requirement_cron,
        timezone_name=job_settings.daily_requirement_timezone,
        horizon_days=job_settings.daily_requirement_horizon_days,
    )


async def start_daily_requirement_lifecycle(
    job: DailyRequirementJob | None, job_settings: Settings
) -> None:
    if job is None:
        if (
            job_settings.daily_requirement_startup_catchup_enabled
            or job_settings.daily_requirement_schedule_enabled
        ):
            logger.warning(
                "Daily requirement automatic flags are ignored because "
                "DAILY_REQUIREMENT_ENABLED=false",
                startup_catchup_enabled=(
                    job_settings.daily_requirement_startup_catchup_enabled
                ),
                schedule_enabled=job_settings.daily_requirement_schedule_enabled,
            )
        return
    if not (
        job_settings.daily_requirement_startup_catchup_enabled
        or job_settings.daily_requirement_schedule_enabled
    ):
        logger.warning(
            "Daily requirement job is manual-only: startup catch-up and the "
            "recurring schedule are disabled until their flags are set "
            "(behavior change in the 0.3a lifecycle split)",
        )
    if job_settings.daily_requirement_startup_catchup_enabled:
        try:
            await job.catch_up()
        except Exception as exc:
            logger.error(
                "Daily requirement startup catch-up failed",
                error=str(exc),
                exc_info=exc,
            )
    if job_settings.daily_requirement_schedule_enabled:
        try:
            await job.start_schedule()
        except Exception as exc:
            logger.error(
                "Daily requirement schedule start failed",
                error=str(exc),
                exc_info=exc,
            )


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Manage application lifecycle"""
    active_settings_getter = getattr(app.state, "settings_getter", None)
    active_settings = (
        active_settings_getter() if callable(active_settings_getter) else settings
    )
    # Startup
    logger.info("Starting ROS/GIS Integration Service", port=active_settings.port)
    await db_manager.initialize()
    logger.info("Database connections initialized")

    daily_requirement_job = build_daily_requirement_job(active_settings, db_manager)
    app.state.daily_requirement_job = daily_requirement_job
    await start_daily_requirement_lifecycle(daily_requirement_job, active_settings)

    # Start legacy ROS sync service only when explicitly opted in
    if active_settings.ros_legacy_sync_enabled and not active_settings.use_mock_server:
        asyncio.create_task(ros_sync_service.start_periodic_sync())
        logger.info("ROS sync service started")

    yield

    # Shutdown
    logger.info("Shutting down ROS/GIS Integration Service")
    if daily_requirement_job is not None:
        await daily_requirement_job.stop()
    ros_sync_service.stop_periodic_sync()
    await db_manager.close()
    logger.info("Database connections closed")


class _NoStoreGraphQLRouter(GraphQLRouter):
    """GraphQLRouter enforcing Cache-Control: no-store on HTTP routes."""

    def add_api_route(self, path: str, endpoint, **kwargs):
        kwargs.setdefault("route_class_override", NoStoreAPIRoute)
        return super().add_api_route(path, endpoint, **kwargs)


async def get_graphql_context(
    request: Request,
    principal: EffectivePrincipalProjection = Depends(require_operator_principal),
    manager: DatabaseManager = Depends(get_database_manager),
) -> GraphQLContext:
    return GraphQLContext(request=request, principal=principal, db=manager)


async def health_check():
    """Process liveness only; dependency truth is reported by /ready."""
    return {
        "status": "healthy",
        "service": settings.service_name,
        "version": "1.0.0",
    }


async def readiness_check(request: Request):
    """Database-backed readiness with only safe dependency status labels."""
    active_settings_getter = getattr(request.app.state, "settings_getter", None)
    active_settings = (
        active_settings_getter() if callable(active_settings_getter) else settings
    )
    required_dependencies = ["postgres", "redis"]
    app_version = getattr(request.app, "version", "1.0.0")
    if active_settings.daily_requirement_enabled:
        required_dependencies.append("requirement_source_postgres")
    try:
        health_status = await request.app.state.db_manager.check_health()
        if not isinstance(health_status, dict):
            raise TypeError
    except Exception as exc:
        logger.error("Readiness dependency check failed", error_type=type(exc).__name__)
        body = {
            "status": "not ready",
            "service": active_settings.service_name,
            "version": app_version,
            "checks": {"dependencies": "unreachable"},
        }
        return JSONResponse(status_code=503, content=body)

    checks = {
        name: "ok" if health_status.get(name) is True else "unhealthy"
        for name in required_dependencies
    }
    ready = all(status_label == "ok" for status_label in checks.values())
    body = {
        "status": "ready" if ready else "not ready",
        "service": active_settings.service_name,
        "version": app_version,
        "checks": checks,
    }
    if not ready:
        return JSONResponse(status_code=503, content=body)
    return body


def create_app(app_settings: Optional[Settings] = None) -> FastAPI:
    """Create and configure a fail-closed FastAPI application instance."""
    cfg = app_settings or settings
    is_dev = cfg.environment == "development"

    def _active_settings() -> Settings:
        return app_settings if app_settings is not None else settings

    application = FastAPI(
        title="ROS/GIS Integration Service",
        description="Bridges agricultural needs with hydraulic delivery for Munbon Irrigation System",
        version="1.0.0",
        lifespan=lifespan,
        docs_url="/docs" if is_dev else None,
        redoc_url="/redoc" if is_dev else None,
        openapi_url="/openapi.json" if is_dev else None,
    )
    application.state.settings_getter = _active_settings
    application.state.db_manager = db_manager
    application.state.daily_requirement_job = None
    manual_cred = cfg.daily_requirement_manual_token
    setattr(
        application.state,
        "daily_requirement_manual_token",
        manual_cred.get_secret_value() if manual_cred is not None else None,
    )

    # Add CORS middleware
    application.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Public liveness/readiness/status endpoints
    application.get("/health")(health_check)
    application.get("/ready")(readiness_check)

    @application.get("/api/v1/status")
    async def service_status(request: Request):
        """Detailed service status"""
        active_settings = _active_settings()
        job = request.app.state.daily_requirement_job
        return {
            "service": active_settings.service_name,
            "environment": active_settings.environment,
            "daily_requirement": {
                "enabled": active_settings.daily_requirement_enabled,
                "startup_catchup_enabled": (
                    active_settings.daily_requirement_startup_catchup_enabled
                ),
                "schedule_enabled": active_settings.daily_requirement_schedule_enabled,
                "schedule_running": job is not None and job.schedule_running,
                "cron": active_settings.daily_requirement_cron,
                "timezone": active_settings.daily_requirement_timezone,
            },
            "configuration": {
                "demand_advance_hours": active_settings.demand_advance_hours,
                "min_demand_m3": active_settings.min_demand_m3,
                "max_sections_per_gate": active_settings.max_sections_per_gate,
                "priority_weights": {
                    "crop_stage": active_settings.crop_stage_weight,
                    "moisture_deficit": active_settings.moisture_deficit_weight,
                    "economic_value": active_settings.economic_value_weight,
                    "stress_indicator": active_settings.stress_indicator_weight,
                },
            },
            "mock_mode": active_settings.use_mock_server,
        }

    # GraphQL (HTTP operator-gated, WS explicitly disabled fail-closed)
    graphql_app = _NoStoreGraphQLRouter(
        schema,
        path="/graphql",
        graphiql=is_dev,
        context_getter=get_graphql_context,
    )
    graphql_app.routes[:] = [
        route for route in graphql_app.routes if not isinstance(route, WebSocketRoute)
    ]
    application.include_router(
        graphql_app,
        prefix="",
        dependencies=[Depends(require_operator_principal)],
    )

    @application.websocket("/graphql")
    async def reject_graphql_websocket(websocket: WebSocket) -> None:
        await websocket.close(
            code=status.WS_1008_POLICY_VIOLATION,
            reason="WebSocket subscriptions are not supported",
        )

    # Admin-gated routes and metrics
    application.include_router(admin.router, prefix="/api/v1")
    application.include_router(water_requirements.router)

    metrics_router = APIRouter(
        route_class=NoStoreAPIRoute,
        dependencies=[Depends(require_admin_principal)],
    )

    @metrics_router.get("/metrics")
    async def prometheus_metrics() -> Response:
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    application.include_router(metrics_router)

    # Operator-gated compatibility endpoints
    operator_router = APIRouter(
        route_class=NoStoreAPIRoute,
        dependencies=[Depends(require_operator_principal)],
    )

    @operator_router.get("/")
    async def root():
        """Root endpoint"""
        return {
            "service": cfg.service_name,
            "version": application.version,
            "description": "ROS/GIS Integration Service - Bridging agricultural needs with hydraulic delivery",
            "endpoints": {
                "graphql": "/graphql",
                "health": "/health",
                "ready": "/ready",
                "metrics": "/metrics",
                "docs": "/docs" if is_dev else None,
                "graphiql": "/graphql" if is_dev else None,
            },
        }

    @operator_router.get("/api/v1/sections/{section_id}")
    async def get_section(
        section_id: str,
        manager: DatabaseManager = Depends(get_database_manager),
    ):
        """REST endpoint for section details"""
        section = await manager.get_section(section_id)
        if section:
            return section
        return JSONResponse(
            status_code=404,
            content={"error": f"Section {section_id} not found"},
            headers={"Cache-Control": "no-store"},
        )

    @operator_router.get("/api/v1/zones/{zone}/sections")
    async def get_zone_sections(
        zone: int,
        manager: DatabaseManager = Depends(get_database_manager),
    ):
        """REST endpoint for sections by zone"""
        sections = await manager.get_sections_by_zone(zone)
        return {"zone": zone, "sections": sections, "count": len(sections)}

    application.include_router(operator_router)

    # Admin-gated legacy sync endpoints (mutators disabled by default)
    sync_router = APIRouter(
        prefix="/api/v1/sync",
        tags=["sync"],
        route_class=NoStoreAPIRoute,
        dependencies=[Depends(require_admin_principal)],
    )

    @sync_router.post("/trigger")
    async def trigger_sync(section_ids: Optional[List[str]] = None):
        """Manually trigger ROS sync for specific sections or all"""
        if not _active_settings().ros_legacy_sync_enabled:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Legacy ROS sync is disabled",
            )
        if section_ids:
            return await ros_sync_service.sync_ros_calculations(section_ids)
        return await ros_sync_service.sync_all_sections()

    @sync_router.get("/status")
    async def get_sync_status():
        """Get current sync service status"""
        return await ros_sync_service.get_sync_status()

    @sync_router.post("/start")
    async def start_periodic_sync():
        """Start the periodic sync service"""
        if not _active_settings().ros_legacy_sync_enabled:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Legacy ROS sync is disabled",
            )
        if ros_sync_service.is_running:
            return {
                "status": "already_running",
                "message": "Sync service is already running",
            }
        asyncio.create_task(ros_sync_service.start_periodic_sync())
        return {"status": "started", "message": "Periodic sync service started"}

    @sync_router.post("/stop")
    async def stop_periodic_sync():
        """Stop the periodic sync service"""
        ros_sync_service.stop_periodic_sync()
        return {"status": "stopped", "message": "Periodic sync service stopped"}

    application.include_router(sync_router)

    @application.exception_handler(Exception)
    async def global_exception_handler(request: Request, exc: Exception):
        logger.error(
            "Unhandled exception",
            path=request.url.path,
            method=request.method,
            error_type=type(exc).__name__,
            exc_info=exc,
        )
        return JSONResponse(
            status_code=500,
            content={
                "error": "Internal server error",
                "message": "An error occurred",
            },
            headers={"Cache-Control": "no-store"},
        )

    return application


app = create_app()


if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host=settings.host,
        port=settings.port,
        reload=settings.environment == "development",
        log_level=settings.log_level.lower(),
    )
