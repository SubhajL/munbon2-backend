from __future__ import annotations

import hashlib
import html
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from typing import Any, Mapping, Sequence
from urllib.parse import quote, urlunsplit

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "tools" / "dev"))
import qualify_disposable_databases as qdd  # noqa: E402

CANDIDATE_SHA = "254772b7e8443ebac66433bcb7b3d338e9391083"
OWNER_MARKER = "munbon-lab-run-001"
DIGEST_HEX = "a" * 64
TS_DIGEST = f"timescale/timescaledb-ha@sha256:{DIGEST_HEX}"
PG_DIGEST = f"postgis/postgis@sha256:{'b' * 64}"
MSSQL_DIGEST = f"mcr.microsoft.com/mssql/server@sha256:{'c' * 64}"
SAMPLE_AUTH = "labVal_" + "9xZ7pQ"
ENCODED_RAW_AUTH = "lab@Val/&<" + "9xZ7pQ"
ENCODED_AUTH = quote(ENCODED_RAW_AUTH, safe="")


def _make_pg_dsn(
    host: str = "127.0.0.1",
    port: int = 15439,
    db: str = "sensor_data_lab",
    user: str = "lab_user",
    auth_val: str = SAMPLE_AUTH,
    query: str = "",
    scheme: str = "postgresql",
) -> str:
    netloc = f"{user}:{auth_val}@{host}:{port}" if auth_val else f"{user}@{host}:{port}"
    return urlunsplit((scheme, netloc, f"/{db}", query, ""))


def _auth_key(prefix: str) -> str:
    return prefix + "PASS" + "WORD"


def _make_executable(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def _init_fake_repo(tmp_path: Path, *, with_node_bins: bool = True) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    for rel in (
        "services/sensor-data",
        "services/smartfarm-water-control",
        "services/scheduler",
        "services/bff-water-planning",
        "services/ros-gis-integration",
        "services/flow-monitoring",
        "services/scada-gate-control",
        "infra/pm2",
    ):
        (repo / rel).mkdir(parents=True)
    if with_node_bins:
        for rel_bin in (
            "services/scada-gate-control/node_modules/.bin/vitest",
            "services/sensor-data/node_modules/.bin/jest",
            "services/smartfarm-water-control/node_modules/.bin/jest",
            "infra/pm2/node_modules/.bin/tsc",
        ):
            _make_executable(repo / rel_bin)
    return repo


def _make_interpreters(tmp_path: Path) -> dict[str, str]:
    bin_dir = tmp_path / "node22" / "bin"
    psql_dir = tmp_path / "homebrew" / "bin"
    return {
        "python_scheduler": _make_executable(psql_dir / "py-scheduler"),
        "python_bff": _make_executable(psql_dir / "py-bff"),
        "python_ros": _make_executable(psql_dir / "py-ros"),
        "python_flow": _make_executable(psql_dir / "py-flow"),
        "node_bin_dir": str(bin_dir),
        "node": _make_executable(bin_dir / "node"),
        "npm": _make_executable(bin_dir / "npm"),
        "psql": _make_executable(psql_dir / "psql"),
        "docker": _make_executable(psql_dir / "docker"),
        "pm2": _make_executable(psql_dir / "pm2"),
    }


def _make_pm2_home(tmp_path: Path, name: str = "isolated-pm2") -> str:
    pm2_dir = tmp_path / name
    pm2_dir.mkdir(parents=True, exist_ok=True)
    return str(pm2_dir)


def _container_json(
    *,
    running: bool = True,
    status: str = "running",
    network_mode: str = "munbon-lab-net",
    label_key: str = "munbon.lab.owner",
    label_val: str = OWNER_MARKER,
    image_id: str = "sha256:" + "d" * 64,
    ports: dict[str, Any] | None = None,
    host_ip: str = "127.0.0.1",
    host_port: str = "15439",
    container_port: str = "5432/tcp",
) -> str:
    default_ports: dict[str, Any] = {
        container_port: [{"HostIp": host_ip, "HostPort": host_port}]
    }
    payload = [
        {
            "Id": "1" * 64,
            "Image": image_id,
            "State": {"Running": running, "Status": status},
            "HostConfig": {"NetworkMode": network_mode},
            "Config": {"Labels": {label_key: label_val} if label_key else {}},
            "NetworkSettings": {"Ports": default_ports if ports is None else ports},
        }
    ]
    return json.dumps(payload)


def _image_json(
    *,
    repo_digests: list[str] | None = None,
    os_name: str = "linux",
    arch: str = "arm64",
) -> str:
    payload = [
        {
            "Id": "sha256:" + "d" * 64,
            "RepoDigests": [TS_DIGEST] if repo_digests is None else repo_digests,
            "Os": os_name,
            "Architecture": arch,
        }
    ]
    return json.dumps(payload)


def _write_profile(
    tmp_path: Path,
    interpreters: dict[str, str],
    targets: dict[str, dict[str, Any]],
    *,
    candidate_sha: str = CANDIDATE_SHA,
    owner_marker: str = OWNER_MARKER,
    name: str = "lab-profile.json",
) -> Path:
    profile = {
        "schema_version": qdd.SCHEMA_VERSION,
        "run_id": "run-001",
        "candidate_sha": candidate_sha,
        "owner_marker": owner_marker,
        "interpreters": {
            "python_scheduler": interpreters["python_scheduler"],
            "python_bff": interpreters["python_bff"],
            "python_ros": interpreters["python_ros"],
            "python_flow": interpreters["python_flow"],
            "node_bin_dir": interpreters["node_bin_dir"],
            "psql": interpreters["psql"],
            "docker": interpreters["docker"],
            "pm2": interpreters["pm2"],
        },
        "targets": targets,
    }
    path = tmp_path / name
    path.write_text(json.dumps(profile, indent=2), encoding="utf-8")
    return path


def _pg_target(
    role: str,
    db: str,
    *,
    dsn_env: str,
    port: int = 15439,
    host: str = "127.0.0.1",
    digest: str = TS_DIGEST,
    platform: str = "linux/arm64",
    container_name: str = "munbon-lab-ts",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "engine": "postgres",
        "container_name": container_name,
        "owner_label_key": "munbon.lab.owner",
        "image_digest": digest,
        "platform": platform,
        "host": host,
        "port": port,
        "container_port": "5432/tcp",
        "database": db,
        "dsn_env": dsn_env,
    }
    if extra:
        data.update(extra)
    return {role: data}


def _mssql_target(
    *,
    port: int = 11439,
    db: str = "scada_valve_lab",
    table: str = "tb_valve_command_lab",
) -> dict[str, dict[str, Any]]:
    return {
        "mssql": {
            "engine": "mssql",
            "container_name": "munbon-lab-mssql",
            "owner_label_key": "munbon.lab.owner",
            "image_digest": MSSQL_DIGEST,
            "platform": "linux/amd64",
            "host": "127.0.0.1",
            "port": port,
            "container_port": "1433/tcp",
            "database": db,
            "user_env": "LAB_MSSQL_USER",
            "auth_env": "LAB_MSSQL_AUTH",
            "mssql_table": table,
        }
    }


def _ok_result(stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout, stderr=stderr)


def _jest_json(
    specs: Sequence[str],
    *,
    total: int = 3,
    passed: int = 3,
    failed: int = 0,
    pending: int = 0,
    todo: int = 0,
    failed_suites: int = 0,
    pending_suites: int = 0,
    runtime_error_suites: int = 0,
    success: bool = True,
    failure_messages: Sequence[str] = (),
    assertion_results: Sequence[dict[str, Any]] | None = None,
) -> str:
    results = []
    for idx, spec in enumerate(specs):
        entry: dict[str, Any] = {
            "name": f"/repo/test/{spec}",
            "status": "failed" if (failed_suites and idx == 0) else "passed",
            "message": failure_messages[0] if (failure_messages and idx == 0) else "",
        }
        if assertion_results is not None and idx == 0:
            entry["assertionResults"] = list(assertion_results)
        results.append(entry)
    return json.dumps(
        {
            "success": success,
            "numTotalTests": total,
            "numPassedTests": passed,
            "numFailedTests": failed,
            "numPendingTests": pending,
            "numTodoTests": todo,
            "numFailedTestSuites": failed_suites,
            "numPendingTestSuites": pending_suites,
            "numRuntimeErrorTestSuites": runtime_error_suites,
            "testResults": results,
        }
    )


def _default_fake_runner(
    *,
    head_sha: str = CANDIDATE_SHA,
    git_status: str = "",
    container_payload: str | None = None,
    image_payload: str | None = None,
    server_addr: str = "172.28.99.10",
    db_name: str = "sensor_data_lab",
    timescale_installed: bool = True,
    timescale_license: str = "timescale",
    has_compression_fn: bool = True,
    has_producer_cols: bool = True,
    has_postgis: bool = True,
    has_btree_gist: bool = True,
    rolsuper: bool = True,
    pm2_jlist: str | None = None,
    jest_payload: str | None = None,
    junit_payload: str | None = None,
    preflight_payload: str | None = None,
    calls: list[tuple[list[str], Path | None, dict[str, str]]] | None = None,
    cmd_stdout: str = "",
    cmd_stderr: str = "",
    cmd_rc: int = 0,
):
    def runner(
        argv: Sequence[str],
        cwd: Path | None,
        env: Mapping[str, str] | None,
        timeout: float,
    ) -> subprocess.CompletedProcess[str]:
        cmd = list(argv)
        env_dict = dict(env) if env is not None else {}
        if calls is not None:
            calls.append((cmd, cwd, env_dict))

        exe = Path(cmd[0]).name
        if exe == "git":
            if cmd[1:3] == ["rev-parse", "HEAD"]:
                return _ok_result(stdout=head_sha + "\n")
            if cmd[1:4] == ["status", "--porcelain", "--untracked-files=no"]:
                return _ok_result(stdout=git_status)
            if cmd[1:3] == ["ls-files", "-z"]:
                return _ok_result(stdout="services/smartfarm-water-control/.env.example\0")
            return _ok_result()

        if exe == "docker":
            if cmd[1:3] == ["container", "inspect"]:
                return _ok_result(stdout=container_payload or _container_json())
            if cmd[1:3] == ["image", "inspect"]:
                return _ok_result(stdout=image_payload or _image_json())
            return _ok_result()

        if exe.startswith("py-"):
            if "-c" in cmd:
                return _ok_result()
            for arg in cmd:
                if arg.startswith("--junitxml="):
                    out = Path(arg.split("=", 1)[1])
                    xml = junit_payload or (
                        '<testsuites tests="2" failures="0" errors="0">'
                        '<testsuite name="s" tests="2" failures="0" errors="0" skipped="0">'
                        '<testcase name="a"/><testcase name="b"/>'
                        "</testsuite></testsuites>"
                    )
                    out.write_text(xml, encoding="utf-8")
            return subprocess.CompletedProcess(
                args=cmd, returncode=cmd_rc, stdout=cmd_stdout, stderr=cmd_stderr
            )

        if exe == "pm2":
            if "jlist" in cmd:
                return _ok_result(
                    stdout=pm2_jlist
                    if pm2_jlist is not None
                    else json.dumps([{"name": "sensor-data-lab-dummy"}])
                )
            return _ok_result()

        if exe == "psql":
            if "--version" in cmd:
                return _ok_result(stdout="psql (PostgreSQL) 15.8\n")
            sql_text = " ".join(cmd)
            if "current_database()" in sql_text:
                fields = [
                    db_name,
                    server_addr,
                    "t" if timescale_installed else "f",
                    timescale_license,
                    "t" if has_compression_fn else "f",
                    "t" if has_postgis else "f",
                    "t" if has_btree_gist else "f",
                    "t" if rolsuper else "f",
                    "t" if has_producer_cols else "f",
                ]
                return _ok_result(stdout="\t".join(fields) + "\n")
            return _ok_result()

        if exe == "node":
            return _ok_result(stdout="v22.22.3\n")

        if exe == "npm":
            if "--version" in cmd:
                return _ok_result(stdout="10.9.2\n")
            if "preflight:smartfarm" in cmd:
                payload = preflight_payload or json.dumps(
                    {
                        "approved": True,
                        "role": "smartfarm",
                        "commit": head_sha,
                        "processNames": ["smartfarm-api", "smartfarm-workers"],
                    }
                )
                return subprocess.CompletedProcess(
                    args=cmd, returncode=cmd_rc, stdout=payload, stderr=cmd_stderr
                )
            for idx, arg in enumerate(cmd):
                if arg.startswith("--outputFile="):
                    out = Path(arg.split("=", 1)[1])
                    if jest_payload is not None:
                        out.write_text(jest_payload, encoding="utf-8")
                    elif junit_payload is not None:
                        out.write_text(junit_payload, encoding="utf-8")
                    else:
                        out.write_text(
                            _jest_json(
                                [
                                    "timescale-idempotency.spec.ts",
                                    "water-level-smoothing.spec.ts",
                                    "service-manager.pm2.spec.ts",
                                ]
                            ),
                            encoding="utf-8",
                        )
                elif arg == "--outputFile" and idx + 1 < len(cmd):
                    out = Path(cmd[idx + 1])
                    out.write_text(junit_payload or "", encoding="utf-8")
            return subprocess.CompletedProcess(
                args=cmd, returncode=cmd_rc, stdout=cmd_stdout, stderr=cmd_stderr
            )

        return _ok_result()

    return runner


def _assert_checksums_valid(evid_dir: Path) -> None:
    sums_path = evid_dir / "SHA256SUMS"
    assert sums_path.is_file()
    lines = sums_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) >= 1
    for line in lines:
        expected_hash, rel_name = line.split("  ", 1)
        data = (evid_dir / rel_name).read_bytes()
        assert hashlib.sha256(data).hexdigest() == expected_hash


def test_remote_localhost_without_owner_marker_and_shared_db_are_refused(
    tmp_path: Path,
) -> None:
    for bad_db in (
        "sensor_data",
        "munbon_dev",
        "munbon_timescale",
        "db_scada",
        "postgres",
        "template0",
        "template1",
        "master",
        "model",
        "msdb",
        "tempdb",
        "production_main",
    ):
        assert qdd.is_disposable_db_name(bad_db) is False
    assert qdd.is_disposable_db_name("sensor_data_lab") is True
    assert qdd.is_disposable_db_name("lab_smartfarm_01") is True
    assert qdd.is_disposable_db_name("bff_lab_01", require_test_substring=True) is False
    assert qdd.is_disposable_db_name("bff_test_lab", require_test_substring=True) is True

    for bad_host in ("db.internal", "192.168.1.10", "localhost"):
        with pytest.raises(qdd.QualificationError) as exc_info:
            qdd.parse_and_validate_pg_dsn(
                _make_pg_dsn(host=bad_host),
                expected_host=bad_host,
                expected_port=15439,
                expected_db="sensor_data_lab",
            )
        assert exc_info.value.code == "non_loopback_host"

    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.parse_and_validate_pg_dsn(
            _make_pg_dsn(query="host=evil.example"),
            expected_host="127.0.0.1",
            expected_port=15439,
            expected_db="sensor_data_lab",
        )
    assert exc_info.value.code == "disallowed_dsn_param"

    malformed_multi = urlunsplit(
        ("postgresql", f"lab_user:{SAMPLE_AUTH}@127.0.0.1:15439,evil:5432", "/sensor_data_lab", "", "")
    )
    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.parse_and_validate_pg_dsn(
            malformed_multi,
            expected_host="127.0.0.1",
            expected_port=15439,
            expected_db="sensor_data_lab",
        )
    assert exc_info.value.code == "multi_host_dsn"
    assert SAMPLE_AUTH not in str(exc_info.value)

    target = qdd.TargetSpec(
        role="sensor",
        engine="postgres",
        container_name="munbon-lab-ts",
        owner_label_key="munbon.lab.owner",
        image_digest=TS_DIGEST,
        platform="linux/arm64",
        host="127.0.0.1",
        port=15439,
        container_port="5432/tcp",
        database="sensor_data_lab",
        dsn_env="LAB_SENSOR_URL",
    )

    bad_cases = [
        ("container_owner_mismatch", _container_json(label_val="someone-else"), _image_json()),
        ("container_owner_mismatch", _container_json(label_key=""), _image_json()),
        ("container_host_network", _container_json(network_mode="host"), _image_json()),
        ("container_host_network", _container_json(network_mode="container:other"), _image_json()),
        ("container_non_loopback_bind", _container_json(host_ip="0.0.0.0"), _image_json()),
        ("container_port_mismatch", _container_json(host_port="15499"), _image_json()),
        (
            "container_non_loopback_bind",
            _container_json(
                ports={
                    "5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "15439"}],
                    "8000/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8000"}],
                }
            ),
            _image_json(),
        ),
        (
            "image_digest_mismatch",
            _container_json(),
            _image_json(repo_digests=[f"timescale/timescaledb-ha@sha256:{'f' * 64}"]),
        ),
        (
            "image_digest_mismatch",
            _container_json(),
            _image_json(repo_digests=[f"wrong/repo@sha256:{DIGEST_HEX}"]),
        ),
        (
            "image_platform_mismatch",
            _container_json(),
            _image_json(arch="amd64"),
        ),
    ]
    for expected_code, c_json, i_json in bad_cases:
        with pytest.raises(qdd.QualificationError) as exc_info:
            qdd.verify_container_target(
                target,
                OWNER_MARKER,
                "127.0.0.1",
                15439,
                _default_fake_runner(container_payload=c_json, image_payload=i_json),
            )
        assert exc_info.value.code == expected_code

    # docker.io/ prefix normalization must pass when repo+digest match
    verified = qdd.verify_container_target(
        target,
        OWNER_MARKER,
        "127.0.0.1",
        15439,
        _default_fake_runner(
            image_payload=_image_json(repo_digests=[f"docker.io/{TS_DIGEST}"])
        ),
    )
    assert verified["matched_binding"] == "127.0.0.1:15439->5432/tcp"


def test_required_dsn_is_present_for_every_selected_suite(tmp_path: Path) -> None:
    repo = _init_fake_repo(tmp_path)
    interps = _make_interpreters(tmp_path)
    pm2_home = _make_pm2_home(tmp_path)

    suite_targets: dict[str, dict[str, dict[str, Any]]] = {
        "scheduler": _pg_target("scheduler", "scheduler_test_lab", dsn_env="LAB_SCHED_URL"),
        "scheduler-migrations": _pg_target(
            "scheduler_migrations", "scheduler_mig_test_lab", dsn_env="LAB_SCHED_MIG_URL"
        ),
        "bff": _pg_target("bff", "bff_test_lab", dsn_env="LAB_BFF_URL", digest=PG_DIGEST),
        "ros": {
            **_pg_target("ros_publication", "ros_pub_test_lab", dsn_env="LAB_ROS_PUB_URL", digest=PG_DIGEST),
            **_pg_target("ros_immutability", "ros_imm_test_lab", dsn_env="LAB_ROS_IMM_URL", digest=PG_DIGEST),
            **_pg_target("ros_dsn", "ros_dsn_test_lab", dsn_env="LAB_ROS_DSN_URL", digest=PG_DIGEST),
        },
        "flow": _pg_target("flow", "flow_test_lab", dsn_env="LAB_FLOW_URL"),
        "scada": _pg_target("scada", "scada_test_lab", dsn_env="LAB_SCADA_URL"),
        "sensor": _pg_target(
            "sensor",
            "sensor_data_lab",
            dsn_env="LAB_SENSOR_URL",
            extra={"pm2_home": pm2_home, "pm2_target": "sensor-data-lab-dummy"},
        ),
        "smartfarm": {
            **_pg_target("sensor_db", "smartfarm_sensor_lab", dsn_env="LAB_SF_SENSOR_URL"),
            **_pg_target("config_db", "smartfarm_config_lab", dsn_env="LAB_SF_CONFIG_URL"),
        },
        "smartfarm-mssql": _mssql_target(),
        "smartfarm-preflight": {
            **_pg_target("sensor_db", "smartfarm_sensor_lab", dsn_env="LAB_SF_SENSOR_URL"),
            **_pg_target("config_db", "smartfarm_config_lab", dsn_env="LAB_SF_CONFIG_URL"),
        },
    }

    for suite, targets in suite_targets.items():
        profile = _write_profile(tmp_path, interps, targets)
        with pytest.raises(qdd.QualificationError) as exc_info:
            qdd.run_qualification(
                profile_path=profile,
                suite=suite,
                evidence_dir=tmp_path / f"ev-{suite}",
                repo_root=repo,
                expected_commit=CANDIDATE_SHA,
                caller_env={},
                runner=_default_fake_runner(),
            )
        assert exc_info.value.status == "BLOCKED"

    # Smartfarm sensor/config DB collision must be refused
    collide = _write_profile(
        tmp_path,
        interps,
        {
            **_pg_target("sensor_db", "smartfarm_same_lab", dsn_env="LAB_SF_SENSOR_URL"),
            **_pg_target("config_db", "smartfarm_same_lab", dsn_env="LAB_SF_CONFIG_URL"),
        },
    )
    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.load_and_validate_profile(collide, "smartfarm")
    assert exc_info.value.code == "smartfarm_db_collision"

    # Cross-role DB collision (sensor vs smartfarm sensor_db) must be refused
    cross = _write_profile(
        tmp_path,
        interps,
        {
            **_pg_target("sensor", "shared_sensor_lab", dsn_env="LAB_SENSOR_URL"),
            **_pg_target("sensor_db", "shared_sensor_lab", dsn_env="LAB_SF_SENSOR_URL"),
        },
    )
    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.load_and_validate_profile(cross, "sensor")
    assert exc_info.value.code == "db_role_collision"

    # BFF DB lacking "test" substring must be refused
    bff_bad = _write_profile(
        tmp_path,
        interps,
        _pg_target("bff", "bff_lab_only", dsn_env="LAB_BFF_URL", digest=PG_DIGEST),
    )
    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.load_and_validate_profile(bff_bad, "bff")
    assert exc_info.value.code == "non_disposable_db"

    # ROS DSN lacking percent-encoded userinfo must be refused
    ros_profile = _write_profile(tmp_path, interps, suite_targets["ros"])
    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.run_qualification(
            profile_path=ros_profile,
            suite="ros",
            evidence_dir=tmp_path / "ev-ros-unencoded",
            repo_root=repo,
            expected_commit=CANDIDATE_SHA,
            caller_env={
                "LAB_ROS_PUB_URL": _make_pg_dsn(db="ros_pub_test_lab"),
                "LAB_ROS_IMM_URL": _make_pg_dsn(db="ros_imm_test_lab"),
                "LAB_ROS_DSN_URL": _make_pg_dsn(db="ros_dsn_test_lab", auth_val=SAMPLE_AUTH),
            },
            runner=_default_fake_runner(),
        )
    assert exc_info.value.code == "dsn_encoding_missing"

    # Unsafe MSSQL table name must be refused
    bad_mssql = _write_profile(tmp_path, interps, _mssql_target(table="tb_valve_command"))
    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.load_and_validate_profile(bad_mssql, "smartfarm-mssql")
    assert exc_info.value.code == "unsafe_mssql_table"


def test_profile_rejects_embedded_credentials_dsns_and_unknown_fields(tmp_path: Path) -> None:
    interps = _make_interpreters(tmp_path)
    base_targets = _pg_target("sensor", "sensor_data_lab", dsn_env="LAB_SENSOR_URL")

    # Unknown top-level key
    p1 = _write_profile(tmp_path, interps, base_targets, name="p1.json")
    d1 = json.loads(p1.read_text(encoding="utf-8"))
    d1["extra_field"] = "bad"
    p1.write_text(json.dumps(d1), encoding="utf-8")
    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.load_and_validate_profile(p1, "sensor")
    assert exc_info.value.code == "profile_invalid"

    # Literal DSN inside dsn_env
    literal_dsn_targets = _pg_target(
        "sensor", "sensor_data_lab", dsn_env=_make_pg_dsn(db="sensor_data_lab")
    )
    p2 = _write_profile(tmp_path, interps, literal_dsn_targets, name="p2.json")
    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.load_and_validate_profile(p2, "sensor")
    assert exc_info.value.code == "profile_credentials_forbidden"

    # Unknown target key (e.g. embedded auth field)
    p3 = _write_profile(tmp_path, interps, base_targets, name="p3.json")
    d3 = json.loads(p3.read_text(encoding="utf-8"))
    d3["targets"]["sensor"]["inline_auth"] = SAMPLE_AUTH
    p3.write_text(json.dumps(d3), encoding="utf-8")
    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.load_and_validate_profile(p3, "sensor")
    assert exc_info.value.code == "profile_invalid"


def test_env_injection_never_inherits_operator_targets(tmp_path: Path) -> None:
    repo = _init_fake_repo(tmp_path)
    interps = _make_interpreters(tmp_path)
    calls: list[tuple[list[str], Path | None, dict[str, str]]] = []
    profile = _write_profile(
        tmp_path,
        interps,
        {
            **_pg_target("sensor_db", "smartfarm_sensor_lab", dsn_env="LAB_SF_SENSOR_URL"),
            **_pg_target("config_db", "smartfarm_config_lab", dsn_env="LAB_SF_CONFIG_URL"),
        },
    )
    pg_pw_key = _auth_key("PG")
    aws_key = "AWS_" + "SEC" + "RET_ACCESS_KEY"
    admin_tok_key = "ADMIN_" + "TOK" + "EN"
    caller_env = {
        "TIMESCALE_HOST": "operator-prod.internal",
        "POSTGRES_URL": "postgresql://op@operator-prod.internal:5432/munbon_dev",
        pg_pw_key: "operator-leak-val",
        aws_key: "dummy-operator-aws-val",
        "MSSQL_HOST": "scada-prod.internal",
        admin_tok_key: "dummy-operator-admin-val",
        "PM2_HOME": "/home/operator/.pm2",
        "GIT_DIR": "/tmp/evil-git-dir",
        "GIT_WORK_TREE": "/tmp/evil-worktree",
        "LAB_SF_SENSOR_URL": _make_pg_dsn(db="smartfarm_sensor_lab"),
        "LAB_SF_CONFIG_URL": _make_pg_dsn(db="smartfarm_config_lab"),
    }

    def runner(argv, cwd, env, timeout):
        cmd = list(argv)
        if Path(cmd[0]).name == "psql" and "current_database()" in " ".join(cmd):
            db = env.get("PGDATABASE", "")
            return _default_fake_runner(db_name=db, calls=calls)(argv, cwd, env, timeout)
        if Path(cmd[0]).name == "npm" and "test:integration" in cmd:
            return _default_fake_runner(
                jest_payload=_jest_json(
                    [
                        "outbox.integration.spec.js",
                        "timescaleRepository.outbox.spec.js",
                        "baseline-demand.spec.js",
                        "plot_configurations_constraint.spec.js",
                    ],
                    total=4,
                    passed=4,
                ),
                calls=calls,
            )(argv, cwd, env, timeout)
        return _default_fake_runner(calls=calls)(argv, cwd, env, timeout)

    result = qdd.run_qualification(
        profile_path=profile,
        suite="smartfarm",
        evidence_dir=tmp_path / "ev-env-clean",
        repo_root=repo,
        expected_commit=CANDIDATE_SHA,
        caller_env=caller_env,
        runner=runner,
    )
    assert result["status"] == "PASS"

    # Verify git calls strip GIT_DIR / GIT_WORK_TREE
    git_calls = [c for c in calls if Path(c[0][0]).name == "git"]
    assert git_calls
    for _cmd, _cwd, env in git_calls:
        assert "GIT_DIR" not in env
        assert "GIT_WORK_TREE" not in env
        assert env.get("GIT_CONFIG_NOSYSTEM") == "1"

    npm_calls = [c for c in calls if Path(c[0][0]).name == "npm" and "--version" not in c[0]]
    assert len(npm_calls) == 3
    for cmd, _cwd, env in npm_calls:
        assert env.get("SMARTFARM_SKIP_DOTENV") == "true"
        assert aws_key not in env
        assert "MSSQL_HOST" not in env
        assert admin_tok_key not in env
        assert "POSTGRES_URL" not in env
        assert "PM2_HOME" not in env
        assert env.get(pg_pw_key) is None
        if "migrate:outbox" in cmd or "migrate:outbox:verify" in cmd:
            assert env.get("TIMESCALE_HOST") == "127.0.0.1"
            assert env.get("TIMESCALE_DB") == "smartfarm_sensor_lab"
        else:
            assert "TIMESCALE_HOST" not in env

    for env_name in (".env", ".env.ec2"):
        bad_file = repo / "services" / "sensor-data" / env_name
        bad_file.write_text("DUMMY=1\n", encoding="utf-8")
        try:
            with pytest.raises(qdd.QualificationError) as exc_info:
                qdd.verify_candidate_repo(repo, CANDIDATE_SHA, _default_fake_runner())
            assert exc_info.value.code == "operator_env_present"
        finally:
            bad_file.unlink()


def test_selected_interpreter_is_explicit_and_has_dependencies(tmp_path: Path) -> None:
    interps = _make_interpreters(tmp_path)
    profile = qdd.LabProfile(
        schema_version=qdd.SCHEMA_VERSION,
        run_id="run-001",
        candidate_sha=CANDIDATE_SHA,
        owner_marker=OWNER_MARKER,
        interpreters={
            "python_scheduler": "relative/python3",
            "psql": interps["psql"],
            "docker": interps["docker"],
        },
        targets={},
    )
    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.verify_interpreters(profile, "scheduler", _default_fake_runner())
    assert exc_info.value.code == "relative_interpreter"

    # scheduler omits psycopg2; scheduler-migrations & ros include dotenv; flow includes pytest_cov
    probe_cmds: dict[str, str] = {}

    def record_probe(argv, cwd, env, timeout):
        cmd = list(argv)
        if Path(cmd[0]).name.startswith("py-") and "-c" in cmd:
            probe_cmds[Path(cmd[0]).name + ":" + cmd[-1]] = cmd[-1]
            return _ok_result()
        return _default_fake_runner()(argv, cwd, env, timeout)

    valid_profile = qdd.LabProfile(
        schema_version=qdd.SCHEMA_VERSION,
        run_id="run-001",
        candidate_sha=CANDIDATE_SHA,
        owner_marker=OWNER_MARKER,
        interpreters=interps,
        targets={},
    )
    qdd.verify_interpreters(valid_profile, "scheduler", record_probe)
    qdd.verify_interpreters(valid_profile, "scheduler-migrations", record_probe)
    qdd.verify_interpreters(valid_profile, "ros", record_probe)
    qdd.verify_interpreters(valid_profile, "flow", record_probe)
    joined = "\n".join(probe_cmds.values())
    assert "psycopg2" not in joined
    assert any("asyncpg" in v and "dotenv" not in v for v in probe_cmds.values())
    assert any("dotenv" in v for v in probe_cmds.values())
    assert any("pytest_cov" in v for v in probe_cmds.values())

    # sensor must require pm2 unconditionally
    no_pm2 = qdd.LabProfile(
        schema_version=qdd.SCHEMA_VERSION,
        run_id="run-001",
        candidate_sha=CANDIDATE_SHA,
        owner_marker=OWNER_MARKER,
        interpreters={k: v for k, v in interps.items() if k != "pm2"},
        targets={},
    )
    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.verify_interpreters(no_pm2, "sensor", _default_fake_runner())
    assert exc_info.value.code == "missing_interpreter"

    # Missing asyncpg fails closed
    def missing_asyncpg(argv, cwd, env, timeout):
        cmd = list(argv)
        if Path(cmd[0]).name == "py-scheduler" and "-c" in cmd:
            return subprocess.CompletedProcess(cmd, 1, "", "ModuleNotFoundError: asyncpg")
        return _default_fake_runner()(argv, cwd, env, timeout)

    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.verify_interpreters(valid_profile, "scheduler", missing_asyncpg)
    assert exc_info.value.code == "python_deps_missing"


def test_missing_service_node_modules_blocks_without_creating_evidence_dir(
    tmp_path: Path,
) -> None:
    repo = _init_fake_repo(tmp_path, with_node_bins=False)
    interps = _make_interpreters(tmp_path)
    pm2_home = _make_pm2_home(tmp_path)
    evid = tmp_path / "ev-no-nm"
    profile = _write_profile(
        tmp_path,
        interps,
        _pg_target(
            "sensor",
            "sensor_data_lab",
            dsn_env="LAB_SENSOR_URL",
            extra={"pm2_home": pm2_home, "pm2_target": "sensor-data-lab-dummy"},
        ),
    )
    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.run_qualification(
            profile_path=profile,
            suite="sensor",
            evidence_dir=evid,
            repo_root=repo,
            expected_commit=CANDIDATE_SHA,
            caller_env={"LAB_SENSOR_URL": _make_pg_dsn(db="sensor_data_lab")},
            runner=_default_fake_runner(),
        )
    assert exc_info.value.code == "node_deps_missing"
    assert exc_info.value.status == "BLOCKED"
    assert not evid.exists()


def test_node_bin_dir_precedes_psql_parent_in_suite_and_pm2_paths(
    tmp_path: Path,
) -> None:
    repo = _init_fake_repo(tmp_path)
    interps = _make_interpreters(tmp_path)
    pm2_home = _make_pm2_home(tmp_path)
    calls: list[tuple[list[str], Path | None, dict[str, str]]] = []
    profile = _write_profile(
        tmp_path,
        interps,
        _pg_target(
            "sensor",
            "sensor_data_lab",
            dsn_env="LAB_SENSOR_URL",
            extra={"pm2_home": pm2_home, "pm2_target": "sensor-data-lab-dummy"},
        ),
    )
    res = qdd.run_qualification(
        profile_path=profile,
        suite="sensor",
        evidence_dir=tmp_path / "ev-path-order",
        repo_root=repo,
        expected_commit=CANDIDATE_SHA,
        caller_env={"LAB_SENSOR_URL": _make_pg_dsn(db="sensor_data_lab")},
        runner=_default_fake_runner(calls=calls),
    )
    assert res["status"] == "PASS"

    psql_dir = str(Path(interps["psql"]).parent)
    node_dir = interps["node_bin_dir"]
    pm2_calls = [c for c in calls if Path(c[0][0]).name == "pm2"]
    npm_calls = [c for c in calls if Path(c[0][0]).name == "npm" and "--version" not in c[0]]
    assert pm2_calls and npm_calls
    for _cmd, _cwd, env in pm2_calls + npm_calls:
        path_parts = env["PATH"].split(os.pathsep)
        assert path_parts[0] == node_dir
        assert path_parts.index(node_dir) < path_parts.index(psql_dir)
        assert env.get("HOME")
        assert env.get("TMPDIR")


def test_skips_empty_collection_or_mismatched_candidate_block_pass(
    tmp_path: Path,
) -> None:
    repo = _init_fake_repo(tmp_path)
    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.verify_candidate_repo(
            repo, CANDIDATE_SHA, _default_fake_runner(head_sha="0" * 40)
        )
    assert exc_info.value.code == "candidate_sha_mismatch"

    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.verify_candidate_repo(
            repo, CANDIDATE_SHA, _default_fake_runner(git_status=" M services/auth/index.ts\n")
        )
    assert exc_info.value.code == "dirty_tracked_tree"

    existing = tmp_path / "existing-ev"
    existing.mkdir()
    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.prepare_evidence_dir(existing, repo)
    assert exc_info.value.code == "evidence_dir_exists"

    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.prepare_evidence_dir(repo / "ev-inside", repo)
    assert exc_info.value.code == "evidence_dir_in_repo"

    link_parent = tmp_path / "link-parent"
    link_parent.symlink_to(repo)
    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.prepare_evidence_dir(link_parent / "ev-symlink", repo)
    assert exc_info.value.code == "evidence_dir_in_repo"

    # Vitest 1.1.0 JUnit XML: root <testsuites> omits skipped attribute, child has skipped="4"
    vitest_xml_skipped = (
        '<testsuites name="vitest tests" tests="10" failures="0" errors="0" time="1.0">'
        '<testsuite name="src/command-executions/pg-repository.spec.ts" tests="5" failures="0" errors="0" skipped="4">'
        '<testcase name="t1"><skipped/></testcase>'
        "</testsuite>"
        '<testsuite name="src/command-intents/pg-repository.spec.ts" tests="5" failures="0" errors="0" skipped="0">'
        '<testcase name="t2"/>'
        "</testsuite>"
        "</testsuites>"
    )
    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.parse_and_validate_junit(
            vitest_xml_skipped,
            required_suite_substrings=(
                "src/command-executions/pg-repository.spec.ts",
                "src/command-intents/pg-repository.spec.ts",
            ),
        )
    assert exc_info.value.code == "junit_skipped"

    # Malformed numeric JUnit attribute raises QualificationError (status=FAIL)
    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.parse_and_validate_junit(
            '<testsuite name="x" tests="not-an-int" failures="0" errors="0" skipped="0"/>'
        )
    assert exc_info.value.code == "report_invalid"

    # Missing required scada pg-repository suite
    vitest_missing_pg = (
        '<testsuites name="vitest tests" tests="2" failures="0" errors="0">'
        '<testsuite name="src/other.spec.ts" tests="2" failures="0" errors="0" skipped="0">'
        '<testcase name="t1"/><testcase name="t2"/>'
        "</testsuite></testsuites>"
    )
    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.parse_and_validate_junit(
            vitest_missing_pg,
            required_suite_substrings=("src/command-executions/pg-repository.spec.ts",),
        )
    assert exc_info.value.code == "junit_missing_required_suite"

    # Jest empty collection, runtime error, bool count, missing spec, empty assertionResults
    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.parse_and_validate_jest_json(_jest_json([], total=0, passed=0))
    assert exc_info.value.code == "jest_empty_collection"

    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.parse_and_validate_jest_json(
            _jest_json(["a.spec.ts"], total=0, passed=0, failed_suites=1, success=False)
        )
    assert exc_info.value.code == "jest_failed"

    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.parse_and_validate_jest_json(
            _jest_json(["a.spec.ts"], total=1, passed=1, failed_suites=1, success=True)
        )
    assert exc_info.value.code == "jest_failures"

    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.parse_and_validate_jest_json(
            json.dumps({"success": True, "numTotalTests": True, "numPassedTests": 1})
        )
    assert exc_info.value.code == "report_invalid"

    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.parse_and_validate_jest_json(
            _jest_json(["timescale-idempotency.spec.ts"]),
            required_spec_basenames=("timescale-idempotency.spec.ts", "water-level-smoothing.spec.ts"),
        )
    assert exc_info.value.code == "jest_missing_required_spec"

    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.parse_and_validate_jest_json(
            _jest_json(
                ["timescale-idempotency.spec.ts"],
                total=1,
                passed=1,
                assertion_results=[],
            ),
            required_spec_basenames=("timescale-idempotency.spec.ts",),
        )
    assert exc_info.value.code == "jest_empty_required_spec"


def test_missing_timescale_is_not_replaced_by_plain_postgres(tmp_path: Path) -> None:
    dsn = qdd.parse_and_validate_pg_dsn(
        _make_pg_dsn(db="sensor_data_lab", query="sslmode=require"),
        expected_host="127.0.0.1",
        expected_port=15439,
        expected_db="sensor_data_lab",
    )
    assert dsn.sslmode == "require"
    target = qdd.TargetSpec(
        role="sensor",
        engine="postgres",
        container_name="munbon-lab-ts",
        owner_label_key="munbon.lab.owner",
        image_digest=TS_DIGEST,
        platform="linux/arm64",
        host="127.0.0.1",
        port=15439,
        container_port="5432/tcp",
        database="sensor_data_lab",
        dsn_env="LAB_SENSOR_URL",
    )

    # sslmode must propagate as PGSSLMODE to psql
    calls: list[tuple[list[str], Path | None, dict[str, str]]] = []
    qdd.verify_db_capability(
        dsn, target, "/usr/bin/psql", "sensor", "sensor",
        _default_fake_runner(calls=calls),
        tmp_path,
    )
    assert calls[0][2].get("PGSSLMODE") == "require"

    for expected_code, suite_name, role_name, kwargs in (
        ("missing_timescaledb", "sensor", "sensor", {"timescale_installed": False}),
        ("missing_timescale_compression", "sensor", "sensor", {"timescale_license": "apache"}),
        ("missing_timescale_compression", "sensor", "sensor", {"has_compression_fn": False}),
        ("db_server_addr_refused", "sensor", "sensor", {"server_addr": "192.168.215.2"}),
        ("db_server_addr_refused", "sensor", "sensor", {"server_addr": ""}),
        ("db_identity_mismatch", "sensor", "sensor", {"db_name": "wrong_db_lab"}),
        ("missing_producer_columns", "smartfarm", "sensor_db", {"has_producer_cols": False}),
        ("missing_postgis_or_btree_gist", "ros", "ros_publication", {"has_postgis": False}),
        ("missing_postgis_or_btree_gist", "bff", "bff", {"has_btree_gist": False}),
        ("missing_extension_privilege", "ros", "ros_dsn", {"rolsuper": False}),
    ):
        with pytest.raises(qdd.QualificationError) as exc_info:
            qdd.verify_db_capability(
                dsn, target, "/usr/bin/psql", suite_name, role_name,
                _default_fake_runner(**kwargs),
                tmp_path,
            )
        assert exc_info.value.code == expected_code


def test_evidence_and_failures_redact_connection_material(tmp_path: Path) -> None:
    repo = _init_fake_repo(tmp_path)
    interps = _make_interpreters(tmp_path)
    pm2_home = _make_pm2_home(tmp_path)
    calls: list[tuple[list[str], Path | None, dict[str, str]]] = []
    evid = tmp_path / "ev-redact"
    profile = _write_profile(
        tmp_path,
        interps,
        _pg_target(
            "sensor",
            "sensor_data_lab",
            dsn_env="LAB_SENSOR_URL",
            extra={"pm2_home": pm2_home, "pm2_target": "sensor-data-lab-dummy"},
        ),
    )
    dsn = _make_pg_dsn(db="sensor_data_lab", auth_val=ENCODED_AUTH)
    xml_esc = html.escape(ENCODED_RAW_AUTH, quote=True)
    json_esc = json.dumps(ENCODED_RAW_AUTH)[1:-1]
    bad_jest = _jest_json(
        [
            "timescale-idempotency.spec.ts",
            "water-level-smoothing.spec.ts",
            "service-manager.pm2.spec.ts",
        ],
        total=3,
        passed=2,
        failed=1,
        success=False,
        failure_messages=[
            f"connect failed raw={ENCODED_RAW_AUTH} enc={ENCODED_AUTH} xml={xml_esc} js={json_esc} url={dsn}"
        ],
    )
    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.run_qualification(
            profile_path=profile,
            suite="sensor",
            evidence_dir=evid,
            repo_root=repo,
            expected_commit=CANDIDATE_SHA,
            caller_env={"LAB_SENSOR_URL": f"  {dsn}  "},
            runner=_default_fake_runner(
                calls=calls,
                jest_payload=bad_jest,
                cmd_stdout=f"out {ENCODED_RAW_AUTH} {xml_esc} {dsn}",
                cmd_stderr=f"err {ENCODED_AUTH}",
                cmd_rc=1,
            ),
        )
    for leaked in (ENCODED_RAW_AUTH, ENCODED_AUTH, xml_esc, dsn):
        assert leaked not in str(exc_info.value)

    for cmd, _cwd, _env in calls:
        if Path(cmd[0]).name == "psql":
            assert all("postgresql://" not in a and ENCODED_AUTH not in a for a in cmd)

    _assert_checksums_valid(evid)
    for entry in evid.iterdir():
        if entry.name == "SHA256SUMS":
            continue
        text = entry.read_text(encoding="utf-8")
        for leaked in (ENCODED_RAW_AUTH, ENCODED_AUTH, xml_esc, dsn):
            assert leaked not in text

    # Unexpected pre-execution error must also redact secrets
    redactor = qdd.SensitiveRedactor()
    redactor.register_secret(ENCODED_RAW_AUTH)
    assert xml_esc not in redactor.redact(f"err {xml_esc}")
    assert json_esc not in redactor.redact(f"err {json_esc}")


def test_happy_path_sensor_smartfarm_mssql_and_preflight_suites(tmp_path: Path) -> None:
    repo = _init_fake_repo(tmp_path)
    interps = _make_interpreters(tmp_path)
    pm2_home = _make_pm2_home(tmp_path)

    # 1. sensor
    sensor_evid = tmp_path / "ev-sensor"
    sensor_profile = _write_profile(
        tmp_path,
        interps,
        _pg_target(
            "sensor",
            "sensor_data_lab",
            dsn_env="LAB_SENSOR_URL",
            extra={"pm2_home": pm2_home, "pm2_target": "sensor-data-lab-dummy"},
        ),
    )
    res_sensor = qdd.run_qualification(
        profile_path=sensor_profile,
        suite="sensor",
        evidence_dir=sensor_evid,
        repo_root=repo,
        expected_commit=CANDIDATE_SHA,
        caller_env={"LAB_SENSOR_URL": _make_pg_dsn(db="sensor_data_lab")},
        runner=_default_fake_runner(),
    )
    assert res_sensor["status"] == "PASS"
    assert stat.S_IMODE(os.lstat(sensor_evid).st_mode) == 0o700
    _assert_checksums_valid(sensor_evid)

    # PM2 target equal to a production name or missing pm2_home must be refused
    bad_pm2_target = qdd.TargetSpec(
        role="sensor",
        engine="postgres",
        container_name="munbon-lab-ts",
        owner_label_key="munbon.lab.owner",
        image_digest=TS_DIGEST,
        platform="linux/arm64",
        host="127.0.0.1",
        port=15439,
        container_port="5432/tcp",
        database="sensor_data_lab",
        dsn_env="LAB_SENSOR_URL",
        pm2_home=pm2_home,
        pm2_target="smartfarm-workers",
    )
    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.verify_pm2_isolation(bad_pm2_target, repo, interps["pm2"], _default_fake_runner())
    assert exc_info.value.code == "unsafe_pm2_target"

    missing_pm2_home = qdd.TargetSpec(
        role="sensor",
        engine="postgres",
        container_name="munbon-lab-ts",
        owner_label_key="munbon.lab.owner",
        image_digest=TS_DIGEST,
        platform="linux/arm64",
        host="127.0.0.1",
        port=15439,
        container_port="5432/tcp",
        database="sensor_data_lab",
        dsn_env="LAB_SENSOR_URL",
        pm2_home=str(tmp_path / "does-not-exist-pm2"),
        pm2_target="sensor-data-lab-dummy",
    )
    pm2_calls: list[tuple[list[str], Path | None, dict[str, str]]] = []
    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.verify_pm2_isolation(
            missing_pm2_home, repo, interps["pm2"], _default_fake_runner(calls=pm2_calls)
        )
    assert exc_info.value.code == "pm2_home_missing"
    assert not pm2_calls

    # 2. smartfarm-mssql
    mssql_profile = _write_profile(tmp_path, interps, _mssql_target())
    mssql_calls: list[tuple[list[str], Path | None, dict[str, str]]] = []
    res_mssql = qdd.run_qualification(
        profile_path=mssql_profile,
        suite="smartfarm-mssql",
        evidence_dir=tmp_path / "ev-mssql",
        repo_root=repo,
        expected_commit=CANDIDATE_SHA,
        caller_env={"LAB_MSSQL_USER": "sa", "LAB_MSSQL_AUTH": SAMPLE_AUTH},
        runner=_default_fake_runner(
            calls=mssql_calls,
            container_payload=_container_json(host_port="11439", container_port="1433/tcp"),
            image_payload=_image_json(repo_digests=[MSSQL_DIGEST], arch="amd64"),
            jest_payload=_jest_json(["valveCommand.lab.spec.js"], total=1, passed=1),
        ),
    )
    assert res_mssql["status"] == "PASS"
    assert not any(Path(c[0][0]).name == "psql" for c in mssql_calls)

    # 3. smartfarm-preflight injects all 8 TIMESCALE_*/CONFIG_DB_* keys + SMARTFARM_SKIP_DOTENV
    pf_calls: list[tuple[list[str], Path | None, dict[str, str]]] = []
    pf_profile = _write_profile(
        tmp_path,
        interps,
        {
            **_pg_target("sensor_db", "smartfarm_sensor_lab", dsn_env="LAB_SF_SENSOR_URL"),
            **_pg_target("config_db", "smartfarm_config_lab", dsn_env="LAB_SF_CONFIG_URL"),
        },
    )

    def pf_runner(argv, cwd, env, timeout):
        cmd = list(argv)
        if Path(cmd[0]).name == "psql" and "current_database()" in " ".join(cmd):
            return _default_fake_runner(db_name=env.get("PGDATABASE", ""), calls=pf_calls)(
                argv, cwd, env, timeout
            )
        return _default_fake_runner(db_name="smartfarm_sensor_lab", calls=pf_calls)(
            argv, cwd, env, timeout
        )

    res_pf = qdd.run_qualification(
        profile_path=pf_profile,
        suite="smartfarm-preflight",
        evidence_dir=tmp_path / "ev-pf",
        repo_root=repo,
        expected_commit=CANDIDATE_SHA,
        caller_env={
            "LAB_SF_SENSOR_URL": _make_pg_dsn(db="smartfarm_sensor_lab"),
            "LAB_SF_CONFIG_URL": _make_pg_dsn(db="smartfarm_config_lab"),
        },
        runner=pf_runner,
    )
    assert res_pf["status"] == "PASS"
    pf_npm = [c for c in pf_calls if Path(c[0][0]).name == "npm" and "preflight:smartfarm" in c[0]]
    assert len(pf_npm) == 1
    pf_env = pf_npm[0][2]
    for required_key in (
        "SMARTFARM_SKIP_DOTENV",
        "TIMESCALE_URL",
        "TIMESCALE_HOST",
        "TIMESCALE_DB",
        "TIMESCALE_USER",
        _auth_key("TIMESCALE_"),
        "CONFIG_DB_HOST",
        "CONFIG_DB_NAME",
        "CONFIG_DB_USER",
        _auth_key("CONFIG_DB_"),
    ):
        assert pf_env.get(required_key)
    build_npm = [c for c in pf_calls if Path(c[0][0]).name == "npm" and "build" in c[0]]
    assert build_npm[0][2].get("SMARTFARM_SKIP_DOTENV") == "true"

    # preflight approved=False and non-dict JSON fail closed
    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.run_qualification(
            profile_path=pf_profile,
            suite="smartfarm-preflight",
            evidence_dir=tmp_path / "ev-pf-bad",
            repo_root=repo,
            expected_commit=CANDIDATE_SHA,
            caller_env={
                "LAB_SF_SENSOR_URL": _make_pg_dsn(db="smartfarm_sensor_lab"),
                "LAB_SF_CONFIG_URL": _make_pg_dsn(db="smartfarm_config_lab"),
            },
            runner=lambda argv, cwd, env, timeout: _default_fake_runner(
                db_name=env.get("PGDATABASE", "") if env and Path(argv[0]).name == "psql" else "smartfarm_sensor_lab",
                preflight_payload=json.dumps({"approved": False, "commit": CANDIDATE_SHA}),
            )(argv, cwd, env, timeout),
        )
    assert exc_info.value.code == "preflight_not_approved"

    with pytest.raises(qdd.QualificationError) as exc_info:
        qdd.run_qualification(
            profile_path=pf_profile,
            suite="smartfarm-preflight",
            evidence_dir=tmp_path / "ev-pf-list",
            repo_root=repo,
            expected_commit=CANDIDATE_SHA,
            caller_env={
                "LAB_SF_SENSOR_URL": _make_pg_dsn(db="smartfarm_sensor_lab"),
                "LAB_SF_CONFIG_URL": _make_pg_dsn(db="smartfarm_config_lab"),
            },
            runner=lambda argv, cwd, env, timeout: _default_fake_runner(
                db_name=env.get("PGDATABASE", "") if env and Path(argv[0]).name == "psql" else "smartfarm_sensor_lab",
                preflight_payload="[]",
            )(argv, cwd, env, timeout),
        )
    assert exc_info.value.code == "preflight_json_invalid"


def test_happy_path_control_plane_python_and_scada_suites(tmp_path: Path) -> None:
    repo = _init_fake_repo(tmp_path)
    interps = _make_interpreters(tmp_path)

    # scheduler canonicalizes postgres:// -> postgresql://
    sched_calls: list[tuple[list[str], Path | None, dict[str, str]]] = []
    sched_profile = _write_profile(
        tmp_path,
        interps,
        _pg_target("scheduler", "scheduler_test_lab", dsn_env="LAB_SCHED_URL"),
        name="sched.json",
    )
    res = qdd.run_qualification(
        profile_path=sched_profile,
        suite="scheduler",
        evidence_dir=tmp_path / "ev-sched",
        repo_root=repo,
        expected_commit=CANDIDATE_SHA,
        caller_env={"LAB_SCHED_URL": _make_pg_dsn(db="scheduler_test_lab", scheme="postgres")},
        runner=_default_fake_runner(db_name="scheduler_test_lab", calls=sched_calls),
    )
    assert res["status"] == "PASS"
    py_calls = [c for c in sched_calls if Path(c[0][0]).name == "py-scheduler" and "-m" in c[0]]
    assert py_calls[0][2]["SCHEDULER_TEST_POSTGRES_URL"].startswith("postgresql://")

    # scheduler-migrations executes 16 steps (apply-all, 13 rollbacks, apply-all, status)
    mig_calls: list[tuple[list[str], Path | None, dict[str, str]]] = []
    mig_profile = _write_profile(
        tmp_path,
        interps,
        _pg_target("scheduler_migrations", "scheduler_mig_test_lab", dsn_env="LAB_SCHED_MIG_URL"),
        name="sched-mig.json",
    )
    res = qdd.run_qualification(
        profile_path=mig_profile,
        suite="scheduler-migrations",
        evidence_dir=tmp_path / "ev-sched-mig",
        repo_root=repo,
        expected_commit=CANDIDATE_SHA,
        caller_env={"LAB_SCHED_MIG_URL": _make_pg_dsn(db="scheduler_mig_test_lab")},
        runner=_default_fake_runner(db_name="scheduler_mig_test_lab", calls=mig_calls),
    )
    assert res["metrics"]["roundtrip_migrations"] == 13
    mig_py = [c for c in mig_calls if Path(c[0][0]).name == "py-scheduler" and "migrations/migrate.py" in c[0]]
    assert len(mig_py) == 16

    # bff
    bff_profile = _write_profile(
        tmp_path,
        interps,
        _pg_target("bff", "bff_test_lab", dsn_env="LAB_BFF_URL", digest=PG_DIGEST),
        name="bff.json",
    )
    res = qdd.run_qualification(
        profile_path=bff_profile,
        suite="bff",
        evidence_dir=tmp_path / "ev-bff",
        repo_root=repo,
        expected_commit=CANDIDATE_SHA,
        caller_env={"LAB_BFF_URL": _make_pg_dsn(db="bff_test_lab")},
        runner=_default_fake_runner(
            db_name="bff_test_lab", image_payload=_image_json(repo_digests=[PG_DIGEST])
        ),
    )
    assert res["status"] == "PASS"

    # flow redirects COVERAGE_FILE to scratch and omits retired INFLUXDB_ENABLED
    flow_calls: list[tuple[list[str], Path | None, dict[str, str]]] = []
    flow_profile = _write_profile(
        tmp_path,
        interps,
        _pg_target("flow", "flow_test_lab", dsn_env="LAB_FLOW_URL"),
        name="flow.json",
    )
    res = qdd.run_qualification(
        profile_path=flow_profile,
        suite="flow",
        evidence_dir=tmp_path / "ev-flow",
        repo_root=repo,
        expected_commit=CANDIDATE_SHA,
        caller_env={"LAB_FLOW_URL": _make_pg_dsn(db="flow_test_lab")},
        runner=_default_fake_runner(db_name="flow_test_lab", calls=flow_calls),
    )
    assert res["status"] == "PASS"
    flow_py = [c for c in flow_calls if Path(c[0][0]).name == "py-flow" and "-m" in c[0]]
    assert "INFLUXDB_ENABLED" not in flow_py[0][2]
    assert not flow_py[0][2]["COVERAGE_FILE"].startswith(str(repo))

    # ros executes 4 apply steps + 3 pytest sub-runs
    ros_calls: list[tuple[list[str], Path | None, dict[str, str]]] = []
    ros_profile = _write_profile(
        tmp_path,
        interps,
        {
            **_pg_target("ros_publication", "ros_pub_test_lab", dsn_env="LAB_ROS_PUB_URL", digest=PG_DIGEST),
            **_pg_target("ros_immutability", "ros_imm_test_lab", dsn_env="LAB_ROS_IMM_URL", digest=PG_DIGEST),
            **_pg_target("ros_dsn", "ros_dsn_test_lab", dsn_env="LAB_ROS_DSN_URL", digest=PG_DIGEST),
        },
        name="ros.json",
    )
    res = qdd.run_qualification(
        profile_path=ros_profile,
        suite="ros",
        evidence_dir=tmp_path / "ev-ros",
        repo_root=repo,
        expected_commit=CANDIDATE_SHA,
        caller_env={
            "LAB_ROS_PUB_URL": _make_pg_dsn(db="ros_pub_test_lab"),
            "LAB_ROS_IMM_URL": _make_pg_dsn(db="ros_imm_test_lab"),
            "LAB_ROS_DSN_URL": _make_pg_dsn(db="ros_dsn_test_lab", auth_val=ENCODED_AUTH),
        },
        runner=lambda argv, cwd, env, timeout: _default_fake_runner(
            db_name=env.get("PGDATABASE", "") if env and Path(argv[0]).name == "psql" else "ros_pub_test_lab",
            image_payload=_image_json(repo_digests=[PG_DIGEST]),
            calls=ros_calls,
        )(argv, cwd, env, timeout),
    )
    assert res["status"] == "PASS"
    ros_mig = [c for c in ros_calls if "migrations/migrate.py" in c[0]]
    assert len(ros_mig) == 4
    assert set(res["metrics"]) == {"ros-publication", "ros-immutability", "ros-dsn"}

    # scada Vitest 1.1.0 JUnit without skipped attribute on root <testsuites>
    scada_xml = (
        '<testsuites name="vitest tests" tests="4" failures="0" errors="0" time="0.5">'
        '<testsuite name="src/command-executions/pg-repository.spec.ts" tests="2" failures="0" errors="0" skipped="0">'
        '<testcase name="e1"/><testcase name="e2"/></testsuite>'
        '<testsuite name="src/command-intents/pg-repository.spec.ts" tests="2" failures="0" errors="0" skipped="0">'
        '<testcase name="i1"/><testcase name="i2"/></testsuite>'
        "</testsuites>"
    )
    scada_profile = _write_profile(
        tmp_path,
        interps,
        _pg_target("scada", "scada_test_lab", dsn_env="LAB_SCADA_URL"),
        name="scada.json",
    )
    res = qdd.run_qualification(
        profile_path=scada_profile,
        suite="scada",
        evidence_dir=tmp_path / "ev-scada",
        repo_root=repo,
        expected_commit=CANDIDATE_SHA,
        caller_env={"LAB_SCADA_URL": _make_pg_dsn(db="scada_test_lab")},
        runner=_default_fake_runner(db_name="scada_test_lab", junit_payload=scada_xml),
    )
    assert res["status"] == "PASS"
    assert res["metrics"]["tests"] == 4


def test_main_exit_code_for_blocked_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = qdd.main(
        [
            "--profile",
            str(tmp_path / "missing.json"),
            "--suite",
            "sensor",
            "--evidence-dir",
            str(tmp_path / "ev"),
        ]
    )
    assert rc == 2
    assert "BLOCKED [profile_unreadable]" in capsys.readouterr().err


def test_lab_sql_fixtures_match_service_test_contracts() -> None:
    fixtures_dir = REPO_ROOT / "tools" / "dev" / "fixtures"
    sensor_sql = (fixtures_dir / "smartfarm_sensor_lab_schema.sql").read_text(encoding="utf-8")
    assert "public.moisture_readings" in sensor_sql
    assert "moisture_surface_pct" in sensor_sql
    assert "moisture_deep_pct" in sensor_sql
    assert "public.water_level_readings" in sensor_sql
    assert "level_cm" in sensor_sql

    config_sql = (fixtures_dir / "smartfarm_config_lab_schema.sql").read_text(encoding="utf-8")
    assert "ros_gis_smartfarm.crop_seasons" in config_sql
    assert "ros_gis_smartfarm.daily_water_demands_baseline" in config_sql
    assert "water_control_smartfarm.plot_configurations" in config_sql
    assert "NUMERIC(10, 2)" in config_sql
    assert "ON DELETE CASCADE" in config_sql
    assert "BEFORE INSERT OR UPDATE ON ros_gis_smartfarm.crop_seasons" in config_sql
    assert "expected_harvest_date DATE" in config_sql
    assert "'garden'" in config_sql

    mssql_sql = (fixtures_dir / "smartfarm_mssql_lab_schema.sql").read_text(encoding="utf-8")
    assert "dbo.tb_valve_command_lab" in mssql_sql
    assert "valve_name VARCHAR(50)" in mssql_sql
    assert "valve_level INT" in mssql_sql
    assert "startdatetime VARCHAR(50)" in mssql_sql


def test_p06l_files_pass_tracked_secret_scanner() -> None:
    scanner_path = REPO_ROOT / "tools" / "security" / "scan_tracked_secrets.py"
    spec = importlib.util.spec_from_file_location("scan_tracked_secrets", scanner_path)
    assert spec is not None and spec.loader is not None
    scanner = importlib.util.module_from_spec(spec)
    sys.modules["scan_tracked_secrets"] = scanner
    spec.loader.exec_module(scanner)
    policy = scanner._load_policy(REPO_ROOT, CANDIDATE_SHA, object_id_length=40)
    p06l_files = (
        "tools/dev/qualify_disposable_databases.py",
        "tests/dev/test_disposable_database_runner.py",
        "docs/development/LOCAL_DATABASE_GATES.md",
        "tools/dev/fixtures/smartfarm_sensor_lab_schema.sql",
        "tools/dev/fixtures/smartfarm_config_lab_schema.sql",
        "tools/dev/fixtures/smartfarm_mssql_lab_schema.sql",
    )
    blocked: list[Any] = []
    for rel_path in p06l_files:
        raw_bytes = (REPO_ROOT / rel_path).read_bytes()
        for finding in scanner._classify_blob(rel_path, raw_bytes, policy, frozenset()):
            if finding.status == "blocked":
                blocked.append(finding)
    assert blocked == []


def test_python_imports_include_water_planning_core_only_for_bff_and_ros() -> None:
    assert "water_planning_core" in qdd.PYTHON_IMPORTS_BY_SUITE["bff"]
    assert "water_planning_core" in qdd.PYTHON_IMPORTS_BY_SUITE["ros"]
    assert "water_planning_core" not in qdd.PYTHON_IMPORTS_BY_SUITE["scheduler"]
    assert "water_planning_core" not in qdd.PYTHON_IMPORTS_BY_SUITE["flow"]
