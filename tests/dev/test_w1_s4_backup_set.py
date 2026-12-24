"""Adversarial synthetic-store protocol tests for W1-S4b backup completeness."""

from __future__ import annotations

import ast
import base64
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
import hashlib
import hmac
import inspect
import json
from pathlib import Path
import subprocess
import sys
import threading
import traceback
from typing import Any
from urllib.parse import urlunsplit

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.dev.w1_s4 import (  # noqa: E402
    DATABASE_ORDER,
    ENVELOPE_SCHEMA,
    MAX_RECEIPT_BYTES,
    RECEIPT_SCHEMA,
    RECEIPT_SIGNING_DOMAIN,
    AmbiguousWriteError,
    BackupProtocolError,
    CaptureError,
    CreatedObject,
    DatabaseName,
    ErrorCode,
    MemberMetadata,
    ObjectAlreadyExistsError,
    ObjectNotFoundError,
    ObjectStore,
    PublishedBackupPair,
    StoreError,
    VerifiedBackupPair,
    capture_pair,
    decode_canonical_json,
    encode_canonical_json,
    member_object_key,
    read_pair,
    receipt_object_key,
    validate_run_id,
)

DEFAULT_RUN_ID = "run-20261224T120000Z-a1b2c3d4"
ALT_RUN_ID = "run-20261224T120500Z-e5f6a7b8"
DEFAULT_STORE_ID = "synthetic://primary-backup-store"
OTHER_STORE_ID = "synthetic://secondary-backup-store"
SIGN_ALG = "hmac-sha256-test"
SIGN_KEY_ID = "test-signer-key-01"
TEST_HMAC_MATERIAL = b"unit-" + b"protocol-" + b"hmac-" + b"v1"
IRREGULAR_MUNBON = (b"hdr-munbon", b"", b"body-m-" * 2048, b"tail-m")
IRREGULAR_SENSOR = (b"hdr-sensor", b"", b"body-s-" * 1536, b"tail-s")
DOC_PATH = REPO_ROOT / "docs/operations/W1_S4B_BACKUP_SET_PROTOCOL.md"
PROD_PATH = REPO_ROOT / "tools/dev/w1_s4/backup_set.py"


def _make_metadata(
    run_id: str,
    database: DatabaseName,
    *,
    source_label: str | None = None,
    started_at: str | None = None,
    completed_at: str | None = None,
    db_engine_version: str = "PostgreSQL 16.4",
    dump_tool_version: str = "pg_dump (PostgreSQL) 16.4",
    encryption_format: str = "age-v1",
    encryption_recipient_id: str = "age1testrecipient0000000000000000000000000000000000000000",
) -> MemberMetadata:
    default_source = "munbon-dev-primary" if database == "munbon_dev" else "sensor-data-primary"
    default_start = "2026-12-24T12:00:00Z" if database == "munbon_dev" else "2026-12-24T12:00:05Z"
    default_end = "2026-12-24T12:00:03Z" if database == "munbon_dev" else "2026-12-24T12:00:09Z"
    return MemberMetadata(
        run_id=run_id,
        database=database,
        source_label=default_source if source_label is None else source_label,
        capture_started_at=default_start if started_at is None else started_at,
        capture_completed_at=default_end if completed_at is None else completed_at,
        db_engine_version=db_engine_version,
        dump_tool_version=dump_tool_version,
        encryption_format=encryption_format,
        encryption_recipient_id=encryption_recipient_id,
    )


def _dynamic_dsn_canary(tag: str) -> tuple[str, str]:
    cred_part = f"cnr_{tag}_" + "9xZ7pQ"
    netloc = f"backup_role:{cred_part}@10.240.1.9:5432"
    return cred_part, urlunsplit(("postgresql", netloc, "/munbon_dev", "", ""))


class HmacTestSigner:
    def __init__(
        self,
        *,
        algorithm: str = SIGN_ALG,
        key_id: str = SIGN_KEY_ID,
        material: bytes = TEST_HMAC_MATERIAL,
        trace: list[tuple[Any, ...]] | None = None,
        fail_with: Exception | None = None,
    ) -> None:
        self.algorithm = algorithm
        self.key_id = key_id
        self._material = material
        self._trace = trace
        self._fail_with = fail_with

    def sign(self, message: bytes) -> str:
        if self._trace is not None:
            self._trace.append(("sign", self.key_id))
        if self._fail_with is not None:
            raise self._fail_with
        digest = hmac.new(self._material, message, hashlib.sha256).digest()
        return base64.b64encode(digest).decode("ascii")


class HmacTestVerifier:
    def __init__(
        self,
        *,
        material: bytes = TEST_HMAC_MATERIAL,
        expected_algorithm: str = SIGN_ALG,
        expected_key_id: str = SIGN_KEY_ID,
        trace: list[tuple[Any, ...]] | None = None,
        fail_with: Exception | None = None,
        forced_return: Any = None,
    ) -> None:
        self._material = material
        self._expected_algorithm = expected_algorithm
        self._expected_key_id = expected_key_id
        self._trace = trace
        self._fail_with = fail_with
        self._forced_return = forced_return
        self.calls: int = 0

    def verify(
        self, message: bytes, *, algorithm: str, key_id: str, signature: str
    ) -> bool:
        self.calls += 1
        if self._trace is not None:
            self._trace.append(("verify", algorithm, key_id))
        if self._fail_with is not None:
            raise self._fail_with
        if self._forced_return is not None:
            return self._forced_return
        if algorithm != self._expected_algorithm or key_id != self._expected_key_id:
            return False
        expected = base64.b64encode(
            hmac.new(self._material, message, hashlib.sha256).digest()
        ).decode("ascii")
        return hmac.compare_digest(signature, expected)


@dataclass
class _StoredEntry:
    key: str
    generation: str
    data: bytes


class _SyntheticReadStream:
    def __init__(
        self,
        *,
        key: str,
        generation: str,
        size_bytes: int | None,
        chunk_list: Iterable[bytes],
    ) -> None:
        self.key = key
        self.generation = generation
        self.size_bytes = size_bytes
        self._chunk_list = chunk_list
        self.closed = False
        self.chunks_yielded = 0
        self.bytes_yielded = 0

    def chunks(self) -> Iterator[bytes]:
        for chunk in self._chunk_list:
            self.chunks_yielded += 1
            self.bytes_yielded += len(chunk)
            yield chunk


class SyntheticObjectStore:
    def __init__(
        self,
        *,
        store_id: str = DEFAULT_STORE_ID,
        trace: list[tuple[Any, ...]] | None = None,
    ) -> None:
        self.store_id = store_id
        self._trace = trace if trace is not None else []
        self._lock = threading.Lock()
        self._seq = 0
        self._objects: dict[str, _StoredEntry] = {}
        self.opened_streams: list[_SyntheticReadStream] = []
        self.create_calls: list[str] = []
        self.read_calls: list[tuple[str, str | None]] = []
        self.create_hook: Callable[[str, bytes], CreatedObject | None] | None = None
        self.early_return_keys: set[str] = set()
        self.read_transform: (
            Callable[[_StoredEntry, str | None], tuple[str, int | None, Iterable[bytes]]]
            | None
        ) = None
        self.read_hook: Callable[[str, str | None], None] | None = None
        self.before_commit_barrier: threading.Barrier | None = None
        self.before_commit_barrier_key: str | None = None

    def put_raw_for_test(self, key: str, data: bytes, *, generation: str | None = None) -> str:
        with self._lock:
            if generation is None:
                self._seq += 1
                generation = str(self._seq)
            self._objects[key] = _StoredEntry(key=key, generation=generation, data=data)
            return generation

    def raw_entry(self, key: str) -> _StoredEntry:
        with self._lock:
            return self._objects[key]

    def has_key(self, key: str) -> bool:
        with self._lock:
            return key in self._objects

    def all_keys(self) -> set[str]:
        with self._lock:
            return set(self._objects.keys())

    def assert_all_streams_closed(self) -> None:
        assert all(stream.closed for stream in self.opened_streams)

    def create_object(self, key: str, chunks: Iterable[bytes]) -> CreatedObject:
        with self._lock:
            self.create_calls.append(key)
            self._trace.append(("create_object_enter", key))
        if key in self.early_return_keys:
            it = iter(chunks)
            first = next(it)
            with self._lock:
                self._seq += 1
                gen = str(self._seq)
                self._objects[key] = _StoredEntry(key=key, generation=gen, data=first)
                self._trace.append(("create_object_early_return", key, gen))
            return CreatedObject(key=key, generation=gen, size_bytes=len(first))
        collected = bytearray()
        for chunk in chunks:
            collected.extend(chunk)
        payload = bytes(collected)
        if self.before_commit_barrier is not None and (
            self.before_commit_barrier_key is None or key == self.before_commit_barrier_key
        ):
            self.before_commit_barrier.wait(timeout=5.0)
        if self.create_hook is not None:
            hook_result = self.create_hook(key, payload)
            if hook_result is not None:
                return hook_result
        with self._lock:
            if key in self._objects:
                self._trace.append(("create_object_conflict", key))
                raise ObjectAlreadyExistsError("key already exists")
            self._seq += 1
            gen = str(self._seq)
            self._objects[key] = _StoredEntry(key=key, generation=gen, data=payload)
            self._trace.append(("create_object_commit", key, gen))
            return CreatedObject(key=key, generation=gen, size_bytes=len(payload))

    @contextmanager
    def read_object(
        self, key: str, *, expected_generation: str | None = None
    ) -> Iterator[_SyntheticReadStream]:
        with self._lock:
            self.read_calls.append((key, expected_generation))
            self._trace.append(("read_object", key, expected_generation))
            entry = self._objects.get(key)
        if self.read_hook is not None:
            self.read_hook(key, expected_generation)
        if entry is None:
            raise ObjectNotFoundError("object missing")
        if self.read_transform is not None:
            gen, size_bytes, chunk_iter = self.read_transform(entry, expected_generation)
        else:
            step = max(1, len(entry.data) // 3)
            gen = entry.generation
            size_bytes = len(entry.data)
            chunk_iter = [entry.data[i : i + step] for i in range(0, len(entry.data), step)]
        stream = _SyntheticReadStream(
            key=entry.key, generation=gen, size_bytes=size_bytes, chunk_list=chunk_iter
        )
        with self._lock:
            self.opened_streams.append(stream)
        try:
            yield stream
        finally:
            stream.closed = True


class _SyntheticMemberStream:
    def __init__(
        self,
        *,
        database: DatabaseName,
        chunks: Iterable[bytes],
        metadata_factory: Callable[[], MemberMetadata],
        trace: list[tuple[Any, ...]],
        mid_stream_error: Exception | None = None,
    ) -> None:
        self._database = database
        self._chunks = list(chunks)
        self._metadata_factory = metadata_factory
        self._trace = trace
        self._mid_stream_error = mid_stream_error

    def chunks(self) -> Iterator[bytes]:
        for idx, chunk in enumerate(self._chunks):
            self._trace.append(("capture_chunk", self._database, idx))
            yield chunk
            if idx == 0 and self._mid_stream_error is not None:
                raise self._mid_stream_error

    def finalize(self) -> MemberMetadata:
        self._trace.append(("finalize", self._database))
        return self._metadata_factory()


class SyntheticCaptureProvider:
    def __init__(
        self,
        *,
        trace: list[tuple[Any, ...]] | None = None,
        member_chunks: dict[DatabaseName, Iterable[bytes]] | None = None,
        metadata_overrides: dict[DatabaseName, Callable[[str], MemberMetadata]] | None = None,
        open_errors: dict[DatabaseName, Exception] | None = None,
        mid_stream_errors: dict[DatabaseName, Exception] | None = None,
        finalize_errors: dict[DatabaseName, Exception] | None = None,
    ) -> None:
        self._trace = trace if trace is not None else []
        self._member_chunks: dict[DatabaseName, Iterable[bytes]] = member_chunks or {
            "munbon_dev": IRREGULAR_MUNBON,
            "sensor_data": IRREGULAR_SENSOR,
        }
        self._metadata_overrides = metadata_overrides or {}
        self._open_errors = open_errors or {}
        self._mid_stream_errors = mid_stream_errors or {}
        self._finalize_errors = finalize_errors or {}
        self.opened: list[tuple[str, DatabaseName]] = []
        self.closed_count: int = 0
        self.open_count: int = 0

    def assert_all_streams_closed(self) -> None:
        assert self.closed_count == self.open_count

    @contextmanager
    def open_member(
        self, run_id: str, database: DatabaseName
    ) -> Iterator[_SyntheticMemberStream]:
        self.opened.append((run_id, database))
        self.open_count += 1
        self._trace.append(("open_member", database))
        try:
            if database in self._open_errors:
                raise self._open_errors[database]
            if database in self._finalize_errors:
                err = self._finalize_errors[database]

                def failing_factory() -> MemberMetadata:
                    raise err

                factory: Callable[[], MemberMetadata] = failing_factory
            elif database in self._metadata_overrides:
                factory = partial(self._metadata_overrides[database], run_id)
            else:
                factory = partial(_make_metadata, run_id, database)
            yield _SyntheticMemberStream(
                database=database,
                chunks=self._member_chunks[database],
                metadata_factory=factory,
                trace=self._trace,
                mid_stream_error=self._mid_stream_errors.get(database),
            )
        finally:
            self.closed_count += 1


def _assert_protocol_error(code: ErrorCode, fn: Callable[[], Any]) -> BackupProtocolError:
    with pytest.raises(BackupProtocolError) as exc_info:
        fn()
    assert exc_info.value.code == code
    assert exc_info.value.args == (code.value,)
    return exc_info.value


def _build_signed_receipt(
    payload: dict[str, Any],
    *,
    signer: HmacTestSigner | None = None,
    schema: str = ENVELOPE_SCHEMA,
) -> bytes:
    active_signer = signer or HmacTestSigner()
    payload_bytes = encode_canonical_json(payload)
    sig = active_signer.sign(RECEIPT_SIGNING_DOMAIN + payload_bytes)
    return encode_canonical_json({"schema": schema, "payload": payload, "auth": {"signature": sig}})


def _valid_payload_from_published(published: PublishedBackupPair) -> dict[str, Any]:
    return {
        "schema": RECEIPT_SCHEMA,
        "run_id": published.run_id,
        "store_id": published.store_id,
        "signing_algorithm": published.signing_algorithm,
        "signing_key_id": published.signing_key_id,
        "members": [
            {
                "database": m.database,
                "source_label": m.source_label,
                "object_key": m.object_key,
                "generation": m.generation,
                "ciphertext_bytes": m.ciphertext_bytes,
                "ciphertext_sha256": m.ciphertext_sha256,
                "capture_started_at": m.capture_started_at,
                "capture_completed_at": m.capture_completed_at,
                "db_engine_version": m.db_engine_version,
                "dump_tool_version": m.dump_tool_version,
                "encryption_format": m.encryption_format,
                "encryption_recipient_id": m.encryption_recipient_id,
            }
            for m in published.members
        ],
    }


def _assert_no_canary(
    canary: str, exc: BackupProtocolError, *, require_suppressed: bool = True
) -> None:
    assert canary not in str(exc)
    assert canary not in repr(exc)
    assert canary not in "".join(traceback.format_exception(exc))
    assert exc.__cause__ is None
    if require_suppressed:
        assert exc.__suppress_context__ is True
    else:
        assert exc.__context__ is None or exc.__suppress_context__ is True


def test_s4b_run_id_and_keys() -> None:
    assert validate_run_id("a1b2c3d4") == "a1b2c3d4"
    max_valid = "r" + "0" * 127
    assert validate_run_id(max_valid) == max_valid
    assert member_object_key(DEFAULT_RUN_ID, "munbon_dev") == (
        f"runs/{DEFAULT_RUN_ID}/members/munbon_dev.dump.enc"
    )
    assert member_object_key(DEFAULT_RUN_ID, "sensor_data") == (
        f"runs/{DEFAULT_RUN_ID}/members/sensor_data.dump.enc"
    )
    assert receipt_object_key(DEFAULT_RUN_ID) == f"runs/{DEFAULT_RUN_ID}/receipt.json"

    invalid_run_ids = [
        "",
        "short77",
        "r" + "0" * 128,
        "latest",
        "..",
        "../escape1",
        "run/slash1",
        "run space1",
        "run..20261224",
        "latest-01",
        "LATEST_RUN",
        "latest.2026",
        "current-01",
        "CURRENT_RUN",
        "head.2026",
        "last_2026",
        "_leading1",
        "nonascii-\u0e01",
        12345,  # type: ignore[list-item]
    ]
    for bad in invalid_run_ids:
        _assert_protocol_error(ErrorCode.INVALID_RUN_ID, lambda b=bad: validate_run_id(b))

    _assert_protocol_error(
        ErrorCode.MEMBER_SET_INVALID,
        lambda: member_object_key(DEFAULT_RUN_ID, "other_db"),  # type: ignore[arg-type]
    )

    invalid_store_ids = [
        "",
        "noscheme-bucket",
        "gcs://bucket@user",
        "gcs://bucket?query=1",
        "gcs://bucket#frag",
        "gcs://bucket/../x",
        "gcs://bucket/trailing/",
        "gcs://bucket//double",
        "GCS://upper",
    ]
    for bad_store_id in invalid_store_ids:
        bad_store = SyntheticObjectStore(store_id=bad_store_id)
        _assert_protocol_error(
            ErrorCode.INVALID_STORE_ID,
            lambda s=bad_store: capture_pair(
                DEFAULT_RUN_ID,
                SyntheticCaptureProvider(),
                s,
                signer=HmacTestSigner(),
            ),
        )

    store_methods = {
        name
        for name, val in vars(ObjectStore).items()
        if not name.startswith("_") and callable(val)
    }
    assert store_methods == {"create_object", "read_object"}
    assert "store_id" in ObjectStore.__annotations__


def test_s4b_capture_happy_path_and_trace() -> None:
    trace: list[tuple[Any, ...]] = []
    store = SyntheticObjectStore(trace=trace)
    capture = SyntheticCaptureProvider(trace=trace)
    signer = HmacTestSigner(trace=trace)
    verifier = HmacTestVerifier(trace=trace)

    published = capture_pair(DEFAULT_RUN_ID, capture, store, signer=signer)
    assert isinstance(published, PublishedBackupPair)
    assert published.run_id == DEFAULT_RUN_ID
    assert published.store_id == DEFAULT_STORE_ID
    assert published.receipt_key == f"runs/{DEFAULT_RUN_ID}/receipt.json"
    assert published.signing_algorithm == SIGN_ALG
    assert published.signing_key_id == SIGN_KEY_ID
    assert len(published.members) == 2
    assert tuple(m.database for m in published.members) == DATABASE_ORDER

    munbon_bytes = b"".join(IRREGULAR_MUNBON)
    sensor_bytes = b"".join(IRREGULAR_SENSOR)
    assert published.members[0].ciphertext_bytes == len(munbon_bytes)
    assert published.members[0].ciphertext_sha256 == hashlib.sha256(munbon_bytes).hexdigest()
    assert published.members[1].ciphertext_bytes == len(sensor_bytes)
    assert published.members[1].ciphertext_sha256 == hashlib.sha256(sensor_bytes).hexdigest()

    m1_key = member_object_key(DEFAULT_RUN_ID, "munbon_dev")
    m2_key = member_object_key(DEFAULT_RUN_ID, "sensor_data")
    r_key = receipt_object_key(DEFAULT_RUN_ID)

    # Confirm exact protocol ordering:
    # open/capture/finalize munbon_dev before commit -> pinned readback ->
    # open/capture/finalize sensor_data before commit -> pinned readback ->
    # sign -> create receipt before commit -> pinned readback.
    idx_m1_open = trace.index(("open_member", "munbon_dev"))
    idx_m1_fin = trace.index(("finalize", "munbon_dev"))
    idx_m1_commit = trace.index(("create_object_commit", m1_key, published.members[0].generation))
    idx_m1_read = trace.index(("read_object", m1_key, published.members[0].generation))
    idx_m2_open = trace.index(("open_member", "sensor_data"))
    idx_m2_fin = trace.index(("finalize", "sensor_data"))
    idx_m2_commit = trace.index(("create_object_commit", m2_key, published.members[1].generation))
    idx_m2_read = trace.index(("read_object", m2_key, published.members[1].generation))
    idx_sign = trace.index(("sign", SIGN_KEY_ID))
    idx_r_commit = trace.index(("create_object_commit", r_key, published.receipt_generation))
    idx_r_read = trace.index(("read_object", r_key, published.receipt_generation))

    assert (
        idx_m1_open
        < idx_m1_fin
        < idx_m1_commit
        < idx_m1_read
        < idx_m2_open
        < idx_m2_fin
        < idx_m2_commit
        < idx_m2_read
        < idx_sign
        < idx_r_commit
        < idx_r_read
    )
    assert trace[idx_m1_open + 1] == ("capture_chunk", "munbon_dev", 0)
    assert trace.index(("create_object_enter", m1_key)) > trace.index(
        ("capture_chunk", "munbon_dev", 0)
    )

    stored_receipt = store.raw_entry(r_key).data
    assert len(stored_receipt) == published.receipt_bytes
    assert hashlib.sha256(stored_receipt).hexdigest() == published.receipt_sha256
    parsed = decode_canonical_json(stored_receipt)
    assert encode_canonical_json(parsed) == stored_receipt
    assert parsed["schema"] == ENVELOPE_SCHEMA
    assert parsed["payload"]["schema"] == RECEIPT_SCHEMA
    assert set(parsed["auth"].keys()) == {"signature"}

    verified = read_pair(
        DEFAULT_RUN_ID,
        store,
        verifier=verifier,
        expected_receipt_generation=published.receipt_generation,
    )
    assert isinstance(verified, VerifiedBackupPair)
    assert verified == VerifiedBackupPair(**published.__dict__)
    store.assert_all_streams_closed()


def test_s4b_member_failure_and_retry() -> None:
    # (a) Startup CaptureError on munbon_dev -> zero store writes, sensor_data never opened.
    store_a = SyntheticObjectStore()
    cap_a = SyntheticCaptureProvider(open_errors={"munbon_dev": CaptureError("startup fail")})
    _assert_protocol_error(
        ErrorCode.CAPTURE_FAILED,
        lambda: capture_pair(DEFAULT_RUN_ID, cap_a, store_a, signer=HmacTestSigner()),
    )
    assert store_a.create_calls == []
    assert cap_a.opened == [(DEFAULT_RUN_ID, "munbon_dev")]

    # (b) 0-byte munbon_dev (including empty b"" chunks) -> EMPTY_MEMBER, zero store writes.
    store_b = SyntheticObjectStore()
    cap_b = SyntheticCaptureProvider(member_chunks={"munbon_dev": (b"", b""), "sensor_data": IRREGULAR_SENSOR})
    _assert_protocol_error(
        ErrorCode.EMPTY_MEMBER,
        lambda: capture_pair(DEFAULT_RUN_ID, cap_b, store_b, signer=HmacTestSigner()),
    )
    assert store_b.create_calls == []

    # (c) Mid-stream CaptureError after chunk 1 -> CAPTURE_FAILED, uncommitted.
    store_c = SyntheticObjectStore()
    cap_c = SyntheticCaptureProvider(mid_stream_errors={"munbon_dev": CaptureError("mid fail")})
    _assert_protocol_error(
        ErrorCode.CAPTURE_FAILED,
        lambda: capture_pair(DEFAULT_RUN_ID, cap_c, store_c, signer=HmacTestSigner()),
    )
    assert store_c.all_keys() == set()

    # (d) Invalid MemberMetadata echo on finalize() -> INVALID_METADATA, uncommitted.
    store_d = SyntheticObjectStore()
    cap_d = SyntheticCaptureProvider(
        metadata_overrides={
            "munbon_dev": lambda rid: _make_metadata(rid, "sensor_data"),
        }
    )
    _assert_protocol_error(
        ErrorCode.INVALID_METADATA,
        lambda: capture_pair(DEFAULT_RUN_ID, cap_d, store_d, signer=HmacTestSigner()),
    )
    assert store_d.all_keys() == set()

    # (e) Buggy store returning before exhausting chunks (finalize never completed).
    store_e = SyntheticObjectStore()
    store_e.early_return_keys.add(member_object_key(DEFAULT_RUN_ID, "munbon_dev"))
    _assert_protocol_error(
        ErrorCode.STORE_WRITE_FAILED,
        lambda: capture_pair(
            DEFAULT_RUN_ID, SyntheticCaptureProvider(), store_e, signer=HmacTestSigner()
        ),
    )
    assert not store_e.has_key(receipt_object_key(DEFAULT_RUN_ID))

    # (f) sensor_data failure leaves munbon_dev intact with zero receipt;
    #     same-run retry fails RUN_CONFLICT; new-run retry succeeds for both.
    store_f = SyntheticObjectStore()
    cap_f_fail = SyntheticCaptureProvider(
        mid_stream_errors={"sensor_data": CaptureError("second stream crash")}
    )
    _assert_protocol_error(
        ErrorCode.CAPTURE_FAILED,
        lambda: capture_pair(DEFAULT_RUN_ID, cap_f_fail, store_f, signer=HmacTestSigner()),
    )
    m1_key = member_object_key(DEFAULT_RUN_ID, "munbon_dev")
    assert store_f.all_keys() == {m1_key}
    m1_before = store_f.raw_entry(m1_key)

    _assert_protocol_error(
        ErrorCode.RUN_CONFLICT,
        lambda: capture_pair(
            DEFAULT_RUN_ID, SyntheticCaptureProvider(), store_f, signer=HmacTestSigner()
        ),
    )
    assert store_f.raw_entry(m1_key) == m1_before

    published_retry = capture_pair(
        ALT_RUN_ID, SyntheticCaptureProvider(), store_f, signer=HmacTestSigner()
    )
    assert published_retry.run_id == ALT_RUN_ID
    verified_retry = read_pair(ALT_RUN_ID, store_f, verifier=HmacTestVerifier())
    assert verified_retry.run_id == ALT_RUN_ID
    assert store_f.raw_entry(m1_key) == m1_before
    store_f.assert_all_streams_closed()


def test_s4b_readback_integrity_and_substitution() -> None:
    m1_key = member_object_key(DEFAULT_RUN_ID, "munbon_dev")
    r_key = receipt_object_key(DEFAULT_RUN_ID)

    # Equal-length substitution on readback
    store_sub = SyntheticObjectStore()

    def sub_transform(entry: _StoredEntry, _exp: str | None) -> tuple[str, int | None, Iterable[bytes]]:
        if entry.key == m1_key:
            flipped = bytes([entry.data[0] ^ 0xFF]) + entry.data[1:]
            return entry.generation, len(flipped), [flipped]
        return entry.generation, len(entry.data), [entry.data]

    store_sub.read_transform = sub_transform
    _assert_protocol_error(
        ErrorCode.INTEGRITY_MISMATCH,
        lambda: capture_pair(
            DEFAULT_RUN_ID, SyntheticCaptureProvider(), store_sub, signer=HmacTestSigner()
        ),
    )
    assert not store_sub.has_key(r_key)
    store_sub.assert_all_streams_closed()

    # 1-byte truncation on readback
    store_trunc = SyntheticObjectStore()
    store_trunc.read_transform = lambda e, _exp: (e.generation, len(e.data) - 1, [e.data[:-1]])
    _assert_protocol_error(
        ErrorCode.INTEGRITY_MISMATCH,
        lambda: capture_pair(
            DEFAULT_RUN_ID, SyntheticCaptureProvider(), store_trunc, signer=HmacTestSigner()
        ),
    )
    assert not store_trunc.has_key(r_key)
    store_trunc.assert_all_streams_closed()

    # 1-byte overrun on readback (stops bounded read and closes stream)
    store_over = SyntheticObjectStore()

    def over_chunks(entry: _StoredEntry) -> Iterator[bytes]:
        yield entry.data
        yield b"X"
        pytest.fail("readback exceeded bounded cap without aborting")

    store_over.read_transform = lambda e, _exp: (e.generation, len(e.data), over_chunks(e))
    _assert_protocol_error(
        ErrorCode.INTEGRITY_MISMATCH,
        lambda: capture_pair(
            DEFAULT_RUN_ID, SyntheticCaptureProvider(), store_over, signer=HmacTestSigner()
        ),
    )
    assert not store_over.has_key(r_key)
    store_over.assert_all_streams_closed()

    # Generation drift on readback
    store_gen = SyntheticObjectStore()
    store_gen.read_transform = lambda e, _exp: (e.generation + "9", len(e.data), [e.data])
    _assert_protocol_error(
        ErrorCode.GENERATION_MISMATCH,
        lambda: capture_pair(
            DEFAULT_RUN_ID, SyntheticCaptureProvider(), store_gen, signer=HmacTestSigner()
        ),
    )
    assert not store_gen.has_key(r_key)
    store_gen.assert_all_streams_closed()

    # Malformed generation token from create_object
    store_bad_gen = SyntheticObjectStore()
    store_bad_gen.create_hook = lambda k, p: CreatedObject(
        key=k, generation="123&alt=media", size_bytes=len(p)
    )
    _assert_protocol_error(
        ErrorCode.GENERATION_MISMATCH,
        lambda: capture_pair(
            DEFAULT_RUN_ID, SyntheticCaptureProvider(), store_bad_gen, signer=HmacTestSigner()
        ),
    )
    assert not store_bad_gen.has_key(r_key)

    # Stream exceeding max_member_bytes
    store_big = SyntheticObjectStore()
    _assert_protocol_error(
        ErrorCode.MEMBER_TOO_LARGE,
        lambda: capture_pair(
            DEFAULT_RUN_ID,
            SyntheticCaptureProvider(),
            store_big,
            signer=HmacTestSigner(),
            max_member_bytes=32,
        ),
    )
    assert store_big.all_keys() == set()

    # Duplicate source_label across the pair
    store_dup_src = SyntheticObjectStore()
    cap_dup_src = SyntheticCaptureProvider(
        metadata_overrides={
            "munbon_dev": lambda rid: _make_metadata(rid, "munbon_dev", source_label="same-src"),
            "sensor_data": lambda rid: _make_metadata(rid, "sensor_data", source_label="same-src"),
        }
    )
    _assert_protocol_error(
        ErrorCode.MEMBER_SET_INVALID,
        lambda: capture_pair(DEFAULT_RUN_ID, cap_dup_src, store_dup_src, signer=HmacTestSigner()),
    )
    assert not store_dup_src.has_key(r_key)

    # Identical ciphertext SHA-256 across the pair
    store_dup_hash = SyntheticObjectStore()
    cap_dup_hash = SyntheticCaptureProvider(
        member_chunks={"munbon_dev": IRREGULAR_MUNBON, "sensor_data": IRREGULAR_MUNBON}
    )
    _assert_protocol_error(
        ErrorCode.MEMBER_SET_INVALID,
        lambda: capture_pair(DEFAULT_RUN_ID, cap_dup_hash, store_dup_hash, signer=HmacTestSigner()),
    )
    assert not store_dup_hash.has_key(r_key)


def test_s4b_concurrent_writers_and_lost_acks() -> None:
    # (a) Real 2-thread race on same run_id using Barrier(2)
    race_store = SyntheticObjectStore()
    race_store.before_commit_barrier = threading.Barrier(2)
    race_store.before_commit_barrier_key = member_object_key(DEFAULT_RUN_ID, "munbon_dev")

    def race_worker(tag: str) -> PublishedBackupPair | ErrorCode:
        cap = SyntheticCaptureProvider(
            member_chunks={
                "munbon_dev": (f"m1-{tag}-".encode() * 64,),
                "sensor_data": (f"m2-{tag}-".encode() * 64,),
            }
        )
        try:
            return capture_pair(DEFAULT_RUN_ID, cap, race_store, signer=HmacTestSigner())
        except BackupProtocolError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(race_worker, ("A", "B")))

    winners = [o for o in outcomes if isinstance(o, PublishedBackupPair)]
    conflicts = [o for o in outcomes if o == ErrorCode.RUN_CONFLICT]
    assert len(winners) == 1
    assert len(conflicts) == 1
    assert read_pair(DEFAULT_RUN_ID, race_store, verifier=HmacTestVerifier()) == VerifiedBackupPair(
        **winners[0].__dict__
    )
    race_store.assert_all_streams_closed()

    # (b) ObjectAlreadyExistsError at member 1, member 2, and receipt
    m1_key = member_object_key(DEFAULT_RUN_ID, "munbon_dev")
    m2_key = member_object_key(DEFAULT_RUN_ID, "sensor_data")
    r_key = receipt_object_key(DEFAULT_RUN_ID)
    for preseeded_key in (m1_key, m2_key, r_key):
        s_conflict = SyntheticObjectStore()
        s_conflict.put_raw_for_test(preseeded_key, b"existing-object-bytes")
        _assert_protocol_error(
            ErrorCode.RUN_CONFLICT,
            lambda s=s_conflict: capture_pair(
                DEFAULT_RUN_ID, SyntheticCaptureProvider(), s, signer=HmacTestSigner()
            ),
        )
        assert s_conflict.raw_entry(preseeded_key).data == b"existing-object-bytes"

    # (c) AmbiguousWriteError on member 1 or member 2 fails closed leaving evidence intact
    for amb_key in (m1_key, m2_key):
        s_amb_m = SyntheticObjectStore()

        def amb_member_hook(k: str, p: bytes, target: str = amb_key, st: SyntheticObjectStore = s_amb_m) -> None:
            if k == target:
                st.put_raw_for_test(k, p)
                raise AmbiguousWriteError("lost ack")

        s_amb_m.create_hook = amb_member_hook
        _assert_protocol_error(
            ErrorCode.STORE_WRITE_FAILED,
            lambda s=s_amb_m: capture_pair(
                DEFAULT_RUN_ID, SyntheticCaptureProvider(), s, signer=HmacTestSigner()
            ),
        )
        assert s_amb_m.has_key(amb_key)
        assert not s_amb_m.has_key(r_key)

    # (d) AmbiguousWriteError on receipt where exact signed bytes committed -> resolves via pinned confirm
    s_amb_ok = SyntheticObjectStore()

    def amb_receipt_commit(k: str, p: bytes) -> None:
        if k == r_key:
            s_amb_ok.put_raw_for_test(k, p, generation="gen-r-99")
            raise AmbiguousWriteError("lost receipt ack")

    s_amb_ok.create_hook = amb_receipt_commit
    resolved = capture_pair(
        DEFAULT_RUN_ID, SyntheticCaptureProvider(), s_amb_ok, signer=HmacTestSigner()
    )
    assert resolved.receipt_generation == "gen-r-99"
    assert s_amb_ok.read_calls[-2:] == [(r_key, None), (r_key, "gen-r-99")]
    s_amb_ok.assert_all_streams_closed()

    # (e) AmbiguousWriteError on receipt: missing, competing bytes, or oversized (> MAX_RECEIPT_BYTES)
    for scenario in ("missing", "competing", "oversized"):
        s_amb_bad = SyntheticObjectStore()

        def amb_bad_hook(
            k: str,
            _p: bytes,
            mode: str = scenario,
            st: SyntheticObjectStore = s_amb_bad,
        ) -> None:
            if k == r_key:
                if mode == "competing":
                    st.put_raw_for_test(k, b'{"competing":true}\n')
                elif mode == "oversized":
                    st.put_raw_for_test(k, b"X" * (MAX_RECEIPT_BYTES + 1024))
                raise AmbiguousWriteError("lost ack")

        s_amb_bad.create_hook = amb_bad_hook
        _assert_protocol_error(
            ErrorCode.RECEIPT_AMBIGUOUS_UNCONFIRMED,
            lambda s=s_amb_bad: capture_pair(
                DEFAULT_RUN_ID, SyntheticCaptureProvider(), s, signer=HmacTestSigner()
            ),
        )
        assert s_amb_bad.create_calls.count(r_key) == 1
        s_amb_bad.assert_all_streams_closed()


def test_s4b_read_pair_adversarial() -> None:
    store = SyntheticObjectStore()
    published = capture_pair(
        DEFAULT_RUN_ID, SyntheticCaptureProvider(), store, signer=HmacTestSigner()
    )
    r_key = receipt_object_key(DEFAULT_RUN_ID)
    m1_key = member_object_key(DEFAULT_RUN_ID, "munbon_dev")
    m2_key = member_object_key(DEFAULT_RUN_ID, "sensor_data")
    valid_payload = _valid_payload_from_published(published)

    def assert_zero_member_reads(
        raw_receipt: bytes | None,
        code: ErrorCode,
        *,
        verifier: HmacTestVerifier | None = None,
    ) -> None:
        s = SyntheticObjectStore()
        if raw_receipt is not None:
            s.put_raw_for_test(r_key, raw_receipt)
        _assert_protocol_error(
            code,
            lambda: read_pair(DEFAULT_RUN_ID, s, verifier=verifier or HmacTestVerifier()),
        )
        assert all(key == r_key for key, _ in s.read_calls)
        s.assert_all_streams_closed()

    assert_zero_member_reads(None, ErrorCode.OBJECT_MISSING)
    assert_zero_member_reads(b"{" + b"a" * (MAX_RECEIPT_BYTES + 5), ErrorCode.RECEIPT_TOO_LARGE)
    deep_json = (b'{"a":' * 1500) + b"1" + (b"}" * 1500) + b"\n"
    assert_zero_member_reads(deep_json, ErrorCode.RECEIPT_CORRUPT)
    assert_zero_member_reads(b'{"x":"\\ud800"}\n', ErrorCode.RECEIPT_CORRUPT)
    assert_zero_member_reads(b'{"x":1.5}\n', ErrorCode.RECEIPT_CORRUPT)
    assert_zero_member_reads(b'{"x":1,"x":2}\n', ErrorCode.RECEIPT_CORRUPT)
    assert_zero_member_reads(b'{"b":1,"a":2}\n', ErrorCode.RECEIPT_NON_CANONICAL)
    assert_zero_member_reads(b'{"a": 2}\n', ErrorCode.RECEIPT_NON_CANONICAL)

    # Extra/missing schema fields
    missing_field_payload = dict(valid_payload)
    missing_field_payload.pop("store_id")
    assert_zero_member_reads(_build_signed_receipt(missing_field_payload), ErrorCode.RECEIPT_SCHEMA_INVALID)
    extra_field_payload = dict(valid_payload, extra="unexpected")
    assert_zero_member_reads(_build_signed_receipt(extra_field_payload), ErrorCode.RECEIPT_SCHEMA_INVALID)

    # bool masquerading as int for ciphertext_bytes
    bool_payload = json.loads(json.dumps(valid_payload))
    bool_payload["members"][0]["ciphertext_bytes"] = True
    assert_zero_member_reads(_build_signed_receipt(bool_payload), ErrorCode.RECEIPT_SCHEMA_INVALID)

    # Bad signature, verifier exception, truthy non-bool returns ("ok", 1)
    good_receipt = store.raw_entry(r_key).data
    assert_zero_member_reads(
        good_receipt, ErrorCode.RECEIPT_AUTH_FAILED, verifier=HmacTestVerifier(material=b"wrong")
    )
    assert_zero_member_reads(
        good_receipt,
        ErrorCode.RECEIPT_AUTH_FAILED,
        verifier=HmacTestVerifier(fail_with=RuntimeError("verifier boom")),
    )
    assert_zero_member_reads(
        good_receipt, ErrorCode.RECEIPT_AUTH_FAILED, verifier=HmacTestVerifier(forced_return="ok")
    )
    assert_zero_member_reads(
        good_receipt, ErrorCode.RECEIPT_AUTH_FAILED, verifier=HmacTestVerifier(forced_return=1)
    )

    # Signed tampered payloads checked after auth
    def clone_with_members() -> dict[str, Any]:
        return json.loads(json.dumps(valid_payload))

    wrong_run = clone_with_members()
    wrong_run["run_id"] = ALT_RUN_ID
    assert_zero_member_reads(_build_signed_receipt(wrong_run), ErrorCode.RUN_MISMATCH)

    wrong_store = clone_with_members()
    wrong_store["store_id"] = OTHER_STORE_ID
    assert_zero_member_reads(_build_signed_receipt(wrong_store), ErrorCode.STORE_MISMATCH)

    swapped = clone_with_members()
    swapped["members"] = [swapped["members"][1], swapped["members"][0]]
    assert_zero_member_reads(_build_signed_receipt(swapped), ErrorCode.MEMBER_SET_INVALID)

    duplicate_db = clone_with_members()
    duplicate_db["members"][1]["database"] = "munbon_dev"
    assert_zero_member_reads(_build_signed_receipt(duplicate_db), ErrorCode.MEMBER_SET_INVALID)

    missing_member = clone_with_members()
    missing_member["members"] = [missing_member["members"][0]]
    assert_zero_member_reads(_build_signed_receipt(missing_member), ErrorCode.MEMBER_SET_INVALID)

    out_of_run_key = clone_with_members()
    out_of_run_key["members"][0]["object_key"] = member_object_key(ALT_RUN_ID, "munbon_dev")
    assert_zero_member_reads(_build_signed_receipt(out_of_run_key), ErrorCode.MEMBER_SET_INVALID)

    # expected_receipt_generation mismatch
    _assert_protocol_error(
        ErrorCode.GENERATION_MISMATCH,
        lambda: read_pair(
            DEFAULT_RUN_ID,
            store,
            verifier=HmacTestVerifier(),
            expected_receipt_generation="wrong-gen",
        ),
    )

    # Changed member generation
    s_gen = SyntheticObjectStore()
    pub_g = capture_pair(DEFAULT_RUN_ID, SyntheticCaptureProvider(), s_gen, signer=HmacTestSigner())
    s_gen.put_raw_for_test(m1_key, s_gen.raw_entry(m1_key).data, generation="gen-replaced")
    _assert_protocol_error(
        ErrorCode.GENERATION_MISMATCH,
        lambda: read_pair(
            DEFAULT_RUN_ID,
            s_gen,
            verifier=HmacTestVerifier(),
            expected_receipt_generation=pub_g.receipt_generation,
        ),
    )

    # Missing member after receipt verification
    s_miss = SyntheticObjectStore()
    s_miss.put_raw_for_test(r_key, good_receipt)
    s_miss.put_raw_for_test(m1_key, store.raw_entry(m1_key).data, generation=published.members[0].generation)
    _assert_protocol_error(
        ErrorCode.OBJECT_MISSING,
        lambda: read_pair(DEFAULT_RUN_ID, s_miss, verifier=HmacTestVerifier()),
    )

    # Equal-length member substitution
    s_sub = SyntheticObjectStore()
    s_sub.put_raw_for_test(r_key, good_receipt)
    m1_orig = store.raw_entry(m1_key).data
    s_sub.put_raw_for_test(
        m1_key,
        bytes([m1_orig[0] ^ 0xAA]) + m1_orig[1:],
        generation=published.members[0].generation,
    )
    s_sub.put_raw_for_test(
        m2_key,
        store.raw_entry(m2_key).data,
        generation=published.members[1].generation,
    )
    _assert_protocol_error(
        ErrorCode.INTEGRITY_MISMATCH,
        lambda: read_pair(DEFAULT_RUN_ID, s_sub, verifier=HmacTestVerifier()),
    )
    s_sub.assert_all_streams_closed()

    # Oversized member rejected via max_member_bytes
    _assert_protocol_error(
        ErrorCode.MEMBER_TOO_LARGE,
        lambda: read_pair(
            DEFAULT_RUN_ID,
            store,
            verifier=HmacTestVerifier(),
            max_member_bytes=published.members[0].ciphertext_bytes - 1,
        ),
    )


def test_s4b_redaction_and_metadata_validation() -> None:
    cred_a, dsn_a = _dynamic_dsn_canary("capture")
    cred_b, dsn_b = _dynamic_dsn_canary("store")
    cred_c, dsn_c = _dynamic_dsn_canary("signer")
    cred_d, dsn_d = _dynamic_dsn_canary("verifier")

    # Capture exception redaction
    cap_err = SyntheticCaptureProvider(open_errors={"munbon_dev": CaptureError(dsn_a)})
    exc = _assert_protocol_error(
        ErrorCode.CAPTURE_FAILED,
        lambda: capture_pair(
            DEFAULT_RUN_ID, cap_err, SyntheticObjectStore(), signer=HmacTestSigner()
        ),
    )
    _assert_no_canary(cred_a, exc)
    _assert_no_canary(dsn_a, exc)

    # Store exception redaction
    store_err = SyntheticObjectStore()
    store_err.create_hook = lambda _k, _p: (_ for _ in ()).throw(StoreError(dsn_b))
    exc_store = _assert_protocol_error(
        ErrorCode.STORE_WRITE_FAILED,
        lambda: capture_pair(
            DEFAULT_RUN_ID, SyntheticCaptureProvider(), store_err, signer=HmacTestSigner()
        ),
    )
    _assert_no_canary(cred_b, exc_store)
    _assert_no_canary(dsn_b, exc_store)

    # Signer exception redaction
    exc_sign = _assert_protocol_error(
        ErrorCode.RECEIPT_SIGN_FAILED,
        lambda: capture_pair(
            DEFAULT_RUN_ID,
            SyntheticCaptureProvider(),
            SyntheticObjectStore(),
            signer=HmacTestSigner(fail_with=RuntimeError(dsn_c)),
        ),
    )
    _assert_no_canary(cred_c, exc_sign)
    _assert_no_canary(dsn_c, exc_sign)

    # Verifier exception redaction
    s_ok = SyntheticObjectStore()
    capture_pair(DEFAULT_RUN_ID, SyntheticCaptureProvider(), s_ok, signer=HmacTestSigner())
    exc_ver = _assert_protocol_error(
        ErrorCode.RECEIPT_AUTH_FAILED,
        lambda: read_pair(
            DEFAULT_RUN_ID, s_ok, verifier=HmacTestVerifier(fail_with=RuntimeError(dsn_d))
        ),
    )
    _assert_no_canary(cred_d, exc_ver)
    _assert_no_canary(dsn_d, exc_ver)

    # Reject ':' and '/' in source_label and credential words in version strings
    kw = "pass" + "word"
    bad_metadata_cases = [
        lambda rid: _make_metadata(rid, "munbon_dev", source_label="admin:canary/db"),
        lambda rid: _make_metadata(rid, "munbon_dev", source_label="host/path"),
        lambda rid: _make_metadata(rid, "munbon_dev", db_engine_version=f"pg {kw}=123"),
        lambda rid: _make_metadata(rid, "munbon_dev", dump_tool_version=dsn_a),
        # Inverted timestamps
        lambda rid: _make_metadata(
            rid,
            "munbon_dev",
            started_at="2026-12-24T12:00:10Z",
            completed_at="2026-12-24T12:00:05Z",
        ),
        # Non-UTC offset, naive, compact, and week-date strings
        lambda rid: _make_metadata(
            rid, "munbon_dev", started_at="2026-12-24T12:00:00+07:00"
        ),
        lambda rid: _make_metadata(
            rid, "munbon_dev", started_at="2026-12-24T12:00:00"
        ),
        lambda rid: _make_metadata(
            rid, "munbon_dev", started_at="20261224T120000Z"
        ),
        lambda rid: _make_metadata(
            rid, "munbon_dev", started_at="2026-W52-4T12:00:00Z"
        ),
    ]
    for factory in bad_metadata_cases:
        cap_bad = SyntheticCaptureProvider(metadata_overrides={"munbon_dev": factory})
        err = _assert_protocol_error(
            ErrorCode.INVALID_METADATA,
            lambda c=cap_bad: capture_pair(
                DEFAULT_RUN_ID, c, SyntheticObjectStore(), signer=HmacTestSigner()
            ),
        )
        _assert_no_canary(cred_a, err, require_suppressed=False)

    # Whole-second vs fractional-second comparison ("12:00:00Z" <= "12:00:00.500000Z")
    cap_frac = SyntheticCaptureProvider(
        metadata_overrides={
            "munbon_dev": lambda rid: _make_metadata(
                rid,
                "munbon_dev",
                started_at="2026-12-24T12:00:00Z",
                completed_at="2026-12-24T12:00:00.500000Z",
            )
        }
    )
    pub_frac = capture_pair(
        DEFAULT_RUN_ID, cap_frac, SyntheticObjectStore(), signer=HmacTestSigner()
    )
    assert pub_frac.members[0].capture_completed_at == "2026-12-24T12:00:00.500000Z"


def test_s4b_operations_doc_and_hygiene_contract() -> None:
    assert DOC_PATH.is_file(), f"Missing protocol doc: {DOC_PATH}"
    doc_text = DOC_PATH.read_text(encoding="utf-8")
    for required_term in (
        "capture_pair",
        "read_pair",
        "munbon_dev",
        "sensor_data",
        RECEIPT_SCHEMA,
        ENVELOPE_SCHEMA,
        "backup_job.py",
        "pg_capture.py",
        "gcs_store.py",
        "pg_restore_check.py",
        "0600",
        "new `run_id`",
        "protocol verification only",
        "restore evidence",
    ):
        assert required_term in doc_text, f"Missing term in protocol doc: {required_term}"

    source = PROD_PATH.read_text(encoding="utf-8")
    assert "datetime.now" not in source
    assert "iter_verified_member" not in source
    tree = ast.parse(source)
    defined_names = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    for forbidden_fn in (
        "list",
        "list_objects",
        "delete",
        "delete_object",
        "overwrite",
        "overwrite_object",
        "put_object",
    ):
        assert forbidden_fn not in defined_names

    # Quiet import check with no side effects
    res = subprocess.run(
        [sys.executable, "-I", "-B", "-c", f"import sys; sys.path.insert(0, {str(REPO_ROOT)!r}); import tools.dev.w1_s4"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    assert res.stdout == ""
    assert res.stderr == ""


def test_s4b_r1_review_regressions() -> None:
    cred_p, dsn_p = _dynamic_dsn_canary("prop")
    r_key = receipt_object_key(DEFAULT_RUN_ID)
    m1_key = member_object_key(DEFAULT_RUN_ID, "munbon_dev")

    # 1. Exact domain-separation literal and unprefixed-signature rejection
    assert RECEIPT_SIGNING_DOMAIN == b"munbon.w1_s4.backup_receipt/v1\x00"
    base_store = SyntheticObjectStore()
    pub = capture_pair(
        DEFAULT_RUN_ID, SyntheticCaptureProvider(), base_store, signer=HmacTestSigner()
    )
    valid_payload = _valid_payload_from_published(pub)
    unprefixed_sig = HmacTestSigner().sign(encode_canonical_json(valid_payload))
    unprefixed_receipt = encode_canonical_json(
        {"schema": ENVELOPE_SCHEMA, "payload": valid_payload, "auth": {"signature": unprefixed_sig}}
    )
    s_unpref = SyntheticObjectStore()
    s_unpref.put_raw_for_test(r_key, unprefixed_receipt)
    v_unpref = HmacTestVerifier()
    _assert_protocol_error(
        ErrorCode.RECEIPT_AUTH_FAILED,
        lambda: read_pair(DEFAULT_RUN_ID, s_unpref, verifier=v_unpref),
    )
    assert v_unpref.calls == 1
    assert all(k == r_key for k, _ in s_unpref.read_calls)

    # 2. Raising adapter property reads (store.store_id, signer.algorithm, signer.key_id)
    class RaisingStore:
        @property
        def store_id(self) -> str:
            raise RuntimeError(dsn_p)

        def create_object(self, key: str, chunks: Iterable[bytes]) -> CreatedObject:
            raise AssertionError("should not be called")

        @contextmanager
        def read_object(
            self, key: str, *, expected_generation: str | None = None
        ) -> Iterator[_SyntheticReadStream]:
            raise AssertionError("should not be called")

    class RaisingSignerAlg:
        @property
        def algorithm(self) -> str:
            raise RuntimeError(dsn_p)

        key_id = SIGN_KEY_ID

        def sign(self, _message: bytes) -> str:
            return "sig"

    class RaisingSignerKeyId:
        algorithm = SIGN_ALG

        @property
        def key_id(self) -> str:
            raise RuntimeError(dsn_p)

        def sign(self, _message: bytes) -> str:
            return "sig"

    for fn, expected_code in (
        (lambda: capture_pair(DEFAULT_RUN_ID, SyntheticCaptureProvider(), RaisingStore(), signer=HmacTestSigner()), ErrorCode.INVALID_STORE_ID),
        (lambda: read_pair(DEFAULT_RUN_ID, RaisingStore(), verifier=HmacTestVerifier()), ErrorCode.INVALID_STORE_ID),
        (lambda: capture_pair(DEFAULT_RUN_ID, SyntheticCaptureProvider(), SyntheticObjectStore(), signer=RaisingSignerAlg()), ErrorCode.RECEIPT_SIGN_FAILED),
        (lambda: capture_pair(DEFAULT_RUN_ID, SyntheticCaptureProvider(), SyntheticObjectStore(), signer=RaisingSignerKeyId()), ErrorCode.RECEIPT_SIGN_FAILED),
    ):
        err = _assert_protocol_error(expected_code, fn)
        _assert_no_canary(cred_p, err)

    # 3. _read_bounded_receipt declared size_bytes mismatch (both +1 and -1)
    good_receipt = base_store.raw_entry(r_key).data
    for delta in (1, -1):
        s_sz = SyntheticObjectStore()
        s_sz.put_raw_for_test(r_key, good_receipt)
        s_sz.read_transform = lambda e, _exp, d=delta: (e.generation, len(e.data) + d, [e.data])
        _assert_protocol_error(
            ErrorCode.STORE_READ_FAILED,
            lambda s=s_sz: read_pair(DEFAULT_RUN_ID, s, verifier=HmacTestVerifier()),
        )
        assert all(k == r_key for k, _ in s_sz.read_calls)
        s_sz.assert_all_streams_closed()

    # 4. Streaming receipt cap (size_bytes=None) in read_pair and ambiguous recovery
    s_stream_cap = SyntheticObjectStore()
    s_stream_cap.put_raw_for_test(r_key, b"{" + b"a" * (MAX_RECEIPT_BYTES + 16))
    s_stream_cap.read_transform = lambda e, _exp: (
        e.generation,
        None,
        [e.data[:32768], e.data[32768:]],
    )
    v_cap = HmacTestVerifier()
    _assert_protocol_error(
        ErrorCode.RECEIPT_TOO_LARGE,
        lambda: read_pair(DEFAULT_RUN_ID, s_stream_cap, verifier=v_cap),
    )
    assert v_cap.calls == 0
    s_stream_cap.assert_all_streams_closed()

    s_amb_plus1 = SyntheticObjectStore()

    def amb_plus1_hook(k: str, p: bytes) -> None:
        if k == r_key:
            s_amb_plus1.put_raw_for_test(k, p + b"X")
            raise AmbiguousWriteError(dsn_p)

    s_amb_plus1.create_hook = amb_plus1_hook
    s_amb_plus1.read_transform = lambda e, _exp: (e.generation, None, [e.data[:-1], e.data[-1:]])
    err_amb_plus1 = _assert_protocol_error(
        ErrorCode.RECEIPT_AMBIGUOUS_UNCONFIRMED,
        lambda: capture_pair(
            DEFAULT_RUN_ID, SyntheticCaptureProvider(), s_amb_plus1, signer=HmacTestSigner()
        ),
    )
    _assert_no_canary(cred_p, err_amb_plus1)
    s_amb_plus1.assert_all_streams_closed()

    # 5. Ambiguous receipt generation drift between read 1 and pinned confirm read 2
    s_amb_drift = SyntheticObjectStore()
    amb_reads = {"n": 0}

    def amb_drift_hook(k: str, p: bytes) -> None:
        if k == r_key:
            s_amb_drift.put_raw_for_test(k, p, generation="gen-1")
            raise AmbiguousWriteError("lost ack")

    def amb_drift_transform(e: _StoredEntry, _exp: str | None) -> tuple[str, int | None, Iterable[bytes]]:
        if e.key == r_key:
            amb_reads["n"] += 1
            if amb_reads["n"] == 2:
                return "gen-2", len(e.data), [e.data]
        return e.generation, len(e.data), [e.data]

    s_amb_drift.create_hook = amb_drift_hook
    s_amb_drift.read_transform = amb_drift_transform
    _assert_protocol_error(
        ErrorCode.RECEIPT_AMBIGUOUS_UNCONFIRMED,
        lambda: capture_pair(
            DEFAULT_RUN_ID, SyntheticCaptureProvider(), s_amb_drift, signer=HmacTestSigner()
        ),
    )
    s_amb_drift.assert_all_streams_closed()

    # 6. Capture vs. store exception isolation & adapter BackupProtocolError spoofing
    # (a) stream.chunks() raising ObjectAlreadyExistsError -> CAPTURE_FAILED
    cap_spoof_chunk = SyntheticCaptureProvider(
        mid_stream_errors={"munbon_dev": ObjectAlreadyExistsError("spoof")}
    )
    _assert_protocol_error(
        ErrorCode.CAPTURE_FAILED,
        lambda: capture_pair(
            DEFAULT_RUN_ID, cap_spoof_chunk, SyntheticObjectStore(), signer=HmacTestSigner()
        ),
    )
    cap_spoof_chunk.assert_all_streams_closed()

    # (b) stream.finalize() raising BackupProtocolError(RUN_CONFLICT) -> CAPTURE_FAILED
    cap_spoof_fin = SyntheticCaptureProvider(
        finalize_errors={"munbon_dev": BackupProtocolError(ErrorCode.RUN_CONFLICT)}
    )
    _assert_protocol_error(
        ErrorCode.CAPTURE_FAILED,
        lambda: capture_pair(
            DEFAULT_RUN_ID, cap_spoof_fin, SyntheticObjectStore(), signer=HmacTestSigner()
        ),
    )
    cap_spoof_fin.assert_all_streams_closed()

    # (c) signer.sign() raising BackupProtocolError(RUN_CONFLICT) -> RECEIPT_SIGN_FAILED
    _assert_protocol_error(
        ErrorCode.RECEIPT_SIGN_FAILED,
        lambda: capture_pair(
            DEFAULT_RUN_ID,
            SyntheticCaptureProvider(),
            SyntheticObjectStore(),
            signer=HmacTestSigner(fail_with=BackupProtocolError(ErrorCode.RUN_CONFLICT)),
        ),
    )

    # (d) store.create_object raising TimeoutError(dsn) after finalize -> STORE_WRITE_FAILED
    s_timeout = SyntheticObjectStore()

    def timeout_hook(k: str, _p: bytes) -> None:
        if k == m1_key:
            raise TimeoutError(dsn_p)

    s_timeout.create_hook = timeout_hook
    err_timeout = _assert_protocol_error(
        ErrorCode.STORE_WRITE_FAILED,
        lambda: capture_pair(
            DEFAULT_RUN_ID, SyntheticCaptureProvider(), s_timeout, signer=HmacTestSigner()
        ),
    )
    _assert_no_canary(cred_p, err_timeout)

    # (e) store.create_object wrapping mid-stream CaptureError(dsn) in StoreError -> CAPTURE_FAILED
    class WrappingStore(SyntheticObjectStore):
        def create_object(self, key: str, chunks: Iterable[bytes]) -> CreatedObject:
            try:
                return super().create_object(key, chunks)
            except Exception as exc:
                raise StoreError(dsn_p) from exc

    cap_wrap = SyntheticCaptureProvider(mid_stream_errors={"munbon_dev": CaptureError(dsn_p)})
    err_wrap = _assert_protocol_error(
        ErrorCode.CAPTURE_FAILED,
        lambda: capture_pair(DEFAULT_RUN_ID, cap_wrap, WrappingStore(), signer=HmacTestSigner()),
    )
    _assert_no_canary(cred_p, err_wrap)
    cap_wrap.assert_all_streams_closed()

    # (f) 0-byte stream whose finalize() raises CaptureError -> CAPTURE_FAILED
    cap_zero_crash = SyntheticCaptureProvider(
        member_chunks={"munbon_dev": (b"",), "sensor_data": IRREGULAR_SENSOR},
        finalize_errors={"munbon_dev": CaptureError(dsn_p)},
    )
    err_zero = _assert_protocol_error(
        ErrorCode.CAPTURE_FAILED,
        lambda: capture_pair(
            DEFAULT_RUN_ID, cap_zero_crash, SyntheticObjectStore(), signer=HmacTestSigner()
        ),
    )
    _assert_no_canary(cred_p, err_zero)
    cap_zero_crash.assert_all_streams_closed()

    # (g) Oversized first_chunk fails MEMBER_TOO_LARGE with zero store writes
    s_big_first = SyntheticObjectStore()
    cap_big_first = SyntheticCaptureProvider(
        member_chunks={"munbon_dev": (b"X" * 16,), "sensor_data": IRREGULAR_SENSOR}
    )
    _assert_protocol_error(
        ErrorCode.MEMBER_TOO_LARGE,
        lambda: capture_pair(
            DEFAULT_RUN_ID,
            cap_big_first,
            s_big_first,
            signer=HmacTestSigner(),
            max_member_bytes=4,
        ),
    )
    assert s_big_first.create_calls == []
    cap_big_first.assert_all_streams_closed()

    # 7. Leading b"" chunk pre-pull succeeds and wrong run_id echo fails INVALID_METADATA
    cap_lead_empty = SyntheticCaptureProvider(
        member_chunks={"munbon_dev": (b"", b"munbon-data"), "sensor_data": (b"", b"sensor-data")}
    )
    pub_lead = capture_pair(
        DEFAULT_RUN_ID, cap_lead_empty, SyntheticObjectStore(), signer=HmacTestSigner()
    )
    assert pub_lead.members[0].ciphertext_bytes == len(b"munbon-data")
    cap_lead_empty.assert_all_streams_closed()

    cap_wrong_rid = SyntheticCaptureProvider(
        metadata_overrides={"munbon_dev": lambda _rid: _make_metadata(ALT_RUN_ID, "munbon_dev")}
    )
    _assert_protocol_error(
        ErrorCode.INVALID_METADATA,
        lambda: capture_pair(
            DEFAULT_RUN_ID, cap_wrong_rid, SyntheticObjectStore(), signer=HmacTestSigner()
        ),
    )
    cap_wrong_rid.assert_all_streams_closed()

    # 8. parse_constant (NaN, Infinity, -Infinity), verifier.calls==0, and post-auth read_pair checks
    for bad_json in (b'{"x":NaN}\n', b'{"x":Infinity}\n', b'{"x":-Infinity}\n'):
        s_bad = SyntheticObjectStore()
        s_bad.put_raw_for_test(r_key, bad_json)
        v_bad = HmacTestVerifier()
        _assert_protocol_error(
            ErrorCode.RECEIPT_CORRUPT,
            lambda s=s_bad, v=v_bad: read_pair(DEFAULT_RUN_ID, s, verifier=v),
        )
        assert v_bad.calls == 0

    for bad_pair_mod, expected_err in (
        ("dup_src", ErrorCode.MEMBER_SET_INVALID),
        ("dup_hash", ErrorCode.MEMBER_SET_INVALID),
        ("bad_meta", ErrorCode.INVALID_METADATA),
    ):
        p_mod = json.loads(json.dumps(valid_payload))
        if bad_pair_mod == "dup_src":
            p_mod["members"][1]["source_label"] = p_mod["members"][0]["source_label"]
        elif bad_pair_mod == "dup_hash":
            p_mod["members"][1]["ciphertext_sha256"] = p_mod["members"][0]["ciphertext_sha256"]
        else:
            p_mod["members"][0]["source_label"] = "bad:source/label"
        s_mod = SyntheticObjectStore()
        s_mod.put_raw_for_test(r_key, _build_signed_receipt(p_mod))
        _assert_protocol_error(
            expected_err,
            lambda s=s_mod: read_pair(DEFAULT_RUN_ID, s, verifier=HmacTestVerifier()),
        )
        assert all(k == r_key for k, _ in s_mod.read_calls)

    # 9. Receipt readback stream.key != receipt_key -> STORE_READ_FAILED
    s_bad_rkey = SyntheticObjectStore()

    class WrongKeyStream(_SyntheticReadStream):
        pass

    @contextmanager
    def wrong_key_read(key: str, *, expected_generation: str | None = None) -> Iterator[_SyntheticReadStream]:
        if key == r_key:
            st = WrongKeyStream(key="wrong/key", generation="1", size_bytes=10, chunk_list=[b"x" * 10])
            s_bad_rkey.opened_streams.append(st)
            try:
                yield st
            finally:
                st.closed = True
            return
        with SyntheticObjectStore.read_object(s_bad_rkey, key, expected_generation=expected_generation) as st2:
            yield st2

    s_bad_rkey.read_object = wrong_key_read  # type: ignore[method-assign]
    _assert_protocol_error(
        ErrorCode.STORE_READ_FAILED,
        lambda: capture_pair(
            DEFAULT_RUN_ID, SyntheticCaptureProvider(), s_bad_rkey, signer=HmacTestSigner()
        ),
    )
    s_bad_rkey.assert_all_streams_closed()

    # 10. Non-dict Mapping rejected by encode_canonical_json
    from types import MappingProxyType

    _assert_protocol_error(
        ErrorCode.RECEIPT_CORRUPT,
        lambda: encode_canonical_json(MappingProxyType({"a": 1})),
    )

    # 11. created.key / created.size_bytes mismatch & read_object DSN redaction
    s_ckey = SyntheticObjectStore()
    s_ckey.create_hook = lambda k, p: CreatedObject(key="other/key", generation="1", size_bytes=len(p))
    _assert_protocol_error(
        ErrorCode.STORE_WRITE_FAILED,
        lambda: capture_pair(
            DEFAULT_RUN_ID, SyntheticCaptureProvider(), s_ckey, signer=HmacTestSigner()
        ),
    )
    s_csize = SyntheticObjectStore()
    s_csize.create_hook = lambda k, p: CreatedObject(key=k, generation="1", size_bytes=len(p) + 1)
    _assert_protocol_error(
        ErrorCode.INTEGRITY_MISMATCH,
        lambda: capture_pair(
            DEFAULT_RUN_ID, SyntheticCaptureProvider(), s_csize, signer=HmacTestSigner()
        ),
    )
    s_read_dsn = SyntheticObjectStore()
    s_read_dsn.read_hook = lambda _k, _g: (_ for _ in ()).throw(StoreError(dsn_p))
    err_rd = _assert_protocol_error(
        ErrorCode.STORE_READ_FAILED,
        lambda: read_pair(DEFAULT_RUN_ID, s_read_dsn, verifier=HmacTestVerifier()),
    )
    _assert_no_canary(cred_p, err_rd)

    # 12. Envelope-level RECEIPT_SCHEMA_INVALID & AST forbidden function names
    s_env = SyntheticObjectStore()
    s_env.put_raw_for_test(r_key, encode_canonical_json({"schema": ENVELOPE_SCHEMA, "payload": {}}))
    _assert_protocol_error(
        ErrorCode.RECEIPT_SCHEMA_INVALID,
        lambda: read_pair(DEFAULT_RUN_ID, s_env, verifier=HmacTestVerifier()),
    )
    # 13. Non-bytes chunk rejection in capture and read streams & hyphenated secret markers
    cap_nb = SyntheticCaptureProvider(member_chunks={"munbon_dev": ("not-bytes",), "sensor_data": IRREGULAR_SENSOR})  # type: ignore[dict-item]
    _assert_protocol_error(
        ErrorCode.CAPTURE_FAILED,
        lambda: capture_pair(
            DEFAULT_RUN_ID, cap_nb, SyntheticObjectStore(), signer=HmacTestSigner()
        ),
    )
    s_nb = SyntheticObjectStore()
    s_nb.put_raw_for_test(r_key, good_receipt)
    s_nb.read_transform = lambda e, _exp: (e.generation, None, ["not-bytes"])  # type: ignore[list-item]
    _assert_protocol_error(
        ErrorCode.STORE_READ_FAILED,
        lambda: read_pair(DEFAULT_RUN_ID, s_nb, verifier=HmacTestVerifier()),
    )
    s_nb.assert_all_streams_closed()
    cap_hdr = SyntheticCaptureProvider(
        metadata_overrides={
            "munbon_dev": lambda rid: _make_metadata(
                rid, "munbon_dev", db_engine_version="pg api" + "-key=123"
            )
        }
    )
    _assert_protocol_error(
        ErrorCode.INVALID_METADATA,
        lambda: capture_pair(
            DEFAULT_RUN_ID, cap_hdr, SyntheticObjectStore(), signer=HmacTestSigner()
        ),
    )
