"""Configuration package for flow-monitoring (zero import-time Settings evaluation)."""

from __future__ import annotations

from .settings import Settings, get_settings

__all__ = ["Settings", "get_settings"]
