"""Acceptance tests for S01 runtime credential fallbacks and deploy inputs (slice S4b)."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
UNIFIED_API = ROOT / "services/sensor-data/src/unified-api.js"
SENSOR_ECOSYSTEM = ROOT / "services/sensor-data/ecosystem.config.js"
EXTERNAL_API = ROOT / "services/external-api/src/external-api-v2-ec2-multi-db.js"
EXTERNAL_API_SINGLE_DB = ROOT / "services/external-api/src/external-api-v2-ec2.js"
EXTERNAL_API_SOURCES = (EXTERNAL_API, EXTERNAL_API_SINGLE_DB)
EXTERNAL_API_KEYS_MODULE = ROOT / "services/external-api/src/external-api-keys.js"
EXTERNAL_DEPLOYER = ROOT / "deploy-external-api-v2-ec2.sh"
FREE_TIER = ROOT / "services/sensor-data/deploy-ec2-free.sh"
ORACLE = ROOT / "services/sensor-data/deploy-oracle-cloud.sh"
ROOT_PM2 = ROOT / "pm2-ecosystem.config.js"
PM2_LAUNCHERS = (SENSOR_ECOSYSTEM, ROOT_PM2)
UNIFIED_REQUIRED = ("INTERNAL_API_KEY", "TIMESCALE_PASSWORD")
MARKER_FILES = (
    ROOT / "docs/FIX_SSH_KEY.md",
    ROOT / "docs/TH-LAB01-PEM-SETUP.md",
    ROOT / "fix-github-actions-deployment.sh",
)
PRIVATE_KEY_MARKER = re.compile(r"BEGIN [A-Z ]*PRIVATE KEY")
RUNTIME_INPUTS = {
    "INTERNAL_API_KEY": "__REDACTED__",
    "TIMESCALE_PASSWORD": "REDACTED",
    "MSSQL_PASSWORD": "[REDACTED]",
}
# The last two keys span every character the key alphabet allows.
SYNTHETIC_API_KEYS = (
    "s01-syn-key-a",
    "s01-syn-key-b",
    "S01.Syn_Key~3+/=",
    "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz",
)
SYNTHETIC_KEY_LIST = ",".join(SYNTHETIC_API_KEYS)
REJECTED_API_KEYS = (
    None,
    "",
    "s01-syn-key-c",
    SYNTHETIC_KEY_LIST,
    "constructor",
    "toString",
    "__proto__",
    "hasOwnProperty",
)
MALFORMED_KEY_LISTS = (
    None,
    "",
    "   ",
    ",",
    "s01-syn-key-a,",
    "s01-syn-key-a,,s01-syn-key-b",
    "s01-syn-key-a, s01-syn-key-b",
    " s01-syn-key-a",
    "s01-syn key-a",
    # dotenv would cut an unquoted value at "#" or strip surrounding quotes.
    "s01-syn-key-a#x,s01-syn-key-b",
    '"s01-syn-key-a"',
    "'s01-syn-key-a'",
    "`s01-syn-key-a`",
    # Non-ASCII: a C-locale [:space:] check would pass a no-break space.
    "s01-syn-kéy-a",
    "s01-syn-key-a ",
)

NODE_STUBS = {
    "express": """
function express() {
  const app = { use() {}, post() {}, put() {}, delete() {},
    get(...handlers) { (globalThis.__s01Routes = globalThis.__s01Routes || []).push(handlers); },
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
    "moment": "module.exports = () => ({ format() { return ''; } });\n",
    "dotenv": "module.exports = { config() { return {}; } };\n",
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


AUTH_PROBE = """
require(process.argv[1]);
const auth = (globalThis.__s01Routes || []).flat().find(
  (handler) => typeof handler === 'function' && handler.name === 'authenticateApiKey');
if (!auth) { console.error('authenticateApiKey is not registered on any route'); process.exit(3); }
const API_KEY_HEADER = 'x-api-key';
const outcomes = JSON.parse(process.argv[2]).map((probe) => {
  const outcome = { probe, status: null, next: false };
  const res = { status(code) { outcome.status = code; return res; }, json() { return res; } };
  auth({ headers: probe === null ? {} : { [API_KEY_HEADER]: probe } }, res, () => { outcome.next = true; });
  return outcome;
});
process.stdout.write('\\n' + JSON.stringify(outcomes) + '\\n');
process.exit(0);
"""


def _load(
    source: Path,
    tmp_path: Path,
    env: dict[str, str],
    *,
    script: str = "require(process.argv[1])",
    args: tuple[str, ...] = (),
    siblings: bool = False,
) -> subprocess.CompletedProcess:
    _stub_modules(tmp_path)
    target = tmp_path / "src" / source.name
    target.parent.mkdir(parents=True, exist_ok=True)
    for file in sorted(source.parent.iterdir()) if siblings else (source,):
        if file.is_file():
            shutil.copyfile(file, target.parent / file.name)
    return subprocess.run(
        [_node(), "-e", script, str(target), *args],
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", **env},
        capture_output=True,
        text=True,
        timeout=60,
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
    if launcher == ROOT_PM2:
        inputs["POSTGRES_PASSWORD"] = "<REDACTED>"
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


def _external_env(
    mssql_credential: str | None = RUNTIME_INPUTS["MSSQL_PASSWORD"],
    api_keys: str | None = SYNTHETIC_KEY_LIST,
    db_host: str | None = "db.example.invalid",
) -> dict[str, str]:
    optional = (
        ("DB_HOST", db_host),
        ("MSSQL_PASSWORD", mssql_credential),
        ("EXTERNAL_API_KEYS", api_keys),
    )
    return dict(
        [("DB_PASSWORD", "<REDACTED>")]
        + [(name, value) for name, value in optional if value is not None]
    )


class TestExternalApi:
    def test_loads_when_the_mssql_password_is_provided(self, tmp_path):
        result = _load(EXTERNAL_API, tmp_path, _external_env(), siblings=True)
        assert result.returncode == 0

    @pytest.mark.parametrize("value", [None, "", "   "])
    def test_fails_closed_without_the_mssql_password(self, tmp_path, value):
        env = _external_env(mssql_credential=value)
        result = _load(EXTERNAL_API, tmp_path, env, siblings=True)
        assert result.returncode != 0
        assert re.search(r"^Error: .*\bMSSQL_PASSWORD\b", result.stderr, re.M)

    @pytest.mark.parametrize("source", EXTERNAL_API_SOURCES, ids=lambda p: p.stem)
    @pytest.mark.parametrize("value", [None, "", "   "])
    def test_fails_closed_without_db_host(self, tmp_path, source, value):
        env = _external_env(db_host=value)
        result = _load(source, tmp_path, env, siblings=True)
        assert result.returncode != 0
        assert re.search(r"^Error: .*\bDB_HOST\b", result.stderr, re.M)


def _probe_api_keys(
    source: Path, tmp_path: Path, probes: tuple[str | None, ...]
) -> list[dict]:
    result = _load(
        source,
        tmp_path,
        _external_env(),
        script=AUTH_PROBE,
        args=(json.dumps(probes),),
        siblings=True,
    )
    if result.returncode != 0:
        pytest.fail(f"auth probe exited {result.returncode}: {result.stderr[-400:]}")
    return json.loads(result.stdout.splitlines()[-1])


@pytest.mark.parametrize("source", EXTERNAL_API_SOURCES, ids=lambda p: p.stem)
class TestExternalApiKeys:
    def test_authenticates_each_configured_key(self, tmp_path, source):
        outcomes = _probe_api_keys(source, tmp_path, SYNTHETIC_API_KEYS)
        assert outcomes == [
            {"probe": key, "status": None, "next": True} for key in SYNTHETIC_API_KEYS
        ]

    def test_rejects_unconfigured_keys_and_inherited_property_names(
        self, tmp_path, source
    ):
        outcomes = _probe_api_keys(source, tmp_path, REJECTED_API_KEYS)
        assert outcomes == [
            {"probe": key, "status": 401, "next": False} for key in REJECTED_API_KEYS
        ]

    @pytest.mark.parametrize("value", MALFORMED_KEY_LISTS)
    def test_fails_at_load_without_a_well_formed_key_list(
        self, tmp_path, source, value
    ):
        env = _external_env(api_keys=value)
        result = _load(source, tmp_path, env, siblings=True)
        assert result.returncode != 0
        assert re.search(r"^Error: .*\bEXTERNAL_API_KEYS\b", result.stderr, re.M)


RECORDER = """#!{python} -I
import json, os, sys
data = b"" if sys.stdin.isatty() else sys.stdin.buffer.read()
entry = dict(name=os.path.basename(sys.argv[0]), argv=sys.argv[1:], env=dict(os.environ), stdin=data.decode("utf-8", "replace"))
with open(os.environ["S01_CAPTURE_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps(entry) + "\\n")
"""

GIT_CLONE = """#!/bin/sh
mkdir -p munbon2-backend/services/sensor-data
"""


def _fake_tools(root: Path, names: tuple[str, ...]) -> Path:
    fakes = root / "fakes"
    fakes.mkdir(exist_ok=True)
    for name in names:
        path = fakes / name
        path.write_text(RECORDER.format(python=sys.executable), encoding="utf-8")
        path.chmod(0o755)
    return fakes


def _records(log: Path) -> list[dict]:
    if not log.exists():
        return []
    return [
        json.loads(line)
        for line in log.read_text(encoding="utf-8").splitlines()
        if line
    ]


class TestExternalApiDeployer:
    def _world(self, tmp_path: Path) -> tuple[Path, dict[str, str], Path]:
        work = tmp_path / "work"
        (work / "services/external-api/src").mkdir(parents=True)
        (work / "services/external-api/package.json").write_text(
            "{}\n", encoding="utf-8"
        )
        shutil.copyfile(
            EXTERNAL_API, work / "services/external-api/src" / EXTERNAL_API.name
        )
        (work / "load-ec2-config.sh").write_text("", encoding="utf-8")
        shutil.copyfile(EXTERNAL_DEPLOYER, work / EXTERNAL_DEPLOYER.name)
        fakes = _fake_tools(tmp_path, ("ssh", "scp", "sleep", "curl", "jq"))
        log = tmp_path / "capture.jsonl"
        env = {
            "PATH": f"{fakes}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "S01_CAPTURE_LOG": str(log),
            "EC2_HOST": "example.invalid",
            "DB_PASSWORD": "<REDACTED>",
            "MSSQL_PASSWORD": RUNTIME_INPUTS["MSSQL_PASSWORD"],
            "EXTERNAL_API_KEYS": SYNTHETIC_KEY_LIST,
        }
        return work, env, log

    def _deploy(self, work: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["/bin/bash", EXTERNAL_DEPLOYER.name],
            cwd=work,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
        )

    @pytest.mark.parametrize("value", MALFORMED_KEY_LISTS)
    def test_refuses_to_deploy_without_a_well_formed_key_list(self, tmp_path, value):
        work, env, log = self._world(tmp_path)
        if value is None:
            del env["EXTERNAL_API_KEYS"]
        else:
            env["EXTERNAL_API_KEYS"] = value
        result = self._deploy(work, env)
        assert result.returncode != 0
        assert [r["name"] for r in _records(log) if r["name"] in ("ssh", "scp")] == []
        assert "EXTERNAL_API_KEYS" in result.stderr

    def test_writes_the_key_list_into_the_remote_env_file_over_ssh_stdin_only(
        self, tmp_path
    ):
        work, env, log = self._world(tmp_path)
        result = self._deploy(work, env)
        records = _records(log)
        env_file = next(
            record["stdin"]
            .split("cat > .env << 'ENVFILE'\n", 1)[1]
            .split("\nENVFILE")[0]
            for record in records
            if record["name"] == "ssh" and "cat > .env" in record["stdin"]
        )
        env_file_lines = [
            line
            for line in env_file.splitlines()
            if line.startswith("EXTERNAL_API_KEYS=")
        ]
        assert result.returncode == 0
        assert env_file_lines == [f"EXTERNAL_API_KEYS={SYNTHETIC_KEY_LIST}"]
        assert not any(
            key in result.stdout + result.stderr for key in SYNTHETIC_API_KEYS
        )
        assert not any(
            key in arg
            for record in records
            for arg in record["argv"]
            for key in SYNTHETIC_API_KEYS
        )

    def test_copies_the_key_module_to_the_service_directory(self, tmp_path):
        work, env, log = self._world(tmp_path)
        result = self._deploy(work, env)
        copies = {}
        for record in _records(log):
            if record["name"] != "scp":
                continue
            argv = record["argv"]
            operands = [
                arg
                for index, arg in enumerate(argv)
                if not arg.startswith("-") and (index == 0 or argv[index - 1] != "-i")
            ]
            *sources, destination = operands
            copies.update((source, destination) for source in sources)
        service_destination = copies.get(str(EXTERNAL_API.relative_to(ROOT)))
        assert result.returncode == 0
        assert service_destination is not None
        assert copies.get(str(EXTERNAL_API_KEYS_MODULE.relative_to(ROOT))) == (
            service_destination
        )

    @pytest.mark.parametrize("name", ["MSSQL_PASSWORD", "DB_PASSWORD"])
    @pytest.mark.parametrize("value", [None, "", "   "])
    def test_refuses_to_deploy_without_each_password(self, tmp_path, name, value):
        work, env, log = self._world(tmp_path)
        if value is None:
            del env[name]
        else:
            env[name] = value
        result = subprocess.run(
            ["/bin/bash", EXTERNAL_DEPLOYER.name],
            cwd=work,
            env=env,
            capture_output=True,
            timeout=60,
        )
        assert result.returncode != 0
        assert [r["name"] for r in _records(log) if r["name"] in ("ssh", "scp")] == []

    def test_writes_the_provided_mssql_password_over_ssh_stdin_only(self, tmp_path):
        work, env, log = self._world(tmp_path)
        result = subprocess.run(
            ["/bin/bash", EXTERNAL_DEPLOYER.name],
            cwd=work,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=60,
        )
        records = _records(log)
        env_lines = [
            line
            for record in records
            if record["name"] == "ssh"
            for line in record["stdin"].splitlines()
            if line.startswith("MSSQL_PASSWORD=")
        ]
        value = RUNTIME_INPUTS["MSSQL_PASSWORD"]
        writes_provided_value = env_lines == [f"MSSQL_PASSWORD={value}"]
        value_in_argv = any(
            value in arg for record in records for arg in record["argv"]
        )
        env_script = next(
            record["stdin"]
            for record in records
            if record["name"] == "ssh" and "cat > .env" in record["stdin"]
        )
        assert result.returncode == 0
        assert writes_provided_value
        assert not value_in_argv
        before_write = env_script.split("cat > .env")[0]
        assert re.search(r"^\s*umask 077\b", before_write, re.M)
        assert re.search(r"^\s*rm -f \.env\s*$", before_write, re.M)


@pytest.mark.parametrize(
    ("generator", "setup_name"),
    [(FREE_TIER, "setup-ec2.sh"), (ORACLE, "setup-on-oracle.sh")],
)
class TestGeneratedSetupScripts:
    def _generate(self, tmp_path: Path, generator: Path, setup_name: str) -> Path:
        work = tmp_path / "work"
        work.mkdir()
        shutil.copyfile(generator, work / generator.name)
        subprocess.run(
            ["/bin/bash", generator.name],
            cwd=work,
            env={"PATH": "/usr/bin:/bin"},
            capture_output=True,
            timeout=60,
            check=True,
        )
        return work / setup_name

    def _run_setup(
        self,
        tmp_path: Path,
        setup: Path,
        env: dict[str, str],
        command: list[str] | None = None,
    ) -> tuple[subprocess.CompletedProcess, list[dict]]:
        fakes = _fake_tools(
            tmp_path,
            (
                "sudo",
                "yum",
                "apt",
                "apt-get",
                "npm",
                "pm2",
                "aws",
                "curl",
                "iptables",
                "netfilter-persistent",
            ),
        )
        git = fakes / "git"
        git.write_text(GIT_CLONE, encoding="utf-8")
        git.chmod(0o755)
        log = tmp_path / "capture.jsonl"
        run_env = {
            "PATH": f"{fakes}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "S01_CAPTURE_LOG": str(log),
            **env,
        }
        result = subprocess.run(
            command or ["/bin/bash", setup.name],
            cwd=setup.parent,
            env=run_env,
            capture_output=True,
            timeout=60,
            stdin=subprocess.DEVNULL,
            preexec_fn=lambda: os.umask(0o022),
        )
        return result, _records(log)

    @pytest.mark.parametrize("value", [None, "   "])
    @pytest.mark.parametrize("missing", sorted(RUNTIME_INPUTS))
    def test_setup_stops_before_any_install_without_each_input(
        self, tmp_path, generator, setup_name, missing, value
    ):
        setup = self._generate(tmp_path, generator, setup_name)
        env = {name: v for name, v in RUNTIME_INPUTS.items() if name != missing}
        if value is not None:
            env[missing] = value
        result, records = self._run_setup(tmp_path, setup, env)
        assert result.returncode != 0
        assert records == []

    @pytest.mark.parametrize("existing", [False, True], ids=["fresh", "rerun"])
    def test_setup_env_file_is_private(self, tmp_path, generator, setup_name, existing):
        setup = self._generate(tmp_path, generator, setup_name)
        env_file = setup.parent / "munbon2-backend/services/sensor-data/.env"
        if existing:
            env_file.parent.mkdir(parents=True)
            env_file.write_text("STALE=1\n", encoding="utf-8")
            env_file.chmod(0o644)
        self._run_setup(tmp_path, setup, dict(RUNTIME_INPUTS))
        assert stat.S_IMODE(env_file.stat().st_mode) == 0o600

    def test_unexported_inputs_still_reach_pm2(self, tmp_path, generator, setup_name):
        setup = self._generate(tmp_path, generator, setup_name)
        assignments = "; ".join(
            f"{name}='{value}'" for name, value in RUNTIME_INPUTS.items()
        )
        command = ["/bin/bash", "-c", f"{assignments}; source ./{setup.name}"]
        _, records = self._run_setup(tmp_path, setup, {}, command)
        started = [
            r for r in records if r["name"] == "pm2" and r["argv"][:1] == ["start"]
        ]
        missing = sorted(
            name
            for name, value in RUNTIME_INPUTS.items()
            if not started or started[0]["env"].get(name) != value
        )
        assert missing == []

    def test_setup_never_hands_inputs_to_a_downloaded_root_script(
        self, tmp_path, generator, setup_name
    ):
        setup = self._generate(tmp_path, generator, setup_name)
        source = setup.read_text(encoding="utf-8")
        assert re.search(r"sudo\s+(-E|--preserve-env\S*)\s+bash", source) is None
        assert source.startswith("#!/bin/bash\n")

    def test_setup_writes_the_provided_inputs_into_the_service_env(
        self, tmp_path, generator, setup_name
    ):
        setup = self._generate(tmp_path, generator, setup_name)
        _, _ = self._run_setup(tmp_path, setup, dict(RUNTIME_INPUTS))
        env_file = setup.parent / "munbon2-backend/services/sensor-data/.env"
        written = dict(
            line.split("=", 1)
            for line in env_file.read_text(encoding="utf-8").splitlines()
            if "=" in line
        )
        mismatched = sorted(
            name for name in RUNTIME_INPUTS if written.get(name) != RUNTIME_INPUTS[name]
        )
        assert mismatched == []


@pytest.mark.parametrize("path", MARKER_FILES, ids=lambda p: p.name)
def test_setup_guides_do_not_embed_a_private_key_header(path):
    offending = [
        number
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if PRIVATE_KEY_MARKER.search(line)
    ]
    assert offending == []


START_SERVICES = ROOT / "start-services-pm2.sh"


@pytest.mark.parametrize("missing", ["INTERNAL_API_KEY", "TIMESCALE_PASSWORD"])
@pytest.mark.parametrize("value", [None, "   "])
def test_start_services_refuses_before_any_side_effect(tmp_path, missing, value):
    work = tmp_path / "work"
    work.mkdir()
    shutil.copyfile(START_SERVICES, work / START_SERVICES.name)
    fakes = _fake_tools(tmp_path, ("pm2", "docker", "docker-compose", "curl", "sleep"))
    log = tmp_path / "capture.jsonl"
    env = {
        "PATH": f"{fakes}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "S01_CAPTURE_LOG": str(log),
        "INTERNAL_API_KEY": "__REDACTED__",
        "TIMESCALE_PASSWORD": "REDACTED",
    }
    if value is None:
        del env[missing]
    else:
        env[missing] = value
    result = subprocess.run(
        ["/bin/bash", START_SERVICES.name],
        cwd=work,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=60,
    )
    assert result.returncode != 0
    assert _records(log) == []
