"""Side-effect-free FastAPI application factory for munbon_canal.bff."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, Callable, List, Optional

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
import httpx
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, generate_latest
from water_planning_core.api.http_metrics import HttpMetricsMiddleware

from .api.auth import (
    NoStoreAPIRoute,
    get_database_manager,
    require_admin_principal,
    require_operator_principal,
)
from .api.routes import (
    admin,
    control_plans,
    crop_season,
    planning_depth_roster,
    planning_depths,
    planning_depths_v2,
    water_demand,
    water_demand_v2,
)
from .api.schema import create_graphql_app, register_graphql_context_cleanup
from .config.settings import Settings
from .core.logging import get_logger
from .db.database_manager import DatabaseManager
from .runtime import BffHttpClients, BffRuntime
from .services.readiness_service import (
    build_probe_timeout,
    build_probe_wall_clock_seconds,
    build_required_targets,
    evaluate_bff_readiness,
)

logger = get_logger(__name__)


def _default_planning_routes(application: FastAPI) -> None:
    application.include_router(control_plans.router)
    application.include_router(planning_depth_roster.router)
    application.include_router(planning_depths.router)
    application.include_router(planning_depths_v2.router)


def _resolve_active_settings(request: Request) -> Settings:
    state_getter = getattr(request.app.state, "settings_getter", None)
    if callable(state_getter):
        return state_getter()
    runtime = getattr(request.app.state, "runtime", None)
    if runtime is not None:
        return runtime.active_settings()
    raise RuntimeError("application settings_getter is not configured")


@asynccontextmanager
async def _lifespan(app: FastAPI):
    runtime: BffRuntime = app.state.runtime
    active_settings = runtime.active_settings()
    logger.info("Starting Water Planning BFF Service", port=active_settings.port)
    try:
        await runtime.db_manager.initialize()
        logger.info("Database connections initialized")

        missing_readiness_client = any(
            getattr(runtime.http_clients, key) is None
            for key in ("scheduler", "flow_monitoring", "ros")
        )
        if missing_readiness_client:
            owned = httpx.AsyncClient(timeout=build_probe_timeout(active_settings))
            runtime._owned_http_client = owned
            if runtime.http_clients.scheduler is None:
                app.state.http_client = owned
            logger.info("Pooled upstream HTTP client initialized")

        if (
            active_settings.bff_legacy_sync_enabled
            and not active_settings.use_mock_server
        ):
            await runtime.start_sync()
            logger.info("ROS sync service started")

        if active_settings.bff_daily_demand_scheduler_enabled:
            await runtime.daily_demand_scheduler.start_scheduler()
            logger.info("Daily demand scheduler started")

        try:
            await runtime.redis_config.create_redis_client()
        except Exception as exc:
            logger.error(
                "Failed to initialize Redis", error_type=type(exc).__name__
            )

        try:
            await runtime.cache_manager.connect()
        except Exception as exc:
            logger.error(
                "Failed to initialize cache manager", error_type=type(exc).__name__
            )
    except BaseException:
        await runtime.close_resources()
        raise

    try:
        yield
    finally:
        logger.info("Shutting down Water Planning BFF Service")
        await runtime.close_resources()


async def health_check(request: Request):
    """Process liveness ONLY — never claims dependency health."""
    cfg = _resolve_active_settings(request)
    return {
        "status": "healthy",
        "service": cfg.service_name,
        "version": "2.0.0",
    }


async def readiness_check(request: Request):
    """Dependency-truth readiness: local DB + required upstreams."""
    cfg = _resolve_active_settings(request)
    runtime = getattr(request.app.state, "runtime", None)
    db_manager = getattr(request.app.state, "db_manager", None)
    targets = build_required_targets(cfg)
    http_clients = getattr(request.app.state, "http_clients", None)
    fallback_client = (
        getattr(runtime, "_owned_http_client", None)
        or getattr(request.app.state, "http_client", None)
    )
    if http_clients is not None:
        mapping = http_clients.readiness_mapping()
        if mapping:
            if fallback_client is not None:
                for target in targets:
                    mapping.setdefault(target.name, fallback_client)
            client_arg: Any = mapping
        else:
            client_arg = fallback_client
    else:
        client_arg = fallback_client

    result = await evaluate_bff_readiness(
        client_arg,
        db_manager if db_manager is not None else getattr(runtime, "db_manager", None),
        cfg,
        targets=targets,
        timeout=build_probe_timeout(cfg),
        wall_clock_seconds=build_probe_wall_clock_seconds(cfg),
    )
    body = {
        "status": "ready" if result.ready else "not ready",
        "checks": result.checks,
    }
    if not result.ready:
        return JSONResponse(status_code=503, content=body)
    return body


def create_app(
    domain_settings: Settings,
    *,
    http_clients: Optional[BffHttpClients] = None,
    metrics_registry: Optional[CollectorRegistry] = None,
    settings_getter: Optional[Callable[[], Settings]] = None,
    db_manager: Optional[DatabaseManager] = None,
    redis_client: Optional[Any] = None,
    cache_redis_client: Optional[Any] = None,
    lifespan_override: Optional[Any] = None,
    graphql_schema: Optional[Any] = None,
    planning_routes_registrar: Optional[Callable[[FastAPI], None]] = None,
    runtime_override: Optional[BffRuntime] = None,
) -> FastAPI:
    """Create an isolated, side-effect-free FastAPI application for munbon_canal.bff."""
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

    runtime = (
        runtime_override
        if runtime_override is not None
        else BffRuntime(
            settings=domain_settings,
            settings_getter=_resolved_settings,
            http_clients=http_clients,
            metrics_registry=metrics_registry,
            db_manager=db_manager,
            redis_client=redis_client,
            cache_redis_client=cache_redis_client,
        )
    )

    application = FastAPI(
        title="Water Planning BFF Service",
        description="Backend for Frontend service optimizing water demand planning with AWD integration",
        version="2.0.0",
        lifespan=lifespan_override if lifespan_override is not None else _lifespan,
        docs_url="/docs" if is_dev else None,
        redoc_url="/redoc" if is_dev else None,
        openapi_url="/openapi.json" if is_dev else None,
    )
    app_ref[0] = application

    # Authoritative runtime + compatibility state bindings for WPC auth & routes.
    application.state.runtime = runtime
    application.state.settings_getter = active_getter
    application.state.db_manager = runtime.db_manager
    application.state.http_clients = runtime.http_clients
    application.state.http_client = runtime.http_clients.scheduler
    application.state.cache_manager = runtime.cache_manager

    class _SanitizedBoundaryMiddleware:
        """Keep unhandled 500 JSON safe with Cache-Control: no-store and no raw leaks."""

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
                    "Unhandled exception",
                    path=scope.get("path", ""),
                    method=scope.get("method", ""),
                    error_type=type(exc).__name__,
                )
                if not started:
                    resp = JSONResponse(
                        status_code=500,
                        headers={"Cache-Control": "no-store"},
                        content={
                            "error": "Internal server error",
                            "message": "An error occurred",
                        },
                    )
                    await resp(scope, receive, send)

    # Registration order (inner -> outer): GraphQL cleanup -> HttpMetricsMiddleware -> _SanitizedBoundaryMiddleware -> CORSMiddleware.
    register_graphql_context_cleanup(application)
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

    graphql_app = create_graphql_app(
        graphql_schema=graphql_schema,
        settings_getter=_resolved_settings,
    )
    application.include_router(graphql_app, prefix="")

    application.include_router(admin.router, prefix="/api/v1")
    application.include_router(crop_season.router)
    application.include_router(water_demand.router)
    application.include_router(water_demand_v2.router)
    if callable(planning_routes_registrar):
        planning_routes_registrar(application)
    else:
        _default_planning_routes(application)

    metrics_router = APIRouter(
        route_class=NoStoreAPIRoute,
        dependencies=[Depends(require_admin_principal)],
    )

    @metrics_router.get("/metrics")
    async def metrics_endpoint(request: Request):
        active_rt = getattr(request.app.state, "runtime", runtime)
        return Response(
            content=generate_latest(active_rt.metrics_registry),
            media_type=CONTENT_TYPE_LATEST,
        )

    application.include_router(metrics_router)
    application.add_api_route("/health", health_check, methods=["GET"])
    application.add_api_route("/ready", readiness_check, methods=["GET"])

    operator_router = APIRouter(
        route_class=NoStoreAPIRoute,
        dependencies=[Depends(require_operator_principal)],
    )
    sync_router = APIRouter(
        prefix="/api/v1/sync",
        tags=["sync"],
        route_class=NoStoreAPIRoute,
        dependencies=[Depends(require_admin_principal)],
    )

    @operator_router.get("/")
    async def root(request: Request):
        cfg = _resolve_active_settings(request)
        return {
            "service": cfg.service_name,
            "version": "1.0.0",
            "description": "Water Planning BFF Service - Optimizing water demand with AWD integration",
            "endpoints": {
                "graphql": "/graphql",
                "health": "/health",
                "metrics": "/metrics",
                "docs": "/docs",
                "graphiql": "/graphql" if cfg.environment == "development" else None,
            },
        }

    @operator_router.get("/api/v1/status")
    async def service_status(request: Request):
        cfg = _resolve_active_settings(request)
        return {
            "service": cfg.service_name,
            "environment": cfg.environment,
            "configuration": {
                "demand_advance_hours": cfg.demand_advance_hours,
                "min_demand_m3": cfg.min_demand_m3,
                "max_sections_per_gate": cfg.max_sections_per_gate,
                "priority_weights": {
                    "crop_stage": cfg.crop_stage_weight,
                    "moisture_deficit": cfg.moisture_deficit_weight,
                    "economic_value": cfg.economic_value_weight,
                    "stress_indicator": cfg.stress_indicator_weight,
                },
            },
            "mock_mode": cfg.use_mock_server,
        }

    @operator_router.get("/api/v1/sections/{section_id}")
    async def get_section(
        section_id: str,
        database_manager=Depends(get_database_manager),
    ):
        section = await database_manager.get_section(section_id)
        if section:
            return section
        return JSONResponse(
            status_code=404, content={"error": f"Section {section_id} not found"}
        )

    @operator_router.get("/api/v1/zones/{zone}/sections")
    async def get_zone_sections(
        zone: int,
        database_manager=Depends(get_database_manager),
    ):
        sections = await database_manager.get_sections_by_zone(zone)
        return {"zone": zone, "sections": sections, "count": len(sections)}

    @sync_router.post("/trigger")
    async def trigger_sync(
        request: Request,
        section_ids: Optional[List[str]] = None,
    ):
        cfg = _resolve_active_settings(request)
        if not cfg.bff_legacy_sync_enabled:
            raise HTTPException(
                status_code=503,
                detail="Legacy ROS sync is disabled",
            )
        active_rt = getattr(request.app.state, "runtime", runtime)
        if section_ids:
            return await active_rt.ros_sync_service.sync_ros_calculations(section_ids)
        return await active_rt.ros_sync_service.sync_all_sections()

    @sync_router.get("/status")
    async def get_sync_status(request: Request):
        cfg = _resolve_active_settings(request)
        active_rt = getattr(request.app.state, "runtime", runtime)
        return await active_rt.ros_sync_service.get_sync_status(
            enabled=cfg.bff_legacy_sync_enabled
        )

    @sync_router.post("/stop")
    async def stop_sync(request: Request):
        active_rt = getattr(request.app.state, "runtime", runtime)
        await active_rt.stop_sync()
        return {"message": "ROS sync service stopped"}

    @sync_router.post("/start")
    async def start_sync(request: Request):
        cfg = _resolve_active_settings(request)
        if not cfg.bff_legacy_sync_enabled:
            raise HTTPException(
                status_code=503,
                detail="Legacy ROS sync is disabled",
            )
        active_rt = getattr(request.app.state, "runtime", runtime)
        await active_rt.start_sync()
        return {"message": "ROS sync service started"}

    application.include_router(operator_router)
    application.include_router(sync_router)

    @application.exception_handler(Exception)
    async def global_exception_handler(request: Request, exc: Exception):
        logger.error(
            "Unhandled exception",
            path=request.url.path,
            method=request.method,
            error_type=type(exc).__name__,
        )
        return JSONResponse(
            status_code=500,
            headers={"Cache-Control": "no-store"},
            content={
                "error": "Internal server error",
                "message": "An error occurred",
            },
        )

    return application


__all__ = ["create_app", "health_check", "readiness_check"]
