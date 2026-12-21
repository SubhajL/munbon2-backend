"""Compatibility shim re-exporting water_planning_core.db.models."""

from water_planning_core.db.models import (
    Base,
    DatasetVersion,
    Demand,
    GATE_ID_PATTERN,
    GateDemand,
    GateMapping,
    GateMappingVersion,
    Section,
    SectionMasterVersion,
    SectionPerformance,
    VersionedBase,
    WeatherAdjustment,
    _VALIDITY_RANGE,
)

__all__ = [
    "Base",
    "VersionedBase",
    "GATE_ID_PATTERN",
    "_VALIDITY_RANGE",
    "DatasetVersion",
    "SectionMasterVersion",
    "GateMappingVersion",
    "Section",
    "Demand",
    "SectionPerformance",
    "GateMapping",
    "GateDemand",
    "WeatherAdjustment",
]
