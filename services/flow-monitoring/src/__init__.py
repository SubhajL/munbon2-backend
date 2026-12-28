"""Qualified Flow Monitoring domain package with zero import-time side effects."""

from __future__ import annotations

from typing import Any

__all__ = ["FlowRuntime", "create_app"]


def __getattr__(name: str) -> Any:
    if name == "create_app":
        from .app_factory import create_app

        return create_app
    if name == "FlowRuntime":
        from .runtime import FlowRuntime

        return FlowRuntime
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
