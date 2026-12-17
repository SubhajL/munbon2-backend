from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

EffectiveRole = Literal["admin", "supervisor", "operator", "field_team"]
CANONICAL_ROLE_PROJECTIONS = {
    ("field_team",),
    ("field_team", "operator"),
    ("field_team", "operator", "supervisor"),
    ("admin", "field_team", "operator", "supervisor"),
}


class EffectivePrincipalProjection(BaseModel):
    """Canonical effective principal projection returned by Scheduler."""

    model_config = ConfigDict(extra="forbid")

    subject: str = Field(min_length=1)
    effective_roles: list[EffectiveRole] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def require_canonical_role_projection(self):
        if tuple(self.effective_roles) not in CANONICAL_ROLE_PROJECTIONS:
            raise ValueError("effective_roles must be a canonical role projection")
        return self
