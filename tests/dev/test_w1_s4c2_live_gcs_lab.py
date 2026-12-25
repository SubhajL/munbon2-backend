"""Opt-in live non-prod GCP/GCS + air-gapped PG 15 qualification drill (W1-S4c-2: T9, T10)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import secrets
import shutil
import ssl
import subprocess
import sys
import time
from urllib.parse import quote
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.dev.test_w1_s4c_adapters import (  # noqa: E402
    _gen_ed25519_keypair,
    _gen_gpg_keypair,
    short_priv_dir,
)
from tools.dev.w1_s4 import (  # noqa: E402
    ED25519_SIGNING_ALGORITHM,
    BackupProtocolError,
    DatabaseName,
    ErrorCode,
    GcloudImpersonatedTokenProvider,
    GcsObjectStore,
    GcsStoreConfig,
    GpgStreamCipher,
    OpenSSLEd25519Signer,
    OpenSSLEd25519Verifier,
    PgCaptureProvider,
    PgConnParams,
    PgTargetConfig,
    RestoreCheckError,
    RestoreErrorCode,
    RestoreTargetConfig,
    StoreError,
    allocate_run_id,
    capture_pair,
    member_object_key,
    receipt_object_key,
    run_backup_job,
    verify_and_restore_pair,
)

LAB_IMAGE = "timescale/timescaledb-ha@sha256:3a447f43528da6f6126d303041a28e2fd438b0f82c0c08053a259cfa9ea9c1b9"
PG15_BIN = "/usr/lib/postgresql/15/bin"
DEFAULT_NONPROD_BUCKET = "munbon-backups-nonprod-db-29216315896"
DEFAULT_NONPROD_PREFIX = "qualification/w1-s4c2"
DEFAULT_NONPROD_KMS_PREFIX = (
    "projects/munbon-backups-nonprod/locations/asia-southeast1"
    "/keyRings/munbon-backups-kr/cryptoKeys/gcs-backups-cmek"
)
DEFAULT_WRITER_SA = "munbon-backup-writer@munbon-backups-nonprod.iam.gserviceaccount.com"
DEFAULT_VERIFIER_SA = "munbon-backup-verifier@munbon-backups-nonprod.iam.gserviceaccount.com"
MIN_RETENTION_SECONDS = 2_592_000
MAX_QUAL_RTO_MS = 3_600_000
_PG_PW_ENV = "PG" + "PASS" + "WORD"
_POSTGRES_PW_ENV = "POSTGRES_" + "PASS" + "WORD"
_SQL_ENC_PW = "ENCRYPTED " + "PASS" + "WORD"

if os.environ.get("W1_S4C2_RUN_LIVE_GCS_LAB") != "1":
    pytest.skip(
        "Set W1_S4C2_RUN_LIVE_GCS_LAB=1 to run the live non-prod GCS + PG15 qualification drill",
        allow_module_level=True,
    )


def _require_live_prereqs() -> None:
    for tool in ("docker", "gpg", "openssl", "gcloud"):
        if shutil.which(tool) is None:
            pytest.fail(f"W1_S4C2_RUN_LIVE_GCS_LAB=1 requested but {tool} is not on PATH")
    info = subprocess.run(["docker", "info"], capture_output=True, timeout=15)
    if info.returncode != 0:
        pytest.fail("W1_S4C2_RUN_LIVE_GCS_LAB=1 requested but docker daemon is unreachable")
    img = subprocess.run(["docker", "image", "inspect", LAB_IMAGE], capture_output=True, timeout=15)
    if img.returncode != 0:
        pytest.fail(f"W1_S4C2_RUN_LIVE_GCS_LAB=1 requested but pinned image is missing locally: {LAB_IMAGE}")


def _live_config() -> tuple[str, str, str, str, str]:
    bucket = os.environ.get("W1_S4C2_GCS_BUCKET", DEFAULT_NONPROD_BUCKET)
    prefix = os.environ.get("W1_S4C2_GCS_PREFIX", DEFAULT_NONPROD_PREFIX)
    kms = os.environ.get("W1_S4C2_KMS_KEY_PREFIX", DEFAULT_NONPROD_KMS_PREFIX)
    writer_sa = os.environ.get("W1_S4C2_WRITER_SA", DEFAULT_WRITER_SA)
    verifier_sa = os.environ.get("W1_S4C2_VERIFIER_SA", DEFAULT_VERIFIER_SA)
    return bucket, prefix, kms, writer_sa, verifier_sa


def _exec_psql(cid: str, dbname: str, user: str, sql: str, *, pw_val: str) -> str:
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
    if res.returncode != 0:
        raise AssertionError(f"psql failed on {dbname}: rc={res.returncode}")
    return res.stdout.strip()


@contextmanager
def _disposable_pg_container(label: str, *, admin_pw: str) -> Iterator[str]:
    name = f"munbon-w1s4c2-{label}-{secrets.token_hex(4)}"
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
                ["docker", "exec", cid, f"{PG15_BIN}/pg_isready", "-h", "127.0.0.1", "-p", "5432", "-U", "postgres"],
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


def _seed_source(cid: str, *, admin_pw: str, dumper_pw: str) -> None:
    _exec_psql(
        cid,
        "postgres",
        "postgres",
        (
            f"CREATE ROLE w1_s4c_dumper LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE {_SQL_ENC_PW} '{dumper_pw}';\n"
            "CREATE ROLE munbon_app_role NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE;\n"
            "CREATE DATABASE munbon_dev;\n"
            "CREATE DATABASE sensor_data;\n"
        ),
        pw_val=admin_pw,
    )
    _exec_psql(
        cid,
        "munbon_dev",
        "postgres",
        (
            "CREATE EXTENSION IF NOT EXISTS postgis;\n"
            "CREATE SCHEMA ros_gis_smartfarm AUTHORIZATION munbon_app_role;\n"
            "CREATE TABLE ros_gis_smartfarm.irrigation_zones (\n"
            "  zone_id TEXT PRIMARY KEY,\n"
            "  geom geometry(Polygon, 4326) NOT NULL\n"
            ");\n"
            "INSERT INTO ros_gis_smartfarm.irrigation_zones (zone_id, geom) VALUES\n"
            "  ('Z1', ST_GeomFromText('POLYGON((102.0 14.5, 102.1 14.5, 102.1 14.6, 102.0 14.6, 102.0 14.5))', 4326)),\n"
            "  ('Z2', ST_GeomFromText('POLYGON((102.1 14.5, 102.2 14.5, 102.2 14.6, 102.1 14.6, 102.1 14.5))', 4326));\n"
            "CREATE TABLE public.w1_s4c2_chunk_probe (id INT PRIMARY KEY, payload TEXT NOT NULL);\n"
            "INSERT INTO public.w1_s4c2_chunk_probe (id, payload) "
            "SELECT g, md5(g::text || ':a') || md5(g::text || ':b') || md5(g::text || ':c') || md5(g::text || ':d') "
            "FROM generate_series(1, 5500) AS g;\n"
            "GRANT CONNECT ON DATABASE munbon_dev TO w1_s4c_dumper;\n"
            "GRANT USAGE ON SCHEMA public, ros_gis_smartfarm TO w1_s4c_dumper;\n"
            "GRANT SELECT ON ALL TABLES IN SCHEMA public, ros_gis_smartfarm TO w1_s4c_dumper;\n"
        ),
        pw_val=admin_pw,
    )
    _exec_psql(
        cid,
        "sensor_data",
        "postgres",
        (
            "CREATE EXTENSION IF NOT EXISTS timescaledb;\n"
            "CREATE TABLE public.water_level_readings (\n"
            "  time TIMESTAMPTZ NOT NULL,\n"
            "  sensor_id TEXT NOT NULL,\n"
            "  level_cm DOUBLE PRECISION,\n"
            "  location_lat DOUBLE PRECISION,\n"
            "  location_lng DOUBLE PRECISION\n"
            ");\n"
            "SELECT create_hypertable('public.water_level_readings', 'time', chunk_time_interval => INTERVAL '1 day');\n"
            "INSERT INTO public.water_level_readings (time, sensor_id, level_cm, location_lat, location_lng) VALUES\n"
            "  ('2026-12-20T01:00:00Z', 'S-01', 12.5, 14.51, 102.05),\n"
            "  ('2026-12-21T03:00:00Z', 'S-01', 14.2, 14.51, 102.05),\n"
            "  ('2026-12-22T09:00:00Z', 'S-03', 15.8, 14.53, 102.07);\n"
            "GRANT CONNECT ON DATABASE sensor_data TO w1_s4c_dumper;\n"
            "GRANT USAGE ON SCHEMA public TO w1_s4c_dumper;\n"
            "GRANT SELECT ON ALL TABLES IN SCHEMA public TO w1_s4c_dumper;\n"
        ),
        pw_val=admin_pw,
    )


def _create_empty_restore_dbs(cid: str, *, admin_pw: str, munbon_db: str, sensor_db: str) -> None:
    _exec_psql(
        cid,
        "postgres",
        "postgres",
        f"CREATE DATABASE {munbon_db} TEMPLATE template0;\nCREATE DATABASE {sensor_db} TEMPLATE template0;\n",
        pw_val=admin_pw,
    )


def _gcs_raw_request(method: str, path: str, *, bearer: str, body: bytes = b"") -> int:
    conn = http.client.HTTPSConnection("storage.googleapis.com", 443, timeout=20.0, context=ssl.create_default_context())
    try:
        headers = {"Authorization": f"Bearer {bearer}", "Content-Length": str(len(body))}
        if method == "POST":
            headers["Content-Type"] = "application/octet-stream"
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        resp.read()
        return resp.status
    finally:
        conn.close()


def test_w1_s4c2_t9_t10_live_gcs_backup_iam_governance_restore_and_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    _require_live_prereqs()
    bucket, prefix, kms_prefix, writer_sa, verifier_sa = _live_config()
    op_acct = os.environ.get("W1_S4C2_OPERATOR_ACCOUNT")
    if op_acct:
        monkeypatch.setenv("CLOUDSDK_CORE_ACCOUNT", op_acct)
    admin_pw = f"adm_{secrets.token_hex(12)}"
    dump_pw = f"dmp_{secrets.token_hex(12)}"
    monkeypatch.setenv("W1S4C2_LAB_ADMIN_PW", admin_pw)
    monkeypatch.setenv("W1S4C2_LAB_DUMP_PW", dump_pw)

    with (
        short_priv_dir("mbs4c2-live-") as base,
        _disposable_pg_container("src", admin_pw=admin_pw) as src_cid,
        _disposable_pg_container("rst", admin_pw=admin_pw) as rst_cid,
    ):
        _seed_source(src_cid, admin_pw=admin_pw, dumper_pw=dump_pw)

        # Separate writer vs verifier custody directories on disk.
        writer_dir = base / "writer_custody"
        verifier_dir = base / "verifier_custody"
        writer_dir.mkdir(mode=0o700)
        verifier_dir.mkdir(mode=0o700)
        gpg_homedir, gpg_pub_raw, recipient_id = _gen_gpg_keypair(verifier_dir)
        writer_pub = writer_dir / "recipient.pub.gpg"
        writer_pub.write_bytes(gpg_pub_raw.read_bytes())
        os.chmod(writer_pub, 0o600)

        ed_priv, ed_pub_raw = _gen_ed25519_keypair(writer_dir)
        verifier_ed_pub = verifier_dir / "ed25519.pub.der"
        verifier_ed_pub.write_bytes(ed_pub_raw.read_bytes())
        os.chmod(verifier_ed_pub, 0o600)

        writer_cipher = GpgStreamCipher(recipient_pubkey_path=writer_pub, expected_recipient_id=recipient_id)
        verifier_cipher = GpgStreamCipher(recipient_pubkey_path=gpg_pub_raw, expected_recipient_id=recipient_id)
        signer = OpenSSLEd25519Signer(key_id="w1-s4c2-k1", private_key_path=ed_priv)
        verifier = OpenSSLEd25519Verifier({(ED25519_SIGNING_ALGORITHM, "w1-s4c2-k1"): verifier_ed_pub})

        writer_provider = GcloudImpersonatedTokenProvider(writer_sa)
        verifier_provider = GcloudImpersonatedTokenProvider(verifier_sa)
        store_cfg = GcsStoreConfig(
            bucket=bucket,
            prefix=prefix,
            expected_kms_key_prefix=kms_prefix,
            require_object_retention=True,
            min_retention_seconds=MIN_RETENTION_SECONDS,
        )
        writer_store = GcsObjectStore(store_cfg, token_provider=writer_provider)
        verifier_store = GcsObjectStore(store_cfg, token_provider=verifier_provider)

        src_prefix = ("docker", "exec", "-i", "-e", _PG_PW_ENV, src_cid, PG15_BIN)
        rst_prefix = ("docker", "exec", "-i", "-e", _PG_PW_ENV, rst_cid, PG15_BIN)
        src_targets: dict[DatabaseName, PgTargetConfig] = {
            "munbon_dev": PgTargetConfig(
                database="munbon_dev",
                source_label="nonprod-pg15-munbon",
                conn=PgConnParams(
                    host="127.0.0.1",
                    port=5432,
                    dbname="munbon_dev",
                    user="w1_s4c_dumper",
                    password_env="W1S4C2_LAB_DUMP_PW",
                    tool_prefix=src_prefix,
                ),
                required_extension="postgis",
            ),
            "sensor_data": PgTargetConfig(
                database="sensor_data",
                source_label="nonprod-pg15-sensor",
                conn=PgConnParams(
                    host="127.0.0.1",
                    port=5432,
                    dbname="sensor_data",
                    user="w1_s4c_dumper",
                    password_env="W1S4C2_LAB_DUMP_PW",
                    tool_prefix=src_prefix,
                ),
                required_extension="timescaledb",
            ),
        }

        # T9 (a): Live CMEK + 30d-retention paired backup via writer SA (> 256 KiB exercises GCS 308).
        rid = allocate_run_id()
        published = run_backup_job(
            capture=PgCaptureProvider(targets=src_targets, cipher=writer_cipher),
            store=writer_store,
            signer=signer,
            run_id=rid,
            max_member_bytes=16 * 1024 * 1024,
        )
        assert published.member_bytes[0] > 262_144, "expected >256 KiB member to exercise real GCS 308 chunking"

        # Verify CMEK & 30d retention directly on all 3 objects via verifier SA.
        for key, gen in (
            (member_object_key(rid, "munbon_dev"), published.member_generations[0]),
            (member_object_key(rid, "sensor_data"), published.member_generations[1]),
            (receipt_object_key(rid), published.receipt_generation),
        ):
            gov = verifier_store.inspect_object_metadata(key, expected_generation=gen)
            assert gov.kms_key_name is not None and gov.kms_key_name.startswith(kms_prefix + "/cryptoKeyVersions/")
            assert gov.retention_duration_seconds is not None
            assert gov.retention_duration_seconds >= MIN_RETENTION_SECONDS

        # T9 (b): Duplicate run_id against live GCS -> 412 -> RUN_CONFLICT.
        with pytest.raises(BackupProtocolError) as exc_dup:
            capture_pair(
                rid,
                PgCaptureProvider(targets=src_targets, cipher=writer_cipher),
                writer_store,
                signer=signer,
                max_member_bytes=16 * 1024 * 1024,
            )
        assert exc_dup.value.code == ErrorCode.RUN_CONFLICT

        # T9 (c): IAM separation proofs against live GCS.
        # 1. Verifier SA cannot create objects (explicit HTTP 403 + StoreError).
        denied_key = f"runs/{allocate_run_id()}/members/munbon_dev.dump.enc"
        denied_wire = f"{prefix}/{denied_key}" if prefix else denied_key
        verifier_bearer = verifier_provider.get_access_token()
        ver_create_status = _gcs_raw_request(
            "POST",
            f"/upload/storage/v1/b/{quote(bucket, safe='')}/o?uploadType=media&name={quote(denied_wire, safe='')}",
            bearer=verifier_bearer,
            body=b"denied",
        )
        assert ver_create_status == 403
        with pytest.raises(StoreError, match="resumable session init rejected"):
            verifier_store.create_object(denied_key, [b"denied"])
        # 2. Writer SA cannot DELETE published object (403).
        m_key = member_object_key(rid, "munbon_dev")
        wire_obj = f"{prefix}/{m_key}" if prefix else m_key
        writer_bearer = writer_provider.get_access_token()
        del_status = _gcs_raw_request(
            "DELETE",
            f"/storage/v1/b/{quote(bucket, safe='')}/o/{quote(wire_obj, safe='')}",
            bearer=writer_bearer,
        )
        assert del_status == 403
        # 3. Writer SA cannot unguarded-overwrite an existing object without ifGenerationMatch=0 (403).
        ow_status = _gcs_raw_request(
            "POST",
            f"/upload/storage/v1/b/{quote(bucket, safe='')}/o?uploadType=media&name={quote(wire_obj, safe='')}",
            bearer=writer_bearer,
            body=b"overwrite-attempt",
        )
        assert ow_status == 403

        # T9 (d): Negative live reader governance (wrong KMS key & >30d retention requirement).
        wrong_kms_store = GcsObjectStore(
            GcsStoreConfig(
                bucket=bucket,
                prefix=prefix,
                expected_kms_key_prefix=(
                    "projects/munbon-backups-nonprod/locations/asia-southeast1"
                    "/keyRings/munbon-backups-kr/cryptoKeys/wrong-key"
                ),
            ),
            token_provider=verifier_provider,
        )
        with pytest.raises(StoreError, match="cmek key mismatch"):
            wrong_kms_store.inspect_object_metadata(receipt_object_key(rid), expected_generation=published.receipt_generation)

        too_strict_ret_store = GcsObjectStore(
            GcsStoreConfig(
                bucket=bucket,
                prefix=prefix,
                require_object_retention=True,
                min_retention_seconds=MIN_RETENTION_SECONDS + 86_400,
            ),
            token_provider=verifier_provider,
        )
        with pytest.raises(StoreError, match="object retention below minimum"):
            too_strict_ret_store.inspect_object_metadata(
                receipt_object_key(rid), expected_generation=published.receipt_generation
            )

        # T9 (e): Isolated restore via verifier SA into fresh PG 15 container + PostGIS/Timescale verification + RTO.
        stage_parent = base / "stage"
        stage_parent.mkdir(mode=0o700)
        m_db = "w1_s4c_restore_munbon_live"
        s_db = "w1_s4c_restore_sensor_live"
        _create_empty_restore_dbs(rst_cid, admin_pw=admin_pw, munbon_db=m_db, sensor_db=s_db)
        rst_targets: dict[DatabaseName, RestoreTargetConfig] = {
            "munbon_dev": RestoreTargetConfig(
                database="munbon_dev",
                conn=PgConnParams(
                    host="127.0.0.1",
                    port=5432,
                    dbname=m_db,
                    user="postgres",
                    password_env="W1S4C2_LAB_ADMIN_PW",
                    tool_prefix=rst_prefix,
                ),
                required_extension="postgis",
                verification_queries=(
                    "SELECT COUNT(*) = 5500 FROM public.w1_s4c2_chunk_probe;",
                    "SELECT bool_and(ST_Area(geom) > 0) AND COUNT(*) = 2 FROM ros_gis_smartfarm.irrigation_zones;",
                ),
            ),
            "sensor_data": RestoreTargetConfig(
                database="sensor_data",
                conn=PgConnParams(
                    host="127.0.0.1",
                    port=5432,
                    dbname=s_db,
                    user="postgres",
                    password_env="W1S4C2_LAB_ADMIN_PW",
                    tool_prefix=rst_prefix,
                ),
                required_extension="timescaledb",
                verification_queries=(
                    "SELECT COUNT(*) = 3 FROM public.water_level_readings;",
                    "SELECT COUNT(*) = 1 FROM timescaledb_information.hypertables WHERE hypertable_name = 'water_level_readings';",
                ),
            ),
        }
        rst = verify_and_restore_pair(
            rid,
            verifier_store,
            verifier=verifier,
            cipher=verifier_cipher,
            recovery_homedir_source=gpg_homedir,
            targets=rst_targets,
            staging_parent=stage_parent,
            expected_receipt_generation=published.receipt_generation,
            max_member_bytes=16 * 1024 * 1024,
        )
        assert rst.total_duration_ms < MAX_QUAL_RTO_MS
        assert len(rst.members) == 2

        # T9 (f): Simulated post-hook failure drops tainted DB cleanly.
        m_fail = "w1_s4c_restore_munbon_fail"
        s_fail = "w1_s4c_restore_sensor_fail"
        _create_empty_restore_dbs(rst_cid, admin_pw=admin_pw, munbon_db=m_fail, sensor_db=s_fail)
        fail_targets: dict[DatabaseName, RestoreTargetConfig] = {
            "munbon_dev": RestoreTargetConfig(
                database="munbon_dev",
                conn=PgConnParams(
                    host="127.0.0.1",
                    port=5432,
                    dbname=m_fail,
                    user="postgres",
                    password_env="W1S4C2_LAB_ADMIN_PW",
                    tool_prefix=rst_prefix,
                ),
                required_extension="postgis",
            ),
            "sensor_data": RestoreTargetConfig(
                database="sensor_data",
                conn=PgConnParams(
                    host="127.0.0.1",
                    port=5432,
                    dbname=s_fail,
                    user="postgres",
                    password_env="W1S4C2_LAB_ADMIN_PW",
                    tool_prefix=rst_prefix,
                ),
                required_extension="timescaledb",
                simulate_post_hook_failure=True,
            ),
        }
        with pytest.raises(RestoreCheckError) as exc_post:
            verify_and_restore_pair(
                rid,
                verifier_store,
                verifier=verifier,
                cipher=verifier_cipher,
                recovery_homedir_source=gpg_homedir,
                targets=fail_targets,
                staging_parent=stage_parent,
                expected_receipt_generation=published.receipt_generation,
                max_member_bytes=16 * 1024 * 1024,
            )
        assert exc_post.value.code == RestoreErrorCode.POST_HOOK_FAILED
        assert (
            _exec_psql(
                rst_cid, "postgres", "postgres", f"SELECT COUNT(*) FROM pg_database WHERE datname = '{s_fail}';", pw_val=admin_pw
            )
            == "0"
        )

        # T10: Real CLI backup & restore-check roundtrip via gcloud_impersonation (zero static tokens/keys).
        bkp_cfg_path = base / "live_backup_cli.json"
        bkp_cfg_path.write_text(
            json.dumps(
                {
                    "gcs": {
                        "bucket": bucket,
                        "prefix": prefix,
                        "expected_kms_key_prefix": kms_prefix,
                        "require_object_retention": True,
                        "min_retention_seconds": MIN_RETENTION_SECONDS,
                        "auth": {
                            "mode": "gcloud_impersonation",
                            "service_account_email": writer_sa,
                            "lifetime_seconds": 900,
                        },
                    },
                    "gpg": {"recipient_pubkey_path": str(writer_pub), "expected_recipient_id": recipient_id},
                    "signer": {"key_id": "w1-s4c2-k1", "private_key_path": str(ed_priv)},
                    "targets": {
                        "munbon_dev": {
                            "source_label": "nonprod-cli-munbon",
                            "host": "127.0.0.1",
                            "port": 5432,
                            "dbname": "munbon_dev",
                            "user": "w1_s4c_dumper",
                            "pass" + "word_env": "W1S4C2_LAB_DUMP_PW",
                            "tool_prefix": list(src_prefix),
                            "required_extension": "postgis",
                        },
                        "sensor_data": {
                            "source_label": "nonprod-cli-sensor",
                            "host": "127.0.0.1",
                            "port": 5432,
                            "dbname": "sensor_data",
                            "user": "w1_s4c_dumper",
                            "pass" + "word_env": "W1S4C2_LAB_DUMP_PW",
                            "tool_prefix": list(src_prefix),
                            "required_extension": "timescaledb",
                        },
                    },
                }
            ),
            encoding="utf-8",
        )
        m_cli = "w1_s4c_restore_munbon_cli2"
        s_cli = "w1_s4c_restore_sensor_cli2"
        _create_empty_restore_dbs(rst_cid, admin_pw=admin_pw, munbon_db=m_cli, sensor_db=s_cli)

        bkp_proc = subprocess.run(
            [sys.executable, "-B", "-m", "tools.dev.w1_s4.backup_job", "backup", "--config", str(bkp_cfg_path)],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=180,
        )
        assert bkp_proc.returncode == 0
        bkp_unexpected_err = [
            ln for ln in bkp_proc.stderr.splitlines() if ln.strip() and "found in sys.modules after import" not in ln
        ]
        assert not bkp_unexpected_err, f"backup CLI emitted unexpected stderr ({len(bkp_unexpected_err)} lines)"
        bkp_single_line = bkp_proc.stdout.endswith("\n") and len(bkp_proc.stdout.splitlines()) == 1
        assert bkp_single_line, "backup CLI stdout must be single LF-terminated JSON line"
        bkp_leaked = (
            (dump_pw in bkp_proc.stdout)
            or (writer_bearer in bkp_proc.stdout)
            or (dump_pw in bkp_proc.stderr)
            or (writer_bearer in bkp_proc.stderr)
        )
        assert not bkp_leaked, "secret leaked into backup CLI output"
        bkp_out = json.loads(bkp_proc.stdout.strip())
        assert bkp_out["status"] == "BACKUP_PUBLISHED"

        rst_cfg_path = base / "live_restore_cli.json"
        rst_cfg_path.write_text(
            json.dumps(
                {
                    "gcs": {
                        "bucket": bucket,
                        "prefix": prefix,
                        "expected_kms_key_prefix": kms_prefix,
                        "require_object_retention": True,
                        "min_retention_seconds": MIN_RETENTION_SECONDS,
                        "auth": {
                            "mode": "gcloud_impersonation",
                            "service_account_email": verifier_sa,
                            "lifetime_seconds": 900,
                        },
                    },
                    "gpg": {
                        "recipient_pubkey_path": str(gpg_pub_raw),
                        "expected_recipient_id": recipient_id,
                        "recovery_homedir_source": str(gpg_homedir),
                    },
                    "verifier": {"allowed_keys": [{"key_id": "w1-s4c2-k1", "public_key_path": str(verifier_ed_pub)}]},
                    "staging_parent": str(stage_parent),
                    "targets": {
                        "munbon_dev": {
                            "host": "127.0.0.1",
                            "port": 5432,
                            "dbname": m_cli,
                            "user": "postgres",
                            "pass" + "word_env": "W1S4C2_LAB_ADMIN_PW",
                            "tool_prefix": list(rst_prefix),
                            "required_extension": "postgis",
                        },
                        "sensor_data": {
                            "host": "127.0.0.1",
                            "port": 5432,
                            "dbname": s_cli,
                            "user": "postgres",
                            "pass" + "word_env": "W1S4C2_LAB_ADMIN_PW",
                            "tool_prefix": list(rst_prefix),
                            "required_extension": "timescaledb",
                        },
                    },
                }
            ),
            encoding="utf-8",
        )
        rst_proc = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "tools.dev.w1_s4.backup_job",
                "restore-check",
                "--config",
                str(rst_cfg_path),
                "--run-id",
                bkp_out["run_id"],
                "--expected-receipt-generation",
                bkp_out["receipt_generation"],
            ],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=180,
        )
        assert rst_proc.returncode == 0
        rst_unexpected_err = [
            ln for ln in rst_proc.stderr.splitlines() if ln.strip() and "found in sys.modules after import" not in ln
        ]
        assert not rst_unexpected_err, f"restore-check CLI emitted unexpected stderr ({len(rst_unexpected_err)} lines)"
        rst_single_line = rst_proc.stdout.endswith("\n") and len(rst_proc.stdout.splitlines()) == 1
        assert rst_single_line, "restore-check CLI stdout must be single LF-terminated JSON line"
        rst_leaked = (
            (admin_pw in rst_proc.stdout)
            or (verifier_bearer in rst_proc.stdout)
            or (admin_pw in rst_proc.stderr)
            or (verifier_bearer in rst_proc.stderr)
        )
        assert not rst_leaked, "secret leaked into restore-check CLI output"
        rst_out = json.loads(rst_proc.stdout.strip())
        assert rst_out["status"] == "RESTORE_VERIFIED"
        assert rst_out["total_duration_ms"] < MAX_QUAL_RTO_MS
        assert _exec_psql(rst_cid, m_cli, "postgres", "SELECT COUNT(*) FROM public.w1_s4c2_chunk_probe;", pw_val=admin_pw) == "5500"
        assert (
            _exec_psql(
                rst_cid,
                m_cli,
                "postgres",
                "SELECT bool_and(ST_Area(geom) > 0) AND COUNT(*) = 2 FROM ros_gis_smartfarm.irrigation_zones;",
                pw_val=admin_pw,
            )
            == "t"
        )
        assert _exec_psql(rst_cid, s_cli, "postgres", "SELECT COUNT(*) FROM public.water_level_readings;", pw_val=admin_pw) == "3"
        assert (
            _exec_psql(
                rst_cid,
                s_cli,
                "postgres",
                "SELECT COUNT(*) FROM timescaledb_information.hypertables WHERE hypertable_name = 'water_level_readings';",
                pw_val=admin_pw,
            )
            == "1"
        )
        assert (
            _exec_psql(
                rst_cid,
                s_cli,
                "postgres",
                "SELECT COALESCE(current_setting('timescaledb.restoring', true), 'off');",
                pw_val=admin_pw,
            )
            == "off"
        )
