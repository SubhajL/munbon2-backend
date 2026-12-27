"""Lightweight lazy API package exports (zero eager schema construction)."""

from __future__ import annotations

from typing import Any

__all__ = ["schema"]


def __getattr__(name: str) -> Any:
    if name == "schema":
        from .schema import schema

        return schema
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
