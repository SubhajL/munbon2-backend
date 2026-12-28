"""Shared FastAPI dependencies for lifespan-managed resources."""

from __future__ import annotations

from typing import Optional

from fastapi import HTTPException, Request

from ..core.metrics import FlowMetrics, get_default_metrics
from ..db.connections import DatabaseManager


def get_db_manager(request: Request) -> DatabaseManager:
    """Return the lifespan-managed DatabaseManager, or 503 if uninitialized."""
    manager = getattr(request.app.state, "db_manager", None)
    if manager is None:
        raise HTTPException(status_code=503, detail="Database manager not initialized")
    return manager


def resolve_request_metrics(request: Optional[Request]) -> FlowMetrics:
    """Return the active runtime's isolated FlowMetrics, or lazy standalone default."""
    if request is not None:
        is_isolated = bool(getattr(request.app.state, "isolated_runtime", False))
        runtime = getattr(request.app.state, "runtime", None)
        metrics = getattr(runtime, "metrics", None)
        if metrics is not None:
            return metrics
        if is_isolated:
            raise HTTPException(
                status_code=503, detail="Metrics registry not initialized"
            )
    return get_default_metrics()
