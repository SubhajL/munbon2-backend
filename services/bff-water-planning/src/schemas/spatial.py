"""Compatibility shim re-exporting water_planning_core.schemas.spatial."""

from water_planning_core.schemas.spatial import (
    GateMapping,
    GateMappingType,
    SectionBoundary,
    SpatialMapping,
    SpatialMappingType,
)

__all__ = [
    "SpatialMapping",
    "GateMapping",
    "SectionBoundary",
    "SpatialMappingType",
    "GateMappingType",
]
