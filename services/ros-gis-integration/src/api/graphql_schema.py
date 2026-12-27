"""Authenticated ROS-GIS GraphQL schema with runtime-bound collaborators and safe adapters."""

from __future__ import annotations

from dataclasses import dataclass, fields as dc_fields
from typing import Any, List, Optional

import strawberry
from strawberry.extensions import MaskErrors
from strawberry.fastapi import BaseContext
from strawberry.types import Info

from water_planning_core.api.auth import GraphQLAuthorizationError

from .auth import require_graphql_role
from ..core.logging import get_logger
from ..schemas.auth import EffectivePrincipalProjection
from ..schemas.delivery import DeliveryPointType, PerformanceSummary
from ..schemas.demand import DemandSubmissionResult, WeeklyDemandInput
from ..schemas.section import SectionPerformanceType, SectionType
from ..schemas.spatial import GateMappingType, SpatialMappingType
from ..services import (
    DemandAggregatorService,
    FeedbackService,
    PriorityEngine,
    SpatialMappingService,
)

_SECTION_TYPE_FIELDS = frozenset(f.name for f in dc_fields(SectionType))
_SECTION_PERF_FIELDS = frozenset(f.name for f in dc_fields(SectionPerformanceType))
_PERF_SUMMARY_FIELDS = frozenset(f.name for f in dc_fields(PerformanceSummary))
_TRUSTED_GRAPHQL_AUTH_MESSAGES = frozenset(
    {"Not authenticated", "Insufficient permissions"}
)
_gql_logger = get_logger(__name__)


@dataclass
class GraphQLContext(BaseContext):
    """Authenticated GraphQL request context."""

    request: Any = None
    principal: Optional[EffectivePrincipalProjection] = None
    db: Any = None
    runtime: Any = None
    background_tasks: Any = None
    response: Any = None


def _spatial_service(info: Info) -> SpatialMappingService:
    rt = getattr(info.context, "runtime", None)
    if rt is not None and SpatialMappingService is _DEFAULT_SPATIAL_CLS:
        return rt.make_spatial_mapping_service()
    return SpatialMappingService()


def _is_mock_mode(info: Info) -> bool:
    rt = getattr(info.context, "runtime", None)
    if rt is not None:
        return bool(rt.active_settings().use_mock_server)
    return False


def _feedback_service(info: Info) -> FeedbackService:
    rt = getattr(info.context, "runtime", None)
    if rt is not None and FeedbackService is _DEFAULT_FEEDBACK_CLS:
        return rt.make_feedback_service()
    return FeedbackService()


def _priority_engine(info: Info) -> PriorityEngine:
    rt = getattr(info.context, "runtime", None)
    if rt is not None and PriorityEngine is _DEFAULT_PRIORITY_CLS:
        return rt.make_priority_engine()
    return PriorityEngine()


def _demand_aggregator(info: Info) -> DemandAggregatorService:
    rt = getattr(info.context, "runtime", None)
    if rt is not None and DemandAggregatorService is _DEFAULT_AGGREGATOR_CLS:
        return rt.make_demand_aggregator_service()
    return DemandAggregatorService(db_manager=info.context.db)


def _to_section_type(row: dict[str, Any]) -> SectionType:
    filtered = {k: v for k, v in row.items() if k in _SECTION_TYPE_FIELDS}
    return SectionType(**filtered)


def _to_demand_dict(item: Any) -> dict[str, Any]:
    if isinstance(item, dict):
        return dict(item)
    return {
        "section_id": item.section_id,
        "volume_m3": item.volume_m3,
        "priority": item.priority,
    }


_DEFAULT_SPATIAL_CLS = SpatialMappingService
_DEFAULT_FEEDBACK_CLS = FeedbackService
_DEFAULT_PRIORITY_CLS = PriorityEngine
_DEFAULT_AGGREGATOR_CLS = DemandAggregatorService


@strawberry.type
class Query:
    @strawberry.field
    async def section(self, info: Info, id: str) -> Optional[SectionType]:
        """Get detailed information about a specific section"""
        spatial_service = _spatial_service(info)
        section_data = await spatial_service.get_section(id)
        if section_data:
            return _to_section_type(section_data)
        return None

    @strawberry.field
    async def sections_by_zone(self, info: Info, zone: int) -> List[SectionType]:
        """Get all sections in a specific zone"""
        spatial_service = _spatial_service(info)
        sections = await spatial_service.get_sections_by_zone(zone)
        return [_to_section_type(s) for s in sections]

    @strawberry.field
    async def section_performance(
        self, info: Info, section_id: str, weeks: int = 4
    ) -> List[SectionPerformanceType]:
        """Get historical performance data for a section"""
        feedback_service = _feedback_service(info)
        if FeedbackService is _DEFAULT_FEEDBACK_CLS and not _is_mock_mode(info):
            db = getattr(info.context, "db", None)
            if db is None or getattr(db, "async_session", None) is None:
                return []
            async with db.get_performance_repository() as repo:
                performances = await repo.get_section_performance(section_id, weeks)
        else:
            performances = await feedback_service.get_section_performance(
                section_id, weeks
            )
        return [
            SectionPerformanceType(
                **{k: v for k, v in p.items() if k in _SECTION_PERF_FIELDS}
            )
            for p in performances
        ]

    @strawberry.field
    async def delivery_points(self, info: Info) -> List[DeliveryPointType]:
        """Get all delivery points (gates) in the system"""
        spatial_service = _spatial_service(info)
        if SpatialMappingService is _DEFAULT_SPATIAL_CLS and not _is_mock_mode(info):
            raise RuntimeError("Delivery points are not available without mock mode")
        points = await spatial_service.get_all_delivery_points()
        return [
            DeliveryPointType(
                gate_id=p["gate_id"],
                location_lat=p["location"]["lat"],
                location_lon=p["location"]["lon"],
                sections_served=p["sections_served"],
                max_flow_m3s=p["max_flow_m3s"],
                current_flow_m3s=p.get("current_flow_m3s", 0),
            )
            for p in points
        ]

    @strawberry.field
    async def gate_mappings(self, info: Info) -> List[GateMappingType]:
        """Get gate utilization and section mappings"""
        spatial_service = _spatial_service(info)
        if SpatialMappingService is _DEFAULT_SPATIAL_CLS and not _is_mock_mode(info):
            raise RuntimeError("Gate mappings are not available without mock mode")
        mappings = await spatial_service.get_gate_mappings()
        return [
            GateMappingType(
                gate_id=m["gate_id"],
                gate_type=m["gate_type"],
                sections_count=len(m["sections_served"]),
                total_area_rai=float(
                    m["total_area_rai"]
                    if "total_area_rai" in m
                    else m["total_area_hectares"] * 6.25
                ),
                utilization_percent=m["utilization_percent"],
            )
            for m in mappings
        ]

    @strawberry.field
    async def spatial_mapping(
        self, info: Info, section_id: str
    ) -> Optional[SpatialMappingType]:
        """Get spatial routing information for a section"""
        spatial_service = _spatial_service(info)
        mapping = await spatial_service.get_section_mapping(section_id)
        if mapping:
            gate = mapping.get("delivery_gate") or mapping.get("gate_id")
            return SpatialMappingType(
                section_id=mapping["section_id"],
                delivery_gate=str(gate or ""),
                distance_km=mapping.get("distance_km", 0.0),
                travel_time_hours=mapping.get("travel_time_hours", 0.0),
            )
        return None

    @strawberry.field
    async def weekly_performance_summary(
        self, info: Info, week: str
    ) -> Optional[PerformanceSummary]:
        """Get aggregated performance metrics for a week"""
        feedback_service = _feedback_service(info)
        if FeedbackService is _DEFAULT_FEEDBACK_CLS and not _is_mock_mode(info):
            db = getattr(info.context, "db", None)
            if db is None or getattr(db, "async_session", None) is None:
                return None
            async with db.get_performance_repository() as repo:
                summary = await repo.get_weekly_summary(week)
            if not summary:
                return None
            sections_served = int(
                summary["sections_served"]
                if "sections_served" in summary
                else summary["total_sections"]
            )
            if sections_served == 0:
                return None
            overall_efficiency = float(
                summary["overall_efficiency"]
                if "overall_efficiency" in summary
                else summary["average_efficiency"]
            )
            return PerformanceSummary(
                week=summary["week"],
                total_planned_m3=float(summary["total_planned_m3"]),
                total_delivered_m3=float(summary["total_delivered_m3"]),
                overall_efficiency=overall_efficiency,
                sections_served=sections_served,
                sections_with_deficit=int(summary["sections_with_deficit"]),
            )
        summary = await feedback_service.get_weekly_summary(week)
        if summary:
            return PerformanceSummary(
                **{k: v for k, v in summary.items() if k in _PERF_SUMMARY_FIELDS}
            )
        return None

    @strawberry.field
    async def demand_conflicts(self, info: Info, week: str) -> List[str]:
        """Check for demand conflicts in a given week"""
        aggregator = _demand_aggregator(info)
        return await aggregator.check_conflicts(week)


@strawberry.type
class Mutation:
    @strawberry.mutation
    async def submit_demands(
        self,
        info: Info,
        input: WeeklyDemandInput,
    ) -> DemandSubmissionResult:
        """Submit weekly water demands for scheduling"""
        require_graphql_role(info, "supervisor")
        aggregator = _demand_aggregator(info)
        priority_engine = _priority_engine(info)

        demand_dicts = [_to_demand_dict(d) for d in input.demands]
        prioritized_demands = await priority_engine.prioritize_demands(demand_dicts)

        aggregated = await aggregator.aggregate_demands(
            week=input.week,
            demands=prioritized_demands,
            weather_adjustment=input.weather_adjustment,
            rainfall_mm=input.rainfall_forecast_mm,
        )

        result = await aggregator.submit_to_scheduler(aggregated)

        return DemandSubmissionResult(
            schedule_id=result["schedule_id"],
            status=result["status"],
            conflicts=result.get("conflicts", []),
            estimated_completion=result["estimated_completion"],
            total_sections=len(input.demands),
            total_volume_m3=sum(d.volume_m3 for d in input.demands),
        )

    @strawberry.mutation
    async def update_delivery_feedback(
        self,
        info: Info,
        week: str,
        section_id: str,
        delivered_m3: float,
        efficiency: float,
    ) -> bool:
        """Update delivery performance feedback"""
        require_graphql_role(info, "supervisor")
        feedback_service = _feedback_service(info)
        return await feedback_service.update_section_delivery(
            week=week,
            section_id=section_id,
            delivered_m3=delivered_m3,
            efficiency=efficiency,
        )

    @strawberry.mutation
    async def recalculate_priorities(
        self,
        info: Info,
        week: str,
    ) -> List[str]:
        """Recalculate demand priorities based on latest data"""
        require_graphql_role(info, "supervisor")
        priority_engine = _priority_engine(info)
        return await priority_engine.recalculate_week(week)

    @strawberry.mutation
    async def update_section_mapping(
        self,
        info: Info,
        section_id: str,
        new_gate_id: str,
    ) -> bool:
        """Update the delivery gate for a section"""
        require_graphql_role(info, "supervisor")
        spatial_service = _spatial_service(info)
        if SpatialMappingService is _DEFAULT_SPATIAL_CLS and not _is_mock_mode(info):
            raise RuntimeError("Section mapping updates are not available without mock mode")
        return await spatial_service.update_section_gate(section_id, new_gate_id)


def _should_mask_error(error: Any) -> bool:
    orig = error.original_error
    if orig is None:
        return False
    if (
        type(orig) is GraphQLAuthorizationError
        and str(orig) in _TRUSTED_GRAPHQL_AUTH_MESSAGES
        and not getattr(orig, "extensions", None)
        and not getattr(error, "extensions", None)
    ):
        return False
    return True


class _RequestMaskErrors(MaskErrors):
    """Class-based MaskErrors so every execution gets a fresh instance on 0.211 & 0.322."""

    def __init__(self, execution_context: Any = None) -> None:
        super().__init__(should_mask_error=_should_mask_error)
        self.execution_context = execution_context


class _SanitizedSchema(strawberry.Schema):
    """Suppresses raw exception/traceback logging inside strawberry.execution."""

    def process_errors(self, errors: Any, execution_context: Any = None) -> None:
        del execution_context
        for err in errors:
            orig = getattr(err, "original_error", None)
            if orig is not None:
                _gql_logger.error(
                    "GraphQL execution error",
                    error_type=type(orig).__name__,
                )


def build_graphql_schema() -> strawberry.Schema:
    """Create a fresh Strawberry schema with per-request MaskErrors & sanitized error logging."""
    return _SanitizedSchema(
        query=Query,
        mutation=Mutation,
        extensions=[_RequestMaskErrors],
    )


schema = build_graphql_schema()
