"""Shared fakes and fixture builders for the PR 4.3a control-plan tests.

Non-test filename: never collected. The fakes pin the real client/repository
interfaces — tests/unit/test_control_service_clients.py asserts their method
signatures match the production classes exactly.
"""

import hashlib
import json
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from typing import Optional
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from src.core.canonical_json import canonicalize
from src.core.command_intent import command_intent_content_hash
from src.core.control_plan import canonical_json_text
from src.services.clients.control_flow_client import (
    FlowArtifactReference,
    FlowPredictionResult,
)
from src.core.control_plan_cursor import decode_plan_cursor, encode_plan_cursor
from src.core.control_plan_lifecycle import derive_control_plan_state
from src.core.auth import is_trusted_shadow_approval
from src.repositories.control_plan_projection_repository import (
    build_execution_state,
    build_intent_timeline,
    build_ledger_projection,
    build_lifecycle_history,
    build_prediction_coverage,
    build_readback_observations,
)
from src.repositories.control_plan_repository import (
    AuthorityEvidenceCounts,
    AuthorityGrantConflictError,
    AuthorityRevocationConflictError,
    OutboxRow,
    PlanContentConflictError,
    PlanNotShadowActiveForAuthorityError,
    PostgresControlPlanRepository,
    ScopeConflictError,
    TransitionConflictError,
    TransitionRecord,
    UnknownCampaignError,
    verify_stored_grant,
    verify_stored_grant_event,
)
from src.schemas.control_plan import (
    PROJECTION_SCHEMA_VERSION,
    ControlPlanListFilters,
    ControlPlanListPage,
    ControlPlanSummaryOut,
)
from src.schemas.machine_boundary import CommandIntent

RUN_ID = UUID("8e0b0e6a-6c1e-5f5e-9d5c-2f6a8b1c2d3e")
REQ_ID = "7c8a4c62-4b0e-5efd-9c3a-111111111111"


def authority_model_snapshot(
    *,
    model_release_id: str,
    model_release_content_hash: str,
    engine_descriptor_content_hash: str,
    capability_release_id: str = "field-registry-2026.06",
    capability_hash: str = "c" * 64,
    approved_gate_ids: tuple[str, ...] = ("MC-01",),
    commandable: bool = True,
    response_commandable: Optional[bool] = None,
    action_commandable: Optional[bool] = None,
    actuation_approved: Optional[bool] = None,
) -> dict:
    """A minimal content-addressed v4 approval snapshot for authority tests."""
    response_commandable = (
        commandable if response_commandable is None else response_commandable
    )
    action_commandable = (
        commandable if action_commandable is None else action_commandable
    )
    actuation_approved = (
        commandable if actuation_approved is None else actuation_approved
    )
    model_config_sha256 = {
        "network": "1" * 64,
        "canal_geometry": "2" * 64,
        "gate_calibrations": "3" * 64,
        "geometry_coverage": "4" * 64,
        "routing_topology": "5" * 64,
    }
    operating_envelope = {
        "minimum_flow_m3s": 0.0,
        "maximum_flow_m3s": 8.0,
        "minimum_timestep_seconds": 60.0,
        "maximum_timestep_seconds": 300.0,
        "maximum_horizon_seconds": 604800.0,
    }
    approval_payload = {
        "schema_version": 1,
        "approval_state": "approved",
        "base_model_release": {
            "release_id": model_release_id,
            "content_hash": model_release_content_hash,
        },
        "prediction_engine": {"content_hash": engine_descriptor_content_hash},
        "model_config_sha256": model_config_sha256,
        "operating_envelope": operating_envelope,
        "device_capability": {
            "capability_release_id": capability_release_id,
            "capability_hash": capability_hash,
            "approved_gate_ids": sorted(approved_gate_ids),
        },
        "approval": {
            "approved_by_role": "RID hydraulic model authority",
            "approved_at": "2026-07-21T08:00:00Z",
            "approval_reference": "RID-COMMISSIONING-2026-001",
            "evidence": [
                {
                    "kind": "signed-assessment",
                    "reference": "doc://rid/commissioning/2026-001",
                    "sha256": "6" * 64,
                }
            ],
        },
    }
    approval = {
        **approval_payload,
        "content_hash": hashlib.sha256(
            json.dumps(
                approval_payload,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        ).hexdigest(),
    }
    payload = {
        "schema_version": 4 if commandable else 3,
        # Flow's snapshot hash serializer preserves 2.0 as JSON 2.0, unlike JCS.
        # This pin keeps authority tests honest about the producer algorithm.
        "test_numeric_pin": 2.0,
        "commandable": commandable,
        "scada_graph": {"config_sha256": model_config_sha256["network"]},
        "routing_topology": {"config_sha256": model_config_sha256["routing_topology"]},
        "prediction_engine": {"content_hash": engine_descriptor_content_hash},
        "response_model": {
            "release_id": model_release_id,
            "content_hash": model_release_content_hash,
            "commandable": response_commandable,
        },
        "action_model": {
            "commandable": action_commandable,
            "actuation_approved": actuation_approved,
            "config_sha256": {
                "canal_geometry": model_config_sha256["canal_geometry"],
                "gate_calibrations": model_config_sha256["gate_calibrations"],
                "geometry_coverage": model_config_sha256["geometry_coverage"],
            },
            "operating_envelope": operating_envelope,
        },
    }
    if commandable:
        payload["commandability_approval"] = approval
    return {
        "snapshot_id": hashlib.sha256(
            json.dumps(
                payload,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
                default=str,
            ).encode("utf-8")
        ).hexdigest(),
        **payload,
    }


def authority_commandability_evidence(snapshot: dict) -> dict:
    approval = snapshot["commandability_approval"]
    attestation = approval["approval"]
    return {
        "schema_version": 2,
        "commandability_approval_content_hash": approval["content_hash"],
        "approval_refs": sorted(
            {
                attestation["approval_reference"],
                *(item["reference"] for item in attestation["evidence"]),
            }
        ),
    }


def authority_outbox_rows(
    *,
    plan_id: UUID,
    plan_version: int,
    model_release_id: str,
    model_release_content_hash: str,
    engine_descriptor_content_hash: str,
    capability_release_id: str,
    capability_hash: str,
    canonical_gate_id: str,
    now: datetime,
):
    """Two deterministic, fully verified outbox rows for authority tests."""
    lineage = {
        "campaign_id": str(uuid5(NAMESPACE_URL, f"test-campaign:{plan_id}")),
        "plan_id": str(plan_id),
        "plan_version": plan_version,
        "input_content_hash": "1" * 64,
        "draft_content_hash": "2" * 64,
        "requirement_run_id": str(uuid5(NAMESPACE_URL, f"test-requirement:{plan_id}")),
        "requirement_version": 1,
        "requirement_set_sha256": "3" * 64,
        "model_snapshot_id": "4" * 64,
        "model_release_id": model_release_id,
        "model_release_content_hash": model_release_content_hash,
        "prediction_run_id": "5" * 64,
        "prediction_identity_version": 2,
        "engine_descriptor_content_hash": engine_descriptor_content_hash,
        "artifact_sha256": "6" * 64,
    }
    rows = []
    for sequence, event_kind, target_position_m, target_level in (
        (1, "open", 0.5, 1),
        (2, "close", 0.0, 0),
    ):
        intent_id = uuid5(NAMESPACE_URL, f"test-intent:{plan_id}:{sequence}")
        correlation_id = uuid5(NAMESPACE_URL, f"test-correlation:{plan_id}")
        request_id = f"req-{plan_id}"
        idempotency_key = f"cmd.{plan_id}.{plan_version}.{sequence}"
        not_before = now + sequence * timedelta(hours=1)
        deadline = now + timedelta(hours=10)
        intent = CommandIntent(
            schema_version=1,
            intent_id=str(intent_id),
            correlation_id=str(correlation_id),
            request_id=request_id,
            idempotency_key=idempotency_key,
            canonical_gate_id=canonical_gate_id,
            event_kind=event_kind,
            event_sequence=sequence,
            gate_event_sequence=sequence,
            device_id="device-1",
            adapter_gate_id="adapter-1",
            capability_release_id=capability_release_id,
            capability_hash=capability_hash,
            target_position_m=target_position_m,
            target_level=target_level,
            not_before=not_before.isoformat().replace("+00:00", "Z"),
            deadline=deadline.isoformat().replace("+00:00", "Z"),
            mode="shadow",
            lineage=lineage,
        )
        document_text = canonicalize(intent.model_dump())
        rows.append(
            OutboxRow(
                intent_id=intent_id,
                correlation_id=correlation_id,
                request_id=request_id,
                idempotency_key=idempotency_key,
                canonical_gate_id=canonical_gate_id,
                event_kind=event_kind,
                event_sequence=sequence,
                gate_event_sequence=sequence,
                device_id="device-1",
                adapter_gate_id="adapter-1",
                capability_release_id=capability_release_id,
                capability_hash=capability_hash,
                target_position_m=target_position_m,
                target_level=target_level,
                not_before=not_before,
                deadline=deadline,
                mode="shadow",
                intent_document_text=document_text,
                intent_content_hash=command_intent_content_hash(intent),
                activation_transition_sequence=4,
            )
        )
    return tuple(rows)


def requirement_item(volume=6000.0, run_id=None, requirement_id=None, version=3):
    return {
        "requirement_id": requirement_id or REQ_ID,
        "run_id": str(run_id or RUN_ID),
        "version": version,
        "service_date": date(2026, 7, 20),
        "section_id": "SEC-1",
        "zone": 1,
        "required_volume_m3": volume,
        "window_start": datetime(2026, 7, 20, 6, 0, tzinfo=timezone.utc),
        "window_end": datetime(2026, 7, 20, 18, 0, tzinfo=timezone.utc),
        "quality": "estimated",
        "published_at": datetime(2026, 7, 19, 19, 5, tzinfo=timezone.utc),
        "as_of_date": date(2026, 7, 19),
        "data_status": "published",
    }


def snapshot_mirror():
    return {
        "schema_version": 3,
        "snapshot_id": "a" * 64,
        "data_status": "complete",
        # The PR 4.4b-1 schema-v3 snapshot embeds the prediction engine descriptor
        # verbatim; these four fields are the authority the served prediction's
        # engine pins must equal (they match FakeControlFlowClient's defaults).
        "prediction_engine": {
            "schema_version": 1,
            "engine_id": "munbon.flow-monitoring.network-transient",
            "semantic_contract_version": 1,
            "build_digest": "e" * 64,
            "content_hash": "f" * 64,
        },
        "routing_topology": {
            # N1 is a genuine branching node (children N2, N3), matching flow's
            # network-wide allocation contract. Delivery for SEC-1 is at N4 via
            # the N2 branch; N3 is the sibling branch, NW the withdrawal.
            "elements": [
                {
                    "element_id": "R1",
                    "upstream_node_id": "S",
                    "downstream_node_id": "N1",
                    "role": "transport",
                },
                {
                    "element_id": "B1",
                    "upstream_node_id": "N1",
                    "downstream_node_id": "N2",
                    "role": "branch_structure",
                },
                {
                    "element_id": "B2",
                    "upstream_node_id": "N1",
                    "downstream_node_id": "N3",
                    "role": "branch_structure",
                },
                {
                    "element_id": "R2",
                    "upstream_node_id": "N2",
                    "downstream_node_id": "N4",
                    "role": "transport",
                },
                {
                    "element_id": "W1",
                    "upstream_node_id": "N1",
                    "downstream_node_id": "NW",
                    "role": "withdrawal_structure",
                },
            ]
        },
        "action_model": {
            "operating_envelope": {
                "minimum_flow_m3s": 0.0,
                "maximum_flow_m3s": 10.0,
                "minimum_timestep_seconds": 300.0,
                "maximum_timestep_seconds": 3600.0,
                "maximum_horizon_seconds": 604800.0,
            }
        },
        "response_model_release": {
            "release_id": "release-2026-07",
            "content_hash": "b" * 64,
            "response_members": [
                {
                    "reach_id": reach_id,
                    "member": member,
                    "delay_seconds": delay,
                    "loss_fraction": loss,
                    "capacity_m3s": capacity,
                }
                for reach_id, rows in {
                    "R1": [
                        ("lower", 500.0, 0.10, 5.0),
                        ("nominal", 600.0, 0.05, 5.5),
                        ("upper", 700.0, 0.02, 6.0),
                    ],
                    "R2": [
                        ("lower", 1000.0, 0.05, 3.2),
                        ("nominal", 1100.0, 0.04, 3.0),
                        ("upper", 1150.0, 0.02, 3.1),
                    ],
                }.items()
                for member, delay, loss, capacity in rows
            ],
        },
        "unavailable_transport_reaches": [],
    }


def draft_payload(**overrides):
    payload = {
        "requirement_run_id": str(RUN_ID),
        "requirement_version": 3,
        "requirement_scopes": [{"service_date": "2026-07-20", "zone": 1}],
        "starts_at": "2026-07-20T00:00:00+00:00",
        "ends_at": "2026-07-21T00:00:00+00:00",
        "section_bindings": [
            {
                "section_id": "SEC-1",
                "delivery_node_id": "N4",
                "gate_id": "G1",
                "maximum_delivery_m3s": 2.5,
            }
        ],
        "requirement_policies": [
            {
                "requirement_id": REQ_ID,
                "approved_excess_m3": 1000.0,
                "rotation_windows": [
                    {
                        "starts_at": "2026-07-20T06:00:00+00:00",
                        "ends_at": "2026-07-20T18:00:00+00:00",
                    }
                ],
            }
        ],
        "flow_candidates": [
            {"gate_id": "G1", "target_position_m": 0.5, "source_flow_m3s": 2.0}
        ],
        "pulse_duties": [
            {
                "gate_id": "G1",
                "minimum_open_seconds": 3600,
                "maximum_open_seconds": 86400,
            }
        ],
        "operator_withdrawals": [],
        "branch_allocations": [
            {"upstream_node_id": "N1", "downstream_node_id": "N2", "fraction": 0.6},
            {"upstream_node_id": "N1", "downstream_node_id": "N3", "fraction": 0.4},
        ],
    }
    payload.update(overrides)
    return payload


class FakeRosGisClient:
    def __init__(self, items):
        self.items = items
        self.calls = 0

    async def get_exact_requirements(
        self, requirement_run_id, requirement_version, scopes
    ):
        self.calls += 1
        return [dict(item) for item in self.items]


def _build_member_timeline(request_document, member_name):
    """A realistic, aligned, reconciling three-member timeline for the SEC-1
    delivery at N4 over reaches R1, R2. All members deliver exactly the required
    volume (degenerate bounds) so the projector's reconciliation holds."""
    from datetime import datetime, timedelta

    starts_at = datetime.fromisoformat(request_document["starts_at"])
    ends_at = datetime.fromisoformat(request_document["ends_at"])
    step = int(request_document["timestep_seconds"])
    count = int((ends_at - starts_at).total_seconds() // step)
    # Match flow: sampled_at are step-END times, so the last sample == ends_at.
    sampled = [
        (starts_at + timedelta(seconds=(i + 1) * step)).isoformat()
        for i in range(count)
    ]
    reach_ids = ["R1", "R2"]
    reaches = [
        {
            "reach_id": rid,
            "inflow_m3s": [0.0] * count,
            "outflow_m3s": [0.0] * count,
            "in_transit_volume_m3": [
                (2.0 if 0 < i < count - 1 else 0.0) for i in range(count)
            ],
            "cumulative_declared_loss_m3": [0.0] * count,
        }
        for rid in reach_ids
    ]
    requirements = []
    final = []
    total = 0.0
    for section in request_document["section_requirements"]:
        required = float(section["required_volume_m3"])
        total += required
        delivered = [
            required * min(1.0, (i + 1) / max(1, count - 1)) for i in range(count)
        ]
        delivered[-1] = required
        status = [
            "pending"
            if i == 0
            else (
                "predicted_fulfilled" if i == count - 1 else "delivery_predicted_active"
            )
            for i in range(count)
        ]
        requirements.append(
            {
                "requirement_id": section["requirement_id"],
                "predicted_delivered_m3": delivered,
                "status": status,
            }
        )
        final.append(
            {
                "requirement_id": section["requirement_id"],
                "section_id": section["section_id"],
                "required_volume_m3": required,
                "approved_excess_m3": float(section["approved_excess_m3"]),
                "predicted_delivered_m3": required,
                "status": "predicted_fulfilled",
            }
        )
    return total, {
        "sampled_at": sampled,
        "reaches": reaches,
        "withdrawals": [],
        "requirements": requirements,
        "terminal_outflow_m3": [0.0] * count,
        "mass_balance": {
            "initial_in_transit_m3": 0.0,
            "boundary_inflow_m3": total,
            "delivered_m3": total,
            "withdrawn_m3": 0.0,
            "declared_loss_m3": 0.0,
            "terminal_outflow_m3": 0.0,
            "final_in_transit_m3": 0.0,
            "balance_error_m3": 0.0,
        },
        "final_fulfillment": final,
    }


class FakeControlFlowClient:
    def __init__(
        self,
        snapshot,
        prediction_members=None,
        prediction_error=None,
        snapshot_error=None,
        with_timeline=True,
        infeasible_members=None,
        engine_id="munbon.flow-monitoring.network-transient",
        semantic_contract_version=1,
        build_digest="e" * 64,
        engine_descriptor_content_hash="f" * 64,
    ):
        self.snapshot = snapshot
        # When prediction_members is given, the caller controls the members
        # verbatim (used to exercise malformed responses). Otherwise a realistic
        # reconciling three-member timeline is built per request; members named
        # in infeasible_members are emitted as timeline-less infeasible members.
        self.prediction_members = prediction_members
        self.prediction_error = prediction_error
        self.snapshot_error = snapshot_error
        self.with_timeline = with_timeline
        self.infeasible_members = set(infeasible_members or ())
        # Identity-v2 engine pins the real client would read from Flow headers.
        self.engine_id = engine_id
        self.semantic_contract_version = semantic_contract_version
        self.build_digest = build_digest
        self.engine_descriptor_content_hash = engine_descriptor_content_hash
        self.prediction_requests = []

    async def create_model_snapshot(self):
        if self.snapshot_error is not None:
            raise self.snapshot_error
        # Mirror production: the stored document text IS the full snapshot (which
        # embeds prediction_engine), so a v2 row's engine pins can be cross-checked
        # against the snapshot itself on reload.
        return (
            canonical_json_text(self.snapshot),
            json.loads(json.dumps(self.snapshot)),
        )

    async def create_prediction(self, request_document):
        if self.prediction_error is not None:
            raise self.prediction_error
        self.prediction_requests.append(request_document)
        if self.prediction_members is not None:
            members = self.prediction_members
        elif self.with_timeline:
            members = []
            for name in ("lower", "nominal", "upper"):
                if name in self.infeasible_members:
                    members.append(
                        {
                            "member": name,
                            "status": "infeasible",
                            "predicted_delivered_total_m3": None,
                            "timeline": None,
                        }
                    )
                    continue
                total, timeline = _build_member_timeline(request_document, name)
                members.append(
                    {
                        "member": name,
                        "status": "completed",
                        "predicted_delivered_total_m3": total,
                        "timeline": timeline,
                    }
                )
        else:
            members = [
                {"member": "lower", "status": "completed"},
                {"member": "nominal", "status": "completed"},
                {"member": "upper", "status": "completed"},
            ]
        body = {
            "prediction_run_id": "c" * 64,
            "model_snapshot_id": request_document["model_snapshot_id"],
            "model_release_id": request_document["model_release_id"],
            "model_release_content_hash": request_document[
                "model_release_content_hash"
            ],
            "starts_at": request_document["starts_at"],
            "ends_at": request_document["ends_at"],
            "members": members,
        }
        response_text = canonical_json_text(body)
        response_bytes = response_text.encode("utf-8")
        return FlowPredictionResult(
            prediction_run_id=body["prediction_run_id"],
            identity_version=2,
            engine_id=self.engine_id,
            semantic_contract_version=self.semantic_contract_version,
            build_digest=self.build_digest,
            engine_descriptor_content_hash=(self.engine_descriptor_content_hash),
            artifact=FlowArtifactReference(
                artifact_sha256=hashlib.sha256(response_bytes).hexdigest(),
                uncompressed_size_bytes=len(response_bytes),
                media_type="application/json",
                encoding="canonical-json+zlib",
                encoding_version=1,
            ),
            response_text=response_text,
            parsed=body,
        )


class FakeRepository:
    def __init__(self):
        self.by_input_hash = {}
        self.by_key = {}
        self.store_calls = 0
        # campaign_id -> highest committed plan_version, mirroring the immutable
        # control_plan_campaign_versions table's max(plan_version) per campaign.
        self.campaign_versions = {}
        # PR 4.3c-1 activation state: the one-per-scope authority mutex, the outbox,
        # and the taken scope rows — twins of the Postgres tables.
        self.active_scopes = {}  # (section_id, gate_id) -> (plan_id, plan_version)
        self.outbox = {}  # (plan_id, plan_version) -> list[OutboxRow]
        self.scope_rows = {}  # (plan_id, plan_version) -> list[ScopeRow]
        # PR 7.1a execution-authority grants: twins of the 0012 tables.
        self.authority_grants = {}  # grant_id -> AuthorityGrantRow
        self.authority_grant_events = {}  # grant_id -> list[AuthorityGrantEventRow]
        # (plan_id, plan_version) -> AuthorityEvidenceCounts (tests seed coverage)
        self.authority_evidence_counts = {}

    async def allocate_campaign_version(self, session, campaign_id):
        # Interface-pinned twin of the Postgres advisory-lock allocator: absent ->
        # a NEW campaign (fresh uuid, distinct from plan_id) at version 1; present
        # -> next version of an existing campaign; present-but-unknown fails closed.
        if campaign_id is None:
            return uuid4(), 1, uuid4()
        max_version = self.campaign_versions.get(campaign_id)
        if max_version is None:
            raise UnknownCampaignError(f"campaign {campaign_id} does not exist")
        return campaign_id, max_version + 1, uuid4()

    async def find_by_input_hash(self, session, input_content_hash):
        return self.by_input_hash.get(input_content_hash)

    async def store_draft_plan(self, session, record):
        self.store_calls += 1
        # Mirror production exactly: the race-loser replays on canonical INPUT
        # only (solver nondeterminism must not 409), and the winning writer
        # returns its own in-memory record (with the service's injected-clock
        # timestamps) rather than a post-commit reload.
        existing = self.by_input_hash.get(record.input_content_hash)
        if existing is not None:
            if (
                existing.canonical_input_document_text
                != record.canonical_input_document_text
            ):
                raise PlanContentConflictError(
                    "an identical input hash is stored with different content"
                )
            return existing, True
        self.by_input_hash[record.input_content_hash] = record
        self.by_key[(record.plan_id, record.plan_version)] = record
        # A version is consumed ONLY when the run commits (monotonic per campaign).
        current = self.campaign_versions.get(record.campaign_id, 0)
        self.campaign_versions[record.campaign_id] = max(current, record.plan_version)
        return record, False

    async def load_draft_plan(self, session, plan_id, plan_version):
        return self.by_key.get((plan_id, plan_version))

    async def append_state_transition(self, session, plan_id, plan_version, transition):
        record = self.by_key.get((plan_id, plan_version))
        if record is None:
            raise KeyError((plan_id, plan_version))
        # The real repository's (plan, version, sequence) PK is the concurrency
        # backstop: a second append at the same sequence conflicts.
        if any(
            t.transition_sequence == transition.transition_sequence
            for t in record.transitions
        ):
            raise TransitionConflictError(
                "a concurrent lifecycle action already advanced this plan"
            )
        updated = replace(record, transitions=record.transitions + (transition,))
        self.by_key[(plan_id, plan_version)] = updated
        self.by_input_hash[record.input_content_hash] = updated

    def _advance(self, plan_id, plan_version, transition):
        record = self.by_key.get((plan_id, plan_version))
        if record is None:
            raise KeyError((plan_id, plan_version))
        if any(
            t.transition_sequence == transition.transition_sequence
            for t in record.transitions
        ):
            raise TransitionConflictError(
                "a concurrent lifecycle action already advanced this plan"
            )
        updated = replace(record, transitions=record.transitions + (transition,))
        self.by_key[(plan_id, plan_version)] = updated
        self.by_input_hash[record.input_content_hash] = updated

    async def insert_activation(
        self, session, *, plan_id, plan_version, transition, outbox_rows, scope_rows
    ):
        # One-per-scope mutex twin: a scope already held by another plan conflicts.
        for scope in sorted(scope_rows, key=lambda s: (s.section_id, s.gate_id)):
            if (scope.section_id, scope.gate_id) in self.active_scopes:
                raise ScopeConflictError(
                    "another active plan already controls one of these gates"
                )
        self._advance(plan_id, plan_version, transition)
        for scope in scope_rows:
            self.active_scopes[(scope.section_id, scope.gate_id)] = (
                plan_id,
                plan_version,
            )
        self.scope_rows[(plan_id, plan_version)] = list(scope_rows)
        self.outbox[(plan_id, plan_version)] = list(outbox_rows)

    async def append_transition_and_release_scope(
        self, session, *, plan_id, plan_version, transition
    ):
        self._advance(plan_id, plan_version, transition)
        self.active_scopes = {
            key: holder
            for key, holder in self.active_scopes.items()
            if holder != (plan_id, plan_version)
        }
        self.scope_rows.pop((plan_id, plan_version), None)

    async def load_command_outbox(self, session, plan_id, plan_version):
        return list(self.outbox.get((plan_id, plan_version), []))

    async def load_active_scopes(self, session, plan_id, plan_version):
        return list(self.scope_rows.get((plan_id, plan_version), []))

    # --- PR 7.1a execution-authority grant twins (interface-pinned) ---------
    # The twins run the REAL load/write-time verifiers (verify_stored_grant,
    # verify_stored_grant_event, the grant<->birth cross-bind) and the REAL
    # under-lock lifecycle re-derivation, so a service document-assembly drift
    # or a lifecycle race fails the unit suites too — never only the env-gated
    # Postgres suite.

    def _grant_for_plan(self, plan_id, plan_version):
        for grant in self.authority_grants.values():
            if grant.plan_id == plan_id and grant.plan_version == plan_version:
                return grant
        return None

    def _require_shadow_active(self, plan_id, plan_version):
        from src.core.control_plan_lifecycle import derive_control_plan_state

        record = self.by_key.get((plan_id, plan_version))
        state = (
            derive_control_plan_state(record.transitions)
            if record is not None
            else "absent"
        )
        if state != "shadow_active":
            raise PlanNotShadowActiveForAuthorityError(
                f"plan {plan_id} v{plan_version} is {state!r}, not "
                "shadow_active, under the authority lock"
            )

    async def insert_authority_grant(self, session, grant, build_granted_event):
        self._require_shadow_active(grant.plan_id, grant.plan_version)
        existing = self._grant_for_plan(grant.plan_id, grant.plan_version)
        if existing is not None:
            if existing.grant_content_sha256 != grant.grant_content_sha256:
                raise AuthorityGrantConflictError(
                    f"plan {grant.plan_id} v{grant.plan_version} already holds "
                    "a different authority grant"
                )
            return existing, False
        granted_event = build_granted_event()
        verify_stored_grant(grant)
        verify_stored_grant_event(granted_event)
        self.authority_grants[grant.grant_id] = grant
        self.authority_grant_events[grant.grant_id] = [granted_event]
        return grant, True

    async def append_authority_grant_event(
        self, session, grant_id, build_event, *, require_shadow_active_plan=None
    ):
        if require_shadow_active_plan is not None:
            self._require_shadow_active(*require_shadow_active_plan)
        existing = tuple(self.authority_grant_events.get(grant_id, []))
        next_sequence = (
            max(event.event_sequence for event in existing) if existing else 0
        ) + 1
        event = build_event(next_sequence, existing)
        if event.event_type == "revoked" and any(
            prior.event_type == "revoked" for prior in existing
        ):
            raise AuthorityRevocationConflictError(
                f"grant {grant_id} is already terminally revoked"
            )
        verify_stored_grant_event(event)
        self.authority_grant_events.setdefault(grant_id, []).append(event)
        return event

    def _verified_grant_view(self, grant):
        events = tuple(self.authority_grant_events.get(grant.grant_id, []))
        verify_stored_grant(grant)
        for event in events:
            verify_stored_grant_event(event)
        PostgresControlPlanRepository._cross_bind_grant_and_birth(grant, events)
        return grant, events

    async def load_authority_grant(self, session, grant_id):
        grant = self.authority_grants.get(grant_id)
        if grant is None:
            return None
        return self._verified_grant_view(grant)

    async def load_authority_grant_for_plan(self, session, plan_id, plan_version):
        grant = self._grant_for_plan(plan_id, plan_version)
        if grant is None:
            return None
        return self._verified_grant_view(grant)

    async def load_authority_evidence_counts(self, session, plan_id, plan_version):
        return self.authority_evidence_counts.get(
            (plan_id, plan_version),
            AuthorityEvidenceCounts(
                outbox_intent_count=0,
                accepted_receipt_intent_count=0,
                matching_receipt_intent_count=0,
            ),
        )


# --- Bounded list-projection fixtures + fake (PR 4.4a-3) --------------------
# A complete strict-mode v2 approval evidence block (is_trusted_shadow_approval
# returns True) versus a compat-mode v2 block (returns False). Built as literals
# so the fake stays independent of the production freeze builders.
TRUSTED_APPROVAL_DOCUMENT = {
    "schema_version": 2,
    "lineage_freeze": {"machine_authority_granted": False},
    "authorization_evidence": {
        "authorization_policy_version": "control-plan-rbac-v1",
        "claim_policy_mode": "strict",
        "subject": "supervisor-1",
        "roles": ["supervisor"],
        "token_identity_sha256": "a" * 64,
        "request_id": "req-123",
        "evidence_refs": ["ticket-77"],
    },
}
UNTRUSTED_APPROVAL_DOCUMENT = {
    "schema_version": 2,
    "lineage_freeze": {"machine_authority_granted": False},
    "authorization_evidence": {
        "authorization_policy_version": "control-plan-rbac-v1",
        "claim_policy_mode": "compat",
        "subject": "supervisor-1",
        "roles": ["supervisor"],
        "token_identity_sha256": "a" * 64,
        "request_id": "req-123",
        "evidence_refs": ["ticket-77"],
    },
}

# The transition chain that reaches each lifecycle state (matching the declared
# edge graph in core.control_plan_lifecycle).
_CHAIN_TO_STATE = {
    "draft": [("draft_created", None, "draft")],
    "under_review": [
        ("draft_created", None, "draft"),
        ("review_requested", "draft", "under_review"),
    ],
    "approved_for_shadow": [
        ("draft_created", None, "draft"),
        ("review_requested", "draft", "under_review"),
        ("shadow_approved", "under_review", "approved_for_shadow"),
    ],
    "shadow_active": [
        ("draft_created", None, "draft"),
        ("review_requested", "draft", "under_review"),
        ("shadow_approved", "under_review", "approved_for_shadow"),
        ("shadow_activated", "approved_for_shadow", "shadow_active"),
    ],
    "cancelled": [
        ("draft_created", None, "draft"),
        ("cancelled", "draft", "cancelled"),
    ],
    "invalidated": [
        ("draft_created", None, "draft"),
        ("invalidated", "draft", "invalidated"),
    ],
}


def _transition_chain(lifecycle: str, approval_document: Optional[dict]):
    chain = _CHAIN_TO_STATE[lifecycle]
    transitions = []
    for sequence, (kind, from_state, to_state) in enumerate(chain, start=1):
        document_text = None
        if kind == "shadow_approved" and approval_document is not None:
            document_text = json.dumps(approval_document, separators=(",", ":"))
        transitions.append(
            TransitionRecord(
                transition_sequence=sequence,
                transition_type=kind,
                from_state=from_state,
                to_state=to_state,
                actor_subject="actor",
                reason=None,
                transition_document_text=document_text,
            )
        )
    return tuple(transitions)


@dataclass(frozen=True)
class ProjectionRecord:
    """In-memory stand-in for a control_plan_runs header + its transition chain,
    carrying exactly the columns the bounded list projection reads."""

    plan_id: UUID
    plan_version: int
    campaign_id: UUID
    created_at: datetime
    horizon_start: datetime
    horizon_end: datetime
    requirement_run_id: UUID
    requirement_version: int
    input_content_hash: str
    model_snapshot_id: str
    model_release_content_hash: str
    optimizer_status: str
    prediction_status: str
    prediction_run_id: Optional[str]
    prediction_response_sha256: Optional[str]
    artifact_sha256: Optional[str]
    created_by_subject: str
    transitions: tuple = field(default_factory=tuple)

    @property
    def prediction_content_sha256(self) -> Optional[str]:
        """The served/filterable content hash: the v1 response sha, else the v2
        artifact sha — the exact COALESCE the Postgres projection selects."""
        return self.prediction_response_sha256 or self.artifact_sha256


def projection_record(
    plan_id: UUID,
    created_at: datetime,
    *,
    plan_version: int = 1,
    campaign_id: Optional[UUID] = None,
    lifecycle: str = "draft",
    approval_document: Optional[dict] = None,
    horizon_start: Optional[datetime] = None,
    horizon_end: Optional[datetime] = None,
    requirement_run_id: UUID = RUN_ID,
    requirement_version: int = 3,
    input_content_hash: str = "1" * 64,
    model_snapshot_id: str = "a" * 64,
    model_release_content_hash: str = "b" * 64,
    optimizer_status: str = "feasible",
    prediction_status: str = "completed",
    prediction_run_id: Optional[str] = "c" * 64,
    prediction_response_sha256: Optional[str] = "d" * 64,
    artifact_sha256: Optional[str] = None,
    created_by_subject: str = "operator-1",
) -> ProjectionRecord:
    return ProjectionRecord(
        plan_id=plan_id,
        plan_version=plan_version,
        # Default to a legacy singleton (campaign_id == plan_id) unless overridden.
        campaign_id=campaign_id if campaign_id is not None else plan_id,
        created_at=created_at,
        horizon_start=horizon_start or datetime(2026, 7, 20, tzinfo=timezone.utc),
        horizon_end=horizon_end or datetime(2026, 7, 21, tzinfo=timezone.utc),
        requirement_run_id=requirement_run_id,
        requirement_version=requirement_version,
        input_content_hash=input_content_hash,
        model_snapshot_id=model_snapshot_id,
        model_release_content_hash=model_release_content_hash,
        optimizer_status=optimizer_status,
        prediction_status=prediction_status,
        prediction_run_id=prediction_run_id,
        prediction_response_sha256=prediction_response_sha256,
        artifact_sha256=artifact_sha256,
        created_by_subject=created_by_subject,
        transitions=_transition_chain(lifecycle, approval_document),
    )


def _record_matches(record: ProjectionRecord, filters: ControlPlanListFilters) -> bool:
    if filters.lifecycle_state is not None:
        if derive_control_plan_state(record.transitions) != filters.lifecycle_state:
            return False
    if filters.horizon_start_gte is not None and (
        record.horizon_start < filters.horizon_start_gte
    ):
        return False
    if filters.horizon_end_lte is not None and (
        record.horizon_end > filters.horizon_end_lte
    ):
        return False
    if filters.requirement_run_id is not None and (
        record.requirement_run_id != filters.requirement_run_id
    ):
        return False
    if filters.requirement_version is not None and (
        record.requirement_version != filters.requirement_version
    ):
        return False
    if filters.input_content_hash is not None and (
        record.input_content_hash != filters.input_content_hash
    ):
        return False
    if filters.model_snapshot_id is not None and (
        record.model_snapshot_id != filters.model_snapshot_id
    ):
        return False
    if filters.model_release_content_hash is not None and (
        record.model_release_content_hash != filters.model_release_content_hash
    ):
        return False
    if filters.prediction_run_id is not None and (
        record.prediction_run_id != filters.prediction_run_id
    ):
        return False
    if filters.prediction_content_sha256 is not None and (
        record.prediction_content_sha256 != filters.prediction_content_sha256
    ):
        return False
    return True


def _summary_from(record: ProjectionRecord) -> ControlPlanSummaryOut:
    trust = False
    for transition in record.transitions:
        if transition.transition_type != "shadow_approved":
            continue
        text = transition.transition_document_text
        trust = bool(text) and is_trusted_shadow_approval(json.loads(text))
    return ControlPlanSummaryOut(
        plan_id=record.plan_id,
        plan_version=record.plan_version,
        campaign_id=record.campaign_id,
        lifecycle_state=derive_control_plan_state(record.transitions),
        approval_trust=trust,
        horizon_start=record.horizon_start,
        horizon_end=record.horizon_end,
        requirement_run_id=record.requirement_run_id,
        requirement_version=record.requirement_version,
        input_content_hash=record.input_content_hash,
        model_snapshot_id=record.model_snapshot_id,
        model_release_content_hash=record.model_release_content_hash,
        optimizer_status=record.optimizer_status,
        prediction_status=record.prediction_status,
        prediction_run_id=record.prediction_run_id,
        prediction_response_sha256=record.prediction_content_sha256,
        created_by_subject=record.created_by_subject,
        created_at=record.created_at,
    )


class FakeControlPlanProjectionRepository:
    """In-memory twin of PostgresControlPlanProjectionRepository: same
    ``list_plan_summaries`` signature and identical keyset semantics (order
    ``created_at DESC, plan_id DESC, plan_version DESC``, row-value keyset over the
    row's TOTAL identity, limit+1 for next_cursor), implemented independently so a
    divergence fails a test. The Python ``(created_at, plan_id, plan_version)``
    tuple order matches Postgres's row-value comparison because ``UUID.__lt__`` is
    the same big-endian byte order Postgres uses for ``uuid`` and ``plan_version``
    is a plain integer."""

    def __init__(self, records):
        self.records = list(records)

    async def list_plan_summaries(
        self, session, *, filters: ControlPlanListFilters, cursor, limit: int
    ) -> ControlPlanListPage:
        identity = filters.cursor_identity()
        keyset = decode_plan_cursor(cursor, identity) if cursor is not None else None
        selected = [r for r in self.records if _record_matches(r, filters)]
        selected.sort(
            key=lambda r: (r.created_at, r.plan_id, r.plan_version), reverse=True
        )
        if keyset is not None:
            cursor_created_at, cursor_plan_id, cursor_plan_version = keyset
            selected = [
                r
                for r in selected
                if (r.created_at, r.plan_id, r.plan_version)
                < (cursor_created_at, cursor_plan_id, cursor_plan_version)
            ]
        window = selected[: limit + 1]
        has_more = len(window) > limit
        page = window[:limit]
        next_cursor = None
        if has_more and page:
            next_cursor = encode_plan_cursor(
                page[-1].created_at,
                page[-1].plan_id,
                page[-1].plan_version,
                identity,
            )
        return ControlPlanListPage(
            items=[_summary_from(r) for r in page],
            next_cursor=next_cursor,
            projection_schema_version=PROJECTION_SCHEMA_VERSION,
        )


# --- Bounded per-plan read-projection fake (PR 4.4b-3) ----------------------
class FakeReadProjectionRepository:
    """In-memory twin of the bounded per-plan reads (coverage / history / ledger).

    It reads the SAME stored ``DraftPlanRecord``s a ``FakeRepository`` holds and
    runs the PRODUCTION ``build_*`` projections over them, so it exercises the exact
    projection logic the Postgres methods do (a divergence would fail an equivalence
    test) and its method signatures are pinned to the real repository by
    ``test_control_plan_read_projections``. Returns None for an absent plan, exactly
    as the Postgres methods do (the route maps that to a 404)."""

    def __init__(self, repository):
        self._repository = repository

    def _record(self, plan_id, plan_version):
        return self._repository.by_key.get((plan_id, plan_version))

    async def load_prediction_coverage(self, session, plan_id, plan_version):
        record = self._record(plan_id, plan_version)
        return None if record is None else build_prediction_coverage(record)

    async def load_lifecycle_history(self, session, plan_id, plan_version):
        record = self._record(plan_id, plan_version)
        return (
            None
            if record is None
            else build_lifecycle_history(record, record.transitions)
        )

    async def load_ledger_projection(self, session, plan_id, plan_version):
        record = self._record(plan_id, plan_version)
        return (
            None
            if record is None
            else build_ledger_projection(
                record, record.ledger_entries, record.events, record.requirements
            )
        )

    # PR 6.5a machine-boundary reads. A DraftPlanRecord carries no outbox/execution/
    # receipt/observation rows, so these fold empty inputs (present plan → empty
    # projection, absent plan → None) — enough to pin the route RBAC/404/503 behavior.
    async def load_intent_timeline_projection(self, session, plan_id, plan_version):
        record = self._record(plan_id, plan_version)
        return (
            None
            if record is None
            else build_intent_timeline(plan_id, plan_version, [], [], [])
        )

    async def load_readback_observations_projection(
        self, session, plan_id, plan_version
    ):
        record = self._record(plan_id, plan_version)
        return (
            None
            if record is None
            else build_readback_observations(plan_id, plan_version, [])
        )

    async def load_execution_state_projection(self, session, plan_id, plan_version):
        record = self._record(plan_id, plan_version)
        return (
            None if record is None else build_execution_state(plan_id, plan_version, [])
        )
