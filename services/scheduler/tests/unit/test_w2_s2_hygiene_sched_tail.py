"""W2-S2-hygiene tests: Scheduler tail error sanitization and exception detachment."""

from __future__ import annotations

import asyncio
import traceback
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from loguru import logger as loguru_logger

from src.api.v1 import operator_controls as oc_mod
from src.api.v1.endpoints import schedule as sched_ep
from src.core.device_capabilities import DeviceCapabilityConfigError
from src.core.operator_confirmation import OperatorConfirmationError
from src.services.clients.auth_step_up_client import (
    StepUpContractError,
    StepUpRejectedError,
    StepUpUnavailableError,
)
from src.services.clients.scada_operator_client import (
    ScadaOperatorClient,
    ScadaOperatorContractError,
    ScadaOperatorUnavailableError,
)

CANARY = "HYGIENE_LEAK_CANARY_4c8e2b"


def _assert_detached(exc: BaseException, *, forbidden: str = CANARY) -> None:
    assert exc.__cause__ is None
    assert exc.__context__ is None
    rendered = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    assert forbidden not in str(exc)
    assert forbidden not in rendered


def _scada_operator_client(handler) -> ScadaOperatorClient:
    return ScadaOperatorClient(
        "http://scada.local",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


def _dummy_request(headers: dict[str, str] | None = None, *, app_state=None):
    return SimpleNamespace(
        headers=headers or {},
        app=SimpleNamespace(state=app_state or SimpleNamespace()),
    )


class TestApproveScheduleSanitization:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("exc_factory", "expected_status", "expected_detail", "expected_log_type"),
        [
            (
                lambda: ValueError(f"bad state {CANARY}"),
                400,
                "Invalid schedule approval request",
                "ValueError",
            ),
            (
                lambda: RuntimeError(f"db boom {CANARY}"),
                500,
                "Failed to approve schedule",
                "RuntimeError",
            ),
        ],
    )
    async def test_approve_schedule_sanitizes_and_detaches_errors(
        self,
        monkeypatch: pytest.MonkeyPatch,
        exc_factory,
        expected_status: int,
        expected_detail: str,
        expected_log_type: str,
    ) -> None:
        closed: list[str] = []

        def _make_client_cls(name: str):
            class _FakeClient:
                def __init__(self, *args, **kwargs):
                    pass

                async def close(self) -> None:
                    closed.append(name)

            return _FakeClient

        class _FakeOptimizer:
            def __init__(self, *args, **kwargs):
                pass

            async def approve_schedule(self, schedule_id, approver: str):
                raise exc_factory()

        monkeypatch.setattr(sched_ep, "ROSClient", _make_client_cls("ros"))
        monkeypatch.setattr(sched_ep, "GISClient", _make_client_cls("gis"))
        monkeypatch.setattr(sched_ep, "FlowMonitoringClient", _make_client_cls("flow"))
        monkeypatch.setattr(sched_ep, "WeatherClient", _make_client_cls("weather"))
        monkeypatch.setattr(sched_ep, "ScheduleOptimizer", _FakeOptimizer)
        monkeypatch.setattr(sched_ep, "resolve_active_settings", lambda req: SimpleNamespace())
        monkeypatch.setattr(sched_ep, "resolve_runtime", lambda req: None)

        records: list[str] = []
        sink_id = loguru_logger.add(lambda msg: records.append(str(msg)), level="DEBUG")
        try:
            with pytest.raises(HTTPException) as exc_info:
                await sched_ep.approve_schedule(
                    schedule_id=uuid4(),
                    db=AsyncMock(),
                    redis=AsyncMock(),
                    current_user={"username": "sup-1"},
                    http_request=_dummy_request(),
                )
        finally:
            loguru_logger.remove(sink_id)

        assert exc_info.value.status_code == expected_status
        assert exc_info.value.detail == expected_detail
        _assert_detached(exc_info.value)
        assert closed == ["ros", "gis", "flow", "weather"]
        joined = "\n".join(records)
        assert expected_log_type in joined
        assert CANARY not in joined


class TestScadaOperatorClientDetachment:
    @pytest.mark.asyncio
    async def test_is_healthy_non_json_is_detached(self) -> None:
        client = _scada_operator_client(
            lambda request: httpx.Response(200, text=f"not-json {CANARY}")
        )
        with pytest.raises(ScadaOperatorContractError) as exc_info:
            await client.is_healthy()
        assert str(exc_info.value) == "SCADA health response is not JSON"
        _assert_detached(exc_info.value)

    @pytest.mark.asyncio
    async def test_get_device_capabilities_non_json_is_detached(self) -> None:
        client = _scada_operator_client(
            lambda request: httpx.Response(200, text=f"not-json {CANARY}")
        )
        with pytest.raises(ScadaOperatorContractError) as exc_info:
            await client.get_device_capabilities("operator-token")
        assert str(exc_info.value) == "SCADA capability response is not JSON"
        _assert_detached(exc_info.value)

    @pytest.mark.asyncio
    async def test_get_device_capabilities_config_error_sanitized_and_detached(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from src.services.clients import scada_operator_client as soc_mod

        def _boom(body):
            raise DeviceCapabilityConfigError(f"bad snapshot {CANARY}")

        monkeypatch.setattr(soc_mod, "validate_device_capability_snapshot", _boom)
        client = _scada_operator_client(
            lambda request: httpx.Response(200, json={"schema_version": 1})
        )
        with pytest.raises(ScadaOperatorContractError) as exc_info:
            await client.get_device_capabilities("operator-token")
        assert str(exc_info.value) == "SCADA capability snapshot is invalid"
        _assert_detached(exc_info.value)

    @pytest.mark.asyncio
    async def test_get_request_error_is_detached(self) -> None:
        def _fail(request):
            raise httpx.ConnectError(f"upstream {CANARY}", request=request)

        client = _scada_operator_client(_fail)
        with pytest.raises(ScadaOperatorUnavailableError) as exc_info:
            await client.is_healthy()
        assert str(exc_info.value) == "SCADA operator read is unavailable"
        _assert_detached(exc_info.value)


class TestOperatorControlsDetachment:
    @pytest.mark.parametrize(
        ("presented", "action", "identity", "version", "expected_detail"),
        [
            (
                "wrong",
                "activate",
                "plan-1",
                1,
                "operator confirmation does not match the action",
            ),
            (
                "ACTIVATE plan-1",
                "activate",
                "plan-1",
                None,
                "a plan action requires plan id and version",
            ),
            (
                "REVOKE grant-1 v1",
                "revoke",
                "grant-1",
                1,
                "a grant action requires only a grant id",
            ),
            (
                "anything",
                f"op_{CANARY}",
                "plan-1",
                1,
                "operator confirmation does not match the action",
            ),
        ],
    )
    def test_require_operator_confirmation_allowlist_and_detached(
        self,
        presented: str,
        action: str,
        identity: str,
        version: int | None,
        expected_detail: str,
    ) -> None:
        with pytest.raises(HTTPException) as exc_info:
            oc_mod.require_operator_confirmation(presented, action, identity, version)
        assert exc_info.value.status_code == 400
        assert exc_info.value.detail == expected_detail
        _assert_detached(exc_info.value)

    def test_require_operator_confirmation_masks_unexpected_message(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _leak(*args, **kwargs):
            raise OperatorConfirmationError(f"leak {CANARY}")

        monkeypatch.setattr(oc_mod, "require_exact_confirmation", _leak)
        with pytest.raises(HTTPException) as exc_info:
            oc_mod.require_operator_confirmation("x", "activate", "plan-1", 1)
        assert exc_info.value.status_code == 400
        assert exc_info.value.detail == "operator confirmation does not match the action"
        _assert_detached(exc_info.value)

    @pytest.mark.asyncio
    async def test_get_auth_step_up_client_invalid_url_detached(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            oc_mod,
            "resolve_active_settings",
            lambda conn: SimpleNamespace(auth_service_url=f"http://auth.local/{CANARY}"),
        )
        monkeypatch.setattr(oc_mod, "resolve_runtime", lambda conn: None)
        with pytest.raises(HTTPException) as exc_info:
            await anext(oc_mod.get_auth_step_up_client(_dummy_request()))
        assert exc_info.value.status_code == 503
        assert exc_info.value.detail == "Auth step-up configuration is invalid"
        _assert_detached(exc_info.value)

    @pytest.mark.asyncio
    async def test_get_scada_operator_client_invalid_url_detached(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            oc_mod,
            "resolve_active_settings",
            lambda conn: SimpleNamespace(
                scheduler_scada_base_url=f"http://scada.local/{CANARY}"
            ),
        )
        monkeypatch.setattr(oc_mod, "resolve_runtime", lambda conn: None)
        with pytest.raises(HTTPException) as exc_info:
            await anext(oc_mod.get_scada_operator_client(_dummy_request()))
        assert exc_info.value.status_code == 503
        assert exc_info.value.detail == "live SCADA configuration is invalid"
        _assert_detached(exc_info.value)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("err", "expected_status", "expected_detail"),
        [
            (StepUpRejectedError(CANARY), 403, "operator step-up was rejected"),
            (StepUpUnavailableError(CANARY), 503, "operator step-up is unavailable"),
            (StepUpContractError(CANARY), 503, "operator step-up is unavailable"),
        ],
    )
    async def test_require_operator_step_up_detached(
        self, err: Exception, expected_status: int, expected_detail: str
    ) -> None:
        fake_client = SimpleNamespace(verify_step_up=AsyncMock(side_effect=err))
        req = _dummy_request(headers={"Authorization": "Bearer operator-tok"})
        with pytest.raises(HTTPException) as exc_info:
            await oc_mod.require_operator_step_up(req, "123456", fake_client)
        assert exc_info.value.status_code == expected_status
        assert exc_info.value.detail == expected_detail
        _assert_detached(exc_info.value)

    @pytest.mark.asyncio
    async def test_consume_operator_step_up_replay_error_detached(self) -> None:
        replay = SimpleNamespace(
            set_if_absent=AsyncMock(side_effect=RuntimeError(f"redis {CANARY}"))
        )
        with pytest.raises(HTTPException) as exc_info:
            await oc_mod.consume_operator_step_up(
                replay,
                "actor-1",
                "123456",
                jwt_secret_key="unit-test-secret",
            )
        assert exc_info.value.status_code == 503
        assert exc_info.value.detail == "operator step-up replay protection is unavailable"
        _assert_detached(exc_info.value)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("failing_call", ["health", "capabilities"])
    @pytest.mark.parametrize(
        "err",
        [
            ScadaOperatorUnavailableError(f"scada {CANARY}"),
            ScadaOperatorContractError(f"scada {CANARY}"),
            TimeoutError(f"scada {CANARY}"),
        ],
    )
    async def test_require_live_scada_capability_unavailable_detached(
        self, failing_call: str, err: Exception
    ) -> None:
        fake_scada = SimpleNamespace(
            is_healthy=(
                AsyncMock(side_effect=err)
                if failing_call == "health"
                else AsyncMock(return_value=True)
            ),
            get_device_capabilities=(
                AsyncMock(side_effect=err)
                if failing_call == "capabilities"
                else AsyncMock(return_value=SimpleNamespace())
            ),
        )
        with pytest.raises(HTTPException) as exc_info:
            await oc_mod.require_live_scada_capability(
                _dummy_request(), "operator-tok", fake_scada
            )
        assert exc_info.value.status_code == 503
        assert exc_info.value.detail == "live SCADA capability evidence is unavailable"
        _assert_detached(exc_info.value)

    @pytest.mark.asyncio
    async def test_require_live_scada_capability_real_timeout_detached(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def _slow():
            await asyncio.sleep(1.0)

        monkeypatch.setattr(oc_mod, "_OPERATOR_UPSTREAM_TIMEOUT_SECONDS", 0.01)
        fake_scada = SimpleNamespace(
            is_healthy=_slow,
            get_device_capabilities=lambda _tok: _slow(),
        )
        with pytest.raises(HTTPException) as exc_info:
            await oc_mod.require_live_scada_capability(
                _dummy_request(), "operator-tok", fake_scada
            )
        assert exc_info.value.status_code == 503
        assert exc_info.value.detail == "live SCADA capability evidence is unavailable"
        _assert_detached(exc_info.value)
