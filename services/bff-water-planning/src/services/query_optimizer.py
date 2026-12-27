"""Thin DI shim over water_planning_core.services.query_optimizer."""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Optional

from water_planning_core.services.query_optimizer import (
    QueryOptimizer as _CoreQueryOptimizer,
)

from ..core import get_logger
from . import cache_manager as _cache_manager_mod
from .cache_manager import CacheManager, cached, get_cache_manager

logger = get_logger(__name__)
_DEFAULT_CACHE_MANAGER_CLS = CacheManager


class QueryOptimizer(_CoreQueryOptimizer):
    """BFF QueryOptimizer bound to service-local or injected cache manager seams."""

    def __init__(
        self,
        db_manager: Optional[Any] = None,
        cache: Optional[Any] = None,
        *,
        cache_manager_getter: Optional[Callable[[], Awaitable[Any]]] = None,
        cache_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        super().__init__(
            db_manager=db_manager,
            cache=cache,
            cache_manager_getter=cache_manager_getter
            if callable(cache_manager_getter)
            else get_cache_manager,
            cache_factory=cache_factory
            if callable(cache_factory)
            else (
                lambda: (
                    CacheManager
                    if CacheManager is not _DEFAULT_CACHE_MANAGER_CLS
                    else _cache_manager_mod.CacheManager
                )()
            ),
        )
        self.logger = logger.bind(service="query_optimizer")


__all__ = ["QueryOptimizer", "cached"]
