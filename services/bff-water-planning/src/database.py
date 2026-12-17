from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, AsyncGenerator, Optional


class Database:
    """
    Fail-closed adapter delegating get_connection() to the lifespan-owned
    DatabaseManager so routes/queries never leak per-call asyncpg pools.
    """

    def __init__(self, db_manager: Optional[Any] = None):
        if db_manager is None:
            raise RuntimeError(
                "Standalone Database() instantiation is disabled; inject app.state.db_manager"
            )
        self._db_manager = db_manager

    @asynccontextmanager
    async def get_connection(self) -> AsyncGenerator[Any, None]:
        """Yield a connection from the injected lifespan DatabaseManager pool."""
        async with self._db_manager.get_connection() as conn:
            yield conn

    async def close(self) -> None:
        """No-op: pool lifecycle is owned by FastAPI lifespan."""
        return None
