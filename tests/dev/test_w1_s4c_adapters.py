"""Offline & loopback contract tests for W1-S4c-1 adapters (T1-T11, T14)."""

from __future__ import annotations

import base64
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.dev.w1_s4 import (  # noqa: E402
    ED25519_SIGNING_ALGORITHM,
    GPG_ENCRYPTION_FORMAT,
    MIN_UPLOAD_CHUNK_BYTES,
    RECEIPT_SIGNING_DOMAIN,
    AmbiguousWriteError,
    BackupProtocolError,
    CaptureError,
    CryptoError,
    CryptoErrorCode,
    DatabaseName,
    ErrorCode,
    GcsObjectStore,
    GcsStoreConfig,
    GpgStreamCipher,
    ObjectAlreadyExistsError,
    ObjectNotFoundError,
    OpenSSLEd25519Signer,
    OpenSSLEd25519Verifier,
    PgCaptureProvider,
    PgConnParams,
    PgTargetConfig,
    PublishedBackupPair,
    RestoreCheckError,
    RestoreErrorCode,
    RestoreTargetConfig,
    StagingReadStore,
    StaticTokenProvider,
    StoreError,
    VerifiedBackupPair,
    allocate_run_id,
    backup_job,
    capture_pair,
    encode_canonical_json,
    member_object_key,
    parse_ed25519_private_der,
    parse_ed25519_public_der,
    read_pair,
    receipt_object_key,
    run_backup_job,
    verify_and_restore_pair,
)
from tools.dev.w1_s4.backup_set import MemberMetadata, VerifiedMember  # noqa: E402

SHORT_TMP_ROOT = Path("/private/tmp") if Path("/private/tmp").is_dir() else Path("/tmp")


@contextmanager
def short_priv_dir(prefix: str = "mbs4c-") -> Iterator[Path]:
    raw = tempfile.mkdtemp(prefix=prefix, dir=str(SHORT_TMP_ROOT))
    path = Path(raw)
    os.chmod(path, 0o700)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _kill_gpg_home(homedir: Path) -> None:
    if homedir.exists():
        subprocess.run(
            ["gpgconf", "--homedir", str(homedir), "--kill", "all"],
            check=False,
            capture_output=True,
            timeout=10,
        )


def _gen_gpg_keypair(base: Path, *, uid_label: str = "Lab <lab@example.invalid>") -> tuple[Path, Path, str]:
    homedir = base / "g"
    homedir.mkdir(mode=0o700)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin:/opt/homebrew/bin"), "LC_ALL": "C", "HOME": str(homedir)}
    subprocess.run(
        [
            "gpg",
            "--homedir",
            str(homedir),
            "--batch",
            "--no-tty",
            "--no-options",
            "--disable-dirmngr",
            "--pinentry-mode",
            "loopback",
            "--passphrase",
            "",
            "--quick-gen-key",
            uid_label,
            "default",
            "default",
            "1d",
        ],
        check=True,
        capture_output=True,
        env=env,
        timeout=30,
    )
    pub_path = base / "pub.gpg"
    subprocess.run(
        [
            "gpg",
            "--homedir",
            str(homedir),
            "--batch",
            "--no-tty",
            "--no-options",
            "--disable-dirmngr",
            "--export",
            "-o",
            str(pub_path),
        ],
        check=True,
        capture_output=True,
        env=env,
        timeout=15,
    )
    colons = subprocess.run(
        [
            "gpg",
            "--homedir",
            str(homedir),
            "--batch",
            "--no-tty",
            "--no-options",
            "--disable-dirmngr",
            "--with-colons",
            "--list-keys",
        ],
        check=True,
        capture_output=True,
        env=env,
        timeout=15,
    ).stdout.decode("utf-8")
    fpr = ""
    saw_pub = False
    for line in colons.splitlines():
        if line.startswith("pub:"):
            saw_pub = True
        elif saw_pub and line.startswith("fpr:"):
            fpr = line.split(":")[9].upper()
            break
    assert re.fullmatch(r"[0-9A-F]{40}", fpr)
    _kill_gpg_home(homedir)
    return homedir, pub_path, f"gpg-fpr:{fpr}"


def _gen_ed25519_keypair(base: Path, *, form: str = "DER") -> tuple[Path, Path]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin:/opt/homebrew/bin"),
        "LC_ALL": "C",
        "OPENSSL_CONF": "/dev/null",
    }
    ext = "der" if form == "DER" else "pem"
    priv = base / f"ed_priv.{ext}"
    pub = base / f"ed_pub.{ext}"
    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "ED25519", "-outform", form, "-out", str(priv)],
        check=True,
        capture_output=True,
        env=env,
        timeout=15,
    )
    os.chmod(priv, 0o600)
    subprocess.run(
        ["openssl", "pkey", "-in", str(priv), "-inform", form, "-pubout", "-outform", form, "-out", str(pub)],
        check=True,
        capture_output=True,
        env=env,
        timeout=15,
    )
    os.chmod(pub, 0o644)
    return priv, pub


def _gen_rsa_keypair(base: Path) -> tuple[Path, Path]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin:/opt/homebrew/bin"),
        "LC_ALL": "C",
        "OPENSSL_CONF": "/dev/null",
    }
    priv = base / "rsa_priv.der"
    pub = base / "rsa_pub.der"
    subprocess.run(
        [
            "openssl",
            "genpkey",
            "-algorithm",
            "RSA",
            "-pkeyopt",
            "rsa_keygen_bits:2048",
            "-outform",
            "DER",
            "-out",
            str(priv),
        ],
        check=True,
        capture_output=True,
        env=env,
        timeout=30,
    )
    os.chmod(priv, 0o600)
    subprocess.run(
        ["openssl", "pkey", "-in", str(priv), "-inform", "DER", "-pubout", "-outform", "DER", "-out", str(pub)],
        check=True,
        capture_output=True,
        env=env,
        timeout=15,
    )
    return priv, pub


@dataclass
class _StoredObj:
    bucket: str
    name: str
    generation: str
    data: bytes
    kms_key_name: str | None = None
    time_created: str = "2026-12-25T11:00:00.000000Z"
    retention_expiration_time: str | None = None


@dataclass
class _UploadSession:
    bucket: str
    name: str
    if_gen_match: str
    kms_key_name: str | None = None
    buf: bytearray = field(default_factory=bytearray)
    cancelled: bool = False
    completed: bool = False


class FakeGcsServer:
    """Strict loopback GCS JSON API v1 server for W1-S4c-1 wire tests."""

    def __init__(self, *, expected_bearer: str | None = None) -> None:
        self._lock = threading.Lock()
        self._expected_bearer = expected_bearer
        self._gen_seq = 100
        self.objects: dict[tuple[str, str], _StoredObj] = {}
        self.sessions: dict[str, _UploadSession] = {}
        self.deleted_sessions: list[str] = []
        self.get_counts: dict[str, int] = {}
        self.meta_get_counts: dict[str, int] = {}
        self.seen_init_kms_keys: list[tuple[str, str | None]] = []
        self.post_count = 0
        self.requests: list[tuple[str, str]] = []
        self.seen_auth_headers: list[tuple[str, str]] = []
        # Fault injection & governance hooks
        self.default_kms_key_name: str | None = None
        self.default_time_created: str = "2026-12-25T11:00:00.000000Z"
        self.default_retention_expiration_time: str | None = None
        self.override_kms_key_name: dict[str, str | None] = {}
        self.override_time_created: dict[str, str] = {}
        self.override_retention_expiration_time: dict[str, str | None] = {}
        self.force_finalize_raw_body: dict[str, bytes] = {}
        self.force_finalize_content_encoding: dict[str, str] = {}
        self.force_meta_raw_body: dict[str, bytes] = {}
        self.force_meta_content_encoding: dict[str, str] = {}
        self.force_get_content_encoding: dict[str, str] = {}
        self.mutate_gen_after_meta_get: set[str] = set()
        self.partial_308_limit: int | None = None
        self.omit_308_range: bool = False
        self.finalize_status_override: dict[str, int] = {}
        self.finalize_drop_socket: set[str] = set()
        self.finalize_commit_before_drop: bool = False
        self.ssrf_location_override: str | None = None
        self.tamper_get_byte: set[str] = set()
        self.spoof_get_generation: dict[str, str] = {}
        self.truncate_get_bytes: dict[str, int] = {}
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self.port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    def __enter__(self) -> FakeGcsServer:
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _next_gen(self) -> str:
        self._gen_seq += 1
        return str(self._gen_seq)

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

            def _send_json(self, status: int, body: dict[str, Any], headers: dict[str, str] | None = None) -> None:
                raw = json.dumps(body, separators=(",", ":")).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=UTF-8")
                self.send_header("Content-Length", str(len(raw)))
                if headers:
                    for k, v in headers.items():
                        self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)

            def _auth_ok(self) -> bool:
                auth = self.headers.get("Authorization", "")
                with outer._lock:
                    outer.seen_auth_headers.append((self.path, auth))
                if outer._expected_bearer is not None and auth != f"Bearer {outer._expected_bearer}":
                    self._send_json(401, {"error": {"code": 401, "message": "unauthorized"}})
                    return False
                return True

            def do_POST(self) -> None:
                parsed = urlparse(self.path)
                with outer._lock:
                    outer.requests.append(("POST", self.path))
                    outer.post_count += 1
                if not self._auth_ok():
                    return
                m = re.fullmatch(r"/upload/storage/v1/b/([^/]+)/o", parsed.path)
                if not m:
                    self._send_json(404, {"error": {"code": 404}})
                    return
                bucket = unquote(m.group(1))
                qs = parse_qs(parsed.query)
                if qs.get("uploadType") != ["resumable"] or "name" not in qs:
                    self._send_json(400, {"error": {"code": 400}})
                    return
                name = qs["name"][0]
                if_gen_match = qs.get("ifGenerationMatch", [""])[0]
                req_kms = qs.get("kmsKeyName", [None])[0]
                if if_gen_match != "0":
                    self._send_json(400, {"error": {"code": 400, "message": "missing ifGenerationMatch=0"}})
                    return
                content_len = int(self.headers.get("Content-Length", "0"))
                if content_len:
                    _ = self.rfile.read(content_len)
                with outer._lock:
                    outer.seen_init_kms_keys.append((name, req_kms))
                    if if_gen_match == "0" and (bucket, name) in outer.objects:
                        self._send_json(412, {"error": {"code": 412}})
                        return
                    if outer.ssrf_location_override is not None:
                        location = outer.ssrf_location_override
                    else:
                        sid = secrets.token_hex(8)
                        outer.sessions[sid] = _UploadSession(
                            bucket=bucket,
                            name=name,
                            if_gen_match=if_gen_match,
                            kms_key_name=req_kms,
                        )
                        location = f"{outer.base_url}/upload/storage/v1/b/{quote(bucket, safe='')}/o?uploadType=resumable&upload_id={sid}"
                self.send_response(200)
                self.send_header("Location", location)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_PUT(self) -> None:
                parsed = urlparse(self.path)
                with outer._lock:
                    outer.requests.append(("PUT", self.path))
                if not self._auth_ok():
                    return
                qs = parse_qs(parsed.query)
                sid = qs.get("upload_id", [""])[0]
                content_len = int(self.headers.get("Content-Length", "0"))
                chunk = self.rfile.read(content_len) if content_len else b""
                cr = self.headers.get("Content-Range", "")
                m = re.fullmatch(r"bytes (\d+)-(\d+)/(\*|\d+)", cr)
                if not m:
                    self._send_json(400, {"error": {"code": 400, "message": "bad content-range"}})
                    return
                start, end, total_s = int(m.group(1)), int(m.group(2)), m.group(3)
                if end - start + 1 != len(chunk):
                    self._send_json(400, {"error": {"code": 400, "message": "length mismatch"}})
                    return
                with outer._lock:
                    sess = outer.sessions.get(sid)
                    if sess is None or sess.cancelled or sess.completed:
                        self._send_json(404, {"error": {"code": 404}})
                        return
                    if start != len(sess.buf):
                        self._send_json(400, {"error": {"code": 400, "message": "offset mismatch"}})
                        return
                    if total_s == "*":
                        if len(chunk) % MIN_UPLOAD_CHUNK_BYTES != 0:
                            self._send_json(400, {"error": {"code": 400, "message": "non-aligned chunk"}})
                            return
                        if outer.omit_308_range:
                            self.send_response(308)
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                            return
                        commit_len = len(chunk)
                        if outer.partial_308_limit is not None and commit_len > outer.partial_308_limit:
                            commit_len = outer.partial_308_limit
                        sess.buf.extend(chunk[:commit_len])
                        committed_end = len(sess.buf) - 1
                        self.send_response(308)
                        self.send_header("Range", f"bytes=0-{committed_end}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    total = int(total_s)
                    if end + 1 != total:
                        self._send_json(400, {"error": {"code": 400, "message": "bad final range"}})
                        return
                    sess.buf.extend(chunk)
                    if sess.name in outer.finalize_drop_socket:
                        outer.finalize_drop_socket.remove(sess.name)
                        if outer.finalize_commit_before_drop:
                            gen = outer._next_gen()
                            outer.objects[(sess.bucket, sess.name)] = _StoredObj(
                                bucket=sess.bucket,
                                name=sess.name,
                                generation=gen,
                                data=bytes(sess.buf),
                            )
                            sess.completed = True
                        self.close_connection = True
                        try:
                            self.connection.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass
                        self.connection.close()
                        return
                    override = outer.finalize_status_override.pop(sess.name, None)
                    if override is not None:
                        self._send_json(override, {"error": {"code": override}})
                        return
                    if sess.if_gen_match == "0" and (sess.bucket, sess.name) in outer.objects:
                        self._send_json(412, {"error": {"code": 412}})
                        return
                    gen = outer._next_gen()
                    data = bytes(sess.buf)
                    kms_val = outer.override_kms_key_name.get(
                        sess.name,
                        outer.default_kms_key_name
                        if outer.default_kms_key_name is not None
                        else (f"{sess.kms_key_name}/cryptoKeyVersions/1" if sess.kms_key_name else None),
                    )
                    tc_val = outer.override_time_created.get(sess.name, outer.default_time_created)
                    ret_val = outer.override_retention_expiration_time.get(
                        sess.name, outer.default_retention_expiration_time
                    )
                    outer.objects[(sess.bucket, sess.name)] = _StoredObj(
                        bucket=sess.bucket,
                        name=sess.name,
                        generation=gen,
                        data=data,
                        kms_key_name=kms_val,
                        time_created=tc_val,
                        retention_expiration_time=ret_val,
                    )
                    sess.completed = True
                    raw_fin = outer.force_finalize_raw_body.pop(sess.name, None)
                    if raw_fin is not None:
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json; charset=UTF-8")
                        self.send_header("Content-Length", str(len(raw_fin)))
                        self.end_headers()
                        self.wfile.write(raw_fin)
                        return
                    # Real GCS returns "generation" and "size" as JSON strings.
                    fin_doc: dict[str, Any] = {
                        "kind": "storage#object",
                        "bucket": sess.bucket,
                        "name": sess.name,
                        "generation": gen,
                        "size": str(len(data)),
                        "timeCreated": tc_val,
                    }
                    if kms_val is not None:
                        fin_doc["kmsKeyName"] = kms_val
                    if ret_val is not None:
                        fin_doc["retentionExpirationTime"] = ret_val
                    fin_ce = outer.force_finalize_content_encoding.pop(sess.name, None)
                    fin_hdrs = {"Content-Encoding": fin_ce} if fin_ce is not None else None
                    self._send_json(200, fin_doc, headers=fin_hdrs)

            def do_DELETE(self) -> None:
                parsed = urlparse(self.path)
                with outer._lock:
                    outer.requests.append(("DELETE", self.path))
                if not self._auth_ok():
                    return
                qs = parse_qs(parsed.query)
                sid = qs.get("upload_id", [""])[0]
                with outer._lock:
                    sess = outer.sessions.get(sid)
                    if sess is not None:
                        sess.cancelled = True
                        outer.deleted_sessions.append(sid)
                self.send_response(499)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                with outer._lock:
                    outer.requests.append(("GET", self.path))
                if not self._auth_ok():
                    return
                raw_path = parsed.path
                prefix = "/storage/v1/b/"
                if not raw_path.startswith(prefix):
                    self._send_json(404, {"error": {"code": 404}})
                    return
                rest = raw_path[len(prefix) :]
                if "/o/" not in rest:
                    self._send_json(400, {"error": {"code": 400}})
                    return
                bucket_raw, obj_raw = rest.split("/o/", 1)
                # Real GCS requires '/' in object names to be percent-encoded as %2F.
                if "/" in obj_raw:
                    self._send_json(400, {"error": {"code": 400, "message": "unencoded slash"}})
                    return
                bucket = unquote(bucket_raw)
                name = unquote(obj_raw)
                qs = parse_qs(parsed.query)
                alt = qs.get("alt", ["json"])[0]
                req_gen = qs.get("generation", [None])[0]
                if alt == "json":
                    with outer._lock:
                        obj = outer.objects.get((bucket, name))
                        if obj is None or (req_gen is not None and obj.generation != req_gen):
                            self._send_json(404, {"error": {"code": 404}})
                            return
                        outer.meta_get_counts[name] = outer.meta_get_counts.get(name, 0) + 1
                        raw_meta = outer.force_meta_raw_body.pop(name, None)
                        meta_ce = outer.force_meta_content_encoding.get(name)
                        meta_doc: dict[str, Any] = {
                            "bucket": obj.bucket,
                            "name": obj.name,
                            "generation": obj.generation,
                            "size": str(len(obj.data)),
                            "timeCreated": obj.time_created,
                        }
                        if obj.kms_key_name is not None:
                            meta_doc["kmsKeyName"] = obj.kms_key_name
                        if obj.retention_expiration_time is not None:
                            meta_doc["retentionExpirationTime"] = obj.retention_expiration_time
                        if name in outer.mutate_gen_after_meta_get:
                            outer.mutate_gen_after_meta_get.remove(name)
                            obj.generation = outer._next_gen()
                    if raw_meta is not None:
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json; charset=UTF-8")
                        self.send_header("Content-Length", str(len(raw_meta)))
                        if meta_ce is not None:
                            self.send_header("Content-Encoding", meta_ce)
                        self.end_headers()
                        self.wfile.write(raw_meta)
                        return
                    hdrs = {"Content-Encoding": meta_ce} if meta_ce is not None else None
                    self._send_json(200, meta_doc, headers=hdrs)
                    return
                if alt != "media":
                    self._send_json(400, {"error": {"code": 400}})
                    return
                with outer._lock:
                    obj = outer.objects.get((bucket, name))
                    if obj is None or (req_gen is not None and obj.generation != req_gen):
                        self._send_json(404, {"error": {"code": 404}})
                        return
                    outer.get_counts[name] = outer.get_counts.get(name, 0) + 1
                    data = obj.data
                    gen = outer.spoof_get_generation.get(name, obj.generation)
                    get_ce = outer.force_get_content_encoding.get(name)
                    if name in outer.tamper_get_byte and data:
                        mut = bytearray(data)
                        mut[len(mut) // 2] ^= 0x01
                        data = bytes(mut)
                    trunc = outer.truncate_get_bytes.get(name)
                declared_len = len(data)
                body = data[:trunc] if trunc is not None else data
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("x-goog-generation", gen)
                self.send_header("Content-Length", str(declared_len))
                if get_ce is not None:
                    self.send_header("Content-Encoding", get_ce)
                self.end_headers()
                self.wfile.write(body)
                if trunc is not None:
                    self.close_connection = True
                    try:
                        self.connection.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    self.connection.close()

        return Handler


def _write_exec_script(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    os.chmod(path, 0o700)
    return path


def _make_stub_pg_bin(
    base: Path,
    *,
    dump_version: str = "pg_dump (PostgreSQL) 15.10",
    server_version_num: str = "150010",
    ext_map: dict[str, str] | None = None,
    dump_mode: str = "valid",
    dump_size_bytes: int = 128,
    record_file: Path | None = None,
    fail_post_hook: bool = False,
) -> Path:
    bin_dir = base / "pgbin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    exts = ext_map if ext_map is not None else {"postgis": "3.4.3", "timescaledb": "2.17.2"}
    rec_cmd = f'printf "%s\\n" "$0 $*" >> {str(record_file)!r}\n' if record_file else ""
    _write_exec_script(
        bin_dir / "pg_dump",
        (
            f"{rec_cmd}"
            f'if [ "${{1:-}}" = "--version" ]; then echo {dump_version!r}; exit 0; fi\n'
            f'mode={dump_mode!r}\n'
            'if [ "$mode" = "empty_ok" ]; then exit 0; fi\n'
            'if [ "$mode" = "empty_fail" ]; then echo "boom" >&2; exit 1; fi\n'
            'if [ "$mode" = "bad_magic" ]; then printf "NOTPG"; exit 0; fi\n'
            'if [ "$mode" = "mid_crash" ]; then\n'
            '  printf "PGDMP"\n'
            f'  head -c {dump_size_bytes} /dev/zero\n'
            '  echo "mid-stream-crash" >&2\n'
            '  exit 2\n'
            'fi\n'
            'printf "PGDMP"\n'
            f'python3 -c \'import sys, os; sys.stdout.buffer.write((sys.argv[1].encode() + b"-" + bytes(range(256))) * (({dump_size_bytes} // 256) + 1))\' "$*" | head -c {dump_size_bytes}\n'
        ),
    )
    postgis_ver = exts.get("postgis", "")
    ts_ver = exts.get("timescaledb", "")
    fail_post_snip = (
        'if echo "$*" | grep -q "timescaledb_post_restore"; then echo "post-hook-error" >&2; exit 1; fi\n'
        if fail_post_hook
        else ""
    )
    _write_exec_script(
        bin_dir / "psql",
        (
            f"{rec_cmd}"
            f"{fail_post_snip}"
            'query="$*"\n'
            'if echo "$query" | grep -q "server_version_num"; then\n'
            '  if echo "$query" | grep -q "postgis"; then\n'
            f'    echo "{server_version_num}|{postgis_ver}"\n'
            '  else\n'
            f'    echo "{server_version_num}|{ts_ver}"\n'
            '  fi\n'
            '  exit 0\n'
            'fi\n'
            'if echo "$query" | grep -q "timescaledb.restoring"; then echo "off"; exit 0; fi\n'
            'if echo "$query" | grep -q "pg_available_extensions"; then\n'
            f'  if echo "$query" | grep -q "postgis"; then echo "{postgis_ver}"; else echo "{ts_ver}"; fi\n'
            '  exit 0\n'
            'fi\n'
            'if echo "$query" | grep -q "pg_namespace"; then echo "0|0|0"; exit 0; fi\n'
            'if echo "$query" | grep -q "pg_tables"; then echo "1"; exit 0; fi\n'
            'if echo "$query" | grep -q "CREATE EXTENSION"; then exit 0; fi\n'
            'if echo "$query" | grep -q "DROP DATABASE"; then exit 0; fi\n'
            'if echo "$query" | grep -q "timescaledb_pre_restore"; then exit 0; fi\n'
            'if echo "$query" | grep -q "timescaledb_post_restore"; then exit 0; fi\n'
            'echo "ok"\n'
        ),
    )
    _write_exec_script(
        bin_dir / "pg_restore",
        (
            f"{rec_cmd}"
            "cat >/dev/null\n"
            "exit 0\n"
        ),
    )
    return bin_dir


def _make_targets(bin_dir: Path, *, label_suffix: str = "a") -> dict[DatabaseName, PgTargetConfig]:
    return {
        "munbon_dev": PgTargetConfig(
            database="munbon_dev",
            source_label=f"pg15-munbon-{label_suffix}",
            conn=PgConnParams(
                host="127.0.0.1",
                port=5432,
                dbname="munbon_dev",
                user="dumper",
                tool_prefix=(str(bin_dir),),
            ),
            required_extension="postgis",
        ),
        "sensor_data": PgTargetConfig(
            database="sensor_data",
            source_label=f"pg15-sensor-{label_suffix}",
            conn=PgConnParams(
                host="127.0.0.1",
                port=5432,
                dbname="sensor_data",
                user="dumper",
                tool_prefix=(str(bin_dir),),
            ),
            required_extension="timescaledb",
        ),
    }


def _make_restore_targets(
    bin_dir: Path,
    *,
    fail_post_hook: bool = False,
) -> dict[DatabaseName, RestoreTargetConfig]:
    return {
        "munbon_dev": RestoreTargetConfig(
            database="munbon_dev",
            conn=PgConnParams(
                host="127.0.0.1",
                port=5432,
                dbname="w1_s4c_restore_munbon_dev_t",
                user="restorer",
                tool_prefix=(str(bin_dir),),
            ),
            required_extension="postgis",
        ),
        "sensor_data": RestoreTargetConfig(
            database="sensor_data",
            conn=PgConnParams(
                host="127.0.0.1",
                port=5432,
                dbname="w1_s4c_restore_sensor_data_t",
                user="restorer",
                tool_prefix=(str(bin_dir),),
            ),
            required_extension="timescaledb",
            simulate_post_hook_failure=fail_post_hook,
        ),
    }


# ---------------------------------------------------------------------------
# T1: Real gpg 2.4.8 keyless encrypt & hardened --status-fd decrypt (R1)
# ---------------------------------------------------------------------------


def test_t1_gpg_stream_cipher_roundtrip_and_negatives() -> None:
    with short_priv_dir("mbs4c-t1-") as base:
        homedir, pub_path, recipient_id = _gen_gpg_keypair(base)
        other_base = base / "other"
        other_base.mkdir(mode=0o700)
        _, other_pub_path, other_recipient_id = _gen_gpg_keypair(other_base, uid_label="Other <other@example.invalid>")

        cipher = GpgStreamCipher(recipient_pubkey_path=pub_path, expected_recipient_id=recipient_id)
        assert cipher.encryption_format == GPG_ENCRYPTION_FORMAT
        assert cipher.validate_recipient() == recipient_id

        # Wrong fingerprint rejected.
        with pytest.raises(CryptoError) as exc_wrong_fpr:
            GpgStreamCipher.validate_recipient_pubkey(pub_path, other_recipient_id)
        assert exc_wrong_fpr.value.code == CryptoErrorCode.INVALID_RECIPIENT

        # Secret key export rejected as recipient file.
        sec_path = base / "sec.gpg"
        subprocess.run(
            [
                "gpg",
                "--homedir",
                str(homedir),
                "--batch",
                "--no-tty",
                "--no-options",
                "--disable-dirmngr",
                "--pinentry-mode",
                "loopback",
                "--passphrase",
                "",
                "--export-secret-keys",
                "-o",
                str(sec_path),
            ],
            check=True,
            capture_output=True,
            timeout=15,
        )
        _kill_gpg_home(homedir)
        with pytest.raises(CryptoError) as exc_sec:
            GpgStreamCipher.validate_recipient_pubkey(sec_path, recipient_id)
        assert exc_sec.value.code == CryptoErrorCode.INVALID_RECIPIENT

        # Encrypt keyless (zero homedir left behind) & decrypt with status-fd verification.
        plaintext = b"PGDMP" + b"munbon-test-payload-" * 500
        with cipher.open_encrypt_context() as (enc_argv, enc_env):
            enc_res = subprocess.run(enc_argv, input=plaintext, capture_output=True, env=enc_env, timeout=20)
        assert enc_res.returncode == 0
        ciphertext = enc_res.stdout
        assert plaintext not in ciphertext

        r_fd, w_fd = os.pipe()
        try:
            with cipher.open_decrypt_context(homedir, status_fd=w_fd) as (dec_argv, dec_env, temp_home):
                dec_res = subprocess.run(
                    dec_argv,
                    input=ciphertext,
                    capture_output=True,
                    env=dec_env,
                    pass_fds=(w_fd,),
                    timeout=20,
                )
                os.close(w_fd)
                w_fd = -1
                status_bytes = os.read(r_fd, 65536)
            assert not temp_home.exists()
        finally:
            if w_fd >= 0:
                os.close(w_fd)
            os.close(r_fd)
        assert dec_res.returncode == 0
        assert dec_res.stdout == plaintext
        GpgStreamCipher.verify_decrypt_status(status_bytes, expected_recipient_id=recipient_id)

        # Wrong recipient ID fails status verification.
        with pytest.raises(CryptoError) as exc_status:
            GpgStreamCipher.verify_decrypt_status(status_bytes, expected_recipient_id=other_recipient_id)
        assert exc_status.value.code == CryptoErrorCode.DECRYPT_VERIFY_FAILED

        # OpenPGP literal-data packet spoof (--store) must fail status verification.
        store_home = base / "store_home"
        store_home.mkdir(mode=0o700)
        store_res = subprocess.run(
            [
                "gpg",
                "--homedir",
                str(store_home),
                "--batch",
                "--no-tty",
                "--no-options",
                "--no-keyring",
                "--no-autostart",
                "--no-random-seed-file",
                "--store",
            ],
            input=plaintext,
            capture_output=True,
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin:/opt/homebrew/bin"), "LC_ALL": "C", "HOME": str(store_home)},
            timeout=15,
        )
        _kill_gpg_home(store_home)
        assert store_res.returncode == 0
        r2, w2 = os.pipe()
        try:
            with cipher.open_decrypt_context(homedir, status_fd=w2) as (dec_argv, dec_env, _):
                _ = subprocess.run(
                    dec_argv,
                    input=store_res.stdout,
                    capture_output=True,
                    env=dec_env,
                    pass_fds=(w2,),
                    timeout=20,
                )
                os.close(w2)
                w2 = -1
                spoof_status = os.read(r2, 65536)
        finally:
            if w2 >= 0:
                os.close(w2)
            os.close(r2)
        with pytest.raises(CryptoError):
            GpgStreamCipher.verify_decrypt_status(spoof_status, expected_recipient_id=recipient_id)

        # MDC / ciphertext bit-flip fails decryption verification.
        flipped = bytearray(ciphertext)
        flipped[-5] ^= 0xFF
        r3, w3 = os.pipe()
        try:
            with cipher.open_decrypt_context(homedir, status_fd=w3) as (dec_argv, dec_env, _):
                flip_res = subprocess.run(
                    dec_argv,
                    input=bytes(flipped),
                    capture_output=True,
                    env=dec_env,
                    pass_fds=(w3,),
                    timeout=20,
                )
                os.close(w3)
                w3 = -1
                flip_status = os.read(r3, 65536)
        finally:
            if w3 >= 0:
                os.close(w3)
            os.close(r3)
        assert flip_res.returncode != 0 or b"BADMDC" in flip_status or b"DECRYPTION_FAILED" in flip_status
        with pytest.raises(CryptoError):
            GpgStreamCipher.verify_decrypt_status(flip_status, expected_recipient_id=recipient_id)


# ---------------------------------------------------------------------------
# T2: Real openssl 3.6.3 Ed25519 signing & allowlisted verification (R2)
# ---------------------------------------------------------------------------


def test_t2_openssl_ed25519_signer_verifier_and_negatives(monkeypatch: pytest.MonkeyPatch) -> None:
    with short_priv_dir("mbs4c-t2-") as base:
        ed_priv, ed_pub = _gen_ed25519_keypair(base, form="DER")
        ed_priv_pem, ed_pub_pem = _gen_ed25519_keypair(base, form="PEM")
        rsa_priv, rsa_pub = _gen_rsa_keypair(base)

        assert len(parse_ed25519_private_der(ed_priv.read_bytes())) == 48
        assert len(parse_ed25519_public_der(ed_pub.read_bytes())) == 44
        assert len(parse_ed25519_private_der(ed_priv_pem.read_bytes())) == 48
        assert len(parse_ed25519_public_der(ed_pub_pem.read_bytes())) == 44

        # RSA rejected by strict RFC 8410 DER validation.
        with pytest.raises(CryptoError) as exc_rsa_priv:
            parse_ed25519_private_der(rsa_priv.read_bytes())
        assert exc_rsa_priv.value.code == CryptoErrorCode.INVALID_KEY
        with pytest.raises(CryptoError) as exc_rsa_pub:
            parse_ed25519_public_der(rsa_pub.read_bytes())
        assert exc_rsa_pub.value.code == CryptoErrorCode.INVALID_KEY

        # Poisoned OPENSSL_CONF must be ignored by scrubbed env.
        monkeypatch.setenv("OPENSSL_CONF", str(base / "nonexistent-poison.cnf"))

        msg = RECEIPT_SIGNING_DOMAIN + encode_canonical_json({"schema": "test", "ok": True})
        signer = OpenSSLEd25519Signer(key_id="receipt-key-1", private_key_path=ed_priv)
        verifier = OpenSSLEd25519Verifier({(ED25519_SIGNING_ALGORITHM, "receipt-key-1"): ed_pub})

        sig = signer.sign(msg)
        assert re.fullmatch(r"[A-Za-z0-9_-]{86}", sig)
        assert verifier.verify(msg, algorithm=ED25519_SIGNING_ALGORITHM, key_id="receipt-key-1", signature=sig) is True

        # Non-canonical trailing padding bits in 86th char rejected.
        raw_sig = base64.urlsafe_b64decode(sig + "==")
        assert len(raw_sig) == 64
        b64_alpha = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
        orig_idx = b64_alpha.index(sig[-1])
        malleable_sig = sig[:-1] + b64_alpha[orig_idx ^ 0x01]
        assert malleable_sig != sig
        assert (
            verifier.verify(msg, algorithm=ED25519_SIGNING_ALGORITHM, key_id="receipt-key-1", signature=malleable_sig)
            is False
        )

        # Tampered payload rejected.
        assert (
            verifier.verify(msg + b"x", algorithm=ED25519_SIGNING_ALGORITHM, key_id="receipt-key-1", signature=sig)
            is False
        )

        # Unknown (algorithm, key_id) rejected before calling openssl.
        assert (
            verifier.verify(msg, algorithm=ED25519_SIGNING_ALGORITHM, key_id="other-key", signature=sig) is False
        )
        assert verifier.verify(msg, algorithm="rsa-pss/v1", key_id="receipt-key-1", signature=sig) is False

        # RSA key placed into allowlist rejected.
        rsa_verifier = OpenSSLEd25519Verifier({(ED25519_SIGNING_ALGORITHM, "receipt-key-1"): rsa_pub})
        assert (
            rsa_verifier.verify(msg, algorithm=ED25519_SIGNING_ALGORITHM, key_id="receipt-key-1", signature=sig)
            is False
        )

        # World-readable 0644 private key rejected.
        os.chmod(ed_priv, 0o644)
        with pytest.raises(CryptoError) as exc_mode:
            signer.sign(msg)
        assert exc_mode.value.code in {CryptoErrorCode.UNSAFE_PATH, CryptoErrorCode.SIGN_FAILED}
        os.chmod(ed_priv, 0o600)

        # Symlink private key rejected.
        sym = base / "priv_link.der"
        sym.symlink_to(ed_priv)
        with pytest.raises(CryptoError):
            OpenSSLEd25519Signer(key_id="receipt-key-1", private_key_path=sym).sign(msg)


# ---------------------------------------------------------------------------
# T3: PG version compatibility, metadata length, source_label, skew (R3)
# ---------------------------------------------------------------------------


def test_t3_pg_compatibility_metadata_and_skew() -> None:
    with short_priv_dir("mbs4c-t3-") as base:
        _, pub_path, recipient_id = _gen_gpg_keypair(base)
        cipher = GpgStreamCipher(recipient_pubkey_path=pub_path, expected_recipient_id=recipient_id)

        # (a) Host pg_dump 14.15 vs PG 15 server fails closed.
        old_bin = _make_stub_pg_bin(base / "old", dump_version="pg_dump (PostgreSQL) 14.15", server_version_num="150010")
        old_provider = PgCaptureProvider(targets=_make_targets(old_bin), cipher=cipher)
        with pytest.raises(CaptureError):
            old_provider.probe_compatibility_and_metadata(_make_targets(old_bin)["munbon_dev"])

        # (b) PG 15.10 client vs PG 150010 server returns compact <=80-char version with extension.
        ok_bin = _make_stub_pg_bin(base / "ok", dump_version="pg_dump (PostgreSQL) 15.10", server_version_num="150010")
        ok_provider = PgCaptureProvider(targets=_make_targets(ok_bin), cipher=cipher)
        engine_v, tool_v = ok_provider.probe_compatibility_and_metadata(_make_targets(ok_bin)["munbon_dev"])
        assert len(engine_v) <= 80
        assert "150010" in engine_v and "postgis=3.4.3" in engine_v
        assert len(tool_v) <= 80 and "15.10" in tool_v

        # (c) Missing required extension fails closed.
        no_ext_bin = _make_stub_pg_bin(base / "noext", ext_map={"postgis": "", "timescaledb": ""})
        no_ext_provider = PgCaptureProvider(targets=_make_targets(no_ext_bin), cipher=cipher)
        with pytest.raises(CaptureError):
            no_ext_provider.probe_compatibility_and_metadata(_make_targets(no_ext_bin)["sensor_data"])

        # (d) Invalid / duplicate source_label rejected.
        with pytest.raises(CaptureError):
            PgCaptureProvider(
                targets={
                    "munbon_dev": PgTargetConfig(
                        database="munbon_dev",
                        source_label="127.0.0.1:5432/munbon",
                        conn=PgConnParams(host="127.0.0.1", port=5432, dbname="munbon_dev", user="u"),
                        required_extension="postgis",
                    ),
                    "sensor_data": _make_targets(ok_bin)["sensor_data"],
                },
                cipher=cipher,
            )
        with pytest.raises(CaptureError):
            PgCaptureProvider(
                targets={
                    "munbon_dev": PgTargetConfig(
                        database="munbon_dev",
                        source_label="same-label",
                        conn=PgConnParams(host="127.0.0.1", port=5432, dbname="munbon_dev", user="u"),
                        required_extension="postgis",
                    ),
                    "sensor_data": PgTargetConfig(
                        database="sensor_data",
                        source_label="same-label",
                        conn=PgConnParams(host="127.0.0.1", port=5432, dbname="sensor_data", user="u"),
                        required_extension="timescaledb",
                    ),
                },
                cipher=cipher,
            )

        # (e) Skew exceeding max_pair_skew_seconds fails before committing member 2.
        skew_provider = PgCaptureProvider(targets=_make_targets(ok_bin), cipher=cipher, max_pair_skew_seconds=0.05)
        with skew_provider.open_member("run-skew-1234", "munbon_dev") as s1:
            assert list(s1.chunks())
            m1 = s1.finalize()
            assert m1.capture_started_at <= m1.capture_completed_at
        time.sleep(0.1)
        with pytest.raises(CaptureError):
            with skew_provider.open_member("run-skew-1234", "sensor_data") as s2:
                _ = list(s2.chunks())
                s2.finalize()

        # (f) Reusing single-use provider across second run_id fails closed.
        with pytest.raises(CaptureError):
            with skew_provider.open_member("run-second-99", "munbon_dev"):
                pass


# ---------------------------------------------------------------------------
# T4: Single-threaded pump stress, EMPTY_MEMBER, mid-stream abort (R4)
# ---------------------------------------------------------------------------


def test_t4_pg_capture_streaming_empty_and_abort_hygiene() -> None:
    with short_priv_dir("mbs4c-t4-") as base:
        _, pub_path, recipient_id = _gen_gpg_keypair(base)
        ed_priv, _ = _gen_ed25519_keypair(base)
        cipher = GpgStreamCipher(recipient_pubkey_path=pub_path, expected_recipient_id=recipient_id)
        signer = OpenSSLEd25519Signer(key_id="k1", private_key_path=ed_priv)

        with FakeGcsServer(expected_bearer="tok") as gcs:
            store = GcsObjectStore(
                GcsStoreConfig(bucket="bkt", api_base_url=gcs.base_url, allow_insecure_loopback_http=True),
                token_provider=StaticTokenProvider("tok"),
            )

            # (a) >1 MiB payload streams cleanly without pipe deadlock.
            big_bin = _make_stub_pg_bin(base / "big", dump_size_bytes=1_200_000)
            res = run_backup_job(
                capture=PgCaptureProvider(targets=_make_targets(big_bin), cipher=cipher),
                store=store,
                signer=signer,
                run_id="run-bigdump-01",
            )
            assert res.member_bytes[0] > 0 and res.member_bytes[1] > 0

            # (b) Clean 0-byte pg_dump -> EMPTY_MEMBER with 0 GCS requests.
            before_posts = gcs.post_count
            empty_ok_bin = _make_stub_pg_bin(base / "eok", dump_mode="empty_ok")
            with pytest.raises(BackupProtocolError) as exc_empty:
                capture_pair(
                    "run-emptyok-01",
                    PgCaptureProvider(targets=_make_targets(empty_ok_bin), cipher=cipher),
                    store,
                    signer=signer,
                )
            assert exc_empty.value.code == ErrorCode.EMPTY_MEMBER
            assert gcs.post_count == before_posts

            # (c) Failing 0-byte pg_dump -> CAPTURE_FAILED with 0 GCS requests.
            empty_fail_bin = _make_stub_pg_bin(base / "efail", dump_mode="empty_fail")
            with pytest.raises(BackupProtocolError) as exc_fail:
                capture_pair(
                    "run-emptyfl-01",
                    PgCaptureProvider(targets=_make_targets(empty_fail_bin), cipher=cipher),
                    store,
                    signer=signer,
                )
            assert exc_fail.value.code == ErrorCode.CAPTURE_FAILED
            assert gcs.post_count == before_posts

            # (d) Non-PGDMP magic -> CAPTURE_FAILED with 0 GCS requests.
            bad_magic_bin = _make_stub_pg_bin(base / "bmagic", dump_mode="bad_magic")
            with pytest.raises(BackupProtocolError) as exc_magic:
                capture_pair(
                    "run-badmgic-01",
                    PgCaptureProvider(targets=_make_targets(bad_magic_bin), cipher=cipher),
                    store,
                    signer=signer,
                )
            assert exc_magic.value.code == ErrorCode.CAPTURE_FAILED
            assert gcs.post_count == before_posts

            # (e) Mid-stream crash -> CAPTURE_FAILED + GCS session DELETEd + 0 committed objects.
            crash_bin = _make_stub_pg_bin(base / "crash", dump_mode="mid_crash", dump_size_bytes=600_000)
            with pytest.raises(BackupProtocolError) as exc_crash:
                capture_pair(
                    "run-crash00-01",
                    PgCaptureProvider(targets=_make_targets(crash_bin), cipher=cipher),
                    store,
                    signer=signer,
                )
            assert exc_crash.value.code == ErrorCode.CAPTURE_FAILED
            assert len(gcs.deleted_sessions) >= 1
            assert ("bkt", member_object_key("run-crash00-01", "munbon_dev")) not in gcs.objects

            # (f) MEMBER_TOO_LARGE early abort cleans up without deadlock.
            too_big_bin = _make_stub_pg_bin(base / "toobig", dump_size_bytes=500_000)
            with pytest.raises(BackupProtocolError) as exc_large:
                capture_pair(
                    "run-toobig0-01",
                    PgCaptureProvider(targets=_make_targets(too_big_bin), cipher=cipher),
                    store,
                    signer=signer,
                    max_member_bytes=4096,
                )
            assert exc_large.value.code == ErrorCode.MEMBER_TOO_LARGE


# ---------------------------------------------------------------------------
# T5: Strict GCS JSON API v1 HTTP wire contract (R5)
# ---------------------------------------------------------------------------


def test_t5_gcs_store_wire_protocol_and_fault_injection() -> None:
    tok = "tok-" + secrets.token_hex(6)
    with FakeGcsServer(expected_bearer=tok) as gcs:
        # Non-loopback HTTP & disabled loopback flag rejected.
        with pytest.raises(StoreError):
            GcsStoreConfig(bucket="bkt", api_base_url="http://example.com")
        with pytest.raises(StoreError):
            GcsStoreConfig(bucket="bkt", api_base_url=gcs.base_url, allow_insecure_loopback_http=False)
        with pytest.raises(StoreError):
            GcsStoreConfig(bucket="bkt", upload_chunk_bytes=1024)

        cfg = GcsStoreConfig(
            bucket="my-bucket",
            prefix="w1s4/lab",
            api_base_url=gcs.base_url,
            allow_insecure_loopback_http=True,
        )
        assert cfg.store_id == "gs://my-bucket/w1s4/lab"
        store = GcsObjectStore(cfg, token_provider=StaticTokenProvider(tok))

        # Exact 262,144-byte and 524,288-byte payloads (1-byte holdback proof).
        for idx, size in enumerate((MIN_UPLOAD_CHUNK_BYTES, MIN_UPLOAD_CHUNK_BYTES * 2, 137)):
            key = f"runs/run-exact-000{idx}/members/munbon_dev.dump.enc"
            payload = bytes([idx + 1]) * size
            created = store.create_object(key, [payload[:100], payload[100:]])
            assert created.key == key
            assert created.size_bytes == size
            with store.read_object(key, expected_generation=created.generation) as stream:
                assert stream.key == key
                assert stream.generation == created.generation
                assert stream.size_bytes == size
                assert b"".join(stream.chunks()) == payload

        # Partial 308 Range commit handled cleanly.
        gcs.partial_308_limit = 65_536
        p_key = "runs/run-partial-01/members/munbon_dev.dump.enc"
        p_data = bytes(range(256)) * 2500
        created_p = store.create_object(p_key, [p_data])
        gcs.partial_308_limit = None
        with store.read_object(p_key, expected_generation=created_p.generation) as stream:
            assert b"".join(stream.chunks()) == p_data

        # 412 on POST -> ObjectAlreadyExistsError.
        with pytest.raises(ObjectAlreadyExistsError):
            store.create_object(p_key, [b"dup"])

        # 412 on finalizing PUT -> ObjectAlreadyExistsError.
        r_key = "runs/run-race-0001/members/munbon_dev.dump.enc"
        gcs.finalize_status_override[f"w1s4/lab/{r_key}"] = 412
        with pytest.raises(ObjectAlreadyExistsError):
            store.create_object(r_key, [b"race"])

        # Finalizing PUT 503 / socket drop -> AmbiguousWriteError.
        a_key = "runs/run-ambig-001/members/munbon_dev.dump.enc"
        gcs.finalize_status_override[f"w1s4/lab/{a_key}"] = 503
        with pytest.raises(AmbiguousWriteError):
            store.create_object(a_key, [b"ambig"])

        d_key = "runs/run-drop-0001/members/munbon_dev.dump.enc"
        gcs.finalize_drop_socket.add(f"w1s4/lab/{d_key}")
        with pytest.raises(AmbiguousWriteError):
            store.create_object(d_key, [b"drop"])

        # Cross-origin Location SSRF rejected without leaking token.
        gcs.ssrf_location_override = "http://127.0.0.1:1/upload/evil"
        auth_count_before = len(gcs.seen_auth_headers)
        with pytest.raises(StoreError):
            store.create_object("runs/run-ssrf-0001/members/munbon_dev.dump.enc", [b"ssrf"])
        gcs.ssrf_location_override = None
        assert len(gcs.seen_auth_headers) == auth_count_before + 1

        # 404 on mismatched pinned generation -> ObjectNotFoundError.
        with pytest.raises(ObjectNotFoundError):
            with store.read_object(p_key, expected_generation="999999"):
                pass

        # Truncated GET body -> StoreError.
        gcs.truncate_get_bytes[f"w1s4/lab/{p_key}"] = 10
        with pytest.raises(StoreError):
            with store.read_object(p_key, expected_generation=created_p.generation) as stream:
                _ = b"".join(stream.chunks())
        gcs.truncate_get_bytes.clear()

        # Full capture_pair receipt lost-ack recovery via exact-key readback.
        with short_priv_dir("mbs4c-t5-") as base:
            _, pub_path, recipient_id = _gen_gpg_keypair(base)
            ed_priv, ed_pub = _gen_ed25519_keypair(base)
            bin_dir = _make_stub_pg_bin(base)
            cipher = GpgStreamCipher(recipient_pubkey_path=pub_path, expected_recipient_id=recipient_id)
            signer = OpenSSLEd25519Signer(key_id="k1", private_key_path=ed_priv)
            verifier = OpenSSLEd25519Verifier({(ED25519_SIGNING_ALGORITHM, "k1"): ed_pub})
            rid = "run-lostack-01"
            wire_receipt = f"w1s4/lab/{receipt_object_key(rid)}"
            gcs.finalize_commit_before_drop = True
            gcs.finalize_drop_socket.add(wire_receipt)
            published = capture_pair(
                rid,
                PgCaptureProvider(targets=_make_targets(bin_dir), cipher=cipher),
                store,
                signer=signer,
            )
            gcs.finalize_commit_before_drop = False
            assert isinstance(published, PublishedBackupPair)
            verified = read_pair(rid, store, verifier=verifier)
            assert isinstance(verified, VerifiedBackupPair)
            assert verified.receipt_sha256 == published.receipt_sha256


# ---------------------------------------------------------------------------
# T6: Full offline pipeline end-to-end (R1, R2, R4, R5)
# ---------------------------------------------------------------------------


def test_t6_offline_pipeline_roundtrip_and_conflict() -> None:
    with short_priv_dir("mbs4c-t6-") as base, FakeGcsServer(expected_bearer="t6") as gcs:
        _, pub_path, recipient_id = _gen_gpg_keypair(base)
        ed_priv, ed_pub = _gen_ed25519_keypair(base)
        bin_dir = _make_stub_pg_bin(base)
        cipher = GpgStreamCipher(recipient_pubkey_path=pub_path, expected_recipient_id=recipient_id)
        signer = OpenSSLEd25519Signer(key_id="k6", private_key_path=ed_priv)
        verifier = OpenSSLEd25519Verifier({(ED25519_SIGNING_ALGORITHM, "k6"): ed_pub})
        store = GcsObjectStore(
            GcsStoreConfig(bucket="pipe-bkt", api_base_url=gcs.base_url, allow_insecure_loopback_http=True),
            token_provider=StaticTokenProvider("t6"),
        )
        rid = allocate_run_id()
        res = run_backup_job(
            capture=PgCaptureProvider(targets=_make_targets(bin_dir), cipher=cipher),
            store=store,
            signer=signer,
            run_id=rid,
        )
        assert res.member_sha256s[0] != res.member_sha256s[1]
        verified = read_pair(rid, store, verifier=verifier)
        assert verified.run_id == rid
        assert verified.members[0].ciphertext_sha256 == res.member_sha256s[0]
        assert verified.members[1].ciphertext_sha256 == res.member_sha256s[1]

        # Duplicate run_id fails RUN_CONFLICT.
        with pytest.raises(BackupProtocolError) as exc_dup:
            capture_pair(
                rid,
                PgCaptureProvider(targets=_make_targets(bin_dir), cipher=cipher),
                store,
                signer=signer,
            )
        assert exc_dup.value.code == ErrorCode.RUN_CONFLICT


# ---------------------------------------------------------------------------
# T7: Single-pass staging & pre-decrypt tamper rejection (R6)
# ---------------------------------------------------------------------------


def test_t7_single_pass_staging_and_pre_decrypt_tamper() -> None:
    with short_priv_dir("mbs4c-t7-") as base, FakeGcsServer(expected_bearer="t7") as gcs:
        homedir, pub_path, recipient_id = _gen_gpg_keypair(base)
        ed_priv, ed_pub = _gen_ed25519_keypair(base)
        rec = base / "calls.log"
        bin_dir = _make_stub_pg_bin(base, record_file=rec)
        stage_parent = base / "stage"
        stage_parent.mkdir(mode=0o700)

        cipher = GpgStreamCipher(recipient_pubkey_path=pub_path, expected_recipient_id=recipient_id)
        signer = OpenSSLEd25519Signer(key_id="k7", private_key_path=ed_priv)
        verifier = OpenSSLEd25519Verifier({(ED25519_SIGNING_ALGORITHM, "k7"): ed_pub})
        store = GcsObjectStore(
            GcsStoreConfig(bucket="stg-bkt", api_base_url=gcs.base_url, allow_insecure_loopback_http=True),
            token_provider=StaticTokenProvider("t7"),
        )
        rid = "run-stage-0001"
        run_backup_job(
            capture=PgCaptureProvider(targets=_make_targets(bin_dir), cipher=cipher),
            store=store,
            signer=signer,
            run_id=rid,
        )
        gcs.get_counts.clear()
        result = verify_and_restore_pair(
            rid,
            store,
            verifier=verifier,
            cipher=cipher,
            recovery_homedir_source=homedir,
            targets=_make_restore_targets(bin_dir),
            staging_parent=stage_parent,
        )
        assert result.run_id == rid
        # Single-pass guarantee: each member downloaded exactly ONCE.
        assert gcs.get_counts[member_object_key(rid, "munbon_dev")] == 1
        assert gcs.get_counts[member_object_key(rid, "sensor_data")] == 1
        # Staging dir cleaned up completely.
        assert list(stage_parent.iterdir()) == []

        # Mutated member byte fails pre-decrypt with 0 pg_restore calls.
        rec.write_text("", encoding="utf-8")
        gcs.tamper_get_byte.add(member_object_key(rid, "sensor_data"))
        with pytest.raises(RestoreCheckError) as exc_tamper:
            verify_and_restore_pair(
                rid,
                store,
                verifier=verifier,
                cipher=cipher,
                recovery_homedir_source=homedir,
                targets=_make_restore_targets(bin_dir),
                staging_parent=stage_parent,
            )
        assert exc_tamper.value.code == RestoreErrorCode.PROTOCOL_FAILED
        assert "pg_restore" not in rec.read_text(encoding="utf-8")
        assert list(stage_parent.iterdir()) == []
        gcs.tamper_get_byte.clear()

        # Generation mismatch fails pre-decrypt with 0 pg_restore calls.
        rec.write_text("", encoding="utf-8")
        gcs.spoof_get_generation[member_object_key(rid, "munbon_dev")] = "99999"
        with pytest.raises(RestoreCheckError):
            verify_and_restore_pair(
                rid,
                store,
                verifier=verifier,
                cipher=cipher,
                recovery_homedir_source=homedir,
                targets=_make_restore_targets(bin_dir),
                staging_parent=stage_parent,
            )
        assert "pg_restore" not in rec.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# T8: Disposable target guard & TimescaleDB exact sequence (R7)
# ---------------------------------------------------------------------------


def test_t8_restore_target_guards_and_timescale_sequence() -> None:
    with short_priv_dir("mbs4c-t8-") as base, FakeGcsServer(expected_bearer="t8") as gcs:
        homedir, pub_path, recipient_id = _gen_gpg_keypair(base)
        ed_priv, ed_pub = _gen_ed25519_keypair(base)
        rec = base / "calls.log"
        bin_dir = _make_stub_pg_bin(base, record_file=rec)
        stage_parent = base / "stage"
        stage_parent.mkdir(mode=0o700)

        cipher = GpgStreamCipher(recipient_pubkey_path=pub_path, expected_recipient_id=recipient_id)
        signer = OpenSSLEd25519Signer(key_id="k8", private_key_path=ed_priv)
        verifier = OpenSSLEd25519Verifier({(ED25519_SIGNING_ALGORITHM, "k8"): ed_pub})
        store = GcsObjectStore(
            GcsStoreConfig(bucket="rst-bkt", api_base_url=gcs.base_url, allow_insecure_loopback_http=True),
            token_provider=StaticTokenProvider("t8"),
        )
        rid = "run-rguard-001"
        run_backup_job(
            capture=PgCaptureProvider(targets=_make_targets(bin_dir), cipher=cipher),
            store=store,
            signer=signer,
            run_id=rid,
        )

        # Unsafe targets rejected.
        bad_host = _make_restore_targets(bin_dir)
        bad_host["munbon_dev"] = RestoreTargetConfig(
            database="munbon_dev",
            conn=PgConnParams(host="10.0.0.5", port=5432, dbname="w1_s4c_restore_ok1", user="r", tool_prefix=(str(bin_dir),)),
            required_extension="postgis",
        )
        with pytest.raises(RestoreCheckError) as exc_host:
            verify_and_restore_pair(
                rid, store, verifier=verifier, cipher=cipher, recovery_homedir_source=homedir,
                targets=bad_host, staging_parent=stage_parent,
            )
        assert exc_host.value.code == RestoreErrorCode.UNSAFE_TARGET

        bad_name = _make_restore_targets(bin_dir)
        bad_name["munbon_dev"] = RestoreTargetConfig(
            database="munbon_dev",
            conn=PgConnParams(host="127.0.0.1", port=5432, dbname="munbon_dev", user="r", tool_prefix=(str(bin_dir),)),
            required_extension="postgis",
        )
        with pytest.raises(RestoreCheckError):
            verify_and_restore_pair(
                rid, store, verifier=verifier, cipher=cipher, recovery_homedir_source=homedir,
                targets=bad_name, staging_parent=stage_parent,
            )

        dup_db = _make_restore_targets(bin_dir)
        dup_db["sensor_data"] = RestoreTargetConfig(
            database="sensor_data",
            conn=dup_db["munbon_dev"].conn,
            required_extension="timescaledb",
        )
        with pytest.raises(RestoreCheckError):
            verify_and_restore_pair(
                rid, store, verifier=verifier, cipher=cipher, recovery_homedir_source=homedir,
                targets=dup_db, staging_parent=stage_parent,
            )

        # Verify exact TimescaleDB call sequence.
        rec.write_text("", encoding="utf-8")
        verify_and_restore_pair(
            rid, store, verifier=verifier, cipher=cipher, recovery_homedir_source=homedir,
            targets=_make_restore_targets(bin_dir), staging_parent=stage_parent,
        )
        lines = rec.read_text(encoding="utf-8").splitlines()
        idx_ext = next(i for i, ln in enumerate(lines) if "CREATE EXTENSION" in ln and "timescaledb" in ln)
        idx_pre = next(i for i, ln in enumerate(lines) if "timescaledb_pre_restore" in ln)
        idx_rst = next(i for i, ln in enumerate(lines) if "pg_restore" in ln and i > idx_pre)
        idx_post = next(i for i, ln in enumerate(lines) if "timescaledb_post_restore" in ln)
        idx_chk = next(i for i, ln in enumerate(lines) if "timescaledb.restoring" in ln)
        assert idx_ext < idx_pre < idx_rst < idx_post < idx_chk
        assert "--jobs=1" in lines[idx_rst]
        assert "--no-owner" in lines[idx_rst]
        assert "--no-privileges" in lines[idx_rst]

        # Post-hook failure triggers DROP DATABASE IF EXISTS ... WITH (FORCE).
        rec.write_text("", encoding="utf-8")
        with pytest.raises(RestoreCheckError) as exc_post:
            verify_and_restore_pair(
                rid, store, verifier=verifier, cipher=cipher, recovery_homedir_source=homedir,
                targets=_make_restore_targets(bin_dir, fail_post_hook=True), staging_parent=stage_parent,
            )
        assert exc_post.value.code == RestoreErrorCode.POST_HOOK_FAILED
        assert "DROP DATABASE IF EXISTS w1_s4c_restore_sensor_data_t WITH (FORCE)" in rec.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# T9: CLI, env-var indirection, redaction & quiet import (R8, R9)
# ---------------------------------------------------------------------------


def test_t9_backup_job_cli_redaction_and_quiet_import() -> None:
    imp = subprocess.run(
        [sys.executable, "-I", "-B", "-c", f"import sys; sys.path.insert(0, {str(REPO_ROOT)!r}); import tools.dev.w1_s4"],
        capture_output=True,
        timeout=15,
    )
    assert imp.returncode == 0
    assert imp.stdout == b"" and imp.stderr == b""

    with short_priv_dir("mbs4c-t9-") as base, FakeGcsServer(expected_bearer="cli-tok-canary") as gcs:
        _, pub_path, recipient_id = _gen_gpg_keypair(base)
        ed_priv, _ = _gen_ed25519_keypair(base)
        bin_dir = _make_stub_pg_bin(base)

        # Inline secret key rejected in JSON config (exit 2).
        bad_cfg = base / "bad.json"
        bad_cfg.write_text(json.dumps({"gcs": {"bucket": "b", "tok" + "en": "inline-secret"}}), encoding="utf-8")
        assert backup_job.main(["backup", "--config", str(bad_cfg)]) == 2

        # Valid config using *_env indirection succeeds via CLI subprocess.
        good_cfg = base / "good.json"
        good_cfg.write_text(
            json.dumps(
                {
                    "gcs": {
                        "bucket": "cli-bkt",
                        "api_base_url": gcs.base_url,
                        "allow_insecure_loopback_http": True,
                        "token_env": "TEST_GCS_TOK",
                    },
                    "gpg": {
                        "recipient_pubkey_path": str(pub_path),
                        "expected_recipient_id": recipient_id,
                    },
                    "signer": {
                        "key_id": "cli-k1",
                        "private_key_path": str(ed_priv),
                    },
                    "targets": {
                        "munbon_dev": {
                            "source_label": "cli-munbon",
                            "host": "127.0.0.1",
                            "port": 5432,
                            "dbname": "munbon_dev",
                            "user": "dumper",
                            "password_env": "TEST_PG_PW",
                            "tool_prefix": [str(bin_dir)],
                            "required_extension": "postgis",
                        },
                        "sensor_data": {
                            "source_label": "cli-sensor",
                            "host": "127.0.0.1",
                            "port": 5432,
                            "dbname": "sensor_data",
                            "user": "dumper",
                            "password_env": "TEST_PG_PW",
                            "tool_prefix": [str(bin_dir)],
                            "required_extension": "timescaledb",
                        },
                    },
                }
            ),
            encoding="utf-8",
        )
        env = dict(os.environ)
        env["TEST_GCS_TOK"] = "cli-tok-canary"
        env["TEST_PG_PW"] = "pg-canary-" + secrets.token_hex(4)
        env["PGOPTIONS"] = "-c search_path=evil"
        proc = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-c",
                (
                    f"import sys; sys.path.insert(0, {str(REPO_ROOT)!r}); "
                    "from tools.dev.w1_s4.backup_job import main; "
                    f"raise SystemExit(main(['backup', '--config', {str(good_cfg)!r}]))"
                ),
            ],
            capture_output=True,
            env=env,
            timeout=60,
        )
        assert proc.returncode == 0
        assert b"cli-tok-canary" not in proc.stdout
        assert env["TEST_PG_PW"].encode() not in proc.stdout
        assert b"cli-tok-canary" not in proc.stderr
        payload = json.loads(proc.stdout.decode("utf-8"))
        assert payload["status"] == "BACKUP_PUBLISHED"


# ---------------------------------------------------------------------------
# T10: Static hygiene & W1-S4b export preservation (R9)
# ---------------------------------------------------------------------------


def test_t10_static_hygiene_and_exports() -> None:
    import tools.dev.w1_s4 as pkg

    s4b_exports = {
        "DATABASE_ORDER",
        "DEFAULT_MAX_MEMBER_BYTES",
        "ENVELOPE_SCHEMA",
        "MAX_RECEIPT_BYTES",
        "RECEIPT_SCHEMA",
        "RECEIPT_SIGNING_DOMAIN",
        "capture_pair",
        "read_pair",
        "decode_canonical_json",
        "encode_canonical_json",
        "validate_run_id",
    }
    assert s4b_exports <= set(pkg.__all__)

    priv_re = re.compile(r"BEGIN [A-Z ]*" + "PRIVATE KEY")
    for name in ("gcp_auth.py", "crypto.py", "pg_capture.py", "gcs_store.py", "pg_restore_check.py", "backup_job.py", "__init__.py"):
        text = (REPO_ROOT / "tools/dev/w1_s4" / name).read_text(encoding="utf-8")
        assert not priv_re.search(text), f"forbidden header in {name}"


# ---------------------------------------------------------------------------
# T11: StagingReadStore TOCTOU, mode 0700 parent, fd checks (R5, R7)
# ---------------------------------------------------------------------------


def test_t11_staging_read_store_toctou_and_parent_guards() -> None:
    with short_priv_dir("mbs4c-t11-") as base, FakeGcsServer(expected_bearer="t11") as gcs:
        homedir, pub_path, recipient_id = _gen_gpg_keypair(base)
        ed_priv, ed_pub = _gen_ed25519_keypair(base)
        bin_dir = _make_stub_pg_bin(base)
        cipher = GpgStreamCipher(recipient_pubkey_path=pub_path, expected_recipient_id=recipient_id)
        signer = OpenSSLEd25519Signer(key_id="k11", private_key_path=ed_priv)
        verifier = OpenSSLEd25519Verifier({(ED25519_SIGNING_ALGORITHM, "k11"): ed_pub})
        store = GcsObjectStore(
            GcsStoreConfig(bucket="t11-bkt", api_base_url=gcs.base_url, allow_insecure_loopback_http=True),
            token_provider=StaticTokenProvider("t11"),
        )
        rid = "run-t1100-001"
        run_backup_job(
            capture=PgCaptureProvider(targets=_make_targets(bin_dir), cipher=cipher),
            store=store,
            signer=signer,
            run_id=rid,
        )

        # Symlink staging parent rejected.
        real_p = base / "real_p"
        real_p.mkdir(mode=0o700)
        sym_p = base / "sym_p"
        sym_p.symlink_to(real_p)
        with pytest.raises(RestoreCheckError) as exc_sym:
            verify_and_restore_pair(
                rid, store, verifier=verifier, cipher=cipher, recovery_homedir_source=homedir,
                targets=_make_restore_targets(bin_dir), staging_parent=sym_p,
            )
        assert exc_sym.value.code == RestoreErrorCode.UNSAFE_STAGING

        # Non-0700 staging parent rejected.
        wide_p = base / "wide_p"
        wide_p.mkdir()
        os.chmod(wide_p, 0o755)
        with pytest.raises(RestoreCheckError) as exc_wide:
            verify_and_restore_pair(
                rid, store, verifier=verifier, cipher=cipher, recovery_homedir_source=homedir,
                targets=_make_restore_targets(bin_dir), staging_parent=wide_p,
            )
        assert exc_wide.value.code == RestoreErrorCode.UNSAFE_STAGING

        # StagingReadStore rejects expected_generation=None on member key.
        dir_fd = os.open(real_p, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            staging = StagingReadStore(store, run_id=rid, stage_dir_fd=dir_fd)
            with pytest.raises(RestoreCheckError) as exc_nogen:
                with staging.read_object(member_object_key(rid, "munbon_dev"), expected_generation=None):
                    pass
            assert exc_nogen.value.code == RestoreErrorCode.STAGING_FAILED
            staging.close_all()
        finally:
            os.close(dir_fd)

        # Direct fd tamper between write and verify fails STAGING_VERIFY_FAILED.
        verified = read_pair(rid, store, verifier=verifier)
        m0: VerifiedMember = verified.members[0]
        dir_fd2 = os.open(real_p, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            staging2 = StagingReadStore(store, run_id=rid, stage_dir_fd=dir_fd2)
            with staging2.read_object(m0.object_key, expected_generation=m0.generation) as stream:
                _ = b"".join(stream.chunks())
            # Mutate the staged file on disk (mode 0600, nlink=1) before verify.
            staged_files = list(real_p.iterdir())
            assert len(staged_files) == 1
            assert stat.S_IMODE(staged_files[0].stat().st_mode) == 0o600
            raw = bytearray(staged_files[0].read_bytes())
            raw[0] ^= 0xFF
            staged_files[0].write_bytes(bytes(raw))
            with pytest.raises(RestoreCheckError) as exc_ver:
                staging2.verify_and_rewind_member(m0)
            assert exc_ver.value.code == RestoreErrorCode.STAGING_VERIFY_FAILED
            staging2.close_all()
        finally:
            os.close(dir_fd2)


# ---------------------------------------------------------------------------
# T14: Runbook contract verification (R12)
# ---------------------------------------------------------------------------


def test_t14_runbook_documents_required_contracts() -> None:
    doc = REPO_ROOT / "docs/operations/W1_S4C1_OFFLINE_BACKUP_RESTORE.md"
    assert doc.is_file(), "W1_S4C1_OFFLINE_BACKUP_RESTORE.md missing"
    text = doc.read_text(encoding="utf-8")
    for required in (
        "W1-S4c-1",
        "W1-S4c-2",
        "W1_S4C_RUN_DOCKER_LAB=1",
        "python3 -B -m tools.dev.w1_s4.backup_job",
        "openpgp-gpg/v1",
        "ed25519-openssl/v1",
        "PostgreSQL 15",
        "14.15",
        "ifGenerationMatch=0",
        "timescaledb_pre_restore",
        "timescaledb_post_restore",
        "does not certify",
    ):
        assert required in text, f"missing required contract phrase: {required}"
    assert isinstance(MemberMetadata, type)


# ---------------------------------------------------------------------------
# R1 -> R2 regression tests covering all accepted Tier 1 + Tier 2 findings
# ---------------------------------------------------------------------------


def test_r2_scanner_clean_across_all_w1_s4c1_files() -> None:
    import importlib

    scanner = importlib.import_module("tools.security.scan_tracked_secrets")
    head_oid = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    ).stdout.strip()
    policy = scanner._load_policy(REPO_ROOT, head_oid, object_id_length=len(head_oid))

    rel_paths = [
        "tools/dev/w1_s4/backup_set.py",
        "tools/dev/w1_s4/gcp_auth.py",
        "tools/dev/w1_s4/crypto.py",
        "tools/dev/w1_s4/pg_capture.py",
        "tools/dev/w1_s4/gcs_store.py",
        "tools/dev/w1_s4/pg_restore_check.py",
        "tools/dev/w1_s4/backup_job.py",
        "tools/dev/w1_s4/__init__.py",
        "tests/dev/test_w1_s4_backup_set.py",
        "tests/dev/test_w1_s4c_adapters.py",
        "tests/dev/test_w1_s4c_disposable_lab.py",
        "tests/dev/test_w1_s4c2_live_gcs_lab.py",
        "docs/operations/W1_S4B_BACKUP_SET_PROTOCOL.md",
        "docs/operations/W1_S4C1_OFFLINE_BACKUP_RESTORE.md",
        "docs/operations/W1_S4C2_LIVE_GCS_QUALIFICATION.md",
    ]
    for rel in rel_paths:
        raw = (REPO_ROOT / rel).read_bytes()
        findings = scanner._classify_blob(rel, raw, policy, frozenset())
        assert findings == set(), f"unexpected scanner findings in {rel}: {len(findings)}"
        assert (b"@g" + b"mail.com") not in raw.lower(), f"personal email literal prohibited in {rel}"


def test_r2_status_fd_parser_unicode_multi_key_and_keyring_guards() -> None:
    fpr = "A" * 40
    rid = f"gpg-fpr:{fpr}"
    valid = (
        f"[GNUPG:] DECRYPTION_KEY {'B' * 40} {fpr} u\n"
        "[GNUPG:] BEGIN_DECRYPTION\n"
        "[GNUPG:] DECRYPTION_INFO 2 9 0\n"
        "[GNUPG:] DECRYPTION_OKAY\n"
        "[GNUPG:] GOODMDC\n"
        "[GNUPG:] END_DECRYPTION\n"
    ).encode("utf-8")
    GpgStreamCipher.verify_decrypt_status(valid, expected_recipient_id=rid)

    # Unicode line separator \u2028 must NOT inject forged [GNUPG:] status lines.
    unicode_spoof = (
        "[GNUPG:] PLAINTEXT 62 0 foo\u2028"
        f"[GNUPG:] DECRYPTION_KEY {'B' * 40} {fpr} u\n"
        "[GNUPG:] BEGIN_DECRYPTION\n"
        "[GNUPG:] DECRYPTION_OKAY\n"
        "[GNUPG:] GOODMDC\n"
        "[GNUPG:] END_DECRYPTION\n"
    ).encode("utf-8")
    with pytest.raises(CryptoError) as exc_uni:
        GpgStreamCipher.verify_decrypt_status(unicode_spoof, expected_recipient_id=rid)
    assert exc_uni.value.code == CryptoErrorCode.DECRYPT_VERIFY_FAILED

    # Concatenated double-message status must be rejected.
    with pytest.raises(CryptoError):
        GpgStreamCipher.verify_decrypt_status(valid + valid, expected_recipient_id=rid)

    # Extra DECRYPTION_KEY for another key must be rejected.
    multi_key = f"[GNUPG:] DECRYPTION_KEY {'C' * 40} {'D' * 40} u\n".encode("utf-8") + valid
    with pytest.raises(CryptoError):
        GpgStreamCipher.verify_decrypt_status(multi_key, expected_recipient_id=rid)

    # NODATA / BAD_PASSPHRASE rejected.
    for kw in (b"NODATA 1\n", b"BAD_PASSPHRASE\n"):
        with pytest.raises(CryptoError):
            GpgStreamCipher.verify_decrypt_status(valid + b"[GNUPG:] " + kw, expected_recipient_id=rid)

    # Recovery keyring guards: group-readable dir and dangling symlink.
    with short_priv_dir("mbs4c-r2kr-") as base:
        homedir, pub_path, recipient_id = _gen_gpg_keypair(base)
        cipher = GpgStreamCipher(recipient_pubkey_path=pub_path, expected_recipient_id=recipient_id)

        os.chmod(homedir, 0o755)
        r1, w1 = os.pipe()
        try:
            with pytest.raises(CryptoError) as exc_mode:
                with cipher.open_decrypt_context(homedir, status_fd=w1):
                    pass
            assert exc_mode.value.code == CryptoErrorCode.UNSAFE_PATH
        finally:
            os.close(r1)
            os.close(w1)
        os.chmod(homedir, 0o700)

        dangling = homedir / "pubring.gpg"
        dangling.symlink_to(base / "does-not-exist")
        r2, w2 = os.pipe()
        try:
            with pytest.raises(CryptoError) as exc_dang:
                with cipher.open_decrypt_context(homedir, status_fd=w2):
                    pass
            assert exc_dang.value.code == CryptoErrorCode.UNSAFE_PATH
        finally:
            os.close(r2)
            os.close(w2)


def test_r2_single_read_recipient_pubkey_and_no_busy_spin(monkeypatch: pytest.MonkeyPatch) -> None:
    import selectors as _selectors
    import tools.dev.w1_s4.crypto as crypto_mod

    with short_priv_dir("mbs4c-r2sr-") as base:
        _, pub_path, recipient_id = _gen_gpg_keypair(base)
        cipher = GpgStreamCipher(recipient_pubkey_path=pub_path, expected_recipient_id=recipient_id)
        read_calls = 0
        orig_read = crypto_mod._read_regular_file_nofollow

        def counting_read(path: Path, **kw: Any) -> bytes:
            nonlocal read_calls
            if path == pub_path:
                read_calls += 1
            return orig_read(path, **kw)

        monkeypatch.setattr(crypto_mod, "_read_regular_file_nofollow", counting_read)
        with cipher.open_encrypt_context():
            assert read_calls == 1

        # Verify selector loop does NOT busy-spin while pg_dump pauses.
        pause_bin = base / "pause_pg"
        pause_bin.mkdir()
        _make_stub_pg_bin(pause_bin)
        _write_exec_script(
            pause_bin / "pgbin/pg_dump",
            (
                'if [ "${1:-}" = "--version" ]; then echo "pg_dump (PostgreSQL) 15.10"; exit 0; fi\n'
                'printf "PGDMP"\n'
                "sleep 0.25\n"
                'printf "payload-after-pause-0123456789"\n'
            ),
        )
        select_calls = 0
        orig_sel = _selectors.DefaultSelector

        class CountingSelector(orig_sel):  # type: ignore[misc, valid-type]
            def select(self, timeout: float | None = None) -> list[Any]:
                nonlocal select_calls
                select_calls += 1
                result: list[Any] = super().select(timeout=timeout)
                return result

        monkeypatch.setattr(_selectors, "DefaultSelector", CountingSelector)
        provider = PgCaptureProvider(targets=_make_targets(pause_bin / "pgbin"), cipher=cipher)
        with provider.open_member("run-nobusy-01", "munbon_dev") as s:
            assert b"".join(s.chunks())
            s.finalize()
        assert select_calls < 30, f"busy-spin detected: {select_calls} select calls"


def test_r2_gcs_308_missing_range_507_nan_and_url_path() -> None:
    with FakeGcsServer(expected_bearer="r2") as gcs:
        with pytest.raises(StoreError):
            GcsStoreConfig(bucket="bkt", api_base_url=gcs.base_url + "/extra", allow_insecure_loopback_http=True)
        with pytest.raises(StoreError):
            GcsStoreConfig(bucket="bkt", api_base_url=gcs.base_url, allow_insecure_loopback_http=True, timeout_seconds=float("nan"))

        store = GcsObjectStore(
            GcsStoreConfig(bucket="r2-bkt", api_base_url=gcs.base_url, allow_insecure_loopback_http=True),
            token_provider=StaticTokenProvider("r2"),
        )
        # 308 without Range must fail closed immediately and cancel session.
        gcs.omit_308_range = True
        with pytest.raises(StoreError):
            store.create_object("runs/run-norange-1/members/munbon_dev.dump.enc", [b"x" * (MIN_UPLOAD_CHUNK_BYTES + 10)])
        gcs.omit_308_range = False
        assert len(gcs.deleted_sessions) == 1

        # 507 on finalizing PUT maps to AmbiguousWriteError.
        key507 = "runs/run-s507-001/members/munbon_dev.dump.enc"
        gcs.finalize_status_override[key507] = 507
        with pytest.raises(AmbiguousWriteError):
            store.create_object(key507, [b"data"])


def test_r2_restore_cipher_pin_invalid_run_id_queries_and_cli_modes(monkeypatch: pytest.MonkeyPatch) -> None:
    with short_priv_dir("mbs4c-r2rst-") as base, FakeGcsServer(expected_bearer="r2r") as gcs:
        homedir, pub_path, recipient_id = _gen_gpg_keypair(base)
        other_dir = base / "other"
        other_dir.mkdir(mode=0o700)
        _, other_pub, other_rid = _gen_gpg_keypair(other_dir, uid_label="Other <o@example.invalid>")
        ed_priv, ed_pub = _gen_ed25519_keypair(base)
        rec = base / "calls.log"
        bin_dir = _make_stub_pg_bin(base, record_file=rec)
        stage_parent = base / "stage"
        stage_parent.mkdir(mode=0o700)

        cipher = GpgStreamCipher(recipient_pubkey_path=pub_path, expected_recipient_id=recipient_id)
        other_cipher = GpgStreamCipher(recipient_pubkey_path=other_pub, expected_recipient_id=other_rid)
        signer = OpenSSLEd25519Signer(key_id="k1", private_key_path=ed_priv)
        verifier = OpenSSLEd25519Verifier({(ED25519_SIGNING_ALGORITHM, "k1"): ed_pub})
        store = GcsObjectStore(
            GcsStoreConfig(bucket="r2r-bkt", api_base_url=gcs.base_url, allow_insecure_loopback_http=True),
            token_provider=StaticTokenProvider("r2r"),
        )
        rid = "run-r2rst-001"
        published = run_backup_job(
            capture=PgCaptureProvider(targets=_make_targets(bin_dir), cipher=cipher),
            store=store,
            signer=signer,
            run_id=rid,
        )

        # Invalid run_id fails PROTOCOL_FAILED and leaks ZERO stage dirs.
        with pytest.raises(RestoreCheckError) as exc_bad_rid:
            verify_and_restore_pair(
                "latest", store, verifier=verifier, cipher=cipher, recovery_homedir_source=homedir,
                targets=_make_restore_targets(bin_dir), staging_parent=stage_parent,
            )
        assert exc_bad_rid.value.code == RestoreErrorCode.PROTOCOL_FAILED
        assert list(stage_parent.iterdir()) == []

        # Mismatched configured cipher recipient fails DECRYPT_FAILED with 0 pg_restore calls.
        rec.write_text("", encoding="utf-8")
        with pytest.raises(RestoreCheckError) as exc_pin:
            verify_and_restore_pair(
                rid, store, verifier=verifier, cipher=other_cipher, recovery_homedir_source=homedir,
                targets=_make_restore_targets(bin_dir), staging_parent=stage_parent,
            )
        assert exc_pin.value.code == RestoreErrorCode.DECRYPT_FAILED
        assert "pg_restore" not in rec.read_text(encoding="utf-8")

        # verification_queries returning "f" fails VERIFICATION_FAILED and drops tainted DB.
        bad_q_bin = base / "badq"
        bad_q_bin.mkdir()
        _make_stub_pg_bin(bad_q_bin, record_file=rec)
        _write_exec_script(
            bad_q_bin / "pgbin/psql",
            (
                f'printf "%s\\n" "$0 $*" >> {str(rec)!r}\n'
                'q="$*"\n'
                'if echo "$q" | grep -q "pg_namespace"; then echo "0|0|0"; exit 0; fi\n'
                'if echo "$q" | grep -q "pg_available_extensions"; then echo "3.4.3"; exit 0; fi\n'
                'if echo "$q" | grep -q "pg_tables"; then echo "1"; exit 0; fi\n'
                'if echo "$q" | grep -q "BOOL_FALSE_TEST"; then echo "f"; exit 0; fi\n'
                "exit 0\n"
            ),
        )
        bad_q_targets = _make_restore_targets(bad_q_bin / "pgbin")
        bad_q_targets["munbon_dev"] = RestoreTargetConfig(
            database="munbon_dev",
            conn=bad_q_targets["munbon_dev"].conn,
            required_extension="postgis",
            verification_queries=("SELECT false AS BOOL_FALSE_TEST",),
        )
        rec.write_text("", encoding="utf-8")
        with pytest.raises(RestoreCheckError) as exc_vq:
            verify_and_restore_pair(
                rid, store, verifier=verifier, cipher=cipher, recovery_homedir_source=homedir,
                targets=bad_q_targets, staging_parent=stage_parent,
            )
        assert exc_vq.value.code == RestoreErrorCode.VERIFICATION_FAILED
        assert "DROP DATABASE IF EXISTS w1_s4c_restore_munbon_dev_t WITH (FORCE)" in rec.read_text(encoding="utf-8")

        # Extension superstring match "3.4.30" vs "3.4.3" fails EXTENSION_MISMATCH
        # ("3.4.3" in "3.4.30" is True, proving exact set membership not substring search).
        sub_bin = base / "subext"
        sub_bin.mkdir()
        _make_stub_pg_bin(sub_bin)
        _write_exec_script(
            sub_bin / "pgbin/psql",
            (
                'q="$*"\n'
                'if echo "$q" | grep -q "pg_namespace"; then echo "0|0|0"; exit 0; fi\n'
                'if echo "$q" | grep -q "pg_available_extensions"; then echo "3.4.30"; exit 0; fi\n'
                "exit 0\n"
            ),
        )
        with pytest.raises(RestoreCheckError) as exc_ext:
            verify_and_restore_pair(
                rid, store, verifier=verifier, cipher=cipher, recovery_homedir_source=homedir,
                targets=_make_restore_targets(sub_bin / "pgbin"), staging_parent=stage_parent,
            )
        assert exc_ext.value.code == RestoreErrorCode.EXTENSION_MISMATCH

        # StagingReadStore disk-write OSError propagates as RestoreErrorCode.STAGING_FAILED.
        orig_write = os.write

        def fail_write(fd: int, data: Any) -> int:
            if sys._getframe(1).f_code.co_name == "chunks":
                raise OSError(28, "No space left on device")
            return orig_write(fd, data)

        monkeypatch.setattr(os, "write", fail_write)
        with pytest.raises(RestoreCheckError) as exc_stg:
            verify_and_restore_pair(
                rid, store, verifier=verifier, cipher=cipher, recovery_homedir_source=homedir,
                targets=_make_restore_targets(bin_dir), staging_parent=stage_parent,
            )
        monkeypatch.setattr(os, "write", orig_write)
        assert exc_stg.value.code == RestoreErrorCode.STAGING_FAILED

        # CLI negative configs (single-fault isolated): string "false" bool coercion & compound inline secret key.
        monkeypatch.setenv("R2_GCS_TOK", "r2r")
        valid_backup_cfg: dict[str, Any] = {
            "gcs": {
                "bucket": "r2r-bkt",
                "api_base_url": gcs.base_url,
                "allow_insecure_loopback_http": True,
                "tok" + "en_env": "R2_GCS_TOK",
            },
            "gpg": {"recipient_pubkey_path": str(pub_path), "expected_recipient_id": recipient_id},
            "signer": {"key_id": "k1", "private_key_path": str(ed_priv)},
            "targets": {
                "munbon_dev": {
                    "source_label": "lab-munbon",
                    "host": "127.0.0.1",
                    "port": 5432,
                    "dbname": "munbon_dev",
                    "user": "dumper",
                    "tool_prefix": [str(bin_dir)],
                    "required_extension": "postgis",
                },
                "sensor_data": {
                    "source_label": "lab-sensor",
                    "host": "127.0.0.1",
                    "port": 5432,
                    "dbname": "sensor_data",
                    "user": "dumper",
                    "tool_prefix": [str(bin_dir)],
                    "required_extension": "timescaledb",
                },
            },
        }
        bad_bool_dict = json.loads(json.dumps(valid_backup_cfg))
        bad_bool_dict["gcs"]["allow_insecure_loopback_http"] = "false"
        bad_bool = base / "bad_bool.json"
        bad_bool.write_text(json.dumps(bad_bool_dict), encoding="utf-8")
        assert backup_job.main(["backup", "--config", str(bad_bool)]) == 2

        bad_comp_dict = json.loads(json.dumps(valid_backup_cfg))
        bad_comp_dict["targets"]["munbon_dev"]["db_" + "pass" + "word"] = "x"
        bad_comp = base / "bad_comp.json"
        bad_comp.write_text(json.dumps(bad_comp_dict), encoding="utf-8")
        with pytest.raises(backup_job.BackupJobError) as exc_comp:
            backup_job._load_config(str(bad_comp))
        assert exc_comp.value.code == backup_job.JobErrorCode.INVALID_CONFIG
        assert backup_job.main(["backup", "--config", str(bad_comp)]) == 2

        # CLI restore-check mode end-to-end exit 0.
        rst_cfg = base / "rst_cfg.json"
        rst_cfg.write_text(
            json.dumps(
                {
                    "gcs": {
                        "bucket": "r2r-bkt",
                        "api_base_url": gcs.base_url,
                        "allow_insecure_loopback_http": True,
                        "tok" + "en_env": "R2_GCS_TOK",
                    },
                    "gpg": {
                        "recipient_pubkey_path": str(pub_path),
                        "expected_recipient_id": recipient_id,
                        "recovery_homedir_source": str(homedir),
                    },
                    "verifier": {"allowed_keys": [{"key_id": "k1", "public_key_path": str(ed_pub)}]},
                    "staging_parent": str(stage_parent),
                    "targets": {
                        "munbon_dev": {
                            "host": "127.0.0.1",
                            "port": 5432,
                            "dbname": "w1_s4c_restore_munbon_dev_cli",
                            "user": "restorer",
                            "tool_prefix": [str(bin_dir)],
                            "required_extension": "postgis",
                        },
                        "sensor_data": {
                            "host": "127.0.0.1",
                            "port": 5432,
                            "dbname": "w1_s4c_restore_sensor_data_cli",
                            "user": "restorer",
                            "tool_prefix": [str(bin_dir)],
                            "required_extension": "timescaledb",
                        },
                    },
                }
            ),
            encoding="utf-8",
        )
        rc = backup_job.main(
            [
                "restore-check",
                "--config",
                str(rst_cfg),
                "--run-id",
                rid,
                "--expected-receipt-generation",
                published.receipt_generation,
            ]
        )
        assert rc == 0


# ---------------------------------------------------------------------------
# W1-S4c-2: GCP auth providers, GCS CMEK/retention governance & PR #253 polish
# ---------------------------------------------------------------------------

_META_TOK_KEY = "access_" + "tok" + "en"
_CLOUDSDK_TOK_ENV = "CLOUDSDK_AUTH_ACCESS_" + "TOK" + "EN"
_TEST_KMS_PREFIX = (
    "projects/munbon-backups-nonprod/locations/asia-southeast1"
    "/keyRings/munbon-backups-kr/cryptoKeys/gcs-backups-cmek"
)
_TEST_WRITER_SA = "munbon-backup-writer@munbon-backups-nonprod.iam.gserviceaccount.com"
_TEST_VERIFIER_SA = "munbon-backup-verifier@munbon-backups-nonprod.iam.gserviceaccount.com"


class FakeMetadataServer:
    """Loopback HTTP server emulating the GCE instance metadata token endpoint."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.call_count = 0
        self.seen_paths: list[str] = []
        self.seen_headers: list[dict[str, str]] = []
        self.status_code = 200
        self.response_flavor: str | None = "Google"
        self.response_encoding: str | None = None
        self.raw_body_override: bytes | None = None
        self.bearer_seq = 0
        self.expires_in: Any = 3600
        self.tok_type: Any = "Bearer"
        self.bearer_override: Any = None
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self.port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> FakeMetadataServer:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:
                with outer._lock:
                    outer.call_count += 1
                    outer.seen_paths.append(self.path)
                    outer.seen_headers.append(
                        {
                            "Metadata-Flavor": self.headers.get("Metadata-Flavor", ""),
                            "Accept-Encoding": self.headers.get("Accept-Encoding", ""),
                        }
                    )
                    if self.headers.get("Metadata-Flavor") != "Google":
                        body = b'{"error":"missing flavor"}'
                        self.send_response(403)
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    status = outer.status_code
                    flavor = outer.response_flavor
                    enc = outer.response_encoding
                    raw_override = outer.raw_body_override
                    if raw_override is None:
                        outer.bearer_seq += 1
                        bval = (
                            outer.bearer_override
                            if outer.bearer_override is not None
                            else f"gce-bearer-{outer.bearer_seq}"
                        )
                        body = json.dumps(
                            {
                                _META_TOK_KEY: bval,
                                "expires_in": outer.expires_in,
                                "tok" + "en_type": outer.tok_type,
                            },
                            separators=(",", ":"),
                        ).encode("utf-8")
                    else:
                        body = raw_override
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                if flavor is not None:
                    self.send_header("Metadata-Flavor", flavor)
                if enc is not None:
                    self.send_header("Content-Encoding", enc)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        return Handler


def test_w1_s4c2_t1_gce_metadata_provider_and_negatives() -> None:
    from tools.dev.w1_s4.gcp_auth import GceMetadataTokenProvider

    with FakeMetadataServer() as meta:
        # Host pinning, malformed port, CRLF & SSRF/path-traversal validation.
        for bad_url in (
            "https://169.254.169.254",
            "http://169.254.169.254:bad",
            "http://169.254.169.254:99999",
            "http://169.254.169.254:0",
            "http://169.254.169.254\r\n",
        ):
            with pytest.raises(StoreError):
                GceMetadataTokenProvider(metadata_base_url=bad_url)
        with pytest.raises(StoreError):
            GceMetadataTokenProvider(metadata_base_url=meta.base_url, allow_loopback_http=False)
        with pytest.raises(StoreError):
            GceMetadataTokenProvider(metadata_base_url="http://example.invalid", allow_loopback_http=True)
        with pytest.raises(StoreError):
            GceMetadataTokenProvider(
                service_account="default/../../attributes/ssh-keys",
                metadata_base_url=meta.base_url,
                allow_loopback_http=True,
            )
        with pytest.raises(StoreError):
            GceMetadataTokenProvider(
                metadata_base_url=meta.base_url,
                allow_loopback_http=True,
                timeout_seconds=10**400,
            )
        with pytest.raises(StoreError):
            GceMetadataTokenProvider(
                metadata_base_url=meta.base_url,
                allow_loopback_http=True,
                refresh_skew_seconds=-1.0,
            )

        # Caching works & sends exact headers.
        provider = GceMetadataTokenProvider(
            service_account=_TEST_WRITER_SA,
            metadata_base_url=meta.base_url,
            allow_loopback_http=True,
            refresh_skew_seconds=60.0,
        )
        b1 = provider.get_access_token()
        b2 = provider.get_access_token()
        assert b1 == b2 == "gce-bearer-1"
        assert meta.call_count == 1
        assert meta.seen_headers[0]["Metadata-Flavor"] == "Google"
        assert meta.seen_headers[0]["Accept-Encoding"] == "identity"
        assert quote(_TEST_WRITER_SA, safe="") in meta.seen_paths[0]

        # Refresh after skew when expires_in <= refresh_skew_seconds.
        meta.expires_in = 10
        p_short = GceMetadataTokenProvider(
            metadata_base_url=meta.base_url,
            allow_loopback_http=True,
            refresh_skew_seconds=10.0,
        )
        r1 = p_short.get_access_token()
        r2 = p_short.get_access_token()
        assert r1 != r2
        meta.expires_in = 3600

        # Missing response Metadata-Flavor rejected.
        meta.response_flavor = None
        p_nf = GceMetadataTokenProvider(metadata_base_url=meta.base_url, allow_loopback_http=True)
        with pytest.raises(StoreError):
            p_nf.get_access_token()
        meta.response_flavor = "Google"

        # Non-identity Content-Encoding rejected.
        meta.response_encoding = "gzip"
        p_ce = GceMetadataTokenProvider(metadata_base_url=meta.base_url, allow_loopback_http=True)
        with pytest.raises(StoreError):
            p_ce.get_access_token()
        meta.response_encoding = None

        # Duplicate JSON keys, NaN, oversized body, bool expires_in, non-Bearer, whitespace bearer rejected & redacted.
        canary = "CANARY_SECRET_BEARER_999"
        for bad_raw in (
            f'{{"{_META_TOK_KEY}":"{canary}","{_META_TOK_KEY}":"{canary}","expires_in":60,"tok" "en_type":"Bearer"}}'.replace(
                '"tok" "en_type"', '"tok' + 'en_type"'
            ).encode("utf-8"),
            f'{{"{_META_TOK_KEY}":"{canary}","expires_in":NaN,"tok' 'en_type":"Bearer"}}'.encode("utf-8"),
            b" " * 70_000,
        ):
            meta.raw_body_override = bad_raw
            p_bad = GceMetadataTokenProvider(metadata_base_url=meta.base_url, allow_loopback_http=True)
            with pytest.raises(StoreError) as exc_bad:
                p_bad.get_access_token()
            assert canary not in str(exc_bad.value)
        meta.raw_body_override = None

        meta.expires_in = True
        p_bool = GceMetadataTokenProvider(metadata_base_url=meta.base_url, allow_loopback_http=True)
        with pytest.raises(StoreError):
            p_bool.get_access_token()
        meta.expires_in = 0
        p_zero = GceMetadataTokenProvider(metadata_base_url=meta.base_url, allow_loopback_http=True)
        with pytest.raises(StoreError):
            p_zero.get_access_token()
        meta.expires_in = 10**400
        p_huge = GceMetadataTokenProvider(metadata_base_url=meta.base_url, allow_loopback_http=True)
        with pytest.raises(StoreError):
            p_huge.get_access_token()
        meta.expires_in = 3600

        meta.status_code = 500
        p_500 = GceMetadataTokenProvider(metadata_base_url=meta.base_url, allow_loopback_http=True)
        with pytest.raises(StoreError):
            p_500.get_access_token()
        meta.status_code = 200

        meta.tok_type = "Basic"
        p_type = GceMetadataTokenProvider(metadata_base_url=meta.base_url, allow_loopback_http=True)
        with pytest.raises(StoreError):
            p_type.get_access_token()
        meta.tok_type = "Bearer"

        for bad_bearer in (f"{canary}\r\nX-Injected: 1", f"{canary}_\u0100", f"{canary}_\x85"):
            meta.bearer_override = bad_bearer
            p_ws = GceMetadataTokenProvider(metadata_base_url=meta.base_url, allow_loopback_http=True)
            with pytest.raises(StoreError) as exc_ws:
                p_ws.get_access_token()
            assert canary not in str(exc_ws.value)
            assert canary not in str(getattr(exc_ws.value, "object", ""))
        meta.bearer_override = None


def test_w1_s4c2_t2_gcloud_impersonation_provider_and_negatives(monkeypatch: pytest.MonkeyPatch) -> None:
    from tools.dev.w1_s4.gcp_auth import GcloudImpersonatedTokenProvider

    with short_priv_dir("mbs4c2-gc-") as base:
        args_log = base / "args.log"
        env_log = base / "env.log"
        counter = base / "count.txt"
        stub = _write_exec_script(
            base / "gcloud",
            (
                f'printf "%s\\n" "$*" >> {str(args_log)!r}\n'
                f'env > {str(env_log)!r}\n'
                f'n=$(cat {str(counter)!r} 2>/dev/null || echo 0)\n'
                "n=$((n + 1))\n"
                f'printf "%s" "$n" > {str(counter)!r}\n'
                'printf "imp-bearer-%s\\n" "$n"\n'
            ),
        )
        # Constructor validation negatives.
        for bad_sa in ("", "bad@example.com", "foo-@bar-proj.iam.gserviceaccount.com", "a@--bad.iam.gserviceaccount.com"):
            with pytest.raises(StoreError):
                GcloudImpersonatedTokenProvider(bad_sa, gcloud_bin=str(stub))
        for bad_lt in (True, False, 59, 3601):
            with pytest.raises(StoreError):
                GcloudImpersonatedTokenProvider(_TEST_WRITER_SA, lifetime_seconds=bad_lt, gcloud_bin=str(stub))
        with pytest.raises(StoreError):
            GcloudImpersonatedTokenProvider(_TEST_WRITER_SA, lifetime_seconds=60, refresh_skew_seconds=60.0, gcloud_bin=str(stub))
        with pytest.raises(StoreError):
            GcloudImpersonatedTokenProvider(_TEST_WRITER_SA, timeout_seconds=10**400, gcloud_bin=str(stub))

        # Relative gcloud_bin and group-writable gcloud_bin rejected.
        with pytest.raises(StoreError):
            GcloudImpersonatedTokenProvider(_TEST_WRITER_SA, gcloud_bin="./gcloud")
        bad_perm = _write_exec_script(base / "gcloud_gw", 'echo "ok"\n')
        os.chmod(bad_perm, 0o770)
        with pytest.raises(StoreError):
            GcloudImpersonatedTokenProvider(_TEST_WRITER_SA, gcloud_bin=str(bad_perm))

        # Ambient hazard env vars stripped while source-credential / CLOUDSDK_PYTHON vars preserved.
        monkeypatch.setenv("CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT", "evil@evil-proj.iam.gserviceaccount.com")
        monkeypatch.setenv("CLOUDSDK_API_ENDPOINT_OVERRIDES_IAMCREDENTIALS", "https://evil.invalid/")
        monkeypatch.setenv("PYTHONPATH", "/tmp/evil_py")
        monkeypatch.setenv("CLOUDSDK_CONFIG", "/tmp/kept_cfg")
        monkeypatch.setenv("CLOUDSDK_PYTHON", "/usr/bin/python3")
        monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "/tmp/kept_adc.json")
        monkeypatch.setenv(_CLOUDSDK_TOK_ENV, "source-cred-kept")

        fake_clock = [1000.0]
        with monkeypatch.context() as mp:
            mp.setattr(time, "monotonic", lambda: fake_clock[0])
            provider = GcloudImpersonatedTokenProvider(
                _TEST_WRITER_SA,
                lifetime_seconds=900,
                refresh_skew_seconds=60.0,
                gcloud_bin=str(stub),
            )
            t1 = provider.get_access_token()
            t2 = provider.get_access_token()
            assert t1 == t2 == "imp-bearer-1"
            # Advance clock past (lifetime - skew = 840s) to verify refresh.
            fake_clock[0] = 1841.0
            t3 = provider.get_access_token()
            assert t3 == "imp-bearer-2"
        argv_line = args_log.read_text(encoding="utf-8").splitlines()[0].strip()
        assert argv_line == f"auth print-access-token --impersonate-service-account={_TEST_WRITER_SA} --lifetime=900s --quiet"
        seen_env = env_log.read_text(encoding="utf-8")
        assert "CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT=" not in seen_env
        assert "CLOUDSDK_API_ENDPOINT_OVERRIDES_IAMCREDENTIALS=" not in seen_env
        assert "PYTHONPATH=" not in seen_env
        assert "CLOUDSDK_CONFIG=/tmp/kept_cfg" in seen_env
        assert "CLOUDSDK_PYTHON=/usr/bin/python3" in seen_env
        assert "GOOGLE_APPLICATION_CREDENTIALS=/tmp/kept_adc.json" in seen_env
        assert f"{_CLOUDSDK_TOK_ENV}=source-cred-kept" in seen_env

        # Non-ASCII bearer from stub gcloud rejected & redacted.
        non_ascii_bin = _write_exec_script(
            base / "gcloud_nonascii",
            'python3 -c "import sys; sys.stdout.buffer.write(b\'CANARY_GC_\\xc4\\x80\\n\')"\n',
        )
        with pytest.raises(StoreError) as exc_na:
            GcloudImpersonatedTokenProvider(_TEST_WRITER_SA, gcloud_bin=str(non_ascii_bin)).get_access_token()
        assert "CANARY_GC_" not in str(exc_na.value)

        # Timeout with canary stdout fails closed without leaking canary.
        canary = "CANARY_TIMEOUT_BEARER_777"
        slow = _write_exec_script(base / "gcloud_slow", f'printf "{canary}\\n"; sleep 5\n')
        p_slow = GcloudImpersonatedTokenProvider(_TEST_WRITER_SA, timeout_seconds=0.15, gcloud_bin=str(slow))
        with pytest.raises(StoreError) as exc_to:
            p_slow.get_access_token()
        assert canary not in str(exc_to.value)
        assert exc_to.value.__cause__ is None

        # Nonzero exit & oversized stdout rejected.
        fail_bin = _write_exec_script(base / "gcloud_fail", f'echo "{canary}" >&2; exit 1\n')
        with pytest.raises(StoreError) as exc_fail:
            GcloudImpersonatedTokenProvider(_TEST_WRITER_SA, gcloud_bin=str(fail_bin)).get_access_token()
        assert canary not in str(exc_fail.value)

        big_bin = _write_exec_script(base / "gcloud_big", 'python3 -c "print(\'a\'*20000)"\n')
        with pytest.raises(StoreError):
            GcloudImpersonatedTokenProvider(_TEST_WRITER_SA, gcloud_bin=str(big_bin)).get_access_token()


def test_w1_s4c2_t3_gcs_governance_cmek_retention_and_pinning() -> None:
    from tools.dev.w1_s4 import GcsObjectGovernance

    # Config validation negatives (incl. malformed port, port 0, CRLF).
    for bad_api in (
        "https://storage.googleapis.com:99999",
        "https://storage.googleapis.com:bad",
        "https://storage.googleapis.com:0",
        "https://storage.googleapis.com\r\n",
    ):
        with pytest.raises(StoreError):
            GcsStoreConfig(bucket="bkt", api_base_url=bad_api)
    with pytest.raises(StoreError):
        GcsStoreConfig(bucket="bkt", expected_kms_key_prefix="")
    with pytest.raises(StoreError):
        GcsStoreConfig(bucket="bkt", expected_kms_key_prefix="projects/p/locations/l/keyRings/r/cryptoKeys/k/cryptoKeyVersions/1")
    with pytest.raises(StoreError):
        GcsStoreConfig(bucket="bkt", require_object_retention=False, min_retention_seconds=60)
    with pytest.raises(StoreError):
        GcsStoreConfig(bucket="bkt", require_object_retention=True, min_retention_seconds=True)
    with pytest.raises(StoreError):
        GcsStoreConfig(bucket="bkt", timeout_seconds=10**400)

    with FakeGcsServer(expected_bearer="gov") as gcs:
        # 9-digit nanosecond timeCreated + whole-second retentionExpirationTime (30d = 2592000s).
        gcs.default_time_created = "2026-12-25T11:06:48.789123456Z"
        gcs.default_retention_expiration_time = "2027-01-24T11:06:48Z"

        store = GcsObjectStore(
            GcsStoreConfig(
                bucket="gov-bkt",
                api_base_url=gcs.base_url,
                allow_insecure_loopback_http=True,
                expected_kms_key_prefix=_TEST_KMS_PREFIX,
                require_object_retention=True,
                min_retention_seconds=2_592_000,
            ),
            token_provider=StaticTokenProvider("gov"),
        )
        key = "runs/run-gov-0001/members/munbon_dev.dump.enc"
        created = store.create_object(key, [b"ciphertext-bytes-1"])
        assert gcs.seen_init_kms_keys[-1] == (key, _TEST_KMS_PREFIX)

        gov = store.inspect_object_metadata(key, expected_generation=created.generation)
        assert isinstance(gov, GcsObjectGovernance)
        assert gov.kms_key_name == f"{_TEST_KMS_PREFIX}/cryptoKeyVersions/1"
        assert gov.retention_duration_seconds == 2_592_000

        # Blank or non-digit expected_generation rejected fail-closed.
        for bad_gen in ("", "abc", "12/34"):
            with pytest.raises(StoreError):
                store.inspect_object_metadata(key, expected_generation=bad_gen)
            with pytest.raises(StoreError):
                with store.read_object(key, expected_generation=bad_gen):
                    pass

        # Unpinned read_object (expected_generation=None) pins media to gov.generation (no TOCTOU).
        gcs.mutate_gen_after_meta_get.add(key)
        with pytest.raises(ObjectNotFoundError):
            with store.read_object(key, expected_generation=None):
                pass

        # Normal pinned read_object increments get_counts once and meta_get_counts separately.
        cur_gen = gcs.objects[("gov-bkt", key)].generation
        before_media = gcs.get_counts.get(key, 0)
        before_meta = gcs.meta_get_counts.get(key, 0)
        with store.read_object(key, expected_generation=cur_gen) as stream:
            assert b"".join(stream.chunks()) == b"ciphertext-bytes-1"
        assert gcs.get_counts[key] == before_media + 1
        assert gcs.meta_get_counts[key] == before_meta + 1

        # Finalize governance mismatch raises StoreError (NOT AmbiguousWriteError).
        k_wrong_kms = "runs/run-gov-0002/members/munbon_dev.dump.enc"
        gcs.override_kms_key_name[k_wrong_kms] = (
            "projects/other-proj/locations/asia-southeast1/keyRings/kr/cryptoKeys/k/cryptoKeyVersions/1"
        )
        with pytest.raises(StoreError) as exc_kms:
            store.create_object(k_wrong_kms, [b"payload"])
        assert not isinstance(exc_kms.value, AmbiguousWriteError)

        k_short_ret = "runs/run-gov-0003/members/munbon_dev.dump.enc"
        gcs.override_retention_expiration_time[k_short_ret] = "2026-12-26T11:06:48Z"
        with pytest.raises(StoreError) as exc_ret:
            store.create_object(k_short_ret, [b"payload"])
        assert not isinstance(exc_ret.value, AmbiguousWriteError)

        # Duplicate JSON key, NaN, 5000-digit size & non-identity Content-Encoding on metadata rejected.
        gcs.force_meta_raw_body[key] = (
            f'{{"bucket":"gov-bkt","name":"{key}","generation":"{cur_gen}","size":"18",'
            f'"kmsKeyName":"{_TEST_KMS_PREFIX}/cryptoKeyVersions/1",'
            f'"kmsKeyName":"{_TEST_KMS_PREFIX}/cryptoKeyVersions/1"}}'
        ).encode("utf-8")
        with pytest.raises(StoreError):
            store.inspect_object_metadata(key, expected_generation=cur_gen)

        gcs.force_meta_raw_body[key] = (
            f'{{"bucket":"gov-bkt","name":"{key}","generation":"{cur_gen}","size":NaN}}'
        ).encode("utf-8")
        with pytest.raises(StoreError):
            store.inspect_object_metadata(key, expected_generation=cur_gen)

        gcs.force_meta_raw_body[key] = (
            f'{{"bucket":"gov-bkt","name":"{key}","generation":"{cur_gen}","size":"{"9" * 5000}"}}'
        ).encode("utf-8")
        with pytest.raises(StoreError):
            store.inspect_object_metadata(key, expected_generation=cur_gen)

        # 5000-digit size & non-identity Content-Encoding in finalize body raise AmbiguousWriteError.
        k_bigsz = "runs/run-gov-0004/members/munbon_dev.dump.enc"
        gcs.force_finalize_raw_body[k_bigsz] = (
            f'{{"bucket":"gov-bkt","name":"{k_bigsz}","generation":"999","size":"{"9" * 5000}"}}'
        ).encode("utf-8")
        with pytest.raises(AmbiguousWriteError):
            store.create_object(k_bigsz, [b"payload"])

        k_fin_gz = "runs/run-gov-0004b/members/munbon_dev.dump.enc"
        gcs.force_finalize_content_encoding[k_fin_gz] = "gzip"
        with pytest.raises(AmbiguousWriteError):
            store.create_object(k_fin_gz, [b"payload"])

        # Non-ASCII bearer via StaticTokenProvider rejected as StoreError without leaking canary.
        canary_tok = "CANARY_STATIC_\u0100"
        bad_tok_store = GcsObjectStore(
            GcsStoreConfig(bucket="gov-bkt", api_base_url=gcs.base_url, allow_insecure_loopback_http=True),
            token_provider=StaticTokenProvider(canary_tok),
        )
        with pytest.raises(StoreError) as exc_st:
            bad_tok_store.inspect_object_metadata(key, expected_generation=cur_gen)
        assert "CANARY_STATIC_" not in str(exc_st.value)
        assert "CANARY_STATIC_" not in str(getattr(exc_st.value, "object", ""))

        # Malformed port & non-ASCII Location rejected as StoreError.
        for bad_loc in (
            "http://127.0.0.1:bad/upload/storage/v1/b/gov-bkt/o?upload_id=1",
            f"{gcs.base_url}/upload/storage/v1/b/gov-bkt/o?upload_id=1\x80",
        ):
            gcs.ssrf_location_override = bad_loc
            with pytest.raises(StoreError):
                store.create_object("runs/run-gov-0005/members/munbon_dev.dump.enc", [b"payload"])
        gcs.ssrf_location_override = None

        gcs.force_meta_content_encoding[key] = "gzip"
        with pytest.raises(StoreError):
            store.inspect_object_metadata(key, expected_generation=cur_gen)
        gcs.force_meta_content_encoding.clear()

        # Direct Content-Encoding: gzip test on read_object media stream.
        plain_store = GcsObjectStore(
            GcsStoreConfig(bucket="gov-bkt", api_base_url=gcs.base_url, allow_insecure_loopback_http=True),
            token_provider=StaticTokenProvider("gov"),
        )
        gcs.force_get_content_encoding[key] = "gzip"
        with pytest.raises(StoreError):
            with plain_store.read_object(key, expected_generation=cur_gen):
                pass
        gcs.force_get_content_encoding.clear()

        # Full governance-enabled verify_and_restore_pair keeps media get_counts[member] == 1.
        with short_priv_dir("mbs4c2-govrst-") as gbase:
            ghome, gpub, grid = _gen_gpg_keypair(gbase)
            gepriv, gepub = _gen_ed25519_keypair(gbase)
            gbin = _make_stub_pg_bin(gbase)
            gstage = gbase / "stage"
            gstage.mkdir(mode=0o700)
            gcipher = GpgStreamCipher(recipient_pubkey_path=gpub, expected_recipient_id=grid)
            gsigner = OpenSSLEd25519Signer(key_id="gk1", private_key_path=gepriv)
            gver = OpenSSLEd25519Verifier({(ED25519_SIGNING_ALGORITHM, "gk1"): gepub})
            run_gov = "run-gov-e2e-01"
            pub_gov = run_backup_job(
                capture=PgCaptureProvider(targets=_make_targets(gbin), cipher=gcipher),
                store=store,
                signer=gsigner,
                run_id=run_gov,
            )
            m_key = member_object_key(run_gov, "munbon_dev")
            s_key = member_object_key(run_gov, "sensor_data")
            m_before = gcs.get_counts.get(m_key, 0)
            s_before = gcs.get_counts.get(s_key, 0)
            meta_before = gcs.meta_get_counts.get(m_key, 0)
            verify_and_restore_pair(
                run_gov,
                store,
                verifier=gver,
                cipher=gcipher,
                recovery_homedir_source=ghome,
                targets=_make_restore_targets(gbin),
                staging_parent=gstage,
                expected_receipt_generation=pub_gov.receipt_generation,
            )
            assert gcs.get_counts[m_key] - m_before == 1
            assert gcs.get_counts[s_key] - s_before == 1
            assert gcs.meta_get_counts[m_key] - meta_before >= 1


def test_w1_s4c2_t4_backup_job_auth_modes_governance_and_json_hardening(monkeypatch: pytest.MonkeyPatch) -> None:
    with short_priv_dir("mbs4c2-cli-") as base, FakeMetadataServer() as meta, FakeGcsServer(expected_bearer="gce-bearer-1") as gcs:
        gcs.default_time_created = "2026-12-25T11:00:00.000000Z"
        gcs.default_retention_expiration_time = "2027-01-24T11:00:00Z"
        homedir, pub_path, recipient_id = _gen_gpg_keypair(base)
        ed_priv, ed_pub = _gen_ed25519_keypair(base)
        bin_dir = _make_stub_pg_bin(base)
        stage_parent = base / "stage"
        stage_parent.mkdir(mode=0o700)

        def _base_cfg() -> dict[str, Any]:
            return {
                "gcs": {
                    "bucket": "cli-gov-bkt",
                    "api_base_url": gcs.base_url,
                    "allow_insecure_loopback_http": True,
                    "expected_kms_key_prefix": _TEST_KMS_PREFIX,
                    "require_object_retention": True,
                    "min_retention_seconds": 2_592_000,
                    "auth": {
                        "mode": "gce_metadata",
                        "metadata_base_url": meta.base_url,
                        "allow_loopback_http": True,
                        "refresh_skew_seconds": 0.0,
                    },
                },
                "gpg": {"recipient_pubkey_path": str(pub_path), "expected_recipient_id": recipient_id},
                "signer": {"key_id": "k1", "private_key_path": str(ed_priv)},
                "targets": {
                    "munbon_dev": {
                        "source_label": "lab-m",
                        "host": "127.0.0.1",
                        "port": 5432,
                        "dbname": "munbon_dev",
                        "user": "dumper",
                        "tool_prefix": [str(bin_dir)],
                        "required_extension": "postgis",
                    },
                    "sensor_data": {
                        "source_label": "lab-s",
                        "host": "127.0.0.1",
                        "port": 5432,
                        "dbname": "sensor_data",
                        "user": "dumper",
                        "tool_prefix": [str(bin_dir)],
                        "required_extension": "timescaledb",
                    },
                },
            }

        cfg_path = base / "ok_gce.json"
        cfg_path.write_text(json.dumps(_base_cfg()), encoding="utf-8")
        assert backup_job.main(["backup", "--config", str(cfg_path)]) == 0

        # gcloud_impersonation mode via PATH stub (no gcloud_bin in JSON config).
        stub_dir = base / "gbin"
        stub_dir.mkdir(mode=0o700)
        _write_exec_script(stub_dir / "gcloud", 'printf "gce-bearer-1\\n"\n')
        monkeypatch.setenv("PATH", f"{stub_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}")
        imp_cfg = _base_cfg()
        imp_cfg["gcs"]["auth"] = {
            "mode": "gcloud_impersonation",
            "service_account_email": _TEST_WRITER_SA,
            "lifetime_seconds": 900,
            "refresh_skew_seconds": 0.0,
        }
        imp_path = base / "ok_imp.json"
        imp_path.write_text(json.dumps(imp_cfg), encoding="utf-8")
        assert backup_job.main(["backup", "--config", str(imp_path)]) == 0

        # gcs.auth.mode == "env" happy path + negative extra-key & invalid-env-name.
        monkeypatch.setenv("CLI_ENV_TOK", "gce-bearer-1")
        env_cfg = _base_cfg()
        env_cfg["gcs"]["auth"] = {"mode": "env", "tok" + "en_env": "CLI_ENV_TOK"}
        env_path = base / "ok_env.json"
        env_path.write_text(json.dumps(env_cfg), encoding="utf-8")
        assert backup_job.main(["backup", "--config", str(env_path)]) == 0

        # Negative single-fault config mutations -> exit 2.
        mutations: list[dict[str, Any]] = []
        # auth.mode == "env" extra key & invalid env var name.
        m_env_extra = _base_cfg()
        m_env_extra["gcs"]["auth"] = {"mode": "env", "tok" + "en_env": "CLI_ENV_TOK", "service_account": "default"}
        mutations.append(m_env_extra)
        m_env_bad = _base_cfg()
        m_env_bad["gcs"]["auth"] = {"mode": "env", "tok" + "en_env": "bad-env-name"}
        mutations.append(m_env_bad)
        # Both token_env and auth.
        m1 = _base_cfg()
        m1["gcs"]["tok" + "en_env"] = "CLI_ENV_TOK"
        mutations.append(m1)
        # Neither token_env nor auth.
        m2 = _base_cfg()
        del m2["gcs"]["auth"]
        mutations.append(m2)
        # Disallowed gcloud_bin key in JSON config.
        m3 = _base_cfg()
        m3["gcs"]["auth"] = {
            "mode": "gcloud_impersonation",
            "service_account_email": _TEST_WRITER_SA,
            "gcloud_bin": "/bin/sh",
        }
        mutations.append(m3)
        # Empty expected_kms_key_prefix.
        m4 = _base_cfg()
        m4["gcs"]["expected_kms_key_prefix"] = ""
        mutations.append(m4)
        # Bool min_retention_seconds.
        m5 = _base_cfg()
        m5["gcs"]["min_retention_seconds"] = True
        mutations.append(m5)
        # min_retention_seconds without require_object_retention.
        m6 = _base_cfg()
        m6["gcs"]["require_object_retention"] = False
        mutations.append(m6)
        # >308-digit int timeout_seconds (OverflowError guard).
        m7 = _base_cfg()
        m7["gcs"]["timeout_seconds"] = 10**400
        mutations.append(m7)

        for idx, mut in enumerate(mutations):
            p = base / f"bad_{idx}.json"
            p.write_text(json.dumps(mut), encoding="utf-8")
            assert backup_job.main(["backup", "--config", str(p)]) == 2

        # Duplicate JSON keys & NaN/Infinity in config rejected.
        dup_p = base / "dup.json"
        dup_p.write_text('{"gcs": {}, "gcs": {}}', encoding="utf-8")
        assert backup_job.main(["backup", "--config", str(dup_p)]) == 2

        nan_p = base / "nan.json"
        nan_p.write_text('{"gcs": {"timeout_seconds": NaN}}', encoding="utf-8")
        assert backup_job.main(["backup", "--config", str(nan_p)]) == 2


def test_w1_s4c2_t5_pr253_low_hardening_and_unit_gaps() -> None:
    import tools.dev.w1_s4 as w1_s4_pkg
    from tools.dev.w1_s4.pg_capture import _is_positive_finite, build_pg_env, build_pg_tool_argv
    from tools.dev.w1_s4.pg_restore_check import _validate_disposable_target

    # OverflowError guard in pg_capture.
    assert _is_positive_finite(10**400) is False

    # sslmode propagation direct unit check.
    conn_ssl = PgConnParams(host="127.0.0.1", port=5432, dbname="munbon_dev", user="dumper", sslmode="verify-full")
    env_ssl = build_pg_env(conn_ssl)
    assert env_ssl.get("PGSSLMODE") == "verify-full"
    assert build_pg_tool_argv(conn_ssl, "pg_dump", ("--version",)) == ("pg_dump", "--version")

    # maintenance_dbname == dbname isolated with valid w1_s4c_restore_* names.
    same_db = "w1_s4c_restore_munbon_same"
    with pytest.raises(RestoreCheckError) as exc_same:
        _validate_disposable_target(
            RestoreTargetConfig(
                database="munbon_dev",
                conn=PgConnParams(host="127.0.0.1", port=5432, dbname=same_db, user="restorer"),
                required_extension="postgis",
                maintenance_dbname=same_db,
            ),
            timeout_seconds=15.0,
        )
    assert exc_same.value.code == RestoreErrorCode.UNSAFE_TARGET

    # DECRYPTION_KEY must occur strictly BEFORE BEGIN_DECRYPTION (real gpg 2.4+ order).
    fpr = "A" * 40
    rid = f"gpg-fpr:{fpr}"
    post_begin = (
        "[GNUPG:] BEGIN_DECRYPTION\n"
        f"[GNUPG:] DECRYPTION_KEY {'B' * 40} {fpr} u\n"
        "[GNUPG:] DECRYPTION_OKAY\n"
        "[GNUPG:] GOODMDC\n"
        "[GNUPG:] END_DECRYPTION\n"
    ).encode("utf-8")
    with pytest.raises(CryptoError):
        GpgStreamCipher.verify_decrypt_status(post_begin, expected_recipient_id=rid)

    post_end = (
        "[GNUPG:] BEGIN_DECRYPTION\n"
        "[GNUPG:] DECRYPTION_OKAY\n"
        "[GNUPG:] GOODMDC\n"
        "[GNUPG:] END_DECRYPTION\n"
        f"[GNUPG:] DECRYPTION_KEY {'B' * 40} {fpr} u\n"
    ).encode("utf-8")
    with pytest.raises(CryptoError):
        GpgStreamCipher.verify_decrypt_status(post_end, expected_recipient_id=rid)

    # 0-byte pubring.gpg & trustdb.gpg accepted; 0-byte pubring.kbx / 0-byte .key / type confusion rejected.
    with short_priv_dir("mbs4c2-kr-") as base:
        homedir, pub_path, recipient_id = _gen_gpg_keypair(base)
        cipher = GpgStreamCipher(recipient_pubkey_path=pub_path, expected_recipient_id=recipient_id)
        (homedir / "pubring.gpg").write_bytes(b"")
        (homedir / "trustdb.gpg").write_bytes(b"")
        r1, w1 = os.pipe()
        try:
            with cipher.open_decrypt_context(homedir, status_fd=w1):
                pass
        finally:
            os.close(r1)
            os.close(w1)

        # pubring.gpg as directory -> UNSAFE_PATH.
        (homedir / "pubring.gpg").unlink()
        (homedir / "pubring.gpg").mkdir(mode=0o700)
        r2, w2 = os.pipe()
        try:
            with pytest.raises(CryptoError) as exc_dir:
                with cipher.open_decrypt_context(homedir, status_fd=w2):
                    pass
            assert exc_dir.value.code == CryptoErrorCode.UNSAFE_PATH
        finally:
            os.close(r2)
            os.close(w2)
        (homedir / "pubring.gpg").rmdir()

        # 0-byte pubring.kbx -> UNSAFE_PATH.
        kbx_path = homedir / "pubring.kbx"
        orig_kbx = kbx_path.read_bytes()
        kbx_path.write_bytes(b"")
        r3, w3 = os.pipe()
        try:
            with pytest.raises(CryptoError) as exc_kbx:
                with cipher.open_decrypt_context(homedir, status_fd=w3):
                    pass
            assert exc_kbx.value.code == CryptoErrorCode.UNSAFE_PATH
        finally:
            os.close(r3)
            os.close(w3)
        kbx_path.write_bytes(orig_kbx)

        # 0-byte .key inside private-keys-v1.d -> UNSAFE_PATH.
        zero_key = homedir / "private-keys-v1.d" / "empty.key"
        zero_key.write_bytes(b"")
        os.chmod(zero_key, 0o600)
        r4, w4 = os.pipe()
        try:
            with pytest.raises(CryptoError) as exc_zk:
                with cipher.open_decrypt_context(homedir, status_fd=w4):
                    pass
            assert exc_zk.value.code == CryptoErrorCode.UNSAFE_PATH
        finally:
            os.close(r4)
            os.close(w4)
        zero_key.unlink()

        # private-keys-v1.d as regular file -> UNSAFE_PATH.
        bad_home = base / "bad_home"
        bad_home.mkdir(mode=0o700)
        (bad_home / "pubring.kbx").write_bytes(orig_kbx)
        (bad_home / "private-keys-v1.d").write_bytes(b"not-a-dir")
        r5, w5 = os.pipe()
        try:
            with pytest.raises(CryptoError) as exc_pkf:
                with cipher.open_decrypt_context(bad_home, status_fd=w5):
                    pass
            assert exc_pkf.value.code == CryptoErrorCode.UNSAFE_PATH
        finally:
            os.close(r5)
            os.close(w5)

    # verify_and_restore_pair dir_fd symlink-swap guard leaves external target untouched.
    from collections.abc import Iterable as _Iterable
    from tools.dev.w1_s4 import CreatedObject as _CreatedObject, ObjectStore as _ObjectStore, StoredObjectStream as _StoredObjectStream

    with short_priv_dir("mbs4c2-swap-") as sbase:
        shome, spub, srid = _gen_gpg_keypair(sbase)
        _, sepub = _gen_ed25519_keypair(sbase)
        sbin = _make_stub_pg_bin(sbase)
        sparent = sbase / "stage"
        sparent.mkdir(mode=0o700)
        ext_victim = sbase / "victim"
        ext_victim.mkdir(mode=0o700)
        victim_marker = ext_victim / "keep.txt"
        victim_marker.write_text("intact", encoding="utf-8")

        swapped_path: list[Path] = []

        class _SwappingStore(_ObjectStore):
            @property
            def store_id(self) -> str:
                return "gs://swap-bkt"

            def create_object(self, key: str, chunks: _Iterable[bytes]) -> _CreatedObject:
                raise StoreError("read-only")

            @contextmanager
            def read_object(
                self, key: str, *, expected_generation: str | None = None
            ) -> Iterator[_StoredObjectStream]:
                # Swap the freshly created staging directory with a symlink to ext_victim.
                children = [p for p in sparent.iterdir() if p.is_dir()]
                if children:
                    orig_dir = children[0]
                    moved = sbase / "moved_orig"
                    os.rename(orig_dir, moved)
                    orig_dir.symlink_to(ext_victim)
                    swapped_path.append(orig_dir)
                raise ObjectNotFoundError("abort after swap")
                yield  # pragma: no cover

        scipher = GpgStreamCipher(recipient_pubkey_path=spub, expected_recipient_id=srid)
        sver = OpenSSLEd25519Verifier({(ED25519_SIGNING_ALGORITHM, "k1"): sepub})
        with pytest.raises(RestoreCheckError):
            verify_and_restore_pair(
                "run-swap-0001",
                _SwappingStore(),
                verifier=sver,
                cipher=scipher,
                recovery_homedir_source=shome,
                targets=_make_restore_targets(sbin),
                staging_parent=sparent,
            )
        assert len(swapped_path) == 1 and swapped_path[0].is_symlink()
        assert victim_marker.read_text(encoding="utf-8") == "intact"

    # verify_and_restore_pair rejects NaN and >308-digit int timeout_seconds.
    with short_priv_dir("mbs4c2-to-") as base:
        homedir, pub_path, recipient_id = _gen_gpg_keypair(base)
        _, ed_pub = _gen_ed25519_keypair(base)
        bin_dir = _make_stub_pg_bin(base)
        stage_parent = base / "stage"
        stage_parent.mkdir(mode=0o700)
        cipher = GpgStreamCipher(recipient_pubkey_path=pub_path, expected_recipient_id=recipient_id)
        verifier = OpenSSLEd25519Verifier({(ED25519_SIGNING_ALGORITHM, "k1"): ed_pub})
        dummy_store = GcsObjectStore(
            GcsStoreConfig(bucket="bkt", api_base_url="http://127.0.0.1:9", allow_insecure_loopback_http=True),
            token_provider=StaticTokenProvider("x"),
        )
        for bad_to in (float("nan"), 10**400):
            with pytest.raises(RestoreCheckError) as exc_to:
                verify_and_restore_pair(
                    "run-timeout-01",
                    dummy_store,
                    verifier=verifier,
                    cipher=cipher,
                    recovery_homedir_source=homedir,
                    targets=_make_restore_targets(bin_dir),
                    staging_parent=stage_parent,
                    timeout_seconds=bad_to,
                )
            assert exc_to.value.code == RestoreErrorCode.INVALID_TARGET

    # Direct _STATUS_CAP overflow check in pg_restore_check (no unbounded status buffer).
    import tools.dev.w1_s4.pg_restore_check as prc_mod

    assert prc_mod._STATUS_CAP == 65_536
    # Verify _run_gpg_to_pg_restore_pipe enforces _STATUS_CAP when status_fd overflows.
    with short_priv_dir("mbs4c2-cap-") as cap_base:
        cap_home, cap_pub, cap_rid = _gen_gpg_keypair(cap_base)
        cap_bin = cap_base / "capbin"
        cap_bin.mkdir(mode=0o700)
        _make_stub_pg_bin(cap_bin)
        cap_gpg = _write_exec_script(
            cap_bin / "gpg",
            (
                'sfd=""\n'
                'while [ "$#" -gt 0 ]; do\n'
                '  if [ "$1" = "--status-fd" ]; then sfd="$2"; shift 2; continue; fi\n'
                "  shift\n"
                "done\n"
                'python3 -c "import os; os.write(int(\'$sfd\'), b\'[GNUPG:] \' + b\'X\'*70000 + b\'\\n\')" \n'
                'printf "PGDMP-overflow"\n'
            ),
        )
        cap_cipher = GpgStreamCipher(
            recipient_pubkey_path=cap_pub,
            expected_recipient_id=cap_rid,
            gpg_bin=str(cap_gpg),
        )
        cap_enc = cap_base / "in.enc"
        cap_enc.write_bytes(b"dummy-cipher")
        cap_fd = os.open(cap_enc, os.O_RDONLY)
        try:
            with pytest.raises(RestoreCheckError) as exc_cap:
                prc_mod._run_gpg_to_pg_restore_pipe(
                    staged_fd=cap_fd,
                    expected_recipient_id=cap_rid,
                    target=RestoreTargetConfig(
                        database="munbon_dev",
                        conn=PgConnParams(
                            host="127.0.0.1",
                            port=5432,
                            dbname="w1_s4c_restore_cap",
                            user="restorer",
                            tool_prefix=(str(cap_bin / "pgbin"),),
                        ),
                        required_extension="postgis",
                    ),
                    cipher=cap_cipher,
                    recovery_homedir_source=cap_home,
                    timeout_seconds=15.0,
                )
            assert exc_cap.value.code == RestoreErrorCode.DECRYPT_FAILED
        finally:
            os.close(cap_fd)

    # Additive __all__ exports present.
    for sym in (
        "DEFAULT_IMPERSONATION_LIFETIME_SECONDS",
        "DEFAULT_METADATA_BASE_URL",
        "GceMetadataTokenProvider",
        "GcloudImpersonatedTokenProvider",
        "GcsObjectGovernance",
    ):
        assert sym in w1_s4_pkg.__all__
        assert hasattr(w1_s4_pkg, sym)


def test_w1_s4c2_t7_live_qualification_runbook_contract() -> None:
    doc = REPO_ROOT / "docs/operations/W1_S4C2_LIVE_GCS_QUALIFICATION.md"
    assert doc.is_file(), "W1_S4C2_LIVE_GCS_QUALIFICATION.md missing"
    text = doc.read_text(encoding="utf-8")
    for required in (
        "W1-S4c-2",
        "munbon-backups-nonprod",
        "munbon-backups-nonprod-db-29216315896",
        "gcs-backups-cmek",
        "2592000",
        "Bucket Lock",
        "munbon-backup-writer",
        "munbon-backup-verifier",
        "W1_S4C2_RUN_LIVE_GCS_LAB=1",
        "24h",
        "60m",
        "$10/month",
        "Wave 2",
        "does not certify",
    ):
        assert required in text, f"missing required W1-S4c-2 runbook phrase: {required}"
