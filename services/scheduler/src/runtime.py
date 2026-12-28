"""Runtime-owned lifecycle, engine, Redis, HTTP clients, and capability state for Scheduler."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial
from typing import Any, Callable, Optional

from fastapi import FastAPI
import httpx
from starlette.requests import HTTPConnection

from .algorithms.hydraulic_schedule_optimizer import (
    optimize_limited_adjustment_plan,
)
from .core.config import Settings, get_settings
from .core.database import Base, create_scheduler_engine, create_session_factory
from .core.device_capabilities import (
    DeviceCapabilityConfigError,
    empty_device_capability_snapshot,
    load_device_capability_snapshot,
)
from .core.logger import get_logger
from .core.redis import RedisClient

logger = get_logger(__name__)


@dataclass(frozen=True)
class SchedulerHttpClients:
    """Optional borrowed ``httpx.AsyncClient`` handles (never closed by SchedulerRuntime)."""

    flow: Optional[httpx.AsyncClient] = None
    ros_gis: Optional[httpx.AsyncClient] = None
    ros: Optional[httpx.AsyncClient] = None
    gis: Optional[httpx.AsyncClient] = None
    weather: Optional[httpx.AsyncClient] = None
    auth: Optional[httpx.AsyncClient] = None
    scada: Optional[httpx.AsyncClient] = None


class SchedulerRuntime:
    """Sole owner of Scheduler runtime state for standalone and monolith-embedded apps."""

    def __init__(
        self,
        settings: Settings,
        *,
        engine: Any = None,
        session_factory: Any = None,
        redis_client: Optional[RedisClient] = None,
        http_clients: Optional[SchedulerHttpClients] = None,
        run_startup_ddl: bool = False,
        engine_override_getter: Optional[Callable[[], Any]] = None,
    ) -> None:
        self.settings = settings
        self.engine: Any = engine
        self._owns_engine = engine is None
        self.session_factory: Any = session_factory
        self._owns_session_factory = session_factory is None
        self.redis_client: Optional[RedisClient] = redis_client
        self._owns_redis = redis_client is None
        self.http_clients = http_clients or SchedulerHttpClients()
        self._run_startup_ddl = run_startup_ddl
        self._engine_override_getter = engine_override_getter
        self._started = False

        self.optimize_limited_adjustment_plan = partial(
            optimize_limited_adjustment_plan,
            model_step_seconds=settings.control_model_step_seconds,
            max_intermediate_trims=settings.control_max_intermediate_trims,
            solver_timeout_seconds=settings.optimization_timeout_seconds,
        )
        self.device_capability_snapshot = self._load_snapshot()

    def _load_snapshot(self) -> Any:
        try:
            return load_device_capability_snapshot(
                {
                    "SCHEDULER_DEVICE_CAPABILITY_SNAPSHOT_PATH": (
                        self.settings.scheduler_device_capability_snapshot_path or ""
                    )
                }
            )
        except DeviceCapabilityConfigError as error:
            logger.error(
                "device-capability snapshot failed to load; activation disabled: {}",
                type(error).__name__,
            )
            return empty_device_capability_snapshot()

    def active_engine(self) -> Any:
        if self._engine_override_getter is not None:
            override = self._engine_override_getter()
            if override is not None:
                return override
        return self.engine

    def active_session_factory(self) -> Any:
        override = (
            self._engine_override_getter()
            if self._engine_override_getter is not None
            else None
        )
        if override is not None:
            return create_session_factory(override)
        return self.session_factory

    def _publish_state(self, app: FastAPI) -> None:
        app.state.runtime = self
        app.state.settings = self.settings
        app.state.optimize_limited_adjustment_plan = (
            self.optimize_limited_adjustment_plan
        )
        app.state.device_capability_snapshot = self.device_capability_snapshot

    async def startup(self, app: FastAPI) -> None:
        """Initialize owned DB/Redis resources and run degrade-on-failure recovery."""
        self._publish_state(app)
        if self.settings.jwt_claim_policy_mode == "strict":
            logger.warning(
                "jwt_claim_policy_mode=strict is active: every access token MUST carry "
                "a non-blank jti and roles or it will be rejected (401). Confirm the "
                "issuer emits jti before enabling strict."
            )
        logger.info(
            "Starting {} service on port {}",
            self.settings.service_name,
            self.settings.service_port,
        )
        try:
            override_engine = (
                self._engine_override_getter()
                if self._engine_override_getter is not None
                else None
            )
            if override_engine is not None:
                engine_for_startup = override_engine
                session_factory_for_startup = create_session_factory(override_engine)
            else:
                if self.engine is None:
                    self.engine = create_scheduler_engine(self.settings)
                    self._owns_engine = True
                if self.session_factory is None:
                    self.session_factory = create_session_factory(self.engine)
                    self._owns_session_factory = True
                engine_for_startup = self.engine
                session_factory_for_startup = self.session_factory

            if self._run_startup_ddl:
                async with engine_for_startup.begin() as conn:
                    await conn.run_sync(Base.metadata.create_all)
                logger.info("Database tables created/verified")

            if self.redis_client is None:
                self.redis_client = RedisClient(settings=self.settings)
                self._owns_redis = True
            await self.redis_client.connect()
            logger.info("Redis client initialized")

            try:
                from .repositories.control_plan_repository import (
                    PostgresControlPlanRepository,
                )
                from .services.open_loop_execution_service import (
                    OpenLoopExecutionService,
                )

                async with session_factory_for_startup() as session:
                    await OpenLoopExecutionService(
                        PostgresControlPlanRepository(),
                        execution_mode=self.settings.control_execution_mode,
                        premove_seconds=self.settings.control_premove_validation_seconds,
                    ).recover_execution_state(session)
            except Exception as error:  # noqa: BLE001 — degrade-on-failure startup
                logger.error(
                    "authority recovery failed; continuing, control tables gate readiness: {}",
                    type(error).__name__,
                )

            self._started = True
        except BaseException:
            await self.shutdown(app)
            raise

    async def shutdown(self, app: FastAPI) -> None:
        """Idempotently dispose owned engine and disconnect owned Redis only."""
        del app
        logger.info("Shutting down service")
        self._started = False
        if self._owns_redis and self.redis_client is not None:
            try:
                await self.redis_client.disconnect()
            except Exception as error:  # noqa: BLE001 — error-isolated teardown
                logger.error("Redis disconnect failed: {}", type(error).__name__)
            finally:
                self.redis_client = None
        if self._owns_engine and self.engine is not None:
            dispose = getattr(self.engine, "dispose", None)
            if callable(dispose):
                try:
                    await dispose()
                except Exception as error:  # noqa: BLE001 — error-isolated teardown
                    logger.error("Engine dispose failed: {}", type(error).__name__)
            self.engine = None
            if self._owns_session_factory:
                self.session_factory = None
        logger.info("Service stopped")

    @asynccontextmanager
    async def lifespan(self, app: FastAPI) -> Any:
        await self.startup(app)
        try:
            yield
        finally:
            await self.shutdown(app)


def resolve_runtime(connection: Optional[HTTPConnection]) -> Optional[SchedulerRuntime]:
    """Return the app-bound ``SchedulerRuntime``, failing closed if isolated runtime is missing."""
    if connection is None:
        return None
    app = getattr(connection, "app", None)
    state = getattr(app, "state", None)
    if state is None:
        return None
    runtime: Optional[SchedulerRuntime] = getattr(state, "runtime", None)
    if runtime is None and getattr(state, "isolated_runtime", False):
        raise RuntimeError("Isolated scheduler runtime is not attached to app.state")
    return runtime


def resolve_active_settings(
    connection: Optional[HTTPConnection],
    *,
    module_globals: Optional[Mapping[str, Any]] = None,
) -> Settings:
    """Resolve settings from runtime, explicit test monkeypatch, or standalone lazy cache."""
    runtime = resolve_runtime(connection)
    if runtime is not None:
        return runtime.settings
    if module_globals is not None and "settings" in module_globals:
        patched = module_globals["settings"]
        return patched  # type: ignore[no-any-return]
    return get_settings()


__all__ = [
    "SchedulerHttpClients",
    "SchedulerRuntime",
    "resolve_active_settings",
    "resolve_runtime",
]
