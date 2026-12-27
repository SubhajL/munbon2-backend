"""Qualified ROS-GIS domain package with zero import-time side effects."""

from __future__ import annotations

from typing import Any

__all__ = ["RosGisHttpClients", "RosGisRuntime", "create_app"]


def __getattr__(name: str) -> Any:
    if name == "create_app":
        from .app_factory import create_app

        return create_app
    if name in ("RosGisHttpClients", "RosGisRuntime"):
        from . import runtime as _rt

        return getattr(_rt, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
