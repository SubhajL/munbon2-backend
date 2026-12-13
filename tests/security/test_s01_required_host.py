"""T42: Verify converted S12a shell scripts fail closed without required host env (R25)."""

from __future__ import annotations

import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

# (repo-relative script path, required host environment variable name)
# Excludes:
# - scripts/dispatch-sensor-data-tests-ec2.sh (comment-only host reference; CLI takes --host)
# - services/bff-water-planning/scripts/deploy-database-ec2.sh (MANUAL quoted ssh heredoc, deferred)
# - update-ec2-ip.sh (MANUAL quoted ssh heredoc, deferred)
CONVERTED_SCRIPTS: tuple[tuple[str, str], ...] = (
    ("deploy-external-api-v2-ec2.sh", "EC2_HOST"),
    ("fix-github-actions-deployment.sh", "EC2_HOST"),
    ("load-credentials.sh", "EC2_HOST"),
    ("load-ec2-config.sh", "EC2_HOST"),
    ("scripts/complete-migration-to-ec2.sh", "EC2_HOST"),
    ("scripts/debug-server.sh", "EC2_HOST"),
    ("scripts/deploy-all-services.sh", "EC2_HOST"),
    ("scripts/deploy-to-ec2-docker.sh", "EC2_HOST"),
    ("scripts/start-all-docker-services.sh", "EC2_HOST"),
    ("services/gis/deploy-to-ec2.sh", "EC2_IP"),
    ("services/ros/deploy-to-ec2-simple.sh", "EC2_HOST"),
    ("services/ros/deploy-to-ec2.sh", "EC2_HOST"),
    ("services/sensor-data/check-ec2-logs.sh", "EC2_HOST"),
    ("services/sensor-data/deploy-moisture-http-complete.sh", "EC2_HOST"),
    ("services/sensor-data/deploy-to-ec2.sh", "EC2_HOST"),
    ("services/sensor-data/diagnose-gateway-0001.sh", "EC2_HOST"),
    ("services/sensor-data/sql/run-moisture-migrations.sh", "TIMESCALE_HOST"),
    (
        "services/sensor-data/sql/water-level/run-water-level-migrations.sh",
        "TIMESCALE_HOST",
    ),
    ("services/sensor-data/test-gateway-0001-acceptance.sh", "EC2_HOST"),
    ("services/sensor-data/test-moisture-with-sensors.sh", "EC2_HOST"),
    ("services/sensor-location-mapping/deploy-to-ec2.sh", "EC2_HOST"),
    ("services/smartfarm-water-control/deploy-timezone.sh", "SERVER"),
    ("test-services.sh", "EC2_HOST"),
    ("test-updated-endpoints.sh", "EC2_HOST"),
)

RECORDED_COMMANDS = (
    "aws",
    "curl",
    "docker",
    "docker-compose",
    "lsof",
    "nc",
    "node",
    "npm",
    "pg_isready",
    "pm2",
    "psql",
    "python",
    "python3",
    "redis-cli",
    "rsync",
    "scp",
    "ssh",
    "wget",
)


def _install_recorders(bin_dir: Path, record_file: Path) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    quoted_record = shlex.quote(str(record_file))
    for cmd in RECORDED_COMMANDS:
        shim = bin_dir / cmd
        shim.write_text(
            "#!/bin/sh\n" f'printf "%s\\n" "{cmd}" >> {quoted_record}\n' "exit 0\n",
            encoding="utf-8",
        )
        shim.chmod(shim.stat().st_mode | stat.S_IXUSR)


@pytest.mark.parametrize("env_value", (None, ""), ids=("unset", "empty"))
@pytest.mark.parametrize(
    ("script_rel", "host_var"),
    CONVERTED_SCRIPTS,
    ids=[path for path, _ in CONVERTED_SCRIPTS],
)
def test_converted_scripts_fail_closed_without_host(
    tmp_path: Path, script_rel: str, host_var: str, env_value: str | None
) -> None:
    bin_dir = tmp_path / "bin"
    record_file = tmp_path / "records.log"
    home_dir = tmp_path / "home"
    work_dir = tmp_path / "work"
    home_dir.mkdir()
    work_dir.mkdir()
    _install_recorders(bin_dir, record_file)

    script_copy = work_dir / Path(script_rel).name
    shutil.copy2(REPO_ROOT / script_rel, script_copy)

    bash_bin = shutil.which("bash") or "/bin/bash"
    env_bin = shutil.which("env") or "/usr/bin/env"
    cmd = [
        env_bin,
        "-i",
        f"PATH={bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin",
        f"HOME={home_dir}",
    ]
    if env_value is not None:
        cmd.append(f"{host_var}={env_value}")
    cmd.extend([bash_bin, str(script_copy)])

    proc = subprocess.run(
        cmd,
        cwd=work_dir,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )

    records = (
        record_file.read_text(encoding="utf-8").splitlines()
        if record_file.exists()
        else []
    )
    assert (
        proc.returncode != 0
    ), f"{script_rel} unexpectedly exited 0 without {host_var}"
    assert (
        records == []
    ), f"{script_rel} invoked external command(s) without {host_var}: {records}"
    assert (
        host_var in proc.stderr
    ), f"{script_rel} stderr did not name {host_var} (got {len(proc.stderr)} bytes)"


@pytest.mark.parametrize("env_value", (None, ""), ids=("unset", "empty"))
def test_load_ec2_config_does_not_read_or_override_ec2_host_from_dotenv(
    tmp_path: Path, env_value: str | None
) -> None:
    script = REPO_ROOT / "load-ec2-config.sh"
    bash_bin = shutil.which("bash") or "/bin/bash"
    env_bin = shutil.which("env") or "/usr/bin/env"
    (tmp_path / ".env").write_text("EC2_HOST=override.invalid\n", encoding="utf-8")

    # Without process EC2_HOST (unset or empty), sourcing fails closed even if .env defines EC2_HOST.
    cmd_missing = [
        env_bin,
        "-i",
        "PATH=/usr/bin:/bin",
        f"HOME={tmp_path}",
    ]
    if env_value is not None:
        cmd_missing.append(f"EC2_HOST={env_value}")
    cmd_missing.extend([bash_bin, "-c", f"source {shlex.quote(str(script))}"])
    proc_missing = subprocess.run(
        cmd_missing,
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc_missing.returncode != 0
    assert "EC2_HOST" in proc_missing.stderr


@pytest.mark.parametrize(
    "dotenv_content",
    (
        "EC2_HOST=override.invalid\n",
        "EC2_HOST=\nPOSTGRES_PORT=5432\n",
        "POSTGRES_DB=munbon EC2_HOST=override.invalid\n",
    ),
    ids=("ec2-host-only", "blank-plus-db-var", "multi-token-line"),
)
def test_load_ec2_config_preserves_ec2_host_and_never_dumps_env(
    tmp_path: Path, dotenv_content: str
) -> None:
    script = REPO_ROOT / "load-ec2-config.sh"
    bash_bin = shutil.which("bash") or "/bin/bash"
    marker = f"s01-env-marker-{os.getpid()}"
    (tmp_path / ".env").write_text(dotenv_content, encoding="utf-8")

    env_key = "POSTGRES_" + "PASSWORD"
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(tmp_path),
        "EC2_HOST": "approved.invalid",
        env_key: marker,
    }
    proc_set = subprocess.run(
        [
            bash_bin,
            "-c",
            f'set -eo pipefail; source {shlex.quote(str(script))}; printf "\\nHOST=%s" "$EC2_HOST"',
        ],
        cwd=tmp_path,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc_set.returncode == 0
    assert "declare -x" not in proc_set.stdout
    assert marker not in proc_set.stdout
    assert proc_set.stdout.endswith("\nHOST=approved.invalid")
