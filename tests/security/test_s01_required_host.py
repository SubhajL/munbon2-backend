"""T42 & S14: Verify shell scripts and runtime JS fail closed without required host."""

from __future__ import annotations

import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

# (repo-relative script path, required host environment variable name)
CONVERTED_SCRIPTS: tuple[tuple[str, str], ...] = (
    ("services/bff-water-planning/scripts/deploy-database-ec2.sh", "EC2_HOST"),
    ("services/gis/deploy-to-ec2.sh", "EC2_IP"),
    ("services/ros/deploy-to-ec2-simple.sh", "EC2_HOST"),
    ("services/ros/deploy-to-ec2.sh", "EC2_HOST"),
    ("services/sensor-data/sql/run-moisture-migrations.sh", "TIMESCALE_HOST"),
    (
        "services/sensor-data/sql/water-level/run-water-level-migrations.sh",
        "TIMESCALE_HOST",
    ),
    ("services/smartfarm-water-control/deploy-timezone.sh", "SERVER"),
)

RETIRED_HOST_GUARDED_DIRS: tuple[str, ...] = (
    "services/bff-water-control",
    "services/sensor-location-mapping",
)

RETIRED_HOST_GUARDED_PATHS: tuple[str, ...] = (
    "deploy-external-api-v2-ec2.sh",
    "fix-github-actions-deployment.sh",
    "lambda-proxy-function-fixed.js",
    "lambda-proxy-function.js",
    "load-credentials.sh",
    "load-ec2-config.sh",
    "scripts/complete-migration-to-ec2.sh",
    "scripts/debug-server.sh",
    "scripts/deploy-all-services.sh",
    "scripts/deploy-to-ec2-docker.sh",
    "scripts/dispatch-sensor-data-tests-ec2.sh",
    "scripts/start-all-docker-services.sh",
    "services/bff-water-control/src/services/water-control-data.service.js",
    "services/sensor-data/check-ec2-logs.sh",
    "services/sensor-data/deploy-moisture-http-complete.sh",
    "services/sensor-data/deploy-to-ec2.sh",
    "services/sensor-data/diagnose-gateway-0001.sh",
    "services/sensor-data/test-gateway-0001-acceptance.sh",
    "services/sensor-data/test-moisture-with-sensors.sh",
    "services/sensor-location-mapping/deploy-to-ec2.sh",
    "services/sensor-location-mapping/src/config/database.ts",
    "temp_shapefile_check/test_moisture_e2e.js",
    "test-services.sh",
    "test-updated-endpoints.sh",
    "update-ec2-ip.sh",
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


@pytest.mark.parametrize("bad_host", (None, "", "   "), ids=("unset", "empty", "blank"))
def test_deploy_database_ec2_generated_python_fails_closed_without_host(
    tmp_path: Path, bad_host: str | None
) -> None:
    project = tmp_path / "bff-water-planning"
    scripts_dir = project / "scripts"
    migrations_dir = project / "migrations"
    bin_dir = tmp_path / "bin"
    scripts_dir.mkdir(parents=True)
    migrations_dir.mkdir(parents=True)
    bin_dir.mkdir(parents=True)

    script_copy = scripts_dir / "deploy-database-ec2.sh"
    shutil.copy2(
        REPO_ROOT / "services/bff-water-planning/scripts/deploy-database-ec2.sh",
        script_copy,
    )
    (migrations_dir / "001_create_tables.sql").write_text(
        "SELECT 1;\n", encoding="utf-8"
    )
    (migrations_dir / "002_add_daily_demands_tables.sql").write_text(
        "SELECT 1;\n", encoding="utf-8"
    )

    fake_psql = bin_dir / "psql"
    fake_psql.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        '  *pg_extension*) printf "1\\n" ;;\n'
        '  *information_schema.tables*) printf "0\\n" ;;\n'
        '  *) printf "0\\n" ;;\n'
        "esac\n"
        "exit 0\n",
        encoding="utf-8",
    )
    fake_psql.chmod(0o755)

    bash_bin = shutil.which("bash") or "/bin/bash"
    db_secret_marker = f"s01-db-secret-{os.getpid()}"
    env_pw_key = "EC2_DB_" + "PASSWORD"
    if bad_host == "   ":
        blank_proc = subprocess.run(
            [bash_bin, str(script_copy)],
            cwd=project,
            env={
                "PATH": f"{bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin",
                "HOME": str(tmp_path),
                "EC2_HOST": "   ",
                env_pw_key: db_secret_marker,
            },
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert blank_proc.returncode != 0
        assert "EC2_HOST" in blank_proc.stderr
        assert not (scripts_dir / "test-ec2-connection.py").exists()

    env = {
        "PATH": f"{bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin",
        "HOME": str(tmp_path),
        "EC2_HOST": "approved.invalid",
        env_pw_key: db_secret_marker,
    }
    deploy_proc = subprocess.run(
        [bash_bin, str(script_copy)],
        cwd=project,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert deploy_proc.returncode == 0, deploy_proc.stderr
    assert db_secret_marker not in deploy_proc.stdout + deploy_proc.stderr
    env_deploy = (project / ".env.ec2-deploy").read_text(encoding="utf-8")
    assert "@approved.invalid:5432/" in env_deploy
    assert "http://approved.invalid:3011" in env_deploy
    generated_py = scripts_dir / "test-ec2-connection.py"
    assert generated_py.is_file()

    stub_dir = tmp_path / "py_stubs"
    stub_dir.mkdir()
    connect_log = tmp_path / "asyncpg_connect.log"
    (stub_dir / "asyncpg.py").write_text(
        "from pathlib import Path\n"
        "async def connect(**kwargs):\n"
        f"    Path({str(connect_log)!r}).write_text('called', encoding='utf-8')\n"
        "    raise RuntimeError('stub connect should not be reached')\n",
        encoding="utf-8",
    )

    py_env = {
        "PATH": "/usr/bin:/bin",
        "PYTHONPATH": str(stub_dir),
        env_pw_key: db_secret_marker,
    }
    if bad_host is not None:
        py_env["EC2_HOST"] = bad_host
    py_proc = subprocess.run(
        [sys.executable, "-B", str(generated_py)],
        cwd=project,
        env=py_env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert py_proc.returncode != 0
    assert "EC2_HOST" in py_proc.stderr
    assert not connect_log.exists()


def _install_js_stubs(root: Path) -> None:
    stubs = {
        "express": (
            "function express() {\n"
            "  const routes = {};\n"
            "  const app = {\n"
            "    use() {},\n"
            "    get(p, h) { routes[p] = h; },\n"
            "    post() {}, put() {}, delete() {},\n"
            "    listen(port, host, cb) { if (typeof cb === 'function') cb(); "
            "return { close() {} }; },\n"
            "  };\n"
            "  globalThis.__s01ExpressRoutes = routes;\n"
            "  return app;\n"
            "}\n"
            "express.json = () => (req, res, next) => next();\n"
            "express.text = () => (req, res, next) => next();\n"
            "module.exports = express;\n"
        ),
        "pg": (
            "class Pool { constructor(cfg) { this.config = cfg; "
            "globalThis.__s01PoolConfigs = globalThis.__s01PoolConfigs || []; "
            "globalThis.__s01PoolConfigs.push(cfg); } "
            "query() { return Promise.resolve({ rows: [] }); } end() {} }\n"
            "class Client { constructor(cfg) { this.config = cfg; } "
            "connect() { return Promise.resolve(); } "
            "query() { return Promise.resolve({ rows: [] }); } end() {} }\n"
            "module.exports = { Pool, Client };\n"
        ),
        "pino": ("module.exports = () => ({ info() {}, warn() {}, error() {} });\n"),
        "dotenv": "module.exports = { config() { return {}; } };\n",
    }
    for name, source in stubs.items():
        pkg = root / "node_modules" / name
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "index.js").write_text(source, encoding="utf-8")


def _install_local_service_stubs(work_dir: Path) -> None:
    utils_dir = work_dir / "utils"
    config_dir = work_dir / "config"
    utils_dir.mkdir(parents=True, exist_ok=True)
    config_dir.mkdir(parents=True, exist_ok=True)
    (utils_dir / "logger.js").write_text(
        "const log = { info() {}, warn() {}, error() {} };\n"
        "module.exports = Object.assign(log, { logger: log });\n",
        encoding="utf-8",
    )
    (config_dir / "database.js").write_text(
        "module.exports = { getPostgresPool: () => ({ query() {} }) };\n",
        encoding="utf-8",
    )
    (config_dir / "kafka.js").write_text(
        "module.exports = { publishMessage: async () => {}, KafkaTopics: {} };\n",
        encoding="utf-8",
    )


def _clean_git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_SYSTEM=os.devnull,
    )
    return env


def _ts_search_paths() -> list[str]:
    paths = [str(REPO_ROOT / "infra/pm2"), str(REPO_ROOT)]
    proc = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "rev-parse", "--git-common-dir"],
        capture_output=True,
        text=True,
        timeout=10,
        env=_clean_git_env(),
        check=False,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        common_dir = Path(proc.stdout.strip())
        if not common_dir.is_absolute():
            common_dir = (REPO_ROOT / common_dir).resolve()
        paths.append(str(common_dir.parent / "infra/pm2"))
    return paths


def _transpile_ts(source: Path, target: Path) -> None:
    node = shutil.which("node")
    assert node is not None, "node is required for TS host tests"
    script = (
        "const ts = require(require.resolve('typescript', "
        "{ paths: process.argv.slice(3) }));"
        "const fs = require('fs');"
        "const out = ts.transpileModule(fs.readFileSync(process.argv[1], 'utf8'),"
        "{ compilerOptions: { module: ts.ModuleKind.CommonJS, "
        "esModuleInterop: true, target: ts.ScriptTarget.ES2020 } });"
        "fs.writeFileSync(process.argv[2], out.outputText);"
    )
    proc = subprocess.run(
        [node, "-e", script, str(source), str(target), *_ts_search_paths()],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        pytest.fail(f"typescript transpilation failed: {proc.stderr[-300:]}")


JS_RUNTIME_HOST_CASES: tuple[tuple[str, str, dict[str, str]], ...] = (
    (
        "services/awd-control/src/services/scada-gate-control.service.js",
        "SCADA_DB_HOST",
        {"SCADA_DB_PASSWORD": "[REDACTED]"},
    ),
    (
        "services/sensor-data/sql/water-level/run-migration.js",
        "TIMESCALE_HOST",
        {"TIMESCALE_PASSWORD": "[REDACTED]"},
    ),
    (
        "services/sensor-data/src/simple-http-server-fixed.js",
        "DB_HOST",
        {"DB_PASSWORD": "[REDACTED]"},
    ),
    (
        "services/sensor-data/src/unified-sensor-server.js",
        "DB_HOST",
        {"DB_PASSWORD": "[REDACTED]"},
    ),
)


@pytest.mark.parametrize("bad_host", (None, "", "   "), ids=("unset", "empty", "blank"))
@pytest.mark.parametrize(
    ("rel_path", "host_var", "extra_env"),
    JS_RUNTIME_HOST_CASES,
    ids=[case[0] for case in JS_RUNTIME_HOST_CASES],
)
def test_runtime_js_modules_fail_closed_without_required_host(
    tmp_path: Path,
    rel_path: str,
    host_var: str,
    extra_env: dict[str, str],
    bad_host: str | None,
) -> None:
    node = shutil.which("node")
    assert node is not None, "node is required for runtime host tests"

    _install_js_stubs(tmp_path)
    target = tmp_path / "work" / "services" / Path(rel_path).name
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO_ROOT / rel_path, target)
    _install_local_service_stubs(tmp_path / "work")

    env = {"PATH": "/usr/bin:/bin", **extra_env}
    if bad_host is not None:
        env[host_var] = bad_host

    proc = subprocess.run(
        [node, "-e", "require(process.argv[1])", str(target)],
        cwd=tmp_path,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode != 0, f"{rel_path} unexpectedly loaded without {host_var}"
    assert re.search(
        rf"^Error: .*\b{re.escape(host_var)}\b", proc.stderr, re.M
    ), f"{rel_path} stderr did not name {host_var}: {proc.stderr[-300:]}"


def test_js_fallback_precedence_and_public_host_wiring(tmp_path: Path) -> None:
    node = shutil.which("node")
    assert node is not None
    _install_js_stubs(tmp_path)
    _install_local_service_stubs(tmp_path / "work")

    # scada-gate-control.service.js: blank SCADA_DB_HOST falls back to EC2_HOST
    scada_target = tmp_path / "work/services/scada-gate-control.service.js"
    scada_target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        REPO_ROOT / "services/awd-control/src/services/scada-gate-control.service.js",
        scada_target,
    )
    scada_proc = subprocess.run(
        [
            node,
            "-e",
            "require(process.argv[1]); console.log(globalThis.__s01PoolConfigs[0].host);",
            str(scada_target),
        ],
        cwd=tmp_path,
        env={
            "PATH": "/usr/bin:/bin",
            "SCADA_DB_HOST": "   ",
            "EC2_HOST": "  scada-fallback.invalid ",
            "SCADA_DB_" + "PASSWORD": "[REDACTED]",
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert scada_proc.returncode == 0, scada_proc.stderr
    assert scada_proc.stdout.strip() == "scada-fallback.invalid"

    # simple-http-server-fixed.js & unified-sensor-server.js: DB_HOST + PUBLIC_HOST
    for rel_path in (
        "services/sensor-data/src/simple-http-server-fixed.js",
        "services/sensor-data/src/unified-sensor-server.js",
    ):
        target = tmp_path / "work/services" / Path(rel_path).name
        shutil.copy2(REPO_ROOT / rel_path, target)
        probe = (
            "require(process.argv[1]);\n"
            "(async () => {\n"
            "  let healthBody, rootBody;\n"
            "  await globalThis.__s01ExpressRoutes['/health']({}, "
            "{ status() { return this; }, json(b) { healthBody = b; } });\n"
            "  globalThis.__s01ExpressRoutes['/']({}, "
            "{ status() { return this; }, json(b) { rootBody = b; } });\n"
            "  console.log(JSON.stringify({ "
            "poolHost: globalThis.__s01PoolConfigs[0].host, "
            "ec2_ip: healthBody.ec2_ip, dbHost: rootBody.database.host }));\n"
            "})();\n"
        )
        for env_extra, expected_ec2_ip in (
            ({"EC2_HOST": "  public-edge.invalid "}, "public-edge.invalid"),
            ({"EC2_HOST": "   "}, "internal-db.invalid"),
        ):
            proc = subprocess.run(
                [node, "-e", probe, str(target)],
                cwd=tmp_path,
                env={
                    "PATH": "/usr/bin:/bin",
                    "DB_HOST": "  internal-db.invalid ",
                    "DB_" + "PASSWORD": "[REDACTED]",
                    **env_extra,
                },
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            assert proc.returncode == 0, proc.stderr
            assert (
                proc.stdout.strip()
                == f'{{"poolHost":"internal-db.invalid","ec2_ip":"{expected_ec2_ip}",'
                '"dbHost":"internal-db.invalid"}'
            )


def test_dual_write_ts_config_local_only_and_dual_write_host_guards(
    tmp_path: Path,
) -> None:
    node = shutil.which("node")
    assert node is not None
    _install_js_stubs(tmp_path)
    target = tmp_path / "dual-write.config.js"
    _transpile_ts(
        REPO_ROOT / "services/sensor-data/src/config/dual-write.config.ts", target
    )

    # Local-only mode (ENABLE_DUAL_WRITE=false) succeeds without EC2 hosts.
    local_probe = (
        "const m = require(process.argv[1]);\n"
        "const cfg = m.getDualWriteConfig();\n"
        "const val = m.validateEc2Config();\n"
        "console.log(JSON.stringify({ dual: cfg.enableDualWrite, "
        "host: cfg.ec2Database.host ?? null, valid: val.valid }));\n"
    )
    local_proc = subprocess.run(
        [node, "-e", local_probe, str(target)],
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", "ENABLE_DUAL_WRITE": "false"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert local_proc.returncode == 0, local_proc.stderr
    assert local_proc.stdout.strip() == '{"dual":false,"host":null,"valid":true}'

    # Dual-write enabled without EC2_DB_HOST / EC2_HOST fails closed.
    for bad in (None, "", "   "):
        env_bad = {"PATH": "/usr/bin:/bin", "ENABLE_DUAL_WRITE": "true"}
        if bad is not None:
            env_bad["EC2_DB_HOST"] = bad
            env_bad["EC2_HOST"] = bad
        bad_proc = subprocess.run(
            [node, "-e", "require(process.argv[1]).getDualWriteConfig()", str(target)],
            cwd=tmp_path,
            env=env_bad,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert bad_proc.returncode != 0
        assert "EC2_DB_HOST or EC2_HOST must be set" in bad_proc.stderr

        val_proc = subprocess.run(
            [
                node,
                "-e",
                "const v = require(process.argv[1]).validateEc2Config(); "
                "console.log(JSON.stringify(v));",
                str(target),
            ],
            cwd=tmp_path,
            env={**env_bad, "EC2_DB_" + "PASSWORD": "[REDACTED]"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert val_proc.returncode == 0, val_proc.stderr
        assert '"valid":false' in val_proc.stdout

    # Dual-write enabled with EC2_HOST fallback resolves host & passes validation.
    ok_proc = subprocess.run(
        [node, "-e", local_probe, str(target)],
        cwd=tmp_path,
        env={
            "PATH": "/usr/bin:/bin",
            "ENABLE_DUAL_WRITE": "true",
            "EC2_DB_HOST": "   ",
            "EC2_HOST": "  ec2-fallback.invalid ",
            "EC2_DB_" + "PASSWORD": "[REDACTED]",
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert ok_proc.returncode == 0, ok_proc.stderr
    assert ok_proc.stdout.strip() == (
        '{"dual":true,"host":"ec2-fallback.invalid","valid":true}'
    )


def test_awd_ts_backup_host_guards(tmp_path: Path) -> None:
    node = shutil.which("node")
    assert node is not None
    _install_js_stubs(tmp_path)
    _install_local_service_stubs(tmp_path / "work")

    # awd-control TS backup parity
    awd_target = tmp_path / "work/services/scada-gate-control.service.js"
    awd_target.parent.mkdir(parents=True, exist_ok=True)
    _transpile_ts(
        REPO_ROOT
        / "services/awd-control/src_typescript_backup/services/scada-gate-control.service.ts",
        awd_target,
    )
    awd_bad = subprocess.run(
        [node, "-e", "require(process.argv[1])", str(awd_target)],
        cwd=tmp_path,
        env={
            "PATH": "/usr/bin:/bin",
            "SCADA_DB_HOST": "   ",
            "SCADA_DB_" + "PASSWORD": "[REDACTED]",
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert awd_bad.returncode != 0
    assert "SCADA_DB_HOST or EC2_HOST must be set" in awd_bad.stderr


def _git_ls_files(
    root: Path, *extra_args: str, pathspecs: tuple[str, ...]
) -> list[str]:
    command = [
        "git",
        "--literal-pathspecs",
        "-c",
        f"core.excludesFile={os.devnull}",
        "-C",
        str(root),
        "ls-files",
        "-z",
        *extra_args,
        "--",
        *pathspecs,
    ]
    output = subprocess.check_output(command, env=_clean_git_env())
    if not output:
        return []
    return sorted(
        entry.decode("utf-8", errors="surrogateescape")
        for entry in output.split(b"\x00")
        if entry
    )


def test_retired_host_guarded_paths_are_absent() -> None:
    linked_dirs = [d for d in RETIRED_HOST_GUARDED_DIRS if os.path.islink(REPO_ROOT / d)]
    assert linked_dirs == [], f"retired host-guarded dirs must not be symlinks: {linked_dirs}"
    tracked_dirs = _git_ls_files(REPO_ROOT, pathspecs=RETIRED_HOST_GUARDED_DIRS)
    assert tracked_dirs == [], f"retired host-guarded dirs remain tracked: {tracked_dirs[:10]}"
    untracked_dirs = _git_ls_files(
        REPO_ROOT,
        "--others",
        "--exclude-standard",
        pathspecs=RETIRED_HOST_GUARDED_DIRS,
    )
    assert untracked_dirs == [], (
        f"retired host-guarded dirs have unignored leftovers: {untracked_dirs[:10]}"
    )
    tracked_files = _git_ls_files(REPO_ROOT, pathspecs=RETIRED_HOST_GUARDED_PATHS)
    assert tracked_files == [], f"retired host-guarded files remain tracked: {tracked_files}"
    present = [rel for rel in RETIRED_HOST_GUARDED_PATHS if os.path.lexists(REPO_ROOT / rel)]
    assert present == [], f"retired host-guarded files remain on disk: {present}"


def test_env_example_files_leave_legacy_host_keys_empty() -> None:
    expected = (
        (".env.example", "EC2_HOST="),
        ("services/daily-chart-notifier/.env.example", "SSH_HOST="),
    )
    for rel_path, expected_line in expected:
        lines = (REPO_ROOT / rel_path).read_text(encoding="utf-8").splitlines()
        assert expected_line in lines, f"{rel_path} missing empty {expected_line}"


def test_full_tree_baseline_has_zero_entries() -> None:
    lines = (
        (REPO_ROOT / ".security/full-tree-baseline.txt")
        .read_text(encoding="utf-8")
        .splitlines()
    )
    comments = [line for line in lines if line.startswith("#")]
    entries = [
        line.strip() for line in lines if line.strip() and not line.startswith("#")
    ]
    assert len(comments) == 7
    assert entries == []
