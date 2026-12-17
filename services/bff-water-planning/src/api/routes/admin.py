"""
Admin API Routes
Provides administrative endpoints for monitoring and management
"""

from datetime import datetime
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse

from api.auth import (
    NoStoreAPIRoute,
    get_database_manager,
    require_admin_principal,
)
from core import get_logger
from services import QueryOptimizer, get_cache_manager

logger = get_logger(__name__)
router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    route_class=NoStoreAPIRoute,
    dependencies=[Depends(require_admin_principal)],
)


@router.get("/cache/stats")
async def get_cache_statistics() -> Dict[str, Any]:
    """Get cache statistics and performance metrics"""
    try:
        cache = await get_cache_manager()
        stats = await cache.get_cache_stats()
        
        return {
            "status": "success",
            "data": stats,
            "timestamp": datetime.utcnow().isoformat()
        }
    except Exception as e:
        logger.error("Failed to get cache stats", error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve cache statistics"
        )


@router.post("/cache/clear/{namespace}")
async def clear_cache_namespace(namespace: str) -> Dict[str, Any]:
    """Clear all cache entries for a specific namespace"""
    try:
        cache = await get_cache_manager()
        deleted = await cache.delete_pattern(f"{namespace}:*")
        
        return {
            "status": "success",
            "namespace": namespace,
            "deleted_keys": deleted,
            "timestamp": datetime.utcnow().isoformat()
        }
    except Exception as e:
        logger.error("Failed to clear cache", error=str(e), namespace=namespace)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to clear cache"
        )


@router.post("/cache/invalidate/zone/{zone}")
async def invalidate_zone_cache(zone: int) -> Dict[str, Any]:
    """Invalidate all cache entries for a specific zone"""
    try:
        cache = await get_cache_manager()
        await cache.invalidate_zone_cache(zone)
        
        return {
            "status": "success",
            "zone": zone,
            "message": f"Cache invalidated for zone {zone}",
            "timestamp": datetime.utcnow().isoformat()
        }
    except Exception as e:
        logger.error("Failed to invalidate zone cache", error=str(e), zone=zone)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to invalidate zone cache"
        )


@router.get("/query/stats")
async def get_query_statistics(
    database_manager=Depends(get_database_manager),
) -> Dict[str, Any]:
    """Get database query performance statistics"""
    try:
        cache = await get_cache_manager()
        optimizer = QueryOptimizer(db_manager=database_manager, cache=cache)
        stats = await optimizer.analyze_query_performance()
        
        return {
            "status": "success",
            "data": stats,
            "timestamp": datetime.utcnow().isoformat()
        }
    except Exception as e:
        logger.error("Failed to get query stats", error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve query statistics"
        )


@router.post("/optimize/indexes")
async def optimize_database_indexes() -> Dict[str, Any]:
    """Runtime DDL index creation is disabled; use schema migrations."""
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail="Runtime index optimization DDL is disabled; apply indexes via migrations",
    )


@router.get("/health/detailed")
async def get_detailed_health(
    database_manager=Depends(get_database_manager),
) -> Dict[str, Any]:
    """Get detailed health status including cache and database"""
    try:
        # Check cache
        cache = await get_cache_manager()
        cache_connected = bool(getattr(cache, "_connected", False))
        cache_stats = await cache.get_cache_stats() if cache_connected else None

        # Check database via injected lifespan pool
        db_healthy = True
        try:
            async with database_manager.get_connection() as conn:
                await conn.fetchval("SELECT 1")
        except Exception as db_exc:
            logger.error("Detailed health DB check failed", error=str(db_exc))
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
        logger.error("Failed to get detailed health", error=str(e))
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "status": "unhealthy",
                "error": "Detailed health check failed",
                "timestamp": datetime.utcnow().isoformat(),
            },
        )