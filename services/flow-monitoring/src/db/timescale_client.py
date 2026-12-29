import asyncio
from datetime import datetime
import re
from typing import Any, Dict, List, Optional
import asyncpg
import structlog

from ..config.settings import get_settings
from ..core.metrics import FlowMetrics, get_default_metrics
from .dsn import parse_asyncpg_dsn_kwargs
from .postgres_client import _resolve_pool_bounds

logger = structlog.get_logger()

_NON_MISSING_EXTENSION_TYPES = (
    PermissionError,
    TimeoutError,
    asyncio.TimeoutError,
    OSError,
    ConnectionError,
    asyncpg.InsufficientPrivilegeError,
    asyncpg.PostgresConnectionError,
    asyncpg.QueryCanceledError,
)


_TIMESCALE_CONTROL_FILE_RE = re.compile(
    r"^could not open extension control file\s+"
    r"(?:(?P<q>['\"])(?:[^'\"\\/\n]*[/\\])*timescaledb\.control(?P=q)"
    r"|(?:[^'\"\\/\n\s]*[/\\])*timescaledb\.control)"
    r":\s*(?:no such file or directory|no such file|does not exist|cannot find the file specified)\.?\Z",
    re.IGNORECASE | re.ASCII,
)
_TIMESCALE_EXT_ABSENT_RE = re.compile(
    r"^(?:extension\s+['\"]?timescaledb['\"]?\s+(?:is\s+)?(?:not available|not installed|does not exist)|timescaledb\s+extension\s+(?:is\s+)?(?:not available|not installed|does not exist))\.?\Z",
    re.IGNORECASE | re.ASCII,
)
_TIMESCALE_EXT_UNDEF_RE = re.compile(
    r"^(?:extension\s+['\"]?timescaledb['\"]?\s+(?:is\s+)?(?:not available|does not exist)|timescaledb\s+extension\s+(?:is\s+)?(?:not available|does not exist))\.?\Z",
    re.IGNORECASE | re.ASCII,
)


def _is_missing_timescale_extension_error(exc: Exception, *, operation: str) -> bool:
    """Narrow standalone compatibility check for missing TimescaleDB extension/function.

    Permission, timeout, connection, and unrelated SQL errors MUST propagate.
    """
    if isinstance(exc, _NON_MISSING_EXTENSION_TYPES):
        return False
    msg = str(exc).lower()
    if any(bad in msg for bad in ("permission denied", "timeout", "connection")):
        return False
    lines = [ln.strip() for ln in msg.splitlines() if ln.strip()]
    primary = re.sub(r"^error:\s*", "", lines[0], flags=re.ASCII) if lines else ""
    if operation == "create_extension":
        if isinstance(exc, asyncpg.UndefinedFileError):
            return bool(
                _TIMESCALE_CONTROL_FILE_RE.fullmatch(primary)
                or _TIMESCALE_EXT_UNDEF_RE.fullmatch(primary)
            )
        if isinstance(exc, asyncpg.FeatureNotSupportedError):
            return bool(
                _TIMESCALE_CONTROL_FILE_RE.fullmatch(primary)
                or _TIMESCALE_EXT_ABSENT_RE.fullmatch(primary)
            )
        if isinstance(exc, asyncpg.PostgresError):
            return False
        if type(exc) is Exception:
            return bool(
                _TIMESCALE_CONTROL_FILE_RE.fullmatch(primary)
                or _TIMESCALE_EXT_ABSENT_RE.fullmatch(primary)
            )
        return False
    if operation == "create_hypertable":
        if isinstance(exc, asyncpg.UndefinedFunctionError):
            return "create_hypertable" in msg
        if isinstance(exc, asyncpg.PostgresError):
            return False
        if type(exc) is Exception:
            return "create_hypertable" in msg and (
                "does not exist" in msg or "not available" in msg
            )
        return False
    return False


class TimescaleClient:
    """Async TimescaleDB client for aggregated hydraulic data"""

    def __init__(
        self,
        connection_url: Optional[str] = None,
        *,
        min_size: Optional[int] = None,
        max_size: Optional[int] = None,
        run_startup_ddl: Optional[bool] = None,
        strict_timescale: Optional[bool] = None,
        metrics: Optional[FlowMetrics] = None,
    ):
        settings = get_settings() if (
            connection_url is None
            or (max_size is None and min_size is None)
            or run_startup_ddl is None
            or strict_timescale is None
        ) else None
        self.connection_url = (
            connection_url if connection_url is not None else settings.timescale_url
        )
        default_max = settings.ts_pool_max if settings is not None else 20
        default_min = 5 if (min_size is None and max_size is not None) else (
            settings.ts_pool_min if settings is not None else 5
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
        self.strict_timescale = (
            strict_timescale
            if strict_timescale is not None
            else settings.strict_timescale
        )
        self._metrics = metrics
        self.pool: Optional[asyncpg.Pool] = None

    def _metrics_obj(self) -> FlowMetrics:
        return self._metrics if self._metrics is not None else get_default_metrics()

    async def connect(self) -> None:
        """Connect to TimescaleDB"""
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
                await self.ensure_timescale_schema(strict_timescale=self.strict_timescale)

        except BaseException as e:
            if pool is not None:
                try:
                    await pool.close()
                except BaseException as close_err:
                    logger.error(
                        "Failed to close TimescaleDB pool during connect rollback",
                        error_type=type(close_err).__name__,
                    )
            self.pool = None
            logger.error(
                "Failed to connect to TimescaleDB",
                error_type=type(e).__name__,
            )
            raise

    async def disconnect(self) -> None:
        """Disconnect from TimescaleDB"""
        pool = self.pool
        try:
            if pool is not None:
                await pool.close()
        finally:
            self.pool = None

    async def ping(self) -> bool:
        """Check if TimescaleDB is reachable"""
        if self.pool is None:
            return False
        try:
            async with self.pool.acquire() as conn:
                result = await conn.fetchval("SELECT 1")
                return result == 1
        except Exception as e:
            logger.error("TimescaleDB ping failed", error_type=type(e).__name__)
            return False

    async def verify_timescale_capabilities(self) -> Dict[str, bool]:
        """Read-only probe for TimescaleDB extension and required hypertables."""
        if self.pool is None:
            raise RuntimeError("TimescaleDB pool is not initialized")
        async with self.pool.acquire() as conn:
            ext_present = bool(
                await conn.fetchval(
                    "SELECT EXISTS(SELECT 1 FROM pg_extension WHERE extname = 'timescaledb')"
                )
            )
            if not ext_present:
                return {
                    "extension": False,
                    "flow_aggregates_hypertable": False,
                    "water_balance_hypertable": False,
                }
            fa_hypertable = bool(
                await conn.fetchval(
                    "SELECT EXISTS(SELECT 1 FROM timescaledb_information.hypertables "
                    "WHERE hypertable_name = $1)",
                    "flow_aggregates",
                )
            )
            wb_hypertable = bool(
                await conn.fetchval(
                    "SELECT EXISTS(SELECT 1 FROM timescaledb_information.hypertables "
                    "WHERE hypertable_name = $1)",
                    "water_balance",
                )
            )
            return {
                "extension": True,
                "flow_aggregates_hypertable": fa_hypertable,
                "water_balance_hypertable": wb_hypertable,
            }

    async def ensure_timescale_schema(self, *, strict_timescale: bool = True) -> None:
        """Provision TimescaleDB tables and hypertables.

        When ``strict_timescale=True`` (qualified monolith default), EVERY error
        propagates. Standalone compatibility (``strict_timescale=False``) narrows
        suppression strictly to missing-extension/function errors on extension
        creation and hypertable conversion.
        """
        if self.pool is None:
            raise RuntimeError("TimescaleDB pool is not initialized")
        async with self.pool.acquire() as conn:
            # Ensure Timescale extension exists
            try:
                await conn.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")
            except Exception as e:
                if strict_timescale or not _is_missing_timescale_extension_error(
                    e, operation="create_extension"
                ):
                    raise
                logger.warning(
                    "TimescaleDB extension unavailable; continuing in standalone compat mode",
                    error_type=type(e).__name__,
                )

            # Create flow aggregates table
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS flow_aggregates (
                    time TIMESTAMPTZ NOT NULL,
                    location_id UUID NOT NULL,
                    channel_id VARCHAR(50) DEFAULT 'main',
                    avg_flow_rate DECIMAL(10,3),
                    max_flow_rate DECIMAL(10,3),
                    min_flow_rate DECIMAL(10,3),
                    total_volume DECIMAL(12,3),
                    water_level DECIMAL(8,3),
                    quality_score DECIMAL(3,2),
                    PRIMARY KEY (time, location_id, channel_id)
                )
            ''')

            # Convert to hypertable if not already
            try:
                await conn.execute('''
                    SELECT create_hypertable(
                        'flow_aggregates', 
                        'time',
                        if_not_exists => TRUE,
                        chunk_time_interval => INTERVAL '1 day'
                    )
                ''')
            except Exception as e:
                if strict_timescale or not _is_missing_timescale_extension_error(
                    e, operation="create_hypertable"
                ):
                    raise
                logger.warning(
                    "Timescale extension not available; skipping hypertable for flow_aggregates",
                    error_type=type(e).__name__,
                )

            # Create water balance table
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS water_balance (
                    time TIMESTAMPTZ NOT NULL,
                    segment_id UUID NOT NULL,
                    inflow_volume DECIMAL(12,3),
                    outflow_volume DECIMAL(12,3),
                    balance_volume DECIMAL(12,3),
                    loss_volume DECIMAL(12,3),
                    efficiency_percent DECIMAL(5,2),
                    PRIMARY KEY (time, segment_id)
                )
            ''')

            # Convert to hypertable if not already
            try:
                await conn.execute('''
                    SELECT create_hypertable(
                        'water_balance', 
                        'time',
                        if_not_exists => TRUE,
                        chunk_time_interval => INTERVAL '1 day'
                    )
                ''')
            except Exception as e:
                if strict_timescale or not _is_missing_timescale_extension_error(
                    e, operation="create_hypertable"
                ):
                    raise
                logger.warning(
                    "Timescale extension not available; skipping hypertable for water_balance",
                    error_type=type(e).__name__,
                )

            # Create anomalies table
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS flow_anomalies (
                    time TIMESTAMPTZ NOT NULL,
                    location_id UUID NOT NULL,
                    anomaly_type VARCHAR(50) NOT NULL,
                    severity VARCHAR(20) NOT NULL,
                    detected_value DECIMAL(10,3),
                    expected_value DECIMAL(10,3),
                    deviation DECIMAL(10,3),
                    description TEXT,
                    resolved BOOLEAN DEFAULT FALSE,
                    resolved_at TIMESTAMPTZ,
                    PRIMARY KEY (time, location_id, anomaly_type)
                )
            ''')

            # Create indexes
            await conn.execute('''
                CREATE INDEX IF NOT EXISTS idx_flow_aggregates_location_time 
                ON flow_aggregates (location_id, time DESC)
            ''')

            await conn.execute('''
                CREATE INDEX IF NOT EXISTS idx_water_balance_segment_time 
                ON water_balance (segment_id, time DESC)
            ''')

            await conn.execute('''
                CREATE INDEX IF NOT EXISTS idx_flow_anomalies_unresolved 
                ON flow_anomalies (location_id, resolved) 
                WHERE resolved = FALSE
            ''')

    async def _create_tables(self) -> None:
        """Legacy helper delegating to ensure_timescale_schema."""
        await self.ensure_timescale_schema(strict_timescale=self.strict_timescale)

    async def insert_flow_aggregate(self, data: Dict[str, Any]) -> None:
        """Insert aggregated flow data"""
        m = self._metrics_obj()
        with m.db_operation_duration_seconds.labels(operation="insert", database="timescale").time():
            try:
                async with self.pool.acquire() as conn:
                    await conn.execute('''
                        INSERT INTO flow_aggregates (
                            time, location_id, channel_id, avg_flow_rate,
                            max_flow_rate, min_flow_rate, total_volume,
                            water_level, quality_score
                        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                        ON CONFLICT (time, location_id, channel_id) 
                        DO UPDATE SET
                            avg_flow_rate = EXCLUDED.avg_flow_rate,
                            max_flow_rate = EXCLUDED.max_flow_rate,
                            min_flow_rate = EXCLUDED.min_flow_rate,
                            total_volume = EXCLUDED.total_volume,
                            water_level = EXCLUDED.water_level,
                            quality_score = EXCLUDED.quality_score
                    ''',
                        data['time'], data['location_id'], data.get('channel_id', 'main'),
                        data['avg_flow_rate'], data['max_flow_rate'], data['min_flow_rate'],
                        data['total_volume'], data['water_level'], data.get('quality_score', 1.0)
                    )

                m.db_operations_total.labels(operation="insert", database="timescale", status="success").inc()

            except Exception as e:
                logger.error("Failed to insert flow aggregate", error_type=type(e).__name__)
                m.db_operations_total.labels(operation="insert", database="timescale", status="error").inc()
                raise

    async def get_flow_history(
        self,
        location_id: str,
        start_time: datetime,
        end_time: datetime,
        interval: str = '1 hour'
    ) -> List[Dict[str, Any]]:
        """Get historical flow data with time bucketing"""
        m = self._metrics_obj()
        with m.db_operation_duration_seconds.labels(operation="query", database="timescale").time():
            try:
                async with self.pool.acquire() as conn:
                    rows = await conn.fetch('''
                        SELECT 
                            time_bucket($1::interval, time) AS bucket,
                            location_id,
                            channel_id,
                            AVG(avg_flow_rate) AS avg_flow_rate,
                            MAX(max_flow_rate) AS max_flow_rate,
                            MIN(min_flow_rate) AS min_flow_rate,
                            SUM(total_volume) AS total_volume,
                            AVG(water_level) AS avg_water_level
                        FROM flow_aggregates
                        WHERE location_id = $2
                            AND time >= $3
                            AND time <= $4
                        GROUP BY bucket, location_id, channel_id
                        ORDER BY bucket DESC
                    ''', interval, location_id, start_time, end_time)

                    result = [dict(row) for row in rows]

                m.db_operations_total.labels(operation="query", database="timescale", status="success").inc()
                return result

            except Exception as e:
                logger.error("Failed to get flow history", error_type=type(e).__name__)
                m.db_operations_total.labels(operation="query", database="timescale", status="error").inc()
                raise

    async def insert_water_balance(self, data: Dict[str, Any]) -> None:
        """Insert water balance data"""
        m = self._metrics_obj()
        with m.db_operation_duration_seconds.labels(operation="insert", database="timescale").time():
            try:
                async with self.pool.acquire() as conn:
                    await conn.execute('''
                        INSERT INTO water_balance (
                            time, segment_id, inflow_volume, outflow_volume,
                            balance_volume, loss_volume, efficiency_percent
                        ) VALUES ($1, $2, $3, $4, $5, $6, $7)
                    ''',
                        data['time'], data['segment_id'], data['inflow_volume'],
                        data['outflow_volume'], data['balance_volume'],
                        data['loss_volume'], data['efficiency_percent']
                    )

                m.db_operations_total.labels(operation="insert", database="timescale", status="success").inc()

            except Exception as e:
                logger.error("Failed to insert water balance", error_type=type(e).__name__)
                m.db_operations_total.labels(operation="insert", database="timescale", status="error").inc()
                raise

    async def record_anomaly(self, anomaly: Dict[str, Any]) -> None:
        """Record a detected anomaly"""
        m = self._metrics_obj()
        with m.db_operation_duration_seconds.labels(operation="insert", database="timescale").time():
            try:
                async with self.pool.acquire() as conn:
                    await conn.execute('''
                        INSERT INTO flow_anomalies (
                            time, location_id, anomaly_type, severity,
                            detected_value, expected_value, deviation, description
                        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                    ''',
                        anomaly['time'], anomaly['location_id'], anomaly['anomaly_type'],
                        anomaly['severity'], anomaly['detected_value'], anomaly['expected_value'],
                        anomaly['deviation'], anomaly.get('description', '')
                    )

                m.db_operations_total.labels(operation="insert", database="timescale", status="success").inc()

            except Exception as e:
                logger.error("Failed to record anomaly", error_type=type(e).__name__)
                m.db_operations_total.labels(operation="insert", database="timescale", status="error").inc()
                raise
