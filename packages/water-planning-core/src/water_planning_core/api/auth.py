"""Service-isolated FastAPI & GraphQL auth dependency builders."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Awaitable, Callable, Optional

from fastapi import Depends, HTTPException, Request, status
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import HTTPConnection
from starlette.responses import Response

from ..clients.scheduler_principal_client import (
    SchedulerPrincipalAuthError,
    SchedulerPrincipalClient,
    SchedulerPrincipalContractError,
    SchedulerPrincipalUnavailableError,
)
from ..schemas.auth import EffectivePrincipalProjection, EffectiveRole


class NoStoreAPIRoute(APIRoute):
    """Route class attaching Cache-Control: no-store to both normal and error responses."""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        route_handler = super().get_route_handler()

        async def no_store_route_handler(request: Request) -> Response:
            try:
                response = await route_handler(request)
            except RequestValidationError as exc:
                response = await request_validation_exception_handler(request, exc)
            except StarletteHTTPException as exc:
                headers = dict(exc.headers or {})
                headers["Cache-Control"] = "no-store"
                raise HTTPException(
                    status_code=exc.status_code,
                    detail=exc.detail,
                    headers=headers,
                ) from exc
            response.headers["Cache-Control"] = "no-store"
            return response

        return no_store_route_handler


def extract_bearer_credential(header_value: Optional[str]) -> Optional[str]:
    """Parse a Bearer credential from an Authorization header value."""
    if not isinstance(header_value, str):
        return None
    parts = header_value.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    credential = parts[1].strip()
    return credential or None


async def load_principal_for_role(
    bearer_credential: str,
    client: SchedulerPrincipalClient,
    required_role: EffectiveRole,
) -> EffectivePrincipalProjection:
    """Resolve and verify an effective principal via Scheduler and enforce role."""
    try:
        principal = await client.load_effective_principal(bearer_credential)
    except SchedulerPrincipalAuthError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail=exc.detail,
        ) from exc
    except SchedulerPrincipalUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="scheduler_principal_unavailable",
        ) from exc
    except SchedulerPrincipalContractError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="scheduler_principal_contract_error",
        ) from exc
    if required_role not in principal.effective_roles:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient permissions",
        )
    return principal


async def load_operator_principal(
    bearer_credential: str,
    client: SchedulerPrincipalClient,
) -> EffectivePrincipalProjection:
    """Resolve and verify a principal holding the operator role."""
    return await load_principal_for_role(bearer_credential, client, "operator")


_TRUSTED_GRAPHQL_AUTH_MESSAGES = frozenset(
    {"Not authenticated", "Insufficient permissions"}
)


class GraphQLAuthorizationError(PermissionError):
    """Trusted-origin RBAC error raised exclusively by require_graphql_role."""

    def __init__(self, message: str) -> None:
        if message not in _TRUSTED_GRAPHQL_AUTH_MESSAGES:
            raise ValueError("Unsupported GraphQL authorization error message")
        super().__init__(message)


def require_graphql_role(
    info,
    required_role: EffectiveRole,
) -> EffectivePrincipalProjection:
    """Enforce RBAC inside GraphQL resolvers using the authenticated context principal."""
    principal = getattr(info.context, "principal", None)
    if principal is None:
        raise GraphQLAuthorizationError("Not authenticated")
    if required_role not in principal.effective_roles:
        raise GraphQLAuthorizationError("Insufficient permissions")
    return principal


@dataclass(frozen=True)
class ServiceAuthDependencies:
    """Per-service FastAPI dependency callables with isolated override keys."""

    security: HTTPBearer
    get_database_manager: Callable[[HTTPConnection], object]
    get_scheduler_principal_client: Callable[[HTTPConnection], SchedulerPrincipalClient]
    get_bearer_credential: Callable[..., str]
    require_principal_role: Callable[[EffectiveRole], Callable[..., Awaitable[EffectivePrincipalProjection]]]
    require_operator_principal: Callable[..., Awaitable[EffectivePrincipalProjection]]
    require_supervisor_principal: Callable[..., Awaitable[EffectivePrincipalProjection]]
    require_admin_principal: Callable[..., Awaitable[EffectivePrincipalProjection]]


def require_non_empty_bearer(
    credentials: Optional[HTTPAuthorizationCredentials],
) -> str:
    """Extract a non-empty Bearer credential or fail closed with 401."""
    if credentials is None or not credentials.credentials.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
        )
    return credentials.credentials.strip()


def build_service_auth_dependencies(
    *,
    db_unavailable_detail: str,
    principal_client_cls: Callable[..., SchedulerPrincipalClient] = SchedulerPrincipalClient,
    security_scheme: Optional[HTTPBearer] = None,
    bearer_dependency: Optional[Callable[..., str]] = None,
) -> ServiceAuthDependencies:
    """Create isolated FastAPI auth dependencies bound to one service's overrides."""
    security = security_scheme if security_scheme is not None else HTTPBearer(auto_error=False)

    def get_database_manager(connection: HTTPConnection):
        """Return the lifespan-owned DatabaseManager or fail closed with 503."""
        manager = getattr(connection.app.state, "db_manager", None)
        if manager is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=db_unavailable_detail,
            )
        return manager

    def get_scheduler_principal_client(
        connection: HTTPConnection,
    ) -> SchedulerPrincipalClient:
        """Build a SchedulerPrincipalClient sharing app.state.http_client when present."""
        active_settings_getter = getattr(connection.app.state, "settings_getter", None)
        base_url = (
            active_settings_getter().scheduler_url
            if callable(active_settings_getter)
            else None
        )
        return principal_client_cls(
            base_url=base_url,
            http_client=getattr(connection.app.state, "http_client", None),
        )

    def get_bearer_credential(
        credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    ) -> str:
        """Extract a non-empty Bearer credential or fail closed with 401."""
        return require_non_empty_bearer(credentials)

    active_bearer = bearer_dependency if bearer_dependency is not None else get_bearer_credential

    def require_principal_role(required_role: EffectiveRole):
        """Create a FastAPI dependency enforcing Scheduler-validated RBAC for a role."""

        async def _require_role(
            bearer_credential: str = Depends(active_bearer),
            client: SchedulerPrincipalClient = Depends(get_scheduler_principal_client),
        ) -> EffectivePrincipalProjection:
            return await load_principal_for_role(bearer_credential, client, required_role)

        return _require_role

    return ServiceAuthDependencies(
        security=security,
        get_database_manager=get_database_manager,
        get_scheduler_principal_client=get_scheduler_principal_client,
        get_bearer_credential=active_bearer,
        require_principal_role=require_principal_role,
        require_operator_principal=require_principal_role("operator"),
        require_supervisor_principal=require_principal_role("supervisor"),
        require_admin_principal=require_principal_role("admin"),
    )


__all__ = [
    "NoStoreAPIRoute",
    "ServiceAuthDependencies",
    "build_service_auth_dependencies",
    "extract_bearer_credential",
    "load_operator_principal",
    "load_principal_for_role",
    "require_graphql_role",
    "require_non_empty_bearer",
]
