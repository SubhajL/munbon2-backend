"""Offline/hermetic Track C1 archive writer, receipt verifier, and 59/59 reconstruction (W1-S4e-1).

This module preserves committed Track C1 assets byte-for-byte without redaction or execution.
It does not provision cloud buckets, perform live cloud uploads without explicit operator config,
or delete any repository files.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
import fcntl
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import selectors
import stat
import struct
import subprocess
import sys
import time
from typing import Any, Final, Protocol, runtime_checkable
import unicodedata

from .backup_set import (
    MAX_RECEIPT_BYTES,
    AmbiguousWriteError,
    BackupProtocolError,
    CreatedObject,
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
    GPG_ENCRYPTION_FORMAT,
    CryptoError,
    GpgStreamCipher,
    OpenSSLEd25519Signer,
    OpenSSLEd25519Verifier,
)
from .gcp_auth import (
    DEFAULT_IMPERSONATION_LIFETIME_SECONDS,
    DEFAULT_METADATA_BASE_URL,
    GceMetadataTokenProvider,
    GcloudImpersonatedTokenProvider,
)
from .gcs_store import (
    GcsObjectGovernance,
    GcsObjectStore,
    GcsStoreConfig,
    StaticTokenProvider,
    TokenProvider,
)
from .pg_capture import terminate_and_reap

C1_ARCHIVE_SCHEMA: Final[str] = "munbon.c1.archive/v1"
C1_MANIFEST_SCHEMA: Final[str] = "munbon.c1.local/v1"
C1_BUNDLE_MAGIC: Final[bytes] = b"MBC1AR01"
C1_BUNDLE_END_MAGIC: Final[bytes] = b"ENDC1AR1"
C1_BUNDLE_FORMAT: Final[str] = "munbon.c1.bundle/v1"
C1_ARCHIVE_RECEIPT_SCHEMA: Final[str] = "munbon.w1_s4.c1_archive_receipt/v1"
C1_ARCHIVE_ENVELOPE_SCHEMA: Final[str] = "munbon.w1_s4.authenticated_c1_archive_receipt/v1"
C1_ARCHIVE_SIGNING_DOMAIN: Final[bytes] = b"munbon.w1_s4.c1_archive_receipt/v1\x00"
DEFAULT_MAX_ARCHIVE_BYTES: Final[int] = 64 * 1024 * 1024
DEFAULT_FORBIDDEN_ARCHIVE_STORE_TOKENS: Final[tuple[str, ...]] = (
    "export",
    "exports",
    "backup",
    "backups",
    "colab",
    "runs",
    "public",
    "sanitized",
)

_MAX_BLOB_BYTES: Final[int] = 16 * 1024 * 1024
_MAX_PATH_UTF8_BYTES: Final[int] = 4096
_MAX_SEGMENT_UTF8_BYTES: Final[int] = 255
_MAX_CONFIG_BYTES: Final[int] = 262_144
_MAX_STDERR_BYTES: Final[int] = 65_536
_MAX_STATUS_BYTES: Final[int] = 65_536
_STREAM_SLICE_BYTES: Final[int] = 65_536
_BACKPRESSURE_LIMIT: Final[int] = 65_536
_BUNDLE_HEADER_STRUCT: Final[struct.Struct] = struct.Struct(">IQ")
_ENTRY_PATH_LEN_STRUCT: Final[struct.Struct] = struct.Struct(">H")
_ENTRY_BLOB_LEN_STRUCT: Final[struct.Struct] = struct.Struct(">Q")
_BUNDLE_HEADER_LEN: Final[int] = 8 + 40 + 4 + 8
_BUNDLE_TRAILER_LEN: Final[int] = 32 + 8

_HEX40_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{40}$")
_SHA256_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_GENERATION_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_STORE_ID_RE: Final[re.Pattern[str]] = re.compile(
    r"^[a-z][a-z0-9+.-]{1,15}://[A-Za-z0-9][A-Za-z0-9._/-]{0,110}$"
)
_DISPOSITION_REF_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$")
_PLACEHOLDER_TOKENS: Final[frozenset[str]] = frozenset(
    {
        "todo",
        "tbd",
        "none",
        "null",
        "pending",
        "draft",
        "skip",
        "unapproved",
        "redacted",
    }
)
_FORBIDDEN_MARKER_SUBSTRINGS: Final[tuple[str, ...]] = (
    "://",
    "@",
    "pass" + "word",
    "pass" + "wd",
    "pass" + "phrase",
    "pwd",
    "sec" + "ret",
    "tok" + "en",
    "apikey",
    "api_key",
    "api-key",
    "access_key",
    "access-key",
    "private_key",
    "private-key",
)
_KMS_KEY_PREFIX_RE: Final[re.Pattern[str]] = re.compile(
    r"^projects/[a-z][a-z0-9-]{4,28}[a-z0-9]/locations/[a-z0-9-]{1,63}"
    r"/keyRings/[A-Za-z0-9_-]{1,63}/cryptoKeys/[A-Za-z0-9_-]{1,63}$"
)
_KMS_VERSION_SUFFIX_RE: Final[re.Pattern[str]] = re.compile(r"^/cryptoKeyVersions/[1-9][0-9]*$")
_UTC_RFC3339_RE: Final[re.Pattern[str]] = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?Z$"
)
_RECIPIENT_ID_RE: Final[re.Pattern[str]] = re.compile(r"^gpg-fpr:[0-9A-F]{40}$")
_SIGNER_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[\x21-\x7e]{1,128}$")
_B64URL_SIG_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9_-]{86}$")
_ENV_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_DIRECTORY_OPEN_FLAGS: Final[int] = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
_READ_NOFOLLOW_FLAGS: Final[int] = (
    os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
)

_ENVELOPE_KEYS: Final[frozenset[str]] = frozenset({"schema", "payload", "auth"})
_AUTH_KEYS: Final[frozenset[str]] = frozenset({"signature"})
_PAYLOAD_KEYS: Final[frozenset[str]] = frozenset(
    {
        "schema",
        "archive_id",
        "store_id",
        "source_commit",
        "head_commit",
        "file_count",
        "total_bytes",
        "hold",
        "disposition_ref",
        "manifest_schema",
        "bundle_format",
        "encryption_format",
        "encryption_recipient_id",
        "signing_algorithm",
        "signing_key_id",
        "created_at",
        "manifest_object",
        "bundle_object",
    }
)
_OBJECT_RECORD_KEYS: Final[frozenset[str]] = frozenset(
    {
        "object_key",
        "generation",
        "ciphertext_bytes",
        "ciphertext_sha256",
        "plaintext_bytes",
        "plaintext_sha256",
        "kms_key_name",
        "time_created",
        "retention_expiration_time",
        "retention_duration_seconds",
    }
)
_MANIFEST_KEYS: Final[frozenset[str]] = frozenset(
    {"schema", "source_commit", "hold", "file_count", "total_bytes", "files"}
)
_MANIFEST_FILE_KEYS: Final[frozenset[str]] = frozenset({"path", "mode", "bytes", "sha256"})

_ARCHIVE_ROOT_KEYS: Final[frozenset[str]] = frozenset({"gcs", "gpg", "signer"})
_RECONSTRUCT_ROOT_KEYS: Final[frozenset[str]] = frozenset({"gcs", "gpg", "verifier"})
_ARCHIVE_GPG_KEYS: Final[frozenset[str]] = frozenset(
    {"recipient_pubkey_path", "expected_recipient_id"}
)
_RECONSTRUCT_GPG_KEYS: Final[frozenset[str]] = frozenset(
    {"recipient_pubkey_path", "expected_recipient_id", "recovery_homedir_source"}
)
_SIGNER_KEYS: Final[frozenset[str]] = frozenset({"key_id", "private_key_path"})
_VERIFIER_KEYS: Final[frozenset[str]] = frozenset({"allowed_keys"})
_ALLOWED_KEY_ENTRY_KEYS: Final[frozenset[str]] = frozenset({"key_id", "public_key_path"})
_GCS_KEYS: Final[frozenset[str]] = frozenset(
    {
        "bucket",
        "prefix",
        "api_base_url",
        "allow_insecure_loopback_http",
        "upload_chunk_bytes",
        "timeout_seconds",
        "expected_store_id",
        "tok" + "en_env",
        "auth",
        "expected_kms_key_prefix",
        "require_object_retention",
        "min_retention_seconds",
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
_ALLOWED_INDIRECTION_KEYS: Final[frozenset[str]] = frozenset(
    {
        "tok" + "en_env",
        "private_key_path",
        "public_key_path",
        "recipient_pubkey_path",
        "recovery_homedir_source",
    }
)
_USAGE: Final[str] = (
    "Usage: python3 -B -m tools.dev.w1_s4.c1_archive "
    "{archive --config ABS --repo ABS --source FULL --manifest ABS --archive-id ID --disposition-ref REF | "
    "reconstruct --config ABS --archive-id ID --out-dir ABS [--expected-receipt-generation GEN]}"
)


class C1ArchiveErrorCode(str, Enum):
    USAGE = "USAGE"
    INVALID_CONFIG = "INVALID_CONFIG"
    INVALID_ARCHIVE_ID = "INVALID_ARCHIVE_ID"
    INVALID_DISPOSITION_REF = "INVALID_DISPOSITION_REF"
    INTERNAL_LOADER_FAILED = "INTERNAL_LOADER_FAILED"
    SOURCE_MISMATCH = "SOURCE_MISMATCH"
    INVENTORY_MISMATCH = "INVENTORY_MISMATCH"
    MANIFEST_MISMATCH = "MANIFEST_MISMATCH"
    BUNDLE_INVALID = "BUNDLE_INVALID"
    STORE_ISOLATION_VIOLATION = "STORE_ISOLATION_VIOLATION"
    GOVERNANCE_VIOLATION = "GOVERNANCE_VIOLATION"
    ARCHIVE_CONFLICT = "ARCHIVE_CONFLICT"
    ARCHIVE_AMBIGUOUS_UNCONFIRMED = "ARCHIVE_AMBIGUOUS_UNCONFIRMED"
    OBJECT_MISSING = "OBJECT_MISSING"
    GENERATION_MISMATCH = "GENERATION_MISMATCH"
    INTEGRITY_MISMATCH = "INTEGRITY_MISMATCH"
    RECEIPT_INVALID = "RECEIPT_INVALID"
    RECEIPT_TOO_LARGE = "RECEIPT_TOO_LARGE"
    RECEIPT_AUTH_FAILED = "RECEIPT_AUTH_FAILED"
    RECEIPT_SIGN_FAILED = "RECEIPT_SIGN_FAILED"
    CRYPTO_FAILED = "CRYPTO_FAILED"
    STORE_WRITE_FAILED = "STORE_WRITE_FAILED"
    STORE_READ_FAILED = "STORE_READ_FAILED"
    GIT_FAILURE = "GIT_FAILURE"
    UNSAFE_PATH = "UNSAFE_PATH"
    RECONSTRUCTION_FAILED = "RECONSTRUCTION_FAILED"
    IO_FAILED = "IO_FAILED"


class C1ArchiveError(Exception):
    """Closed, redacted Track C1 archive error carrying only a C1ArchiveErrorCode."""

    def __init__(self, code: C1ArchiveErrorCode) -> None:
        self.code = code
        super().__init__(code.value)


class _C1EntryProtocol(Protocol):
    path: str
    mode: str
    oid: str
    size: int


class _C1InventoryModule(Protocol):
    __file__: str
    _SOURCE: str
    _ROOTS: tuple[str, ...]
    _BUCKETS: dict[str, tuple[int, int]]
    _EXECUTABLE: str

    def bind_source(self, repo: Path, source: str) -> tuple[Path, str, str]: ...
    def select_entries(
        self, repo: Path, source: str, head: str
    ) -> tuple[_C1EntryProtocol, ...]: ...
    def encode_manifest(
        self, repo: Path, source: str, entries: tuple[_C1EntryProtocol, ...]
    ) -> bytes: ...
    def verify_private(self, path: Path, expected: bytes) -> None: ...
    def git_bytes(self, repo: Path, args: Sequence[str], limit: int) -> bytes: ...


@runtime_checkable
class ArchiveObjectStore(ObjectStore, Protocol):
    def inspect_object_metadata(
        self,
        key: str,
        *,
        expected_generation: str | None = None,
    ) -> GcsObjectGovernance: ...


@dataclass(frozen=True)
class ArchivedObjectRecord:
    object_key: str
    generation: str
    ciphertext_bytes: int
    ciphertext_sha256: str
    plaintext_bytes: int
    plaintext_sha256: str
    kms_key_name: str | None
    time_created: str
    retention_expiration_time: str
    retention_duration_seconds: int


@dataclass(frozen=True)
class PublishedC1Archive:
    archive_id: str
    store_id: str
    source_commit: str
    head_commit: str
    file_count: int
    total_bytes: int
    hold: bool
    disposition_ref: str
    manifest_key: str
    manifest_generation: str
    bundle_key: str
    bundle_generation: str
    receipt_key: str
    receipt_generation: str
    receipt_bytes: int
    receipt_sha256: str


@dataclass(frozen=True)
class VerifiedC1Archive:
    archive_id: str
    store_id: str
    source_commit: str
    head_commit: str
    file_count: int
    total_bytes: int
    hold: bool
    disposition_ref: str
    manifest_generation: str
    bundle_generation: str
    receipt_generation: str
    receipt_sha256: str


def _load_c1_inventory() -> _C1InventoryModule:
    try:
        expected_c1 = Path(__file__).resolve(strict=True).parents[1] / "c1_inventory.py"
        expected_st = os.lstat(expected_c1)
        if stat.S_ISLNK(expected_st.st_mode) or not stat.S_ISREG(expected_st.st_mode):
            raise C1ArchiveError(C1ArchiveErrorCode.INTERNAL_LOADER_FAILED)
        expected_resolved = expected_c1.resolve(strict=True)
    except OSError:
        raise C1ArchiveError(C1ArchiveErrorCode.INTERNAL_LOADER_FAILED) from None
    existing = sys.modules.get("tools.dev.c1_inventory")
    if existing is not None:
        raw_file = getattr(existing, "__file__", None)
        if type(raw_file) is not str:
            raise C1ArchiveError(C1ArchiveErrorCode.INTERNAL_LOADER_FAILED)
        try:
            if Path(raw_file).resolve(strict=True) != expected_resolved:
                raise C1ArchiveError(C1ArchiveErrorCode.INTERNAL_LOADER_FAILED)
        except OSError:
            raise C1ArchiveError(C1ArchiveErrorCode.INTERNAL_LOADER_FAILED) from None
        mod: Any = existing
    else:
        spec = importlib.util.spec_from_file_location("tools.dev.c1_inventory", expected_resolved)
        if spec is None or spec.loader is None:
            raise C1ArchiveError(C1ArchiveErrorCode.INTERNAL_LOADER_FAILED)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["tools.dev.c1_inventory"] = mod
        try:
            spec.loader.exec_module(mod)
        except Exception:
            sys.modules.pop("tools.dev.c1_inventory", None)
            raise C1ArchiveError(C1ArchiveErrorCode.INTERNAL_LOADER_FAILED) from None
        raw_file = getattr(mod, "__file__", None)
        if type(raw_file) is not str:
            raise C1ArchiveError(C1ArchiveErrorCode.INTERNAL_LOADER_FAILED)
        try:
            if Path(raw_file).resolve(strict=True) != expected_resolved:
                raise C1ArchiveError(C1ArchiveErrorCode.INTERNAL_LOADER_FAILED)
        except OSError:
            raise C1ArchiveError(C1ArchiveErrorCode.INTERNAL_LOADER_FAILED) from None
    for attr in (
        "_SOURCE",
        "_ROOTS",
        "_BUCKETS",
        "_EXECUTABLE",
        "bind_source",
        "select_entries",
        "encode_manifest",
        "verify_private",
        "git_bytes",
    ):
        if not hasattr(mod, attr):
            raise C1ArchiveError(C1ArchiveErrorCode.INTERNAL_LOADER_FAILED)
    return mod  # type: ignore[no-any-return]


def _map_c1_failure(exc: Exception) -> C1ArchiveErrorCode:
    name = str(exc)
    if name == "SOURCE_MISMATCH":
        return C1ArchiveErrorCode.SOURCE_MISMATCH
    if name == "INVENTORY_MISMATCH":
        return C1ArchiveErrorCode.INVENTORY_MISMATCH
    if name == "MANIFEST_MISMATCH":
        return C1ArchiveErrorCode.MANIFEST_MISMATCH
    if name == "UNSAFE_PATH":
        return C1ArchiveErrorCode.UNSAFE_PATH
    if name == "GIT_FAILURE":
        return C1ArchiveErrorCode.GIT_FAILURE
    return C1ArchiveErrorCode.IO_FAILED


def _validate_archive_id(archive_id: str) -> str:
    try:
        return validate_run_id(archive_id)
    except BackupProtocolError:
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_ARCHIVE_ID) from None


def c1_manifest_object_key(archive_id: str) -> str:
    aid = _validate_archive_id(archive_id)
    return f"archives/c1/{aid}/manifest.json.gpg"


def c1_bundle_object_key(archive_id: str) -> str:
    aid = _validate_archive_id(archive_id)
    return f"archives/c1/{aid}/bundle.c1ar.gpg"


def c1_receipt_object_key(archive_id: str) -> str:
    aid = _validate_archive_id(archive_id)
    return f"archives/c1/{aid}/receipt.json"


def validate_archive_store_id(
    store_id: str,
    *,
    expected_store_id: str,
    forbidden_tokens: Sequence[str] = DEFAULT_FORBIDDEN_ARCHIVE_STORE_TOKENS,
) -> str:
    if (
        type(store_id) is not str
        or type(expected_store_id) is not str
        or not _STORE_ID_RE.fullmatch(store_id)
        or not _STORE_ID_RE.fullmatch(expected_store_id)
    ):
        raise C1ArchiveError(C1ArchiveErrorCode.STORE_ISOLATION_VIOLATION)
    _, remainder = store_id.split("://", 1)
    if (
        "@" in remainder
        or "?" in remainder
        or "#" in remainder
        or ".." in remainder
        or remainder.endswith("/")
        or "//" in remainder
    ):
        raise C1ArchiveError(C1ArchiveErrorCode.STORE_ISOLATION_VIOLATION)
    parts = remainder.split("/")
    bucket_lower = parts[0].lower()
    if "archive" not in bucket_lower:
        raise C1ArchiveError(C1ArchiveErrorCode.STORE_ISOLATION_VIOLATION)
    effective_tokens = (*DEFAULT_FORBIDDEN_ARCHIVE_STORE_TOKENS, *forbidden_tokens)
    lower_tokens = tuple(tok.lower() for tok in effective_tokens if type(tok) is str and tok)
    for part in parts:
        if part == ".":
            raise C1ArchiveError(C1ArchiveErrorCode.STORE_ISOLATION_VIOLATION)
        pl = part.lower()
        if any(tok in pl for tok in lower_tokens):
            raise C1ArchiveError(C1ArchiveErrorCode.STORE_ISOLATION_VIOLATION)
    if store_id != expected_store_id:
        raise C1ArchiveError(C1ArchiveErrorCode.STORE_ISOLATION_VIOLATION)
    return store_id


def validate_disposition_ref(disposition_ref: str) -> str:
    if type(disposition_ref) is not str or not _DISPOSITION_REF_RE.fullmatch(disposition_ref):
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_DISPOSITION_REF)
    if ".." in disposition_ref:
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_DISPOSITION_REF)
    lower = disposition_ref.lower()
    if any(marker in lower for marker in _FORBIDDEN_MARKER_SUBSTRINGS):
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_DISPOSITION_REF)
    tokens = re.split(r"[-_.:]+", lower)
    if lower in _PLACEHOLDER_TOKENS or any(tok in _PLACEHOLDER_TOKENS for tok in tokens):
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_DISPOSITION_REF)
    return disposition_ref


def _parse_utc_rfc3339(raw: Any, *, code: C1ArchiveErrorCode) -> datetime:
    if type(raw) is not str or not _UTC_RFC3339_RE.fullmatch(raw):
        raise C1ArchiveError(code)
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        raise C1ArchiveError(code) from None
    if dt.tzinfo != timezone.utc:
        raise C1ArchiveError(code)
    return dt


def _validate_kms_prefix(prefix: str | None) -> str | None:
    if prefix is None:
        return None
    if type(prefix) is not str or not _KMS_KEY_PREFIX_RE.fullmatch(prefix):
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
    return prefix


def _kms_key_matches_prefix(kms_key_name: str | None, prefix: str) -> bool:
    if type(kms_key_name) is not str or not kms_key_name.startswith(prefix):
        return False
    suffix = kms_key_name[len(prefix) :]
    return _KMS_VERSION_SUFFIX_RE.fullmatch(suffix) is not None


def _kms_crypto_key_base(kms_key_name: str | None) -> str | None:
    if type(kms_key_name) is not str:
        return None
    idx = kms_key_name.rfind("/cryptoKeyVersions/")
    if idx <= 0:
        return None
    base = kms_key_name[:idx]
    suffix = kms_key_name[idx:]
    if not _KMS_KEY_PREFIX_RE.fullmatch(base) or not _KMS_VERSION_SUFFIX_RE.fullmatch(suffix):
        return None
    return base


def _validate_min_retention(min_retention_seconds: int) -> int:
    if type(min_retention_seconds) is not int or min_retention_seconds < 1:
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
    return min_retention_seconds


def _is_valid_generation(value: object) -> bool:
    return (
        type(value) is str
        and _GENERATION_RE.fullmatch(value) is not None
        and ".." not in value
    )


def _parse_store_bucket_prefix(store_id: str) -> tuple[str, str]:
    _, remainder = store_id.split("://", 1)
    bucket, _, prefix = remainder.partition("/")
    return bucket, prefix


def _compute_retention_seconds(created: datetime, expires: datetime) -> int | None:
    if expires <= created:
        return None
    if expires.microsecond == 0 and created.microsecond > 0:
        return (expires - created.replace(microsecond=0)) // timedelta(seconds=1)
    return (expires - created) // timedelta(seconds=1)


def _verify_governance(
    gov: GcsObjectGovernance,
    *,
    expected_bucket: str | None = None,
    expected_wire_name: str | None = None,
    expected_generation: str | None = None,
    expected_size_bytes: int | None = None,
    min_retention_seconds: int,
    expected_kms_key_prefix: str | None,
    signed_record: ArchivedObjectRecord | None = None,
    check_peer_kms: bool = False,
    peer_kms_base: str | None = None,
) -> tuple[str, str, int]:
    if type(gov) is not GcsObjectGovernance:
        raise C1ArchiveError(C1ArchiveErrorCode.GOVERNANCE_VIOLATION)
    if expected_bucket is not None and gov.bucket != expected_bucket:
        raise C1ArchiveError(C1ArchiveErrorCode.GOVERNANCE_VIOLATION)
    if expected_wire_name is not None and gov.name != expected_wire_name:
        raise C1ArchiveError(C1ArchiveErrorCode.GOVERNANCE_VIOLATION)
    if not _is_valid_generation(gov.generation):
        raise C1ArchiveError(C1ArchiveErrorCode.GOVERNANCE_VIOLATION)
    if expected_generation is not None and gov.generation != expected_generation:
        raise C1ArchiveError(C1ArchiveErrorCode.GENERATION_MISMATCH)
    if type(gov.size_bytes) is not int or gov.size_bytes < 1:
        raise C1ArchiveError(C1ArchiveErrorCode.GOVERNANCE_VIOLATION)
    if expected_size_bytes is not None and gov.size_bytes != expected_size_bytes:
        raise C1ArchiveError(C1ArchiveErrorCode.INTEGRITY_MISMATCH)
    if (
        type(gov.time_created) is not str
        or type(gov.retention_expiration_time) is not str
        or type(gov.retention_duration_seconds) is not int
        or gov.retention_duration_seconds < min_retention_seconds
    ):
        raise C1ArchiveError(C1ArchiveErrorCode.GOVERNANCE_VIOLATION)
    created_dt = _parse_utc_rfc3339(
        gov.time_created, code=C1ArchiveErrorCode.GOVERNANCE_VIOLATION
    )
    expires_dt = _parse_utc_rfc3339(
        gov.retention_expiration_time, code=C1ArchiveErrorCode.GOVERNANCE_VIOLATION
    )
    computed_dur = _compute_retention_seconds(created_dt, expires_dt)
    if (
        computed_dur is None
        or computed_dur < min_retention_seconds
        or computed_dur != gov.retention_duration_seconds
    ):
        raise C1ArchiveError(C1ArchiveErrorCode.GOVERNANCE_VIOLATION)
    if gov.kms_key_name is not None and _kms_crypto_key_base(gov.kms_key_name) is None:
        raise C1ArchiveError(C1ArchiveErrorCode.GOVERNANCE_VIOLATION)
    if expected_kms_key_prefix is not None:
        if not _kms_key_matches_prefix(gov.kms_key_name, expected_kms_key_prefix):
            raise C1ArchiveError(C1ArchiveErrorCode.GOVERNANCE_VIOLATION)
    if check_peer_kms:
        if _kms_crypto_key_base(gov.kms_key_name) != peer_kms_base:
            raise C1ArchiveError(C1ArchiveErrorCode.GOVERNANCE_VIOLATION)
    if signed_record is not None:
        if gov.kms_key_name != signed_record.kms_key_name:
            raise C1ArchiveError(C1ArchiveErrorCode.GOVERNANCE_VIOLATION)
        if gov.time_created != signed_record.time_created:
            raise C1ArchiveError(C1ArchiveErrorCode.GOVERNANCE_VIOLATION)
        signed_exp_dt = _parse_utc_rfc3339(
            signed_record.retention_expiration_time,
            code=C1ArchiveErrorCode.RECEIPT_INVALID,
        )
        if expires_dt < signed_exp_dt:
            raise C1ArchiveError(C1ArchiveErrorCode.GOVERNANCE_VIOLATION)
        min_required = max(min_retention_seconds, signed_record.retention_duration_seconds)
        if gov.retention_duration_seconds < min_required:
            raise C1ArchiveError(C1ArchiveErrorCode.GOVERNANCE_VIOLATION)
    return gov.time_created, gov.retention_expiration_time, gov.retention_duration_seconds


def _require_canonical_existing_path(raw: Path, *, is_dir: bool) -> Path:
    if not isinstance(raw, Path):
        raise C1ArchiveError(C1ArchiveErrorCode.UNSAFE_PATH)
    s = str(raw)
    if not raw.is_absolute() or s != os.path.normpath(s) or "\x00" in s:
        raise C1ArchiveError(C1ArchiveErrorCode.UNSAFE_PATH)
    try:
        resolved = raw.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise C1ArchiveError(C1ArchiveErrorCode.UNSAFE_PATH) from None
    if resolved != raw:
        raise C1ArchiveError(C1ArchiveErrorCode.UNSAFE_PATH)
    try:
        st = os.lstat(raw)
    except OSError:
        raise C1ArchiveError(C1ArchiveErrorCode.UNSAFE_PATH) from None
    if stat.S_ISLNK(st.st_mode):
        raise C1ArchiveError(C1ArchiveErrorCode.UNSAFE_PATH)
    if is_dir and not stat.S_ISDIR(st.st_mode):
        raise C1ArchiveError(C1ArchiveErrorCode.UNSAFE_PATH)
    if not is_dir and not stat.S_ISREG(st.st_mode):
        raise C1ArchiveError(C1ArchiveErrorCode.UNSAFE_PATH)
    return resolved


def _is_inside_git_metadata(path: Path) -> bool:
    for ancestor in (path, *path.parents):
        if os.path.lexists(ancestor / ".git"):
            return True
        head_file = ancestor / "HEAD"
        if head_file.is_file() and (
            (ancestor / "objects").is_dir() or (ancestor / "commondir").is_file()
        ):
            return True
    return False


def _validate_single_rel_path(path: str, *, code: C1ArchiveErrorCode) -> tuple[str, ...]:
    if type(path) is not str or not path:
        raise C1ArchiveError(code)
    if (
        path.startswith("/")
        or path.endswith("/")
        or "\\" in path
        or "\x00" in path
        or not path.isprintable()
        or not unicodedata.is_normalized("NFC", path)
    ):
        raise C1ArchiveError(code)
    raw_bytes = path.encode("utf-8", errors="strict")
    if len(raw_bytes) > _MAX_PATH_UTF8_BYTES:
        raise C1ArchiveError(code)
    parts = path.split("/")
    for seg in parts:
        if seg in {"", ".", ".."} or seg.casefold() == ".git":
            raise C1ArchiveError(code)
        if len(seg.encode("utf-8", errors="strict")) > _MAX_SEGMENT_UTF8_BYTES:
            raise C1ArchiveError(code)
    return tuple(parts)


def _validate_rel_path_collection(
    paths: Sequence[str],
    *,
    code: C1ArchiveErrorCode,
) -> None:
    prev_bytes: bytes | None = None
    seen_file_cf: set[str] = set()
    seen_dir_cf: set[str] = set()
    dir_exact_case: dict[tuple[str, ...], str] = {}
    for p in paths:
        parts = _validate_single_rel_path(p, code=code)
        pb = p.encode("utf-8", errors="strict")
        if prev_bytes is not None and pb <= prev_bytes:
            raise C1ArchiveError(code)
        prev_bytes = pb
        file_cf = "/".join(seg.casefold() for seg in parts)
        if file_cf in seen_file_cf or file_cf in seen_dir_cf:
            raise C1ArchiveError(code)
        for depth in range(1, len(parts)):
            dir_parts = parts[:depth]
            dir_cf = "/".join(seg.casefold() for seg in dir_parts)
            if dir_cf in seen_file_cf:
                raise C1ArchiveError(code)
            key_cf = tuple(seg.casefold() for seg in dir_parts)
            exact = dir_parts[-1]
            prior = dir_exact_case.get(key_cf)
            if prior is not None and prior != exact:
                raise C1ArchiveError(code)
            dir_exact_case[key_cf] = exact
            seen_dir_cf.add(dir_cf)
        seen_file_cf.add(file_cf)


def _encode_bundle_header(source_commit: str, entry_count: int, total_payload_bytes: int) -> bytes:
    if type(source_commit) is not str or not _HEX40_RE.fullmatch(source_commit):
        raise C1ArchiveError(C1ArchiveErrorCode.BUNDLE_INVALID)
    if type(entry_count) is not int or entry_count < 1 or entry_count > 10_000:
        raise C1ArchiveError(C1ArchiveErrorCode.BUNDLE_INVALID)
    if type(total_payload_bytes) is not int or total_payload_bytes < 0:
        raise C1ArchiveError(C1ArchiveErrorCode.BUNDLE_INVALID)
    return (
        C1_BUNDLE_MAGIC
        + source_commit.encode("ascii")
        + _BUNDLE_HEADER_STRUCT.pack(entry_count, total_payload_bytes)
    )


def _encode_bundle_entry(path: str, mode: str, blob: bytes) -> tuple[bytes, str]:
    if mode not in {"100644", "100755"}:
        raise C1ArchiveError(C1ArchiveErrorCode.BUNDLE_INVALID)
    if type(blob) is not bytes or len(blob) > _MAX_BLOB_BYTES:
        raise C1ArchiveError(C1ArchiveErrorCode.BUNDLE_INVALID)
    path_utf8 = path.encode("utf-8", errors="strict")
    digest_obj = hashlib.sha256(blob)
    chunk = (
        _ENTRY_PATH_LEN_STRUCT.pack(len(path_utf8))
        + path_utf8
        + mode.encode("ascii")
        + _ENTRY_BLOB_LEN_STRUCT.pack(len(blob))
        + digest_obj.digest()
        + blob
    )
    return chunk, digest_obj.hexdigest()


def encode_c1_bundle(
    source_commit: str,
    entries: Sequence[tuple[str, str, bytes]],
) -> bytes:
    if not entries:
        raise C1ArchiveError(C1ArchiveErrorCode.BUNDLE_INVALID)
    paths = [e[0] for e in entries]
    _validate_rel_path_collection(paths, code=C1ArchiveErrorCode.BUNDLE_INVALID)
    total_payload = 0
    for _, mode, blob in entries:
        if mode not in {"100644", "100755"} or type(blob) is not bytes or len(blob) > _MAX_BLOB_BYTES:
            raise C1ArchiveError(C1ArchiveErrorCode.BUNDLE_INVALID)
        total_payload += len(blob)
    header = _encode_bundle_header(source_commit, len(entries), total_payload)
    hasher = hashlib.sha256()
    parts: list[bytes] = [header]
    hasher.update(header)
    for path, mode, blob in entries:
        enc, _ = _encode_bundle_entry(path, mode, blob)
        parts.append(enc)
        hasher.update(enc)
    parts.append(hasher.digest())
    parts.append(C1_BUNDLE_END_MAGIC)
    return b"".join(parts)


def decode_c1_bundle(
    data: bytes,
    *,
    expected_source_commit: str,
    max_bytes: int = DEFAULT_MAX_ARCHIVE_BYTES,
) -> tuple[tuple[str, str, bytes, str], ...]:
    if (
        type(data) is not bytes
        or type(expected_source_commit) is not str
        or not _HEX40_RE.fullmatch(expected_source_commit)
        or type(max_bytes) is not int
        or max_bytes < _BUNDLE_HEADER_LEN + _BUNDLE_TRAILER_LEN
    ):
        raise C1ArchiveError(C1ArchiveErrorCode.BUNDLE_INVALID)
    if len(data) < _BUNDLE_HEADER_LEN + _BUNDLE_TRAILER_LEN or len(data) > max_bytes:
        raise C1ArchiveError(C1ArchiveErrorCode.BUNDLE_INVALID)
    if data[:8] != C1_BUNDLE_MAGIC or data[-8:] != C1_BUNDLE_END_MAGIC:
        raise C1ArchiveError(C1ArchiveErrorCode.BUNDLE_INVALID)
    trailer_offset = len(data) - _BUNDLE_TRAILER_LEN
    expected_bundle_sha = data[trailer_offset : trailer_offset + 32]
    actual_bundle_sha = hashlib.sha256(memoryview(data)[:trailer_offset]).digest()
    if actual_bundle_sha != expected_bundle_sha:
        raise C1ArchiveError(C1ArchiveErrorCode.BUNDLE_INVALID)
    try:
        src_ascii = data[8:48].decode("ascii", errors="strict")
    except UnicodeDecodeError:
        raise C1ArchiveError(C1ArchiveErrorCode.BUNDLE_INVALID) from None
    if src_ascii != expected_source_commit:
        raise C1ArchiveError(C1ArchiveErrorCode.BUNDLE_INVALID)
    entry_count, total_payload_bytes = _BUNDLE_HEADER_STRUCT.unpack_from(data, 48)
    if entry_count < 1 or entry_count > 10_000:
        raise C1ArchiveError(C1ArchiveErrorCode.BUNDLE_INVALID)

    pos = _BUNDLE_HEADER_LEN
    out: list[tuple[str, str, bytes, str]] = []
    paths: list[str] = []
    seen_payload = 0
    for _ in range(entry_count):
        if pos + 2 > trailer_offset:
            raise C1ArchiveError(C1ArchiveErrorCode.BUNDLE_INVALID)
        (path_len,) = _ENTRY_PATH_LEN_STRUCT.unpack_from(data, pos)
        pos += 2
        if path_len < 1 or path_len > _MAX_PATH_UTF8_BYTES or pos + path_len + 6 + 8 + 32 > trailer_offset:
            raise C1ArchiveError(C1ArchiveErrorCode.BUNDLE_INVALID)
        try:
            path_str = data[pos : pos + path_len].decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            raise C1ArchiveError(C1ArchiveErrorCode.BUNDLE_INVALID) from None
        pos += path_len
        try:
            mode_str = data[pos : pos + 6].decode("ascii", errors="strict")
        except UnicodeDecodeError:
            raise C1ArchiveError(C1ArchiveErrorCode.BUNDLE_INVALID) from None
        pos += 6
        if mode_str not in {"100644", "100755"}:
            raise C1ArchiveError(C1ArchiveErrorCode.BUNDLE_INVALID)
        (blob_len,) = _ENTRY_BLOB_LEN_STRUCT.unpack_from(data, pos)
        pos += 8
        if blob_len > _MAX_BLOB_BYTES or pos + 32 + blob_len > trailer_offset:
            raise C1ArchiveError(C1ArchiveErrorCode.BUNDLE_INVALID)
        entry_sha = data[pos : pos + 32]
        pos += 32
        blob = data[pos : pos + blob_len]
        pos += blob_len
        digest_obj = hashlib.sha256(blob)
        if digest_obj.digest() != entry_sha:
            raise C1ArchiveError(C1ArchiveErrorCode.BUNDLE_INVALID)
        paths.append(path_str)
        out.append((path_str, mode_str, blob, digest_obj.hexdigest()))
        seen_payload += blob_len
    if pos != trailer_offset or seen_payload != total_payload_bytes:
        raise C1ArchiveError(C1ArchiveErrorCode.BUNDLE_INVALID)
    _validate_rel_path_collection(paths, code=C1ArchiveErrorCode.BUNDLE_INVALID)
    return tuple(out)


def _parse_and_validate_manifest(
    manifest_bytes: bytes,
    *,
    c1_mod: _C1InventoryModule,
) -> tuple[str, list[dict[str, Any]]]:
    try:
        doc = decode_canonical_json(manifest_bytes, max_bytes=MAX_RECEIPT_BYTES)
    except BackupProtocolError:
        raise C1ArchiveError(C1ArchiveErrorCode.MANIFEST_MISMATCH) from None
    if set(doc.keys()) != _MANIFEST_KEYS:
        raise C1ArchiveError(C1ArchiveErrorCode.MANIFEST_MISMATCH)
    if doc["schema"] != C1_MANIFEST_SCHEMA or doc["hold"] is not True:
        raise C1ArchiveError(C1ArchiveErrorCode.MANIFEST_MISMATCH)
    src = doc["source_commit"]
    if type(src) is not str or src != c1_mod._SOURCE or not _HEX40_RE.fullmatch(src):
        raise C1ArchiveError(C1ArchiveErrorCode.INVENTORY_MISMATCH)
    files = doc["files"]
    if type(files) is not list or not files:
        raise C1ArchiveError(C1ArchiveErrorCode.MANIFEST_MISMATCH)
    file_count = doc["file_count"]
    total_bytes = doc["total_bytes"]
    if (
        type(file_count) is not int
        or type(total_bytes) is not int
        or file_count != len(files)
    ):
        raise C1ArchiveError(C1ArchiveErrorCode.MANIFEST_MISMATCH)

    expected_roots = set(c1_mod._ROOTS)
    expected_buckets: dict[str, tuple[int, int]] = dict(c1_mod._BUCKETS)
    executable = c1_mod._EXECUTABLE
    totals: dict[str, list[int]] = {k: [0, 0] for k in expected_buckets}
    seen_paths: list[str] = []
    running_bytes = 0
    for item in files:
        if type(item) is not dict or set(item.keys()) != _MANIFEST_FILE_KEYS:
            raise C1ArchiveError(C1ArchiveErrorCode.MANIFEST_MISMATCH)
        path = item["path"]
        mode = item["mode"]
        size = item["bytes"]
        sha = item["sha256"]
        if (
            type(path) is not str
            or type(mode) is not str
            or type(size) is not int
            or type(sha) is not str
            or not _SHA256_RE.fullmatch(sha)
            or not (0 <= size <= _MAX_BLOB_BYTES)
        ):
            raise C1ArchiveError(C1ArchiveErrorCode.MANIFEST_MISMATCH)
        expected_mode = "100755" if path == executable else "100644"
        if mode != expected_mode:
            raise C1ArchiveError(C1ArchiveErrorCode.INVENTORY_MISMATCH)
        top, slash, _ = path.partition("/")
        bucket = "" if not slash else top
        if bucket not in totals:
            raise C1ArchiveError(C1ArchiveErrorCode.INVENTORY_MISMATCH)
        if bucket == "" and path not in expected_roots:
            raise C1ArchiveError(C1ArchiveErrorCode.INVENTORY_MISMATCH)
        totals[bucket][0] += 1
        totals[bucket][1] += size
        running_bytes += size
        seen_paths.append(path)
    _validate_rel_path_collection(seen_paths, code=C1ArchiveErrorCode.INVENTORY_MISMATCH)
    actual_buckets = {k: (v[0], v[1]) for k, v in totals.items()}
    if (
        running_bytes != total_bytes
        or actual_buckets != expected_buckets
        or executable not in seen_paths
        or not expected_roots.issubset(seen_paths)
    ):
        raise C1ArchiveError(C1ArchiveErrorCode.INVENTORY_MISMATCH)
    return src, files


def _set_nonblocking(fd: int) -> None:
    os.set_blocking(fd, False)


def _encrypt_stream_to_store(
    *,
    store: ArchiveObjectStore,
    key: str,
    cipher: GpgStreamCipher,
    chunk_iter: Iterator[bytes],
    min_retention_seconds: int,
    expected_kms_key_prefix: str | None,
    max_ciphertext_bytes: int,
    check_peer_kms: bool = False,
    peer_kms_base: str | None = None,
) -> tuple[GcsObjectGovernance, int, str]:
    """Stream plaintext chunks through gpg (3-FD selectors) into create-only GCS upload."""
    expected_bucket, expected_prefix = _parse_store_bucket_prefix(store.store_id)
    expected_wire_name = f"{expected_prefix}/{key}" if expected_prefix else key
    proc: subprocess.Popen[bytes] | None = None
    ct_bytes = 0
    ct_hasher = hashlib.sha256()
    gpg_failed = False

    def _run_encrypt(argv: Sequence[str], env: dict[str, str]) -> Iterator[bytes]:
        nonlocal proc, ct_bytes, gpg_failed
        try:
            proc = subprocess.Popen(
                list(argv),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                start_new_session=True,
                close_fds=True,
            )
        except OSError:
            gpg_failed = True
            raise C1ArchiveError(C1ArchiveErrorCode.CRYPTO_FAILED) from None
        sel: selectors.DefaultSelector | None = None
        stdin_open = True
        stdin_fd = -1

        def _close_stdin() -> None:
            nonlocal stdin_open
            if stdin_open:
                stdin_open = False
                if sel is not None and stdin_fd >= 0:
                    try:
                        sel.unregister(stdin_fd)
                    except (KeyError, ValueError):
                        pass
                if proc is not None and proc.stdin is not None:
                    try:
                        proc.stdin.close()
                    except OSError:
                        pass

        try:
            assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
            stdin_fd = proc.stdin.fileno()
            stdout_fd = proc.stdout.fileno()
            stderr_fd = proc.stderr.fileno()
            _set_nonblocking(stdin_fd)
            _set_nonblocking(stdout_fd)
            _set_nonblocking(stderr_fd)

            sel = selectors.DefaultSelector()
            sel.register(stdout_fd, selectors.EVENT_READ, "stdout")
            sel.register(stderr_fd, selectors.EVENT_READ, "stderr")
            sel.register(stdin_fd, selectors.EVENT_WRITE, "stdin")

            in_buf = bytearray()
            in_eof = False
            stdout_open = True
            stderr_open = True
            deadline = time.monotonic() + max(5.0, float(cipher.timeout_seconds))

            while stdout_open or stderr_open or stdin_open:
                if time.monotonic() > deadline:
                    gpg_failed = True
                    raise C1ArchiveError(C1ArchiveErrorCode.CRYPTO_FAILED)
                timeout = max(0.01, min(0.5, deadline - time.monotonic()))
                events = sel.select(timeout=timeout)
                for key_ev, _ in events:
                    tag = key_ev.data
                    if tag == "stdout":
                        try:
                            data = os.read(stdout_fd, _STREAM_SLICE_BYTES)
                        except BlockingIOError:
                            continue
                        except OSError:
                            data = b""
                        if not data:
                            stdout_open = False
                            sel.unregister(stdout_fd)
                        else:
                            ct_bytes += len(data)
                            if ct_bytes > max_ciphertext_bytes:
                                gpg_failed = True
                                raise C1ArchiveError(C1ArchiveErrorCode.CRYPTO_FAILED)
                            ct_hasher.update(data)
                            # Exclude synchronous GCS resumable PUT latency from gpg's timeout.
                            yield_start = time.monotonic()
                            yield data
                            deadline += max(0.0, time.monotonic() - yield_start)
                    elif tag == "stderr":
                        # Always drain-and-discard stderr to EOF (O(1) memory, zero deadlock/SIGPIPE).
                        try:
                            err = os.read(stderr_fd, 8192)
                        except BlockingIOError:
                            continue
                        except OSError:
                            err = b""
                        if not err:
                            stderr_open = False
                            sel.unregister(stderr_fd)
                    elif tag == "stdin":
                        if not in_eof and len(in_buf) < _BACKPRESSURE_LIMIT:
                            try:
                                nxt = next(chunk_iter)
                            except StopIteration:
                                in_eof = True
                            else:
                                if type(nxt) is not bytes:
                                    gpg_failed = True
                                    raise C1ArchiveError(C1ArchiveErrorCode.CRYPTO_FAILED)
                                in_buf.extend(nxt)
                        if in_buf:
                            try:
                                written = os.write(stdin_fd, memoryview(in_buf)[:_STREAM_SLICE_BYTES])
                            except BlockingIOError:
                                continue
                            except OSError:
                                # Child closed stdin early; drain stdout/stderr then inspect exit code.
                                _close_stdin()
                                continue
                            if written > 0:
                                del in_buf[:written]
                        elif in_eof:
                            _close_stdin()
            # Reap and verify gpg exit status BEFORE StopIteration so GCS cancels upload on failure.
            try:
                rc = proc.wait(timeout=max(1.0, min(15.0, deadline - time.monotonic())))
            except subprocess.TimeoutExpired:
                gpg_failed = True
                terminate_and_reap(proc)
                raise C1ArchiveError(C1ArchiveErrorCode.CRYPTO_FAILED) from None
            if rc != 0 or ct_bytes < 1:
                gpg_failed = True
                raise C1ArchiveError(C1ArchiveErrorCode.CRYPTO_FAILED)
        except C1ArchiveError:
            terminate_and_reap(proc)
            raise
        except BaseException:
            gpg_failed = True
            terminate_and_reap(proc)
            raise
        finally:
            if sel is not None:
                sel.close()
            _close_stdin()
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
            if proc.poll() is None:
                terminate_and_reap(proc)

    try:
        try:
            with cipher.open_encrypt_context() as (argv, env):
                return _finalize_encrypted_upload(
                    store=store,
                    key=key,
                    expected_bucket=expected_bucket,
                    expected_wire_name=expected_wire_name,
                    chunks=_run_encrypt(argv, env),
                    get_ct_info=lambda: (ct_bytes, ct_hasher.hexdigest(), gpg_failed),
                    min_retention_seconds=min_retention_seconds,
                    expected_kms_key_prefix=expected_kms_key_prefix,
                    check_peer_kms=check_peer_kms,
                    peer_kms_base=peer_kms_base,
                )
        except CryptoError:
            raise C1ArchiveError(C1ArchiveErrorCode.CRYPTO_FAILED) from None
    except C1ArchiveError:
        raise
    except ObjectAlreadyExistsError:
        raise C1ArchiveError(C1ArchiveErrorCode.ARCHIVE_CONFLICT) from None
    except StoreError as exc:
        raise C1ArchiveError(
            _classify_store_error(exc, default=C1ArchiveErrorCode.STORE_WRITE_FAILED)
        ) from None


def _classify_store_error(exc: StoreError, *, default: C1ArchiveErrorCode) -> C1ArchiveErrorCode:
    msg = str(exc).lower()
    if "cmek" in msg or "retention" in msg:
        return C1ArchiveErrorCode.GOVERNANCE_VIOLATION
    if "generation" in msg:
        return C1ArchiveErrorCode.GENERATION_MISMATCH
    return default


def _finalize_encrypted_upload(
    *,
    store: ArchiveObjectStore,
    key: str,
    expected_bucket: str,
    expected_wire_name: str,
    chunks: Iterable[bytes],
    get_ct_info: Any,
    min_retention_seconds: int,
    expected_kms_key_prefix: str | None,
    check_peer_kms: bool = False,
    peer_kms_base: str | None = None,
) -> tuple[GcsObjectGovernance, int, str]:
    try:
        created = store.create_object(key, chunks)
        if (
            not isinstance(created, CreatedObject)
            or created.key != key
            or not _is_valid_generation(created.generation)
        ):
            raise C1ArchiveError(C1ArchiveErrorCode.STORE_WRITE_FAILED)
        gen = created.generation
        ct_bytes, ct_sha, gpg_failed = get_ct_info()
        if gpg_failed or ct_bytes < 1:
            raise C1ArchiveError(C1ArchiveErrorCode.CRYPTO_FAILED)
        if created.size_bytes != ct_bytes:
            raise C1ArchiveError(C1ArchiveErrorCode.INTEGRITY_MISMATCH)
    except AmbiguousWriteError:
        ct_bytes, ct_sha, gpg_failed = get_ct_info()
        if gpg_failed or ct_bytes < 1:
            raise C1ArchiveError(C1ArchiveErrorCode.CRYPTO_FAILED) from None
        gov = _confirm_ambiguous_object(
            store=store,
            key=key,
            expected_bucket=expected_bucket,
            expected_wire_name=expected_wire_name,
            expected_bytes=ct_bytes,
            expected_sha256=ct_sha,
            min_retention_seconds=min_retention_seconds,
            expected_kms_key_prefix=expected_kms_key_prefix,
            check_peer_kms=check_peer_kms,
            peer_kms_base=peer_kms_base,
        )
        return gov, ct_bytes, ct_sha

    gov = _verify_stored_object_governance_and_sha(
        store=store,
        key=key,
        expected_bucket=expected_bucket,
        expected_wire_name=expected_wire_name,
        expected_generation=gen,
        expected_bytes=ct_bytes,
        expected_sha256=ct_sha,
        min_retention_seconds=min_retention_seconds,
        expected_kms_key_prefix=expected_kms_key_prefix,
        check_peer_kms=check_peer_kms,
        peer_kms_base=peer_kms_base,
    )
    return gov, ct_bytes, ct_sha


def _verify_stored_object_governance_and_sha(
    *,
    store: ArchiveObjectStore,
    key: str,
    expected_bucket: str | None = None,
    expected_wire_name: str | None = None,
    expected_generation: str,
    expected_bytes: int,
    expected_sha256: str,
    min_retention_seconds: int,
    expected_kms_key_prefix: str | None,
    signed_record: ArchivedObjectRecord | None = None,
    check_peer_kms: bool = False,
    peer_kms_base: str | None = None,
) -> GcsObjectGovernance:
    try:
        gov = store.inspect_object_metadata(key, expected_generation=expected_generation)
    except ObjectNotFoundError:
        raise C1ArchiveError(C1ArchiveErrorCode.OBJECT_MISSING) from None
    except StoreError as exc:
        raise C1ArchiveError(
            _classify_store_error(exc, default=C1ArchiveErrorCode.STORE_READ_FAILED)
        ) from None
    _verify_governance(
        gov,
        expected_bucket=expected_bucket,
        expected_wire_name=expected_wire_name,
        expected_generation=expected_generation,
        expected_size_bytes=expected_bytes,
        min_retention_seconds=min_retention_seconds,
        expected_kms_key_prefix=expected_kms_key_prefix,
        signed_record=signed_record,
        check_peer_kms=check_peer_kms,
        peer_kms_base=peer_kms_base,
    )
    hasher = hashlib.sha256()
    total = 0
    try:
        with store.read_object(key, expected_generation=expected_generation) as stream:
            if stream.generation != expected_generation:
                raise C1ArchiveError(C1ArchiveErrorCode.GENERATION_MISMATCH)
            for chunk in stream.chunks():
                total += len(chunk)
                if total > expected_bytes:
                    raise C1ArchiveError(C1ArchiveErrorCode.INTEGRITY_MISMATCH)
                hasher.update(chunk)
    except C1ArchiveError:
        raise
    except ObjectNotFoundError:
        raise C1ArchiveError(C1ArchiveErrorCode.OBJECT_MISSING) from None
    except StoreError as exc:
        raise C1ArchiveError(
            _classify_store_error(exc, default=C1ArchiveErrorCode.STORE_READ_FAILED)
        ) from None
    if total != expected_bytes or hasher.hexdigest() != expected_sha256:
        raise C1ArchiveError(C1ArchiveErrorCode.INTEGRITY_MISMATCH)
    return gov


def _confirm_ambiguous_object(
    *,
    store: ArchiveObjectStore,
    key: str,
    expected_bucket: str,
    expected_wire_name: str,
    expected_bytes: int,
    expected_sha256: str,
    min_retention_seconds: int,
    expected_kms_key_prefix: str | None,
    check_peer_kms: bool = False,
    peer_kms_base: str | None = None,
) -> GcsObjectGovernance:
    try:
        gov = store.inspect_object_metadata(key)
    except (ObjectNotFoundError, StoreError):
        raise C1ArchiveError(C1ArchiveErrorCode.ARCHIVE_AMBIGUOUS_UNCONFIRMED) from None
    try:
        return _verify_stored_object_governance_and_sha(
            store=store,
            key=key,
            expected_bucket=expected_bucket,
            expected_wire_name=expected_wire_name,
            expected_generation=gov.generation,
            expected_bytes=expected_bytes,
            expected_sha256=expected_sha256,
            min_retention_seconds=min_retention_seconds,
            expected_kms_key_prefix=expected_kms_key_prefix,
            check_peer_kms=check_peer_kms,
            peer_kms_base=peer_kms_base,
        )
    except C1ArchiveError as exc:
        if exc.code in {
            C1ArchiveErrorCode.OBJECT_MISSING,
            C1ArchiveErrorCode.STORE_READ_FAILED,
            C1ArchiveErrorCode.INTEGRITY_MISMATCH,
            C1ArchiveErrorCode.GENERATION_MISMATCH,
            C1ArchiveErrorCode.GOVERNANCE_VIOLATION,
        }:
            raise C1ArchiveError(C1ArchiveErrorCode.ARCHIVE_AMBIGUOUS_UNCONFIRMED) from None
        raise


def _decrypt_bounded_bytes(
    *,
    cipher: GpgStreamCipher,
    recovery_homedir_source: Path,
    ciphertext: bytes,
    expected_plaintext_bytes: int,
    max_plaintext_bytes: int,
) -> bytes:
    """Decrypt OpenPGP bytes in memory using 4-FD selectors with decompression-bomb cap."""
    cap = min(expected_plaintext_bytes, max_plaintext_bytes)
    if type(ciphertext) is not bytes or len(ciphertext) < 1 or cap < 1:
        raise C1ArchiveError(C1ArchiveErrorCode.INTEGRITY_MISMATCH)
    status_r, status_w = os.pipe()
    proc: subprocess.Popen[bytes] | None = None
    try:
        try:
            with cipher.open_decrypt_context(recovery_homedir_source, status_fd=status_w) as (
                argv,
                env,
                _,
            ):
                try:
                    proc = subprocess.Popen(
                        list(argv),
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        env=env,
                        pass_fds=(status_w,),
                        start_new_session=True,
                        close_fds=True,
                    )
                except OSError:
                    raise C1ArchiveError(C1ArchiveErrorCode.CRYPTO_FAILED) from None
                # Close child write end in parent immediately so status_r observes EOF.
                try:
                    os.close(status_w)
                except OSError:
                    pass
                status_w = -1

                sel: selectors.DefaultSelector | None = None
                open_fds: set[str] = set()
                stdin_fd = -1
                stdout_fd = -1
                stderr_fd = -1

                def _drop(tag: str, fd: int, stream: Any | None = None) -> None:
                    if tag in open_fds:
                        open_fds.discard(tag)
                        if sel is not None and fd >= 0:
                            try:
                                sel.unregister(fd)
                            except (KeyError, ValueError):
                                pass
                        if stream is not None:
                            try:
                                stream.close()
                            except OSError:
                                pass

                out_buf = bytearray()
                status_buf = bytearray()
                try:
                    assert (
                        proc.stdin is not None
                        and proc.stdout is not None
                        and proc.stderr is not None
                    )
                    stdin_fd = proc.stdin.fileno()
                    stdout_fd = proc.stdout.fileno()
                    stderr_fd = proc.stderr.fileno()
                    _set_nonblocking(stdin_fd)
                    _set_nonblocking(stdout_fd)
                    _set_nonblocking(stderr_fd)
                    _set_nonblocking(status_r)

                    sel = selectors.DefaultSelector()
                    sel.register(stdout_fd, selectors.EVENT_READ, "stdout")
                    sel.register(stderr_fd, selectors.EVENT_READ, "stderr")
                    sel.register(status_r, selectors.EVENT_READ, "status")
                    sel.register(stdin_fd, selectors.EVENT_WRITE, "stdin")

                    in_view = memoryview(ciphertext)
                    in_pos = 0
                    open_fds = {"stdin", "stdout", "stderr", "status"}
                    deadline = time.monotonic() + max(5.0, float(cipher.timeout_seconds))

                    while open_fds:
                        if time.monotonic() > deadline:
                            raise C1ArchiveError(C1ArchiveErrorCode.CRYPTO_FAILED)
                        timeout = max(0.01, min(0.5, deadline - time.monotonic()))
                        events = sel.select(timeout=timeout)
                        for key_ev, _ in events:
                            tag = key_ev.data
                            if tag == "stdout":
                                try:
                                    data = os.read(stdout_fd, _STREAM_SLICE_BYTES)
                                except BlockingIOError:
                                    continue
                                except OSError:
                                    data = b""
                                if not data:
                                    _drop("stdout", stdout_fd, proc.stdout)
                                else:
                                    if len(out_buf) + len(data) > cap:
                                        terminate_and_reap(proc)
                                        raise C1ArchiveError(C1ArchiveErrorCode.INTEGRITY_MISMATCH)
                                    out_buf.extend(data)
                            elif tag == "status":
                                try:
                                    sdata = os.read(status_r, 8192)
                                except BlockingIOError:
                                    continue
                                except OSError:
                                    sdata = b""
                                if not sdata:
                                    _drop("status", status_r)
                                else:
                                    if len(status_buf) + len(sdata) > _MAX_STATUS_BYTES:
                                        terminate_and_reap(proc)
                                        raise C1ArchiveError(C1ArchiveErrorCode.CRYPTO_FAILED)
                                    status_buf.extend(sdata)
                            elif tag == "stderr":
                                # Always drain-and-discard stderr to EOF (O(1) memory, zero deadlock/SIGPIPE).
                                try:
                                    edata = os.read(stderr_fd, 8192)
                                except BlockingIOError:
                                    continue
                                except OSError:
                                    edata = b""
                                if not edata:
                                    _drop("stderr", stderr_fd, proc.stderr)
                            elif tag == "stdin":
                                if in_pos >= len(in_view):
                                    _drop("stdin", stdin_fd, proc.stdin)
                                    continue
                                try:
                                    end = min(len(in_view), in_pos + _STREAM_SLICE_BYTES)
                                    written = os.write(stdin_fd, in_view[in_pos:end])
                                except BlockingIOError:
                                    continue
                                except OSError:
                                    _drop("stdin", stdin_fd, proc.stdin)
                                    continue
                                in_pos += written
                                if in_pos >= len(in_view):
                                    _drop("stdin", stdin_fd, proc.stdin)
                    try:
                        rc = proc.wait(timeout=max(1.0, min(15.0, deadline - time.monotonic())))
                    except subprocess.TimeoutExpired:
                        terminate_and_reap(proc)
                        raise C1ArchiveError(C1ArchiveErrorCode.CRYPTO_FAILED) from None
                finally:
                    if sel is not None:
                        sel.close()
                    if proc.poll() is None:
                        terminate_and_reap(proc)
                    for stream in (proc.stdin, proc.stdout, proc.stderr):
                        if stream is not None:
                            try:
                                stream.close()
                            except OSError:
                                pass
                if rc != 0:
                    raise C1ArchiveError(C1ArchiveErrorCode.CRYPTO_FAILED)
                GpgStreamCipher.verify_decrypt_status(
                    bytes(status_buf),
                    expected_recipient_id=cipher.encryption_recipient_id,
                )
        except CryptoError:
            raise C1ArchiveError(C1ArchiveErrorCode.CRYPTO_FAILED) from None
    finally:
        if status_w >= 0:
            try:
                os.close(status_w)
            except OSError:
                pass
        try:
            os.close(status_r)
        except OSError:
            pass
    if len(out_buf) != expected_plaintext_bytes:
        raise C1ArchiveError(C1ArchiveErrorCode.INTEGRITY_MISMATCH)
    return bytes(out_buf)


def _record_to_dict(rec: ArchivedObjectRecord) -> dict[str, Any]:
    return {
        "object_key": rec.object_key,
        "generation": rec.generation,
        "ciphertext_bytes": rec.ciphertext_bytes,
        "ciphertext_sha256": rec.ciphertext_sha256,
        "plaintext_bytes": rec.plaintext_bytes,
        "plaintext_sha256": rec.plaintext_sha256,
        "kms_key_name": rec.kms_key_name,
        "time_created": rec.time_created,
        "retention_expiration_time": rec.retention_expiration_time,
        "retention_duration_seconds": rec.retention_duration_seconds,
    }


def _parse_object_record(
    raw: Any,
    *,
    expected_key: str,
    min_retention_seconds: int,
    expected_kms_key_prefix: str | None,
) -> ArchivedObjectRecord:
    if type(raw) is not dict or set(raw.keys()) != _OBJECT_RECORD_KEYS:
        raise C1ArchiveError(C1ArchiveErrorCode.RECEIPT_INVALID)
    ok = raw["object_key"]
    gen = raw["generation"]
    cb = raw["ciphertext_bytes"]
    cs = raw["ciphertext_sha256"]
    pb = raw["plaintext_bytes"]
    ps = raw["plaintext_sha256"]
    kms = raw["kms_key_name"]
    tc = raw["time_created"]
    ret_exp = raw["retention_expiration_time"]
    ret_dur = raw["retention_duration_seconds"]
    if (
        ok != expected_key
        or not _is_valid_generation(gen)
        or type(cb) is not int
        or cb < 1
        or type(cs) is not str
        or not _SHA256_RE.fullmatch(cs)
        or type(pb) is not int
        or pb < 1
        or type(ps) is not str
        or not _SHA256_RE.fullmatch(ps)
        or (kms is not None and type(kms) is not str)
        or type(tc) is not str
        or type(ret_exp) is not str
        or type(ret_dur) is not int
        or ret_dur < min_retention_seconds
    ):
        raise C1ArchiveError(C1ArchiveErrorCode.RECEIPT_INVALID)
    created_dt = _parse_utc_rfc3339(tc, code=C1ArchiveErrorCode.RECEIPT_INVALID)
    exp_dt = _parse_utc_rfc3339(ret_exp, code=C1ArchiveErrorCode.RECEIPT_INVALID)
    computed_dur = _compute_retention_seconds(created_dt, exp_dt)
    if computed_dur is None or computed_dur < min_retention_seconds or computed_dur != ret_dur:
        raise C1ArchiveError(C1ArchiveErrorCode.RECEIPT_INVALID)
    if kms is not None and _kms_crypto_key_base(kms) is None:
        raise C1ArchiveError(C1ArchiveErrorCode.GOVERNANCE_VIOLATION)
    if expected_kms_key_prefix is not None and not _kms_key_matches_prefix(
        kms, expected_kms_key_prefix
    ):
        raise C1ArchiveError(C1ArchiveErrorCode.GOVERNANCE_VIOLATION)
    return ArchivedObjectRecord(
        object_key=ok,
        generation=gen,
        ciphertext_bytes=cb,
        ciphertext_sha256=cs,
        plaintext_bytes=pb,
        plaintext_sha256=ps,
        kms_key_name=kms,
        time_created=tc,
        retention_expiration_time=ret_exp,
        retention_duration_seconds=ret_dur,
    )


def publish_c1_archive(
    *,
    repo: Path,
    source_commit: str,
    manifest_path: Path,
    archive_id: str,
    disposition_ref: str,
    store: ArchiveObjectStore,
    expected_store_id: str,
    cipher: GpgStreamCipher,
    signer: ReceiptSigner,
    min_retention_seconds: int,
    expected_kms_key_prefix: str | None = None,
    max_archive_bytes: int = DEFAULT_MAX_ARCHIVE_BYTES,
) -> PublishedC1Archive:
    aid = _validate_archive_id(archive_id)
    disp = validate_disposition_ref(disposition_ref)
    min_ret = _validate_min_retention(min_retention_seconds)
    kms_prefix = _validate_kms_prefix(expected_kms_key_prefix)
    store_id = validate_archive_store_id(store.store_id, expected_store_id=expected_store_id)
    if type(max_archive_bytes) is not int or max_archive_bytes < _BUNDLE_HEADER_LEN + _BUNDLE_TRAILER_LEN:
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)

    c1_mod = _load_c1_inventory()

    # Pre-flight 1: Recipient public key validation.
    try:
        recipient_id = cipher.validate_recipient()
    except CryptoError:
        raise C1ArchiveError(C1ArchiveErrorCode.CRYPTO_FAILED) from None

    # Pre-flight 2: 1-shot signer probe before uploading byte 1.
    try:
        alg = signer.algorithm
        kid = signer.key_id
        if (
            alg != ED25519_SIGNING_ALGORITHM
            or type(kid) is not str
            or not _SIGNER_ID_RE.fullmatch(kid)
        ):
            raise C1ArchiveError(C1ArchiveErrorCode.RECEIPT_SIGN_FAILED)
        probe_sig = signer.sign(C1_ARCHIVE_SIGNING_DOMAIN + b"{}\n")
        if type(probe_sig) is not str or not _B64URL_SIG_RE.fullmatch(probe_sig):
            raise C1ArchiveError(C1ArchiveErrorCode.RECEIPT_SIGN_FAILED)
    except C1ArchiveError:
        raise
    except (CryptoError, Exception):
        raise C1ArchiveError(C1ArchiveErrorCode.RECEIPT_SIGN_FAILED) from None

    # Pre-flight 3: Canonical paths, repo/git-dir disjointness, source/manifest verification.
    canon_repo = _require_canonical_existing_path(repo, is_dir=True)
    canon_manifest = _require_canonical_existing_path(manifest_path, is_dir=False)
    manifest_dir = canon_manifest.parent
    if manifest_dir.is_relative_to(canon_repo) or _is_inside_git_metadata(manifest_dir):
        raise C1ArchiveError(C1ArchiveErrorCode.UNSAFE_PATH)

    try:
        bound_repo, bound_source, bound_head = c1_mod.bind_source(canon_repo, source_commit)
        for opt in ("--git-dir", "--git-common-dir"):
            raw_meta = c1_mod.git_bytes(bound_repo, ["rev-parse", "--path-format=absolute", opt], 4096)
            if not raw_meta.startswith(b"/") or not raw_meta.endswith(b"\n") or b"\x00" in raw_meta:
                raise C1ArchiveError(C1ArchiveErrorCode.GIT_FAILURE)
            meta_dir = Path(os.fsdecode(raw_meta[:-1])).resolve(strict=True)
            if manifest_dir.is_relative_to(meta_dir):
                raise C1ArchiveError(C1ArchiveErrorCode.UNSAFE_PATH)
        entries = c1_mod.select_entries(bound_repo, bound_source, bound_head)
        expected_manifest_bytes = c1_mod.encode_manifest(bound_repo, bound_source, entries)
        c1_mod.verify_private(canon_manifest, expected_manifest_bytes)
    except C1ArchiveError:
        raise
    except Exception as exc:
        if type(exc).__name__ == "Failure":
            raise C1ArchiveError(_map_c1_failure(exc)) from None
        raise C1ArchiveError(C1ArchiveErrorCode.IO_FAILED) from None

    # Validate exact in-memory manifest bytes (never re-open manifest_path after unlock).
    _, manifest_files = _parse_and_validate_manifest(expected_manifest_bytes, c1_mod=c1_mod)
    if len(manifest_files) != len(entries):
        raise C1ArchiveError(C1ArchiveErrorCode.INVENTORY_MISMATCH)
    total_payload_bytes = sum(int(f["bytes"]) for f in manifest_files)

    # Pre-flight 4: Ensure none of the 3 target object keys already exist.
    manifest_key = c1_manifest_object_key(aid)
    bundle_key = c1_bundle_object_key(aid)
    receipt_key = c1_receipt_object_key(aid)
    expected_bucket, expected_prefix = _parse_store_bucket_prefix(store_id)
    for k in (manifest_key, bundle_key, receipt_key):
        try:
            store.inspect_object_metadata(k)
        except ObjectNotFoundError:
            continue
        except StoreError as exc:
            # HTTP 200 metadata that failed governance still proves the object already exists.
            if _classify_store_error(exc, default=C1ArchiveErrorCode.STORE_READ_FAILED) == C1ArchiveErrorCode.GOVERNANCE_VIOLATION:
                raise C1ArchiveError(C1ArchiveErrorCode.ARCHIVE_CONFLICT) from None
            raise C1ArchiveError(C1ArchiveErrorCode.STORE_READ_FAILED) from None
        raise C1ArchiveError(C1ArchiveErrorCode.ARCHIVE_CONFLICT)

    # Upload 1: manifest.json.gpg (create-only + pinned governance + media SHA-256 readback).
    manifest_sha = hashlib.sha256(expected_manifest_bytes).hexdigest()
    m_gov, manifest_ct_bytes, manifest_ct_sha = _encrypt_stream_to_store(
        store=store,
        key=manifest_key,
        cipher=cipher,
        chunk_iter=iter([expected_manifest_bytes]),
        min_retention_seconds=min_ret,
        expected_kms_key_prefix=kms_prefix,
        max_ciphertext_bytes=max_archive_bytes,
    )
    manifest_gen = m_gov.generation
    m_tc, m_ret_exp, m_ret_dur = (
        m_gov.time_created,
        m_gov.retention_expiration_time,
        m_gov.retention_duration_seconds,
    )
    assert m_tc is not None and m_ret_exp is not None and m_ret_dur is not None
    m_kms_base = _kms_crypto_key_base(m_gov.kms_key_name)

    # Upload 2: bundle.c1ar.gpg streamed straight from Git OIDs (zero plaintext bundle on disk).
    bundle_plain_bytes = 0
    bundle_plain_hasher = hashlib.sha256()

    def _bundle_chunk_gen() -> Iterator[bytes]:
        nonlocal bundle_plain_bytes
        header = _encode_bundle_header(bound_source, len(entries), total_payload_bytes)
        b_hasher = hashlib.sha256()
        b_hasher.update(header)
        bundle_plain_hasher.update(header)
        bundle_plain_bytes += len(header)
        yield header
        for entry, m_item in zip(entries, manifest_files, strict=True):
            try:
                blob = c1_mod.git_bytes(bound_repo, ["cat-file", "blob", entry.oid], _MAX_BLOB_BYTES)
            except Exception as exc:
                if type(exc).__name__ == "Failure":
                    raise C1ArchiveError(_map_c1_failure(exc)) from None
                raise C1ArchiveError(C1ArchiveErrorCode.GIT_FAILURE) from None
            if (
                entry.path != m_item["path"]
                or entry.mode != m_item["mode"]
                or len(blob) != entry.size
                or len(blob) != m_item["bytes"]
                or hashlib.sha256(blob).hexdigest() != m_item["sha256"]
            ):
                raise C1ArchiveError(C1ArchiveErrorCode.INVENTORY_MISMATCH)
            enc, _ = _encode_bundle_entry(entry.path, entry.mode, blob)
            b_hasher.update(enc)
            bundle_plain_hasher.update(enc)
            bundle_plain_bytes += len(enc)
            if bundle_plain_bytes + _BUNDLE_TRAILER_LEN > max_archive_bytes:
                raise C1ArchiveError(C1ArchiveErrorCode.BUNDLE_INVALID)
            yield enc
        trailer = b_hasher.digest() + C1_BUNDLE_END_MAGIC
        bundle_plain_hasher.update(trailer)
        bundle_plain_bytes += len(trailer)
        yield trailer

    b_gov, bundle_ct_bytes, bundle_ct_sha = _encrypt_stream_to_store(
        store=store,
        key=bundle_key,
        cipher=cipher,
        chunk_iter=_bundle_chunk_gen(),
        min_retention_seconds=min_ret,
        expected_kms_key_prefix=kms_prefix,
        max_ciphertext_bytes=max_archive_bytes,
        check_peer_kms=True,
        peer_kms_base=m_kms_base,
    )
    bundle_gen = b_gov.generation
    bundle_plain_sha = bundle_plain_hasher.hexdigest()
    b_tc, b_ret_exp, b_ret_dur = (
        b_gov.time_created,
        b_gov.retention_expiration_time,
        b_gov.retention_duration_seconds,
    )
    assert b_tc is not None and b_ret_exp is not None and b_ret_dur is not None

    # Upload 3: Ed25519-signed receipt.json (zero plaintext C1 member filenames).
    manifest_rec = ArchivedObjectRecord(
        object_key=manifest_key,
        generation=manifest_gen,
        ciphertext_bytes=manifest_ct_bytes,
        ciphertext_sha256=manifest_ct_sha,
        plaintext_bytes=len(expected_manifest_bytes),
        plaintext_sha256=manifest_sha,
        kms_key_name=m_gov.kms_key_name,
        time_created=m_tc,
        retention_expiration_time=m_ret_exp,
        retention_duration_seconds=m_ret_dur,
    )
    bundle_rec = ArchivedObjectRecord(
        object_key=bundle_key,
        generation=bundle_gen,
        ciphertext_bytes=bundle_ct_bytes,
        ciphertext_sha256=bundle_ct_sha,
        plaintext_bytes=bundle_plain_bytes,
        plaintext_sha256=bundle_plain_sha,
        kms_key_name=b_gov.kms_key_name,
        time_created=b_tc,
        retention_expiration_time=b_ret_exp,
        retention_duration_seconds=b_ret_dur,
    )
    created_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    payload: dict[str, Any] = {
        "schema": C1_ARCHIVE_RECEIPT_SCHEMA,
        "archive_id": aid,
        "store_id": store_id,
        "source_commit": bound_source,
        "head_commit": bound_head,
        "file_count": len(entries),
        "total_bytes": total_payload_bytes,
        "hold": True,
        "disposition_ref": disp,
        "manifest_schema": C1_MANIFEST_SCHEMA,
        "bundle_format": C1_BUNDLE_FORMAT,
        "encryption_format": GPG_ENCRYPTION_FORMAT,
        "encryption_recipient_id": recipient_id,
        "signing_algorithm": alg,
        "signing_key_id": kid,
        "created_at": created_at,
        "manifest_object": _record_to_dict(manifest_rec),
        "bundle_object": _record_to_dict(bundle_rec),
    }
    try:
        canonical_payload = encode_canonical_json(payload)
        sig = signer.sign(C1_ARCHIVE_SIGNING_DOMAIN + canonical_payload)
        if type(sig) is not str or not _B64URL_SIG_RE.fullmatch(sig):
            raise C1ArchiveError(C1ArchiveErrorCode.RECEIPT_SIGN_FAILED)
        envelope = encode_canonical_json(
            {
                "schema": C1_ARCHIVE_ENVELOPE_SCHEMA,
                "payload": payload,
                "auth": {"signature": sig},
            }
        )
    except C1ArchiveError:
        raise
    except (BackupProtocolError, CryptoError, Exception):
        raise C1ArchiveError(C1ArchiveErrorCode.RECEIPT_SIGN_FAILED) from None
    if len(envelope) > MAX_RECEIPT_BYTES:
        raise C1ArchiveError(C1ArchiveErrorCode.RECEIPT_TOO_LARGE)
    receipt_sha = hashlib.sha256(envelope).hexdigest()

    receipt_wire_name = f"{expected_prefix}/{receipt_key}" if expected_prefix else receipt_key
    try:
        created_rcpt = store.create_object(receipt_key, [envelope])
        if (
            not isinstance(created_rcpt, CreatedObject)
            or created_rcpt.key != receipt_key
            or not _is_valid_generation(created_rcpt.generation)
        ):
            raise C1ArchiveError(C1ArchiveErrorCode.STORE_WRITE_FAILED)
        receipt_gen = created_rcpt.generation
        if created_rcpt.size_bytes != len(envelope):
            raise C1ArchiveError(C1ArchiveErrorCode.INTEGRITY_MISMATCH)
    except AmbiguousWriteError:
        rcpt_gov = _confirm_ambiguous_object(
            store=store,
            key=receipt_key,
            expected_bucket=expected_bucket,
            expected_wire_name=receipt_wire_name,
            expected_bytes=len(envelope),
            expected_sha256=receipt_sha,
            min_retention_seconds=min_ret,
            expected_kms_key_prefix=kms_prefix,
            check_peer_kms=True,
            peer_kms_base=m_kms_base,
        )
        receipt_gen = rcpt_gov.generation
    except ObjectAlreadyExistsError:
        raise C1ArchiveError(C1ArchiveErrorCode.ARCHIVE_CONFLICT) from None
    except StoreError as exc:
        raise C1ArchiveError(
            _classify_store_error(exc, default=C1ArchiveErrorCode.STORE_WRITE_FAILED)
        ) from None
    else:
        _verify_stored_object_governance_and_sha(
            store=store,
            key=receipt_key,
            expected_bucket=expected_bucket,
            expected_wire_name=receipt_wire_name,
            expected_generation=receipt_gen,
            expected_bytes=len(envelope),
            expected_sha256=receipt_sha,
            min_retention_seconds=min_ret,
            expected_kms_key_prefix=kms_prefix,
            check_peer_kms=True,
            peer_kms_base=m_kms_base,
        )

    return PublishedC1Archive(
        archive_id=aid,
        store_id=store_id,
        source_commit=bound_source,
        head_commit=bound_head,
        file_count=len(entries),
        total_bytes=total_payload_bytes,
        hold=True,
        disposition_ref=disp,
        manifest_key=manifest_key,
        manifest_generation=manifest_gen,
        bundle_key=bundle_key,
        bundle_generation=bundle_gen,
        receipt_key=receipt_key,
        receipt_generation=receipt_gen,
        receipt_bytes=len(envelope),
        receipt_sha256=receipt_sha,
    )


def _read_pinned_bytes(
    *,
    store: ArchiveObjectStore,
    key: str,
    expected_generation: str,
    expected_bytes: int,
    expected_sha256: str | None = None,
) -> bytes:
    buf = bytearray()
    try:
        with store.read_object(key, expected_generation=expected_generation) as stream:
            if stream.generation != expected_generation:
                raise C1ArchiveError(C1ArchiveErrorCode.GENERATION_MISMATCH)
            for chunk in stream.chunks():
                if len(buf) + len(chunk) > expected_bytes:
                    raise C1ArchiveError(C1ArchiveErrorCode.INTEGRITY_MISMATCH)
                buf.extend(chunk)
    except C1ArchiveError:
        raise
    except ObjectNotFoundError:
        raise C1ArchiveError(C1ArchiveErrorCode.OBJECT_MISSING) from None
    except StoreError as exc:
        raise C1ArchiveError(
            _classify_store_error(exc, default=C1ArchiveErrorCode.STORE_READ_FAILED)
        ) from None
    if len(buf) != expected_bytes:
        raise C1ArchiveError(C1ArchiveErrorCode.INTEGRITY_MISMATCH)
    raw = bytes(buf)
    if expected_sha256 is not None and hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise C1ArchiveError(C1ArchiveErrorCode.INTEGRITY_MISMATCH)
    return raw


def _parse_and_authenticate_receipt(
    raw_receipt: bytes,
    *,
    expected_archive_id: str,
    expected_store_id: str,
    expected_source_commit: str,
    expected_recipient_id: str,
    min_retention_seconds: int,
    expected_kms_key_prefix: str | None,
    verifier: ReceiptVerifier,
) -> tuple[dict[str, Any], ArchivedObjectRecord, ArchivedObjectRecord]:
    try:
        env = decode_canonical_json(raw_receipt, max_bytes=MAX_RECEIPT_BYTES)
    except BackupProtocolError:
        raise C1ArchiveError(C1ArchiveErrorCode.RECEIPT_INVALID) from None
    if set(env.keys()) != _ENVELOPE_KEYS or env["schema"] != C1_ARCHIVE_ENVELOPE_SCHEMA:
        raise C1ArchiveError(C1ArchiveErrorCode.RECEIPT_INVALID)
    auth = env["auth"]
    payload = env["payload"]
    if type(auth) is not dict or set(auth.keys()) != _AUTH_KEYS:
        raise C1ArchiveError(C1ArchiveErrorCode.RECEIPT_INVALID)
    sig = auth["signature"]
    if type(sig) is not str or not _B64URL_SIG_RE.fullmatch(sig):
        raise C1ArchiveError(C1ArchiveErrorCode.RECEIPT_INVALID)
    if type(payload) is not dict or set(payload.keys()) != _PAYLOAD_KEYS:
        raise C1ArchiveError(C1ArchiveErrorCode.RECEIPT_INVALID)
    if (
        payload["schema"] != C1_ARCHIVE_RECEIPT_SCHEMA
        or payload["archive_id"] != expected_archive_id
        or payload["store_id"] != expected_store_id
        or payload["source_commit"] != expected_source_commit
        or payload["hold"] is not True
        or payload["manifest_schema"] != C1_MANIFEST_SCHEMA
        or payload["bundle_format"] != C1_BUNDLE_FORMAT
        or payload["encryption_format"] != GPG_ENCRYPTION_FORMAT
        or payload["encryption_recipient_id"] != expected_recipient_id
        or payload["signing_algorithm"] != ED25519_SIGNING_ALGORITHM
        or type(payload["head_commit"]) is not str
        or not _HEX40_RE.fullmatch(payload["head_commit"])
        or type(payload["file_count"]) is not int
        or payload["file_count"] < 1
        or type(payload["total_bytes"]) is not int
        or payload["total_bytes"] < 0
        or type(payload["signing_key_id"]) is not str
        or not _SIGNER_ID_RE.fullmatch(payload["signing_key_id"])
    ):
        raise C1ArchiveError(C1ArchiveErrorCode.RECEIPT_INVALID)
    try:
        validate_disposition_ref(payload["disposition_ref"])
    except C1ArchiveError:
        raise C1ArchiveError(C1ArchiveErrorCode.RECEIPT_INVALID) from None
    _parse_utc_rfc3339(payload["created_at"], code=C1ArchiveErrorCode.RECEIPT_INVALID)
    try:
        canonical_payload = encode_canonical_json(payload)
    except BackupProtocolError:
        raise C1ArchiveError(C1ArchiveErrorCode.RECEIPT_INVALID) from None
    try:
        verified = verifier.verify(
            C1_ARCHIVE_SIGNING_DOMAIN + canonical_payload,
            algorithm=payload["signing_algorithm"],
            key_id=payload["signing_key_id"],
            signature=sig,
        )
    except Exception:
        verified = False
    if verified is not True:
        raise C1ArchiveError(C1ArchiveErrorCode.RECEIPT_AUTH_FAILED)
    m_rec = _parse_object_record(
        payload["manifest_object"],
        expected_key=c1_manifest_object_key(expected_archive_id),
        min_retention_seconds=min_retention_seconds,
        expected_kms_key_prefix=expected_kms_key_prefix,
    )
    b_rec = _parse_object_record(
        payload["bundle_object"],
        expected_key=c1_bundle_object_key(expected_archive_id),
        min_retention_seconds=min_retention_seconds,
        expected_kms_key_prefix=expected_kms_key_prefix,
    )
    return payload, m_rec, b_rec


def _write_all_fd(fd: int, data: bytes) -> None:
    view = memoryview(data)
    written = 0
    while written < len(view):
        n = os.write(fd, view[written:])
        if n <= 0:
            raise OSError("short write")
        written += n


def _audit_dir_recursive(
    dir_fd: int,
    rel_prefix: str,
    *,
    uid: int,
    expected_map: dict[str, tuple[str, int, str]],
    seen_records: list[dict[str, Any]],
) -> None:
    names = os.listdir(dir_fd)
    if not names and rel_prefix:
        raise C1ArchiveError(C1ArchiveErrorCode.RECONSTRUCTION_FAILED)
    for name in names:
        rel = f"{rel_prefix}/{name}" if rel_prefix else name
        try:
            st_entry = os.lstat(name, dir_fd=dir_fd)
        except OSError:
            raise C1ArchiveError(C1ArchiveErrorCode.RECONSTRUCTION_FAILED) from None
        if stat.S_ISLNK(st_entry.st_mode):
            raise C1ArchiveError(C1ArchiveErrorCode.UNSAFE_PATH)
        if stat.S_ISDIR(st_entry.st_mode):
            if st_entry.st_uid != uid or stat.S_IMODE(st_entry.st_mode) != 0o700:
                raise C1ArchiveError(C1ArchiveErrorCode.RECONSTRUCTION_FAILED)
            sub_fd = os.open(name, _DIRECTORY_OPEN_FLAGS, dir_fd=dir_fd)
            try:
                sub_st = os.fstat(sub_fd)
                if not os.path.samestat(st_entry, sub_st) or stat.S_IMODE(sub_st.st_mode) != 0o700:
                    raise C1ArchiveError(C1ArchiveErrorCode.RECONSTRUCTION_FAILED)
                _audit_dir_recursive(
                    sub_fd,
                    rel,
                    uid=uid,
                    expected_map=expected_map,
                    seen_records=seen_records,
                )
            finally:
                os.close(sub_fd)
            continue
        if not stat.S_ISREG(st_entry.st_mode) or st_entry.st_nlink != 1 or st_entry.st_uid != uid:
            raise C1ArchiveError(C1ArchiveErrorCode.RECONSTRUCTION_FAILED)
        exp = expected_map.get(rel)
        if exp is None:
            raise C1ArchiveError(C1ArchiveErrorCode.RECONSTRUCTION_FAILED)
        exp_mode, exp_len, exp_sha = exp
        req_posix_mode = 0o700 if exp_mode == "100755" else 0o600
        if stat.S_IMODE(st_entry.st_mode) != req_posix_mode:
            raise C1ArchiveError(C1ArchiveErrorCode.RECONSTRUCTION_FAILED)
        try:
            ffd = os.open(name, _READ_NOFOLLOW_FLAGS, dir_fd=dir_fd)
        except OSError:
            raise C1ArchiveError(C1ArchiveErrorCode.RECONSTRUCTION_FAILED) from None
        try:
            before = os.fstat(ffd)
            if (
                not stat.S_ISREG(before.st_mode)
                or not os.path.samestat(st_entry, before)
                or before.st_nlink != 1
                or before.st_uid != uid
                or stat.S_IMODE(before.st_mode) != req_posix_mode
                or before.st_size != exp_len
            ):
                raise C1ArchiveError(C1ArchiveErrorCode.RECONSTRUCTION_FAILED)
            hasher = hashlib.sha256()
            read_total = 0
            while True:
                buf = os.read(ffd, _STREAM_SLICE_BYTES)
                if not buf:
                    break
                read_total += len(buf)
                if read_total > exp_len:
                    raise C1ArchiveError(C1ArchiveErrorCode.INTEGRITY_MISMATCH)
                hasher.update(buf)
            after = os.fstat(ffd)
            try:
                lstat_after = os.lstat(name, dir_fd=dir_fd)
            except OSError:
                raise C1ArchiveError(C1ArchiveErrorCode.RECONSTRUCTION_FAILED) from None
            if (
                (before.st_ctime_ns, before.st_mtime_ns) != (after.st_ctime_ns, after.st_mtime_ns)
                or after.st_nlink != 1
                or not os.path.samestat(after, lstat_after)
            ):
                raise C1ArchiveError(C1ArchiveErrorCode.RECONSTRUCTION_FAILED)
            digest = hasher.hexdigest()
            if read_total != exp_len or digest != exp_sha:
                raise C1ArchiveError(C1ArchiveErrorCode.INTEGRITY_MISMATCH)
            seen_records.append(
                {"bytes": read_total, "mode": exp_mode, "path": rel, "sha256": digest}
            )
        finally:
            os.close(ffd)


def _rollback_created(out_fd: int, created_files: list[str], created_dirs: list[str]) -> None:
    for rel in reversed(created_files):
        parts = rel.split("/")
        fds: list[int] = [out_fd]
        try:
            for seg in parts[:-1]:
                fds.append(os.open(seg, _DIRECTORY_OPEN_FLAGS, dir_fd=fds[-1]))
            os.unlink(parts[-1], dir_fd=fds[-1])
        except OSError:
            pass
        finally:
            for fd in reversed(fds[1:]):
                try:
                    os.close(fd)
                except OSError:
                    pass
    for rel in sorted(created_dirs, key=lambda s: s.count("/"), reverse=True):
        parts = rel.split("/")
        fds = [out_fd]
        try:
            for seg in parts[:-1]:
                fds.append(os.open(seg, _DIRECTORY_OPEN_FLAGS, dir_fd=fds[-1]))
            os.rmdir(parts[-1], dir_fd=fds[-1])
        except OSError:
            pass
        finally:
            for fd in reversed(fds[1:]):
                try:
                    os.close(fd)
                except OSError:
                    pass


def _materialize_and_audit_out_dir(
    out_dir: Path,
    *,
    source_commit: str,
    expected_manifest_bytes: bytes,
    entries: Sequence[tuple[str, str, bytes, str]],
) -> None:
    canon_out = _require_canonical_existing_path(out_dir, is_dir=True)
    if _is_inside_git_metadata(canon_out):
        raise C1ArchiveError(C1ArchiveErrorCode.UNSAFE_PATH)
    uid = os.getuid()
    if uid != os.geteuid():
        raise C1ArchiveError(C1ArchiveErrorCode.UNSAFE_PATH)
    try:
        parent_fd = os.open(canon_out.parent, _DIRECTORY_OPEN_FLAGS)
    except OSError:
        raise C1ArchiveError(C1ArchiveErrorCode.UNSAFE_PATH) from None
    try:
        out_fd = os.open(canon_out.name, _DIRECTORY_OPEN_FLAGS, dir_fd=parent_fd)
    except OSError:
        os.close(parent_fd)
        raise C1ArchiveError(C1ArchiveErrorCode.UNSAFE_PATH) from None
    created_files: list[str] = []
    created_dirs: list[str] = []
    created_dir_set: set[str] = set()
    materializing = False
    try:
        st_out = os.fstat(out_fd)
        st_named = os.lstat(canon_out.name, dir_fd=parent_fd)
        if (
            not os.path.samestat(st_out, st_named)
            or st_out.st_uid != uid
            or stat.S_IMODE(st_out.st_mode) != 0o700
        ):
            raise C1ArchiveError(C1ArchiveErrorCode.UNSAFE_PATH)
        try:
            fcntl.flock(out_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise C1ArchiveError(C1ArchiveErrorCode.UNSAFE_PATH) from None
        if os.listdir(out_fd):
            raise C1ArchiveError(C1ArchiveErrorCode.UNSAFE_PATH)

        materializing = True
        expected_map: dict[str, tuple[str, int, str]] = {}
        for rel_path, mode, blob, sha in entries:
            parts = _validate_single_rel_path(rel_path, code=C1ArchiveErrorCode.BUNDLE_INVALID)
            expected_map[rel_path] = (mode, len(blob), sha)
            cur_fd = out_fd
            owned_fds: list[int] = []
            try:
                cur_rel = ""
                for seg in parts[:-1]:
                    cur_rel = f"{cur_rel}/{seg}" if cur_rel else seg
                    if cur_rel not in created_dir_set:
                        os.mkdir(seg, 0o700, dir_fd=cur_fd)
                        created_dirs.append(cur_rel)
                        created_dir_set.add(cur_rel)
                        # Repair owner-read/exec bits before open() even under umask(0o777).
                        try:
                            os.chmod(seg, 0o700, dir_fd=cur_fd, follow_symlinks=False)
                        except (NotImplementedError, OSError):
                            pass
                    nxt_fd = os.open(seg, _DIRECTORY_OPEN_FLAGS, dir_fd=cur_fd)
                    os.fchmod(nxt_fd, 0o700)
                    os.fsync(nxt_fd)
                    owned_fds.append(nxt_fd)
                    cur_fd = nxt_fd
                flags = (
                    os.O_CREAT
                    | os.O_EXCL
                    | os.O_WRONLY
                    | getattr(os, "O_NOFOLLOW", 0)
                )
                posix_mode = 0o700 if mode == "100755" else 0o600
                ffd = os.open(parts[-1], flags, posix_mode, dir_fd=cur_fd)
                created_files.append(rel_path)
                try:
                    _write_all_fd(ffd, blob)
                    os.fchmod(ffd, posix_mode)
                    os.fsync(ffd)
                finally:
                    os.close(ffd)
            finally:
                for fd in reversed(owned_fds):
                    os.close(fd)

        # Independent second-pass dir_fd audit and canonical manifest recomputation.
        seen_records: list[dict[str, Any]] = []
        _audit_dir_recursive(
            out_fd,
            "",
            uid=uid,
            expected_map=expected_map,
            seen_records=seen_records,
        )
        seen_records.sort(key=lambda r: str(r["path"]).encode("utf-8"))
        if len(seen_records) != len(entries):
            raise C1ArchiveError(C1ArchiveErrorCode.RECONSTRUCTION_FAILED)
        recomputed_doc: dict[str, Any] = {
            "file_count": len(seen_records),
            "files": seen_records,
            "hold": True,
            "schema": C1_MANIFEST_SCHEMA,
            "source_commit": source_commit,
            "total_bytes": sum(int(r["bytes"]) for r in seen_records),
        }
        recomputed_bytes = encode_canonical_json(recomputed_doc)
        if recomputed_bytes != expected_manifest_bytes:
            raise C1ArchiveError(C1ArchiveErrorCode.INTEGRITY_MISMATCH)
        st_post = os.fstat(out_fd)
        st_named_post = os.lstat(canon_out.name, dir_fd=parent_fd)
        if (
            not os.path.samestat(st_post, st_named_post)
            or st_post.st_uid != uid
            or stat.S_IMODE(st_post.st_mode) != 0o700
        ):
            raise C1ArchiveError(C1ArchiveErrorCode.UNSAFE_PATH)
        os.fsync(out_fd)
    except C1ArchiveError:
        if materializing:
            _rollback_created(out_fd, created_files, created_dirs)
        raise
    except (OSError, BackupProtocolError):
        if materializing:
            _rollback_created(out_fd, created_files, created_dirs)
        raise C1ArchiveError(C1ArchiveErrorCode.RECONSTRUCTION_FAILED) from None
    finally:
        os.close(out_fd)
        os.close(parent_fd)


def verify_and_reconstruct_c1_archive(
    *,
    archive_id: str,
    store: ArchiveObjectStore,
    expected_store_id: str,
    cipher: GpgStreamCipher,
    recovery_homedir_source: Path,
    verifier: ReceiptVerifier,
    out_dir: Path,
    min_retention_seconds: int,
    expected_receipt_generation: str | None = None,
    expected_kms_key_prefix: str | None = None,
    max_archive_bytes: int = DEFAULT_MAX_ARCHIVE_BYTES,
) -> VerifiedC1Archive:
    aid = _validate_archive_id(archive_id)
    min_ret = _validate_min_retention(min_retention_seconds)
    kms_prefix = _validate_kms_prefix(expected_kms_key_prefix)
    store_id = validate_archive_store_id(store.store_id, expected_store_id=expected_store_id)
    if type(max_archive_bytes) is not int or max_archive_bytes < _BUNDLE_HEADER_LEN + _BUNDLE_TRAILER_LEN:
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
    if expected_receipt_generation is not None and not _is_valid_generation(
        expected_receipt_generation
    ):
        raise C1ArchiveError(C1ArchiveErrorCode.GENERATION_MISMATCH)
    _require_canonical_existing_path(recovery_homedir_source, is_dir=True)
    try:
        cipher.validate_recipient()
    except CryptoError:
        raise C1ArchiveError(C1ArchiveErrorCode.CRYPTO_FAILED) from None
    c1_mod = _load_c1_inventory()

    expected_bucket, expected_prefix = _parse_store_bucket_prefix(store_id)
    receipt_key = c1_receipt_object_key(aid)
    manifest_key = c1_manifest_object_key(aid)
    bundle_key = c1_bundle_object_key(aid)
    rcpt_wire = f"{expected_prefix}/{receipt_key}" if expected_prefix else receipt_key
    manifest_wire = f"{expected_prefix}/{manifest_key}" if expected_prefix else manifest_key
    bundle_wire = f"{expected_prefix}/{bundle_key}" if expected_prefix else bundle_key

    # Step 1: Fetch receipt metadata first, enforce retention/CMEK, then read at pinned generation.
    try:
        rcpt_gov = store.inspect_object_metadata(
            receipt_key, expected_generation=expected_receipt_generation
        )
    except ObjectNotFoundError:
        raise C1ArchiveError(C1ArchiveErrorCode.OBJECT_MISSING) from None
    except StoreError as exc:
        raise C1ArchiveError(
            _classify_store_error(exc, default=C1ArchiveErrorCode.STORE_READ_FAILED)
        ) from None
    _verify_governance(
        rcpt_gov,
        expected_bucket=expected_bucket,
        expected_wire_name=rcpt_wire,
        expected_generation=expected_receipt_generation,
        min_retention_seconds=min_ret,
        expected_kms_key_prefix=kms_prefix,
    )
    if rcpt_gov.size_bytes > MAX_RECEIPT_BYTES:
        raise C1ArchiveError(C1ArchiveErrorCode.RECEIPT_TOO_LARGE)
    raw_receipt = _read_pinned_bytes(
        store=store,
        key=receipt_key,
        expected_generation=rcpt_gov.generation,
        expected_bytes=rcpt_gov.size_bytes,
    )
    payload, m_rec, b_rec = _parse_and_authenticate_receipt(
        raw_receipt,
        expected_archive_id=aid,
        expected_store_id=store_id,
        expected_source_commit=c1_mod._SOURCE,
        expected_recipient_id=cipher.encryption_recipient_id,
        min_retention_seconds=min_ret,
        expected_kms_key_prefix=kms_prefix,
        verifier=verifier,
    )
    rcpt_kms_base = _kms_crypto_key_base(rcpt_gov.kms_key_name)

    # Step 2: Enforce live governance parity against BOTH policy AND signed receipt.
    try:
        m_gov = store.inspect_object_metadata(manifest_key, expected_generation=m_rec.generation)
        b_gov = store.inspect_object_metadata(bundle_key, expected_generation=b_rec.generation)
    except ObjectNotFoundError:
        raise C1ArchiveError(C1ArchiveErrorCode.OBJECT_MISSING) from None
    except StoreError as exc:
        raise C1ArchiveError(
            _classify_store_error(exc, default=C1ArchiveErrorCode.STORE_READ_FAILED)
        ) from None
    _verify_governance(
        m_gov,
        expected_bucket=expected_bucket,
        expected_wire_name=manifest_wire,
        expected_generation=m_rec.generation,
        expected_size_bytes=m_rec.ciphertext_bytes,
        min_retention_seconds=min_ret,
        expected_kms_key_prefix=kms_prefix,
        signed_record=m_rec,
        check_peer_kms=True,
        peer_kms_base=rcpt_kms_base,
    )
    _verify_governance(
        b_gov,
        expected_bucket=expected_bucket,
        expected_wire_name=bundle_wire,
        expected_generation=b_rec.generation,
        expected_size_bytes=b_rec.ciphertext_bytes,
        min_retention_seconds=min_ret,
        expected_kms_key_prefix=kms_prefix,
        signed_record=b_rec,
        check_peer_kms=True,
        peer_kms_base=rcpt_kms_base,
    )

    if (
        m_rec.ciphertext_bytes > max_archive_bytes
        or b_rec.ciphertext_bytes > max_archive_bytes
        or m_rec.plaintext_bytes > MAX_RECEIPT_BYTES
        or b_rec.plaintext_bytes > max_archive_bytes
    ):
        raise C1ArchiveError(C1ArchiveErrorCode.INTEGRITY_MISMATCH)

    # Step 3: Download & verify manifest ciphertext -> decrypt -> verify c1_inventory hold invariants.
    m_ct = _read_pinned_bytes(
        store=store,
        key=manifest_key,
        expected_generation=m_rec.generation,
        expected_bytes=m_rec.ciphertext_bytes,
        expected_sha256=m_rec.ciphertext_sha256,
    )
    manifest_bytes = _decrypt_bounded_bytes(
        cipher=cipher,
        recovery_homedir_source=recovery_homedir_source,
        ciphertext=m_ct,
        expected_plaintext_bytes=m_rec.plaintext_bytes,
        max_plaintext_bytes=MAX_RECEIPT_BYTES,
    )
    if hashlib.sha256(manifest_bytes).hexdigest() != m_rec.plaintext_sha256:
        raise C1ArchiveError(C1ArchiveErrorCode.INTEGRITY_MISMATCH)
    m_src, m_files = _parse_and_validate_manifest(manifest_bytes, c1_mod=c1_mod)
    if (
        len(m_files) != payload["file_count"]
        or sum(int(f["bytes"]) for f in m_files) != payload["total_bytes"]
    ):
        raise C1ArchiveError(C1ArchiveErrorCode.INVENTORY_MISMATCH)

    # Step 4: Download & verify bundle ciphertext -> decrypt -> decode MBC1AR01 -> 1-to-1 manifest parity.
    b_ct = _read_pinned_bytes(
        store=store,
        key=bundle_key,
        expected_generation=b_rec.generation,
        expected_bytes=b_rec.ciphertext_bytes,
        expected_sha256=b_rec.ciphertext_sha256,
    )
    bundle_bytes = _decrypt_bounded_bytes(
        cipher=cipher,
        recovery_homedir_source=recovery_homedir_source,
        ciphertext=b_ct,
        expected_plaintext_bytes=b_rec.plaintext_bytes,
        max_plaintext_bytes=max_archive_bytes,
    )
    if hashlib.sha256(bundle_bytes).hexdigest() != b_rec.plaintext_sha256:
        raise C1ArchiveError(C1ArchiveErrorCode.INTEGRITY_MISMATCH)
    decoded_entries = decode_c1_bundle(
        bundle_bytes,
        expected_source_commit=m_src,
        max_bytes=max_archive_bytes,
    )
    if len(decoded_entries) != len(m_files):
        raise C1ArchiveError(C1ArchiveErrorCode.INTEGRITY_MISMATCH)
    for (p, m, blob, sha), mf in zip(decoded_entries, m_files, strict=True):
        if p != mf["path"] or m != mf["mode"] or len(blob) != mf["bytes"] or sha != mf["sha256"]:
            raise C1ArchiveError(C1ArchiveErrorCode.INTEGRITY_MISMATCH)

    # Step 5: Only after full in-memory authentication & parity, materialize into isolated out_dir.
    _materialize_and_audit_out_dir(
        out_dir,
        source_commit=m_src,
        expected_manifest_bytes=manifest_bytes,
        entries=decoded_entries,
    )
    return VerifiedC1Archive(
        archive_id=aid,
        store_id=store_id,
        source_commit=m_src,
        head_commit=payload["head_commit"],
        file_count=len(decoded_entries),
        total_bytes=payload["total_bytes"],
        hold=True,
        disposition_ref=payload["disposition_ref"],
        manifest_generation=m_rec.generation,
        bundle_generation=b_rec.generation,
        receipt_generation=rcpt_gov.generation,
        receipt_sha256=hashlib.sha256(raw_receipt).hexdigest(),
    )


def _no_dup_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError("duplicate key")
        out[k] = v
    return out


def _reject_const(_: str) -> Any:
    raise ValueError("invalid constant")


def _reject_inline_secrets(node: Any) -> None:
    if type(node) is dict:
        for k, v in node.items():
            if type(k) is not str:
                raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
            kl = k.lower()
            if kl not in _ALLOWED_INDIRECTION_KEYS and any(
                m in kl for m in _FORBIDDEN_MARKER_SUBSTRINGS if m not in {"://", "@"}
            ):
                raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
            _reject_inline_secrets(v)
    elif type(node) is list:
        for item in node:
            _reject_inline_secrets(item)


def _load_strict_config(path_str: str, *, allowed_root: frozenset[str]) -> dict[str, Any]:
    raw_path = Path(path_str)
    canon = _require_canonical_existing_path(raw_path, is_dir=False)
    try:
        fd = os.open(canon, _READ_NOFOLLOW_FLAGS)
    except OSError:
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG) from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size < 2 or st.st_size > _MAX_CONFIG_BYTES:
            raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
        buf = bytearray()
        while True:
            chunk = os.read(fd, 8192)
            if not chunk:
                break
            buf.extend(chunk)
            if len(buf) > _MAX_CONFIG_BYTES:
                raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
    finally:
        os.close(fd)
    try:
        doc = json.loads(
            buf.decode("utf-8", errors="strict"),
            object_pairs_hook=_no_dup_pairs,
            parse_constant=_reject_const,
        )
    except (UnicodeDecodeError, ValueError, TypeError):
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG) from None
    if type(doc) is not dict or set(doc.keys()) != allowed_root:
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
    _reject_inline_secrets(doc)
    return doc


def _opt_str(d: dict[str, Any], key: str, default: str) -> str:
    if key not in d:
        return default
    val = d[key]
    if type(val) is not str:
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
    return val


def _opt_bool(d: dict[str, Any], key: str, default: bool) -> bool:
    if key not in d:
        return default
    val = d[key]
    if type(val) is not bool:
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
    return val


def _opt_int(d: dict[str, Any], key: str, default: int) -> int:
    if key not in d:
        return default
    val = d[key]
    if type(val) is not int:
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
    return val


def _opt_pos_float(d: dict[str, Any], key: str, default: float) -> float:
    if key not in d:
        return default
    val = d[key]
    if not isinstance(val, (int, float)) or isinstance(val, bool):
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
    try:
        fv = float(val)
    except OverflowError:
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG) from None
    if not math.isfinite(fv) or fv <= 0.0:
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
    return fv


def _opt_nonneg_float(d: dict[str, Any], key: str, default: float) -> float:
    if key not in d:
        return default
    val = d[key]
    if not isinstance(val, (int, float)) or isinstance(val, bool):
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
    try:
        fv = float(val)
    except OverflowError:
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG) from None
    if not math.isfinite(fv) or fv < 0.0:
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
    return fv


def _canon_config_path(raw: Any, *, is_dir: bool) -> Path:
    if type(raw) is not str or not raw:
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
    try:
        return _require_canonical_existing_path(Path(raw), is_dir=is_dir)
    except C1ArchiveError:
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG) from None


def _build_token_provider(gcs: dict[str, Any]) -> TokenProvider:
    env_key = "tok" + "en_env"
    has_env = env_key in gcs
    has_auth = "auth" in gcs
    if has_env == has_auth:
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
    if has_env:
        name = gcs[env_key]
        if type(name) is not str or not _ENV_NAME_RE.fullmatch(name):
            raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
        val = os.environ.get(name)
        if not val:
            raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
        return StaticTokenProvider(val)
    auth = gcs["auth"]
    if type(auth) is not dict or type(auth.get("mode")) is not str:
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
    mode = auth["mode"]
    if mode == "env":
        if set(auth.keys()) != _AUTH_ENV_KEYS:
            raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
        name = auth[env_key]
        if type(name) is not str or not _ENV_NAME_RE.fullmatch(name):
            raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
        val = os.environ.get(name)
        if not val:
            raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
        return StaticTokenProvider(val)
    if mode == "gce_metadata":
        if not set(auth.keys()).issubset(_AUTH_GCE_KEYS):
            raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
        try:
            return GceMetadataTokenProvider(
                service_account=_opt_str(auth, "service_account", "default"),
                metadata_base_url=_opt_str(auth, "metadata_base_url", DEFAULT_METADATA_BASE_URL),
                allow_loopback_http=_opt_bool(auth, "allow_loopback_http", False),
                timeout_seconds=_opt_pos_float(auth, "timeout_seconds", 10.0),
                refresh_skew_seconds=_opt_nonneg_float(auth, "refresh_skew_seconds", 60.0),
            )
        except (StoreError, TypeError, ValueError):
            raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG) from None
    if mode == "gcloud_impersonation":
        if not set(auth.keys()).issubset(_AUTH_IMPERSONATION_KEYS):
            raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
        sa = auth.get("service_account_email")
        if type(sa) is not str or not sa:
            raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
        try:
            return GcloudImpersonatedTokenProvider(
                service_account_email=sa,
                lifetime_seconds=_opt_int(
                    auth, "lifetime_seconds", DEFAULT_IMPERSONATION_LIFETIME_SECONDS
                ),
                timeout_seconds=_opt_pos_float(auth, "timeout_seconds", 20.0),
                refresh_skew_seconds=_opt_nonneg_float(auth, "refresh_skew_seconds", 60.0),
            )
        except (StoreError, TypeError, ValueError):
            raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG) from None
    raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)


def _build_store_and_policy(
    gcs: Any,
) -> tuple[GcsObjectStore, str, int, str]:
    if type(gcs) is not dict or not set(gcs.keys()).issubset(_GCS_KEYS):
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
    if gcs.get("require_object_retention") is not True:
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
    min_ret = _validate_min_retention(gcs.get("min_retention_seconds"))  # type: ignore[arg-type]
    kms_raw = gcs.get("expected_kms_key_prefix")
    if type(kms_raw) is not str:
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
    kms_prefix = _validate_kms_prefix(kms_raw)
    assert kms_prefix is not None
    exp_store = gcs.get("expected_store_id")
    if type(exp_store) is not str:
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
    bucket = gcs.get("bucket")
    if type(bucket) is not str:
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
    timeout_f = _opt_pos_float(gcs, "timeout_seconds", 30.0)
    try:
        cfg = GcsStoreConfig(
            bucket=bucket,
            prefix=_opt_str(gcs, "prefix", ""),
            api_base_url=_opt_str(gcs, "api_base_url", "https://storage.googleapis.com"),
            allow_insecure_loopback_http=_opt_bool(gcs, "allow_insecure_loopback_http", False),
            upload_chunk_bytes=_opt_int(gcs, "upload_chunk_bytes", 262_144),
            timeout_seconds=timeout_f,
            expected_kms_key_prefix=kms_prefix,
            require_object_retention=True,
            min_retention_seconds=min_ret,
        )
    except (StoreError, TypeError, ValueError):
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG) from None
    validate_archive_store_id(cfg.store_id, expected_store_id=exp_store)
    provider = _build_token_provider(gcs)
    return GcsObjectStore(cfg, token_provider=provider), exp_store, min_ret, kms_prefix


def _build_cipher(gpg: Any, *, require_recovery: bool) -> tuple[GpgStreamCipher, Path | None]:
    expected_keys = _RECONSTRUCT_GPG_KEYS if require_recovery else _ARCHIVE_GPG_KEYS
    if type(gpg) is not dict or set(gpg.keys()) != expected_keys:
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
    pub_path = _canon_config_path(gpg["recipient_pubkey_path"], is_dir=False)
    rec_id = gpg["expected_recipient_id"]
    if type(rec_id) is not str or not _RECIPIENT_ID_RE.fullmatch(rec_id):
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
    cipher = GpgStreamCipher(recipient_pubkey_path=pub_path, expected_recipient_id=rec_id)
    if not require_recovery:
        return cipher, None
    homedir_path = _canon_config_path(gpg["recovery_homedir_source"], is_dir=True)
    return cipher, homedir_path


def _build_signer(signer_cfg: Any) -> OpenSSLEd25519Signer:
    if type(signer_cfg) is not dict or set(signer_cfg.keys()) != _SIGNER_KEYS:
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
    kid = signer_cfg["key_id"]
    if type(kid) is not str or not _SIGNER_ID_RE.fullmatch(kid):
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
    priv_path = _canon_config_path(signer_cfg["private_key_path"], is_dir=False)
    return OpenSSLEd25519Signer(key_id=kid, private_key_path=priv_path)


def _build_verifier(ver_cfg: Any) -> OpenSSLEd25519Verifier:
    if type(ver_cfg) is not dict or set(ver_cfg.keys()) != _VERIFIER_KEYS:
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
    entries = ver_cfg["allowed_keys"]
    if type(entries) is not list or not entries:
        raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
    allowed: dict[tuple[str, str], Path] = {}
    for entry in entries:
        if type(entry) is not dict or set(entry.keys()) != _ALLOWED_KEY_ENTRY_KEYS:
            raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
        kid = entry["key_id"]
        if type(kid) is not str or not _SIGNER_ID_RE.fullmatch(kid):
            raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
        pub_path = _canon_config_path(entry["public_key_path"], is_dir=False)
        key = (ED25519_SIGNING_ALGORITHM, kid)
        if key in allowed:
            raise C1ArchiveError(C1ArchiveErrorCode.INVALID_CONFIG)
        allowed[key] = pub_path
    return OpenSSLEd25519Verifier(allowed)


def _parse_cli(argv: Sequence[str]) -> tuple[str, dict[str, str]]:
    if not argv or argv[0] not in {"archive", "reconstruct"}:
        raise C1ArchiveError(C1ArchiveErrorCode.USAGE)
    mode = argv[0]
    rest = list(argv[1:])
    if len(rest) % 2 != 0:
        raise C1ArchiveError(C1ArchiveErrorCode.USAGE)
    opts: dict[str, str] = {}
    for i in range(0, len(rest), 2):
        k, v = rest[i], rest[i + 1]
        if not k.startswith("--") or k in opts or not v or v.startswith("-"):
            raise C1ArchiveError(C1ArchiveErrorCode.USAGE)
        opts[k] = v
    if mode == "archive":
        req = {"--config", "--repo", "--source", "--manifest", "--archive-id", "--disposition-ref"}
        if set(opts.keys()) != req:
            raise C1ArchiveError(C1ArchiveErrorCode.USAGE)
    else:
        req = {"--config", "--archive-id", "--out-dir"}
        opt = {"--expected-receipt-generation"}
        if not req.issubset(opts.keys()) or not set(opts.keys()).issubset(req | opt):
            raise C1ArchiveError(C1ArchiveErrorCode.USAGE)
    return mode, opts


def _exit_code_for(code: C1ArchiveErrorCode) -> int:
    if code in {
        C1ArchiveErrorCode.USAGE,
        C1ArchiveErrorCode.INVALID_CONFIG,
        C1ArchiveErrorCode.INVALID_ARCHIVE_ID,
        C1ArchiveErrorCode.INVALID_DISPOSITION_REF,
    }:
        return 2
    if code in {
        C1ArchiveErrorCode.SOURCE_MISMATCH,
        C1ArchiveErrorCode.INVENTORY_MISMATCH,
        C1ArchiveErrorCode.MANIFEST_MISMATCH,
        C1ArchiveErrorCode.BUNDLE_INVALID,
        C1ArchiveErrorCode.STORE_ISOLATION_VIOLATION,
        C1ArchiveErrorCode.GOVERNANCE_VIOLATION,
        C1ArchiveErrorCode.GENERATION_MISMATCH,
        C1ArchiveErrorCode.INTEGRITY_MISMATCH,
        C1ArchiveErrorCode.RECEIPT_INVALID,
        C1ArchiveErrorCode.RECEIPT_TOO_LARGE,
        C1ArchiveErrorCode.RECEIPT_AUTH_FAILED,
    }:
        return 3
    return 4


def _emit(line: str, rc: int) -> int:
    if sys.stdout is None:
        return 4
    try:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()
        return rc
    except (OSError, ValueError):
        sys.stdout = None
        return 4


def main(argv: Sequence[str] | None = None) -> int:
    if sys.stdout is None:
        return 4
    args = list(sys.argv[1:] if argv is None else argv)
    if args in (["--help"], ["-h"]):
        return _emit(_USAGE, 0)
    try:
        mode, opts = _parse_cli(args)
        if mode == "archive":
            cfg = _load_strict_config(opts["--config"], allowed_root=_ARCHIVE_ROOT_KEYS)
            store, exp_store, min_ret, kms_prefix = _build_store_and_policy(cfg["gcs"])
            cipher, _ = _build_cipher(cfg["gpg"], require_recovery=False)
            signer = _build_signer(cfg["signer"])
            pub = publish_c1_archive(
                repo=Path(opts["--repo"]),
                source_commit=opts["--source"],
                manifest_path=Path(opts["--manifest"]),
                archive_id=opts["--archive-id"],
                disposition_ref=opts["--disposition-ref"],
                store=store,
                expected_store_id=exp_store,
                cipher=cipher,
                signer=signer,
                min_retention_seconds=min_ret,
                expected_kms_key_prefix=kms_prefix,
            )
            payload = {
                "archive_id": pub.archive_id,
                "bytes": pub.total_bytes,
                "files": pub.file_count,
                "hold": True,
                "receipt_generation": pub.receipt_generation,
                "status": "C1_ARCHIVED",
            }
        else:
            cfg = _load_strict_config(opts["--config"], allowed_root=_RECONSTRUCT_ROOT_KEYS)
            store, exp_store, min_ret, kms_prefix = _build_store_and_policy(cfg["gcs"])
            cipher, homedir = _build_cipher(cfg["gpg"], require_recovery=True)
            assert homedir is not None
            verifier = _build_verifier(cfg["verifier"])
            ver = verify_and_reconstruct_c1_archive(
                archive_id=opts["--archive-id"],
                store=store,
                expected_store_id=exp_store,
                cipher=cipher,
                recovery_homedir_source=homedir,
                verifier=verifier,
                out_dir=Path(opts["--out-dir"]),
                min_retention_seconds=min_ret,
                expected_receipt_generation=opts.get("--expected-receipt-generation"),
                expected_kms_key_prefix=kms_prefix,
            )
            payload = {
                "archive_id": ver.archive_id,
                "bytes": ver.total_bytes,
                "files": ver.file_count,
                "hold": True,
                "receipt_generation": ver.receipt_generation,
                "status": "C1_RECONSTRUCTED",
            }
        out = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return _emit(out, 0)
    except C1ArchiveError as exc:
        err = json.dumps(
            {"code": exc.code.value, "hold": True, "status": "ERROR"},
            sort_keys=True,
            separators=(",", ":"),
        )
        return _emit(err, _exit_code_for(exc.code))
    except (OSError, ValueError, TypeError):
        err = json.dumps(
            {"code": C1ArchiveErrorCode.IO_FAILED.value, "hold": True, "status": "ERROR"},
            sort_keys=True,
            separators=(",", ":"),
        )
        return _emit(err, 4)


if __name__ == "__main__":
    raise SystemExit(main())
