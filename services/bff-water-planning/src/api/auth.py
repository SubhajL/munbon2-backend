"""BFF thin shim binding SchedulerPrincipalClient and 503 detail to water_planning_core."""

from __future__ import annotations

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from water_planning_core.api.auth import (
    NoStoreAPIRoute,
    build_service_auth_dependencies,
    extract_bearer_credential,
    load_operator_principal,
    load_principal_for_role,
    require_graphql_role,
    require_non_empty_bearer,
)

from ..clients.scheduler_principal_client import SchedulerPrincipalClient

security = HTTPBearer(auto_error=False)


def get_bearer_token(
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
) -> str:
    """Extract a non-empty Bearer credential (single shared FastAPI override key)."""
    return require_non_empty_bearer(credentials)


_AUTH_DEPS = build_service_auth_dependencies(
    db_unavailable_detail="planning_depth_database_unavailable",
    principal_client_cls=lambda **kw: SchedulerPrincipalClient(**kw),
    security_scheme=security,
    bearer_dependency=get_bearer_token,
)

get_database_manager = _AUTH_DEPS.get_database_manager
get_scheduler_principal_client = _AUTH_DEPS.get_scheduler_principal_client
get_bearer_credential = _AUTH_DEPS.get_bearer_credential
require_principal_role = _AUTH_DEPS.require_principal_role
require_operator_principal = _AUTH_DEPS.require_operator_principal
require_supervisor_principal = _AUTH_DEPS.require_supervisor_principal
require_admin_principal = _AUTH_DEPS.require_admin_principal

__all__ = [
    "NoStoreAPIRoute",
    "extract_bearer_credential",
    "get_bearer_credential",
    "get_bearer_token",
    "get_database_manager",
    "get_scheduler_principal_client",
    "load_operator_principal",
    "load_principal_for_role",
    "require_admin_principal",
    "require_graphql_role",
    "require_operator_principal",
    "require_principal_role",
    "require_supervisor_principal",
    "security",
]
