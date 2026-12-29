"""Host-pinned fail-closed in-process ASGI transport for internal domain calls."""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass
from typing import Any

import httpx
import structlog

from munbon_canal.bff.runtime import BffHttpClients
from munbon_canal.ros_gis.runtime import RosGisHttpClients
from munbon_canal.scheduler.runtime import SchedulerHttpClients

logger = structlog.get_logger(__name__)

INTERNAL_DOMAIN_HOSTS: dict[str, str] = {
    "flow": "flow.internal",
    "scheduler": "scheduler.internal",
    "ros_gis": "ros-gis.internal",
}


DEFAULT_INTERNAL_TIMEOUT_SECONDS: float = 30.0
_REJECTED_TARGET_MSG = "internal ASGI transport rejected non-pinned target"
_REJECTED_REDIRECT_MSG = "internal ASGI transport rejected redirect response"
_TIMEOUT_MSG = "internal ASGI transport request timed out"
_FORBIDDEN_HOP_BY_HOP = frozenset(
    {
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)
_ALLOWED_CONNECTION_TOKENS = frozenset({"keep-alive", "close"})
_STRIPPED_ASGI_HEADERS = frozenset({"connection", "keep-alive"})


def _valid_timeout(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    fval = float(value)
    if not math.isfinite(fval) or fval < 0.0:
        return None
    return fval


def _resolve_request_timeout(
    request: httpx.Request,
    default: float = DEFAULT_INTERNAL_TIMEOUT_SECONDS,
) -> float:
    ext = request.extensions.get("timeout")
    if isinstance(ext, dict):
        candidates = [
            parsed
            for k in ("read", "write", "pool")
            if (parsed := _valid_timeout(ext.get(k))) is not None
        ]
        if candidates:
            return min(candidates)
        connect_val = _valid_timeout(ext.get("connect"))
        if connect_val is not None:
            return connect_val
    return default


def _build_sanitized_request(request: httpx.Request) -> httpx.Request:
    if not any(name.lower() in _STRIPPED_ASGI_HEADERS for name in request.headers.keys()):
        return request
    filtered_headers = [
        (k, v)
        for k, v in request.headers.raw
        if k.decode("latin-1").lower() not in _STRIPPED_ASGI_HEADERS
    ]
    return httpx.Request(
        method=request.method,
        url=request.url,
        headers=filtered_headers,
        stream=request.stream,
        extensions=dict(request.extensions),
    )


class _BorrowedASGITransport(httpx.AsyncBaseTransport):
    """Non-closing transport shim so closing one borrowed client cannot kill siblings."""

    def __init__(self, target: InternalASGITransport) -> None:
        self._target = target

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self._target.handle_async_request(request)

    async def aclose(self) -> None:
        return None


class InternalASGITransport(httpx.AsyncBaseTransport):
    """In-process ASGI transport enforcing strict host, scheme, port, and header pinning.

    Every ``httpx.ConnectError`` message is intentionally static and URL-free so
    upstream callers that format ``str(error)`` cannot leak credentials or paths.
    """

    def __init__(self, expected_host: str, *, app: Any = None) -> None:
        normalized = expected_host.strip().lower().rstrip(".")
        if not normalized:
            raise ValueError("expected_host must be non-empty")
        self._expected_host = normalized
        self._app: Any = None
        self._asgi_transport: httpx.ASGITransport | None = None
        self._closed = False
        if app is not None:
            self.bind(app)

    @property
    def expected_host(self) -> str:
        return self._expected_host

    @property
    def is_bound(self) -> bool:
        return self._asgi_transport is not None

    @property
    def is_closed(self) -> bool:
        return self._closed

    def bind(self, app: Any) -> None:
        if self._closed:
            raise RuntimeError("Internal ASGI transport is closed")
        if self._asgi_transport is not None:
            raise RuntimeError("Internal ASGI transport is already bound")
        self._app = app
        self._asgi_transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)

    def _has_forbidden_userinfo(self, request: httpx.Request) -> bool:
        url = request.url
        if url.userinfo:
            return True
        if b"@" in url.netloc:
            return True
        raw_authority = str(url).split("?", 1)[0].split("#", 1)[0]
        if "://" in raw_authority:
            after_scheme = raw_authority.partition("://")[2]
            authority = after_scheme.partition("/")[0]
            if "@" in authority:
                return True
        return False

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self._closed:
            raise httpx.ConnectError("internal ASGI transport is closed")
        if self._asgi_transport is None:
            raise httpx.ConnectError("internal ASGI transport is unbound")

        url = request.url
        if url.scheme != "http":
            raise httpx.ConnectError(_REJECTED_TARGET_MSG)
        host = (url.host or "").lower()
        if host != self._expected_host:
            raise httpx.ConnectError(_REJECTED_TARGET_MSG)
        if url.port not in (None, 80):
            raise httpx.ConnectError(_REJECTED_TARGET_MSG)
        if url.fragment or "#" in str(url):
            raise httpx.ConnectError(_REJECTED_TARGET_MSG)
        if self._has_forbidden_userinfo(request):
            raise httpx.ConnectError(_REJECTED_TARGET_MSG)

        host_values = request.headers.get_list("host")
        if len(host_values) != 1:
            raise httpx.ConnectError(_REJECTED_TARGET_MSG)
        raw_host = host_values[0]
        if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in raw_host):
            raise httpx.ConnectError(_REJECTED_TARGET_MSG)
        if raw_host.lower() not in (self._expected_host, f"{self._expected_host}:80"):
            raise httpx.ConnectError(_REJECTED_TARGET_MSG)

        for hdr_name in request.headers.keys():
            if hdr_name.lower() in _FORBIDDEN_HOP_BY_HOP:
                raise httpx.ConnectError(_REJECTED_TARGET_MSG)
        for conn_val in request.headers.get_list("connection"):
            tokens = [tok.strip().lower() for tok in conn_val.split(",") if tok.strip()]
            if any(tok not in _ALLOWED_CONNECTION_TOKENS for tok in tokens):
                raise httpx.ConnectError(_REJECTED_TARGET_MSG)

        dispatch_request = _build_sanitized_request(request)
        timeout_seconds = _resolve_request_timeout(request)
        if timeout_seconds == 0.0:
            raise httpx.ReadTimeout(_TIMEOUT_MSG)
        try:
            async with asyncio.timeout(timeout_seconds):
                response = await self._asgi_transport.handle_async_request(dispatch_request)
        except asyncio.CancelledError:
            raise
        except (asyncio.TimeoutError, TimeoutError):
            raise httpx.ReadTimeout(_TIMEOUT_MSG) from None

        if 300 <= response.status_code < 400:
            await response.aclose()
            raise httpx.ConnectError(_REJECTED_REDIRECT_MSG)
        return response

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._app = None
        transport = self._asgi_transport
        self._asgi_transport = None
        if transport is not None:
            await transport.aclose()


def _make_internal_client(transport: InternalASGITransport) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=_BorrowedASGITransport(transport),
        follow_redirects=False,
        timeout=httpx.Timeout(DEFAULT_INTERNAL_TIMEOUT_SECONDS, connect=5.0),
    )


@dataclass(frozen=True)
class InternalTransportRegistry:
    """Owner of all internal host-pinned ASGI transports and borrowed httpx clients."""

    transports: dict[str, InternalASGITransport]
    all_clients: tuple[httpx.AsyncClient, ...]
    scheduler_clients: SchedulerHttpClients
    ros_gis_clients: RosGisHttpClients
    bff_clients: BffHttpClients
    root_scheduler_client: httpx.AsyncClient

    def bind_app(self, domain: str, app: Any) -> None:
        transport = self.transports.get(domain)
        if transport is None:
            raise KeyError(f"Unknown internal transport domain: {domain!r}")
        transport.bind(app)

    def assert_all_bound(self) -> None:
        unbound = sorted(name for name, tr in self.transports.items() if not tr.is_bound)
        if unbound:
            raise RuntimeError(f"Internal ASGI transports are not bound: {unbound}")

    async def aclose_all(self) -> None:
        """Idempotently close every borrowed client and transport independently."""
        for client in self.all_clients:
            if not client.is_closed:
                try:
                    await client.aclose()
                except Exception as exc:
                    logger.warning(
                        "Failed closing internal httpx client",
                        error_type=type(exc).__name__,
                    )
        for name, transport in self.transports.items():
            try:
                await transport.aclose()
            except Exception as exc:
                logger.warning(
                    "Failed closing internal ASGI transport",
                    domain=name,
                    error_type=type(exc).__name__,
                )


def build_internal_transport_registry() -> InternalTransportRegistry:
    """Create host-pinned transports and per-consumer non-redirecting httpx clients."""
    transports = {
        domain: InternalASGITransport(host)
        for domain, host in INTERNAL_DOMAIN_HOSTS.items()
    }
    sched_flow = _make_internal_client(transports["flow"])
    sched_ros_gis = _make_internal_client(transports["ros_gis"])
    ros_flow = _make_internal_client(transports["flow"])
    ros_sched = _make_internal_client(transports["scheduler"])
    bff_flow = _make_internal_client(transports["flow"])
    bff_sched = _make_internal_client(transports["scheduler"])
    bff_ros = _make_internal_client(transports["ros_gis"])
    root_sched = _make_internal_client(transports["scheduler"])

    all_clients = (
        sched_flow,
        sched_ros_gis,
        ros_flow,
        ros_sched,
        bff_flow,
        bff_sched,
        bff_ros,
        root_sched,
    )
    return InternalTransportRegistry(
        transports=transports,
        all_clients=all_clients,
        scheduler_clients=SchedulerHttpClients(
            flow=sched_flow,
            ros_gis=sched_ros_gis,
        ),
        ros_gis_clients=RosGisHttpClients(
            scheduler=ros_sched,
            flow_monitoring=ros_flow,
        ),
        bff_clients=BffHttpClients(
            scheduler=bff_sched,
            flow_monitoring=bff_flow,
            ros=bff_ros,
        ),
        root_scheduler_client=root_sched,
    )


__all__ = [
    "INTERNAL_DOMAIN_HOSTS",
    "InternalASGITransport",
    "InternalTransportRegistry",
    "build_internal_transport_registry",
]
