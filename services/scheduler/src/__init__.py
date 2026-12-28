"""Offline-installable domain package root for munbon_canal.scheduler."""

from __future__ import annotations

__all__ = ["SchedulerHttpClients", "SchedulerRuntime", "create_app"]


def __getattr__(name: str):
    if name == "create_app":
        from .app_factory import create_app

        return create_app
    if name in ("SchedulerHttpClients", "SchedulerRuntime"):
        from . import runtime

        return getattr(runtime, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
