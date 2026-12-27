import asyncio
import asyncpg
from typing import Dict, List, Optional, Any, AsyncGenerator, Callable
from datetime import datetime
import redis.asyncio as redis
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from contextlib import asynccontextmanager

from ..core import get_logger
from ..config import get_settings
from .models import Base
from .postgres_dsn import parse_postgres_dsn
from .repository import (
    SectionRepository,
    DemandRepository,
    PerformanceRepository,
    GateMappingRepository,
    GateDemandRepository,
)

logger = get_logger(__name__)


def _unwrap_url(value: Any) -> str:
    if hasattr(value, "get_secret_value"):
        return str(value.get_secret_value())
    return str(value)


class DatabaseManager:
    """Manages bounded database and Redis connections with deterministic cleanup."""

    def __init__(
        self,
        *,
        app_settings: Optional[Any] = None,
        settings_getter: Optional[Callable[[], Any]] = None,
    ):
        self._app_settings = app_settings
        self._settings_getter = settings_getter
        self.logger = logger.bind(component="database_manager")
        self._pg_pool: Optional[asyncpg.Pool] = None
        self._requirement_source_pool: Optional[asyncpg.Pool] = None
        self._redis_client: Optional[redis.Redis] = None
        self.engine = None
        self.async_session = None

    def _active_settings(self):
        if self._app_settings is not None:
            return self._app_settings
        if callable(self._settings_getter):
            return self._settings_getter()
        # Preserve standalone monkeypatches on ``database_manager.settings``
        if "settings" in globals():
            return globals()["settings"]
        return get_settings()

    async def initialize(self):
        """Initialize bounded database and Redis connections (cleans up on failure)."""
        cfg = self._active_settings()
        raw_pool_max = int(getattr(cfg, "raw_pool_max", 20))
        raw_pool_min = min(int(getattr(cfg, "raw_pool_min", 1)), raw_pool_max)
        sa_pool_max = int(getattr(cfg, "sa_pool_max", 5))
        source_pool_max = int(getattr(cfg, "source_pool_max", 5))
        source_pool_min = min(
            int(getattr(cfg, "source_pool_min", 1)), max(source_pool_max, 1)
        )
        if raw_pool_max < 1:
            raise ValueError("raw_pool_max must be >= 1")
        if sa_pool_max < 1:
            raise ValueError("sa_pool_max must be >= 1")
        if cfg.daily_requirement_enabled and source_pool_max < 1:
            raise ValueError(
                "source_pool_max must be >= 1 when DAILY_REQUIREMENT_ENABLED=true"
            )

        try:
            postgres_dsn = parse_postgres_dsn(_unwrap_url(cfg.postgres_url))

            self._pg_pool = await asyncpg.create_pool(
                **postgres_dsn.asyncpg_connect_args(),
                min_size=raw_pool_min,
                max_size=raw_pool_max,
                command_timeout=60,
            )

            if cfg.daily_requirement_enabled:
                if not cfg.requirement_source_postgres_url:
                    raise RuntimeError(
                        "REQUIREMENT_SOURCE_POSTGRES_URL is required when "
                        "DAILY_REQUIREMENT_ENABLED=true"
                    )
                source_dsn = parse_postgres_dsn(
                    _unwrap_url(cfg.requirement_source_postgres_url)
                )
                self._requirement_source_pool = await asyncpg.create_pool(
                    **source_dsn.asyncpg_connect_args(),
                    min_size=source_pool_min,
                    max_size=source_pool_max,
                    command_timeout=60,
                )

            # Bounded SQLAlchemy async pool (no unbounded NullPool).
            self.engine = create_async_engine(
                postgres_dsn.sqlalchemy_url(),
                echo=cfg.environment == "development",
                pool_pre_ping=True,
                pool_size=sa_pool_max,
                max_overflow=0,
                connect_args=postgres_dsn.sqlalchemy_connect_args(),
            )

            self.async_session = async_sessionmaker(
                self.engine, class_=AsyncSession, expire_on_commit=False
            )

            self._redis_client = await redis.from_url(
                _unwrap_url(cfg.redis_url), encoding="utf-8", decode_responses=True
            )

            if getattr(cfg, "effective_enable_dev_ddl", cfg.environment == "development"):
                async with self.engine.begin() as conn:
                    await conn.run_sync(Base.metadata.create_all)

            await self._test_connections()
            self.logger.info("Database connections initialized")

        except BaseException as exc:
            self.logger.error(
                "Failed to initialize databases", error_type=type(exc).__name__
            )
            await self.close()
            raise

    async def close(self):
        """Close every acquired handle independently and clear all references."""
        pg_pool = self._pg_pool
        source_pool = self._requirement_source_pool
        engine = self.engine
        redis_client = self._redis_client

        self._pg_pool = None
        self._requirement_source_pool = None
        self.engine = None
        self.async_session = None
        self._redis_client = None

        for label, resource, method in (
            ("postgres_pool", pg_pool, "close"),
            ("requirement_source_pool", source_pool, "close"),
            ("sqlalchemy_engine", engine, "dispose"),
            ("redis_client", redis_client, "close"),
        ):
            if resource is None:
                continue
            try:
                await getattr(resource, method)()
            except Exception as exc:
                self.logger.warning(
                    "Failed closing database resource",
                    resource=label,
                    error_type=type(exc).__name__,
                )

        self.logger.info("Database connections closed")

    async def _test_connections(self):
        """Affirmative probe of PostgreSQL, enabled source pool, and Redis."""
        if self._pg_pool is None:
            raise RuntimeError("PostgreSQL pool is not initialized")
        async with asyncio.timeout(5.0):
            async with self._pg_pool.acquire() as conn:
                result = await conn.fetchval("SELECT 1")
                if result != 1:
                    raise RuntimeError("PostgreSQL readiness probe returned unexpected result")

        cfg = self._active_settings()
        if cfg.daily_requirement_enabled:
            if self._requirement_source_pool is None:
                raise RuntimeError("Requirement source pool is not initialized")
            async with asyncio.timeout(5.0):
                async with self._requirement_source_pool.acquire() as conn:
                    src_result = await conn.fetchval("SELECT 1")
                    if src_result != 1:
                        raise RuntimeError(
                            "Requirement source PostgreSQL probe returned unexpected result"
                        )

        if self._redis_client is None:
            raise RuntimeError("Redis client is not initialized")
        async with asyncio.timeout(5.0):
            pong = await self._redis_client.ping()
            if pong is not True:
                raise RuntimeError("Redis ping returned unexpected result")

    async def check_health(self) -> Dict[str, bool]:
        """Check health of all required database and Redis connections."""
        cfg = self._active_settings()
        health = {"postgres": False, "redis": False}
        if cfg.daily_requirement_enabled:
            health["requirement_source_postgres"] = False

        try:
            if self._pg_pool is not None:
                async with asyncio.timeout(3.0):
                    async with self._pg_pool.acquire() as conn:
                        health["postgres"] = (await conn.fetchval("SELECT 1")) == 1
        except Exception as e:
            self.logger.error(
                "PostgreSQL health check failed", error_type=type(e).__name__
            )

        if cfg.daily_requirement_enabled:
            try:
                if self._requirement_source_pool is not None:
                    async with asyncio.timeout(3.0):
                        async with self._requirement_source_pool.acquire() as conn:
                            health["requirement_source_postgres"] = (
                                await conn.fetchval("SELECT 1")
                            ) == 1
            except Exception as e:
                self.logger.error(
                    "Requirement source PostgreSQL health check failed",
                    error_type=type(e).__name__,
                )

        try:
            if self._redis_client is not None:
                async with asyncio.timeout(3.0):
                    health["redis"] = (await self._redis_client.ping()) is True
        except Exception as e:
            self.logger.error("Redis health check failed", error_type=type(e).__name__)

        return health

    # Section operations
    async def get_section(self, section_id: str) -> Optional[Dict]:
        """Get section details from database"""
        query = """
        SELECT 
            section_id,
            zone,
            area_hectares,
            crop_type,
            soil_type,
            elevation_m,
            delivery_gate,
            ST_AsGeoJSON(geometry) as geometry,
            created_at,
            updated_at
        FROM sections
        WHERE section_id = $1
        """

        async with self.get_connection() as conn:
            row = await conn.fetchrow(query, section_id)
            if row:
                return dict(row)
            return None

    async def get_sections_by_zone(self, zone: int) -> List[Dict]:
        """Get all sections in a zone"""
        query = """
        SELECT 
            section_id,
            zone,
            area_hectares,
            crop_type,
            soil_type,
            elevation_m,
            delivery_gate,
            ST_AsGeoJSON(geometry) as geometry
        FROM sections
        WHERE zone = $1
        ORDER BY section_id
        """

        async with self.get_connection() as conn:
            rows = await conn.fetch(query, zone)
            return [dict(row) for row in rows]

    # Cache operations
    async def get_cached(self, key: str) -> Optional[Any]:
        """Get value from cache"""
        try:
            value = await self._redis_client.get(key)
            return value
        except Exception as e:
            self.logger.error("Cache get failed", key=key, error_type=type(e).__name__)
            return None

    async def set_cached(self, key: str, value: Any, ttl: int = None):
        """Set value in cache with optional TTL"""
        try:
            if ttl is None:
                ttl = self._active_settings().cache_ttl_seconds

            await self._redis_client.setex(key, ttl, value)
        except Exception as e:
            self.logger.error("Cache set failed", key=key, error_type=type(e).__name__)

    async def delete_cached(self, pattern: str):
        """Delete cached values matching pattern"""
        try:
            keys = await self._redis_client.keys(pattern)
            if keys:
                await self._redis_client.delete(*keys)
        except Exception as e:
            self.logger.error("Cache delete failed", pattern=pattern, error_type=type(e).__name__)

    # Demand operations
    async def save_demand(self, demand: Dict) -> str:
        """Save demand to database"""
        query = """
        INSERT INTO demands (
            section_id,
            week,
            volume_m3,
            priority,
            priority_class,
            crop_type,
            growth_stage,
            created_at
        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
        RETURNING demand_id
        """

        async with self._pg_pool.acquire() as conn:
            demand_id = await conn.fetchval(
                query,
                demand["section_id"],
                demand["week"],
                demand["volume_m3"],
                demand["final_priority"],
                demand["priority_class"],
                demand["crop_type"],
                demand["growth_stage"],
                datetime.utcnow(),
            )
            return demand_id

    # Performance operations
    async def save_performance(self, performance: Dict) -> str:
        """Save section performance data"""
        query = """
        INSERT INTO section_performance (
            section_id,
            week,
            planned_m3,
            delivered_m3,
            efficiency,
            deficit_m3,
            created_at
        ) VALUES ($1, $2, $3, $4, $5, $6, $7)
        RETURNING performance_id
        """

        async with self._pg_pool.acquire() as conn:
            performance_id = await conn.fetchval(
                query,
                performance["section_id"],
                performance["week"],
                performance["planned_m3"],
                performance["delivered_m3"],
                performance["efficiency"],
                performance["deficit_m3"],
                datetime.utcnow(),
            )
            return performance_id

    async def get_performance_history(
        self, section_id: str, weeks: int = 4
    ) -> List[Dict]:
        """Get historical performance for a section"""
        query = """
        SELECT 
            week,
            planned_m3,
            delivered_m3,
            efficiency,
            deficit_m3,
            created_at
        FROM section_performance
        WHERE section_id = $1
        ORDER BY created_at DESC
        LIMIT $2
        """

        async with self._pg_pool.acquire() as conn:
            rows = await conn.fetch(query, section_id, weeks)
            return [dict(row) for row in rows]

    # Spatial operations
    async def find_sections_near_point(
        self, latitude: float, longitude: float, radius_km: float
    ) -> List[Dict]:
        """Find sections within radius of a point"""
        query = """
        SELECT 
            section_id,
            zone,
            area_hectares,
            ST_Distance(
                geometry::geography,
                ST_SetSRID(ST_MakePoint($2, $1), 4326)::geography
            ) / 1000 as distance_km
        FROM sections
        WHERE ST_DWithin(
            geometry::geography,
            ST_SetSRID(ST_MakePoint($2, $1), 4326)::geography,
            $3 * 1000
        )
        ORDER BY distance_km
        """

        async with self._pg_pool.acquire() as conn:
            rows = await conn.fetch(query, latitude, longitude, radius_km)
            return [dict(row) for row in rows]

    async def get_delivery_path(
        self, section_id: str, gate_id: str
    ) -> Optional[List[str]]:
        """Get optimal delivery path from gate to section"""
        # In production, would use PostGIS routing functions
        # For now, return simple path
        zone = int(section_id.split("_")[1])
        path = [
            "Source",
            "M(0,0)",
            "M(0,2)" if zone in [2, 3] else "M(0,5)",
            gate_id,
            f"Zone_{zone}_Node",
            section_id,
        ]
        return path

    @asynccontextmanager
    async def get_connection(self) -> AsyncGenerator[asyncpg.Connection, None]:
        """Yield a raw asyncpg connection from the pool (fail-closed).

        Several services (for example, query_optimizer) call this;
        until Wave 2.6b it did not exist, so every one of those call sites
        raised AttributeError and had never executed.
        """
        if self._pg_pool is None:
            raise RuntimeError(
                "DatabaseManager is not initialized - call initialize() first"
            )
        async with self._pg_pool.acquire() as conn:
            yield conn

    @asynccontextmanager
    async def get_requirement_source_connection(
        self,
    ) -> AsyncGenerator[asyncpg.Connection, None]:
        if self._requirement_source_pool is None:
            raise RuntimeError(
                "requirement source database is not initialized; enable and configure "
                "the daily requirement job"
            )
        async with self._requirement_source_pool.acquire() as conn:
            yield conn

    # Repository access methods
    @asynccontextmanager
    async def get_session(self):
        """Get database session for repository operations"""
        if self.async_session is None:
            raise RuntimeError(
                "DatabaseManager is not initialized - call initialize() first"
            )
        async with self.async_session() as session:
            yield session

    @asynccontextmanager
    async def get_section_repository(self):
        """Get section repository with session"""
        async with self.get_session() as session:
            yield SectionRepository(session)

    @asynccontextmanager
    async def get_demand_repository(self):
        """Get demand repository with session"""
        async with self.get_session() as session:
            yield DemandRepository(session)

    @asynccontextmanager
    async def get_performance_repository(self):
        """Get performance repository with session"""
        async with self.get_session() as session:
            yield PerformanceRepository(session)

    get_section_performance_repository = get_performance_repository

    @asynccontextmanager
    async def get_gate_mapping_repository(self):
        """Get gate mapping repository with session"""
        async with self.get_session() as session:
            yield GateMappingRepository(session)

    @asynccontextmanager
    async def get_gate_demand_repository(self):
        """Get gate demand repository with session"""
        async with self.get_session() as session:
            yield GateDemandRepository(session)


def __getattr__(name: str):
    if name == "settings":
        return get_settings()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
