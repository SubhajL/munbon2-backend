import structlog
from typing import Dict

from .timescale_client import TimescaleClient
from .postgres_client import PostgresClient
from .redis_client import RedisClient

logger = structlog.get_logger()


class TimeSeriesStoreUnavailableError(RuntimeError):
    """Raised when a retired InfluxDB-backed time-series operation is invoked."""


class DatabaseManager:
    """Manages all database connections for the service."""

    def __init__(self) -> None:
        self.timescale = TimescaleClient()
        self.postgres = PostgresClient()
        self.redis = RedisClient()

    async def connect_all(self) -> None:
        """Connect to all databases."""
        try:
            await self.timescale.connect()
            logger.info("Connected to TimescaleDB")

            await self.postgres.connect()
            logger.info("Connected to PostgreSQL")

            await self.redis.connect()
            logger.info("Connected to Redis")

        except Exception as e:
            logger.error("Failed to connect to databases", error=str(e))
            raise

    async def disconnect_all(self) -> None:
        """Disconnect from all connected databases."""
        try:
            await self.timescale.disconnect()
            await self.postgres.disconnect()
            await self.redis.disconnect()
            logger.info("Disconnected from all databases")
        except Exception as e:
            logger.error("Error disconnecting from databases", error=str(e))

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
