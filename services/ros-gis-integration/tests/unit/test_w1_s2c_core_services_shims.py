"""W1-S2c tests for ROS-GIS thin DI shims over water_planning_core."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
from pydantic import SecretStr
import pytest


SERVICE_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = SERVICE_ROOT / "src"

SHIM_PATHS = (
    "api/auth.py",
    "clients/gis_client.py",
    "clients/ros_client.py",
    "clients/scheduler_principal_client.py",
    "services/cache_manager.py",
    "services/delivery_optimizer.py",
    "services/demand_aggregator.py",
    "services/feedback_manager.py",
    "services/integration_client.py",
    "services/priority_engine.py",
    "services/priority_resolution.py",
    "services/query_optimizer.py",
    "services/ros_sync_service.py",
    "services/spatial_mapping.py",
)


def test_ros_w1_s2c_shims_subclass_core_and_stay_under_80_loc():
    import water_planning_core.clients.gis_client as wpc_gis
    import water_planning_core.clients.ros_client as wpc_ros
    import water_planning_core.clients.scheduler_principal_client as wpc_spc
    import water_planning_core.services.cache_manager as wpc_cache
    import water_planning_core.services.delivery_optimizer as wpc_do
    import water_planning_core.services.demand_aggregator as wpc_da
    import water_planning_core.services.feedback_manager as wpc_fb
    import water_planning_core.services.integration_client as wpc_ic
    import water_planning_core.services.priority_engine as wpc_pe
    import water_planning_core.services.priority_resolution as wpc_pr
    import water_planning_core.services.query_optimizer as wpc_qo
    import water_planning_core.services.ros_sync_service as wpc_sync
    import water_planning_core.services.spatial_mapping as wpc_sm

    import src.api.auth as svc_auth
    import src.clients.gis_client as svc_gis
    import src.clients.ros_client as svc_ros
    import src.clients.scheduler_principal_client as svc_spc
    import src.services.cache_manager as svc_cache
    import src.services.delivery_optimizer as svc_do
    import src.services.demand_aggregator as svc_da
    import src.services.feedback_manager as svc_fb
    import src.services.integration_client as svc_ic
    import src.services.priority_engine as svc_pe
    import src.services.priority_resolution as svc_pr
    import src.services.query_optimizer as svc_qo
    import src.services.ros_sync_service as svc_sync
    import src.services.spatial_mapping as svc_sm

    assert issubclass(svc_gis.GISClient, wpc_gis.GISClient)
    assert issubclass(svc_ros.ROSClient, wpc_ros.ROSClient)
    assert issubclass(svc_spc.SchedulerPrincipalClient, wpc_spc.SchedulerPrincipalClient)
    assert issubclass(svc_cache.CacheManager, wpc_cache.CacheManager)
    assert issubclass(svc_do.DeliveryOptimizer, wpc_do.DeliveryOptimizer)
    assert issubclass(svc_da.DemandAggregatorService, wpc_da.DemandAggregatorService)
    assert issubclass(svc_fb.FeedbackService, wpc_fb.FeedbackService)
    assert issubclass(svc_ic.IntegrationClient, wpc_ic.IntegrationClient)
    assert issubclass(svc_pe.PriorityEngine, wpc_pe.PriorityEngine)
    assert issubclass(svc_pr.PriorityResolutionService, wpc_pr.PriorityResolutionService)
    assert issubclass(svc_qo.QueryOptimizer, wpc_qo.QueryOptimizer)
    assert issubclass(svc_sync.RosSyncService, wpc_sync.RosSyncService)
    assert issubclass(svc_sm.SpatialMappingService, wpc_sm.SpatialMappingService)
    assert svc_pr.PriorityFactor is wpc_pr.PriorityFactor
    assert svc_do.Node is wpc_do.Node
    assert svc_do.Edge is wpc_do.Edge
    assert callable(svc_auth.get_bearer_credential)
    assert callable(svc_auth.require_graphql_role)

    for rel in SHIM_PATHS:
        line_count = len((SRC_ROOT / rel).read_text(encoding="utf-8").splitlines())
        assert line_count <= 80, f"{rel} exceeded 80 LOC ({line_count})"


@pytest.mark.asyncio
async def test_ros_monkeypatch_seams_and_weekly_water_level_preserved(monkeypatch):
    import src.clients.ros_client as ros_mod
    import src.services.integration_client as ic_mod
    import src.services.query_optimizer as qo_mod

    monkeypatch.setattr(
        ic_mod.settings, "flow_monitoring_internal_auth", SecretStr("ros-s2s-secret")
    )
    monkeypatch.setattr(ic_mod.settings, "use_mock_server", False)

    seen_headers: list[dict | None] = []

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, **kwargs):
            seen_headers.append(kwargs.get("headers"))
            return httpx.Response(
                200,
                json={"gates": {"G1": {}}, "data": {"waterLevelM": 2.0}},
                request=httpx.Request("GET", url),
            )

    monkeypatch.setattr(ic_mod.httpx, "AsyncClient", _FakeAsyncClient)
    monkeypatch.setattr(ros_mod.httpx, "AsyncClient", _FakeAsyncClient)

    ic = ic_mod.IntegrationClient()
    await ic.get_gate_states()
    header_name = "X-Munbon-Internal-Token"
    assert seen_headers[-1] == {header_name: "ros-s2s-secret"}

    ros = ros_mod.ROSClient()
    weekly = await ros.get_weekly_water_level(
        {"areaId": "S1", "calendarWeek": 12, "calendarYear": 2026}
    )
    assert weekly == {"waterLevelM": 2.0}

    fake_cache = SimpleNamespace()
    monkeypatch.setattr(qo_mod, "get_cache_manager", AsyncMock(return_value=fake_cache))
    opt = qo_mod.QueryOptimizer()
    await opt.initialize()
    assert opt.cache is fake_cache


@pytest.mark.asyncio
async def test_ros_dynamic_shim_monkeypatches_on_singleton_and_cache(monkeypatch):
    from contextlib import asynccontextmanager
    from water_planning_core.schemas.auth import EffectivePrincipalProjection

    import src.api.auth as svc_auth
    import src.main as main_mod
    import src.services.cache_manager as cm_mod
    import src.services.query_optimizer as qo_mod
    import src.services.spatial_mapping as sm_mod

    # Dynamic SchedulerPrincipalClient lookup in ROS-GIS api/auth.py
    class _FakePrincipalClient:
        def __init__(self, **kw):
            self.kw = kw

        async def load_effective_principal(self, bearer_credential: str):
            return EffectivePrincipalProjection(
                subject="ros-op", effective_roles=["field_team", "operator"]
            )

    monkeypatch.setattr(svc_auth, "SchedulerPrincipalClient", _FakePrincipalClient)
    built = svc_auth.get_scheduler_principal_client(
        SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    )
    assert isinstance(built, _FakePrincipalClient)

    # T2 MEDIUM-1: main.ros_sync_service honors monkeypatch on services.spatial_mapping
    sm_calls: list[int] = []

    class _FakeSM:
        async def get_sections_by_zone(self, zone: int):
            sm_calls.append(zone)
            return []

    monkeypatch.setattr(sm_mod, "SpatialMappingService", _FakeSM)
    monkeypatch.setattr(
        main_mod.ros_sync_service.client,
        "get_crop_requirements",
        AsyncMock(return_value={}),
    )
    res_sync = await main_mod.ros_sync_service.sync_all_sections()
    assert res_sync["success"] is True
    assert sm_calls == [1, 2, 3, 4, 5, 6]

    # T2 MEDIUM-1: QueryOptimizer @cached honors monkeypatch on services.cache_manager.CacheManager
    cm_calls: list[str] = []

    class _FakeCM:
        _connected = True

        async def connect(self):
            return True

        async def get(self, namespace, key):
            cm_calls.append("get")
            return {"S1": {"section_id": "S1"}}

        async def set(self, namespace, key, val, ttl=None):
            cm_calls.append("set")
            return True

    @asynccontextmanager
    async def _never_db():
        raise AssertionError("DB should not be called on cache hit")
        yield

    monkeypatch.setattr(cm_mod, "CacheManager", _FakeCM)
    opt = qo_mod.QueryOptimizer(db_manager=SimpleNamespace(get_section_repository=_never_db))
    assert await opt.get_sections_batch(["S1"]) == {"S1": {"section_id": "S1"}}
    assert cm_calls == ["get"]
