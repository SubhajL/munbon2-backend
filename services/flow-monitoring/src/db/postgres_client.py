from typing import List, Dict, Any, Optional
import asyncpg
import structlog
from uuid import UUID

from ..config.settings import get_settings
from ..core.metrics import FlowMetrics, get_default_metrics
from .dsn import parse_asyncpg_dsn_kwargs

logger = structlog.get_logger()


def _validate_pool_size(
    value: Optional[int], name: str
) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _resolve_pool_bounds(
    min_size: Optional[int],
    max_size: Optional[int],
    *,
    default_max: int,
    default_min: Optional[int] = None,
) -> tuple[int, int]:
    explicit_max = _validate_pool_size(max_size, "max_size")
    resolved_max = explicit_max if explicit_max is not None else default_max
    if isinstance(resolved_max, bool) or not isinstance(resolved_max, int) or resolved_max <= 0:
        raise ValueError("max_size must be a positive integer")

    explicit_min = _validate_pool_size(min_size, "min_size")
    if explicit_min is not None:
        resolved_min = explicit_min
        if resolved_min > resolved_max:
            raise ValueError("min_size must not exceed max_size")
    else:
        base_min = default_min if default_min is not None else 5
        if isinstance(base_min, bool) or not isinstance(base_min, int) or base_min <= 0:
            base_min = 5
        resolved_min = min(base_min, resolved_max)
    return resolved_min, resolved_max


class PostgresClient:
    """Async PostgreSQL client for configuration and metadata"""

    def __init__(
        self,
        connection_url: Optional[str] = None,
        *,
        min_size: Optional[int] = None,
        max_size: Optional[int] = None,
        run_startup_ddl: Optional[bool] = None,
        metrics: Optional[FlowMetrics] = None,
    ):
        settings = get_settings() if (
            connection_url is None
            or (max_size is None and min_size is None)
            or run_startup_ddl is None
        ) else None
        self.connection_url = (
            connection_url if connection_url is not None else settings.postgres_url
        )
        default_max = settings.pg_pool_max if settings is not None else 15
        default_min = 5 if (min_size is None and max_size is not None) else (
            settings.pg_pool_min if settings is not None else 5
        )
        self.min_size, self.max_size = _resolve_pool_bounds(
            min_size,
            max_size,
            default_max=default_max,
            default_min=default_min,
        )
        self.run_startup_ddl = (
            run_startup_ddl if run_startup_ddl is not None else settings.run_startup_ddl
        )
        self._metrics = metrics
        self.pool: Optional[asyncpg.Pool] = None

    def _metrics_obj(self) -> FlowMetrics:
        return self._metrics if self._metrics is not None else get_default_metrics()

    async def connect(self) -> None:
        """Connect to PostgreSQL"""
        dsn_kwargs = parse_asyncpg_dsn_kwargs(self.connection_url)
        pool = None
        try:
            pool = await asyncpg.create_pool(
                **dsn_kwargs,
                min_size=self.min_size,
                max_size=self.max_size,
                command_timeout=60,
            )
            self.pool = pool

            if self.run_startup_ddl:
                await self.ensure_operational_schema()

        except BaseException as e:
            if pool is not None:
                try:
                    await pool.close()
                except BaseException as close_err:
                    logger.error(
                        "Failed to close PostgreSQL pool during connect rollback",
                        error_type=type(close_err).__name__,
                    )
            self.pool = None
            logger.error(
                "Failed to connect to PostgreSQL",
                error_type=type(e).__name__,
            )
            raise

    async def ensure_operational_schema(self) -> None:
        """Create operational tables idempotently (explicit provisioning path)."""
        if self.pool is None:
            raise RuntimeError("PostgreSQL pool is not initialized")
        await self._create_tables()

    async def disconnect(self) -> None:
        """Disconnect from PostgreSQL"""
        pool = self.pool
        try:
            if pool is not None:
                await pool.close()
        finally:
            self.pool = None

    async def ping(self) -> bool:
        """Check if PostgreSQL is reachable"""
        if self.pool is None:
            return False
        try:
            async with self.pool.acquire() as conn:
                result = await conn.fetchval("SELECT 1")
                return result == 1
        except Exception as e:
            logger.error("PostgreSQL ping failed", error_type=type(e).__name__)
            return False

    async def _create_tables(self) -> None:
        """Create necessary tables"""
        async with self.pool.acquire() as conn:
            # Create sensor configuration table
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS flow_sensors (
                    sensor_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                    sensor_type VARCHAR(50) NOT NULL,
                    location_id UUID NOT NULL,
                    channel_id VARCHAR(50) DEFAULT 'main',
                    manufacturer VARCHAR(100),
                    model VARCHAR(100),
                    serial_number VARCHAR(100),
                    installation_date DATE,
                    calibration_date DATE,
                    calibration_params JSONB,
                    status VARCHAR(20) DEFAULT 'active',
                    metadata JSONB,
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    updated_at TIMESTAMPTZ DEFAULT NOW()
                )
            ''')

            # Create monitoring locations table
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS monitoring_locations (
                    location_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                    location_name VARCHAR(200) NOT NULL,
                    location_type VARCHAR(50) NOT NULL,
                    channel_id VARCHAR(50) DEFAULT 'main',
                    latitude DECIMAL(10,8),
                    longitude DECIMAL(11,8),
                    elevation DECIMAL(8,2),
                    upstream_locations UUID[],
                    downstream_locations UUID[],
                    hydraulic_params JSONB,
                    metadata JSONB,
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    updated_at TIMESTAMPTZ DEFAULT NOW()
                )
            ''')

            # Create hydraulic models table
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS hydraulic_models (
                    model_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                    model_name VARCHAR(200) NOT NULL,
                    model_type VARCHAR(50) NOT NULL,
                    location_id UUID NOT NULL,
                    parameters JSONB NOT NULL,
                    version INTEGER DEFAULT 1,
                    is_active BOOLEAN DEFAULT TRUE,
                    accuracy_metrics JSONB,
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    updated_at TIMESTAMPTZ DEFAULT NOW()
                )
            ''')

            # Create calibration history table
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS calibration_history (
                    calibration_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                    sensor_id UUID NOT NULL REFERENCES flow_sensors(sensor_id),
                    calibration_date TIMESTAMPTZ NOT NULL,
                    calibration_type VARCHAR(50) NOT NULL,
                    old_params JSONB,
                    new_params JSONB,
                    performed_by VARCHAR(100),
                    notes TEXT,
                    created_at TIMESTAMPTZ DEFAULT NOW()
                )
            ''')

            # Create indexes
            await conn.execute('''
                CREATE INDEX IF NOT EXISTS idx_flow_sensors_location 
                ON flow_sensors (location_id, status)
            ''')

            await conn.execute('''
                CREATE INDEX IF NOT EXISTS idx_monitoring_locations_type 
                ON monitoring_locations (location_type)
            ''')

            await conn.execute('''
                CREATE INDEX IF NOT EXISTS idx_hydraulic_models_location 
                ON hydraulic_models (location_id, is_active)
            ''')

    async def get_sensor_config(self, sensor_id: UUID) -> Optional[Dict[str, Any]]:
        """Get sensor configuration"""
        m = self._metrics_obj()
        with m.db_operation_duration_seconds.labels(operation="query", database="postgres").time():
            try:
                async with self.pool.acquire() as conn:
                    row = await conn.fetchrow('''
                        SELECT * FROM flow_sensors WHERE sensor_id = $1
                    ''', sensor_id)

                    if row:
                        result = dict(row)
                        m.db_operations_total.labels(operation="query", database="postgres", status="success").inc()
                        return result

                    return None

            except Exception as e:
                logger.error("Failed to get sensor config", error_type=type(e).__name__)
                m.db_operations_total.labels(operation="query", database="postgres", status="error").inc()
                raise

    async def get_location_sensors(self, location_id: UUID) -> List[Dict[str, Any]]:
        """Get all sensors for a location"""
        m = self._metrics_obj()
        with m.db_operation_duration_seconds.labels(operation="query", database="postgres").time():
            try:
                async with self.pool.acquire() as conn:
                    rows = await conn.fetch('''
                        SELECT * FROM flow_sensors 
                        WHERE location_id = $1 AND status = 'active'
                        ORDER BY sensor_type, channel_id
                    ''', location_id)

                    result = [dict(row) for row in rows]
                    m.db_operations_total.labels(operation="query", database="postgres", status="success").inc()
                    return result

            except Exception as e:
                logger.error("Failed to get location sensors", error_type=type(e).__name__)
                m.db_operations_total.labels(operation="query", database="postgres", status="error").inc()
                raise

    async def get_monitoring_location(self, location_id: UUID) -> Optional[Dict[str, Any]]:
        """Get monitoring location details"""
        m = self._metrics_obj()
        with m.db_operation_duration_seconds.labels(operation="query", database="postgres").time():
            try:
                async with self.pool.acquire() as conn:
                    row = await conn.fetchrow('''
                        SELECT * FROM monitoring_locations WHERE location_id = $1
                    ''', location_id)

                    if row:
                        result = dict(row)
                        m.db_operations_total.labels(operation="query", database="postgres", status="success").inc()
                        return result

                    return None

            except Exception as e:
                logger.error("Failed to get monitoring location", error_type=type(e).__name__)
                m.db_operations_total.labels(operation="query", database="postgres", status="error").inc()
                raise

    async def get_hydraulic_model(self, location_id: UUID) -> Optional[Dict[str, Any]]:
        """Get active hydraulic model for a location"""
        m = self._metrics_obj()
        with m.db_operation_duration_seconds.labels(operation="query", database="postgres").time():
            try:
                async with self.pool.acquire() as conn:
                    row = await conn.fetchrow('''
                        SELECT * FROM hydraulic_models 
                        WHERE location_id = $1 AND is_active = TRUE
                        ORDER BY version DESC
                        LIMIT 1
                    ''', location_id)

                    if row:
                        result = dict(row)
                        m.db_operations_total.labels(operation="query", database="postgres", status="success").inc()
                        return result

                    return None

            except Exception as e:
                logger.error("Failed to get hydraulic model", error_type=type(e).__name__)
                m.db_operations_total.labels(operation="query", database="postgres", status="error").inc()
                raise

    async def update_sensor_calibration(
        self,
        sensor_id: UUID,
        calibration_params: Dict[str, Any],
        performed_by: str
    ) -> None:
        """Update sensor calibration parameters"""
        m = self._metrics_obj()
        with m.db_operation_duration_seconds.labels(operation="update", database="postgres").time():
            try:
                async with self.pool.acquire() as conn:
                    async with conn.transaction():
                        # Get current params
                        old_params = await conn.fetchval('''
                            SELECT calibration_params FROM flow_sensors WHERE sensor_id = $1
                        ''', sensor_id)

                        # Update sensor
                        await conn.execute('''
                            UPDATE flow_sensors 
                            SET calibration_params = $1,
                                calibration_date = NOW(),
                                updated_at = NOW()
                            WHERE sensor_id = $2
                        ''', calibration_params, sensor_id)

                        # Record history
                        await conn.execute('''
                            INSERT INTO calibration_history (
                                sensor_id, calibration_date, calibration_type,
                                old_params, new_params, performed_by
                            ) VALUES ($1, NOW(), 'manual', $2, $3, $4)
                        ''', sensor_id, old_params, calibration_params, performed_by)

                m.db_operations_total.labels(operation="update", database="postgres", status="success").inc()

            except Exception as e:
                logger.error("Failed to update sensor calibration", error_type=type(e).__name__)
                m.db_operations_total.labels(operation="update", database="postgres", status="error").inc()
                raise
