"""Compatibility shim re-exporting water_planning_core.db.repository."""

from water_planning_core.db.repository import (
    DemandRepository,
    GateDemandRepository,
    GateMappingRepository,
    PerformanceRepository,
    SectionRepository,
    logger,
)

__all__ = [
    "SectionRepository",
    "DemandRepository",
    "PerformanceRepository",
    "GateMappingRepository",
    "GateDemandRepository",
    "logger",
]
