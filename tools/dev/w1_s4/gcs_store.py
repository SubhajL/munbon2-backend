"""Stdlib GCS JSON API v1 create-only resumable & generation-pinned ObjectStore (W1-S4c-1)."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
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
_ASCII_DIGITS_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9]+$")
_RANGE_308_RE: Final[re.Pattern[str]] = re.compile(r"^bytes=0-([0-9]+)$")
_READ_CHUNK_SIZE: Final[int] = 65_536
_MAX_FINALIZE_BODY_BYTES: Final[int] = 1_048_576
_AMBIGUOUS_STATUSES: Final[frozenset[int]] = frozenset({408, 429})


@runtime_checkable
class TokenProvider(Protocol):
    def get_access_token(self) -> str: ...


@dataclass(frozen=True)
class StaticTokenProvider:
    """In-memory or env-sourced bearer provider for offline/test execution."""

    bearer_value: str

    def get_access_token(self) -> str:
        return self.bearer_value


def _effective_port(scheme: str, port: int | None) -> int:
    if port is not None:
        return port
    return 443 if scheme == "https" else 80


@dataclass(frozen=True)
class GcsStoreConfig:
    """Configuration for GcsObjectStore."""

    bucket: str
    prefix: str = ""
    api_base_url: str = DEFAULT_GCS_API_BASE_URL
    allow_insecure_loopback_http: bool = False
    upload_chunk_bytes: int = DEFAULT_UPLOAD_CHUNK_BYTES
    timeout_seconds: float = 30.0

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
        if (
            not isinstance(self.timeout_seconds, (int, float))
            or isinstance(self.timeout_seconds, bool)
            or not math.isfinite(float(self.timeout_seconds))
            or float(self.timeout_seconds) <= 0.0
        ):
            raise StoreError("invalid timeout_seconds")
        if type(self.allow_insecure_loopback_http) is not bool:
            raise StoreError("invalid allow_insecure_loopback_http")
        if type(self.api_base_url) is not str:
            raise StoreError("invalid api_base_url")
        parsed = urlsplit(self.api_base_url)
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
        self._port = _effective_port(parsed.scheme, parsed.port)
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
        if type(tok) is not str or not tok or "\r" in tok or "\n" in tok:
            raise StoreError("invalid access token")
        return f"Bearer {tok}"

    def _pin_session_path(self, location: str) -> str:
        if (
            type(location) is not str
            or not location
            or "\\" in location
            or any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in location)
        ):
            raise StoreError("unsafe session location")
        parsed = urlsplit(location)
        if parsed.username or parsed.password or parsed.fragment:
            raise StoreError("unsafe session location")
        if parsed.scheme != self._scheme or parsed.hostname != self._host:
            raise StoreError("cross-origin session location rejected")
        if _effective_port(parsed.scheme, parsed.port) != self._port:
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
                    "Content-Length": str(len(payload)),
                    "Content-Range": f"bytes {offset}-{end}/{total}",
                },
            )
            resp = conn.getresponse()
            status = resp.status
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
        if len(raw) > _MAX_FINALIZE_BODY_BYTES:
            raise AmbiguousWriteError("oversized finalize response")
        try:
            doc = json.loads(raw.decode("utf-8", errors="strict"))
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
            or not gen
            or bucket != self._config.bucket
            or name != wire_key
            or size_val != total
        ):
            raise AmbiguousWriteError("finalize metadata mismatch")
        return CreatedObject(key=protocol_key, generation=gen, size_bytes=size_val)

    def create_object(self, key: str, chunks: Iterable[bytes]) -> CreatedObject:
        wire_key = self._wire_key(key)
        bucket_enc = quote(self._config.bucket, safe="")
        name_enc = quote(wire_key, safe="")
        init_path = f"/upload/storage/v1/b/{bucket_enc}/o?uploadType=resumable&name={name_enc}&ifGenerationMatch=0"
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
        bucket_enc = quote(self._config.bucket, safe="")
        name_enc = quote(wire_key, safe="")
        path = f"/storage/v1/b/{bucket_enc}/o/{name_enc}?alt=media"
        if expected_generation is not None:
            path += f"&generation={quote(expected_generation, safe='')}"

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
            if type(gen) is not str or not gen:
                raise StoreError("missing generation header")
            cl_raw = resp.getheader("Content-Length")
            size_bytes: int | None = None
            if cl_raw is not None:
                parsed_cl = _parse_ascii_uint(cl_raw.strip())
                if parsed_cl is None:
                    raise StoreError("malformed Content-Length")
                size_bytes = parsed_cl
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
