"""Sanitized daily water-level Parquet export, publication, and consumer verification (W1-S4d)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation, localcontext
from enum import Enum
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import selectors
import stat
import struct
import subprocess
import sys
import time
from typing import Any, Final, Literal, Protocol, runtime_checkable

from .backup_set import (
    MAX_RECEIPT_BYTES,
    AmbiguousWriteError,
    BackupProtocolError,
    CaptureError,
    ErrorCode,
    ObjectAlreadyExistsError,
    ObjectNotFoundError,
    ObjectStore,
    ReceiptSigner,
    ReceiptVerifier,
    StoreError,
    decode_canonical_json,
    encode_canonical_json,
    validate_run_id,
)
from .crypto import (
    ED25519_SIGNING_ALGORITHM,
    CryptoError,
    OpenSSLEd25519Signer,
    OpenSSLEd25519Verifier,
)
from .gcp_auth import (
    DEFAULT_IMPERSONATION_LIFETIME_SECONDS,
    DEFAULT_METADATA_BASE_URL,
    GceMetadataTokenProvider,
    GcloudImpersonatedTokenProvider,
)
from .gcs_store import GcsObjectStore, GcsStoreConfig, StaticTokenProvider, TokenProvider
from .parquet_io import (
    ALLOWED_METADATA_KEYS,
    DAILY_WATER_LEVEL_COLUMNS,
    DEFAULT_MAX_PARQUET_BYTES,
    PARQUET_CREATED_BY,
    PARQUET_SCHEMA_NAME,
    DailyWaterLevelRow,
    InspectedParquetArtifact,
    ParquetFormatError,
    inspect_parquet_bytes,
    write_daily_water_level_parquet,
)
from .pg_capture import (
    PgConnParams,
    build_pg_env,
    build_pg_tool_argv,
    terminate_and_reap,
)

EXPORT_SCHEMA: Final[str] = "munbon.w1_s4.water_level_daily/v1"
EXPORT_DATASET: Final[str] = "water_level_daily"
EXPORT_RECEIPT_SCHEMA: Final[str] = "munbon.w1_s4.export_receipt/v1"
EXPORT_ENVELOPE_SCHEMA: Final[str] = "munbon.w1_s4.authenticated_export_receipt/v1"
EXPORT_DAY_CLAIM_SCHEMA: Final[str] = "munbon.w1_s4.export_day_claim/v1"
EXPORT_SIGNING_DOMAIN: Final[bytes] = b"munbon.w1_s4.export_receipt/v1\x00"
DEFAULT_FORBIDDEN_STORE_TOKENS: Final[tuple[str, ...]] = (
    "backup",
    "backups",
    "c1-archive",
    "c1_archive",
    "archive-hold",
    "runs",
)

_MAX_CONFIG_BYTES: Final[int] = 262_144
_MAX_FIXTURE_BYTES: Final[int] = 32 * 1024 * 1024
_MAX_WINDOW_DAYS: Final[int] = 366
_MAX_SENSOR_ID_CHARS: Final[int] = 255
_MIN_CANARY_BYTES: Final[int] = 8
_POLICY_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_ISO_DATE_RE: Final[re.Pattern[str]] = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_UTC_TS_RE: Final[re.Pattern[str]] = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$"
)
_DECIMAL_2DP_RE: Final[re.Pattern[str]] = re.compile(r"^-?(?:0|[1-9][0-9]*)\.[0-9]{2}$")
_STORE_ID_RE: Final[re.Pattern[str]] = re.compile(
    r"^[a-z][a-z0-9+.-]{1,15}://[A-Za-z0-9][A-Za-z0-9._/-]{0,110}$"
)
_ENV_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ALLOWED_ROW_KEYS: Final[frozenset[str]] = frozenset({"time", "sensor_id", "level_cm"})
_REQUIRED_TLS_SSLMODES: Final[frozenset[str]] = frozenset({"require", "verify-ca", "verify-full"})
_LOOPBACK_HOSTS: Final[frozenset[str]] = frozenset({"127.0.0.1", "::1"})
_QUANT_2DP: Final[Decimal] = Decimal("0.01")
_ZERO_2DP: Final[Decimal] = Decimal("0.00")
_SHA256_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_GENERATION_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_DBNAME_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,62}$")
_SIGNER_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[\x21-\x7e]{1,128}$")
_MAX_LEVEL_ABS: Final[Decimal] = Decimal("1000000.00")
_ENVELOPE_KEYS: Final[frozenset[str]] = frozenset({"schema", "payload", "auth"})
_AUTH_KEYS: Final[frozenset[str]] = frozenset({"signature"})
_PAYLOAD_KEYS: Final[frozenset[str]] = frozenset(
    {
        "schema",
        "dataset",
        "release_id",
        "store_id",
        "policy_id",
        "window_start_utc",
        "window_end_utc",
        "data_key",
        "data_generation",
        "data_bytes",
        "data_sha256",
        "signing_algorithm",
        "signing_key_id",
        "day_summaries",
    }
)
_DAY_SUMMARY_KEYS: Final[frozenset[str]] = frozenset(
    {
        "utc_day",
        "reading_count",
        "distinct_sensor_count",
        "level_cm_mean",
        "level_cm_stddev",
        "level_cm_p50",
    }
)
_SECRET_KEY_MARKERS: Final[tuple[str, ...]] = (
    "pass" + "word",
    "pass" + "wd",
    "pass" + "phrase",
    "tok" + "en",
    "sec" + "ret",
    "api_key",
    "api-key",
    "apikey",
    "access_key",
    "access-key",
    "private_key",
    "private-key",
)
_ALLOWED_INDIRECTION_KEYS: Final[frozenset[str]] = frozenset(
    {
        "pass" + "word_env",
        "tok" + "en_env",
        "private_key_path",
        "public_key_path",
    }
)
_EXPORT_ROOT_KEYS: Final[frozenset[str]] = frozenset({"source", "policy", "gcs", "signer"})
_VERIFY_ROOT_KEYS: Final[frozenset[str]] = frozenset({"gcs", "verifier"})
_FIXTURE_SOURCE_KEYS: Final[frozenset[str]] = frozenset({"mode", "path"})
_PG_SOURCE_KEYS: Final[frozenset[str]] = frozenset(
    {
        "mode",
        "contract_id",
        "host",
        "port",
        "dbname",
        "user",
        "pass" + "word_env",
        "sslmode",
        "tool_prefix",
        "statement_timeout_ms",
        "process_timeout_seconds",
    }
)
_POLICY_KEYS: Final[frozenset[str]] = frozenset(
    {
        "policy_id",
        "min_distinct_sensors",
        "min_readings",
        "max_single_sensor_share_bps",
        "min_level_cm",
        "max_level_cm",
    }
)
_GCS_ALLOWED_KEYS: Final[frozenset[str]] = frozenset(
    {
        "bucket",
        "prefix",
        "api_base_url",
        "allow_insecure_loopback_http",
        "upload_chunk_bytes",
        "timeout_seconds",
        "expected_store_id",
        "expected_kms_key_prefix",
        "require_object_retention",
        "min_retention_seconds",
        "tok" + "en_env",
        "auth",
    }
)
_AUTH_ENV_KEYS: Final[frozenset[str]] = frozenset({"mode", "tok" + "en_env"})
_AUTH_GCE_KEYS: Final[frozenset[str]] = frozenset(
    {
        "mode",
        "service_account",
        "metadata_base_url",
        "allow_loopback_http",
        "timeout_seconds",
        "refresh_skew_seconds",
    }
)
_AUTH_IMPERSONATION_KEYS: Final[frozenset[str]] = frozenset(
    {
        "mode",
        "service_account_email",
        "lifetime_seconds",
        "timeout_seconds",
        "refresh_skew_seconds",
    }
)
_SIGNER_KEYS: Final[frozenset[str]] = frozenset({"key_id", "private_key_path"})
_VERIFIER_KEYS: Final[frozenset[str]] = frozenset({"allowed_keys"})
_ALLOWED_KEY_ENTRY_KEYS: Final[frozenset[str]] = frozenset({"key_id", "public_key_path"})

_FIXED_SAFE_LITERALS: Final[tuple[str, ...]] = (
    PARQUET_CREATED_BY,
    PARQUET_SCHEMA_NAME,
    EXPORT_SCHEMA,
    "cm",
    *DAILY_WATER_LEVEL_COLUMNS,
    *ALLOWED_METADATA_KEYS,
)

SourceContractId = Literal["lab_timestamptz_float8_v1", "sensor_service_naive_utc_numeric52_v1"]


class ExportErrorCode(str, Enum):
    USAGE = "USAGE"
    INVALID_CONFIG = "INVALID_CONFIG"
    INVALID_RELEASE_ID = "INVALID_RELEASE_ID"
    INVALID_WINDOW = "INVALID_WINDOW"
    INVALID_POLICY = "INVALID_POLICY"
    INVALID_READING = "INVALID_READING"
    FORBIDDEN_COLUMN = "FORBIDDEN_COLUMN"
    DUPLICATE_READING = "DUPLICATE_READING"
    SCHEMA_DRIFT = "SCHEMA_DRIFT"
    DB_QUERY_FAILED = "DB_QUERY_FAILED"
    LIMIT_EXCEEDED = "LIMIT_EXCEEDED"
    EMPTY_EXPORT = "EMPTY_EXPORT"
    SMALL_POPULATION = "SMALL_POPULATION"
    DOMINANCE_RISK = "DOMINANCE_RISK"
    DIFFERENCING_RISK = "DIFFERENCING_RISK"
    PARQUET_INVALID = "PARQUET_INVALID"
    STORE_ISOLATION_VIOLATION = "STORE_ISOLATION_VIOLATION"
    RUN_CONFLICT = "RUN_CONFLICT"
    OBJECT_MISSING = "OBJECT_MISSING"
    RECEIPT_TOO_LARGE = "RECEIPT_TOO_LARGE"
    RECEIPT_INVALID = "RECEIPT_INVALID"
    RECEIPT_AUTH_FAILED = "RECEIPT_AUTH_FAILED"
    RECEIPT_SIGN_FAILED = "RECEIPT_SIGN_FAILED"
    RECEIPT_AMBIGUOUS_UNCONFIRMED = "RECEIPT_AMBIGUOUS_UNCONFIRMED"
    GENERATION_MISMATCH = "GENERATION_MISMATCH"
    INTEGRITY_MISMATCH = "INTEGRITY_MISMATCH"
    STORE_WRITE_FAILED = "STORE_WRITE_FAILED"
    STORE_READ_FAILED = "STORE_READ_FAILED"
    UNSAFE_PATH = "UNSAFE_PATH"
    EXISTS = "EXISTS"
    IO_FAILED = "IO_FAILED"


class ExportError(Exception):
    """Closed, redacted export error carrying only an ExportErrorCode."""

    def __init__(self, code: ExportErrorCode) -> None:
        self.code = code
        super().__init__(code.value)


@dataclass(frozen=True)
class SourceSchemaContract:
    """Approved catalog profile for public.water_level_readings."""

    contract_id: SourceContractId
    columns: tuple[tuple[str, str], ...]
    naive_time_assumed_utc: bool


APPROVED_SOURCE_CONTRACTS: Final[dict[SourceContractId, SourceSchemaContract]] = {
    "lab_timestamptz_float8_v1": SourceSchemaContract(
        contract_id="lab_timestamptz_float8_v1",
        columns=(
            ("time", "timestamp with time zone"),
            ("sensor_id", "text"),
            ("level_cm", "double precision"),
            ("location_lat", "double precision"),
            ("location_lng", "double precision"),
        ),
        naive_time_assumed_utc=False,
    ),
    "sensor_service_naive_utc_numeric52_v1": SourceSchemaContract(
        contract_id="sensor_service_naive_utc_numeric52_v1",
        columns=(
            ("time", "timestamp without time zone"),
            ("sensor_id", "character varying(255)"),
            ("location_lat", "double precision"),
            ("location_lng", "double precision"),
            ("level_cm", "numeric(5,2)"),
            ("voltage", "numeric(4,2)"),
            ("rssi", "integer"),
            ("temperature", "numeric(4,2)"),
            ("quality_score", "numeric(3,2)"),
        ),
        naive_time_assumed_utc=True,
    ),
}


@dataclass(frozen=True)
class ExportPolicy:
    """Strict sanitization and suppression policy for daily water-level exports."""

    policy_id: str = "munbon-wl-daily-v1"
    min_distinct_sensors: int = 5
    min_readings: int = 10
    max_single_sensor_share_bps: int = 3500
    min_level_cm: Decimal = Decimal("-500.00")
    max_level_cm: Decimal = Decimal("5000.00")


@runtime_checkable
class ExportRowSource(Protocol):
    def fetch_rows(
        self, window_start_utc: date, window_end_utc: date
    ) -> Sequence[Mapping[str, Any]]: ...


@dataclass(frozen=True)
class InMemoryRowSource:
    """Synthetic row source for offline tests."""

    rows: tuple[Mapping[str, Any], ...]

    def fetch_rows(
        self, window_start_utc: date, window_end_utc: date
    ) -> tuple[Mapping[str, Any], ...]:
        return self.rows


@dataclass(frozen=True)
class DaySummary:
    """Float-free canonical daily summary embedded inside export receipts."""

    utc_day: str
    reading_count: int
    distinct_sensor_count: int
    level_cm_mean: str
    level_cm_stddev: str
    level_cm_p50: str


@dataclass(frozen=True)
class SanitizedExportArtifact:
    """Immutable verified sanitized export ready for publication."""

    window_start_utc: date
    window_end_utc: date
    policy_id: str
    day_summaries: tuple[DaySummary, ...]
    parquet_bytes: bytes
    parquet_sha256: str


@dataclass(frozen=True)
class PublishedExport:
    """Receipt and pinned object metadata returned by publish_export."""

    release_id: str
    store_id: str
    data_key: str
    data_generation: str
    data_bytes: int
    data_sha256: str
    receipt_key: str
    receipt_generation: str
    receipt_bytes: int
    receipt_sha256: str
    day_claim_generations: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class VerifiedExport:
    """Authenticated read-only export returned by read_and_verify_export or verify_offline_parquet_file."""

    release_id: str
    store_id: str
    policy_id: str
    window_start_utc: date
    window_end_utc: date
    day_summaries: tuple[DaySummary, ...]
    data_generation: str
    data_sha256: str
    receipt_generation: str | None
    receipt_sha256: str
    rows: tuple[DailyWaterLevelRow, ...]


@dataclass(frozen=True)
class OfflineExportFiles:
    """Local paths created atomically by publish_offline_export_dir."""

    parquet_path: Path
    receipt_path: Path | None
    parquet_bytes: int
    parquet_sha256: str


# ---------------------------------------------------------------------------
# Key, store & policy helpers
# ---------------------------------------------------------------------------


def _validate_release_id(release_id: str) -> str:
    try:
        return validate_run_id(release_id)
    except BackupProtocolError:
        raise ExportError(ExportErrorCode.INVALID_RELEASE_ID) from None


def export_data_object_key(release_id: str) -> str:
    return f"exports/{EXPORT_DATASET}/{_validate_release_id(release_id)}/data.parquet"


def export_receipt_object_key(release_id: str) -> str:
    return f"exports/{EXPORT_DATASET}/{_validate_release_id(release_id)}/receipt.json"


def export_day_claim_object_key(utc_day: date | str) -> str:
    if type(utc_day) is date:
        day_str = utc_day.isoformat()
    elif type(utc_day) is str and _ISO_DATE_RE.fullmatch(utc_day):
        try:
            day_str = date.fromisoformat(utc_day).isoformat()
        except ValueError:
            raise ExportError(ExportErrorCode.INVALID_WINDOW) from None
    else:
        raise ExportError(ExportErrorCode.INVALID_WINDOW)
    return f"exports/{EXPORT_DATASET}/day_claims/{day_str}.json"


def validate_export_store_id(
    store_id: str,
    *,
    expected_store_id: str | None = None,
    forbidden_tokens: Sequence[str] = DEFAULT_FORBIDDEN_STORE_TOKENS,
) -> str:
    if type(store_id) is not str or not _STORE_ID_RE.fullmatch(store_id):
        raise ExportError(ExportErrorCode.STORE_ISOLATION_VIOLATION)
    scheme, remainder = store_id.split("://", 1)
    if (
        "@" in remainder
        or "?" in remainder
        or "#" in remainder
        or ".." in remainder
        or remainder.endswith("/")
        or "//" in remainder
    ):
        raise ExportError(ExportErrorCode.STORE_ISOLATION_VIOLATION)
    parts = remainder.split("/")
    bucket_lower = parts[0].lower()
    effective_tokens = (*DEFAULT_FORBIDDEN_STORE_TOKENS, *forbidden_tokens)
    lower_tokens = tuple(tok.lower() for tok in effective_tokens if type(tok) is str and tok)
    for part in parts:
        if part == ".":
            raise ExportError(ExportErrorCode.STORE_ISOLATION_VIOLATION)
        pl = part.lower()
        if any(tok in pl for tok in lower_tokens):
            raise ExportError(ExportErrorCode.STORE_ISOLATION_VIOLATION)
    if scheme == "gs" and "export" not in bucket_lower:
        raise ExportError(ExportErrorCode.STORE_ISOLATION_VIOLATION)
    if expected_store_id is not None and store_id != expected_store_id:
        raise ExportError(ExportErrorCode.STORE_ISOLATION_VIOLATION)
    return store_id


def _validate_policy(policy: ExportPolicy) -> ExportPolicy:
    if type(policy) is not ExportPolicy:
        raise ExportError(ExportErrorCode.INVALID_POLICY)
    if type(policy.policy_id) is not str or not _POLICY_ID_RE.fullmatch(policy.policy_id):
        raise ExportError(ExportErrorCode.INVALID_POLICY)
    if type(policy.min_distinct_sensors) is not int or policy.min_distinct_sensors < 3:
        raise ExportError(ExportErrorCode.INVALID_POLICY)
    if type(policy.min_readings) is not int or policy.min_readings < policy.min_distinct_sensors:
        raise ExportError(ExportErrorCode.INVALID_POLICY)
    if (
        type(policy.max_single_sensor_share_bps) is not int
        or not (100 <= policy.max_single_sensor_share_bps <= 4000)
    ):
        raise ExportError(ExportErrorCode.INVALID_POLICY)
    if policy.min_distinct_sensors * policy.max_single_sensor_share_bps < 10_000:
        raise ExportError(ExportErrorCode.INVALID_POLICY)
    if type(policy.min_level_cm) is not Decimal or type(policy.max_level_cm) is not Decimal:
        raise ExportError(ExportErrorCode.INVALID_POLICY)
    if not policy.min_level_cm.is_finite() or not policy.max_level_cm.is_finite():
        raise ExportError(ExportErrorCode.INVALID_POLICY)
    if abs(policy.min_level_cm) > _MAX_LEVEL_ABS or abs(policy.max_level_cm) > _MAX_LEVEL_ABS:
        raise ExportError(ExportErrorCode.INVALID_POLICY)
    if policy.min_level_cm >= policy.max_level_cm:
        raise ExportError(ExportErrorCode.INVALID_POLICY)
    return policy


def _validate_window(
    window_start_utc: date,
    window_end_utc: date,
    *,
    reference_now_utc: datetime | None,
) -> tuple[date, date]:
    if type(window_start_utc) is not date or type(window_end_utc) is not date:
        raise ExportError(ExportErrorCode.INVALID_WINDOW)
    delta_days = (window_end_utc - window_start_utc).days
    if not (1 <= delta_days <= _MAX_WINDOW_DAYS):
        raise ExportError(ExportErrorCode.INVALID_WINDOW)
    ref = datetime.now(timezone.utc) if reference_now_utc is None else reference_now_utc
    if type(ref) is not datetime or ref.tzinfo is None or ref.utcoffset() != timezone.utc.utcoffset(ref):
        raise ExportError(ExportErrorCode.INVALID_WINDOW)
    if window_end_utc > ref.astimezone(timezone.utc).date():
        raise ExportError(ExportErrorCode.INVALID_WINDOW)
    return window_start_utc, window_end_utc


def _quantize_2dp(value: Decimal) -> Decimal:
    try:
        q = value.quantize(_QUANT_2DP, rounding=ROUND_HALF_EVEN)
    except InvalidOperation:
        raise ExportError(ExportErrorCode.INVALID_READING) from None
    if q == 0:
        return _ZERO_2DP
    return q


def _decimal_to_canon_str(value: Decimal) -> str:
    q = _quantize_2dp(value)
    text = f"{q:.2f}"
    if text == "-0.00" or not _DECIMAL_2DP_RE.fullmatch(text):
        raise ExportError(ExportErrorCode.INVALID_READING)
    return text


def _canon_str_to_float(text: str) -> float:
    dec = Decimal(text)
    fval = float(dec)
    if not math.isfinite(fval):
        raise ExportError(ExportErrorCode.INVALID_READING)
    return 0.0 if fval == 0.0 else fval


def _parse_level_decimal(raw: Any, policy: ExportPolicy) -> Decimal | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ExportError(ExportErrorCode.INVALID_READING)
    if type(raw) is Decimal:
        val = raw
    elif type(raw) is int:
        val = Decimal(raw)
    elif type(raw) is str:
        stripped = raw.strip()
        if not stripped or stripped != raw:
            raise ExportError(ExportErrorCode.INVALID_READING)
        try:
            val = Decimal(stripped)
        except InvalidOperation:
            raise ExportError(ExportErrorCode.INVALID_READING) from None
    else:
        raise ExportError(ExportErrorCode.INVALID_READING)
    if not val.is_finite():
        raise ExportError(ExportErrorCode.INVALID_READING)
    if val < policy.min_level_cm or val > policy.max_level_cm:
        raise ExportError(ExportErrorCode.INVALID_READING)
    return val


def _parse_utc_timestamp(raw: Any) -> datetime:
    if type(raw) is not str or not _UTC_TS_RE.fullmatch(raw):
        raise ExportError(ExportErrorCode.INVALID_READING)
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        raise ExportError(ExportErrorCode.INVALID_READING) from None
    if parsed.tzinfo != timezone.utc:
        raise ExportError(ExportErrorCode.INVALID_READING)
    return parsed


def _validate_sensor_id(raw: Any) -> str:
    if type(raw) is not str or not (1 <= len(raw) <= _MAX_SENSOR_ID_CHARS):
        raise ExportError(ExportErrorCode.INVALID_READING)
    if raw != raw.strip() or raw == "":
        raise ExportError(ExportErrorCode.INVALID_READING)
    for ch in raw:
        code = ord(ch)
        if code < 0x20 or (0x7F <= code <= 0x9F):
            raise ExportError(ExportErrorCode.INVALID_READING)
    return raw


def _metadata_for_export(window_start_utc: date, window_end_utc: date, policy_id: str) -> dict[str, str]:
    return {
        "munbon.policy_id": policy_id,
        "munbon.schema": EXPORT_SCHEMA,
        "munbon.unit.level": "cm",
        "munbon.window_end_utc": window_end_utc.isoformat(),
        "munbon.window_start_utc": window_start_utc.isoformat(),
    }


def _day_summary_to_dict(s: DaySummary) -> dict[str, Any]:
    return {
        "distinct_sensor_count": s.distinct_sensor_count,
        "level_cm_mean": s.level_cm_mean,
        "level_cm_p50": s.level_cm_p50,
        "level_cm_stddev": s.level_cm_stddev,
        "reading_count": s.reading_count,
        "utc_day": s.utc_day,
    }


def _day_summary_to_row(s: DaySummary) -> DailyWaterLevelRow:
    return DailyWaterLevelRow(
        utc_day=date.fromisoformat(s.utc_day),
        reading_count=s.reading_count,
        distinct_sensor_count=s.distinct_sensor_count,
        level_cm_mean=_canon_str_to_float(s.level_cm_mean),
        level_cm_stddev=_canon_str_to_float(s.level_cm_stddev),
        level_cm_p50=_canon_str_to_float(s.level_cm_p50),
    )


def _assert_rows_match_summaries(
    rows: Sequence[DailyWaterLevelRow],
    summaries: Sequence[DaySummary],
) -> None:
    if len(rows) != len(summaries):
        raise ExportError(ExportErrorCode.INTEGRITY_MISMATCH)
    for row, summary in zip(rows, summaries, strict=True):
        expected = _day_summary_to_row(summary)
        if (
            row.utc_day != expected.utc_day
            or row.reading_count != expected.reading_count
            or row.distinct_sensor_count != expected.distinct_sensor_count
        ):
            raise ExportError(ExportErrorCode.INTEGRITY_MISMATCH)
        for attr in ("level_cm_mean", "level_cm_stddev", "level_cm_p50"):
            if struct.pack("<d", getattr(row, attr)) != struct.pack("<d", getattr(expected, attr)):
                raise ExportError(ExportErrorCode.INTEGRITY_MISMATCH)


# ---------------------------------------------------------------------------
# PostgreSQL read-only source (FN4)
# ---------------------------------------------------------------------------


def _no_dup_json_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError("duplicate key")
        out[k] = v
    return out


def _reject_json_constant(_val: str) -> Any:
    raise ValueError("invalid json constant")


class PgExportSource:
    """Read-only PostgreSQL projection source using pg_catalog verification."""

    def __init__(
        self,
        conn: PgConnParams,
        contract_id: SourceContractId,
        *,
        statement_timeout_ms: int = 15_000,
        process_timeout_seconds: float = 30.0,
        max_stdout_bytes: int = 32 * 1024 * 1024,
        max_raw_rows: int = 250_000,
    ) -> None:
        if type(conn) is not PgConnParams:
            raise ExportError(ExportErrorCode.INVALID_CONFIG)
        if contract_id not in APPROVED_SOURCE_CONTRACTS:
            raise ExportError(ExportErrorCode.INVALID_CONFIG)
        if conn.host not in _LOOPBACK_HOSTS and conn.sslmode not in _REQUIRED_TLS_SSLMODES:
            raise ExportError(ExportErrorCode.INVALID_CONFIG)
        if not _DBNAME_RE.fullmatch(conn.dbname):
            raise ExportError(ExportErrorCode.INVALID_CONFIG)
        if conn.host.startswith("-") or "," in conn.host or any(ord(c) < 0x20 or ord(c) == 0x7F for c in conn.host):
            raise ExportError(ExportErrorCode.INVALID_CONFIG)
        if conn.user.startswith("-") or "," in conn.user or any(ord(c) < 0x20 or ord(c) == 0x7F for c in conn.user):
            raise ExportError(ExportErrorCode.INVALID_CONFIG)
        if type(statement_timeout_ms) is not int or not (100 <= statement_timeout_ms <= 300_000):
            raise ExportError(ExportErrorCode.INVALID_CONFIG)
        if not isinstance(process_timeout_seconds, (int, float)) or isinstance(process_timeout_seconds, bool):
            raise ExportError(ExportErrorCode.INVALID_CONFIG)
        if not math.isfinite(float(process_timeout_seconds)) or float(process_timeout_seconds) <= 0.0:
            raise ExportError(ExportErrorCode.INVALID_CONFIG)
        if type(max_stdout_bytes) is not int or max_stdout_bytes < 1024:
            raise ExportError(ExportErrorCode.INVALID_CONFIG)
        if type(max_raw_rows) is not int or max_raw_rows < 1:
            raise ExportError(ExportErrorCode.INVALID_CONFIG)
        self._conn = conn
        self._contract = APPROVED_SOURCE_CONTRACTS[contract_id]
        self._statement_timeout_ms = statement_timeout_ms
        self._process_timeout_seconds = float(process_timeout_seconds)
        self._max_stdout_bytes = max_stdout_bytes
        self._max_raw_rows = max_raw_rows

    def _build_schema_sql(self) -> bytes:
        sql = (
            "BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;\n"
            "SET LOCAL search_path = pg_catalog;\n"
            "SET LOCAL TIME ZONE 'UTC';\n"
            f"SET LOCAL statement_timeout = '{self._statement_timeout_ms}ms';\n"
            "SET LOCAL lock_timeout = '5000ms';\n"
            "SELECT pg_catalog.json_build_object("
            "'k','c','n',a.attname,'t',pg_catalog.format_type(a.atttypid,a.atttypmod)) "
            "FROM pg_catalog.pg_attribute a "
            "JOIN pg_catalog.pg_class c ON c.oid = a.attrelid "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relname = 'water_level_readings' "
            "AND c.relkind IN ('r','p') "
            "AND a.attnum > 0 AND NOT a.attisdropped "
            "ORDER BY a.attnum;\n"
            "COMMIT;\n"
        )
        return sql.encode("utf-8")

    def _build_data_sql(self, ws: date, we: date) -> bytes:
        ws_s = ws.isoformat()
        we_s = we.isoformat()
        if self._contract.naive_time_assumed_utc:
            time_expr = "to_char(time, 'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"')"
            where_expr = f"time >= '{ws_s} 00:00:00'::timestamp AND time < '{we_s} 00:00:00'::timestamp"
        else:
            time_expr = "to_char(time AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"')"
            where_expr = (
                f"time >= '{ws_s}T00:00:00Z'::timestamptz AND time < '{we_s}T00:00:00Z'::timestamptz"
            )
        sql = (
            "BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;\n"
            "SET LOCAL search_path = pg_catalog;\n"
            "SET LOCAL TIME ZONE 'UTC';\n"
            f"SET LOCAL statement_timeout = '{self._statement_timeout_ms}ms';\n"
            "SET LOCAL lock_timeout = '5000ms';\n"
            "SELECT pg_catalog.json_build_object("
            "'k','c','n',a.attname,'t',pg_catalog.format_type(a.atttypid,a.atttypmod)) "
            "FROM pg_catalog.pg_attribute a "
            "JOIN pg_catalog.pg_class c ON c.oid = a.attrelid "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relname = 'water_level_readings' "
            "AND c.relkind IN ('r','p') "
            "AND a.attnum > 0 AND NOT a.attisdropped "
            "ORDER BY a.attnum;\n"
            "SELECT pg_catalog.json_build_object("
            f"'k','r','time',{time_expr},'sensor_id',sensor_id,"
            "'level_cm',CASE WHEN level_cm IS NULL THEN NULL ELSE level_cm::text END) "
            "FROM public.water_level_readings "
            f"WHERE {where_expr} "
            f"LIMIT {self._max_raw_rows + 1};\n"
            "COMMIT;\n"
        )
        return sql.encode("utf-8")

    def _run_psql_bounded(self, sql_bytes: bytes, *, argv: tuple[str, ...], env: dict[str, str]) -> str:
        proc: subprocess.Popen[bytes] | None = None
        sel = selectors.DefaultSelector()
        try:
            proc = subprocess.Popen(
                list(argv),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                start_new_session=True,
            )
            assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
            try:
                proc.stdin.write(sql_bytes)
                proc.stdin.close()
            except BrokenPipeError:
                pass
            out_fd = proc.stdout.fileno()
            err_fd = proc.stderr.fileno()
            os.set_blocking(out_fd, False)
            os.set_blocking(err_fd, False)
            sel.register(proc.stdout, selectors.EVENT_READ, "out")
            sel.register(proc.stderr, selectors.EVENT_READ, "err")

            buf = bytearray()
            deadline = time.monotonic() + self._process_timeout_seconds
            while sel.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    terminate_and_reap(proc)
                    raise ExportError(ExportErrorCode.DB_QUERY_FAILED)
                events = sel.select(timeout=min(remaining, 0.25))
                if not events and proc.poll() is not None:
                    break
                for key, _ in events:
                    try:
                        chunk = os.read(key.fileobj.fileno(), 65_536)  # type: ignore[union-attr]
                    except BlockingIOError:
                        continue
                    except OSError:
                        sel.unregister(key.fileobj)
                        continue
                    if not chunk:
                        sel.unregister(key.fileobj)
                        continue
                    if key.data == "out":
                        buf.extend(chunk)
                        if len(buf) > self._max_stdout_bytes:
                            terminate_and_reap(proc)
                            raise ExportError(ExportErrorCode.LIMIT_EXCEEDED)
            try:
                rc = proc.wait(timeout=max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                terminate_and_reap(proc)
                raise ExportError(ExportErrorCode.DB_QUERY_FAILED) from None
            if rc != 0:
                raise ExportError(ExportErrorCode.DB_QUERY_FAILED)
        except ExportError:
            raise
        except (OSError, subprocess.SubprocessError):
            terminate_and_reap(proc)
            raise ExportError(ExportErrorCode.DB_QUERY_FAILED) from None
        finally:
            sel.close()
            if proc is not None:
                if proc.stdin is not None and not proc.stdin.closed:
                    proc.stdin.close()
                if proc.stdout is not None:
                    proc.stdout.close()
                if proc.stderr is not None:
                    proc.stderr.close()
        try:
            return bytes(buf).decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            raise ExportError(ExportErrorCode.DB_QUERY_FAILED) from None

    def fetch_rows(
        self, window_start_utc: date, window_end_utc: date
    ) -> tuple[Mapping[str, Any], ...]:
        if type(window_start_utc) is not date or type(window_end_utc) is not date:
            raise ExportError(ExportErrorCode.INVALID_WINDOW)
        if not (1 <= (window_end_utc - window_start_utc).days <= _MAX_WINDOW_DAYS):
            raise ExportError(ExportErrorCode.INVALID_WINDOW)
        argv = build_pg_tool_argv(
            self._conn,
            "psql",
            (
                "-X",
                "-q",
                "-A",
                "-t",
                "-w",
                "-v",
                "ON_ERROR_STOP=1",
                "-h",
                self._conn.host,
                "-p",
                str(self._conn.port),
                "-U",
                self._conn.user,
                "-d",
                self._conn.dbname,
            ),
        )
        try:
            env = build_pg_env(self._conn)
        except CaptureError:
            raise ExportError(ExportErrorCode.INVALID_CONFIG) from None

        # Step 1: Verify pg_catalog schema BEFORE executing any table projection
        schema_text = self._run_psql_bounded(self._build_schema_sql(), argv=argv, env=env)
        schema_cols: list[tuple[str, str]] = []
        for raw_line in schema_text.split("\n"):
            if not raw_line:
                continue
            try:
                obj = json.loads(
                    raw_line,
                    object_pairs_hook=_no_dup_json_pairs,
                    parse_constant=_reject_json_constant,
                )
            except (TypeError, ValueError):
                raise ExportError(ExportErrorCode.DB_QUERY_FAILED) from None
            if (
                type(obj) is not dict
                or obj.get("k") != "c"
                or set(obj.keys()) != {"k", "n", "t"}
                or type(obj["n"]) is not str
                or type(obj["t"]) is not str
            ):
                raise ExportError(ExportErrorCode.SCHEMA_DRIFT)
            schema_cols.append((obj["n"], obj["t"]))
        if tuple(schema_cols) != self._contract.columns:
            raise ExportError(ExportErrorCode.SCHEMA_DRIFT)

        # Step 2: Re-verify schema + project allowed columns inside one REPEATABLE READ READ ONLY snapshot
        text = self._run_psql_bounded(
            self._build_data_sql(window_start_utc, window_end_utc), argv=argv, env=env
        )
        cols: list[tuple[str, str]] = []
        rows: list[dict[str, Any]] = []
        for raw_line in text.split("\n"):
            if not raw_line:
                continue
            try:
                obj = json.loads(
                    raw_line,
                    object_pairs_hook=_no_dup_json_pairs,
                    parse_constant=_reject_json_constant,
                )
            except (TypeError, ValueError):
                raise ExportError(ExportErrorCode.DB_QUERY_FAILED) from None
            if type(obj) is not dict:
                raise ExportError(ExportErrorCode.DB_QUERY_FAILED)
            kind = obj.get("k")
            if kind == "c":
                if set(obj.keys()) != {"k", "n", "t"} or type(obj["n"]) is not str or type(obj["t"]) is not str:
                    raise ExportError(ExportErrorCode.SCHEMA_DRIFT)
                cols.append((obj["n"], obj["t"]))
            elif kind == "r":
                if set(obj.keys()) != {"k", "time", "sensor_id", "level_cm"}:
                    raise ExportError(ExportErrorCode.FORBIDDEN_COLUMN)
                if len(rows) >= self._max_raw_rows:
                    raise ExportError(ExportErrorCode.LIMIT_EXCEEDED)
                rows.append({"time": obj["time"], "sensor_id": obj["sensor_id"], "level_cm": obj["level_cm"]})
            else:
                raise ExportError(ExportErrorCode.DB_QUERY_FAILED)

        if tuple(cols) != self._contract.columns:
            raise ExportError(ExportErrorCode.SCHEMA_DRIFT)
        return tuple(rows)


# ---------------------------------------------------------------------------
# Sanitization, Decimal aggregation & differencing (FN3)
# ---------------------------------------------------------------------------


def build_sanitized_export(
    *,
    source: ExportRowSource,
    policy: ExportPolicy,
    window_start_utc: date,
    window_end_utc: date,
    prior_releases: Sequence[VerifiedExport] = (),
    reference_now_utc: datetime | None = None,
) -> SanitizedExportArtifact:
    """Project, validate, aggregate in exact Decimal, suppress, and serialize Parquet."""
    pol = _validate_policy(policy)
    ws, we = _validate_window(window_start_utc, window_end_utc, reference_now_utc=reference_now_utc)
    prior_days: set[str] = set()
    for prior in prior_releases:
        if type(prior) is not VerifiedExport:
            raise ExportError(ExportErrorCode.INVALID_CONFIG)
        for summary in prior.day_summaries:
            prior_days.add(summary.utc_day)

    raw_rows = source.fetch_rows(ws, we)
    ws_dt = datetime(ws.year, ws.month, ws.day, 0, 0, 0, tzinfo=timezone.utc)
    we_dt = datetime(we.year, we.month, we.day, 0, 0, 0, tzinfo=timezone.utc)

    seen_keys: set[tuple[str, datetime]] = set()
    day_values: dict[date, list[tuple[str, Decimal]]] = {}
    canary_candidates: set[bytes] = set()

    for row in raw_rows:
        if not isinstance(row, Mapping):
            raise ExportError(ExportErrorCode.INVALID_READING)
        if set(row.keys()) != _ALLOWED_ROW_KEYS:
            raise ExportError(ExportErrorCode.FORBIDDEN_COLUMN)
        ts = _parse_utc_timestamp(row["time"])
        if ts < ws_dt or ts >= we_dt:
            raise ExportError(ExportErrorCode.INVALID_READING)
        sid = _validate_sensor_id(row["sensor_id"])
        dup_key = (sid, ts)
        if dup_key in seen_keys:
            raise ExportError(ExportErrorCode.DUPLICATE_READING)
        seen_keys.add(dup_key)
        sid_bytes = sid.encode("utf-8")
        if len(sid_bytes) >= _MIN_CANARY_BYTES:
            if not any(sid in lit for lit in (*_FIXED_SAFE_LITERALS, pol.policy_id, ws.isoformat(), we.isoformat())):
                canary_candidates.add(sid_bytes)
        level = _parse_level_decimal(row["level_cm"], pol)
        if level is None:
            continue
        day_values.setdefault(ts.date(), []).append((sid, level))

    if not day_values:
        raise ExportError(ExportErrorCode.EMPTY_EXPORT)

    summaries: list[DaySummary] = []
    pq_rows: list[DailyWaterLevelRow] = []

    with localcontext() as ctx:
        ctx.prec = 50
        for utc_day in sorted(day_values.keys()):
            day_str = utc_day.isoformat()
            if day_str in prior_days:
                raise ExportError(ExportErrorCode.DIFFERENCING_RISK)
            entries = day_values[utc_day]
            reading_count = len(entries)
            sensor_counts = Counter(sid for sid, _ in entries)
            distinct_sensors = len(sensor_counts)
            if distinct_sensors < pol.min_distinct_sensors or reading_count < pol.min_readings:
                raise ExportError(ExportErrorCode.SMALL_POPULATION)
            max_share_count = max(sensor_counts.values())
            if max_share_count * 10_000 > reading_count * pol.max_single_sensor_share_bps:
                raise ExportError(ExportErrorCode.DOMINANCE_RISK)

            levels = sorted(val for _, val in entries)
            n_dec = Decimal(reading_count)
            mean_exact = sum(levels, _ZERO_2DP) / n_dec
            variance_exact = sum((v - mean_exact) ** 2 for v in levels) / n_dec
            stddev_exact = variance_exact.sqrt()
            mid = reading_count // 2
            if reading_count % 2 == 1:
                p50_exact = levels[mid]
            else:
                p50_exact = (levels[mid - 1] + levels[mid]) / Decimal(2)

            summary = DaySummary(
                utc_day=day_str,
                reading_count=reading_count,
                distinct_sensor_count=distinct_sensors,
                level_cm_mean=_decimal_to_canon_str(mean_exact),
                level_cm_stddev=_decimal_to_canon_str(stddev_exact),
                level_cm_p50=_decimal_to_canon_str(p50_exact),
            )
            summaries.append(summary)
            pq_rows.append(_day_summary_to_row(summary))

    metadata = _metadata_for_export(ws, we, pol.policy_id)
    try:
        parquet_bytes = write_daily_water_level_parquet(pq_rows, metadata=metadata)
        inspected = inspect_parquet_bytes(
            parquet_bytes,
            expected_metadata=metadata,
            forbidden_substrings=tuple(sorted(canary_candidates)),
        )
    except ParquetFormatError:
        raise ExportError(ExportErrorCode.PARQUET_INVALID) from None
    _assert_rows_match_summaries(inspected.rows, summaries)

    return SanitizedExportArtifact(
        window_start_utc=ws,
        window_end_utc=we,
        policy_id=pol.policy_id,
        day_summaries=tuple(summaries),
        parquet_bytes=parquet_bytes,
        parquet_sha256=inspected.sha256,
    )


# ---------------------------------------------------------------------------
# Authenticated create-only publication & read-only consumer verify (FN5, FN6)
# ---------------------------------------------------------------------------


def _read_bounded_object(
    store: ObjectStore,
    key: str,
    *,
    expected_generation: str | None,
    max_bytes: int,
    too_large_code: ExportErrorCode = ExportErrorCode.RECEIPT_TOO_LARGE,
) -> tuple[str, bytes]:
    try:
        with store.read_object(key, expected_generation=expected_generation) as stream:
            if stream.key != key:
                raise ExportError(ExportErrorCode.STORE_READ_FAILED)
            gen = stream.generation
            if type(gen) is not str or not _GENERATION_RE.fullmatch(gen) or ".." in gen:
                raise ExportError(ExportErrorCode.GENERATION_MISMATCH)
            if expected_generation is not None and gen != expected_generation:
                raise ExportError(ExportErrorCode.GENERATION_MISMATCH)
            if stream.size_bytes is not None and stream.size_bytes > max_bytes:
                raise ExportError(too_large_code)
            buf = bytearray()
            for chunk in stream.chunks():
                if len(buf) + len(chunk) > max_bytes:
                    raise ExportError(too_large_code)
                buf.extend(chunk)
            if stream.size_bytes is not None and len(buf) != stream.size_bytes:
                raise ExportError(ExportErrorCode.INTEGRITY_MISMATCH)
            return gen, bytes(buf)
    except ExportError:
        raise
    except ObjectNotFoundError:
        raise ExportError(ExportErrorCode.OBJECT_MISSING) from None
    except StoreError:
        raise ExportError(ExportErrorCode.STORE_READ_FAILED) from None


def _build_receipt_bytes(
    *,
    release_id: str,
    store_id: str,
    artifact: SanitizedExportArtifact,
    data_key: str,
    data_generation: str,
    signer: ReceiptSigner,
) -> bytes:
    payload: dict[str, Any] = {
        "data_bytes": len(artifact.parquet_bytes),
        "data_generation": data_generation,
        "data_key": data_key,
        "data_sha256": artifact.parquet_sha256,
        "dataset": EXPORT_DATASET,
        "day_summaries": [_day_summary_to_dict(s) for s in artifact.day_summaries],
        "policy_id": artifact.policy_id,
        "release_id": release_id,
        "schema": EXPORT_RECEIPT_SCHEMA,
        "signing_algorithm": signer.algorithm,
        "signing_key_id": signer.key_id,
        "store_id": store_id,
        "window_end_utc": artifact.window_end_utc.isoformat(),
        "window_start_utc": artifact.window_start_utc.isoformat(),
    }
    try:
        payload_bytes = encode_canonical_json(payload)
    except BackupProtocolError:
        raise ExportError(ExportErrorCode.RECEIPT_INVALID) from None
    if len(payload_bytes) > MAX_RECEIPT_BYTES:
        raise ExportError(ExportErrorCode.RECEIPT_TOO_LARGE)
    try:
        signature = signer.sign(EXPORT_SIGNING_DOMAIN + payload_bytes)
    except (CryptoError, Exception):
        raise ExportError(ExportErrorCode.RECEIPT_SIGN_FAILED) from None
    envelope = {"auth": {"signature": signature}, "payload": payload, "schema": EXPORT_ENVELOPE_SCHEMA}
    try:
        raw = encode_canonical_json(envelope)
    except BackupProtocolError:
        raise ExportError(ExportErrorCode.RECEIPT_INVALID) from None
    if len(raw) > MAX_RECEIPT_BYTES:
        raise ExportError(ExportErrorCode.RECEIPT_TOO_LARGE)
    return raw


def _estimate_receipt_size(
    *,
    release_id: str,
    store_id: str,
    artifact: SanitizedExportArtifact,
    data_key: str,
    signer: ReceiptSigner,
) -> int:
    probe_payload: dict[str, Any] = {
        "data_bytes": len(artifact.parquet_bytes),
        "data_generation": "9" * 128,
        "data_key": data_key,
        "data_sha256": artifact.parquet_sha256,
        "dataset": EXPORT_DATASET,
        "day_summaries": [_day_summary_to_dict(s) for s in artifact.day_summaries],
        "policy_id": artifact.policy_id,
        "release_id": release_id,
        "schema": EXPORT_RECEIPT_SCHEMA,
        "signing_algorithm": signer.algorithm,
        "signing_key_id": signer.key_id,
        "store_id": store_id,
        "window_end_utc": artifact.window_end_utc.isoformat(),
        "window_start_utc": artifact.window_start_utc.isoformat(),
    }
    envelope = {"auth": {"signature": "A" * 90}, "payload": probe_payload, "schema": EXPORT_ENVELOPE_SCHEMA}
    try:
        return len(encode_canonical_json(envelope))
    except BackupProtocolError:
        raise ExportError(ExportErrorCode.RECEIPT_INVALID) from None


def publish_export(
    release_id: str,
    artifact: SanitizedExportArtifact,
    store: ObjectStore,
    *,
    expected_store_id: str,
    signer: ReceiptSigner,
    forbidden_tokens: Sequence[str] = DEFAULT_FORBIDDEN_STORE_TOKENS,
) -> PublishedExport:
    """Publish sanitized export create-only with day claims and Ed25519 receipt."""
    rid = _validate_release_id(release_id)
    store_id = validate_export_store_id(
        store.store_id, expected_store_id=expected_store_id, forbidden_tokens=forbidden_tokens
    )
    if type(artifact) is not SanitizedExportArtifact or not artifact.day_summaries:
        raise ExportError(ExportErrorCode.INVALID_CONFIG)
    expected_meta = _metadata_for_export(
        artifact.window_start_utc, artifact.window_end_utc, artifact.policy_id
    )
    try:
        inspected = inspect_parquet_bytes(artifact.parquet_bytes, expected_metadata=expected_meta)
    except ParquetFormatError:
        raise ExportError(ExportErrorCode.PARQUET_INVALID) from None
    if inspected.sha256 != artifact.parquet_sha256:
        raise ExportError(ExportErrorCode.INTEGRITY_MISMATCH)
    _assert_rows_match_summaries(inspected.rows, artifact.day_summaries)

    data_key = export_data_object_key(rid)
    receipt_key = export_receipt_object_key(rid)
    if (
        _estimate_receipt_size(
            release_id=rid, store_id=store_id, artifact=artifact, data_key=data_key, signer=signer
        )
        > MAX_RECEIPT_BYTES
    ):
        raise ExportError(ExportErrorCode.RECEIPT_TOO_LARGE)

    # Pre-flight validate signer identity & signing capability BEFORE any store writes
    if (
        type(signer.algorithm) is not str
        or not _SIGNER_ID_RE.fullmatch(signer.algorithm)
        or type(signer.key_id) is not str
        or not _SIGNER_ID_RE.fullmatch(signer.key_id)
    ):
        raise ExportError(ExportErrorCode.RECEIPT_SIGN_FAILED)
    try:
        preflight_sig = signer.sign(EXPORT_SIGNING_DOMAIN + b"preflight")
        if type(preflight_sig) is not str or not preflight_sig:
            raise ExportError(ExportErrorCode.RECEIPT_SIGN_FAILED)
    except ExportError:
        raise
    except (CryptoError, Exception):
        raise ExportError(ExportErrorCode.RECEIPT_SIGN_FAILED) from None

    # Step 1: Pre-flight probe release keys (RUN_CONFLICT) and day_claims (DIFFERENCING_RISK) BEFORE any writes
    for release_key in (data_key, receipt_key):
        try:
            with store.read_object(release_key) as _:
                pass
            raise ExportError(ExportErrorCode.RUN_CONFLICT)
        except ObjectNotFoundError:
            continue
        except ExportError:
            raise
        except StoreError:
            raise ExportError(ExportErrorCode.STORE_READ_FAILED) from None

    for summary in artifact.day_summaries:
        claim_key = export_day_claim_object_key(summary.utc_day)
        try:
            with store.read_object(claim_key) as _:
                pass
            raise ExportError(ExportErrorCode.DIFFERENCING_RISK)
        except ObjectNotFoundError:
            continue
        except ExportError:
            raise
        except StoreError:
            raise ExportError(ExportErrorCode.STORE_READ_FAILED) from None

    # Step 2: Acquire create-only day_claims BEFORE uploading plaintext data.parquet
    claim_gens: list[tuple[str, str]] = []
    for summary in artifact.day_summaries:
        claim_key = export_day_claim_object_key(summary.utc_day)
        claim_bytes = encode_canonical_json(
            {
                "data_sha256": artifact.parquet_sha256,
                "release_id": rid,
                "schema": EXPORT_DAY_CLAIM_SCHEMA,
                "utc_day": summary.utc_day,
            }
        )
        try:
            created_claim = store.create_object(claim_key, (claim_bytes,))
            if (
                created_claim.key != claim_key
                or created_claim.size_bytes != len(claim_bytes)
                or type(created_claim.generation) is not str
                or not _GENERATION_RE.fullmatch(created_claim.generation)
                or ".." in created_claim.generation
            ):
                raise ExportError(ExportErrorCode.STORE_WRITE_FAILED)
            cgen = created_claim.generation
        except ObjectAlreadyExistsError:
            raise ExportError(ExportErrorCode.DIFFERENCING_RISK) from None
        except AmbiguousWriteError:
            try:
                cgen, cbytes = _read_bounded_object(
                    store,
                    claim_key,
                    expected_generation=None,
                    max_bytes=len(claim_bytes),
                    too_large_code=ExportErrorCode.DIFFERENCING_RISK,
                )
            except ExportError:
                raise ExportError(ExportErrorCode.DIFFERENCING_RISK) from None
            if cbytes != claim_bytes:
                raise ExportError(ExportErrorCode.DIFFERENCING_RISK)
        except ExportError:
            raise
        except StoreError:
            raise ExportError(ExportErrorCode.STORE_WRITE_FAILED) from None
        claim_gens.append((summary.utc_day, cgen))

    # Step 3: Create-only upload of data.parquet + pinned-generation readback verification
    try:
        created_data = store.create_object(data_key, (artifact.parquet_bytes,))
    except ObjectAlreadyExistsError:
        raise ExportError(ExportErrorCode.RUN_CONFLICT) from None
    except StoreError:
        raise ExportError(ExportErrorCode.STORE_WRITE_FAILED) from None
    if (
        created_data.key != data_key
        or created_data.size_bytes != len(artifact.parquet_bytes)
        or type(created_data.generation) is not str
        or not _GENERATION_RE.fullmatch(created_data.generation)
        or ".." in created_data.generation
    ):
        raise ExportError(ExportErrorCode.INTEGRITY_MISMATCH)
    read_gen, read_bytes = _read_bounded_object(
        store,
        data_key,
        expected_generation=created_data.generation,
        max_bytes=len(artifact.parquet_bytes),
        too_large_code=ExportErrorCode.INTEGRITY_MISMATCH,
    )
    if read_gen != created_data.generation or hashlib.sha256(read_bytes).hexdigest() != artifact.parquet_sha256:
        raise ExportError(ExportErrorCode.INTEGRITY_MISMATCH)
    try:
        inspect_parquet_bytes(read_bytes, expected_metadata=expected_meta)
    except ParquetFormatError:
        raise ExportError(ExportErrorCode.PARQUET_INVALID) from None

    # Step 4: Sign & write receipt.json create-only (confirm ambiguous write via bounded readback)
    receipt_bytes = _build_receipt_bytes(
        release_id=rid,
        store_id=store_id,
        artifact=artifact,
        data_key=data_key,
        data_generation=created_data.generation,
        signer=signer,
    )
    try:
        created_receipt = store.create_object(receipt_key, (receipt_bytes,))
        if (
            created_receipt.key != receipt_key
            or created_receipt.size_bytes != len(receipt_bytes)
            or type(created_receipt.generation) is not str
            or not _GENERATION_RE.fullmatch(created_receipt.generation)
            or ".." in created_receipt.generation
        ):
            raise ExportError(ExportErrorCode.STORE_WRITE_FAILED)
        receipt_gen = created_receipt.generation
    except ObjectAlreadyExistsError:
        raise ExportError(ExportErrorCode.RUN_CONFLICT) from None
    except AmbiguousWriteError:
        try:
            obs_gen, obs_bytes = _read_bounded_object(
                store, receipt_key, expected_generation=None, max_bytes=len(receipt_bytes)
            )
        except ExportError:
            raise ExportError(ExportErrorCode.RECEIPT_AMBIGUOUS_UNCONFIRMED) from None
        if obs_bytes != receipt_bytes:
            raise ExportError(ExportErrorCode.RECEIPT_AMBIGUOUS_UNCONFIRMED)
        try:
            pin_gen, pin_bytes = _read_bounded_object(
                store, receipt_key, expected_generation=obs_gen, max_bytes=len(receipt_bytes)
            )
        except ExportError:
            raise ExportError(ExportErrorCode.RECEIPT_AMBIGUOUS_UNCONFIRMED) from None
        if pin_gen != obs_gen or pin_bytes != receipt_bytes:
            raise ExportError(ExportErrorCode.RECEIPT_AMBIGUOUS_UNCONFIRMED)
        receipt_gen = pin_gen
    except ExportError:
        raise
    except StoreError:
        raise ExportError(ExportErrorCode.STORE_WRITE_FAILED) from None

    return PublishedExport(
        release_id=rid,
        store_id=store_id,
        data_key=data_key,
        data_generation=created_data.generation,
        data_bytes=len(artifact.parquet_bytes),
        data_sha256=artifact.parquet_sha256,
        receipt_key=receipt_key,
        receipt_generation=receipt_gen,
        receipt_bytes=len(receipt_bytes),
        receipt_sha256=hashlib.sha256(receipt_bytes).hexdigest(),
        day_claim_generations=tuple(claim_gens),
    )


def _parse_and_authenticate_receipt(
    raw_receipt: bytes,
    *,
    verifier: ReceiptVerifier,
    expected_release_id: str | None,
    expected_store_id: str | None,
) -> tuple[dict[str, Any], tuple[DaySummary, ...]]:
    try:
        envelope = decode_canonical_json(raw_receipt, max_bytes=MAX_RECEIPT_BYTES)
    except BackupProtocolError as exc:
        if exc.code is ErrorCode.RECEIPT_TOO_LARGE:
            raise ExportError(ExportErrorCode.RECEIPT_TOO_LARGE) from None
        raise ExportError(ExportErrorCode.RECEIPT_INVALID) from None
    if set(envelope.keys()) != _ENVELOPE_KEYS:
        raise ExportError(ExportErrorCode.RECEIPT_INVALID)
    if envelope["schema"] != EXPORT_ENVELOPE_SCHEMA:
        raise ExportError(ExportErrorCode.RECEIPT_INVALID)
    auth = envelope["auth"]
    payload = envelope["payload"]
    if type(auth) is not dict or set(auth.keys()) != _AUTH_KEYS or type(auth["signature"]) is not str:
        raise ExportError(ExportErrorCode.RECEIPT_INVALID)
    if type(payload) is not dict or set(payload.keys()) != _PAYLOAD_KEYS:
        raise ExportError(ExportErrorCode.RECEIPT_INVALID)
    if payload["schema"] != EXPORT_RECEIPT_SCHEMA or payload["dataset"] != EXPORT_DATASET:
        raise ExportError(ExportErrorCode.RECEIPT_INVALID)

    try:
        rid = _validate_release_id(payload["release_id"])
    except ExportError:
        raise ExportError(ExportErrorCode.RECEIPT_INVALID) from None
    if expected_release_id is not None and rid != expected_release_id:
        raise ExportError(ExportErrorCode.RECEIPT_INVALID)

    store_id = payload["store_id"]
    validate_export_store_id(store_id, expected_store_id=expected_store_id)

    if payload["data_key"] != export_data_object_key(rid):
        raise ExportError(ExportErrorCode.RECEIPT_INVALID)
    if (
        type(payload["data_generation"]) is not str
        or not _GENERATION_RE.fullmatch(payload["data_generation"])
        or ".." in payload["data_generation"]
    ):
        raise ExportError(ExportErrorCode.RECEIPT_INVALID)
    if type(payload["data_bytes"]) is not int or payload["data_bytes"] < 12:
        raise ExportError(ExportErrorCode.RECEIPT_INVALID)
    if type(payload["data_sha256"]) is not str or not _SHA256_RE.fullmatch(payload["data_sha256"]):
        raise ExportError(ExportErrorCode.RECEIPT_INVALID)
    if type(payload["policy_id"]) is not str or not _POLICY_ID_RE.fullmatch(payload["policy_id"]):
        raise ExportError(ExportErrorCode.RECEIPT_INVALID)
    if (
        type(payload["window_start_utc"]) is not str
        or type(payload["window_end_utc"]) is not str
        or not _ISO_DATE_RE.fullmatch(payload["window_start_utc"])
        or not _ISO_DATE_RE.fullmatch(payload["window_end_utc"])
    ):
        raise ExportError(ExportErrorCode.RECEIPT_INVALID)
    try:
        ws_d = date.fromisoformat(payload["window_start_utc"])
        we_d = date.fromisoformat(payload["window_end_utc"])
    except ValueError:
        raise ExportError(ExportErrorCode.RECEIPT_INVALID) from None
    if ws_d.isoformat() != payload["window_start_utc"] or we_d.isoformat() != payload["window_end_utc"]:
        raise ExportError(ExportErrorCode.RECEIPT_INVALID)
    if not (1 <= (we_d - ws_d).days <= _MAX_WINDOW_DAYS):
        raise ExportError(ExportErrorCode.RECEIPT_INVALID)
    if (
        type(payload["signing_algorithm"]) is not str
        or type(payload["signing_key_id"]) is not str
    ):
        raise ExportError(ExportErrorCode.RECEIPT_INVALID)

    try:
        payload_bytes = encode_canonical_json(payload)
    except BackupProtocolError:
        raise ExportError(ExportErrorCode.RECEIPT_INVALID) from None
    try:
        ok = verifier.verify(
            EXPORT_SIGNING_DOMAIN + payload_bytes,
            algorithm=payload["signing_algorithm"],
            key_id=payload["signing_key_id"],
            signature=auth["signature"],
        )
    except Exception:
        raise ExportError(ExportErrorCode.RECEIPT_AUTH_FAILED) from None
    if not ok:
        raise ExportError(ExportErrorCode.RECEIPT_AUTH_FAILED)

    raw_summaries = payload["day_summaries"]
    if type(raw_summaries) is not list or not (1 <= len(raw_summaries) <= _MAX_WINDOW_DAYS):
        raise ExportError(ExportErrorCode.RECEIPT_INVALID)
    summaries: list[DaySummary] = []
    prev_day = ""
    for item in raw_summaries:
        if type(item) is not dict or set(item.keys()) != _DAY_SUMMARY_KEYS:
            raise ExportError(ExportErrorCode.RECEIPT_INVALID)
        day_s = item["utc_day"]
        if type(day_s) is not str or not _ISO_DATE_RE.fullmatch(day_s) or day_s <= prev_day:
            raise ExportError(ExportErrorCode.RECEIPT_INVALID)
        try:
            day_d = date.fromisoformat(day_s)
        except ValueError:
            raise ExportError(ExportErrorCode.RECEIPT_INVALID) from None
        if day_d.isoformat() != day_s or day_d < ws_d or day_d >= we_d:
            raise ExportError(ExportErrorCode.RECEIPT_INVALID)
        prev_day = day_s
        for k in ("reading_count", "distinct_sensor_count"):
            if type(item[k]) is not int or item[k] < 1:
                raise ExportError(ExportErrorCode.RECEIPT_INVALID)
        if item["reading_count"] < item["distinct_sensor_count"]:
            raise ExportError(ExportErrorCode.RECEIPT_INVALID)
        for k in ("level_cm_mean", "level_cm_stddev", "level_cm_p50"):
            val = item[k]
            if type(val) is not str or val == "-0.00" or not _DECIMAL_2DP_RE.fullmatch(val):
                raise ExportError(ExportErrorCode.RECEIPT_INVALID)
        summaries.append(
            DaySummary(
                utc_day=day_s,
                reading_count=item["reading_count"],
                distinct_sensor_count=item["distinct_sensor_count"],
                level_cm_mean=item["level_cm_mean"],
                level_cm_stddev=item["level_cm_stddev"],
                level_cm_p50=item["level_cm_p50"],
            )
        )
    return payload, tuple(summaries)


def read_and_verify_export(
    release_id: str,
    store: ObjectStore,
    *,
    expected_store_id: str,
    verifier: ReceiptVerifier,
    expected_receipt_generation: str | None = None,
    max_parquet_bytes: int = DEFAULT_MAX_PARQUET_BYTES,
    forbidden_tokens: Sequence[str] = DEFAULT_FORBIDDEN_STORE_TOKENS,
) -> VerifiedExport:
    """Authenticate receipt first, read pinned data.parquet, and verify wire+summary parity."""
    rid = _validate_release_id(release_id)
    store_id = validate_export_store_id(
        store.store_id, expected_store_id=expected_store_id, forbidden_tokens=forbidden_tokens
    )
    receipt_key = export_receipt_object_key(rid)
    receipt_gen, raw_receipt = _read_bounded_object(
        store,
        receipt_key,
        expected_generation=expected_receipt_generation,
        max_bytes=MAX_RECEIPT_BYTES,
    )
    payload, summaries = _parse_and_authenticate_receipt(
        raw_receipt, verifier=verifier, expected_release_id=rid, expected_store_id=store_id
    )
    data_bytes_expected = int(payload["data_bytes"])
    if data_bytes_expected > max_parquet_bytes:
        raise ExportError(ExportErrorCode.PARQUET_INVALID)
    data_gen, raw_parquet = _read_bounded_object(
        store,
        payload["data_key"],
        expected_generation=payload["data_generation"],
        max_bytes=data_bytes_expected,
        too_large_code=ExportErrorCode.INTEGRITY_MISMATCH,
    )
    if len(raw_parquet) != data_bytes_expected:
        raise ExportError(ExportErrorCode.INTEGRITY_MISMATCH)
    actual_sha = hashlib.sha256(raw_parquet).hexdigest()
    if actual_sha != payload["data_sha256"]:
        raise ExportError(ExportErrorCode.INTEGRITY_MISMATCH)
    ws = date.fromisoformat(payload["window_start_utc"])
    we = date.fromisoformat(payload["window_end_utc"])
    expected_meta = _metadata_for_export(ws, we, payload["policy_id"])
    try:
        inspected = inspect_parquet_bytes(
            raw_parquet, expected_metadata=expected_meta, max_bytes=max_parquet_bytes
        )
    except ParquetFormatError:
        raise ExportError(ExportErrorCode.PARQUET_INVALID) from None
    _assert_rows_match_summaries(inspected.rows, summaries)
    return VerifiedExport(
        release_id=rid,
        store_id=store_id,
        policy_id=payload["policy_id"],
        window_start_utc=ws,
        window_end_utc=we,
        day_summaries=summaries,
        data_generation=data_gen,
        data_sha256=actual_sha,
        receipt_generation=receipt_gen,
        receipt_sha256=hashlib.sha256(raw_receipt).hexdigest(),
        rows=inspected.rows,
    )


# ---------------------------------------------------------------------------
# Offline descriptor-pinned file read & atomic local publication (FN7, FN7b)
# ---------------------------------------------------------------------------


def _read_regular_file_strict(
    path: Path,
    *,
    max_bytes: int,
    too_large_code: ExportErrorCode = ExportErrorCode.PARQUET_INVALID,
) -> bytes:
    if not path.is_absolute():
        raise ExportError(ExportErrorCode.UNSAFE_PATH)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOENT, errno.ENOTDIR):
            raise ExportError(ExportErrorCode.UNSAFE_PATH) from None
        raise ExportError(ExportErrorCode.IO_FAILED) from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ExportError(ExportErrorCode.UNSAFE_PATH)
        if st.st_size > max_bytes:
            raise ExportError(too_large_code)
        chunks = bytearray()
        while True:
            chunk = os.read(fd, 65_536)
            if not chunk:
                break
            chunks.extend(chunk)
            if len(chunks) > max_bytes:
                raise ExportError(too_large_code)
        if len(chunks) != st.st_size:
            raise ExportError(ExportErrorCode.IO_FAILED)
        return bytes(chunks)
    except ExportError:
        raise
    except OSError:
        raise ExportError(ExportErrorCode.IO_FAILED) from None
    finally:
        os.close(fd)


def verify_offline_parquet_file(
    parquet_path: Path,
    *,
    receipt_path: Path | None = None,
    verifier: ReceiptVerifier | None = None,
    expected_store_id: str | None = None,
    max_parquet_bytes: int = DEFAULT_MAX_PARQUET_BYTES,
) -> tuple[InspectedParquetArtifact, VerifiedExport | None]:
    """Read and verify local offline Parquet (and optionally authenticate paired receipt)."""
    if (receipt_path is None) != (verifier is None):
        raise ExportError(ExportErrorCode.INVALID_CONFIG)
    raw_parquet = _read_regular_file_strict(
        parquet_path, max_bytes=max_parquet_bytes, too_large_code=ExportErrorCode.PARQUET_INVALID
    )
    try:
        inspected = inspect_parquet_bytes(raw_parquet, max_bytes=max_parquet_bytes)
    except ParquetFormatError:
        raise ExportError(ExportErrorCode.PARQUET_INVALID) from None
    if receipt_path is None or verifier is None:
        return inspected, None
    raw_receipt = _read_regular_file_strict(
        receipt_path, max_bytes=MAX_RECEIPT_BYTES, too_large_code=ExportErrorCode.RECEIPT_TOO_LARGE
    )
    payload, summaries = _parse_and_authenticate_receipt(
        raw_receipt, verifier=verifier, expected_release_id=None, expected_store_id=expected_store_id
    )
    if len(raw_parquet) != int(payload["data_bytes"]) or inspected.sha256 != payload["data_sha256"]:
        raise ExportError(ExportErrorCode.INTEGRITY_MISMATCH)
    ws = date.fromisoformat(payload["window_start_utc"])
    we = date.fromisoformat(payload["window_end_utc"])
    expected_meta = _metadata_for_export(ws, we, payload["policy_id"])
    if inspected.metadata != expected_meta:
        raise ExportError(ExportErrorCode.PARQUET_INVALID)
    _assert_rows_match_summaries(inspected.rows, summaries)
    verified = VerifiedExport(
        release_id=payload["release_id"],
        store_id=payload["store_id"],
        policy_id=payload["policy_id"],
        window_start_utc=ws,
        window_end_utc=we,
        day_summaries=summaries,
        data_generation=payload["data_generation"],
        data_sha256=inspected.sha256,
        receipt_generation=None,
        receipt_sha256=hashlib.sha256(raw_receipt).hexdigest(),
        rows=inspected.rows,
    )
    return inspected, verified


def _atomic_write_nofollow_at(dir_fd: int, target_name: str, data: bytes) -> None:
    tmp_name = f".tmp-{secrets.token_hex(8)}-{target_name}"
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(tmp_name, flags, 0o600, dir_fd=dir_fd)
    except OSError:
        raise ExportError(ExportErrorCode.IO_FAILED) from None
    created_tmp = True
    try:
        view = memoryview(data)
        written = 0
        while written < len(view):
            n = os.write(fd, view[written:])
            if n <= 0:
                raise ExportError(ExportErrorCode.IO_FAILED)
            written += n
        os.fsync(fd)
        os.close(fd)
        fd = -1
        try:
            os.link(tmp_name, target_name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        except FileExistsError:
            raise ExportError(ExportErrorCode.EXISTS) from None
        os.unlink(tmp_name, dir_fd=dir_fd)
        created_tmp = False
        os.fsync(dir_fd)
    except ExportError:
        raise
    except OSError:
        raise ExportError(ExportErrorCode.IO_FAILED) from None
    finally:
        if fd >= 0:
            os.close(fd)
        if created_tmp:
            try:
                os.unlink(tmp_name, dir_fd=dir_fd)
            except OSError:
                pass


def publish_offline_export_dir(
    out_dir: Path,
    artifact: SanitizedExportArtifact,
    *,
    receipt_bytes: bytes | None = None,
) -> OfflineExportFiles:
    """Atomically write data.parquet (and optional receipt.json) inside a 0700 operator directory."""
    if not out_dir.is_absolute():
        raise ExportError(ExportErrorCode.UNSAFE_PATH)
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        dir_fd = os.open(str(out_dir), dir_flags)
    except OSError:
        raise ExportError(ExportErrorCode.UNSAFE_PATH) from None
    try:
        st = os.fstat(dir_fd)
        if not stat.S_ISDIR(st.st_mode):
            raise ExportError(ExportErrorCode.UNSAFE_PATH)
        if st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
            raise ExportError(ExportErrorCode.UNSAFE_PATH)
        target_names = ("data.parquet", "receipt.json") if receipt_bytes is not None else ("data.parquet",)
        for name in target_names:
            try:
                os.lstat(name, dir_fd=dir_fd)
            except FileNotFoundError:
                continue
            raise ExportError(ExportErrorCode.EXISTS)
        _atomic_write_nofollow_at(dir_fd, "data.parquet", artifact.parquet_bytes)
        receipt_path: Path | None = None
        if receipt_bytes is not None:
            try:
                _atomic_write_nofollow_at(dir_fd, "receipt.json", receipt_bytes)
            except Exception:
                try:
                    os.unlink("data.parquet", dir_fd=dir_fd)
                    os.fsync(dir_fd)
                except OSError:
                    pass
                raise
            receipt_path = out_dir / "receipt.json"
        return OfflineExportFiles(
            parquet_path=out_dir / "data.parquet",
            receipt_path=receipt_path,
            parquet_bytes=len(artifact.parquet_bytes),
            parquet_sha256=artifact.parquet_sha256,
        )
    finally:
        os.close(dir_fd)


# ---------------------------------------------------------------------------
# Strict CLI config loader & entrypoint (FN8)
# ---------------------------------------------------------------------------


def _reject_inline_secrets(node: Any) -> None:
    if type(node) is dict:
        for k, v in node.items():
            if type(k) is str:
                kl = k.lower()
                if kl not in _ALLOWED_INDIRECTION_KEYS and any(m in kl for m in _SECRET_KEY_MARKERS):
                    raise ExportError(ExportErrorCode.INVALID_CONFIG)
            _reject_inline_secrets(v)
    elif type(node) is list:
        for item in node:
            _reject_inline_secrets(item)


def _load_strict_json_file(path_str: str, *, max_bytes: int, parse_decimal: bool = False) -> Any:
    path = Path(path_str)
    if not path.is_absolute():
        raise ExportError(ExportErrorCode.INVALID_CONFIG)
    raw = _read_regular_file_strict(
        path, max_bytes=max_bytes, too_large_code=ExportErrorCode.INVALID_CONFIG
    )
    try:
        text = raw.decode("utf-8", errors="strict")
        if parse_decimal:
            parsed = json.loads(
                text,
                object_pairs_hook=_no_dup_json_pairs,
                parse_float=Decimal,
                parse_constant=_reject_json_constant,
            )
        else:
            parsed = json.loads(
                text,
                object_pairs_hook=_no_dup_json_pairs,
                parse_constant=_reject_json_constant,
            )
    except (UnicodeDecodeError, TypeError, ValueError):
        raise ExportError(ExportErrorCode.INVALID_CONFIG) from None
    _reject_inline_secrets(parsed)
    return parsed


def _require_dict(val: Any, *, allowed: frozenset[str]) -> dict[str, Any]:
    if type(val) is not dict or not set(val.keys()) <= allowed:
        raise ExportError(ExportErrorCode.INVALID_CONFIG)
    return val


def _require_str(d: Mapping[str, Any], key: str, *, allow_empty: bool = False) -> str:
    if key not in d or type(d[key]) is not str:
        raise ExportError(ExportErrorCode.INVALID_CONFIG)
    val: str = d[key]
    if not allow_empty and not val:
        raise ExportError(ExportErrorCode.INVALID_CONFIG)
    return val


def _opt_str(d: Mapping[str, Any], key: str, default: str) -> str:
    if key not in d:
        return default
    if type(d[key]) is not str:
        raise ExportError(ExportErrorCode.INVALID_CONFIG)
    return str(d[key])


def _opt_int(d: Mapping[str, Any], key: str, default: int) -> int:
    if key not in d:
        return default
    if type(d[key]) is not int:
        raise ExportError(ExportErrorCode.INVALID_CONFIG)
    return int(d[key])


def _opt_bool(d: Mapping[str, Any], key: str, default: bool) -> bool:
    if key not in d:
        return default
    if type(d[key]) is not bool:
        raise ExportError(ExportErrorCode.INVALID_CONFIG)
    return bool(d[key])


def _opt_nullable_str(d: Mapping[str, Any], key: str) -> str | None:
    if key not in d or d[key] is None:
        return None
    val = d[key]
    if type(val) is not str or not val:
        raise ExportError(ExportErrorCode.INVALID_CONFIG)
    return val


def _opt_nullable_int(d: Mapping[str, Any], key: str) -> int | None:
    if key not in d or d[key] is None:
        return None
    val = d[key]
    if type(val) is not int:
        raise ExportError(ExportErrorCode.INVALID_CONFIG)
    return int(val)


def _opt_pos_float(d: Mapping[str, Any], key: str, default: float) -> float:
    if key not in d:
        return default
    raw = d[key]
    if not isinstance(raw, (int, float)) or isinstance(raw, bool):
        raise ExportError(ExportErrorCode.INVALID_CONFIG)
    try:
        val = float(raw)
    except OverflowError:
        raise ExportError(ExportErrorCode.INVALID_CONFIG) from None
    if not math.isfinite(val) or val <= 0.0:
        raise ExportError(ExportErrorCode.INVALID_CONFIG)
    return val


def _opt_nonneg_float(d: Mapping[str, Any], key: str, default: float) -> float:
    if key not in d:
        return default
    raw = d[key]
    if not isinstance(raw, (int, float)) or isinstance(raw, bool):
        raise ExportError(ExportErrorCode.INVALID_CONFIG)
    try:
        val = float(raw)
    except OverflowError:
        raise ExportError(ExportErrorCode.INVALID_CONFIG) from None
    if not math.isfinite(val) or val < 0.0:
        raise ExportError(ExportErrorCode.INVALID_CONFIG)
    return val


def _build_token_provider(gcs: Mapping[str, Any]) -> TokenProvider:
    tok_env_key = "tok" + "en_env"
    has_legacy = tok_env_key in gcs
    has_auth = "auth" in gcs
    if has_legacy == has_auth:
        raise ExportError(ExportErrorCode.INVALID_CONFIG)
    if has_legacy:
        env_name = _require_str(gcs, tok_env_key)
        if not _ENV_NAME_RE.fullmatch(env_name) or env_name not in os.environ:
            raise ExportError(ExportErrorCode.INVALID_CONFIG)
        return StaticTokenProvider(os.environ[env_name])
    auth_raw = gcs["auth"]
    if type(auth_raw) is not dict:
        raise ExportError(ExportErrorCode.INVALID_CONFIG)
    mode = _require_str(auth_raw, "mode")
    if mode == "env":
        cfg = _require_dict(auth_raw, allowed=_AUTH_ENV_KEYS)
        env_name = _require_str(cfg, tok_env_key)
        if not _ENV_NAME_RE.fullmatch(env_name) or env_name not in os.environ:
            raise ExportError(ExportErrorCode.INVALID_CONFIG)
        return StaticTokenProvider(os.environ[env_name])
    if mode == "gce_metadata":
        cfg = _require_dict(auth_raw, allowed=_AUTH_GCE_KEYS)
        try:
            return GceMetadataTokenProvider(
                service_account=_opt_str(cfg, "service_account", "default"),
                metadata_base_url=_opt_str(cfg, "metadata_base_url", DEFAULT_METADATA_BASE_URL),
                allow_loopback_http=_opt_bool(cfg, "allow_loopback_http", False),
                timeout_seconds=_opt_pos_float(cfg, "timeout_seconds", 10.0),
                refresh_skew_seconds=_opt_nonneg_float(cfg, "refresh_skew_seconds", 60.0),
            )
        except StoreError:
            raise ExportError(ExportErrorCode.INVALID_CONFIG) from None
    if mode == "gcloud_impersonation":
        cfg = _require_dict(auth_raw, allowed=_AUTH_IMPERSONATION_KEYS)
        try:
            return GcloudImpersonatedTokenProvider(
                service_account_email=_require_str(cfg, "service_account_email"),
                lifetime_seconds=_opt_int(cfg, "lifetime_seconds", DEFAULT_IMPERSONATION_LIFETIME_SECONDS),
                timeout_seconds=_opt_pos_float(cfg, "timeout_seconds", 20.0),
                refresh_skew_seconds=_opt_nonneg_float(cfg, "refresh_skew_seconds", 60.0),
            )
        except StoreError:
            raise ExportError(ExportErrorCode.INVALID_CONFIG) from None
    raise ExportError(ExportErrorCode.INVALID_CONFIG)


def _build_export_store(gcs_raw: Any) -> tuple[GcsObjectStore, str]:
    gcs = _require_dict(gcs_raw, allowed=_GCS_ALLOWED_KEYS)
    expected_store_id = _require_str(gcs, "expected_store_id")
    validate_export_store_id(expected_store_id)
    try:
        cfg = GcsStoreConfig(
            bucket=_require_str(gcs, "bucket"),
            prefix=_opt_str(gcs, "prefix", ""),
            api_base_url=_opt_str(gcs, "api_base_url", "https://storage.googleapis.com"),
            allow_insecure_loopback_http=_opt_bool(gcs, "allow_insecure_loopback_http", False),
            upload_chunk_bytes=_opt_int(gcs, "upload_chunk_bytes", 262_144),
            timeout_seconds=_opt_pos_float(gcs, "timeout_seconds", 30.0),
            expected_kms_key_prefix=_opt_nullable_str(gcs, "expected_kms_key_prefix"),
            require_object_retention=_opt_bool(gcs, "require_object_retention", False),
            min_retention_seconds=_opt_nullable_int(gcs, "min_retention_seconds"),
        )
        validate_export_store_id(cfg.store_id, expected_store_id=expected_store_id)
        provider = _build_token_provider(gcs)
        store = GcsObjectStore(cfg, token_provider=provider)
    except ExportError:
        raise
    except StoreError:
        raise ExportError(ExportErrorCode.INVALID_CONFIG) from None
    return store, expected_store_id


def _build_policy(policy_raw: Any) -> ExportPolicy:
    d = _require_dict(policy_raw, allowed=_POLICY_KEYS)
    min_lv = Decimal(_opt_str(d, "min_level_cm", "-500.00"))
    max_lv = Decimal(_opt_str(d, "max_level_cm", "5000.00"))
    return _validate_policy(
        ExportPolicy(
            policy_id=_opt_str(d, "policy_id", "munbon-wl-daily-v1"),
            min_distinct_sensors=_opt_int(d, "min_distinct_sensors", 5),
            min_readings=_opt_int(d, "min_readings", 10),
            max_single_sensor_share_bps=_opt_int(d, "max_single_sensor_share_bps", 3500),
            min_level_cm=min_lv,
            max_level_cm=max_lv,
        )
    )


def _build_source(source_raw: Any) -> ExportRowSource:
    if type(source_raw) is not dict:
        raise ExportError(ExportErrorCode.INVALID_CONFIG)
    mode = _require_str(source_raw, "mode")
    if mode == "fixture_json":
        cfg = _require_dict(source_raw, allowed=_FIXTURE_SOURCE_KEYS)
        parsed = _load_strict_json_file(
            _require_str(cfg, "path"), max_bytes=_MAX_FIXTURE_BYTES, parse_decimal=True
        )
        if type(parsed) is not list:
            raise ExportError(ExportErrorCode.INVALID_CONFIG)
        return InMemoryRowSource(tuple(parsed))
    if mode == "pg_source":
        cfg = _require_dict(source_raw, allowed=_PG_SOURCE_KEYS)
        prefix_raw = cfg.get("tool_prefix", [])
        if type(prefix_raw) is not list or not all(type(x) is str and x for x in prefix_raw):
            raise ExportError(ExportErrorCode.INVALID_CONFIG)
        pw_env = cfg.get("pass" + "word_env")
        if pw_env is not None and type(pw_env) is not str:
            raise ExportError(ExportErrorCode.INVALID_CONFIG)
        sslmode = cfg.get("sslmode")
        if sslmode is not None and type(sslmode) is not str:
            raise ExportError(ExportErrorCode.INVALID_CONFIG)
        contract_id = _require_str(cfg, "contract_id")
        if contract_id not in APPROVED_SOURCE_CONTRACTS:
            raise ExportError(ExportErrorCode.INVALID_CONFIG)
        try:
            conn = PgConnParams(
                host=_require_str(cfg, "host"),
                port=int(cfg["port"]) if type(cfg.get("port")) is int else -1,
                dbname=_require_str(cfg, "dbname"),
                user=_require_str(cfg, "user"),
                password_env=pw_env,
                sslmode=sslmode,
                tool_prefix=tuple(prefix_raw),
            )
        except CaptureError:
            raise ExportError(ExportErrorCode.INVALID_CONFIG) from None
        return PgExportSource(
            conn,
            contract_id,  # type: ignore[arg-type]
            statement_timeout_ms=_opt_int(cfg, "statement_timeout_ms", 15_000),
            process_timeout_seconds=_opt_pos_float(cfg, "process_timeout_seconds", 30.0),
        )
    raise ExportError(ExportErrorCode.INVALID_CONFIG)


def _build_verifier(ver_raw: Any) -> OpenSSLEd25519Verifier:
    ver_cfg = _require_dict(ver_raw, allowed=_VERIFIER_KEYS)
    allowed_raw = ver_cfg.get("allowed_keys")
    if type(allowed_raw) is not list or not allowed_raw:
        raise ExportError(ExportErrorCode.INVALID_CONFIG)
    allowed: dict[tuple[str, str], Path] = {}
    for item in allowed_raw:
        entry = _require_dict(item, allowed=_ALLOWED_KEY_ENTRY_KEYS)
        key_id = _require_str(entry, "key_id")
        pair = (ED25519_SIGNING_ALGORITHM, key_id)
        if pair in allowed:
            raise ExportError(ExportErrorCode.INVALID_CONFIG)
        pub_path = Path(_require_str(entry, "public_key_path"))
        if not pub_path.is_absolute():
            raise ExportError(ExportErrorCode.INVALID_CONFIG)
        allowed[pair] = pub_path
    return OpenSSLEd25519Verifier(allowed)


def _emit(obj: dict[str, Any], code: int) -> int:
    sys.stdout.write(json.dumps(obj, sort_keys=True, separators=(",", ":")) + "\n")
    sys.stdout.flush()
    return code


def main(argv: Sequence[str]) -> int:
    """Redacted CLI entry point for export and verify modes."""
    try:
        if not argv or argv[0] not in ("export", "verify"):
            return _emit({"status": "ERROR", "code": ExportErrorCode.USAGE.value}, 2)
        mode = argv[0]
        if (len(argv) - 1) % 2 != 0:
            return _emit({"status": "ERROR", "code": ExportErrorCode.USAGE.value}, 2)
        opts: dict[str, str] = {}
        for idx in range(1, len(argv), 2):
            k = argv[idx]
            v = argv[idx + 1]
            if not k.startswith("--") or k in opts:
                return _emit({"status": "ERROR", "code": ExportErrorCode.USAGE.value}, 2)
            opts[k] = v

        if mode == "export":
            required = {"--config", "--window-start", "--window-end"}
            allowed = required | {"--release-id", "--out-dir"}
            if not (required <= set(opts.keys()) <= allowed):
                return _emit({"status": "ERROR", "code": ExportErrorCode.USAGE.value}, 2)
            if ("--out-dir" in opts) == ("--release-id" in opts):
                return _emit({"status": "ERROR", "code": ExportErrorCode.USAGE.value}, 2)
            cfg = _require_dict(
                _load_strict_json_file(opts["--config"], max_bytes=_MAX_CONFIG_BYTES),
                allowed=_EXPORT_ROOT_KEYS,
            )
            if (
                not _ISO_DATE_RE.fullmatch(opts["--window-start"])
                or not _ISO_DATE_RE.fullmatch(opts["--window-end"])
            ):
                return _emit({"status": "ERROR", "code": ExportErrorCode.INVALID_WINDOW.value}, 2)
            try:
                ws = date.fromisoformat(opts["--window-start"])
                we = date.fromisoformat(opts["--window-end"])
            except ValueError:
                return _emit({"status": "ERROR", "code": ExportErrorCode.INVALID_WINDOW.value}, 2)
            if ws.isoformat() != opts["--window-start"] or we.isoformat() != opts["--window-end"]:
                return _emit({"status": "ERROR", "code": ExportErrorCode.INVALID_WINDOW.value}, 2)

            # Validate mode-specific output/store/signer config BEFORE running DB/source queries
            store: GcsObjectStore | None = None
            expected_store_id: str | None = None
            signer: OpenSSLEd25519Signer | None = None
            rid: str | None = None
            if "--out-dir" in opts:
                if "gcs" in cfg or "signer" in cfg:
                    raise ExportError(ExportErrorCode.INVALID_CONFIG)
            else:
                if "gcs" not in cfg or "signer" not in cfg:
                    raise ExportError(ExportErrorCode.INVALID_CONFIG)
                rid = _validate_release_id(opts["--release-id"])
                store, expected_store_id = _build_export_store(cfg["gcs"])
                sig_cfg = _require_dict(cfg["signer"], allowed=_SIGNER_KEYS)
                priv_path = Path(_require_str(sig_cfg, "private_key_path"))
                if not priv_path.is_absolute():
                    raise ExportError(ExportErrorCode.INVALID_CONFIG)
                signer = OpenSSLEd25519Signer(
                    key_id=_require_str(sig_cfg, "key_id"),
                    private_key_path=priv_path,
                )

            source = _build_source(cfg.get("source"))
            policy = _build_policy(cfg.get("policy", {}))
            artifact = build_sanitized_export(
                source=source,
                policy=policy,
                window_start_utc=ws,
                window_end_utc=we,
            )
            if "--out-dir" in opts:
                written = publish_offline_export_dir(Path(opts["--out-dir"]), artifact)
                return _emit(
                    {
                        "status": "EXPORT_WRITTEN_LOCAL",
                        "days": len(artifact.day_summaries),
                        "parquet_bytes": written.parquet_bytes,
                        "parquet_sha256": written.parquet_sha256,
                    },
                    0,
                )
            assert rid is not None and store is not None and expected_store_id is not None and signer is not None
            pub = publish_export(
                rid,
                artifact,
                store,
                expected_store_id=expected_store_id,
                signer=signer,
            )
            return _emit(
                {
                    "status": "EXPORT_PUBLISHED",
                    "release_id": pub.release_id,
                    "days": len(artifact.day_summaries),
                    "data_generation": pub.data_generation,
                    "receipt_generation": pub.receipt_generation,
                    "data_sha256": pub.data_sha256,
                },
                0,
            )

        # verify mode
        if "--parquet" in opts:
            allowed_off = {"--parquet", "--receipt", "--config"}
            if not set(opts.keys()) <= allowed_off:
                return _emit({"status": "ERROR", "code": ExportErrorCode.USAGE.value}, 2)
            if ("--receipt" in opts) != ("--config" in opts):
                return _emit({"status": "ERROR", "code": ExportErrorCode.USAGE.value}, 2)
            if "--receipt" not in opts:
                insp, _ = verify_offline_parquet_file(Path(opts["--parquet"]))
                return _emit(
                    {
                        "status": "PARQUET_INSPECTED_UNAUTHENTICATED",
                        "days": len(insp.rows),
                        "parquet_sha256": insp.sha256,
                    },
                    0,
                )
            cfg = _require_dict(
                _load_strict_json_file(opts["--config"], max_bytes=_MAX_CONFIG_BYTES),
                allowed=_VERIFY_ROOT_KEYS,
            )
            if "verifier" not in cfg:
                raise ExportError(ExportErrorCode.INVALID_CONFIG)
            verifier = _build_verifier(cfg["verifier"])
            expected_sid: str | None = None
            if "gcs" in cfg:
                gcs = _require_dict(cfg["gcs"], allowed=_GCS_ALLOWED_KEYS)
                expected_sid = validate_export_store_id(_require_str(gcs, "expected_store_id"))
            insp, verified = verify_offline_parquet_file(
                Path(opts["--parquet"]),
                receipt_path=Path(opts["--receipt"]),
                verifier=verifier,
                expected_store_id=expected_sid,
            )
            assert verified is not None
            return _emit(
                {
                    "status": "EXPORT_VERIFIED",
                    "release_id": verified.release_id,
                    "days": len(insp.rows),
                    "parquet_sha256": insp.sha256,
                },
                0,
            )

        required_v = {"--config", "--release-id"}
        allowed_v = required_v | {"--expected-receipt-generation"}
        if not (required_v <= set(opts.keys()) <= allowed_v):
            return _emit({"status": "ERROR", "code": ExportErrorCode.USAGE.value}, 2)
        cfg = _require_dict(
            _load_strict_json_file(opts["--config"], max_bytes=_MAX_CONFIG_BYTES),
            allowed=_VERIFY_ROOT_KEYS,
        )
        if "gcs" not in cfg or "verifier" not in cfg:
            raise ExportError(ExportErrorCode.INVALID_CONFIG)
        store, expected_store_id = _build_export_store(cfg["gcs"])
        verifier = _build_verifier(cfg["verifier"])
        ver = read_and_verify_export(
            opts["--release-id"],
            store,
            expected_store_id=expected_store_id,
            verifier=verifier,
            expected_receipt_generation=opts.get("--expected-receipt-generation"),
        )
        return _emit(
            {
                "status": "EXPORT_VERIFIED",
                "release_id": ver.release_id,
                "days": len(ver.rows),
                "data_generation": ver.data_generation,
                "receipt_generation": ver.receipt_generation,
                "data_sha256": ver.data_sha256,
            },
            0,
        )
    except ExportError as exc:
        if exc.code in (ExportErrorCode.USAGE, ExportErrorCode.INVALID_CONFIG, ExportErrorCode.INVALID_WINDOW, ExportErrorCode.INVALID_RELEASE_ID, ExportErrorCode.INVALID_POLICY):
            rc = 2
        elif exc.code in (
            ExportErrorCode.DB_QUERY_FAILED,
            ExportErrorCode.LIMIT_EXCEEDED,
            ExportErrorCode.STORE_WRITE_FAILED,
            ExportErrorCode.STORE_READ_FAILED,
            ExportErrorCode.UNSAFE_PATH,
            ExportErrorCode.EXISTS,
            ExportErrorCode.IO_FAILED,
        ):
            rc = 4
        else:
            rc = 3
        return _emit({"status": "ERROR", "code": exc.code.value}, rc)
    except (InvalidOperation, ValueError, TypeError, KeyError):
        return _emit({"status": "ERROR", "code": ExportErrorCode.INVALID_CONFIG.value}, 2)
    except Exception:
        return _emit({"status": "ERROR", "code": ExportErrorCode.IO_FAILED.value}, 4)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
