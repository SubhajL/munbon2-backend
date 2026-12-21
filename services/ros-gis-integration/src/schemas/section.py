"""Compatibility shim re-exporting water_planning_core.schemas.section."""

from water_planning_core.schemas.section import (
    Section,
    SectionDemand,
    SectionDemandType,
    SectionPerformance,
    SectionPerformanceType,
    SectionType,
)

__all__ = [
    "Section",
    "SectionDemand",
    "SectionPerformance",
    "SectionType",
    "SectionDemandType",
    "SectionPerformanceType",
]
