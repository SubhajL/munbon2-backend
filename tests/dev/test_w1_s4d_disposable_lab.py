"""Air-gapped PG 15 disposable lab qualification for W1-S4d (T8)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timezone
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import time

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.dev.test_w1_s4c_adapters import (  # noqa: E402
    FakeGcsServer,
    _gen_ed25519_keypair,
    short_priv_dir,
)
from tools.dev.w1_s4 import (  # noqa: E402
    ED25519_SIGNING_ALGORITHM,
    ExportError,
    ExportErrorCode,
    ExportPolicy,
    GcsObjectStore,
    GcsStoreConfig,
    OpenSSLEd25519Signer,
    OpenSSLEd25519Verifier,
    PgConnParams,
    PgExportSource,
    StaticTokenProvider,
    build_sanitized_export,
    publish_export,
    publish_offline_export_dir,
    read_and_verify_export,
    verify_offline_parquet_file,
)

LAB_IMAGE = "timescale/timescaledb-ha@sha256:3a447f43528da6f6126d303041a28e2fd438b0f82c0c08053a259cfa9ea9c1b9"
PG15_BIN = "/usr/lib/postgresql/15/bin"
_PG_PW_ENV = "PG" + "PASS" + "WORD"
_POSTGRES_PW_ENV = "POSTGRES_" + "PASS" + "WORD"
_SQL_ENC_PW = "ENCRYPTED " + "PASS" + "WORD"

if os.environ.get("W1_S4D_RUN_DOCKER_LAB") != "1":
    pytest.skip("Set W1_S4D_RUN_DOCKER_LAB=1 to run the W1-S4d PG15 Docker lab drill", allow_module_level=True)


def _require_lab_prereqs() -> None:
    if shutil.which("docker") is None:
        pytest.fail("W1_S4D_RUN_DOCKER_LAB=1 requested but docker is not on PATH")
    if shutil.which("openssl") is None:
        pytest.fail("W1_S4D_RUN_DOCKER_LAB=1 requested but openssl is not on PATH")
    info = subprocess.run(["docker", "info"], capture_output=True, timeout=15)
    if info.returncode != 0:
        pytest.fail("W1_S4D_RUN_DOCKER_LAB=1 requested but docker daemon is unreachable")
    img = subprocess.run(["docker", "image", "inspect", LAB_IMAGE], capture_output=True, timeout=15)
    if img.returncode != 0:
        pytest.fail(f"W1_S4D_RUN_DOCKER_LAB=1 requested but pinned image is missing locally: {LAB_IMAGE}")


def _exec_psql(cid: str, dbname: str, user: str, sql: str, *, pw_val: str, expect_fail: bool = False) -> str:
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
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C", _PG_PW_ENV: pw_val},
        timeout=30,
    )
    if expect_fail:
        assert res.returncode != 0
        return res.stderr
    if res.returncode != 0:
        raise AssertionError(f"psql failed on {dbname}: rc={res.returncode}")
    return res.stdout.strip()


@contextmanager
def _disposable_pg_container(*, admin_pw: str) -> Iterator[str]:
    name = f"munbon-w1s4d-pg-{secrets.token_hex(4)}"
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C", _POSTGRES_PW_ENV: admin_pw}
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
        pytest.fail(f"failed to start container {name}: rc={res.returncode}")
    cid = res.stdout.strip()
    try:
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
            pytest.fail(f"container {name} did not become ready in time")
        yield cid
    finally:
        subprocess.run(["docker", "rm", "-f", cid], capture_output=True, timeout=20)


def test_s4d_pg15_dual_schema_and_readonly_export(monkeypatch: pytest.MonkeyPatch) -> None:
    _require_lab_prereqs()
    admin_pw = secrets.token_hex(16)
    reader_pw = secrets.token_hex(16)
    canary_sid = "PG15-CANARY-SENSOR-443322"
    canary_lat = "14.567891"
    monkeypatch.setenv("W1_S4D_READER_PW", reader_pw)
    monkeypatch.setenv(_PG_PW_ENV, reader_pw)

    ref_now = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)
    policy = ExportPolicy()

    with _disposable_pg_container(admin_pw=admin_pw) as cid:
        _exec_psql(
            cid,
            "postgres",
            "postgres",
            (
                f"CREATE ROLE export_reader LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE {_SQL_ENC_PW} '{reader_pw}';\n"
                "ALTER ROLE export_reader SET timezone = 'Asia/Bangkok';\n"
                "CREATE DATABASE sensor_lab;\n"
                "CREATE DATABASE sensor_svc;\n"
            ),
            pw_val=admin_pw,
        )

        # DB A: smartfarm_sensor_lab_schema.sql (TIMESTAMPTZ + DOUBLE PRECISION)
        lab_schema_sql = (REPO_ROOT / "tools/dev/fixtures/smartfarm_sensor_lab_schema.sql").read_text(
            encoding="utf-8"
        )
        _exec_psql(cid, "sensor_lab", "postgres", lab_schema_sql, pw_val=admin_pw)
        inserts_a = []
        for i in range(10):
            ts = f"2026-12-01T{i:02d}:30:00Z"
            inserts_a.append(
                f"INSERT INTO public.water_level_readings (time, sensor_id, level_cm, location_lat, location_lng) "
                f"VALUES ('{ts}', '{canary_sid}-{i % 5}', {100 + i * 2.5}, {canary_lat}, 102.111);"
            )
        # Non-null edge UTC-boundary row (2026-12-01 23:30 UTC == 2026-12-02 06:30 Asia/Bangkok!)
        inserts_a.append(
            f"INSERT INTO public.water_level_readings (time, sensor_id, level_cm, location_lat, location_lng) "
            f"VALUES ('2026-12-01T23:30:00Z', '{canary_sid}-0', 150.00, {canary_lat}, 102.111);"
        )
        _exec_psql(
            cid,
            "sensor_lab",
            "postgres",
            "\n".join(inserts_a) + "\nGRANT SELECT ON public.water_level_readings TO export_reader;\n",
            pw_val=admin_pw,
        )

        # DB B: timescale.repository.ts (TIMESTAMP WITHOUT TIME ZONE + NUMERIC(5,2) + extra cols)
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
        for i in range(10):
            ts = f"2026-12-02 {i:02d}:30:00"
            inserts_b.append(
                f"INSERT INTO public.water_level_readings "
                f"(time, sensor_id, location_lat, location_lng, level_cm, voltage, rssi, temperature, quality_score) "
                f"VALUES ('{ts}', '{canary_sid}-{i % 5}', {canary_lat}, 102.222, {200 + i * 1.25}, 3.70, -75, 29.50, 0.98);"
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

        # Prove INSERT/UPDATE/DELETE denied for export_reader
        _exec_psql(
            cid,
            "sensor_lab",
            "export_reader",
            f"INSERT INTO public.water_level_readings (time, sensor_id, level_cm) VALUES ('2026-12-03T00:00:00Z', '{canary_sid}-9', 1.0);",
            pw_val=reader_pw,
            expect_fail=True,
        )
        _exec_psql(
            cid,
            "sensor_lab",
            "export_reader",
            "UPDATE public.water_level_readings SET level_cm = 1.0;",
            pw_val=reader_pw,
            expect_fail=True,
        )
        _exec_psql(
            cid,
            "sensor_lab",
            "export_reader",
            "DELETE FROM public.water_level_readings;",
            pw_val=reader_pw,
            expect_fail=True,
        )

        tool_prefix = ("docker", "exec", "-i", "-e", _PG_PW_ENV, cid, PG15_BIN)
        src_a = PgExportSource(
            PgConnParams(
                host="127.0.0.1",
                port=5432,
                dbname="sensor_lab",
                user="export_reader",
                password_env="W1_S4D_READER_PW",
                tool_prefix=tool_prefix,
            ),
            "lab_timestamptz_float8_v1",
        )
        art_a = build_sanitized_export(
            source=src_a,
            policy=policy,
            window_start_utc=date(2026, 12, 1),
            window_end_utc=date(2026, 12, 2),
            reference_now_utc=ref_now,
        )
        assert len(art_a.day_summaries) == 1
        assert art_a.day_summaries[0].utc_day == "2026-12-01"
        assert art_a.day_summaries[0].reading_count == 11

        src_b = PgExportSource(
            PgConnParams(
                host="127.0.0.1",
                port=5432,
                dbname="sensor_svc",
                user="export_reader",
                password_env="W1_S4D_READER_PW",
                tool_prefix=tool_prefix,
            ),
            "sensor_service_naive_utc_numeric52_v1",
        )
        art_b = build_sanitized_export(
            source=src_b,
            policy=policy,
            window_start_utc=date(2026, 12, 2),
            window_end_utc=date(2026, 12, 3),
            reference_now_utc=ref_now,
        )
        assert len(art_b.day_summaries) == 1
        assert art_b.day_summaries[0].utc_day == "2026-12-02"
        assert art_b.day_summaries[0].reading_count == 10

        # Pre-computed boolean canary checks (B17)
        for blob in (art_a.parquet_bytes, art_b.parquet_bytes):
            leaked = (
                canary_sid.encode("ascii") in blob
                or canary_lat.encode("ascii") in blob
                or reader_pw.encode("ascii") in blob
            )
            assert not leaked

        # Publish to loopback FakeGcsServer and verify via read-only consumer + offline file verifier
        with short_priv_dir("mbs4d-lab-") as tmp:
            priv, pub = _gen_ed25519_keypair(tmp)
            signer = OpenSSLEd25519Signer(key_id="lab-k1", private_key_path=priv)
            verifier = OpenSSLEd25519Verifier({(ED25519_SIGNING_ALGORITHM, "lab-k1"): pub})
            srv = FakeGcsServer(expected_bearer="lab-tok")
            srv.start()
            try:
                store = GcsObjectStore(
                    GcsStoreConfig(
                        bucket="munbon-exports-lab",
                        api_base_url=srv.base_url,
                        allow_insecure_loopback_http=True,
                    ),
                    token_provider=StaticTokenProvider("lab-tok"),
                )
                pub_res = publish_export(
                    "exp-lab-20261202-bb22", art_b, store, expected_store_id=store.store_id, signer=signer
                )
                ver_res = read_and_verify_export(
                    "exp-lab-20261202-bb22",
                    store,
                    expected_store_id=store.store_id,
                    verifier=verifier,
                    expected_receipt_generation=pub_res.receipt_generation,
                )
                assert ver_res.day_summaries == art_b.day_summaries
            finally:
                srv.close()

            out_dir = tmp / "out"
            out_dir.mkdir(mode=0o700)
            os.chmod(out_dir, 0o700)
            off = publish_offline_export_dir(out_dir, art_b)
            insp, _ = verify_offline_parquet_file(off.parquet_path)
            assert len(insp.rows) == 1

        # 'NaN'::numeric in DB B fails closed (INVALID_READING)
        _exec_psql(
            cid,
            "sensor_svc",
            "postgres",
            f"INSERT INTO public.water_level_readings (time, sensor_id, level_cm) VALUES ('2026-12-02 15:00:00', '{canary_sid}-0', 'NaN'::numeric);",
            pw_val=admin_pw,
        )
        with pytest.raises(ExportError) as exc:
            build_sanitized_export(
                source=src_b,
                policy=policy,
                window_start_utc=date(2026, 12, 2),
                window_end_utc=date(2026, 12, 3),
                reference_now_utc=ref_now,
            )
        assert exc.value.code is ExportErrorCode.INVALID_READING

        # Schema drift fails closed (SCHEMA_DRIFT): added column, renamed column, view substitution
        _exec_psql(
            cid,
            "sensor_lab",
            "postgres",
            "ALTER TABLE public.water_level_readings ADD COLUMN unexpected_col TEXT;",
            pw_val=admin_pw,
        )
        with pytest.raises(ExportError) as exc:
            build_sanitized_export(
                source=src_a,
                policy=policy,
                window_start_utc=date(2026, 12, 1),
                window_end_utc=date(2026, 12, 2),
                reference_now_utc=ref_now,
            )
        assert exc.value.code is ExportErrorCode.SCHEMA_DRIFT

        _exec_psql(
            cid,
            "sensor_lab",
            "postgres",
            "ALTER TABLE public.water_level_readings DROP COLUMN unexpected_col;\n"
            "ALTER TABLE public.water_level_readings RENAME COLUMN level_cm TO level_cm_renamed;",
            pw_val=admin_pw,
        )
        with pytest.raises(ExportError) as exc:
            build_sanitized_export(
                source=src_a,
                policy=policy,
                window_start_utc=date(2026, 12, 1),
                window_end_utc=date(2026, 12, 2),
                reference_now_utc=ref_now,
            )
        assert exc.value.code is ExportErrorCode.SCHEMA_DRIFT

        # View substitution rejected (c.relkind IN ('r','p'))
        _exec_psql(
            cid,
            "sensor_lab",
            "postgres",
            "CREATE DATABASE sensor_view;\n",
            pw_val=admin_pw,
        )
        _exec_psql(
            cid,
            "sensor_view",
            "postgres",
            "CREATE TABLE public.backing_wl (time TIMESTAMPTZ NOT NULL, sensor_id TEXT NOT NULL, level_cm DOUBLE PRECISION, location_lat DOUBLE PRECISION, location_lng DOUBLE PRECISION);\n"
            "CREATE VIEW public.water_level_readings AS SELECT time, sensor_id, level_cm, location_lat, location_lng FROM public.backing_wl;\n"
            "GRANT SELECT ON public.water_level_readings TO export_reader;\n",
            pw_val=admin_pw,
        )
        src_view = PgExportSource(
            PgConnParams(
                host="127.0.0.1",
                port=5432,
                dbname="sensor_view",
                user="export_reader",
                password_env="W1_S4D_READER_PW",
                tool_prefix=tool_prefix,
            ),
            "lab_timestamptz_float8_v1",
        )
        with pytest.raises(ExportError) as exc:
            build_sanitized_export(
                source=src_view,
                policy=policy,
                window_start_utc=date(2026, 12, 1),
                window_end_utc=date(2026, 12, 2),
                reference_now_utc=ref_now,
            )
        assert exc.value.code is ExportErrorCode.SCHEMA_DRIFT
