"""T2: Host-pinned in-process ASGI transport & borrowed client bundle tests (W2-S1f)."""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse


def _echo_app(label: str) -> FastAPI:
    app = FastAPI()

    @app.post("/echo/{item}")
    async def echo(item: str, request: Request) -> JSONResponse:
        body = await request.body()
        return JSONResponse(
            status_code=201,
            content={
                "app": label,
                "item": item,
                "query": dict(request.query_params),
                "host": request.headers.get("host"),
                "hdr": request.headers.get("x-test-hdr"),
                "body": body.decode("utf-8"),
            },
        )

    @app.get("/redir")
    async def redir() -> RedirectResponse:
        return RedirectResponse(url="http://evil.invalid/steal", status_code=302)

    @app.get("/ok")
    async def ok(request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "service": label,
                "has_connection_hdr": "connection" in request.headers,
                "has_keep_alive_hdr": "keep-alive" in request.headers,
            }
        )

    @app.get("/stall")
    async def stall() -> JSONResponse:
        import asyncio

        await asyncio.sleep(5.0)
        return JSONResponse({"service": label})

    return app


@pytest.mark.asyncio
async def test_internal_asgi_transport_routes_pinned_host_and_preserves_payload():
    from canal_control_api.transport import InternalASGITransport

    transport = InternalASGITransport("flow.internal")
    with pytest.raises(httpx.ConnectError) as unbound_err:
        await transport.handle_async_request(httpx.Request("GET", "http://flow.internal/ok"))
    assert "flow.internal" not in str(unbound_err.value)

    transport.bind(_echo_app("flow"))
    with pytest.raises(RuntimeError, match="already bound"):
        transport.bind(_echo_app("other"))

    async with httpx.AsyncClient(transport=transport, follow_redirects=False) as client:
        resp = await client.post(
            "http://flow.internal/echo/gate-1?a=1&b=two",
            headers={"X-Test-Hdr": "ok-hdr"},
            content=b"payload-bytes",
        )
        assert resp.status_code == 201
        assert resp.json() == {
            "app": "flow",
            "item": "gate-1",
            "query": {"a": "1", "b": "two"},
            "host": "flow.internal",
            "hdr": "ok-hdr",
            "body": "payload-bytes",
        }

        # M1: fail-closed redirect policy rejects 3xx responses with static URL-free error.
        with pytest.raises(httpx.ConnectError) as redir_err:
            await client.get("http://flow.internal/redir")
        assert "redirect" in str(redir_err.value).lower()
        assert "evil.invalid" not in str(redir_err.value)
        assert "flow.internal" not in str(redir_err.value)


@pytest.mark.asyncio
async def test_internal_asgi_transport_rejects_unpinned_targets_without_leaking_canaries():
    from canal_control_api.transport import InternalASGITransport

    canary = "CANARY_NO_LEAK_774411"
    transport = InternalASGITransport("flow.internal", app=_echo_app("flow"))
    userinfo_url = "".join(("http://", "user", ":", canary, "@", "flow.internal/ok"))
    bad_requests = [
        httpx.Request("GET", f"http://evil.invalid/{canary}"),
        httpx.Request("GET", f"https://flow.internal/{canary}"),
        httpx.Request("GET", f"http://flow.internal:8080/{canary}"),
        httpx.Request("GET", userinfo_url),
        httpx.Request("GET", "http://:@flow.internal/ok"),
        httpx.Request("GET", "http://flow.internal/ok", headers={"Host": "evil.invalid"}),
        httpx.Request("GET", "http://flow.internal/ok", headers={"Host": "flow.internal:8080"}),
        # F3 / M1: fragments, missing/empty/duplicate Host, forbidden hop-by-hop headers.
        httpx.Request("GET", f"http://flow.internal/ok#{canary}"),
        httpx.Request("GET", f"http://flow.internal/ok?x=1#{canary}"),
        httpx.Request("GET", "http://flow.internal/ok#"),
        httpx.Request(
            "GET",
            "http://flow.internal/ok",
            headers=[("Host", "")],
        ),
        httpx.Request(
            "GET",
            "http://flow.internal/ok",
            headers=[("Host", "flow.internal"), ("Host", "flow.internal")],
        ),
        httpx.Request(
            "GET",
            "http://flow.internal/ok",
            headers={"Transfer-Encoding": "chunked"},
        ),
        httpx.Request(
            "GET",
            "http://flow.internal/ok",
            headers={"Upgrade": "websocket"},
        ),
        httpx.Request(
            "GET",
            "http://flow.internal/ok",
            headers={"Proxy-Authorization": "Basic " + canary},
        ),
        httpx.Request(
            "GET",
            "http://flow.internal/ok",
            headers={"Connection": "x-munbon-internal-token"},
        ),
    ]
    missing_host_req = httpx.Request("GET", "http://flow.internal/ok")
    missing_host_req.headers.pop("host", None)
    bad_requests.append(missing_host_req)
    # Note: httpx 0.26.0 strips empty `@` (`http://@flow.internal/ok` -> `http://flow.internal/ok`)
    # at URL-parse time before any transport sees it. Verify empty-userinfo normalization explicitly.
    assert httpx.URL("http://@flow.internal/ok") == httpx.URL("http://flow.internal/ok")
    for req in bad_requests:
        with pytest.raises(httpx.ConnectError) as exc_info:
            await transport.handle_async_request(req)
        rendered = f"{exc_info.value}\n{exc_info.value!r}"
        assert canary not in rendered
        assert "evil.invalid" not in rendered
        assert "flow.internal" not in rendered

    await transport.aclose()
    assert transport._app is None
    with pytest.raises(httpx.ConnectError) as closed_err:
        await transport.handle_async_request(httpx.Request("GET", "http://flow.internal/ok"))
    assert "closed" in str(closed_err.value).lower()
    assert canary not in str(closed_err.value)


@pytest.mark.asyncio
async def test_internal_asgi_transport_enforces_timeout_cancellation_and_header_stripping():
    """H2 + F3/M1: explicit asyncio timeout, CancelledError propagation, Connection stripping."""
    import asyncio
    from canal_control_api.transport import InternalASGITransport

    transport = InternalASGITransport("flow.internal", app=_echo_app("flow"))
    async with httpx.AsyncClient(transport=transport, follow_redirects=False) as client:
        # Normal Connection: keep-alive is accepted and stripped before ASGI.
        ok = await client.get(
            "http://flow.internal/ok",
            headers={"Connection": "keep-alive", "Keep-Alive": "timeout=5"},
        )
        assert ok.status_code == 200
        assert ok.json()["has_connection_hdr"] is False
        assert ok.json()["has_keep_alive_hdr"] is False

        # Stalled target times out via caller timeout extension with static URL-free message.
        with pytest.raises(httpx.ReadTimeout) as timeout_err:
            await client.get("http://flow.internal/stall", timeout=0.05)
        assert "flow.internal" not in str(timeout_err.value)
        assert "stall" not in str(timeout_err.value)

        # External cancellation propagates as CancelledError (not converted to ReadTimeout).
        task = asyncio.create_task(client.get("http://flow.internal/stall", timeout=5.0))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        # R2-M3 + LOW-1: explicit zero timeout triggers immediate ReadTimeout; inf/bool fall back.
        from canal_control_api.transport import (
            DEFAULT_INTERNAL_TIMEOUT_SECONDS,
            _resolve_request_timeout,
        )

        req_inf = httpx.Request("GET", "http://flow.internal/ok")
        req_inf.extensions["timeout"] = {"read": float("inf"), "write": float("nan"), "pool": None}
        assert _resolve_request_timeout(req_inf) == DEFAULT_INTERNAL_TIMEOUT_SECONDS
        req_bool = httpx.Request("GET", "http://flow.internal/ok")
        req_bool.extensions["timeout"] = {"read": True, "connect": False}
        assert _resolve_request_timeout(req_bool) == DEFAULT_INTERNAL_TIMEOUT_SECONDS
        req_zero = httpx.Request("GET", "http://flow.internal/ok")
        req_zero.extensions["timeout"] = {"read": 0.0, "write": 5.0, "pool": 5.0}
        assert _resolve_request_timeout(req_zero) == 0.0

        with pytest.raises(httpx.ReadTimeout) as z_err:
            await client.get("http://flow.internal/stall", timeout=0.0)
        assert "flow.internal" not in str(z_err.value)
        with pytest.raises(httpx.ReadTimeout):
            await client.get(
                "http://flow.internal/stall",
                timeout=httpx.Timeout(5.0, read=0.0),
            )

        # R3 polish: zero timeout rejects immediately BEFORE entering a non-suspending handler.
        entered_calls = 0

        sync_app = FastAPI()

        @sync_app.get("/instant")
        async def instant() -> JSONResponse:
            nonlocal entered_calls
            entered_calls += 1
            return JSONResponse({"ok": True})

        instant_tr = InternalASGITransport("flow.internal", app=sync_app)
        async with httpx.AsyncClient(transport=instant_tr, follow_redirects=False) as instant_c:
            with pytest.raises(httpx.ReadTimeout):
                await instant_c.get("http://flow.internal/instant", timeout=0.0)
        assert entered_calls == 0

        # R2-L2: padded or control-bearing Host headers are rejected before dispatch.
        for bad_host in (" flow.internal", "flow.internal ", "flow.internal\t", "flow.internal\r"):
            req_bad_host = httpx.Request("GET", "http://flow.internal/ok")
            req_bad_host.headers["host"] = bad_host
            with pytest.raises(httpx.ConnectError):
                await transport.handle_async_request(req_bad_host)


@pytest.mark.asyncio
async def test_build_internal_transport_registry_enforces_bind_no_redirect_and_close():
    from canal_control_api.transport import build_internal_transport_registry

    registry = build_internal_transport_registry()
    with pytest.raises(RuntimeError, match="not bound"):
        registry.assert_all_bound()

    registry.bind_app("flow", _echo_app("flow"))
    registry.bind_app("scheduler", _echo_app("scheduler"))
    registry.bind_app("ros_gis", _echo_app("ros_gis"))
    registry.assert_all_bound()

    assert registry.bff_clients.flow_monitoring is not None
    assert registry.bff_clients.scheduler is not None
    assert registry.bff_clients.ros is not None
    assert registry.ros_gis_clients.flow_monitoring is not None
    assert registry.ros_gis_clients.scheduler is not None
    assert registry.scheduler_clients.flow is not None
    assert registry.scheduler_clients.ros_gis is not None

    with pytest.raises(httpx.ConnectError) as r_flow_err:
        await registry.scheduler_clients.flow.get("http://flow.internal/redir")
    assert "redirect" in str(r_flow_err.value).lower()
    r_ros = await registry.bff_clients.ros.get("http://ros-gis.internal/ok")
    assert r_ros.status_code == 200
    assert r_ros.json()["service"] == "ros_gis"
    r_sched = await registry.root_scheduler_client.get("http://scheduler.internal/ok")
    assert r_sched.status_code == 200
    assert r_sched.json()["service"] == "scheduler"

    # F10: closing one borrowed client must not disable sibling clients targeting the same domain.
    await registry.bff_clients.scheduler.aclose()
    r_sched_still_alive = await registry.root_scheduler_client.get("http://scheduler.internal/ok")
    assert r_sched_still_alive.status_code == 200

    await registry.aclose_all()
    # Idempotent second close must succeed cleanly.
    await registry.aclose_all()
    assert registry.root_scheduler_client.is_closed
    assert registry.bff_clients.flow_monitoring.is_closed
    assert all(tr._app is None for tr in registry.transports.values())
