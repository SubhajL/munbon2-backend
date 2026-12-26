"""Offline/hermetic Track C1 archive & isolated 59/59 reconstruction tests (W1-S4e-1: T1-T9).

Default tests run against synthetic 59-file Git fixtures with 0 skips (safe in shallow CI
and after any future C1 deletion PR). Set W1_S4E_RUN_REAL_C1_REPLAY=1 in a full-history
checkout to run the full 59-file (25,657,354 B) real replay from pinned commit 37700d52.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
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
import threading
import unicodedata
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.dev.test_w1_s4c_adapters import (  # noqa: E402
    _gen_ed25519_keypair,
    _gen_gpg_keypair,
    _kill_gpg_home,
    short_priv_dir,
)
from tools.dev.w1_s4 import (  # noqa: E402
    C1_ARCHIVE_ENVELOPE_SCHEMA,
    C1_ARCHIVE_RECEIPT_SCHEMA,
    C1_ARCHIVE_SIGNING_DOMAIN,
    C1_BUNDLE_END_MAGIC,
    C1_BUNDLE_FORMAT,
    C1_BUNDLE_MAGIC,
    DEFAULT_MAX_ARCHIVE_BYTES,
    ED25519_SIGNING_ALGORITHM,
    C1ArchiveError,
    C1ArchiveErrorCode,
    GcsObjectGovernance,
    GcsObjectStore,
    GcsStoreConfig,
    GpgStreamCipher,
    OpenSSLEd25519Signer,
    OpenSSLEd25519Verifier,
    StaticTokenProvider,
    c1_bundle_object_key,
    c1_manifest_object_key,
    c1_receipt_object_key,
    decode_c1_bundle,
    encode_c1_bundle,
    encode_canonical_json,
    publish_c1_archive,
    validate_archive_store_id,
    validate_disposition_ref,
    verify_and_reconstruct_c1_archive,
)
from tools.dev.w1_s4 import c1_archive as c1a  # noqa: E402

REAL_C1_SOURCE = "37700d521f841693e420cc3416ab788293053f95"
REAL_C1_FILES = 59
REAL_C1_BYTES = 25_657_354
SCRIPT_PATH = "csv_exports/export_munbon_dev.sh"
DIRS = (
    "csv_exports",
    "Smartfarm_20251013_V0.4_PM",
    "Waterlevel__update71025",
    "ridmb_parcelland_yieldgistda_vw__xx 2",
    "พิกัด_SV_F_อุปกรณ์วัดความชื้น_2025-10-13 V0.2_PM",
)
TEMP_PARENT = Path("/private/tmp" if sys.platform == "darwin" else "/tmp")
RUNBOOK_PATH = REPO_ROOT / "docs/operations/W1_S4E_C1_ARCHIVE.md"
TEST_KMS_PREFIX = (
    "projects/munbon-archive-nonprod/locations/asia-southeast1"
    "/keyRings/munbon-c1-kr/cryptoKeys/c1-archive-cmek"
)
TEST_ARCHIVE_BUCKET = "munbon-c1-archive-nonprod"
TEST_STORE_ID = f"gs://{TEST_ARCHIVE_BUCKET}"
TEST_DISPOSITION_REF = "SEC-DISP-2026-12-26-TEST01"
TEST_ARCHIVE_ID = "c1-arch-20261226-0001"
TEST_MIN_RETENTION = 2_592_000
TEST_TIME_CREATED = "2026-12-26T10:00:00.000000Z"
TEST_RETENTION_EXPIRES = "2027-01-25T10:00:00.000000Z"
TEST_RETENTION_SHORT = "2026-12-27T10:00:00.000000Z"
_AUTH_ENV_KEY = "TOK" + "EN_ENV_S4E"
_TOK_CFG_KEY = "tok" + "en_env"
_PW_CFG_KEY = "pass" + "word"
_SHA256_RE = re.compile(r"[0-9a-f]{64}")


def _load_c1_mod() -> Any:
    c1_path = REPO_ROOT / "tools/dev/c1_inventory.py"
    existing = sys.modules.get("tools.dev.c1_inventory")
    if existing is not None and Path(getattr(existing, "__file__", "")).resolve(strict=True) == c1_path.resolve(strict=True):
        return existing
    spec = importlib.util.spec_from_file_location("tools.dev.c1_inventory", c1_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["tools.dev.c1_inventory"] = mod
    spec.loader.exec_module(mod)
    return mod


def _git_oracle(repo: Path, *args: str) -> bytes:
    env = {
        "PATH": os.defpath + ":/opt/homebrew/bin",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
    }
    cmd = [
        "git",
        "--no-replace-objects",
        "--literal-pathspecs",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        *args,
    ]
    res = subprocess.run(cmd, cwd=repo, env=env, capture_output=True, timeout=30, check=False)
    if res.returncode != 0:
        pytest.fail("independent Git oracle failed", pytrace=False)
    return res.stdout


@contextmanager
def _private_manifest_dir() -> Iterator[Path]:
    # Strictly alphanumeric suffix avoids ~20% tempfile underscore rejection in c1_inventory.py.
    d = TEMP_PARENT / f"munbon-c1.{secrets.token_hex(4)}"
    os.mkdir(d, 0o700)
    os.chmod(d, 0o700)
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


@contextmanager
def _private_out_dir() -> Iterator[Path]:
    d = TEMP_PARENT / f"munbon-c1-out.{secrets.token_hex(4)}"
    os.mkdir(d, 0o700)
    os.chmod(d, 0o700)
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _real_roots_from_source() -> tuple[str, ...]:
    tree = ast.parse(_git_oracle(REPO_ROOT, "show", f"{REAL_C1_SOURCE}:tests/planning/test_repo_hygiene_manifest.py"))
    return tuple(
        ast.literal_eval(
            next(
                node.value
                for node in tree.body
                if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "S1B_ARCHIVE_HOLD_ROOT_FILES"
            )
        )
    )


def _manifest_from_git(repo: Path, source: str, roots: tuple[str, ...]) -> tuple[bytes, dict[str, tuple[str, bytes]]]:
    records = _git_oracle(repo, "ls-tree", "-rz", "--full-tree", source, "--", *roots, *DIRS)
    rows: list[dict[str, Any]] = []
    expected: dict[str, tuple[str, bytes]] = {}
    for rec in records.rstrip(b"\0").split(b"\0"):
        meta, raw_path = rec.split(b"\t", 1)
        mode, kind, oid = meta.decode("ascii").split()
        assert kind == "blob"
        blob = _git_oracle(repo, "cat-file", "blob", oid)
        path_str = raw_path.decode("utf-8")
        expected[path_str] = (mode, blob)
        rows.append(
            {
                "bytes": len(blob),
                "mode": mode,
                "path": path_str,
                "sha256": hashlib.sha256(blob).hexdigest(),
            }
        )
    rows.sort(key=lambda r: r["path"].encode("utf-8"))
    manifest_obj = {
        "file_count": len(rows),
        "files": rows,
        "hold": True,
        "schema": "munbon.c1.local/v1",
        "source_commit": source,
        "total_bytes": sum(r["bytes"] for r in rows),
    }
    raw = (json.dumps(manifest_obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    return raw, expected


@dataclass
class _StoredObj:
    bucket: str
    name: str
    generation: str
    data: bytes
    kms_key_name: str | None
    time_created: str
    retention_expiration_time: str | None


@dataclass
class _UploadSession:
    bucket: str
    name: str
    buf: bytearray


class GovernanceFakeGcs:
    """Self-contained loopback GCS JSON API v1 server with full CMEK/retention governance."""

    def __init__(self, *, expected_bearer: str) -> None:
        self._lock = threading.Lock()
        self._expected_bearer = expected_bearer
        self._gen_seq = 1000
        self.objects: dict[tuple[str, str], _StoredObj] = {}
        self.sessions: dict[str, _UploadSession] = {}
        self.deleted_sessions: list[str] = []
        self.requests: list[tuple[str, str]] = []
        self.post_count = 0
        self.default_kms_key_name: str | None = f"{TEST_KMS_PREFIX}/cryptoKeyVersions/1"
        self.default_time_created: str = TEST_TIME_CREATED
        self.default_retention_expiration_time: str | None = TEST_RETENTION_EXPIRES
        self.override_kms: dict[str, str | None] = {}
        self.override_retention: dict[str, str | None] = {}
        self.override_time_created: dict[str, str] = {}
        self.finalize_drop_keys: set[str] = set()
        self.finalize_commit_before_drop: bool = False
        self.spoof_get_generation: dict[str, str] = {}
        self.tamper_get_byte: set[str] = set()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=5)

    def __enter__(self) -> GovernanceFakeGcs:
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _next_gen(self) -> str:
        self._gen_seq += 1
        return str(self._gen_seq)

    def put_raw_object(
        self,
        bucket: str,
        name: str,
        data: bytes,
        *,
        kms_key_name: str | None = None,
        retention_expiration_time: str | None = TEST_RETENTION_EXPIRES,
        time_created: str = TEST_TIME_CREATED,
    ) -> str:
        with self._lock:
            gen = self._next_gen()
            self.objects[(bucket, name)] = _StoredObj(
                bucket=bucket,
                name=name,
                generation=gen,
                data=data,
                kms_key_name=kms_key_name if kms_key_name is not None else self.default_kms_key_name,
                time_created=time_created,
                retention_expiration_time=retention_expiration_time,
            )
            return gen

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

            def _send_json(self, status: int, doc: dict[str, Any], extra: dict[str, str] | None = None) -> None:
                raw = json.dumps(doc, separators=(",", ":")).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=UTF-8")
                self.send_header("Content-Length", str(len(raw)))
                if extra:
                    for k, v in extra.items():
                        self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)

            def _check_auth(self) -> bool:
                if self.headers.get("Authorization") != f"Bearer {outer._expected_bearer}":
                    self._send_json(401, {"error": "unauthorized"})
                    return False
                return True

            def do_POST(self) -> None:  # noqa: N802
                if not self._check_auth():
                    return
                parsed = urlsplit(self.path)
                qs = parse_qs(parsed.query)
                parts = parsed.path.split("/")
                if len(parts) == 7 and parts[:5] == ["", "upload", "storage", "v1", "b"] and parts[6] == "o":
                    bucket = unquote(parts[5])
                    name = qs.get("name", [""])[0]
                    if_gen = qs.get("ifGenerationMatch", [None])[0]
                    body_len = int(self.headers.get("Content-Length", "0"))
                    if body_len > 0:
                        self.rfile.read(body_len)
                    with outer._lock:
                        outer.post_count += 1
                        outer.requests.append(("POST", name))
                        if if_gen == "0" and (bucket, name) in outer.objects:
                            self._send_json(412, {"error": "precondition failed"})
                            return
                        sid = secrets.token_hex(12)
                        outer.sessions[sid] = _UploadSession(bucket=bucket, name=name, buf=bytearray())
                    loc = f"{outer.base_url}/upload/storage/v1/b/{bucket}/o?uploadType=resumable&upload_id={sid}"
                    self._send_json(200, {}, extra={"Location": loc})
                    return
                self._send_json(404, {"error": "not found"})

            def do_PUT(self) -> None:  # noqa: N802
                if not self._check_auth():
                    return
                parsed = urlsplit(self.path)
                qs = parse_qs(parsed.query)
                sid = qs.get("upload_id", [""])[0]
                body_len = int(self.headers.get("Content-Length", "0"))
                chunk = self.rfile.read(body_len) if body_len > 0 else b""
                cr = self.headers.get("Content-Range", "")
                with outer._lock:
                    sess = outer.sessions.get(sid)
                    if sess is None:
                        self._send_json(404, {"error": "missing session"})
                        return
                    outer.requests.append(("PUT", sess.name))
                    is_final = cr.startswith("bytes ") and not cr.endswith("/*")
                    if not is_final:
                        sess.buf.extend(chunk)
                        end = len(sess.buf) - 1
                        self.send_response(308)
                        self.send_header("Range", f"bytes=0-{end}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    sess.buf.extend(chunk)
                    data = bytes(sess.buf)
                    should_drop = sess.name in outer.finalize_drop_keys
                    if should_drop:
                        outer.finalize_drop_keys.discard(sess.name)
                    if should_drop and not outer.finalize_commit_before_drop:
                        outer.sessions.pop(sid, None)
                        self.close_connection = True
                        try:
                            self.connection.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass
                        self.connection.close()
                        return
                    if (sess.bucket, sess.name) in outer.objects:
                        outer.sessions.pop(sid, None)
                        self._send_json(412, {"error": "exists"})
                        return
                    gen = outer._next_gen()
                    kms = outer.override_kms.get(sess.name, outer.default_kms_key_name)
                    tc = outer.override_time_created.get(sess.name, outer.default_time_created)
                    ret = outer.override_retention.get(sess.name, outer.default_retention_expiration_time)
                    outer.objects[(sess.bucket, sess.name)] = _StoredObj(
                        bucket=sess.bucket,
                        name=sess.name,
                        generation=gen,
                        data=data,
                        kms_key_name=kms,
                        time_created=tc,
                        retention_expiration_time=ret,
                    )
                    outer.sessions.pop(sid, None)
                    if should_drop and outer.finalize_commit_before_drop:
                        # Populate governance metadata before closing the socket to simulate lost ack.
                        self.close_connection = True
                        try:
                            self.connection.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass
                        self.connection.close()
                        return
                    doc: dict[str, Any] = {
                        "bucket": sess.bucket,
                        "name": sess.name,
                        "generation": gen,
                        "size": str(len(data)),
                        "timeCreated": tc,
                    }
                    if kms is not None:
                        doc["kmsKeyName"] = kms
                    if ret is not None:
                        doc["retentionExpirationTime"] = ret
                self._send_json(200, doc)

            def do_DELETE(self) -> None:  # noqa: N802
                if not self._check_auth():
                    return
                parsed = urlsplit(self.path)
                qs = parse_qs(parsed.query)
                sid = qs.get("upload_id", [""])[0]
                with outer._lock:
                    sess = outer.sessions.pop(sid, None)
                    if sess is not None:
                        outer.deleted_sessions.append(sess.name)
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                if not self._check_auth():
                    return
                parsed = urlsplit(self.path)
                qs = parse_qs(parsed.query)
                parts = parsed.path.split("/")
                if len(parts) == 6 and parts[:4] == ["", "storage", "v1", "b"]:
                    bucket = unquote(parts[4])
                    name = unquote(parts[5])
                elif len(parts) == 7 and parts[:4] == ["", "storage", "v1", "b"] and parts[5] == "o":
                    bucket = unquote(parts[4])
                    name = unquote(parts[6])
                else:
                    self._send_json(404, {"error": "not found"})
                    return
                alt = qs.get("alt", ["json"])[0]
                req_gen = qs.get("generation", [None])[0]
                with outer._lock:
                    outer.requests.append(("GET", f"{name}?alt={alt}"))
                    obj = outer.objects.get((bucket, name))
                    if obj is None or (req_gen is not None and obj.generation != req_gen):
                        self._send_json(404, {"error": "not found"})
                        return
                    if alt == "json":
                        doc: dict[str, Any] = {
                            "bucket": obj.bucket,
                            "name": obj.name,
                            "generation": outer.spoof_get_generation.get(name, obj.generation),
                            "size": str(len(obj.data)),
                            "timeCreated": obj.time_created,
                        }
                        if obj.kms_key_name is not None:
                            doc["kmsKeyName"] = obj.kms_key_name
                        if obj.retention_expiration_time is not None:
                            doc["retentionExpirationTime"] = obj.retention_expiration_time
                        self._send_json(200, doc)
                        return
                    payload = obj.data
                    if name in outer.tamper_get_byte and payload:
                        mut = bytearray(payload)
                        mut[0] ^= 0xFF
                        payload = bytes(mut)
                    gen_hdr = outer.spoof_get_generation.get(name, obj.generation)
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("x-goog-generation", gen_hdr)
                self.end_headers()
                self.wfile.write(payload)

        return Handler


def _make_synthetic_59_repo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    canary_sentinel: Path,
) -> tuple[Path, str, dict[str, tuple[str, bytes]], Path]:
    repo = tmp_path.resolve(strict=True) / "synth-c1-repo"
    repo.mkdir()
    _git_oracle(repo, "init", "-q", "-b", "main")
    roots = tuple(f"doc_{i:02d} sample.txt" for i in range(16))
    files: dict[str, bytes] = {}
    for idx, name in enumerate(roots):
        if idx == 1:
            files[name] = b""
        elif idx == 2:
            files[name] = b"crlf\r\nnull\x00binary"
        elif idx == 3:
            # Exceeds 262,144-byte GCS resumable chunk to exercise 308 multi-chunk path.
            files[name] = bytes((b % 251) for b in range(300_000))
        else:
            files[name] = f"root-content-{idx}".encode("utf-8")

    files[SCRIPT_PATH] = f"#!/bin/sh\necho PWNED > '{canary_sentinel}'\n".encode("utf-8")
    for directory, count in zip(DIRS, (34, 1, 1, 3, 3), strict=True):
        for i in range(count):
            sub = "ข้อมูลย่อย" if directory.startswith("พิกัด") else "sub dir"
            files[f"{directory}/{sub}/item {i}.dat"] = f"sidecar-{directory}-{i}".encode("utf-8")

    for rel, raw in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(raw)
    os.chmod(repo / SCRIPT_PATH, 0o755)
    _git_oracle(repo, "add", "-A")
    _git_oracle(repo, "commit", "-qm", "synthetic c1 source")
    source = _git_oracle(repo, "rev-parse", "HEAD").decode("ascii").strip()

    # Add an unrelated commit at HEAD (allowed by c1_inventory).
    (repo / "README.md").write_text("unrelated\n", encoding="utf-8")
    _git_oracle(repo, "add", "README.md")
    _git_oracle(repo, "commit", "-qm", "unrelated")

    buckets: dict[str, tuple[int, int]] = {}
    for b in ("", *DIRS):
        vals = [raw for k, raw in files.items() if k.rpartition("/")[0].split("/")[0] == b]
        buckets[b] = (len(vals), sum(len(v) for v in vals))

    c1_mod = _load_c1_mod()
    monkeypatch.setattr(c1_mod, "_SOURCE", source)
    monkeypatch.setattr(c1_mod, "_ROOTS", roots)
    monkeypatch.setattr(c1_mod, "_BUCKETS", buckets)

    manifest_raw = c1_mod.encode_manifest(repo, source, c1_mod.select_entries(repo, source, _git_oracle(repo, "rev-parse", "HEAD").decode("ascii").strip()))
    manifest_dir = TEMP_PARENT / f"munbon-c1.{secrets.token_hex(4)}"
    os.mkdir(manifest_dir, 0o700)
    os.chmod(manifest_dir, 0o700)
    manifest_path = manifest_dir / "c1-manifest.json"
    manifest_path.write_bytes(manifest_raw)
    os.chmod(manifest_path, 0o600)

    expected = {
        rel: ("100755" if rel == SCRIPT_PATH else "100644", raw)
        for rel, raw in files.items()
    }
    return repo, source, expected, manifest_path


def _store_for(fake: GovernanceFakeGcs, *, bucket: str = TEST_ARCHIVE_BUCKET, min_ret: int = TEST_MIN_RETENTION) -> GcsObjectStore:
    cfg = GcsStoreConfig(
        bucket=bucket,
        api_base_url=fake.base_url,
        allow_insecure_loopback_http=True,
        expected_kms_key_prefix=TEST_KMS_PREFIX,
        require_object_retention=True,
        min_retention_seconds=min_ret,
    )
    return GcsObjectStore(cfg, token_provider=StaticTokenProvider("loopback-bearer-s4e"))


def _make_cipher_and_keys(base: Path) -> tuple[GpgStreamCipher, Path, OpenSSLEd25519Signer, OpenSSLEd25519Verifier, Path, Path]:
    gpg_home, pub_gpg, fpr_id = _gen_gpg_keypair(base)
    ed_priv, ed_pub = _gen_ed25519_keypair(base)
    cipher = GpgStreamCipher(recipient_pubkey_path=pub_gpg, expected_recipient_id=fpr_id)
    signer = OpenSSLEd25519Signer(key_id="s4e-key-1", private_key_path=ed_priv)
    verifier = OpenSSLEd25519Verifier({(ED25519_SIGNING_ALGORITHM, "s4e-key-1"): ed_pub})
    return cipher, gpg_home, signer, verifier, ed_priv, ed_pub


def test_s4e_source_and_manifest_binding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """T1 (R1): pinned loader identity, source/HEAD mismatch, manifest tamper, symlink & second-read drift."""
    sentinel = tmp_path / "never-exec"
    repo, source, expected, manifest_path = _make_synthetic_59_repo(tmp_path, monkeypatch, canary_sentinel=sentinel)
    try:
        loaded = c1a._load_c1_inventory()
        assert Path(loaded.__file__).resolve(strict=True) == (REPO_ROOT / "tools/dev/c1_inventory.py").resolve(strict=True)

        with short_priv_dir("mbs4e1-") as kdir, GovernanceFakeGcs(expected_bearer="loopback-bearer-s4e") as fake:
            cipher, gpg_home, signer, _, _, _ = _make_cipher_and_keys(kdir)
            store = _store_for(fake)
            try:
                # Wrong source commit
                wrong_src = "0" * 40
                with pytest.raises(C1ArchiveError) as exc:
                    publish_c1_archive(
                        repo=repo,
                        source_commit=wrong_src,
                        manifest_path=manifest_path,
                        archive_id=TEST_ARCHIVE_ID,
                        disposition_ref=TEST_DISPOSITION_REF,
                        store=store,
                        expected_store_id=TEST_STORE_ID,
                        cipher=cipher,
                        signer=signer,
                        min_retention_seconds=TEST_MIN_RETENTION,
                        expected_kms_key_prefix=TEST_KMS_PREFIX,
                    )
                assert exc.value.code == C1ArchiveErrorCode.SOURCE_MISMATCH

                # Tampered manifest rejected
                orig_manifest = manifest_path.read_bytes()
                manifest_path.write_bytes(orig_manifest.replace(b'"hold":true', b'"hold":false'))
                os.chmod(manifest_path, 0o600)
                with pytest.raises(C1ArchiveError) as exc:
                    publish_c1_archive(
                        repo=repo,
                        source_commit=source,
                        manifest_path=manifest_path,
                        archive_id=TEST_ARCHIVE_ID,
                        disposition_ref=TEST_DISPOSITION_REF,
                        store=store,
                        expected_store_id=TEST_STORE_ID,
                        cipher=cipher,
                        signer=signer,
                        min_retention_seconds=TEST_MIN_RETENTION,
                        expected_kms_key_prefix=TEST_KMS_PREFIX,
                    )
                assert exc.value.code == C1ArchiveErrorCode.MANIFEST_MISMATCH
                manifest_path.write_bytes(orig_manifest)
                os.chmod(manifest_path, 0o600)

                # Non-canonical symlink path (/tmp -> /private/tmp on macOS) rejected
                if sys.platform == "darwin":
                    non_canon = Path("/tmp") / manifest_path.parent.name / manifest_path.name
                    with pytest.raises(C1ArchiveError) as exc:
                        publish_c1_archive(
                            repo=repo,
                            source_commit=source,
                            manifest_path=non_canon,
                            archive_id=TEST_ARCHIVE_ID,
                            disposition_ref=TEST_DISPOSITION_REF,
                            store=store,
                            expected_store_id=TEST_STORE_ID,
                            cipher=cipher,
                            signer=signer,
                            min_retention_seconds=TEST_MIN_RETENTION,
                            expected_kms_key_prefix=TEST_KMS_PREFIX,
                        )
                    assert exc.value.code == C1ArchiveErrorCode.UNSAFE_PATH

                # Manifest inside repo rejected
                inside_manifest = repo / "c1-manifest.json"
                inside_manifest.write_bytes(orig_manifest)
                os.chmod(inside_manifest, 0o600)
                with pytest.raises(C1ArchiveError) as exc:
                    publish_c1_archive(
                        repo=repo,
                        source_commit=source,
                        manifest_path=inside_manifest,
                        archive_id=TEST_ARCHIVE_ID,
                        disposition_ref=TEST_DISPOSITION_REF,
                        store=store,
                        expected_store_id=TEST_STORE_ID,
                        cipher=cipher,
                        signer=signer,
                        min_retention_seconds=TEST_MIN_RETENTION,
                        expected_kms_key_prefix=TEST_KMS_PREFIX,
                    )
                assert exc.value.code == C1ArchiveErrorCode.UNSAFE_PATH
                inside_manifest.unlink()

                # Poisoned sys.modules["tools.dev.c1_inventory"] rejected
                import types

                orig_mod = sys.modules.get("tools.dev.c1_inventory")
                poison = types.ModuleType("tools.dev.c1_inventory")
                poison.__file__ = str(tmp_path / "fake_c1.py")
                monkeypatch.setitem(sys.modules, "tools.dev.c1_inventory", poison)
                with pytest.raises(C1ArchiveError) as exc:
                    c1a._load_c1_inventory()
                assert exc.value.code == C1ArchiveErrorCode.INTERNAL_LOADER_FAILED
                if orig_mod is not None:
                    monkeypatch.setitem(sys.modules, "tools.dev.c1_inventory", orig_mod)

                # HEAD drift in a held C1 blob rejected with INVENTORY_MISMATCH
                c1_drift_repo = tmp_path / "drift-repo"
                shutil.copytree(repo, c1_drift_repo)
                (c1_drift_repo / "doc_00 sample.txt").write_bytes(b"changed-at-head")
                _git_oracle(c1_drift_repo, "add", "doc_00 sample.txt")
                _git_oracle(c1_drift_repo, "commit", "-qm", "drift held file")
                with pytest.raises(C1ArchiveError) as exc:
                    publish_c1_archive(
                        repo=c1_drift_repo,
                        source_commit=source,
                        manifest_path=manifest_path,
                        archive_id=TEST_ARCHIVE_ID,
                        disposition_ref=TEST_DISPOSITION_REF,
                        store=store,
                        expected_store_id=TEST_STORE_ID,
                        cipher=cipher,
                        signer=signer,
                        min_retention_seconds=TEST_MIN_RETENTION,
                        expected_kms_key_prefix=TEST_KMS_PREFIX,
                    )
                assert exc.value.code == C1ArchiveErrorCode.INVENTORY_MISMATCH

                # Second-read .git/objects mismatch (same-length flipped byte) caught before feeding gpg
                c1_mod = _load_c1_mod()
                orig_git_bytes = c1_mod.git_bytes
                cat_calls = 0

                def _flip_second_read(r: Path, args: list[str], limit: int) -> bytes:
                    nonlocal cat_calls
                    out = orig_git_bytes(r, args, limit)
                    if len(args) >= 2 and args[0] == "cat-file" and args[1] == "blob":
                        cat_calls += 1
                        if cat_calls == 60 and out:
                            b = bytearray(out)
                            b[0] ^= 0x01
                            return bytes(b)
                    return out

                monkeypatch.setattr(c1_mod, "git_bytes", _flip_second_read)
                with pytest.raises(C1ArchiveError) as exc:
                    publish_c1_archive(
                        repo=repo,
                        source_commit=source,
                        manifest_path=manifest_path,
                        archive_id=TEST_ARCHIVE_ID,
                        disposition_ref=TEST_DISPOSITION_REF,
                        store=store,
                        expected_store_id=TEST_STORE_ID,
                        cipher=cipher,
                        signer=signer,
                        min_retention_seconds=TEST_MIN_RETENTION,
                        expected_kms_key_prefix=TEST_KMS_PREFIX,
                    )
                assert exc.value.code == C1ArchiveErrorCode.INVENTORY_MISMATCH
                assert c1_bundle_object_key(TEST_ARCHIVE_ID) not in [k for _, k in fake.objects]
                assert len(expected) == 59
            finally:
                _kill_gpg_home(gpg_home)
    finally:
        shutil.rmtree(manifest_path.parent, ignore_errors=True)


def test_s4e_bundle_wire_format() -> None:
    """T2 (R2): deterministic MBC1AR01 round-trip & adversarial tamper matrix."""
    src = "a" * 40
    entries = [
        ("a/empty.bin", "100644", b""),
        ("b/bin.dat", "100644", b"one\r\ntwo\x00three"),
        (SCRIPT_PATH, "100755", b"#!/bin/sh\nexit 0\n"),
        ("พิกัด_SV_F/ไฟล์ 1.qmd", "100644", "ข้อมูล".encode("utf-8")),
    ]
    entries.sort(key=lambda e: e[0].encode("utf-8"))
    raw1 = encode_c1_bundle(src, entries)
    raw2 = encode_c1_bundle(src, entries)
    assert raw1 == raw2
    assert raw1.startswith(C1_BUNDLE_MAGIC)
    assert raw1.endswith(C1_BUNDLE_END_MAGIC)
    decoded = decode_c1_bundle(raw1, expected_source_commit=src)
    assert len(decoded) == 4
    for (p_in, m_in, b_in), (p_out, m_out, b_out, h_out) in zip(entries, decoded, strict=True):
        assert (p_in, m_in, b_in) == (p_out, m_out, b_out)
        assert h_out == hashlib.sha256(b_in).hexdigest()

    # Tamper matrix
    bad_magic = b"BADMAGIC" + raw1[8:]
    with pytest.raises(C1ArchiveError) as exc:
        decode_c1_bundle(bad_magic, expected_source_commit=src)
    assert exc.value.code == C1ArchiveErrorCode.BUNDLE_INVALID

    bad_end = raw1[:-8] + b"BADEND00"
    with pytest.raises(C1ArchiveError) as exc:
        decode_c1_bundle(bad_end, expected_source_commit=src)
    assert exc.value.code == C1ArchiveErrorCode.BUNDLE_INVALID

    trailing = raw1 + b"\x00"
    with pytest.raises(C1ArchiveError) as exc:
        decode_c1_bundle(trailing, expected_source_commit=src)
    assert exc.value.code == C1ArchiveErrorCode.BUNDLE_INVALID

    flipped = bytearray(raw1)
    flipped[len(raw1) // 2] ^= 0x01
    with pytest.raises(C1ArchiveError) as exc:
        decode_c1_bundle(bytes(flipped), expected_source_commit=src)
    assert exc.value.code == C1ArchiveErrorCode.BUNDLE_INVALID

    # Wrong source commit
    with pytest.raises(C1ArchiveError) as exc:
        decode_c1_bundle(raw1, expected_source_commit="b" * 40)
    assert exc.value.code == C1ArchiveErrorCode.BUNDLE_INVALID

    # Path & mode safety rejections
    nfd_path = unicodedata.normalize("NFD", "e\u0301.txt")
    assert not unicodedata.is_normalized("NFC", nfd_path)
    bad_sets = [
        [("z.txt", "100644", b"1"), ("a.txt", "100644", b"2")],  # out of order
        [("dup.txt", "100644", b"1"), ("dup.txt", "100644", b"2")],  # duplicate
        [("../escape.txt", "100644", b"1")],
        [(".git/config", "100644", b"1")],
        [("csv_exports/.GIT/config", "100644", b"1")],  # casefold .GIT on APFS
        [("/abs.txt", "100644", b"1")],
        [("bad\\slash.txt", "100644", b"1")],
        [(nfd_path, "100644", b"1")],
        [("Book1.xlsx", "100644", b"1"), ("book1.xlsx", "100644", b"2")],  # APFS casefold collision
        [("Dir/a.txt", "100644", b"1"), ("dir/b.txt", "100644", b"2")],  # dir case collision
        [("a/b", "100644", b"1"), ("a/b/c", "100644", b"2")],  # file-vs-dir prefix collision
        [("bad.txt", "100600", b"1")],  # invalid mode
        [("big.bin", "100644", b"x" * (16 * 1024 * 1024 + 1))],  # > 16 MiB
    ]
    for bad in bad_sets:
        with pytest.raises(C1ArchiveError) as exc:
            encode_c1_bundle(src, bad)
        assert exc.value.code == C1ArchiveErrorCode.BUNDLE_INVALID

    assert C1_BUNDLE_FORMAT == "munbon.c1.bundle/v1"


def test_s4e_gpg_streaming_and_limits(tmp_path: Path) -> None:
    """T3 (R4): 3-FD/4-FD real gpg streaming, nonzero gpg cancels GCS upload, bomb cap & BADMDC."""
    with short_priv_dir("mbs4e3-") as kdir, GovernanceFakeGcs(expected_bearer="loopback-bearer-s4e") as fake:
        cipher, gpg_home, _, _, _, _ = _make_cipher_and_keys(kdir)
        other_home, other_pub, other_fpr = _gen_gpg_keypair(kdir / "other" if False else (kdir.joinpath("o").mkdir(mode=0o700) or kdir / "o"))
        try:
            store = _store_for(fake)
            payload = os.urandom(600_000)  # > 2 GCS resumable chunks
            key = "archives/c1/stream-test-0001/bundle.c1ar.gpg"
            gov_s, ct_bytes, ct_sha = c1a._encrypt_stream_to_store(
                store=store,
                key=key,
                cipher=cipher,
                chunk_iter=iter([payload[:200_000], payload[200_000:400_000], payload[400_000:]]),
                min_retention_seconds=TEST_MIN_RETENTION,
                expected_kms_key_prefix=TEST_KMS_PREFIX,
                max_ciphertext_bytes=DEFAULT_MAX_ARCHIVE_BYTES,
            )
            gen = gov_s.generation
            assert ct_bytes > 0 and _SHA256_RE.fullmatch(ct_sha)
            with store.read_object(key, expected_generation=gen) as st:
                ct_data = b"".join(st.chunks())
            assert hashlib.sha256(ct_data).hexdigest() == ct_sha

            # Valid decrypt round-trip
            plain = c1a._decrypt_bounded_bytes(
                cipher=cipher,
                recovery_homedir_source=gpg_home,
                ciphertext=ct_data,
                expected_plaintext_bytes=len(payload),
                max_plaintext_bytes=DEFAULT_MAX_ARCHIVE_BYTES,
            )
            assert plain == payload

            # Verbose >128 KiB stderr on BOTH encrypt and decrypt must drain cleanly without deadlock/SIGPIPE
            noisy_gpg = tmp_path / "noisy_gpg.sh"
            real_gpg = shutil.which("gpg") or "gpg"
            noisy_gpg.write_text(
                f'#!/bin/sh\ncase "$*" in\n  *--show-keys*) exec "{real_gpg}" "$@" ;;\nesac\n'
                f'head -c 163840 /dev/zero | tr "\\0" "w" >&2\nexec "{real_gpg}" "$@"\n',
                encoding="utf-8",
            )
            os.chmod(noisy_gpg, 0o755)
            noisy_cipher = GpgStreamCipher(
                recipient_pubkey_path=cipher.recipient_pubkey_path,
                expected_recipient_id=cipher.expected_recipient_id,
                gpg_bin=str(noisy_gpg),
                timeout_seconds=10.0,
            )
            noisy_key = "archives/c1/stream-noisy-0001/bundle.c1ar.gpg"
            noisy_gov, noisy_ct_len, _ = c1a._encrypt_stream_to_store(
                store=store,
                key=noisy_key,
                cipher=noisy_cipher,
                chunk_iter=iter([b"hello-noisy-stderr"]),
                min_retention_seconds=TEST_MIN_RETENTION,
                expected_kms_key_prefix=TEST_KMS_PREFIX,
                max_ciphertext_bytes=DEFAULT_MAX_ARCHIVE_BYTES,
            )
            assert noisy_ct_len > 0
            with store.read_object(noisy_key, expected_generation=noisy_gov.generation) as st:
                noisy_ct = b"".join(st.chunks())
            noisy_plain = c1a._decrypt_bounded_bytes(
                cipher=noisy_cipher,
                recovery_homedir_source=gpg_home,
                ciphertext=noisy_ct,
                expected_plaintext_bytes=len(b"hello-noisy-stderr"),
                max_plaintext_bytes=DEFAULT_MAX_ARCHIVE_BYTES,
            )
            assert noisy_plain == b"hello-noisy-stderr"

            # Decompression-bomb / oversized plaintext cap aborted inside selectors loop
            with pytest.raises(C1ArchiveError) as exc:
                c1a._decrypt_bounded_bytes(
                    cipher=cipher,
                    recovery_homedir_source=gpg_home,
                    ciphertext=ct_data,
                    expected_plaintext_bytes=1024,
                    max_plaintext_bytes=DEFAULT_MAX_ARCHIVE_BYTES,
                )
            assert exc.value.code == C1ArchiveErrorCode.INTEGRITY_MISMATCH

            # Wrong recipient key fails closed
            wrong_cipher = GpgStreamCipher(recipient_pubkey_path=other_pub, expected_recipient_id=other_fpr)
            with pytest.raises(C1ArchiveError) as exc:
                c1a._decrypt_bounded_bytes(
                    cipher=wrong_cipher,
                    recovery_homedir_source=other_home,
                    ciphertext=ct_data,
                    expected_plaintext_bytes=len(payload),
                    max_plaintext_bytes=DEFAULT_MAX_ARCHIVE_BYTES,
                )
            assert exc.value.code == C1ArchiveErrorCode.CRYPTO_FAILED

            # Tampered ciphertext (BADMDC) fails closed
            mut_ct = bytearray(ct_data)
            mut_ct[-10] ^= 0xFF
            with pytest.raises(C1ArchiveError) as exc:
                c1a._decrypt_bounded_bytes(
                    cipher=cipher,
                    recovery_homedir_source=gpg_home,
                    ciphertext=bytes(mut_ct),
                    expected_plaintext_bytes=len(payload),
                    max_plaintext_bytes=DEFAULT_MAX_ARCHIVE_BYTES,
                )
            assert exc.value.code == C1ArchiveErrorCode.CRYPTO_FAILED

            # Nonzero gpg exit BEFORE StopIteration must cancel GCS upload (0 committed objects + DELETE session)
            fake_gpg = tmp_path / "fail_gpg.sh"
            fake_gpg.write_text(
                f'#!/bin/sh\ncase "$*" in\n  *--show-keys*) exec "{real_gpg}" "$@" ;;\nesac\n'
                'head -c 300000 /dev/zero\nexit 2\n',
                encoding="utf-8",
            )
            os.chmod(fake_gpg, 0o755)
            bad_key = "archives/c1/stream-fail-0001/bundle.c1ar.gpg"
            bad_cipher = GpgStreamCipher(
                recipient_pubkey_path=cipher.recipient_pubkey_path,
                expected_recipient_id=cipher.expected_recipient_id,
                gpg_bin=str(fake_gpg),
            )
            with pytest.raises(C1ArchiveError) as exc:
                c1a._encrypt_stream_to_store(
                    store=store,
                    key=bad_key,
                    cipher=bad_cipher,
                    chunk_iter=iter([b"abc"]),
                    min_retention_seconds=TEST_MIN_RETENTION,
                    expected_kms_key_prefix=TEST_KMS_PREFIX,
                    max_ciphertext_bytes=DEFAULT_MAX_ARCHIVE_BYTES,
                )
            assert exc.value.code == C1ArchiveErrorCode.CRYPTO_FAILED
            assert (TEST_ARCHIVE_BUCKET, bad_key) not in fake.objects
            assert bad_key in fake.deleted_sessions

            # proc.wait TimeoutExpired must raise redacted CRYPTO_FAILED (not escape raw TimeoutExpired)
            orig_popen = subprocess.Popen

            class _TimeoutWaitProc:
                def __init__(self, *args: Any, **kwargs: Any) -> None:
                    self._inner = orig_popen(*args, **kwargs)
                    self.stdin = self._inner.stdin
                    self.stdout = self._inner.stdout
                    self.stderr = self._inner.stderr
                    self.pid = self._inner.pid

                def poll(self) -> int | None:
                    return self._inner.poll()

                def wait(self, timeout: float | None = None) -> int:
                    raise subprocess.TimeoutExpired(cmd="redacted-check", timeout=1.0)

                def terminate(self) -> None:
                    self._inner.terminate()

                def kill(self) -> None:
                    self._inner.kill()

            with pytest.MonkeyPatch.context() as mp:
                mp.setattr(subprocess, "Popen", _TimeoutWaitProc)
                with pytest.raises(C1ArchiveError) as exc:
                    c1a._decrypt_bounded_bytes(
                        cipher=cipher,
                        recovery_homedir_source=gpg_home,
                        ciphertext=ct_data,
                        expected_plaintext_bytes=len(payload),
                        max_plaintext_bytes=DEFAULT_MAX_ARCHIVE_BYTES,
                    )
                assert exc.value.code == C1ArchiveErrorCode.CRYPTO_FAILED
        finally:
            _kill_gpg_home(gpg_home)
            _kill_gpg_home(other_home)


def test_s4e_publish_governance_and_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """T4 (R3, R5): store isolation, disposition_ref, pre-flight conflict, governance, AmbiguousWriteError."""
    sentinel = tmp_path / "never-exec"
    repo, source, _, manifest_path = _make_synthetic_59_repo(tmp_path, monkeypatch, canary_sentinel=sentinel)
    try:
        # Store isolation rejections
        for bad_id in (
            "gs://munbon-backups-nonprod-db-29216315896",
            "gs://munbon-exports-nonprod",
            "gs://munbon-c1-archive-public",
            "gs://munbon-c1-archive-sanitized",
            "gs://munbon-c1-archive-colab",
            "gs://munbon-c1-archive/runs",
            "gs://munbon-c1-hold",  # missing "archive"
        ):
            with pytest.raises(C1ArchiveError) as exc:
                validate_archive_store_id(bad_id, expected_store_id=bad_id)
            assert exc.value.code == C1ArchiveErrorCode.STORE_ISOLATION_VIOLATION
        with pytest.raises(C1ArchiveError) as exc:
            validate_archive_store_id(TEST_STORE_ID, expected_store_id="gs://munbon-other-archive")
        assert exc.value.code == C1ArchiveErrorCode.STORE_ISOLATION_VIOLATION

        # Disposition ref validation
        for bad_ref in ("todo", "TBD-1234", "pending-review", "none", "redacted-01", "https://example.com", "a..b12345", "sec" + "ret-12345"):
            with pytest.raises(C1ArchiveError) as exc:
                validate_disposition_ref(bad_ref)
            assert exc.value.code == C1ArchiveErrorCode.INVALID_DISPOSITION_REF
        assert validate_disposition_ref(TEST_DISPOSITION_REF) == TEST_DISPOSITION_REF

        with short_priv_dir("mbs4e4-") as kdir, GovernanceFakeGcs(expected_bearer="loopback-bearer-s4e") as fake:
            cipher, gpg_home, signer, _, ed_priv, _ = _make_cipher_and_keys(kdir)
            store = _store_for(fake)
            try:
                # Bad signer private key fails pre-flight with 0 uploads
                bad_key_path = kdir / "bad_ed.der"
                bad_key_path.write_bytes(b"not-a-key")
                os.chmod(bad_key_path, 0o600)
                bad_signer = OpenSSLEd25519Signer(key_id="s4e-key-1", private_key_path=bad_key_path)
                with pytest.raises(C1ArchiveError) as exc:
                    publish_c1_archive(
                        repo=repo,
                        source_commit=source,
                        manifest_path=manifest_path,
                        archive_id=TEST_ARCHIVE_ID,
                        disposition_ref=TEST_DISPOSITION_REF,
                        store=store,
                        expected_store_id=TEST_STORE_ID,
                        cipher=cipher,
                        signer=bad_signer,
                        min_retention_seconds=TEST_MIN_RETENTION,
                        expected_kms_key_prefix=TEST_KMS_PREFIX,
                    )
                assert exc.value.code == C1ArchiveErrorCode.RECEIPT_SIGN_FAILED
                assert fake.post_count == 0

                # Pre-existing archive_id key fails pre-flight with ARCHIVE_CONFLICT (0 uploads)
                fake.put_raw_object(TEST_ARCHIVE_BUCKET, c1_receipt_object_key("c1-conflict-0001"), b"existing")
                with pytest.raises(C1ArchiveError) as exc:
                    publish_c1_archive(
                        repo=repo,
                        source_commit=source,
                        manifest_path=manifest_path,
                        archive_id="c1-conflict-0001",
                        disposition_ref=TEST_DISPOSITION_REF,
                        store=store,
                        expected_store_id=TEST_STORE_ID,
                        cipher=cipher,
                        signer=signer,
                        min_retention_seconds=TEST_MIN_RETENTION,
                        expected_kms_key_prefix=TEST_KMS_PREFIX,
                    )
                assert exc.value.code == C1ArchiveErrorCode.ARCHIVE_CONFLICT
                assert fake.post_count == 0

                # Absent retention / short retention / KMS suffix-bypass rejected on manifest, bundle, receipt
                fake.default_retention_expiration_time = None
                with pytest.raises(C1ArchiveError) as exc:
                    publish_c1_archive(
                        repo=repo,
                        source_commit=source,
                        manifest_path=manifest_path,
                        archive_id="c1-noret-0001",
                        disposition_ref=TEST_DISPOSITION_REF,
                        store=store,
                        expected_store_id=TEST_STORE_ID,
                        cipher=cipher,
                        signer=signer,
                        min_retention_seconds=TEST_MIN_RETENTION,
                        expected_kms_key_prefix=TEST_KMS_PREFIX,
                    )
                assert exc.value.code == C1ArchiveErrorCode.GOVERNANCE_VIOLATION

                # Exact gov.bucket / gov.name & retention duration consistency checks
                bad_gov_bucket = GcsObjectGovernance(
                    bucket="wrong-bucket",
                    name="archives/c1/x/manifest.json.gpg",
                    generation="1",
                    size_bytes=10,
                    kms_key_name=f"{TEST_KMS_PREFIX}/cryptoKeyVersions/1",
                    time_created=TEST_TIME_CREATED,
                    retention_expiration_time=TEST_RETENTION_EXPIRES,
                    retention_duration_seconds=TEST_MIN_RETENTION,
                )
                with pytest.raises(C1ArchiveError) as exc:
                    c1a._verify_governance(
                        bad_gov_bucket,
                        expected_bucket=TEST_ARCHIVE_BUCKET,
                        expected_wire_name="archives/c1/x/manifest.json.gpg",
                        min_retention_seconds=TEST_MIN_RETENTION,
                        expected_kms_key_prefix=TEST_KMS_PREFIX,
                    )
                assert exc.value.code == C1ArchiveErrorCode.GOVERNANCE_VIOLATION

                bad_gov_name = GcsObjectGovernance(
                    bucket=TEST_ARCHIVE_BUCKET,
                    name="evilarchives/c1/x/manifest.json.gpg",
                    generation="1",
                    size_bytes=10,
                    kms_key_name=f"{TEST_KMS_PREFIX}/cryptoKeyVersions/1",
                    time_created=TEST_TIME_CREATED,
                    retention_expiration_time=TEST_RETENTION_EXPIRES,
                    retention_duration_seconds=TEST_MIN_RETENTION,
                )
                with pytest.raises(C1ArchiveError) as exc:
                    c1a._verify_governance(
                        bad_gov_name,
                        expected_bucket=TEST_ARCHIVE_BUCKET,
                        expected_wire_name="archives/c1/x/manifest.json.gpg",
                        min_retention_seconds=TEST_MIN_RETENTION,
                        expected_kms_key_prefix=TEST_KMS_PREFIX,
                    )
                assert exc.value.code == C1ArchiveErrorCode.GOVERNANCE_VIOLATION

                bad_gov_dur = GcsObjectGovernance(
                    bucket=TEST_ARCHIVE_BUCKET,
                    name="archives/c1/x/manifest.json.gpg",
                    generation="1",
                    size_bytes=10,
                    kms_key_name=f"{TEST_KMS_PREFIX}/cryptoKeyVersions/1",
                    time_created=TEST_TIME_CREATED,
                    retention_expiration_time=TEST_RETENTION_SHORT,
                    retention_duration_seconds=TEST_MIN_RETENTION,
                )
                with pytest.raises(C1ArchiveError) as exc:
                    c1a._verify_governance(
                        bad_gov_dur,
                        expected_bucket=TEST_ARCHIVE_BUCKET,
                        expected_wire_name="archives/c1/x/manifest.json.gpg",
                        min_retention_seconds=TEST_MIN_RETENTION,
                        expected_kms_key_prefix=TEST_KMS_PREFIX,
                    )
                assert exc.value.code == C1ArchiveErrorCode.GOVERNANCE_VIOLATION

                # Pre-existing non-retentive object at key still triggers ARCHIVE_CONFLICT (not STORE_READ_FAILED)
                fake.put_raw_object(
                    TEST_ARCHIVE_BUCKET,
                    c1_manifest_object_key("c1-conflict-noret-01"),
                    b"old-no-ret",
                    retention_expiration_time=None,
                )
                with pytest.raises(C1ArchiveError) as exc:
                    publish_c1_archive(
                        repo=repo,
                        source_commit=source,
                        manifest_path=manifest_path,
                        archive_id="c1-conflict-noret-01",
                        disposition_ref=TEST_DISPOSITION_REF,
                        store=store,
                        expected_store_id=TEST_STORE_ID,
                        cipher=cipher,
                        signer=signer,
                        min_retention_seconds=TEST_MIN_RETENTION,
                        expected_kms_key_prefix=TEST_KMS_PREFIX,
                    )
                assert exc.value.code == C1ArchiveErrorCode.ARCHIVE_CONFLICT

                # KMS suffix-bypass / short retention tested across manifest, bundle, AND receipt
                fake.default_retention_expiration_time = TEST_RETENTION_EXPIRES
                for bad_id, target_key, is_kms in (
                    ("c1-badkms-m-0001", c1_manifest_object_key("c1-badkms-m-0001"), True),
                    ("c1-badkms-b-0001", c1_bundle_object_key("c1-badkms-b-0001"), True),
                    ("c1-badkms-r-0001", c1_receipt_object_key("c1-badkms-r-0001"), True),
                    ("c1-shortret-m-01", c1_manifest_object_key("c1-shortret-m-01"), False),
                    ("c1-shortret-b-01", c1_bundle_object_key("c1-shortret-b-01"), False),
                    ("c1-shortret-r-01", c1_receipt_object_key("c1-shortret-r-01"), False),
                ):
                    if is_kms:
                        fake.override_kms[target_key] = f"{TEST_KMS_PREFIX}-evil/cryptoKeyVersions/1"
                    else:
                        fake.override_retention[target_key] = TEST_RETENTION_SHORT
                    with pytest.raises(C1ArchiveError) as exc:
                        publish_c1_archive(
                            repo=repo,
                            source_commit=source,
                            manifest_path=manifest_path,
                            archive_id=bad_id,
                            disposition_ref=TEST_DISPOSITION_REF,
                            store=store,
                            expected_store_id=TEST_STORE_ID,
                            cipher=cipher,
                            signer=signer,
                            min_retention_seconds=TEST_MIN_RETENTION,
                            expected_kms_key_prefix=TEST_KMS_PREFIX,
                        )
                    assert exc.value.code == C1ArchiveErrorCode.GOVERNANCE_VIOLATION

                # AmbiguousWriteError (drop before commit) MUST fail closed with ARCHIVE_AMBIGUOUS_UNCONFIRMED
                drop_id = "c1-drop-unconf-01"
                fake.finalize_commit_before_drop = False
                fake.finalize_drop_keys = {c1_manifest_object_key(drop_id)}
                with pytest.raises(C1ArchiveError) as exc:
                    publish_c1_archive(
                        repo=repo,
                        source_commit=source,
                        manifest_path=manifest_path,
                        archive_id=drop_id,
                        disposition_ref=TEST_DISPOSITION_REF,
                        store=store,
                        expected_store_id=TEST_STORE_ID,
                        cipher=cipher,
                        signer=signer,
                        min_retention_seconds=TEST_MIN_RETENTION,
                        expected_kms_key_prefix=TEST_KMS_PREFIX,
                    )
                assert exc.value.code == C1ArchiveErrorCode.ARCHIVE_AMBIGUOUS_UNCONFIRMED

                # AmbiguousWriteError (commit before drop) recovered on ALL 3 objects
                amb_id = "c1-ambig-0001"
                fake.finalize_commit_before_drop = True
                fake.finalize_drop_keys = {
                    c1_manifest_object_key(amb_id),
                    c1_bundle_object_key(amb_id),
                    c1_receipt_object_key(amb_id),
                }
                pub = publish_c1_archive(
                    repo=repo,
                    source_commit=source,
                    manifest_path=manifest_path,
                    archive_id=amb_id,
                    disposition_ref=TEST_DISPOSITION_REF,
                    store=store,
                    expected_store_id=TEST_STORE_ID,
                    cipher=cipher,
                    signer=signer,
                    min_retention_seconds=TEST_MIN_RETENTION,
                    expected_kms_key_prefix=TEST_KMS_PREFIX,
                )
                assert pub.hold is True
                assert pub.file_count == 59
                assert pub.receipt_bytes <= 65_536

                # Receipt must contain ZERO plaintext member filenames (pre-computed boolean)
                raw_rcpt = fake.objects[(TEST_ARCHIVE_BUCKET, pub.receipt_key)].data
                rcpt_doc = json.loads(raw_rcpt.decode("utf-8"))
                assert rcpt_doc["schema"] == C1_ARCHIVE_ENVELOPE_SCHEMA
                assert rcpt_doc["payload"]["schema"] == C1_ARCHIVE_RECEIPT_SCHEMA
                leaked = (
                    SCRIPT_PATH.encode("utf-8") in raw_rcpt
                    or b"doc_00 sample.txt" in raw_rcpt
                    or "ข้อมูลย่อย".encode("utf-8") in raw_rcpt
                )
                assert not leaked
                assert ed_priv.exists()
            finally:
                _kill_gpg_home(gpg_home)
    finally:
        shutil.rmtree(manifest_path.parent, ignore_errors=True)


def test_s4e_reconstruct_adversarial_verify(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """T5 (R3, R6): receipt auth, retention/KMS drift, signed 58-file/redacted archive rejected, out_dir empty."""
    sentinel = tmp_path / "never-exec"
    repo, source, _, manifest_path = _make_synthetic_59_repo(tmp_path, monkeypatch, canary_sentinel=sentinel)
    try:
        with short_priv_dir("mbs4e5-") as kdir, GovernanceFakeGcs(expected_bearer="loopback-bearer-s4e") as fake, _private_out_dir() as out_dir:
            cipher, gpg_home, signer, verifier, _, _ = _make_cipher_and_keys(kdir)
            store = _store_for(fake)
            try:
                pub = publish_c1_archive(
                    repo=repo,
                    source_commit=source,
                    manifest_path=manifest_path,
                    archive_id=TEST_ARCHIVE_ID,
                    disposition_ref=TEST_DISPOSITION_REF,
                    store=store,
                    expected_store_id=TEST_STORE_ID,
                    cipher=cipher,
                    signer=signer,
                    min_retention_seconds=TEST_MIN_RETENTION,
                    expected_kms_key_prefix=TEST_KMS_PREFIX,
                )

                # Wrong receipt generation (404 from GCS for absent pinned generation)
                with pytest.raises(C1ArchiveError) as exc:
                    verify_and_reconstruct_c1_archive(
                        archive_id=TEST_ARCHIVE_ID,
                        store=store,
                        expected_store_id=TEST_STORE_ID,
                        cipher=cipher,
                        recovery_homedir_source=gpg_home,
                        verifier=verifier,
                        out_dir=out_dir,
                        min_retention_seconds=TEST_MIN_RETENTION,
                        expected_receipt_generation="999999",
                        expected_kms_key_prefix=TEST_KMS_PREFIX,
                    )
                assert exc.value.code == C1ArchiveErrorCode.OBJECT_MISSING
                assert os.listdir(out_dir) == []

                # Spoofed generation header mismatch
                fake.spoof_get_generation[pub.receipt_key] = "888888"
                with pytest.raises(C1ArchiveError) as exc:
                    verify_and_reconstruct_c1_archive(
                        archive_id=TEST_ARCHIVE_ID,
                        store=store,
                        expected_store_id=TEST_STORE_ID,
                        cipher=cipher,
                        recovery_homedir_source=gpg_home,
                        verifier=verifier,
                        out_dir=out_dir,
                        min_retention_seconds=TEST_MIN_RETENTION,
                        expected_receipt_generation=pub.receipt_generation,
                        expected_kms_key_prefix=TEST_KMS_PREFIX,
                    )
                assert exc.value.code == C1ArchiveErrorCode.GENERATION_MISMATCH
                assert os.listdir(out_dir) == []
                fake.spoof_get_generation.pop(pub.receipt_key, None)

                # Wrong verifier key
                _, other_pub = _gen_ed25519_keypair(kdir / "v2" if False else (kdir.joinpath("v2").mkdir(mode=0o700) or kdir / "v2"))
                bad_verifier = OpenSSLEd25519Verifier({(ED25519_SIGNING_ALGORITHM, "s4e-key-1"): other_pub})
                with pytest.raises(C1ArchiveError) as exc:
                    verify_and_reconstruct_c1_archive(
                        archive_id=TEST_ARCHIVE_ID,
                        store=store,
                        expected_store_id=TEST_STORE_ID,
                        cipher=cipher,
                        recovery_homedir_source=gpg_home,
                        verifier=bad_verifier,
                        out_dir=out_dir,
                        min_retention_seconds=TEST_MIN_RETENTION,
                        expected_kms_key_prefix=TEST_KMS_PREFIX,
                    )
                assert exc.value.code == C1ArchiveErrorCode.RECEIPT_AUTH_FAILED
                assert os.listdir(out_dir) == []

                # Shortened retention on bundle post-publish rejected
                b_obj = fake.objects[(TEST_ARCHIVE_BUCKET, pub.bundle_key)]
                orig_ret = b_obj.retention_expiration_time
                b_obj.retention_expiration_time = TEST_RETENTION_SHORT
                with pytest.raises(C1ArchiveError) as exc:
                    verify_and_reconstruct_c1_archive(
                        archive_id=TEST_ARCHIVE_ID,
                        store=store,
                        expected_store_id=TEST_STORE_ID,
                        cipher=cipher,
                        recovery_homedir_source=gpg_home,
                        verifier=verifier,
                        out_dir=out_dir,
                        min_retention_seconds=TEST_MIN_RETENTION,
                        expected_kms_key_prefix=TEST_KMS_PREFIX,
                    )
                assert exc.value.code == C1ArchiveErrorCode.GOVERNANCE_VIOLATION
                assert os.listdir(out_dir) == []
                b_obj.retention_expiration_time = orig_ret

                # Mixed None (receipt) vs CMEK (manifest/bundle) with expected_kms_key_prefix=None rejected
                nocmek_cfg = GcsStoreConfig(
                    bucket=TEST_ARCHIVE_BUCKET,
                    api_base_url=fake.base_url,
                    allow_insecure_loopback_http=True,
                    require_object_retention=True,
                    min_retention_seconds=TEST_MIN_RETENTION,
                )
                nocmek_store = GcsObjectStore(nocmek_cfg, token_provider=StaticTokenProvider("loopback-bearer-s4e"))
                r_obj = fake.objects[(TEST_ARCHIVE_BUCKET, pub.receipt_key)]
                orig_r_kms = r_obj.kms_key_name
                r_obj.kms_key_name = None
                with pytest.raises(C1ArchiveError) as exc:
                    verify_and_reconstruct_c1_archive(
                        archive_id=TEST_ARCHIVE_ID,
                        store=nocmek_store,
                        expected_store_id=TEST_STORE_ID,
                        cipher=cipher,
                        recovery_homedir_source=gpg_home,
                        verifier=verifier,
                        out_dir=out_dir,
                        min_retention_seconds=TEST_MIN_RETENTION,
                        expected_kms_key_prefix=None,
                    )
                assert exc.value.code == C1ArchiveErrorCode.GOVERNANCE_VIOLATION
                assert os.listdir(out_dir) == []
                r_obj.kms_key_name = f"{TEST_KMS_PREFIX}"  # missing /cryptoKeyVersions/<N>
                with pytest.raises(C1ArchiveError) as exc:
                    verify_and_reconstruct_c1_archive(
                        archive_id=TEST_ARCHIVE_ID,
                        store=nocmek_store,
                        expected_store_id=TEST_STORE_ID,
                        cipher=cipher,
                        recovery_homedir_source=gpg_home,
                        verifier=verifier,
                        out_dir=out_dir,
                        min_retention_seconds=TEST_MIN_RETENTION,
                        expected_kms_key_prefix=None,
                    )
                assert exc.value.code == C1ArchiveErrorCode.GOVERNANCE_VIOLATION
                assert os.listdir(out_dir) == []
                r_obj.kms_key_name = orig_r_kms

                # Oversized declared plaintext_bytes rejected BEFORE downloading bundle alt=media
                req_mark = len(fake.requests)
                with pytest.raises(C1ArchiveError) as exc:
                    verify_and_reconstruct_c1_archive(
                        archive_id=TEST_ARCHIVE_ID,
                        store=store,
                        expected_store_id=TEST_STORE_ID,
                        cipher=cipher,
                        recovery_homedir_source=gpg_home,
                        verifier=verifier,
                        out_dir=out_dir,
                        min_retention_seconds=TEST_MIN_RETENTION,
                        expected_kms_key_prefix=TEST_KMS_PREFIX,
                        max_archive_bytes=200_000,
                    )
                assert exc.value.code == C1ArchiveErrorCode.INTEGRITY_MISMATCH
                assert not any(
                    m == "GET" and f"{pub.bundle_key}?alt=media" in p for m, p in fake.requests[req_mark:]
                )
                assert os.listdir(out_dir) == []

                # Tampered ciphertext rejected BEFORE decryption
                fake.tamper_get_byte.add(pub.bundle_key)
                with pytest.raises(C1ArchiveError) as exc:
                    verify_and_reconstruct_c1_archive(
                        archive_id=TEST_ARCHIVE_ID,
                        store=store,
                        expected_store_id=TEST_STORE_ID,
                        cipher=cipher,
                        recovery_homedir_source=gpg_home,
                        verifier=verifier,
                        out_dir=out_dir,
                        min_retention_seconds=TEST_MIN_RETENTION,
                        expected_kms_key_prefix=TEST_KMS_PREFIX,
                    )
                assert exc.value.code == C1ArchiveErrorCode.INTEGRITY_MISMATCH
                assert os.listdir(out_dir) == []
                fake.tamper_get_byte.discard(pub.bundle_key)

                # Signed 58-file (missing sidecar) archive MUST be rejected by c1_inventory hold invariants
                real_manifest_doc = json.loads(manifest_path.read_text(encoding="utf-8"))
                reduced_files = [f for f in real_manifest_doc["files"] if f["path"] != "Waterlevel__update71025/sub dir/item 0.dat"]
                assert len(reduced_files) == 58
                reduced_doc = dict(real_manifest_doc, file_count=58, files=reduced_files, total_bytes=sum(f["bytes"] for f in reduced_files))
                reduced_manifest = encode_canonical_json(reduced_doc)
                reduced_entries = [(f["path"], f["mode"], b"x" * f["bytes"]) for f in reduced_files]
                reduced_bundle = encode_c1_bundle(source, reduced_entries)
                bad_id = "c1-signed58-0001"
                mk, bk, rk = c1_manifest_object_key(bad_id), c1_bundle_object_key(bad_id), c1_receipt_object_key(bad_id)
                m_gov, m_cb, m_cs = c1a._encrypt_stream_to_store(
                    store=store, key=mk, cipher=cipher, chunk_iter=iter([reduced_manifest]),
                    min_retention_seconds=TEST_MIN_RETENTION, expected_kms_key_prefix=TEST_KMS_PREFIX,
                    max_ciphertext_bytes=DEFAULT_MAX_ARCHIVE_BYTES,
                )
                b_gov, b_cb, b_cs = c1a._encrypt_stream_to_store(
                    store=store, key=bk, cipher=cipher, chunk_iter=iter([reduced_bundle]),
                    min_retention_seconds=TEST_MIN_RETENTION, expected_kms_key_prefix=TEST_KMS_PREFIX,
                    max_ciphertext_bytes=DEFAULT_MAX_ARCHIVE_BYTES,
                )
                mg, bg = m_gov.generation, b_gov.generation
                payload58: dict[str, Any] = {
                    "schema": C1_ARCHIVE_RECEIPT_SCHEMA,
                    "archive_id": bad_id,
                    "store_id": TEST_STORE_ID,
                    "source_commit": source,
                    "head_commit": source,
                    "file_count": 58,
                    "total_bytes": reduced_doc["total_bytes"],
                    "hold": True,
                    "disposition_ref": TEST_DISPOSITION_REF,
                    "manifest_schema": "munbon.c1.local/v1",
                    "bundle_format": C1_BUNDLE_FORMAT,
                    "encryption_format": cipher.encryption_format,
                    "encryption_recipient_id": cipher.encryption_recipient_id,
                    "signing_algorithm": signer.algorithm,
                    "signing_key_id": signer.key_id,
                    "created_at": TEST_TIME_CREATED,
                    "manifest_object": {
                        "object_key": mk, "generation": mg, "ciphertext_bytes": m_cb, "ciphertext_sha256": m_cs,
                        "plaintext_bytes": len(reduced_manifest), "plaintext_sha256": hashlib.sha256(reduced_manifest).hexdigest(),
                        "kms_key_name": m_gov.kms_key_name, "time_created": m_gov.time_created,
                        "retention_expiration_time": m_gov.retention_expiration_time,
                        "retention_duration_seconds": m_gov.retention_duration_seconds,
                    },
                    "bundle_object": {
                        "object_key": bk, "generation": bg, "ciphertext_bytes": b_cb, "ciphertext_sha256": b_cs,
                        "plaintext_bytes": len(reduced_bundle), "plaintext_sha256": hashlib.sha256(reduced_bundle).hexdigest(),
                        "kms_key_name": b_gov.kms_key_name, "time_created": b_gov.time_created,
                        "retention_expiration_time": b_gov.retention_expiration_time,
                        "retention_duration_seconds": b_gov.retention_duration_seconds,
                    },
                }
                sig = signer.sign(C1_ARCHIVE_SIGNING_DOMAIN + encode_canonical_json(payload58))
                env58 = encode_canonical_json({"schema": C1_ARCHIVE_ENVELOPE_SCHEMA, "payload": payload58, "auth": {"signature": sig}})
                fake.put_raw_object(TEST_ARCHIVE_BUCKET, rk, env58)
                with pytest.raises(C1ArchiveError) as exc:
                    verify_and_reconstruct_c1_archive(
                        archive_id=bad_id,
                        store=store,
                        expected_store_id=TEST_STORE_ID,
                        cipher=cipher,
                        recovery_homedir_source=gpg_home,
                        verifier=verifier,
                        out_dir=out_dir,
                        min_retention_seconds=TEST_MIN_RETENTION,
                        expected_kms_key_prefix=TEST_KMS_PREFIX,
                    )
                assert exc.value.code == C1ArchiveErrorCode.INVENTORY_MISMATCH
                assert os.listdir(out_dir) == []
            finally:
                _kill_gpg_home(gpg_home)
    finally:
        shutil.rmtree(manifest_path.parent, ignore_errors=True)


def test_s4e_reconstruct_filesystem_and_rollback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """T6 (R7): hostile umask(0o177), exact 0o700/0o600, non-exec canary, Git disjointness, rollback."""
    sentinel = tmp_path / "never-exec"
    repo, source, expected, manifest_path = _make_synthetic_59_repo(tmp_path, monkeypatch, canary_sentinel=sentinel)
    try:
        with short_priv_dir("mbs4e6-") as kdir, GovernanceFakeGcs(expected_bearer="loopback-bearer-s4e") as fake, _private_out_dir() as out_dir:
            cipher, gpg_home, signer, verifier, _, _ = _make_cipher_and_keys(kdir)
            store = _store_for(fake)
            try:
                pub = publish_c1_archive(
                    repo=repo,
                    source_commit=source,
                    manifest_path=manifest_path,
                    archive_id=TEST_ARCHIVE_ID,
                    disposition_ref=TEST_DISPOSITION_REF,
                    store=store,
                    expected_store_id=TEST_STORE_ID,
                    cipher=cipher,
                    signer=signer,
                    min_retention_seconds=TEST_MIN_RETENTION,
                    expected_kms_key_prefix=TEST_KMS_PREFIX,
                )

                # Hostile umask(0o177) end-to-end (gpg itself needs owner-rw to create its socket)
                old_umask = os.umask(0o177)
                try:
                    ver = verify_and_reconstruct_c1_archive(
                        archive_id=TEST_ARCHIVE_ID,
                        store=store,
                        expected_store_id=TEST_STORE_ID,
                        cipher=cipher,
                        recovery_homedir_source=gpg_home,
                        verifier=verifier,
                        out_dir=out_dir,
                        min_retention_seconds=TEST_MIN_RETENTION,
                        expected_kms_key_prefix=TEST_KMS_PREFIX,
                    )
                finally:
                    os.umask(old_umask)

                # On platforms with dir_fd + follow_symlinks=False fchmodat (Darwin/BSD), even umask(0o777) succeeds.
                if os.chmod in os.supports_follow_symlinks and os.chmod in os.supports_dir_fd:
                    with _private_out_dir() as u777_dir:
                        b_entries_777 = [
                            (k, v[0], v[1], hashlib.sha256(v[1]).hexdigest())
                            for k, v in sorted(expected.items(), key=lambda kv: kv[0].encode("utf-8"))
                        ]
                        old_umask = os.umask(0o777)
                        try:
                            c1a._materialize_and_audit_out_dir(
                                u777_dir,
                                source_commit=source,
                                expected_manifest_bytes=manifest_path.read_bytes(),
                                entries=b_entries_777,
                            )
                        finally:
                            os.umask(old_umask)
                        assert stat.S_IMODE(os.lstat(u777_dir / SCRIPT_PATH).st_mode) == 0o700
                        assert stat.S_IMODE(os.lstat(u777_dir / "doc_00 sample.txt").st_mode) == 0o600
                        assert stat.S_IMODE(os.lstat(u777_dir / "csv_exports").st_mode) == 0o700
                assert ver.file_count == 59 and ver.hold is True and ver.receipt_generation == pub.receipt_generation
                assert not sentinel.exists()

                seen: dict[str, tuple[str, bytes]] = {}
                for root_s, dnames, fnames in os.walk(out_dir):
                    rpath = Path(root_s)
                    assert stat.S_IMODE(os.lstat(rpath).st_mode) == 0o700
                    for d in dnames:
                        assert stat.S_IMODE(os.lstat(rpath / d).st_mode) == 0o700
                    for f in fnames:
                        fp = rpath / f
                        st = os.lstat(fp)
                        assert stat.S_ISREG(st.st_mode) and st.st_nlink == 1
                        rel = fp.relative_to(out_dir).as_posix()
                        if rel == SCRIPT_PATH:
                            assert stat.S_IMODE(st.st_mode) == 0o700
                            seen[rel] = ("100755", fp.read_bytes())
                        else:
                            assert stat.S_IMODE(st.st_mode) == 0o600
                            seen[rel] = ("100644", fp.read_bytes())
                assert seen == expected

                # Reject non-empty out_dir without touching existing contents
                with pytest.raises(C1ArchiveError) as exc:
                    c1a._materialize_and_audit_out_dir(
                        out_dir,
                        source_commit=source,
                        expected_manifest_bytes=manifest_path.read_bytes(),
                        entries=[],
                    )
                assert exc.value.code == C1ArchiveErrorCode.UNSAFE_PATH
                assert len(seen) == 59

                # Reject out_dir inside linked worktree metadata (HEAD + commondir)
                wt_meta = tmp_path / "wtmeta" / "sub"
                wt_meta.mkdir(parents=True)
                os.chmod(wt_meta, 0o700)
                (wt_meta.parent / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
                (wt_meta.parent / "commondir").write_text("../..\n", encoding="utf-8")
                with pytest.raises(C1ArchiveError) as exc:
                    c1a._materialize_and_audit_out_dir(
                        wt_meta,
                        source_commit=source,
                        expected_manifest_bytes=manifest_path.read_bytes(),
                        entries=[],
                    )
                assert exc.value.code == C1ArchiveErrorCode.UNSAFE_PATH

                # flock contention on out_dir rejected with UNSAFE_PATH
                with _private_out_dir() as locked_dir:
                    lock_fd = os.open(locked_dir, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        with pytest.raises(C1ArchiveError) as exc:
                            c1a._materialize_and_audit_out_dir(
                                locked_dir,
                                source_commit=source,
                                expected_manifest_bytes=manifest_path.read_bytes(),
                                entries=[],
                            )
                        assert exc.value.code == C1ArchiveErrorCode.UNSAFE_PATH
                    finally:
                        os.close(lock_fd)

                # Reject non-0o700 out_dir and symlink out_dir
                with _private_out_dir() as loose:
                    os.chmod(loose, 0o755)
                    with pytest.raises(C1ArchiveError) as exc:
                        c1a._materialize_and_audit_out_dir(
                            loose,
                            source_commit=source,
                            expected_manifest_bytes=manifest_path.read_bytes(),
                            entries=[],
                        )
                    assert exc.value.code == C1ArchiveErrorCode.UNSAFE_PATH

                sym = TEMP_PARENT / f"munbon-c1-sym.{secrets.token_hex(4)}"
                with _private_out_dir() as target:
                    os.symlink(target, sym)
                    try:
                        with pytest.raises(C1ArchiveError) as exc:
                            c1a._materialize_and_audit_out_dir(
                                sym,
                                source_commit=source,
                                expected_manifest_bytes=manifest_path.read_bytes(),
                                entries=[],
                            )
                        assert exc.value.code == C1ArchiveErrorCode.UNSAFE_PATH
                    finally:
                        sym.unlink()

                # Mid-extraction failure rolls back all created files/dirs cleanly
                with _private_out_dir() as rb_dir:
                    orig_write = os.write
                    calls = 0

                    def _fail_later(fd: int, data: bytes) -> int:
                        nonlocal calls
                        calls += 1
                        if calls >= 5:
                            raise OSError("simulated disk full")
                        return orig_write(fd, data)

                    bundle_entries = [(k, v[0], v[1], hashlib.sha256(v[1]).hexdigest()) for k, v in sorted(expected.items(), key=lambda kv: kv[0].encode("utf-8"))]
                    monkeypatch.setattr(os, "write", _fail_later)
                    with pytest.raises(C1ArchiveError) as exc:
                        c1a._materialize_and_audit_out_dir(
                            rb_dir,
                            source_commit=source,
                            expected_manifest_bytes=manifest_path.read_bytes(),
                            entries=bundle_entries,
                        )
                    monkeypatch.setattr(os, "write", orig_write)
                    assert exc.value.code == C1ArchiveErrorCode.RECONSTRUCTION_FAILED
                    assert os.listdir(rb_dir) == []
            finally:
                _kill_gpg_home(gpg_home)
    finally:
        shutil.rmtree(manifest_path.parent, ignore_errors=True)


def _clean_stderr_text(stderr: str) -> str:
    return "\n".join(
        line
        for line in stderr.splitlines()
        if "RuntimeWarning: 'tools.dev.w1_s4.c1_archive' found in sys.modules" not in line
    )


def test_s4e_cli_and_config_security(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """T7 (R9, R10): disjoint CLI configs, zero digests/filenames in stdout/stderr, closed stdout exit 4."""
    sentinel = tmp_path / "never-exec"
    repo, source, _, manifest_path = _make_synthetic_59_repo(tmp_path, monkeypatch, canary_sentinel=sentinel)
    try:
        # Help exits 0
        h = subprocess.run(
            [sys.executable, "-B", "-m", "tools.dev.w1_s4.c1_archive", "--help"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert h.returncode == 0 and "archive" in h.stdout and "reconstruct" in h.stdout

        with short_priv_dir("mbs4e7-") as kdir, GovernanceFakeGcs(expected_bearer="loopback-bearer-s4e") as fake, _private_out_dir() as out_dir:
            cipher, gpg_home, _, _, ed_priv, ed_pub = _make_cipher_and_keys(kdir)
            try:
                arch_cfg = kdir / "archive.json"
                arch_cfg.write_text(
                    json.dumps(
                        {
                            "gcs": {
                                "bucket": TEST_ARCHIVE_BUCKET,
                                "api_base_url": fake.base_url,
                                "allow_insecure_loopback_http": True,
                                "expected_store_id": TEST_STORE_ID,
                                _TOK_CFG_KEY: _AUTH_ENV_KEY,
                                "expected_kms_key_prefix": TEST_KMS_PREFIX,
                                "require_object_retention": True,
                                "min_retention_seconds": TEST_MIN_RETENTION,
                            },
                            "gpg": {
                                "recipient_pubkey_path": str(cipher.recipient_pubkey_path),
                                "expected_recipient_id": cipher.expected_recipient_id,
                            },
                            "signer": {
                                "key_id": "s4e-key-1",
                                "private_key_path": str(ed_priv),
                            },
                        }
                    ),
                    encoding="utf-8",
                )
                os.chmod(arch_cfg, 0o600)

                recon_cfg = kdir / "reconstruct.json"
                recon_cfg.write_text(
                    json.dumps(
                        {
                            "gcs": {
                                "bucket": TEST_ARCHIVE_BUCKET,
                                "api_base_url": fake.base_url,
                                "allow_insecure_loopback_http": True,
                                "expected_store_id": TEST_STORE_ID,
                                _TOK_CFG_KEY: _AUTH_ENV_KEY,
                                "expected_kms_key_prefix": TEST_KMS_PREFIX,
                                "require_object_retention": True,
                                "min_retention_seconds": TEST_MIN_RETENTION,
                            },
                            "gpg": {
                                "recipient_pubkey_path": str(cipher.recipient_pubkey_path),
                                "expected_recipient_id": cipher.expected_recipient_id,
                                "recovery_homedir_source": str(gpg_home),
                            },
                            "verifier": {
                                "allowed_keys": [{"key_id": "s4e-key-1", "public_key_path": str(ed_pub)}],
                            },
                        }
                    ),
                    encoding="utf-8",
                )
                os.chmod(recon_cfg, 0o600)

                env = os.environ.copy()
                env[_AUTH_ENV_KEY] = "loopback-bearer-s4e"
                # Subprocess runs unmodified c1_inventory; synthetic repo uses monkeypatched values via direct main?
                # Test CLI config validation failures via subprocess first.
                base_arch = json.loads(arch_cfg.read_text())
                gcs_no_kms = {k: v for k, v in base_arch["gcs"].items() if k != "expected_kms_key_prefix"}
                gcs_no_tok = {k: v for k, v in base_arch["gcs"].items() if k != _TOK_CFG_KEY}
                for bad_doc in (
                    {**base_arch, "extra": 1},
                    {**base_arch, "gcs": {**base_arch["gcs"], "require_object_retention": False}},
                    {**base_arch, "gcs": gcs_no_kms},
                    {**base_arch, "gcs": {**base_arch["gcs"], "expected_kms_key_prefix": None}},
                    {**base_arch, "gcs": {**base_arch["gcs"], "allow_insecure_loopback_http": "false"}},
                    {**base_arch, "gcs": {**base_arch["gcs"], "prefix": None}},
                    {**base_arch, "gcs": {**base_arch["gcs"], "upload_chunk_bytes": 262144.5}},
                    {**base_arch, "gcs": {**base_arch["gcs"], "timeout_seconds": True}},
                    {**base_arch, "gcs": {**gcs_no_tok, "auth": {"mode": "gcloud_impersonation", "service_account_email": "bad"}}},
                    {**base_arch, "gcs": {**gcs_no_tok, "auth": {"mode": "gce_metadata", "allow_loopback_http": "false"}}},
                    {**base_arch, "gcs": {**gcs_no_tok, "auth": {"mode": "gce_metadata", "timeout_seconds": None}}},
                    {**base_arch, "gpg": {**base_arch["gpg"], "recovery_homedir_source": str(gpg_home)}},
                    {**base_arch, _PW_CFG_KEY: "inline-bad"},
                ):
                    bc = kdir / "bad.json"
                    bc.write_text(json.dumps(bad_doc), encoding="utf-8")
                    os.chmod(bc, 0o600)
                    r = subprocess.run(
                        [
                            sys.executable, "-B", "-m", "tools.dev.w1_s4.c1_archive", "archive",
                            "--config", str(bc), "--repo", str(repo), "--source", source,
                            "--manifest", str(manifest_path), "--archive-id", TEST_ARCHIVE_ID,
                            "--disposition-ref", TEST_DISPOSITION_REF,
                        ],
                        cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=15, check=False,
                    )
                    assert r.returncode == 2
                    assert _clean_stderr_text(r.stderr) == ""
                    err_doc = json.loads(r.stdout)
                    assert err_doc["hold"] is True and err_doc["code"] == "INVALID_CONFIG"

                # Happy-path archive via in-process main (so monkeypatched synthetic c1_inventory applies)
                import io

                buf = io.StringIO()
                monkeypatch.setenv(_AUTH_ENV_KEY, "loopback-bearer-s4e")
                monkeypatch.setattr(sys, "stdout", buf)
                rc = c1a.main(
                    [
                        "archive",
                        "--config", str(arch_cfg),
                        "--repo", str(repo),
                        "--source", source,
                        "--manifest", str(manifest_path),
                        "--archive-id", TEST_ARCHIVE_ID,
                        "--disposition-ref", TEST_DISPOSITION_REF,
                    ]
                )
                assert rc == 0
                out_raw = buf.getvalue()
                assert out_raw.endswith("\n") and out_raw.count("\n") == 1
                doc = json.loads(out_raw)
                assert set(doc.keys()) == {"archive_id", "bytes", "files", "hold", "receipt_generation", "status"}
                assert doc["status"] == "C1_ARCHIVED" and doc["hold"] is True and doc["files"] == 59
                # ZERO digests or member filenames in CLI output
                assert _SHA256_RE.search(out_raw) is None
                leaked = SCRIPT_PATH in out_raw or "doc_00 sample.txt" in out_raw
                assert not leaked

                # Reject signer inside reconstruct config via subprocess
                bad_recon = kdir / "bad_recon.json"
                bad_recon_doc = json.loads(recon_cfg.read_text())
                bad_recon_doc["signer"] = {"key_id": "x", "private_key_path": str(ed_priv)}
                bad_recon.write_text(json.dumps(bad_recon_doc), encoding="utf-8")
                os.chmod(bad_recon, 0o600)
                rr_bad = subprocess.run(
                    [
                        sys.executable, "-B", "-m", "tools.dev.w1_s4.c1_archive", "reconstruct",
                        "--config", str(bad_recon), "--archive-id", TEST_ARCHIVE_ID, "--out-dir", str(out_dir),
                    ],
                    cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=15, check=False,
                )
                assert rr_bad.returncode == 2 and _clean_stderr_text(rr_bad.stderr) == ""

                # Happy-path reconstruct via in-process main
                buf2 = io.StringIO()
                monkeypatch.setattr(sys, "stdout", buf2)
                rc2 = c1a.main(
                    [
                        "reconstruct",
                        "--config", str(recon_cfg),
                        "--archive-id", TEST_ARCHIVE_ID,
                        "--out-dir", str(out_dir),
                        "--expected-receipt-generation", doc["receipt_generation"],
                    ]
                )
                assert rc2 == 0
                out2 = buf2.getvalue()
                doc2 = json.loads(out2)
                assert set(doc2.keys()) == {"archive_id", "bytes", "files", "hold", "receipt_generation", "status"}
                assert doc2["status"] == "C1_RECONSTRUCTED" and doc2["hold"] is True and doc2["files"] == 59
                assert _SHA256_RE.search(out2) is None

                # Closed stdout returns exit 4 without stderr traceback
                monkeypatch.setattr(sys, "stdout", None)
                assert c1a.main(["--help"]) == 4
            finally:
                _kill_gpg_home(gpg_home)
    finally:
        shutil.rmtree(manifest_path.parent, ignore_errors=True)


def test_s4e_static_security_and_runbook() -> None:
    """T8 (R9, R10): runbook completeness & _classify_blob total == 0 across F1-F4."""
    assert RUNBOOK_PATH.is_file(), "Missing docs/operations/W1_S4E_C1_ARCHIVE.md"
    text = RUNBOOK_PATH.read_text(encoding="utf-8")
    for required in (
        "tools.dev.w1_s4.c1_archive",
        "W1_S4E_RUN_REAL_C1_REPLAY=1",
        "SIGCHLD",
        "--no-lazy-fetch",
        "W1-S4e-2",
        "15",
        "59",
        "25,657,354",
        "test_repo_hygiene_manifest.py",
        "MBC1AR01",
    ):
        assert required in text

    scanner_path = REPO_ROOT / "tools/security/scan_tracked_secrets.py"
    mod_name = "scan_tracked_secrets_s4e"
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
        REPO_ROOT / "tools/dev/w1_s4/c1_archive.py",
        REPO_ROOT / "tools/dev/w1_s4/__init__.py",
        REPO_ROOT / "tests/dev/test_w1_s4e_c1_archive.py",
        RUNBOOK_PATH,
    ]
    total = 0
    for p in targets:
        findings = mod._classify_blob(str(p.relative_to(REPO_ROOT)), p.read_bytes(), policy, frozenset())
        total += len(findings)
    assert total == 0


def test_s4e_real_59_file_replay() -> None:
    """T9 (R8): Full-history 59-file (25,657,354 B) replay when W1_S4E_RUN_REAL_C1_REPLAY=1."""
    if os.environ.get("W1_S4E_RUN_REAL_C1_REPLAY") != "1":
        # Safe in shallow CI and after future C1 deletion PR (0 skipped).
        c1_mod = _load_c1_mod()
        assert c1_mod._SOURCE == REAL_C1_SOURCE
        assert RUNBOOK_PATH.is_file()
        assert REAL_C1_SOURCE in RUNBOOK_PATH.read_text(encoding="utf-8")
        return

    status_before = _git_oracle(REPO_ROOT, "status", "--porcelain", "-z")
    roots = _real_roots_from_source()
    manifest_raw, expected = _manifest_from_git(REPO_ROOT, REAL_C1_SOURCE, roots)
    ok_counts = len(expected) == REAL_C1_FILES and sum(len(v[1]) for v in expected.values()) == REAL_C1_BYTES
    if not ok_counts:
        pytest.fail("real C1 oracle count mismatch", pytrace=False)

    with (
        _private_manifest_dir() as mdir,
        _private_out_dir() as out_dir,
        short_priv_dir("mbs4e9-") as kdir,
        GovernanceFakeGcs(expected_bearer="loopback-bearer-s4e-real") as fake,
    ):
        cipher, gpg_home, signer, verifier, _, _ = _make_cipher_and_keys(kdir)
        manifest_path = mdir / "c1-manifest.json"
        manifest_path.write_bytes(manifest_raw)
        os.chmod(manifest_path, 0o600)
        cfg = GcsStoreConfig(
            bucket=TEST_ARCHIVE_BUCKET,
            api_base_url=fake.base_url,
            allow_insecure_loopback_http=True,
            expected_kms_key_prefix=TEST_KMS_PREFIX,
            require_object_retention=True,
            min_retention_seconds=TEST_MIN_RETENTION,
        )
        store = GcsObjectStore(cfg, token_provider=StaticTokenProvider("loopback-bearer-s4e-real"))
        try:
            pub = publish_c1_archive(
                repo=REPO_ROOT,
                source_commit=REAL_C1_SOURCE,
                manifest_path=manifest_path,
                archive_id="c1-real-replay-0001",
                disposition_ref="LOCAL-HERMETIC-REPLAY-20261226",
                store=store,
                expected_store_id=TEST_STORE_ID,
                cipher=cipher,
                signer=signer,
                min_retention_seconds=TEST_MIN_RETENTION,
                expected_kms_key_prefix=TEST_KMS_PREFIX,
            )
            ver = verify_and_reconstruct_c1_archive(
                archive_id="c1-real-replay-0001",
                store=store,
                expected_store_id=TEST_STORE_ID,
                cipher=cipher,
                recovery_homedir_source=gpg_home,
                verifier=verifier,
                out_dir=out_dir,
                min_retention_seconds=TEST_MIN_RETENTION,
                expected_receipt_generation=pub.receipt_generation,
                expected_kms_key_prefix=TEST_KMS_PREFIX,
            )

            # Boolean redaction wrapper: never let pytest print real C1 member names or bytes.
            reconstructed_ok = (
                pub.file_count == REAL_C1_FILES
                and pub.total_bytes == REAL_C1_BYTES
                and pub.hold is True
                and ver.file_count == REAL_C1_FILES
                and ver.total_bytes == REAL_C1_BYTES
                and ver.hold is True
            )
            actual_map: dict[str, tuple[str, bytes]] = {}
            for root_s, dnames, fnames in os.walk(out_dir):
                rpath = Path(root_s)
                if stat.S_IMODE(os.lstat(rpath).st_mode) != 0o700:
                    reconstructed_ok = False
                for d in dnames:
                    if stat.S_IMODE(os.lstat(rpath / d).st_mode) != 0o700:
                        reconstructed_ok = False
                for f in fnames:
                    fp = rpath / f
                    st = os.lstat(fp)
                    rel = fp.relative_to(out_dir).as_posix()
                    expected_mode = 0o700 if rel == SCRIPT_PATH else 0o600
                    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or stat.S_IMODE(st.st_mode) != expected_mode:
                        reconstructed_ok = False
                    actual_map[rel] = ("100755" if rel == SCRIPT_PATH else "100644", fp.read_bytes())

            exact_match = set(actual_map.keys()) == set(expected.keys())
            if exact_match:
                for k, (exp_m, exp_b) in expected.items():
                    act_m, act_b = actual_map[k]
                    if act_m != exp_m or act_b != exp_b:
                        exact_match = False
                        break
            raw_rcpt = fake.objects[(TEST_ARCHIVE_BUCKET, pub.receipt_key)].data
            rcpt_clean = all(k.encode("utf-8") not in raw_rcpt for k in expected)
            status_after = _git_oracle(REPO_ROOT, "status", "--porcelain", "-z")
            if not (reconstructed_ok and exact_match and rcpt_clean and status_after == status_before):
                pytest.fail("real C1 archive replay rejected", pytrace=False)
        finally:
            _kill_gpg_home(gpg_home)
