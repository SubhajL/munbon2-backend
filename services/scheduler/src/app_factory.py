"""FastAPI application factory for standalone and monolith-embedded Scheduler runtimes."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, Awaitable, Callable, Dict, Optional

from fastapi import FastAPI, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .api.middleware.request_id import RequestIDMiddleware
from .api.v1.routes import api_router
from .core.config import Settings
from .core.logger import get_logger, setup_logging
from .core.redis import RedisClient
from .runtime import SchedulerHttpClients, SchedulerRuntime, resolve_runtime

logger = get_logger(__name__)


def _docs_urls(
    environment: str,
) -> tuple[Optional[str], Optional[str], Optional[str]]:
    if environment.strip().lower() == "development":
        return ("/docs", "/redoc", "/openapi.json")
    return (None, None, None)


def create_app(
    settings: Settings,
    *,
    engine: Any = None,
    session_factory: Any = None,
    redis_client: Optional[RedisClient] = None,
    http_clients: Optional[SchedulerHttpClients] = None,
    run_startup_ddl: bool = False,
    configure_logging: bool = False,
    include_metrics_route: bool = True,
    isolated_runtime: bool = True,
    engine_override_getter: Optional[Callable[[], Any]] = None,
) -> FastAPI:
    """Create a Scheduler FastAPI app bound to its own ``SchedulerRuntime`` instance."""
    if configure_logging:
        setup_logging(settings)

    runtime = SchedulerRuntime(
        settings,
        engine=engine,
        session_factory=session_factory,
        redis_client=redis_client,
        http_clients=http_clients,
        run_startup_ddl=run_startup_ddl,
        engine_override_getter=engine_override_getter,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> Any:
        async with runtime.lifespan(app):
            yield

    docs_url, redoc_url, openapi_url = _docs_urls(settings.environment)
    app = FastAPI(
        title=settings.app_name,
        description="Weekly batch scheduler with real-time adaptation for Munbon Irrigation System",
        version=settings.app_version,
        docs_url=docs_url,
        redoc_url=redoc_url,
        openapi_url=openapi_url,
        lifespan=lifespan,
    )

    app.state.runtime = runtime
    app.state.isolated_runtime = isolated_runtime
    app.state.settings = settings
    app.state.optimize_limited_adjustment_plan = (
        runtime.optimize_limited_adjustment_plan
    )
    app.state.device_capability_snapshot = runtime.device_capability_snapshot

    # Inner -> outer middleware registration: CORSMiddleware MUST be registered last (outermost).
    @app.middleware("http")
    async def _enforce_no_store_on_protected_paths(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        headers = (
            {}
            if request.url.path in {"/health", "/ready"}
            else {"Cache-Control": "no-store"}
        )
        try:
            response = await call_next(request)
        except Exception as exc:
            logger.error(
                "Unhandled scheduler request error on {} {}: {}",
                request.method,
                request.url.path,
                type(exc).__name__,
            )
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content={"detail": "Internal server error"},
                headers=headers,
            )
        if request.url.path not in {"/health", "/ready"}:
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    app.add_middleware(RequestIDMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(Exception)
    async def _sanitized_unhandled_exception_handler(
        request: Request, exc: Exception
    ) -> JSONResponse:
        logger.error(
            "Unhandled scheduler request error on {} {}: {}",
            request.method,
            request.url.path,
            type(exc).__name__,
        )
        headers = (
            {}
            if request.url.path in {"/health", "/ready"}
            else {"Cache-Control": "no-store"}
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Internal server error"},
            headers=headers,
        )

    @app.get("/", response_model=Dict[str, Any])
    async def root() -> Dict[str, Any]:
        """Root endpoint"""
        return {
            "service": settings.app_name,
            "version": settings.app_version,
            "status": "operational",
            "docs": docs_url,
        }

    @app.get("/health", response_model=Dict[str, Any])
    async def health_check() -> Dict[str, Any]:
        """Liveness-only health check endpoint"""
        return {
            "status": "healthy",
            "service": settings.app_name,
            "version": settings.app_version,
        }

    @app.get("/ready", response_model=Dict[str, Any])
    async def readiness_check(request: Request) -> Response | Dict[str, Any]:
        """Dependency-truth readiness using the runtime's engine, redis, and settings."""
        from .core.readiness import check_scheduler_readiness

        resolved_runtime = resolve_runtime(request)
        active_runtime = resolved_runtime if resolved_runtime is not None else runtime
        active_engine = active_runtime.active_engine()
        active_redis = active_runtime.redis_client
        if active_engine is None or active_redis is None:
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={
                    "status": "not ready",
                    "checks": {"runtime": "not_started"},
                },
            )
        result = await check_scheduler_readiness(
            active_engine,
            active_redis,
            settings=active_runtime.settings,
        )
        body = {
            "status": "ready" if result.ready else "not ready",
            "checks": result.checks,
        }
        if not result.ready:
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content=body,
            )
        return body

    if include_metrics_route:

        @app.get("/metrics")
        async def metrics_endpoint(request: Request) -> Response:
            from .api.metrics import render_metrics
            from .core.control_metrics import METRICS_CONTENT_TYPE

            resolved_runtime = resolve_runtime(request)
            active_runtime = resolved_runtime if resolved_runtime is not None else runtime
            active_engine = active_runtime.active_engine()
            active_redis = active_runtime.redis_client
            if active_engine is None or active_redis is None:
                from .core.control_metrics import (
                    render_metric_families,
                    scrape_error_family,
                )

                body = render_metric_families([scrape_error_family(True)])
                return Response(content=body, media_type=METRICS_CONTENT_TYPE)
            body = await render_metrics(active_engine, active_redis)
            return Response(content=body, media_type=METRICS_CONTENT_TYPE)

    app.include_router(api_router, prefix="/api/v1")
    return app


__all__ = ["_docs_urls", "create_app"]
