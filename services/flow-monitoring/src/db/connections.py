import structlog
from typing import Any, Dict, Optional

from ..core.metrics import FlowMetrics
from .timescale_client import TimescaleClient
from .postgres_client import PostgresClient
from .redis_client import RedisClient

logger = structlog.get_logger()


class TimeSeriesStoreUnavailableError(RuntimeError):
    """Raised when a retired InfluxDB-backed time-series operation is invoked."""


class DatabaseManager:
    """Manages all database connections for the service."""

    def __init__(
        self,
        *,
        timescale: Optional[Any] = None,
        postgres: Optional[Any] = None,
        redis: Optional[Any] = None,
        settings: Optional[Any] = None,
        metrics: Optional[FlowMetrics] = None,
    ) -> None:
        if timescale is not None:
            self.timescale = timescale
        elif settings is not None:
            ts_fields = getattr(settings, "model_fields_set", set())
            self.timescale = TimescaleClient(
                settings.timescale_url,
                min_size=settings.ts_pool_min if "ts_pool_min" in ts_fields else None,
                max_size=settings.ts_pool_max,
                run_startup_ddl=settings.run_startup_ddl,
                strict_timescale=settings.strict_timescale,
                metrics=metrics,
            )
        else:
            self.timescale = TimescaleClient(metrics=metrics)

        if postgres is not None:
            self.postgres = postgres
        elif settings is not None:
            pg_fields = getattr(settings, "model_fields_set", set())
            self.postgres = PostgresClient(
                settings.postgres_url,
                min_size=settings.pg_pool_min if "pg_pool_min" in pg_fields else None,
                max_size=settings.pg_pool_max,
                run_startup_ddl=settings.run_startup_ddl,
                metrics=metrics,
            )
        else:
            self.postgres = PostgresClient(metrics=metrics)

        if redis is not None:
            self.redis = redis
        elif settings is not None:
            self.redis = RedisClient(
                settings.redis_url,
                default_ttl=settings.cache_ttl_seconds,
                metrics=metrics,
            )
        else:
            self.redis = RedisClient(metrics=metrics)

    async def connect_all(self) -> None:
        """Connect to all databases with cancellation-safe reverse rollback."""
        connected: list[tuple[str, Any]] = []
        try:
            await self.timescale.connect()
            connected.append(("timescale", self.timescale))
            logger.info("Connected to TimescaleDB")

            await self.postgres.connect()
            connected.append(("postgres", self.postgres))
            logger.info("Connected to PostgreSQL")

            await self.redis.connect()
            connected.append(("redis", self.redis))
            logger.info("Connected to Redis")

        except BaseException as e:
            logger.error("Failed to connect to databases", error_type=type(e).__name__)
            for name, client in reversed(connected):
                try:
                    await client.disconnect()
                except BaseException as close_err:
                    logger.error(
                        "Failed to roll back database connection",
                        store=name,
                        error_type=type(close_err).__name__,
                    )
            raise

    async def disconnect_all(self) -> None:
        """Disconnect from all databases independently (cancellation-safe)."""
        deferred_base_exc: Optional[BaseException] = None
        had_error = False
        for name, client in (
            ("timescale", self.timescale),
            ("postgres", self.postgres),
            ("redis", self.redis),
        ):
            try:
                await client.disconnect()
            except Exception as e:
                had_error = True
                logger.error(
                    "Error disconnecting from database",
                    store=name,
                    error_type=type(e).__name__,
                )
            except BaseException as exc:
                had_error = True
                logger.error(
                    "Interrupted disconnecting from database",
                    store=name,
                    error_type=type(exc).__name__,
                )
                if deferred_base_exc is None:
                    deferred_base_exc = exc
        if had_error:
            logger.warning("Completed database disconnect loop with errors")
        else:
            logger.info("Disconnected from all databases")
        if deferred_base_exc is not None:
            raise deferred_base_exc

    async def check_health(self) -> Dict[str, bool]:
        """Check health of all database connections."""
        health_status: Dict[str, bool] = {}

        try:
            health_status["timescale"] = await self.timescale.ping()
        except Exception:
            health_status["timescale"] = False

        try:
            health_status["postgres"] = await self.postgres.ping()
        except Exception:
            health_status["postgres"] = False

        try:
            health_status["redis"] = await self.redis.ping()
        except Exception:
            health_status["redis"] = False

        return health_status
