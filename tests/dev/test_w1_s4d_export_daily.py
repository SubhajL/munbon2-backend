"""Offline hermetic tests for W1-S4d sanitized daily water-level Parquet export (T1-T7, T10)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from contextlib import AbstractContextManager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import importlib.util
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.dev.test_w1_s4c_adapters import (  # noqa: E402
    FakeGcsServer,
    _gen_ed25519_keypair,
    short_priv_dir,
)
from tools.dev.w1_s4 import (  # noqa: E402
    ALLOWED_METADATA_KEYS,
    ED25519_SIGNING_ALGORITHM,
    EXPORT_DATASET,
    EXPORT_DAY_CLAIM_SCHEMA,
    EXPORT_ENVELOPE_SCHEMA,
    EXPORT_RECEIPT_SCHEMA,
    EXPORT_SCHEMA,
    EXPORT_SIGNING_DOMAIN,
    PARQUET_CREATED_BY,
    PARQUET_MAGIC,
    AmbiguousWriteError,
    CreatedObject,
    DailyWaterLevelRow,
    ExportError,
    ExportErrorCode,
    ExportPolicy,
    GcsObjectStore,
    GcsStoreConfig,
    InMemoryRowSource,
    ObjectStore,
    OpenSSLEd25519Signer,
    OpenSSLEd25519Verifier,
    ParquetErrorCode,
    ParquetFormatError,
    PgConnParams,
    PgExportSource,
    StaticTokenProvider,
    StoredObjectStream,
    build_sanitized_export,
    decode_canonical_json,
    encode_canonical_json,
    export_data_object_key,
    export_day_claim_object_key,
    export_receipt_object_key,
    inspect_parquet_bytes,
    publish_export,
    publish_offline_export_dir,
    read_and_verify_export,
    validate_export_store_id,
    verify_offline_parquet_file,
    write_daily_water_level_parquet,
)

REF_NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)
VALID_METADATA: dict[str, str] = {
    "munbon.policy_id": "munbon-wl-daily-v1",
    "munbon.schema": EXPORT_SCHEMA,
    "munbon.unit.level": "cm",
    "munbon.window_end_utc": "2026-12-03",
    "munbon.window_start_utc": "2026-12-01",
}


def _make_day_rows(
    day: date,
    *,
    sensors: int = 5,
    per_sensor: int = 2,
    base_level: Decimal = Decimal("120.00"),
    step: Decimal = Decimal("1.50"),
    sensor_prefix: str = "WL-CANARY-SENSOR",
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    idx = 0
    for s in range(sensors):
        sid = f"{sensor_prefix}-{s:02d}"
        for r in range(per_sensor):
            ts = datetime(day.year, day.month, day.day, 0, 0, 0, tzinfo=timezone.utc) + timedelta(
                minutes=15 * idx
            )
            level = base_level + step * idx
            rows.append({"time": ts.strftime("%Y-%m-%dT%H:%M:%SZ"), "sensor_id": sid, "level_cm": str(level)})
            idx += 1
    return rows


def _make_policy(**overrides: Any) -> ExportPolicy:
    kwargs: dict[str, Any] = {
        "policy_id": "munbon-wl-daily-v1",
        "min_distinct_sensors": 5,
        "min_readings": 10,
        "max_single_sensor_share_bps": 3500,
        "min_level_cm": Decimal("-500.00"),
        "max_level_cm": Decimal("5000.00"),
    }
    kwargs.update(overrides)
    return ExportPolicy(**kwargs)


# ---------------------------------------------------------------------------
# Independent zero-shared-code Thrift Compact disassembler for T4
# ---------------------------------------------------------------------------


class _Disasm:
    """Minimal standalone Apache Thrift TCompactProtocol disassembler for tests."""

    def __init__(self, buf: bytes, pos: int = 0) -> None:
        self.buf = buf
        self.pos = pos

    def u8(self) -> int:
        b = self.buf[self.pos]
        self.pos += 1
        return b

    def uvarint(self) -> int:
        shift = 0
        out = 0
        while True:
            b = self.u8()
            out |= (b & 0x7F) << shift
            if (b & 0x80) == 0:
                return out
            shift += 7
            if shift > 70:
                raise AssertionError("varint overflow")

    def zigzag(self) -> int:
        v = self.uvarint()
        return (v >> 1) ^ -(v & 1)

    def read_binary(self) -> bytes:
        n = self.uvarint()
        raw = self.buf[self.pos : self.pos + n]
        assert len(raw) == n
        self.pos += n
        return raw

    def read_struct_fields(self) -> list[tuple[int, int, Any]]:
        prev_id = 0
        out: list[tuple[int, int, Any]] = []
        while True:
            tag = self.u8()
            if tag == 0:
                return out
            delta = (tag >> 4) & 0x0F
            ctype = tag & 0x0F
            if delta == 0:
                fid = self.zigzag()
            else:
                fid = prev_id + delta
            prev_id = fid
            out.append((fid, ctype, self._read_value(ctype)))

    def _read_value(self, ctype: int) -> Any:
        if ctype in (1, 2):
            return ctype == 1
        if ctype == 3:
            return self.u8()
        if ctype in (4, 5, 6):
            return self.zigzag()
        if ctype == 7:
            val = struct.unpack("<d", self.buf[self.pos : self.pos + 8])[0]
            self.pos += 8
            return val
        if ctype == 8:
            return self.read_binary()
        if ctype in (9, 10):
            hdr = self.u8()
            size = (hdr >> 4) & 0x0F
            etype = hdr & 0x0F
            if size == 15:
                size = self.uvarint()
            return [self._read_value(etype) for _ in range(size)]
        if ctype == 12:
            return self.read_struct_fields()
        raise AssertionError(f"unsupported compact type {ctype}")


def _fields_to_map(fields: list[tuple[int, int, Any]]) -> dict[int, tuple[int, Any]]:
    result: dict[int, tuple[int, Any]] = {}
    for fid, ctype, val in fields:
        assert fid not in result, f"duplicate thrift field {fid}"
        result[fid] = (ctype, val)
    return result


def _golden_uvarint(n: int) -> bytes:
    assert n >= 0
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _golden_zigzag(n: int) -> bytes:
    return _golden_uvarint((n << 1) if n >= 0 else ((-n) << 1) - 1)


def _golden_bin(data: bytes) -> bytes:
    return _golden_uvarint(len(data)) + data


def _build_golden_one_row_parquet(row: DailyWaterLevelRow, metadata: Mapping[str, str]) -> bytes:
    """Independently assembled byte-exact Parquet v1 vector matching apache/parquet-format."""
    epoch_days = (row.utc_day - date(1970, 1, 1)).days
    col_specs: list[tuple[str, int, bytes]] = [
        ("utc_day", 1, struct.pack("<i", epoch_days)),
        ("reading_count", 2, struct.pack("<q", row.reading_count)),
        ("distinct_sensor_count", 2, struct.pack("<q", row.distinct_sensor_count)),
        ("level_cm_mean", 5, struct.pack("<d", row.level_cm_mean)),
        ("level_cm_stddev", 5, struct.pack("<d", row.level_cm_stddev)),
        ("level_cm_p50", 5, struct.pack("<d", row.level_cm_p50)),
    ]

    # DataPageHeader: 1:num_values=1, 2:encoding=PLAIN(0), 3:def_enc=RLE(3), 4:rep_enc=RLE(3)
    dph = (
        bytes([0x15]) + _golden_zigzag(1)
        + bytes([0x15]) + _golden_zigzag(0)
        + bytes([0x15]) + _golden_zigzag(3)
        + bytes([0x15]) + _golden_zigzag(3)
        + bytes([0x00])
    )

    body = bytearray(b"PAR1")
    col_chunks_bytes = bytearray()
    total_byte_size = 0
    for col_name, pq_type, payload in col_specs:
        page_hdr = (
            bytes([0x15]) + _golden_zigzag(0)  # 1: DATA_PAGE
            + bytes([0x15]) + _golden_zigzag(len(payload))  # 2: uncompressed_page_size
            + bytes([0x15]) + _golden_zigzag(len(payload))  # 3: compressed_page_size
            + bytes([0x2C]) + dph  # 5: data_page_header (delta=2)
            + bytes([0x00])
        )
        chunk_offset = len(body)
        chunk_total = len(page_hdr) + len(payload)
        body.extend(page_hdr)
        body.extend(payload)
        total_byte_size += chunk_total

        meta_bytes = (
            bytes([0x15]) + _golden_zigzag(pq_type)  # 1: type
            + bytes([0x19, (2 << 4) | 5]) + _golden_zigzag(0) + _golden_zigzag(3)  # 2: encodings=[PLAIN,RLE]
            + bytes([0x19, (1 << 4) | 8]) + _golden_bin(col_name.encode("ascii"))  # 3: path_in_schema
            + bytes([0x15]) + _golden_zigzag(0)  # 4: codec=UNCOMPRESSED
            + bytes([0x16]) + _golden_zigzag(1)  # 5: num_values=1
            + bytes([0x16]) + _golden_zigzag(chunk_total)  # 6: total_uncompressed_size
            + bytes([0x16]) + _golden_zigzag(chunk_total)  # 7: total_compressed_size
            + bytes([0x26]) + _golden_zigzag(chunk_offset)  # 9: data_page_offset (delta=2)
            + bytes([0x00])
        )
        col_chunks_bytes.extend(
            bytes([0x26]) + _golden_zigzag(chunk_offset)  # 2: file_offset (delta=2)
            + bytes([0x1C]) + meta_bytes  # 3: meta_data (delta=1)
            + bytes([0x00])
        )

    # SchemaElement list (7 elements)
    schema_elems = bytearray()
    schema_elems.extend(
        bytes([0x48]) + _golden_bin(b"schema")  # 4: name
        + bytes([0x15]) + _golden_zigzag(6)  # 5: num_children=6
        + bytes([0x00])
    )
    for col_name, pq_type, _ in col_specs:
        schema_elems.extend(
            bytes([0x15]) + _golden_zigzag(pq_type)  # 1: type
            + bytes([0x25]) + _golden_zigzag(0)  # 3: repetition_type=REQUIRED (delta=2)
            + bytes([0x18]) + _golden_bin(col_name.encode("ascii"))  # 4: name
        )
        if col_name == "utc_day":
            schema_elems.extend(
                bytes([0x25]) + _golden_zigzag(6)  # 6: converted_type=DATE (delta=2)
                + bytes([0x4C, 0x6C, 0x00, 0x00])  # 10: logicalType={6: DateType{}} (delta=4)
            )
        schema_elems.append(0x00)

    row_group = (
        bytes([0x19, (6 << 4) | 12]) + bytes(col_chunks_bytes)  # 1: columns
        + bytes([0x16]) + _golden_zigzag(total_byte_size)  # 2: total_byte_size
        + bytes([0x16]) + _golden_zigzag(1)  # 3: num_rows
        + bytes([0x00])
    )

    kv_items = bytearray()
    for k in sorted(metadata.keys()):
        kv_items.extend(
            bytes([0x18]) + _golden_bin(k.encode("ascii"))
            + bytes([0x18]) + _golden_bin(metadata[k].encode("ascii"))
            + bytes([0x00])
        )

    footer = (
        bytes([0x15]) + _golden_zigzag(1)  # 1: version=1
        + bytes([0x19, (7 << 4) | 12]) + bytes(schema_elems)  # 2: schema
        + bytes([0x16]) + _golden_zigzag(1)  # 3: num_rows
        + bytes([0x19, (1 << 4) | 12]) + row_group  # 4: row_groups
        + bytes([0x19, (5 << 4) | 12]) + bytes(kv_items)  # 5: key_value_metadata
        + bytes([0x18]) + _golden_bin(PARQUET_CREATED_BY.encode("ascii"))  # 6: created_by
        + bytes([0x00])
    )
    body.extend(footer)
    body.extend(struct.pack("<I", len(footer)))
    body.extend(b"PAR1")
    return bytes(body)


def _rewrite_footer(parquet_bytes: bytes, new_footer: bytes) -> bytes:
    old_flen = struct.unpack("<I", parquet_bytes[-8:-4])[0]
    prefix = parquet_bytes[: len(parquet_bytes) - 8 - old_flen]
    return prefix + new_footer + struct.pack("<I", len(new_footer)) + b"PAR1"


# ---------------------------------------------------------------------------
# T1: Source schema allowlist & UTC window validation (R1, R2)
# ---------------------------------------------------------------------------


def test_s4d_source_and_window() -> None:
    d1 = date(2026, 12, 1)
    d2 = date(2026, 12, 2)
    d3 = date(2026, 12, 3)
    policy = _make_policy()

    valid_rows = _make_day_rows(d1)
    # NULL level_cm excluded (not imputed to 0.00); all-NULL day d2 omitted cleanly
    null_rows = [
        {"time": "2026-12-01T10:00:00Z", "sensor_id": "WL-NULL-01", "level_cm": None},
        {"time": "2026-12-02T05:00:00Z", "sensor_id": "WL-NULL-02", "level_cm": None},
    ]
    art = build_sanitized_export(
        source=InMemoryRowSource(tuple(valid_rows + null_rows)),
        policy=policy,
        window_start_utc=d1,
        window_end_utc=d3,
        reference_now_utc=REF_NOW,
    )
    assert len(art.day_summaries) == 1
    assert art.day_summaries[0].utc_day == "2026-12-01"
    assert art.day_summaries[0].reading_count == 10
    assert art.day_summaries[0].distinct_sensor_count == 5

    # All-NULL window -> EMPTY_EXPORT
    with pytest.raises(ExportError) as exc:
        build_sanitized_export(
            source=InMemoryRowSource(tuple(null_rows)),
            policy=policy,
            window_start_utc=d1,
            window_end_utc=d3,
            reference_now_utc=REF_NOW,
        )
    assert exc.value.code is ExportErrorCode.EMPTY_EXPORT

    # Forbidden/extra columns fail closed
    for extra_key in ("location_lat", "location_lng", "voltage", "rssi", "temperature", "quality_score", "metadata", "extra"):
        bad = dict(valid_rows[0])
        bad[extra_key] = 1
        with pytest.raises(ExportError) as exc:
            build_sanitized_export(
                source=InMemoryRowSource((bad, *valid_rows[1:])),
                policy=policy,
                window_start_utc=d1,
                window_end_utc=d2,
                reference_now_utc=REF_NOW,
            )
        assert exc.value.code is ExportErrorCode.FORBIDDEN_COLUMN

    # Naive timestamp, out-of-window timestamp, non-finite/out-of-bounds level_cm, bad sensor_id
    bad_mutations: list[dict[str, Any]] = [
        {"time": "2026-12-01T00:00:00", "sensor_id": "WL-X", "level_cm": "100.00"},
        {"time": "2026-12-01T00:00:00+07:00", "sensor_id": "WL-X", "level_cm": "100.00"},
        {"time": "2026-12-02T00:00:00Z", "sensor_id": "WL-X", "level_cm": "100.00"},
        {"time": "2026-11-30T23:59:59Z", "sensor_id": "WL-X", "level_cm": "100.00"},
        {"time": "2026-12-01T04:00:00Z", "sensor_id": "WL-X", "level_cm": "NaN"},
        {"time": "2026-12-01T04:00:00Z", "sensor_id": "WL-X", "level_cm": "sNaN"},
        {"time": "2026-12-01T04:00:00Z", "sensor_id": "WL-X", "level_cm": "Infinity"},
        {"time": "2026-12-01T04:00:00Z", "sensor_id": "WL-X", "level_cm": "-500.01"},
        {"time": "2026-12-01T04:00:00Z", "sensor_id": "WL-X", "level_cm": "5000.01"},
        {"time": "2026-12-01T04:00:00Z", "sensor_id": "", "level_cm": "100.00"},
        {"time": "2026-12-01T04:00:00Z", "sensor_id": "   ", "level_cm": "100.00"},
        {"time": "2026-12-01T04:00:00Z", "sensor_id": "WL\x00BAD", "level_cm": "100.00"},
        {"time": "2026-12-01T04:00:00Z", "sensor_id": " WL-LEAD", "level_cm": "100.00"},
        {"time": "2026-12-01T04:00:00Z", "sensor_id": "WL-TRAIL ", "level_cm": "100.00"},
        {"time": "2026-12-01T04:00:00Z", "sensor_id": "WL\x85BAD", "level_cm": "100.00"},
    ]
    for mut in bad_mutations:
        with pytest.raises(ExportError) as exc:
            build_sanitized_export(
                source=InMemoryRowSource((*valid_rows, mut)),
                policy=policy,
                window_start_utc=d1,
                window_end_utc=d2,
                reference_now_utc=REF_NOW,
            )
        assert exc.value.code is ExportErrorCode.INVALID_READING

    # Duplicate (sensor_id, time) -> DUPLICATE_READING
    with pytest.raises(ExportError) as exc:
        build_sanitized_export(
            source=InMemoryRowSource((*valid_rows, dict(valid_rows[0]))),
            policy=policy,
            window_start_utc=d1,
            window_end_utc=d2,
            reference_now_utc=REF_NOW,
        )
    assert exc.value.code is ExportErrorCode.DUPLICATE_READING

    # Window validation: reversed, empty, >366 days, in-progress today
    for ws, we in [
        (d2, d1),
        (d1, d1),
        (date(2025, 1, 1), date(2026, 1, 3)),  # 367 days
        (date(2026, 12, 19), date(2026, 12, 21)),  # end > REF_NOW.date() (2026-12-20)
    ]:
        with pytest.raises(ExportError) as exc:
            build_sanitized_export(
                source=InMemoryRowSource(tuple(valid_rows)),
                policy=policy,
                window_start_utc=ws,
                window_end_utc=we,
                reference_now_utc=REF_NOW,
            )
        assert exc.value.code is ExportErrorCode.INVALID_WINDOW


# ---------------------------------------------------------------------------
# T2: Decimal exact aggregates & suppression (R3, R4)
# ---------------------------------------------------------------------------


def test_s4d_aggregates_and_suppression() -> None:
    d1 = date(2026, 12, 1)
    d2 = date(2026, 12, 2)
    d3 = date(2026, 12, 3)

    # Exact Decimal ROUND_HALF_EVEN: values whose mean is exactly 2.675 -> 2.68 (not binary float 2.67)
    vals = [
        Decimal("2.67"), Decimal("2.67"), Decimal("2.67"), Decimal("2.67"), Decimal("2.67"),
        Decimal("2.68"), Decimal("2.68"), Decimal("2.68"), Decimal("2.68"), Decimal("2.68"),
    ]
    rows_half_even = [
        {
            "time": (datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc) + timedelta(minutes=i)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
            "sensor_id": f"S-{i % 5}",
            "level_cm": str(v),
        }
        for i, v in enumerate(vals)
    ]
    art = build_sanitized_export(
        source=InMemoryRowSource(tuple(rows_half_even)),
        policy=_make_policy(),
        window_start_utc=d1,
        window_end_utc=d2,
        reference_now_utc=REF_NOW,
    )
    ds = art.day_summaries[0]
    assert ds.level_cm_mean == "2.68"
    assert ds.level_cm_p50 == "2.68"
    assert ds.level_cm_stddev == "0.00"  # population stddev=0.005 rounds half-even -> 0.00
    assert not hasattr(ds, "level_cm_min")
    assert not hasattr(ds, "level_cm_max")

    # Negative tiny value rounding to -0.00 must normalize to "0.00"
    neg_zero_rows = [
        {
            "time": (datetime(2026, 12, 1, 1, 0, tzinfo=timezone.utc) + timedelta(minutes=i)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
            "sensor_id": f"S-{i % 5}",
            "level_cm": "-0.001",
        }
        for i in range(10)
    ]
    art_nz = build_sanitized_export(
        source=InMemoryRowSource(tuple(neg_zero_rows)),
        policy=_make_policy(),
        window_start_utc=d1,
        window_end_utc=d2,
        reference_now_utc=REF_NOW,
    )
    assert art_nz.day_summaries[0].level_cm_mean == "0.00"
    assert art_nz.day_summaries[0].level_cm_p50 == "0.00"
    assert art_nz.day_summaries[0].level_cm_stddev == "0.00"
    inspected = inspect_parquet_bytes(art_nz.parquet_bytes)
    for field_name in ("level_cm_mean", "level_cm_stddev", "level_cm_p50"):
        packed = struct.pack("<d", getattr(inspected.rows[0], field_name))
        assert packed == b"\x00" * 8

    # Verify unrounded-mean population stddev (avoid rounded-mean cancellation)
    spread_vals = [
        Decimal("10.004"), Decimal("10.004"), Decimal("10.004"), Decimal("10.004"), Decimal("10.004"),
        Decimal("10.014"), Decimal("10.014"), Decimal("10.014"), Decimal("10.014"), Decimal("10.014"),
    ]
    exact_mean = sum(spread_vals) / Decimal(len(spread_vals))
    exact_var = sum((v - exact_mean) ** 2 for v in spread_vals) / Decimal(len(spread_vals))
    exact_sd = exact_var.sqrt().quantize(Decimal("0.01"))
    spread_rows = [
        {
            "time": (datetime(2026, 12, 1, 2, 0, tzinfo=timezone.utc) + timedelta(minutes=i)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
            "sensor_id": f"S-{i % 5}",
            "level_cm": str(v),
        }
        for i, v in enumerate(spread_vals)
    ]
    art_sp = build_sanitized_export(
        source=InMemoryRowSource(tuple(spread_rows)),
        policy=_make_policy(),
        window_start_utc=d1,
        window_end_utc=d2,
        reference_now_utc=REF_NOW,
    )
    assert art_sp.day_summaries[0].level_cm_stddev == str(exact_sd)

    # Small population: < min_distinct_sensors
    with pytest.raises(ExportError) as exc:
        build_sanitized_export(
            source=InMemoryRowSource(tuple(_make_day_rows(d1, sensors=4, per_sensor=3))),
            policy=_make_policy(),
            window_start_utc=d1,
            window_end_utc=d2,
            reference_now_utc=REF_NOW,
        )
    assert exc.value.code is ExportErrorCode.SMALL_POPULATION

    # Small population: < min_readings
    with pytest.raises(ExportError) as exc:
        build_sanitized_export(
            source=InMemoryRowSource(tuple(_make_day_rows(d1, sensors=5, per_sensor=1))),
            policy=_make_policy(),
            window_start_utc=d1,
            window_end_utc=d2,
            reference_now_utc=REF_NOW,
        )
    assert exc.value.code is ExportErrorCode.SMALL_POPULATION

    # Single-sensor dominance: WL-DOM-0 has 5 of 11 readings (45.45% > 35% cap)
    dom_rows = _make_day_rows(d1, sensors=5, per_sensor=1)
    for extra_i in range(6):
        dom_rows.append(
            {
                "time": (datetime(2026, 12, 1, 5, 0, tzinfo=timezone.utc) + timedelta(minutes=extra_i)).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                ),
                "sensor_id": f"WL-DOM-{extra_i % 2}" if extra_i < 2 else "WL-DOM-0",
                "level_cm": "150.00",
            }
        )
    with pytest.raises(ExportError) as exc:
        build_sanitized_export(
            source=InMemoryRowSource(tuple(dom_rows)),
            policy=_make_policy(),
            window_start_utc=d1,
            window_end_utc=d2,
            reference_now_utc=REF_NOW,
        )
    assert exc.value.code is ExportErrorCode.DOMINANCE_RISK

    # One failing day withholds entire multi-day release
    mixed = _make_day_rows(d1, sensors=5, per_sensor=2) + _make_day_rows(d2, sensors=3, per_sensor=4)
    with pytest.raises(ExportError) as exc:
        build_sanitized_export(
            source=InMemoryRowSource(tuple(mixed)),
            policy=_make_policy(),
            window_start_utc=d1,
            window_end_utc=d3,
            reference_now_utc=REF_NOW,
        )
    assert exc.value.code is ExportErrorCode.SMALL_POPULATION

    # Invalid policies
    for bad_policy in [
        _make_policy(min_distinct_sensors=2),
        _make_policy(min_readings=4),
        _make_policy(max_single_sensor_share_bps=4001),
        _make_policy(max_single_sensor_share_bps=5000),
        _make_policy(min_distinct_sensors=5, max_single_sensor_share_bps=1900),  # infeasible 5*1900 < 10000
        _make_policy(policy_id="bad id with spaces"),
        _make_policy(min_level_cm=Decimal("100.00"), max_level_cm=Decimal("100.00")),
        _make_policy(min_level_cm=Decimal("-1e55"), max_level_cm=Decimal("1e55")),
    ]:
        with pytest.raises(ExportError) as exc:
            build_sanitized_export(
                source=InMemoryRowSource(tuple(_make_day_rows(d1))),
                policy=bad_policy,
                window_start_utc=d1,
                window_end_utc=d2,
                reference_now_utc=REF_NOW,
            )
        assert exc.value.code is ExportErrorCode.INVALID_POLICY


# ---------------------------------------------------------------------------
# T3: Strict disjoint-day cross-release differencing protection (R5)
# ---------------------------------------------------------------------------


def test_s4d_differencing() -> None:
    d1, d2, d3, d4, d5 = (date(2026, 12, i) for i in range(1, 6))
    policy = _make_policy()
    rows_12 = tuple(_make_day_rows(d1) + _make_day_rows(d2))

    with short_priv_dir("mbs4d-t3-") as tmp:
        priv, pub = _gen_ed25519_keypair(tmp)
        signer = OpenSSLEd25519Signer(key_id="exp-k1", private_key_path=priv)
        verifier = OpenSSLEd25519Verifier({(ED25519_SIGNING_ALGORITHM, "exp-k1"): pub})
        srv = FakeGcsServer(expected_bearer="t3-tok")
        srv.start()
        try:
            store = GcsObjectStore(
                GcsStoreConfig(
                    bucket="munbon-exports-nonprod",
                    api_base_url=srv.base_url,
                    allow_insecure_loopback_http=True,
                ),
                token_provider=StaticTokenProvider("t3-tok"),
            )
            art1 = build_sanitized_export(
                source=InMemoryRowSource(rows_12),
                policy=policy,
                window_start_utc=d1,
                window_end_utc=d3,
                reference_now_utc=REF_NOW,
            )
            publish_export("exp-20261201-aaaa1111", art1, store, expected_store_id=store.store_id, signer=signer)
            prior = read_and_verify_export(
                "exp-20261201-aaaa1111", store, expected_store_id=store.store_id, verifier=verifier
            )

            # Disjoint [d3, d5) succeeds
            art_ok = build_sanitized_export(
                source=InMemoryRowSource(tuple(_make_day_rows(d3) + _make_day_rows(d4))),
                policy=policy,
                window_start_utc=d3,
                window_end_utc=d5,
                prior_releases=(prior,),
                reference_now_utc=REF_NOW,
            )
            assert len(art_ok.day_summaries) == 2

            # Any overlapping utc_day fails closed (identical, +5 readings 0 new sensors, +5/-5 swap, partial)
            overlap_variants = [
                rows_12,
                tuple(_make_day_rows(d2, sensors=5, per_sensor=3)),  # +5 readings, 0 new sensors
                tuple(_make_day_rows(d2, sensors=5, per_sensor=2, sensor_prefix="WL-SWAPPED")),
                tuple(_make_day_rows(d2) + _make_day_rows(d3)),
            ]
            for variant in overlap_variants:
                with pytest.raises(ExportError) as exc:
                    build_sanitized_export(
                        source=InMemoryRowSource(variant),
                        policy=policy,
                        window_start_utc=d1,
                        window_end_utc=d4,
                        prior_releases=(prior,),
                        reference_now_utc=REF_NOW,
                    )
                assert exc.value.code is ExportErrorCode.DIFFERENCING_RISK
        finally:
            srv.close()


# ---------------------------------------------------------------------------
# T4: Golden Parquet v1 vector, independent disassembler & tamper matrix (R6, R7)
# ---------------------------------------------------------------------------


def test_s4d_parquet_wire() -> None:
    one_row = DailyWaterLevelRow(
        utc_day=date(2026, 12, 1),
        reading_count=12,
        distinct_sensor_count=5,
        level_cm_mean=123.45,
        level_cm_stddev=4.56,
        level_cm_p50=122.00,
    )
    one_meta = {**VALID_METADATA, "munbon.window_end_utc": "2026-12-02"}
    actual = write_daily_water_level_parquet((one_row,), metadata=one_meta)
    golden = _build_golden_one_row_parquet(one_row, one_meta)
    assert actual == golden

    # Independent zero-shared-code Thrift Compact disassembler on multi-day export
    canary_prefix = "CANARY-RAW-SENSOR-ID-998877"
    rows_raw = _make_day_rows(date(2026, 12, 1), sensor_prefix=canary_prefix) + _make_day_rows(
        date(2026, 12, 2), sensor_prefix=canary_prefix, base_level=Decimal("130.00")
    )
    art = build_sanitized_export(
        source=InMemoryRowSource(tuple(rows_raw)),
        policy=_make_policy(),
        window_start_utc=date(2026, 12, 1),
        window_end_utc=date(2026, 12, 3),
        reference_now_utc=REF_NOW,
    )
    raw = art.parquet_bytes
    assert raw[:4] == PARQUET_MAGIC
    assert raw[-4:] == PARQUET_MAGIC
    flen = struct.unpack("<I", raw[-8:-4])[0]
    footer_bytes = raw[len(raw) - 8 - flen : len(raw) - 8]
    dis = _Disasm(footer_bytes)
    fm = _fields_to_map(dis.read_struct_fields())
    assert dis.pos == len(footer_bytes)
    assert set(fm.keys()) == {1, 2, 3, 4, 5, 6}
    assert fm[1][1] == 1  # FileMetaData.version
    assert fm[3][1] == 2  # num_rows
    assert fm[6][1] == PARQUET_CREATED_BY.encode("ascii")

    # Pre-computed boolean canary absence check (B17)
    canary_bytes = [f"{canary_prefix}-{i:02d}".encode("ascii") for i in range(5)]
    canary_leaked = any(tok in raw for tok in canary_bytes)
    assert not canary_leaked

    schema = fm[2][1]
    assert len(schema) == 7
    root_m = _fields_to_map(schema[0])
    assert set(root_m.keys()) == {4, 5}
    assert root_m[4][1] == b"schema" and root_m[5][1] == 6
    utc_m = _fields_to_map(schema[1])
    assert utc_m[1][1] == 1 and utc_m[3][1] == 0 and utc_m[6][1] == 6
    lt_m = _fields_to_map(utc_m[10][1])
    assert set(lt_m.keys()) == {6} and lt_m[6][1] == []

    # Check contiguity, page headers, and zero slack
    rg_m = _fields_to_map(fm[4][1][0])
    assert rg_m[3][1] == 2
    cursor = 4
    sum_bytes = 0
    for col_chunk in rg_m[1][1]:
        cc_m = _fields_to_map(col_chunk)
        assert set(cc_m.keys()) == {2, 3}  # no file_path (1)
        md_m = _fields_to_map(cc_m[3][1])
        assert set(md_m.keys()) == {1, 2, 3, 4, 5, 6, 7, 9}  # no statistics (12)
        assert cc_m[2][1] == cursor and md_m[9][1] == cursor
        assert md_m[2][1] == [0, 3] and md_m[4][1] == 0
        pdis = _Disasm(raw, cursor)
        ph_m = _fields_to_map(pdis.read_struct_fields())
        assert set(ph_m.keys()) == {1, 2, 3, 5}  # no crc (4)
        dph_m = _fields_to_map(ph_m[5][1])
        assert set(dph_m.keys()) == {1, 2, 3, 4}  # no statistics (5)
        assert dph_m[2][1] == 0 and dph_m[3][1] == 3 and dph_m[4][1] == 3
        hdr_len = pdis.pos - cursor
        assert md_m[6][1] == md_m[7][1] == hdr_len + ph_m[2][1]
        cursor += md_m[6][1]
        sum_bytes += md_m[6][1]
    assert rg_m[2][1] == sum_bytes
    assert cursor == len(raw) - 8 - flen

    # Adversarial tamper matrix
    # 1. bad magic / trailing byte / dead slack
    with pytest.raises(ParquetFormatError) as pexc:
        inspect_parquet_bytes(b"XXXX" + raw[4:])
    assert pexc.value.code is ParquetErrorCode.INVALID_MAGIC
    with pytest.raises(ParquetFormatError) as pexc:
        inspect_parquet_bytes(raw + b"\x00")
    assert pexc.value.code is ParquetErrorCode.INVALID_MAGIC
    slacked = raw[:4] + b"\x00" + raw[4:]
    with pytest.raises(ParquetFormatError) as pexc:
        inspect_parquet_bytes(slacked)
    assert pexc.value.code is ParquetErrorCode.LAYOUT_MISMATCH

    # 2. Unlisted Thrift field ID on FileMetaData (field 99)
    bad_footer_field = footer_bytes[:-1] + bytes([0x05]) + _golden_zigzag(99) + _golden_zigzag(1) + bytes([0x00])
    with pytest.raises(ParquetFormatError) as pexc:
        inspect_parquet_bytes(_rewrite_footer(raw, bad_footer_field))
    assert pexc.value.code is ParquetErrorCode.UNEXPECTED_FIELD

    # 3. Forbidden metadata key ("pandas")
    bad_meta = {**one_meta, "pandas": "{}"}
    with pytest.raises(ParquetFormatError) as pexc:
        write_daily_water_level_parquet((one_row,), metadata=bad_meta)
    assert pexc.value.code is ParquetErrorCode.INVALID_METADATA
    tampered_kv_footer = footer_bytes.replace(b"munbon.policy_id", b"pandas_meta_leak")
    with pytest.raises(ParquetFormatError) as pexc:
        inspect_parquet_bytes(_rewrite_footer(raw, tampered_kv_footer))
    assert pexc.value.code is ParquetErrorCode.METADATA_MISMATCH

    # 4. Altered created_by
    with pytest.raises(ParquetFormatError) as pexc:
        inspect_parquet_bytes(_rewrite_footer(raw, footer_bytes.replace(b"munbon-w1-s4d/1", b"other-writer/99")))
    assert pexc.value.code is ParquetErrorCode.METADATA_MISMATCH

    # 5. NaN and -0.0 bit-patterns in DOUBLE column payload
    mean_bits_pos = actual.index(struct.pack("<d", 123.45))
    nan_bytes = actual[:mean_bits_pos] + struct.pack("<d", float("nan")) + actual[mean_bits_pos + 8 :]
    with pytest.raises(ParquetFormatError) as pexc:
        inspect_parquet_bytes(nan_bytes)
    assert pexc.value.code is ParquetErrorCode.INVALID_VALUE
    neg_zero_bytes = actual[:mean_bits_pos] + b"\x00\x00\x00\x00\x00\x00\x00\x80" + actual[mean_bits_pos + 8 :]
    with pytest.raises(ParquetFormatError) as pexc:
        inspect_parquet_bytes(neg_zero_bytes)
    assert pexc.value.code is ParquetErrorCode.INVALID_VALUE

    # 6. Forbidden substring check
    with pytest.raises(ParquetFormatError) as pexc:
        inspect_parquet_bytes(raw, forbidden_substrings=(b"munbon-wl-daily-v1",))
    assert pexc.value.code is ParquetErrorCode.FORBIDDEN_CONTENT

    # 7. Reject -0.0 on write
    with pytest.raises(ParquetFormatError) as pexc:
        write_daily_water_level_parquet(
            (DailyWaterLevelRow(date(2026, 12, 1), 10, 5, -0.0, 0.0, 0.0),),
            metadata=one_meta,
        )
    assert pexc.value.code is ParquetErrorCode.INVALID_ROW

    # 8. ColumnChunk.file_path (field 1), Statistics (field 12), PageHeader.crc (field 4),
    #    extra column, compressed codec, -Infinity, negative stddev, overlong varint,
    #    long-form delta=0, unsorted key_value_metadata, out-of-window utc_day vs metadata
    actual_flen = struct.unpack("<I", actual[-8:-4])[0]
    actual_footer = actual[len(actual) - 8 - actual_flen : len(actual) - 8]
    injected_fp = actual_footer.replace(bytes([0x26, 0x08, 0x1C]), bytes([0x18, 0x01, ord("x"), 0x16, 0x08, 0x1C]), 1)
    assert injected_fp != actual_footer
    with pytest.raises(ParquetFormatError) as pexc:
        inspect_parquet_bytes(_rewrite_footer(actual, injected_fp))
    assert pexc.value.code is ParquetErrorCode.UNEXPECTED_FIELD

    # ColumnMetaData.statistics (field 12 = delta 3 from field 9 = 0x3C)
    col_meta_tail = bytes([0x26, 0x08, 0x00])
    injected_stats = actual_footer.replace(col_meta_tail, bytes([0x26, 0x08, 0x3C, 0x00, 0x00]), 1)
    assert injected_stats != actual_footer
    with pytest.raises(ParquetFormatError) as pexc:
        inspect_parquet_bytes(_rewrite_footer(actual, injected_stats))
    assert pexc.value.code is ParquetErrorCode.UNEXPECTED_FIELD

    # PageHeader.crc (field 4 = delta 1 from field 3, right before field 5 = 0x2C)
    ph_marker = bytes([0x15, 0x08, 0x2C])
    ph_pos = actual.index(ph_marker)
    injected_crc = actual[: ph_pos + 2] + bytes([0x15, 0x00, 0x1C]) + actual[ph_pos + 3 :]
    with pytest.raises(ParquetFormatError) as pexc:
        inspect_parquet_bytes(injected_crc)
    assert pexc.value.code is ParquetErrorCode.UNEXPECTED_FIELD

    # Compressed codec (field 4 in ColumnMetaData: 0x15 0x00 -> 0x15 0x02 = SNAPPY)
    codec_marker = bytes([0x15, 0x00, 0x16, 0x02])
    assert codec_marker in actual_footer
    compressed_footer = actual_footer.replace(codec_marker, bytes([0x15, 0x02, 0x16, 0x02]), 1)
    with pytest.raises(ParquetFormatError) as pexc:
        inspect_parquet_bytes(_rewrite_footer(actual, compressed_footer))
    assert pexc.value.code is ParquetErrorCode.SCHEMA_MISMATCH

    # -Infinity in DOUBLE column payload
    neginf_bytes = actual[:mean_bits_pos] + struct.pack("<d", float("-inf")) + actual[mean_bits_pos + 8 :]
    with pytest.raises(ParquetFormatError) as pexc:
        inspect_parquet_bytes(neginf_bytes)
    assert pexc.value.code is ParquetErrorCode.INVALID_VALUE

    # Negative level_cm_stddev rejected on write and inspect
    with pytest.raises(ParquetFormatError) as pexc:
        write_daily_water_level_parquet(
            (DailyWaterLevelRow(date(2026, 12, 1), 10, 5, 10.0, -1.0, 10.0),),
            metadata=one_meta,
        )
    assert pexc.value.code is ParquetErrorCode.INVALID_ROW
    sd_pos = actual.index(struct.pack("<d", 4.56))
    neg_sd_bytes = actual[:sd_pos] + struct.pack("<d", -4.56) + actual[sd_pos + 8 :]
    with pytest.raises(ParquetFormatError) as pexc:
        inspect_parquet_bytes(neg_sd_bytes)
    assert pexc.value.code is ParquetErrorCode.INVALID_VALUE

    # Overlong continuation varint on FileMetaData.version (0x15 0x02 -> 0x15 0x82 0x00)
    assert actual_footer[:2] == bytes([0x15, 0x02])
    with pytest.raises(ParquetFormatError) as pexc:
        inspect_parquet_bytes(_rewrite_footer(actual, bytes([0x15, 0x82, 0x00]) + actual_footer[2:]))
    assert pexc.value.code is ParquetErrorCode.CORRUPT_FOOTER

    # Non-minimal long-form delta=0 field header for FileMetaData.version (0x15 0x02 -> 0x05 0x02 0x02)
    with pytest.raises(ParquetFormatError) as pexc:
        inspect_parquet_bytes(_rewrite_footer(actual, bytes([0x05, 0x02, 0x02]) + actual_footer[2:]))
    assert pexc.value.code is ParquetErrorCode.CORRUPT_FOOTER

    # Unsorted key_value_metadata entries
    kv_a = bytes([0x18]) + _golden_bin(b"munbon.policy_id") + bytes([0x18]) + _golden_bin(b"munbon-wl-daily-v1") + bytes([0x00])
    kv_b = bytes([0x18]) + _golden_bin(b"munbon.schema") + bytes([0x18]) + _golden_bin(EXPORT_SCHEMA.encode("ascii")) + bytes([0x00])
    assert kv_a + kv_b in actual_footer
    with pytest.raises(ParquetFormatError) as pexc:
        inspect_parquet_bytes(_rewrite_footer(actual, actual_footer.replace(kv_a + kv_b, kv_b + kv_a, 1)))
    assert pexc.value.code is ParquetErrorCode.METADATA_MISMATCH

    # Extra schema column (list length 7 -> 8)
    schema_hdr = bytes([0x19, (7 << 4) | 12])
    assert schema_hdr in actual_footer
    with pytest.raises(ParquetFormatError) as pexc:
        inspect_parquet_bytes(_rewrite_footer(actual, actual_footer.replace(schema_hdr, bytes([0x19, (8 << 4) | 12]), 1)))
    assert pexc.value.code is ParquetErrorCode.SCHEMA_MISMATCH

    # Out-of-window utc_day vs metadata
    bad_win_meta = {**one_meta, "munbon.window_start_utc": "2026-01-01", "munbon.window_end_utc": "2026-01-02"}
    bad_win_blob = write_daily_water_level_parquet((one_row,), metadata=bad_win_meta)
    with pytest.raises(ParquetFormatError) as pexc:
        inspect_parquet_bytes(bad_win_blob)
    assert pexc.value.code is ParquetErrorCode.INVALID_VALUE


# ---------------------------------------------------------------------------
# T5: Network-disabled subprocess reader round-trip with audit hook (R7, R9)
# ---------------------------------------------------------------------------


def test_s4d_offline_reader_no_network() -> None:
    d1, d2 = date(2026, 12, 1), date(2026, 12, 2)
    art = build_sanitized_export(
        source=InMemoryRowSource(tuple(_make_day_rows(d1))),
        policy=_make_policy(),
        window_start_utc=d1,
        window_end_utc=d2,
        reference_now_utc=REF_NOW,
    )
    with short_priv_dir("mbs4d-t5-") as tmp:
        priv, pub = _gen_ed25519_keypair(tmp)
        out_dir = tmp / "out"
        out_dir.mkdir(mode=0o700)
        signer = OpenSSLEd25519Signer(key_id="exp-off", private_key_path=priv)
        payload = {
            "data_bytes": len(art.parquet_bytes),
            "data_generation": "101",
            "data_key": export_data_object_key("exp-offline-1111aaaa"),
            "data_sha256": art.parquet_sha256,
            "dataset": EXPORT_DATASET,
            "day_summaries": [
                {
                    "distinct_sensor_count": s.distinct_sensor_count,
                    "level_cm_mean": s.level_cm_mean,
                    "level_cm_p50": s.level_cm_p50,
                    "level_cm_stddev": s.level_cm_stddev,
                    "reading_count": s.reading_count,
                    "utc_day": s.utc_day,
                }
                for s in art.day_summaries
            ],
            "policy_id": art.policy_id,
            "release_id": "exp-offline-1111aaaa",
            "schema": EXPORT_RECEIPT_SCHEMA,
            "signing_algorithm": ED25519_SIGNING_ALGORITHM,
            "signing_key_id": "exp-off",
            "store_id": "gs://munbon-exports-nonprod",
            "window_end_utc": art.window_end_utc.isoformat(),
            "window_start_utc": art.window_start_utc.isoformat(),
        }
        sig = signer.sign(EXPORT_SIGNING_DOMAIN + encode_canonical_json(payload))
        receipt_bytes = encode_canonical_json(
            {"auth": {"signature": sig}, "payload": payload, "schema": EXPORT_ENVELOPE_SCHEMA}
        )
        files = publish_offline_export_dir(out_dir, art, receipt_bytes=receipt_bytes)
        assert files.receipt_path is not None

        script = (
            "import json, pathlib, sys\n"
            f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
            "from tools.dev.w1_s4.export_daily import verify_offline_parquet_file\n"
            "from tools.dev.w1_s4.crypto import ED25519_SIGNING_ALGORITHM, OpenSSLEd25519Verifier\n"
            "import _socket, subprocess\n"
            "def _audit(event, args):\n"
            "    for p in ('socket.', 'urllib.', 'http.', 'ftplib.', 'subprocess.', 'os.system', 'os.posix_spawn', 'os.exec'):\n"
            "        if event.startswith(p):\n"
            "            raise RuntimeError(f'blocked:{event}')\n"
            "sys.addaudithook(_audit)\n"
            "neg_sock = False\n"
            "try:\n"
            "    _socket.socket()\n"
            "except RuntimeError:\n"
            "    neg_sock = True\n"
            "neg_proc = False\n"
            "try:\n"
            "    subprocess.Popen(['/bin/true'])\n"
            "except RuntimeError:\n"
            "    neg_proc = True\n"
            "assert neg_sock and neg_proc\n"
            f"insp, ver = verify_offline_parquet_file(pathlib.Path({str(files.parquet_path)!r}))\n"
            "assert ver is None and len(insp.rows) == 1\n"
            "print(json.dumps({'rows': len(insp.rows), 'day': insp.rows[0].utc_day.isoformat(), 'neg_sock': neg_sock, 'neg_proc': neg_proc}))\n"
        )
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C"}
        proc = subprocess.run([sys.executable, "-I", "-B", "-c", script], capture_output=True, text=True, env=env, timeout=20)
        assert proc.returncode == 0, f"offline subprocess failed: {proc.returncode} {proc.stderr}"
        data = json.loads(proc.stdout.strip())
        assert data == {"rows": 1, "day": "2026-12-01", "neg_sock": True, "neg_proc": True}

        # Authenticated offline verify (outside audit hook because OpenSSL uses subprocess)
        verifier = OpenSSLEd25519Verifier({(ED25519_SIGNING_ALGORITHM, "exp-off"): pub})
        insp_auth, verified = verify_offline_parquet_file(
            files.parquet_path,
            receipt_path=files.receipt_path,
            verifier=verifier,
            expected_store_id="gs://munbon-exports-nonprod",
        )
        assert verified is not None and len(insp_auth.rows) == 1
        assert verified.day_summaries == art.day_summaries


# ---------------------------------------------------------------------------
# T6: Create-only publication, bucket isolation, day_claims, 366-day & local atomicity (R5, R8, R9)
# ---------------------------------------------------------------------------


class _AmbiguousReceiptStore(ObjectStore):
    """Wraps a real GcsObjectStore and raises AmbiguousWriteError after receipt commit."""

    def __init__(self, inner: GcsObjectStore) -> None:
        self._inner = inner
        self.fail_receipt_once = True

    @property
    def store_id(self) -> str:
        return self._inner.store_id

    def create_object(self, key: str, chunks: Iterable[bytes]) -> CreatedObject:
        if key.endswith("/receipt.json") and self.fail_receipt_once:
            self.fail_receipt_once = False
            self._inner.create_object(key, chunks)
            raise AmbiguousWriteError("lost ack")
        return self._inner.create_object(key, chunks)

    def read_object(self, key: str, *, expected_generation: str | None = None) -> AbstractContextManager[StoredObjectStream]:
        return self._inner.read_object(key, expected_generation=expected_generation)


class _RacingClaimStore(ObjectStore):
    """Injects a competing day_claim immediately after pre-flight read probes."""

    def __init__(self, inner: GcsObjectStore, race_day_key: str) -> None:
        self._inner = inner
        self._race_day_key = race_day_key
        self._injected = False

    @property
    def store_id(self) -> str:
        return self._inner.store_id

    def create_object(self, key: str, chunks: Iterable[bytes]) -> CreatedObject:
        if not self._injected:
            self._injected = True
            self._inner.create_object(self._race_day_key, (b'{"racer":true}\n',))
        return self._inner.create_object(key, chunks)

    def read_object(self, key: str, *, expected_generation: str | None = None) -> AbstractContextManager[StoredObjectStream]:
        return self._inner.read_object(key, expected_generation=expected_generation)


def test_s4d_publish_and_verify() -> None:
    d1, d2 = date(2026, 12, 1), date(2026, 12, 2)
    policy = _make_policy()
    art = build_sanitized_export(
        source=InMemoryRowSource(tuple(_make_day_rows(d1))),
        policy=policy,
        window_start_utc=d1,
        window_end_utc=d2,
        reference_now_utc=REF_NOW,
    )

    with short_priv_dir("mbs4d-t6-") as tmp:
        priv, pub = _gen_ed25519_keypair(tmp)
        signer = OpenSSLEd25519Signer(key_id="exp-k1", private_key_path=priv)
        verifier = OpenSSLEd25519Verifier({(ED25519_SIGNING_ALGORITHM, "exp-k1"): pub})
        srv = FakeGcsServer(expected_bearer="t6-tok")
        srv.start()
        try:
            # 1. Backup / archive / non-export gs:// buckets rejected before any POST
            for bad_bucket in (
                "munbon-backups-nonprod-db-29216315896",
                "prod-munbon-backups",
                "munbon-c1-archive-hold",
                "munbon-misc-data",
            ):
                bad_store = GcsObjectStore(
                    GcsStoreConfig(bucket=bad_bucket, api_base_url=srv.base_url, allow_insecure_loopback_http=True),
                    token_provider=StaticTokenProvider("t6-tok"),
                )
                with pytest.raises(ExportError) as exc:
                    publish_export(
                        "exp-bad-bucket-0001", art, bad_store, expected_store_id=bad_store.store_id, signer=signer
                    )
                assert exc.value.code is ExportErrorCode.STORE_ISOLATION_VIOLATION
            assert srv.post_count == 0
            with pytest.raises(ExportError) as exc:
                validate_export_store_id("gs://munbon-exports-nonprod/runs")
            assert exc.value.code is ExportErrorCode.STORE_ISOLATION_VIOLATION

            store = GcsObjectStore(
                GcsStoreConfig(
                    bucket="munbon-exports-nonprod",
                    api_base_url=srv.base_url,
                    allow_insecure_loopback_http=True,
                ),
                token_provider=StaticTokenProvider("t6-tok"),
            )

            # 2. expected_store_id mismatch
            with pytest.raises(ExportError) as exc:
                publish_export(
                    "exp-mismatch-0001", art, store, expected_store_id="gs://munbon-exports-other", signer=signer
                )
            assert exc.value.code is ExportErrorCode.STORE_ISOLATION_VIOLATION
            assert srv.post_count == 0

            # 3. Publish with ambiguous receipt write -> confirmed via readback without overwrite
            amb = _AmbiguousReceiptStore(store)
            published = publish_export(
                "exp-amb-20261201-01", art, amb, expected_store_id=store.store_id, signer=signer
            )
            assert published.data_key == export_data_object_key("exp-amb-20261201-01")
            assert published.receipt_key == export_receipt_object_key("exp-amb-20261201-01")
            assert len(published.day_claim_generations) == 1
            assert published.day_claim_generations[0][0] == "2026-12-01"
            claim_obj = srv.objects[("munbon-exports-nonprod", export_day_claim_object_key(d1))]
            claim_json = decode_canonical_json(claim_obj.data)
            assert claim_json["schema"] == EXPORT_DAY_CLAIM_SCHEMA
            assert claim_json["release_id"] == "exp-amb-20261201-01"

            # Verify read-only consumer succeeds
            ver = read_and_verify_export(
                "exp-amb-20261201-01",
                store,
                expected_store_id=store.store_id,
                verifier=verifier,
                expected_receipt_generation=published.receipt_generation,
            )
            assert ver.day_summaries == art.day_summaries

            # 4. Duplicate release_id -> RUN_CONFLICT or DIFFERENCING_RISK (day claim already exists -> DIFFERENCING_RISK with 0 new data objects)
            data_objs_before = len([k for k in srv.objects if k[1].endswith("data.parquet")])
            with pytest.raises(ExportError) as exc:
                publish_export(
                    "exp-other-20261201-02", art, store, expected_store_id=store.store_id, signer=signer
                )
            assert exc.value.code is ExportErrorCode.DIFFERENCING_RISK
            assert len([k for k in srv.objects if k[1].endswith("data.parquet")]) == data_objs_before

            # 5. Tampered parquet fails closed on read
            srv.tamper_get_byte.add(published.data_key)
            with pytest.raises(ExportError) as exc:
                read_and_verify_export(
                    "exp-amb-20261201-01", store, expected_store_id=store.store_id, verifier=verifier
                )
            assert exc.value.code is ExportErrorCode.INTEGRITY_MISMATCH
            srv.tamper_get_byte.clear()

            # 6. Full 366-day max-width export signs & verifies < 65,536 bytes
            start_366 = date(2024, 1, 1)
            end_366 = date(2025, 1, 1)  # 2024 leap year = 366 days
            rows_366: list[dict[str, Any]] = []
            for offset in range(366):
                cur = start_366 + timedelta(days=offset)
                rows_366.extend(_make_day_rows(cur, sensors=5, per_sensor=2, base_level=Decimal("4000.00")))
            art_366 = build_sanitized_export(
                source=InMemoryRowSource(tuple(rows_366)),
                policy=policy,
                window_start_utc=start_366,
                window_end_utc=end_366,
                reference_now_utc=REF_NOW,
            )
            assert len(art_366.day_summaries) == 366
            pub_366 = publish_export(
                "exp-leap366-2024-aa", art_366, store, expected_store_id=store.store_id, signer=signer
            )
            assert pub_366.receipt_bytes <= 65_536
            ver_366 = read_and_verify_export(
                "exp-leap366-2024-aa", store, expected_store_id=store.store_id, verifier=verifier
            )
            assert len(ver_366.rows) == 366

            # 7. Duplicate release_id on disjoint day after writing data fails RUN_CONFLICT
            d5, d6 = date(2026, 12, 5), date(2026, 12, 6)
            art_d5 = build_sanitized_export(
                source=InMemoryRowSource(tuple(_make_day_rows(d5))),
                policy=policy,
                window_start_utc=d5,
                window_end_utc=d6,
                reference_now_utc=REF_NOW,
            )
            # Pre-seed data object for same release_id -> RUN_CONFLICT
            store.create_object(export_data_object_key("exp-conflict-d5-001"), (b"occupied",))
            with pytest.raises(ExportError) as exc:
                publish_export(
                    "exp-conflict-d5-001", art_d5, store, expected_store_id=store.store_id, signer=signer
                )
            assert exc.value.code is ExportErrorCode.RUN_CONFLICT

            # 8. Signer pre-flight failure writes ZERO objects and burns ZERO day_claims (T2-HIGH-1)
            d7, d8 = date(2026, 12, 7), date(2026, 12, 8)
            art_d7 = build_sanitized_export(
                source=InMemoryRowSource(tuple(_make_day_rows(d7))),
                policy=policy,
                window_start_utc=d7,
                window_end_utc=d8,
                reference_now_utc=REF_NOW,
            )
            bad_priv = tmp / "bad_mode.der"
            bad_priv.write_bytes(priv.read_bytes())
            os.chmod(bad_priv, 0o644)
            bad_signer = OpenSSLEd25519Signer(key_id="exp-bad", private_key_path=bad_priv)
            posts_before = srv.post_count
            with pytest.raises(ExportError) as exc:
                publish_export(
                    "exp-bad-signer-d7-01", art_d7, store, expected_store_id=store.store_id, signer=bad_signer
                )
            assert exc.value.code is ExportErrorCode.RECEIPT_SIGN_FAILED
            assert srv.post_count == posts_before
            assert ("munbon-exports-nonprod", export_day_claim_object_key(d7)) not in srv.objects

            # 9. Racing day_claim injected after pre-flight probe writes ZERO data.parquet objects (T2-HIGH-1)
            data_before_race = len([k for k in srv.objects if k[1].endswith("data.parquet")])
            racer = _RacingClaimStore(store, export_day_claim_object_key(d7))
            with pytest.raises(ExportError) as exc:
                publish_export(
                    "exp-race-d7-00001", art_d7, racer, expected_store_id=store.store_id, signer=signer
                )
            assert exc.value.code is ExportErrorCode.DIFFERENCING_RISK
            assert len([k for k in srv.objects if k[1].endswith("data.parquet")]) == data_before_race

            # 10. Oversized remote data.parquet returns INTEGRITY_MISMATCH (not RECEIPT_TOO_LARGE)
            from tools.dev.w1_s4.export_daily import _read_bounded_object
            with pytest.raises(ExportError) as exc:
                _read_bounded_object(
                    store,
                    published.data_key,
                    expected_generation=published.data_generation,
                    max_bytes=16,
                    too_large_code=ExportErrorCode.INTEGRITY_MISMATCH,
                )
            assert exc.value.code is ExportErrorCode.INTEGRITY_MISMATCH

            # 11. PgExportSource rejects libpq URI/conninfo bypass in dbname & bad host/user (T1-H1)
            for bad_conn in (
                PgConnParams(host="127.0.0.1", port=5432, dbname="postgresql://remote.example:5432/db?sslmode=disable", user="u"),
                PgConnParams(host="127.0.0.1", port=5432, dbname="postgres://remote.example/db", user="u"),
                PgConnParams(host="127.0.0.1", port=5432, dbname="host=remote.example", user="u"),
                PgConnParams(host="127.0.0.1,remote.example", port=5432, dbname="sensor_lab", user="u"),
                PgConnParams(host="-hremote", port=5432, dbname="sensor_lab", user="u"),
            ):
                with pytest.raises(ExportError) as exc:
                    PgExportSource(bad_conn, "lab_timestamptz_float8_v1")
                assert exc.value.code is ExportErrorCode.INVALID_CONFIG
        finally:
            srv.close()

        # 12. Local atomic dir & offline verifier guards
        open_dir = tmp / "open755"
        open_dir.mkdir(mode=0o755)
        os.chmod(open_dir, 0o755)
        with pytest.raises(ExportError) as exc:
            publish_offline_export_dir(open_dir, art)
        assert exc.value.code is ExportErrorCode.UNSAFE_PATH

        good_dir = tmp / "good700"
        good_dir.mkdir(mode=0o700)
        os.chmod(good_dir, 0o700)
        out_files = publish_offline_export_dir(good_dir, art)
        with pytest.raises(ExportError) as exc:
            publish_offline_export_dir(good_dir, art)
        assert exc.value.code is ExportErrorCode.EXISTS

        # Pre-existing receipt.json leaves NO orphaned data.parquet (T1-M5 / T2-MEDIUM-1)
        partial_dir = tmp / "partial700"
        partial_dir.mkdir(mode=0o700)
        os.chmod(partial_dir, 0o700)
        (partial_dir / "receipt.json").write_bytes(b"{}\n")
        with pytest.raises(ExportError) as exc:
            publish_offline_export_dir(partial_dir, art, receipt_bytes=b'{"new":true}\n')
        assert exc.value.code is ExportErrorCode.EXISTS
        assert not (partial_dir / "data.parquet").exists()

        # Offline verify rejects backup store_id even when expected_store_id is None (T1-M3 / T2-HIGH-3)
        def _sign_offline_receipt(override_fields: dict[str, Any]) -> Path:
            r_payload: dict[str, Any] = {
                "data_bytes": len(art.parquet_bytes),
                "data_generation": "101",
                "data_key": export_data_object_key("exp-off-chk-0001"),
                "data_sha256": art.parquet_sha256,
                "dataset": EXPORT_DATASET,
                "day_summaries": [
                    {
                        "distinct_sensor_count": s.distinct_sensor_count,
                        "level_cm_mean": s.level_cm_mean,
                        "level_cm_p50": s.level_cm_p50,
                        "level_cm_stddev": s.level_cm_stddev,
                        "reading_count": s.reading_count,
                        "utc_day": s.utc_day,
                    }
                    for s in art.day_summaries
                ],
                "policy_id": art.policy_id,
                "release_id": "exp-off-chk-0001",
                "schema": EXPORT_RECEIPT_SCHEMA,
                "signing_algorithm": ED25519_SIGNING_ALGORITHM,
                "signing_key_id": "exp-k1",
                "store_id": "gs://munbon-exports-nonprod",
                "window_end_utc": art.window_end_utc.isoformat(),
                "window_start_utc": art.window_start_utc.isoformat(),
            }
            r_payload.update(override_fields)
            sig = signer.sign(EXPORT_SIGNING_DOMAIN + encode_canonical_json(r_payload))
            rp = tmp / f"r-{os.urandom(4).hex()}.json"
            rp.write_bytes(
                encode_canonical_json({"auth": {"signature": sig}, "payload": r_payload, "schema": EXPORT_ENVELOPE_SCHEMA})
            )
            return rp

        bad_sid_rcpt = _sign_offline_receipt({"store_id": "gs://munbon-backups-nonprod-db-29216315896"})
        with pytest.raises(ExportError) as exc:
            verify_offline_parquet_file(out_files.parquet_path, receipt_path=bad_sid_rcpt, verifier=verifier)
        assert exc.value.code is ExportErrorCode.STORE_ISOLATION_VIOLATION

        bad_date_rcpt = _sign_offline_receipt({"window_start_utc": "2026-02-31"})
        with pytest.raises(ExportError) as exc:
            verify_offline_parquet_file(out_files.parquet_path, receipt_path=bad_date_rcpt, verifier=verifier)
        assert exc.value.code is ExportErrorCode.RECEIPT_INVALID

        big_rcpt = tmp / "big_receipt.json"
        big_rcpt.write_bytes(b" " * 70_000)
        with pytest.raises(ExportError) as exc:
            verify_offline_parquet_file(out_files.parquet_path, receipt_path=big_rcpt, verifier=verifier)
        assert exc.value.code is ExportErrorCode.RECEIPT_TOO_LARGE

        link_dir = tmp / "symdir"
        os.symlink(good_dir, link_dir)
        with pytest.raises(ExportError) as exc:
            publish_offline_export_dir(link_dir, art)
        assert exc.value.code is ExportErrorCode.UNSAFE_PATH

        # Mismatched (receipt_path, verifier) rejected
        with pytest.raises(ExportError) as exc:
            verify_offline_parquet_file(out_files.parquet_path, verifier=verifier)
        assert exc.value.code is ExportErrorCode.INVALID_CONFIG
        with pytest.raises(ExportError) as exc:
            verify_offline_parquet_file(out_files.parquet_path, receipt_path=out_files.parquet_path)
        assert exc.value.code is ExportErrorCode.INVALID_CONFIG

        # FIFO rejected without hanging
        fifo_path = tmp / "fifo.parquet"
        os.mkfifo(fifo_path)
        with pytest.raises(ExportError) as exc:
            verify_offline_parquet_file(fifo_path)
        assert exc.value.code is ExportErrorCode.UNSAFE_PATH


# ---------------------------------------------------------------------------
# T7: Redacted CLI export & verify subprocess contract (R10)
# ---------------------------------------------------------------------------


def test_s4d_cli() -> None:
    d1 = date(2026, 12, 1)
    canary_sid = "CLI-CANARY-SENSOR-776655"
    canary_tok = "cli-bearer-canary-991122"
    rows = _make_day_rows(d1, sensor_prefix=canary_sid)

    with short_priv_dir("mbs4d-t7-") as tmp:
        priv, pub = _gen_ed25519_keypair(tmp)
        fixture_path = tmp / "rows.json"
        fixture_path.write_text(json.dumps(rows), encoding="utf-8")
        out_dir = tmp / "out"
        out_dir.mkdir(mode=0o700)
        os.chmod(out_dir, 0o700)

        exp_cfg = tmp / "export.json"
        exp_cfg.write_text(
            json.dumps(
                {
                    "source": {"mode": "fixture_json", "path": str(fixture_path)},
                    "policy": {"policy_id": "munbon-wl-daily-v1"},
                }
            ),
            encoding="utf-8",
        )
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C", "EXPORT_TOK": canary_tok}
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "tools.dev.w1_s4.export_daily",
                "export",
                "--config",
                str(exp_cfg),
                "--window-start",
                "2026-12-01",
                "--window-end",
                "2026-12-02",
                "--out-dir",
                str(out_dir),
            ],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert proc.returncode == 0
        assert proc.stdout.endswith("\n") and len(proc.stdout.splitlines()) == 1
        out_json = json.loads(proc.stdout)
        assert out_json["status"] == "EXPORT_WRITTEN_LOCAL"
        leaked = canary_sid in proc.stdout or canary_sid in proc.stderr or canary_tok in proc.stdout or canary_tok in proc.stderr
        assert not leaked

        # Standalone verify -> PARQUET_INSPECTED_UNAUTHENTICATED
        proc_v = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "tools.dev.w1_s4.export_daily",
                "verify",
                "--parquet",
                str(out_dir / "data.parquet"),
            ],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert proc_v.returncode == 0
        assert json.loads(proc_v.stdout)["status"] == "PARQUET_INSPECTED_UNAUTHENTICATED"

        # GCS export + authenticated verify via CLI
        srv = FakeGcsServer(expected_bearer=canary_tok)
        srv.start()
        try:
            gcs_exp_cfg = tmp / "export_gcs.json"
            gcs_exp_cfg.write_text(
                json.dumps(
                    {
                        "source": {"mode": "fixture_json", "path": str(fixture_path)},
                        "policy": {"policy_id": "munbon-wl-daily-v1"},
                        "gcs": {
                            "bucket": "munbon-exports-nonprod",
                            "api_base_url": srv.base_url,
                            "allow_insecure_loopback_http": True,
                            "expected_store_id": "gs://munbon-exports-nonprod",
                            "token_env": "EXPORT_TOK",
                        },
                        "signer": {"key_id": "exp-cli", "private_key_path": str(priv)},
                    }
                ),
                encoding="utf-8",
            )
            p_pub = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "tools.dev.w1_s4.export_daily",
                    "export",
                    "--config",
                    str(gcs_exp_cfg),
                    "--window-start",
                    "2026-12-01",
                    "--window-end",
                    "2026-12-02",
                    "--release-id",
                    "exp-cli-20261201-aa11",
                ],
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=20,
            )
            assert p_pub.returncode == 0
            assert json.loads(p_pub.stdout)["status"] == "EXPORT_PUBLISHED"

            gcs_ver_cfg = tmp / "verify_gcs.json"
            gcs_ver_cfg.write_text(
                json.dumps(
                    {
                        "gcs": {
                            "bucket": "munbon-exports-nonprod",
                            "api_base_url": srv.base_url,
                            "allow_insecure_loopback_http": True,
                            "expected_store_id": "gs://munbon-exports-nonprod",
                            "token_env": "EXPORT_TOK",
                        },
                        "verifier": {"allowed_keys": [{"key_id": "exp-cli", "public_key_path": str(pub)}]},
                    }
                ),
                encoding="utf-8",
            )
            p_ver = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "tools.dev.w1_s4.export_daily",
                    "verify",
                    "--config",
                    str(gcs_ver_cfg),
                    "--release-id",
                    "exp-cli-20261201-aa11",
                ],
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=20,
            )
            assert p_ver.returncode == 0
            assert json.loads(p_ver.stdout)["status"] == "EXPORT_VERIFIED"
        finally:
            srv.close()

        # Negative CLI configs: inline secret, duplicate JSON key, NaN, unknown key, privileged keys in verify
        bad_pw_key = "db_" + "pass" + "word"
        bad_configs = [
            json.dumps({"source": {"mode": "fixture_json", "path": "/tmp/x", bad_pw_key: "nope"}}),
            '{"policy":{"policy_id":"a"},"policy":{"policy_id":"b"}}',
            '{"policy":{"policy_id":"a","x":NaN}}',
            '{"unknown_root":1}',
        ]
        for idx, body in enumerate(bad_configs):
            bf = tmp / f"bad_{idx}.json"
            bf.write_text(body, encoding="utf-8")
            p_bad = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "tools.dev.w1_s4.export_daily",
                    "export",
                    "--config",
                    str(bf),
                    "--window-start",
                    "2026-12-01",
                    "--window-end",
                    "2026-12-02",
                    "--out-dir",
                    str(tmp),
                ],
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=20,
            )
            assert p_bad.returncode == 2
            assert json.loads(p_bad.stdout)["code"] == "INVALID_CONFIG"

        priv_in_verify = tmp / "priv_verify.json"
        priv_in_verify.write_text(
            json.dumps({"signer": {"key_id": "k", "private_key_path": str(priv)}}),
            encoding="utf-8",
        )
        p_pv = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "tools.dev.w1_s4.export_daily",
                "verify",
                "--config",
                str(priv_in_verify),
                "--release-id",
                "exp-cli-20261201-aa11",
            ],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert p_pv.returncode == 2
        assert json.loads(p_pv.stdout)["code"] == "INVALID_CONFIG"

        # Usage error
        p_u = subprocess.run(
            [sys.executable, "-B", "-m", "tools.dev.w1_s4.export_daily", "bogus"],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert p_u.returncode == 2

        # Compact date rejected (--window-start 20261201) -> exit 2 INVALID_WINDOW
        p_dt = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "tools.dev.w1_s4.export_daily",
                "export",
                "--config",
                str(exp_cfg),
                "--window-start",
                "20261201",
                "--window-end",
                "2026-12-02",
                "--out-dir",
                str(tmp),
            ],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert p_dt.returncode == 2
        assert json.loads(p_dt.stdout)["code"] == "INVALID_WINDOW"

        # Oversized config JSON -> exit 2 INVALID_CONFIG (not 3 PARQUET_INVALID)
        oversized_cfg = tmp / "oversized.json"
        oversized_cfg.write_bytes(b" " * 262_145)
        p_big = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "tools.dev.w1_s4.export_daily",
                "export",
                "--config",
                str(oversized_cfg),
                "--window-start",
                "2026-12-01",
                "--window-end",
                "2026-12-02",
                "--out-dir",
                str(tmp),
            ],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert p_big.returncode == 2
        assert json.loads(p_big.stdout)["code"] == "INVALID_CONFIG"


# ---------------------------------------------------------------------------
# T10: Runbook contract & static secret scan across F1-F5 (R10 + hygiene)
# ---------------------------------------------------------------------------


def test_s4d_runbook_and_hygiene() -> None:
    runbook = REPO_ROOT / "docs/operations/W1_S4D_SANITIZED_EXPORT.md"
    assert runbook.is_file(), "W1_S4D_SANITIZED_EXPORT.md is missing"
    text = runbook.read_text(encoding="utf-8")
    for required in (
        "lab_timestamptz_float8_v1",
        "sensor_service_naive_utc_numeric52_v1",
        "min_distinct_sensors",
        "max_single_sensor_share_bps",
        "day_claims",
        "tools.dev.w1_s4.export_daily",
        "W1_S4D_RUN_DOCKER_LAB=1",
        "W1_S4D_VERIFY_PYARROW=1",
        "W1-S4d-2",
        "pyarrow",
    ):
        assert required in text

    scanner_path = REPO_ROOT / "tools/security/scan_tracked_secrets.py"
    mod_name = "scan_tracked_secrets_s4d"
    spec = importlib.util.spec_from_file_location(mod_name, scanner_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop(mod_name, None)
    policy = mod._load_policy(REPO_ROOT, "HEAD", object_id_length=40)
    targets = [
        REPO_ROOT / "tools/dev/w1_s4/parquet_io.py",
        REPO_ROOT / "tools/dev/w1_s4/export_daily.py",
        REPO_ROOT / "tools/dev/w1_s4/__init__.py",
        REPO_ROOT / "tests/dev/test_w1_s4d_export_daily.py",
        REPO_ROOT / "tests/dev/test_w1_s4d_disposable_lab.py",
        REPO_ROOT / "tests/dev/test_w1_s4d_pyarrow_interop.py",
        REPO_ROOT / "tests/dev/test_w1_s4d2_live_gcs_lab.py",
        runbook,
    ]
    total = 0
    for path in targets:
        findings = mod._classify_blob(str(path.relative_to(REPO_ROOT)), path.read_bytes(), policy, frozenset())
        total += len(findings)
    assert total == 0
    assert ALLOWED_METADATA_KEYS == frozenset(VALID_METADATA.keys())
    import re

    assert "before any `W1-S4d-2` run" not in text
    assert "before any W1-S4d-2 run" not in text
    email_re = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
    ipv4_re = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
    has_runbook_email = bool(email_re.search(text))
    has_runbook_ip = bool(ipv4_re.search(text))
    assert not has_runbook_email, "email literal found in W1_S4D_SANITIZED_EXPORT.md"
    assert not has_runbook_ip, "IPv4 literal found in W1_S4D_SANITIZED_EXPORT.md"

    coding_log = REPO_ROOT / "coding-logs/2026-12-24-08-45-00 Coding Log (phase-3b-w1-s4-backup-export-archive).md"
    log_text = coding_log.read_text(encoding="utf-8")
    marker = "## Implementation & Verification (2026-12-30 +0700) - W1-S4d-2"
    assert marker in log_text
    s4d2_section = log_text.split(marker, 1)[1].split("\n## ", 1)[0]
    has_log_email = bool(email_re.search(s4d2_section))
    has_log_ip = bool(ipv4_re.search(s4d2_section))
    assert not has_log_email, "email literal found in W1-S4d-2 Coding Log section"
    assert not has_log_ip, "IPv4 literal found in W1-S4d-2 Coding Log section"


def test_s4d2_export_store_governance_config(monkeypatch: pytest.MonkeyPatch) -> None:
    from tools.dev.w1_s4.export_daily import _build_export_store

    monkeypatch.setenv("W1_S4D2_UNIT_TOK", "unit-bearer-value")
    kms_prefix = (
        "projects/munbon-backups-nonprod/locations/asia-southeast1"
        "/keyRings/munbon-backups-kr/cryptoKeys/gcs-backups-cmek"
    )
    base_gcs: dict[str, Any] = {
        "bucket": "munbon-exports-nonprod-29216315896",
        "prefix": "qualification/w1-s4d2",
        "expected_store_id": "gs://munbon-exports-nonprod-29216315896/qualification/w1-s4d2",
        "tok" + "en_env": "W1_S4D2_UNIT_TOK",
    }

    store, expected_store_id = _build_export_store(
        {
            **base_gcs,
            "expected_kms_key_prefix": kms_prefix,
            "require_object_retention": True,
            "min_retention_seconds": 2_592_000,
        }
    )
    assert expected_store_id == base_gcs["expected_store_id"]
    assert store._config.expected_kms_key_prefix == kms_prefix
    assert store._config.require_object_retention is True
    assert store._config.min_retention_seconds == 2_592_000

    # Absent governance fields keep existing defaults.
    default_store, _ = _build_export_store(base_gcs)
    assert default_store._config.expected_kms_key_prefix is None
    assert default_store._config.require_object_retention is False
    assert default_store._config.min_retention_seconds is None

    # Explicit null disables optional nullable governance fields.
    null_store, _ = _build_export_store(
        {
            **base_gcs,
            "expected_kms_key_prefix": None,
            "require_object_retention": False,
            "min_retention_seconds": None,
        }
    )
    assert null_store._config.expected_kms_key_prefix is None
    assert null_store._config.require_object_retention is False
    assert null_store._config.min_retention_seconds is None

    invalid_cases: list[dict[str, Any]] = [
        {"expected_kms_key_prefix": ""},
        {"expected_kms_key_prefix": "   "},
        {"expected_kms_key_prefix": 123},
        {"expected_kms_key_prefix": "projects/bad"},
        {"expected_kms_key_prefix": kms_prefix + "/cryptoKeyVersions/1"},
        {"require_object_retention": "true"},
        {"require_object_retention": 1},
        {"require_object_retention": None},
        {"require_object_retention": True, "min_retention_seconds": True},
        {"require_object_retention": True, "min_retention_seconds": 0},
        {"require_object_retention": True, "min_retention_seconds": -60},
        {"require_object_retention": True, "min_retention_seconds": 1.5},
        {"require_object_retention": True, "min_retention_seconds": "2592000"},
        {"require_object_retention": False, "min_retention_seconds": 2_592_000},
        {"min_retention_seconds": 2_592_000},
    ]
    for override in invalid_cases:
        with pytest.raises(ExportError) as exc:
            _build_export_store({**base_gcs, **override})
        assert exc.value.code is ExportErrorCode.INVALID_CONFIG
