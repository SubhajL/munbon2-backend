"""Thin DI shim over water_planning_core.services.cache_manager."""

from __future__ import annotations

import redis.asyncio as redis
from water_planning_core.services.cache_manager import (
    CacheManager as _CoreCacheManager,
    make_cached_decorator,
)

from config import settings
from core import get_logger

logger = get_logger(__name__)


class CacheManager(_CoreCacheManager):
    """ROS-GIS CacheManager bound to live service settings and redis module."""

    def __init__(self) -> None:
        super().__init__(
            settings_getter=lambda: settings,
            redis_module_getter=lambda: redis,
        )
        self.logger = logger.bind(service="cache_manager")


cached = make_cached_decorator(lambda: CacheManager())

_cache_manager_instance = None


async def get_cache_manager() -> CacheManager:
    """Get ROS-GIS singleton cache manager instance."""
    global _cache_manager_instance
    if _cache_manager_instance is None:
        _cache_manager_instance = CacheManager()
        await _cache_manager_instance.connect()
    return _cache_manager_instance


__all__ = ["CacheManager", "cached", "get_cache_manager"]
