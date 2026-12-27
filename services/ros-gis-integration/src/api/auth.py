"""ROS-GIS thin shim binding SchedulerPrincipalClient and 503 detail to water_planning_core."""

from __future__ import annotations

from water_planning_core.api.auth import (
    NoStoreAPIRoute,
    build_service_auth_dependencies,
    load_principal_for_role,
    require_graphql_role,
)

from ..clients.scheduler_principal_client import SchedulerPrincipalClient

_AUTH_DEPS = build_service_auth_dependencies(
    db_unavailable_detail="ros_gis_database_unavailable",
    principal_client_cls=lambda **kw: SchedulerPrincipalClient(**kw),
)

security = _AUTH_DEPS.security
get_database_manager = _AUTH_DEPS.get_database_manager
get_scheduler_principal_client = _AUTH_DEPS.get_scheduler_principal_client
get_bearer_credential = _AUTH_DEPS.get_bearer_credential
require_principal_role = _AUTH_DEPS.require_principal_role
require_operator_principal = _AUTH_DEPS.require_operator_principal
require_supervisor_principal = _AUTH_DEPS.require_supervisor_principal
require_admin_principal = _AUTH_DEPS.require_admin_principal

__all__ = [
    "NoStoreAPIRoute",
    "get_bearer_credential",
    "get_database_manager",
    "get_scheduler_principal_client",
    "load_principal_for_role",
    "require_admin_principal",
    "require_graphql_role",
    "require_operator_principal",
    "require_principal_role",
    "require_supervisor_principal",
    "security",
]
