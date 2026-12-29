"""Zero-dependency pure-ASGI HTTP metrics middleware shared across Python services."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
import logging
import time
from typing import Any

logger = logging.getLogger(__name__)

ALLOWED_HTTP_METHODS: frozenset[str] = frozenset(
    {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
)

ASGIApp = Callable[
    [
        dict[str, Any],
        Callable[[], Awaitable[dict[str, Any]]],
        Callable[[dict[str, Any]], Awaitable[None]],
    ],
    Awaitable[None],
]
ObserveCallback = Callable[[str, str, int, float], None]


def classify_http_status(status_code: int) -> str:
    """Map an HTTP status code to a bounded cardinality class label."""
    if isinstance(status_code, bool) or not isinstance(status_code, int):
        return "other"
    if 200 <= status_code < 300:
        return "2xx"
    if 300 <= status_code < 400:
        return "3xx"
    if 400 <= status_code < 500:
        return "4xx"
    if 500 <= status_code < 600:
        return "5xx"
    return "other"


def normalize_http_labels(scope: Mapping[str, Any]) -> tuple[str, str]:
    """Return bounded ``(method, route_template)`` labels without raw paths or query strings."""
    raw_method = scope.get("method")
    if isinstance(raw_method, str) and raw_method.isascii():
        method_upper = raw_method.upper()
        method = method_upper if method_upper in ALLOWED_HTTP_METHODS else "OTHER"
    else:
        method = "OTHER"

    route_obj = scope.get("route")
    route_path = getattr(route_obj, "path", None)
    if isinstance(route_path, str) and route_path:
        route = route_path
    else:
        route = "__unmatched__"
    return method, route


class HttpMetricsMiddleware:
    """Pure-ASGI observer recording one outcome per HTTP request after routing."""

    def __init__(self, app: ASGIApp, *, observe: ObserveCallback) -> None:
        self._app = app
        self._observe = observe

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        if scope.get("type") != "http":
            await self._app(scope, receive, send)
            return

        status_code = 500
        started_at = time.perf_counter()

        async def _send(message: dict[str, Any]) -> None:
            nonlocal status_code
            if message.get("type") == "http.response.start":
                raw_status = message.get("status", 500)
                if isinstance(raw_status, int) and not isinstance(raw_status, bool):
                    status_code = raw_status
            await send(message)

        try:
            await self._app(scope, receive, _send)
        finally:
            try:
                duration_seconds = max(0.0, time.perf_counter() - started_at)
                method, route = normalize_http_labels(scope)
                self._observe(method, route, status_code, duration_seconds)
            except Exception as exc:
                # Never replace downstream exceptions or asyncio.CancelledError.
                logger.warning(
                    "HTTP metrics observation failed",
                    extra={"error_type": type(exc).__name__},
                )


__all__ = [
    "ALLOWED_HTTP_METHODS",
    "HttpMetricsMiddleware",
    "classify_http_status",
    "normalize_http_labels",
]
