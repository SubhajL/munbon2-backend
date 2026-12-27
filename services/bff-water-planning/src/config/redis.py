"""Redis configuration for event publishing (URL-based, DB-aware, ownership-safe)."""

from __future__ import annotations

import logging
from typing import Any, Callable, Optional

import redis.asyncio as redis

logger = logging.getLogger(__name__)


class RedisConfig:
    """Redis configuration and connection manager for event publishing."""

    def __init__(
        self,
        *,
        settings_getter: Optional[Callable[[], Any]] = None,
        redis_url: Optional[str] = None,
        redis_client: Optional[Any] = None,
    ) -> None:
        self._settings_getter = settings_getter
        self._redis_url_override = redis_url
        self._owns_client = redis_client is None
        self.publisher: Optional[Any] = redis_client
        self.is_connected = False
        self.connection_attempts = 0
        self.max_retries = 10

    def _resolve_redis_url(self) -> str:
        if self._redis_url_override is not None:
            return str(self._redis_url_override)
        if callable(self._settings_getter):
            return str(self._settings_getter().redis_url)
        from .settings import get_settings

        return str(get_settings().redis_url)

    async def create_redis_client(self) -> Optional[Any]:
        """Connect to the configured Redis URL (honoring logical DB) or ping borrowed client."""
        self.connection_attempts += 1
        if not self._owns_client and self.publisher is not None:
            try:
                await self.publisher.ping()
                self.is_connected = True
                return self.publisher
            except Exception as exc:
                logger.error(
                    "Failed to ping borrowed Redis publisher",
                    extra={"error_type": type(exc).__name__},
                )
                self.is_connected = False
                return None

        candidate = None
        try:
            url = self._resolve_redis_url()
            candidate = redis.from_url(
                url,
                decode_responses=True,
                socket_connect_timeout=5,
                socket_keepalive=True,
                retry_on_timeout=True,
                retry_on_error=[ConnectionError, TimeoutError],
            )
            await candidate.ping()
            self.publisher = candidate
            self.is_connected = True
            logger.info("Redis publisher connected successfully")
            return self.publisher
        except Exception as exc:
            if candidate is not None:
                try:
                    await candidate.close()
                except Exception:
                    pass
            logger.error(
                "Failed to connect to Redis",
                extra={"error_type": type(exc).__name__},
            )
            self.publisher = None
            self.is_connected = False
            return None

    def get_redis_status(self) -> dict[str, Any]:
        return {
            "connected": self.is_connected,
            "connection_attempts": self.connection_attempts,
            "publisher_ready": self.publisher is not None,
        }

    async def disconnect(self) -> None:
        """Disconnect owned Redis client (never closes borrowed clients)."""
        self.is_connected = False
        if not self._owns_client:
            return
        client = self.publisher
        self.publisher = None
        if client is not None:
            await client.close()
            logger.info("Redis publisher disconnected")


_redis_config_singleton: Optional[RedisConfig] = None


def get_redis_config() -> RedisConfig:
    global _redis_config_singleton
    if _redis_config_singleton is None:
        _redis_config_singleton = RedisConfig()
    return _redis_config_singleton


def __getattr__(name: str) -> Any:
    if name == "redis_config":
        return get_redis_config()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["RedisConfig", "get_redis_config"]
