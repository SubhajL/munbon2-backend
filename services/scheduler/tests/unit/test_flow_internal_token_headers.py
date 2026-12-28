import httpx
import pytest
from pydantic import SecretStr

from src.core.config import Settings
from src.services.clients.control_flow_client import ControlFlowClient
from src.services.clients.flow_monitoring_client import FlowMonitoringClient
from tests.unit.test_config import _seed_required_env
from tests.unit.test_control_service_clients import (
    _prediction_body,
    _prediction_request,
    _prediction_response,
    _snapshot_body,
)


_FLOW_HEADER = "X-Munbon-Internal-Token"
_FLOW_HEADER_LOWER = _FLOW_HEADER.lower()


def _seed_base(monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_required_env(monkeypatch)
    monkeypatch.setenv(
        "POSTGRES_URL", "postgresql://postgres:postgres@localhost:5432/postgres"
    )


def test_settings_flow_monitoring_internal_auth_is_optional_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base(monkeypatch)
    monkeypatch.delenv("FLOW_MONITORING_INTERNAL_TOKEN", raising=False)
    s_default = Settings(_env_file=None)
    assert s_default.flow_monitoring_internal_auth is None

    monkeypatch.setenv("FLOW_MONITORING_INTERNAL_TOKEN", "   ")
    s_blank = Settings(_env_file=None)
    assert s_blank.flow_monitoring_internal_auth is None

    sample_val = "flow-internal-test-auth-value-123"
    monkeypatch.setenv("FLOW_MONITORING_INTERNAL_TOKEN", sample_val)
    s_set = Settings(_env_file=None)
    assert isinstance(s_set.flow_monitoring_internal_auth, SecretStr)
    assert s_set.flow_monitoring_internal_auth.get_secret_value() == sample_val
    assert sample_val not in repr(s_set)


@pytest.mark.asyncio
async def test_control_flow_client_sends_internal_auth_when_configured() -> None:
    seen_headers: list[httpx.Headers] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(request.headers)
        if request.url.path.endswith("/model-snapshots"):
            return httpx.Response(200, json=_snapshot_body())
        return _prediction_response(_prediction_body())

    client = ControlFlowClient(
        "http://flow",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        internal_auth="header-123",
    )
    await client.create_model_snapshot()
    await client.create_prediction(_prediction_request())

    assert len(seen_headers) == 2
    for headers in seen_headers:
        assert headers.get(_FLOW_HEADER_LOWER) == "header-123"


@pytest.mark.asyncio
@pytest.mark.parametrize("auth_val", [None, "", "   "])
async def test_control_flow_client_omits_internal_auth_when_unset(
    auth_val: str | None,
) -> None:
    seen_headers: list[httpx.Headers] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(request.headers)
        if request.url.path.endswith("/model-snapshots"):
            return httpx.Response(200, json=_snapshot_body())
        return _prediction_response(_prediction_body())

    client = ControlFlowClient(
        "http://flow",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        internal_auth=auth_val,
    )
    await client.create_model_snapshot()
    await client.create_prediction(_prediction_request())

    assert len(seen_headers) == 2
    for headers in seen_headers:
        assert _FLOW_HEADER_LOWER not in headers


def test_flow_monitoring_client_sends_or_omits_internal_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.services.clients import flow_monitoring_client as fmc

    monkeypatch.setattr(fmc.settings, "flow_monitoring_internal_auth", None)
    assert _FLOW_HEADER not in FlowMonitoringClient()._get_default_headers()
    assert (
        FlowMonitoringClient(internal_auth="header-123")._get_default_headers()[
            _FLOW_HEADER
        ]
        == "header-123"
    )

    monkeypatch.setattr(
        fmc.settings, "flow_monitoring_internal_auth", SecretStr("header-from-settings")
    )
    assert (
        FlowMonitoringClient()._get_default_headers()[_FLOW_HEADER]
        == "header-from-settings"
    )


@pytest.mark.asyncio
async def test_flow_monitoring_client_sends_and_omits_header_on_http_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.services.clients import base_client
    from src.services.clients import flow_monitoring_client as fmc

    seen_headers: list[httpx.Headers] = []
    real_async_client = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(request.headers)
        return httpx.Response(200, json={"data": {}})

    def _mock_async_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(base_client.httpx, "AsyncClient", _mock_async_client)

    monkeypatch.setattr(fmc.settings, "flow_monitoring_internal_auth", None)
    client_unset = FlowMonitoringClient()
    await client_unset.get_current_flow("G1")
    await client_unset.close()

    client_set = FlowMonitoringClient(internal_auth="header-wire")
    await client_set.get_current_flow("G1")
    await client_set.close()

    assert len(seen_headers) == 2
    assert _FLOW_HEADER_LOWER not in seen_headers[0]
    assert seen_headers[1].get(_FLOW_HEADER_LOWER) == "header-wire"


@pytest.mark.asyncio
async def test_get_control_plan_service_wires_flow_internal_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from src.api.v1.endpoints import control_plans

    fake_request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                optimize_limited_adjustment_plan=lambda *a, **kw: None
            )
        )
    )

    monkeypatch.setattr(control_plans.settings, "flow_monitoring_internal_auth", None)
    gen_unset = control_plans.get_control_plan_service(fake_request)
    svc_unset = await gen_unset.__anext__()
    assert svc_unset._flow._internal_auth is None
    with pytest.raises(StopAsyncIteration):
        await gen_unset.__anext__()

    monkeypatch.setattr(
        control_plans.settings,
        "flow_monitoring_internal_auth",
        SecretStr("header-cp-wire"),
    )
    gen_set = control_plans.get_control_plan_service(fake_request)
    svc_set = await gen_set.__anext__()
    assert svc_set._flow._internal_auth == "header-cp-wire"
    with pytest.raises(StopAsyncIteration):
        await gen_set.__anext__()
