import inspect
from typing import Any, Optional, Dict, List
import json
import structlog
from redis import asyncio as aioredis

from ..config.settings import get_settings
from ..core.metrics import FlowMetrics, get_default_metrics

logger = structlog.get_logger()


async def _close_redis_instance(client: Any) -> None:
    aclose = getattr(client, "aclose", None)
    if callable(aclose):
        res = aclose()
        if inspect.isawaitable(res):
            await res
        return
    close = getattr(client, "close", None)
    if callable(close):
        res = close()
        if inspect.isawaitable(res):
            await res


class RedisClient:
    """Async Redis client for caching and real-time data"""

    def __init__(
        self,
        redis_url: Optional[str] = None,
        *,
        default_ttl: Optional[int] = None,
        client: Optional[Any] = None,
        metrics: Optional[FlowMetrics] = None,
    ):
        self._owns_client = client is None
        self.client: Optional[Any] = client
        self._metrics = metrics
        if redis_url is None or default_ttl is None:
            settings = get_settings()
            self.redis_url = redis_url if redis_url is not None else settings.redis_url
            self.default_ttl = (
                default_ttl if default_ttl is not None else settings.cache_ttl_seconds
            )
        else:
            self.redis_url = redis_url
            self.default_ttl = default_ttl

    def _metrics_obj(self) -> FlowMetrics:
        return self._metrics if self._metrics is not None else get_default_metrics()

    async def connect(self) -> None:
        """Connect to Redis and fail closed unless ping() returns True."""
        created_client = None
        pending_client = None
        try:
            if self.client is None:
                raw_client = aioredis.from_url(
                    self.redis_url,
                    encoding="utf-8",
                    decode_responses=True,
                )
                pending_client = raw_client
                if inspect.isawaitable(raw_client):
                    raw_client = await raw_client
                pending_client = None
                created_client = raw_client
                self.client = raw_client
                self._owns_client = True

            ok = await self.ping()
            if ok is not True:
                raise RuntimeError("Redis ping failed during connect")

        except BaseException as e:
            if self._owns_client:
                target = (
                    created_client
                    if created_client is not None
                    else (self.client if self.client is not None else pending_client)
                )
                if target is not None:
                    try:
                        await _close_redis_instance(target)
                    except BaseException as close_err:
                        logger.error(
                            "Failed to close Redis client during connect rollback",
                            error_type=type(close_err).__name__,
                        )
                self.client = None
            logger.error("Failed to connect to Redis", error_type=type(e).__name__)
            raise

    async def disconnect(self) -> None:
        """Disconnect from Redis (never closes borrowed clients)."""
        client = self.client
        try:
            if client is not None and self._owns_client:
                await _close_redis_instance(client)
        finally:
            self.client = None

    async def ping(self) -> bool:
        """Check if Redis is reachable"""
        if self.client is None:
            return False
        try:
            response = await self.client.ping()
            return response is True
        except Exception as e:
            logger.error("Redis ping failed", error_type=type(e).__name__)
            return False

    async def set_latest_flow_data(
        self,
        location_id: str,
        data: Dict[str, Any],
        ttl: Optional[int] = None
    ) -> None:
        """Cache latest flow data for a location"""
        m = self._metrics_obj()
        with m.db_operation_duration_seconds.labels(operation="set", database="redis").time():
            try:
                key = f"flow:latest:{location_id}"
                value = json.dumps(data)
                ttl = ttl or self.default_ttl

                await self.client.setex(key, ttl, value)
                m.db_operations_total.labels(operation="set", database="redis", status="success").inc()

            except Exception as e:
                logger.error("Failed to set flow data in Redis", error_type=type(e).__name__)
                m.db_operations_total.labels(operation="set", database="redis", status="error").inc()
                raise

    async def get_latest_flow_data(self, location_id: str) -> Optional[Dict[str, Any]]:
        """Get cached latest flow data for a location"""
        m = self._metrics_obj()
        with m.db_operation_duration_seconds.labels(operation="get", database="redis").time():
            try:
                key = f"flow:latest:{location_id}"
                value = await self.client.get(key)

                if value:
                    m.db_operations_total.labels(operation="get", database="redis", status="hit").inc()
                    return json.loads(value)

                m.db_operations_total.labels(operation="get", database="redis", status="miss").inc()
                return None

            except Exception as e:
                logger.error("Failed to get flow data from Redis", error_type=type(e).__name__)
                m.db_operations_total.labels(operation="get", database="redis", status="error").inc()
                raise

    async def cache_model_result(
        self,
        model_key: str,
        result: Dict[str, Any],
        ttl: Optional[int] = None
    ) -> None:
        """Cache model computation results"""
        m = self._metrics_obj()
        with m.db_operation_duration_seconds.labels(operation="set", database="redis").time():
            try:
                key = f"model:result:{model_key}"
                value = json.dumps(result)
                ttl = ttl or self.default_ttl

                await self.client.setex(key, ttl, value)
                m.db_operations_total.labels(operation="set", database="redis", status="success").inc()

            except Exception as e:
                logger.error("Failed to cache model result", error_type=type(e).__name__)
                m.db_operations_total.labels(operation="set", database="redis", status="error").inc()
                raise

    async def get_cached_model_result(self, model_key: str) -> Optional[Dict[str, Any]]:
        """Get cached model computation result"""
        m = self._metrics_obj()
        with m.db_operation_duration_seconds.labels(operation="get", database="redis").time():
            try:
                key = f"model:result:{model_key}"
                value = await self.client.get(key)

                if value:
                    m.db_operations_total.labels(operation="get", database="redis", status="hit").inc()
                    return json.loads(value)

                m.db_operations_total.labels(operation="get", database="redis", status="miss").inc()
                return None

            except Exception as e:
                logger.error("Failed to get cached model result", error_type=type(e).__name__)
                m.db_operations_total.labels(operation="get", database="redis", status="error").inc()
                raise

    async def publish_flow_update(self, channel: str, data: Dict[str, Any]) -> None:
        """Publish flow update to Redis pub/sub channel"""
        m = self._metrics_obj()
        with m.db_operation_duration_seconds.labels(operation="publish", database="redis").time():
            try:
                message = json.dumps(data)
                await self.client.publish(channel, message)
                m.db_operations_total.labels(operation="publish", database="redis", status="success").inc()

            except Exception as e:
                logger.error("Failed to publish flow update", error_type=type(e).__name__)
                m.db_operations_total.labels(operation="publish", database="redis", status="error").inc()
                raise

    async def set_anomaly_flag(
        self,
        location_id: str,
        anomaly_type: str,
        data: Dict[str, Any]
    ) -> None:
        """Set anomaly detection flag"""
        m = self._metrics_obj()
        with m.db_operation_duration_seconds.labels(operation="set", database="redis").time():
            try:
                key = f"anomaly:{location_id}:{anomaly_type}"
                value = json.dumps(data)
                # Anomaly flags expire after 1 hour
                await self.client.setex(key, 3600, value)
                m.db_operations_total.labels(operation="set", database="redis", status="success").inc()

            except Exception as e:
                logger.error("Failed to set anomaly flag", error_type=type(e).__name__)
                m.db_operations_total.labels(operation="set", database="redis", status="error").inc()
                raise

    async def get_active_anomalies(self, location_id: str) -> List[Dict[str, Any]]:
        """Get all active anomalies for a location"""
        m = self._metrics_obj()
        with m.db_operation_duration_seconds.labels(operation="scan", database="redis").time():
            try:
                pattern = f"anomaly:{location_id}:*"
                anomalies = []

                async for key in self.client.scan_iter(match=pattern):
                    value = await self.client.get(key)
                    if value:
                        anomaly_data = json.loads(value)
                        anomaly_type = key.split(":")[-1]
                        anomaly_data["type"] = anomaly_type
                        anomalies.append(anomaly_data)

                m.db_operations_total.labels(operation="scan", database="redis", status="success").inc()
                return anomalies

            except Exception as e:
                logger.error("Failed to get active anomalies", error_type=type(e).__name__)
                m.db_operations_total.labels(operation="scan", database="redis", status="error").inc()
                raise
