"""Compatibility shim re-exporting water_planning_core.schemas.demand."""

from water_planning_core.schemas.demand import (
    AggregatedDemand,
    DemandInput,
    DemandPriority,
    DemandPriorityEnum,
    DemandSubmission,
    DemandSubmissionResult,
    WeeklyDemandInput,
)

__all__ = [
    "DemandPriorityEnum",
    "DemandSubmission",
    "AggregatedDemand",
    "DemandPriority",
    "DemandSubmissionResult",
    "DemandInput",
    "WeeklyDemandInput",
]
