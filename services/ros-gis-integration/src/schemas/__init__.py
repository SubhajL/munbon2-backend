"""Compatibility shim re-exporting water_planning_core.schemas."""

from water_planning_core.schemas import (
    AggregatedDemand,
    DeliveryFeedback,
    DeliveryPerformance,
    DeliveryPoint,
    DemandPriority,
    DemandSubmission,
    GateMapping,
    Section,
    SectionBoundary,
    SectionDemand,
    SectionPerformance,
    SpatialMapping,
)

__all__ = [
    "Section",
    "SectionDemand",
    "SectionPerformance",
    "DemandSubmission",
    "AggregatedDemand",
    "DemandPriority",
    "DeliveryPoint",
    "DeliveryPerformance",
    "DeliveryFeedback",
    "SpatialMapping",
    "GateMapping",
    "SectionBoundary",
]
