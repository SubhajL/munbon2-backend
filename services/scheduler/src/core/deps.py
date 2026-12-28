from typing import Any, AsyncGenerator, Dict, Optional

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import jwt
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import HTTPConnection

from ..runtime import resolve_active_settings, resolve_runtime
from .auth import (
    InvalidClaimsError,
    policy_from_settings,
    token_revocation_key,
    validate_access_token_claims,
)
from .config import Settings, get_settings
from .database import _get_default_session_factory
from .logger import get_logger
from .redis import RedisClient, get_redis as _get_redis

logger = get_logger(__name__)

# Security scheme
security = HTTPBearer()

# Role hierarchy: a higher role satisfies every lower requirement.
_ROLE_IMPLICATIONS = {
    "admin": {"admin", "supervisor", "operator", "field_team"},
    "supervisor": {"supervisor", "operator", "field_team"},
    "operator": {"operator", "field_team"},
    "field_team": {"field_team"},
    "super_admin": {"admin", "supervisor", "operator", "field_team"},
    "rid_admin": {"admin", "supervisor", "operator", "field_team"},
    "zone_manager": {"operator", "field_team"},
}


def expand_effective_roles(roles) -> set:
    """Expand held roles into every role they satisfy via the hierarchy."""
    effective: set = set()
    for role in roles:
        effective |= _ROLE_IMPLICATIONS.get(role, {role})
    return effective


def _active_settings(connection: Optional[HTTPConnection] = None) -> Settings:
    return resolve_active_settings(connection, module_globals=globals())


async def get_db(
    connection: HTTPConnection = None,  # type: ignore[assignment]
) -> AsyncGenerator[AsyncSession, None]:
    """Database dependency honoring runtime-bound session factory."""
    runtime = resolve_runtime(connection)
    session_factory = (
        runtime.active_session_factory()
        if runtime is not None
        else _get_default_session_factory()
    )
    async with session_factory() as session:
        try:
            yield session
        finally:
            await session.close()


async def get_redis(
    connection: HTTPConnection = None,  # type: ignore[assignment]
) -> RedisClient:
    """Redis dependency honoring runtime-bound Redis client."""
    runtime = resolve_runtime(connection)
    if runtime is not None and runtime.redis_client is not None:
        return runtime.redis_client
    return await _get_redis()


async def verify_token(
    token,
    *,
    settings_obj: Optional[Settings] = None,
) -> Optional[Dict]:
    """Verify a JWT and its claim shape, returning the raw payload or None."""
    active = settings_obj if settings_obj is not None else _active_settings()
    try:
        payload = jwt.decode(
            token,
            active.jwt_secret_key,
            algorithms=[active.jwt_algorithm],
            options={"require": ["exp"], "verify_aud": False},
            leeway=active.jwt_clock_skew_seconds,
        )
        validate_access_token_claims(payload, policy_from_settings(active))
        return payload
    except InvalidClaimsError:
        return None
    except jwt.InvalidTokenError:
        return None


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    redis: RedisClient = Depends(get_redis),
    connection: HTTPConnection = None,  # type: ignore[assignment]
) -> Dict:
    """Get the current authenticated user, fail-closed on the revocation store."""
    token = credentials.credentials

    payload = await verify_token(token, settings_obj=_active_settings(connection))
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        )

    if getattr(redis, "client", None) is None:
        logger.error(
            "revocation store is not connected; refusing the token (fail-closed)"
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="token revocation store is unavailable",
        )
    try:
        revoked = await _token_is_revoked(redis, token, payload)
    except Exception as error:  # noqa: BLE001 — any store error must fail closed
        logger.error(
            "revocation store lookup failed; refusing the token (fail-closed): {}",
            type(error).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="token revocation store is unavailable",
        )
    if revoked:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has been revoked",
        )

    return payload


async def _token_is_revoked(redis: RedisClient, token: str, payload: Dict) -> bool:
    """Dual-read the hardened hashed key AND the legacy raw-token key."""
    for key in (
        token_revocation_key(token, payload),
        f"token:blacklist:{token}",
    ):
        if await redis.exists(key):
            return True
    return False


async def get_current_active_user(
    current_user: Dict = Depends(get_current_user),
) -> Dict:
    """Get current active user"""
    if not current_user.get("is_active", True):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Inactive user"
        )
    return current_user


async def verify_websocket_token(
    token,
    redis: RedisClient,
    *,
    connection: Optional[HTTPConnection] = None,
) -> Optional[Dict]:
    """Verify token for WebSocket connections (fail-closed revocation)."""
    payload = await verify_token(token, settings_obj=_active_settings(connection))
    if not payload:
        return None
    if getattr(redis, "client", None) is None:
        return None
    try:
        if await _token_is_revoked(redis, token, payload):
            return None
    except Exception:  # noqa: BLE001 — a store outage denies the connection
        return None
    return payload


def require_strict_approval_policy(
    connection: HTTPConnection = None,  # type: ignore[assignment]
) -> None:
    """Fail closed when the active runtime is not running the strict claim policy."""
    if _active_settings(connection).jwt_claim_policy_mode != "strict":
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "approve-for-shadow requires the strict claim policy; the "
                "service is running in compat mode"
            ),
        )


class RoleChecker:
    """Role-based access control with a role hierarchy."""

    def __init__(self, allowed_roles) -> None:
        self.allowed_roles = set(allowed_roles)

    def __call__(
        self,
        connection: HTTPConnection = None,  # type: ignore[assignment]
        user: Dict = Depends(get_current_user),
    ) -> Dict:
        del connection
        roles = user.get("roles")
        if not isinstance(roles, list):
            roles = []
        roles = [role for role in roles if isinstance(role, str)]

        if roles and expand_effective_roles(roles) & self.allowed_roles:
            return user
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient permissions",
        )


require_admin = RoleChecker({"admin"})
require_operator = RoleChecker({"operator"})
require_supervisor = RoleChecker({"supervisor"})
require_field_team = RoleChecker({"field_team"})


def __getattr__(name: str) -> Any:
    if name == "settings":
        return get_settings()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
