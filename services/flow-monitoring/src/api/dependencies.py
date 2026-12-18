"""Shared FastAPI dependencies for lifespan-managed resources."""

from __future__ import annotations

from fastapi import HTTPException, Request

from db.connections import DatabaseManager


def get_db_manager(request: Request) -> DatabaseManager:
    """Return the lifespan-managed DatabaseManager, or 503 if uninitialized."""
    manager = getattr(request.app.state, "db_manager", None)
    if manager is None:
        raise HTTPException(status_code=503, detail="Database manager not initialized")
    return manager
