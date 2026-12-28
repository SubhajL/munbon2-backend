"""Service-to-service internal authentication for flow-monitoring."""

from __future__ import annotations

import hmac
from typing import Optional

from fastapi import HTTPException, Request, Response
from pydantic import SecretStr

from ..config.settings import get_settings

_FLOW_INTERNAL_HEADER = "X-Munbon-Internal-Token"
_NO_STORE_HEADERS = {"Cache-Control": "no-store"}
_UNSET = object()


def _extract_secret(value: object) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, SecretStr):
        raw = value.get_secret_value()
    elif isinstance(value, str):
        raw = value
    else:
        return None
    stripped = raw.strip()
    return stripped or None


def _resolve_expected_auth(request: Request) -> Optional[str]:
    if getattr(request.app.state, "isolated_runtime", False):
        return _extract_secret(
            getattr(request.app.state, "flow_monitoring_internal_auth", None)
        )
    state_value = getattr(request.app.state, "flow_monitoring_internal_auth", _UNSET)
    if state_value is not _UNSET:
        return _extract_secret(state_value)
    return _extract_secret(get_settings().flow_monitoring_internal_auth)


def require_flow_internal_auth(request: Request, response: Response) -> None:
    """Fail-closed constant-time check for X-Munbon-Internal-Token."""
    expected = _resolve_expected_auth(request)
    if expected is None:
        raise HTTPException(
            status_code=503,
            detail="Flow monitoring internal authentication is not configured",
            headers=_NO_STORE_HEADERS,
        )
    presented = request.headers.get(_FLOW_INTERNAL_HEADER)
    if (
        not isinstance(presented, str)
        or not presented
        or not hmac.compare_digest(presented.encode("utf-8"), expected.encode("utf-8"))
    ):
        raise HTTPException(
            status_code=403,
            detail="Forbidden",
            headers=_NO_STORE_HEADERS,
        )
    response.headers["Cache-Control"] = "no-store"
