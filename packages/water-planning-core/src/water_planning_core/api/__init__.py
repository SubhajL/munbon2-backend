"""Shared FastAPI auth helpers for Munbon water-planning services."""

from .auth import (
    NoStoreAPIRoute,
    ServiceAuthDependencies,
    build_service_auth_dependencies,
    extract_bearer_credential,
    load_operator_principal,
    load_principal_for_role,
    require_graphql_role,
)

__all__ = [
    "NoStoreAPIRoute",
    "ServiceAuthDependencies",
    "build_service_auth_dependencies",
    "extract_bearer_credential",
    "load_operator_principal",
    "load_principal_for_role",
    "require_graphql_role",
]
