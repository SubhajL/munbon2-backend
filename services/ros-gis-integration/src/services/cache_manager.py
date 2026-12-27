"""Thin DI shim over water_planning_core.services.cache_manager."""

from __future__ import annotations

from typing import Any, Callable, Optional

import redis.asyncio as redis
from water_planning_core.services.cache_manager import (
    CacheManager as _CoreCacheManager,
    make_cached_decorator,
)

from ..config import get_settings
from ..core import get_logger

logger = get_logger(__name__)


def _live_settings():
    return globals()["settings"] if "settings" in globals() else get_settings()


class CacheManager(_CoreCacheManager):
    """ROS-GIS CacheManager bound to live service settings and redis module."""

    def __init__(
        self,
        *,
        settings_getter: Optional[Callable[[], Any]] = None,
    ) -> None:
        super().__init__(
            settings_getter=settings_getter or _live_settings,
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


def __getattr__(name: str):
    if name == "settings":
        return get_settings()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["CacheManager", "cached", "get_cache_manager"]
