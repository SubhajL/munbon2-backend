"""Compatibility shim re-exporting water_planning_core.db.postgres_dsn."""

from water_planning_core.db.postgres_dsn import (
    PostgresDsn,
    PostgresDsnError,
    parse_postgres_dsn,
)

__all__ = ["PostgresDsn", "PostgresDsnError", "parse_postgres_dsn"]
