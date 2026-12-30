"""Opt-in live non-prod GCP/GCS + PG 15 + pyarrow qualification drill (W1-S4d-2)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
from typing import Any
from urllib.parse import quote

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.dev.test_w1_s4c_adapters import _gen_ed25519_keypair  # noqa: E402
from tools.dev.w1_s4 import (  # noqa: E402
    ALLOWED_METADATA_KEYS,
    DAILY_WATER_LEVEL_COLUMNS,
    DEFAULT_MAX_PARQUET_BYTES,
    ED25519_SIGNING_ALGORITHM,
    EXPORT_SCHEMA,
    PARQUET_CREATED_BY,
    ExportError,
    ExportErrorCode,
    ExportPolicy,
    GcloudImpersonatedTokenProvider,
    GcsObjectStore,
    GcsStoreConfig,
    ObjectAlreadyExistsError,
    OpenSSLEd25519Signer,
    OpenSSLEd25519Verifier,
    PgConnParams,
    PgExportSource,
    StoreError,
    allocate_run_id,
    build_sanitized_export,
    export_data_object_key,
    export_day_claim_object_key,
    export_receipt_object_key,
    publish_export,
    read_and_verify_export,
    validate_export_store_id,
)

LAB_IMAGE = "timescale/timescaledb-ha@sha256:3a447f43528da6f6126d303041a28e2fd438b0f82c0c08053a259cfa9ea9c1b9"
PG15_BIN = "/usr/lib/postgresql/15/bin"
DEFAULT_NONPROD_BUCKET = "munbon-exports-nonprod-29216315896"
DEFAULT_NONPROD_PREFIX = "qualification/w1-s4d2"
DEFAULT_NONPROD_KMS_PREFIX = (
    "projects/munbon-backups-nonprod/locations/asia-southeast1"
    "/keyRings/munbon-backups-kr/cryptoKeys/gcs-backups-cmek"
)
DEFAULT_WRITER_SA = "munbon-export-writer@munbon-backups-nonprod.iam.gserviceaccount.com"
DEFAULT_READER_SA = "munbon-export-reader@munbon-backups-nonprod.iam.gserviceaccount.com"
MIN_RETENTION_SECONDS = 2_592_000
_MAX_RAW_RESPONSE_BYTES = 65_536
_PG_PW_ENV = "PG" + "PASS" + "WORD"
_POSTGRES_PW_ENV = "POSTGRES_" + "PASS" + "WORD"
_SQL_ENC_PW = "ENCRYPTED " + "PASS" + "WORD"
_BEARER_PREFIX_BYTES = b"ya29."
_BEARER_PREFIX_TEXT = "ya29."
_SESSION_LABEL_KEY = "munbon.s4d2.session"
_FORBIDDEN_PARQUET_MARKERS = (b"sensor_id", b"location_lat", b"location_lng")
_FORBIDDEN_PREFIX_TOKENS = ("backup", "backups", "archive", "runs", "public")
_SAFE_PREFIX_RE = re.compile(r"^[a-z0-9][a-z0-9/_-]{0,100}[a-z0-9]$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_GEN_DIGITS_RE = re.compile(r"^[0-9]{1,128}$")
_CONTAINER_ID_RE = re.compile(r"^[0-9a-f]{12,64}$")
_IAM_QUERY_PERMS = (
    "storage.objects.create",
    "storage.objects.get",
    "storage.objects.delete",
    "storage.objects.update",
)
_EXPORT_CLI_KEYS = frozenset(
    {"status", "release_id", "days", "data_generation", "receipt_generation", "data_sha256"}
)
_VERIFY_CLI_KEYS = frozenset(
    {"status", "release_id", "days", "data_generation", "receipt_generation", "data_sha256"}
)
_LIVE_ENABLED = os.environ.get("W1_S4D_RUN_LIVE_GCS_LAB") == "1"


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
    reader_sa: str,
) -> tuple[str, str, str, str, str]:
    """Fail closed unless every cloud target matches the approved non-prod allowlist."""
    if bucket != DEFAULT_NONPROD_BUCKET:
        raise ValueError("unexpected non-prod export bucket")
    normalized_prefix = base_prefix.strip("/")
    if not normalized_prefix or ".." in normalized_prefix or "//" in normalized_prefix:
        raise ValueError("invalid non-prod export prefix")
    if not _SAFE_PREFIX_RE.fullmatch(normalized_prefix):
        raise ValueError("invalid non-prod export prefix characters")
    if normalized_prefix != DEFAULT_NONPROD_PREFIX and not normalized_prefix.startswith(
        DEFAULT_NONPROD_PREFIX + "/"
    ):
        raise ValueError("prefix outside approved non-prod qualification root")
    lower_parts = normalized_prefix.lower().split("/")
    if any(tok in part for part in lower_parts for tok in _FORBIDDEN_PREFIX_TOKENS):
        raise ValueError("forbidden token in non-prod export prefix")
    if kms_prefix != DEFAULT_NONPROD_KMS_PREFIX:
        raise ValueError("unexpected non-prod KMS key prefix")
    if writer_sa != DEFAULT_WRITER_SA or reader_sa != DEFAULT_READER_SA or writer_sa == reader_sa:
        raise ValueError("unexpected non-prod service account identity")
    return bucket, normalized_prefix, kms_prefix, writer_sa, reader_sa


def _require_pyarrow_gate(env: dict[str, str] | None = None) -> None:
    """Require W1_S4D_VERIFY_PYARROW=1 and importable pyarrow whenever live drill runs."""
    source_env = os.environ if env is None else env
    if source_env.get("W1_S4D_VERIFY_PYARROW") != "1":
        pytest.fail("W1_S4D_RUN_LIVE_GCS_LAB=1 requires W1_S4D_VERIFY_PYARROW=1")
    try:
        import pyarrow  # type: ignore[import-not-found]  # noqa: F401
    except ImportError:
        pytest.fail("W1_S4D_VERIFY_PYARROW=1 requested but pyarrow is not installed")


def _require_live_prereqs() -> None:
    _require_pyarrow_gate()
    for tool in ("docker", "openssl", "gcloud"):
        if shutil.which(tool) is None:
            pytest.fail(f"W1_S4D_RUN_LIVE_GCS_LAB=1 requested but {tool} is not on PATH")
    info = subprocess.run(["docker", "info"], capture_output=True, timeout=15)
    if info.returncode != 0:
        pytest.fail("W1_S4D_RUN_LIVE_GCS_LAB=1 requested but docker daemon is unreachable")
    img = subprocess.run(["docker", "image", "inspect", LAB_IMAGE], capture_output=True, timeout=15)
    if img.returncode != 0:
        pytest.fail(f"W1_S4D_RUN_LIVE_GCS_LAB=1 requested but pinned image is missing locally: {LAB_IMAGE}")


def _live_config() -> tuple[str, str, str, str, str]:
    bucket, base_prefix, kms, writer_sa, reader_sa = _validate_live_targets(
        os.environ.get("W1_S4D2_GCS_BUCKET", DEFAULT_NONPROD_BUCKET),
        os.environ.get("W1_S4D2_GCS_PREFIX", DEFAULT_NONPROD_PREFIX),
        os.environ.get("W1_S4D2_KMS_KEY_PREFIX", DEFAULT_NONPROD_KMS_PREFIX),
        os.environ.get("W1_S4D2_WRITER_SA", DEFAULT_WRITER_SA),
        os.environ.get("W1_S4D2_READER_SA", DEFAULT_READER_SA),
    )
    run_prefix = f"{base_prefix}/q-{secrets.token_hex(6)}"
    return bucket, run_prefix, kms, writer_sa, reader_sa


def _assert_raw_parquet_safe(raw_parquet: _Redacted, *, forbidden_values: _Redacted) -> None:
    """Scan the entire raw Parquet byte buffer before parsing, hiding frame values from tracebacks."""
    __tracebackhide__ = True
    has_forbidden_marker = any(marker in raw_parquet.unwrap() for marker in _FORBIDDEN_PARQUET_MARKERS)
    assert not has_forbidden_marker, "forbidden schema/column marker found in raw Parquet bytes"
    has_forbidden_value = any(val and (val in raw_parquet.unwrap()) for val in forbidden_values.unwrap())
    assert not has_forbidden_value, "canary or credential bytes leaked into raw Parquet bytes"


def _read_stream_bounded(stream: Any, *, max_bytes: int) -> _Redacted:
    """Read a StoredObjectStream into memory with a hard upper bound before buffering."""
    __tracebackhide__ = True
    chunks: list[bytes] = []
    total = 0
    for chunk in stream.chunks():
        total += len(chunk)
        if total > max_bytes:
            raise AssertionError("downloaded object exceeded max_bytes bound")
        chunks.append(chunk)
    return _Redacted(b"".join(chunks))


def _run_cli(cmd: list[str], *, strip_env: tuple[str, ...] = ()) -> tuple[int, _Redacted, _Redacted]:
    """Run CLI subprocess hiding raw stdout/stderr inside _Redacted boxes."""
    __tracebackhide__ = True
    proc = subprocess.run(
        cmd,
        cwd=str(REPO_ROOT),
        env={k: v for k, v in os.environ.items() if k not in strip_env} if strip_env else None,
        capture_output=True,
        text=True,
        timeout=180,
    )
    return proc.returncode, _Redacted(proc.stdout), _Redacted(proc.stderr)


def _assert_clean_cli_json_output(
    *,
    returncode: int,
    stdout: _Redacted,
    stderr: _Redacted,
    expected_status: str,
    expected_release_id: str,
    expected_days: int,
    expected_keys: frozenset[str],
    forbidden_texts: _Redacted,
    expected_data_sha256: str | None = None,
) -> dict[str, Any]:
    """Validate CLI output safety BEFORE structural assertions without ever disclosing values."""
    __tracebackhide__ = True
    no_stdout_leak = not any(val and (val in stdout.unwrap()) for val in forbidden_texts.unwrap())
    assert no_stdout_leak, "sensitive value or bearer prefix leaked into CLI stdout"
    no_stderr_leak = not any(val and (val in stderr.unwrap()) for val in forbidden_texts.unwrap())
    assert no_stderr_leak, "sensitive value or bearer prefix leaked into CLI stderr"

    rc_ok = returncode == 0
    assert rc_ok, f"CLI exited nonzero: rc={returncode}"

    unexpected_err_count = sum(
        1 for ln in stderr.unwrap().splitlines() if ln.strip() and "found in sys.modules after import" not in ln
    )
    assert unexpected_err_count == 0, f"CLI emitted unexpected stderr ({unexpected_err_count} lines)"

    single_line = stdout.unwrap().endswith("\n") and len(stdout.unwrap().splitlines()) == 1
    assert single_line, "CLI stdout must be a single LF-terminated JSON line"

    json_failed = False
    parsed: Any = None
    try:
        parsed = json.loads(stdout.unwrap().strip())
    except ValueError:
        json_failed = True
    assert not json_failed, "CLI stdout was not valid JSON"
    is_exact_dict = type(parsed) is dict and set(parsed.keys()) == expected_keys
    assert is_exact_dict, "CLI JSON output keys did not match allowlist"

    status_ok = parsed.get("status") == expected_status
    release_ok = parsed.get("release_id") == expected_release_id
    days_ok = type(parsed.get("days")) is int and parsed.get("days") == expected_days
    sha_val = parsed.get("data_sha256")
    sha_ok = type(sha_val) is str and bool(_SHA256_HEX_RE.fullmatch(sha_val))
    dgen_val = parsed.get("data_generation")
    rgen_val = parsed.get("receipt_generation")
    gens_ok = (
        type(dgen_val) is str
        and bool(_GEN_DIGITS_RE.fullmatch(dgen_val))
        and type(rgen_val) is str
        and bool(_GEN_DIGITS_RE.fullmatch(rgen_val))
    )
    assert status_ok and release_ok and days_ok and sha_ok and gens_ok, "CLI JSON field validation failed"
    if expected_data_sha256 is not None:
        sha_match = sha_val == expected_data_sha256
        assert sha_match, "CLI verify data_sha256 mismatch"
    return {
        "status": parsed["status"],
        "release_id": parsed["release_id"],
        "days": parsed["days"],
        "data_generation": parsed["data_generation"],
        "receipt_generation": parsed["receipt_generation"],
        "data_sha256": parsed["data_sha256"],
    }


def _verify_effective_iam(writer_perms: frozenset[str], reader_perms: frozenset[str]) -> None:
    """Assert least-privilege separation independent of retention-policy HTTP 403 masking."""
    writer_has_create = "storage.objects.create" in writer_perms
    writer_has_get = "storage.objects.get" in writer_perms
    writer_lacks_delete = "storage.objects.delete" not in writer_perms
    writer_lacks_update = "storage.objects.update" not in writer_perms
    assert writer_has_create and writer_has_get, "writer SA lacks required create/get permissions"
    assert writer_lacks_delete and writer_lacks_update, "writer SA unexpectedly holds delete/update permissions"

    reader_has_get = "storage.objects.get" in reader_perms
    reader_lacks_mutations = not any(
        p in reader_perms
        for p in ("storage.objects.create", "storage.objects.delete", "storage.objects.update")
    )
    assert reader_has_get and reader_lacks_mutations, "reader SA permissions are not strictly read-only"


def _query_bucket_iam_permissions(bucket: str, bearer: _Redacted) -> frozenset[str]:
    __tracebackhide__ = True
    query = "&".join(f"permissions={quote(p, safe='')}" for p in _IAM_QUERY_PERMS)
    path = f"/storage/v1/b/{quote(bucket, safe='')}/iam/testPermissions?{query}"
    conn = http.client.HTTPSConnection("storage.googleapis.com", 443, timeout=20.0, context=ssl.create_default_context())
    transport_err = False
    bad_status: int | None = None
    oversized = False
    parse_err = False
    result_perms: frozenset[str] = frozenset()
    try:
        conn.request(
            "GET",
            path,
            headers={"Authorization": f"Bearer {bearer.unwrap()}", "Accept-Encoding": "identity"},
        )
        resp = conn.getresponse()
        body = resp.read(_MAX_RAW_RESPONSE_BYTES + 1)
        if resp.status != 200:
            bad_status = resp.status
        elif len(body) > _MAX_RAW_RESPONSE_BYTES:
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
                    result_perms = frozenset(p for p in perms_raw if type(p) is str and p in allowed)
    except (OSError, http.client.HTTPException):
        transport_err = True
    except (UnicodeDecodeError, ValueError):
        parse_err = True
    finally:
        conn.close()
    if transport_err:
        raise AssertionError("testIamPermissions transport failed")
    if bad_status is not None:
        raise AssertionError(f"testIamPermissions failed: status={bad_status}")
    if oversized:
        raise AssertionError("testIamPermissions response exceeded size bound")
    if parse_err:
        raise AssertionError("malformed testIamPermissions payload")
    return result_perms


@contextmanager
def _strict_priv_dir(prefix: str) -> Iterator[Path]:
    """Create a 0700 temp directory and fail closed if removal leaves any remnant."""
    root = Path(tempfile.mkdtemp(prefix=prefix))
    os.chmod(root, 0o700)
    primary_exc: BaseException | None = None
    try:
        yield root
    except BaseException as exc:
        primary_exc = exc
        raise
    finally:
        cleanup_err: str | None = None
        try:
            shutil.rmtree(root, ignore_errors=False)
            if root.exists():
                cleanup_err = "temp directory still exists after removal"
        except OSError:
            cleanup_err = "failed to remove temp directory"
        if cleanup_err is not None and primary_exc is None:
            raise AssertionError(cleanup_err)


def _exec_psql(cid: str, dbname: str, user: str, sql: str, *, pw_val: _Redacted) -> str:
    __tracebackhide__ = True
    res = subprocess.run(
        [
            "docker",
            "exec",
            "-i",
            "-e",
            _PG_PW_ENV,
            cid,
            f"{PG15_BIN}/psql",
            "-X",
            "-v",
            "ON_ERROR_STOP=1",
            "-A",
            "-t",
            "-w",
            "-h",
            "127.0.0.1",
            "-p",
            "5432",
            "-U",
            user,
            "-d",
            dbname,
        ],
        input=sql,
        text=True,
        capture_output=True,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C", _PG_PW_ENV: pw_val.unwrap()},
        timeout=30,
    )
    if res.returncode != 0:
        raise AssertionError(f"psql failed on {dbname}: rc={res.returncode}")
    return res.stdout.strip()


@contextmanager
def _disposable_pg_container(*, admin_pw: _Redacted) -> Iterator[str]:
    __tracebackhide__ = True
    session_id = secrets.token_hex(16)
    name = f"munbon-w1s4d2-pg-{secrets.token_hex(8)}"
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C", _POSTGRES_PW_ENV: admin_pw.unwrap()}
    cid: str | None = None
    primary_exc: BaseException | None = None
    try:
        res = subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--rm",
                "--pull=never",
                "--network",
                "none",
                "--name",
                name,
                "--label",
                f"{_SESSION_LABEL_KEY}={session_id}",
                "-e",
                _POSTGRES_PW_ENV,
                "-e",
                "POSTGRES_USER=postgres",
                "-e",
                "POSTGRES_DB=postgres",
                LAB_IMAGE,
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )
        if res.returncode != 0:
            raise AssertionError(f"failed to start container {name}: rc={res.returncode}")
        cid = res.stdout.strip()
        deadline = time.monotonic() + 45.0
        ready = False
        while time.monotonic() < deadline:
            chk = subprocess.run(
                [
                    "docker",
                    "exec",
                    cid,
                    f"{PG15_BIN}/pg_isready",
                    "-h",
                    "127.0.0.1",
                    "-p",
                    "5432",
                    "-U",
                    "postgres",
                ],
                capture_output=True,
                timeout=10,
            )
            if chk.returncode == 0:
                ready = True
                break
            time.sleep(0.5)
        if not ready:
            raise AssertionError(f"container {name} did not become ready in time")
        yield cid
    except BaseException as exc:
        primary_exc = exc
        raise
    finally:
        cleanup_err: str | None = None
        try:
            if cid:
                rm_res = subprocess.run(["docker", "rm", "-f", cid], capture_output=True, timeout=20)
                ps_res = subprocess.run(
                    ["docker", "ps", "-a", "--filter", f"id={cid}", "--format", "{{.ID}}"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                still_present = (
                    any(ln and cid.startswith(ln) for ln in ps_res.stdout.splitlines())
                    if ps_res.returncode == 0
                    else True
                )
                if rm_res.returncode != 0 and still_present:
                    cleanup_err = f"failed to remove container {name}"
                elif still_present:
                    cleanup_err = f"container {name} remained present after teardown"
            else:
                insp = subprocess.run(
                    [
                        "docker",
                        "inspect",
                        "--format",
                        f'{{{{.Id}}}} {{{{index .Config.Labels "{_SESSION_LABEL_KEY}"}}}}',
                        name,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                parts = insp.stdout.strip().split(" ", 1) if insp.returncode == 0 else []
                if len(parts) == 2 and _CONTAINER_ID_RE.fullmatch(parts[0]) and parts[1] == session_id:
                    owned_cid = parts[0]
                    rm_res = subprocess.run(["docker", "rm", "-f", owned_cid], capture_output=True, timeout=20)
                    ps_res = subprocess.run(
                        ["docker", "ps", "-a", "--filter", f"id={owned_cid}", "--format", "{{.ID}}"],
                        capture_output=True,
                        text=True,
                        timeout=15,
                    )
                    still_present = (
                        any(ln and owned_cid.startswith(ln) for ln in ps_res.stdout.splitlines())
                        if ps_res.returncode == 0
                        else True
                    )
                    if rm_res.returncode != 0 and still_present:
                        cleanup_err = f"failed to remove owned container {owned_cid}"
                    elif still_present:
                        cleanup_err = f"owned container {owned_cid} remained present after teardown"
        except (OSError, subprocess.SubprocessError):
            cleanup_err = f"container teardown check failed for {name}"
        if cleanup_err is not None and primary_exc is None:
            raise AssertionError(cleanup_err)


def _seed_export_dbs(
    cid: str,
    *,
    admin_pw: _Redacted,
    reader_pw: _Redacted,
    canary_sid: str,
    canary_lat: str,
) -> None:
    __tracebackhide__ = True
    _exec_psql(
        cid,
        "postgres",
        "postgres",
        (
            f"CREATE ROLE export_reader LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE {_SQL_ENC_PW} '{reader_pw.unwrap()}';\n"
            "ALTER ROLE export_reader SET timezone = 'Asia/Bangkok';\n"
            "CREATE DATABASE sensor_lab;\n"
            "CREATE DATABASE sensor_svc;\n"
        ),
        pw_val=admin_pw,
    )

    # DB A: smartfarm_sensor_lab_schema.sql (TIMESTAMPTZ + DOUBLE PRECISION)
    # 2026-12-01 UTC: 11 readings [100..120 step 2] across 5 sensors (max share 3/11 = 27.3%).
    # Independent expectations: mean=110.00, stddev=sqrt(440/11)=6.32, p50=110.00.
    lab_schema_sql = (REPO_ROOT / "tools/dev/fixtures/smartfarm_sensor_lab_schema.sql").read_text(encoding="utf-8")
    _exec_psql(cid, "sensor_lab", "postgres", lab_schema_sql, pw_val=admin_pw)
    inserts_a = []
    for i in range(10):
        inserts_a.append(
            f"INSERT INTO public.water_level_readings (time, sensor_id, level_cm, location_lat, location_lng) "
            f"VALUES ('2026-12-01T{i:02d}:30:00Z', '{canary_sid}-{i % 5}', {100 + i * 2}.00, {canary_lat}, 102.111);"
        )
    # 2026-12-01T23:30:00Z is 2026-12-02 06:30:00+07 in Asia/Bangkok; verifies UTC bucketing.
    inserts_a.append(
        f"INSERT INTO public.water_level_readings (time, sensor_id, level_cm, location_lat, location_lng) "
        f"VALUES ('2026-12-01T23:30:00Z', '{canary_sid}-0', 120.00, {canary_lat}, 102.111);"
    )
    _exec_psql(
        cid,
        "sensor_lab",
        "postgres",
        "\n".join(inserts_a) + "\nGRANT SELECT ON public.water_level_readings TO export_reader;\n",
        pw_val=admin_pw,
    )

    # DB B: timescale.repository.ts (TIMESTAMP WITHOUT TIME ZONE + NUMERIC(5,2))
    # 2026-12-02 UTC: 10 readings [200..218 step 2] (duplicate release_id conflict test).
    # 2026-12-03 UTC: 10 readings [300..318 step 2] (CLI roundtrip; mean=309.00, stddev=sqrt(33)=5.74, p50=309.00).
    svc_schema_sql = """
    CREATE TABLE public.water_level_readings (
      time TIMESTAMP NOT NULL,
      sensor_id VARCHAR(255) NOT NULL,
      location_lat DOUBLE PRECISION,
      location_lng DOUBLE PRECISION,
      level_cm NUMERIC(5,2) NOT NULL,
      voltage NUMERIC(4,2),
      rssi INTEGER,
      temperature NUMERIC(4,2),
      quality_score NUMERIC(3,2)
    );
    """
    inserts_b = []
    for day_str, base_val in (("2026-12-02", 200), ("2026-12-03", 300)):
        for i in range(10):
            inserts_b.append(
                f"INSERT INTO public.water_level_readings "
                f"(time, sensor_id, location_lat, location_lng, level_cm, voltage, rssi, temperature, quality_score) "
                f"VALUES ('{day_str} {i:02d}:30:00', '{canary_sid}-{i % 5}', {canary_lat}, 102.222, "
                f"{base_val + i * 2}.00, 3.70, -75, 29.50, 0.98);"
            )
    _exec_psql(
        cid,
        "sensor_svc",
        "postgres",
        svc_schema_sql
        + "\n".join(inserts_b)
        + "\nGRANT SELECT (time, sensor_id, level_cm) ON public.water_level_readings TO export_reader;\n",
        pw_val=admin_pw,
    )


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
    except (OSError, http.client.HTTPException):
        transport_err = True
    finally:
        conn.close()
    if transport_err:
        raise AssertionError("raw GCS probe transport failed")
    return status


def _verify_pyarrow_bytes(
    raw_parquet: _Redacted,
    *,
    expected_metadata: dict[str, str],
    expected_day: date,
    expected_reading_count: int,
    expected_distinct_sensors: int,
    expected_mean: float,
    expected_stddev: float,
    expected_p50: float,
    forbidden_values: _Redacted,
) -> None:
    __tracebackhide__ = True
    _assert_raw_parquet_safe(raw_parquet, forbidden_values=forbidden_values)
    try:
        import pyarrow as pa  # type: ignore[import-not-found]
        import pyarrow.parquet as pq  # type: ignore[import-not-found]
    except ImportError:
        pytest.fail("W1_S4D_VERIFY_PYARROW=1 requested but pyarrow is not installed")

    pf = pq.ParquetFile(pa.BufferReader(raw_parquet.unwrap()))
    assert pf.metadata.created_by == PARQUET_CREATED_BY
    table = pf.read()
    assert table.num_rows == 1
    assert [field.name for field in table.schema] == list(DAILY_WATER_LEVEL_COLUMNS)
    assert table.schema.field("utc_day").type == pa.date32()
    assert table.schema.field("reading_count").type == pa.int64()
    assert table.schema.field("distinct_sensor_count").type == pa.int64()
    assert table.schema.field("level_cm_mean").type == pa.float64()
    assert table.schema.field("level_cm_stddev").type == pa.float64()
    assert table.schema.field("level_cm_p50").type == pa.float64()
    for field in table.schema:
        assert field.nullable is False
    got_meta = {k.decode("utf-8"): v.decode("utf-8") for k, v in (table.schema.metadata or {}).items()}
    assert set(got_meta.keys()) == set(ALLOWED_METADATA_KEYS)
    assert got_meta == expected_metadata
    for marker in _FORBIDDEN_PARQUET_MARKERS:
        marker_text = marker.decode("ascii")
        assert marker_text not in table.schema.names
        assert all(marker_text not in k and marker_text not in v for k, v in got_meta.items())
    assert table.column("utc_day").to_pylist() == [expected_day]
    assert table.column("reading_count").to_pylist() == [expected_reading_count]
    assert table.column("distinct_sensor_count").to_pylist() == [expected_distinct_sensors]
    assert table.column("level_cm_mean").to_pylist() == [expected_mean]
    assert table.column("level_cm_stddev").to_pylist() == [expected_stddev]
    assert table.column("level_cm_p50").to_pylist() == [expected_p50]


# ---------------------------------------------------------------------------
# Offline unit tests for live-drill guardrails & helpers (always executed)
# ---------------------------------------------------------------------------


def test_s4d2_live_target_allowlist_and_pyarrow_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    ok = _validate_live_targets(
        DEFAULT_NONPROD_BUCKET,
        DEFAULT_NONPROD_PREFIX,
        DEFAULT_NONPROD_KMS_PREFIX,
        DEFAULT_WRITER_SA,
        DEFAULT_READER_SA,
    )
    assert ok[0] == DEFAULT_NONPROD_BUCKET
    sub = _validate_live_targets(
        DEFAULT_NONPROD_BUCKET,
        f"{DEFAULT_NONPROD_PREFIX}/smoke-1",
        DEFAULT_NONPROD_KMS_PREFIX,
        DEFAULT_WRITER_SA,
        DEFAULT_READER_SA,
    )
    assert sub[1] == f"{DEFAULT_NONPROD_PREFIX}/smoke-1"

    bad_cases = [
        ("munbon-exports-prod-99999", DEFAULT_NONPROD_PREFIX, DEFAULT_NONPROD_KMS_PREFIX, DEFAULT_WRITER_SA, DEFAULT_READER_SA),
        (DEFAULT_NONPROD_BUCKET, "", DEFAULT_NONPROD_KMS_PREFIX, DEFAULT_WRITER_SA, DEFAULT_READER_SA),
        (DEFAULT_NONPROD_BUCKET, "other/prefix", DEFAULT_NONPROD_KMS_PREFIX, DEFAULT_WRITER_SA, DEFAULT_READER_SA),
        (DEFAULT_NONPROD_BUCKET, f"{DEFAULT_NONPROD_PREFIX}/../escape", DEFAULT_NONPROD_KMS_PREFIX, DEFAULT_WRITER_SA, DEFAULT_READER_SA),
        (DEFAULT_NONPROD_BUCKET, f"{DEFAULT_NONPROD_PREFIX}/backup", DEFAULT_NONPROD_KMS_PREFIX, DEFAULT_WRITER_SA, DEFAULT_READER_SA),
        (DEFAULT_NONPROD_BUCKET, DEFAULT_NONPROD_PREFIX, "projects/other-proj/locations/asia-southeast1/keyRings/r/cryptoKeys/k", DEFAULT_WRITER_SA, DEFAULT_READER_SA),
        (DEFAULT_NONPROD_BUCKET, DEFAULT_NONPROD_PREFIX, DEFAULT_NONPROD_KMS_PREFIX, DEFAULT_READER_SA, DEFAULT_READER_SA),
        (DEFAULT_NONPROD_BUCKET, DEFAULT_NONPROD_PREFIX, DEFAULT_NONPROD_KMS_PREFIX, DEFAULT_READER_SA, DEFAULT_WRITER_SA),
        (DEFAULT_NONPROD_BUCKET, DEFAULT_NONPROD_PREFIX, DEFAULT_NONPROD_KMS_PREFIX, "wrong-sa@munbon-backups-nonprod.iam.gserviceaccount.com", DEFAULT_READER_SA),
    ]
    for args in bad_cases:
        with pytest.raises(ValueError):
            _validate_live_targets(*args)

    with pytest.raises(pytest.fail.Exception, match="requires W1_S4D_VERIFY_PYARROW=1"):
        _require_pyarrow_gate({})
    monkeypatch.setitem(sys.modules, "pyarrow", None)
    with pytest.raises(pytest.fail.Exception, match="pyarrow is not installed"):
        _require_pyarrow_gate({"W1_S4D_VERIFY_PYARROW": "1"})


def test_s4d2_iam_separation_raw_scan_cli_guard_and_teardown(monkeypatch: pytest.MonkeyPatch) -> None:
    _verify_effective_iam(
        frozenset({"storage.objects.create", "storage.objects.get"}),
        frozenset({"storage.objects.get"}),
    )
    with pytest.raises(AssertionError):
        _verify_effective_iam(
            frozenset({"storage.objects.create", "storage.objects.get", "storage.objects.delete"}),
            frozenset({"storage.objects.get"}),
        )
    with pytest.raises(AssertionError):
        _verify_effective_iam(
            frozenset({"storage.objects.create", "storage.objects.get"}),
            frozenset({"storage.objects.get", "storage.objects.create"}),
        )

    canary_box = _Redacted(f"canary-{secrets.token_hex(6)}".encode("ascii"))
    canary_bytes = _Redacted((canary_box.unwrap(),))
    for marker in _FORBIDDEN_PARQUET_MARKERS:
        for buf in (marker + b"xxxx", b"xx" + marker + b"xx", b"xxxx" + marker):
            with pytest.raises(AssertionError, match="forbidden schema/column marker") as exc_m:
                _assert_raw_parquet_safe(_Redacted(buf), forbidden_values=canary_bytes)
            assert marker.decode("ascii") not in str(exc_m.value)
            assert canary_box.unwrap().decode("ascii") not in str(exc_m.getrepr(style="long", showlocals=True))
    with pytest.raises(AssertionError, match="canary or credential bytes leaked") as exc_s:
        _assert_raw_parquet_safe(_Redacted(b"prefix_" + canary_box.unwrap() + b"_suffix"), forbidden_values=canary_bytes)
    assert canary_box.unwrap().decode("ascii") not in str(exc_s.getrepr(style="long", showlocals=True))

    synth_box = _Redacted(f"synth-{secrets.token_hex(6)}")
    alt_box = _Redacted(f"alt-{secrets.token_hex(6)}")
    forbidden_box = _Redacted((synth_box.unwrap(), _BEARER_PREFIX_TEXT))
    valid_sha = "a" * 64
    valid_payload = json.dumps(
        {
            "status": "EXPORT_PUBLISHED",
            "release_id": "rel-1",
            "days": 1,
            "data_generation": "123",
            "receipt_generation": "456",
            "data_sha256": valid_sha,
        }
    ) + "\n"
    parsed = _assert_clean_cli_json_output(
        returncode=0,
        stdout=_Redacted(valid_payload),
        stderr=_Redacted(""),
        expected_status="EXPORT_PUBLISHED",
        expected_release_id="rel-1",
        expected_days=1,
        expected_keys=_EXPORT_CLI_KEYS,
        forbidden_texts=forbidden_box,
    )
    assert parsed["data_sha256"] == valid_sha

    # All four synthetic leak cases MUST fail specifically on leak detection and hide values in full tracebacks.
    leak_cases = (
        (1, _Redacted(synth_box.unwrap() + "\n"), _Redacted(""), "leaked into CLI stdout"),
        (0, _Redacted(valid_payload), _Redacted(synth_box.unwrap() + "\n"), "leaked into CLI stderr"),
        (0, _Redacted(json.dumps({"extra": synth_box.unwrap()}) + "\n"), _Redacted(""), "leaked into CLI stdout"),
        (0, _Redacted(valid_payload), _Redacted(f"leaked {_BEARER_PREFIX_TEXT}{alt_box.unwrap()}\n"), "leaked into CLI stderr"),
    )
    for bad_rc, bad_out, bad_err, expected_msg in leak_cases:
        with pytest.raises(AssertionError, match=expected_msg) as exc_cli:
            _assert_clean_cli_json_output(
                returncode=bad_rc,
                stdout=bad_out,
                stderr=bad_err,
                expected_status="EXPORT_PUBLISHED",
                expected_release_id="rel-1",
                expected_days=1,
                expected_keys=_EXPORT_CLI_KEYS,
                forbidden_texts=forbidden_box,
            )
        assert synth_box.unwrap() not in str(exc_cli.getrepr(style="long", showlocals=True))
        assert alt_box.unwrap() not in str(exc_cli.getrepr(style="long", showlocals=True))

    # Nonzero exit with empty output must not disclose forbidden_texts in long showlocals traceback.
    with pytest.raises(AssertionError, match="CLI exited nonzero") as exc_rc:
        _assert_clean_cli_json_output(
            returncode=1,
            stdout=_Redacted(""),
            stderr=_Redacted(""),
            expected_status="EXPORT_PUBLISHED",
            expected_release_id="rel-1",
            expected_days=1,
            expected_keys=_EXPORT_CLI_KEYS,
            forbidden_texts=forbidden_box,
        )
    assert synth_box.unwrap() not in str(exc_rc.getrepr(style="long", showlocals=True))

    # Verify _strict_priv_dir cleans up on normal exit and fails if removal fails.
    created_path: Path | None = None
    with _strict_priv_dir("mbs4d2-unit-") as d:
        created_path = d
        (d / "file.txt").write_text("ok", encoding="utf-8")
    assert created_path is not None and not created_path.exists()

    def _boom_rmtree(path: Any, ignore_errors: bool = False) -> None:
        raise OSError("simulated removal failure")

    orig_rmtree = shutil.rmtree
    monkeypatch.setattr(shutil, "rmtree", _boom_rmtree)
    leftover: Path | None = None
    with pytest.raises(AssertionError, match="failed to remove temp directory"):
        with _strict_priv_dir("mbs4d2-unit-fail-") as d2:
            leftover = d2
    monkeypatch.setattr(shutil, "rmtree", orig_rmtree)
    if leftover is not None and leftover.exists():
        orig_rmtree(leftover)

    unit_pw = _Redacted("unit-only")

    # (a) Startup name collision with DIFFERENT session label must NEVER invoke docker rm.
    collision_calls: list[list[str]] = []

    def _fake_collision(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        collision_calls.append(cmd)
        if cmd[:2] == ["docker", "run"]:
            return subprocess.CompletedProcess(cmd, 1, "", "name already in use")
        if cmd[:2] == ["docker", "inspect"]:
            return subprocess.CompletedProcess(cmd, 0, "abcdef0123456789 other-session\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", _fake_collision)
    with pytest.raises(AssertionError, match="failed to start container"):
        with _disposable_pg_container(admin_pw=unit_pw):
            pass
    assert not any(c[:2] == ["docker", "rm"] for c in collision_calls)

    # (b) Startup timeout where docker inspect confirms matching session label MUST remove by immutable ID only.
    timeout_calls: list[list[str]] = []
    seen_label: dict[str, str] = {}

    def _fake_timeout_owned(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        timeout_calls.append(cmd)
        if cmd[:2] == ["docker", "run"]:
            idx = cmd.index("--label")
            seen_label["val"] = cmd[idx + 1].split("=", 1)[1]
            raise subprocess.TimeoutExpired(cmd, 30)
        if cmd[:2] == ["docker", "inspect"]:
            return subprocess.CompletedProcess(cmd, 0, f"abcdef0123456789 {seen_label['val']}\n", "")
        if cmd[:2] == ["docker", "rm"]:
            return subprocess.CompletedProcess(cmd, 1, "", "rm fail")
        if cmd[:2] == ["docker", "ps"]:
            return subprocess.CompletedProcess(cmd, 0, "abcdef0123456789\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", _fake_timeout_owned)
    with pytest.raises(subprocess.TimeoutExpired):
        with _disposable_pg_container(admin_pw=unit_pw):
            pass
    assert ["docker", "rm", "-f", "abcdef0123456789"] in timeout_calls
    assert any(c[:4] == ["docker", "ps", "-a", "--filter"] and c[4] == "id=abcdef0123456789" for c in timeout_calls)

    # (c) Normal exit where docker rm fails and container ID remains present raises AssertionError.
    def _fake_run_rm_fail(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[:2] == ["docker", "run"]:
            return subprocess.CompletedProcess(cmd, 0, "cid-unit-123\n", "")
        if cmd[:2] == ["docker", "exec"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:2] == ["docker", "rm"]:
            return subprocess.CompletedProcess(cmd, 1, "", "rm fail")
        if cmd[:2] == ["docker", "ps"]:
            return subprocess.CompletedProcess(cmd, 0, "cid-unit-123\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", _fake_run_rm_fail)
    with pytest.raises(AssertionError, match="failed to remove container"):
        with _disposable_pg_container(admin_pw=unit_pw):
            pass

    # (d) Transport failures in IAM/raw GCS probes MUST raise unchained sanitized AssertionError.
    bearer_box = _Redacted(f"bearer-{secrets.token_hex(6)}")

    def _boom_request(self: Any, *args: Any, **kwargs: Any) -> None:
        raise OSError("simulated disconnect")

    monkeypatch.setattr(http.client.HTTPSConnection, "request", _boom_request)
    with pytest.raises(AssertionError, match="testIamPermissions transport failed") as exc_iam:
        _query_bucket_iam_permissions(DEFAULT_NONPROD_BUCKET, bearer_box)
    assert exc_iam.value.__context__ is None
    assert bearer_box.unwrap() not in str(exc_iam.getrepr(style="long", showlocals=True))

    with pytest.raises(AssertionError, match="raw GCS probe transport failed") as exc_raw:
        _gcs_raw_request("DELETE", "/storage/v1/b/x/o/y", bearer=bearer_box)
    assert exc_raw.value.__context__ is None
    assert bearer_box.unwrap() not in str(exc_raw.getrepr(style="long", showlocals=True))


# ---------------------------------------------------------------------------
# Live non-prod GCS + PG 15 + pyarrow qualification (opt-in)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    not _LIVE_ENABLED,
    reason="Set W1_S4D_RUN_LIVE_GCS_LAB=1 and W1_S4D_VERIFY_PYARROW=1 to run the live non-prod GCS drill",
)
def test_w1_s4d2_live_gcs_export_iam_governance_conflicts_pyarrow_and_cli(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Validate approved non-prod targets BEFORE invoking any Docker, credential, or cloud command.
    bucket, prefix, kms_prefix, writer_sa, reader_sa = _live_config()
    _require_live_prereqs()
    op_acct = os.environ.get("W1_S4D2_OPERATOR_ACCOUNT")
    if op_acct:
        monkeypatch.setenv("CLOUDSDK_CORE_ACCOUNT", op_acct)

    admin_pw = _Redacted(f"adm_{secrets.token_hex(12)}")
    reader_pw = _Redacted(f"rdr_{secrets.token_hex(12)}")
    canary_sid = "PG15-LIVE-CANARY-778899"
    canary_lat = "14.567891"
    monkeypatch.setenv("W1S4D2_LAB_READER_PW", reader_pw.unwrap())

    ref_now = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)
    policy = ExportPolicy()
    store_cfg = GcsStoreConfig(
        bucket=bucket,
        prefix=prefix,
        expected_kms_key_prefix=kms_prefix,
        require_object_retention=True,
        min_retention_seconds=MIN_RETENTION_SECONDS,
    )
    expected_store_id = validate_export_store_id(store_cfg.store_id)

    with (
        _strict_priv_dir("mbs4d2-live-") as base,
        _disposable_pg_container(admin_pw=admin_pw) as pg_cid,
    ):
        _seed_export_dbs(
            pg_cid,
            admin_pw=admin_pw,
            reader_pw=reader_pw,
            canary_sid=canary_sid,
            canary_lat=canary_lat,
        )

        writer_dir = base / "writer_custody"
        reader_dir = base / "reader_custody"
        writer_dir.mkdir(mode=0o700)
        reader_dir.mkdir(mode=0o700)
        ed_priv, ed_pub_raw = _gen_ed25519_keypair(writer_dir)
        reader_ed_pub = reader_dir / "ed25519.pub.der"
        reader_ed_pub.write_bytes(ed_pub_raw.read_bytes())
        os.chmod(reader_ed_pub, 0o600)

        signer = OpenSSLEd25519Signer(key_id="w1-s4d2-k1", private_key_path=ed_priv)
        verifier = OpenSSLEd25519Verifier({(ED25519_SIGNING_ALGORITHM, "w1-s4d2-k1"): reader_ed_pub})

        writer_provider = GcloudImpersonatedTokenProvider(writer_sa)
        reader_provider = GcloudImpersonatedTokenProvider(reader_sa)
        writer_store = GcsObjectStore(store_cfg, token_provider=writer_provider)
        reader_store = GcsObjectStore(store_cfg, token_provider=reader_provider)
        pg_prefix = ("docker", "exec", "-i", "-e", _PG_PW_ENV, pg_cid, PG15_BIN)

        # 1. Create-only publish of 2026-12-01 from sensor_lab (TIMESTAMPTZ + DOUBLE PRECISION).
        src_lab = PgExportSource(
            PgConnParams(
                host="127.0.0.1",
                port=5432,
                dbname="sensor_lab",
                user="export_reader",
                password_env="W1S4D2_LAB_READER_PW",
                tool_prefix=pg_prefix,
            ),
            "lab_timestamptz_float8_v1",
        )
        art_day1 = build_sanitized_export(
            source=src_lab,
            policy=policy,
            window_start_utc=date(2026, 12, 1),
            window_end_utc=date(2026, 12, 2),
            reference_now_utc=ref_now,
        )
        rid = allocate_run_id()
        pub = publish_export(
            rid,
            art_day1,
            writer_store,
            expected_store_id=expected_store_id,
            signer=signer,
        )
        assert len(pub.day_claim_generations) == 1
        claim_day, claim_gen = pub.day_claim_generations[0]
        assert claim_day == "2026-12-01"

        # Verify CMEK & >= 30d unlocked object retention directly on all 3 objects via reader SA.
        for key, gen in (
            (export_data_object_key(rid), pub.data_generation),
            (export_day_claim_object_key("2026-12-01"), claim_gen),
            (export_receipt_object_key(rid), pub.receipt_generation),
        ):
            gov = reader_store.inspect_object_metadata(key, expected_generation=gen)
            assert gov.kms_key_name is not None
            assert gov.kms_key_name.startswith(kms_prefix + "/cryptoKeyVersions/")
            assert gov.retention_duration_seconds is not None
            assert gov.retention_duration_seconds >= MIN_RETENTION_SECONDS

        # 2. Sequential Step 1 pre-flight rejection in publish_export (DIFFERENCING_RISK / RUN_CONFLICT)
        #    plus independent server-side ifGenerationMatch=0 HTTP 412 checks via direct create_object.
        other_rid = allocate_run_id()
        with pytest.raises(ExportError) as exc_overlap:
            publish_export(
                other_rid,
                art_day1,
                writer_store,
                expected_store_id=expected_store_id,
                signer=signer,
            )
        assert exc_overlap.value.code is ExportErrorCode.DIFFERENCING_RISK

        with pytest.raises(ObjectAlreadyExistsError):
            writer_store.create_object(export_day_claim_object_key("2026-12-01"), [b"{}"])

        src_svc = PgExportSource(
            PgConnParams(
                host="127.0.0.1",
                port=5432,
                dbname="sensor_svc",
                user="export_reader",
                password_env="W1S4D2_LAB_READER_PW",
                tool_prefix=pg_prefix,
            ),
            "sensor_service_naive_utc_numeric52_v1",
        )
        art_day2 = build_sanitized_export(
            source=src_svc,
            policy=policy,
            window_start_utc=date(2026, 12, 2),
            window_end_utc=date(2026, 12, 3),
            reference_now_utc=ref_now,
        )
        with pytest.raises(ExportError) as exc_dup_rel:
            publish_export(
                rid,
                art_day2,
                writer_store,
                expected_store_id=expected_store_id,
                signer=signer,
            )
        assert exc_dup_rel.value.code is ExportErrorCode.RUN_CONFLICT

        with pytest.raises(ObjectAlreadyExistsError):
            writer_store.create_object(pub.data_key, [b"duplicate-parquet"])

        # 3. Live IAM separation proofs: effective testIamPermissions + live HTTP 403 probes.
        reader_bearer = _Redacted(reader_provider.get_access_token())
        writer_bearer = _Redacted(writer_provider.get_access_token())
        writer_perms = _query_bucket_iam_permissions(bucket, writer_bearer)
        reader_perms = _query_bucket_iam_permissions(bucket, reader_bearer)
        _verify_effective_iam(writer_perms, reader_perms)

        denied_key = export_day_claim_object_key("2026-12-30")
        denied_wire = f"{prefix}/{denied_key}"
        reader_upload_status = _gcs_raw_request(
            "POST",
            f"/upload/storage/v1/b/{quote(bucket, safe='')}/o?uploadType=media&name={quote(denied_wire, safe='')}",
            bearer=reader_bearer,
            body=b"denied",
        )
        assert reader_upload_status == 403
        with pytest.raises(StoreError, match="resumable session init rejected"):
            reader_store.create_object(denied_key, [b"denied"])

        wire_data = f"{prefix}/{pub.data_key}"
        del_status = _gcs_raw_request(
            "DELETE",
            f"/storage/v1/b/{quote(bucket, safe='')}/o/{quote(wire_data, safe='')}",
            bearer=writer_bearer,
        )
        assert del_status == 403

        ow_status = _gcs_raw_request(
            "POST",
            f"/upload/storage/v1/b/{quote(bucket, safe='')}/o?uploadType=media&name={quote(wire_data, safe='')}",
            bearer=writer_bearer,
            body=b"overwrite-attempt",
        )
        assert ow_status == 403

        # 4. Negative live reader governance checks.
        wrong_kms_store = GcsObjectStore(
            GcsStoreConfig(
                bucket=bucket,
                prefix=prefix,
                expected_kms_key_prefix=(
                    "projects/munbon-backups-nonprod/locations/asia-southeast1"
                    "/keyRings/munbon-backups-kr/cryptoKeys/wrong-key"
                ),
            ),
            token_provider=reader_provider,
        )
        with pytest.raises(StoreError, match="cmek key mismatch"):
            wrong_kms_store.inspect_object_metadata(pub.receipt_key, expected_generation=pub.receipt_generation)

        too_strict_ret_store = GcsObjectStore(
            GcsStoreConfig(
                bucket=bucket,
                prefix=prefix,
                require_object_retention=True,
                min_retention_seconds=MIN_RETENTION_SECONDS + 86_400,
            ),
            token_provider=reader_provider,
        )
        with pytest.raises(StoreError, match="object retention below minimum"):
            too_strict_ret_store.inspect_object_metadata(pub.receipt_key, expected_generation=pub.receipt_generation)

        # 5. Authenticated consumer read-back + bounded raw-byte scan + unconditional pyarrow check.
        ver = read_and_verify_export(
            rid,
            reader_store,
            expected_store_id=expected_store_id,
            verifier=verifier,
            expected_receipt_generation=pub.receipt_generation,
        )
        assert len(ver.rows) == 1
        row = ver.rows[0]
        assert row.utc_day == date(2026, 12, 1)
        assert row.reading_count == 11
        assert row.distinct_sensor_count == 5
        assert row.level_cm_mean == 110.00
        assert row.level_cm_stddev == 6.32
        assert row.level_cm_p50 == 110.00

        with reader_store.read_object(pub.data_key, expected_generation=pub.data_generation) as stream:
            raw_parquet = _read_stream_bounded(stream, max_bytes=pub.data_bytes)
        raw_len = len(raw_parquet.unwrap())
        assert raw_len == pub.data_bytes

        forbidden_bytes = _Redacted(
            (
                canary_sid.encode("ascii"),
                canary_lat.encode("ascii"),
                b"102.111",
                b"102.222",
                admin_pw.unwrap().encode("ascii"),
                reader_pw.unwrap().encode("ascii"),
                writer_bearer.unwrap().encode("ascii"),
                reader_bearer.unwrap().encode("ascii"),
                _BEARER_PREFIX_BYTES,
            )
        )
        forbidden_texts = _Redacted(
            (
                canary_sid,
                canary_lat,
                "102.111",
                "102.222",
                admin_pw.unwrap(),
                reader_pw.unwrap(),
                writer_bearer.unwrap(),
                reader_bearer.unwrap(),
                _BEARER_PREFIX_TEXT,
            )
        )

        _verify_pyarrow_bytes(
            raw_parquet,
            expected_metadata={
                "munbon.policy_id": "munbon-wl-daily-v1",
                "munbon.schema": EXPORT_SCHEMA,
                "munbon.unit.level": "cm",
                "munbon.window_end_utc": "2026-12-02",
                "munbon.window_start_utc": "2026-12-01",
            },
            expected_day=date(2026, 12, 1),
            expected_reading_count=11,
            expected_distinct_sensors=5,
            expected_mean=110.00,
            expected_stddev=6.32,
            expected_p50=110.00,
            forbidden_values=forbidden_bytes,
        )

        # 6. CLI export + verify subprocess roundtrip using gcloud_impersonation & CMEK/retention governance.
        cli_rid = allocate_run_id()
        export_cfg_path = base / "live_export_cli.json"
        export_cfg_path.write_text(
            json.dumps(
                {
                    "source": {
                        "mode": "pg_source",
                        "contract_id": "sensor_service_naive_utc_numeric52_v1",
                        "host": "127.0.0.1",
                        "port": 5432,
                        "dbname": "sensor_svc",
                        "user": "export_reader",
                        "pass" + "word_env": "W1S4D2_LAB_READER_PW",
                        "tool_prefix": list(pg_prefix),
                    },
                    "policy": {"policy_id": "munbon-wl-daily-v1"},
                    "gcs": {
                        "bucket": bucket,
                        "prefix": prefix,
                        "expected_store_id": expected_store_id,
                        "expected_kms_key_prefix": kms_prefix,
                        "require_object_retention": True,
                        "min_retention_seconds": MIN_RETENTION_SECONDS,
                        "auth": {
                            "mode": "gcloud_impersonation",
                            "service_account_email": writer_sa,
                            "lifetime_seconds": 900,
                        },
                    },
                    "signer": {"key_id": "w1-s4d2-k1", "private_key_path": str(ed_priv)},
                }
            ),
            encoding="utf-8",
        )
        exp_rc, exp_stdout, exp_stderr = _run_cli(
            [
                sys.executable,
                "-B",
                "-m",
                "tools.dev.w1_s4.export_daily",
                "export",
                "--config",
                str(export_cfg_path),
                "--window-start",
                "2026-12-03",
                "--window-end",
                "2026-12-04",
                "--release-id",
                cli_rid,
            ]
        )
        exp_out = _assert_clean_cli_json_output(
            returncode=exp_rc,
            stdout=exp_stdout,
            stderr=exp_stderr,
            expected_status="EXPORT_PUBLISHED",
            expected_release_id=cli_rid,
            expected_days=1,
            expected_keys=_EXPORT_CLI_KEYS,
            forbidden_texts=forbidden_texts,
        )

        verify_cfg_path = base / "live_verify_cli.json"
        verify_cfg_path.write_text(
            json.dumps(
                {
                    "gcs": {
                        "bucket": bucket,
                        "prefix": prefix,
                        "expected_store_id": expected_store_id,
                        "expected_kms_key_prefix": kms_prefix,
                        "require_object_retention": True,
                        "min_retention_seconds": MIN_RETENTION_SECONDS,
                        "auth": {
                            "mode": "gcloud_impersonation",
                            "service_account_email": reader_sa,
                            "lifetime_seconds": 900,
                        },
                    },
                    "verifier": {
                        "allowed_keys": [{"key_id": "w1-s4d2-k1", "public_key_path": str(reader_ed_pub)}]
                    },
                }
            ),
            encoding="utf-8",
        )
        ver_rc, ver_stdout, ver_stderr = _run_cli(
            [
                sys.executable,
                "-B",
                "-m",
                "tools.dev.w1_s4.export_daily",
                "verify",
                "--config",
                str(verify_cfg_path),
                "--release-id",
                cli_rid,
                "--expected-receipt-generation",
                exp_out["receipt_generation"],
            ],
            strip_env=("W1S4D2_LAB_READER_PW",),
        )
        _assert_clean_cli_json_output(
            returncode=ver_rc,
            stdout=ver_stdout,
            stderr=ver_stderr,
            expected_status="EXPORT_VERIFIED",
            expected_release_id=cli_rid,
            expected_days=1,
            expected_keys=_VERIFY_CLI_KEYS,
            forbidden_texts=forbidden_texts,
            expected_data_sha256=exp_out["data_sha256"],
        )

        # Bounded read, SHA-256 check, raw-byte scan, and unconditional pyarrow check on CLI-published bytes.
        cli_data_key = export_data_object_key(cli_rid)
        with reader_store.read_object(cli_data_key, expected_generation=exp_out["data_generation"]) as stream:
            cli_raw_parquet = _read_stream_bounded(stream, max_bytes=DEFAULT_MAX_PARQUET_BYTES)
        cli_sha_ok = hashlib.sha256(cli_raw_parquet.unwrap()).hexdigest() == exp_out["data_sha256"]
        assert cli_sha_ok, "CLI-published Parquet SHA-256 mismatch"
        _verify_pyarrow_bytes(
            cli_raw_parquet,
            expected_metadata={
                "munbon.policy_id": "munbon-wl-daily-v1",
                "munbon.schema": EXPORT_SCHEMA,
                "munbon.unit.level": "cm",
                "munbon.window_end_utc": "2026-12-04",
                "munbon.window_start_utc": "2026-12-03",
            },
            expected_day=date(2026, 12, 3),
            expected_reading_count=10,
            expected_distinct_sensors=5,
            expected_mean=309.00,
            expected_stddev=5.74,
            expected_p50=309.00,
            forbidden_values=forbidden_bytes,
        )
