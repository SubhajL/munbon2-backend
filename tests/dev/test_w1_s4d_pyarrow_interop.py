"""Optional external PyArrow Parquet v1 interoperability test for W1-S4d (T9)."""

from __future__ import annotations

from datetime import date
import os
from pathlib import Path
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.dev.w1_s4 import (  # noqa: E402
    ALLOWED_METADATA_KEYS,
    DAILY_WATER_LEVEL_COLUMNS,
    EXPORT_SCHEMA,
    PARQUET_CREATED_BY,
    DailyWaterLevelRow,
    write_daily_water_level_parquet,
)

if os.environ.get("W1_S4D_VERIFY_PYARROW") != "1":
    pytest.skip("Set W1_S4D_VERIFY_PYARROW=1 to run external pyarrow interop check", allow_module_level=True)


def test_s4d_pyarrow_interop() -> None:
    try:
        import pyarrow as pa  # type: ignore[import-not-found]
        import pyarrow.parquet as pq  # type: ignore[import-not-found]
    except ImportError:
        pytest.fail("W1_S4D_VERIFY_PYARROW=1 requested but pyarrow is not installed")

    rows = (
        DailyWaterLevelRow(date(2026, 12, 1), 12, 5, 123.45, 4.56, 122.00),
        DailyWaterLevelRow(date(2026, 12, 2), 15, 6, 130.10, 3.21, 130.00),
    )
    metadata = {
        "munbon.policy_id": "munbon-wl-daily-v1",
        "munbon.schema": EXPORT_SCHEMA,
        "munbon.unit.level": "cm",
        "munbon.window_end_utc": "2026-12-03",
        "munbon.window_start_utc": "2026-12-01",
    }
    blob = write_daily_water_level_parquet(rows, metadata=metadata)
    pf = pq.ParquetFile(pa.BufferReader(blob))
    assert pf.metadata.created_by == PARQUET_CREATED_BY
    table = pf.read()
    assert table.num_rows == 2
    assert [field.name for field in table.schema] == list(DAILY_WATER_LEVEL_COLUMNS)
    assert table.schema.field("utc_day").type == pa.date32()
    assert table.schema.field("reading_count").type == pa.int64()
    assert table.schema.field("distinct_sensor_count").type == pa.int64()
    assert table.schema.field("level_cm_mean").type == pa.float64()
    assert table.schema.field("level_cm_stddev").type == pa.float64()
    assert table.schema.field("level_cm_p50").type == pa.float64()
    for field in table.schema:
        assert field.nullable is False
    got_meta = {k.decode("utf-8"): v.decode("utf-8") for k, v in (table.schema.metadata or {}).items()}
    assert set(got_meta.keys()) == set(ALLOWED_METADATA_KEYS)
    assert got_meta == metadata
    for forbidden in ("sensor_id", "location_lat", "location_lng"):
        assert forbidden not in table.schema.names
        assert all(forbidden not in k and forbidden not in v for k, v in got_meta.items())
        assert forbidden.encode("ascii") not in blob
    assert table.column("utc_day").to_pylist() == [date(2026, 12, 1), date(2026, 12, 2)]
    assert table.column("reading_count").to_pylist() == [12, 15]
    assert table.column("distinct_sensor_count").to_pylist() == [5, 6]
    assert table.column("level_cm_mean").to_pylist() == [123.45, 130.10]
    assert table.column("level_cm_stddev").to_pylist() == [4.56, 3.21]
    assert table.column("level_cm_p50").to_pylist() == [122.00, 130.00]
