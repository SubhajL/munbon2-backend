"""Self-contained PostgreSQL/TimescaleDB DSN parser for asyncpg (no secret echo)."""

from __future__ import annotations

import math
import ssl
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

_ALLOWED_QUERY_KEYS = frozenset(
    {
        "sslmode",
        "sslrootcert",
        "sslcert",
        "sslkey",
        "application_name",
        "connect_timeout",
        "options",
    }
)
_SUPPORTED_SSLMODES = frozenset(
    {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}
)
_CERT_QUERY_KEYS = ("sslrootcert", "sslcert", "sslkey")


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _single_param(params: dict[str, list[str]], key: str) -> str:
    values = params[key]
    if len(values) != 1 or not values[0]:
        raise ValueError("PostgreSQL DSN query parameter must be single-valued")
    return values[0]


def _build_ssl_arg(params: dict[str, list[str]]) -> Any | None:
    has_cert_params = any(k in params for k in _CERT_QUERY_KEYS)
    if "sslmode" not in params:
        if has_cert_params:
            raise ValueError("SSL certificate parameters require explicit sslmode")
        return None
    sslmode = _single_param(params, "sslmode").lower()
    if sslmode not in _SUPPORTED_SSLMODES:
        raise ValueError("Unsupported PostgreSQL sslmode")
    if sslmode in ("disable", "allow", "prefer", "require"):
        if has_cert_params:
            raise ValueError(
                "SSL certificate parameters require sslmode verify-ca or verify-full"
            )
        return sslmode
    if not has_cert_params:
        # Delegate verify-ca / verify-full directly to asyncpg so PGSSLROOTCERT
        # (and ~/.postgresql/root.crt) is honored consistently across monolith domains.
        return sslmode
    rootcert = _single_param(params, "sslrootcert") if "sslrootcert" in params else None
    certfile = _single_param(params, "sslcert") if "sslcert" in params else None
    keyfile = _single_param(params, "sslkey") if "sslkey" in params else None
    if bool(certfile) != bool(keyfile):
        raise ValueError("sslcert and sslkey must both be provided together")
    try:
        ctx = ssl.create_default_context(cafile=rootcert)
        ctx.check_hostname = sslmode == "verify-full"
        if certfile and keyfile:
            ctx.load_cert_chain(certfile=certfile, keyfile=keyfile)
    except (OSError, ssl.SSLError, ValueError):
        raise ValueError("Invalid PostgreSQL SSL configuration") from None
    return ctx


def parse_asyncpg_dsn_kwargs(url: str) -> dict[str, Any]:
    """Parse a PostgreSQL URL into safe asyncpg.connect/create_pool kwargs.

    Never includes credentials, hostnames, query names, or the raw DSN in raised errors.
    """
    if not isinstance(url, str):
        raise ValueError("PostgreSQL URL must be a non-empty string")
    if _has_control_chars(url):
        raise ValueError("PostgreSQL URL contains invalid control characters")
    stripped = url.strip()
    if not stripped:
        raise ValueError("PostgreSQL URL must be a non-empty string")
    try:
        parsed = urlsplit(stripped)
        port = parsed.port
    except ValueError:
        raise ValueError("Malformed PostgreSQL URL") from None
    if parsed.fragment or "#" in stripped:
        raise ValueError("PostgreSQL URL must not include a fragment")
    _, _, rest = stripped.partition("://")
    authority = rest.split("/", 1)[0]
    hostport = authority.rsplit("@", 1)[-1]
    if hostport.endswith(":"):
        raise ValueError("PostgreSQL URL port must be in 1..65535")
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("PostgreSQL URL port must be in 1..65535")
    if parsed.scheme not in ("postgres", "postgresql"):
        raise ValueError("PostgreSQL URL must use postgres:// or postgresql://")
    user = unquote(parsed.username) if parsed.username is not None else ""
    raw_pw = unquote(parsed.password) if parsed.password is not None else None
    host = parsed.hostname or ""
    database = unquote(parsed.path.lstrip("/"))
    if not user or not host or not database:
        raise ValueError("PostgreSQL URL must include user, host, and database")
    if (
        _has_control_chars(user)
        or (raw_pw is not None and _has_control_chars(raw_pw))
        or _has_control_chars(host)
        or _has_control_chars(unquote(host))
        or _has_control_chars(database)
    ):
        raise ValueError("PostgreSQL URL contains invalid control characters")

    kwargs: dict[str, Any] = dict(
        [
            ("user", user),
            ("password", raw_pw),
            ("host", host),
            ("database", database),
        ]
    )
    if port is not None:
        kwargs["port"] = port

    params = parse_qs(parsed.query, keep_blank_values=True)
    for key, vals in params.items():
        if _has_control_chars(key) or any(_has_control_chars(v) for v in vals):
            raise ValueError("PostgreSQL DSN query parameter contains invalid control characters")
    if set(params.keys()) - _ALLOWED_QUERY_KEYS:
        raise ValueError("Unsupported PostgreSQL DSN query parameter")

    ssl_arg = _build_ssl_arg(params)
    if ssl_arg is not None:
        kwargs["ssl"] = ssl_arg

    server_settings: dict[str, str] = {}
    if "application_name" in params:
        server_settings["application_name"] = _single_param(params, "application_name")
    if "options" in params:
        server_settings["options"] = _single_param(params, "options")
    if server_settings:
        kwargs["server_settings"] = server_settings

    if "connect_timeout" in params:
        raw_timeout = _single_param(params, "connect_timeout")
        try:
            timeout_val = float(raw_timeout)
        except ValueError:
            raise ValueError("PostgreSQL connect_timeout must be numeric") from None
        if not math.isfinite(timeout_val) or timeout_val <= 0:
            raise ValueError("PostgreSQL connect_timeout must be finite and positive")
        kwargs["timeout"] = timeout_val

    return kwargs


__all__ = ["parse_asyncpg_dsn_kwargs"]
