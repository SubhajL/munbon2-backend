"""Shared FastAPI auth helpers for Munbon water-planning services."""

from .auth import (
    GraphQLAuthorizationError,
    NoStoreAPIRoute,
    ServiceAuthDependencies,
    build_service_auth_dependencies,
    extract_bearer_credential,
    load_operator_principal,
    load_principal_for_role,
    require_graphql_role,
)

from .http_metrics import (
    ALLOWED_HTTP_METHODS,
    HttpMetricsMiddleware,
    classify_http_status,
    normalize_http_labels,
)

__all__ = [
    "ALLOWED_HTTP_METHODS",
    "GraphQLAuthorizationError",
    "HttpMetricsMiddleware",
    "NoStoreAPIRoute",
    "ServiceAuthDependencies",
    "build_service_auth_dependencies",
    "classify_http_status",
    "extract_bearer_credential",
    "load_operator_principal",
    "load_principal_for_role",
    "normalize_http_labels",
    "require_graphql_role",
]
