"""Static, Compose, TLS, security, and harness unit tests for W2-S2b LOCAL-RC-2."""

from __future__ import annotations

import fnmatch
import importlib.util
import os
import re
import stat
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Any

import pytest
import yaml

OPS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = OPS_DIR.parents[1]
SERVICE_DIR = REPO_ROOT / "services" / "canal-control-api"
SCANNER_PATH = REPO_ROOT / "tools" / "security" / "scan_tracked_secrets.py"

EXPECTED_SYNTAX_PREFIX = "docker/dockerfile:1.7@sha256:"
EXPECTED_PYTHON_IMAGE = (
    "python:3.11-slim-bookworm"
    "@sha256:239247b4474bd06f64928957080b8b3f0e6b889288c1d1c9cbe77ad489628254"
)
EXPECTED_POSTGIS_IMAGE = (
    "postgis/postgis:16-3.4"
    "@sha256:44126d872ac91993766c341e369c539e8196614321765d36a6f1bab0419a5fa5"
)
EXPECTED_TIMESCALE_IMAGE = (
    "timescale/timescaledb-ha:pg15"
    "@sha256:3a447f43528da6f6126d303041a28e2fd438b0f82c0c08053a259cfa9ea9c1b9"
)
EXPECTED_REDIS_IMAGE = (
    "redis:7-alpine"
    "@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe"
)

INSTALL_ORDER = (
    "packages/water-planning-core",
    "services/ros-gis-integration",
    "services/bff-water-planning",
    "services/flow-monitoring",
    "services/scheduler",
    "services/canal-control-api",
)

BANNED_PACKAGES = (
    "motor",
    "aioredis",
    "geopandas",
    "shapely",
    "pyproj",
    "scikit-learn",
    "joblib",
    "alembic",
    "passlib",
    "python-jose",
    "opentelemetry-",
)

COMPOSE_FILES = (
    "docker-compose.yml",
    "docker-compose.gce-4gb.yml",
    "docker-compose.gce-8gb.yml",
    "docker-compose.local-rc2.yml",
)

DARK_FLAGS = {
    "GATES_API_ENABLED": "false",
    "CONTROL_EXECUTION_MODE": "disabled",
    "CONTROL_READBACK_RECONCILIATION_MODE": "off",
    "DAILY_REQUIREMENT_ENABLED": "false",
    "DAILY_REQUIREMENT_STARTUP_CATCHUP_ENABLED": "false",
    "DAILY_REQUIREMENT_SCHEDULE_ENABLED": "false",
    "ROS_LEGACY_SYNC_ENABLED": "false",
    "BFF_LEGACY_SYNC_ENABLED": "false",
    "BFF_DAILY_DEMAND_SCHEDULER_ENABLED": "false",
    "PLANNING_DEPTH_WRITES_ENABLED": "false",
    "USE_MOCK_SERVER": "false",
}

_REQUIRED_VAR_RE = re.compile(r"\$\{([A-Z][A-Z0-9_]*):\?[^}]*\}")
_UNQUOTED_REQUIRED_RE = re.compile(r"""(^|[\s=:])\$\{[A-Z][A-Z0-9_]*:\?[^}]*\}""", re.MULTILINE)


def _load_yaml(name: str) -> dict[str, Any]:
    path = OPS_DIR / name
    assert path.is_file(), f"missing Compose file: {path}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"{name} must parse to a YAML mapping"
    return data


def _load_local_rc2_module() -> Any:
    mod_path = OPS_DIR / "local_rc2.py"
    assert mod_path.is_file(), f"missing {mod_path}"
    spec = importlib.util.spec_from_file_location("local_rc2_mod", mod_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_env_example() -> dict[str, str]:
    path = OPS_DIR / ".env.example"
    assert path.is_file(), f"missing {path}"
    entries: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        assert "=" in line, f"invalid .env.example line: {raw!r}"
        key, val = line.split("=", 1)
        assert key not in entries, f"duplicate .env.example key: {key}"
        entries[key] = val
    return entries


def _is_ignored(rel_path: str, rules: list[str]) -> bool:
    """Evaluate Dockerignore pattern ordering (last matching rule wins)."""
    ignored = False
    for raw in rules:
        negated = raw.startswith("!")
        pat = raw[1:] if negated else raw
        if pat.endswith("/**"):
            base = pat[:-3]
            matched = rel_path == base or rel_path.startswith(base + "/")
        elif pat.startswith("**/"):
            suffix = pat[3:]
            matched = (
                fnmatch.fnmatch(rel_path, suffix)
                or any(fnmatch.fnmatch(part, suffix) for part in rel_path.split("/"))
                or rel_path.endswith("/" + suffix)
                or f"/{suffix}/" in f"/{rel_path}/"
            )
        else:
            matched = (
                fnmatch.fnmatch(rel_path, pat)
                or rel_path == pat
                or rel_path.startswith(pat + "/")
            )
        if matched:
            ignored = not negated
    return ignored


def _dummy_compose_env(tmp_path: Path) -> dict[str, str]:
    env_example = _load_env_example()
    env = dict(os.environ)
    ca_file = tmp_path / "ca.crt"
    cert_file = tmp_path / "server.crt"
    key_file = tmp_path / "server.key"
    for p in (ca_file, cert_file, key_file):
        p.write_text("placeholder", encoding="utf-8")

    dummy_pg_tok = "placeholder-pg-only"
    dummy_ts_tok = "placeholder-ts-only"
    dummy_rd_tok = "placeholder-rd-only"
    pg_scheme = "postgresql" + "://"
    rd_scheme = "redis" + "://"
    overrides = {
        "COMPOSE_PROJECT_NAME": "munbon-canal-local-rc2-000000000000",
        "CANAL_PG_CA_CERT_HOST_PATH": str(ca_file),
        "LOCAL_RC2_TLS_DIR": str(tmp_path),
        "CANAL_HOST_PORT": "18000",
        "POSTGRES_USER": "munbon_test",
        "POSTGRES_DB": "munbon_canal",
        "TIMESCALE_USER": "munbon_ts",
        "TIMESCALE_DB": "munbon_flow_ts",
        "POSTGRES_URL": f"{pg_scheme}munbon_test:{dummy_pg_tok}@postgis:5432/munbon_canal?sslmode=verify-full",
        "TIMESCALE_URL": f"{pg_scheme}munbon_ts:{dummy_ts_tok}@timescaledb:5432/munbon_flow_ts?sslmode=verify-full",
        "REDIS_BASE_URL": f"{rd_scheme}:{dummy_rd_tok}@redis:6379/0",
        "CORS_ORIGINS": "https://ops.example.invalid",
        "JWT_ISSUER": "munbon-auth-rc2",
        "JWT_AUDIENCE": "munbon-canal-rc2",
        "JWT_CLAIM_POLICY_MODE": "strict",
        "ENVIRONMENT": "production",
        "LOG_LEVEL": "INFO",
    }
    for key in env_example:
        env[key] = overrides.get(key, "placeholder-value-for-config-check-only")
    for key, val in overrides.items():
        env[key] = val
    return env


def test_t01_dockerfile_pinned_multistage_offline_nonroot_healthcheck():
    dockerfile = SERVICE_DIR / "Dockerfile"
    assert dockerfile.is_file(), f"missing {dockerfile}"
    text = dockerfile.read_text(encoding="utf-8")
    lines = text.splitlines()

    assert lines[0].startswith(f"# syntax={EXPECTED_SYNTAX_PREFIX}"), "syntax frontend must be digest-pinned"
    from_lines = re.findall(r"^FROM\s+(\S+)(?:\s+AS\s+(\S+))?", text, flags=re.MULTILINE)
    assert len(from_lines) >= 2, "Dockerfile must be multi-stage"
    for image, _ in from_lines:
        assert image == EXPECTED_PYTHON_IMAGE, f"unpinned or wrong FROM image: {image}"

    # Parse actual pip install commands (NOT COPY lines) and enforce exact order & offline flags.
    pip_install_cmds = [
        line.strip().removeprefix("RUN ").removeprefix("&& ").strip()
        for line in lines
        if "pip install" in line and "/build/" in line
    ]
    found_order: list[str] = []
    for cmd in pip_install_cmds:
        if "requirements.txt" in cmd:
            continue
        for flag in ("--no-cache-dir", "--no-index", "--no-build-isolation", "--no-deps"):
            assert flag in cmd, f"offline pip install missing {flag}: {cmd}"
        target = cmd.rstrip("\\").strip().split()[-1].removeprefix("/build/")
        found_order.append(target)
    assert found_order == list(INSTALL_ORDER), f"offline install order mismatch: {found_order}"

    assert "python -m pip check" in text
    assert "CreateSolver('GLOP')" in text
    assert "verify_prediction_engine_descriptor(default_prediction_engine_descriptor_path())" in text
    assert re.search(r"^USER\s+(?!root\b|0\b)\S+", text, flags=re.MULTILINE)
    assert "HEALTHCHECK" in text and "ProxyHandler({})" in text and "http://127.0.0.1:8000/health" in text
    assert "d.get('status')=='healthy'" in text
    assert "canal_control_api.main:create_runtime_app" in text
    assert '"--factory"' in text
    assert '"--workers", "1"' in text

    for banned in BANNED_PACKAGES:
        assert not re.search(rf"\b{re.escape(banned)}", text), f"banned package in Dockerfile: {banned}"
    assert "ENV JWT_SECRET_KEY" not in text
    assert "ENV POSTGRES_URL" not in text
    assert "ARG " not in text


def test_t02_dockerignore_tight_allowlist_and_ordering():
    ignore_path = SERVICE_DIR / "Dockerfile.dockerignore"
    assert ignore_path.is_file(), f"missing {ignore_path}"
    rules = [
        line.strip()
        for line in ignore_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert rules[0] == "*", "Dockerfile.dockerignore must start with deny-all '*'"

    # Required runtime assets must actually exist and remain NOT ignored after full rule evaluation.
    required_assets = (
        "packages/water-planning-core/pyproject.toml",
        "packages/water-planning-core/_build/pep517_backend.py",
        "packages/water-planning-core/src/water_planning_core/db/postgres_dsn.py",
        "services/ros-gis-integration/data/requirement_sources.json",
        "services/ros-gis-integration/migrations/0001_dataset_version_parent.up.sql",
        "services/bff-water-planning/migrations/009_crop_registry.sql",
        "services/flow-monitoring/data/prediction-engine/prediction-engine-v1.json",
        "services/flow-monitoring/data/model-releases/engineering-prior-v5-v1.json",
        "services/flow-monitoring/requirements.txt",
        "services/scheduler/migrations/0001_control_plan_drafts.up.sql",
        "services/canal-control-api/requirements.txt",
    )
    for asset in required_assets:
        assert (REPO_ROOT / asset).exists(), f"missing repo asset: {asset}"
        assert not _is_ignored(asset, rules), f"required asset excluded by Dockerfile.dockerignore: {asset}"

    # Unrelated scripts, root tests, env files, and keys MUST be ignored.
    excluded_sentinels = (
        "services/flow-monitoring/test_something.py",
        "services/flow-monitoring/scripts/deploy.sh",
        "services/flow-monitoring/tests/unit/test_x.py",
        "services/scheduler/src/.env.local",
        "services/scheduler/src/server.key",
        "services/bff-water-planning/src/ca.pem",
        "services/scada-gate-control/src/index.ts",
    )
    for sentinel in excluded_sentinels:
        assert _is_ignored(sentinel, rules), f"sentinel should be ignored: {sentinel}"


def test_t03_compose_matrix_pins_digests_hardening_tls_and_scanner_syntax():
    expected_images = {
        "postgis": EXPECTED_POSTGIS_IMAGE,
        "timescaledb": EXPECTED_TIMESCALE_IMAGE,
        "redis": EXPECTED_REDIS_IMAGE,
    }
    base = _load_yaml("docker-compose.yml")
    local = _load_yaml("docker-compose.local-rc2.yml")

    for name in COMPOSE_FILES:
        raw = (OPS_DIR / name).read_text(encoding="utf-8")
        assert not re.search(r"(?<![a-z])sslrootcert", raw, flags=re.IGNORECASE), (
            f"{name}: must not use sslrootcert query param"
        )
        assert "SSL_CERT_FILE" not in raw, f"{name}: must use PGSSLROOTCERT, not SSL_CERT_FILE"
        assert not _UNQUOTED_REQUIRED_RE.search(raw), f"{name}: unquoted :? interpolation detected"
        data = _load_yaml(name)
        for svc_name, svc in data.get("services", {}).items():
            if "image" in svc and "build" not in svc:
                img = svc["image"]
                assert "@sha256:" in img, f"{name}:{svc_name} remote image must be digest-pinned: {img}"
                if svc_name in expected_images:
                    assert img == expected_images[svc_name], f"{name}:{svc_name} unexpected digest: {img}"

    app = base["services"]["canal-control-api"]
    mig = base["services"]["canal-migrate"]
    assert app["image"] == mig["image"], "app and migrate must share one image reference"
    assert mig["profiles"] == ["migrate"]
    assert mig["read_only"] is True
    assert mig["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in mig["security_opt"]
    mig_cmd = " ".join(mig["command"])
    assert "apply-all" in mig_cmd and "provision-timescale" in mig_cmd and "verify-timescale" in mig_cmd
    assert mig["healthcheck"] == {"disable": True}, "one-shot migrate must disable inherited HTTP healthcheck"
    assert app["platform"] == "linux/amd64"
    assert app["read_only"] is True
    assert app["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in app["security_opt"]
    assert app["init"] is True
    assert app["user"] == "10001:10001"
    assert all(p.startswith("127.0.0.1:") for p in app["ports"])

    env = app["environment"]
    assert "PGSSLROOTCERT" in env
    for flag, expected_val in DARK_FLAGS.items():
        assert str(env.get(flag)).lower() == expected_val, f"dark flag mismatch: {flag}"
    assert any(":/run/secrets/pg-ca.crt:ro" in v for v in app["volumes"])

    for db_svc in ("postgis", "timescaledb"):
        svc = local["services"][db_svc]
        if db_svc == "postgis":
            assert svc["platform"] == "linux/amd64"
        else:
            assert "linux/amd64" in svc["platform"]
            assert svc["user"] == "0:0", "timescaledb must bridge host TLS ownership before gosu drop"
        assert "ports" not in svc, f"{db_svc} must not publish host ports"
        assert "no-new-privileges:true" in svc["security_opt"]

    redis_svc = local["services"]["redis"]
    assert "linux/amd64" in redis_svc["platform"]
    assert redis_svc["user"] == "999:999"
    assert redis_svc["read_only"] is True
    assert redis_svc["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in redis_svc["security_opt"]
    assert "ports" not in redis_svc
    ep = " ".join(redis_svc["entrypoint"])
    assert "requirepass" in ep and "REDIS_PASSWORD" in ep and "exec redis-server -" in ep
    assert "command" not in redis_svc, "redis password must be fed via stdin, not argv"


def _assert_workers_one(cmd: list[Any]) -> None:
    str_cmd = [str(x) for x in cmd]
    idx = str_cmd.index("--workers")
    assert idx + 1 < len(str_cmd) and str_cmd[idx + 1] == "1", f"expected --workers 1, got {str_cmd}"


def test_t04_gce_profiles_and_merged_compose_config_including_migrate(tmp_path: Path):
    gce4 = _load_yaml("docker-compose.gce-4gb.yml")
    gce8 = _load_yaml("docker-compose.gce-8gb.yml")

    app4 = gce4["services"]["canal-control-api"]
    assert app4["environment"]["POOL_PROFILE"] == "gce-4gb"
    assert app4["mem_limit"] == "1536m"
    _assert_workers_one(app4["command"])

    app8 = gce8["services"]["canal-control-api"]
    assert app8["environment"]["POOL_PROFILE"] == "gce-8gb"
    assert app8["mem_limit"] == "3072m"
    _assert_workers_one(app8["command"])

    dummy_env = _dummy_compose_env(tmp_path)
    for profile_file, expected_profile, expected_mem_bytes in (
        ("docker-compose.gce-4gb.yml", "gce-4gb", str(1536 * 1024 * 1024)),
        ("docker-compose.gce-8gb.yml", "gce-8gb", str(3072 * 1024 * 1024)),
    ):
        proc = subprocess.run(
            [
                "docker",
                "compose",
                "-f",
                str(OPS_DIR / "docker-compose.yml"),
                "-f",
                str(OPS_DIR / profile_file),
                "-f",
                str(OPS_DIR / "docker-compose.local-rc2.yml"),
                "--profile",
                "migrate",
                "config",
            ],
            env=dummy_env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"compose config failed for {profile_file}: {proc.stderr}"
        merged = yaml.safe_load(proc.stdout)
        svc = merged["services"]["canal-control-api"]
        mig = merged["services"]["canal-migrate"]
        assert svc["environment"]["POOL_PROFILE"] == expected_profile
        assert str(svc["mem_limit"]) == expected_mem_bytes
        assert svc["read_only"] is True
        assert svc["cap_drop"] == ["ALL"]
        assert svc["user"] == "10001:10001"
        assert svc["image"] == mig["image"]
        assert mig["read_only"] is True
        assert mig["cap_drop"] == ["ALL"]
        assert mig["healthcheck"]["disable"] is True
        assert all(p.get("host_ip") == "127.0.0.1" for p in svc["ports"])


def test_t05_env_example_empty_placeholders_cover_required_vars():
    env_example = _load_env_example()
    for key, val in env_example.items():
        assert val == "", f".env.example key {key} must have empty placeholder value"

    required_vars: set[str] = set()
    for name in ("docker-compose.yml", "docker-compose.local-rc2.yml"):
        raw = (OPS_DIR / name).read_text(encoding="utf-8")
        for match in _REQUIRED_VAR_RE.finditer(raw):
            required_vars.add(match.group(1))
    assert required_vars, "expected required variables in Compose files"
    missing = sorted(required_vars - set(env_example))
    assert missing == [], f".env.example missing required Compose vars: {missing}"


def test_t06_bootstrap_security_ca_separation_and_jti_parity(tmp_path: Path):
    mod = _load_local_rc2_module()
    from canal_control_api.settings import validate_monolith_postgres_dsn
    from munbon_canal.scheduler.core.auth import _jti_identity_digest as sched_digest
    from water_planning_core.core.secrets import assert_strong_secret

    assert mod._jti_identity_digest("jti-123", "iss-abc") == sched_digest("jti-123", "iss-abc")

    # Reject inside repo, symlinked state dir, and non-empty directory.
    with pytest.raises(ValueError, match="outside the repository"):
        mod.bootstrap_state(OPS_DIR / "bad-state-inside-repo", profile="gce-4gb")

    nonempty = tmp_path / "nonempty"
    nonempty.mkdir()
    sentinel = nonempty / "keep.txt"
    sentinel.write_text("operator-data", encoding="utf-8")
    with pytest.raises(ValueError, match="empty"):
        mod.bootstrap_state(nonempty, profile="gce-4gb")
    assert sentinel.read_text(encoding="utf-8") == "operator-data"

    sym = tmp_path / "sym-state"
    sym.symlink_to(OPS_DIR)
    with pytest.raises(ValueError, match="symlink"):
        mod.bootstrap_state(sym, profile="gce-4gb")

    state_4 = tmp_path / "rc2-4"
    state_8 = tmp_path / "rc2-8"
    s4 = mod.bootstrap_state(state_4, profile="gce-4gb")
    s8 = mod.bootstrap_state(state_8, profile="gce-8gb")
    assert s4["project_name"] != s8["project_name"], "runs must have unique Compose project names"
    assert s4["image_tag"] != s8["image_tag"], "runs must have unique CANAL_IMAGE tags"
    assert s4["image_tag"].endswith(f":{s4['project_name']}")

    # Verify ca.key is NEVER inside mounted tls_dir, and dirs/keys have strict modes.
    assert not (state_4 / "tls" / "ca.key").exists()
    assert (state_4 / "ca" / "ca.key").is_file()
    assert stat.S_IMODE((state_4 / "tls").stat().st_mode) == 0o700
    assert stat.S_IMODE((state_4 / "ca").stat().st_mode) == 0o700
    assert stat.S_IMODE((state_4 / "ca" / "ca.key").stat().st_mode) == 0o600
    assert stat.S_IMODE((state_4 / "tls" / "server.key").stat().st_mode) == 0o600

    env_file = state_4 / ".env"
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    parsed = mod._read_env_file(env_file)
    summary_text = str(s4)
    for key in ("POSTGRES_PASSWORD", "TIMESCALE_PASSWORD", "REDIS_PASSWORD", "JWT_SECRET_KEY", "FLOW_MONITORING_INTERNAL_TOKEN"):
        assert parsed[key] not in summary_text
        assert_strong_secret(parsed[key], key.lower())
    for dsn_key in ("POSTGRES_URL", "TIMESCALE_URL"):
        dsn = parsed[dsn_key]
        assert dsn not in summary_text
        assert "sslmode=verify-full" in dsn
        assert not re.search(r"(?<![a-z])sslrootcert", dsn, flags=re.IGNORECASE)
        validate_monolith_postgres_dsn(dsn, field_name=dsn_key)


def test_t07_harness_safety_guards_redaction_metrics_and_teardown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    real_run = subprocess.run
    mod = _load_local_rc2_module()
    real_http = mod._http_request
    state_dir = tmp_path / "rc2-guard"
    boot = mod.bootstrap_state(state_dir, profile="gce-4gb")
    project_name = boot["project_name"]

    # Ambient env stripping (H1) with validated local docker_env (R2-H1).
    monkeypatch.setenv("POSTGRES_URL", "postgresql://wrong.example.invalid/bad")
    monkeypatch.setenv("POOL_PROFILE", "gce-8gb")
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "other-project")
    monkeypatch.setenv("DOCKER_HOST", "unix:///var/run/docker.sock")
    monkeypatch.setenv("DOCKER_CONTEXT", "other-context")
    d_env = mod._docker_base_env()
    clean_env = mod._compose_env(state_dir, docker_env=d_env)
    assert clean_env["POSTGRES_URL"] == mod._read_env_file(state_dir / ".env")["POSTGRES_URL"]
    assert clean_env["POOL_PROFILE"] == "gce-4gb"
    assert clean_env["COMPOSE_PROJECT_NAME"] == project_name
    assert clean_env["DOCKER_HOST"] == "unix:///var/run/docker.sock"
    assert "DOCKER_CONTEXT" not in clean_env

    # _run redacts secrets from stderr exceptions (H4).
    canary = "SUPER-SECRET-CANARY-9911"
    with pytest.raises(RuntimeError) as exc_info:
        mod._run([sys.executable, "-c", f"import sys; sys.stderr.write('{canary}\\n'); sys.exit(17)"], redact_values=(canary,), operation="test-op")
    assert canary not in str(exc_info.value)
    assert "[REDACTED]" in str(exc_info.value)

    # _redis_exec never puts secret in argv (H2/H4).
    captured: list[tuple[list[str], dict[str, str] | None]] = []

    def _fake_subproc_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured.append((cmd, kwargs.get("env")))
        return subprocess.CompletedProcess(cmd, 0, stdout="OK\n", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", _fake_subproc_run)
    redis_cred = "REDIS-ARGV-CANARY-4422"
    assert mod._redis_exec(state_dir, "gce-4gb", project_name, clean_env, (redis_cred,), redis_cred, "PING") == "OK"
    assert all(redis_cred not in arg for arg in captured[0][0])
    assert captured[0][1] is not None and captured[0][1]["REDISCLI_AUTH"] == redis_cred

    # _cmd_down fails closed on nonzero rc (H5).
    monkeypatch.setattr(
        mod.subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 17, stdout="", stderr="failed"),
    )
    with pytest.raises(RuntimeError, match="rc=17"):
        mod._cmd_down(state_dir, "gce-4gb", project_name, clean_env, (), docker_env=d_env)

    # Exact migration status verification rejects incomplete/duplicate counts (M3).
    with pytest.raises(RuntimeError, match="mismatch"):
        mod._parse_and_verify_migration_status("scheduler: 0 applied\n")
    with pytest.raises(RuntimeError, match="duplicate"):
        mod._parse_and_verify_migration_status("ros_gis: 4 applied\nros_gis: 4 applied\n")
    assert mod._parse_and_verify_migration_status("ros_gis: 4 applied\nbff: 4 applied\nflow: 3 applied\nscheduler: 13 applied\n") == mod.EXPECTED_MIGRATION_COUNTS

    # Exact Prometheus parser rejects comments, 0.01, NaN/+Inf duplicates, and malformed labels (L1/R2-L1/R2-L2).
    bad_metrics = (
        "# HELP canal_control_api_info info\n"
        "canal_control_api_info 1.0\n"
        "bff_water_planning_service_info 1.0\n"
        "ros_gis_integration_service_info 1.0\n"
        "flow_monitoring_service_info 1.0\n"
        "scheduler_metrics_scrape_error 0.01\n"
    )
    with pytest.raises(RuntimeError, match="scheduler_metrics_scrape_error"):
        mod._assert_metrics_exposition(bad_metrics)
    valid_metrics = (
        "canal_control_api_info 1.0\n"
        "bff_water_planning_service_info 1.0\n"
        "ros_gis_integration_service_info 1.0\n"
        "flow_monitoring_service_info 1.0\n"
        "scheduler_metrics_scrape_error 0.0\n"
        'canal_control_api_domain_metrics_scrape_error{domain="host"} 0.0\n'
        'canal_control_api_domain_metrics_scrape_error{domain="flow"} 0.0\n'
        'canal_control_api_domain_metrics_scrape_error{domain="ros_gis"} 0.0\n'
        'canal_control_api_domain_metrics_scrape_error{domain="bff"} 0.0\n'
        'canal_control_api_domain_metrics_scrape_error{domain="scheduler"} 0.0\n'
    )
    mod._assert_metrics_exposition(valid_metrics)
    for extra in (
        "scheduler_metrics_scrape_error NaN\n",
        "scheduler_metrics_scrape_error +Inf\n",
        "scheduler_metrics_scrape_error\tGARBAGE\n",
        'canal_control_api_domain_metrics_scrape_error{domain="host",junk} 0.0\n',
        'canal_control_api_domain_metrics_scrape_error{domain="bad",domain="host"} 0.0\n',
    ):
        with pytest.raises(RuntimeError):
            mod._assert_metrics_exposition(valid_metrics + extra)
    # Valid trailing comma on unrelated metric family is allowed (R3-L1).
    mod._assert_metrics_exposition(valid_metrics + 'other_metric{a="b",} 1\n')

    # Docker endpoint consistency, unix netloc, remote context & .env override rejection (R2-H1).
    monkeypatch.setenv("DOCKER_HOST", "ssh://example.invalid")
    with pytest.raises(ValueError, match="non-local DOCKER_HOST"):
        mod._docker_base_env()
    monkeypatch.setenv("DOCKER_HOST", "unix://evil.example/var/run/docker.sock")
    with pytest.raises(ValueError, match="empty netloc"):
        mod._docker_base_env()
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    monkeypatch.setenv("DOCKER_CONTEXT", "remote-ssh")
    monkeypatch.setattr(
        mod.subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="ssh://prod.example\n", stderr=""),
    )
    with pytest.raises(ValueError, match="non-local DOCKER_HOST"):
        mod._docker_base_env()
    monkeypatch.setenv("DOCKER_HOST", "unix:///var/run/docker.sock")
    monkeypatch.setenv("DOCKER_CONTEXT", "other-context")
    d_env = mod._docker_base_env()
    assert d_env["DOCKER_HOST"] == "unix:///var/run/docker.sock"
    assert "DOCKER_CONTEXT" not in d_env

    bad_docker_env_dir = tmp_path / "bad-docker-env"
    bad_docker_env_dir.mkdir()
    (bad_docker_env_dir / ".env").write_text("DOCKER_HOST=ssh://evil.example\n", encoding="utf-8")
    with pytest.raises(ValueError, match="DOCKER_"):
        mod._compose_env(bad_docker_env_dir, docker_env=d_env)

    # Pinned-digest ARM64 cache detection inspects BOTH refs (R2-M3).
    inspected_refs: list[str] = []

    def _fake_inspect(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        inspected_refs.append(cmd[3])
        return subprocess.CompletedProcess(cmd, 0, stdout="arm64\n", stderr="")

    monkeypatch.setattr(mod.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(mod.subprocess, "run", _fake_inspect)
    assert mod._detect_local_db_platform(d_env) == "linux/arm64"
    assert inspected_refs == [mod._TIMESCALE_PINNED_REF, mod._REDIS_PINNED_REF]

    def _fake_inspect_mixed(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        arch = "amd64\n" if "timescale" in cmd[3] else "arm64\n"
        return subprocess.CompletedProcess(cmd, 0, stdout=arch, stderr="")

    monkeypatch.setattr(mod.subprocess, "run", _fake_inspect_mixed)
    assert mod._detect_local_db_platform(d_env) == "linux/amd64"

    # Symlinked child paths rejected (T2-H3 / R2-M3).
    sym_parent = tmp_path / "sym-parent"
    sym_parent.mkdir()
    (sym_parent / "tls").symlink_to(tmp_path)
    with pytest.raises(ValueError, match="empty"):
        mod.bootstrap_state(sym_parent, profile="gce-4gb")
    sym_env = tmp_path / "sym-env-dir"
    sym_env.mkdir()
    sym_file = sym_env / ".env"
    sym_file.symlink_to(state_dir / ".env")
    with pytest.raises(ValueError, match="symlink"):
        mod._read_env_file(sym_file)

    # _cmd_down fails closed on leftover resources AND checks secret-free docker_env (R2-M3 / R3-L1).
    def _fake_leftover_run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if cmd[:3] == ["docker", "ps", "-aq"]:
            assert kw["env"]["DOCKER_HOST"] == "unix:///var/run/docker.sock"
            assert "DOCKER_CONTEXT" not in kw["env"]
            assert "POSTGRES_PASSWORD" not in kw["env"]
            assert "JWT_SECRET_KEY" not in kw["env"]
            return subprocess.CompletedProcess(cmd, 0, stdout="leftover-cid\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", _fake_leftover_run)
    with pytest.raises(RuntimeError, match="leftover resources"):
        mod._cmd_down(state_dir, "gce-4gb", project_name, clean_env, (), docker_env=d_env)

    # _cmd_down propagates docker image rm failure without -f (R3-M1 / W2-S2b-RMERR + M1 residual).
    import json as _json

    img_a = "sha256:" + "a" * 64
    expected_tag = mod._expected_image_tag(project_name)

    def _fake_rm_fail(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if cmd[:4] == ["docker", "images", "-q", "--no-trunc"]:
            assert cmd[-1] == expected_tag
            return subprocess.CompletedProcess(cmd, 0, stdout=img_a + "\n", stderr="")
        if cmd[:5] == ["docker", "image", "inspect", "--format", "{{json .RepoTags}}"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=_json.dumps([expected_tag]), stderr="")
        if cmd[:3] == ["docker", "image", "rm"]:
            assert cmd == ["docker", "image", "rm", img_a]
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="rm failed")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", _fake_rm_fail)
    with pytest.raises(RuntimeError, match="remove ephemeral image"):
        mod._cmd_down(state_dir, "gce-4gb", project_name, clean_env, (), docker_env=d_env)

    # _cmd_down succeeds when image is confirmed absent (rc=0, empty stdout) (W2-S2b-RMERR).
    def _fake_absent_img(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if cmd[:4] == ["docker", "images", "-q", "--no-trunc"]:
            assert cmd[-1] == mod._expected_image_tag(project_name)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", _fake_absent_img)
    mod._cmd_down(state_dir, "gce-4gb", project_name, clean_env, (), docker_env=d_env)

    # _cmd_down fails closed when docker images check errors (daemon/permission failure) (W2-S2b-RMERR).
    def _fake_images_err(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if cmd[:4] == ["docker", "images", "-q", "--no-trunc"]:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="permission denied")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", _fake_images_err)
    with pytest.raises(RuntimeError, match="rc=1"):
        mod._cmd_down(state_dir, "gce-4gb", project_name, clean_env, (), docker_env=d_env)

    # _cmd_down fails closed on malformed or ambiguous image listings without calling rm (M1).
    for bad_out in ("not-a-digest\n", "sha256:short\n", "sha256:" + "a" * 64 + "\nsha256:" + "b" * 64 + "\n"):
        rm_called = {"n": 0}

        def _fake_bad_listing(cmd: list[str], _o=bad_out, **kw: Any) -> subprocess.CompletedProcess[str]:
            if cmd[:4] == ["docker", "images", "-q", "--no-trunc"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=_o, stderr="")
            if cmd[:3] == ["docker", "image", "rm"]:
                rm_called["n"] += 1
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        monkeypatch.setattr(mod.subprocess, "run", _fake_bad_listing)
        with pytest.raises(RuntimeError, match="malformed or ambiguous"):
            mod._cmd_down(state_dir, "gce-4gb", project_name, clean_env, (), docker_env=d_env)
        assert rm_called["n"] == 0

    # _cmd_down refuses removal when tag points to unexpected image id (M1).
    rm_mismatch = {"n": 0}

    def _fake_mismatch_owner(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if cmd[:4] == ["docker", "images", "-q", "--no-trunc"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="sha256:" + "b" * 64 + "\n", stderr="")
        if cmd[:3] == ["docker", "image", "rm"]:
            rm_mismatch["n"] += 1
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", _fake_mismatch_owner)
    with pytest.raises(RuntimeError, match="unexpected image id"):
        mod._cmd_down(
            state_dir, "gce-4gb", project_name, clean_env, (),
            docker_env=d_env, expected_image_id="sha256:" + "a" * 64,
        )
    assert rm_mismatch["n"] == 0

    # _cmd_down fails closed when image remains present after rm or post-rm check errors (W2-S2b-RMERR + M1 residual).
    img_b = "sha256:" + "b" * 64
    seen_rm: list[str] = []

    def _fake_still_present(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if cmd[:4] == ["docker", "images", "-q", "--no-trunc"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=img_a + "\n", stderr="")
        if cmd[:5] == ["docker", "image", "inspect", "--format", "{{json .RepoTags}}"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=_json.dumps([expected_tag]), stderr="")
        if cmd[:3] == ["docker", "image", "rm"]:
            assert cmd == ["docker", "image", "rm", img_a]
            seen_rm.append(cmd[-1])
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", _fake_still_present)
    with pytest.raises(RuntimeError, match="still present"):
        mod._cmd_down(state_dir, "gce-4gb", project_name, clean_env, (), docker_env=d_env)
    assert seen_rm == [img_a]

    # M1 residual: tag swapped to B right before rm -> rm targets ONLY immutable img_a (no -f), post-rm sees B and fails closed.
    swap_calls = {"list": 0}
    swap_rm: list[str] = []

    def _fake_tag_swap(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if cmd[:4] == ["docker", "images", "-q", "--no-trunc"]:
            swap_calls["list"] += 1
            return subprocess.CompletedProcess(cmd, 0, stdout=(img_a if swap_calls["list"] == 1 else img_b) + "\n", stderr="")
        if cmd[:5] == ["docker", "image", "inspect", "--format", "{{json .RepoTags}}"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=_json.dumps([expected_tag]), stderr="")
        if cmd[:3] == ["docker", "image", "rm"]:
            assert cmd == ["docker", "image", "rm", img_a]
            swap_rm.append(cmd[-1])
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", _fake_tag_swap)
    with pytest.raises(RuntimeError, match="still present"):
        mod._cmd_down(state_dir, "gce-4gb", project_name, clean_env, (), docker_env=d_env, expected_image_id=img_a)
    assert swap_rm == [img_a]

    # R3-M1: concurrent tag added after RepoTags inspect -> docker image rm (no -f) conflicts and fails closed.
    conflict_rm_cmds: list[list[str]] = []

    def _fake_concurrent_tag_conflict(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if cmd[:4] == ["docker", "images", "-q", "--no-trunc"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=img_a + "\n", stderr="")
        if cmd[:5] == ["docker", "image", "inspect", "--format", "{{json .RepoTags}}"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=_json.dumps([expected_tag]), stderr="")
        if cmd[:3] == ["docker", "image", "rm"]:
            conflict_rm_cmds.append(list(cmd))
            return subprocess.CompletedProcess(
                cmd, 1, stdout="", stderr="conflict: image is referenced in multiple repositories"
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", _fake_concurrent_tag_conflict)
    with pytest.raises(RuntimeError, match="remove ephemeral image"):
        mod._cmd_down(state_dir, "gce-4gb", project_name, clean_env, (), docker_env=d_env, expected_image_id=img_a)
    assert conflict_rm_cmds == [["docker", "image", "rm", img_a]]

    # M1 residual + LOW-1: shared or malformed RepoTags -> refuses removal completely.
    for bad_tags_out, expected_err in (
        (_json.dumps([expected_tag, "other/repo:latest"]), "unexpected tags"),
        (_json.dumps([""]), "unexpected tags"),
        ("not-json", "malformed RepoTags"),
        ("{}", "malformed RepoTags"),
        ("[1]", "malformed RepoTags"),
    ):
        bad_tags_rm = {"n": 0}

        def _fake_bad_tags(cmd: list[str], _out=bad_tags_out, **kw: Any) -> subprocess.CompletedProcess[str]:
            if cmd[:4] == ["docker", "images", "-q", "--no-trunc"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=img_a + "\n", stderr="")
            if cmd[:5] == ["docker", "image", "inspect", "--format", "{{json .RepoTags}}"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=_out, stderr="")
            if cmd[:3] == ["docker", "image", "rm"]:
                bad_tags_rm["n"] += 1
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        monkeypatch.setattr(mod.subprocess, "run", _fake_bad_tags)
        with pytest.raises(RuntimeError, match=expected_err):
            mod._cmd_down(state_dir, "gce-4gb", project_name, clean_env, (), docker_env=d_env, expected_image_id=img_a)
        assert bad_tags_rm["n"] == 0

    post_check_calls = {"n": 0}

    def _fake_post_rm_err(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if cmd[:4] == ["docker", "images", "-q", "--no-trunc"]:
            post_check_calls["n"] += 1
            if post_check_calls["n"] == 1:
                return subprocess.CompletedProcess(cmd, 0, stdout=img_a + "\n", stderr="")
            return subprocess.CompletedProcess(cmd, 2, stdout="", stderr="daemon unavailable")
        if cmd[:5] == ["docker", "image", "inspect", "--format", "{{json .RepoTags}}"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=_json.dumps([expected_tag]), stderr="")
        if cmd[:3] == ["docker", "image", "rm"]:
            assert cmd == ["docker", "image", "rm", img_a]
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", _fake_post_rm_err)
    with pytest.raises(RuntimeError, match="rc=2"):
        mod._cmd_down(state_dir, "gce-4gb", project_name, clean_env, (), docker_env=d_env)

    # R2-M2: _remove_container_checked validates ID and confirms absence via checked docker ps -aq query.
    valid_cid = "a1b2c3d4e5f6"
    with pytest.raises(RuntimeError, match="invalid container id"):
        mod._remove_container_checked("not-a-hex-cid", docker_env=d_env, operation="rm test")

    def _fake_rm_stderr_spoof(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if cmd[:3] == ["docker", "rm", "-f"]:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="No such container: other")
        if cmd[:3] == ["docker", "ps", "-aq"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=valid_cid + "\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", _fake_rm_stderr_spoof)
    with pytest.raises(RuntimeError, match="rc=1"):
        mod._remove_container_checked(valid_cid, docker_env=d_env, operation="rm test")

    def _fake_rm_ps_err(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if cmd[:3] == ["docker", "rm", "-f"]:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="No such container")
        if cmd[:3] == ["docker", "ps", "-aq"]:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="permission denied")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", _fake_rm_ps_err)
    with pytest.raises(RuntimeError, match="rc=1"):
        mod._remove_container_checked(valid_cid, docker_env=d_env, operation="rm test")

    def _fake_rm_confirmed_absent(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if cmd[:3] == ["docker", "rm", "-f"]:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="No such container")
        if cmd[:3] == ["docker", "ps", "-aq"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", _fake_rm_confirmed_absent)
    mod._remove_container_checked(valid_cid, docker_env=d_env, operation="rm test")

    # _validate_rendered_compose rejects empty/arbitrary CANAL_IMAGE and duplicate sslmode with specific matches (R4-L1).

    base_env_vals = mod._read_env_file(state_dir / ".env")
    for bad_img, bad_dsn, expected_match in (
        ("", base_env_vals["POSTGRES_URL"], "share the exact project-specific image reference"),
        ("other-repo:tag", base_env_vals["POSTGRES_URL"], "share the exact project-specific image reference"),
        (
            mod._expected_image_tag(project_name),
            base_env_vals["POSTGRES_URL"] + "&sslmode=disable",
            "violates verify-full/host contract",
        ),
    ):
        case_env_vals = {**base_env_vals, "CANAL_IMAGE": bad_img, "POSTGRES_URL": bad_dsn}
        bad_rendered = _json.dumps({
            "services": {
                "canal-control-api": {"image": bad_img, "mem_limit": int(1536 * 1024 * 1024), "environment": {"POSTGRES_URL": bad_dsn, "TIMESCALE_URL": case_env_vals["TIMESCALE_URL"], "PGSSLROOTCERT": "/run/secrets/pg-ca.crt", "POOL_PROFILE": "gce-4gb"}},
                "canal-migrate": {"image": bad_img, "environment": {"POSTGRES_URL": bad_dsn, "TIMESCALE_URL": case_env_vals["TIMESCALE_URL"], "PGSSLROOTCERT": "/run/secrets/pg-ca.crt"}},
            }
        })
        monkeypatch.setattr(mod.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=bad_rendered, stderr=""))
        with pytest.raises(RuntimeError, match=expected_match):
            mod._validate_rendered_compose(state_dir, "gce-4gb", project_name, clean_env, case_env_vals)

    # _RSS_PROBE_SCRIPT ignores self-match, cat /tmp/uvicorn, and counts only real python uvicorn (R2-M1 / R3-L3).
    fake_proc = tmp_path / "fake_proc"
    p_probe = fake_proc / "111"
    p_probe.mkdir(parents=True)
    (p_probe / "cmdline").write_bytes(b"python\x00-c\x00" + mod._RSS_PROBE_SCRIPT.encode("utf-8"))
    (p_probe / "status").write_text("VmRSS:\t8192 kB\n", encoding="utf-8")
    p_cat = fake_proc / "222"
    p_cat.mkdir()
    (p_cat / "cmdline").write_bytes(b"cat\x00/tmp/uvicorn\x00")
    (p_cat / "status").write_text("VmRSS:\t4096 kB\n", encoding="utf-8")
    p_uv = fake_proc / "999999"
    p_uv.mkdir()
    (p_uv / "cmdline").write_bytes(b"/opt/venv/bin/python\x00/opt/venv/bin/uvicorn\x00app\x00")
    (p_uv / "status").write_text("VmRSS:\t204800 kB\n", encoding="utf-8")
    patched_probe = mod._RSS_PROBE_SCRIPT.replace('Path("/proc")', f'Path("{fake_proc}")')
    probe_res = real_run([sys.executable, "-c", patched_probe], capture_output=True, text=True, check=False)
    assert probe_res.returncode == 0
    assert probe_res.stdout.strip() == "204800"

    # Actual self_pid exclusion check (R3-L2): create entry matching child PID itself with uvicorn argv.
    p_self_dir = tmp_path / "self_pid_proc"
    p_self_dir.mkdir()
    self_pid_probe = (
        "import os\nfrom pathlib import Path\n"
        f"d = Path('{p_self_dir}') / str(os.getpid()); d.mkdir(exist_ok=True)\n"
        "(d / 'cmdline').write_bytes(b'/opt/venv/bin/python\\x00/opt/venv/bin/uvicorn\\x00app\\x00')\n"
        "(d / 'status').write_text('VmRSS:\\t8192 kB\\n')\n"
    ) + mod._RSS_PROBE_SCRIPT.replace('Path("/proc")', f'Path("{p_self_dir}")')
    assert real_run([sys.executable, "-c", self_pid_probe], capture_output=True, text=True, check=False).returncode != 0

    # _wait_for_ready handles non-dict root JSON and unhashable status list without TypeError (R2-L5).
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(mod, "_http_request", lambda *a, **kw: (200, {}, '[]'))
    with pytest.raises(RuntimeError, match="did not become ready"):
        mod._wait_for_ready("http://127.0.0.1:18000", timeout_seconds=0.01)
    monkeypatch.setattr(mod, "_http_request", lambda *a, **kw: (200, {}, '{"status":"ready","checks":{"flow":{"status":[]},"scheduler":{"status":"ok"},"ros_gis":{"status":"ok"},"bff":{"status":"ok"}}}'))
    r_bad = mod._wait_for_ready("http://127.0.0.1:18000", timeout_seconds=1.0)
    assert r_bad["checks"]["flow"] == "invalid"

    # _NoRedirectHandler rejects redirects (M6).
    with pytest.raises(RuntimeError, match="redirect"):
        mod._NoRedirectHandler().redirect_request(None, None, 302, "Found", {}, "http://other.invalid/")

    # main(["run-all"]) cleans auto_temp on pre-infra failure (R2-M4).
    created_temps: list[Path] = []
    real_mkdtemp = mod.tempfile.mkdtemp

    def _track_mkdtemp(**kw: Any) -> str:
        p = Path(real_mkdtemp(**kw))
        created_temps.append(p)
        return str(p)

    monkeypatch.setattr(mod.tempfile, "mkdtemp", _track_mkdtemp)
    monkeypatch.setattr(mod, "bootstrap_state", lambda sd, **kw: {"project_name": project_name, "image_tag": mod._expected_image_tag(project_name), "profile": "gce-4gb"})
    monkeypatch.setattr(mod, "_verify_owner_and_project", lambda sd: (project_name, mod._read_env_file(state_dir / ".env")))
    monkeypatch.setattr(mod, "_docker_base_env", lambda: (_ for _ in ()).throw(ValueError("pre-infra fail")))
    with pytest.raises(ValueError, match="pre-infra fail"):
        mod.main(["run-all", "--profile", "gce-4gb"])
    assert len(created_temps) == 1 and not created_temps[0].exists()

    # _parse_mem_mib rejects invalid units.
    with pytest.raises(RuntimeError, match="unparseable"):
        mod._parse_mem_mib("123ZB / 1GiB")

    # Non-loopback HTTP probe rejected (M6).
    with pytest.raises(ValueError, match="loopback"):
        real_http("GET", "https://example.invalid/health")


def test_t08_ops_and_service_files_pass_secret_scanner_and_legacy_checks():
    forbidden = (
        "shared" + "/" + "python",
        "munbon" + "_" + "shared",
        "munbon" + "-" + "shared",
    )
    skip_dirs = {"__pycache__", ".pytest_cache"}
    targets: list[Path] = []
    for root in (SERVICE_DIR, OPS_DIR):
        for p in sorted(root.rglob("*")):
            if p.is_file() and not (skip_dirs & set(p.parts)):
                targets.append(p)

    for path in targets:
        if path.suffix in {".py", ".toml", ".md", ".txt", ".ini", ".yml", ".yaml", ".sh"} or path.name in {
            "Dockerfile",
            "Dockerfile.dockerignore",
            ".env.example",
        }:
            text = path.read_text(encoding="utf-8", errors="replace")
            for token in forbidden:
                assert token not in text, f"{path}: forbidden legacy token {token}"

    spec = importlib.util.spec_from_file_location("w2_s2b_secret_scanner", SCANNER_PATH)
    assert spec is not None and spec.loader is not None
    scanner = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = scanner
    spec.loader.exec_module(scanner)

    base_ref = subprocess.check_output(
        ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], text=True
    ).strip()
    policy = scanner._load_policy(REPO_ROOT, base_ref, object_id_length=40)

    blocked: list[str] = []
    for path in targets:
        rel = path.relative_to(REPO_ROOT).as_posix()
        for finding in scanner._classify_blob(rel, path.read_bytes(), policy, frozenset()):
            if finding.status == "blocked":
                blocked.append(f"{rel}:{finding.rule}")
    assert blocked == [], f"blocked secret-scan findings: {blocked}"


def test_t09_image_id_binding_and_ci_wiring(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """W2-S2b-IMGID & W2-S2b-CI: immutable image ID verification and CI workflow wiring."""
    mod = _load_local_rc2_module()
    built_id = "sha256:" + "1" * 64
    other_id = "sha256:" + "2" * 64
    d_env = {"DOCKER_HOST": "unix:///var/run/docker.sock", "PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    state_dir = tmp_path / "imgid-state"
    boot = mod.bootstrap_state(state_dir, profile="gce-4gb", host_port=18123)
    project_name = boot["project_name"]
    clean_env = mod._compose_env(state_dir, docker_env=d_env)

    # _inspect_image_id accepts exact sha256 digest and rejects malformed values.
    monkeypatch.setattr(
        mod.subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=built_id + "\n", stderr=""),
    )
    assert mod._inspect_image_id("img:tag", docker_env=d_env, operation="test") == built_id
    for bad_out in ("", "sha256:short", "not-a-digest"):
        monkeypatch.setattr(
            mod.subprocess,
            "run",
            lambda cmd, _o=bad_out, **kw: subprocess.CompletedProcess(cmd, 0, stdout=_o, stderr=""),
        )
        with pytest.raises(RuntimeError, match="image id"):
            mod._inspect_image_id("img:tag", docker_env=d_env, operation="test")

    # _cmd_migrate creates/verifies container .Image BEFORE docker start, uses detached invocation-nonce status, and cleans up (H3 + R2-M1).
    status_out = "ros_gis: 4 applied\nbff: 4 applied\nflow: 3 applied\nscheduler: 13 applied\n"
    apply_cid = "a1b2c3d4e5f6"
    status_cids = ["b2c3d4e5f601", "c3d4e5f60102"]
    mig_container_img = {"val": built_id}
    status_state = {"idx": 0, "inv": {}, "img": built_id}
    events: list[str] = []

    def _fake_mig_ok(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        assert "--build" not in cmd and ("--no-build" not in cmd or "create" in cmd)
        if "compose" in cmd and "create" in cmd:
            assert kw["env"]["CANAL_IMAGE"] == built_id
            assert "--no-build" in cmd and "--pull" in cmd and "never" in cmd
            events.append("create")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if "compose" in cmd and "ps" in cmd and "-aq" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=apply_cid + "\n", stderr="")
        if cmd[:3] == ["docker", "container", "inspect"]:
            target = cmd[-1]
            events.append(f"inspect:{target}")
            if target in status_state["inv"]:
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=f"{status_state['img']}\n{status_state['inv'][target]}\n", stderr=""
                )
            return subprocess.CompletedProcess(cmd, 0, stdout=mig_container_img["val"] + "\n", stderr="")
        if cmd[:3] == ["docker", "start", "-a"]:
            events.append("start")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if "compose" in cmd and "run" in cmd:
            assert kw["env"]["CANAL_IMAGE"] == built_id
            assert "--name" not in cmd and "-T" in cmd and "-d" in cmd and "-l" in cmd
            lbl = cmd[cmd.index("-l") + 1]
            assert lbl.startswith("munbon.rc2.invocation=")
            nonce = lbl.split("=", 1)[1]
            scid = status_cids[status_state["idx"]]
            status_state["idx"] += 1
            status_state["inv"][scid] = nonce
            events.append(f"status_run:{scid}")
            return subprocess.CompletedProcess(cmd, 0, stdout=scid + "\n", stderr="")
        if cmd[:2] == ["docker", "wait"]:
            events.append(f"wait:{cmd[-1]}")
            return subprocess.CompletedProcess(cmd, 0, stdout="0\n", stderr="")
        if cmd[:2] == ["docker", "logs"]:
            events.append(f"logs:{cmd[-1]}")
            return subprocess.CompletedProcess(cmd, 0, stdout=status_out, stderr="")
        if cmd[:3] == ["docker", "rm", "-f"]:
            events.append(f"rm:{cmd[-1]}")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", _fake_mig_ok)
    mig_res = mod._cmd_migrate(
        state_dir, "gce-4gb", project_name, clean_env, (), expected_image_id=built_id, docker_env=d_env
    )
    assert mig_res["image_id"] == built_id
    assert events.index(f"inspect:{apply_cid}") < events.index("start")
    assert events.count(f"rm:{apply_cid}") == 2
    assert f"rm:{status_cids[0]}" in events and f"rm:{status_cids[1]}" in events

    # _cmd_migrate rejects wrong container .Image BEFORE docker start (H3).
    mig_container_img["val"] = other_id
    events.clear()
    with pytest.raises(RuntimeError, match="image id"):
        mod._cmd_migrate(
            state_dir, "gce-4gb", project_name, clean_env, (), expected_image_id=built_id, docker_env=d_env
        )
    assert "start" not in events
    assert f"rm:{apply_cid}" in events

    # _cmd_migrate rejects status container whose .Image != target_image_id BEFORE wait/logs (H3).
    mig_container_img["val"] = built_id
    status_state.update(idx=0, inv={}, img=other_id)
    events.clear()
    with pytest.raises(RuntimeError, match="status 1.*image id"):
        mod._cmd_migrate(
            state_dir, "gce-4gb", project_name, clean_env, (), expected_image_id=built_id, docker_env=d_env
        )
    assert not any(e.startswith("wait:") or e.startswith("logs:") for e in events)
    assert f"rm:{status_cids[0]}" in events

    # R2-M1: failed status compose run removes ZERO pre-existing containers when invocation filter is empty.
    conflict_rm = {"n": 0}

    def _fake_status_create_fail(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if "compose" in cmd and "run" in cmd:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="container creation failed")
        if cmd[:3] == ["docker", "ps", "-aq"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if cmd[:3] == ["docker", "rm", "-f"]:
            conflict_rm["n"] += 1
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", _fake_status_create_fail)
    with pytest.raises(RuntimeError, match="rc=1"):
        mod._run_migrate_status_verified(
            state_dir, "gce-4gb", project_name, clean_env, (),
            docker_env=d_env, target_image_id=built_id, idx=1,
        )
    assert conflict_rm["n"] == 0

    # R2-M1 residual: foreign candidate CID on nonce mismatch (same/wrong img), malformed inspect (1 or 3 lines),
    # or inspect failure (rc=1) must NEVER be force-removed.
    foreign_cid = "deadbeef1234"
    for inspect_rc, inspect_stdout, expected_err in (
        (0, f"{built_id}\nwrong-nonce\n", "ownership label mismatch"),
        (0, f"{other_id}\nwrong-nonce\n", "ownership label mismatch"),
        (0, f"{built_id}\n", "malformed container inspect"),
        (0, f"{built_id}\nwrong-nonce\nextra\n", "malformed container inspect"),
        (1, "", "rc=1"),
    ):
        foreign_rm: list[str] = []

        def _fake_foreign_status(
            cmd: list[str], _rc=inspect_rc, _out=inspect_stdout, **kw: Any
        ) -> subprocess.CompletedProcess[str]:
            if "compose" in cmd and "run" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout=foreign_cid + "\n", stderr="")
            if cmd[:3] == ["docker", "container", "inspect"]:
                return subprocess.CompletedProcess(cmd, _rc, stdout=_out, stderr="inspect failed" if _rc else "")
            if cmd[:3] == ["docker", "ps", "-aq"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            if cmd[:3] == ["docker", "rm", "-f"]:
                foreign_rm.append(cmd[-1])
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        monkeypatch.setattr(mod.subprocess, "run", _fake_foreign_status)
        with pytest.raises(RuntimeError, match=expected_err):
            mod._run_migrate_status_verified(
                state_dir, "gce-4gb", project_name, clean_env, (),
                docker_env=d_env, target_image_id=built_id, idx=1,
            )
        assert foreign_rm == []

    # LOW-2: failed status create + cleanup ps failure preserves primary error and reports cleanup failure.
    def _fake_primary_plus_cleanup_err(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if "compose" in cmd and "run" in cmd:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="primary boom")
        if cmd[:3] == ["docker", "ps", "-aq"]:
            return subprocess.CompletedProcess(cmd, 2, stdout="", stderr="daemon lost")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", _fake_primary_plus_cleanup_err)
    with pytest.raises(RuntimeError, match=r"rc=1.*cleanup also failed.*rc=2"):
        mod._run_migrate_status_verified(
            state_dir, "gce-4gb", project_name, clean_env, (),
            docker_env=d_env, target_image_id=built_id, idx=1,
        )

    # _cmd_migrate rejects invalid expected_image_id.
    with pytest.raises(RuntimeError, match="image id"):
        mod._cmd_migrate(
            state_dir, "gce-4gb", project_name, clean_env, (), expected_image_id="not-a-digest", docker_env=d_env
        )

    # Real verify_stack() tests (M4 + H3 early check before HTTP/RBAC/Redis!).
    valid_metrics = (
        "canal_control_api_info 1.0\n"
        "bff_water_planning_service_info 1.0\n"
        "ros_gis_integration_service_info 1.0\n"
        "flow_monitoring_service_info 1.0\n"
        "scheduler_metrics_scrape_error 0.0\n"
        'canal_control_api_domain_metrics_scrape_error{domain="host"} 0.0\n'
        'canal_control_api_domain_metrics_scrape_error{domain="flow"} 0.0\n'
        'canal_control_api_domain_metrics_scrape_error{domain="ros_gis"} 0.0\n'
        'canal_control_api_domain_metrics_scrape_error{domain="bff"} 0.0\n'
        'canal_control_api_domain_metrics_scrape_error{domain="scheduler"} 0.0\n'
    )
    probe_calls = {"http": 0, "redis": 0}

    def _decode_jwt_roles(auth_hdr: str) -> list[str]:
        import base64 as _b64
        import json as _json
        tok = auth_hdr.split(" ", 1)[1]
        payload_b64 = tok.split(".")[1]
        payload_b64 += "=" * (-len(payload_b64) % 4)
        return list(_json.loads(_b64.urlsafe_b64decode(payload_b64)).get("roles", []))

    def _fake_http(method: str, url: str, **kw: Any) -> tuple[int, dict[str, str], str]:
        probe_calls["http"] += 1
        hdrs = kw.get("headers") or {}
        if url.endswith("/metrics") and not url.endswith("/ros-gis/metrics") and not url.endswith("/flow/metrics") and not url.endswith("/scheduler/metrics"):
            if not hdrs:
                return 401, {}, ""
            if "X-Munbon-Internal-Token" in hdrs:
                tok = hdrs["X-Munbon-Internal-Token"]
                return (200, {"cache-control": "no-store"}, valid_metrics) if not tok.startswith("wrong-") else (403, {}, "")
            if "Authorization" in hdrs:
                roles = _decode_jwt_roles(hdrs["Authorization"])
                return (200, {"cache-control": "no-store"}, valid_metrics) if "admin" in roles else (403, {}, "")
        if url.endswith("/flow/metrics") or url.endswith("/scheduler/metrics"):
            return 404, {}, ""
        if url.endswith("/ros-gis/metrics"):
            if "Authorization" not in hdrs:
                return 401, {}, ""
            roles = _decode_jwt_roles(hdrs["Authorization"])
            return (200, {"cache-control": "no-store"}, "ros_gis_integration_service_info 1.0\n") if "admin" in roles else (403, {}, "")
        if url.endswith("/bff/graphql"):
            if "Authorization" not in hdrs:
                return 401, {}, ""
            # Revoked JWT returns 401 after Redis SET
            return (401, {}, "") if probe_calls["redis"] > 0 else (200, {}, '{"data":{"__typename":"Query"}}')
        return 404, {}, ""

    def _fake_redis(*a: Any, **kw: Any) -> str:
        if "SET" in a:
            probe_calls["redis"] += 1
            return "OK"
        return ""

    monkeypatch.setattr(mod, "_wait_for_health", lambda _u: None)
    monkeypatch.setattr(
        mod,
        "_wait_for_ready",
        lambda _u: {"status": "ready", "checks": {"flow": "ok", "scheduler": "ok", "ros_gis": "ok", "bff": "ok"}},
    )
    monkeypatch.setattr(mod, "_http_request", _fake_http)
    monkeypatch.setattr(mod, "_redis_exec", _fake_redis)
    monkeypatch.setattr(mod, "_psql_scalar", lambda *a, **kw: "1" if "ssl = true" in a[-1] else "0")
    monkeypatch.setattr(mod, "_measure_api_process_rss_mib", lambda *a, **kw: 200.0)

    api_cid_1 = "111122223333"
    api_cid_2 = "444455556666"
    img_state = {"cid": api_cid_1, "container": other_id, "tag": other_id}

    def _fake_verify_run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if "ps" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=img_state["cid"] + "\n", stderr="")
        if cmd[:3] == ["docker", "stats", "--no-stream"]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout='{"Name":"canal-control-api","MemUsage":"200MiB / 1.5GiB","CPUPerc":"0.5%"}\n', stderr=""
            )
        if cmd[:3] == ["docker", "container", "inspect"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=img_state["container"] + "\n", stderr="")
        if cmd[:4] == ["docker", "image", "inspect", "--format"] and cmd[4] == "{{.Id}}":
            return subprocess.CompletedProcess(cmd, 0, stdout=img_state["tag"] + "\n", stderr="")
        if cmd[:4] == ["docker", "image", "inspect", "--format"] and cmd[4] == "{{.Size}}":
            return subprocess.CompletedProcess(cmd, 0, stdout=str(100 * 1024 * 1024) + "\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", _fake_verify_run)

    # Case 1: Container B, tag B, expected A -> reject BEFORE HTTP/Redis probes!
    img_state.update(cid=api_cid_1, container=other_id, tag=other_id)
    probe_calls.update(http=0, redis=0)
    with pytest.raises(RuntimeError, match="built image"):
        mod.verify_stack(state_dir, profile="gce-4gb", docker_env=d_env, expected_image_id=built_id)
    assert probe_calls == {"http": 0, "redis": 0}

    # Case 2: Container B, tag A, expected A -> reject BEFORE HTTP/Redis probes!
    img_state.update(cid=api_cid_1, container=other_id, tag=built_id)
    with pytest.raises(RuntimeError, match="does not match tag"):
        mod.verify_stack(state_dir, profile="gce-4gb", docker_env=d_env, expected_image_id=built_id)
    assert probe_calls == {"http": 0, "redis": 0}

    # Case 3: Missing / malformed container image -> reject!
    for bad_c in ("", "sha256:bad"):
        img_state.update(cid=api_cid_1, container=bad_c, tag=built_id)
        with pytest.raises(RuntimeError, match="image id"):
            mod.verify_stack(state_dir, profile="gce-4gb", docker_env=d_env, expected_image_id=built_id)

    # Case 4: Container A, tag A, expected A -> accept & return image_id!
    img_state.update(cid=api_cid_1, container=built_id, tag=built_id)
    probe_calls.update(http=0, redis=0)
    ver_res = mod.verify_stack(state_dir, profile="gce-4gb", docker_env=d_env, expected_image_id=built_id)
    assert ver_res["image_id"] == built_id
    assert probe_calls["http"] > 0 and probe_calls["redis"] == 1

    # Case 5: Standalone verify (expected_image_id=None) enforces tag equality.
    img_state.update(cid=api_cid_1, container=built_id, tag=other_id)
    with pytest.raises(RuntimeError, match="does not match tag"):
        mod.verify_stack(state_dir, profile="gce-4gb", docker_env=d_env)

    # H3 residual: container replaced during _wait_for_health() (different image OR same image new CID) -> rejected BEFORE probes!
    for swap_img in (other_id, built_id):
        img_state.update(cid=api_cid_1, container=built_id, tag=built_id)
        probe_calls.update(http=0, redis=0)
        monkeypatch.setattr(
            mod,
            "_wait_for_health",
            lambda _u, _img=swap_img: img_state.update(cid=api_cid_2, container=_img),
        )
        with pytest.raises(RuntimeError, match="replaced during verification"):
            mod.verify_stack(state_dir, profile="gce-4gb", docker_env=d_env, expected_image_id=built_id)
        assert probe_calls == {"http": 0, "redis": 0}
    monkeypatch.setattr(mod, "_wait_for_health", lambda _u: None)

    # H3 residual: container replaced during _measure_api_process_rss_mib() -> rejected by final check!
    img_state.update(cid=api_cid_1, container=built_id, tag=built_id)
    monkeypatch.setattr(
        mod,
        "_measure_api_process_rss_mib",
        lambda *a, **kw: (img_state.update(cid=api_cid_2, container=other_id), 200.0)[1],
    )
    with pytest.raises(RuntimeError, match="replaced during verification"):
        mod.verify_stack(state_dir, profile="gce-4gb", docker_env=d_env, expected_image_id=built_id)
    monkeypatch.setattr(mod, "_measure_api_process_rss_mib", lambda *a, **kw: 200.0)

    # main(["run-all", ...]) builds via buildx --iidfile, threads built_image_id, and tears down on iid failure!
    captured: dict[str, Any] = {}
    down_calls: list[dict[str, Any]] = []
    monkeypatch.setattr(mod, "bootstrap_state", lambda sd, **kw: {"project_name": project_name, "image_tag": mod._expected_image_tag(project_name), "profile": "gce-4gb"})
    monkeypatch.setattr(mod, "_verify_owner_and_project", lambda sd: (project_name, mod._read_env_file(state_dir / ".env")))
    monkeypatch.setattr(mod, "_docker_base_env", lambda: d_env)
    monkeypatch.setattr(mod, "_detect_local_db_platform", lambda _e: "linux/amd64")
    monkeypatch.setattr(mod, "_validate_rendered_compose", lambda *a, **kw: None)

    def _fake_mig_call(*a: Any, **kw: Any) -> dict[str, Any]:
        captured["migrate_expected_image_id"] = kw.get("expected_image_id")
        return {"first_rc": 0, "second_rc": 0, "counts": mod.EXPECTED_MIGRATION_COUNTS, "total_applied": 24, "image_id": built_id}

    def _fake_ver_call(*a: Any, **kw: Any) -> dict[str, Any]:
        captured["verify_expected_image_id"] = kw.get("expected_image_id")
        return {"status": "pass", "image_id": built_id}

    monkeypatch.setattr(mod, "_cmd_migrate", _fake_mig_call)
    monkeypatch.setattr(mod, "verify_stack", _fake_ver_call)
    monkeypatch.setattr(mod, "_cmd_down", lambda *a, **kw: down_calls.append(kw))

    def _fake_buildx_ok(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if cmd[:3] == ["docker", "buildx", "build"]:
            iid_file = Path(cmd[cmd.index("--iidfile") + 1])
            iid_file.write_text(built_id + "\n", encoding="utf-8")
        if "up" in cmd and "canal-control-api" in cmd:
            assert kw["env"]["CANAL_IMAGE"] == built_id
            assert "--no-build" in cmd and "--pull" in cmd and "never" in cmd
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", _fake_buildx_ok)
    assert mod.main(["run-all", "--state-dir", str(state_dir), "--profile", "gce-4gb"]) == 0
    assert captured == {
        "migrate_expected_image_id": built_id,
        "verify_expected_image_id": built_id,
    }
    assert down_calls[-1].get("expected_image_id") == built_id
    assert not (state_dir / "canal-image.iid").exists()

    # Case 6: Build succeeds but iidfile is missing/corrupt -> teardown executes & iidfile absent!
    down_calls.clear()

    def _fake_buildx_bad_iid(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if cmd[:3] == ["docker", "buildx", "build"]:
            iid_file = Path(cmd[cmd.index("--iidfile") + 1])
            iid_file.write_text("bad-id\n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", _fake_buildx_bad_iid)
    with pytest.raises(RuntimeError, match="iidfile"):
        mod.main(["run-all", "--state-dir", str(state_dir), "--profile", "gce-4gb"])
    assert len(down_calls) == 1
    assert not (state_dir / "canal-image.iid").exists()

    # W2-S2b-CI: workflow watches ops/canal-monolith-local-rc2/** and runs test_local_rc2_artifacts.py.
    import ast

    workflow = (REPO_ROOT / ".github/workflows/control-plane-hardening-tests.yml").read_text(encoding="utf-8")
    detector_ast = ast.parse(
        (REPO_ROOT / "tools/ci/detect_changed_suites.py").read_text(encoding="utf-8")
    )
    cp_paths = next(
        ast.literal_eval(node.value)
        for node in detector_ast.body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "CONTROL_PLANE_PATHS"
    )
    assert workflow.count('- "ops/canal-monolith-local-rc2/**"') == 1
    assert "ops/canal-monolith-local-rc2/**" in cp_paths
    assert "python -m pytest -q ops/canal-monolith-local-rc2/tests/test_local_rc2_artifacts.py" in workflow
    canal_job = workflow.split("  canal-control-api-tests:", 1)[1].split(
        "\n  control-plan-local-harness-tests:", 1
    )[0]
    assert "test_local_rc2_artifacts.py" in canal_job


def test_migrate_status_cleanup_preserves_base_exception_and_all_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    """W2-S2c-RC2-LOW: preserve non-Exception BaseException, collect all oid errors, preserve owned_cid primary."""
    mod = _load_local_rc2_module()
    built_id = "sha256:" + "1" * 64
    d_env = {"DOCKER_HOST": "unix:///var/run/docker.sock", "PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    state_dir = tmp_path / "rc2-low-state"
    boot = mod.bootstrap_state(state_dir, profile="gce-4gb", host_port=18124)
    project_name = boot["project_name"]
    clean_env = mod._compose_env(state_dir, docker_env=d_env)
    redact_canary = "REDACT_CANARY_77"

    # Case 1: KeyboardInterrupt & SystemExit primary identity preservation + redacted stderr + empty msg fallback.
    for primary_exc in (KeyboardInterrupt("ctrl-c"), KeyboardInterrupt(), SystemExit(7)):
        def _fake_base_primary(cmd: list[str], _p=primary_exc, **kw: Any) -> subprocess.CompletedProcess[str]:
            if "compose" in cmd and "run" in cmd:
                raise _p
            if cmd[:3] == ["docker", "ps", "-aq"]:
                raise RuntimeError(f"ps boom {redact_canary}")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        monkeypatch.setattr(mod.subprocess, "run", _fake_base_primary)
        with pytest.raises(type(primary_exc)) as exc_info:
            mod._run_migrate_status_verified(
                state_dir,
                "gce-4gb",
                project_name,
                clean_env,
                (redact_canary,),
                docker_env=d_env,
                target_image_id=built_id,
                idx=1,
            )
        assert exc_info.value is primary_exc
        assert exc_info.value.__cause__ is None
        assert exc_info.value.__context__ is None
        if isinstance(primary_exc, SystemExit):
            assert exc_info.value.code == 7
        err_out = capsys.readouterr().err
        assert "cleanup also failed" in err_out
        assert "[REDACTED]" in err_out
        assert redact_canary not in err_out

    # Case 1b: Failing stderr write()/flush() (BrokenPipeError & closed-stream ValueError) still preserves primary identity.
    class _BrokenStderr:
        def __init__(self, *, fail_on: str, exc: Exception) -> None:
            self._fail_on = fail_on
            self._exc = exc

        def write(self, _text: str) -> int:
            if self._fail_on == "write":
                raise self._exc
            return len(_text)

        def flush(self) -> None:
            if self._fail_on == "flush":
                raise self._exc

    for primary_exc in (KeyboardInterrupt("ctrl-c"), SystemExit(9)):
        for fail_on, stream_exc in (
            ("write", BrokenPipeError("broken pipe")),
            ("flush", BrokenPipeError("broken pipe")),
            ("write", ValueError("I/O operation on closed file")),
        ):
            def _fake_kbi_stderr(cmd: list[str], _p=primary_exc, **kw: Any) -> subprocess.CompletedProcess[str]:
                if "compose" in cmd and "run" in cmd:
                    raise _p
                if cmd[:3] == ["docker", "ps", "-aq"]:
                    raise RuntimeError("ps boom")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            with monkeypatch.context() as mp:
                mp.setattr(mod.subprocess, "run", _fake_kbi_stderr)
                mp.setattr(mod.sys, "stderr", _BrokenStderr(fail_on=fail_on, exc=stream_exc))
                with pytest.raises(type(primary_exc)) as err_info:
                    mod._run_migrate_status_verified(
                        state_dir,
                        "gce-4gb",
                        project_name,
                        clean_env,
                        (redact_canary,),
                        docker_env=d_env,
                        target_image_id=built_id,
                        idx=1,
                    )
            assert err_info.value is primary_exc
            if isinstance(primary_exc, SystemExit):
                assert err_info.value.code == 9

    # Case 2: 2-oid fallback cleanup attempts BOTH removals, retains BOTH error strings, and redacts summary.
    oid1 = "aaaabbbb1111"
    oid2 = "ccccdddd2222"
    rm_attempted: list[str] = []

    def _fake_two_oid_cleanup_fail(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if "compose" in cmd and "run" in cmd:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=f"primary boom {redact_canary}")
        if cmd[:3] == ["docker", "ps", "-aq"] and "--filter" in cmd:
            flt = cmd[cmd.index("--filter") + 1]
            if flt.startswith("label="):
                return subprocess.CompletedProcess(cmd, 0, stdout=f"{oid1}\n{oid2}\n", stderr="")
            if flt == f"id={oid1}":
                return subprocess.CompletedProcess(cmd, 0, stdout=f"{oid1}\n", stderr="")
            if flt == f"id={oid2}":
                return subprocess.CompletedProcess(cmd, 0, stdout=f"{oid2}\n", stderr="")
        if cmd[:3] == ["docker", "rm", "-f"]:
            target = cmd[-1]
            rm_attempted.append(target)
            if target == oid1:
                return subprocess.CompletedProcess(cmd, 2, stdout="", stderr="err_first_oid")
            if target == oid2:
                return subprocess.CompletedProcess(cmd, 3, stdout="", stderr="err_second_oid")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", _fake_two_oid_cleanup_fail)
    with pytest.raises(RuntimeError) as two_oid_info:
        mod._run_migrate_status_verified(
            state_dir,
            "gce-4gb",
            project_name,
            clean_env,
            (redact_canary,),
            docker_env=d_env,
            target_image_id=built_id,
            idx=1,
        )
    assert rm_attempted == [oid1, oid2]
    msg = str(two_oid_info.value)
    assert "rc=1" in msg
    assert "rc=2" in msg
    assert "rc=3" in msg
    assert redact_canary not in msg
    assert "[REDACTED]" in msg
    assert isinstance(two_oid_info.value.__cause__, RuntimeError)
    assert "rc=1" in str(two_oid_info.value.__cause__)

    # Case 2b: Mixed Exception + BaseException cleanup orderings keep BOTH sibling & primary diagnostics redacted.
    mixed_kbi = KeyboardInterrupt()
    mixed_exit = SystemExit(7)
    for first_err, second_err, expected_exc, sibling_hint in (
        (RuntimeError(f"first {redact_canary}"), mixed_kbi, mixed_kbi, "first [REDACTED]"),
        (mixed_exit, RuntimeError(f"second {redact_canary}"), mixed_exit, "second [REDACTED]"),
    ):
        rm_seen: list[str] = []

        def _fake_mixed_cleanup(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
            if "compose" in cmd and "run" in cmd:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=f"primary {redact_canary}")
            if cmd[:3] == ["docker", "ps", "-aq"] and "--filter" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout=f"{oid1}\n{oid2}\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        def _fake_mixed_rm(cid: str, _f=first_err, _s=second_err, **kw: Any) -> None:
            rm_seen.append(cid)
            if cid == oid1:
                raise _f
            raise _s

        with monkeypatch.context() as mp:
            mp.setattr(mod.subprocess, "run", _fake_mixed_cleanup)
            mp.setattr(mod, "_remove_container_checked", _fake_mixed_rm)
            with pytest.raises(type(expected_exc)) as mix_info:
                mod._run_migrate_status_verified(
                    state_dir,
                    "gce-4gb",
                    project_name,
                    clean_env,
                    (redact_canary,),
                    docker_env=d_env,
                    target_image_id=built_id,
                    idx=1,
                )
        assert mix_info.value is expected_exc
        assert rm_seen == [oid1, oid2]
        mix_err = capsys.readouterr().err
        assert "primary error during" in mix_err
        assert "cleanup also failed" in mix_err
        assert sibling_hint in mix_err
        assert redact_canary not in mix_err

    # Case 2c: Redaction marker crossing _run()'s 160-char truncation boundary is redacted BEFORE truncation across
    # inspect, wait, fallback docker ps (find owned), and _remove_container_checked (verify absent).
    boundary_marker = "BOUNDARY_CANARY_MARKER_XYZ987654"
    boundary_prefix = boundary_marker[:15]
    padded_stderr = ("x" * 145) + boundary_marker
    seen_inv = {"val": ""}

    for fail_stage in ("inspect", "wait", "find_owned", "verify_absent"):
        def _fake_boundary(cmd: list[str], _stage=fail_stage, **kw: Any) -> subprocess.CompletedProcess[str]:
            if "compose" in cmd and "run" in cmd:
                if _stage == "find_owned":
                    raise KeyboardInterrupt("ctrl-c")
                if _stage == "verify_absent":
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="primary")
                lbl = cmd[cmd.index("-l") + 1]
                seen_inv["val"] = lbl.split("=", 1)[1]
                return subprocess.CompletedProcess(cmd, 0, stdout=f"{oid1}\n", stderr="")
            if cmd[:3] == ["docker", "container", "inspect"]:
                if _stage == "inspect":
                    return subprocess.CompletedProcess(cmd, 2, stdout="", stderr=padded_stderr)
                return subprocess.CompletedProcess(cmd, 0, stdout=f"{built_id}\n{seen_inv['val']}\n", stderr="")
            if cmd[:2] == ["docker", "wait"]:
                if _stage == "wait":
                    return subprocess.CompletedProcess(cmd, 3, stdout="", stderr=padded_stderr)
                return subprocess.CompletedProcess(cmd, 0, stdout="0\n", stderr="")
            if cmd[:3] == ["docker", "ps", "-aq"] and "--filter" in cmd:
                flt = cmd[cmd.index("--filter") + 1]
                if flt.startswith("label="):
                    if _stage == "find_owned":
                        return subprocess.CompletedProcess(cmd, 4, stdout="", stderr=padded_stderr)
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{oid1}\n", stderr="")
                if flt == f"id={oid1}":
                    if _stage == "verify_absent":
                        return subprocess.CompletedProcess(cmd, 5, stdout="", stderr=padded_stderr)
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            if cmd[:3] == ["docker", "rm", "-f"]:
                if _stage == "verify_absent":
                    return subprocess.CompletedProcess(cmd, 2, stdout="", stderr="rm fail")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        monkeypatch.setattr(mod.subprocess, "run", _fake_boundary)
        expected_type = KeyboardInterrupt if fail_stage == "find_owned" else RuntimeError
        with pytest.raises(expected_type) as b_info:
            mod._run_migrate_status_verified(
                state_dir,
                "gce-4gb",
                project_name,
                clean_env,
                (boundary_marker,),
                docker_env=d_env,
                target_image_id=built_id,
                idx=1,
            )
        combined = (
            capsys.readouterr().err
            + "\n"
            + str(b_info.value)
            + "\n"
            + "".join(
                traceback.format_exception(
                    type(b_info.value), b_info.value, b_info.value.__traceback__
                )
            )
        )
        assert boundary_marker not in combined
        assert boundary_prefix not in combined

    # Case 3: post-ownership owned_cid removal failure preserves primary wait error and reports cleanup rc=4.
    owned_cid = "eeeeffff3333"
    owned_rm: list[str] = []
    seen_inv = {"val": ""}

    def _fake_owned_cid_cleanup_fail(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if "compose" in cmd and "run" in cmd:
            lbl = cmd[cmd.index("-l") + 1]
            seen_inv["val"] = lbl.split("=", 1)[1]
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{owned_cid}\n", stderr="")
        if cmd[:3] == ["docker", "container", "inspect"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{built_id}\n{seen_inv['val']}\n", stderr="")
        if cmd[:2] == ["docker", "wait"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="1\n", stderr="")
        if cmd[:3] == ["docker", "rm", "-f"]:
            owned_rm.append(cmd[-1])
            return subprocess.CompletedProcess(cmd, 4, stdout="", stderr="rm failed")
        if cmd[:3] == ["docker", "ps", "-aq"] and f"id={owned_cid}" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{owned_cid}\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", _fake_owned_cid_cleanup_fail)
    with pytest.raises(RuntimeError) as owned_info:
        mod._run_migrate_status_verified(
            state_dir,
            "gce-4gb",
            project_name,
            clean_env,
            (),
            docker_env=d_env,
            target_image_id=built_id,
            idx=1,
        )
    assert owned_rm == [owned_cid]
    owned_msg = str(owned_info.value)
    assert "exited with status 1" in owned_msg
    assert "rc=4" in owned_msg
    assert isinstance(owned_info.value.__cause__, RuntimeError)
    assert "exited with status 1" in str(owned_info.value.__cause__)
