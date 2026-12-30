"""Composed FastAPI application factory for the Munbon Canal Modular Monolith."""

from __future__ import annotations

import hmac
import json
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette._utils import get_route_path
from starlette.types import ASGIApp, Message, Receive, Scope, Send
import structlog

from munbon_canal.bff import create_app as create_bff_app
from munbon_canal.bff.config.settings import Settings as BffSettings
from munbon_canal.flow import create_app as create_flow_app
from munbon_canal.flow.config.settings import Settings as FlowSettings
from munbon_canal.ros_gis import create_app as create_ros_gis_app
from munbon_canal.ros_gis.config.settings import Settings as RosGisSettings
from munbon_canal.scheduler import create_app as create_scheduler_app
from munbon_canal.scheduler.core.config import Settings as SchedulerSettings
from water_planning_core.api.auth import extract_bearer_credential, load_principal_for_role
from water_planning_core.clients.scheduler_principal_client import SchedulerPrincipalClient
from water_planning_core.core import logging as wpc_logging

from . import __version__
from .metrics import DEFAULT_METRICS_TIMEOUT_SECONDS, render_monolith_metrics
from .readiness import DEFAULT_READINESS_TIMEOUT_SECONDS, evaluate_monolith_readiness
from .runtime import MOUNT_PREFIXES, CanalMonolithRuntime
from .settings import INTERNAL_SCHEDULER_URL, CanalMonolithSettings
from .transport import build_internal_transport_registry

logger = structlog.get_logger(__name__)

FLOW_INTERNAL_AUTH_HEADER = "X-Munbon-Internal-Token"
_NO_STORE_HEADERS = {"Cache-Control": "no-store"}
_MOUNT_PREFIX_SLASHES: tuple[str, ...] = tuple(f"{p}/" for p in MOUNT_PREFIXES.values())
_MAX_SCHEDULER_ERROR_BYTES = 65536
_SAFE_SCHEDULER_5XX_DETAILS = frozenset(
    {
        "Internal server error",
        "draft store is unavailable",
        "control-plan store is unavailable",
        "authority grant evidence is unavailable",
        "stored control-plan document is corrupt",
        "device capability configuration is unavailable",
        "model snapshot is incomplete",
        "token revocation store is unavailable",
        "scheduler_principal_unavailable",
        "Service unavailable",
        "Database unavailable",
        "Redis unavailable",
        "Upstream service unavailable",
        "Upstream service contract error",
        "draft composition failed on an internal invariant",
    }
)
_STATIC_SCHEDULER_5XX_DETAILS: dict[int, str] = {
    502: "Upstream service contract error",
    503: "Upstream service unavailable",
    504: "Upstream service timeout",
}
_SAFE_SCHEDULER_READY_KEYS = frozenset(
    {"database", "migrations", "control_tables", "redis", "dispatch_worker"}
)
_SAFE_SCHEDULER_READY_VALUES = frozenset(
    {"ok", "missing", "incomplete", "drift", "error", "unreachable", "disabled", "stale"}
)


class _SchedulerErrorSanitizerMiddleware:
    """Sanitize mounted Scheduler 5xx responses to block deferred B-20 detail disclosure."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        status_code: int | None = None
        start_headers: list[tuple[bytes, bytes]] = []
        buffered: bytearray = bytearray()
        overflow = False
        intercept = False
        route_path = get_route_path(scope)

        async def _send(message: Message) -> None:
            nonlocal status_code, start_headers, overflow, intercept
            msg_type = message.get("type")
            if msg_type == "http.response.start":
                code = int(message.get("status", 200))
                if code >= 500:
                    intercept = True
                    status_code = code
                    start_headers = list(message.get("headers", []))
                    return
                await send(message)
                return
            if msg_type == "http.response.body" and intercept:
                chunk = bytes(message.get("body", b""))
                if not overflow:
                    if len(buffered) + len(chunk) > _MAX_SCHEDULER_ERROR_BYTES:
                        overflow = True
                    else:
                        buffered.extend(chunk)
                if not message.get("more_body", False):
                    await self._emit_sanitized(
                        send,
                        status_code=status_code or 500,
                        start_headers=start_headers,
                        raw_body=bytes(buffered),
                        overflow=overflow,
                        route_path=route_path,
                        method=str(scope.get("method", "")),
                    )
                return
            await send(message)

        await self._app(scope, receive, _send)

    async def _emit_sanitized(
        self,
        send: Send,
        *,
        status_code: int,
        start_headers: list[tuple[bytes, bytes]],
        raw_body: bytes,
        overflow: bool,
        route_path: str,
        method: str,
    ) -> None:
        safe_payload: bytes | None = None
        if not overflow and raw_body:
            def _no_dups(pairs: list[tuple[str, object]]) -> dict[str, object]:
                obj: dict[str, object] = {}
                for k, v in pairs:
                    if k in obj:
                        raise ValueError("duplicate json key")
                    obj[k] = v
                return obj

            try:
                parsed = json.loads(
                    raw_body.decode("utf-8"),
                    object_pairs_hook=_no_dups,
                )
            except Exception:
                parsed = None
            if (
                route_path == "/ready"
                and isinstance(parsed, dict)
                and set(parsed.keys()) == {"status", "checks"}
                and (
                    parsed == {"status": "not ready", "checks": {"runtime": "not_started"}}
                    or (
                        isinstance(parsed.get("status"), str)
                        and parsed["status"] in {"not ready", "unhealthy", "degraded", "ready"}
                        and isinstance(parsed.get("checks"), dict)
                        and all(
                            isinstance(k, str)
                            and k in _SAFE_SCHEDULER_READY_KEYS
                            and isinstance(v, str)
                            and v in _SAFE_SCHEDULER_READY_VALUES
                            for k, v in parsed["checks"].items()
                        )
                    )
                )
            ):
                safe_payload = json.dumps(
                    {"status": parsed["status"], "checks": dict(parsed["checks"])}
                ).encode("utf-8")
            elif (
                isinstance(parsed, dict)
                and set(parsed.keys()) == {"detail"}
                and isinstance(parsed.get("detail"), str)
                and parsed["detail"] in _SAFE_SCHEDULER_5XX_DETAILS
            ):
                safe_payload = json.dumps({"detail": parsed["detail"]}).encode("utf-8")

        if safe_payload is None:
            detail = _STATIC_SCHEDULER_5XX_DETAILS.get(status_code, "Internal server error")
            safe_payload = json.dumps({"detail": detail}).encode("utf-8")

        headers = [
            (k, v)
            for k, v in start_headers
            if k.lower()
            not in (b"content-type", b"content-length", b"transfer-encoding", b"cache-control")
        ]
        headers.append((b"content-type", b"application/json"))
        headers.append((b"cache-control", b"no-store"))
        headers.append((b"content-length", str(len(safe_payload)).encode("ascii")))
        await send({"type": "http.response.start", "status": status_code, "headers": headers})
        is_head = method.upper() == "HEAD"
        await send(
            {
                "type": "http.response.body",
                "body": b"" if is_head else safe_payload,
                "more_body": False,
            }
        )


class _SanitizedBoundaryMiddleware:
    """Prevent raw internal exceptions from leaking and complete mid-stream failures cleanly."""

    def __init__(self, app: ASGIApp) -> None:
        self._asgi_app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._asgi_app(scope, receive, send)
            return

        started = False
        completed = False

        async def _send(message: Message) -> None:
            nonlocal started, completed
            msg_type = message.get("type")
            if msg_type == "http.response.start":
                started = True
            elif msg_type == "http.response.body" and not message.get("more_body", False):
                completed = True
            await send(message)

        try:
            await self._asgi_app(scope, receive, _send)
        except Exception as exc:
            logger.error(
                "Unhandled monolith ASGI boundary exception",
                path=scope.get("path", ""),
                method=scope.get("method", ""),
                error_type=type(exc).__name__,
            )
            if not started:
                response = JSONResponse(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    content={"detail": "Internal server error"},
                    headers=_NO_STORE_HEADERS,
                )
                await response(scope, receive, send)
            elif not completed:
                await send({"type": "http.response.body", "body": b"", "more_body": False})


class _RootOnlyCORSMiddleware:
    """Apply fail-closed CORS only to root routes, passing mounted sub-apps through untouched."""

    def __init__(self, app: ASGIApp, *, allow_origins: list[str]) -> None:
        self._raw_app = app
        self._cors_app = CORSMiddleware(
            app=app,
            allow_origins=allow_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=[
                "Authorization",
                "Content-Type",
                FLOW_INTERNAL_AUTH_HEADER,
                "X-Request-ID",
            ],
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            route_path = get_route_path(scope)
            if any(route_path.startswith(prefix) for prefix in _MOUNT_PREFIX_SLASHES):
                await self._raw_app(scope, receive, send)
                return
            await self._cors_app(scope, receive, send)
            return
        await self._raw_app(scope, receive, send)


async def _require_metrics_auth(request: Request, runtime: CanalMonolithRuntime) -> None:
    """Strict dual-mode metrics auth with zero fall-through across headers."""
    internal_values = request.headers.getlist(FLOW_INTERNAL_AUTH_HEADER.lower())
    auth_values = request.headers.getlist("authorization")

    if len(internal_values) > 1:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden",
            headers=_NO_STORE_HEADERS,
        )
    if len(auth_values) > 1:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers=_NO_STORE_HEADERS,
        )

    if internal_values:
        expected = runtime.settings.flow_monitoring_internal_auth.get_secret_value().strip()
        presented = internal_values[0]
        if (
            not expected
            or not presented
            or not hmac.compare_digest(
                presented.encode("utf-8"),
                expected.encode("utf-8"),
            )
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden",
                headers=_NO_STORE_HEADERS,
            )
        return

    bearer = extract_bearer_credential(auth_values[0]) if auth_values else None
    if bearer is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers=_NO_STORE_HEADERS,
        )
    if not runtime.started:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="scheduler_principal_unavailable",
            headers=_NO_STORE_HEADERS,
        )

    principal_client = SchedulerPrincipalClient(
        base_url=INTERNAL_SCHEDULER_URL,
        http_client=runtime.transports.root_scheduler_client,
    )
    try:
        await load_principal_for_role(bearer, principal_client, "admin")
    except HTTPException as exc:
        merged_headers = dict(exc.headers or {})
        merged_headers["Cache-Control"] = "no-store"
        raise HTTPException(
            status_code=exc.status_code,
            detail=exc.detail,
            headers=merged_headers,
        ) from exc


async def health_check(request: Request) -> JSONResponse:
    """Process liveness probe ONLY (never probes DB/Redis)."""
    runtime: CanalMonolithRuntime = request.app.state.runtime
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content={
            "status": "healthy",
            "service": runtime.settings.service_name,
            "version": __version__,
        },
        headers=_NO_STORE_HEADERS,
    )


async def readiness_check(request: Request) -> JSONResponse:
    """Aggregated fail-closed local readiness across all 4 monolith domains (zero self-HTTP)."""
    runtime: CanalMonolithRuntime = request.app.state.runtime
    timeout_seconds = float(
        getattr(
            request.app.state,
            "readiness_timeout_seconds",
            DEFAULT_READINESS_TIMEOUT_SECONDS,
        )
    )
    result = await evaluate_monolith_readiness(runtime, timeout_seconds=timeout_seconds)
    body = {
        "status": "ready" if result.ready else "not ready",
        "service": runtime.settings.service_name,
        "version": __version__,
        "checks": result.checks,
    }
    return JSONResponse(
        status_code=status.HTTP_200_OK if result.ready else status.HTTP_503_SERVICE_UNAVAILABLE,
        content=body,
        headers=_NO_STORE_HEADERS,
    )


def create_app(
    settings: CanalMonolithSettings,
    *,
    configure_logging: bool = False,
    readiness_timeout_seconds: float = DEFAULT_READINESS_TIMEOUT_SECONDS,
    metrics_timeout_seconds: float = DEFAULT_METRICS_TIMEOUT_SECONDS,
    subapp_overrides: Mapping[str, FastAPI] | None = None,
) -> FastAPI:
    """Build the composed Canal Modular Monolith FastAPI host with zero import-time I/O."""
    if configure_logging:
        wpc_logging.setup_logging(
            log_level=settings.log_level,
            environment=settings.environment,
        )

    transports = build_internal_transport_registry()
    overrides = dict(subapp_overrides or {})

    if "flow" in overrides:
        flow_app = overrides["flow"]
    else:
        flow_cfg = FlowSettings.from_monolith_config(settings.to_flow_config())
        flow_app = create_flow_app(
            flow_cfg,
            bind_module_globals=False,
            configure_logging=False,
            include_metrics_route=False,
            require_prediction_engine_readiness=True,
        )

    if "scheduler" in overrides:
        scheduler_app = overrides["scheduler"]
    else:
        sched_cfg = SchedulerSettings.from_monolith_config(settings.to_scheduler_config())
        scheduler_app = create_scheduler_app(
            sched_cfg,
            http_clients=transports.scheduler_clients,
            run_startup_ddl=False,
            configure_logging=False,
            include_metrics_route=False,
            isolated_runtime=True,
        )

    if "ros_gis" in overrides:
        ros_gis_app = overrides["ros_gis"]
    else:
        ros_cfg = RosGisSettings.from_monolith_config(settings.to_ros_gis_config())
        ros_gis_app = create_ros_gis_app(
            ros_cfg,
            http_clients=transports.ros_gis_clients,
        )

    if "bff" in overrides:
        bff_app = overrides["bff"]
    else:
        bff_cfg = BffSettings.from_monolith_config(settings.to_bff_config())
        bff_app = create_bff_app(
            bff_cfg,
            http_clients=transports.bff_clients,
        )

    transports.bind_app("flow", flow_app)
    transports.bind_app("scheduler", scheduler_app)
    transports.bind_app("ros_gis", ros_gis_app)
    transports.assert_all_bound()

    runtime = CanalMonolithRuntime(
        settings=settings,
        transports=transports,
        flow_app=flow_app,
        scheduler_app=scheduler_app,
        ros_gis_app=ros_gis_app,
        bff_app=bff_app,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with runtime.lifespan(app):
            yield

    is_dev = settings.environment == "development"
    app = FastAPI(
        title="Munbon Canal Control API",
        description="Composed modular monolith hosting Flow, Scheduler, ROS-GIS, and BFF domains.",
        version=__version__,
        lifespan=lifespan,
        docs_url="/docs" if is_dev else None,
        redoc_url="/redoc" if is_dev else None,
        openapi_url="/openapi.json" if is_dev else None,
    )
    app.state.runtime = runtime
    app.state.settings = settings
    app.state.readiness_timeout_seconds = readiness_timeout_seconds
    app.state.metrics_timeout_seconds = metrics_timeout_seconds

    app.add_middleware(_SanitizedBoundaryMiddleware)
    app.add_middleware(_RootOnlyCORSMiddleware, allow_origins=list(settings.cors_origins))

    @app.get("/")
    async def root() -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "service": settings.service_name,
                "version": __version__,
                "mounts": dict(MOUNT_PREFIXES),
                "endpoints": {
                    "health": "/health",
                    "ready": "/ready",
                    "metrics": "/metrics",
                    "docs": "/docs" if is_dev else None,
                },
            },
            headers=_NO_STORE_HEADERS,
        )

    app.add_api_route("/health", health_check, methods=["GET"])
    app.add_api_route("/ready", readiness_check, methods=["GET"])

    @app.get("/metrics", include_in_schema=False)
    async def metrics_endpoint(request: Request) -> Response:
        try:
            await _require_metrics_auth(request, runtime)
        except HTTPException as exc:
            headers = dict(exc.headers or {})
            headers["Cache-Control"] = "no-store"
            return JSONResponse(
                status_code=exc.status_code,
                content={"detail": exc.detail},
                headers=headers,
            )
        metrics_timeout = float(
            getattr(
                request.app.state,
                "metrics_timeout_seconds",
                DEFAULT_METRICS_TIMEOUT_SECONDS,
            )
        )
        payload, media_type = await render_monolith_metrics(
            runtime, timeout_seconds=metrics_timeout
        )
        return Response(
            content=payload,
            media_type=media_type,
            headers=_NO_STORE_HEADERS,
        )

    app.mount(MOUNT_PREFIXES["flow"], flow_app)
    app.mount(MOUNT_PREFIXES["scheduler"], _SchedulerErrorSanitizerMiddleware(scheduler_app))
    app.mount(MOUNT_PREFIXES["ros_gis"], ros_gis_app)
    app.mount(MOUNT_PREFIXES["bff"], bff_app)
    return app


__all__ = [
    "FLOW_INTERNAL_AUTH_HEADER",
    "create_app",
    "health_check",
    "readiness_check",
]
