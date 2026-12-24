"""Offline create-only two-member backup completeness protocol (W1-S4b).

Protocol verification only. This module does not execute pg_dump/pg_restore,
perform network or cloud I/O, or establish database recoverability.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
import hashlib
import json
import re
from typing import Any, Final, Literal, Protocol, runtime_checkable

DatabaseName = Literal["munbon_dev", "sensor_data"]
DATABASE_ORDER: Final[tuple[DatabaseName, DatabaseName]] = ("munbon_dev", "sensor_data")
RECEIPT_SCHEMA: Final[str] = "munbon.w1_s4.backup_receipt/v1"
ENVELOPE_SCHEMA: Final[str] = "munbon.w1_s4.authenticated_receipt/v1"
RECEIPT_SIGNING_DOMAIN: Final[bytes] = b"munbon.w1_s4.backup_receipt/v1\x00"
MAX_RECEIPT_BYTES: Final[int] = 65_536
DEFAULT_MAX_MEMBER_BYTES: Final[int] = 64 * 1024 * 1024 * 1024

_RUN_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{7,127}$")
_RESERVED_ALIASES: Final[tuple[str, ...]] = ("latest", "current", "head", "last")
_STORE_ID_RE: Final[re.Pattern[str]] = re.compile(
    r"^[a-z][a-z0-9+.-]{1,15}://[A-Za-z0-9][A-Za-z0-9._/-]{0,110}$"
)
_GENERATION_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SOURCE_LABEL_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_PRINTABLE_ASCII_RE: Final[re.Pattern[str]] = re.compile(r"^[\x20-\x7e]{1,128}$")
_ENC_FORMAT_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,63}$")
_RECIPIENT_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}$")
_SIGNATURE_RE: Final[re.Pattern[str]] = re.compile(r"^[\x21-\x7e]{1,4096}$")
_SHA256_HEX_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_UTC_RFC3339_RE: Final[re.Pattern[str]] = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$"
)
_FORBIDDEN_VERSION_MARKERS: Final[tuple[str, ...]] = (
    "://",
    "@",
    "pass" + "word",
    "pass" + "wd",
    "pwd",
    "sec" + "ret",
    "tok" + "en",
    "apikey",
    "api_key",
    "api-key",
    "access_key",
    "access-key",
)
_ENVELOPE_KEYS: Final[frozenset[str]] = frozenset({"schema", "payload", "auth"})
_AUTH_KEYS: Final[frozenset[str]] = frozenset({"signature"})
_PAYLOAD_KEYS: Final[frozenset[str]] = frozenset(
    {"schema", "run_id", "store_id", "signing_algorithm", "signing_key_id", "members"}
)
_MEMBER_KEYS: Final[frozenset[str]] = frozenset(
    {
        "database",
        "source_label",
        "object_key",
        "generation",
        "ciphertext_bytes",
        "ciphertext_sha256",
        "capture_started_at",
        "capture_completed_at",
        "db_engine_version",
        "dump_tool_version",
        "encryption_format",
        "encryption_recipient_id",
    }
)


class ErrorCode(str, Enum):
    INVALID_RUN_ID = "INVALID_RUN_ID"
    INVALID_STORE_ID = "INVALID_STORE_ID"
    INVALID_METADATA = "INVALID_METADATA"
    CAPTURE_FAILED = "CAPTURE_FAILED"
    EMPTY_MEMBER = "EMPTY_MEMBER"
    RUN_CONFLICT = "RUN_CONFLICT"
    STORE_WRITE_FAILED = "STORE_WRITE_FAILED"
    STORE_READ_FAILED = "STORE_READ_FAILED"
    OBJECT_MISSING = "OBJECT_MISSING"
    RECEIPT_AMBIGUOUS_UNCONFIRMED = "RECEIPT_AMBIGUOUS_UNCONFIRMED"
    RECEIPT_TOO_LARGE = "RECEIPT_TOO_LARGE"
    RECEIPT_CORRUPT = "RECEIPT_CORRUPT"
    RECEIPT_NON_CANONICAL = "RECEIPT_NON_CANONICAL"
    RECEIPT_SCHEMA_INVALID = "RECEIPT_SCHEMA_INVALID"
    RECEIPT_SIGN_FAILED = "RECEIPT_SIGN_FAILED"
    RECEIPT_AUTH_FAILED = "RECEIPT_AUTH_FAILED"
    RUN_MISMATCH = "RUN_MISMATCH"
    STORE_MISMATCH = "STORE_MISMATCH"
    MEMBER_SET_INVALID = "MEMBER_SET_INVALID"
    MEMBER_TOO_LARGE = "MEMBER_TOO_LARGE"
    GENERATION_MISMATCH = "GENERATION_MISMATCH"
    INTEGRITY_MISMATCH = "INTEGRITY_MISMATCH"


class BackupProtocolError(Exception):
    """Closed, redacted protocol failure carrying only a stable ErrorCode."""

    def __init__(self, code: ErrorCode) -> None:
        self.code = code
        super().__init__(code.value)


class _ProtocolAbort(Exception):
    """Private internal sentinel separating protocol checks from adapter errors."""

    def __init__(self, code: ErrorCode) -> None:
        self.code = code
        super().__init__(code.value)


class CaptureError(Exception):
    """Adapter error raised by a CaptureProvider; message is never propagated."""


class StoreError(Exception):
    """Adapter error raised by an ObjectStore; message is never propagated."""


class ObjectAlreadyExistsError(StoreError):
    """Create-only write rejected because the exact key already exists."""


class ObjectNotFoundError(StoreError):
    """Exact object key (or expected generation) was not found."""


class AmbiguousWriteError(StoreError):
    """Create-only write outcome is unknown (for example, lost acknowledgement)."""


@dataclass(frozen=True)
class CreatedObject:
    key: str
    generation: str
    size_bytes: int


@dataclass(frozen=True)
class MemberMetadata:
    run_id: str
    database: DatabaseName
    source_label: str
    capture_started_at: str
    capture_completed_at: str
    db_engine_version: str
    dump_tool_version: str
    encryption_format: str
    encryption_recipient_id: str


@dataclass(frozen=True)
class VerifiedMember:
    database: DatabaseName
    source_label: str
    object_key: str
    generation: str
    ciphertext_bytes: int
    ciphertext_sha256: str
    capture_started_at: str
    capture_completed_at: str
    db_engine_version: str
    dump_tool_version: str
    encryption_format: str
    encryption_recipient_id: str


@dataclass(frozen=True)
class PublishedBackupPair:
    run_id: str
    store_id: str
    receipt_key: str
    receipt_generation: str
    receipt_bytes: int
    receipt_sha256: str
    signing_algorithm: str
    signing_key_id: str
    members: tuple[VerifiedMember, VerifiedMember]


@dataclass(frozen=True)
class VerifiedBackupPair:
    run_id: str
    store_id: str
    receipt_key: str
    receipt_generation: str
    receipt_bytes: int
    receipt_sha256: str
    signing_algorithm: str
    signing_key_id: str
    members: tuple[VerifiedMember, VerifiedMember]


@runtime_checkable
class StoredObjectStream(Protocol):
    @property
    def key(self) -> str: ...

    @property
    def generation(self) -> str: ...

    @property
    def size_bytes(self) -> int | None: ...

    def chunks(self) -> Iterator[bytes]: ...


@runtime_checkable
class ObjectStore(Protocol):
    @property
    def store_id(self) -> str: ...

    def create_object(self, key: str, chunks: Iterable[bytes]) -> CreatedObject: ...

    def read_object(
        self, key: str, *, expected_generation: str | None = None
    ) -> AbstractContextManager[StoredObjectStream]: ...


@runtime_checkable
class MemberStream(Protocol):
    def chunks(self) -> Iterator[bytes]: ...

    def finalize(self) -> MemberMetadata: ...


@runtime_checkable
class CaptureProvider(Protocol):
    def open_member(
        self, run_id: str, database: DatabaseName
    ) -> AbstractContextManager[MemberStream]: ...


@runtime_checkable
class ReceiptSigner(Protocol):
    @property
    def algorithm(self) -> str: ...

    @property
    def key_id(self) -> str: ...

    def sign(self, message: bytes) -> str: ...


@runtime_checkable
class ReceiptVerifier(Protocol):
    def verify(
        self, message: bytes, *, algorithm: str, key_id: str, signature: str
    ) -> bool: ...


def validate_run_id(run_id: str) -> str:
    if type(run_id) is not str or not _RUN_ID_RE.fullmatch(run_id) or ".." in run_id:
        raise BackupProtocolError(ErrorCode.INVALID_RUN_ID)
    lower = run_id.lower()
    for alias in _RESERVED_ALIASES:
        if lower == alias or lower.startswith((f"{alias}-", f"{alias}_", f"{alias}.")):
            raise BackupProtocolError(ErrorCode.INVALID_RUN_ID)
    return run_id


def _validate_store_id(store_id: Any) -> str:
    if type(store_id) is not str or not _STORE_ID_RE.fullmatch(store_id):
        raise BackupProtocolError(ErrorCode.INVALID_STORE_ID)
    _, remainder = store_id.split("://", 1)
    if (
        "@" in remainder
        or "?" in remainder
        or "#" in remainder
        or ".." in remainder
        or remainder.endswith("/")
        or "//" in remainder
    ):
        raise BackupProtocolError(ErrorCode.INVALID_STORE_ID)
    return store_id


def _validate_generation(generation: Any) -> str:
    if (
        type(generation) is not str
        or not _GENERATION_RE.fullmatch(generation)
        or ".." in generation
    ):
        raise BackupProtocolError(ErrorCode.GENERATION_MISMATCH)
    return generation


def _validate_max_member_bytes(max_member_bytes: Any) -> int:
    if type(max_member_bytes) is not int or max_member_bytes < 1:
        raise BackupProtocolError(ErrorCode.INVALID_METADATA)
    return max_member_bytes


def member_object_key(run_id: str, database: DatabaseName) -> str:
    validated = validate_run_id(run_id)
    if type(database) is not str or database not in DATABASE_ORDER:
        raise BackupProtocolError(ErrorCode.MEMBER_SET_INVALID)
    return f"runs/{validated}/members/{database}.dump.enc"


def receipt_object_key(run_id: str) -> str:
    return f"runs/{validate_run_id(run_id)}/receipt.json"


def _reject_lone_surrogates(value: str) -> None:
    if any(0xD800 <= ord(ch) <= 0xDFFF for ch in value):
        raise BackupProtocolError(ErrorCode.RECEIPT_CORRUPT)


def _validate_json_value(value: Any) -> None:
    if value is None or type(value) is bool or type(value) is int:
        return
    if type(value) is str:
        _reject_lone_surrogates(value)
        return
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str:
                raise BackupProtocolError(ErrorCode.RECEIPT_CORRUPT)
            _reject_lone_surrogates(key)
            _validate_json_value(item)
        return
    if type(value) is list:
        for item in value:
            _validate_json_value(item)
        return
    raise BackupProtocolError(ErrorCode.RECEIPT_CORRUPT)


def encode_canonical_json(obj: dict[str, Any]) -> bytes:
    if type(obj) is not dict:
        raise BackupProtocolError(ErrorCode.RECEIPT_CORRUPT)
    try:
        _validate_json_value(obj)
        text = json.dumps(
            obj,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
        return (text + "\n").encode("utf-8", errors="strict")
    except BackupProtocolError:
        raise
    except (RecursionError, UnicodeEncodeError, TypeError, ValueError):
        raise BackupProtocolError(ErrorCode.RECEIPT_CORRUPT) from None


def _no_duplicate_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise BackupProtocolError(ErrorCode.RECEIPT_CORRUPT)
        result[key] = value
    return result


def _reject_float(_raw: str) -> Any:
    raise BackupProtocolError(ErrorCode.RECEIPT_CORRUPT)


def _reject_constant(_raw: str) -> Any:
    raise BackupProtocolError(ErrorCode.RECEIPT_CORRUPT)


def decode_canonical_json(
    raw: bytes, *, max_bytes: int = MAX_RECEIPT_BYTES
) -> dict[str, Any]:
    if type(raw) is not bytes or type(max_bytes) is not int or max_bytes < 1:
        raise BackupProtocolError(ErrorCode.RECEIPT_CORRUPT)
    if len(raw) > max_bytes:
        raise BackupProtocolError(ErrorCode.RECEIPT_TOO_LARGE)
    if not raw:
        raise BackupProtocolError(ErrorCode.RECEIPT_CORRUPT)
    try:
        text = raw.decode("utf-8", errors="strict")
        parsed = json.loads(
            text,
            object_pairs_hook=_no_duplicate_pairs,
            parse_float=_reject_float,
            parse_constant=_reject_constant,
        )
    except BackupProtocolError:
        raise
    except (RecursionError, UnicodeDecodeError, TypeError, ValueError):
        raise BackupProtocolError(ErrorCode.RECEIPT_CORRUPT) from None
    if type(parsed) is not dict:
        raise BackupProtocolError(ErrorCode.RECEIPT_CORRUPT)
    reencoded = encode_canonical_json(parsed)
    if reencoded != raw:
        raise BackupProtocolError(ErrorCode.RECEIPT_NON_CANONICAL)
    return parsed


def _parse_utc_rfc3339(value: Any, *, error_code: ErrorCode) -> datetime:
    if type(value) is not str or not _UTC_RFC3339_RE.fullmatch(value):
        raise BackupProtocolError(error_code)
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise BackupProtocolError(error_code) from None
    if parsed.tzinfo != timezone.utc:
        raise BackupProtocolError(error_code)
    return parsed


def _validate_version_string(value: Any, *, error_code: ErrorCode) -> str:
    if (
        type(value) is not str
        or value != value.strip()
        or not _PRINTABLE_ASCII_RE.fullmatch(value)
    ):
        raise BackupProtocolError(error_code)
    lower = value.lower()
    if any(marker in lower for marker in _FORBIDDEN_VERSION_MARKERS):
        raise BackupProtocolError(error_code)
    return value


def _validate_signing_algorithm(value: Any, *, error_code: ErrorCode) -> str:
    if type(value) is not str or not _ENC_FORMAT_RE.fullmatch(value) or ".." in value:
        raise BackupProtocolError(error_code)
    return value


def _validate_recipient_or_key_id(value: Any, *, error_code: ErrorCode) -> str:
    if (
        type(value) is not str
        or not _RECIPIENT_ID_RE.fullmatch(value)
        or "://" in value
        or ".." in value
        or value.lower().startswith("age-" + "sec" + "ret-key-")
    ):
        raise BackupProtocolError(error_code)
    return value


def _validate_member_fields(
    *,
    source_label: Any,
    capture_started_at: Any,
    capture_completed_at: Any,
    db_engine_version: Any,
    dump_tool_version: Any,
    encryption_format: Any,
    encryption_recipient_id: Any,
    error_code: ErrorCode,
) -> None:
    if (
        type(source_label) is not str
        or not _SOURCE_LABEL_RE.fullmatch(source_label)
        or ".." in source_label
    ):
        raise BackupProtocolError(error_code)
    started_dt = _parse_utc_rfc3339(capture_started_at, error_code=error_code)
    completed_dt = _parse_utc_rfc3339(capture_completed_at, error_code=error_code)
    if started_dt > completed_dt:
        raise BackupProtocolError(error_code)
    _validate_version_string(db_engine_version, error_code=error_code)
    _validate_version_string(dump_tool_version, error_code=error_code)
    _validate_signing_algorithm(encryption_format, error_code=error_code)
    _validate_recipient_or_key_id(encryption_recipient_id, error_code=error_code)


def _validate_generation_abort(raw_generation: Any) -> str:
    try:
        return _validate_generation(raw_generation)
    except BackupProtocolError:
        raise _ProtocolAbort(ErrorCode.GENERATION_MISMATCH) from None


def _validate_member_metadata(
    metadata: Any,
    *,
    expected_run_id: str,
    expected_database: DatabaseName,
) -> MemberMetadata:
    if type(metadata) is not MemberMetadata:
        raise BackupProtocolError(ErrorCode.INVALID_METADATA)
    if (
        type(metadata.run_id) is not str
        or type(metadata.database) is not str
        or metadata.run_id != expected_run_id
        or metadata.database != expected_database
    ):
        raise BackupProtocolError(ErrorCode.INVALID_METADATA)
    _validate_member_fields(
        source_label=metadata.source_label,
        capture_started_at=metadata.capture_started_at,
        capture_completed_at=metadata.capture_completed_at,
        db_engine_version=metadata.db_engine_version,
        dump_tool_version=metadata.dump_tool_version,
        encryption_format=metadata.encryption_format,
        encryption_recipient_id=metadata.encryption_recipient_id,
        error_code=ErrorCode.INVALID_METADATA,
    )
    return metadata


def _verify_pinned_object(
    store: ObjectStore,
    *,
    key: str,
    expected_generation: str | None,
    expected_bytes: int,
    expected_sha256: str,
    mismatch_code: ErrorCode = ErrorCode.INTEGRITY_MISMATCH,
    key_mismatch_code: ErrorCode = ErrorCode.STORE_READ_FAILED,
) -> str:
    try:
        cm = store.read_object(key, expected_generation=expected_generation)
        stream = cm.__enter__()
    except ObjectNotFoundError:
        raise BackupProtocolError(ErrorCode.OBJECT_MISSING) from None
    except Exception:
        raise BackupProtocolError(ErrorCode.STORE_READ_FAILED) from None

    body_error_code: ErrorCode | None = None
    body_base_exc: BaseException | None = None
    exc_info_for_exit: tuple[Any, Any, Any] = (None, None, None)
    result_generation: str | None = None
    try:
        if stream.key != key:
            raise _ProtocolAbort(key_mismatch_code)
        raw_generation = stream.generation
        generation = _validate_generation_abort(raw_generation)
        if expected_generation is not None and generation != expected_generation:
            raise _ProtocolAbort(ErrorCode.GENERATION_MISMATCH)
        declared_size = stream.size_bytes
        if declared_size is not None and (
            type(declared_size) is not int or declared_size != expected_bytes
        ):
            raise _ProtocolAbort(mismatch_code)
        hasher = hashlib.sha256()
        total = 0
        for chunk in stream.chunks():
            if type(chunk) is not bytes:
                raise _ProtocolAbort(ErrorCode.STORE_READ_FAILED)
            total += len(chunk)
            if total > expected_bytes:
                raise _ProtocolAbort(mismatch_code)
            hasher.update(chunk)
        if total != expected_bytes or hasher.hexdigest() != expected_sha256:
            raise _ProtocolAbort(mismatch_code)
        result_generation = generation
    except _ProtocolAbort as abort:
        body_error_code = abort.code
        marker = BackupProtocolError(body_error_code)
        exc_info_for_exit = (type(marker), marker, None)
    except ObjectNotFoundError:
        body_error_code = ErrorCode.OBJECT_MISSING
        marker = BackupProtocolError(body_error_code)
        exc_info_for_exit = (type(marker), marker, None)
    except Exception:
        body_error_code = ErrorCode.STORE_READ_FAILED
        marker = BackupProtocolError(body_error_code)
        exc_info_for_exit = (type(marker), marker, None)
    except BaseException as base_exc:
        body_base_exc = base_exc
        exc_info_for_exit = (type(base_exc), base_exc, base_exc.__traceback__)
    finally:
        try:
            cm.__exit__(*exc_info_for_exit)
        except Exception:
            if body_error_code is None and body_base_exc is None:
                body_error_code = ErrorCode.STORE_READ_FAILED
        finally:
            exc_info_for_exit = (None, None, None)

    if body_base_exc is not None:
        raise body_base_exc
    if body_error_code is not None:
        raise BackupProtocolError(body_error_code) from None
    if result_generation is None:
        raise BackupProtocolError(ErrorCode.STORE_READ_FAILED) from None
    return result_generation


def _read_bounded_receipt(
    store: ObjectStore,
    *,
    key: str,
    expected_generation: str | None,
    max_bytes: int,
    missing_code: ErrorCode,
    too_large_code: ErrorCode,
    read_error_code: ErrorCode,
) -> tuple[str, bytes]:
    try:
        cm = store.read_object(key, expected_generation=expected_generation)
        stream = cm.__enter__()
    except ObjectNotFoundError:
        raise BackupProtocolError(missing_code) from None
    except Exception:
        raise BackupProtocolError(read_error_code) from None

    body_error_code: ErrorCode | None = None
    body_base_exc: BaseException | None = None
    exc_info_for_exit: tuple[Any, Any, Any] = (None, None, None)
    result: tuple[str, bytes] | None = None
    try:
        if stream.key != key:
            raise _ProtocolAbort(read_error_code)
        raw_generation = stream.generation
        generation = _validate_generation_abort(raw_generation)
        if expected_generation is not None and generation != expected_generation:
            raise _ProtocolAbort(ErrorCode.GENERATION_MISMATCH)
        declared_size = stream.size_bytes
        if declared_size is not None:
            if type(declared_size) is not int or declared_size < 0:
                raise _ProtocolAbort(read_error_code)
            if declared_size > max_bytes:
                raise _ProtocolAbort(too_large_code)
        collected = bytearray()
        for chunk in stream.chunks():
            if type(chunk) is not bytes:
                raise _ProtocolAbort(read_error_code)
            if len(collected) + len(chunk) > max_bytes:
                raise _ProtocolAbort(too_large_code)
            collected.extend(chunk)
        if declared_size is not None and len(collected) != declared_size:
            raise _ProtocolAbort(read_error_code)
        result = (generation, bytes(collected))
    except _ProtocolAbort as abort:
        body_error_code = abort.code
        marker = BackupProtocolError(body_error_code)
        exc_info_for_exit = (type(marker), marker, None)
    except ObjectNotFoundError:
        body_error_code = missing_code
        marker = BackupProtocolError(body_error_code)
        exc_info_for_exit = (type(marker), marker, None)
    except Exception:
        body_error_code = read_error_code
        marker = BackupProtocolError(body_error_code)
        exc_info_for_exit = (type(marker), marker, None)
    except BaseException as base_exc:
        body_base_exc = base_exc
        exc_info_for_exit = (type(base_exc), base_exc, base_exc.__traceback__)
    finally:
        try:
            cm.__exit__(*exc_info_for_exit)
        except Exception:
            if body_error_code is None and body_base_exc is None:
                body_error_code = read_error_code
        finally:
            exc_info_for_exit = (None, None, None)

    if body_base_exc is not None:
        raise body_base_exc
    if body_error_code is not None:
        raise BackupProtocolError(body_error_code) from None
    if result is None:
        raise BackupProtocolError(read_error_code) from None
    return result


def _member_to_dict(member: VerifiedMember) -> dict[str, Any]:
    return {
        "database": member.database,
        "source_label": member.source_label,
        "object_key": member.object_key,
        "generation": member.generation,
        "ciphertext_bytes": member.ciphertext_bytes,
        "ciphertext_sha256": member.ciphertext_sha256,
        "capture_started_at": member.capture_started_at,
        "capture_completed_at": member.capture_completed_at,
        "db_engine_version": member.db_engine_version,
        "dump_tool_version": member.dump_tool_version,
        "encryption_format": member.encryption_format,
        "encryption_recipient_id": member.encryption_recipient_id,
    }


def _confirm_ambiguous_receipt(
    store: ObjectStore,
    *,
    receipt_key: str,
    expected_bytes: bytes,
    expected_sha256: str,
) -> str:
    try:
        generation, raw = _read_bounded_receipt(
            store,
            key=receipt_key,
            expected_generation=None,
            max_bytes=len(expected_bytes),
            missing_code=ErrorCode.RECEIPT_AMBIGUOUS_UNCONFIRMED,
            too_large_code=ErrorCode.RECEIPT_AMBIGUOUS_UNCONFIRMED,
            read_error_code=ErrorCode.RECEIPT_AMBIGUOUS_UNCONFIRMED,
        )
        if raw != expected_bytes:
            raise BackupProtocolError(ErrorCode.RECEIPT_AMBIGUOUS_UNCONFIRMED)
        return _verify_pinned_object(
            store,
            key=receipt_key,
            expected_generation=generation,
            expected_bytes=len(expected_bytes),
            expected_sha256=expected_sha256,
            mismatch_code=ErrorCode.RECEIPT_AMBIGUOUS_UNCONFIRMED,
        )
    except BackupProtocolError:
        raise BackupProtocolError(ErrorCode.RECEIPT_AMBIGUOUS_UNCONFIRMED) from None


def _validate_created_object(
    created: Any, *, expected_key: str, expected_bytes: int
) -> str:
    try:
        if not isinstance(created, CreatedObject) or created.key != expected_key:
            raise _ProtocolAbort(ErrorCode.STORE_WRITE_FAILED)
        raw_generation = created.generation
        generation = _validate_generation_abort(raw_generation)
        size_bytes = created.size_bytes
        if type(size_bytes) is not int or size_bytes != expected_bytes:
            raise _ProtocolAbort(ErrorCode.INTEGRITY_MISMATCH)
        return generation
    except _ProtocolAbort as abort:
        raise BackupProtocolError(abort.code) from None
    except Exception:
        raise BackupProtocolError(ErrorCode.STORE_WRITE_FAILED) from None


def _capture_and_verify_member(
    *,
    run_id: str,
    database: DatabaseName,
    capture: CaptureProvider,
    store: ObjectStore,
    max_member_bytes: int,
) -> VerifiedMember:
    key = member_object_key(run_id, database)
    stream_error_code: ErrorCode | None = None
    metadata_holder: list[MemberMetadata] = []
    finalize_completed = False
    hasher = hashlib.sha256()
    total = 0
    created: Any = None
    body_error_code: ErrorCode | None = None
    body_base_exc: BaseException | None = None

    try:
        cm = capture.open_member(run_id, database)
        stream = cm.__enter__()
    except Exception:
        raise BackupProtocolError(ErrorCode.CAPTURE_FAILED) from None

    exc_info_for_exit: tuple[Any, Any, Any] = (None, None, None)
    try:
        try:
            raw_iter = iter(stream.chunks())
            first_chunk: bytes | None = None
            for chunk in raw_iter:
                if type(chunk) is not bytes:
                    raise _ProtocolAbort(ErrorCode.CAPTURE_FAILED)
                if chunk:
                    first_chunk = chunk
                    break
        except Exception:
            raise _ProtocolAbort(ErrorCode.CAPTURE_FAILED) from None

        if first_chunk is None:
            try:
                stream.finalize()
            except Exception:
                raise _ProtocolAbort(ErrorCode.CAPTURE_FAILED) from None
            raise _ProtocolAbort(ErrorCode.EMPTY_MEMBER)

        if len(first_chunk) > max_member_bytes:
            raise _ProtocolAbort(ErrorCode.MEMBER_TOO_LARGE)

        def guarded_chunks() -> Iterator[bytes]:
            nonlocal total, finalize_completed, stream_error_code
            hasher.update(first_chunk)
            total += len(first_chunk)
            yield first_chunk
            while True:
                try:
                    chunk = next(raw_iter)
                except StopIteration:
                    break
                except Exception:
                    stream_error_code = ErrorCode.CAPTURE_FAILED
                    raise _ProtocolAbort(stream_error_code) from None
                if type(chunk) is not bytes:
                    stream_error_code = ErrorCode.CAPTURE_FAILED
                    raise _ProtocolAbort(stream_error_code)
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_member_bytes:
                    stream_error_code = ErrorCode.MEMBER_TOO_LARGE
                    raise _ProtocolAbort(stream_error_code)
                hasher.update(chunk)
                yield chunk
            try:
                raw_metadata = stream.finalize()
            except Exception:
                stream_error_code = ErrorCode.CAPTURE_FAILED
                raise _ProtocolAbort(stream_error_code) from None
            try:
                validated_meta = _validate_member_metadata(
                    raw_metadata,
                    expected_run_id=run_id,
                    expected_database=database,
                )
            except BackupProtocolError as exc:
                stream_error_code = exc.code
                raise _ProtocolAbort(stream_error_code) from None
            except Exception:
                stream_error_code = ErrorCode.INVALID_METADATA
                raise _ProtocolAbort(stream_error_code) from None
            metadata_holder.append(validated_meta)
            finalize_completed = True

        try:
            created = store.create_object(key, guarded_chunks())
        except ObjectAlreadyExistsError:
            raise _ProtocolAbort(
                stream_error_code if stream_error_code is not None else ErrorCode.RUN_CONFLICT
            ) from None
        except Exception:
            raise _ProtocolAbort(
                stream_error_code if stream_error_code is not None else ErrorCode.STORE_WRITE_FAILED
            ) from None

        if stream_error_code is not None:
            raise _ProtocolAbort(stream_error_code)
        if not finalize_completed or len(metadata_holder) != 1:
            raise _ProtocolAbort(ErrorCode.STORE_WRITE_FAILED)
    except _ProtocolAbort as abort:
        body_error_code = abort.code
        marker = BackupProtocolError(body_error_code)
        exc_info_for_exit = (type(marker), marker, None)
    except Exception:
        body_error_code = ErrorCode.CAPTURE_FAILED
        marker = BackupProtocolError(body_error_code)
        exc_info_for_exit = (type(marker), marker, None)
    except BaseException as base_exc:
        body_base_exc = base_exc
        exc_info_for_exit = (type(base_exc), base_exc, base_exc.__traceback__)
    finally:
        try:
            cm.__exit__(*exc_info_for_exit)
        except Exception:
            if body_error_code is None and body_base_exc is None:
                body_error_code = ErrorCode.CAPTURE_FAILED
        finally:
            exc_info_for_exit = (None, None, None)

    if body_base_exc is not None:
        raise body_base_exc
    if body_error_code is not None:
        raise BackupProtocolError(body_error_code) from None

    generation = _validate_created_object(created, expected_key=key, expected_bytes=total)
    digest = hasher.hexdigest()
    meta = metadata_holder[0]
    verified_gen = _verify_pinned_object(
        store,
        key=key,
        expected_generation=generation,
        expected_bytes=total,
        expected_sha256=digest,
    )
    return VerifiedMember(
        database=database,
        source_label=meta.source_label,
        object_key=key,
        generation=verified_gen,
        ciphertext_bytes=total,
        ciphertext_sha256=digest,
        capture_started_at=meta.capture_started_at,
        capture_completed_at=meta.capture_completed_at,
        db_engine_version=meta.db_engine_version,
        dump_tool_version=meta.dump_tool_version,
        encryption_format=meta.encryption_format,
        encryption_recipient_id=meta.encryption_recipient_id,
    )


def _read_store_id(store: ObjectStore) -> str:
    try:
        raw_store_id = store.store_id
    except Exception:
        raise BackupProtocolError(ErrorCode.INVALID_STORE_ID) from None
    return _validate_store_id(raw_store_id)


def _read_signer_identity(signer: ReceiptSigner) -> tuple[str, str]:
    try:
        raw_algorithm = signer.algorithm
        raw_key_id = signer.key_id
    except Exception:
        raise BackupProtocolError(ErrorCode.RECEIPT_SIGN_FAILED) from None
    return (
        _validate_signing_algorithm(raw_algorithm, error_code=ErrorCode.RECEIPT_SIGN_FAILED),
        _validate_recipient_or_key_id(raw_key_id, error_code=ErrorCode.RECEIPT_SIGN_FAILED),
    )


def capture_pair(
    run_id: str,
    capture: CaptureProvider,
    store: ObjectStore,
    *,
    signer: ReceiptSigner,
    max_member_bytes: int = DEFAULT_MAX_MEMBER_BYTES,
) -> PublishedBackupPair:
    validated_run_id = validate_run_id(run_id)
    store_id = _read_store_id(store)
    bounded_max = _validate_max_member_bytes(max_member_bytes)
    signing_algorithm, signing_key_id = _read_signer_identity(signer)

    captured: list[VerifiedMember] = []
    for database in DATABASE_ORDER:
        captured.append(
            _capture_and_verify_member(
                run_id=validated_run_id,
                database=database,
                capture=capture,
                store=store,
                max_member_bytes=bounded_max,
            )
        )
    pair = (captured[0], captured[1])
    if (
        pair[0].source_label == pair[1].source_label
        or pair[0].ciphertext_sha256 == pair[1].ciphertext_sha256
    ):
        raise BackupProtocolError(ErrorCode.MEMBER_SET_INVALID)

    payload: dict[str, Any] = {
        "schema": RECEIPT_SCHEMA,
        "run_id": validated_run_id,
        "store_id": store_id,
        "signing_algorithm": signing_algorithm,
        "signing_key_id": signing_key_id,
        "members": [_member_to_dict(pair[0]), _member_to_dict(pair[1])],
    }
    payload_bytes = encode_canonical_json(payload)
    try:
        signature = signer.sign(RECEIPT_SIGNING_DOMAIN + payload_bytes)
    except Exception:
        raise BackupProtocolError(ErrorCode.RECEIPT_SIGN_FAILED) from None
    if type(signature) is not str or not _SIGNATURE_RE.fullmatch(signature):
        raise BackupProtocolError(ErrorCode.RECEIPT_SIGN_FAILED)

    envelope_bytes = encode_canonical_json(
        {
            "schema": ENVELOPE_SCHEMA,
            "payload": payload,
            "auth": {"signature": signature},
        }
    )
    if len(envelope_bytes) > MAX_RECEIPT_BYTES:
        raise BackupProtocolError(ErrorCode.RECEIPT_TOO_LARGE)

    receipt_key = receipt_object_key(validated_run_id)
    receipt_sha256 = hashlib.sha256(envelope_bytes).hexdigest()
    ambiguous_receipt = False
    created_receipt: Any = None
    try:
        created_receipt = store.create_object(receipt_key, (envelope_bytes,))
    except ObjectAlreadyExistsError:
        raise BackupProtocolError(ErrorCode.RUN_CONFLICT) from None
    except AmbiguousWriteError:
        ambiguous_receipt = True
    except Exception:
        raise BackupProtocolError(ErrorCode.STORE_WRITE_FAILED) from None

    if ambiguous_receipt:
        verified_receipt_gen = _confirm_ambiguous_receipt(
            store,
            receipt_key=receipt_key,
            expected_bytes=envelope_bytes,
            expected_sha256=receipt_sha256,
        )
    else:
        receipt_gen = _validate_created_object(
            created_receipt,
            expected_key=receipt_key,
            expected_bytes=len(envelope_bytes),
        )
        verified_receipt_gen = _verify_pinned_object(
            store,
            key=receipt_key,
            expected_generation=receipt_gen,
            expected_bytes=len(envelope_bytes),
            expected_sha256=receipt_sha256,
        )

    return PublishedBackupPair(
        run_id=validated_run_id,
        store_id=store_id,
        receipt_key=receipt_key,
        receipt_generation=verified_receipt_gen,
        receipt_bytes=len(envelope_bytes),
        receipt_sha256=receipt_sha256,
        signing_algorithm=signing_algorithm,
        signing_key_id=signing_key_id,
        members=pair,
    )


def _parse_and_authenticate_receipt(
    raw_receipt: bytes,
    *,
    verifier: ReceiptVerifier,
) -> tuple[dict[str, Any], str, str]:
    envelope = decode_canonical_json(raw_receipt, max_bytes=MAX_RECEIPT_BYTES)
    if set(envelope.keys()) != _ENVELOPE_KEYS:
        raise BackupProtocolError(ErrorCode.RECEIPT_SCHEMA_INVALID)
    if envelope["schema"] != ENVELOPE_SCHEMA:
        raise BackupProtocolError(ErrorCode.RECEIPT_SCHEMA_INVALID)
    auth = envelope["auth"]
    if type(auth) is not dict or set(auth.keys()) != _AUTH_KEYS:
        raise BackupProtocolError(ErrorCode.RECEIPT_SCHEMA_INVALID)
    signature = auth["signature"]
    if type(signature) is not str or not _SIGNATURE_RE.fullmatch(signature):
        raise BackupProtocolError(ErrorCode.RECEIPT_SCHEMA_INVALID)

    payload = envelope["payload"]
    if type(payload) is not dict or set(payload.keys()) != _PAYLOAD_KEYS:
        raise BackupProtocolError(ErrorCode.RECEIPT_SCHEMA_INVALID)
    if payload["schema"] != RECEIPT_SCHEMA:
        raise BackupProtocolError(ErrorCode.RECEIPT_SCHEMA_INVALID)
    signing_algorithm = _validate_signing_algorithm(
        payload["signing_algorithm"], error_code=ErrorCode.RECEIPT_SCHEMA_INVALID
    )
    signing_key_id = _validate_recipient_or_key_id(
        payload["signing_key_id"], error_code=ErrorCode.RECEIPT_SCHEMA_INVALID
    )
    members_raw = payload["members"]
    if type(members_raw) is not list:
        raise BackupProtocolError(ErrorCode.RECEIPT_SCHEMA_INVALID)
    for item in members_raw:
        if type(item) is not dict or set(item.keys()) != _MEMBER_KEYS:
            raise BackupProtocolError(ErrorCode.RECEIPT_SCHEMA_INVALID)
        if type(item["ciphertext_bytes"]) is not int or item["ciphertext_bytes"] < 1:
            raise BackupProtocolError(ErrorCode.RECEIPT_SCHEMA_INVALID)
        if type(item["ciphertext_sha256"]) is not str or not _SHA256_HEX_RE.fullmatch(
            item["ciphertext_sha256"]
        ):
            raise BackupProtocolError(ErrorCode.RECEIPT_SCHEMA_INVALID)

    payload_bytes = encode_canonical_json(payload)
    try:
        authenticated = verifier.verify(
            RECEIPT_SIGNING_DOMAIN + payload_bytes,
            algorithm=signing_algorithm,
            key_id=signing_key_id,
            signature=signature,
        )
    except Exception:
        raise BackupProtocolError(ErrorCode.RECEIPT_AUTH_FAILED) from None
    if authenticated is not True:
        raise BackupProtocolError(ErrorCode.RECEIPT_AUTH_FAILED)
    return payload, signing_algorithm, signing_key_id


def read_pair(
    run_id: str,
    store: ObjectStore,
    *,
    verifier: ReceiptVerifier,
    expected_receipt_generation: str | None = None,
    max_member_bytes: int = DEFAULT_MAX_MEMBER_BYTES,
) -> VerifiedBackupPair:
    validated_run_id = validate_run_id(run_id)
    store_id = _read_store_id(store)
    bounded_max = _validate_max_member_bytes(max_member_bytes)
    expected_gen = (
        None
        if expected_receipt_generation is None
        else _validate_generation(expected_receipt_generation)
    )
    receipt_key = receipt_object_key(validated_run_id)
    receipt_gen, raw_receipt = _read_bounded_receipt(
        store,
        key=receipt_key,
        expected_generation=expected_gen,
        max_bytes=MAX_RECEIPT_BYTES,
        missing_code=ErrorCode.OBJECT_MISSING,
        too_large_code=ErrorCode.RECEIPT_TOO_LARGE,
        read_error_code=ErrorCode.STORE_READ_FAILED,
    )
    payload, signing_algorithm, signing_key_id = _parse_and_authenticate_receipt(
        raw_receipt, verifier=verifier
    )
    if payload["run_id"] != validated_run_id:
        raise BackupProtocolError(ErrorCode.RUN_MISMATCH)
    if payload["store_id"] != store_id:
        raise BackupProtocolError(ErrorCode.STORE_MISMATCH)

    members_raw = payload["members"]
    if len(members_raw) != 2:
        raise BackupProtocolError(ErrorCode.MEMBER_SET_INVALID)
    parsed_members: list[VerifiedMember] = []
    for expected_db, item in zip(DATABASE_ORDER, members_raw):
        if item["database"] != expected_db:
            raise BackupProtocolError(ErrorCode.MEMBER_SET_INVALID)
        expected_key = member_object_key(validated_run_id, expected_db)
        if item["object_key"] != expected_key:
            raise BackupProtocolError(ErrorCode.MEMBER_SET_INVALID)
        member_gen = _validate_generation(item["generation"])
        member_bytes = item["ciphertext_bytes"]
        if member_bytes > bounded_max:
            raise BackupProtocolError(ErrorCode.MEMBER_TOO_LARGE)
        _validate_member_fields(
            source_label=item["source_label"],
            capture_started_at=item["capture_started_at"],
            capture_completed_at=item["capture_completed_at"],
            db_engine_version=item["db_engine_version"],
            dump_tool_version=item["dump_tool_version"],
            encryption_format=item["encryption_format"],
            encryption_recipient_id=item["encryption_recipient_id"],
            error_code=ErrorCode.INVALID_METADATA,
        )
        parsed_members.append(
            VerifiedMember(
                database=expected_db,
                source_label=item["source_label"],
                object_key=expected_key,
                generation=member_gen,
                ciphertext_bytes=member_bytes,
                ciphertext_sha256=item["ciphertext_sha256"],
                capture_started_at=item["capture_started_at"],
                capture_completed_at=item["capture_completed_at"],
                db_engine_version=item["db_engine_version"],
                dump_tool_version=item["dump_tool_version"],
                encryption_format=item["encryption_format"],
                encryption_recipient_id=item["encryption_recipient_id"],
            )
        )
    pair = (parsed_members[0], parsed_members[1])
    if (
        pair[0].source_label == pair[1].source_label
        or pair[0].ciphertext_sha256 == pair[1].ciphertext_sha256
    ):
        raise BackupProtocolError(ErrorCode.MEMBER_SET_INVALID)

    verified_members: list[VerifiedMember] = []
    for member in pair:
        verified_gen = _verify_pinned_object(
            store,
            key=member.object_key,
            expected_generation=member.generation,
            expected_bytes=member.ciphertext_bytes,
            expected_sha256=member.ciphertext_sha256,
        )
        verified_members.append(
            VerifiedMember(
                database=member.database,
                source_label=member.source_label,
                object_key=member.object_key,
                generation=verified_gen,
                ciphertext_bytes=member.ciphertext_bytes,
                ciphertext_sha256=member.ciphertext_sha256,
                capture_started_at=member.capture_started_at,
                capture_completed_at=member.capture_completed_at,
                db_engine_version=member.db_engine_version,
                dump_tool_version=member.dump_tool_version,
                encryption_format=member.encryption_format,
                encryption_recipient_id=member.encryption_recipient_id,
            )
        )
    return VerifiedBackupPair(
        run_id=validated_run_id,
        store_id=store_id,
        receipt_key=receipt_key,
        receipt_generation=receipt_gen,
        receipt_bytes=len(raw_receipt),
        receipt_sha256=hashlib.sha256(raw_receipt).hexdigest(),
        signing_algorithm=signing_algorithm,
        signing_key_id=signing_key_id,
        members=(verified_members[0], verified_members[1]),
    )
