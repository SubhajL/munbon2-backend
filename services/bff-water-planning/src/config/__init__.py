"""Config exports with zero import-time Settings() evaluation."""

from __future__ import annotations

from typing import Any

from .settings import Settings, get_settings, validate_bff_legacy_sync_url

__all__ = ["Settings", "get_settings", "validate_bff_legacy_sync_url"]


def __getattr__(name: str) -> Any:
    if name == "settings":
        return get_settings()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
