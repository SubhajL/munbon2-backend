"""Side-effect-free FastAPI application factory for munbon_canal.ros_gis."""

from __future__ import annotations

from contextlib import asynccontextmanager
import inspect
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
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, generate_latest
from starlette.routing import WebSocketRoute
from strawberry.fastapi import GraphQLRouter
from water_planning_core.api.http_metrics import HttpMetricsMiddleware

from .api.auth import (
    NoStoreAPIRoute,
    get_database_manager,
    require_admin_principal,
    require_operator_principal,
)
from .api.graphql_schema import GraphQLContext, build_graphql_schema
from .api.routes import admin, water_requirements
from .config.settings import Settings, validate_ros_legacy_sync_url
from .core.logging import get_logger
from .db.daily_requirement_run_store import PostgresDailyRequirementRunStore
from .db.database_manager import DatabaseManager
from .runtime import RosGisHttpClients, RosGisRuntime
from .schemas.auth import EffectivePrincipalProjection
from .services.daily_requirement_job import DailyRequirementJob
from .services.flow_monitoring_publisher import FlowMonitoringDemandPublisher
from .services.integration_client import ExternalServiceNotConfiguredError
from .services.requirement_source_loader import AuthoritativeRequirementSourceLoader
from .services.ros_sync_service import RosSyncService

logger = get_logger(__name__)


def build_daily_requirement_job(
    job_settings: Settings,
    manager: DatabaseManager,
    *,
    flow_http_client=None,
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
            client=flow_http_client,
            internal_auth=internal_auth,
        ),
        cron=job_settings.daily_requirement_cron,
        timezone_name=job_settings.daily_requirement_timezone,
        horizon_days=job_settings.daily_requirement_horizon_days,
    )


async def start_daily_requirement_lifecycle(
    job: DailyRequirementJob | None,
    job_settings: Settings,
    *,
    log=None,
) -> None:
    active_logger = log if log is not None else logger
    if job is None:
        if (
            job_settings.daily_requirement_startup_catchup_enabled
            or job_settings.daily_requirement_schedule_enabled
        ):
            active_logger.warning(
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
        active_logger.warning(
            "Daily requirement job is manual-only: startup catch-up and the "
            "recurring schedule are disabled until their flags are set "
            "(behavior change in the 0.3a lifecycle split)",
        )
    if job_settings.daily_requirement_startup_catchup_enabled:
        try:
            await job.catch_up()
        except Exception as exc:
            active_logger.error(
                "Daily requirement startup catch-up failed",
                error_type=type(exc).__name__,
            )
    if job_settings.daily_requirement_schedule_enabled:
        try:
            await job.start_schedule()
        except Exception as exc:
            active_logger.error(
                "Daily requirement schedule start failed",
                error_type=type(exc).__name__,
            )


class _NoStoreGraphQLRouter(GraphQLRouter):
    """GraphQLRouter enforcing Cache-Control: no-store on HTTP routes."""

    def add_api_route(self, path: str, endpoint, **kwargs):
        kwargs.setdefault("route_class_override", NoStoreAPIRoute)
        return super().add_api_route(path, endpoint, **kwargs)


def _build_graphql_router(
    schema_obj,
    *,
    is_dev: bool,
    context_getter,
) -> _NoStoreGraphQLRouter:
    """Adapt GraphQLRouter IDE flag across Strawberry 0.211.x and 0.322.x."""
    params = inspect.signature(GraphQLRouter.__init__).parameters
    ide_kwargs: dict[str, object]
    if "graphql_ide" in params:
        ide_kwargs = {"graphql_ide": "graphiql" if is_dev else None}
    else:
        ide_kwargs = {"graphiql": is_dev}

    graphql_app = _NoStoreGraphQLRouter(
        schema_obj,
        path="/graphql",
        context_getter=context_getter,
        **ide_kwargs,
    )
    graphql_app.routes[:] = [
        route for route in graphql_app.routes if not isinstance(route, WebSocketRoute)
    ]
    return graphql_app


async def _default_graphql_context(
    request: Request,
    principal: EffectivePrincipalProjection = Depends(require_operator_principal),
    manager: DatabaseManager = Depends(get_database_manager),
) -> GraphQLContext:
    runtime = getattr(request.app.state, "runtime", None)
    return GraphQLContext(
        request=request,
        principal=principal,
        db=manager,
        runtime=runtime,
    )


@asynccontextmanager
async def _lifespan(app: FastAPI):
    runtime: RosGisRuntime = app.state.runtime
    active_settings = runtime.active_settings()
    logger.info("Starting ROS/GIS Integration Service", port=active_settings.port)
    try:
        await runtime.db_manager.initialize()
        logger.info("Database connections initialized")

        daily_requirement_job = build_daily_requirement_job(
            active_settings,
            runtime.db_manager,
            flow_http_client=runtime.http_clients.flow_monitoring,
        )
        runtime.daily_requirement_job = daily_requirement_job
        app.state.daily_requirement_job = daily_requirement_job
        await start_daily_requirement_lifecycle(daily_requirement_job, active_settings)

        if active_settings.ros_legacy_sync_enabled and not active_settings.use_mock_server:
            await runtime.start_sync()
            logger.info("ROS sync service started")
    except BaseException:
        await runtime.close_resources()
        app.state.daily_requirement_job = None
        raise

    try:
        yield
    finally:
        logger.info("Shutting down ROS/GIS Integration Service")
        await runtime.close_resources()
        app.state.daily_requirement_job = None
        logger.info("Database connections closed")


async def health_check(request: Request):
    """Process liveness only; dependency truth is reported by /ready."""
    service_name = "ros-gis-integration"
    runtime = getattr(request.app.state, "runtime", None)
    if runtime is not None:
        service_name = runtime.active_settings().service_name
    return {
        "status": "healthy",
        "service": service_name,
        "version": getattr(request.app, "version", "1.0.0"),
    }


async def readiness_check(request: Request):
    """Database-backed readiness with only safe dependency status labels."""
    active_settings_getter = getattr(request.app.state, "settings_getter", None)
    runtime = getattr(request.app.state, "runtime", None)
    if callable(active_settings_getter):
        active_settings = active_settings_getter()
    elif runtime is not None:
        active_settings = runtime.active_settings()
    else:
        raise RuntimeError("application settings_getter is not configured")
    app_version = getattr(request.app, "version", "1.0.0")
    required_dependencies = ("postgres", "redis")
    if active_settings.daily_requirement_enabled:
        required_dependencies = (
            "postgres",
            "redis",
            "requirement_source_postgres",
        )
    manager = getattr(request.app.state, "db_manager", None)
    try:
        health_status = await manager.check_health() if manager is not None else {}
        if not isinstance(health_status, dict):
            raise TypeError
    except Exception as exc:
        logger.error("Readiness dependency check failed", error_type=type(exc).__name__)
        return JSONResponse(
            status_code=503,
            content={
                "status": "not ready",
                "service": active_settings.service_name,
                "version": app_version,
                "checks": {"dependencies": "unreachable"},
            },
        )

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


def create_app(
    domain_settings: Settings,
    *,
    http_clients: Optional[RosGisHttpClients] = None,
    metrics_registry: Optional[CollectorRegistry] = None,
    settings_getter=None,
    db_manager: Optional[DatabaseManager] = None,
    ros_sync_service: Optional[RosSyncService] = None,
    lifespan_override=None,
    graphql_schema=None,
) -> FastAPI:
    """Create an isolated, fail-closed FastAPI application for munbon_canal.ros_gis."""
    is_dev = domain_settings.environment == "development"
    active_getter = settings_getter if callable(settings_getter) else (lambda: domain_settings)
    app_ref: list[Optional[FastAPI]] = [None]

    def _resolved_settings() -> Settings:
        app_obj = app_ref[0]
        state_getter = (
            getattr(app_obj.state, "settings_getter", None)
            if app_obj is not None
            else None
        )
        return state_getter() if callable(state_getter) else active_getter()

    runtime = RosGisRuntime(
        settings=domain_settings,
        settings_getter=_resolved_settings,
        http_clients=http_clients,
        metrics_registry=metrics_registry,
        db_manager=db_manager,
        ros_sync_service=ros_sync_service,
    )

    application = FastAPI(
        title="ROS/GIS Integration Service",
        description="Bridges agricultural needs with hydraulic delivery for Munbon Irrigation System",
        version="1.0.0",
        lifespan=lifespan_override if lifespan_override is not None else _lifespan,
        docs_url="/docs" if is_dev else None,
        redoc_url="/redoc" if is_dev else None,
        openapi_url="/openapi.json" if is_dev else None,
    )
    app_ref[0] = application

    # Single source of truth + explicit compatibility bindings on app.state.
    application.state.runtime = runtime
    application.state.settings_getter = active_getter
    application.state.db_manager = runtime.db_manager
    application.state.http_clients = runtime.http_clients
    application.state.http_client = runtime.http_clients.scheduler
    application.state.daily_requirement_job = None
    manual_cred = domain_settings.daily_requirement_manual_token
    setattr(
        application.state,
        "daily_requirement_manual_token",
        manual_cred.get_secret_value() if manual_cred is not None else None,
    )

    class _SanitizedBoundaryMiddleware:
        """Prevents Starlette ServerErrorMiddleware from re-raising raw DSN/secret exceptions to ASGI."""

        def __init__(self, app):
            self._asgi_app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] != "http":
                await self._asgi_app(scope, receive, send)
                return
            started = False

            async def _send(message):
                nonlocal started
                if message["type"] == "http.response.start":
                    started = True
                await send(message)

            try:
                await self._asgi_app(scope, receive, _send)
            except Exception as exc:
                logger.error(
                    "Unhandled ASGI boundary exception",
                    path=scope.get("path", ""),
                    method=scope.get("method", ""),
                    error_type=type(exc).__name__,
                )
                if not started:
                    resp = JSONResponse(
                        status_code=500,
                        content={
                            "error": "Internal server error",
                            "message": "An error occurred",
                        },
                        headers={"Cache-Control": "no-store"},
                    )
                    await resp(scope, receive, send)

    # Register HttpMetricsMiddleware before _SanitizedBoundaryMiddleware and CORSMiddleware.
    application.add_middleware(
        HttpMetricsMiddleware,
        observe=runtime.metrics.observe_http_request,
    )
    application.add_middleware(_SanitizedBoundaryMiddleware)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=domain_settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    application.get("/health")(health_check)
    application.get("/ready")(readiness_check)

    @application.get("/api/v1/status")
    async def service_status(request: Request):
        active_settings = _resolved_settings()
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

    schema_obj = graphql_schema if graphql_schema is not None else build_graphql_schema()
    graphql_router = _build_graphql_router(
        schema_obj,
        is_dev=is_dev,
        context_getter=_default_graphql_context,
    )
    application.include_router(
        graphql_router,
        prefix="",
        dependencies=[Depends(require_operator_principal)],
    )

    @application.websocket("/graphql")
    async def reject_graphql_websocket(websocket: WebSocket) -> None:
        await websocket.close(
            code=status.WS_1008_POLICY_VIOLATION,
            reason="WebSocket subscriptions are not supported",
        )

    application.include_router(admin.router, prefix="/api/v1")
    application.include_router(water_requirements.router)

    metrics_router = APIRouter(
        route_class=NoStoreAPIRoute,
        dependencies=[Depends(require_admin_principal)],
    )

    @metrics_router.get("/metrics")
    async def prometheus_metrics(request: Request) -> Response:
        rt: RosGisRuntime = request.app.state.runtime
        return Response(
            content=generate_latest(rt.metrics_registry),
            media_type=CONTENT_TYPE_LATEST,
        )

    application.include_router(metrics_router)

    operator_router = APIRouter(
        route_class=NoStoreAPIRoute,
        dependencies=[Depends(require_operator_principal)],
    )

    @operator_router.get("/")
    async def root():
        return {
            "service": domain_settings.service_name,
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
        sections = await manager.get_sections_by_zone(zone)
        return {"zone": zone, "sections": sections, "count": len(sections)}

    application.include_router(operator_router)

    sync_router = APIRouter(
        prefix="/api/v1/sync",
        tags=["sync"],
        route_class=NoStoreAPIRoute,
        dependencies=[Depends(require_admin_principal)],
    )

    @sync_router.post("/trigger")
    async def trigger_sync(
        request: Request,
        section_ids: Optional[List[str]] = None,
    ):
        active_settings = _resolved_settings()
        if not active_settings.ros_legacy_sync_enabled:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Legacy ROS sync is disabled",
            )
        try:
            validate_ros_legacy_sync_url(active_settings.ros_service_url)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Legacy ROS sync is not configured",
            ) from exc
        rt: RosGisRuntime = request.app.state.runtime
        try:
            if section_ids:
                return await rt.ros_sync_service.sync_ros_calculations(section_ids)
            return await rt.ros_sync_service.sync_all_sections()
        except ExternalServiceNotConfiguredError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Legacy ROS sync is not configured",
            ) from exc

    @sync_router.get("/status")
    async def get_sync_status(request: Request):
        rt: RosGisRuntime = request.app.state.runtime
        try:
            return await rt.ros_sync_service.get_sync_status(
                enabled=_resolved_settings().ros_legacy_sync_enabled
            )
        except ExternalServiceNotConfiguredError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Legacy ROS sync is not configured",
            ) from exc

    @sync_router.post("/start")
    async def start_periodic_sync(request: Request):
        active_settings = _resolved_settings()
        if not active_settings.ros_legacy_sync_enabled:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Legacy ROS sync is disabled",
            )
        try:
            validate_ros_legacy_sync_url(active_settings.ros_service_url)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Legacy ROS sync is not configured",
            ) from exc
        rt: RosGisRuntime = request.app.state.runtime
        try:
            return await rt.start_sync()
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Legacy ROS sync is not configured",
            ) from exc

    @sync_router.post("/stop")
    async def stop_periodic_sync(request: Request):
        rt: RosGisRuntime = request.app.state.runtime
        return await rt.stop_sync()

    application.include_router(sync_router)
    return application


__all__ = [
    "RosGisHttpClients",
    "RosGisRuntime",
    "build_daily_requirement_job",
    "create_app",
    "health_check",
    "readiness_check",
    "start_daily_requirement_lifecycle",
]
