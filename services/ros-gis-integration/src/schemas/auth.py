"""Compatibility shim re-exporting water_planning_core.schemas.auth."""

from water_planning_core.schemas.auth import (
    CANONICAL_ROLE_PROJECTIONS,
    EffectivePrincipalProjection,
    EffectiveRole,
)

__all__ = [
    "CANONICAL_ROLE_PROJECTIONS",
    "EffectivePrincipalProjection",
    "EffectiveRole",
]
