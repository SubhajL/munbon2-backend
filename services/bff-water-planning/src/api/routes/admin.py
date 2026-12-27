"""Admin API Routes (namespace-guarded cache invalidation, app-scoped fallback)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse

from ...core import get_logger
from ...services import QueryOptimizer, get_cache_manager
from ..auth import (
    NoStoreAPIRoute,
    get_database_manager,
    require_admin_principal,
)

logger = get_logger(__name__)
router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    route_class=NoStoreAPIRoute,
    dependencies=[Depends(require_admin_principal)],
)

_ALLOWED_CACHE_NAMESPACES = frozenset(
    {
        "section_data",
        "water_demands",
        "delivery_paths",
        "gate_mappings",
        "weather_forecast",
        "crop_calendar",
        "spatial_data",
        "aggregated_demands",
        "performance_metrics",
        "test",
    }
)


_DEFAULT_GET_CACHE_MANAGER = get_cache_manager


async def _resolve_cache_manager(request: Request | None = None, *, ensure_connected: bool = False):
    if get_cache_manager is not _DEFAULT_GET_CACHE_MANAGER:
        return await get_cache_manager()
    if request is not None:
        state_cache = getattr(request.app.state, "cache_manager", None)
        if state_cache is not None:
            if (
                ensure_connected
                and not getattr(state_cache, "_connected", False)
                and callable(getattr(state_cache, "connect", None))
            ):
                try:
                    await state_cache.connect()
                except Exception as exc:
                    logger.error(
                        "Failed to connect cache manager", error_type=type(exc).__name__
                    )
            return state_cache
    return await get_cache_manager()


@router.get("/cache/stats")
async def get_cache_statistics(request: Request) -> Dict[str, Any]:
    try:
        cache = await _resolve_cache_manager(request, ensure_connected=True)
        if not getattr(cache, "_connected", False):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Cache service unavailable",
            )
        stats = await cache.get_cache_stats()
        if isinstance(stats, dict) and stats.get("status") in ("disconnected", "error"):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Cache service unavailable",
            )
        return {
            "status": "success",
            "data": stats,
            "timestamp": datetime.utcnow().isoformat(),
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to get cache stats", error_type=type(e).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Cache service unavailable",
        )


@router.post("/cache/clear/{namespace}")
async def clear_cache_namespace(
    namespace: str, request: Request
) -> Dict[str, Any]:
    if namespace not in _ALLOWED_CACHE_NAMESPACES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid cache namespace",
        )
    try:
        cache = await _resolve_cache_manager(request, ensure_connected=True)
        if not getattr(cache, "_connected", False):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Cache service unavailable",
            )
        import inspect

        sig = inspect.signature(cache.delete_pattern)
        if "raise_on_error" in sig.parameters:
            deleted = await cache.delete_pattern(f"{namespace}:*", raise_on_error=True)
        else:
            deleted = await cache.delete_pattern(f"{namespace}:*")
        return {
            "status": "success",
            "namespace": namespace,
            "deleted_keys": deleted,
            "timestamp": datetime.utcnow().isoformat(),
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            "Failed to clear cache",
            error_type=type(e).__name__,
            namespace=namespace,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Cache service unavailable",
        )


@router.post("/cache/invalidate/zone/{zone}")
async def invalidate_zone_cache(zone: int, request: Request) -> Dict[str, Any]:
    try:
        cache = await _resolve_cache_manager(request, ensure_connected=True)
        if not getattr(cache, "_connected", False):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Cache service unavailable",
            )
        await cache.invalidate_zone_cache(zone)
        return {
            "status": "success",
            "zone": zone,
            "message": f"Cache invalidated for zone {zone}",
            "timestamp": datetime.utcnow().isoformat(),
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            "Failed to invalidate zone cache",
            error_type=type(e).__name__,
            zone=zone,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to invalidate zone cache",
        )


@router.get("/query/stats")
async def get_query_statistics(
    request: Request,
    database_manager=Depends(get_database_manager),
) -> Dict[str, Any]:
    try:
        cache = await _resolve_cache_manager(request)
        optimizer = QueryOptimizer(
            db_manager=database_manager,
            cache=cache,
            cache_factory=lambda: cache,
        )
        stats = await optimizer.analyze_query_performance()
        return {
            "status": "success",
            "data": stats,
            "timestamp": datetime.utcnow().isoformat(),
        }
    except Exception as e:
        logger.error("Failed to get query stats", error_type=type(e).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve query statistics",
        )


@router.post("/optimize/indexes")
async def optimize_database_indexes() -> Dict[str, Any]:
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail="Runtime index optimization DDL is disabled; apply indexes via migrations",
    )


@router.get("/health/detailed")
async def get_detailed_health(
    request: Request,
    database_manager=Depends(get_database_manager),
) -> Dict[str, Any]:
    try:
        cache = await _resolve_cache_manager(request)
        cache_connected = bool(getattr(cache, "_connected", False))
        cache_stats = await cache.get_cache_stats() if cache_connected else None

        db_healthy = True
        try:
            async with database_manager.get_connection() as conn:
                await conn.fetchval("SELECT 1")
        except Exception as db_exc:
            logger.error(
                "Detailed health DB check failed", error_type=type(db_exc).__name__
            )
            db_healthy = False

        healthy = cache_connected and db_healthy
        payload = {
            "status": "healthy" if healthy else "unhealthy",
            "components": {
                "cache": {
                    "status": "connected" if cache_connected else "disconnected",
                    "stats": cache_stats,
                },
                "database": {
                    "status": "connected" if db_healthy else "disconnected"
                },
            },
            "timestamp": datetime.utcnow().isoformat(),
        }
        if not healthy:
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content=payload,
            )
        return payload
    except Exception as e:
        logger.error("Failed to get detailed health", error_type=type(e).__name__)
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "status": "unhealthy",
                "error": "Detailed health check failed",
                "timestamp": datetime.utcnow().isoformat(),
            },
        )
