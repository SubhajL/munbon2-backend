"""Shared HTTP config for the SCADA machine-boundary clients (validation + readback).

Defines the host-only base-URL guard and the request timeout ONCE so the two clients cannot
drift (root CLAUDE.md: don't fork), and so neither has to import the other's privates.
"""

from __future__ import annotations

from urllib.parse import urlparse

import httpx

SCADA_TIMEOUT = httpx.Timeout(30.0, connect=5.0)


def require_hostonly_http_base_url(base_url: str, service_name: str) -> str:
    """Return an absolute host-only HTTP URL for a fixed-path service client."""
    if (
        not isinstance(base_url, str)
        or not base_url
        or any(ch.isspace() or ord(ch) < 32 or 0x7F <= ord(ch) <= 0x9F for ch in base_url)
    ):
        raise ValueError(f"{service_name} base URL must be an absolute http(s) URL")
    if any(ch in base_url for ch in ("?", "#", ";", "\\")):
        raise ValueError(
            f"{service_name} base URL must carry no query, fragment, params, or backslash"
        )
    if base_url.endswith("//"):
        raise ValueError(
            f"{service_name} base URL must carry no path; the client "
            "appends only its fixed endpoint path"
        )
    trimmed = base_url[:-1] if base_url.endswith("/") else base_url
    detached: ValueError | None = None
    parsed = None
    try:
        parsed = urlparse(trimmed)
    except ValueError:
        detached = ValueError(f"{service_name} base URL is invalid")
    if detached is not None:
        raise detached
    assert parsed is not None
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError(
            f"{service_name} base URL must not embed userinfo (credentials)"
        )
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
        raise ValueError(f"{service_name} base URL must be an absolute http(s) URL")
    if parsed.path not in ("", "/") or parsed.params:
        raise ValueError(
            f"{service_name} base URL must carry no path; the client "
            "appends only its fixed endpoint path"
        )
    if parsed.query or parsed.fragment:
        raise ValueError(f"{service_name} base URL must carry no query or fragment")
    if "%" in parsed.hostname:
        if not (parsed.netloc.startswith("[") and "%25" in parsed.hostname and "%00" not in parsed.hostname.lower()):
            raise ValueError(f"{service_name} base URL is invalid")
    if parsed.netloc.endswith(":"):
        raise ValueError(f"{service_name} base URL has an invalid port")
    port: int | None = None
    try:
        port = parsed.port
    except ValueError:
        detached = ValueError(f"{service_name} base URL has an invalid port")
    if detached is not None:
        raise detached
    if port is not None and not (1 <= port <= 65535):
        raise ValueError(f"{service_name} base URL port must be between 1 and 65535")
    try:
        httpx.URL(trimmed)
    except httpx.InvalidURL:
        detached = ValueError(f"{service_name} base URL is invalid")
    if detached is not None:
        raise detached
    return trimmed


def require_hostonly_base_url(base_url: str) -> str:
    """Backwards-compatible SCADA-specific name used by machine clients."""
    return require_hostonly_http_base_url(base_url, "SCADA")
