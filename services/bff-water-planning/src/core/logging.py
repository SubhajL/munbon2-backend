"""Service logging helpers with zero import-time global handler mutation."""

from __future__ import annotations

from typing import Any

import structlog
from water_planning_core.core import logging as _core_logging


def _get_settings() -> Any:
    from ..config import get_settings

    return get_settings()


def setup_logging() -> None:
    """Configure structured logging explicitly using active service settings."""
    cfg = globals()["settings"] if "settings" in globals() else _get_settings()
    _core_logging.setup_logging(
        log_level=cfg.log_level,
        environment=cfg.environment,
    )


def get_logger(name: str):
    """Return a structured logger without mutating process-global handlers at import."""
    return structlog.get_logger(name)


def __getattr__(name: str) -> Any:
    if name == "settings":
        return _get_settings()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["get_logger", "setup_logging"]
