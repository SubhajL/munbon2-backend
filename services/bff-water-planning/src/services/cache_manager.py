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


class CacheManager(_CoreCacheManager):
    """BFF CacheManager bound to live service settings and optional borrowed Redis."""

    def __init__(
        self,
        *,
        settings_getter: Optional[Callable[[], Any]] = None,
        redis_client: Optional[Any] = None,
    ) -> None:
        super().__init__(
            settings_getter=settings_getter if callable(settings_getter) else get_settings,
            redis_module_getter=lambda: redis,
            redis_client=redis_client,
        )
        self.logger = logger.bind(service="cache_manager")


cached = make_cached_decorator(lambda: CacheManager())

_cache_manager_instance: Optional[CacheManager] = None


async def get_cache_manager() -> CacheManager:
    """Get BFF singleton cache manager instance."""
    global _cache_manager_instance
    if _cache_manager_instance is None:
        _cache_manager_instance = CacheManager()
        await _cache_manager_instance.connect()
    return _cache_manager_instance


__all__ = ["CacheManager", "cached", "get_cache_manager"]
