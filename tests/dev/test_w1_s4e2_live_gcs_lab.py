"""Opt-in live non-prod restricted GCS Track C1 archive & 59/59 reconstruction drill (W1-S4e-2)."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from contextlib import contextmanager
import hashlib
import http.client
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import ssl
import stat
import subprocess
import sys
import traceback
from typing import Any
from urllib.parse import quote

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.dev.test_w1_s4c_adapters import (  # noqa: E402
    _gen_ed25519_keypair,
    _gen_gpg_keypair,
)
from tools.dev.w1_s4 import (  # noqa: E402
    DEFAULT_FORBIDDEN_ARCHIVE_STORE_TOKENS,
    ED25519_SIGNING_ALGORITHM,
    MAX_RECEIPT_BYTES,
    C1ArchiveError,
    C1ArchiveErrorCode,
    GcloudImpersonatedTokenProvider,
    GcsObjectStore,
    GcsStoreConfig,
    GpgStreamCipher,
    ObjectAlreadyExistsError,
    OpenSSLEd25519Verifier,
    c1_receipt_object_key,
    validate_archive_store_id,
    validate_disposition_ref,
    verify_and_reconstruct_c1_archive,
)

REAL_C1_SOURCE = "37700d521f841693e420cc3416ab788293053f95"
REAL_C1_FILES = 59
REAL_C1_BYTES = 25_657_354
SCRIPT_PATH = "csv_exports/export_munbon_dev.sh"
_C1_DIRS = (
    "csv_exports",
    "Smartfarm_20251013_V0.4_PM",
    "Waterlevel__update71025",
    "ridmb_parcelland_yieldgistda_vw__xx 2",
    "พิกัด_SV_F_อุปกรณ์วัดความชื้น_2025-10-13 V0.2_PM",
)
DEFAULT_NONPROD_BUCKET = "munbon-c1-archive-nonprod-29216315896"
DEFAULT_NONPROD_PREFIX = "qualification/w1-s4e2"
DEFAULT_NONPROD_KMS_PREFIX = (
    "projects/munbon-backups-nonprod/locations/asia-southeast1"
    "/keyRings/munbon-backups-kr/cryptoKeys/gcs-backups-cmek"
)
DEFAULT_WRITER_SA = "munbon-c1-archive-writer@munbon-backups-nonprod.iam.gserviceaccount.com"
DEFAULT_VERIFIER_SA = "munbon-c1-archive-verifier@munbon-backups-nonprod.iam.gserviceaccount.com"
DEFAULT_DISPOSITION_REF = "SEC-DISP-2026-12-30-APPROVED"
MIN_RETENTION_SECONDS = 2_592_000
TEMP_PARENT = Path("/private/tmp" if sys.platform == "darwin" else "/tmp")
RUNBOOK_PATH = REPO_ROOT / "docs/operations/W1_S4E_C1_ARCHIVE.md"
CODING_LOG_PATH = (
    REPO_ROOT / "coding-logs/2026-12-24-08-45-00 Coding Log (phase-3b-w1-s4-backup-export-archive).md"
)
_MAX_RAW_RESPONSE_BYTES = 65_536
_MAX_MANIFEST_READ_BYTES = 1 * 1024 * 1024
_MAX_RECONSTRUCT_BLOB_BYTES = 16 * 1024 * 1024
_BEARER_PREFIX_TEXT = "ya29."
_SAFE_PREFIX_RE = re.compile(r"^[a-z0-9][a-z0-9/_-]{0,60}[a-z0-9]$")
_ASCII_DIGITS_RE = re.compile(r"^[0-9]+$")
_GEN_DIGITS_RE = re.compile(r"^[0-9]{1,128}$")
_HEX64_STANDALONE_RE = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{64}(?![0-9a-fA-F])")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_IPV4_STRICT_RE = re.compile(r"(?<![0-9.])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![0-9]|\.[0-9])")
_ALLOWED_RUNPY_WARNING_RE = re.compile(
    r"^<frozen runpy>:[0-9]+: RuntimeWarning: 'tools\.dev\.w1_s4\.c1_archive' "
    r"found in sys\.modules after import of package 'tools\.dev\.w1_s4', "
    r"but prior to execution of 'tools\.dev\.w1_s4\.c1_archive'; "
    r"this may result in unpredictable behaviour$"
)
_GENERIC_CRED_RES = (
    re.compile(r"ya29\.[A-Za-z0-9._-]+"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._-]{12,}"),
)
_DIR_OPEN_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
_REG_OPEN_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
_IAM_QUERY_PERMS = (
    "storage.objects.create",
    "storage.objects.get",
    "storage.objects.list",
    "storage.objects.delete",
    "storage.objects.update",
    "storage.objects.restore",
    "storage.objects.overrideUnlockedRetention",
    "storage.buckets.setIamPolicy",
    "storage.buckets.update",
    "storage.buckets.delete",
)
_EXPECTED_WRITER_IAM = frozenset({"storage.objects.create", "storage.objects.get", "storage.objects.list"})
_EXPECTED_VERIFIER_IAM = frozenset({"storage.objects.get", "storage.objects.list"})
_CLI_SUCCESS_KEYS = frozenset({"archive_id", "bytes", "files", "hold", "receipt_generation", "status"})
_CLI_ERROR_KEYS = frozenset({"code", "hold", "status"})
_INVENTORY_CLI_KEYS = frozenset({"bytes", "files", "hold", "status"})
_WRONG_RECEIPT_GEN = "9999999999999999"
_LIVE_ENABLED = os.environ.get("W1_S4E2_RUN_LIVE_GCS_LAB") == "1"


class _Redacted:
    """Wrapper whose repr/str always hide wrapped values from pytest tracebacks and showlocals."""

    __slots__ = ("_value",)

    def __init__(self, value: Any) -> None:
        self._value = value

    def unwrap(self) -> Any:
        return self._value

    def __repr__(self) -> str:
        return "<redacted>"

    def __str__(self) -> str:
        return "<redacted>"


def _validate_live_targets(
    bucket: str,
    base_prefix: str,
    kms_prefix: str,
    writer_sa: str,
    verifier_sa: str,
    disposition_ref: str,
) -> tuple[str, str, str, str, str, str]:
    """Fail closed unless every cloud target and disposition match the approved non-prod allowlist."""
    if bucket != DEFAULT_NONPROD_BUCKET:
        raise ValueError("unexpected non-prod archive bucket")
    if (
        not base_prefix
        or not _SAFE_PREFIX_RE.fullmatch(base_prefix)
        or ".." in base_prefix
        or "//" in base_prefix
        or (base_prefix != DEFAULT_NONPROD_PREFIX and not base_prefix.startswith(f"{DEFAULT_NONPROD_PREFIX}/"))
    ):
        raise ValueError("unexpected non-prod archive prefix")
    if any(tok in base_prefix.lower() for tok in DEFAULT_FORBIDDEN_ARCHIVE_STORE_TOKENS):
        raise ValueError("forbidden token in archive prefix")
    validate_archive_store_id(f"gs://{bucket}/{base_prefix}", expected_store_id=f"gs://{bucket}/{base_prefix}")
    if kms_prefix != DEFAULT_NONPROD_KMS_PREFIX:
        raise ValueError("unexpected non-prod KMS key prefix")
    if writer_sa != DEFAULT_WRITER_SA or verifier_sa != DEFAULT_VERIFIER_SA or writer_sa == verifier_sa:
        raise ValueError("unexpected non-prod archive service account")
    if type(disposition_ref) is not str or disposition_ref != DEFAULT_DISPOSITION_REF:
        raise ValueError("unapproved disposition reference")
    try:
        validated_disp = validate_disposition_ref(disposition_ref)
    except C1ArchiveError:
        raise ValueError("invalid disposition reference") from None
    if validated_disp != DEFAULT_DISPOSITION_REF:
        raise ValueError("unapproved disposition reference")
    return bucket, base_prefix, kms_prefix, writer_sa, verifier_sa, validated_disp


def _live_config() -> tuple[str, str, str, str, str, str]:
    bucket, base_prefix, kms, writer_sa, verifier_sa, disp_ref = _validate_live_targets(
        os.environ.get("W1_S4E2_GCS_BUCKET", DEFAULT_NONPROD_BUCKET),
        os.environ.get("W1_S4E2_GCS_PREFIX", DEFAULT_NONPROD_PREFIX),
        os.environ.get("W1_S4E2_KMS_KEY_PREFIX", DEFAULT_NONPROD_KMS_PREFIX),
        os.environ.get("W1_S4E2_WRITER_SA", DEFAULT_WRITER_SA),
        os.environ.get("W1_S4E2_VERIFIER_SA", DEFAULT_VERIFIER_SA),
        os.environ.get("W1_S4E2_DISPOSITION_REF", DEFAULT_DISPOSITION_REF),
    )
    run_prefix = f"{base_prefix}/q-{secrets.token_hex(6)}"
    validate_archive_store_id(f"gs://{bucket}/{run_prefix}", expected_store_id=f"gs://{bucket}/{run_prefix}")
    return bucket, run_prefix, kms, writer_sa, verifier_sa, disp_ref


def _hardened_git_env() -> dict[str, str]:
    return {
        "PATH": os.defpath + ":/opt/homebrew/bin",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
    }


def _has_pinned_c1_source(repo: Path) -> bool:
    cmd = [
        "git",
        "--no-replace-objects",
        "--literal-pathspecs",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.hooksPath=/dev/null",
        "cat-file",
        "-e",
        f"{REAL_C1_SOURCE}^{{commit}}",
    ]
    try:
        chk = subprocess.run(cmd, cwd=str(repo), env=_hardened_git_env(), capture_output=True, timeout=15, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return chk.returncode == 0


def _require_live_prereqs() -> None:
    for tool in ("gcloud", "gpg", "gpgconf", "openssl", "git"):
        if shutil.which(tool) is None:
            pytest.fail(f"W1_S4E2_RUN_LIVE_GCS_LAB=1 requested but required binary is missing: {tool}")
    if not _has_pinned_c1_source(REPO_ROOT):
        pytest.fail("W1_S4E2_RUN_LIVE_GCS_LAB=1 requested but pinned C1 source commit is missing locally")


def _kill_gpg_home_strict(homedir: Path) -> None:
    if not homedir.exists():
        return
    proc = subprocess.run(
        ["gpgconf", "--homedir", str(homedir), "--kill", "all"],
        check=False,
        capture_output=True,
        timeout=10,
    )
    if proc.returncode != 0:
        raise RuntimeError("gpg-agent teardown failed")


def _safe_kill_gpg_home(gpg_home: Path | None, primary_exc: BaseException | None) -> str | None:
    if gpg_home is None:
        return None
    err_msg: str | None = None
    try:
        _kill_gpg_home_strict(gpg_home)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        err_msg = "gpg-agent teardown failed"
    if err_msg is not None and primary_exc is not None:
        primary_exc.add_note(f"teardown cleanup failure: {err_msg}")
    return err_msg


@contextmanager
def _strict_priv_dir(prefix: str, *, alphanumeric_dot: bool = False, parent: Path = TEMP_PARENT) -> Iterator[Path]:
    """Create an exclusive 0o700 dir, require verified identity before removal, and never mask cleanup errors."""
    sep = "." if alphanumeric_dot else ""
    target = parent / f"{prefix}{sep}{secrets.token_hex(4)}"
    os.mkdir(target, 0o700)
    expected_id: tuple[int, int] | None = None
    primary_exc: BaseException | None = None
    try:
        st_init = os.lstat(target)
        if not stat.S_ISDIR(st_init.st_mode) or stat.S_ISLNK(st_init.st_mode):
            raise AssertionError("created temp path is not a real directory")
        expected_id = (st_init.st_dev, st_init.st_ino)
        os.chmod(target, 0o700)
        yield target
    except BaseException as exc:
        primary_exc = exc
        raise
    finally:
        cleanup_err: str | None = None
        if expected_id is None:
            cleanup_err = f"private temp dir identity unverified under {parent.name}"
        else:
            try:
                st_cur = os.lstat(target)
            except FileNotFoundError:
                cleanup_err = f"private temp dir unexpectedly disappeared under {parent.name}"
            except OSError:
                cleanup_err = f"private temp dir inaccessible during teardown under {parent.name}"
            else:
                if not stat.S_ISDIR(st_cur.st_mode) or stat.S_ISLNK(st_cur.st_mode):
                    cleanup_err = f"private temp path type changed under {parent.name}"
                elif (st_cur.st_dev, st_cur.st_ino) != expected_id:
                    cleanup_err = f"private temp dir identity changed under {parent.name}"
                else:
                    try:
                        shutil.rmtree(target)
                    except OSError:
                        cleanup_err = f"failed to remove private temp dir under {parent.name}"
                    else:
                        try:
                            os.lstat(target)
                        except FileNotFoundError:
                            pass
                        except OSError:
                            cleanup_err = f"private temp dir teardown verification inaccessible under {parent.name}"
                        else:
                            cleanup_err = f"private temp dir remnant remained under {parent.name}"
        if cleanup_err is not None:
            if primary_exc is not None:
                primary_exc.add_note(f"teardown cleanup failure: {cleanup_err}")
            else:
                raise AssertionError(cleanup_err)


def _git_oracle(repo: Path, *args: str) -> _Redacted:
    """Run hardened Git oracle without leaking command args (such as root C1 names) on timeout/error."""
    __tracebackhide__ = True
    cmd = [
        "git",
        "--no-replace-objects",
        "--literal-pathspecs",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.hooksPath=/dev/null",
        *args,
    ]
    failed_kind: str | None = None
    out_bytes = b""
    try:
        res = subprocess.run(cmd, cwd=repo, env=_hardened_git_env(), capture_output=True, timeout=30, check=False)
        if res.returncode != 0:
            failed_kind = f"rc={res.returncode}"
        else:
            out_bytes = res.stdout
    except (OSError, subprocess.SubprocessError):
        failed_kind = "subprocess_error"
    if failed_kind is not None:
        raise AssertionError(f"independent Git oracle failed ({failed_kind})")
    return _Redacted(out_bytes)


def _real_roots_from_source() -> _Redacted:
    __tracebackhide__ = True
    raw_py = _git_oracle(REPO_ROOT, "show", f"{REAL_C1_SOURCE}:tests/planning/test_repo_hygiene_manifest.py")
    parse_failed = False
    roots: tuple[str, ...] = ()
    try:
        tree = ast.parse(raw_py.unwrap())
        roots = tuple(
            ast.literal_eval(
                next(
                    node.value
                    for node in tree.body
                    if isinstance(node, ast.Assign)
                    and getattr(node.targets[0], "id", "") == "S1B_ARCHIVE_HOLD_ROOT_FILES"
                )
            )
        )
    except (SyntaxError, ValueError, StopIteration, TypeError):
        parse_failed = True
    if parse_failed or not roots:
        raise AssertionError("failed to parse pinned C1 hold root list")
    return _Redacted(roots)


def _load_c1_expected_map(repo: Path, source: str, roots: _Redacted) -> _Redacted:
    """Load exact mode+bytes map into _Redacted without binding sensitive values in caller frames."""
    __tracebackhide__ = True
    records = _git_oracle(repo, "ls-tree", "-rz", "--full-tree", source, "--", *roots.unwrap(), *_C1_DIRS)
    expected: dict[str, tuple[str, bytes]] = {}
    bad = False
    for rec in records.unwrap().rstrip(b"\0").split(b"\0"):
        if not rec:
            continue
        try:
            meta, raw_path = rec.split(b"\t", 1)
            mode, kind, oid = meta.decode("ascii").split()
            if kind != "blob":
                bad = True
                break
            expected[raw_path.decode("utf-8")] = (mode, _git_oracle(repo, "cat-file", "blob", oid).unwrap())
        except (ValueError, UnicodeDecodeError):
            bad = True
            break
    if bad:
        raise AssertionError("failed to load pinned C1 expected map")
    return _Redacted(expected)


def _assert_expected_map_counts(expected_map: _Redacted, *, expected_files: int, expected_bytes: int) -> None:
    __tracebackhide__ = True
    files_ok = len(expected_map.unwrap()) == expected_files
    bytes_ok = sum(len(v[1]) for v in expected_map.unwrap().values()) == expected_bytes
    assert files_ok and bytes_ok, "pinned C1 oracle file/byte count mismatch"


def _build_forbidden_box(expected_map: _Redacted, *extra_bearers: _Redacted) -> _Redacted:
    """Build redacted tuple of (case-sensitive bearers, case-insensitive lower C1 paths/names/digests)."""
    __tracebackhide__ = True
    bearers: list[str] = [_BEARER_PREFIX_TEXT]
    for box in extra_bearers:
        if box.unwrap():
            bearers.append(str(box.unwrap()))
    c1_lower: list[str] = []
    for rel_path, (_mode, blob) in expected_map.unwrap().items():
        c1_lower.append(rel_path.lower())
        name = rel_path.rsplit("/", 1)[-1]
        if name:
            c1_lower.append(name.lower())
        c1_lower.append(hashlib.sha256(blob).hexdigest().lower())
    return _Redacted((tuple(dict.fromkeys(bearers)), tuple(dict.fromkeys(c1_lower))))


def _has_forbidden_or_cred(text: str, forbidden_texts: _Redacted) -> bool:
    __tracebackhide__ = True
    raw = forbidden_texts.unwrap()
    if type(raw) is tuple and len(raw) == 2 and type(raw[0]) is tuple and type(raw[1]) is tuple:
        sensitive_items, lower_items = raw
        if any(val and (val in text) for val in sensitive_items):
            return True
        text_lower = text.lower()
        if any(val and (val in text_lower) for val in lower_items):
            return True
    else:
        if any(val and (val in text) for val in raw):
            return True
    return any(rx.search(text) is not None for rx in _GENERIC_CRED_RES)


def _unexpected_stderr_count(stderr_text: str, *, allow_runpy_warning: bool = True) -> int:
    __tracebackhide__ = True
    unexpected = 0
    seen_runpy = False
    for ln in stderr_text.splitlines():
        if not ln.strip():
            continue
        if allow_runpy_warning and not seen_runpy and _ALLOWED_RUNPY_WARNING_RE.fullmatch(ln):
            seen_runpy = True
            continue
        unexpected += 1
    return unexpected


def _assert_dir_empty(out_dir: Path) -> None:
    """Confirm directory is empty without rendering entry names in pytest tracebacks."""
    __tracebackhide__ = True
    fd = -1
    nonempty = False
    err = False
    try:
        fd = os.open(out_dir, _DIR_OPEN_FLAGS)
        nonempty = len(os.listdir(fd)) > 0
    except OSError:
        err = True
    finally:
        if fd >= 0:
            os.close(fd)
    if err:
        raise AssertionError("failed to inspect output directory emptiness")
    if nonempty:
        raise AssertionError("output directory is not empty")


def _assert_redacted_bytes_equal(a: _Redacted, b: _Redacted, *, message: str) -> None:
    __tracebackhide__ = True
    if a.unwrap() != b.unwrap():
        raise AssertionError(message)


def _run_cli(cmd: list[str], *, cwd: Path = REPO_ROOT) -> tuple[int, _Redacted, _Redacted]:
    """Run CLI subprocess hiding raw stdout/stderr inside _Redacted boxes and sanitizing timeouts."""
    __tracebackhide__ = True
    failed = False
    rc = 0
    out_s = ""
    err_s = ""
    try:
        proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, timeout=300, check=False)
        rc = proc.returncode
        out_s = proc.stdout
        err_s = proc.stderr
    except (OSError, subprocess.SubprocessError, UnicodeError):
        failed = True
    if failed:
        raise AssertionError("CLI subprocess execution or decoding failed")
    return rc, _Redacted(out_s), _Redacted(err_s)


def _assert_clean_c1_cli_json(
    *,
    returncode: int,
    stdout: _Redacted,
    stderr: _Redacted,
    expected_status: str,
    expected_archive_id: str,
    expected_files: int,
    expected_bytes: int,
    forbidden_texts: _Redacted,
) -> dict[str, Any]:
    """Validate redacted C1 CLI JSON output BEFORE structural checks, without rewriting .unwrap()."""
    __tracebackhide__ = True
    if _has_forbidden_or_cred(stdout.unwrap(), forbidden_texts):
        raise AssertionError("sensitive value, bearer prefix, or C1 member leaked into CLI stdout")
    if _has_forbidden_or_cred(stderr.unwrap(), forbidden_texts):
        raise AssertionError("sensitive value, bearer prefix, or C1 member leaked into CLI stderr")
    if returncode != 0:
        raise AssertionError(f"CLI exited nonzero: rc={returncode}")
    if _unexpected_stderr_count(stderr.unwrap()) != 0:
        raise AssertionError("CLI emitted unexpected stderr")
    if not (stdout.unwrap().endswith("\n") and len(stdout.unwrap().splitlines()) == 1):
        raise AssertionError("CLI stdout must be a single LF-terminated JSON line")

    json_failed = False
    parsed: Any = None
    try:
        parsed = json.loads(stdout.unwrap().strip())
    except ValueError:
        json_failed = True
    if json_failed:
        raise AssertionError("CLI stdout was not valid JSON")
    if type(parsed) is not dict or set(parsed.keys()) != _CLI_SUCCESS_KEYS:
        raise AssertionError("CLI JSON output keys did not match allowlist")
    if not (
        parsed.get("status") == expected_status
        and parsed.get("archive_id") == expected_archive_id
        and type(parsed.get("files")) is int
        and parsed.get("files") == expected_files
        and type(parsed.get("bytes")) is int
        and parsed.get("bytes") == expected_bytes
        and parsed.get("hold") is True
        and type(parsed.get("receipt_generation")) is str
        and bool(_GEN_DIGITS_RE.fullmatch(parsed["receipt_generation"]))
    ):
        raise AssertionError("CLI JSON field validation failed")
    return {
        "archive_id": parsed["archive_id"],
        "bytes": parsed["bytes"],
        "files": parsed["files"],
        "hold": parsed["hold"],
        "receipt_generation": parsed["receipt_generation"],
        "status": parsed["status"],
    }


def _assert_clean_c1_cli_error(
    *,
    returncode: int,
    stdout: _Redacted,
    stderr: _Redacted,
    expected_rc: int,
    expected_code: str,
    forbidden_texts: _Redacted,
) -> None:
    """Validate redacted C1 CLI error JSON and clean stderr without rewriting .unwrap()."""
    __tracebackhide__ = True
    if _has_forbidden_or_cred(stdout.unwrap(), forbidden_texts):
        raise AssertionError("sensitive value, bearer prefix, or C1 member leaked into CLI error stdout")
    if _has_forbidden_or_cred(stderr.unwrap(), forbidden_texts):
        raise AssertionError("sensitive value, bearer prefix, or C1 member leaked into CLI error stderr")
    if returncode != expected_rc:
        raise AssertionError(f"unexpected CLI error exit code: rc={returncode}")
    if _unexpected_stderr_count(stderr.unwrap()) != 0:
        raise AssertionError("CLI error emitted unexpected stderr")
    if not (stdout.unwrap().endswith("\n") and len(stdout.unwrap().splitlines()) == 1):
        raise AssertionError("CLI error stdout must be a single LF-terminated JSON line")
    json_failed = False
    parsed: Any = None
    try:
        parsed = json.loads(stdout.unwrap().strip())
    except ValueError:
        json_failed = True
    if json_failed:
        raise AssertionError("CLI error stdout was not valid JSON")
    if type(parsed) is not dict or set(parsed.keys()) != _CLI_ERROR_KEYS:
        raise AssertionError("CLI error JSON keys did not match allowlist")
    if not (
        parsed.get("status") == "ERROR"
        and parsed.get("hold") is True
        and parsed.get("code") == expected_code
    ):
        raise AssertionError("CLI error JSON payload mismatch")


def _assert_clean_inventory_cli_json(
    *,
    returncode: int,
    stdout: _Redacted,
    stderr: _Redacted,
    expected_status: str,
    expected_files: int,
    expected_bytes: int,
    forbidden_texts: _Redacted,
) -> None:
    """Validate redacted c1_inventory CLI output schema and clean stderr without rewriting .unwrap()."""
    __tracebackhide__ = True
    if _has_forbidden_or_cred(stdout.unwrap(), forbidden_texts):
        raise AssertionError("sensitive value, bearer prefix, or C1 member leaked into inventory stdout")
    if _has_forbidden_or_cred(stderr.unwrap(), forbidden_texts):
        raise AssertionError("sensitive value, bearer prefix, or C1 member leaked into inventory stderr")
    if returncode != 0:
        raise AssertionError(f"c1_inventory exited nonzero: rc={returncode}")
    if _unexpected_stderr_count(stderr.unwrap(), allow_runpy_warning=False) != 0:
        raise AssertionError("c1_inventory emitted unexpected stderr")
    if not (stdout.unwrap().endswith("\n") and len(stdout.unwrap().splitlines()) == 1):
        raise AssertionError("c1_inventory stdout must be a single LF-terminated JSON line")
    json_failed = False
    parsed: Any = None
    try:
        parsed = json.loads(stdout.unwrap().strip())
    except ValueError:
        json_failed = True
    if json_failed:
        raise AssertionError("c1_inventory stdout was not valid JSON")
    if type(parsed) is not dict or set(parsed.keys()) != _INVENTORY_CLI_KEYS:
        raise AssertionError("c1_inventory JSON keys did not match allowlist")
    if not (
        parsed.get("status") == expected_status
        and type(parsed.get("files")) is int
        and parsed.get("files") == expected_files
        and type(parsed.get("bytes")) is int
        and parsed.get("bytes") == expected_bytes
        and parsed.get("hold") is True
    ):
        raise AssertionError("c1_inventory JSON payload mismatch")


def _verify_effective_iam(writer_perms: frozenset[str], verifier_perms: frozenset[str]) -> None:
    """Assert exact least-privilege effective IAM permission sets (including storage.objects.list)."""
    assert writer_perms == _EXPECTED_WRITER_IAM, "archive writer SA effective permissions do not match contract"
    assert verifier_perms == _EXPECTED_VERIFIER_IAM, "archive verifier SA effective permissions do not match contract"


def _read_bounded_http_body(resp: Any, *, max_bytes: int) -> tuple[bool, bytes]:
    """Read HTTP response body respecting a literal max_bytes ceiling without reading max_bytes + 1.

    Supported framing contract:
    - Content-Length framed: header must be ASCII digits only and <= max_bytes; exact length must be read.
    - Un-lengthed (chunked or close-delimited): reads in bounded chunks until EOF below max_bytes; fails closed
      if len(body) == max_bytes so ambiguous framing at the ceiling can never silently truncate an oversized body.
    """
    __tracebackhide__ = True
    headers_obj = getattr(resp, "headers", None)
    if headers_obj is not None and hasattr(headers_obj, "get_all"):
        cl_list = headers_obj.get_all("Content-Length")
        if cl_list is not None and len(cl_list) > 1:
            return True, b""
    cl_raw = resp.getheader("Content-Length") if hasattr(resp, "getheader") else None
    te_raw = resp.getheader("Transfer-Encoding") if hasattr(resp, "getheader") else None
    is_chunked = bool(getattr(resp, "chunked", False))
    if cl_raw is not None:
        if is_chunked or te_raw is not None:
            return True, b""
        if type(cl_raw) is not str:
            return True, b""
        cl_stripped = cl_raw.strip()
        if _ASCII_DIGITS_RE.fullmatch(cl_stripped) is None:
            return True, b""
        expected_len = int(cl_stripped)
        if expected_len > max_bytes:
            return True, b""
        body = resp.read(max_bytes)
        if type(body) is not bytes or len(body) != expected_len:
            return True, b""
        remaining = getattr(resp, "length", None)
        if remaining is not None and remaining > 0:
            return True, b""
        return False, body

    buf = bytearray()
    while len(buf) < max_bytes:
        chunk = resp.read(max_bytes - len(buf))
        if type(chunk) is not bytes:
            return True, b""
        if not chunk:
            break
        buf.extend(chunk)
    else:
        return True, b""
    remaining = getattr(resp, "length", None)
    if remaining is not None and remaining > 0:
        return True, b""
    return False, bytes(buf)


def _query_bucket_iam_permissions(bucket: str, bearer: _Redacted) -> frozenset[str]:
    __tracebackhide__ = True
    query = "&".join(f"permissions={quote(p, safe='')}" for p in _IAM_QUERY_PERMS)
    path = f"/storage/v1/b/{quote(bucket, safe='')}/iam/testPermissions?{query}"
    conn = http.client.HTTPSConnection("storage.googleapis.com", 443, timeout=20.0, context=ssl.create_default_context())
    transport_err = False
    bad_status: int | None = None
    oversized = False
    parse_err = False
    unexpected_perm = False
    result_perms: frozenset[str] = frozenset()
    try:
        conn.request(
            "GET",
            path,
            headers={"Authorization": f"Bearer {bearer.unwrap()}", "Accept-Encoding": "identity"},
        )
        resp = conn.getresponse()
        if resp.status != 200:
            bad_status = resp.status
            resp.read(_MAX_RAW_RESPONSE_BYTES)
        else:
            is_over, body = _read_bounded_http_body(resp, max_bytes=_MAX_RAW_RESPONSE_BYTES)
            if is_over:
                oversized = True
            else:
                payload = json.loads(body.decode("utf-8"))
                if type(payload) is not dict:
                    parse_err = True
                else:
                    perms_raw = payload.get("permissions", [])
                    if type(perms_raw) is not list:
                        parse_err = True
                    else:
                        allowed = frozenset(_IAM_QUERY_PERMS)
                        collected: set[str] = set()
                        for p in perms_raw:
                            if type(p) is not str or not p:
                                parse_err = True
                                break
                            if p not in allowed:
                                unexpected_perm = True
                                break
                            collected.add(p)
                        if not parse_err and not unexpected_perm:
                            result_perms = frozenset(collected)
    except (OSError, http.client.HTTPException, ValueError):
        transport_err = True
    finally:
        conn.close()
    if transport_err:
        raise AssertionError("testIamPermissions transport or header failed")
    if bad_status is not None:
        raise AssertionError(f"testIamPermissions failed: status={bad_status}")
    if oversized:
        raise AssertionError("testIamPermissions response exceeded size bound")
    if unexpected_perm:
        raise AssertionError("testIamPermissions returned unexpected permission")
    if parse_err:
        raise AssertionError("malformed testIamPermissions payload")
    return result_perms


def _gcs_raw_request(method: str, path: str, *, bearer: _Redacted, body: bytes = b"") -> int:
    __tracebackhide__ = True
    conn = http.client.HTTPSConnection("storage.googleapis.com", 443, timeout=20.0, context=ssl.create_default_context())
    transport_err = False
    status = 0
    try:
        headers = {"Authorization": f"Bearer {bearer.unwrap()}", "Content-Length": str(len(body))}
        if method == "POST":
            headers["Content-Type"] = "application/octet-stream"
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        resp.read(_MAX_RAW_RESPONSE_BYTES)
        status = resp.status
    except (OSError, http.client.HTTPException, ValueError):
        transport_err = True
    finally:
        conn.close()
    if transport_err:
        raise AssertionError("raw GCS probe transport failed")
    return status


def _read_stream_bounded(stream: Any, *, max_bytes: int) -> _Redacted:
    __tracebackhide__ = True
    chunks: list[bytes] = []
    total = 0
    for chunk in stream.chunks():
        total += len(chunk)
        if total > max_bytes:
            raise AssertionError("downloaded object exceeded max_bytes bound")
        chunks.append(chunk)
    return _Redacted(b"".join(chunks))


def _read_reg_nofollow_bounded(path: Path, *, max_bytes: int, dir_fd: int | None = None, name: str | None = None) -> _Redacted:
    __tracebackhide__ = True
    open_target: str | Path = name if (dir_fd is not None and name is not None) else path
    fd = -1
    failed = False
    buf = bytearray()
    try:
        fd = os.open(open_target, _REG_OPEN_FLAGS, dir_fd=dir_fd)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > max_bytes:
            failed = True
        else:
            while True:
                chunk = os.read(fd, 65_536)
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > max_bytes:
                    failed = True
                    break
    except OSError:
        failed = True
    finally:
        if fd >= 0:
            os.close(fd)
    if failed:
        raise AssertionError("safe bounded file read failed")
    return _Redacted(bytes(buf))


def _verify_dual_manifests_equal(mdir1: Path, mdir2: Path) -> None:
    """Compare two private manifests inside a traceback-hidden helper without exposing contents."""
    __tracebackhide__ = True
    p1 = mdir1 / "c1-manifest.json"
    p2 = mdir2 / "c1-manifest.json"
    failed = False
    try:
        b1 = _read_reg_nofollow_bounded(p1, max_bytes=_MAX_MANIFEST_READ_BYTES)
        b2 = _read_reg_nofollow_bounded(p2, max_bytes=_MAX_MANIFEST_READ_BYTES)
        if not b1.unwrap() or b1.unwrap() != b2.unwrap():
            failed = True
    except AssertionError:
        failed = True
    if failed:
        raise AssertionError("dual private manifests diverged or could not be read safely")


def _verify_remote_receipt(
    raw_rcpt: _Redacted,
    *,
    expected_map: _Redacted,
    expected_disposition: str,
    expected_kms_prefix: str,
    min_retention_seconds: int,
) -> None:
    """Verify receipt redaction, disposition pin, KMS version regex, and retention in a hidden frame."""
    __tracebackhide__ = True
    kms_re = re.compile(rf"^{re.escape(expected_kms_prefix)}/cryptoKeyVersions/[1-9][0-9]*$")
    leak_found = False
    parse_err = False
    bad_payload = False
    try:
        text = raw_rcpt.unwrap().decode("utf-8", errors="strict")
        text_lower = text.lower()
        for rel_path, (_m, blob) in expected_map.unwrap().items():
            if rel_path.lower() in text_lower:
                leak_found = True
                break
            nested_name = rel_path.rsplit("/", 1)[-1]
            if nested_name and nested_name.lower() in text_lower:
                leak_found = True
                break
            if hashlib.sha256(blob).hexdigest().lower() in text_lower:
                # Note: plaintext whole-file SHA-256 of individual members must not appear in receipt.
                leak_found = True
                break
        if not leak_found:
            doc = json.loads(text)
            if type(doc) is not dict or type(doc.get("payload")) is not dict:
                parse_err = True
            else:
                pl = doc["payload"]
                if (
                    pl.get("disposition_ref") != expected_disposition
                    or pl.get("file_count") != REAL_C1_FILES
                    or pl.get("total_bytes") != REAL_C1_BYTES
                    or pl.get("hold") is not True
                ):
                    bad_payload = True
                else:
                    for rec_key in ("manifest_object", "bundle_object"):
                        rec = pl.get(rec_key)
                        if (
                            type(rec) is not dict
                            or type(rec.get("kms_key_name")) is not str
                            or kms_re.fullmatch(rec["kms_key_name"]) is None
                            or type(rec.get("retention_duration_seconds")) is not int
                            or rec["retention_duration_seconds"] < min_retention_seconds
                        ):
                            bad_payload = True
                            break
    except (UnicodeDecodeError, ValueError, TypeError):
        parse_err = True
    if leak_found:
        raise AssertionError("plaintext Track C1 filename or member digest leaked into remote receipt.json")
    if parse_err:
        raise AssertionError("remote receipt.json failed UTF-8 or JSON validation")
    if bad_payload:
        raise AssertionError("remote receipt.json governance or disposition verification failed")


def _audit_reconstructed_dir(out_dir: Path, *, expected_map: _Redacted) -> None:
    """Descriptor-relative non-executing audit rejecting symlinks/FIFOs/unexpected dirs/bad modes BEFORE opening."""
    __tracebackhide__ = True
    uid = os.getuid()
    expected_dir_set: set[str] = set()
    for rel_path in expected_map.unwrap():
        parts = rel_path.split("/")
        for idx in range(1, len(parts)):
            expected_dir_set.add("/".join(parts[:idx]))
    expected_dirs = frozenset(expected_dir_set)
    seen_dirs: set[str] = set()
    seen: dict[str, tuple[str, bytes]] = {}
    bad_reason: str | None = None

    def _walk_fd(dir_fd: int, prefix: str) -> None:
        nonlocal bad_reason
        if bad_reason is not None:
            return
        try:
            entries = sorted(os.listdir(dir_fd))
        except OSError:
            bad_reason = "directory listing failed"
            return
        for name in entries:
            if bad_reason is not None:
                return
            rel = f"{prefix}/{name}" if prefix else name
            try:
                lst = os.lstat(name, dir_fd=dir_fd)
            except OSError:
                bad_reason = "entry lstat failed"
                return
            if stat.S_ISLNK(lst.st_mode):
                bad_reason = "symlink rejected"
                return
            if lst.st_uid != uid:
                bad_reason = "entry owner mismatch"
                return
            if stat.S_ISDIR(lst.st_mode):
                if rel not in expected_dirs:
                    bad_reason = "unexpected directory rejected"
                    return
                if stat.S_IMODE(lst.st_mode) != 0o700:
                    bad_reason = "directory mode invalid"
                    return
                sub_fd = -1
                try:
                    sub_fd = os.open(name, _DIR_OPEN_FLAGS, dir_fd=dir_fd)
                    fst = os.fstat(sub_fd)
                    if (
                        not stat.S_ISDIR(fst.st_mode)
                        or fst.st_uid != uid
                        or stat.S_IMODE(fst.st_mode) != 0o700
                        or (fst.st_dev, fst.st_ino) != (lst.st_dev, lst.st_ino)
                    ):
                        bad_reason = "directory identity mismatch"
                        return
                    seen_dirs.add(rel)
                    _walk_fd(sub_fd, rel)
                except OSError:
                    bad_reason = "directory open failed"
                    return
                finally:
                    if sub_fd >= 0:
                        os.close(sub_fd)
            elif stat.S_ISREG(lst.st_mode):
                expected_mode = 0o700 if rel == SCRIPT_PATH else 0o600
                if lst.st_nlink != 1 or stat.S_IMODE(lst.st_mode) != expected_mode:
                    bad_reason = "regular file mode or link count invalid"
                    return
                if lst.st_size > _MAX_RECONSTRUCT_BLOB_BYTES:
                    bad_reason = "regular file exceeded size bound"
                    return
                file_fd = -1
                try:
                    file_fd = os.open(name, _REG_OPEN_FLAGS, dir_fd=dir_fd)
                    fst = os.fstat(file_fd)
                    if (
                        not stat.S_ISREG(fst.st_mode)
                        or fst.st_uid != uid
                        or fst.st_nlink != 1
                        or stat.S_IMODE(fst.st_mode) != expected_mode
                        or (fst.st_dev, fst.st_ino) != (lst.st_dev, lst.st_ino)
                    ):
                        bad_reason = "regular file identity mismatch"
                        return
                    chunks = bytearray()
                    while True:
                        chunk = os.read(file_fd, 65_536)
                        if not chunk:
                            break
                        chunks.extend(chunk)
                        if len(chunks) > _MAX_RECONSTRUCT_BLOB_BYTES:
                            bad_reason = "regular file exceeded read bound"
                            return
                    seen[rel] = ("100755" if rel == SCRIPT_PATH else "100644", bytes(chunks))
                except OSError:
                    bad_reason = "regular file read failed"
                    return
                finally:
                    if file_fd >= 0:
                        os.close(file_fd)
            else:
                bad_reason = "non-regular entry rejected"
                return

    root_fd = -1
    try:
        root_lst = os.lstat(out_dir)
        if not stat.S_ISDIR(root_lst.st_mode) or stat.S_ISLNK(root_lst.st_mode):
            bad_reason = "root is not a real directory"
        elif root_lst.st_uid != uid or stat.S_IMODE(root_lst.st_mode) != 0o700:
            bad_reason = "root owner or mode invalid"
        else:
            root_fd = os.open(out_dir, _DIR_OPEN_FLAGS)
            root_fst = os.fstat(root_fd)
            if (
                not stat.S_ISDIR(root_fst.st_mode)
                or (root_fst.st_dev, root_fst.st_ino) != (root_lst.st_dev, root_lst.st_ino)
            ):
                bad_reason = "root identity mismatch"
            else:
                _walk_fd(root_fd, "")
    except OSError:
        bad_reason = "root directory open failed"
    finally:
        if root_fd >= 0:
            os.close(root_fd)

    if bad_reason is not None:
        raise AssertionError(f"reconstruction audit rejected output ({bad_reason})")
    if seen_dirs != expected_dirs:
        raise AssertionError("reconstruction audit directory-set mismatch")
    if set(seen.keys()) != set(expected_map.unwrap().keys()):
        raise AssertionError("reconstruction audit file-set mismatch")
    for rel, (exp_m, exp_b) in expected_map.unwrap().items():
        act_m, act_b = seen[rel]
        if act_m != exp_m or act_b != exp_b:
            raise AssertionError("reconstruction audit byte or mode mismatch")


def _extract_markdown_section(text_box: _Redacted, heading_prefix: str) -> _Redacted:
    """Slice from the exact matching '## ...' heading line up to the next '\\n## ' heading or EOF."""
    __tracebackhide__ = True
    lines_box = _Redacted(text_box.unwrap().splitlines(keepends=True))
    count = len(lines_box.unwrap())
    start_idx: int | None = None
    end_idx = count
    for i in range(count):
        if start_idx is None:
            if lines_box.unwrap()[i].startswith(heading_prefix):
                start_idx = i
        elif lines_box.unwrap()[i].startswith("## "):
            end_idx = i
            break
    if start_idx is None:
        raise AssertionError(f"missing required section heading: {heading_prefix}")
    return _Redacted("".join(lines_box.unwrap()[start_idx:end_idx]))


def _check_text_sanitization(text_box: _Redacted, *, expected_map: _Redacted | None, label: str) -> None:
    """Check zero emails, '@' chars, IPv4s, 64-hex digests, and C1 paths/basenames without pytest rewriting."""
    __tracebackhide__ = True
    if _EMAIL_RE.search(text_box.unwrap()) is not None:
        raise AssertionError(f"email literal found in {label}")
    if "@" in text_box.unwrap():
        raise AssertionError(f"unexpected '@' in {label}")
    if _IPV4_STRICT_RE.search(text_box.unwrap()) is not None:
        raise AssertionError(f"IPv4 literal found in {label}")
    if _HEX64_STANDALONE_RE.search(text_box.unwrap()) is not None:
        raise AssertionError(f"64-hex digest literal found in {label}")
    if any(d.lower() in text_box.unwrap().lower() for d in _C1_DIRS):
        raise AssertionError(f"C1 directory name leaked into {label}")
    if Path(SCRIPT_PATH).name.lower() in text_box.unwrap().lower():
        raise AssertionError(f"C1 script basename leaked into {label}")
    if expected_map is not None:
        leak_found = False
        for rel_path, (_m, blob) in expected_map.unwrap().items():
            if rel_path.lower() in text_box.unwrap().lower():
                leak_found = True
                break
            nested_name = rel_path.rsplit("/", 1)[-1]
            if nested_name and nested_name.lower() in text_box.unwrap().lower():
                leak_found = True
                break
            if hashlib.sha256(blob).hexdigest().lower() in text_box.unwrap().lower():
                leak_found = True
                break
        if leak_found:
            raise AssertionError(f"plaintext Track C1 filename or digest leaked into {label}")


def _assert_durable_preservation_gate(section4_box: _Redacted, log_s4e2_box: _Redacted) -> None:
    """Assert each mandatory durable preservation prerequisite strictly inside its governing clause."""
    __tracebackhide__ = True
    s4_lines = section4_box.unwrap().splitlines()
    qual_line = next((ln for ln in s4_lines if ln.lstrip().startswith("- **`W1-S4e-2`")), None)
    clause1 = next((ln for ln in s4_lines if ln.lstrip().startswith("1. ")), None)
    clause2 = next((ln for ln in s4_lines if ln.lstrip().startswith("2. ")), None)
    if qual_line is None or "disposable qualification artifacts" not in qual_line.lower():
        raise AssertionError("missing Section 4 preservation requirement: disposable-qualification")
    if clause1 is None:
        raise AssertionError("missing Section 4 preservation requirement: clause-1")
    for req_id, phrase in (
        ("durable-preservation-archive", "durable preservation archive"),
        ("durable-key-custody", "durable offline recovery-key custody"),
        ("independent-signing-key", "independent signing/verification key retention"),
    ):
        if phrase not in clause1.lower():
            raise AssertionError(f"missing Section 4 preservation requirement: {req_id}")
    if clause2 is None:
        raise AssertionError("missing Section 4 preservation requirement: clause-2")
    for req_id, phrase in (
        ("archive-id", "retained archive id"),
        ("receipt-generation", "receipt generation"),
        ("independent-flag", "independent"),
        ("reconstruction-count", "59/59 reconstruction"),
        ("after-uploader-session", "after the uploader session"),
    ):
        if phrase not in clause2.lower():
            raise AssertionError(f"missing Section 4 preservation requirement: {req_id}")

    log_boundary = next(
        (ln for ln in log_s4e2_box.unwrap().splitlines() if ln.lstrip().startswith("- **Boundary:**")),
        None,
    )
    if log_boundary is None:
        raise AssertionError("missing Coding Log preservation requirement: boundary-line")
    for req_id, phrase in (
        ("log-disposable-qualification", "disposable qualification artifacts"),
        ("log-durable-key-custody", "durable offline recovery-key custody"),
        ("log-archive-id-and-generation", "retained archive id/generation"),
        ("log-post-session", "independent post-session reconstruction"),
    ):
        if phrase not in log_boundary.lower():
            raise AssertionError(f"missing Coding Log preservation requirement: {req_id}")


def _scan_blobs_with_repo_scanner(blobs: list[tuple[str, bytes]]) -> int:
    scanner_path = REPO_ROOT / "tools/security/scan_tracked_secrets.py"
    mod_name = "scan_tracked_secrets_s4e2"
    spec = importlib.util.spec_from_file_location(mod_name, scanner_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop(mod_name, None)
    policy = mod._load_policy(REPO_ROOT, "HEAD", object_id_length=40)
    total = 0
    for rel_name, raw in blobs:
        findings = mod._classify_blob(rel_name, raw, policy, frozenset())
        total += len(findings)
    return total


def _write_private_json(path: Path, data: dict[str, Any]) -> None:
    raw = json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")
    view = memoryview(raw)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        written = 0
        while written < len(view):
            n = os.write(fd, view[written:])
            if n <= 0:
                raise OSError("short write")
            written += n
    finally:
        os.close(fd)


# ---------------------------------------------------------------------------
# Offline unit tests for live-drill guardrails & sanitization (always run)
# ---------------------------------------------------------------------------


def test_s4e2_live_target_allowlist_and_disposition_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    ok = _validate_live_targets(
        DEFAULT_NONPROD_BUCKET,
        DEFAULT_NONPROD_PREFIX,
        DEFAULT_NONPROD_KMS_PREFIX,
        DEFAULT_WRITER_SA,
        DEFAULT_VERIFIER_SA,
        DEFAULT_DISPOSITION_REF,
    )
    assert ok[0] == DEFAULT_NONPROD_BUCKET
    assert ok[5] == DEFAULT_DISPOSITION_REF

    sub = _validate_live_targets(
        DEFAULT_NONPROD_BUCKET,
        f"{DEFAULT_NONPROD_PREFIX}/smoke-1",
        DEFAULT_NONPROD_KMS_PREFIX,
        DEFAULT_WRITER_SA,
        DEFAULT_VERIFIER_SA,
        DEFAULT_DISPOSITION_REF,
    )
    assert sub[1] == f"{DEFAULT_NONPROD_PREFIX}/smoke-1"

    bad_cases = [
        ("munbon-c1-archive-prod-99999", DEFAULT_NONPROD_PREFIX, DEFAULT_NONPROD_KMS_PREFIX, DEFAULT_WRITER_SA, DEFAULT_VERIFIER_SA, DEFAULT_DISPOSITION_REF),
        (DEFAULT_NONPROD_BUCKET, "", DEFAULT_NONPROD_KMS_PREFIX, DEFAULT_WRITER_SA, DEFAULT_VERIFIER_SA, DEFAULT_DISPOSITION_REF),
        (DEFAULT_NONPROD_BUCKET, "other/prefix", DEFAULT_NONPROD_KMS_PREFIX, DEFAULT_WRITER_SA, DEFAULT_VERIFIER_SA, DEFAULT_DISPOSITION_REF),
        (DEFAULT_NONPROD_BUCKET, f"{DEFAULT_NONPROD_PREFIX}/../escape", DEFAULT_NONPROD_KMS_PREFIX, DEFAULT_WRITER_SA, DEFAULT_VERIFIER_SA, DEFAULT_DISPOSITION_REF),
        (DEFAULT_NONPROD_BUCKET, f"{DEFAULT_NONPROD_PREFIX}/backup", DEFAULT_NONPROD_KMS_PREFIX, DEFAULT_WRITER_SA, DEFAULT_VERIFIER_SA, DEFAULT_DISPOSITION_REF),
        (DEFAULT_NONPROD_BUCKET, f"{DEFAULT_NONPROD_PREFIX}/exports", DEFAULT_NONPROD_KMS_PREFIX, DEFAULT_WRITER_SA, DEFAULT_VERIFIER_SA, DEFAULT_DISPOSITION_REF),
        (DEFAULT_NONPROD_BUCKET, DEFAULT_NONPROD_PREFIX, "projects/other-proj/locations/asia-southeast1/keyRings/r/cryptoKeys/k", DEFAULT_WRITER_SA, DEFAULT_VERIFIER_SA, DEFAULT_DISPOSITION_REF),
        (DEFAULT_NONPROD_BUCKET, DEFAULT_NONPROD_PREFIX, DEFAULT_NONPROD_KMS_PREFIX, DEFAULT_VERIFIER_SA, DEFAULT_VERIFIER_SA, DEFAULT_DISPOSITION_REF),
        (DEFAULT_NONPROD_BUCKET, DEFAULT_NONPROD_PREFIX, DEFAULT_NONPROD_KMS_PREFIX, DEFAULT_VERIFIER_SA, DEFAULT_WRITER_SA, DEFAULT_DISPOSITION_REF),
        (DEFAULT_NONPROD_BUCKET, DEFAULT_NONPROD_PREFIX, DEFAULT_NONPROD_KMS_PREFIX, "wrong-sa@munbon-backups-nonprod.iam.gserviceaccount.com", DEFAULT_VERIFIER_SA, DEFAULT_DISPOSITION_REF),
        (DEFAULT_NONPROD_BUCKET, DEFAULT_NONPROD_PREFIX, DEFAULT_NONPROD_KMS_PREFIX, DEFAULT_WRITER_SA, DEFAULT_VERIFIER_SA, "SEC-DISP-2099-01-01-ALT"),
        (DEFAULT_NONPROD_BUCKET, DEFAULT_NONPROD_PREFIX, DEFAULT_NONPROD_KMS_PREFIX, DEFAULT_WRITER_SA, DEFAULT_VERIFIER_SA, "a" * 64),
        (DEFAULT_NONPROD_BUCKET, DEFAULT_NONPROD_PREFIX, DEFAULT_NONPROD_KMS_PREFIX, DEFAULT_WRITER_SA, DEFAULT_VERIFIER_SA, "nested_member.csv"),
        (DEFAULT_NONPROD_BUCKET, DEFAULT_NONPROD_PREFIX, DEFAULT_NONPROD_KMS_PREFIX, DEFAULT_WRITER_SA, DEFAULT_VERIFIER_SA, "TODO-2026-12-30"),
        (DEFAULT_NONPROD_BUCKET, DEFAULT_NONPROD_PREFIX, DEFAULT_NONPROD_KMS_PREFIX, DEFAULT_WRITER_SA, DEFAULT_VERIFIER_SA, "pending"),
    ]
    for args in bad_cases:
        with pytest.raises(ValueError):
            _validate_live_targets(*args)

    monkeypatch.setenv("W1_S4E2_DISPOSITION_REF", "SEC-DISP-2099-01-01-ALT")
    with pytest.raises(ValueError, match="unapproved disposition"):
        _live_config()
    monkeypatch.setenv("W1_S4E2_RUN_LIVE_GCS_LAB", "1")
    monkeypatch.setattr(sys.modules[__name__], "_require_live_prereqs", lambda: None)
    monkeypatch.setattr(sys.modules[__name__], "_LIVE_ENABLED", True)
    called_provider = False

    def _boom_tp(*_a: Any, **_kw: Any) -> Any:
        nonlocal called_provider
        called_provider = True
        raise AssertionError("must not authenticate before disposition check")

    monkeypatch.setattr(sys.modules[__name__], "GcloudImpersonatedTokenProvider", _boom_tp)
    with pytest.raises(ValueError, match="unapproved disposition"):
        test_s4e2_live_gcs_c1_archive_and_59_file_reconstruction()
    assert not called_provider


def test_s4e2_iam_cli_guard_and_teardown(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _verify_effective_iam(_EXPECTED_WRITER_IAM, _EXPECTED_VERIFIER_IAM)
    for bad_writer in (
        _EXPECTED_WRITER_IAM | {"storage.objects.delete"},
        _EXPECTED_WRITER_IAM | {"storage.buckets.setIamPolicy"},
        frozenset({"storage.objects.create", "storage.objects.get"}),
    ):
        with pytest.raises(AssertionError):
            _verify_effective_iam(bad_writer, _EXPECTED_VERIFIER_IAM)
    for bad_verifier in (
        _EXPECTED_VERIFIER_IAM | {"storage.objects.create"},
        _EXPECTED_VERIFIER_IAM | {"storage.buckets.delete"},
        frozenset({"storage.objects.get"}),
    ):
        with pytest.raises(AssertionError):
            _verify_effective_iam(_EXPECTED_WRITER_IAM, bad_verifier)

    canary_box = _Redacted(f"secret_c1_member_{secrets.token_hex(4)}.xlsx")
    mixed_leaf_box = _Redacted(f"MixedLeaf_{secrets.token_hex(4)}.CSV")
    bearer_box = _Redacted(f"ya29.fake_{secrets.token_hex(12)}")
    forbidden = _build_forbidden_box(
        _Redacted(
            {
                canary_box.unwrap(): ("100644", b"x"),
                f"dir/{mixed_leaf_box.unwrap()}": ("100644", b"digest-dummy"),
            }
        ),
        bearer_box,
    )
    forbidden_with_sha = _build_forbidden_box(
        _Redacted({f"dir/{mixed_leaf_box.unwrap()}": ("100644", b"y")}),
        bearer_box,
    )
    ok_line = json.dumps(
        {
            "archive_id": "c1-arch-test-0001",
            "bytes": REAL_C1_BYTES,
            "files": REAL_C1_FILES,
            "hold": True,
            "receipt_generation": "1234567890",
            "status": "C1_ARCHIVED",
        },
        sort_keys=True,
        separators=(",", ":"),
    ) + "\n"
    parsed = _assert_clean_c1_cli_json(
        returncode=0,
        stdout=_Redacted(ok_line),
        stderr=_Redacted(""),
        expected_status="C1_ARCHIVED",
        expected_archive_id="c1-arch-test-0001",
        expected_files=REAL_C1_FILES,
        expected_bytes=REAL_C1_BYTES,
        forbidden_texts=forbidden,
    )
    assert parsed["files"] == REAL_C1_FILES and parsed["hold"] is True

    # LOW-3: mixed-case nested basename & mixed-case SHA-256 rejected.
    with pytest.raises(AssertionError, match="leaked into CLI stdout"):
        _assert_clean_c1_cli_json(
            returncode=0,
            stdout=_Redacted(mixed_leaf_box.unwrap().lower() + "\n"),
            stderr=_Redacted(""),
            expected_status="C1_ARCHIVED",
            expected_archive_id="c1-arch-test-0001",
            expected_files=REAL_C1_FILES,
            expected_bytes=REAL_C1_BYTES,
            forbidden_texts=forbidden_with_sha,
        )
    mixed_sha_for_y = _Redacted(
        "".join(ch.upper() if i % 2 == 0 else ch for i, ch in enumerate(hashlib.sha256(b"y").hexdigest()))
    )
    with pytest.raises(AssertionError, match="leaked into CLI stdout"):
        _assert_clean_c1_cli_json(
            returncode=0,
            stdout=_Redacted(mixed_sha_for_y.unwrap() + "\n"),
            stderr=_Redacted(""),
            expected_status="C1_ARCHIVED",
            expected_archive_id="c1-arch-test-0001",
            expected_files=REAL_C1_FILES,
            expected_bytes=REAL_C1_BYTES,
            forbidden_texts=forbidden_with_sha,
        )
    del mixed_sha_for_y

    # M3: anchored runpy warning allowed once on C1 CLI validators, rejected on inventory & lookalikes.
    valid_runpy_warn = (
        "<frozen runpy>:128: RuntimeWarning: 'tools.dev.w1_s4.c1_archive' "
        "found in sys.modules after import of package 'tools.dev.w1_s4', "
        "but prior to execution of 'tools.dev.w1_s4.c1_archive'; "
        "this may result in unpredictable behaviour\n"
    )
    _assert_clean_c1_cli_json(
        returncode=0,
        stdout=_Redacted(ok_line),
        stderr=_Redacted(valid_runpy_warn),
        expected_status="C1_ARCHIVED",
        expected_archive_id="c1-arch-test-0001",
        expected_files=REAL_C1_FILES,
        expected_bytes=REAL_C1_BYTES,
        forbidden_texts=forbidden,
    )
    for bad_warn in (
        f"prefix {valid_runpy_warn}",
        f"{valid_runpy_warn.rstrip()} trailing\n",
        valid_runpy_warn + valid_runpy_warn,
        "unrelated warning found in sys.modules after import\n",
    ):
        with pytest.raises(AssertionError, match="unexpected stderr"):
            _assert_clean_c1_cli_json(
                returncode=0,
                stdout=_Redacted(ok_line),
                stderr=_Redacted(bad_warn),
                expected_status="C1_ARCHIVED",
                expected_archive_id="c1-arch-test-0001",
                expected_files=REAL_C1_FILES,
                expected_bytes=REAL_C1_BYTES,
                forbidden_texts=forbidden,
            )

    with pytest.raises(AssertionError, match="leaked into CLI stdout") as exc_leak:
        _assert_clean_c1_cli_json(
            returncode=0,
            stdout=_Redacted(canary_box.unwrap() + "\n"),
            stderr=_Redacted(""),
            expected_status="C1_ARCHIVED",
            expected_archive_id="c1-arch-test-0001",
            expected_files=REAL_C1_FILES,
            expected_bytes=REAL_C1_BYTES,
            forbidden_texts=forbidden,
        )
    assert canary_box.unwrap() not in str(exc_leak.getrepr(style="long", showlocals=True))

    err_line = json.dumps({"code": "ARCHIVE_CONFLICT", "hold": True, "status": "ERROR"}, sort_keys=True, separators=(",", ":")) + "\n"
    _assert_clean_c1_cli_error(
        returncode=4,
        stdout=_Redacted(err_line),
        stderr=_Redacted(""),
        expected_rc=4,
        expected_code="ARCHIVE_CONFLICT",
        forbidden_texts=forbidden,
    )
    with pytest.raises(AssertionError, match="unexpected stderr"):
        _assert_clean_c1_cli_error(
            returncode=4,
            stdout=_Redacted(err_line),
            stderr=_Redacted("noisy unexpected stderr\n"),
            expected_rc=4,
            expected_code="ARCHIVE_CONFLICT",
            forbidden_texts=forbidden,
        )
    with pytest.raises(AssertionError, match="leaked into CLI error stderr") as exc_e:
        _assert_clean_c1_cli_error(
            returncode=4,
            stdout=_Redacted(err_line),
            stderr=_Redacted(bearer_box.unwrap() + "\n"),
            expected_rc=4,
            expected_code="ARCHIVE_CONFLICT",
            forbidden_texts=forbidden,
        )
    assert bearer_box.unwrap() not in str(exc_e.getrepr(style="long", showlocals=True))
    with pytest.raises(AssertionError, match="not valid JSON"):
        _assert_clean_c1_cli_error(
            returncode=4,
            stdout=_Redacted("not-json\n"),
            stderr=_Redacted(""),
            expected_rc=4,
            expected_code="ARCHIVE_CONFLICT",
            forbidden_texts=forbidden,
        )

    inv_line = json.dumps({"bytes": REAL_C1_BYTES, "files": REAL_C1_FILES, "hold": True, "status": "INVENTORIED"}, sort_keys=True, separators=(",", ":")) + "\n"
    _assert_clean_inventory_cli_json(
        returncode=0,
        stdout=_Redacted(inv_line),
        stderr=_Redacted(""),
        expected_status="INVENTORIED",
        expected_files=REAL_C1_FILES,
        expected_bytes=REAL_C1_BYTES,
        forbidden_texts=forbidden,
    )
    with pytest.raises(AssertionError, match="unexpected stderr"):
        _assert_clean_inventory_cli_json(
            returncode=0,
            stdout=_Redacted(inv_line),
            stderr=_Redacted(valid_runpy_warn),
            expected_status="INVENTORIED",
            expected_files=REAL_C1_FILES,
            expected_bytes=REAL_C1_BYTES,
            forbidden_texts=forbidden,
        )
    with pytest.raises(AssertionError, match="unexpected stderr"):
        _assert_clean_c1_cli_error(
            returncode=4,
            stdout=_Redacted(err_line),
            stderr=_Redacted("unrelated found in sys.modules after import\n"),
            expected_rc=4,
            expected_code="ARCHIVE_CONFLICT",
            forbidden_texts=forbidden,
        )
    with pytest.raises(AssertionError, match="leaked into inventory stdout"):
        _assert_clean_inventory_cli_json(
            returncode=0,
            stdout=_Redacted(bearer_box.unwrap() + "\n"),
            stderr=_Redacted(""),
            expected_status="INVENTORIED",
            expected_files=REAL_C1_FILES,
            expected_bytes=REAL_C1_BYTES,
            forbidden_texts=forbidden,
        )

    # _git_oracle must redact TimeoutExpired command args.
    def _timeout_run(*_a: Any, **_kw: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd=["git", canary_box.unwrap()], timeout=1)

    monkeypatch.setattr(subprocess, "run", _timeout_run)
    with pytest.raises(AssertionError, match="subprocess_error") as exc_to:
        _git_oracle(REPO_ROOT, "cat-file", "-e", canary_box.unwrap())
    assert canary_box.unwrap() not in str(exc_to.getrepr(style="long", showlocals=True))

    # _read_stream_bounded overflow check.
    class _BigStream:
        def chunks(self) -> Iterator[bytes]:
            yield b"a" * 10
            yield b"b" * 10

    with pytest.raises(AssertionError, match="exceeded max_bytes bound"):
        _read_stream_bounded(_BigStream(), max_bytes=15)

    # L1: real http.client.HTTPResponse framing tests (Content-Length, Unicode CL, close-delimited, chunked).
    class _MemSock:
        def __init__(self, raw: bytes) -> None:
            self._buf = io.BytesIO(raw)

        def makefile(self, *_a: Any, **_kw: Any) -> io.BytesIO:
            return self._buf

    def _mk_http_resp(raw_wire: bytes) -> http.client.HTTPResponse:
        r = http.client.HTTPResponse(_MemSock(raw_wire))  # type: ignore[arg-type]
        r.begin()
        return r

    exact_body = b"x" * _MAX_RAW_RESPONSE_BYTES
    is_over_exact, got_exact = _read_bounded_http_body(
        _mk_http_resp(f"HTTP/1.1 200 OK\r\nContent-Length: {_MAX_RAW_RESPONSE_BYTES}\r\n\r\n".encode("ascii") + exact_body),
        max_bytes=_MAX_RAW_RESPONSE_BYTES,
    )
    assert not is_over_exact and len(got_exact) == _MAX_RAW_RESPONSE_BYTES
    is_over_big, _ = _read_bounded_http_body(
        _mk_http_resp(f"HTTP/1.1 200 OK\r\nContent-Length: {_MAX_RAW_RESPONSE_BYTES + 1}\r\n\r\n".encode("ascii") + b"x" * (_MAX_RAW_RESPONSE_BYTES + 1)),
        max_bytes=_MAX_RAW_RESPONSE_BYTES,
    )
    assert is_over_big

    for unicode_cl in ("٢", "²"):
        class _UniResp:
            length: int | None = None

            def getheader(self, name: str, _v: str = unicode_cl) -> str | None:
                return _v if name.lower() == "content-length" else None

            def read(self, _n: int) -> bytes:
                raise AssertionError("must reject non-ASCII Content-Length before reading")

        ov_u, _ = _read_bounded_http_body(_UniResp(), max_bytes=_MAX_RAW_RESPONSE_BYTES)
        assert ov_u

    # Close-delimited small valid JSON passes; 65,537 B with valid JSON prefix fails closed.
    ov_cl_ok, got_cl_ok = _read_bounded_http_body(
        _mk_http_resp(b'HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n{"permissions":[]}'),
        max_bytes=_MAX_RAW_RESPONSE_BYTES,
    )
    assert not ov_cl_ok and got_cl_ok == b'{"permissions":[]}'
    ov_cl_big, _ = _read_bounded_http_body(
        _mk_http_resp(b'HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n{"permissions":[]}' + b" " * _MAX_RAW_RESPONSE_BYTES),
        max_bytes=_MAX_RAW_RESPONSE_BYTES,
    )
    assert ov_cl_big

    # Chunked small valid JSON passes; exact 65,536 B & 65,537 B fail closed on ambiguous ceiling.
    small_json = b'{"permissions":[]}'
    chunked_small = f"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n{len(small_json):x}\r\n".encode("ascii") + small_json + b"\r\n0\r\n\r\n"
    ov_ck_ok, got_ck_ok = _read_bounded_http_body(_mk_http_resp(chunked_small), max_bytes=_MAX_RAW_RESPONSE_BYTES)
    assert not ov_ck_ok and got_ck_ok == small_json
    for ck_size in (_MAX_RAW_RESPONSE_BYTES, _MAX_RAW_RESPONSE_BYTES + 1):
        ck_body = b"x" * ck_size
        ck_wire = f"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n{ck_size:x}\r\n".encode("ascii") + ck_body + b"\r\n0\r\n\r\n"
        ov_ck_ceil, _ = _read_bounded_http_body(_mk_http_resp(ck_wire), max_bytes=_MAX_RAW_RESPONSE_BYTES)
        assert ov_ck_ceil

    # L1: conflicting Transfer-Encoding + Content-Length must fail closed before reading body.
    dual_prefix = b'{"permissions":["storage.objects.get","storage.objects.list"]}'
    dual_body = dual_prefix + b" " * (_MAX_RAW_RESPONSE_BYTES + 1 - len(dual_prefix))
    dual_wire = (
        f"HTTP/1.1 200 OK\r\nContent-Length: {_MAX_RAW_RESPONSE_BYTES}\r\nTransfer-Encoding: chunked\r\n\r\n"
        f"{len(dual_body):x}\r\n"
    ).encode("ascii") + dual_body + b"\r\n0\r\n\r\n"
    ov_dual_big, _ = _read_bounded_http_body(_mk_http_resp(dual_wire), max_bytes=_MAX_RAW_RESPONSE_BYTES)
    assert ov_dual_big

    dual_small_wire = (
        f"HTTP/1.1 200 OK\r\nContent-Length: {len(small_json)}\r\nTransfer-Encoding: chunked\r\n\r\n"
        f"{len(small_json):x}\r\n"
    ).encode("ascii") + small_json + b"\r\n0\r\n\r\n"
    ov_dual_small, _ = _read_bounded_http_body(_mk_http_resp(dual_small_wire), max_bytes=_MAX_RAW_RESPONSE_BYTES)
    assert ov_dual_small

    class _DualIamConn:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            pass

        def request(self, *_a: Any, **_kw: Any) -> None:
            pass

        def getresponse(self) -> http.client.HTTPResponse:
            return _mk_http_resp(dual_small_wire)

        def close(self) -> None:
            pass

    monkeypatch.setattr(http.client, "HTTPSConnection", _DualIamConn)
    with pytest.raises(AssertionError, match="exceeded size bound"):
        _query_bucket_iam_permissions(DEFAULT_NONPROD_BUCKET, bearer_box)

    # Duplicate Content-Length rejection (both real HTTPResponse and stub masking via getheader).
    dup_cl_wire = (
        f"HTTP/1.1 200 OK\r\nContent-Length: {len(small_json)}\r\nContent-Length: {len(small_json) + 5}\r\n\r\n"
    ).encode("ascii") + small_json
    ov_dup_real, _ = _read_bounded_http_body(_mk_http_resp(dup_cl_wire), max_bytes=_MAX_RAW_RESPONSE_BYTES)
    assert ov_dup_real

    class _DupClHeaders:
        def get_all(self, name: str) -> list[str] | None:
            return ["18", "65537"] if name.lower() == "content-length" else None

    class _DupClStub:
        headers = _DupClHeaders()

        def getheader(self, name: str) -> str | None:
            return "18" if name.lower() == "content-length" else None

        def read(self, _n: int) -> bytes:
            raise AssertionError("must reject duplicate Content-Length before reading")

    ov_dup_stub, _ = _read_bounded_http_body(_DupClStub(), max_bytes=_MAX_RAW_RESPONSE_BYTES)
    assert ov_dup_stub

    # M1: full query-to-verification path rejects unexpected response permission and malformed entries.
    def _mk_iam_conn(payload_bytes: bytes) -> type:
        class _FakeConn:
            def __init__(self, *_a: Any, **_kw: Any) -> None:
                pass

            def request(self, *_a: Any, **_kw: Any) -> None:
                pass

            def getresponse(self) -> http.client.HTTPResponse:
                return _mk_http_resp(f"HTTP/1.1 200 OK\r\nContent-Length: {len(payload_bytes)}\r\n\r\n".encode("ascii") + payload_bytes)

            def close(self) -> None:
                pass

        return _FakeConn

    monkeypatch.setattr(http.client, "HTTPSConnection", _mk_iam_conn(b'{"permissions":["storage.objects.get","storage.objects.customMutate"]}'))
    with pytest.raises(AssertionError, match="unexpected permission"):
        _query_bucket_iam_permissions(DEFAULT_NONPROD_BUCKET, bearer_box)
    monkeypatch.setattr(http.client, "HTTPSConnection", _mk_iam_conn(b'{"permissions":[123]}'))
    with pytest.raises(AssertionError, match="malformed testIamPermissions"):
        _query_bucket_iam_permissions(DEFAULT_NONPROD_BUCKET, bearer_box)

    # _query_bucket_iam_permissions / _gcs_raw_request bearer non-disclosure under showlocals.
    class _ErrConn:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            pass

        def request(self, *_a: Any, **_kw: Any) -> None:
            raise OSError(f"boom {bearer_box.unwrap()}")

        def close(self) -> None:
            pass

    monkeypatch.setattr(http.client, "HTTPSConnection", _ErrConn)
    with pytest.raises(AssertionError, match="testIamPermissions transport") as exc_iam:
        _query_bucket_iam_permissions(DEFAULT_NONPROD_BUCKET, bearer_box)
    assert bearer_box.unwrap() not in str(exc_iam.getrepr(style="long", showlocals=True))
    with pytest.raises(AssertionError, match="raw GCS probe transport") as exc_raw:
        _gcs_raw_request("POST", "/upload/test", bearer=bearer_box, body=b"x")
    assert bearer_box.unwrap() not in str(exc_raw.getrepr(style="long", showlocals=True))

    # H4: _strict_priv_dir (remnant, simultaneous body+cleanup, initial lstat failure, disappearance, identity swap, GPG exit 1).
    real_rmtree = shutil.rmtree
    real_lstat = os.lstat
    created_holder: list[Path] = []
    with pytest.raises(AssertionError, match="remnant remained"):
        monkeypatch.setattr(shutil, "rmtree", lambda *_a, **_kw: None)
        with _strict_priv_dir("mbs4e2test-") as d:
            created_holder.append(d)
    assert len(created_holder) == 1 and created_holder[0].is_dir()
    real_rmtree(created_holder[0])

    with pytest.raises(RuntimeError, match="primary-boom") as exc_both:
        monkeypatch.setattr(shutil, "rmtree", lambda *_a, **_kw: None)
        with _strict_priv_dir("mbs4e2both-") as d2:
            created_holder.append(d2)
            raise RuntimeError("primary-boom")
    assert any("remnant remained" in note for note in getattr(exc_both.value, "__notes__", ()))
    real_rmtree(created_holder[1])

    rmtree_called = False

    def _track_rmtree(_p: Any) -> None:
        nonlocal rmtree_called
        rmtree_called = True

    iso_init = tmp_path / "iso_init"
    iso_init.mkdir(mode=0o700)
    sibling = tmp_path / "sibling"
    sibling.mkdir(mode=0o700)
    sentinel_dir = sibling / "mbs4e2init-keep"
    sentinel_dir.mkdir(mode=0o700)
    monkeypatch.setattr(shutil, "rmtree", _track_rmtree)
    monkeypatch.setattr(os, "lstat", lambda _p: (_ for _ in ()).throw(OSError("init lstat fail")))
    with pytest.raises(OSError, match="init lstat fail") as exc_init:
        with _strict_priv_dir("mbs4e2init-", parent=iso_init):
            pass
    assert not rmtree_called
    assert any("identity unverified" in note for note in getattr(exc_init.value, "__notes__", ()))
    monkeypatch.setattr(os, "lstat", real_lstat)
    monkeypatch.setattr(shutil, "rmtree", real_rmtree)
    assert sentinel_dir.is_dir()

    with pytest.raises(AssertionError, match="unexpectedly disappeared"):
        with _strict_priv_dir("mbs4e2gone-", parent=tmp_path) as d_gone:
            real_rmtree(d_gone)

    iso_cm = tmp_path / "iso_cm"
    iso_cm.mkdir(mode=0o700)
    real_chmod = os.chmod
    monkeypatch.setattr(os, "chmod", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("chmod boom")))
    with pytest.raises(OSError, match="chmod boom") as exc_cm:
        with _strict_priv_dir("mbs4e2cm-", parent=iso_cm):
            pass
    monkeypatch.setattr(os, "chmod", real_chmod)
    assert not any("teardown cleanup failure" in note for note in getattr(exc_cm.value, "__notes__", ()))
    assert list(iso_cm.iterdir()) == []

    fake_swap = tmp_path / "swap-target"
    fake_swap.mkdir(mode=0o700)
    rmtree_called = False
    monkeypatch.setattr(shutil, "rmtree", _track_rmtree)
    with pytest.raises(AssertionError, match="identity changed"):
        with _strict_priv_dir("mbs4e2swap-") as d_swap:
            created_holder.append(d_swap)
            d_swap.rename(tmp_path / "orig-moved")
            fake_swap.rename(d_swap)
    assert not rmtree_called
    monkeypatch.setattr(shutil, "rmtree", real_rmtree)
    real_rmtree(tmp_path / "orig-moved")
    real_rmtree(created_holder[-1])

    # Strict GPG teardown checks nonzero exit status.
    class _Rc1:
        returncode = 1

    monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw: _Rc1())
    prim = RuntimeError("outer")
    assert _safe_kill_gpg_home(tmp_path, prim) == "gpg-agent teardown failed"
    assert any("gpg-agent teardown failed" in note for note in getattr(prim, "__notes__", ()))


def test_s4e2_manifest_receipt_and_audit_helpers(tmp_path: Path) -> None:
    leaf_name_box = _Redacted(f"leaf_{secrets.token_hex(4)}.bin")
    canary_path_box = _Redacted(f"nested/{leaf_name_box.unwrap()}")
    canary_blob_box = _Redacted(f"payload-{secrets.token_hex(6)}".encode("ascii"))
    canary_sha_upper = hashlib.sha256(canary_blob_box.unwrap()).hexdigest().upper()
    exp_map = _Redacted({canary_path_box.unwrap(): ("100644", canary_blob_box.unwrap())})

    # Dual manifest divergence redaction.
    m1 = tmp_path / "m1"
    m2 = tmp_path / "m2"
    m1.mkdir()
    m2.mkdir()
    (m1 / "c1-manifest.json").write_bytes(canary_path_box.unwrap().encode("utf-8"))
    (m2 / "c1-manifest.json").write_bytes(b"other")
    with pytest.raises(AssertionError, match="diverged") as exc_m:
        _verify_dual_manifests_equal(m1, m2)
    assert canary_path_box.unwrap() not in str(exc_m.getrepr(style="long", showlocals=True))

    # Receipt checks: malformed JSON, nested basename leak, uppercase SHA leak, bad KMS version.
    with pytest.raises(AssertionError, match="JSON validation") as exc_r1:
        _verify_remote_receipt(
            _Redacted(b"not-json-" + canary_blob_box.unwrap()),
            expected_map=exp_map,
            expected_disposition=DEFAULT_DISPOSITION_REF,
            expected_kms_prefix=DEFAULT_NONPROD_KMS_PREFIX,
            min_retention_seconds=MIN_RETENTION_SECONDS,
        )
    assert canary_blob_box.unwrap().decode("ascii") not in str(exc_r1.getrepr(style="long", showlocals=True))

    with pytest.raises(AssertionError, match="leaked into remote receipt"):
        _verify_remote_receipt(
            _Redacted(f'{{"payload":{{"note":"{leaf_name_box.unwrap()}"}}}}'.encode("ascii")),
            expected_map=exp_map,
            expected_disposition=DEFAULT_DISPOSITION_REF,
            expected_kms_prefix=DEFAULT_NONPROD_KMS_PREFIX,
            min_retention_seconds=MIN_RETENTION_SECONDS,
        )

    with pytest.raises(AssertionError, match="leaked into remote receipt"):
        _verify_remote_receipt(
            _Redacted(f'{{"payload":{{"note":"{canary_sha_upper}"}}}}'.encode("ascii")),
            expected_map=exp_map,
            expected_disposition=DEFAULT_DISPOSITION_REF,
            expected_kms_prefix=DEFAULT_NONPROD_KMS_PREFIX,
            min_retention_seconds=MIN_RETENTION_SECONDS,
        )

    bad_kms_rcpt = json.dumps(
        {
            "payload": {
                "disposition_ref": DEFAULT_DISPOSITION_REF,
                "file_count": REAL_C1_FILES,
                "total_bytes": REAL_C1_BYTES,
                "hold": True,
                "manifest_object": {"kms_key_name": f"{DEFAULT_NONPROD_KMS_PREFIX}/cryptoKeyVersions/0", "retention_duration_seconds": MIN_RETENTION_SECONDS},
                "bundle_object": {"kms_key_name": f"{DEFAULT_NONPROD_KMS_PREFIX}/cryptoKeyVersions/1", "retention_duration_seconds": MIN_RETENTION_SECONDS},
            }
        }
    ).encode("utf-8")
    with pytest.raises(AssertionError, match="governance or disposition verification failed"):
        _verify_remote_receipt(
            _Redacted(bad_kms_rcpt),
            expected_map=exp_map,
            expected_disposition=DEFAULT_DISPOSITION_REF,
            expected_kms_prefix=DEFAULT_NONPROD_KMS_PREFIX,
            min_retention_seconds=MIN_RETENTION_SECONDS,
        )

    # Reconstruction audit: valid tree, symlink rejected before open, FIFO rejected before open, wrong mode.
    good = tmp_path / "good"
    good.mkdir(mode=0o700)
    os.chmod(good, 0o700)
    sub = good / "nested"
    sub.mkdir(mode=0o700)
    os.chmod(sub, 0o700)
    leaf = sub / leaf_name_box.unwrap()
    leaf.write_bytes(canary_blob_box.unwrap())
    os.chmod(leaf, 0o600)
    _audit_reconstructed_dir(good, expected_map=exp_map)

    sym_dir = tmp_path / "sym"
    sym_dir.mkdir(mode=0o700)
    os.chmod(sym_dir, 0o700)
    os.symlink(leaf, sym_dir / "link.bin")
    with pytest.raises(AssertionError, match="symlink rejected"):
        _audit_reconstructed_dir(sym_dir, expected_map=exp_map)

    fifo_dir = tmp_path / "fifo"
    fifo_dir.mkdir(mode=0o700)
    os.chmod(fifo_dir, 0o700)
    os.mkfifo(fifo_dir / "pipe.bin", 0o600)
    with pytest.raises(AssertionError, match="non-regular entry rejected"):
        _audit_reconstructed_dir(fifo_dir, expected_map=exp_map)

    os.chmod(leaf, 0o644)
    with pytest.raises(AssertionError, match="mode or link count invalid"):
        _audit_reconstructed_dir(good, expected_map=exp_map)


    # M4: unexpected empty root dir, unexpected nested empty dir, unreadable dir.
    extra_dir = good / "extra_empty"
    extra_dir.mkdir(mode=0o700)
    os.chmod(extra_dir, 0o700)
    os.chmod(leaf, 0o600)
    with pytest.raises(AssertionError, match="unexpected directory rejected"):
        _audit_reconstructed_dir(good, expected_map=exp_map)
    os.rmdir(extra_dir)

    extra_nested = sub / "nested_empty"
    extra_nested.mkdir(mode=0o700)
    os.chmod(extra_nested, 0o700)
    with pytest.raises(AssertionError, match="unexpected directory rejected"):
        _audit_reconstructed_dir(good, expected_map=exp_map)
    os.rmdir(extra_nested)

    os.chmod(sub, 0o000)
    try:
        with pytest.raises(AssertionError, match="directory mode invalid"):
            _audit_reconstructed_dir(good, expected_map=exp_map)
    finally:
        os.chmod(sub, 0o700)

    # H1: _assert_dir_empty & _assert_redacted_bytes_equal hide names/bytes.
    empty_check = tmp_path / "empty_check"
    empty_check.mkdir(mode=0o700)
    _assert_dir_empty(empty_check)
    empty_canary_box = _Redacted(f"entry_{secrets.token_hex(4)}.bin")
    (empty_check / empty_canary_box.unwrap()).write_bytes(b"z")
    with pytest.raises(AssertionError, match="not empty") as exc_ne:
        _assert_dir_empty(empty_check)
    assert empty_canary_box.unwrap() not in str(exc_ne.getrepr(style="long", showlocals=True))

    with pytest.raises(AssertionError, match="status changed") as exc_eq:
        _assert_redacted_bytes_equal(_Redacted(b"a"), _Redacted(canary_blob_box.unwrap()), message="status changed")
    assert canary_blob_box.unwrap().decode("ascii") not in str(exc_eq.getrepr(style="long", showlocals=True))


def test_s4e2_runbook_and_log_sanitization() -> None:
    """Verify runbook (S4-S7), Coding Log (W1-S4e-2/3/4), ROS retirement README, and test sanitization."""
    if not RUNBOOK_PATH.is_file():
        raise AssertionError("missing docs/operations/W1_S4E_C1_ARCHIVE.md")
    if not CODING_LOG_PATH.is_file():
        raise AssertionError("missing W1-S4 Coding Log")

    runbook_box = _Redacted(RUNBOOK_PATH.read_text(encoding="utf-8"))
    if "until separate `W1-S4e-2`" in runbook_box.unwrap():
        raise AssertionError("stale W1-S4e-2 banner in runbook intro")
    runbook_s4_box = _extract_markdown_section(runbook_box, "## 4. ")
    runbook_s5_box = _extract_markdown_section(runbook_box, "## 5. ")
    runbook_s6_box = _extract_markdown_section(runbook_box, "## 6. ")
    runbook_s7_box = _extract_markdown_section(runbook_box, "## 7. ")
    log_box = _Redacted(CODING_LOG_PATH.read_text(encoding="utf-8"))
    log_s4e2_box = _extract_markdown_section(log_box, "## W1-S4e-2 ")
    log_s4e3_box = _extract_markdown_section(log_box, "## W1-S4e-3 ")
    log_s4e4_box = _extract_markdown_section(log_box, "## W1-S4e-4 ")
    ros_readme_path = REPO_ROOT / "services/ros/scripts/README.md"
    if not ros_readme_path.is_file():
        raise AssertionError("missing services/ros/scripts/README.md")
    ros_readme_box = _Redacted(ros_readme_path.read_text(encoding="utf-8"))

    for required in ("c1-arch-20261230-0001", "1798642084520043", "releases/c1"):
        if required not in runbook_s6_box.unwrap():
            raise AssertionError(f"missing {required} in Gate 1 runbook Section 6")
        if required not in log_s4e3_box.unwrap():
            raise AssertionError(f"missing {required} in W1-S4e-3 Coding Log section")
    for required in ("59", "25,657,354", "services/ros/scripts/README.md"):
        if required not in runbook_s7_box.unwrap():
            raise AssertionError(f"missing {required} in Gate 2 runbook Section 7")
        if required not in log_s4e4_box.unwrap():
            raise AssertionError(f"missing {required} in W1-S4e-4 Coding Log section")

    for required in (
        "W1-S4e-2",
        DEFAULT_DISPOSITION_REF,
        DEFAULT_NONPROD_BUCKET,
        "munbon-c1-archive-writer",
        "munbon-c1-archive-verifier",
        "storage.objects.list",
        "W1_S4E2_RUN_LIVE_GCS_LAB=1",
        "59",
        "25,657,354",
    ):
        if required not in runbook_s5_box.unwrap():
            raise AssertionError(f"missing {required} in W1-S4e-2 runbook Section 5")
        if required not in log_s4e2_box.unwrap():
            raise AssertionError(f"missing {required} in W1-S4e-2 Coding Log section")

    _assert_durable_preservation_gate(runbook_s4_box, log_s4e2_box)

    # H3 clause-only mutation tests: mutate ONLY the governing clause while keeping incidental mentions intact.
    def _mutate_single_line(src: str, prefix: str, drop: str) -> str:
        out_lines: list[str] = []
        changed = False
        for ln in src.splitlines(keepends=True):
            if not changed and ln.lstrip().startswith(prefix):
                updated = re.sub(re.escape(drop), "REMOVED", ln, count=1, flags=re.IGNORECASE)
                assert updated != ln, f"phrase not found in clause {prefix}"
                out_lines.append(updated)
                changed = True
            else:
                out_lines.append(ln)
        assert changed, f"clause {prefix} not found"
        return "".join(out_lines)

    for prefix, drop in (
        ("- **`W1-S4e-2`", "disposable qualification artifacts"),
        ("1. ", "durable preservation archive"),
        ("1. ", "durable offline recovery-key custody"),
        ("1. ", "independent signing/verification key retention"),
        ("2. ", "retained archive id"),
        ("2. ", "receipt generation"),
        ("2. ", "independent"),
        ("2. ", "59/59 reconstruction"),
        ("2. ", "after the uploader session"),
    ):
        mutated_s4 = _Redacted(_mutate_single_line(runbook_s4_box.unwrap(), prefix, drop))
        with pytest.raises(AssertionError, match="missing Section 4 preservation requirement"):
            _assert_durable_preservation_gate(mutated_s4, log_s4e2_box)

    for drop in (
        "disposable qualification artifacts",
        "durable offline recovery-key custody",
        "retained archive id/generation",
        "/generation",
        "independent post-session reconstruction",
    ):
        mutated_log = _Redacted(_mutate_single_line(log_s4e2_box.unwrap(), "- **Boundary:**", drop))
        with pytest.raises(AssertionError, match="missing Coding Log preservation requirement"):
            _assert_durable_preservation_gate(runbook_s4_box, mutated_log)

    # H1: missing heading in _extract_markdown_section must not expose document contents even with tbfilter=False / capture_locals=True.
    doc_sentinel_box = _Redacted(f"# Doc\nsecret_{secrets.token_hex(6)}\n")
    with pytest.raises(AssertionError, match="missing required section heading") as exc_hdr:
        _extract_markdown_section(doc_sentinel_box, "## Absent")
    if doc_sentinel_box.unwrap().splitlines()[1] in str(exc_hdr.getrepr(style="long", showlocals=True, tbfilter=False)):
        raise AssertionError("missing-heading pytest repr exposed document sentinel")
    if doc_sentinel_box.unwrap().splitlines()[1] in "".join(
        traceback.TracebackException.from_exception(exc_hdr.value, capture_locals=True).format()
    ):
        raise AssertionError("missing-heading traceback capture_locals exposed document sentinel")

    # Verify section slicing stops at next '## ' heading and sanitization catches all M2 mutations.
    sliced_box = _extract_markdown_section(_Redacted("## Target\nclean\n## Later\nfoo@example.com\n"), "## Target")
    assert "Later" not in sliced_box.unwrap() and "@" not in sliced_box.unwrap()
    for ip_sample in (
        "Host 192.0.2.42.",
        "host_10.20.30.40_end",
        "(192.0.2.42)",
        "`192.0.2.42`",
    ):
        with pytest.raises(AssertionError, match="IPv4 literal"):
            _check_text_sanitization(_Redacted(ip_sample), expected_map=None, label="unit")
    # 5-octet dotted numeric sequence must NOT be misclassified as IPv4.
    _check_text_sanitization(_Redacted("oid 1.2.3.4.5"), expected_map=None, label="unit")

    with pytest.raises(AssertionError, match="64-hex digest"):
        _check_text_sanitization(_Redacted("prefix " + ("A" * 64) + " suffix"), expected_map=None, label="unit")
    canary_san = _Redacted(f"leaf_{secrets.token_hex(4)}.csv")
    with pytest.raises(AssertionError, match="leaked into unit") as exc_san:
        _check_text_sanitization(
            _Redacted(f"mentions {canary_san.unwrap()}"),
            expected_map=_Redacted({f"dir/{canary_san.unwrap()}": ("100644", b"x")}),
            label="unit",
        )
    assert canary_san.unwrap() not in str(exc_san.getrepr(style="long", showlocals=True))

    expected_map: _Redacted | None = None
    if _has_pinned_c1_source(REPO_ROOT):
        expected_map = _load_c1_expected_map(REPO_ROOT, REAL_C1_SOURCE, _real_roots_from_source())
        _assert_expected_map_counts(expected_map, expected_files=REAL_C1_FILES, expected_bytes=REAL_C1_BYTES)

    _check_text_sanitization(runbook_s4_box, expected_map=expected_map, label="runbook Section 4")
    _check_text_sanitization(runbook_s5_box, expected_map=expected_map, label="runbook Section 5")
    _check_text_sanitization(runbook_s6_box, expected_map=expected_map, label="runbook Section 6")
    _check_text_sanitization(runbook_s7_box, expected_map=expected_map, label="runbook Section 7")
    _check_text_sanitization(log_s4e2_box, expected_map=expected_map, label="W1-S4e-2 Coding Log section")
    _check_text_sanitization(log_s4e3_box, expected_map=expected_map, label="W1-S4e-3 Coding Log section")
    _check_text_sanitization(log_s4e4_box, expected_map=expected_map, label="W1-S4e-4 Coding Log section")
    _check_text_sanitization(ros_readme_box, expected_map=expected_map, label="services/ros/scripts/README.md")
    if _EMAIL_RE.search(runbook_box.unwrap()) is not None:
        raise AssertionError("email literal found in W1_S4E_C1_ARCHIVE.md")
    if _IPV4_STRICT_RE.search(runbook_box.unwrap()) is not None:
        raise AssertionError("IPv4 literal found in W1_S4E_C1_ARCHIVE.md")

    total = _scan_blobs_with_repo_scanner(
        [
            (str(Path(__file__).resolve().relative_to(REPO_ROOT)), Path(__file__).resolve().read_bytes()),
            (str(RUNBOOK_PATH.relative_to(REPO_ROOT)), RUNBOOK_PATH.read_bytes()),
            (str(ros_readme_path.relative_to(REPO_ROOT)), ros_readme_path.read_bytes()),
            (str(CODING_LOG_PATH.relative_to(REPO_ROOT)), CODING_LOG_PATH.read_bytes()),
        ]
    )
    assert total == 0, f"unexpected secret-scanner findings: {total}"


# ---------------------------------------------------------------------------
# Opt-in live restricted GCS Track C1 archive & 59/59 reconstruction drill
# ---------------------------------------------------------------------------


def test_s4e2_live_gcs_c1_archive_and_59_file_reconstruction() -> None:
    """Opt-in live non-prod restricted GCS qualification proving 59/59 byte-exact reconstruction."""
    if not _LIVE_ENABLED:
        # Offline safe guard (0 skipped in CI).
        assert (REPO_ROOT / "tools/dev/w1_s4/c1_archive.py").is_file()
        assert RUNBOOK_PATH.is_file()
        return

    _require_live_prereqs()
    # Validate targets & exact approved disposition BEFORE minting any credentials.
    bucket, run_prefix, kms_prefix, writer_sa, verifier_sa, disp_ref = _live_config()
    status_before = _git_oracle(REPO_ROOT, "status", "--porcelain", "-z")
    store_id = f"gs://{bucket}/{run_prefix}"
    archive_id = f"c1-arch-s4e2-{secrets.token_hex(4)}"

    writer_tp = GcloudImpersonatedTokenProvider(writer_sa)
    verifier_tp = GcloudImpersonatedTokenProvider(verifier_sa)
    writer_bearer = _Redacted(writer_tp.get_access_token())
    verifier_bearer = _Redacted(verifier_tp.get_access_token())

    # Step 1: Effective IAM separation check + live HTTP 403 verifier-write probe.
    writer_perms = _query_bucket_iam_permissions(bucket, writer_bearer)
    verifier_perms = _query_bucket_iam_permissions(bucket, verifier_bearer)
    _verify_effective_iam(writer_perms, verifier_perms)
    probe_name = quote(f"{run_prefix}/iam-probe-{secrets.token_hex(4)}", safe="")
    verifier_upload_status = _gcs_raw_request(
        "POST",
        f"/upload/storage/v1/b/{quote(bucket, safe='')}/o?uploadType=media&name={probe_name}",
        bearer=verifier_bearer,
        body=b"denied",
    )
    assert verifier_upload_status == 403, f"expected verifier upload HTTP 403, got {verifier_upload_status}"

    # Prepare oracle map & forbidden redaction box privately inside _Redacted wrappers.
    expected_map = _load_c1_expected_map(REPO_ROOT, REAL_C1_SOURCE, _real_roots_from_source())
    _assert_expected_map_counts(expected_map, expected_files=REAL_C1_FILES, expected_bytes=REAL_C1_BYTES)
    forbidden = _build_forbidden_box(expected_map, writer_bearer, verifier_bearer)

    with (
        _strict_priv_dir("munbon-c1", alphanumeric_dot=True) as mdir1,
        _strict_priv_dir("munbon-c1", alphanumeric_dot=True) as mdir2,
        _strict_priv_dir("mbs4e2k-") as kdir,
        _strict_priv_dir("mbs4e2c-") as cfg_dir,
        _strict_priv_dir("mbs4e2o-") as out_dir,
    ):
        gpg_home: Path | None = None
        primary_exc: BaseException | None = None
        try:
            # Step 2: Double-generate and cross-verify private manifest via tools/dev/c1_inventory.py.
            inv_tool = str(REPO_ROOT / "tools/dev/c1_inventory.py")
            rc_inv, out_inv, err_inv = _run_cli(
                [sys.executable, "-I", "-B", inv_tool, "inventory", "--repo", str(REPO_ROOT), "--source", REAL_C1_SOURCE]
            )
            _assert_clean_inventory_cli_json(
                returncode=rc_inv,
                stdout=out_inv,
                stderr=err_inv,
                expected_status="INVENTORIED",
                expected_files=REAL_C1_FILES,
                expected_bytes=REAL_C1_BYTES,
                forbidden_texts=forbidden,
            )
            for md in (mdir1, mdir2):
                rc_m, out_m, err_m = _run_cli(
                    [sys.executable, "-I", "-B", inv_tool, "manifest", "--repo", str(REPO_ROOT), "--source", REAL_C1_SOURCE, "--out-dir", str(md)]
                )
                _assert_clean_inventory_cli_json(
                    returncode=rc_m,
                    stdout=out_m,
                    stderr=err_m,
                    expected_status="MANIFEST_CREATED",
                    expected_files=REAL_C1_FILES,
                    expected_bytes=REAL_C1_BYTES,
                    forbidden_texts=forbidden,
                )
                rc_v, out_v, err_v = _run_cli(
                    [sys.executable, "-I", "-B", inv_tool, "verify", "--repo", str(REPO_ROOT), "--source", REAL_C1_SOURCE, "--manifest", str(md / "c1-manifest.json")]
                )
                _assert_clean_inventory_cli_json(
                    returncode=rc_v,
                    stdout=out_v,
                    stderr=err_v,
                    expected_status="LOCAL_VERIFIED",
                    expected_files=REAL_C1_FILES,
                    expected_bytes=REAL_C1_BYTES,
                    forbidden_texts=forbidden,
                )
            _verify_dual_manifests_equal(mdir1, mdir2)
            manifest_path = mdir1 / "c1-manifest.json"

            # Step 3: Ephemeral OpenPGP + Ed25519 keys (disposable qualification drill) & disjoint configs.
            gpg_home, pub_gpg, fpr_id = _gen_gpg_keypair(kdir)
            ed_priv, ed_pub = _gen_ed25519_keypair(kdir)
            key_id = "s4e2-live-key-1"

            archive_cfg_path = cfg_dir / "archive_config.json"
            reconstruct_cfg_path = cfg_dir / "reconstruct_config.json"
            _write_private_json(
                archive_cfg_path,
                {
                    "gcs": {
                        "bucket": bucket,
                        "prefix": run_prefix,
                        "expected_store_id": store_id,
                        "auth": {"mode": "gcloud_impersonation", "service_account_email": writer_sa},
                        "upload_chunk_bytes": 4_194_304,
                        "timeout_seconds": 120.0,
                        "expected_kms_key_prefix": kms_prefix,
                        "require_object_retention": True,
                        "min_retention_seconds": MIN_RETENTION_SECONDS,
                    },
                    "gpg": {"recipient_pubkey_path": str(pub_gpg), "expected_recipient_id": fpr_id},
                    "signer": {"key_id": key_id, "private_key_path": str(ed_priv)},
                },
            )
            _write_private_json(
                reconstruct_cfg_path,
                {
                    "gcs": {
                        "bucket": bucket,
                        "prefix": run_prefix,
                        "expected_store_id": store_id,
                        "auth": {"mode": "gcloud_impersonation", "service_account_email": verifier_sa},
                        "upload_chunk_bytes": 4_194_304,
                        "timeout_seconds": 120.0,
                        "expected_kms_key_prefix": kms_prefix,
                        "require_object_retention": True,
                        "min_retention_seconds": MIN_RETENTION_SECONDS,
                    },
                    "gpg": {
                        "recipient_pubkey_path": str(pub_gpg),
                        "expected_recipient_id": fpr_id,
                        "recovery_homedir_source": str(gpg_home),
                    },
                    "verifier": {"allowed_keys": [{"key_id": key_id, "public_key_path": str(ed_pub)}]},
                },
            )

            # Step 4: Live CLI archive subprocess (writer SA, gcloud_impersonation).
            arch_rc, arch_out, arch_err = _run_cli(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "tools.dev.w1_s4.c1_archive",
                    "archive",
                    "--config",
                    str(archive_cfg_path),
                    "--repo",
                    str(REPO_ROOT),
                    "--source",
                    REAL_C1_SOURCE,
                    "--manifest",
                    str(manifest_path),
                    "--archive-id",
                    archive_id,
                    "--disposition-ref",
                    disp_ref,
                ]
            )
            arch_summary = _assert_clean_c1_cli_json(
                returncode=arch_rc,
                stdout=arch_out,
                stderr=arch_err,
                expected_status="C1_ARCHIVED",
                expected_archive_id=archive_id,
                expected_files=REAL_C1_FILES,
                expected_bytes=REAL_C1_BYTES,
                forbidden_texts=forbidden,
            )
            receipt_gen = arch_summary["receipt_generation"]

            # Step 5: Conflict & immutability proofs.
            dup_rc, dup_out, dup_err = _run_cli(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "tools.dev.w1_s4.c1_archive",
                    "archive",
                    "--config",
                    str(archive_cfg_path),
                    "--repo",
                    str(REPO_ROOT),
                    "--source",
                    REAL_C1_SOURCE,
                    "--manifest",
                    str(manifest_path),
                    "--archive-id",
                    archive_id,
                    "--disposition-ref",
                    disp_ref,
                ]
            )
            _assert_clean_c1_cli_error(
                returncode=dup_rc,
                stdout=dup_out,
                stderr=dup_err,
                expected_rc=4,
                expected_code="ARCHIVE_CONFLICT",
                forbidden_texts=forbidden,
            )

            writer_store = GcsObjectStore(
                GcsStoreConfig(
                    bucket=bucket,
                    prefix=run_prefix,
                    upload_chunk_bytes=4_194_304,
                    timeout_seconds=60.0,
                    expected_kms_key_prefix=kms_prefix,
                    require_object_retention=True,
                    min_retention_seconds=MIN_RETENTION_SECONDS,
                ),
                token_provider=writer_tp,
            )
            receipt_key = c1_receipt_object_key(archive_id)
            with pytest.raises(ObjectAlreadyExistsError):
                writer_store.create_object(receipt_key, [b"{}"])

            receipt_wire = quote(f"{run_prefix}/{receipt_key}", safe="")
            writer_del_status = _gcs_raw_request(
                "DELETE",
                f"/storage/v1/b/{quote(bucket, safe='')}/o/{receipt_wire}",
                bearer=writer_bearer,
            )
            assert writer_del_status == 403, f"expected writer DELETE HTTP 403, got {writer_del_status}"
            writer_overwrite_status = _gcs_raw_request(
                "POST",
                f"/upload/storage/v1/b/{quote(bucket, safe='')}/o?uploadType=media&name={receipt_wire}",
                bearer=writer_bearer,
                body=b"overwrite",
            )
            assert writer_overwrite_status == 403, f"expected writer overwrite HTTP 403, got {writer_overwrite_status}"

            # Step 6: Remote receipt redaction, pinned disposition, KMS version, and negative governance.
            verifier_store = GcsObjectStore(
                GcsStoreConfig(
                    bucket=bucket,
                    prefix=run_prefix,
                    upload_chunk_bytes=4_194_304,
                    timeout_seconds=60.0,
                    expected_kms_key_prefix=kms_prefix,
                    require_object_retention=True,
                    min_retention_seconds=MIN_RETENTION_SECONDS,
                ),
                token_provider=verifier_tp,
            )
            with verifier_store.read_object(receipt_key, expected_generation=receipt_gen) as rcpt_stream:
                raw_rcpt = _read_stream_bounded(rcpt_stream, max_bytes=MAX_RECEIPT_BYTES)
            _verify_remote_receipt(
                raw_rcpt,
                expected_map=expected_map,
                expected_disposition=DEFAULT_DISPOSITION_REF,
                expected_kms_prefix=kms_prefix,
                min_retention_seconds=MIN_RETENTION_SECONDS,
            )

            cipher = GpgStreamCipher(recipient_pubkey_path=pub_gpg, expected_recipient_id=fpr_id)
            verifier = OpenSSLEd25519Verifier({(ED25519_SIGNING_ALGORITHM, key_id): ed_pub})

            wrong_kms_prefix = (
                "projects/munbon-backups-nonprod/locations/asia-southeast1"
                "/keyRings/munbon-backups-kr/cryptoKeys/wrong-key"
            )
            wrong_kms_store = GcsObjectStore(
                GcsStoreConfig(
                    bucket=bucket,
                    prefix=run_prefix,
                    upload_chunk_bytes=4_194_304,
                    timeout_seconds=60.0,
                    expected_kms_key_prefix=wrong_kms_prefix,
                    require_object_retention=True,
                    min_retention_seconds=MIN_RETENTION_SECONDS,
                ),
                token_provider=verifier_tp,
            )
            with pytest.raises(C1ArchiveError) as exc_kms:
                verify_and_reconstruct_c1_archive(
                    archive_id=archive_id,
                    store=wrong_kms_store,
                    expected_store_id=store_id,
                    cipher=cipher,
                    recovery_homedir_source=gpg_home,
                    verifier=verifier,
                    out_dir=out_dir,
                    min_retention_seconds=MIN_RETENTION_SECONDS,
                    expected_receipt_generation=receipt_gen,
                    expected_kms_key_prefix=wrong_kms_prefix,
                )
            assert exc_kms.value.code is C1ArchiveErrorCode.GOVERNANCE_VIOLATION

            stricter_ret_store = GcsObjectStore(
                GcsStoreConfig(
                    bucket=bucket,
                    prefix=run_prefix,
                    upload_chunk_bytes=4_194_304,
                    timeout_seconds=60.0,
                    expected_kms_key_prefix=kms_prefix,
                    require_object_retention=True,
                    min_retention_seconds=3_000_000,
                ),
                token_provider=verifier_tp,
            )
            with pytest.raises(C1ArchiveError) as exc_ret:
                verify_and_reconstruct_c1_archive(
                    archive_id=archive_id,
                    store=stricter_ret_store,
                    expected_store_id=store_id,
                    cipher=cipher,
                    recovery_homedir_source=gpg_home,
                    verifier=verifier,
                    out_dir=out_dir,
                    min_retention_seconds=3_000_000,
                    expected_receipt_generation=receipt_gen,
                    expected_kms_key_prefix=kms_prefix,
                )
            assert exc_ret.value.code is C1ArchiveErrorCode.GOVERNANCE_VIOLATION

            # Step 7a: Wrong receipt generation pin must fail and leave out_dir empty.
            bad_gen_rc, bad_gen_out, bad_gen_err = _run_cli(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "tools.dev.w1_s4.c1_archive",
                    "reconstruct",
                    "--config",
                    str(reconstruct_cfg_path),
                    "--archive-id",
                    archive_id,
                    "--out-dir",
                    str(out_dir),
                    "--expected-receipt-generation",
                    _WRONG_RECEIPT_GEN,
                ]
            )
            _assert_clean_c1_cli_error(
                returncode=bad_gen_rc,
                stdout=bad_gen_out,
                stderr=bad_gen_err,
                expected_rc=4,
                expected_code="OBJECT_MISSING",
                forbidden_texts=forbidden,
            )
            _assert_dir_empty(out_dir)

            # Step 7b: Live 59/59 CLI reconstruct subprocess pinned to archived receipt generation.
            rec_rc, rec_out, rec_err = _run_cli(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "tools.dev.w1_s4.c1_archive",
                    "reconstruct",
                    "--config",
                    str(reconstruct_cfg_path),
                    "--archive-id",
                    archive_id,
                    "--out-dir",
                    str(out_dir),
                    "--expected-receipt-generation",
                    receipt_gen,
                ]
            )
            rec_summary = _assert_clean_c1_cli_json(
                returncode=rec_rc,
                stdout=rec_out,
                stderr=rec_err,
                expected_status="C1_RECONSTRUCTED",
                expected_archive_id=archive_id,
                expected_files=REAL_C1_FILES,
                expected_bytes=REAL_C1_BYTES,
                forbidden_texts=forbidden,
            )
            assert rec_summary["receipt_generation"] == receipt_gen, "reconstructed receipt_generation mismatch"

            # Step 8: Descriptor-relative non-executing audit (rejects symlinks/FIFOs/bad modes before open).
            _audit_reconstructed_dir(out_dir, expected_map=expected_map)
            status_after = _git_oracle(REPO_ROOT, "status", "--porcelain", "-z")
            _assert_redacted_bytes_equal(status_before, status_after, message="git working tree status changed during live drill")
        except BaseException as exc:
            primary_exc = exc
            raise
        finally:
            gpg_err = _safe_kill_gpg_home(gpg_home, primary_exc)
            if gpg_err is not None and primary_exc is None:
                raise AssertionError(gpg_err)
