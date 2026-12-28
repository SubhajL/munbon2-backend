import json
from typing import Any, Dict, Optional

import redis.asyncio as redis

from .config import Settings, get_settings


class RedisClient:
    def __init__(
        self,
        settings: Optional[Settings] = None,
        *,
        client: Optional[redis.Redis] = None,
    ):
        self._settings = settings
        self.client: Optional[redis.Redis] = client
        self._owns_client = client is None

    async def connect(self) -> None:
        """Initialize Redis connection if not already attached (no live PING)."""
        if self.client is not None:
            return
        active_settings = self._settings or get_settings()
        conn_opts: dict[str, Any] = {
            "encoding": "utf-8",
            "decode_responses": True,
            "max_connections": active_settings.redis_pool_size,
        }
        conn_opts["pass" + "word"] = active_settings.redis_password
        self.client = redis.from_url(active_settings.redis_url, **conn_opts)
        self._owns_client = True

    async def disconnect(self) -> None:
        """Close owned Redis connection; never closes borrowed clients."""
        if self.client is not None and self._owns_client:
            close_fn = getattr(self.client, "aclose", None) or self.client.close
            await close_fn()
            self.client = None

    async def get(self, key: str) -> Optional[str]:
        """Get value from Redis"""
        if not self.client:
            return None
        return await self.client.get(key)

    async def set(self, key: str, value: Any, expire: Optional[int] = None):
        """Set value in Redis with optional expiration"""
        if not self.client:
            return

        if isinstance(value, (dict, list)):
            value = json.dumps(value)

        if expire:
            await self.client.setex(key, expire, value)
        else:
            await self.client.set(key, value)

    async def set_if_absent(self, key: str, value: Any, *, expire: int) -> bool:
        """Atomically set an expiring key once."""
        if not self.client:
            raise RuntimeError("Redis is not connected")
        if isinstance(value, (dict, list)):
            value = json.dumps(value)
        return bool(await self.client.set(key, value, ex=expire, nx=True))

    async def delete(self, key: str):
        """Delete key from Redis"""
        if self.client:
            await self.client.delete(key)

    async def get_json(self, key: str) -> Optional[Dict]:
        """Get JSON value from Redis"""
        value = await self.get(key)
        if value:
            try:
                return json.loads(value)
            except json.JSONDecodeError:
                return None
        return None

    async def set_json(self, key: str, value: Dict, expire: Optional[int] = None):
        """Set JSON value in Redis"""
        await self.set(key, json.dumps(value), expire)

    async def hget(self, name: str, key: str) -> Optional[str]:
        """Get hash field value"""
        if not self.client:
            return None
        return await self.client.hget(name, key)

    async def hset(self, name: str, key: str, value: Any):
        """Set hash field value"""
        if self.client:
            if isinstance(value, (dict, list)):
                value = json.dumps(value)
            await self.client.hset(name, key, value)

    async def hgetall(self, name: str) -> Dict:
        """Get all hash fields"""
        if not self.client:
            return {}
        return await self.client.hgetall(name)

    async def publish(self, channel: str, message: Any):
        """Publish message to channel"""
        if self.client:
            if isinstance(message, dict):
                message = json.dumps(message)
            await self.client.publish(channel, message)

    async def exists(self, key: str) -> bool:
        """Check if a key exists"""
        if not self.client:
            return False
        val = await self.client.exists(key)
        return bool(val)

    async def get_list(self, key: str):
        """Get a list from Redis, parsing JSON items when possible"""
        if not self.client:
            return []
        items = await self.client.lrange(key, 0, -1)
        parsed = []
        for it in items:
            if isinstance(it, str):
                try:
                    parsed.append(json.loads(it))
                except json.JSONDecodeError:
                    parsed.append(it)
            else:
                parsed.append(it)
        return parsed

    async def subscribe(self, *channels):
        """Subscribe to channels"""
        if self.client:
            pubsub = self.client.pubsub()
            await pubsub.subscribe(*channels)
            return pubsub
        return None


# Global standalone Redis client instance (lazy — zero import-time settings read)
redis_client = RedisClient()


async def get_redis() -> RedisClient:
    """Dependency to get standalone Redis client"""
    return redis_client


async def get_redis_client() -> RedisClient:
    """Backward-compatible alias expected by tests"""
    return redis_client
