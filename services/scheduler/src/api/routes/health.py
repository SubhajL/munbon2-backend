from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import HTTPConnection

from ...core.deps import get_db, get_redis
from ...core.redis import RedisClient
from ...runtime import resolve_active_settings

router = APIRouter()


@router.get("/health")
async def health_check(
    connection: HTTPConnection = None,  # type: ignore[assignment]
):
    """Basic health check"""
    active_settings = resolve_active_settings(connection)
    return {
        "status": "healthy",
        "service": active_settings.service_name,
        "version": "1.0.0",
        "environment": active_settings.environment,
    }


@router.get("/health/detailed")
async def detailed_health_check(
    db: AsyncSession = Depends(get_db),
    redis: RedisClient = Depends(get_redis),
    connection: HTTPConnection = None,  # type: ignore[assignment]
):
    """Detailed health check including dependencies"""
    active_settings = resolve_active_settings(connection)
    health_status = {
        "status": "healthy",
        "service": active_settings.service_name,
        "version": "1.0.0",
        "environment": active_settings.environment,
        "dependencies": {},
    }

    try:
        await db.execute(text("SELECT 1"))
        health_status["dependencies"]["database"] = "healthy"
    except Exception as e:
        health_status["dependencies"]["database"] = f"unhealthy: {type(e).__name__}"
        health_status["status"] = "degraded"

    try:
        await redis.set("health_check", "ok", expire=10)
        value = await redis.get("health_check")
        if value == "ok":
            health_status["dependencies"]["redis"] = "healthy"
        else:
            health_status["dependencies"]["redis"] = "unhealthy: read/write mismatch"
            health_status["status"] = "degraded"
    except Exception as e:
        health_status["dependencies"]["redis"] = f"unhealthy: {type(e).__name__}"
        health_status["status"] = "degraded"

    return health_status
