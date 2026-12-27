"""Canonical secret-strength validation shared across Munbon Python services.

Extracted from ``services/scheduler/src/core/config.py`` so the canal modular
monolith and standalone services share a single validator implementation.
"""

from __future__ import annotations

_WEAK_JWT_SECRET_DENYLIST = frozenset(
    {
        "change-me",
        "changeme",
        "secret",
        "password",
        "dev",
        "development",
        "test",
        "testing",
        "default",
        "jwt-secret",
        "your-secret-key",
    }
)


def assert_strong_secret(v: str, field: str) -> str:
    """Fail closed on a weak signing secret so no live token is ever signed with a guessable key."""
    if not isinstance(v, str) or not v.strip():
        raise ValueError(f"{field} must be a non-blank secret")
    if len(v.encode("utf-8")) < 32:
        raise ValueError(f"{field} must be at least 32 bytes of entropy")
    if v.strip().lower() in _WEAK_JWT_SECRET_DENYLIST:
        raise ValueError(f"{field} is a well-known weak/default value")
    # Reject a short unit repeated to reach the length (e.g. "ab"*16), guessable despite >=32B.
    n = len(v)
    for period in range(1, n // 4 + 1):
        if n % period == 0 and v == v[:period] * (n // period):
            raise ValueError(f"{field} must not be a short repeated pattern")
    if len(set(v)) < 5:
        raise ValueError(f"{field} has too little character diversity")
    return v


__all__ = ["assert_strong_secret"]
