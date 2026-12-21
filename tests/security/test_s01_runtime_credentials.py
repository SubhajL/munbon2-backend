"""Acceptance tests for S01 runtime credential fallbacks and retired paths (slice S4b)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
UNIFIED_API = ROOT / "services/sensor-data/src/unified-api.js"
SENSOR_ECOSYSTEM = ROOT / "services/sensor-data/ecosystem.config.js"
PM2_LAUNCHERS = (SENSOR_ECOSYSTEM,)
UNIFIED_REQUIRED = ("INTERNAL_API_KEY", "TIMESCALE_PASSWORD")
MARKER_FILES = (
    ROOT / "docs/FIX_SSH_KEY.md",
    ROOT / "docs/TH-LAB01-PEM-SETUP.md",
)
PRIVATE_KEY_MARKER = re.compile(r"BEGIN [A-Z ]*PRIVATE KEY")
RUNTIME_INPUTS = {
    "INTERNAL_API_KEY": "__REDACTED__",
    "TIMESCALE_PASSWORD": "REDACTED",
    "MSSQL_PASSWORD": "[REDACTED]",
}

RETIRED_CREDENTIAL_GUARDED_DIRS = ("services/external-api",)
RETIRED_CREDENTIAL_GUARDED_PATHS = (
    "services/external-api/src/external-api-v2-ec2-multi-db.js",
    "services/external-api/src/external-api-v2-ec2.js",
    "services/external-api/src/external-api-keys.js",
    "deploy-external-api-v2-ec2.sh",
    "services/sensor-data/deploy-ec2-free.sh",
    "services/sensor-data/deploy-oracle-cloud.sh",
    "pm2-ecosystem.config.js",
    "fix-github-actions-deployment.sh",
    "start-services-pm2.sh",
)

NODE_STUBS = {
    "express": """
function express() {
  const app = { use() {}, post() {}, put() {}, delete() {}, get() {},
    listen(...args) { const done = args.find(a => typeof a === 'function'); if (done) done(); return { close() {} }; } };
  return app;
}
express.json = () => (req, res, next) => next();
express.Router = () => ({ use() {}, get() {}, post() {} });
module.exports = express;
""",
    "pg": """
class Pool {
  constructor(config) { this.config = config; }
  query(text, params, callback) {
    const done = typeof params === 'function' ? params : callback;
    if (done) { setImmediate(() => done(new Error('stub database'))); return undefined; }
    return new Promise(() => {});
  }
  on() {}
  connect() { return new Promise(() => {}); }
}
module.exports = { Pool };
""",
    "mssql": """
class ConnectionPool { constructor(config) { this.config = config; } connect() { return new Promise(() => {}); } on() {} }
module.exports = { ConnectionPool, connect() { return new Promise(() => {}); } };
""",
    "cors": "module.exports = () => (req, res, next) => next();\n",
}


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.fail("node is required for the runtime credential tests")
    return node


def _stub_modules(root: Path) -> None:
    for name, source in NODE_STUBS.items():
        package = root / "node_modules" / name
        package.mkdir(parents=True)
        (package / "index.js").write_text(source, encoding="utf-8")


def _load(
    source: Path,
    tmp_path: Path,
    env: dict[str, str],
) -> subprocess.CompletedProcess:
    _stub_modules(tmp_path)
    target = tmp_path / "src" / source.name
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    return subprocess.run(
        [_node(), "-e", "require(process.argv[1])", str(target)],
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", **env},
        capture_output=True,
        text=True,
        timeout=60,
    )


def _clean_git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_SYSTEM=os.devnull,
    )
    return env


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


class TestUnifiedApi:
    def test_loads_with_every_runtime_input_and_never_prints_the_internal_key(
        self, tmp_path
    ):
        result = _load(UNIFIED_API, tmp_path, dict(RUNTIME_INPUTS))
        assert result.returncode == 0
        assert RUNTIME_INPUTS["INTERNAL_API_KEY"] not in result.stdout + result.stderr

    @pytest.mark.parametrize("name", UNIFIED_REQUIRED)
    @pytest.mark.parametrize("value", [None, "", "   "])
    def test_fails_closed_without_each_required_input(self, tmp_path, name, value):
        env = dict(RUNTIME_INPUTS)
        if value is None:
            del env[name]
        else:
            env[name] = value
        result = _load(UNIFIED_API, tmp_path, env)
        assert result.returncode != 0
        assert re.search(rf"^Error: .*\b{name}\b", result.stderr, re.M)

    def test_loads_without_the_unused_mssql_password(self, tmp_path):
        env = {name: RUNTIME_INPUTS[name] for name in UNIFIED_REQUIRED}
        result = _load(UNIFIED_API, tmp_path, env)
        assert result.returncode == 0

    def test_has_no_literal_mssql_password_fallback(self):
        source = UNIFIED_API.read_text(encoding="utf-8")
        fallback = r"MSSQL_PASSWORD\s*(\|\||\?\?)\s*['\"`]"
        assert re.search(fallback, source) is None


@pytest.mark.parametrize("launcher", PM2_LAUNCHERS, ids=lambda p: p.name)
@pytest.mark.parametrize("provided", [True, False], ids=["provided", "absent"])
def test_pm2_launchers_take_unified_api_inputs_only_from_the_environment(
    launcher, provided
):
    script = (
        "const config = require(process.argv[1]);"
        "const app = config.apps.find(a => a.script === 'src/unified-api.js');"
        "const names = JSON.parse(process.argv[2]);"
        "console.log(JSON.stringify(names.filter("
        "n => app.env[n] !== process.env[n])));"
    )
    inputs = dict(RUNTIME_INPUTS)
    env = {"PATH": "/usr/bin:/bin"}
    if provided:
        env.update(inputs)
    result = subprocess.run(
        [_node(), "-e", script, str(launcher), json.dumps(sorted(inputs))],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0
    assert json.loads(result.stdout) == []


@pytest.mark.parametrize("path", MARKER_FILES, ids=lambda p: p.name)
def test_setup_guides_do_not_embed_a_private_key_header(path):
    offending = [
        number
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if PRIVATE_KEY_MARKER.search(line)
    ]
    assert offending == []


def test_retired_credential_guarded_paths_are_absent():
    linked_dirs = [
        d for d in RETIRED_CREDENTIAL_GUARDED_DIRS if os.path.islink(ROOT / d)
    ]
    assert linked_dirs == [], (
        f"retired credential-guarded dirs must not be symlinks: {linked_dirs}"
    )
    tracked_dirs = _git_ls_files(ROOT, pathspecs=RETIRED_CREDENTIAL_GUARDED_DIRS)
    assert tracked_dirs == [], (
        f"retired credential-guarded dirs remain tracked: {tracked_dirs[:10]}"
    )
    untracked_dirs = _git_ls_files(
        ROOT,
        "--others",
        "--exclude-standard",
        pathspecs=RETIRED_CREDENTIAL_GUARDED_DIRS,
    )
    assert untracked_dirs == [], (
        f"retired credential-guarded dirs have unignored leftovers: {untracked_dirs[:10]}"
    )
    tracked_files = _git_ls_files(ROOT, pathspecs=RETIRED_CREDENTIAL_GUARDED_PATHS)
    assert tracked_files == [], (
        f"retired credential-guarded files remain tracked: {tracked_files}"
    )
    present = [rel for rel in RETIRED_CREDENTIAL_GUARDED_PATHS if os.path.lexists(ROOT / rel)]
    assert present == [], f"retired credential-guarded files remain on disk: {present}"
