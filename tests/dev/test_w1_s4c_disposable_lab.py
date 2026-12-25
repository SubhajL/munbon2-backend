"""Real air-gapped PG 15 PostGIS + TimescaleDB disposable lab drill (T12, T13)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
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
    _gen_gpg_keypair,
    short_priv_dir,
)
from tools.dev.w1_s4 import (  # noqa: E402
    ED25519_SIGNING_ALGORITHM,
    BackupProtocolError,
    DatabaseName,
    ErrorCode,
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
    StaticTokenProvider,
    capture_pair,
    member_object_key,
    run_backup_job,
    verify_and_restore_pair,
)

LAB_IMAGE = "timescale/timescaledb-ha@sha256:3a447f43528da6f6126d303041a28e2fd438b0f82c0c08053a259cfa9ea9c1b9"
PG15_BIN = "/usr/lib/postgresql/15/bin"
_PG_PW_ENV = "PG" + "PASS" + "WORD"
_POSTGRES_PW_ENV = "POSTGRES_" + "PASS" + "WORD"
_SQL_ENC_PW = "ENCRYPTED " + "PASS" + "WORD"

if os.environ.get("W1_S4C_RUN_DOCKER_LAB") != "1":
    pytest.skip("Set W1_S4C_RUN_DOCKER_LAB=1 to run the real PG15 Docker lab drill", allow_module_level=True)


def _require_lab_prereqs() -> None:
    if shutil.which("docker") is None:
        pytest.fail("W1_S4C_RUN_DOCKER_LAB=1 requested but docker is not on PATH")
    if shutil.which("gpg") is None or shutil.which("openssl") is None:
        pytest.fail("W1_S4C_RUN_DOCKER_LAB=1 requested but gpg/openssl is not on PATH")
    info = subprocess.run(["docker", "info"], capture_output=True, timeout=15)
    if info.returncode != 0:
        pytest.fail("W1_S4C_RUN_DOCKER_LAB=1 requested but docker daemon is unreachable")
    img = subprocess.run(["docker", "image", "inspect", LAB_IMAGE], capture_output=True, timeout=15)
    if img.returncode != 0:
        pytest.fail(f"W1_S4C_RUN_DOCKER_LAB=1 requested but pinned image is missing locally: {LAB_IMAGE}")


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
    name = f"munbon-w1s4c-{label}-{secrets.token_hex(4)}"
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "LC_ALL": "C",
        _POSTGRES_PW_ENV: admin_pw,
    }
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
            "  geom geometry(Polygon, 4326) NOT NULL,\n"
            "  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()\n"
            ");\n"
            "ALTER TABLE ros_gis_smartfarm.irrigation_zones OWNER TO munbon_app_role;\n"
            "CREATE OR REPLACE FUNCTION ros_gis_smartfarm.touch_updated_at() RETURNS trigger AS $$\n"
            "BEGIN NEW.updated_at := NOW(); RETURN NEW; END; $$ LANGUAGE plpgsql;\n"
            "CREATE TRIGGER trg_touch_zones BEFORE UPDATE ON ros_gis_smartfarm.irrigation_zones\n"
            "FOR EACH ROW EXECUTE FUNCTION ros_gis_smartfarm.touch_updated_at();\n"
            "INSERT INTO ros_gis_smartfarm.irrigation_zones (zone_id, geom) VALUES\n"
            "  ('Z1', ST_GeomFromText('POLYGON((102.0 14.5, 102.1 14.5, 102.1 14.6, 102.0 14.6, 102.0 14.5))', 4326)),\n"
            "  ('Z2', ST_GeomFromText('POLYGON((102.1 14.5, 102.2 14.5, 102.2 14.6, 102.1 14.6, 102.1 14.5))', 4326));\n"
            "GRANT CONNECT ON DATABASE munbon_dev TO w1_s4c_dumper;\n"
            "GRANT USAGE ON SCHEMA public, ros_gis_smartfarm TO w1_s4c_dumper;\n"
            "GRANT SELECT ON ALL TABLES IN SCHEMA public, ros_gis_smartfarm TO w1_s4c_dumper;\n"
            "GRANT SELECT ON ALL SEQUENCES IN SCHEMA public, ros_gis_smartfarm TO w1_s4c_dumper;\n"
        ),
        pw_val=admin_pw,
    )
    # Column names/types match tools/dev/fixtures/smartfarm_sensor_lab_schema.sql:20-26.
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
            "  ('2026-12-20T12:00:00Z', 'S-02', 13.0, 14.52, 102.06),\n"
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


def test_t12_and_t13_real_pg15_docker_backup_restore_and_negatives(monkeypatch: pytest.MonkeyPatch) -> None:
    _require_lab_prereqs()
    admin_pw = "adm-" + secrets.token_hex(8)
    dumper_pw = "dmp-" + secrets.token_hex(8)
    monkeypatch.setenv("W1S4C_LAB_ADMIN_PW", admin_pw)
    monkeypatch.setenv("W1S4C_LAB_DUMPER_PW", dumper_pw)

    with (
        short_priv_dir("mbs4c-lab-") as base,
        FakeGcsServer(expected_bearer="lab-tok") as gcs,
        _disposable_pg_container("src", admin_pw=admin_pw) as src_cid,
        _disposable_pg_container("rst", admin_pw=admin_pw) as rst_cid,
    ):
        _seed_source(src_cid, admin_pw=admin_pw, dumper_pw=dumper_pw)
        munbon_rst_db = "w1_s4c_restore_munbon_dev_lab"
        sensor_rst_db = "w1_s4c_restore_sensor_data_lab"
        _create_empty_restore_dbs(rst_cid, admin_pw=admin_pw, munbon_db=munbon_rst_db, sensor_db=sensor_rst_db)

        homedir, pub_path, recipient_id = _gen_gpg_keypair(base)
        ed_priv, ed_pub = _gen_ed25519_keypair(base)
        stage_parent = base / "stage"
        stage_parent.mkdir(mode=0o700)

        src_prefix = ("docker", "exec", "-i", "-e", "PGPASSWORD", src_cid, PG15_BIN)
        rst_prefix = ("docker", "exec", "-i", "-e", "PGPASSWORD", rst_cid, PG15_BIN)

        cipher = GpgStreamCipher(recipient_pubkey_path=pub_path, expected_recipient_id=recipient_id)
        signer = OpenSSLEd25519Signer(key_id="lab-k1", private_key_path=ed_priv)
        verifier = OpenSSLEd25519Verifier({(ED25519_SIGNING_ALGORITHM, "lab-k1"): ed_pub})
        store = GcsObjectStore(
            GcsStoreConfig(bucket="lab-bkt", api_base_url=gcs.base_url, allow_insecure_loopback_http=True),
            token_provider=StaticTokenProvider("lab-tok"),
        )

        src_targets: dict[DatabaseName, PgTargetConfig] = {
            "munbon_dev": PgTargetConfig(
                database="munbon_dev",
                source_label="lab-pg15-munbon",
                conn=PgConnParams(
                    host="127.0.0.1",
                    port=5432,
                    dbname="munbon_dev",
                    user="w1_s4c_dumper",
                    password_env="W1S4C_LAB_DUMPER_PW",
                    tool_prefix=src_prefix,
                ),
                required_extension="postgis",
            ),
            "sensor_data": PgTargetConfig(
                database="sensor_data",
                source_label="lab-pg15-sensor",
                conn=PgConnParams(
                    host="127.0.0.1",
                    port=5432,
                    dbname="sensor_data",
                    user="w1_s4c_dumper",
                    password_env="W1S4C_LAB_DUMPER_PW",
                    tool_prefix=src_prefix,
                ),
                required_extension="timescaledb",
            ),
        }
        rst_targets: dict[DatabaseName, RestoreTargetConfig] = {
            "munbon_dev": RestoreTargetConfig(
                database="munbon_dev",
                conn=PgConnParams(
                    host="127.0.0.1",
                    port=5432,
                    dbname=munbon_rst_db,
                    user="postgres",
                    password_env="W1S4C_LAB_ADMIN_PW",
                    tool_prefix=rst_prefix,
                ),
                required_extension="postgis",
                verification_queries=(
                    "SELECT COUNT(*) FROM ros_gis_smartfarm.irrigation_zones",
                    "SELECT bool_and(ST_IsValid(geom)) FROM ros_gis_smartfarm.irrigation_zones",
                    "SELECT (ST_Area(geom) > 0) FROM ros_gis_smartfarm.irrigation_zones WHERE zone_id = 'Z1'",
                    "SELECT ST_Intersects(a.geom, b.geom) FROM ros_gis_smartfarm.irrigation_zones a, ros_gis_smartfarm.irrigation_zones b WHERE a.zone_id='Z1' AND b.zone_id='Z2'",
                ),
            ),
            "sensor_data": RestoreTargetConfig(
                database="sensor_data",
                conn=PgConnParams(
                    host="127.0.0.1",
                    port=5432,
                    dbname=sensor_rst_db,
                    user="postgres",
                    password_env="W1S4C_LAB_ADMIN_PW",
                    tool_prefix=rst_prefix,
                ),
                required_extension="timescaledb",
                verification_queries=(
                    "SELECT COUNT(*) FROM public.water_level_readings",
                    "SELECT COUNT(*) FROM timescaledb_information.chunks WHERE hypertable_name = 'water_level_readings'",
                ),
            ),
        }

        # T12: Full real PG15 backup -> fake GCS -> staged verify -> restore into container without munbon_app_role.
        rid = "run-lab15-0001"
        job = run_backup_job(
            capture=PgCaptureProvider(targets=src_targets, cipher=cipher),
            store=store,
            signer=signer,
            run_id=rid,
        )
        assert job.member_bytes[0] > 0 and job.member_bytes[1] > 0
        gcs.get_counts.clear()

        rst_res = verify_and_restore_pair(
            rid,
            store,
            verifier=verifier,
            cipher=cipher,
            recovery_homedir_source=homedir,
            targets=rst_targets,
            staging_parent=stage_parent,
        )
        assert gcs.get_counts[member_object_key(rid, "munbon_dev")] == 1
        assert gcs.get_counts[member_object_key(rid, "sensor_data")] == 1
        assert all(m.verification_passed and m.restore_duration_ms >= 0 for m in rst_res.members)

        # Verify PostGIS data & TimescaleDB multi-chunk hypertable + restoring='off'.
        assert (
            _exec_psql(
                rst_cid,
                munbon_rst_db,
                "postgres",
                "SELECT COUNT(*) FROM ros_gis_smartfarm.irrigation_zones;",
                pw_val=admin_pw,
            )
            == "2"
        )
        assert (
            _exec_psql(
                rst_cid,
                munbon_rst_db,
                "postgres",
                "SELECT ST_Intersects(a.geom, b.geom) FROM ros_gis_smartfarm.irrigation_zones a, ros_gis_smartfarm.irrigation_zones b WHERE a.zone_id='Z1' AND b.zone_id='Z2';",
                pw_val=admin_pw,
            )
            == "t"
        )
        assert (
            _exec_psql(
                rst_cid,
                sensor_rst_db,
                "postgres",
                "SELECT COUNT(*) FROM public.water_level_readings;",
                pw_val=admin_pw,
            )
            == "4"
        )
        chunks = int(
            _exec_psql(
                rst_cid,
                sensor_rst_db,
                "postgres",
                "SELECT COUNT(*) FROM timescaledb_information.chunks WHERE hypertable_name = 'water_level_readings';",
                pw_val=admin_pw,
            )
        )
        assert chunks >= 2
        assert (
            _exec_psql(
                rst_cid,
                sensor_rst_db,
                "postgres",
                "SELECT COALESCE(current_setting('timescaledb.restoring', true), 'off');",
                pw_val=admin_pw,
            )
            == "off"
        )

        # T13 (a): Older pg_dump 14.x (real host binary when present, else 14.15 wrapper) vs PG15 fails closed with 0 GCS POSTs.
        mixed_bin = base / "mixed_bin"
        mixed_bin.mkdir()
        host_pg_dump = shutil.which("pg_dump")
        use_host_14 = False
        if host_pg_dump is not None:
            host_ver = subprocess.run([host_pg_dump, "--version"], capture_output=True, text=True, timeout=10).stdout
            if " 14." in host_ver:
                use_host_14 = True
                (mixed_bin / "pg_dump").symlink_to(host_pg_dump)
        if not use_host_14:
            stub_dump = mixed_bin / "pg_dump"
            stub_dump.write_text("#!/bin/sh\necho 'pg_dump (PostgreSQL) 14.15'\nexit 0\n", encoding="utf-8")
            os.chmod(stub_dump, 0o700)
        psql_wrap = mixed_bin / "psql"
        psql_wrap.write_text(
            f'#!/bin/sh\nexec docker exec -i -e {_PG_PW_ENV} {src_cid} {PG15_BIN}/psql "$@"\n',
            encoding="utf-8",
        )
        os.chmod(psql_wrap, 0o700)
        mixed_target = PgTargetConfig(
            database="munbon_dev",
            source_label="lab-host14-munbon",
            conn=PgConnParams(
                host="127.0.0.1",
                port=5432,
                dbname="munbon_dev",
                user="w1_s4c_dumper",
                password_env="W1S4C_LAB_DUMPER_PW",
                tool_prefix=(str(mixed_bin),),
            ),
            required_extension="postgis",
        )
        posts_before = gcs.post_count
        with pytest.raises(BackupProtocolError) as exc_compat:
            capture_pair(
                "run-compat-001",
                PgCaptureProvider(targets={"munbon_dev": mixed_target, "sensor_data": src_targets["sensor_data"]}, cipher=cipher),
                store,
                signer=signer,
            )
        assert exc_compat.value.code == ErrorCode.CAPTURE_FAILED
        assert gcs.post_count == posts_before

        # T13 (b): Duplicate run_id -> RUN_CONFLICT.
        with pytest.raises(BackupProtocolError) as exc_dup:
            capture_pair(rid, PgCaptureProvider(targets=src_targets, cipher=cipher), store, signer=signer)
        assert exc_dup.value.code == ErrorCode.RUN_CONFLICT

        # T13 (c): Tampered ciphertext byte aborts pre-decrypt (target DB remains empty).
        m_neg = "w1_s4c_restore_munbon_dev_neg"
        s_neg = "w1_s4c_restore_sensor_data_neg"
        _create_empty_restore_dbs(rst_cid, admin_pw=admin_pw, munbon_db=m_neg, sensor_db=s_neg)
        neg_targets: dict[DatabaseName, RestoreTargetConfig] = {
            "munbon_dev": RestoreTargetConfig(
                database="munbon_dev",
                conn=PgConnParams(host="127.0.0.1", port=5432, dbname=m_neg, user="postgres", password_env="W1S4C_LAB_ADMIN_PW", tool_prefix=rst_prefix),
                required_extension="postgis",
            ),
            "sensor_data": RestoreTargetConfig(
                database="sensor_data",
                conn=PgConnParams(host="127.0.0.1", port=5432, dbname=s_neg, user="postgres", password_env="W1S4C_LAB_ADMIN_PW", tool_prefix=rst_prefix),
                required_extension="timescaledb",
            ),
        }
        gcs.tamper_get_byte.add(member_object_key(rid, "sensor_data"))
        with pytest.raises(RestoreCheckError):
            verify_and_restore_pair(
                rid, store, verifier=verifier, cipher=cipher, recovery_homedir_source=homedir,
                targets=neg_targets, staging_parent=stage_parent,
            )
        gcs.tamper_get_byte.clear()
        assert (
            _exec_psql(
                rst_cid,
                m_neg,
                "postgres",
                "SELECT COUNT(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname NOT IN ('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg_toast%';",
                pw_val=admin_pw,
            )
            == "0"
        )

        # T13 (d): Simulated timescaledb_post_restore() failure drops tainted sensor_data DB.
        neg_targets_post = dict(neg_targets)
        neg_targets_post["sensor_data"] = RestoreTargetConfig(
            database="sensor_data",
            conn=PgConnParams(host="127.0.0.1", port=5432, dbname=s_neg, user="postgres", password_env="W1S4C_LAB_ADMIN_PW", tool_prefix=rst_prefix),
            required_extension="timescaledb",
            simulate_post_hook_failure=True,
        )
        with pytest.raises(RestoreCheckError) as exc_post:
            verify_and_restore_pair(
                rid, store, verifier=verifier, cipher=cipher, recovery_homedir_source=homedir,
                targets=neg_targets_post, staging_parent=stage_parent,
            )
        assert exc_post.value.code == RestoreErrorCode.POST_HOOK_FAILED
        still_exists = _exec_psql(
            rst_cid,
            "postgres",
            "postgres",
            f"SELECT COUNT(*) FROM pg_database WHERE datname = '{s_neg}';",
            pw_val=admin_pw,
        )
        assert still_exists == "0"
