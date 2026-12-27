"""Standalone ROS/GIS bootstrap entrypoint (uvicorn src.main:app)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from . import app_factory as _app_factory
from .api import schema
from .config import get_settings
from .config.settings import Settings
from .core import get_logger
from .db import DatabaseManager
from .runtime import validate_and_snapshot_sync_urls
from .services import spatial_mapping as _spatial_mapping_mod
from .services.integration_client import IntegrationClient
from .services.ros_sync_service import RosSyncService

logger = get_logger(__name__)
settings = get_settings()
db_manager = DatabaseManager()
_DEFAULT_SPATIAL_CLS = _spatial_mapping_mod.SpatialMappingService


def _make_standalone_spatial_service(settings_getter=None):
    cls = _spatial_mapping_mod.SpatialMappingService
    if cls is not _DEFAULT_SPATIAL_CLS:
        return cls()
    active_getter = settings_getter if callable(settings_getter) else (lambda: settings)
    return cls(db_manager=db_manager, settings_getter=active_getter)


_FORWARDED_COMPAT_METHODS = frozenset(
    {
        "start_periodic_sync",
        "stop_periodic_sync",
        "sync_ros_calculations",
        "sync_all_sections",
        "get_sync_status",
    }
)


class _StandaloneRosSyncProxy:
    """Method-only compatibility proxy; custom delegate exclusively owns mutable lifecycle state."""

    def __init__(self, delegate: RosSyncService, compat_singleton: RosSyncService):
        object.__setattr__(self, "_delegate", delegate)
        object.__setattr__(self, "_compat", compat_singleton)

    def __getattr__(self, name: str):
        if name in _FORWARDED_COMPAT_METHODS and name in self._compat.__dict__:
            val = self._compat.__dict__[name]
            orig_cls_attr = getattr(type(self._compat), name, None)
            is_restored_bound_method = (
                orig_cls_attr is not None
                and getattr(val, "__self__", None) is self._compat
                and getattr(val, "__func__", None) is orig_cls_attr
            )
            if not is_restored_bound_method:
                return val
        return getattr(self._delegate, name)

    def __setattr__(self, name: str, value: object) -> None:
        setattr(self._delegate, name, value)


ros_sync_service = RosSyncService(
    integration_client=IntegrationClient(settings_getter=lambda: settings),
    spatial_mapping_factory=lambda: _make_standalone_spatial_service(lambda: settings),
)


def build_daily_requirement_job(job_settings: Settings, manager: DatabaseManager):
    return _app_factory.build_daily_requirement_job(job_settings, manager)


async def start_daily_requirement_lifecycle(job, job_settings: Settings) -> None:
    await _app_factory.start_daily_requirement_lifecycle(job, job_settings, log=logger)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Standalone lifespan preserving module-level monkeypatch seams and full cleanup."""
    active_settings_getter = getattr(app.state, "settings_getter", None)
    active_settings = (
        active_settings_getter() if callable(active_settings_getter) else settings
    )
    logger.info("Starting ROS/GIS Integration Service", port=active_settings.port)
    daily_requirement_job = None
    runtime = getattr(app.state, "runtime", None)
    try:
        await db_manager.initialize()
        logger.info("Database connections initialized")
        daily_requirement_job = build_daily_requirement_job(active_settings, db_manager)
        app.state.daily_requirement_job = daily_requirement_job
        if runtime is not None:
            runtime.daily_requirement_job = daily_requirement_job
        await start_daily_requirement_lifecycle(daily_requirement_job, active_settings)
        if active_settings.ros_legacy_sync_enabled and not active_settings.use_mock_server:
            if runtime is not None:
                await runtime.start_sync()
            logger.info("ROS sync service started")
    except BaseException:
        if runtime is not None:
            await runtime.close_resources()
        else:
            if daily_requirement_job is not None:
                try:
                    await daily_requirement_job.stop()
                except Exception as exc:
                    logger.error("Failed stopping job", error_type=type(exc).__name__)
            ros_sync_service.stop_periodic_sync()
            await db_manager.close()
        app.state.daily_requirement_job = None
        raise

    try:
        yield
    finally:
        logger.info("Shutting down ROS/GIS Integration Service")
        if runtime is not None:
            await runtime.close_resources()
        else:
            if daily_requirement_job is not None:
                try:
                    await daily_requirement_job.stop()
                except Exception as exc:
                    logger.error("Failed stopping job", error_type=type(exc).__name__)
            ros_sync_service.stop_periodic_sync()
            await db_manager.close()
        app.state.daily_requirement_job = None
        logger.info("Database connections closed")


async def health_check():
    """Process liveness only; dependency truth is reported by /ready."""
    return {
        "status": "healthy",
        "service": settings.service_name,
        "version": "1.0.0",
    }


async def readiness_check(request):
    """Database-backed readiness preserving standalone module settings seam."""
    active_settings_getter = getattr(request.app.state, "settings_getter", None)
    active_settings = (
        active_settings_getter() if callable(active_settings_getter) else settings
    )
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
        logger.error("Readiness check failed", error_type=type(exc).__name__)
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


def create_app(app_settings: Optional[Settings] = None) -> FastAPI:
    """Standalone factory preserving legacy ``main.*`` singleton monkeypatch seams."""
    cfg = app_settings or settings
    app_ref: list[Optional[FastAPI]] = [None]

    def _base_settings() -> Settings:
        return app_settings if app_settings is not None else settings

    def _live_app_settings() -> Settings:
        app_obj = app_ref[0]
        if app_obj is not None:
            state_getter = getattr(app_obj.state, "settings_getter", None)
            if callable(state_getter):
                return state_getter()
        return _base_settings()

    app_sync = RosSyncService(
        integration_client=IntegrationClient(settings_getter=_live_app_settings),
        spatial_mapping_factory=lambda: _make_standalone_spatial_service(
            _live_app_settings
        ),
        sync_guard=lambda: validate_and_snapshot_sync_urls(_live_app_settings),
    )
    sync_service = _StandaloneRosSyncProxy(
        app_sync, ros_sync_service
    )  # type: ignore[assignment]

    application = _app_factory.create_app(
        cfg,
        settings_getter=_base_settings,
        db_manager=db_manager,
        ros_sync_service=sync_service,
        lifespan_override=lifespan,
        graphql_schema=schema,
    )
    app_ref[0] = application
    return application


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "src.main:app",
        host=settings.host,
        port=settings.port,
        reload=settings.environment == "development",
        log_level=settings.log_level.lower(),
    )
