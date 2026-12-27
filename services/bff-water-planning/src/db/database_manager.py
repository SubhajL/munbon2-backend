import asyncio
import asyncpg
from typing import Dict, List, Optional, Any, AsyncGenerator, Callable
from datetime import datetime
import redis.asyncio as redis
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from contextlib import asynccontextmanager

from ..core import get_logger
from ..config import get_settings
from .postgres_dsn import parse_postgres_dsn
from .repository import (
    SectionRepository, DemandRepository, PerformanceRepository,
    GateMappingRepository, GateDemandRepository
)

logger = get_logger(__name__)


class DatabaseManager:
    """Manages database connections and operations (pool-clamped, ownership-safe)."""

    def __init__(
        self,
        *,
        settings_getter: Optional[Callable[[], Any]] = None,
        redis_client: Optional[Any] = None,
    ) -> None:
        self.logger = logger.bind(component="database_manager")
        self._settings_getter = settings_getter
        self._owns_redis_client = redis_client is None
        self._pg_pool: Optional[asyncpg.Pool] = None
        self._redis_client: Optional[Any] = redis_client
        self.engine = None
        self.async_session = None

    def _active_settings(self) -> Any:
        if callable(self._settings_getter):
            return self._settings_getter()
        from ..config import get_settings

        return get_settings()

    async def initialize(self):
        """Initialize database connections with bounded monolith pools & rollback on error."""
        if self._pg_pool is not None and self.engine is not None:
            return
        cfg = self._active_settings()
        raw_max = max(1, int(cfg.db_pool_max_size))
        raw_min = min(max(1, int(cfg.db_pool_min_size)), raw_max)
        sa_max = max(1, int(cfg.sa_pool_max or raw_max))
        sa_min = min(max(1, int(cfg.db_pool_min_size)), sa_max)
        sa_overflow = max(0, sa_max - sa_min)
        try:
            postgres_dsn = parse_postgres_dsn(cfg.postgres_url)
            pool_connect_args = postgres_dsn.asyncpg_connect_args()
            pool_server_settings = {
                "application_name": "bff-water-planning",
                "idle_in_transaction_session_timeout": "300000",
                "statement_timeout": "60000",
                **pool_connect_args.pop("server_settings", {}),
            }

            self._pg_pool = await asyncpg.create_pool(
                **pool_connect_args,
                min_size=raw_min,
                max_size=raw_max,
                max_queries=cfg.db_pool_max_queries,
                max_inactive_connection_lifetime=cfg.db_pool_max_inactive_connection_lifetime,
                timeout=60,
                command_timeout=60,
                server_settings=pool_server_settings,
            )

            engine_connect_args = postgres_dsn.sqlalchemy_connect_args()
            engine_server_settings = {
                "idle_in_transaction_session_timeout": "300000",
                "statement_timeout": "60000",
                **engine_connect_args.pop("server_settings", {}),
            }
            self.engine = create_async_engine(
                postgres_dsn.sqlalchemy_url(),
                echo=False,
                pool_pre_ping=True,
                pool_size=sa_min,
                max_overflow=sa_overflow,
                pool_timeout=30,
                pool_recycle=3600,
                connect_args={
                    **engine_connect_args,
                    "timeout": 60,
                    "command_timeout": 60,
                    "server_settings": engine_server_settings,
                },
            )

            self.async_session = async_sessionmaker(
                self.engine,
                class_=AsyncSession,
                expire_on_commit=False,
            )

            if self._owns_redis_client:
                self._redis_client = await redis.from_url(
                    cfg.redis_url,
                    encoding="utf-8",
                    decode_responses=True,
                )

            await self._test_connections()
            self.logger.info("Database connections initialized")
        except BaseException as e:
            if isinstance(e, Exception):
                self.logger.error(
                    "Failed to initialize databases", error_type=type(e).__name__
                )
            await self.close()
            raise

    async def close(self):
        """Close owned database connections independently and reset handles."""
        pg_pool = self._pg_pool
        engine = self.engine
        redis_client = self._redis_client
        self._pg_pool = None
        self.engine = None
        self.async_session = None
        self._redis_client = None

        if pg_pool is not None:
            try:
                await pg_pool.close()
            except Exception as exc:
                self.logger.error(
                    "Failed to close PostgreSQL pool", error_type=type(exc).__name__
                )

        if engine is not None:
            try:
                await engine.dispose()
            except Exception as exc:
                self.logger.error(
                    "Failed to dispose SQLAlchemy engine", error_type=type(exc).__name__
                )

        if self._owns_redis_client and redis_client is not None:
            try:
                await redis_client.close()
            except Exception as exc:
                self.logger.error(
                    "Failed to close Redis client", error_type=type(exc).__name__
                )

        self.logger.info("Database connections closed")
    
    async def _test_connections(self):
        """Test database connections"""
        # Test PostgreSQL
        async with self._pg_pool.acquire() as conn:
            result = await conn.fetchval("SELECT 1")
            assert result == 1
        
        # Test Redis
        await self._redis_client.ping()
    
    async def check_health(self) -> Dict[str, bool]:
        """Check health of all database connections"""
        health = {
            "postgres": False,
            "redis": False
        }
        
        try:
            # Check PostgreSQL
            if self._pg_pool:
                async with self._pg_pool.acquire() as conn:
                    await conn.fetchval("SELECT 1")
                    health["postgres"] = True
        except Exception as e:
            self.logger.error("PostgreSQL health check failed", error_type=type(e).__name__)
        
        try:
            # Check Redis
            if self._redis_client:
                await self._redis_client.ping()
                health["redis"] = True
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
        
        async with self._pg_pool.acquire() as conn:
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
        
        async with self._pg_pool.acquire() as conn:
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
                datetime.utcnow()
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
                datetime.utcnow()
            )
            return performance_id
    
    async def get_performance_history(
        self,
        section_id: str,
        weeks: int = 4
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
        self,
        latitude: float,
        longitude: float,
        radius_km: float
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
        self,
        section_id: str,
        gate_id: str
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
            section_id
        ]
        return path
    
    @asynccontextmanager
    async def get_connection(self):
        """Yield a raw asyncpg connection from the pool (fail-closed).

        Until Wave 2.6b this method did not exist: daily_demand_calculator's
        real-mode path raised AttributeError on every call and fell into its
        fabricate-on-failure fallback.
        """
        if self._pg_pool is None:
            raise RuntimeError(
                "DatabaseManager is not initialized - call initialize() first"
            )
        async with self._pg_pool.acquire() as conn:
            yield conn

    async def fetch_one(self, query: str, *args: Any) -> Optional[Any]:
        """Acquire a connection, run fetchrow, and release immediately."""
        async with self.get_connection() as conn:
            return await conn.fetchrow(query, *args)

    async def fetch_all(self, query: str, *args: Any) -> List[Any]:
        """Acquire a connection, run fetch, and release immediately."""
        async with self.get_connection() as conn:
            return list(await conn.fetch(query, *args))

    async def execute(self, query: str, *args: Any) -> Any:
        """Acquire a connection, run execute, and release immediately."""
        async with self.get_connection() as conn:
            return await conn.execute(query, *args)

    def get_redis_client(self):
        if self._redis_client is None:
            raise RuntimeError(
                "DatabaseManager is not initialized - call initialize() first"
            )
        return self._redis_client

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

    @asynccontextmanager
    async def get_section_performance_repository(self):
        """Compatibility alias matching water_planning_core callers."""
        async with self.get_session() as session:
            yield PerformanceRepository(session)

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
