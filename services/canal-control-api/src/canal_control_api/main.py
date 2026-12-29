"""Lazy side-effect-free ASGI entrypoint for ``canal-control-api``.

Run with either:
  uvicorn canal_control_api.main:create_runtime_app --factory
  uvicorn canal_control_api.main:app
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi import FastAPI

_cached_app: FastAPI | None = None


def create_runtime_app(
    environ: Mapping[str, str] | None = None,
    *,
    configure_logging: bool = True,
) -> FastAPI:
    """Build a fresh composed FastAPI app from explicit mapping or ``os.environ``."""
    from .app_factory import create_app
    from .settings import CanalMonolithSettings

    settings = CanalMonolithSettings.from_env(environ)
    return create_app(settings, configure_logging=configure_logging)


def get_app() -> FastAPI:
    """Return the lazily created default ASGI application instance."""
    global _cached_app
    if _cached_app is None:
        _cached_app = create_runtime_app()
    return _cached_app


def reset_app_cache() -> None:
    """Clear the cached lazy default ASGI app (primarily for tests)."""
    global _cached_app
    _cached_app = None


def __getattr__(name: str) -> Any:
    if name == "app":
        return get_app()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["create_runtime_app", "get_app", "reset_app_cache"]
