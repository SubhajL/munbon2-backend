"""FastAPI application factory for standalone and monolith-embedded Flow runtimes."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, Callable, Optional

from fastapi import Depends, FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
import structlog

from .api import router as api_router
from .api.auth import require_flow_internal_auth
from .config.settings import Settings
from .core.logging import setup_logging
from .core.readiness import check_flow_readiness
from .runtime import FlowRuntime

logger = structlog.get_logger()


def _docs_urls(
    environment: str,
) -> tuple[Optional[str], Optional[str], Optional[str]]:
    if environment.strip().lower() == "development":
        return ("/docs", "/redoc", "/openapi.json")
    return (None, None, None)


def create_app(
    settings: Settings,
    *,
    bind_module_globals: bool = False,
    configure_logging: bool = False,
    include_metrics_route: bool = True,
    require_prediction_engine_readiness: Optional[bool] = None,
    descriptor_loader: Optional[Callable[[str, str], Any]] = None,
) -> FastAPI:
    """Create a Flow Monitoring FastAPI app bound to its own FlowRuntime instance."""
    if configure_logging:
        setup_logging(settings.log_level)

    isolated_runtime = not bind_module_globals
    if require_prediction_engine_readiness is None:
        require_prediction_engine_readiness = isolated_runtime

    runtime = FlowRuntime(settings, descriptor_loader=descriptor_loader)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with runtime.lifespan(app, bind_module_globals=bind_module_globals):
            yield

    docs_url, redoc_url, openapi_url = _docs_urls(settings.environment)
    app = FastAPI(
        title="Flow Monitoring Service",
        description=(
            "Comprehensive hydraulic monitoring including flow rates, "
            "water volumes, and levels"
        ),
        version="1.0.0",
        lifespan=lifespan,
        docs_url=docs_url,
        redoc_url=redoc_url,
        openapi_url=openapi_url,
    )

    app.state.runtime = runtime
    app.state.isolated_runtime = isolated_runtime
    app.state.settings = settings
    app.state.flow_monitoring_internal_auth = settings.flow_monitoring_internal_auth
    app.state.gate_disabled_reason = runtime.gate_disabled_reason
    app.state.gate_controller = None
    app.state.gate_registry = None
    app.state.db_manager = None

    @app.middleware("http")
    async def _enforce_no_store_on_protected_paths(request: Request, call_next):
        response = await call_next(request)
        if request.url.path not in {"/health", "/ready"}:
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.exception_handler(Exception)
    async def _sanitized_unhandled_exception_handler(
        request: Request, exc: Exception
    ) -> JSONResponse:
        logger.error(
            "Unhandled flow-monitoring request error",
            path=request.url.path,
            method=request.method,
            error_type=type(exc).__name__,
        )
        headers = (
            {}
            if request.url.path in {"/health", "/ready"}
            else {"Cache-Control": "no-store"}
        )
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error"},
            headers=headers,
        )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=bool(settings.cors_origins_list),
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Munbon-Internal-Token"],
    )

    # Exact 49 protected /api/v1/* routes behind fail-closed S2S internal auth
    app.include_router(
        api_router,
        prefix=settings.api_prefix,
        dependencies=[Depends(require_flow_internal_auth)],
    )

    if include_metrics_route:

        @app.get(
            "/metrics",
            dependencies=[Depends(require_flow_internal_auth)],
            include_in_schema=False,
        )
        async def metrics_endpoint(request: Request):
            """Prometheus metrics endpoint (protected by S2S auth, runtime-isolated)."""
            active_runtime = getattr(request.app.state, "runtime", runtime)
            return Response(
                content=generate_latest(active_runtime.metrics.registry),
                media_type=CONTENT_TYPE_LATEST,
                headers={"Cache-Control": "no-store"},
            )

    @app.get("/health")
    async def health_check():
        """Process liveness ONLY — never claims dependency health."""
        return {
            "status": "healthy",
            "service": settings.service_name,
            "version": "1.0.0",
        }

    @app.get("/ready")
    async def readiness_check(request: Request):
        """Fail-closed dependency-truth readiness for Flow Monitoring."""
        active_db = getattr(request.app.state, "db_manager", None)
        result = await check_flow_readiness(
            request.app,
            active_db,
            require_prediction_engine=require_prediction_engine_readiness,
        )
        body = {
            "status": "ready" if result.ready else "not ready",
            "checks": result.checks,
        }
        if not result.ready:
            return JSONResponse(status_code=503, content=body)
        return body

    @app.get("/", dependencies=[Depends(require_flow_internal_auth)])
    async def root():
        """Root endpoint"""
        return {
            "service": settings.service_name,
            "version": "1.0.0",
            "description": "Flow Monitoring Service for Munbon Irrigation System",
        }

    return app


__all__ = ["_docs_urls", "create_app"]
