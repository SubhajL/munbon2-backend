"""W1-S2b tests for ROS-GIS water_planning_core thin re-export shims."""

from __future__ import annotations


def test_ros_shims_reexport_canonical_water_planning_core_symbols(monkeypatch):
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

    assert svc_schemas.Section is wpc_schemas.Section
    assert svc_section.SectionType is wpc_section.SectionType
    assert svc_demand.DemandPriorityEnum is wpc_demand.DemandPriorityEnum
    assert svc_delivery.DeliveryPointType is wpc_delivery.DeliveryPointType
    assert svc_spatial.SpatialMappingType is wpc_spatial.SpatialMappingType

    captured: list[tuple[str, str]] = []

    def _fake_setup(*, log_level: str = "INFO", environment: str = "production") -> None:
        captured.append((log_level, environment))

    monkeypatch.setattr(wpc_logging, "setup_logging", _fake_setup)
    monkeypatch.setattr(svc_logging.settings, "log_level", "DEBUG")
    monkeypatch.setattr(svc_logging.settings, "environment", "development")
    svc_logging.setup_logging()
    assert captured == [("DEBUG", "development")]
