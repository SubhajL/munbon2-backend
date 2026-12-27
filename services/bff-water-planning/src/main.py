"""Standalone BFF Water Planning entrypoint (uvicorn src.main:app)."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
import httpx
import uvicorn

from . import app_factory as _app_factory
from .api.routes import (
    control_plans,
    planning_depth_roster,
    planning_depths,
    planning_depths_v2,
)
from .config import get_settings
from .config.redis import get_redis_config
from .core import get_logger
from .db import DatabaseManager
from .runtime import BffRuntime
from .services import readiness_service as _readiness_service

logger = get_logger(__name__)
settings = get_settings()
db_manager = DatabaseManager()
redis_config = get_redis_config()
_standalone_runtime = BffRuntime(
    settings=settings,
    settings_getter=lambda: settings,
    db_manager=db_manager,
    redis_config=redis_config,
)
ros_sync_service = _standalone_runtime.ros_sync_service


def __getattr__(name: str):
    if name == "daily_demand_scheduler":
        return _standalone_runtime.daily_demand_scheduler
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def register_planning_routes(application: FastAPI) -> None:
    """Literal planning route registrations preserved for AST wiring verification."""
    application.include_router(control_plans.router)
    application.include_router(planning_depth_roster.router)
    application.include_router(planning_depths.router)
    application.include_router(planning_depths_v2.router)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Manage standalone application lifecycle via the runtime coordinator."""
    logger.info("Starting Water Planning BFF Service", port=settings.port)
    runtime: BffRuntime = getattr(app.state, "runtime", _standalone_runtime)
    app.state.db_manager = db_manager
    try:
        await db_manager.initialize()
        logger.info("Database connections initialized")
        owned_http = httpx.AsyncClient(
            timeout=_readiness_service.build_probe_timeout(settings)
        )
        app.state.http_client = owned_http
        runtime._owned_http_client = owned_http
        logger.info("Pooled upstream HTTP client initialized")

        if settings.bff_legacy_sync_enabled and not settings.use_mock_server:
            await runtime.start_sync()
            logger.info("ROS sync service started")

        if settings.bff_daily_demand_scheduler_enabled:
            await runtime.daily_demand_scheduler.start_scheduler()
            logger.info("Daily demand scheduler started")

        try:
            await redis_config.create_redis_client()
            if redis_config.is_connected:
                logger.info("Redis client initialized for event publishing")
            else:
                logger.warning("Redis not available - event publishing disabled")
        except Exception as exc:
            logger.error(
                "Failed to initialize Redis", error_type=type(exc).__name__
            )
            logger.warning("Running without event publishing capability")

        try:
            await runtime.cache_manager.connect()
        except Exception as exc:
            logger.error(
                "Failed to initialize cache manager", error_type=type(exc).__name__
            )

        yield
    finally:
        logger.info("Shutting down Water Planning BFF Service")
        state_http = getattr(app.state, "http_client", None)
        tracked_http = runtime._owned_http_client
        await runtime.close_resources()
        if state_http is not None and state_http is not tracked_http:
            try:
                await state_http.aclose()
                logger.info("Pooled upstream HTTP client closed")
            except Exception as exc:
                logger.error(
                    "Failed to close HTTP client", error_type=type(exc).__name__
                )


async def health_check():
    """Process liveness ONLY — never claims dependency health."""
    return {
        "status": "healthy",
        "service": settings.service_name,
        "version": "2.0.0",
    }


async def readiness_check(request: Request):
    """Dependency-truth readiness: local DB + required upstreams."""
    result = await _readiness_service.evaluate_bff_readiness(
        getattr(request.app.state, "http_client", None),
        getattr(request.app.state, "db_manager", None),
        settings,
        targets=_readiness_service.build_required_targets(settings),
        timeout=_readiness_service.build_probe_timeout(settings),
        wall_clock_seconds=_readiness_service.build_probe_wall_clock_seconds(settings),
    )
    body = {
        "status": "ready" if result.ready else "not ready",
        "checks": result.checks,
    }
    if not result.ready:
        return JSONResponse(status_code=503, content=body)
    return body


def create_app() -> FastAPI:
    """Create the standalone BFF FastAPI application sharing app_factory wiring."""
    application = _app_factory.create_app(
        settings,
        settings_getter=lambda: settings,
        lifespan_override=lifespan,
        planning_routes_registrar=register_planning_routes,
        runtime_override=_standalone_runtime,
    )
    return application


app = create_app()

if __name__ == "__main__":
    uvicorn.run(
        "src.main:app",
        host=settings.host,
        port=settings.port,
        reload=settings.environment == "development",
    )
