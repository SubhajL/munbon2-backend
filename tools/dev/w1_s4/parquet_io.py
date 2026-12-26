"""Zero-dependency deterministic Apache Parquet v1 writer and inspector (W1-S4d)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from enum import Enum
import hashlib
import math
import struct
from typing import Any, Final

PARQUET_MAGIC: Final[bytes] = b"PAR1"
PARQUET_CREATED_BY: Final[str] = "munbon-w1-s4d/1"
PARQUET_SCHEMA_NAME: Final[str] = "schema"
DAILY_WATER_LEVEL_COLUMNS: Final[tuple[str, ...]] = (
    "utc_day",
    "reading_count",
    "distinct_sensor_count",
    "level_cm_mean",
    "level_cm_stddev",
    "level_cm_p50",
)
ALLOWED_METADATA_KEYS: Final[frozenset[str]] = frozenset(
    {
        "munbon.policy_id",
        "munbon.schema",
        "munbon.unit.level",
        "munbon.window_end_utc",
        "munbon.window_start_utc",
    }
)
DEFAULT_MAX_PARQUET_BYTES: Final[int] = 16 * 1024 * 1024
MAX_PARQUET_ROWS: Final[int] = 366

_EPOCH_DATE: Final[date] = date(1970, 1, 1)
_NEG_ZERO_DOUBLE_BYTES: Final[bytes] = b"\x00\x00\x00\x00\x00\x00\x00\x80"
_MAX_METADATA_VALUE_CHARS: Final[int] = 128

# Parquet thrift enum values
_PQ_TYPE_INT32: Final[int] = 1
_PQ_TYPE_INT64: Final[int] = 2
_PQ_TYPE_DOUBLE: Final[int] = 5
_PQ_REP_REQUIRED: Final[int] = 0
_PQ_CONVERTED_DATE: Final[int] = 6
_PQ_CODEC_UNCOMPRESSED: Final[int] = 0
_PQ_ENC_PLAIN: Final[int] = 0
_PQ_ENC_RLE: Final[int] = 3
_PQ_PAGE_DATA: Final[int] = 0

# Thrift TCompactProtocol wire types
_CT_I32: Final[int] = 5
_CT_I64: Final[int] = 6
_CT_BINARY: Final[int] = 8
_CT_LIST: Final[int] = 9
_CT_STRUCT: Final[int] = 12

_COL_TYPES: Final[tuple[tuple[str, int], ...]] = (
    ("utc_day", _PQ_TYPE_INT32),
    ("reading_count", _PQ_TYPE_INT64),
    ("distinct_sensor_count", _PQ_TYPE_INT64),
    ("level_cm_mean", _PQ_TYPE_DOUBLE),
    ("level_cm_stddev", _PQ_TYPE_DOUBLE),
    ("level_cm_p50", _PQ_TYPE_DOUBLE),
)

_EXPECTED_FILE_META_FIELDS: Final[frozenset[int]] = frozenset({1, 2, 3, 4, 5, 6})
_EXPECTED_ROOT_SCHEMA_FIELDS: Final[frozenset[int]] = frozenset({4, 5})
_EXPECTED_UTC_DAY_SCHEMA_FIELDS: Final[frozenset[int]] = frozenset({1, 3, 4, 6, 10})
_EXPECTED_LEAF_SCHEMA_FIELDS: Final[frozenset[int]] = frozenset({1, 3, 4})
_EXPECTED_ROW_GROUP_FIELDS: Final[frozenset[int]] = frozenset({1, 2, 3})
_EXPECTED_COL_CHUNK_FIELDS: Final[frozenset[int]] = frozenset({2, 3})
_EXPECTED_COL_META_FIELDS: Final[frozenset[int]] = frozenset({1, 2, 3, 4, 5, 6, 7, 9})
_EXPECTED_PAGE_HEADER_FIELDS: Final[frozenset[int]] = frozenset({1, 2, 3, 5})
_EXPECTED_DATA_PAGE_HEADER_FIELDS: Final[frozenset[int]] = frozenset({1, 2, 3, 4})
_EXPECTED_KV_FIELDS: Final[frozenset[int]] = frozenset({1, 2})


class ParquetErrorCode(str, Enum):
    INVALID_ROW = "INVALID_ROW"
    INVALID_METADATA = "INVALID_METADATA"
    ENCODE_FAILED = "ENCODE_FAILED"
    INVALID_MAGIC = "INVALID_MAGIC"
    TOO_LARGE = "TOO_LARGE"
    CORRUPT_FOOTER = "CORRUPT_FOOTER"
    UNEXPECTED_FIELD = "UNEXPECTED_FIELD"
    SCHEMA_MISMATCH = "SCHEMA_MISMATCH"
    METADATA_MISMATCH = "METADATA_MISMATCH"
    LAYOUT_MISMATCH = "LAYOUT_MISMATCH"
    INVALID_VALUE = "INVALID_VALUE"
    FORBIDDEN_CONTENT = "FORBIDDEN_CONTENT"


class ParquetFormatError(Exception):
    """Closed, redacted Parquet wire-format error carrying only a ParquetErrorCode."""

    def __init__(self, code: ParquetErrorCode) -> None:
        self.code = code
        super().__init__(code.value)


@dataclass(frozen=True)
class DailyWaterLevelRow:
    """Single non-null daily aggregated water-level row encoded into Parquet."""

    utc_day: date
    reading_count: int
    distinct_sensor_count: int
    level_cm_mean: float
    level_cm_stddev: float
    level_cm_p50: float


@dataclass(frozen=True)
class InspectedParquetArtifact:
    """Verified decoded output returned by inspect_parquet_bytes."""

    rows: tuple[DailyWaterLevelRow, ...]
    metadata: dict[str, str]
    created_by: str
    byte_length: int
    sha256: str


# ---------------------------------------------------------------------------
# Minimal Thrift TCompactProtocol encoder
# ---------------------------------------------------------------------------


def _encode_uvarint(value: int) -> bytes:
    if value < 0:
        raise ParquetFormatError(ParquetErrorCode.ENCODE_FAILED)
    out = bytearray()
    n = value
    while True:
        byte = n & 0x7F
        n >>= 7
        if n:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _encode_zigzag_i32(value: int) -> bytes:
    if not (-(1 << 31) <= value < (1 << 31)):
        raise ParquetFormatError(ParquetErrorCode.ENCODE_FAILED)
    zz = (value << 1) if value >= 0 else ((-value) << 1) - 1
    return _encode_uvarint(zz)


def _encode_zigzag_i64(value: int) -> bytes:
    if not (-(1 << 63) <= value < (1 << 63)):
        raise ParquetFormatError(ParquetErrorCode.ENCODE_FAILED)
    zz = (value << 1) if value >= 0 else ((-value) << 1) - 1
    return _encode_uvarint(zz)


def _field_header(prev_id: int, field_id: int, compact_type: int) -> bytes:
    delta = field_id - prev_id
    if 1 <= delta <= 15:
        return bytes([(delta << 4) | compact_type])
    return bytes([compact_type]) + _encode_zigzag_i32(field_id)


def _encode_binary(raw: bytes) -> bytes:
    return _encode_uvarint(len(raw)) + raw


def _encode_list_header(elem_type: int, length: int) -> bytes:
    if length < 15:
        return bytes([(length << 4) | elem_type])
    return bytes([0xF0 | elem_type]) + _encode_uvarint(length)


def _validate_ascii_printable(value: object, *, max_len: int = _MAX_METADATA_VALUE_CHARS) -> str:
    if type(value) is not str or not (1 <= len(value) <= max_len):
        raise ParquetFormatError(ParquetErrorCode.INVALID_METADATA)
    for ch in value:
        code = ord(ch)
        if code < 0x20 or code > 0x7E:
            raise ParquetFormatError(ParquetErrorCode.INVALID_METADATA)
    return value


def _validate_metadata(metadata: Mapping[str, str]) -> dict[str, str]:
    if not isinstance(metadata, Mapping):
        raise ParquetFormatError(ParquetErrorCode.INVALID_METADATA)
    keys = set(metadata.keys())
    if keys != ALLOWED_METADATA_KEYS:
        raise ParquetFormatError(ParquetErrorCode.INVALID_METADATA)
    clean: dict[str, str] = {}
    for key in sorted(keys):
        val = _validate_ascii_printable(metadata[key])
        clean[key] = val
    return clean


def _validate_double(value: object, *, error_code: ParquetErrorCode) -> float:
    if type(value) is not float:
        raise ParquetFormatError(error_code)
    if not math.isfinite(value):
        raise ParquetFormatError(error_code)
    packed = struct.pack("<d", value)
    if packed == _NEG_ZERO_DOUBLE_BYTES:
        raise ParquetFormatError(error_code)
    return value


def _validate_rows(rows: Sequence[DailyWaterLevelRow]) -> list[DailyWaterLevelRow]:
    if not (1 <= len(rows) <= MAX_PARQUET_ROWS):
        raise ParquetFormatError(ParquetErrorCode.INVALID_ROW)
    out: list[DailyWaterLevelRow] = []
    prev_day: date | None = None
    for row in rows:
        if type(row) is not DailyWaterLevelRow:
            raise ParquetFormatError(ParquetErrorCode.INVALID_ROW)
        if type(row.utc_day) is not date:
            raise ParquetFormatError(ParquetErrorCode.INVALID_ROW)
        if prev_day is not None and row.utc_day <= prev_day:
            raise ParquetFormatError(ParquetErrorCode.INVALID_ROW)
        prev_day = row.utc_day
        epoch_days = (row.utc_day - _EPOCH_DATE).days
        if not (-(1 << 31) <= epoch_days < (1 << 31)):
            raise ParquetFormatError(ParquetErrorCode.INVALID_ROW)
        if type(row.reading_count) is not int or type(row.distinct_sensor_count) is not int:
            raise ParquetFormatError(ParquetErrorCode.INVALID_ROW)
        if row.distinct_sensor_count < 1 or row.reading_count < row.distinct_sensor_count:
            raise ParquetFormatError(ParquetErrorCode.INVALID_ROW)
        if row.reading_count >= (1 << 63) or row.distinct_sensor_count >= (1 << 63):
            raise ParquetFormatError(ParquetErrorCode.INVALID_ROW)
        _validate_double(row.level_cm_mean, error_code=ParquetErrorCode.INVALID_ROW)
        stddev_val = _validate_double(row.level_cm_stddev, error_code=ParquetErrorCode.INVALID_ROW)
        if stddev_val < 0.0:
            raise ParquetFormatError(ParquetErrorCode.INVALID_ROW)
        _validate_double(row.level_cm_p50, error_code=ParquetErrorCode.INVALID_ROW)
        out.append(row)
    return out


def _encode_data_page_header(num_rows: int) -> bytes:
    out = bytearray()
    out.extend(_field_header(0, 1, _CT_I32))
    out.extend(_encode_zigzag_i32(num_rows))
    out.extend(_field_header(1, 2, _CT_I32))
    out.extend(_encode_zigzag_i32(_PQ_ENC_PLAIN))
    out.extend(_field_header(2, 3, _CT_I32))
    out.extend(_encode_zigzag_i32(_PQ_ENC_RLE))
    out.extend(_field_header(3, 4, _CT_I32))
    out.extend(_encode_zigzag_i32(_PQ_ENC_RLE))
    out.append(0x00)
    return bytes(out)


def _encode_page_header(num_rows: int, payload_len: int) -> bytes:
    out = bytearray()
    out.extend(_field_header(0, 1, _CT_I32))
    out.extend(_encode_zigzag_i32(_PQ_PAGE_DATA))
    out.extend(_field_header(1, 2, _CT_I32))
    out.extend(_encode_zigzag_i32(payload_len))
    out.extend(_field_header(2, 3, _CT_I32))
    out.extend(_encode_zigzag_i32(payload_len))
    out.extend(_field_header(3, 5, _CT_STRUCT))
    out.extend(_encode_data_page_header(num_rows))
    out.append(0x00)
    return bytes(out)


def _encode_column_chunk(
    col_name: str,
    pq_type: int,
    num_rows: int,
    chunk_offset: int,
    chunk_total_bytes: int,
) -> bytes:
    meta = bytearray()
    meta.extend(_field_header(0, 1, _CT_I32))
    meta.extend(_encode_zigzag_i32(pq_type))
    meta.extend(_field_header(1, 2, _CT_LIST))
    meta.extend(_encode_list_header(_CT_I32, 2))
    meta.extend(_encode_zigzag_i32(_PQ_ENC_PLAIN))
    meta.extend(_encode_zigzag_i32(_PQ_ENC_RLE))
    meta.extend(_field_header(2, 3, _CT_LIST))
    meta.extend(_encode_list_header(_CT_BINARY, 1))
    meta.extend(_encode_binary(col_name.encode("ascii")))
    meta.extend(_field_header(3, 4, _CT_I32))
    meta.extend(_encode_zigzag_i32(_PQ_CODEC_UNCOMPRESSED))
    meta.extend(_field_header(4, 5, _CT_I64))
    meta.extend(_encode_zigzag_i64(num_rows))
    meta.extend(_field_header(5, 6, _CT_I64))
    meta.extend(_encode_zigzag_i64(chunk_total_bytes))
    meta.extend(_field_header(6, 7, _CT_I64))
    meta.extend(_encode_zigzag_i64(chunk_total_bytes))
    meta.extend(_field_header(7, 9, _CT_I64))
    meta.extend(_encode_zigzag_i64(chunk_offset))
    meta.append(0x00)

    chunk = bytearray()
    chunk.extend(_field_header(0, 2, _CT_I64))
    chunk.extend(_encode_zigzag_i64(chunk_offset))
    chunk.extend(_field_header(2, 3, _CT_STRUCT))
    chunk.extend(meta)
    chunk.append(0x00)
    return bytes(chunk)


def _encode_schema() -> bytes:
    out = bytearray()
    out.extend(_encode_list_header(_CT_STRUCT, 1 + len(_COL_TYPES)))
    # Root SchemaElement
    out.extend(_field_header(0, 4, _CT_BINARY))
    out.extend(_encode_binary(PARQUET_SCHEMA_NAME.encode("ascii")))
    out.extend(_field_header(4, 5, _CT_I32))
    out.extend(_encode_zigzag_i32(len(_COL_TYPES)))
    out.append(0x00)
    # Leaf SchemaElements
    for col_name, pq_type in _COL_TYPES:
        out.extend(_field_header(0, 1, _CT_I32))
        out.extend(_encode_zigzag_i32(pq_type))
        out.extend(_field_header(1, 3, _CT_I32))
        out.extend(_encode_zigzag_i32(_PQ_REP_REQUIRED))
        out.extend(_field_header(3, 4, _CT_BINARY))
        out.extend(_encode_binary(col_name.encode("ascii")))
        if col_name == "utc_day":
            out.extend(_field_header(4, 6, _CT_I32))
            out.extend(_encode_zigzag_i32(_PQ_CONVERTED_DATE))
            out.extend(_field_header(6, 10, _CT_STRUCT))
            out.extend(_field_header(0, 6, _CT_STRUCT))
            out.append(0x00)  # DateType stop
            out.append(0x00)  # LogicalType stop
        out.append(0x00)
    return bytes(out)


def write_daily_water_level_parquet(
    rows: Sequence[DailyWaterLevelRow],
    *,
    metadata: Mapping[str, str],
) -> bytes:
    """Encode daily aggregate rows into deterministic Apache Parquet v1 bytes."""
    clean_rows = _validate_rows(rows)
    clean_meta = _validate_metadata(metadata)
    num_rows = len(clean_rows)

    payloads: list[bytes] = [
        b"".join(struct.pack("<i", (r.utc_day - _EPOCH_DATE).days) for r in clean_rows),
        b"".join(struct.pack("<q", r.reading_count) for r in clean_rows),
        b"".join(struct.pack("<q", r.distinct_sensor_count) for r in clean_rows),
        b"".join(struct.pack("<d", r.level_cm_mean) for r in clean_rows),
        b"".join(struct.pack("<d", r.level_cm_stddev) for r in clean_rows),
        b"".join(struct.pack("<d", r.level_cm_p50) for r in clean_rows),
    ]

    buf = bytearray(PARQUET_MAGIC)
    chunks_encoded = bytearray()
    total_byte_size = 0
    for (col_name, pq_type), payload in zip(_COL_TYPES, payloads, strict=True):
        page_hdr = _encode_page_header(num_rows, len(payload))
        chunk_offset = len(buf)
        chunk_total = len(page_hdr) + len(payload)
        buf.extend(page_hdr)
        buf.extend(payload)
        total_byte_size += chunk_total
        chunks_encoded.extend(
            _encode_column_chunk(col_name, pq_type, num_rows, chunk_offset, chunk_total)
        )

    row_group = bytearray()
    row_group.extend(_field_header(0, 1, _CT_LIST))
    row_group.extend(_encode_list_header(_CT_STRUCT, len(_COL_TYPES)))
    row_group.extend(chunks_encoded)
    row_group.extend(_field_header(1, 2, _CT_I64))
    row_group.extend(_encode_zigzag_i64(total_byte_size))
    row_group.extend(_field_header(2, 3, _CT_I64))
    row_group.extend(_encode_zigzag_i64(num_rows))
    row_group.append(0x00)

    kv_list = bytearray()
    for key in sorted(clean_meta.keys()):
        kv_list.extend(_field_header(0, 1, _CT_BINARY))
        kv_list.extend(_encode_binary(key.encode("ascii")))
        kv_list.extend(_field_header(1, 2, _CT_BINARY))
        kv_list.extend(_encode_binary(clean_meta[key].encode("ascii")))
        kv_list.append(0x00)

    footer = bytearray()
    footer.extend(_field_header(0, 1, _CT_I32))
    footer.extend(_encode_zigzag_i32(1))
    footer.extend(_field_header(1, 2, _CT_LIST))
    footer.extend(_encode_schema())
    footer.extend(_field_header(2, 3, _CT_I64))
    footer.extend(_encode_zigzag_i64(num_rows))
    footer.extend(_field_header(3, 4, _CT_LIST))
    footer.extend(_encode_list_header(_CT_STRUCT, 1))
    footer.extend(row_group)
    footer.extend(_field_header(4, 5, _CT_LIST))
    footer.extend(_encode_list_header(_CT_STRUCT, len(clean_meta)))
    footer.extend(kv_list)
    footer.extend(_field_header(5, 6, _CT_BINARY))
    footer.extend(_encode_binary(PARQUET_CREATED_BY.encode("ascii")))
    footer.append(0x00)

    buf.extend(footer)
    buf.extend(struct.pack("<I", len(footer)))
    buf.extend(PARQUET_MAGIC)
    return bytes(buf)


# ---------------------------------------------------------------------------
# Fail-closed independent Thrift TCompactProtocol decoder & inspector
# ---------------------------------------------------------------------------


class _StrictCompactReader:
    def __init__(self, data: bytes, pos: int = 0, end: int | None = None) -> None:
        self._data = data
        self._pos = pos
        self._end = len(data) if end is None else end

    @property
    def pos(self) -> int:
        return self._pos

    def _read_byte(self, *, error_code: ParquetErrorCode) -> int:
        if self._pos >= self._end:
            raise ParquetFormatError(error_code)
        b = self._data[self._pos]
        self._pos += 1
        return b

    def _read_uvarint(self, *, max_bits: int, error_code: ParquetErrorCode) -> int:
        shift = 0
        out = 0
        while True:
            b = self._read_byte(error_code=error_code)
            if shift > 0 and b == 0:
                raise ParquetFormatError(error_code)
            out |= (b & 0x7F) << shift
            if (b & 0x80) == 0:
                if out >= (1 << max_bits):
                    raise ParquetFormatError(error_code)
                return out
            shift += 7
            if shift > max_bits + 7:
                raise ParquetFormatError(error_code)

    def _read_zigzag(self, *, bits: int, error_code: ParquetErrorCode) -> int:
        raw = self._read_uvarint(max_bits=bits, error_code=error_code)
        return (raw >> 1) ^ -(raw & 1)

    def _read_binary(self, *, max_len: int, error_code: ParquetErrorCode) -> bytes:
        length = self._read_uvarint(max_bits=32, error_code=error_code)
        if length > max_len or self._pos + length > self._end:
            raise ParquetFormatError(error_code)
        out = self._data[self._pos : self._pos + length]
        self._pos += length
        return out

    def _read_primitive_or_none(self, ctype: int, *, error_code: ParquetErrorCode) -> Any:
        if ctype == _CT_I32:
            return self._read_zigzag(bits=32, error_code=error_code)
        if ctype == _CT_I64:
            return self._read_zigzag(bits=64, error_code=error_code)
        if ctype == _CT_BINARY:
            return self._read_binary(max_len=4096, error_code=error_code)
        if ctype == _CT_LIST or ctype == _CT_STRUCT:
            return None
        raise ParquetFormatError(ParquetErrorCode.UNEXPECTED_FIELD)

    def read_list_header(self, *, expected_elem_type: int, error_code: ParquetErrorCode) -> int:
        hdr = self._read_byte(error_code=error_code)
        size = (hdr >> 4) & 0x0F
        etype = hdr & 0x0F
        if etype != expected_elem_type:
            raise ParquetFormatError(ParquetErrorCode.UNEXPECTED_FIELD)
        if size == 15:
            size = self._read_uvarint(max_bits=32, error_code=error_code)
            if size < 15:
                raise ParquetFormatError(error_code)
        return size


def _next_field(
    reader: _StrictCompactReader,
    prev_id: int,
    *,
    allowed: Mapping[int, int],
    error_code: ParquetErrorCode,
) -> tuple[int, int] | None:
    tag = reader._read_byte(error_code=error_code)
    if tag == 0x00:
        return None
    delta = (tag >> 4) & 0x0F
    ctype = tag & 0x0F
    fid = reader._read_zigzag(bits=16, error_code=error_code) if delta == 0 else prev_id + delta
    if fid <= prev_id or (delta == 0 and 1 <= fid - prev_id <= 15):
        raise ParquetFormatError(error_code)
    if fid not in allowed:
        raise ParquetFormatError(ParquetErrorCode.UNEXPECTED_FIELD)
    if ctype != allowed[fid]:
        raise ParquetFormatError(ParquetErrorCode.UNEXPECTED_FIELD)
    return fid, ctype


def _parse_schema_list(reader: _StrictCompactReader) -> None:
    ec = ParquetErrorCode.CORRUPT_FOOTER
    count = reader.read_list_header(expected_elem_type=_CT_STRUCT, error_code=ec)
    if count != 1 + len(_COL_TYPES):
        raise ParquetFormatError(ParquetErrorCode.SCHEMA_MISMATCH)

    # Root SchemaElement
    root_allowed = {4: _CT_BINARY, 5: _CT_I32}
    root: dict[int, Any] = {}
    prev = 0
    while (hdr := _next_field(reader, prev, allowed=root_allowed, error_code=ec)) is not None:
        fid, ctype = hdr
        prev = fid
        if fid in root:
            raise ParquetFormatError(ec)
        root[fid] = reader._read_primitive_or_none(ctype, error_code=ec)
    if set(root.keys()) != _EXPECTED_ROOT_SCHEMA_FIELDS:
        raise ParquetFormatError(ParquetErrorCode.SCHEMA_MISMATCH)
    if root[4] != PARQUET_SCHEMA_NAME.encode("ascii") or root[5] != len(_COL_TYPES):
        raise ParquetFormatError(ParquetErrorCode.SCHEMA_MISMATCH)

    for col_name, pq_type in _COL_TYPES:
        allowed = (
            {1: _CT_I32, 3: _CT_I32, 4: _CT_BINARY, 6: _CT_I32, 10: _CT_STRUCT}
            if col_name == "utc_day"
            else {1: _CT_I32, 3: _CT_I32, 4: _CT_BINARY}
        )
        elem: dict[int, Any] = {}
        prev = 0
        while (hdr := _next_field(reader, prev, allowed=allowed, error_code=ec)) is not None:
            fid, ctype = hdr
            prev = fid
            if fid in elem:
                raise ParquetFormatError(ec)
            if fid == 10:
                lt_hdr = _next_field(reader, 0, allowed={6: _CT_STRUCT}, error_code=ec)
                if lt_hdr is None:
                    raise ParquetFormatError(ParquetErrorCode.SCHEMA_MISMATCH)
                dt_end = reader._read_byte(error_code=ec)
                if dt_end != 0x00:
                    raise ParquetFormatError(ParquetErrorCode.UNEXPECTED_FIELD)
                lt_end = reader._read_byte(error_code=ec)
                if lt_end != 0x00:
                    raise ParquetFormatError(ParquetErrorCode.UNEXPECTED_FIELD)
                elem[fid] = "DATE"
            else:
                elem[fid] = reader._read_primitive_or_none(ctype, error_code=ec)
        expected_fields = _EXPECTED_UTC_DAY_SCHEMA_FIELDS if col_name == "utc_day" else _EXPECTED_LEAF_SCHEMA_FIELDS
        if set(elem.keys()) != expected_fields:
            raise ParquetFormatError(ParquetErrorCode.SCHEMA_MISMATCH)
        if elem[1] != pq_type or elem[3] != _PQ_REP_REQUIRED or elem[4] != col_name.encode("ascii"):
            raise ParquetFormatError(ParquetErrorCode.SCHEMA_MISMATCH)
        if col_name == "utc_day" and (elem[6] != _PQ_CONVERTED_DATE or elem[10] != "DATE"):
            raise ParquetFormatError(ParquetErrorCode.SCHEMA_MISMATCH)


def _parse_col_meta(reader: _StrictCompactReader) -> dict[int, Any]:
    ec = ParquetErrorCode.CORRUPT_FOOTER
    allowed = {
        1: _CT_I32,
        2: _CT_LIST,
        3: _CT_LIST,
        4: _CT_I32,
        5: _CT_I64,
        6: _CT_I64,
        7: _CT_I64,
        9: _CT_I64,
    }
    meta: dict[int, Any] = {}
    prev = 0
    while (hdr := _next_field(reader, prev, allowed=allowed, error_code=ec)) is not None:
        fid, ctype = hdr
        prev = fid
        if fid in meta:
            raise ParquetFormatError(ec)
        if fid == 2:
            n = reader.read_list_header(expected_elem_type=_CT_I32, error_code=ec)
            if n != 2:
                raise ParquetFormatError(ParquetErrorCode.SCHEMA_MISMATCH)
            meta[fid] = [reader._read_zigzag(bits=32, error_code=ec) for _ in range(n)]
        elif fid == 3:
            n = reader.read_list_header(expected_elem_type=_CT_BINARY, error_code=ec)
            if n != 1:
                raise ParquetFormatError(ParquetErrorCode.SCHEMA_MISMATCH)
            meta[fid] = [reader._read_binary(max_len=128, error_code=ec) for _ in range(n)]
        else:
            meta[fid] = reader._read_primitive_or_none(ctype, error_code=ec)
    if set(meta.keys()) != _EXPECTED_COL_META_FIELDS:
        raise ParquetFormatError(ParquetErrorCode.SCHEMA_MISMATCH)
    return meta


def _parse_row_groups(reader: _StrictCompactReader) -> tuple[list[tuple[int, dict[int, Any]]], int, int]:
    ec = ParquetErrorCode.CORRUPT_FOOTER
    rg_count = reader.read_list_header(expected_elem_type=_CT_STRUCT, error_code=ec)
    if rg_count != 1:
        raise ParquetFormatError(ParquetErrorCode.LAYOUT_MISMATCH)
    rg_allowed = {1: _CT_LIST, 2: _CT_I64, 3: _CT_I64}
    rg: dict[int, Any] = {}
    prev = 0
    while (hdr := _next_field(reader, prev, allowed=rg_allowed, error_code=ec)) is not None:
        fid, ctype = hdr
        prev = fid
        if fid in rg:
            raise ParquetFormatError(ec)
        if fid == 1:
            cc_count = reader.read_list_header(expected_elem_type=_CT_STRUCT, error_code=ec)
            if cc_count != len(_COL_TYPES):
                raise ParquetFormatError(ParquetErrorCode.SCHEMA_MISMATCH)
            chunks: list[tuple[int, dict[int, Any]]] = []
            for _ in range(cc_count):
                cc_allowed = {2: _CT_I64, 3: _CT_STRUCT}
                cc: dict[int, Any] = {}
                cc_prev = 0
                while (cc_hdr := _next_field(reader, cc_prev, allowed=cc_allowed, error_code=ec)) is not None:
                    cfid, cctype = cc_hdr
                    cc_prev = cfid
                    if cfid in cc:
                        raise ParquetFormatError(ec)
                    if cfid == 3:
                        cc[cfid] = _parse_col_meta(reader)
                    else:
                        cc[cfid] = reader._read_primitive_or_none(cctype, error_code=ec)
                if set(cc.keys()) != _EXPECTED_COL_CHUNK_FIELDS:
                    raise ParquetFormatError(ParquetErrorCode.SCHEMA_MISMATCH)
                chunks.append((int(cc[2]), cc[3]))
            rg[fid] = chunks
        else:
            rg[fid] = reader._read_primitive_or_none(ctype, error_code=ec)
    if set(rg.keys()) != _EXPECTED_ROW_GROUP_FIELDS:
        raise ParquetFormatError(ParquetErrorCode.LAYOUT_MISMATCH)
    return rg[1], int(rg[2]), int(rg[3])


def _parse_kv_metadata(reader: _StrictCompactReader) -> dict[str, str]:
    ec = ParquetErrorCode.CORRUPT_FOOTER
    count = reader.read_list_header(expected_elem_type=_CT_STRUCT, error_code=ec)
    if count != len(ALLOWED_METADATA_KEYS):
        raise ParquetFormatError(ParquetErrorCode.METADATA_MISMATCH)
    out: dict[str, str] = {}
    prev_key = ""
    kv_allowed = {1: _CT_BINARY, 2: _CT_BINARY}
    for _ in range(count):
        item: dict[int, Any] = {}
        prev = 0
        while (hdr := _next_field(reader, prev, allowed=kv_allowed, error_code=ec)) is not None:
            fid, ctype = hdr
            prev = fid
            if fid in item:
                raise ParquetFormatError(ec)
            item[fid] = reader._read_primitive_or_none(ctype, error_code=ec)
        if set(item.keys()) != _EXPECTED_KV_FIELDS:
            raise ParquetFormatError(ParquetErrorCode.METADATA_MISMATCH)
        try:
            k = item[1].decode("ascii", errors="strict")
            v = item[2].decode("ascii", errors="strict")
        except UnicodeDecodeError:
            raise ParquetFormatError(ParquetErrorCode.METADATA_MISMATCH) from None
        if k in out or k not in ALLOWED_METADATA_KEYS or (prev_key and k <= prev_key):
            raise ParquetFormatError(ParquetErrorCode.METADATA_MISMATCH)
        prev_key = k
        try:
            out[k] = _validate_ascii_printable(v)
        except ParquetFormatError:
            raise ParquetFormatError(ParquetErrorCode.METADATA_MISMATCH) from None
    return out


def _parse_page_header(data: bytes, offset: int, limit: int) -> tuple[dict[int, Any], int]:
    ec = ParquetErrorCode.LAYOUT_MISMATCH
    reader = _StrictCompactReader(data, offset, limit)
    ph_allowed = {1: _CT_I32, 2: _CT_I32, 3: _CT_I32, 5: _CT_STRUCT}
    ph: dict[int, Any] = {}
    prev = 0
    while (hdr := _next_field(reader, prev, allowed=ph_allowed, error_code=ec)) is not None:
        fid, ctype = hdr
        prev = fid
        if fid in ph:
            raise ParquetFormatError(ec)
        if fid == 5:
            dph_allowed = {1: _CT_I32, 2: _CT_I32, 3: _CT_I32, 4: _CT_I32}
            dph: dict[int, Any] = {}
            dprev = 0
            while (dhdr := _next_field(reader, dprev, allowed=dph_allowed, error_code=ec)) is not None:
                dfid, dctype = dhdr
                dprev = dfid
                if dfid in dph:
                    raise ParquetFormatError(ec)
                dph[dfid] = reader._read_primitive_or_none(dctype, error_code=ec)
            if set(dph.keys()) != _EXPECTED_DATA_PAGE_HEADER_FIELDS:
                raise ParquetFormatError(ParquetErrorCode.SCHEMA_MISMATCH)
            ph[fid] = dph
        else:
            ph[fid] = reader._read_primitive_or_none(ctype, error_code=ec)
    if set(ph.keys()) != _EXPECTED_PAGE_HEADER_FIELDS:
        raise ParquetFormatError(ParquetErrorCode.LAYOUT_MISMATCH)
    return ph, reader.pos


def inspect_parquet_bytes(
    data: bytes,
    *,
    expected_metadata: Mapping[str, str] | None = None,
    forbidden_substrings: Sequence[bytes] = (),
    max_bytes: int = DEFAULT_MAX_PARQUET_BYTES,
) -> InspectedParquetArtifact:
    """Independently parse and fail-closed verify Apache Parquet v1 bytes."""
    if type(data) is not bytes:
        raise ParquetFormatError(ParquetErrorCode.INVALID_MAGIC)
    if type(max_bytes) is not int or max_bytes < 12:
        raise ParquetFormatError(ParquetErrorCode.TOO_LARGE)
    if len(data) > max_bytes:
        raise ParquetFormatError(ParquetErrorCode.TOO_LARGE)
    if len(data) < 12 or data[:4] != PARQUET_MAGIC or data[-4:] != PARQUET_MAGIC:
        raise ParquetFormatError(ParquetErrorCode.INVALID_MAGIC)

    footer_len = int(struct.unpack("<I", data[-8:-4])[0])
    footer_start = len(data) - 8 - footer_len
    if footer_len < 1 or footer_start < 4:
        raise ParquetFormatError(ParquetErrorCode.CORRUPT_FOOTER)

    reader = _StrictCompactReader(data, footer_start, len(data) - 8)
    fm_allowed = {1: _CT_I32, 2: _CT_LIST, 3: _CT_I64, 4: _CT_LIST, 5: _CT_LIST, 6: _CT_BINARY}
    fm: dict[int, Any] = {}
    prev = 0
    while (hdr := _next_field(reader, prev, allowed=fm_allowed, error_code=ParquetErrorCode.CORRUPT_FOOTER)) is not None:
        fid, ctype = hdr
        prev = fid
        if fid in fm:
            raise ParquetFormatError(ParquetErrorCode.CORRUPT_FOOTER)
        if fid == 2:
            _parse_schema_list(reader)
            fm[fid] = True
        elif fid == 4:
            fm[fid] = _parse_row_groups(reader)
        elif fid == 5:
            fm[fid] = _parse_kv_metadata(reader)
        else:
            fm[fid] = reader._read_primitive_or_none(ctype, error_code=ParquetErrorCode.CORRUPT_FOOTER)

    if reader.pos != len(data) - 8:
        raise ParquetFormatError(ParquetErrorCode.CORRUPT_FOOTER)
    if set(fm.keys()) != _EXPECTED_FILE_META_FIELDS:
        raise ParquetFormatError(ParquetErrorCode.CORRUPT_FOOTER)
    if fm[1] != 1:
        raise ParquetFormatError(ParquetErrorCode.SCHEMA_MISMATCH)

    num_rows = int(fm[3])
    if not (1 <= num_rows <= MAX_PARQUET_ROWS):
        raise ParquetFormatError(ParquetErrorCode.INVALID_VALUE)

    try:
        created_by = fm[6].decode("ascii", errors="strict")
    except UnicodeDecodeError:
        raise ParquetFormatError(ParquetErrorCode.METADATA_MISMATCH) from None
    if created_by != PARQUET_CREATED_BY:
        raise ParquetFormatError(ParquetErrorCode.METADATA_MISMATCH)

    metadata: dict[str, str] = fm[5]
    if expected_metadata is not None:
        if dict(expected_metadata) != metadata:
            raise ParquetFormatError(ParquetErrorCode.METADATA_MISMATCH)
    ws_str = metadata["munbon.window_start_utc"]
    we_str = metadata["munbon.window_end_utc"]
    if len(ws_str) != 10 or len(we_str) != 10:
        raise ParquetFormatError(ParquetErrorCode.METADATA_MISMATCH)
    try:
        meta_ws = date.fromisoformat(ws_str)
        meta_we = date.fromisoformat(we_str)
    except ValueError:
        raise ParquetFormatError(ParquetErrorCode.METADATA_MISMATCH) from None
    if meta_ws.isoformat() != ws_str or meta_we.isoformat() != we_str:
        raise ParquetFormatError(ParquetErrorCode.METADATA_MISMATCH)
    if not (1 <= (meta_we - meta_ws).days <= MAX_PARQUET_ROWS):
        raise ParquetFormatError(ParquetErrorCode.METADATA_MISMATCH)

    chunks, rg_total_bytes, rg_num_rows = fm[4]
    if rg_num_rows != num_rows:
        raise ParquetFormatError(ParquetErrorCode.LAYOUT_MISMATCH)

    cursor = 4
    sum_chunk_bytes = 0
    decoded_cols: list[list[Any]] = []
    for (col_name, pq_type), (file_offset, meta) in zip(_COL_TYPES, chunks, strict=True):
        if meta[1] != pq_type:
            raise ParquetFormatError(ParquetErrorCode.SCHEMA_MISMATCH)
        if meta[2] != [_PQ_ENC_PLAIN, _PQ_ENC_RLE]:
            raise ParquetFormatError(ParquetErrorCode.SCHEMA_MISMATCH)
        if meta[3] != [col_name.encode("ascii")]:
            raise ParquetFormatError(ParquetErrorCode.SCHEMA_MISMATCH)
        if meta[4] != _PQ_CODEC_UNCOMPRESSED:
            raise ParquetFormatError(ParquetErrorCode.SCHEMA_MISMATCH)
        if int(meta[5]) != num_rows:
            raise ParquetFormatError(ParquetErrorCode.LAYOUT_MISMATCH)
        total_uncomp = int(meta[6])
        total_comp = int(meta[7])
        data_page_offset = int(meta[9])
        if total_uncomp != total_comp or total_uncomp < 1:
            raise ParquetFormatError(ParquetErrorCode.LAYOUT_MISMATCH)
        if file_offset != cursor or data_page_offset != cursor:
            raise ParquetFormatError(ParquetErrorCode.LAYOUT_MISMATCH)
        if cursor + total_uncomp > footer_start:
            raise ParquetFormatError(ParquetErrorCode.LAYOUT_MISMATCH)

        ph, payload_start = _parse_page_header(data, cursor, cursor + total_uncomp)
        if ph[1] != _PQ_PAGE_DATA:
            raise ParquetFormatError(ParquetErrorCode.LAYOUT_MISMATCH)
        dph = ph[5]
        if (
            dph[1] != num_rows
            or dph[2] != _PQ_ENC_PLAIN
            or dph[3] != _PQ_ENC_RLE
            or dph[4] != _PQ_ENC_RLE
        ):
            raise ParquetFormatError(ParquetErrorCode.SCHEMA_MISMATCH)

        elem_width = 4 if pq_type == _PQ_TYPE_INT32 else 8
        expected_payload_len = elem_width * num_rows
        if ph[2] != expected_payload_len or ph[3] != expected_payload_len:
            raise ParquetFormatError(ParquetErrorCode.LAYOUT_MISMATCH)
        if payload_start + expected_payload_len != cursor + total_uncomp:
            raise ParquetFormatError(ParquetErrorCode.LAYOUT_MISMATCH)

        payload = data[payload_start : payload_start + expected_payload_len]
        if pq_type == _PQ_TYPE_INT32:
            days_list: list[date] = []
            for idx in range(num_rows):
                delta_days = int(struct.unpack("<i", payload[idx * 4 : (idx + 1) * 4])[0])
                try:
                    days_list.append(date.fromordinal(_EPOCH_DATE.toordinal() + delta_days))
                except ValueError:
                    raise ParquetFormatError(ParquetErrorCode.INVALID_VALUE) from None
            decoded_cols.append(days_list)
        elif pq_type == _PQ_TYPE_INT64:
            ints_list = [
                int(struct.unpack("<q", payload[idx * 8 : (idx + 1) * 8])[0]) for idx in range(num_rows)
            ]
            decoded_cols.append(ints_list)
        else:
            floats_list: list[float] = []
            for idx in range(num_rows):
                raw_d = payload[idx * 8 : (idx + 1) * 8]
                if raw_d == _NEG_ZERO_DOUBLE_BYTES:
                    raise ParquetFormatError(ParquetErrorCode.INVALID_VALUE)
                fval = float(struct.unpack("<d", raw_d)[0])
                if not math.isfinite(fval):
                    raise ParquetFormatError(ParquetErrorCode.INVALID_VALUE)
                floats_list.append(fval)
            decoded_cols.append(floats_list)

        cursor += total_uncomp
        sum_chunk_bytes += total_uncomp

    if cursor != footer_start or rg_total_bytes != sum_chunk_bytes:
        raise ParquetFormatError(ParquetErrorCode.LAYOUT_MISMATCH)

    rows_out: list[DailyWaterLevelRow] = []
    prev_day: date | None = None
    for idx in range(num_rows):
        day_val: date = decoded_cols[0][idx]
        rc_val: int = decoded_cols[1][idx]
        sc_val: int = decoded_cols[2][idx]
        if prev_day is not None and day_val <= prev_day:
            raise ParquetFormatError(ParquetErrorCode.INVALID_VALUE)
        if day_val < meta_ws or day_val >= meta_we:
            raise ParquetFormatError(ParquetErrorCode.INVALID_VALUE)
        prev_day = day_val
        if sc_val < 1 or rc_val < sc_val:
            raise ParquetFormatError(ParquetErrorCode.INVALID_VALUE)
        stddev_val = float(decoded_cols[4][idx])
        if stddev_val < 0.0:
            raise ParquetFormatError(ParquetErrorCode.INVALID_VALUE)
        rows_out.append(
            DailyWaterLevelRow(
                utc_day=day_val,
                reading_count=rc_val,
                distinct_sensor_count=sc_val,
                level_cm_mean=float(decoded_cols[3][idx]),
                level_cm_stddev=stddev_val,
                level_cm_p50=float(decoded_cols[5][idx]),
            )
        )

    canonical_bytes = write_daily_water_level_parquet(rows_out, metadata=metadata)
    if canonical_bytes != data:
        raise ParquetFormatError(ParquetErrorCode.LAYOUT_MISMATCH)

    for forbidden in forbidden_substrings:
        if forbidden and forbidden in data:
            raise ParquetFormatError(ParquetErrorCode.FORBIDDEN_CONTENT)

    return InspectedParquetArtifact(
        rows=tuple(rows_out),
        metadata=metadata,
        created_by=created_by,
        byte_length=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )
