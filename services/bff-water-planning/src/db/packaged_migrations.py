"""Packaged BFF migration resource helpers (works for regular & editable installs)."""

from __future__ import annotations

import importlib
from pathlib import Path

from .migration_runner import Migration, load_migration_manifest


def get_packaged_migrations_dir() -> Path:
    """Resolve the BFF migrations directory from the package search path."""
    pkg = __package__ or ""
    if pkg in ("", "db", "src.db"):
        return Path(__file__).resolve().parents[2] / "migrations"
    parent_pkg = pkg.rsplit(".", 1)[0]
    mig_module_name = f"{parent_pkg}.migrations"
    mig_pkg = importlib.import_module(mig_module_name)
    search_paths = list(getattr(mig_pkg, "__path__", ()))
    if not search_paths:
        raise FileNotFoundError(
            f"Migration package {mig_module_name!r} exposes no search path"
        )
    return Path(search_paths[0]).resolve()


def load_packaged_migration_manifest() -> tuple[Migration, ...]:
    """Load and verify the BFF SQL migration manifest independent of cwd."""
    return load_migration_manifest(get_packaged_migrations_dir())


__all__ = ["get_packaged_migrations_dir", "load_packaged_migration_manifest"]
