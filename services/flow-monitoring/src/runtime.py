"""Runtime-owned lifecycle, database pool manager, metrics, and registries for Flow."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import asynccontextmanager
from typing import Any, Callable, Optional

from fastapi import FastAPI
from prometheus_client import CollectorRegistry
import structlog

from .config.settings import Settings
from .controllers.dual_mode_gate_controller import DualModeGateController
from .core.commandability_approval import (
    is_commandability_approved,
    load_commandability_approval,
    verify_commandability_approval,
)
from .core.config_loader import (
    file_sha256,
    load_gate_calibrations_config,
    load_routing_topology,
)
from .core.metrics import FlowMetrics
from .core.model_release import load_configured_hydraulic_model_release
from .core.network_flow_controller import NetworkFlowController
from .core.prediction_engine import (
    DescriptorVerificationResult,
    verify_prediction_engine_descriptor,
)
from .core.reach_response import reach_responses_from_model_release
from .core.resources import (
    flow_config_path,
    flow_data_root,
    resolve_configured_data_path,
)
from .db.connections import DatabaseManager
from .db.demand_store_postgres import PostgresDemandStore
from .db.prediction_repository import create_prediction_repository_if_migrated
from .services.control_prediction_service import (
    ControlPredictionService,
    build_withdrawal_structure_max_flow_map,
)
from .services.design_profile_service import DesignProfileService
from .services.gate_registry import GateRegistry
from .services.hydraulic_service import HydraulicService

logger = structlog.get_logger()


def _copy_descriptor_mapping(value: Any) -> Any:
    return dict(value) if isinstance(value, Mapping) else value

LEGACY_GATES_DISABLED_REASON = (
    "legacy gates API disabled by default (PROGRAM_REVIEW_2026-07-09 "
    "decision 2); set GATES_API_ENABLED=true to re-enable it until the "
    "F-02 SCADA bridge replaces this surface"
)


class FlowRuntime:
    """Sole owner of DatabaseManager, FlowMetrics, GateRegistry, and service state."""

    def __init__(
        self,
        settings: Settings,
        *,
        metrics: Optional[FlowMetrics] = None,
        descriptor_loader: Optional[Callable[[str, str], Any]] = None,
    ) -> None:
        self.settings = settings
        self.metrics = (
            metrics if metrics is not None else FlowMetrics(registry=CollectorRegistry())
        )
        self.db_manager = DatabaseManager(settings=settings, metrics=self.metrics)
        self._descriptor_loader = descriptor_loader

        self.gate_registry: Optional[GateRegistry] = None
        self.gate_controller: Optional[DualModeGateController] = None
        self.gate_disabled_reason: Optional[str] = (
            None if settings.gates_api_enabled else LEGACY_GATES_DISABLED_REASON
        )
        self.flow_controller: Optional[NetworkFlowController] = None
        self.routing_topology: Any = None
        self.model_config_sha256: Optional[dict[str, str]] = None
        self.hydraulic_model_release: Any = None
        self.reach_responses: tuple[Any, ...] = ()
        self.prediction_engine_verification: Optional[DescriptorVerificationResult] = None
        self.prediction_engine_descriptor: Any = None
        self.commandability_approval: Any = None
        self.control_prediction_service: Optional[ControlPredictionService] = None
        self.design_profile_service: Optional[DesignProfileService] = None
        self.demand_store: Optional[PostgresDemandStore] = None
        self.prediction_repository: Any = None
        self.prediction_repository_probe: Optional[Callable[[], Any]] = None
        self.hydraulic_service: Optional[HydraulicService] = None
        self._started = False

    def _resolve_optional_path(self, raw_path: Optional[str]) -> Optional[str]:
        if raw_path is None:
            return None
        return str(resolve_configured_data_path(raw_path))

    def _verify_descriptor(self) -> tuple[Any, Optional[DescriptorVerificationResult]]:
        data_root = flow_data_root()
        if self.settings.prediction_engine_descriptor_path:
            try:
                descriptor_path = resolve_configured_data_path(
                    self.settings.prediction_engine_descriptor_path, must_exist=False
                )
            except ValueError:
                return None, DescriptorVerificationResult(
                    status="unreadable",
                    descriptor=None,
                    reason="descriptor_containment_failed",
                )
        else:
            try:
                descriptor_path = resolve_configured_data_path(
                    "data/prediction-engine/prediction-engine-v1.json", must_exist=False
                )
            except ValueError:
                return None, DescriptorVerificationResult(
                    status="unreadable",
                    descriptor=None,
                    reason="descriptor_containment_failed",
                )

        if self._descriptor_loader is not None:
            raw_descriptor = self._descriptor_loader(str(descriptor_path), str(data_root))
            if isinstance(raw_descriptor, Mapping):
                return dict(raw_descriptor), DescriptorVerificationResult(
                    status="ok", descriptor=dict(raw_descriptor), reason=None
                )
            return None, DescriptorVerificationResult(
                status="unreadable",
                descriptor=None,
                reason="descriptor_unavailable",
            )

        verification = verify_prediction_engine_descriptor(descriptor_path)
        if verification.status != "ok":
            logger.error(
                "Prediction engine descriptor verification failed",
                status=verification.status,
                reason=verification.reason,
            )
            return None, verification
        verif_desc = verification.descriptor
        descriptor = _copy_descriptor_mapping(verif_desc)
        isolated_verification = DescriptorVerificationResult(
            status=verification.status,
            descriptor=_copy_descriptor_mapping(verif_desc),
            reason=verification.reason,
        )
        logger.info(
            "Prediction engine descriptor loaded",
            engine_id=descriptor["engine_id"],
            build_digest=descriptor["build_digest"],
        )
        return descriptor, isolated_verification

    def _control_prediction_service_descriptor(self) -> Any:
        return _copy_descriptor_mapping(self.prediction_engine_descriptor)

    def _publish_state(self, app: FastAPI, *, bind_module_globals: bool) -> None:
        app.state.runtime = self
        app.state.db_manager = self.db_manager
        app.state.flow_monitoring_internal_auth = (
            self.settings.flow_monitoring_internal_auth
        )
        app.state.gate_registry = self.gate_registry
        app.state.gate_controller = self.gate_controller
        app.state.gate_disabled_reason = self.gate_disabled_reason
        app.state.flow_controller = self.flow_controller
        app.state.design_profile_service = self.design_profile_service
        app.state.demand_store = self.demand_store
        app.state.hydraulic_service = self.hydraulic_service
        app.state.routing_topology = self.routing_topology
        app.state.model_config_sha256 = self.model_config_sha256
        app.state.hydraulic_model_release = self.hydraulic_model_release
        app.state.reach_responses = self.reach_responses
        app.state.prediction_engine_descriptor = _copy_descriptor_mapping(
            self.prediction_engine_descriptor
        )
        app.state.prediction_engine_verification = (
            DescriptorVerificationResult(
                status=self.prediction_engine_verification.status,
                descriptor=_copy_descriptor_mapping(
                    self.prediction_engine_verification.descriptor
                ),
                reason=self.prediction_engine_verification.reason,
            )
            if self.prediction_engine_verification is not None
            else None
        )
        app.state.commandability_approval = self.commandability_approval
        app.state.prediction_identity_rollout_mode = (
            self.settings.prediction_identity_rollout_mode
        )
        app.state.control_prediction_service = self.control_prediction_service
        app.state.prediction_repository_probe = self.prediction_repository_probe
        app.state.prediction_repository = self.prediction_repository

        if bind_module_globals:
            from .api import control as control_api
            from .api import gates as gates_api
            from .api import hydraulics as hydraulics_api

            gates_api.gate_controller = self.gate_controller
            gates_api.disabled_reason = self.gate_disabled_reason
            control_api.flow_controller = self.flow_controller
            control_api.design_profile_service = self.design_profile_service
            control_api.demand_store = self.demand_store
            hydraulics_api.hydraulic_service = self.hydraulic_service

    def _clear_state(self, app: FastAPI, *, bind_module_globals: bool) -> None:
        prev_gate_controller = self.gate_controller
        prev_gate_disabled_reason = self.gate_disabled_reason
        prev_flow_controller = self.flow_controller
        prev_design_profile_service = self.design_profile_service
        prev_demand_store = self.demand_store
        prev_hydraulic_service = self.hydraulic_service

        self.gate_registry = None
        self.gate_controller = None
        self.gate_disabled_reason = (
            None if self.settings.gates_api_enabled else LEGACY_GATES_DISABLED_REASON
        )
        self.flow_controller = None
        self.design_profile_service = None
        self.demand_store = None
        self.hydraulic_service = None
        self.routing_topology = None
        self.model_config_sha256 = None
        self.hydraulic_model_release = None
        self.reach_responses = ()
        self.prediction_engine_descriptor = None
        self.prediction_engine_verification = None
        self.commandability_approval = None
        self.control_prediction_service = None
        self.prediction_repository = None
        self.prediction_repository_probe = None

        app.state.db_manager = None
        app.state.gate_registry = None
        app.state.gate_controller = None
        app.state.gate_disabled_reason = self.gate_disabled_reason
        app.state.flow_controller = None
        app.state.design_profile_service = None
        app.state.demand_store = None
        app.state.hydraulic_service = None
        app.state.routing_topology = None
        app.state.model_config_sha256 = None
        app.state.hydraulic_model_release = None
        app.state.reach_responses = ()
        app.state.prediction_engine_descriptor = None
        app.state.prediction_engine_verification = None
        app.state.commandability_approval = None
        app.state.prediction_identity_rollout_mode = None
        app.state.control_prediction_service = None
        app.state.prediction_repository_probe = None
        app.state.prediction_repository = None

        if bind_module_globals:
            from .api import control as control_api
            from .api import gates as gates_api
            from .api import hydraulics as hydraulics_api

            if gates_api.gate_controller is prev_gate_controller:
                gates_api.gate_controller = None
                if gates_api.disabled_reason == prev_gate_disabled_reason:
                    gates_api.disabled_reason = self.gate_disabled_reason
            if control_api.flow_controller is prev_flow_controller:
                control_api.flow_controller = None
            if control_api.design_profile_service is prev_design_profile_service:
                control_api.design_profile_service = None
            if control_api.demand_store is prev_demand_store:
                control_api.demand_store = None
            if hydraulics_api.hydraulic_service is prev_hydraulic_service:
                hydraulics_api.hydraulic_service = None

    async def startup(self, app: FastAPI, *, bind_module_globals: bool = False) -> None:
        """Connect databases, load canonical artifacts, and publish state coherently."""
        logger.info("Starting Flow Monitoring Service", port=self.settings.port)
        try:
            await self.db_manager.connect_all()
            logger.info("Database connections established")

            network_file = str(flow_config_path("network.json"))
            geometry_file = str(flow_config_path("canal_geometry.json"))
            calibration_file = str(flow_config_path("gate_calibrations.json"))
            zone_topology_file = str(flow_config_path("zone_topology.json"))
            gate_config_file = str(flow_config_path("gate_configuration.json"))
            geometry_coverage_file = str(flow_config_path("geometry_coverage.json"))
            routing_topology_file = str(flow_config_path("routing_topology.json"))

            # Legacy dual-stack quarantine (Wave 1.5, Decision 2): /api/v1/gates/* stays
            # OFF unless explicitly enabled, and when enabled it runs on canonical configs.
            if self.settings.gates_api_enabled:
                self.gate_registry = GateRegistry(gate_config_file)
                self.gate_controller = DualModeGateController(
                    self.db_manager,
                    network_file,
                    geometry_file,
                    metrics=self.metrics,
                )
                self.gate_disabled_reason = None
                logger.info("Gate controller initialized (legacy stack, canonical configs)")
            else:
                self.gate_registry = None
                self.gate_controller = None
                self.gate_disabled_reason = LEGACY_GATES_DISABLED_REASON
                logger.info("Legacy gates API disabled (GATES_API_ENABLED=false)")

            # Canonical demand->flow engine (A1-A3 / F-11b / B5) for /api/v1/control/plan.
            self.flow_controller = NetworkFlowController(
                network_file, geometry_file, calibration_file
            )
            logger.info("Flow controller (demand->reach aggregation) initialized")

            # Typed derived routing topology (PR 2.1a): loads unconditionally BEFORE
            # optional hydraulic model release and fails startup on any drift.
            self.routing_topology = load_routing_topology(
                routing_topology_file,
                network_file,
                geometry_coverage_file,
                geometry_file,
            )
            logger.info(
                "Routing topology loaded",
                elements=len(self.routing_topology.elements),
                transport_reaches=len(self.routing_topology.transport_reach_ids()),
                content_hash=self.routing_topology.content_hash,
            )
            self.model_config_sha256 = {
                **self.flow_controller.config_sha256,
                "geometry_coverage": file_sha256(geometry_coverage_file),
                "routing_topology": file_sha256(routing_topology_file),
            }

            release_path = self._resolve_optional_path(
                self.settings.hydraulic_model_release_path
            )
            self.hydraulic_model_release = load_configured_hydraulic_model_release(
                release_path,
                self.routing_topology.transport_reach_ids(),
            )
            if self.hydraulic_model_release is None:
                self.reach_responses = ()
                logger.info("Hydraulic model release unavailable (no path configured)")
            else:
                self.reach_responses = reach_responses_from_model_release(
                    self.hydraulic_model_release
                )
                logger.info(
                    "Hydraulic model release loaded",
                    release_id=self.hydraulic_model_release.release_id,
                    content_hash=self.hydraulic_model_release.content_hash,
                    reach_response_members=len(self.reach_responses),
                )

            # PR 4.4b-1: verify content-addressed prediction ENGINE descriptor across
            # standalone, editable, or wheel layout.
            (
                self.prediction_engine_descriptor,
                self.prediction_engine_verification,
            ) = self._verify_descriptor()

            approval_path = self._resolve_optional_path(
                self.settings.commandability_approval_path
            )
            self.commandability_approval = load_commandability_approval(approval_path)
            if self.commandability_approval is not None:
                verify_commandability_approval(
                    self.commandability_approval,
                    self.hydraulic_model_release,
                    self.prediction_engine_descriptor,
                    self.model_config_sha256,
                )
            logger.info(
                "Hydraulic commandability approval evaluated",
                state=(
                    "approved"
                    if is_commandability_approved(self.commandability_approval)
                    else (
                        "not_approved"
                        if self.commandability_approval is not None
                        else "unconfigured"
                    )
                ),
            )

            withdrawal_capacity = build_withdrawal_structure_max_flow_map(
                self.routing_topology,
                load_gate_calibrations_config(calibration_file),
            )
            self.control_prediction_service = ControlPredictionService(
                routing_topology=self.routing_topology,
                reach_responses=self.reach_responses,
                structure_max_flow_m3s_by_id=withdrawal_capacity,
                maximum_horizon_seconds=(
                    None
                    if self.hydraulic_model_release is None
                    else self.hydraulic_model_release.operating_envelope.maximum_horizon_seconds
                ),
                prediction_engine_descriptor=self._control_prediction_service_descriptor(),
            )
            logger.info(
                "Control prediction service initialized (non-commanding)",
                prediction_identity_rollout_mode=(
                    self.settings.prediction_identity_rollout_mode
                ),
                prediction_engine_loaded=(
                    self.prediction_engine_descriptor is not None
                ),
            )

            self.design_profile_service = DesignProfileService(
                network_file,
                geometry_file,
                calibration_file,
                zone_topology_file,
            )
            logger.info("Static all-zone design-profile service initialized")

            # Wave 2.4: migration-owned append-only demand/allocation/delivery stores.
            self.demand_store = PostgresDemandStore(self.db_manager.postgres.pool)
            logger.info("Demand contract store initialized (migration-owned, ros_gis)")

            # PR 4.1: prediction persistence is MIGRATION-OWNED — never create schema here.
            self.prediction_repository_probe = (
                lambda: create_prediction_repository_if_migrated(
                    self.db_manager.postgres.pool
                )
            )
            self.prediction_repository = await create_prediction_repository_if_migrated(
                self.db_manager.postgres.pool
            )
            if self.prediction_repository is None:
                logger.warning(
                    "Prediction persistence unavailable: migration "
                    "0001_prediction_persistence is not applied"
                )
            else:
                logger.info("Prediction run store initialized (migration-owned)")

            # App-scoped hydraulics service on canonical configs (Wave 1.3).
            self.hydraulic_service = HydraulicService(
                self.db_manager, metrics=self.metrics
            )
            logger.info("Hydraulic service initialized (app-scoped)")

            self.metrics.setup_metrics(service_name=self.settings.service_name)
            self._publish_state(app, bind_module_globals=bind_module_globals)
            self._started = True
        except BaseException:
            await self.shutdown(app, bind_module_globals=bind_module_globals)
            raise

    async def shutdown(self, app: FastAPI, *, bind_module_globals: bool = False) -> None:
        """Idempotently clear state and disconnect database resources."""
        logger.info("Shutting down Flow Monitoring Service")
        self._started = False
        self._clear_state(app, bind_module_globals=bind_module_globals)
        await self.db_manager.disconnect_all()
        logger.info("Cleanup completed")

    @asynccontextmanager
    async def lifespan(self, app: FastAPI, *, bind_module_globals: bool = False):
        await self.startup(app, bind_module_globals=bind_module_globals)
        try:
            yield
        finally:
            await self.shutdown(app, bind_module_globals=bind_module_globals)


__all__ = ["FlowRuntime", "LEGACY_GATES_DISABLED_REASON"]
