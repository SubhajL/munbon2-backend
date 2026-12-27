"""W1-S2b tests for BFF water_planning_core shims, no create_all, and Docker wiring."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest


SERVICE_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.asyncio
async def test_bff_database_manager_never_runs_create_all_in_development(monkeypatch):
    from src.db import database_manager as module

    engine = Mock()
    engine.begin = Mock(side_effect=AssertionError("BFF must not invoke engine.begin/create_all"))
    redis_client = Mock()
    redis_client.ping = AsyncMock(return_value=True)
    pool_conn = Mock()
    pool_conn.fetchval = AsyncMock(return_value=1)
    pool = Mock()
    pool.acquire = Mock(return_value=AsyncMock(
        __aenter__=AsyncMock(return_value=pool_conn),
        __aexit__=AsyncMock(return_value=None),
    ))

    from src.config import get_settings
    monkeypatch.setattr(get_settings(), "environment", "development")
    monkeypatch.setattr(module.asyncpg, "create_pool", AsyncMock(return_value=pool))
    monkeypatch.setattr(module, "create_async_engine", Mock(return_value=engine))
    monkeypatch.setattr(module.redis, "from_url", AsyncMock(return_value=redis_client))

    manager = module.DatabaseManager()
    await manager.initialize()

    engine.begin.assert_not_called()


def test_bff_shims_reexport_canonical_water_planning_core_symbols():
    import water_planning_core.core.logging as wpc_logging
    import water_planning_core.db.models as wpc_models
    import water_planning_core.db.postgres_dsn as wpc_dsn
    import water_planning_core.db.repository as wpc_repo
    import water_planning_core.schemas as wpc_schemas
    import water_planning_core.schemas.auth as wpc_auth
    import water_planning_core.schemas.delivery as wpc_delivery
    import water_planning_core.schemas.demand as wpc_demand
    import water_planning_core.schemas.section as wpc_section
    import water_planning_core.schemas.spatial as wpc_spatial

    import src.core.logging as svc_logging
    import src.db.models as svc_models
    import src.db.postgres_dsn as svc_dsn
    import src.db.repository as svc_repo
    import src.schemas as svc_schemas
    import src.schemas.auth as svc_auth
    import src.schemas.delivery as svc_delivery
    import src.schemas.demand as svc_demand
    import src.schemas.planning_depth as svc_planning_depth
    import src.schemas.section as svc_section
    import src.schemas.spatial as svc_spatial

    assert svc_dsn.PostgresDsn is wpc_dsn.PostgresDsn
    assert svc_dsn.PostgresDsnError is wpc_dsn.PostgresDsnError
    assert svc_dsn.parse_postgres_dsn is wpc_dsn.parse_postgres_dsn

    for name in (
        "Base",
        "VersionedBase",
        "GATE_ID_PATTERN",
        "DatasetVersion",
        "SectionMasterVersion",
        "GateMappingVersion",
        "Section",
        "Demand",
        "SectionPerformance",
        "GateMapping",
        "GateDemand",
        "WeatherAdjustment",
    ):
        assert getattr(svc_models, name) is getattr(wpc_models, name), name

    for name in (
        "SectionRepository",
        "DemandRepository",
        "PerformanceRepository",
        "GateMappingRepository",
        "GateDemandRepository",
    ):
        assert getattr(svc_repo, name) is getattr(wpc_repo, name), name

    assert svc_auth.EffectiveRole is wpc_auth.EffectiveRole
    assert svc_auth.CANONICAL_ROLE_PROJECTIONS is wpc_auth.CANONICAL_ROLE_PROJECTIONS
    assert svc_auth.EffectivePrincipalProjection is wpc_auth.EffectivePrincipalProjection
    assert svc_planning_depth.EffectiveRole is wpc_auth.EffectiveRole
    assert svc_planning_depth.CANONICAL_ROLE_PROJECTIONS is wpc_auth.CANONICAL_ROLE_PROJECTIONS
    assert svc_planning_depth.EffectivePrincipalProjection is wpc_auth.EffectivePrincipalProjection

    assert svc_schemas.Section is wpc_schemas.Section
    assert svc_section.SectionType is wpc_section.SectionType
    assert svc_demand.DemandPriorityEnum is wpc_demand.DemandPriorityEnum
    assert svc_delivery.DeliveryPointType is wpc_delivery.DeliveryPointType
    assert svc_spatial.SpatialMappingType is wpc_spatial.SpatialMappingType

    assert callable(svc_logging.setup_logging)
    assert callable(svc_logging.get_logger)
    assert callable(wpc_logging.setup_logging)


def test_bff_logging_shim_delegates_settings_to_core(monkeypatch):
    import src.core.logging as svc_logging
    import water_planning_core.core.logging as wpc_logging

    captured: list[tuple[str, str]] = []

    def _fake_setup(*, log_level: str = "INFO", environment: str = "production") -> None:
        captured.append((log_level, environment))

    monkeypatch.setattr(wpc_logging, "setup_logging", _fake_setup)
    monkeypatch.setattr(svc_logging.settings, "log_level", "DEBUG")
    monkeypatch.setattr(svc_logging.settings, "environment", "development")
    svc_logging.setup_logging()
    assert captured == [("DEBUG", "development")]


def test_bff_postgres_dsn_shim_loads_via_spec_from_file_location():
    import importlib.util
    import sys

    dsn_path = SERVICE_ROOT / "src" / "db" / "postgres_dsn.py"
    spec = importlib.util.spec_from_file_location("bff_postgres_dsn_probe", dsn_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        parsed = module.parse_postgres_dsn("postgresql://planner@localhost:5432/munbon_dev")
        assert parsed.username == "planner"
        assert parsed.password is None
        assert parsed.database == "munbon_dev"
    finally:
        sys.modules.pop(spec.name, None)


def test_bff_dockerfile_and_compose_use_repo_root_and_offline_core_install():
    import subprocess

    dockerfile = (SERVICE_ROOT / "Dockerfile").read_text(encoding="utf-8")
    compose = (SERVICE_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    kong_compose = (SERVICE_ROOT / "docker-compose.kong.yml").read_text(encoding="utf-8")
    repo_root = SERVICE_ROOT.parents[1]
    dockerignore = (repo_root / ".dockerignore").read_text(encoding="utf-8")

    check_ignore = subprocess.run(
        ["git", "-C", str(repo_root), "check-ignore", "-q", ".dockerignore"],
        check=False,
    )
    assert check_ignore.returncode == 1, ".dockerignore must not be gitignored"

    assert "COPY services/bff-water-planning/requirements.txt ." in dockerfile
    assert "COPY packages/water-planning-core /tmp/packages/water-planning-core" in dockerfile
    assert "--no-index" in dockerfile
    assert "--no-build-isolation" in dockerfile
    assert "--no-deps" in dockerfile
    assert "python -m pip check" in dockerfile
    assert "COPY services/bff-water-planning/src/ ./src/" in dockerfile
    assert "COPY services/bff-water-planning/migrations/ ./migrations/" in dockerfile

    assert "context: ../.." in compose
    assert "dockerfile: services/bff-water-planning/Dockerfile" in compose
    assert kong_compose.count("context: ../..") == 2
    assert kong_compose.count("dockerfile: services/bff-water-planning/Dockerfile") == 2
    assert "context: .\n" not in kong_compose

    for entry in (".git", "**/node_modules", "**/.env"):
        assert entry in dockerignore.splitlines()
    assert "packages/water-planning-core" not in dockerignore
    assert "services/bff-water-planning" not in dockerignore
