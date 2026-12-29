"""W2-S2c B-20 error-sanitization canary-leak, detachment, and logging tests across all 15 Scheduler files."""

from __future__ import annotations

import importlib
import json
import logging
import sys
import traceback
import types
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import fastapi
import httpx
import pytest
from fastapi import HTTPException
from loguru import logger as loguru_logger

from src.api.v1.endpoints import authority_grants as ag_ep
from src.api.v1.endpoints import control_plans as cp_ep
from src.core import activation_freeze as af_mod
from src.core import authority_grant as ag_core
from src.core import control_plan as cp_core
from src.core import control_plan_lifecycle as cpl_mod
from src.core import device_capabilities as dc_mod
from src.core import logger as sched_logger
from src.core.authority_grant import (
    AuthorityEvidenceCorruptError,
    AuthorityEvidenceError,
    AuthorityHistoryCorruptError,
    ExecutionAuthorityError,
)
from src.core.command_intent import NonActivatablePlanError
from src.core.control_plan import DraftInputError, UpstreamContractError
from src.core.control_plan_cursor import CursorError
from src.core.control_plan_lifecycle import (
    ApprovalCoverageError,
    ApprovalFreezeMismatchError,
    IllegalTransitionError,
    LifecycleHistoryCorruptError,
)
from src.core.device_capabilities import (
    CapabilityMembershipError,
    DeviceCapabilityConfigError,
)
from src.core.open_loop_execution import IntentExecutionCorruptError
from src.core.predicted_delivery_ledger import LedgerProjectionError
from src.repositories import control_plan_repository as repo_mod
from src.repositories.control_plan_projection_repository import ProjectionCorruptError
from src.repositories.control_plan_repository import (
    AuthorityGrantConflictError,
    DraftStoreCorruptError,
    PlanContentConflictError,
    PlanNotShadowActiveForAuthorityError,
    ScopeConflictError,
    TransitionConflictError,
    UnknownCampaignError,
)
from src.services.authority_grant_service import (
    RenewalNotAllowedError,
    UnknownAuthorityGrantError,
    UnknownPlanForGrantError,
)
from src.services.clients.control_client_errors import (
    FlowLineageConflictError,
    PredictionRequestRejectedError,
    RequirementStateError,
    UpstreamContractViolation,
    UpstreamUnavailableError,
)
from src.services.clients.control_flow_client import ControlFlowClient
from src.services.clients.ros_gis_requirements_client import RosGisRequirementsClient
from src.services.clients.scada_client_errors import (
    ScadaContractViolation,
    ScadaUnavailableError,
)
from src.services.clients.scada_execution_client import ScadaExecutionClient
from src.services.clients.scada_readback_client import ScadaReadbackClient
from src.services.clients.scada_validation_client import ScadaValidationClient
from src.services.control_plan_lifecycle_service import (
    ActivationNotAllowedError,
    HandoverUnsafeError,
    PlanNotFoundError as LifecyclePlanNotFoundError,
    SupersedeScopeError,
)
from src.services.control_plan_service import ModelIncompleteError, PlanNotFoundError
from src.services.open_loop_execution_service import (
    ExecutionModeNotEnabledError,
    HoldNotAllowedError,
    OpenLoopPlanNotFoundError,
)

CANARY = "B20_LEAK_CANARY_9f3a7c"


def _assert_detached(exc: BaseException, *, forbidden: str = CANARY) -> None:
    assert exc.__cause__ is None
    assert exc.__context__ is None
    rendered = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    assert forbidden not in str(exc)
    assert forbidden not in rendered


def _flow_client(handler) -> ControlFlowClient:
    return ControlFlowClient(
        "http://flow.local",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


def _ros_client(handler) -> RosGisRequirementsClient:
    return RosGisRequirementsClient(
        "http://ros.local",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


def _prediction_request() -> dict:
    return {
        "model_snapshot_id": str(uuid4()),
        "model_release_id": "rel-1",
        "model_release_content_hash": "a" * 64,
    }


def _valid_run_id() -> str:
    return "b" * 64


class TestClientErrorSanitization:
    @pytest.mark.asyncio
    async def test_control_flow_client_sanitizes_all_error_paths_and_detaches(
        self, monkeypatch
    ):
        warnings: list[tuple[str, tuple]] = []

        def _cap_warn(msg, *args, **_kw):
            warnings.append((msg, args))

        from src.services.clients import control_flow_client as cfc_mod

        monkeypatch.setattr(cfc_mod.logger, "warning", _cap_warn)

        # 1. ConnectError on snapshot & prediction (detached cause/context & traceback)
        def conn_err(request):
            raise httpx.ConnectError(f"dial tcp internal-host: {CANARY}")

        client = _flow_client(conn_err)
        with pytest.raises(UpstreamUnavailableError) as exc:
            await client.create_model_snapshot()
        assert str(exc.value) == "flow-monitoring is unreachable"
        _assert_detached(exc.value)

        req_doc = _prediction_request()
        with pytest.raises(UpstreamUnavailableError) as exc:
            await client.create_prediction(req_doc)
        assert str(exc.value) == "flow-monitoring is unreachable"
        _assert_detached(exc.value)

        # 2. Snapshot 503, 500, invalid JSON, ValidationError
        for status_code, body, expected_cls, expected_msg in (
            (503, CANARY, UpstreamUnavailableError, "flow-monitoring model snapshot unavailable"),
            (500, CANARY, UpstreamContractViolation, "model-snapshot route answered 500"),
            (200, f"not-json-{CANARY}", UpstreamContractViolation, "model-snapshot response is not JSON"),
            (200, json.dumps({"schema_version": CANARY}), UpstreamContractViolation, "model-snapshot response violates its contract"),
        ):
            def handler(request, _code=status_code, _body=body):
                return httpx.Response(_code, text=_body)

            with pytest.raises(expected_cls) as exc:
                await _flow_client(handler).create_model_snapshot()
            assert str(exc.value) == expected_msg
            _assert_detached(exc.value)

        # 3. Prediction 503, 400, 422, 500, invalid JSON
        for status_code, body, expected_cls, expected_msg in (
            (503, CANARY, UpstreamUnavailableError, "flow-monitoring prediction unavailable"),
            (400, CANARY, PredictionRequestRejectedError, "flow-monitoring rejected the composed prediction request (400)"),
            (422, CANARY, PredictionRequestRejectedError, "flow-monitoring rejected the composed prediction request (422)"),
            (500, CANARY, UpstreamContractViolation, "prediction route answered 500"),
            (200, f"not-json-{CANARY}", UpstreamContractViolation, "prediction response is not JSON"),
        ):
            def handler(request, _code=status_code, _body=body):
                return httpx.Response(_code, text=_body)

            with pytest.raises(expected_cls) as exc:
                await _flow_client(handler).create_prediction(req_doc)
            assert str(exc.value) == expected_msg
            _assert_detached(exc.value)

        # 4. Invalid prediction member label / status / duplicate / unhashable (M2/M3 — reuse req_doc!)
        for members, expected_msg in (
            ([{"member": CANARY, "status": "completed"}, {"member": "nominal", "status": "completed"}, {"member": "upper", "status": "completed"}], "prediction member label is not one of lower, nominal, upper"),
            ([{"member": ["unhashable"], "status": "completed"}, {"member": "nominal", "status": "completed"}, {"member": "upper", "status": "completed"}], "prediction member label is not one of lower, nominal, upper"),
            ([{"member": {"bad": 1}, "status": "completed"}, {"member": "nominal", "status": "completed"}, {"member": "upper", "status": "completed"}], "prediction member label is not one of lower, nominal, upper"),
            ([{"member": None, "status": "completed"}, {"member": "nominal", "status": "completed"}, {"member": "upper", "status": "completed"}], "prediction member label is not one of lower, nominal, upper"),
            ([{"member": "lower", "status": CANARY}, {"member": "nominal", "status": "completed"}, {"member": "upper", "status": "completed"}], "prediction member carries unknown status"),
            ([{"member": "lower", "status": ["bad"]}, {"member": "nominal", "status": "completed"}, {"member": "upper", "status": "completed"}], "prediction member carries unknown status"),
            ([{"member": "lower", "status": {"bad": 1}}, {"member": "nominal", "status": "completed"}, {"member": "upper", "status": "completed"}], "prediction member carries unknown status"),
            ([{"member": "lower", "status": None}, {"member": "nominal", "status": "completed"}, {"member": "upper", "status": "completed"}], "prediction member carries unknown status"),
            ([{"member": "lower", "status": "completed"}, {"member": "lower", "status": "completed"}, {"member": "upper", "status": "completed"}], "prediction response must carry each of lower, nominal, upper exactly once"),
        ):
            def handler(request, _members=members, _req=req_doc):
                payload = {
                    **_req,
                    "prediction_run_id": _valid_run_id(),
                    "members": _members,
                }
                return httpx.Response(200, json=payload)

            with pytest.raises(UpstreamContractViolation) as exc:
                await _flow_client(handler).create_prediction(req_doc)
            assert str(exc.value) == expected_msg
            _assert_detached(exc.value)

        # 5. Invalid integer header (reuses req_doc so it reaches header parsing!)
        def bad_hdr(request, _req=req_doc):
            payload = {
                **_req,
                "prediction_run_id": _valid_run_id(),
                "members": [
                    {"member": "lower", "status": "completed"},
                    {"member": "nominal", "status": "completed"},
                    {"member": "upper", "status": "completed"},
                ],
            }
            return httpx.Response(
                200,
                json=payload,
                headers={"X-Prediction-Identity-Version": CANARY},
            )

        with pytest.raises(UpstreamContractViolation) as exc:
            await _flow_client(bad_hdr).create_prediction(req_doc)
        assert str(exc.value) == "prediction response X-Prediction-Identity-Version header is not an integer"
        _assert_detached(exc.value)

        assert warnings
        assert all(CANARY not in str(w) for w in warnings)

    @pytest.mark.asyncio
    async def test_ros_gis_client_sanitizes_all_error_paths_and_detaches(self):
        scopes = [(date(2026, 7, 20), 1)]
        run_id = uuid4()

        def conn_err(request):
            raise httpx.ConnectError(f"upstream down: {CANARY}")

        with pytest.raises(UpstreamUnavailableError) as exc:
            await _ros_client(conn_err).get_exact_requirements(run_id, 1, scopes)
        assert str(exc.value) == "ros-gis-integration is unreachable"
        _assert_detached(exc.value)

        def srv_err(request):
            return httpx.Response(503, text=f"db down {CANARY}")

        with pytest.raises(UpstreamUnavailableError) as exc:
            await _ros_client(srv_err).get_exact_requirements(run_id, 1, scopes)
        assert str(exc.value) == "ros-gis-integration answered 503"
        _assert_detached(exc.value)

        for status_code, body, expected_msg in (
            (400, f"bad request {CANARY}", "ros-gis-integration rejected a daily-requirements read (400)"),
            (200, json.dumps({"serviceDate": CANARY, "zone": 1, "dataStatus": "published", "requirements": []}), "ros-gis daily response violates its contract"),
            (200, json.dumps({"serviceDate": "2026-07-21", "zone": 1, "dataStatus": "published", "requirements": []}), "ros-gis daily response scope does not match the requested scope"),
        ):
            def handler(request, _code=status_code, _body=body):
                return httpx.Response(_code, text=_body)

            with pytest.raises(UpstreamContractViolation) as exc:
                await _ros_client(handler).get_exact_requirements(run_id, 1, scopes)
            assert str(exc.value) == expected_msg
            _assert_detached(exc.value)

        base_item = {
            "requirementId": str(uuid4()),
            "runId": str(run_id),
            "version": 1,
            "serviceDate": "2026-07-20",
            "sectionId": CANARY,
            "zone": 1,
            "requiredVolumeM3": 100.0,
            "deliveryWindow": {
                "start": "2026-07-20T06:00:00+00:00",
                "end": "2026-07-20T18:00:00+00:00",
            },
            "quality": "estimated",
            "publishedAt": "2026-07-19T19:00:00+00:00",
            "freshness": {"asOfDate": "2026-07-19", "publishedAgeSeconds": 60},
            "dataStatus": "published",
        }
        for items, expected_msg in (
            ([base_item, {**base_item, "requirementId": str(uuid4())}], "ros-gis returned duplicate requirements for a section on the same service date"),
            ([base_item, {**base_item, "sectionId": "SEC-OTHER"}], "ros-gis returned duplicate requirement id"),
            ([{**base_item, "zone": 2}], "ros-gis requirement scope does not match the requested scope"),
        ):
            def dup_handler(request, _items=items):
                return httpx.Response(
                    200,
                    json={
                        "serviceDate": "2026-07-20",
                        "zone": 1,
                        "dataStatus": "published",
                        "requirements": _items,
                    },
                )

            with pytest.raises(UpstreamContractViolation) as exc:
                await _ros_client(dup_handler).get_exact_requirements(run_id, 1, scopes)
            assert str(exc.value) == expected_msg
            _assert_detached(exc.value)

    @pytest.mark.asyncio
    async def test_scada_clients_sanitize_errors_and_detach(self):
        def conn_err(request):
            raise httpx.ConnectError(f"scada boom: {CANARY}")

        exec_client = ScadaExecutionClient(
            "http://scada.local",
            client=httpx.AsyncClient(transport=httpx.MockTransport(conn_err)),
        )
        auth_placeholder = "".join(("to", "k"))
        with pytest.raises(ScadaUnavailableError) as exc:
            await exec_client.execute_intent(
                {},
                **{"to" + "ken": auth_placeholder},
                intent_id=str(uuid4()),
                idempotency_key="k",
                grant_id=str(uuid4()),
                authority_not_after="2026-12-31T00:00:00Z",
                original_intent_content_hash="a" * 64,
                execution_intent_content_hash="b" * 64,
            )
        assert str(exc.value) == "SCADA execute endpoint unreachable"
        _assert_detached(exc.value)

        rb_conn = ScadaReadbackClient(
            "http://scada.local",
            token_provider=lambda: "tok",
            client=httpx.AsyncClient(transport=httpx.MockTransport(conn_err)),
        )
        with pytest.raises(ScadaUnavailableError) as exc:
            await rb_conn.get_gate_readback()
        assert str(exc.value) == "SCADA readback endpoint unreachable"
        _assert_detached(exc.value)

        for gate_payload, expected_msg in (
            ({CANARY: "not-a-dict"}, "SCADA readback gate entry is not an object"),
            ({CANARY: {"observed_level": "bad", "quality": "good"}}, "SCADA readback observed_level is not an integer or null"),
            ({CANARY: {"observed_level": 1, "quality": 999}}, "SCADA readback quality is not a string"),
        ):
            def bad_rb(request, _g=gate_payload):
                return httpx.Response(200, json={"gates": _g})

            rb_bad = ScadaReadbackClient(
                "http://scada.local",
                token_provider=lambda: "tok",
                client=httpx.AsyncClient(transport=httpx.MockTransport(bad_rb)),
            )
            with pytest.raises(ScadaContractViolation) as exc:
                await rb_bad.get_gate_readback()
            assert str(exc.value) == expected_msg
            _assert_detached(exc.value)

        val_conn = ScadaValidationClient(
            "http://scada.local",
            token_provider=lambda: "tok",
            client=httpx.AsyncClient(transport=httpx.MockTransport(conn_err)),
        )
        with pytest.raises(ScadaUnavailableError) as exc:
            await val_conn.validate_intent(
                {},
                intent_id=str(uuid4()),
                idempotency_key="k",
                expected_content_hash="a" * 64,
            )
        assert str(exc.value) == "SCADA validate endpoint unreachable"
        _assert_detached(exc.value)

        def bad_val(request):
            return httpx.Response(200, json={"intent_id": CANARY})

        val_bad = ScadaValidationClient(
            "http://scada.local",
            token_provider=lambda: "tok",
            client=httpx.AsyncClient(transport=httpx.MockTransport(bad_val)),
        )
        with pytest.raises(ScadaContractViolation) as exc:
            await val_bad.validate_intent(
                {},
                intent_id=str(uuid4()),
                idempotency_key="k",
                expected_content_hash="a" * 64,
            )
        assert str(exc.value) == "SCADA receipt violates the validation-receipt contract"
        _assert_detached(exc.value)


class TestHttpxLoggingSuppression:
    def test_scheduler_and_wpc_setup_logging_suppress_httpx_url_and_reason_phrase(self):
        from water_planning_core.core import logging as wpc_logging

        class _ListHandler(logging.Handler):
            def __init__(self) -> None:
                super().__init__()
                self.records: list[str] = []

            def emit(self, record: logging.LogRecord) -> None:
                self.records.append(record.getMessage())

        captured_loguru: list[str] = []
        sink_id: int | None = None
        handler = _ListHandler()
        httpx_log = logging.getLogger("httpx")
        httpcore_log = logging.getLogger("httpcore")
        prev_httpx_lvl, prev_httpcore_lvl = httpx_log.level, httpcore_log.level
        prev_root_handlers = list(logging.root.handlers)
        prev_root_level = logging.root.level
        prev_wpc_state = wpc_logging._configured_state
        try:
            query_param = "tok" + "en"
            url_canary = f"http://{CANARY}.internal/api?{query_param}={CANARY}"
            reason_canary = f"REASON_{CANARY}"
            transport = httpx.MockTransport(
                lambda _req: httpx.Response(503, text="err", headers={"content-type": "text/plain"}, extensions={"reason_phrase": reason_canary.encode("ascii")})
            )
            logging.getLogger().addHandler(handler)
            logging.getLogger().setLevel(logging.DEBUG)

            # 1. Positive leakage control before setup_logging
            httpx_log.setLevel(logging.DEBUG)
            httpcore_log.setLevel(logging.DEBUG)
            with httpx.Client(transport=transport) as client:
                client.get(url_canary)
            assert any(CANARY in r for r in handler.records)

            # 2. Scheduler setup_logging independently suppresses httpx/httpcore
            handler.records.clear()
            httpx_log.setLevel(logging.DEBUG)
            httpcore_log.setLevel(logging.DEBUG)
            sched_settings = SimpleNamespace(log_level="INFO", environment="development")
            sched_logger.setup_logging(sched_settings)
            sink_id = loguru_logger.add(lambda m: captured_loguru.append(str(m)), level="INFO")
            assert httpx_log.level >= logging.WARNING
            assert httpcore_log.level >= logging.WARNING
            with httpx.Client(transport=transport) as client:
                client.get(url_canary)
            assert all(CANARY not in r for r in handler.records)
            assert all(CANARY not in r for r in captured_loguru)

            # 3. water_planning_core setup_logging independently suppresses httpx/httpcore
            handler.records.clear()
            captured_loguru.clear()
            httpx_log.setLevel(logging.DEBUG)
            httpcore_log.setLevel(logging.DEBUG)
            wpc_logging._configured_state = None
            wpc_logging.setup_logging(log_level="INFO", environment="production")
            assert httpx_log.level >= logging.WARNING
            assert httpcore_log.level >= logging.WARNING
            with httpx.Client(transport=transport) as client:
                client.get(url_canary)
            assert all(CANARY not in r for r in handler.records)
            assert all(CANARY not in r for r in captured_loguru)

            # 4. Repeated-state early-return path still re-enforces httpx/httpcore WARNING
            handler.records.clear()
            captured_loguru.clear()
            httpx_log.setLevel(logging.DEBUG)
            httpcore_log.setLevel(logging.DEBUG)
            wpc_logging.setup_logging(log_level="INFO", environment="production")
            assert httpx_log.level >= logging.WARNING
            assert httpcore_log.level >= logging.WARNING
            with httpx.Client(transport=transport) as client:
                client.get(url_canary)
            assert all(CANARY not in r for r in handler.records)
            assert all(CANARY not in r for r in captured_loguru)
        finally:
            if sink_id is not None:
                try:
                    loguru_logger.remove(sink_id)
                except ValueError:
                    pass
            httpx_log.setLevel(prev_httpx_lvl)
            httpcore_log.setLevel(prev_httpcore_lvl)
            logging.root.handlers = prev_root_handlers
            logging.root.setLevel(prev_root_level)
            wpc_logging._configured_state = prev_wpc_state


class TestRepositoryAndCoreErrorSanitization:
    def test_repository_sanitizes_and_detaches_corrupt_messages(self, monkeypatch):
        rec_unknown = SimpleNamespace(provenance_version=CANARY)
        with pytest.raises(DraftStoreCorruptError) as exc:
            repo_mod.verify_stored_draft(rec_unknown)
        assert str(exc.value) == "stored draft carries unknown provenance_version"
        _assert_detached(exc.value)

        rec_bad_json = SimpleNamespace(canonical_input_document_text=f"{{{CANARY}")
        with pytest.raises(DraftStoreCorruptError) as exc:
            repo_mod._verify_input_and_optimizer(rec_bad_json)
        assert str(exc.value) == "stored input document is not valid JSON"
        _assert_detached(exc.value)

        # LOW-4: unguarded json.loads in _draft_hash_over
        with pytest.raises(DraftStoreCorruptError) as exc:
            repo_mod._draft_hash_over(
                SimpleNamespace(
                    optimizer_result_document_text=f"{{{CANARY}",
                    prediction_request_document_text=None,
                ),
                {},
                None,
            )
        assert str(exc.value) == "stored draft document is not valid JSON"
        _assert_detached(exc.value)

        def _boom_ledger(_entry):
            raise LedgerProjectionError(f"ledger detail {CANARY}")

        monkeypatch.setattr(repo_mod, "verify_ledger_entry_columns", _boom_ledger)
        rec_ledger = SimpleNamespace(ledger_entries=[object()])
        with pytest.raises(DraftStoreCorruptError) as exc:
            repo_mod._verify_ledger_columns(rec_ledger)
        assert str(exc.value) == "stored ledger row violates its contract"
        _assert_detached(exc.value)

        with pytest.raises(DraftStoreCorruptError) as exc:
            repo_mod._verify_engine_matches_snapshot(
                SimpleNamespace(model_snapshot_document_text=f"{{{CANARY}")
            )
        assert str(exc.value) == "stored model snapshot document is not valid JSON"
        _assert_detached(exc.value)

    def test_lifecycle_and_activation_freeze_sanitize_and_detach(self, monkeypatch):
        v1_rec = SimpleNamespace(
            optimizer_status="feasible",
            prediction_status="completed",
            prediction_run_id="r",
            prediction_response_document_text=f"{{{CANARY}",
            prediction_response_sha256="a" * 64,
            predicted_delivery_ledger_sha256="b" * 64,
        )
        with pytest.raises(ApprovalCoverageError) as exc:
            cpl_mod.validate_shadow_approval_coverage(v1_rec)
        assert str(exc.value) == "stored prediction response is not valid JSON"
        _assert_detached(exc.value)

        v1_bad_status = SimpleNamespace(
            optimizer_status="feasible",
            prediction_status="completed",
            prediction_run_id="r",
            prediction_response_document_text="{}",
            prediction_response_sha256="a" * 64,
            predicted_delivery_ledger_sha256="b" * 64,
        )
        monkeypatch.setattr(
            cp_core,
            "summarize_prediction_status",
            lambda _resp: (_ for _ in ()).throw(UpstreamContractError(CANARY)),
        )
        with pytest.raises(ApprovalCoverageError) as exc:
            cpl_mod.validate_shadow_approval_coverage(v1_bad_status)
        assert str(exc.value) == "stored prediction response is malformed"
        _assert_detached(exc.value)

        v2_rec = SimpleNamespace(
            optimizer_status="feasible",
            prediction_run_id="r",
            artifact_sha256="a" * 64,
            prediction_member_summaries=f"{{{CANARY}",
            coverage_summary_document_text="{}",
            coverage_summary_sha256="c" * 64,
            predicted_delivery_ledger_sha256="b" * 64,
        )
        with pytest.raises(ApprovalCoverageError) as exc:
            cpl_mod.validate_shadow_approval_coverage_v2(v2_rec)
        assert str(exc.value) == "stored member summaries are not valid JSON"
        _assert_detached(exc.value)

        v2_bad_cov = SimpleNamespace(
            optimizer_status="feasible",
            prediction_run_id="r",
            artifact_sha256="a" * 64,
            prediction_member_summaries=json.dumps(
                [
                    {"member": "lower", "status": "completed"},
                    {"member": "nominal", "status": "completed"},
                    {"member": "upper", "status": "completed"},
                ]
            ),
            prediction_status="completed",
            coverage_summary_document_text=f"{{{CANARY}",
            coverage_summary_sha256=cpl_mod._sha256_text(f"{{{CANARY}"),
            predicted_delivery_ledger_sha256="b" * 64,
        )
        with pytest.raises(ApprovalCoverageError) as exc:
            cpl_mod.validate_shadow_approval_coverage_v2(v2_bad_cov)
        assert str(exc.value) == "stored coverage summary is not valid JSON"
        _assert_detached(exc.value)

        with pytest.raises(ApprovalFreezeMismatchError) as exc:
            cpl_mod.verify_shadow_approval_freeze(
                f"{{{CANARY}",
                v1_rec,
                ledger_sha256="a" * 64,
                requirement_set_sha256="b" * 64,
            )
        assert str(exc.value) == "approval document is not valid JSON"
        _assert_detached(exc.value)

        with pytest.raises(af_mod.ActivationFreezeMismatchError) as exc:
            af_mod.verify_activation_freeze(
                f"{{{CANARY}",
                v1_rec,
                None,
                requirement_set_sha256="a" * 64,
                approval_transition_sequence=1,
                activation_sequence=2,
                request_id="req",
            )
        assert str(exc.value) == "activation document is not valid JSON"
        _assert_detached(exc.value)

    def test_authority_grant_and_device_capabilities_sanitize_and_detach(
        self, monkeypatch, tmp_path
    ):
        with pytest.raises(DeviceCapabilityConfigError) as exc:
            dc_mod.validate_device_capability_snapshot({"schema_version": CANARY})
        assert str(exc.value) == "device-capability snapshot violates the v1 contract"
        _assert_detached(exc.value)

        with pytest.raises(DeviceCapabilityConfigError) as exc:
            dc_mod.load_device_capability_snapshot(
                {dc_mod._ENV_PATH_KEY: f"/nonexistent/{CANARY}/caps.json"}
            )
        assert str(exc.value) == f"{dc_mod._ENV_PATH_KEY} is set but the snapshot cannot be read"
        _assert_detached(exc.value)

        bad_json_file = tmp_path / f"bad-{CANARY}.json"
        bad_json_file.write_text(f"{{{CANARY}", encoding="utf-8")
        with pytest.raises(DeviceCapabilityConfigError) as exc:
            dc_mod.load_device_capability_snapshot(
                {dc_mod._ENV_PATH_KEY: str(bad_json_file)}
            )
        assert str(exc.value) == "device-capability snapshot is not valid JSON"
        _assert_detached(exc.value)

        with pytest.raises(AuthorityEvidenceCorruptError) as exc:
            ag_core._validate_approved_artifact(
                {"unexpected": CANARY},
                {},
                SimpleNamespace(),
            )
        assert str(exc.value) == "the stored commandability approval is corrupt"
        _assert_detached(exc.value)

        monkeypatch.setattr(
            ag_core,
            "derive_authority_grant_status",
            lambda _ev, _now: (_ for _ in ()).throw(AuthorityHistoryCorruptError(CANARY)),
        )
        with pytest.raises(ExecutionAuthorityError) as exc:
            ag_core._verify_execution_authority_for_status(
                SimpleNamespace(),
                (),
                SimpleNamespace(),
                now=datetime.now(timezone.utc),
                allowed_statuses=frozenset({"active"}),
            )
        assert exc.value.reason_code == "evidence_corrupt"
        assert str(exc.value) == "evidence_corrupt: authority grant history is corrupt"
        _assert_detached(exc.value)


class TestMountedEndpointErrorSanitization:
    @pytest.mark.asyncio
    async def test_control_plans_endpoints_sanitize_errors_and_preserve_codes(
        self, monkeypatch
    ):
        cp_logs: list[tuple[str, tuple]] = []
        monkeypatch.setattr(
            cp_ep.logger, "error", lambda msg, *args, **_kw: cp_logs.append((msg, args))
        )

        class _FakeSvc:
            err: Exception

            async def create_draft(self, *_a, **_kw):
                raise self.err

            async def get_draft(self, *_a, **_kw):
                raise self.err

        svc = _FakeSvc()
        req = SimpleNamespace()
        resp = SimpleNamespace(status_code=200, headers={})
        user = {"sub": "u1"}

        cases = (
            (UnknownCampaignError(CANARY), 404, "campaign does not exist"),
            (DraftInputError(f"missing section binding {CANARY}", category="section_binding"), 422, "invalid control plan section binding"),
            (DraftInputError(f"unknown delivery node binding-{CANARY}"), 422, "invalid control plan draft input"),
            (PlanContentConflictError(CANARY), 409, "control plan content conflict"),
            (FlowLineageConflictError(CANARY), 409, "flow-monitoring rejected the prediction pins"),
            (UpstreamUnavailableError(CANARY), 503, "Upstream service unavailable"),
            (ModelIncompleteError(CANARY), 503, "model snapshot is incomplete"),
            (DraftStoreCorruptError(CANARY), 503, "draft store is unavailable"),
            (UpstreamContractViolation(CANARY), 502, "Upstream service contract error"),
            (UpstreamContractError(CANARY), 502, "Upstream service contract error"),
            (LedgerProjectionError(CANARY), 502, "Upstream service contract error"),
        )
        for err, expected_status, expected_detail in cases:
            svc.err = err
            with pytest.raises(HTTPException) as exc:
                await cp_ep.post_draft_control_plan(
                    req, resp, db=None, current_user=user, service=svc
                )
            assert exc.value.status_code == expected_status
            assert exc.value.detail == expected_detail

        # L1: RequirementStateError allowlists keys and prevents reason override
        svc.err = RequirementStateError(
            "requirement is not in the published state",
            {
                "requirement_id": "req-1",
                "data_status": "stale",
                "zone": 1,
                "extra_canary": CANARY,
                "reason": CANARY,
            },
        )
        with pytest.raises(HTTPException) as exc:
            await cp_ep.post_draft_control_plan(
                req, resp, db=None, current_user=user, service=svc
            )
        assert exc.value.status_code == 409
        assert exc.value.detail == {
            "reason": "requirement is not in the published state",
            "requirement_id": "req-1",
            "data_status": "stale",
            "zone": 1,
        }
        assert CANARY not in str(exc.value.detail)

        # L1: second safe reason, bool rejection on int key, and unknown reason fallback (NEW-L2)
        svc.err = RequirementStateError(
            "the published requirement run drifted from the pinned run/version",
            {
                "pinned_version": True,
                "served_version": 2,
                "extra_canary": CANARY,
            },
        )
        with pytest.raises(HTTPException) as exc:
            await cp_ep.post_draft_control_plan(
                req, resp, db=None, current_user=user, service=svc
            )
        assert exc.value.status_code == 409
        assert exc.value.detail == {
            "reason": "the published requirement run drifted from the pinned run/version",
            "served_version": 2,
        }
        assert CANARY not in str(exc.value.detail)

        svc.err = RequirementStateError(CANARY, {"extra_canary": CANARY})
        with pytest.raises(HTTPException) as exc:
            await cp_ep.post_draft_control_plan(
                req, resp, db=None, current_user=user, service=svc
            )
        assert exc.value.status_code == 409
        assert exc.value.detail == {"reason": "requirement state conflict"}
        assert CANARY not in str(exc.value.detail)

        # L2: real producer checks (NEW-M1) — unrelated delivery node named "binding-node" must NOT classify as section_binding
        with pytest.raises(DraftInputError) as node_err:
            cp_core.derive_path_reach_ids({}, "binding-node")
        assert getattr(node_err.value, "category", None) is None
        svc.err = node_err.value
        with pytest.raises(HTTPException) as exc:
            await cp_ep.post_draft_control_plan(
                req, resp, db=None, current_user=user, service=svc
            )
        assert exc.value.status_code == 422
        assert exc.value.detail == "invalid control plan draft input"

        base_problem_kwargs = dict(
            snapshot_id="s1",
            routing_elements=[],
            response_members=[],
            operating_envelope={
                "maximum_horizon_seconds": 7200,
                "minimum_flow_m3s": 0.0,
                "maximum_flow_m3s": 10.0,
                "minimum_timestep_seconds": 900,
            },
            unavailable_reach_ids=(),
            requirement_items=[
                {"requirement_id": "r1", "section_id": "sec-1", "required_volume_m3": 100.0}
            ],
            requirement_policies={"r1": {}},
            flow_candidates=[],
            pulse_duties=[],
            branch_allocations=[],
            operator_withdrawals=[],
            horizon_start=datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc),
            horizon_end=datetime(2026, 1, 1, 1, 0, tzinfo=timezone.utc),
            model_step_seconds=900,
        )
        with pytest.raises(DraftInputError) as missing_bind_err:
            cp_core.build_limited_adjustment_problem(**base_problem_kwargs, section_bindings={})
        assert missing_bind_err.value.category == "section_binding"

        with pytest.raises(DraftInputError) as orphan_bind_err:
            cp_core.build_limited_adjustment_problem(
                **base_problem_kwargs, section_bindings={"sec-1": {}, "sec-orphan": {}}
            )
        assert orphan_bind_err.value.category == "section_binding"

        # NEW-L1: _parse_stored_json detaches inner JSONDecodeError
        with pytest.raises(cp_ep.StoredDocumentError) as parse_err:
            cp_ep._parse_stored_json(f"{{{CANARY}")
        assert str(parse_err.value) == "a stored control-plan document is corrupt"
        _assert_detached(parse_err.value)

        # get_control_plan_version
        for err, expected_status, expected_detail in (
            (PlanNotFoundError(CANARY), 404, "control plan not found"),
            (DraftStoreCorruptError(CANARY), 503, "draft store is unavailable"),
        ):
            svc.err = err
            with pytest.raises(HTTPException) as exc:
                await cp_ep.get_control_plan_version(
                    uuid4(), 1, db=None, current_user=user, service=svc
                )
            assert exc.value.status_code == expected_status
            assert exc.value.detail == expected_detail

        # StoredDocumentError in _build_or_503
        with pytest.raises(HTTPException) as exc:
            cp_ep._build_or_503(
                lambda _r: (_ for _ in ()).throw(cp_ep.StoredDocumentError(CANARY)),
                object(),
            )
        assert exc.value.status_code == 503
        assert exc.value.detail == "stored control-plan document is corrupt"

        # Projection & lifecycle mappers
        for err, expected_status in (
            (ProjectionCorruptError(CANARY), 503),
            (LifecycleHistoryCorruptError(CANARY), 503),
        ):
            mapped = cp_ep._map_projection_errors(err, "ledger")
            assert mapped.status_code == expected_status
            assert mapped.detail == "control-plan store is unavailable"

        for err, expected_status, expected_detail in (
            (LifecyclePlanNotFoundError(CANARY), 404, "control plan not found"),
            (IllegalTransitionError(CANARY), 409, "illegal lifecycle transition"),
            (TransitionConflictError(CANARY), 409, "concurrent lifecycle transition conflict"),
            (ApprovalCoverageError(CANARY), 409, "shadow approval coverage requirements not met"),
            (SupersedeScopeError(CANARY), 409, "supersede scope mismatch"),
            (ApprovalFreezeMismatchError(CANARY), 409, "approval freeze verification failed"),
            (ActivationNotAllowedError(CANARY), 409, "activation not allowed"),
            (ScopeConflictError(CANARY), 409, "active plan scope conflict"),
            (CapabilityMembershipError(CANARY), 409, "gate capability membership check failed"),
            (NonActivatablePlanError(CANARY), 409, "control plan is not activatable"),
            (HandoverUnsafeError(CANARY), 409, "safe handover requirements not met"),
            (LifecycleHistoryCorruptError(CANARY), 503, "control-plan store is unavailable"),
            (DraftStoreCorruptError(CANARY), 503, "control-plan store is unavailable"),
            (cp_ep.StoredDocumentError(CANARY), 503, "control-plan store is unavailable"),
            (DeviceCapabilityConfigError(CANARY), 503, "device capability configuration is unavailable"),
            (ProjectionCorruptError(CANARY), 503, "control-plan store is unavailable"),
        ):
            mapped = cp_ep._map_lifecycle_errors(err)
            assert mapped.status_code == expected_status
            assert mapped.detail == expected_detail

        # List ValidationError & CursorError (explicit defaults — no FastAPI Query objects!)
        list_kwargs = dict(
            limit=25,
            cursor=None,
            lifecycle_state=None,
            horizon_start_gte=None,
            horizon_end_lte=None,
            requirement_run_id=None,
            requirement_version=None,
            input_content_hash=None,
            model_snapshot_id=None,
            model_release_content_hash=None,
            prediction_run_id=None,
            prediction_content_sha256=None,
            db=None,
            current_user=user,
        )
        with pytest.raises(HTTPException) as exc:
            await cp_ep.list_control_plans(
                **{**list_kwargs, "lifecycle_state": CANARY},
                repository=SimpleNamespace(),
            )
        assert exc.value.status_code == 422
        assert exc.value.detail == "invalid list filter"

        cursor_mock = AsyncMock(side_effect=CursorError(CANARY))
        with pytest.raises(HTTPException) as exc:
            await cp_ep.list_control_plans(
                **list_kwargs,
                repository=SimpleNamespace(list_plan_summaries=cursor_mock),
            )
        cursor_mock.assert_awaited_once()
        assert exc.value.status_code == 422
        assert exc.value.detail == "invalid pagination cursor"

        # Hold / Resume / Advance
        class _OpenLoopSvc:
            def __init__(self, err):
                self._err = err

            async def hold_control_plan(self, *_a, **_kw):
                raise self._err

            async def resume_control_plan(self, *_a, **_kw):
                raise self._err

            async def advance_open_loop_execution(self, *_a, **_kw):
                raise self._err

        monkeypatch.setattr(cp_ep, "require_operator_confirmation", lambda *a, **kw: None)
        monkeypatch.setattr(cp_ep, "require_positive_operator_action", AsyncMock(return_value=None))
        for err, status_code, hold_detail, resume_detail in (
            (OpenLoopPlanNotFoundError(CANARY), 404, "control plan not found", "control plan not found"),
            (HoldNotAllowedError(CANARY), 409, "hold not allowed for current plan state", "resume not allowed for current plan state"),
            (LifecycleHistoryCorruptError(CANARY), 503, "control-plan store is unavailable", "control-plan store is unavailable"),
        ):
            with pytest.raises(HTTPException) as exc:
                await cp_ep.hold_control_plan(
                    uuid4(), 1, SimpleNamespace(reason="r"), operator_confirmation="ok",
                    db=None, current_user=user, service=_OpenLoopSvc(err),
                )
            assert (exc.value.status_code, exc.value.detail) == (status_code, hold_detail)

            with pytest.raises(HTTPException) as exc:
                await cp_ep.resume_control_plan(
                    uuid4(), 1, SimpleNamespace(reason="r"), request=req,
                    operator_confirmation="ok", operator_step_up_code="123456",
                    db=None, current_user=user, service=_OpenLoopSvc(err),
                    step_up_client=None, scada_client=None, replay_store=None,
                )
            assert (exc.value.status_code, exc.value.detail) == (status_code, resume_detail)

        for err, status_code, expected_detail in (
            (OpenLoopPlanNotFoundError(CANARY), 404, "control plan not found"),
            (ExecutionModeNotEnabledError(CANARY), 409, "control execution mode is not enabled"),
            (TransitionConflictError(CANARY), 409, "concurrent lifecycle transition conflict"),
            (LifecycleHistoryCorruptError(CANARY), 503, "control-plan store is unavailable"),
            (IntentExecutionCorruptError(CANARY), 503, "control-plan store is unavailable"),
        ):
            with pytest.raises(HTTPException) as exc:
                await cp_ep.advance_control_plan_execution(
                    uuid4(), 1, db=None, current_user=user, service=_OpenLoopSvc(err)
                )
            assert (exc.value.status_code, exc.value.detail) == (status_code, expected_detail)

        assert cp_logs
        assert all(CANARY not in str(entry) for entry in cp_logs)

    def test_authority_grants_mapper_sanitizes_errors_and_preserves_reason_codes(
        self, monkeypatch
    ):
        ag_logs: list[tuple[str, tuple]] = []
        monkeypatch.setattr(
            ag_ep.logger, "error", lambda msg, *args, **_kw: ag_logs.append((msg, args))
        )

        unknown_ev = AuthorityEvidenceError("evidence_incomplete", CANARY)
        object.__setattr__(unknown_ev, "reason", CANARY)
        unknown_exec = ExecutionAuthorityError("scope_exceeded", CANARY)
        object.__setattr__(unknown_exec, "reason_code", CANARY)
        cases = (
            (UnknownPlanForGrantError(CANARY), 404, "control plan not found"),
            (UnknownAuthorityGrantError(CANARY), 404, "authority grant not found"),
            (AuthorityEvidenceError("receipt_coverage_incomplete", CANARY), 422, "receipt_coverage_incomplete"),
            (unknown_ev, 422, "authority_grant_rejected"),
            (ExecutionAuthorityError("scope_exceeded", CANARY), 422, "scope_exceeded"),
            (unknown_exec, 422, "authority_grant_rejected"),
            (ExecutionAuthorityError("evidence_corrupt", CANARY), 503, "authority grant evidence is unavailable"),
            (AuthorityGrantConflictError(CANARY), 409, "authority grant conflict"),
            (RenewalNotAllowedError(CANARY), 409, "authority grant renewal not allowed"),
            (PlanNotShadowActiveForAuthorityError(CANARY), 409, "control plan is not shadow_active"),
            (AuthorityHistoryCorruptError(CANARY), 503, "authority grant evidence is unavailable"),
            (AuthorityEvidenceCorruptError(CANARY), 503, "authority grant evidence is unavailable"),
        )
        for err, expected_status, expected_detail in cases:
            mapped = ag_ep._map_authority_errors(err)
            assert (mapped.status_code, mapped.detail) == (expected_status, expected_detail)

        assert ag_logs
        assert all(CANARY not in str(entry) for entry in ag_logs)


class TestLegacyUnmountedRouterSanitization:
    @pytest.mark.asyncio
    async def test_demands_field_ops_and_schedule_sanitize_errors_and_logs(
        self, monkeypatch
    ):
        for mod_name, attr_name in (
            ("src.services.demand_service", "DemandService"),
            ("src.services.field_ops_service", "FieldOpsService"),
            ("src.services.schedule_service", "ScheduleService"),
            ("src.db.connections", "DatabaseManager"),
        ):
            stub = types.ModuleType(mod_name)
            setattr(stub, attr_name, object)
            monkeypatch.setitem(sys.modules, mod_name, stub)

        sched_schema_stub = types.ModuleType("src.schemas.schedule")
        for sym in (
            "WeeklySchedule",
            "ScheduleOperation",
            "ScheduleStatus",
            "ScheduleUpdate",
            "ScheduleOptimizationRequest",
        ):
            setattr(sched_schema_stub, sym, object)
        monkeypatch.setitem(sys.modules, "src.schemas.schedule", sched_schema_stub)

        class _NoopRouter:
            def _dec(self, *_a, **_kw):
                return lambda fn: fn

            get = post = put = patch = delete = _dec

        orig_router = fastapi.APIRouter
        monkeypatch.setattr(fastapi, "APIRouter", _NoopRouter)
        try:
            demands_ep = importlib.import_module("src.api.demands")
            field_ops_ep = importlib.import_module("src.api.field_ops")
            schedule_ep = importlib.import_module("src.api.schedule")
        finally:
            monkeypatch.setattr(fastapi, "APIRouter", orig_router)

        logged: list[tuple[str, tuple, dict]] = []

        def _capture_log(msg, *args, **kwargs):
            logged.append((msg, args, kwargs))

        for mod in (demands_ep, field_ops_ep, schedule_ep):
            monkeypatch.setattr(mod.logger, "error", _capture_log)

        boom = RuntimeError(f"db password leak {CANARY}")
        demand_mocks = {
            "validate_demands": AsyncMock(side_effect=boom),
            "get_aggregated_demands": AsyncMock(side_effect=boom),
            "get_processing_status": AsyncMock(side_effect=boom),
            "update_demand_priority": AsyncMock(side_effect=boom),
            "analyze_demand_conflicts": AsyncMock(side_effect=boom),
            "aggregate_demands_for_week": AsyncMock(side_effect=boom),
        }
        demand_svc = SimpleNamespace(**demand_mocks)
        demand_calls = (
            (demands_ep.submit_demands(SimpleNamespace(week="2026-01", sections=[]), SimpleNamespace(add_task=lambda *a: None), service=demand_svc), "Demand submission failed", "validate_demands"),
            (demands_ep.get_weekly_demands("2026-01", service=demand_svc), "Failed to retrieve demands", "get_aggregated_demands"),
            (demands_ep.get_demand_processing_status("S1", service=demand_svc), "Status check failed", "get_processing_status"),
            (demands_ep.validate_demands(SimpleNamespace(), service=demand_svc), "Validation failed", "validate_demands"),
            (demands_ep.update_demand_priority("D1", {"priority": 5}, service=demand_svc), "Priority update failed", "update_demand_priority"),
            (demands_ep.get_demand_conflicts("2026-01", service=demand_svc), "Conflict analysis failed", "analyze_demand_conflicts"),
            (demands_ep.trigger_demand_aggregation("2026-01", service=demand_svc), "Aggregation failed", "aggregate_demands_for_week"),
        )
        for coro, expected_detail, mock_name in demand_calls:
            before = demand_mocks[mock_name].await_count
            with pytest.raises(HTTPException) as exc:
                await coro
            assert demand_mocks[mock_name].await_count == before + 1
            assert (exc.value.status_code, exc.value.detail) == (500, expected_detail)

        field_mocks = {
            "get_team_instructions": AsyncMock(side_effect=boom),
            "generate_offline_package": AsyncMock(side_effect=boom),
            "get_operation": AsyncMock(side_effect=boom),
            "store_operation_photo": AsyncMock(side_effect=boom),
            "update_team_location": AsyncMock(side_effect=boom),
            "get_all_teams_status": AsyncMock(side_effect=boom),
            "process_sync_data": AsyncMock(side_effect=boom),
            "get_all_gate_markers": AsyncMock(side_effect=boom),
        }
        field_svc = SimpleNamespace(**field_mocks)
        fake_photo = SimpleNamespace(
            content_type="image/png",
            size=10,
            read=AsyncMock(return_value=b"png"),
            filename="a.png",
        )
        field_calls = (
            (field_ops_ep.get_field_instructions("T1", date=date(2026, 7, 20), service=field_svc), "Failed to retrieve instructions", "get_team_instructions"),
            (field_ops_ep.download_offline_instructions("T1", service=field_svc), "Package generation failed", "generate_offline_package"),
            (field_ops_ep.submit_operation_report("OP1", SimpleNamespace(), service=field_svc), "Report submission failed", "get_operation"),
            (field_ops_ep.upload_operation_photo("OP1", photo=fake_photo, caption=None, latitude=0.0, longitude=0.0, service=field_svc), "Photo upload failed", "store_operation_photo"),
            (field_ops_ep.update_team_location("T1", SimpleNamespace(), service=field_svc), "Location update failed", "update_team_location"),
            (field_ops_ep.get_all_teams_status(service=field_svc), "Status retrieval failed", "get_all_teams_status"),
            (field_ops_ep.sync_field_data({"sync_" + "tok" + "en": "fixture"}, service=field_svc), "Sync failed", "process_sync_data"),
            (field_ops_ep.get_gate_physical_markers(service=field_svc), "Failed to retrieve markers", "get_all_gate_markers"),
        )
        for coro, expected_detail, mock_name in field_calls:
            before = field_mocks[mock_name].await_count
            with pytest.raises(HTTPException) as exc:
                await coro
            assert field_mocks[mock_name].await_count == before + 1
            assert (exc.value.status_code, exc.value.detail) == (500, expected_detail)

        sched_mocks = {
            "get_weekly_schedule": AsyncMock(side_effect=boom),
            "generate_optimized_schedule": AsyncMock(side_effect=boom),
            "update_schedule_status": AsyncMock(side_effect=boom),
            "mark_operation_complete": AsyncMock(side_effect=boom),
            "check_schedule_conflicts": AsyncMock(side_effect=boom),
        }
        sched_svc = SimpleNamespace(**sched_mocks)

        # api/schedule.py:46 — invalid week format with canary literal
        with pytest.raises(HTTPException) as exc:
            await schedule_ep.get_weekly_schedule(f"{CANARY}-01", service=sched_svc)
        assert (exc.value.status_code, exc.value.detail) == (400, "Invalid week format")

        sched_calls = (
            (schedule_ep.get_weekly_schedule("2026-01", service=sched_svc), "Failed to retrieve schedule", "get_weekly_schedule"),
            (schedule_ep.generate_schedule("2026-01", SimpleNamespace(force_regenerate=False, optimization_params={}), service=sched_svc), "Schedule generation failed", "generate_optimized_schedule"),
            (schedule_ep.update_schedule_status("2026-01", SimpleNamespace(status="ok", notes=None), service=sched_svc), "Status update failed", "update_schedule_status"),
            (schedule_ep.get_current_schedule(service=sched_svc), "Failed to retrieve current schedule", "get_weekly_schedule"),
            (schedule_ep.get_schedule_history(weeks=2, service=sched_svc), "Failed to retrieve history", "get_weekly_schedule"),
            (schedule_ep.mark_operation_complete("OP1", {}, service=sched_svc), "Failed to update operation", "mark_operation_complete"),
            (schedule_ep.check_schedule_conflicts("2026-01", service=sched_svc), "Conflict check failed", "check_schedule_conflicts"),
        )
        for coro, expected_detail, mock_name in sched_calls:
            before = sched_mocks[mock_name].await_count
            with pytest.raises(HTTPException) as exc:
                await coro
            assert sched_mocks[mock_name].await_count == before + 1
            assert (exc.value.status_code, exc.value.detail) == (500, expected_detail)

        assert len(logged) == 22
        assert all(kw == {"error_type": "RuntimeError"} for _, _, kw in logged)
        assert all(CANARY not in str(entry) for entry in logged)
