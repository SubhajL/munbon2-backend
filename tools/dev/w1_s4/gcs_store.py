"""Stdlib GCS JSON API v1 create-only resumable & generation-pinned ObjectStore (W1-S4c-1)."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
import http.client
import json
import math
import re
import ssl
from typing import Any, Final, Protocol, runtime_checkable
from urllib.parse import quote, urlsplit

from .backup_set import (
    AmbiguousWriteError,
    CreatedObject,
    ObjectAlreadyExistsError,
    ObjectNotFoundError,
    ObjectStore,
    StoreError,
    StoredObjectStream,
)

MIN_UPLOAD_CHUNK_BYTES: Final[int] = 262_144
DEFAULT_UPLOAD_CHUNK_BYTES: Final[int] = 262_144
DEFAULT_GCS_API_BASE_URL: Final[str] = "https://storage.googleapis.com"
_BUCKET_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]$")
_ASCII_DIGITS_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9]{1,20}$")
_GENERATION_DIGITS_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9]{1,128}$")
_RANGE_308_RE: Final[re.Pattern[str]] = re.compile(r"^bytes=0-([0-9]{1,20})$")
_MAX_BEARER_CHARS: Final[int] = 8_192
_READ_CHUNK_SIZE: Final[int] = 65_536
_MAX_FINALIZE_BODY_BYTES: Final[int] = 1_048_576
_MAX_METADATA_BODY_BYTES: Final[int] = 65_536
_AMBIGUOUS_STATUSES: Final[frozenset[int]] = frozenset({408, 429})
_KMS_KEY_PREFIX_RE: Final[re.Pattern[str]] = re.compile(
    r"^projects/[a-z][a-z0-9-]{4,28}[a-z0-9]/locations/[a-z0-9-]{1,63}"
    r"/keyRings/[A-Za-z0-9_-]{1,63}/cryptoKeys/[A-Za-z0-9_-]{1,63}$"
)
_KMS_VERSION_SUFFIX_RE: Final[re.Pattern[str]] = re.compile(r"^/cryptoKeyVersions/[1-9][0-9]*$")
_GCS_RFC3339_RE: Final[re.Pattern[str]] = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?Z$"
)
_METADATA_FIELDS: Final[str] = "bucket,name,generation,size,kmsKeyName,timeCreated,retentionExpirationTime"


@runtime_checkable
class TokenProvider(Protocol):
    def get_access_token(self) -> str: ...


@dataclass(frozen=True)
class StaticTokenProvider:
    """In-memory or env-sourced bearer provider for offline/test execution."""

    bearer_value: str

    def get_access_token(self) -> str:
        return self.bearer_value


def _extract_valid_port(parsed: Any) -> int | None:
    try:
        port = parsed.port
    except ValueError:
        raise StoreError("invalid url port") from None
    if port is not None and not (1 <= int(port) <= 65535):
        raise StoreError("invalid url port")
    return int(port) if port is not None else None


def _effective_port(scheme: str, port: int | None) -> int:
    if port is not None:
        return port
    return 443 if scheme == "https" else 80


@dataclass(frozen=True)
class GcsObjectGovernance:
    """Verified GCS object metadata proving generation, CMEK key, and retention state."""

    bucket: str
    name: str
    generation: str
    size_bytes: int
    kms_key_name: str | None
    time_created: str | None
    retention_expiration_time: str | None
    retention_duration_seconds: int | None


def _no_duplicate_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError("duplicate json key")
        out[k] = v
    return out


def _reject_constant(val: str) -> Any:
    raise ValueError(f"invalid json constant: {val[:16]}")


def _loads_strict_json(raw: bytes) -> Any:
    return json.loads(
        raw.decode("utf-8", errors="strict"),
        object_pairs_hook=_no_duplicate_pairs,
        parse_constant=_reject_constant,
    )


def _parse_gcs_rfc3339(raw: Any) -> datetime | None:
    if type(raw) is not str or not _GCS_RFC3339_RE.fullmatch(raw):
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def _compute_retention_seconds(created: datetime, expires: datetime) -> int | None:
    if expires <= created:
        return None
    if expires.microsecond == 0 and created.microsecond > 0:
        return (expires - created.replace(microsecond=0)) // timedelta(seconds=1)
    return (expires - created) // timedelta(seconds=1)


@dataclass(frozen=True)
class GcsStoreConfig:
    """Configuration for GcsObjectStore."""

    bucket: str
    prefix: str = ""
    api_base_url: str = DEFAULT_GCS_API_BASE_URL
    allow_insecure_loopback_http: bool = False
    upload_chunk_bytes: int = DEFAULT_UPLOAD_CHUNK_BYTES
    timeout_seconds: float = 30.0
    expected_kms_key_prefix: str | None = None
    require_object_retention: bool = False
    min_retention_seconds: int | None = None

    def __post_init__(self) -> None:
        if type(self.bucket) is not str or not _BUCKET_RE.fullmatch(self.bucket) or ".." in self.bucket:
            raise StoreError("invalid bucket")
        if type(self.prefix) is not str:
            raise StoreError("invalid prefix")
        if self.prefix:
            if (
                self.prefix.startswith("/")
                or self.prefix.endswith("/")
                or ".." in self.prefix
                or "//" in self.prefix
            ):
                raise StoreError("invalid prefix")
        if (
            type(self.upload_chunk_bytes) is not int
            or self.upload_chunk_bytes < MIN_UPLOAD_CHUNK_BYTES
            or self.upload_chunk_bytes % MIN_UPLOAD_CHUNK_BYTES != 0
        ):
            raise StoreError("invalid upload_chunk_bytes")
        if not isinstance(self.timeout_seconds, (int, float)) or isinstance(self.timeout_seconds, bool):
            raise StoreError("invalid timeout_seconds")
        try:
            timeout_f = float(self.timeout_seconds)
        except OverflowError:
            raise StoreError("invalid timeout_seconds") from None
        if not math.isfinite(timeout_f) or timeout_f <= 0.0:
            raise StoreError("invalid timeout_seconds")
        if type(self.allow_insecure_loopback_http) is not bool:
            raise StoreError("invalid allow_insecure_loopback_http")
        if self.expected_kms_key_prefix is not None:
            if type(self.expected_kms_key_prefix) is not str or not _KMS_KEY_PREFIX_RE.fullmatch(
                self.expected_kms_key_prefix
            ):
                raise StoreError("invalid expected_kms_key_prefix")
        if type(self.require_object_retention) is not bool:
            raise StoreError("invalid require_object_retention")
        if self.min_retention_seconds is not None:
            if not self.require_object_retention:
                raise StoreError("min_retention_seconds requires require_object_retention")
            if type(self.min_retention_seconds) is not int or self.min_retention_seconds < 1:
                raise StoreError("invalid min_retention_seconds")
        if type(self.api_base_url) is not str or any(
            ord(ch) <= 0x20 or ord(ch) >= 0x7F for ch in self.api_base_url
        ):
            raise StoreError("invalid api_base_url")
        parsed = urlsplit(self.api_base_url)
        _ = _extract_valid_port(parsed)
        if (
            parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or parsed.path not in ("", "/")
        ):
            raise StoreError("invalid api_base_url")
        if not parsed.hostname:
            raise StoreError("invalid api_base_url host")
        if parsed.scheme == "https":
            return
        if parsed.scheme == "http":
            if self.allow_insecure_loopback_http and parsed.hostname in {"127.0.0.1", "::1"}:
                return
            raise StoreError("insecure http prohibited")
        raise StoreError("unsupported url scheme")

    @property
    def store_id(self) -> str:
        if self.prefix:
            return f"gs://{self.bucket}/{self.prefix}"
        return f"gs://{self.bucket}"


def _parse_ascii_uint(raw: Any) -> int | None:
    if type(raw) is not str or not _ASCII_DIGITS_RE.fullmatch(raw):
        return None
    return int(raw)


class _GcsStoredObjectStream(StoredObjectStream):
    def __init__(
        self,
        *,
        key: str,
        generation: str,
        size_bytes: int | None,
        response: http.client.HTTPResponse,
    ) -> None:
        self._key = key
        self._generation = generation
        self._size_bytes = size_bytes
        self._response = response

    @property
    def key(self) -> str:
        return self._key

    @property
    def generation(self) -> str:
        return self._generation

    @property
    def size_bytes(self) -> int | None:
        return self._size_bytes

    def chunks(self) -> Iterator[bytes]:
        total = 0
        while True:
            try:
                data = self._response.read(_READ_CHUNK_SIZE)
            except (OSError, http.client.HTTPException):
                raise StoreError("read stream interrupted") from None
            if not data:
                break
            total += len(data)
            yield data
        if self._size_bytes is not None and total != self._size_bytes:
            raise StoreError("truncated object read")


class GcsObjectStore(ObjectStore):
    """GCS JSON API v1 create-only resumable upload and generation-pinned reader."""

    def __init__(
        self,
        config: GcsStoreConfig,
        *,
        token_provider: TokenProvider,
    ) -> None:
        self._config = config
        self._token_provider = token_provider
        parsed = urlsplit(config.api_base_url)
        assert parsed.hostname is not None
        self._scheme = parsed.scheme
        self._host = parsed.hostname
        self._port = _effective_port(parsed.scheme, _extract_valid_port(parsed))
        self._ssl_ctx = ssl.create_default_context() if self._scheme == "https" else None

    @property
    def store_id(self) -> str:
        return self._config.store_id

    def _wire_key(self, key: str) -> str:
        if type(key) is not str or not key or key.startswith("/"):
            raise StoreError("invalid object key")
        if self._config.prefix:
            return f"{self._config.prefix}/{key}"
        return key

    def _open_conn(self) -> http.client.HTTPConnection:
        if self._scheme == "https":
            assert self._ssl_ctx is not None
            return http.client.HTTPSConnection(
                self._host,
                self._port,
                timeout=float(self._config.timeout_seconds),
                context=self._ssl_ctx,
            )
        return http.client.HTTPConnection(
            self._host,
            self._port,
            timeout=float(self._config.timeout_seconds),
        )

    def _auth_header(self) -> str:
        tok = self._token_provider.get_access_token()
        if (
            type(tok) is not str
            or not tok
            or len(tok) > _MAX_BEARER_CHARS
            or any(ord(ch) <= 0x20 or ord(ch) >= 0x7F for ch in tok)
        ):
            raise StoreError("invalid access token")
        return f"Bearer {tok}"

    def _pin_session_path(self, location: str) -> str:
        if (
            type(location) is not str
            or not location
            or "\\" in location
            or any(ord(ch) <= 0x20 or ord(ch) >= 0x7F for ch in location)
        ):
            raise StoreError("unsafe session location")
        parsed = urlsplit(location)
        if parsed.username or parsed.password or parsed.fragment:
            raise StoreError("unsafe session location")
        if parsed.scheme != self._scheme or parsed.hostname != self._host:
            raise StoreError("cross-origin session location rejected")
        if _effective_port(parsed.scheme, _extract_valid_port(parsed)) != self._port:
            raise StoreError("cross-port session location rejected")
        if not parsed.path.startswith("/upload/"):
            raise StoreError("unexpected session location path")
        if ".." in parsed.path.split("/"):
            raise StoreError("unsafe session location path segment")
        if parsed.query:
            return f"{parsed.path}?{parsed.query}"
        return parsed.path

    def _cancel_session(self, session_path: str) -> None:
        conn: http.client.HTTPConnection | None = None
        try:
            conn = self._open_conn()
            conn.request(
                "DELETE",
                session_path,
                headers={"Authorization": self._auth_header(), "Content-Length": "0"},
            )
            resp = conn.getresponse()
            resp.read()
        except Exception:
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except OSError:
                    pass

    def _put_intermediate(
        self,
        session_path: str,
        offset: int,
        payload: bytes,
    ) -> int:
        end = offset + len(payload) - 1
        conn = self._open_conn()
        try:
            conn.request(
                "PUT",
                session_path,
                body=payload,
                headers={
                    "Authorization": self._auth_header(),
                    "Content-Length": str(len(payload)),
                    "Content-Range": f"bytes {offset}-{end}/*",
                },
            )
            resp = conn.getresponse()
            status = resp.status
            range_hdr = resp.getheader("Range")
            resp.read()
        except (OSError, http.client.HTTPException):
            raise StoreError("intermediate PUT failed") from None
        finally:
            conn.close()
        if status != 308:
            raise StoreError("unexpected intermediate PUT status")
        if range_hdr is None:
            raise StoreError("missing 308 Range header")
        m = _RANGE_308_RE.fullmatch(range_hdr.strip())
        if not m:
            raise StoreError("malformed 308 Range header")
        new_offset = int(m.group(1)) + 1
        if new_offset <= offset or new_offset > offset + len(payload):
            raise StoreError("no forward progress on 308 Range")
        return new_offset

    def _governance_enabled(self) -> bool:
        return self._config.expected_kms_key_prefix is not None or self._config.require_object_retention

    def _validate_generation_param(self, expected_generation: str | None) -> str | None:
        if expected_generation is None:
            return None
        if type(expected_generation) is not str or not _GENERATION_DIGITS_RE.fullmatch(expected_generation):
            raise StoreError("invalid expected_generation")
        return expected_generation

    def _parse_and_enforce_governance(
        self,
        doc: dict[str, Any],
        *,
        wire_key: str,
        generation: str,
        size_bytes: int,
    ) -> GcsObjectGovernance:
        kms_raw = doc.get("kmsKeyName")
        kms_key_name = kms_raw if type(kms_raw) is str and kms_raw else None
        if self._config.expected_kms_key_prefix is not None:
            prefix = self._config.expected_kms_key_prefix
            if kms_key_name is None or not kms_key_name.startswith(prefix):
                raise StoreError("cmek key mismatch")
            suffix = kms_key_name[len(prefix) :]
            if not _KMS_VERSION_SUFFIX_RE.fullmatch(suffix):
                raise StoreError("cmek key version invalid")

        tc_raw = doc.get("timeCreated")
        ret_raw = doc.get("retentionExpirationTime")
        time_created = tc_raw if type(tc_raw) is str and tc_raw else None
        ret_exp = ret_raw if type(ret_raw) is str and ret_raw else None
        tc_dt = _parse_gcs_rfc3339(time_created) if time_created is not None else None
        ret_dt = _parse_gcs_rfc3339(ret_exp) if ret_exp is not None else None
        ret_dur: int | None = _compute_retention_seconds(tc_dt, ret_dt) if (tc_dt is not None and ret_dt is not None) else None

        if self._config.require_object_retention:
            if tc_dt is None or ret_dt is None:
                raise StoreError("missing or malformed object retention")
            if ret_dur is None or ret_dur < 1:
                raise StoreError("invalid object retention duration")
            if self._config.min_retention_seconds is not None and ret_dur < self._config.min_retention_seconds:
                raise StoreError("object retention below minimum")

        return GcsObjectGovernance(
            bucket=self._config.bucket,
            name=wire_key,
            generation=generation,
            size_bytes=size_bytes,
            kms_key_name=kms_key_name,
            time_created=time_created,
            retention_expiration_time=ret_exp,
            retention_duration_seconds=ret_dur,
        )

    def inspect_object_metadata(
        self,
        key: str,
        *,
        expected_generation: str | None = None,
    ) -> GcsObjectGovernance:
        """Fetch pinned object JSON metadata and enforce configured CMEK/retention policy."""
        wire_key = self._wire_key(key)
        pinned_gen = self._validate_generation_param(expected_generation)
        bucket_enc = quote(self._config.bucket, safe="")
        name_enc = quote(wire_key, safe="")
        path = f"/storage/v1/b/{bucket_enc}/o/{name_enc}?alt=json&fields={quote(_METADATA_FIELDS, safe=',')}"
        if pinned_gen is not None:
            path += f"&generation={quote(pinned_gen, safe='')}"

        conn = self._open_conn()
        try:
            conn.request(
                "GET",
                path,
                headers={
                    "Authorization": self._auth_header(),
                    "Accept-Encoding": "identity",
                },
            )
            resp = conn.getresponse()
            status = resp.status
            ce = resp.getheader("Content-Encoding")
            raw = resp.read(_MAX_METADATA_BODY_BYTES + 1)
        except (OSError, http.client.HTTPException):
            raise StoreError("object metadata read failed") from None
        finally:
            try:
                conn.close()
            except OSError:
                pass

        if status == 404:
            raise ObjectNotFoundError("object not found")
        if status != 200:
            raise StoreError("object metadata read rejected")
        if ce is not None and ce.strip().lower() != "identity":
            raise StoreError("unexpected metadata content encoding")
        if len(raw) > _MAX_METADATA_BODY_BYTES:
            raise StoreError("oversized metadata response")
        try:
            doc = _loads_strict_json(raw)
        except Exception:
            raise StoreError("malformed metadata json") from None
        if type(doc) is not dict:
            raise StoreError("malformed metadata payload")
        gen = doc.get("generation")
        size_parsed = _parse_ascii_uint(doc.get("size"))
        if (
            doc.get("bucket") != self._config.bucket
            or doc.get("name") != wire_key
            or type(gen) is not str
            or not _GENERATION_DIGITS_RE.fullmatch(gen)
            or size_parsed is None
        ):
            raise StoreError("metadata identity mismatch")
        if pinned_gen is not None and gen != pinned_gen:
            raise StoreError("metadata generation mismatch")
        return self._parse_and_enforce_governance(
            doc,
            wire_key=wire_key,
            generation=gen,
            size_bytes=size_parsed,
        )

    def _put_finalize(
        self,
        session_path: str,
        offset: int,
        payload: bytes,
        wire_key: str,
        protocol_key: str,
    ) -> CreatedObject:
        total = offset + len(payload)
        end = total - 1
        conn = self._open_conn()
        try:
            conn.request(
                "PUT",
                session_path,
                body=payload,
                headers={
                    "Authorization": self._auth_header(),
                    "Accept-Encoding": "identity",
                    "Content-Length": str(len(payload)),
                    "Content-Range": f"bytes {offset}-{end}/{total}",
                },
            )
            resp = conn.getresponse()
            status = resp.status
            ce = resp.getheader("Content-Encoding")
            raw = resp.read(_MAX_FINALIZE_BODY_BYTES + 1)
        except (OSError, http.client.HTTPException):
            raise AmbiguousWriteError("finalizing PUT transport error") from None
        finally:
            conn.close()

        if status == 412:
            raise ObjectAlreadyExistsError("object already exists at finalize")
        if status in _AMBIGUOUS_STATUSES or 500 <= status <= 599:
            raise AmbiguousWriteError("finalizing PUT ambiguous status")
        if status not in (200, 201):
            raise StoreError("finalizing PUT rejected")
        if ce is not None and ce.strip().lower() != "identity":
            raise AmbiguousWriteError("unexpected finalize content encoding")
        if len(raw) > _MAX_FINALIZE_BODY_BYTES:
            raise AmbiguousWriteError("oversized finalize response")
        try:
            doc = _loads_strict_json(raw)
        except Exception:
            raise AmbiguousWriteError("malformed finalize response") from None
        if type(doc) is not dict:
            raise AmbiguousWriteError("malformed finalize object")
        gen = doc.get("generation")
        bucket = doc.get("bucket")
        name = doc.get("name")
        size_s = doc.get("size")
        size_val = _parse_ascii_uint(size_s)
        if (
            type(gen) is not str
            or not _GENERATION_DIGITS_RE.fullmatch(gen)
            or bucket != self._config.bucket
            or name != wire_key
            or size_val != total
        ):
            raise AmbiguousWriteError("finalize metadata mismatch")
        if self._governance_enabled():
            self._parse_and_enforce_governance(
                doc,
                wire_key=wire_key,
                generation=gen,
                size_bytes=size_val,
            )
        return CreatedObject(key=protocol_key, generation=gen, size_bytes=size_val)

    def create_object(self, key: str, chunks: Iterable[bytes]) -> CreatedObject:
        wire_key = self._wire_key(key)
        bucket_enc = quote(self._config.bucket, safe="")
        name_enc = quote(wire_key, safe="")
        init_path = f"/upload/storage/v1/b/{bucket_enc}/o?uploadType=resumable&name={name_enc}&ifGenerationMatch=0"
        if self._config.expected_kms_key_prefix is not None:
            init_path += f"&kmsKeyName={quote(self._config.expected_kms_key_prefix, safe='')}"
        init_body = b'{"contentType":"application/octet-stream"}'

        conn = self._open_conn()
        try:
            conn.request(
                "POST",
                init_path,
                body=init_body,
                headers={
                    "Authorization": self._auth_header(),
                    "Content-Type": "application/json; charset=UTF-8",
                    "X-Upload-Content-Type": "application/octet-stream",
                    "Content-Length": str(len(init_body)),
                },
            )
            resp = conn.getresponse()
            status = resp.status
            location = resp.getheader("Location")
            resp.read()
        except (OSError, http.client.HTTPException):
            raise StoreError("resumable session init failed") from None
        finally:
            conn.close()

        if status == 412:
            raise ObjectAlreadyExistsError("object already exists")
        if status not in (200, 201) or not location:
            raise StoreError("resumable session init rejected")
        session_path = self._pin_session_path(location)

        chunk_size = self._config.upload_chunk_bytes
        buf = bytearray()
        offset = 0
        try:
            for part in chunks:
                if type(part) is not bytes:
                    raise StoreError("chunk must be bytes")
                if not part:
                    continue
                buf.extend(part)
                # 1-byte holdback guarantees >= 1 byte remains for the finalizing PUT.
                while len(buf) > chunk_size:
                    send_len = ((len(buf) - 1) // chunk_size) * chunk_size
                    to_send = bytes(buf[:send_len])
                    new_offset = self._put_intermediate(session_path, offset, to_send)
                    committed = new_offset - offset
                    del buf[:committed]
                    offset = new_offset
        except BaseException:
            self._cancel_session(session_path)
            raise

        if not buf:
            self._cancel_session(session_path)
            raise StoreError("empty object upload rejected")
        return self._put_finalize(session_path, offset, bytes(buf), wire_key, key)

    @contextmanager
    def read_object(
        self,
        key: str,
        *,
        expected_generation: str | None = None,
    ) -> Iterator[StoredObjectStream]:
        wire_key = self._wire_key(key)
        pinned_gen = self._validate_generation_param(expected_generation)
        gov: GcsObjectGovernance | None = None
        if self._governance_enabled():
            gov = self.inspect_object_metadata(key, expected_generation=pinned_gen)
            pinned_gen = gov.generation
        bucket_enc = quote(self._config.bucket, safe="")
        name_enc = quote(wire_key, safe="")
        path = f"/storage/v1/b/{bucket_enc}/o/{name_enc}?alt=media"
        if pinned_gen is not None:
            path += f"&generation={quote(pinned_gen, safe='')}"

        conn = self._open_conn()
        resp: http.client.HTTPResponse | None = None
        try:
            conn.request(
                "GET",
                path,
                headers={
                    "Authorization": self._auth_header(),
                    "Accept-Encoding": "identity",
                },
            )
            resp = conn.getresponse()
            if resp.status == 404:
                resp.read()
                raise ObjectNotFoundError("object not found")
            if resp.status != 200:
                resp.read()
                raise StoreError("object read rejected")
            ce = resp.getheader("Content-Encoding")
            if ce is not None and ce.strip().lower() != "identity":
                raise StoreError("unexpected content encoding")
            gen = resp.getheader("x-goog-generation")
            if type(gen) is not str or not _GENERATION_DIGITS_RE.fullmatch(gen):
                raise StoreError("missing generation header")
            if gov is not None and gen != gov.generation:
                raise StoreError("generation drift between metadata and media")
            cl_raw = resp.getheader("Content-Length")
            size_bytes: int | None = None
            if cl_raw is not None:
                parsed_cl = _parse_ascii_uint(cl_raw.strip())
                if parsed_cl is None:
                    raise StoreError("malformed Content-Length")
                size_bytes = parsed_cl
            if gov is not None:
                if size_bytes is None:
                    size_bytes = gov.size_bytes
                elif size_bytes != gov.size_bytes:
                    raise StoreError("size drift between metadata and media")
            yield _GcsStoredObjectStream(
                key=key,
                generation=gen,
                size_bytes=size_bytes,
                response=resp,
            )
        except (ObjectNotFoundError, StoreError):
            raise
        except (OSError, http.client.HTTPException):
            raise StoreError("object read failed") from None
        finally:
            if resp is not None:
                try:
                    resp.close()
                except OSError:
                    pass
            try:
                conn.close()
            except OSError:
                pass
