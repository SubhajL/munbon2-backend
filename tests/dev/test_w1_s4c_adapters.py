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


@dataclass
class _UploadSession:
    bucket: str
    name: str
    if_gen_match: str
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
        self.post_count = 0
        self.requests: list[tuple[str, str]] = []
        self.seen_auth_headers: list[tuple[str, str]] = []
        # Fault injection hooks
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
                if if_gen_match != "0":
                    self._send_json(400, {"error": {"code": 400, "message": "missing ifGenerationMatch=0"}})
                    return
                content_len = int(self.headers.get("Content-Length", "0"))
                if content_len:
                    _ = self.rfile.read(content_len)
                with outer._lock:
                    if if_gen_match == "0" and (bucket, name) in outer.objects:
                        self._send_json(412, {"error": {"code": 412}})
                        return
                    if outer.ssrf_location_override is not None:
                        location = outer.ssrf_location_override
                    else:
                        sid = secrets.token_hex(8)
                        outer.sessions[sid] = _UploadSession(bucket=bucket, name=name, if_gen_match=if_gen_match)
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
                    outer.objects[(sess.bucket, sess.name)] = _StoredObj(
                        bucket=sess.bucket,
                        name=sess.name,
                        generation=gen,
                        data=data,
                    )
                    sess.completed = True
                    # Real GCS returns "generation" and "size" as JSON strings.
                    self._send_json(
                        200,
                        {
                            "kind": "storage#object",
                            "bucket": sess.bucket,
                            "name": sess.name,
                            "generation": gen,
                            "size": str(len(data)),
                        },
                    )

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
                if qs.get("alt") != ["media"]:
                    self._send_json(400, {"error": {"code": 400}})
                    return
                req_gen = qs.get("generation", [None])[0]
                with outer._lock:
                    obj = outer.objects.get((bucket, name))
                    if obj is None or (req_gen is not None and obj.generation != req_gen):
                        self._send_json(404, {"error": {"code": 404}})
                        return
                    outer.get_counts[name] = outer.get_counts.get(name, 0) + 1
                    data = obj.data
                    gen = outer.spoof_get_generation.get(name, obj.generation)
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
    for name in ("crypto.py", "pg_capture.py", "gcs_store.py", "pg_restore_check.py", "backup_job.py", "__init__.py"):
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
        "tools/dev/w1_s4/crypto.py",
        "tools/dev/w1_s4/pg_capture.py",
        "tools/dev/w1_s4/gcs_store.py",
        "tools/dev/w1_s4/pg_restore_check.py",
        "tools/dev/w1_s4/backup_job.py",
        "tools/dev/w1_s4/__init__.py",
        "tests/dev/test_w1_s4c_adapters.py",
        "tests/dev/test_w1_s4c_disposable_lab.py",
        "docs/operations/W1_S4C1_OFFLINE_BACKUP_RESTORE.md",
    ]
    for rel in rel_paths:
        raw = (REPO_ROOT / rel).read_bytes()
        findings = scanner._classify_blob(rel, raw, policy, frozenset())
        assert findings == set(), f"unexpected scanner findings in {rel}: {len(findings)}"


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

        # Extension substring match "3.4" vs "3.4.3" fails EXTENSION_MISMATCH.
        sub_bin = base / "subext"
        sub_bin.mkdir()
        _make_stub_pg_bin(sub_bin)
        _write_exec_script(
            sub_bin / "pgbin/psql",
            (
                'q="$*"\n'
                'if echo "$q" | grep -q "pg_namespace"; then echo "0|0|0"; exit 0; fi\n'
                'if echo "$q" | grep -q "pg_available_extensions"; then echo "3.4"; exit 0; fi\n'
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

        # CLI negative configs: string "false" bool coercion & compound inline secret key -> exit 2.
        monkeypatch.setenv("R2_GCS_TOK", "r2r")
        bad_bool = base / "bad_bool.json"
        bad_bool.write_text(
            json.dumps(
                {
                    "gcs": {
                        "bucket": "r2r-bkt",
                        "api_base_url": gcs.base_url,
                        "allow_insecure_loopback_http": "false",
                        "tok" + "en_env": "R2_GCS_TOK",
                    },
                    "gpg": {"recipient_pubkey_path": str(pub_path), "expected_recipient_id": recipient_id},
                    "signer": {"key_id": "k1", "private_key_path": str(ed_priv)},
                    "targets": {},
                }
            ),
            encoding="utf-8",
        )
        assert backup_job.main(["backup", "--config", str(bad_bool)]) == 2

        bad_comp = base / "bad_comp.json"
        bad_comp.write_text(json.dumps({"gcs": {"bucket": "b", "db_" + "pass" + "word": "x"}}), encoding="utf-8")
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
