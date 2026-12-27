"""Fail-closed HTTP client resolving Bearer credentials via Scheduler."""

from __future__ import annotations

from typing import Any, Callable, Optional

import httpx
from pydantic import ValidationError

from ..schemas.auth import EffectivePrincipalProjection


class SchedulerPrincipalError(RuntimeError):
    """Base error raised while resolving an effective principal from Scheduler."""


class SchedulerPrincipalAuthError(SchedulerPrincipalError):
    """Authentication or authorization rejection from Scheduler (401/403)."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class SchedulerPrincipalUnavailableError(SchedulerPrincipalError):
    """Scheduler principal endpoint is unreachable or returning 503."""


class SchedulerPrincipalContractError(SchedulerPrincipalError):
    """Scheduler principal endpoint returned an unexpected status or payload."""


class SchedulerPrincipalClient:
    """Fail-closed HTTP client resolving Bearer credentials via Scheduler."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        *,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        http_client: Optional[httpx.AsyncClient] = None,
        settings_getter: Optional[Callable[[], Any]] = None,
        httpx_module_getter: Optional[Callable[[], Any]] = None,
    ) -> None:
        self._httpx_module_getter = httpx_module_getter or (lambda: httpx)
        resolved_base_url = base_url
        if resolved_base_url is None and callable(settings_getter):
            resolved_base_url = settings_getter().scheduler_url
        if not resolved_base_url:
            raise ValueError("SchedulerPrincipalClient requires base_url or settings_getter")

        self.base_url = resolved_base_url.rstrip("/")
        self._transport = transport
        self._http_client = http_client
        http_mod = self._httpx_module_getter()
        self._timeout = http_mod.Timeout(10.0, connect=3.0)

    async def load_effective_principal(
        self, bearer_credential: str
    ) -> EffectivePrincipalProjection:
        """Resolve an effective principal projection for a Bearer credential."""
        url = f"{self.base_url}/api/v1/auth/principal"
        headers = {"Authorization": f"Bearer {bearer_credential}"}
        http_mod = self._httpx_module_getter()
        try:
            if self._http_client is not None:
                response = await self._http_client.get(
                    url,
                    headers=headers,
                    timeout=self._timeout,
                )
            else:
                async with http_mod.AsyncClient(
                    timeout=self._timeout,
                    transport=self._transport,
                ) as client:
                    response = await client.get(url, headers=headers)
        except http_mod.HTTPError as exc:
            raise SchedulerPrincipalUnavailableError(
                "scheduler principal is unavailable"
            ) from exc

        if response.status_code == 200:
            try:
                return EffectivePrincipalProjection.model_validate(response.json())
            except (ValueError, ValidationError) as exc:
                raise SchedulerPrincipalContractError(
                    "scheduler principal response is invalid"
                ) from exc
        if response.status_code in (401, 403):
            raise SchedulerPrincipalAuthError(
                response.status_code,
                _safe_detail(response),
            )
        if response.status_code == 503:
            raise SchedulerPrincipalUnavailableError(
                "scheduler principal is unavailable"
            )
        raise SchedulerPrincipalContractError(
            "scheduler principal returned an unexpected status"
        )


_ALLOWED_AUTH_DETAILS = frozenset(
    {
        "Not authenticated",
        "Invalid token",
        "Token expired",
        "Token revoked",
        "Insufficient permissions",
        "Role revoked",
        "authentication failed",
    }
)


def _safe_detail(response: httpx.Response) -> str:
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    if isinstance(detail, str) and detail.strip() in _ALLOWED_AUTH_DETAILS:
        return detail.strip()
    return "authentication failed"
