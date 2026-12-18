import structlog
from typing import Dict, Optional

from config import settings
from .influxdb_client import InfluxDBClient
from .timescale_client import TimescaleClient
from .postgres_client import PostgresClient
from .redis_client import RedisClient

logger = structlog.get_logger()


class DatabaseManager:
    """Manages all database connections for the service"""

    def __init__(self, influxdb_enabled: Optional[bool] = None):
        self.influxdb_enabled = (
            settings.influxdb_enabled
            if influxdb_enabled is None
            else bool(influxdb_enabled)
        )
        self.influxdb = InfluxDBClient()
        self.timescale = TimescaleClient()
        self.postgres = PostgresClient()
        self.redis = RedisClient()

    async def connect_all(self) -> None:
        """Connect to all enabled databases"""
        try:
            if self.influxdb_enabled:
                await self.influxdb.connect()
                if not await self.influxdb.ping():
                    raise Exception("InfluxDB ping failed")
                logger.info("Connected to InfluxDB")
            else:
                logger.info("InfluxDB disabled (INFLUXDB_ENABLED=false)")

            # Connect to TimescaleDB
            await self.timescale.connect()
            logger.info("Connected to TimescaleDB")

            # Connect to PostgreSQL
            await self.postgres.connect()
            logger.info("Connected to PostgreSQL")

            # Connect to Redis
            await self.redis.connect()
            logger.info("Connected to Redis")

        except Exception as e:
            logger.error("Failed to connect to databases", error=str(e))
            raise

    async def disconnect_all(self) -> None:
        """Disconnect from all connected databases"""
        try:
            if self.influxdb_enabled:
                await self.influxdb.disconnect()
            await self.timescale.disconnect()
            await self.postgres.disconnect()
            await self.redis.disconnect()
            logger.info("Disconnected from all databases")
        except Exception as e:
            logger.error("Error disconnecting from databases", error=str(e))

    async def check_health(self) -> Dict[str, bool]:
        """Check health of all enabled database connections"""
        health_status: Dict[str, bool] = {}

        if self.influxdb_enabled:
            try:
                health_status["influxdb"] = await self.influxdb.ping()
            except Exception:
                health_status["influxdb"] = False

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
