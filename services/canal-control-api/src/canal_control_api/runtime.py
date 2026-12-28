"""Composition runtime owning sub-apps, internal transports, and lifecycle ordering."""

from __future__ import annotations

from collections.abc import AsyncIterator
import asyncio
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from prometheus_client import CollectorRegistry
import structlog

from .metrics import build_host_metrics_registry
from .settings import CanalMonolithSettings
from .transport import InternalTransportRegistry

logger = structlog.get_logger(__name__)

MOUNT_PREFIXES: dict[str, str] = {
    "flow": "/flow",
    "scheduler": "/scheduler",
    "ros_gis": "/ros-gis",
    "bff": "/bff",
}
STARTUP_ORDER: tuple[str, ...] = ("flow", "scheduler", "ros_gis", "bff")


class MonolithLifecycleError(RuntimeError):
    """Sanitized lifecycle failure raised without raw driver/credential exception chains."""


class CanalMonolithRuntime:
    """Sole owner of the 4 domain sub-apps, borrowed transports, and lifecycle state."""

    def __init__(
        self,
        *,
        settings: CanalMonolithSettings,
        transports: InternalTransportRegistry,
        flow_app: FastAPI,
        scheduler_app: FastAPI,
        ros_gis_app: FastAPI,
        bff_app: FastAPI,
        metrics_registry: CollectorRegistry | None = None,
    ) -> None:
        self.settings = settings
        self.transports = transports
        self.flow_app = flow_app
        self.scheduler_app = scheduler_app
        self.ros_gis_app = ros_gis_app
        self.bff_app = bff_app
        self.subapps: dict[str, FastAPI] = {
            "flow": flow_app,
            "scheduler": scheduler_app,
            "ros_gis": ros_gis_app,
            "bff": bff_app,
        }
        self.metrics_registry = (
            metrics_registry
            if metrics_registry is not None
            else build_host_metrics_registry(service_name=settings.service_name)
        )
        self.started = False
        self._active = False
        self._closed = False

    async def _unwind_subapps(
        self,
        entered: list[tuple[str, Any]],
        *,
        during_startup: bool,
    ) -> BaseException | None:
        control_flow_excs = (asyncio.CancelledError, KeyboardInterrupt, SystemExit)
        first_control_flow: BaseException | None = None
        first_ordinary: BaseException | None = None
        for domain, cm in reversed(entered):
            try:
                await cm.__aexit__(None, None, None)
            except BaseException as exc:
                logger.error(
                    "Sub-app shutdown failed",
                    domain=domain,
                    error_type=type(exc).__name__,
                )
                if isinstance(exc, control_flow_excs):
                    if first_control_flow is None:
                        first_control_flow = exc
                elif not during_startup and first_ordinary is None:
                    first_ordinary = exc
        try:
            await self.transports.aclose_all()
        except BaseException as exc:
            logger.error(
                "Internal transport shutdown failed",
                error_type=type(exc).__name__,
            )
            if isinstance(exc, control_flow_excs):
                if first_control_flow is None:
                    first_control_flow = exc
            elif not during_startup and first_ordinary is None:
                first_ordinary = exc
        if first_control_flow is not None:
            return first_control_flow
        return first_ordinary if not during_startup else None

    @asynccontextmanager
    async def lifespan(self, app: FastAPI) -> AsyncIterator[None]:
        del app
        control_flow_excs = (asyncio.CancelledError, KeyboardInterrupt, SystemExit)
        if self._active:
            raise RuntimeError("Canal monolith runtime lifespan is already active")
        if self._closed:
            raise RuntimeError("Canal monolith runtime is closed and cannot be re-entered")

        self._active = True
        entered: list[tuple[str, Any]] = []
        failed_domain: str | None = None
        try:
            for domain in STARTUP_ORDER:
                failed_domain = domain
                subapp = self.subapps[domain]
                cm = subapp.router.lifespan_context(subapp)
                await cm.__aenter__()
                entered.append((domain, cm))
            failed_domain = None
            self.started = True
        except BaseException as exc:
            self.started = False
            self._closed = True
            self._active = False
            unwind_err = await self._unwind_subapps(entered, during_startup=True)
            if isinstance(exc, control_flow_excs):
                raise
            domain_label = failed_domain or "unknown"
            logger.error(
                "Sub-app startup failed",
                domain=domain_label,
                error_type=type(exc).__name__,
            )
            if isinstance(unwind_err, control_flow_excs):
                raise unwind_err
            raise MonolithLifecycleError(
                f"Canal monolith startup failed in domain '{domain_label}' ({type(exc).__name__})"
            ) from None

        body_exc: BaseException | None = None
        try:
            yield
        except BaseException as exc:
            body_exc = exc
            raise
        finally:
            self.started = False
            self._closed = True
            self._active = False
            shutdown_error = await self._unwind_subapps(entered, during_startup=False)
            if isinstance(shutdown_error, control_flow_excs) and not isinstance(
                body_exc, control_flow_excs
            ):
                raise shutdown_error
            if body_exc is None and shutdown_error is not None:
                raise MonolithLifecycleError(
                    f"Canal monolith shutdown failed ({type(shutdown_error).__name__})"
                ) from None


__all__ = [
    "MOUNT_PREFIXES",
    "STARTUP_ORDER",
    "CanalMonolithRuntime",
    "MonolithLifecycleError",
]
