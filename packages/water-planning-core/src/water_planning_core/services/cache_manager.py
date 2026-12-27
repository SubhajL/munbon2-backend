"""
Cache Manager Service
Implements caching strategies for performance optimization.
"""

from __future__ import annotations

from functools import wraps
import hashlib
import json
import pickle
from typing import Any, Callable, Dict, List, Optional, Union

import redis.asyncio as redis
import structlog

logger = structlog.get_logger(__name__)


_TRUTHY_DECODE_VALUES = frozenset({"1", "true", "yes", "on"})


def _client_decodes_responses(redis_client: Any) -> bool:
    pool = getattr(redis_client, "connection_pool", None)
    # Check effective encoder first (catches redis-py 5.0.1 URL parsing where
    # query strings like ?decode_responses=False/0/off still enable decoding).
    if pool is not None:
        get_encoder = getattr(pool, "get_encoder", None)
        if callable(get_encoder):
            try:
                enc = get_encoder()
                if enc is not None and bool(getattr(enc, "decode_responses", False)):
                    return True
            except Exception:
                return True
        encoder = getattr(pool, "encoder", None)
        if encoder is not None and bool(getattr(encoder, "decode_responses", False)):
            return True
    kwargs = getattr(pool, "connection_kwargs", {}) or {}
    raw_val = kwargs.get("decode_responses")
    if isinstance(raw_val, bool):
        return raw_val
    if isinstance(raw_val, int):
        return raw_val != 0
    if isinstance(raw_val, str):
        return raw_val.strip().lower() in _TRUTHY_DECODE_VALUES
    return bool(raw_val)


class CacheManager:
    """DI-decoupled Redis cache manager for water-planning services."""

    def __init__(
        self,
        *,
        redis_url: Optional[str] = None,
        service_name: Optional[str] = None,
        cache_ttl_seconds: Optional[int] = None,
        settings_getter: Optional[Callable[[], Any]] = None,
        redis_module_getter: Optional[Callable[[], Any]] = None,
        redis_client: Optional[Any] = None,
    ) -> None:
        if redis_client is not None and _client_decodes_responses(redis_client):
            raise ValueError(
                "CacheManager borrowed redis_client must use decode_responses=False"
            )
        self._redis_url_override = redis_url
        self._service_name_override = service_name
        self._cache_ttl_override = cache_ttl_seconds
        self._settings_getter = settings_getter
        self._redis_module_getter = redis_module_getter or (lambda: redis)
        self._owns_redis_client = redis_client is None
        self.logger = logger.bind(service="cache_manager")
        self.redis_client = redis_client
        self._connected = False

        self.ttl_config = {
            "section_data": 3600,
            "water_demands": 1800,
            "delivery_paths": 3600,
            "gate_mappings": 7200,
            "weather_forecast": 10800,
            "crop_calendar": 86400,
            "spatial_data": 3600,
            "aggregated_demands": 900,
            "performance_metrics": 300,
        }

    def _get_redis_url(self) -> str:
        raw: Any
        if self._redis_url_override is not None:
            raw = self._redis_url_override
        elif callable(self._settings_getter):
            raw = self._settings_getter().redis_url
        else:
            raise ValueError("CacheManager requires redis_url or settings_getter")
        if hasattr(raw, "get_secret_value"):
            return str(raw.get_secret_value())
        return str(raw)

    def _get_redis_db_key(self) -> str:
        from urllib.parse import parse_qsl, urlsplit

        try:
            url = self._get_redis_url()
            parsed = urlsplit(url)
            for k, v in parse_qsl(parsed.query, keep_blank_values=True):
                if k.lower() == "db" and v.isdigit():
                    return f"db{int(v)}"
            path_db = parsed.path.lstrip("/")
            if path_db.isdigit():
                return f"db{int(path_db)}"
        except Exception:
            pass
        return "db0"

    def _get_service_name(self) -> str:
        if self._service_name_override is not None:
            return self._service_name_override
        if callable(self._settings_getter):
            return self._settings_getter().service_name
        return "water-planning"

    def _get_default_ttl(self) -> int:
        if self._cache_ttl_override is not None:
            return self._cache_ttl_override
        if callable(self._settings_getter):
            return self._settings_getter().cache_ttl_seconds
        return 300

    async def connect(self) -> bool:
        """Connect to Redis (serialized, closes failed handle, sanitized errors)."""
        import asyncio

        lock = getattr(self, "_connect_lock", None)
        if lock is None:
            lock = asyncio.Lock()
            self._connect_lock = lock
        async with lock:
            if not self._owns_redis_client and self.redis_client is not None:
                try:
                    await self.redis_client.ping()
                    self._connected = True
                    return True
                except Exception as e:
                    self._connected = False
                    self.logger.error(
                        "Failed to ping borrowed Redis cache",
                        error_type=type(e).__name__,
                    )
                    return False
            if self._connected and self.redis_client is not None:
                return True
            candidate = None
            try:
                redis_mod = self._redis_module_getter()
                candidate = redis_mod.from_url(
                    self._get_redis_url(),
                    encoding="utf-8",
                    decode_responses=False,
                )
                await candidate.ping()
                self.redis_client = candidate
                self._connected = True
                self.logger.info("Connected to Redis cache")
                return True
            except BaseException as e:
                self._connected = False
                self.redis_client = None
                close_cancelled: Optional[BaseException] = None
                if candidate is not None:
                    try:
                        close_task = asyncio.ensure_future(candidate.close())
                    except Exception:
                        close_task = None
                    if close_task is not None:
                        while not close_task.done():
                            try:
                                await asyncio.shield(close_task)
                            except asyncio.CancelledError as cancel_exc:
                                close_cancelled = cancel_exc
                            except Exception:
                                break
                        if close_task.done() and not close_task.cancelled():
                            try:
                                close_task.exception()
                            except Exception:
                                pass
                if close_cancelled is not None:
                    raise close_cancelled
                if not isinstance(e, Exception):
                    raise
                self.logger.error(
                    "Failed to connect to Redis", error_type=type(e).__name__
                )
                return False

    async def disconnect(self) -> None:
        """Disconnect from Redis (never closes caller-owned borrowed clients)."""
        if not getattr(self, "_owns_redis_client", True):
            self._connected = False
            return
        client = self.redis_client
        self.redis_client = None
        self._connected = False
        if client is not None:
            await client.close()

    def _generate_key(self, namespace: str, identifier: Union[str, Dict]) -> str:
        """Generate cache key with namespace"""
        service_name = self._get_service_name()
        if isinstance(identifier, dict):
            sorted_dict = json.dumps(identifier, sort_keys=True)
            hash_value = hashlib.md5(sorted_dict.encode()).hexdigest()
            return f"{service_name}:{namespace}:{hash_value}"
        return f"{service_name}:{namespace}:{identifier}"

    async def get(self, namespace: str, identifier: Union[str, Dict]) -> Optional[Any]:
        """Get value from cache"""
        if not self._connected:
            return None

        try:
            key = self._generate_key(namespace, identifier)
            value = await self.redis_client.get(key)

            if value:
                return pickle.loads(value)

            return None

        except Exception as e:
            self.logger.error("Cache get error", error_type=type(e).__name__, namespace=namespace)
            return None

    async def set(
        self,
        namespace: str,
        identifier: Union[str, Dict],
        value: Any,
        ttl: Optional[int] = None,
    ) -> bool:
        """Set value in cache"""
        if not self._connected:
            return False

        try:
            key = self._generate_key(namespace, identifier)

            if ttl is None:
                ttl = self.ttl_config.get(namespace, self._get_default_ttl())

            serialized = pickle.dumps(value)
            await self.redis_client.set(key, serialized, ex=ttl)
            return True

        except Exception as e:
            self.logger.error("Cache set error", error_type=type(e).__name__, namespace=namespace)
            return False

    async def delete(self, namespace: str, identifier: Union[str, Dict]) -> bool:
        """Delete value from cache"""
        if not self._connected:
            return False

        try:
            key = self._generate_key(namespace, identifier)
            await self.redis_client.delete(key)
            return True

        except Exception as e:
            self.logger.error("Cache delete error", error_type=type(e).__name__, namespace=namespace)
            return False

    async def delete_pattern(self, pattern: str, *, raise_on_error: bool = False) -> int:
        """Delete all keys matching pattern"""
        if not self._connected:
            if raise_on_error:
                raise RuntimeError("Cache service unavailable")
            return 0

        try:
            service_name = self._get_service_name()
            keys = []
            async for key in self.redis_client.scan_iter(match=f"{service_name}:{pattern}*"):
                keys.append(key)

            if keys:
                return await self.redis_client.delete(*keys)

            return 0

        except Exception as e:
            self.logger.error("Cache pattern delete error", error_type=type(e).__name__, pattern=pattern)
            if raise_on_error:
                raise
            return 0

    async def cache_water_demand(
        self,
        section_id: str,
        week: int,
        year: int,
        demand_data: Dict,
    ) -> bool:
        """Cache water demand calculation"""
        identifier = {"section_id": section_id, "week": week, "year": year}
        return await self.set("water_demands", identifier, demand_data)

    async def get_cached_water_demand(
        self,
        section_id: str,
        week: int,
        year: int,
    ) -> Optional[Dict]:
        """Get cached water demand"""
        identifier = {"section_id": section_id, "week": week, "year": year}
        return await self.get("water_demands", identifier)

    async def cache_delivery_path(
        self,
        source: str,
        target: str,
        constraints: Optional[Dict],
        path_data: Dict,
    ) -> bool:
        """Cache delivery path calculation"""
        identifier = {
            "source": source,
            "target": target,
            "constraints": constraints or {},
        }
        return await self.set("delivery_paths", identifier, path_data)

    async def get_cached_delivery_path(
        self,
        source: str,
        target: str,
        constraints: Optional[Dict] = None,
    ) -> Optional[Dict]:
        """Get cached delivery path"""
        identifier = {
            "source": source,
            "target": target,
            "constraints": constraints or {},
        }
        return await self.get("delivery_paths", identifier)

    async def cache_aggregated_demands(
        self,
        zone: int,
        week: str,
        demands: List[Dict],
    ) -> bool:
        """Cache aggregated demands for a zone/week"""
        identifier = f"zone_{zone}_week_{week}"
        return await self.set("aggregated_demands", identifier, demands)

    async def get_cached_aggregated_demands(
        self,
        zone: int,
        week: str,
    ) -> Optional[List[Dict]]:
        """Get cached aggregated demands"""
        identifier = f"zone_{zone}_week_{week}"
        return await self.get("aggregated_demands", identifier)

    async def invalidate_zone_cache(self, zone: int) -> None:
        """Invalidate all cache entries for a zone"""
        patterns = [f"*zone_{zone}*", f"*Zone_{zone}*"]

        for pattern in patterns:
            deleted = await self.delete_pattern(pattern)
            if deleted > 0:
                self.logger.info(
                    "Invalidated zone cache",
                    zone=zone,
                    pattern=pattern,
                    deleted_keys=deleted,
                )

    async def get_cache_stats(self) -> Dict[str, Any]:
        """Get cache statistics"""
        if not self._connected:
            return {"status": "disconnected"}

        try:
            info = await self.redis_client.info()
            service_name = self._get_service_name()

            namespace_counts = {}
            for namespace in self.ttl_config.keys():
                pattern = f"{service_name}:{namespace}:*"
                count = 0
                async for _ in self.redis_client.scan_iter(match=pattern):
                    count += 1
                namespace_counts[namespace] = count

            db_key = self._get_redis_db_key()
            return {
                "status": "connected",
                "used_memory": info.get("used_memory_human", "unknown"),
                "total_keys": info.get(db_key, {}).get("keys", 0),
                "namespace_counts": namespace_counts,
                "hit_rate": self._calculate_hit_rate(info),
                "evicted_keys": info.get("evicted_keys", 0),
            }

        except Exception as e:
            self.logger.error("Failed to get cache stats", error_type=type(e).__name__)
            return {"status": "error", "error": "cache stats unavailable"}

    def _calculate_hit_rate(self, info: Dict) -> float:
        """Calculate cache hit rate"""
        hits = info.get("keyspace_hits", 0)
        misses = info.get("keyspace_misses", 0)

        total = hits + misses
        if total == 0:
            return 0.0

        return (hits / total) * 100


def cached(
    namespace: str,
    ttl: Optional[int] = None,
    *,
    cache_manager_factory: Optional[Callable[[], CacheManager]] = None,
):
    """Decorator for caching async function results via DI cache factory."""

    def decorator(func):
        @wraps(func)
        async def wrapper(*args, **kwargs):
            factory = cache_manager_factory
            if factory is None and args:
                factory = getattr(args[0], "_cache_factory", None)
            if factory is None:
                return await func(*args, **kwargs)

            cache = factory()
            if not cache._connected:
                await cache.connect()

            cache_key = {
                "func": func.__name__,
                "args": str(args),
                "kwargs": str(sorted(kwargs.items())),
            }

            cached_result = await cache.get(namespace, cache_key)
            if cached_result is not None:
                logger.debug(
                    "Cache hit",
                    function=func.__name__,
                    namespace=namespace,
                )
                return cached_result

            result = await func(*args, **kwargs)
            await cache.set(namespace, cache_key, result, ttl)
            return result

        return wrapper

    return decorator


def make_cached_decorator(
    cache_manager_factory: Optional[Callable[[], CacheManager]] = None,
):
    """Bind a service-local CacheManager factory to the @cached decorator."""

    def _service_cached(namespace: str, ttl: Optional[int] = None):
        return cached(namespace, ttl, cache_manager_factory=cache_manager_factory)

    return _service_cached


async def get_cache_manager(
    *,
    redis_url: Optional[str] = None,
    service_name: Optional[str] = None,
    cache_ttl_seconds: Optional[int] = None,
    settings_getter: Optional[Callable[[], Any]] = None,
    redis_module_getter: Optional[Callable[[], Any]] = None,
) -> CacheManager:
    """Create and connect a standalone CacheManager instance."""
    manager = CacheManager(
        redis_url=redis_url,
        service_name=service_name,
        cache_ttl_seconds=cache_ttl_seconds,
        settings_getter=settings_getter,
        redis_module_getter=redis_module_getter,
    )
    await manager.connect()
    return manager
