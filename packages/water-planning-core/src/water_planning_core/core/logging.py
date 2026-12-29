"""Structured logging helpers decoupled from service settings."""

from __future__ import annotations

import logging
import sys

import structlog


_configured_state: tuple[str, str] | None = None


def setup_logging(*, log_level: str = "INFO", environment: str = "production") -> None:
    """Configure structured logging using explicit runtime settings."""
    global _configured_state
    normalized_level = log_level.upper()
    resolved_level = getattr(logging, normalized_level)
    state = (normalized_level, environment)

    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=resolved_level,
    )
    logging.getLogger().setLevel(resolved_level)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    if _configured_state == state:
        return

    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            structlog.stdlib.add_logger_name,
            structlog.stdlib.add_log_level,
            structlog.stdlib.PositionalArgumentsFormatter(),
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.UnicodeDecoder(),
            structlog.processors.dict_tracebacks,
            structlog.dev.ConsoleRenderer()
            if environment == "development"
            else structlog.processors.JSONRenderer(),
        ],
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )
    _configured_state = state


def get_logger(
    name: str,
    *,
    log_level: str | None = None,
    environment: str | None = None,
):
    """Get a structured logger instance without importing service config."""
    if log_level is not None or environment is not None:
        base_level, base_env = _configured_state or ("INFO", "production")
        setup_logging(
            log_level=log_level if log_level is not None else base_level,
            environment=environment if environment is not None else base_env,
        )
    elif _configured_state is None:
        setup_logging()
    return structlog.get_logger(name)
