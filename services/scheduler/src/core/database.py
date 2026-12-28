from contextlib import asynccontextmanager
from typing import Any, AsyncGenerator, Optional

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import declarative_base

from .config import Settings, get_settings

# Create base class for legacy ORM models (never contains ControlBase tables)
Base = declarative_base()

_default_engine: Optional[AsyncEngine] = None
_default_session_factory: Optional[async_sessionmaker[AsyncSession]] = None


def create_scheduler_engine(settings: Settings) -> AsyncEngine:
    """Create an isolated async SQLAlchemy engine for a scheduler runtime."""
    return create_async_engine(
        settings.database_url,
        pool_size=settings.database_pool_size,
        max_overflow=settings.database_max_overflow,
        pool_pre_ping=True,
        echo=False,
        connect_args=dict(settings.database_connect_args),
    )


def create_session_factory(engine: Any) -> async_sessionmaker[AsyncSession]:
    """Create an async session factory bound to the supplied engine."""
    return async_sessionmaker(
        engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autocommit=False,
        autoflush=False,
    )


def _get_default_engine() -> Any:
    override = globals().get("engine")
    if override is not None:
        return override
    global _default_engine
    if _default_engine is None:
        _default_engine = create_scheduler_engine(get_settings())
    return _default_engine


def _get_default_session_factory() -> Any:
    for name in ("AsyncSessionLocal", "SessionLocal"):
        override = globals().get(name)
        if override is not None:
            return override
    global _default_session_factory
    if _default_session_factory is None:
        _default_session_factory = create_session_factory(_get_default_engine())
    return _default_session_factory


def reset_database_cache() -> None:
    global _default_engine, _default_session_factory
    _default_engine = None
    _default_session_factory = None


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """Dependency to get database session"""
    session_factory = _get_default_session_factory()
    async with session_factory() as session:
        try:
            yield session
        finally:
            await session.close()


@asynccontextmanager
async def get_db_context() -> AsyncGenerator[AsyncSession, None]:
    """Context manager for database session"""
    session_factory = _get_default_session_factory()
    async with session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def init_db() -> None:
    """Initialize legacy database tables"""
    active_engine = _get_default_engine()
    async with active_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def close_db() -> None:
    """Close default database connection if initialized"""
    global _default_engine, _default_session_factory
    if _default_engine is not None:
        await _default_engine.dispose()
        _default_engine = None
        _default_session_factory = None


def __getattr__(name: str) -> Any:
    if name == "engine":
        return _get_default_engine()
    if name in ("AsyncSessionLocal", "SessionLocal"):
        return _get_default_session_factory()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
