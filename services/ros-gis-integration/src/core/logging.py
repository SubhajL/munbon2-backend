"""Service logging shim delegating to water_planning_core.core.logging."""

from config import settings
from water_planning_core.core import logging as _core_logging


def setup_logging() -> None:
    """Configure structured logging using this service's settings."""
    _core_logging.setup_logging(
        log_level=settings.log_level,
        environment=settings.environment,
    )


def get_logger(name: str):
    """Get a structured logger configured from this service's settings."""
    return _core_logging.get_logger(
        name,
        log_level=settings.log_level,
        environment=settings.environment,
    )


__all__ = ["get_logger", "setup_logging"]
