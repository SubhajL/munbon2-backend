"""T09: Behavioral regression tests for Scheduler DemandAggregator._group_by_time_windows."""

from __future__ import annotations

from unittest.mock import MagicMock

from src.services.demand_aggregator import DemandAggregator


def _make_aggregator() -> DemandAggregator:
    return DemandAggregator(
        ros_client=MagicMock(),
        gis_client=MagicMock(),
        flow_client=MagicMock(),
        redis_client=MagicMock(),
    )


def test_group_by_time_windows_empty_input():
    agg = _make_aggregator()
    assert agg._group_by_time_windows({}) == {}


def test_group_by_time_windows_accumulates_totals_and_paths_in_morning_window():
    agg = _make_aggregator()
    grouped = agg._group_by_time_windows(
        {
            "LMC/S1": {"weatherAdjustedDemandM3": 120.5, "totalNetDemandM3": 100.0},
            "LMC/S2": {"weatherAdjustedDemandM3": 79.5, "totalNetDemandM3": 80.0},
        }
    )
    assert grouped == {
        "morning": {
            "totalDemandM3": 200.0,
            "totalNetDemandM3": 180.0,
            "paths": ["LMC/S1", "LMC/S2"],
        }
    }
