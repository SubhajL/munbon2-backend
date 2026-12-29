"""T03: Unit tests for zero-dep pure-ASGI HTTP metrics helper in water_planning_core."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from water_planning_core.api.http_metrics import (
    ALLOWED_HTTP_METHODS,
    HttpMetricsMiddleware,
    classify_http_status,
    normalize_http_labels,
)


def _http_scope(
    method: str = "GET",
    path: str = "/raw/secret/12345",
    *,
    route_path: str | None = None,
    query_string: bytes = b"filter=active",
) -> dict[str, Any]:
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": query_string,
        "headers": [],
    }
    if route_path is not None:
        scope["route"] = SimpleNamespace(path=route_path)
    return scope


def test_classify_http_status_boundaries():
    assert classify_http_status(100) == "other"
    assert classify_http_status(199) == "other"
    assert classify_http_status(200) == "2xx"
    assert classify_http_status(299) == "2xx"
    assert classify_http_status(300) == "3xx"
    assert classify_http_status(399) == "3xx"
    assert classify_http_status(400) == "4xx"
    assert classify_http_status(499) == "4xx"
    assert classify_http_status(500) == "5xx"
    assert classify_http_status(599) == "5xx"
    assert classify_http_status(600) == "other"
    assert classify_http_status(True) == "other"  # type: ignore[arg-type]
    assert classify_http_status("200") == "other"  # type: ignore[arg-type]


def test_normalize_http_labels_bounds_method_and_route_template():
    assert ALLOWED_HTTP_METHODS == frozenset(
        {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
    )
    assert normalize_http_labels(_http_scope("get", "/items/99", route_path="/items/{item_id}")) == (
        "GET",
        "/items/{item_id}",
    )
    assert normalize_http_labels(_http_scope("BREW", "/secret/path/999")) == (
        "OTHER",
        "__unmatched__",
    )
    # Non-ASCII method tokens MUST NOT Unicode-fold to standard verbs.
    assert normalize_http_labels(_http_scope("po\u017ft", "/x")) == ("OTHER", "__unmatched__")
    assert normalize_http_labels(_http_scope("opt\u0131ons", "/x")) == ("OTHER", "__unmatched__")
    assert normalize_http_labels(_http_scope("POST", "/items/99", route_path="")) == (
        "POST",
        "__unmatched__",
    )


def test_http_metrics_middleware_observes_after_routing_and_handles_streams_and_errors(
    caplog: pytest.LogCaptureFixture,
):
    recorded: list[tuple[str, str, int, float]] = []

    def _observe(method: str, route: str, status_code: int, duration: float) -> None:
        recorded.append((method, route, status_code, duration))

    async def _recv() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    # 1. Streaming response sets scope["route"] inside downstream app.
    async def _stream_app(scope: Any, receive: Any, send: Any) -> None:
        del receive
        scope["route"] = SimpleNamespace(path="/stream/{id}")
        await send({"type": "http.response.start", "status": 201, "headers": []})
        await send({"type": "http.response.body", "body": b"part1-", "more_body": True})
        await send({"type": "http.response.body", "body": b"part2", "more_body": False})

    sent: list[dict[str, Any]] = []

    async def _collect_send(message: dict[str, Any]) -> None:
        sent.append(message)

    asyncio.run(
        HttpMetricsMiddleware(_stream_app, observe=_observe)(
            _http_scope("post", "/stream/secret-42"), _recv, _collect_send
        )
    )
    assert [m["body"] for m in sent if m["type"] == "http.response.body"] == [b"part1-", b"part2"]
    assert len(recorded) == 1
    method, route, code, dur = recorded[0]
    assert (method, route, code) == ("POST", "/stream/{id}", 201)
    assert dur >= 0.0

    # 2. Unhandled pre-start exception records 500 and re-raises unchanged.
    recorded.clear()

    async def _boom_app(scope: Any, receive: Any, send: Any) -> None:
        del receive, send
        scope["route"] = SimpleNamespace(path="/boom")
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        asyncio.run(
            HttpMetricsMiddleware(_boom_app, observe=_observe)(
                _http_scope("GET", "/boom"), _recv, _collect_send
            )
        )
    assert len(recorded) == 1
    assert recorded[0][:3] == ("GET", "/boom", 500)
    assert recorded[0][3] >= 0.0

    # 3. Post-start streaming failure keeps already-sent 206 status and re-raises.
    recorded.clear()
    sent.clear()

    async def _mid_stream_fail(scope: Any, receive: Any, send: Any) -> None:
        del receive
        scope["route"] = SimpleNamespace(path="/stream/{id}")
        await send({"type": "http.response.start", "status": 206, "headers": []})
        await send({"type": "http.response.body", "body": b"chunk", "more_body": True})
        raise RuntimeError("stream broke")

    with pytest.raises(RuntimeError, match="stream broke"):
        asyncio.run(
            HttpMetricsMiddleware(_mid_stream_fail, observe=_observe)(
                _http_scope("GET", "/stream/1"), _recv, _collect_send
            )
        )
    assert len(recorded) == 1
    assert recorded[0][:3] == ("GET", "/stream/{id}", 206)

    # 4. Bool and non-int status values fall back to 500.
    for bad_status in (True, "200"):
        recorded.clear()

        async def _bad_status(scope: Any, receive: Any, send: Any, _st: Any = bad_status) -> None:
            del receive
            scope["route"] = SimpleNamespace(path="/bad")
            await send({"type": "http.response.start", "status": _st, "headers": []})

        asyncio.run(
            HttpMetricsMiddleware(_bad_status, observe=_observe)(
                _http_scope("GET", "/bad"), _recv, _collect_send
            )
        )
        assert recorded[0][:3] == ("GET", "/bad", 500)

    # 5. Failing observer or route.path property MUST NOT mask success, exception, or CancelledError.
    def _failing_observe(_m: str, _r: str, _s: int, _d: float) -> None:
        raise ValueError("observer blew up")

    sent.clear()

    async def _ok_app(scope: Any, receive: Any, send: Any) -> None:
        del receive
        scope["route"] = SimpleNamespace(path="/ok")
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok", "more_body": False})

    caplog.clear()
    with caplog.at_level("WARNING", logger="water_planning_core.api.http_metrics"):
        asyncio.run(
            HttpMetricsMiddleware(_ok_app, observe=_failing_observe)(
                _http_scope("GET", "/ok"), _recv, _collect_send
            )
        )
    assert sent[0]["status"] == 200
    assert len(caplog.records) == 1
    assert caplog.records[0].getMessage() == "HTTP metrics observation failed"
    assert "observer blew up" not in caplog.text
    assert getattr(caplog.records[0], "error_type", None) == "ValueError"

    class _ExplodingRoute:
        @property
        def path(self) -> str:
            raise RuntimeError("route exploded")

    sent.clear()
    caplog.clear()

    async def _exploding_route_app(scope: Any, receive: Any, send: Any) -> None:
        del receive
        scope["route"] = _ExplodingRoute()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok", "more_body": False})

    with caplog.at_level("WARNING", logger="water_planning_core.api.http_metrics"):
        asyncio.run(
            HttpMetricsMiddleware(_exploding_route_app, observe=_observe)(
                _http_scope("GET", "/ok"), _recv, _collect_send
            )
        )
    assert sent[0]["status"] == 200
    assert len(caplog.records) == 1
    assert "route exploded" not in caplog.text
    assert getattr(caplog.records[0], "error_type", None) == "RuntimeError"

    orig_err = RuntimeError("downstream boom")

    async def _orig_fail(scope: Any, receive: Any, send: Any) -> None:
        del scope, receive, send
        raise orig_err

    with pytest.raises(RuntimeError) as err_info:
        asyncio.run(
            HttpMetricsMiddleware(_orig_fail, observe=_failing_observe)(
                _http_scope("GET", "/fail"), _recv, _collect_send
            )
        )
    assert err_info.value is orig_err

    cancel_err = asyncio.CancelledError("downstream cancel")

    async def _cancel_app(scope: Any, receive: Any, send: Any) -> None:
        del scope, receive, send
        raise cancel_err

    with pytest.raises(asyncio.CancelledError) as cancel_info:
        asyncio.run(
            HttpMetricsMiddleware(_cancel_app, observe=_failing_observe)(
                _http_scope("GET", "/cancel"), _recv, _collect_send
            )
        )
    assert cancel_info.value is cancel_err

    # 6. Non-HTTP (websocket / lifespan) scopes pass through untouched without observing.
    recorded.clear()
    seen_types: list[str] = []

    async def _passthrough_app(scope: Any, receive: Any, send: Any) -> None:
        del receive, send
        seen_types.append(scope["type"])

    mw = HttpMetricsMiddleware(_passthrough_app, observe=_observe)
    for scope_type in ("websocket", "lifespan"):
        asyncio.run(mw({"type": scope_type}, _recv, _collect_send))
    assert seen_types == ["websocket", "lifespan"]
    assert recorded == []
