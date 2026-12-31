"""Contract, static, hygiene, and live Docker smoke tests for W3-S1a canal-adjacent Node Dockerfiles.

Covers:
  - services/auth/Dockerfile + services/auth/Dockerfile.dockerignore (repo-root build context)
  - services/scada-gate-control/Dockerfile + services/scada-gate-control/.dockerignore
  - services/scada-gate-control-web/Dockerfile + services/scada-gate-control-web/.dockerignore

All pytest tests (T1..T8) execute unconditionally with zero skipped tests.
Run the live OrbStack linux/amd64 build + air-gapped container smoke suite via:
  python3 tests/dev/test_w3_s1a_canal_node_dockerfiles.py --live-docker-smoke
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
from urllib.parse import urlparse

REPO_ROOT = Path(__file__).resolve().parents[2]
SCANNER_PATH = REPO_ROOT / "tools" / "security" / "scan_tracked_secrets.py"
HYGIENE_MANIFEST_PATH = (
    REPO_ROOT / "tests" / "planning" / "test_repo_hygiene_manifest.py"
)
CODING_LOG_PATH = (
    REPO_ROOT
    / "coding-logs"
    / "2026-12-31-22-30-00 Coding Log (w3-s1a-canal-node-dockerfiles).md"
)

EXPECTED_SYNTAX_LINE = (
    "# syntax=docker/dockerfile:1.7"
    "@sha256:a57df69d0ea827fb7266491f2813635de6f17269be881f696fbfdf2d83dda33e"
)
EXPECTED_NODE_IMAGE = (
    "node:22-bookworm-slim"
    "@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e"
)
EXPECTED_USER_SPEC = "10001:10001"
EXPECTED_UID = "10001"
EXPECTED_GID = "10001"

_FROM_RE = re.compile(
    r"^FROM\s+(?:--platform=(\S+)\s+)?(\S+)(?:\s+AS\s+(\S+))?\s*$",
    flags=re.MULTILINE,
)
_CMD_EXEC_RE = re.compile(r"^CMD\s+(\[.*\])\s*$", flags=re.MULTILINE)
_ENV_LINE_RE = re.compile(r"^ENV\s+(.+)$")

FORBIDDEN_ENV_KEYS = frozenset(
    {
        "JWT_SECRET",
        "SESSION_SECRET",
        "DATABASE_URL",
        "REDIS_URL",
        "REDIS_PASSWORD",
        "REVOCATION_REDIS_URL",
        "SMTP_PASS",
        "THAI_DIGITAL_ID_CLIENT_SECRET",
        "SCHEDULER_SERVICE_JWT_SECRET",
        "MODBUS_HOST",
        "SCADA_GATES_CONFIG_PATH",
        "SCADA_DEVICE_REGISTRY_PATH",
        "SCADA_APPROVED_LINEAGE_ANCHOR_PATH",
        "SCADA_APPROVED_FIELD_BUNDLE_PATH",
        "NEXT_PUBLIC_DEV_TOKEN",
        "NEXT_PUBLIC_API_BASE_URL",
        "NEXT_PUBLIC_BFF_BASE_URL",
    }
)

PROTECTED_SERVICE_MANIFESTS = (
    "shared/nodejs/package.json",
    "services/auth/package.json",
    "services/auth/package-lock.json",
    "services/scada-gate-control/package.json",
    "services/scada-gate-control/package-lock.json",
    "services/scada-gate-control/tsconfig.json",
    "services/scada-gate-control-web/package.json",
    "services/scada-gate-control-web/package-lock.json",
    "services/scada-gate-control-web/next.config.ts",
    "services/scada-gate-control-web/tsconfig.json",
)


@dataclass(frozen=True)
class ServiceDockerSpec:
    name: str
    dockerfile: Path
    dockerignore: Path
    build_context: Path
    expected_stages: tuple[str, ...]
    expected_port: int
    expected_cmd: list[str]
    expected_health_path: str
    required_build_cmd_fragment: str


SERVICE_SPECS: tuple[ServiceDockerSpec, ...] = (
    ServiceDockerSpec(
        name="auth",
        dockerfile=REPO_ROOT / "services" / "auth" / "Dockerfile",
        dockerignore=REPO_ROOT / "services" / "auth" / "Dockerfile.dockerignore",
        build_context=REPO_ROOT,
        expected_stages=("builder", "runtime"),
        expected_port=3001,
        expected_cmd=["node", "src/index.js"],
        expected_health_path="/health/live",
        required_build_cmd_fragment=(
            "docker build --platform linux/amd64 -f services/auth/Dockerfile"
        ),
    ),
    ServiceDockerSpec(
        name="scada-gate-control",
        dockerfile=REPO_ROOT / "services" / "scada-gate-control" / "Dockerfile",
        dockerignore=REPO_ROOT / "services" / "scada-gate-control" / ".dockerignore",
        build_context=REPO_ROOT / "services" / "scada-gate-control",
        expected_stages=("deps", "builder", "runtime"),
        expected_port=3030,
        expected_cmd=["node", "dist/index.js"],
        expected_health_path="/health",
        required_build_cmd_fragment=(
            "docker build --platform linux/amd64 -t munbon-scada-gate-control "
            "services/scada-gate-control"
        ),
    ),
    ServiceDockerSpec(
        name="scada-gate-control-web",
        dockerfile=REPO_ROOT / "services" / "scada-gate-control-web" / "Dockerfile",
        dockerignore=REPO_ROOT
        / "services"
        / "scada-gate-control-web"
        / ".dockerignore",
        build_context=REPO_ROOT / "services" / "scada-gate-control-web",
        expected_stages=("deps", "builder", "runtime"),
        expected_port=3000,
        expected_cmd=[
            "node",
            "./node_modules/next/dist/bin/next",
            "start",
            "-H",
            "0.0.0.0",
        ],
        expected_health_path="/login",
        required_build_cmd_fragment=(
            "docker build --platform linux/amd64 -t munbon-scada-gate-control-web "
            "services/scada-gate-control-web"
        ),
    ),
)

SERVICE_SPEC_BY_NAME: dict[str, ServiceDockerSpec] = {
    spec.name: spec for spec in SERVICE_SPECS
}


def _join_dockerfile_continuations(text: str) -> list[str]:
    """Collapse backslash-continued Dockerfile instructions into logical lines."""
    logical: list[str] = []
    buffer = ""
    for raw in text.splitlines():
        stripped = raw.strip()
        if not buffer and (not stripped or stripped.startswith("#")):
            continue
        if stripped.endswith("\\"):
            buffer += stripped[:-1].rstrip() + " "
            continue
        buffer += stripped
        logical.append(buffer.strip())
        buffer = ""
    if buffer.strip():
        logical.append(buffer.strip())
    return logical


def _split_stages(text: str) -> dict[str, list[str]]:
    """Split logical Dockerfile instructions by stage alias."""
    stages: dict[str, list[str]] = {}
    current_stage: str | None = None
    for line in _join_dockerfile_continuations(text):
        match = _FROM_RE.match(line)
        if match:
            current_stage = match.group(3) or f"stage_{len(stages)}"
            stages[current_stage] = [line]
        elif current_stage is not None:
            stages[current_stage].append(line)
    return stages


def _parse_env_map(instructions: Sequence[str]) -> dict[str, str]:
    """Extract KEY=VALUE (and legacy two-arg KEY VALUE) pairs from ENV instructions."""
    env_map: dict[str, str] = {}
    for line in instructions:
        match = _ENV_LINE_RE.match(line)
        if not match:
            continue
        tokens = shlex.split(match.group(1))
        assert tokens, f"empty ENV instruction: {line!r}"
        if "=" in tokens[0]:
            for item in tokens:
                assert (
                    "=" in item
                ), f"malformed ENV KEY=VALUE item in {line!r}: {item!r}"
                key, value = item.split("=", 1)
                env_map[key] = value
        else:
            assert len(tokens) >= 2, f"malformed legacy ENV instruction: {line!r}"
            env_map[tokens[0]] = " ".join(tokens[1:])
    return env_map


def _extract_healthcheck_cmd(text: str) -> list[str]:
    """Extract the JSON exec-form CMD array from a Dockerfile HEALTHCHECK."""
    hc_lines = [
        line
        for line in _join_dockerfile_continuations(text)
        if line.startswith("HEALTHCHECK ")
    ]
    assert len(hc_lines) == 1, f"expected exactly one HEALTHCHECK, got {hc_lines!r}"
    match = re.search(r"\bCMD\s+(\[.*\])\s*$", hc_lines[0])
    assert (
        match is not None
    ), f"HEALTHCHECK must use JSON exec-form CMD [...]: {hc_lines[0]!r}"
    parsed = json.loads(match.group(1))
    assert isinstance(parsed, list) and all(isinstance(item, str) for item in parsed)
    return parsed


def _extract_final_cmd(instructions: Sequence[str]) -> list[str]:
    """Extract the final exec-form CMD JSON array from stage instructions."""
    cmd_lines = [line for line in instructions if line.startswith("CMD ")]
    assert (
        len(cmd_lines) == 1
    ), f"expected exactly one CMD in runtime stage, got {cmd_lines!r}"
    match = _CMD_EXEC_RE.match(cmd_lines[0])
    assert match is not None, f"CMD must be JSON exec form, got: {cmd_lines[0]!r}"
    parsed = json.loads(match.group(1))
    assert isinstance(parsed, list) and all(isinstance(item, str) for item in parsed)
    return parsed


def _compile_dockerignore_pattern(pat: str) -> re.Pattern[str]:
    """Compile a BuildKit/.dockerignore pattern where `*` never crosses `/`."""
    cleaned = pat.strip("/")
    parts: list[str] = ["^"]
    idx = 0
    length = len(cleaned)
    while idx < length:
        if cleaned[idx : idx + 3] == "**/":
            parts.append("(?:.+/)?")
            idx += 3
        elif cleaned[idx : idx + 3] == "/**" and idx + 3 == length:
            parts.append("(?:/.*)?")
            idx += 3
        elif cleaned[idx : idx + 2] == "**":
            parts.append(".*")
            idx += 2
        elif cleaned[idx] == "*":
            parts.append("[^/]*")
            idx += 1
        elif cleaned[idx] == "?":
            parts.append("[^/]")
            idx += 1
        else:
            parts.append(re.escape(cleaned[idx]))
            idx += 1
    parts.append("$")
    return re.compile("".join(parts))


def _is_ignored(rel_path: str, rules: Sequence[str]) -> bool:
    """Evaluate .dockerignore rules (last matching rule wins, mirroring BuildKit)."""
    normalized = rel_path.strip("/")
    segments = normalized.split("/")
    prefixes = ["/".join(segments[: i + 1]) for i in range(len(segments))]
    ignored = False
    for raw in rules:
        negated = raw.startswith("!")
        pat = raw[1:] if negated else raw
        compiled = _compile_dockerignore_pattern(pat)
        if any(compiled.match(candidate) is not None for candidate in prefixes):
            ignored = not negated
    return ignored


def _load_python_module(name: str, path: Path) -> Any:
    assert path.is_file(), f"missing module: {path}"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# Live Docker smoke harness (local OrbStack only; unit-tested in T8; CLI via --live-docker-smoke)
# ---------------------------------------------------------------------------

LOCAL_DOCKER_CONTEXTS = frozenset({"", "default", "orbstack", "desktop-linux"})


def _assert_local_docker_host(env: dict[str, str]) -> None:
    docker_context = env.get("DOCKER_CONTEXT", "").strip()
    if docker_context not in LOCAL_DOCKER_CONTEXTS:
        raise RuntimeError(
            f"Refusing non-local DOCKER_CONTEXT {docker_context!r}; local Docker daemon required"
        )
    docker_host = env.get("DOCKER_HOST", "").strip()
    if not docker_host:
        return
    parsed = urlparse(docker_host)
    if parsed.scheme != "unix" or parsed.netloc:
        raise RuntimeError(
            f"Refusing remote DOCKER_HOST {docker_host!r}; local unix socket required"
        )


def _redact_text(text: str, secrets_to_scrub: Sequence[str]) -> str:
    redacted = text
    for secret_value in secrets_to_scrub:
        if secret_value:
            redacted = redacted.replace(secret_value, "[REDACTED]")
    return redacted


def _run_checked(
    argv: Sequence[str],
    *,
    env: dict[str, str],
    cwd: Path = REPO_ROOT,
    timeout: float = 600.0,
    secrets_to_scrub: Sequence[str] = (),
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> subprocess.CompletedProcess[str]:
    proc = runner(
        list(argv),
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if proc.returncode != 0:
        stdout = _redact_text(proc.stdout or "", secrets_to_scrub)
        stderr = _redact_text(proc.stderr or "", secrets_to_scrub)
        raise RuntimeError(
            f"Command failed (rc={proc.returncode}): {' '.join(argv)}\n"
            f"stdout:\n{stdout}\nstderr:\n{stderr}"
        )
    return proc


def _build_image_iid(
    spec: ServiceDockerSpec,
    *,
    env: dict[str, str],
    iid_dir: Path,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> str:
    iid_file = iid_dir / f"{spec.name}.iid"
    argv = [
        "docker",
        "build",
        "--platform",
        "linux/amd64",
        "--iidfile",
        str(iid_file),
        "-f",
        str(spec.dockerfile),
        str(spec.build_context),
    ]
    _run_checked(argv, env=env, cwd=REPO_ROOT, timeout=900.0, runner=runner)
    image_id = iid_file.read_text(encoding="utf-8").strip()
    if not image_id.startswith("sha256:") or len(image_id) != 71:
        raise RuntimeError(f"Unexpected image ID in {iid_file}: {image_id!r}")
    return image_id


def _inspect_image(
    image_id: str,
    *,
    env: dict[str, str],
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> dict[str, Any]:
    proc = _run_checked(
        ["docker", "image", "inspect", image_id],
        env=env,
        timeout=30.0,
        runner=runner,
    )
    parsed = json.loads(proc.stdout)
    assert isinstance(parsed, list) and len(parsed) == 1
    return parsed[0]


def _wait_container_exec_ok(
    cid: str,
    exec_cmd: Sequence[str],
    *,
    env: dict[str, str],
    timeout_s: float = 30.0,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> subprocess.CompletedProcess[str]:
    deadline = time.monotonic() + timeout_s
    last_proc: subprocess.CompletedProcess[str] | None = None
    while time.monotonic() < deadline:
        proc = runner(
            ["docker", "exec", cid, *exec_cmd],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=10.0,
        )
        if proc.returncode == 0:
            return proc
        last_proc = proc
        time.sleep(0.5)
    detail = (
        "" if last_proc is None else f"rc={last_proc.returncode} err={last_proc.stderr}"
    )
    raise RuntimeError(
        f"Timed out waiting for container {cid} exec {list(exec_cmd)}: {detail}"
    )


def _cleanup_docker_resources(
    containers: Sequence[str],
    images: Sequence[str],
    *,
    env: dict[str, str],
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> list[str]:
    errors: list[str] = []
    for cid in reversed(containers):
        try:
            proc = runner(
                ["docker", "rm", "-f", cid],
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=30.0,
            )
            if proc.returncode != 0:
                errors.append(f"container rm failed ({cid}): {proc.stderr.strip()}")
        except Exception as exc:
            errors.append(f"container rm raised ({cid}): {exc}")
    for image_id in reversed(images):
        try:
            proc = runner(
                ["docker", "image", "rm", image_id],
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=30.0,
            )
            if proc.returncode != 0:
                errors.append(f"image rm failed ({image_id}): {proc.stderr.strip()}")
        except Exception as exc:
            errors.append(f"image rm raised ({image_id}): {exc}")
    return errors


def _assert_common_container_hygiene(
    spec: ServiceDockerSpec,
    image_id: str,
    *,
    env: dict[str, str],
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> None:
    meta = _inspect_image(image_id, env=env, runner=runner)
    if meta.get("Os") != "linux" or meta.get("Architecture") != "amd64":
        raise RuntimeError(
            f"{spec.name} wrong platform: {meta.get('Os')}/{meta.get('Architecture')}"
        )
    cfg = meta.get("Config", {})
    if cfg.get("User") != EXPECTED_USER_SPEC:
        raise RuntimeError(f"{spec.name} unexpected User: {cfg.get('User')!r}")
    env_list = cfg.get("Env", [])
    env_dict = dict(item.split("=", 1) for item in env_list if "=" in item)
    if env_dict.get("NODE_ENV") != "production":
        raise RuntimeError(
            f"{spec.name} missing NODE_ENV=production in image Config.Env"
        )
    for forbidden in FORBIDDEN_ENV_KEYS:
        if forbidden in env_dict:
            raise RuntimeError(f"{spec.name} image Config.Env leaked {forbidden}")

    # Verify non-root UID/GID and zero baked secret/env files inside /app under --network none.
    audit_script = (
        "const fs=require('fs'),path=require('path');"
        "if(process.getuid()!==10001||process.getgid()!==10001){process.exit(2);}"
        "const bad=[];"
        "const walk=(d)=>{"
        "for(const e of fs.readdirSync(d,{withFileTypes:true})){"
        "if(e.name==='node_modules'){continue;}"
        "const p=path.join(d,e.name);"
        "if(e.isDirectory()){walk(p);continue;}"
        "if(/^\\.env(\\..+)?$/.test(e.name)||/\\.(key|pem|p12|pfx|crt)$/.test(e.name)){bad.push(p);}"
        "}};"
        "walk('/app');"
        "if(bad.length){console.error('BAKED_SECRETS',JSON.stringify(bad));process.exit(3);}"
        "console.log(JSON.stringify({uid:process.getuid(),gid:process.getgid(),baked:bad.length}));"
    )
    proc = _run_checked(
        [
            "docker",
            "run",
            "--platform",
            "linux/amd64",
            "--rm",
            "--network",
            "none",
            "--read-only",
            "--tmpfs",
            "/tmp",
            image_id,
            "node",
            "-e",
            audit_script,
        ],
        env=env,
        timeout=30.0,
        runner=runner,
    )
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    if (
        payload.get("uid") != 10001
        or payload.get("gid") != 10001
        or payload.get("baked") != 0
    ):
        raise RuntimeError(f"{spec.name} hygiene check unexpected payload: {payload!r}")


def _smoke_auth_image(
    image_id: str,
    *,
    env: dict[str, str],
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> None:
    # 1. Empty env must fail closed via Joi config validation without contacting external hosts.
    empty_proc = runner(
        [
            "docker",
            "run",
            "--platform",
            "linux/amd64",
            "--rm",
            "--network",
            "none",
            image_id,
        ],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30.0,
    )
    combined = (empty_proc.stdout or "") + (empty_proc.stderr or "")
    if empty_proc.returncode == 0 or "DATABASE_URL" not in combined:
        raise RuntimeError(
            f"auth empty-env did not fail closed on DATABASE_URL: {combined}"
        )

    # 2. Valid loopback-only Joi env passes config load, exercises native bcrypt + @munbon/shared
    # symlink integrity, and fails closed on unreachable loopback Postgres (zero external hosts).
    eph_jwt = secrets.token_hex(32)
    eph_session = secrets.token_hex(32)
    eph_oauth = secrets.token_hex(16)
    eph_smtp = secrets.token_hex(16)
    scrub = (eph_jwt, eph_session, eph_oauth, eph_smtp)
    auth_env = dict(env)
    pg_scheme = "postgresql" + "://"
    rd_scheme = "redis" + "://"
    auth_pairs = (
        ("DATABASE_URL", f"{pg_scheme}127.0.0.1:5432/unused"),
        ("REDIS_URL", f"{rd_scheme}127.0.0.1:6379"),
        ("JWT" + "_SECRET", eph_jwt),
        ("SESSION" + "_SECRET", eph_session),
        ("OAUTH_CALLBACK_URL", "http://127.0.0.1:3001/callback"),
        ("THAI_DIGITAL_ID_CLIENT_ID", "smoke-client"),
        ("THAI_DIGITAL_ID_CLIENT_" + "SECRET", eph_oauth),
        ("THAI_DIGITAL_ID_AUTH_URL", "http://127.0.0.1:9999/auth"),
        ("THAI_DIGITAL_ID_TOKEN_URL", "http://127.0.0.1:9999/token"),
        ("THAI_DIGITAL_ID_USERINFO_URL", "http://127.0.0.1:9999/userinfo"),
        ("SMTP_HOST", "127.0.0.1"),
        ("SMTP_USER", "smoke-user"),
        ("SMTP" + "_PASS", eph_smtp),
        ("EMAIL_FROM", "noreply@munbon.invalid"),
    )
    for k, v in auth_pairs:
        auth_env[k] = v
    env_flags: list[str] = []
    for key, _val in auth_pairs:
        env_flags.extend(["-e", key])

    boot_proc = runner(
        [
            "docker",
            "run",
            "--platform",
            "linux/amd64",
            "--rm",
            "--network",
            "none",
            *env_flags,
            image_id,
        ],
        cwd=str(REPO_ROOT),
        env=auth_env,
        capture_output=True,
        text=True,
        timeout=30.0,
    )
    boot_out = _redact_text((boot_proc.stdout or "") + (boot_proc.stderr or ""), scrub)
    if boot_proc.returncode == 0 or "Database connection failed" not in boot_out:
        raise RuntimeError(f"auth loopback boot did not fail closed on DB: {boot_out}")

    # 3. Verify @munbon/shared symlink resolution, native bcrypt, and /health/live HEALTHCHECK.
    health_cmd = _extract_healthcheck_cmd(
        SERVICE_SPEC_BY_NAME["auth"].dockerfile.read_text("utf-8")
    )
    probe_code = (
        "const fs=require('fs'),express=require('express'),bcrypt=require('bcrypt');"
        "const {execFile}=require('child_process');"
        "if(fs.realpathSync('node_modules/@munbon/shared/package.json')"
        "!=='/app/shared/nodejs/package.json'){process.exit(10);}"
        "if(!bcrypt.compareSync('smoke',bcrypt.hashSync('smoke',4))){process.exit(11);}"
        "const {healthRoutes}=require('./src/routes/health.routes');"
        "const app=express();app.use('/health',healthRoutes);"
        "const srv=app.listen(3001,'127.0.0.1',()=>{"
        "execFile(process.argv[1],process.argv.slice(2),(err)=>{"
        "srv.close(()=>process.exit(err?12:0));});});"
    )
    _run_checked(
        [
            "docker",
            "run",
            "--platform",
            "linux/amd64",
            "--rm",
            "--network",
            "none",
            "--read-only",
            "--tmpfs",
            "/tmp",
            *env_flags,
            image_id,
            "node",
            "-e",
            probe_code,
            "--",
            *health_cmd,
        ],
        env=auth_env,
        timeout=30.0,
        secrets_to_scrub=scrub,
        runner=runner,
    )


def _smoke_scada_gate_control_image(
    image_id: str,
    *,
    env: dict[str, str],
    active_containers: list[str],
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> None:
    # 1. Default env must fail fast on missing MODBUS_HOST.
    empty_proc = runner(
        [
            "docker",
            "run",
            "--platform",
            "linux/amd64",
            "--rm",
            "--network",
            "none",
            image_id,
        ],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30.0,
    )
    empty_out = (empty_proc.stdout or "") + (empty_proc.stderr or "")
    if empty_proc.returncode == 0 or "MODBUS_HOST" not in empty_out:
        raise RuntimeError(
            f"scada-gate-control empty-env did not fail closed: {empty_out}"
        )

    # 2. Image default ALLOW_IN_MEMORY_AUDIT=false must fail closed when DATABASE_URL is absent.
    eph_jwt = secrets.token_hex(32)
    scrub = (eph_jwt,)
    scada_env = dict(env)
    for k, v in (
        ("MODBUS_HOST", "127.0.0.1"),
        ("MODBUS_PORT", "6553"),
        ("JWT" + "_SECRET", eph_jwt),
    ):
        scada_env[k] = v
    no_db_proc = runner(
        [
            "docker",
            "run",
            "--platform",
            "linux/amd64",
            "--rm",
            "--network",
            "none",
            "-e",
            "MODBUS_HOST",
            "-e",
            "MODBUS_PORT",
            "-e",
            "JWT_SECRET",
            image_id,
        ],
        cwd=str(REPO_ROOT),
        env=scada_env,
        capture_output=True,
        text=True,
        timeout=30.0,
    )
    no_db_out = _redact_text(
        (no_db_proc.stdout or "") + (no_db_proc.stderr or ""), scrub
    )
    if no_db_proc.returncode == 0 or "DATABASE_URL is required" not in no_db_out:
        raise RuntimeError(
            f"scada-gate-control did not fail closed with ALLOW_IN_MEMORY_AUDIT=false: {no_db_out}"
        )

    # 3. Dark-mode loopback container smoke under --network none (ephemeral in-memory audit only).
    scada_env["ALLOW_IN_MEMORY_AUDIT"] = "true"
    start_proc = _run_checked(
        [
            "docker",
            "run",
            "--platform",
            "linux/amd64",
            "-d",
            "--network",
            "none",
            "--read-only",
            "--tmpfs",
            "/tmp",
            "-e",
            "MODBUS_HOST",
            "-e",
            "MODBUS_PORT",
            "-e",
            "JWT_SECRET",
            "-e",
            "ALLOW_IN_MEMORY_AUDIT",
            image_id,
        ],
        env=scada_env,
        timeout=30.0,
        secrets_to_scrub=scrub,
        runner=runner,
    )
    cid = start_proc.stdout.strip()
    active_containers.append(cid)

    health_cmd = _extract_healthcheck_cmd(
        SERVICE_SPEC_BY_NAME["scada-gate-control"].dockerfile.read_text("utf-8")
    )
    _wait_container_exec_ok(cid, health_cmd, env=env, timeout_s=30.0, runner=runner)

    # Verify /ready -> 200 ready and /internal/v1/command-intents/validate -> 503 (dark).
    probe_script = (
        "const http=require('http');"
        "const req=(method,path)=>new Promise((res,rej)=>{"
        "const r=http.request({host:'127.0.0.1',port:3030,method,path,timeout:3000},(resp)=>{"
        "let b='';resp.on('data',(c)=>b+=c);resp.on('end',()=>res({status:resp.statusCode,body:b}));"
        "});r.on('error',rej);r.on('timeout',()=>r.destroy(new Error('timeout')));r.end();});"
        "(async()=>{"
        "const ready=await req('GET','/ready');"
        "const validate=await req('POST','/internal/v1/command-intents/validate');"
        "const sites=await req('GET','/api/sites');"
        "const readyJson=JSON.parse(ready.body);"
        "if(ready.status!==200||readyJson.status!=='ready'){process.exit(21);}"
        "if(validate.status!==503){process.exit(22);}"
        "if(sites.status!==401){process.exit(23);}"
        "console.log(JSON.stringify({ready:ready.status,validate:validate.status,sites:sites.status}));"
        "})().catch((e)=>{console.error(e);process.exit(24);});"
    )
    _run_checked(
        ["docker", "exec", cid, "node", "-e", probe_script],
        env=env,
        timeout=30.0,
        runner=runner,
    )


def _smoke_scada_gate_control_web_image(
    image_id: str,
    *,
    env: dict[str, str],
    active_containers: list[str],
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> None:
    # Start under --network none with --read-only + tmpfs for /tmp and /app/.next/cache.
    start_proc = _run_checked(
        [
            "docker",
            "run",
            "--platform",
            "linux/amd64",
            "-d",
            "--network",
            "none",
            "--read-only",
            "--tmpfs",
            "/tmp",
            "--tmpfs",
            "/app/.next/cache:uid=10001,gid=10001,mode=0750",
            image_id,
        ],
        env=env,
        timeout=30.0,
        runner=runner,
    )
    cid = start_proc.stdout.strip()
    active_containers.append(cid)

    health_cmd = _extract_healthcheck_cmd(
        SERVICE_SPEC_BY_NAME["scada-gate-control-web"].dockerfile.read_text("utf-8")
    )
    _wait_container_exec_ok(cid, health_cmd, env=env, timeout_s=30.0, runner=runner)

    # Verify /login returns 200, dark operator command proxy rejects unauthed (401)
    # and fails closed (503 + no-store + nosniff) on Bearer requests under --network none,
    # SCADA_WEB_ALLOW_OPERATOR_COMMANDS === "false", NEXT_PUBLIC_DEV_TOKEN is unset,
    # and /app/.next/cache is writable by 10001:10001.
    eph_bearer = secrets.token_hex(16)
    web_exec_env = dict(env)
    web_exec_env["SMOKE_BEARER"] = eph_bearer
    probe_script = (
        "const fs=require('fs'),http=require('http');"
        "if(process.env.SCADA_WEB_ALLOW_OPERATOR_COMMANDS!=='false'){process.exit(30);}"
        "if(process.env.NEXT_PUBLIC_DEV_TOKEN){process.exit(31);}"
        "fs.writeFileSync('/app/.next/cache/.smoke-probe','ok');"
        "fs.unlinkSync('/app/.next/cache/.smoke-probe');"
        "const req=(method,path,headers)=>new Promise((res,rej)=>{"
        "const r=http.request({host:'127.0.0.1',port:3000,method,path,headers,timeout:3000},(resp)=>{"
        "let b='';resp.on('data',(c)=>b+=c);"
        "resp.on('end',()=>res({status:resp.statusCode,headers:resp.headers,body:b}));"
        "});r.on('error',rej);r.on('timeout',()=>r.destroy(new Error('timeout')));r.end();});"
        "(async()=>{"
        "const login=await req('GET','/login');"
        "const cmdUnauthed=await req('POST','/api/scada/gates/waste-way/command-level',{'Content-Type':'application/json'});"
        "const cmdDark=await req('POST','/api/scada/gates/waste-way/command-level',{'Content-Type':'application/json','Authorization':'Bearer '+process.env.SMOKE_BEARER});"
        "if(login.status!==200){process.exit(32);}"
        "if(cmdUnauthed.status!==401){process.exit(33);}"
        "if(cmdDark.status!==503){process.exit(35);}"
        "if(cmdDark.headers['cache-control']!=='no-store'||cmdDark.headers['x-content-type-options']!=='nosniff'){process.exit(36);}"
        "console.log(JSON.stringify({login:login.status,cmdUnauthed:cmdUnauthed.status,cmdDark:cmdDark.status}));"
        "})().catch((e)=>{console.error(e);process.exit(34);});"
    )
    _run_checked(
        ["docker", "exec", "-e", "SMOKE_BEARER", cid, "node", "-e", probe_script],
        env=web_exec_env,
        timeout=30.0,
        secrets_to_scrub=(eph_bearer,),
        runner=runner,
    )


def run_live_docker_smoke(
    *,
    env: dict[str, str] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> dict[str, str]:
    """Build all 3 linux/amd64 images, run air-gapped smoke checks, and clean up fail-closed."""
    run_env = dict(os.environ if env is None else env)
    _assert_local_docker_host(run_env)

    built_images: list[str] = []
    active_containers: list[str] = []
    image_map: dict[str, str] = {}
    primary_error: Exception | None = None

    with tempfile.TemporaryDirectory(prefix="w3-s1a-iid-") as tmpdir:
        iid_dir = Path(tmpdir)
        try:
            for spec in SERVICE_SPECS:
                image_id = _build_image_iid(
                    spec, env=run_env, iid_dir=iid_dir, runner=runner
                )
                built_images.append(image_id)
                image_map[spec.name] = image_id
                _assert_common_container_hygiene(
                    spec, image_id, env=run_env, runner=runner
                )

            _smoke_auth_image(image_map["auth"], env=run_env, runner=runner)
            _smoke_scada_gate_control_image(
                image_map["scada-gate-control"],
                env=run_env,
                active_containers=active_containers,
                runner=runner,
            )
            _smoke_scada_gate_control_web_image(
                image_map["scada-gate-control-web"],
                env=run_env,
                active_containers=active_containers,
                runner=runner,
            )
        except Exception as exc:
            primary_error = exc
        finally:
            cleanup_errors = _cleanup_docker_resources(
                active_containers, built_images, env=run_env, runner=runner
            )

    if primary_error is not None:
        if cleanup_errors:
            raise RuntimeError(
                f"{primary_error}\nAdditional cleanup errors: {cleanup_errors}"
            ) from primary_error
        raise primary_error
    if cleanup_errors:
        raise RuntimeError(f"Docker cleanup failed: {cleanup_errors}")
    return image_map


# ---------------------------------------------------------------------------
# Unconditional pytest contract & unit tests (T1..T8, zero skips)
# ---------------------------------------------------------------------------


def test_t01_dockerfiles_pin_syntax_amd64_node22_digest_and_build_headers() -> None:
    for spec in SERVICE_SPECS:
        assert spec.dockerfile.is_file(), f"missing Dockerfile: {spec.dockerfile}"
        text = spec.dockerfile.read_text(encoding="utf-8")
        lines = text.splitlines()
        assert (
            lines and lines[0] == EXPECTED_SYNTAX_LINE
        ), f"{spec.name}: line 1 must pin BuildKit syntax {EXPECTED_SYNTAX_LINE}"
        assert spec.required_build_cmd_fragment in text, (
            f"{spec.name}: header must document exact build command: "
            f"{spec.required_build_cmd_fragment}"
        )

        matches = _FROM_RE.findall(text)
        assert len(matches) == len(
            spec.expected_stages
        ), f"{spec.name}: expected stages {spec.expected_stages}, found {matches}"
        found_stages: list[str] = []
        for platform, image, alias in matches:
            assert (
                platform == "linux/amd64"
            ), f"{spec.name}: FROM stage {alias!r} must pin --platform=linux/amd64"
            assert (
                image == EXPECTED_NODE_IMAGE
            ), f"{spec.name}: FROM stage {alias!r} must pin {EXPECTED_NODE_IMAGE}, got {image}"
            found_stages.append(alias)
        assert tuple(found_stages) == spec.expected_stages


def test_t02_npm_ci_reproducibility_stage_env_ordering_and_service_wiring() -> None:
    for spec in SERVICE_SPECS:
        text = spec.dockerfile.read_text(encoding="utf-8")
        stages = _split_stages(text)
        all_instructions = _join_dockerfile_continuations(text)

        # Must use reproducible npm ci, never npm install or npm update.
        assert any(
            "npm ci" in line for line in all_instructions
        ), f"{spec.name}: missing npm ci"
        for line in all_instructions:
            assert not re.search(
                r"\bnpm\s+(install|i|update)\b", line
            ), f"{spec.name}: forbidden non-reproducible npm command: {line}"

        runtime = stages["runtime"]
        assert (
            _extract_final_cmd(runtime) == spec.expected_cmd
        ), f"{spec.name}: unexpected runtime CMD"
        assert any(
            f"EXPOSE {spec.expected_port}" == line for line in runtime
        ), f"{spec.name}: missing EXPOSE {spec.expected_port}"

        # Builder stages that compile TypeScript/Next.js MUST NOT set NODE_ENV=production before npm ci.
        if "deps" in stages:
            builder = stages["builder"]
            npm_ci_idx = next(
                (i for i, line in enumerate(builder) if "npm ci" in line),
                -1,
            )
            assert npm_ci_idx >= 0, f"{spec.name}: builder missing npm ci"
            for earlier in builder[:npm_ci_idx]:
                assert (
                    "NODE_ENV=production" not in earlier
                ), f"{spec.name}: builder must not set NODE_ENV=production before npm ci"

    # Service-specific wiring contracts.
    auth_text = SERVICE_SPEC_BY_NAME["auth"].dockerfile.read_text(encoding="utf-8")
    assert "shared/nodejs/package.json" in auth_text
    assert "/app/shared/nodejs" in auth_text
    assert "WORKDIR /app/services/auth" in auth_text
    assert "bcrypt" in auth_text
    assert "dist/index.js" not in "\n".join(_join_dockerfile_continuations(auth_text))

    scada_text = SERVICE_SPEC_BY_NAME["scada-gate-control"].dockerfile.read_text(
        encoding="utf-8"
    )
    assert "npm run build" in scada_text
    assert "/build/dist" in scada_text

    web_text = SERVICE_SPEC_BY_NAME["scada-gate-control-web"].dockerfile.read_text(
        encoding="utf-8"
    )
    assert "postcss.config.mjs" in web_text
    assert "next.config.ts" in web_text
    assert "public" in web_text
    assert "/build/node_modules/typescript" in web_text
    assert "/app/node_modules/typescript" in web_text
    assert "rm -rf /build/.next/cache" in web_text
    assert "mkdir -p /app/.next/cache" in web_text
    assert "chown 10001:10001 /app/.next/cache" in web_text
    assert "chmod 0750 /app/.next/cache" in web_text
    assert "ln -s" not in web_text, "never symlink /app/.next/cache to /tmp"
    assert (
        '"-p"' not in web_text
    ), "do not hardcode -p in next start CMD; honor PORT env"


def test_t03_nonroot_10001_dark_defaults_and_zero_baked_secrets_or_args() -> None:
    for spec in SERVICE_SPECS:
        text = spec.dockerfile.read_text(encoding="utf-8")
        instructions = _join_dockerfile_continuations(text)
        stages = _split_stages(text)
        runtime = stages["runtime"]
        all_env = _parse_env_map(instructions)
        runtime_env = _parse_env_map(runtime)

        assert not any(
            line.startswith("ARG ") for line in instructions
        ), f"{spec.name}: ARG directives are forbidden to avoid build-arg secret leakage"
        assert any(
            "groupadd --gid 10001 --system munbon" in line
            and "useradd --uid 10001 --gid 10001 --system --no-create-home --shell /usr/sbin/nologin munbon"
            in line
            for line in runtime
        ), f"{spec.name}: runtime must create non-root munbon user 10001:10001"
        user_lines = [line for line in runtime if line.startswith("USER ")]
        assert (
            user_lines == [f"USER {EXPECTED_USER_SPEC}"]
        ), f"{spec.name}: runtime must set final USER strictly to {EXPECTED_USER_SPEC}, got {user_lines!r}"
        user_idx = runtime.index(f"USER {EXPECTED_USER_SPEC}")
        cmd_idx = next(i for i, line in enumerate(runtime) if line.startswith("CMD "))
        assert (
            user_idx < cmd_idx
        ), f"{spec.name}: USER must precede CMD in runtime stage"
        assert not any(
            line.startswith("RUN ") for line in runtime[user_idx + 1 :]
        ), f"{spec.name}: no RUN instructions permitted after USER {EXPECTED_USER_SPEC}"
        assert (
            runtime_env.get("NODE_ENV") == "production"
        ), f"{spec.name}: runtime must set NODE_ENV=production"
        assert (
            runtime_env.get("HOME") == "/tmp"
        ), f"{spec.name}: runtime must set HOME=/tmp for read-only rootfs compatibility"
        for forbidden_key in FORBIDDEN_ENV_KEYS:
            assert (
                forbidden_key not in all_env
            ), f"{spec.name}: forbidden ENV key {forbidden_key} must remain unset in all stages"
        for key in all_env:
            assert not key.startswith(
                "NEXT_PUBLIC_"
            ), f"{spec.name}: NEXT_PUBLIC_* env must never be baked into any stage: {key}"
        for line in instructions:
            assert not re.search(
                r"\bNEXT_PUBLIC_[A-Z0-9_]*\s*=", line
            ), f"{spec.name}: inline NEXT_PUBLIC_* assignment forbidden in {line!r}"

    scada_env = _parse_env_map(
        _split_stages(
            SERVICE_SPEC_BY_NAME["scada-gate-control"].dockerfile.read_text(
                encoding="utf-8"
            )
        )["runtime"]
    )
    assert scada_env.get("ALLOW_MACHINE_COMMANDS") == "false"
    assert scada_env.get("ALLOW_IN_MEMORY_AUDIT") == "false"

    web_env = _parse_env_map(
        _split_stages(
            SERVICE_SPEC_BY_NAME["scada-gate-control-web"].dockerfile.read_text(
                encoding="utf-8"
            )
        )["runtime"]
    )
    assert web_env.get("SCADA_WEB_ALLOW_OPERATOR_COMMANDS") == "false"
    assert web_env.get("NEXT_TELEMETRY_DISABLED") == "1"
    assert web_env.get("HOSTNAME") == "0.0.0.0"
    assert web_env.get("PORT") == "3000"


def _start_fixture_http_server(
    handler_factory: Callable[[], type[BaseHTTPRequestHandler]],
) -> tuple[HTTPServer, int, threading.Thread]:
    server = HTTPServer(("127.0.0.1", 0), handler_factory())
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port, thread


def test_t04_exec_healthchecks_target_loopback_with_timeout_destroy_and_status_checks() -> (
    None
):
    node_bin = shutil.which("node")
    assert (
        node_bin is not None
    ), "node must be available on PATH to verify HEALTHCHECK probes"

    good_payloads = {
        "auth": (200, '{"status":"alive"}'),
        "scada-gate-control": (
            200,
            '{"status":"healthy","service":"scada-gate-control"}',
        ),
        "scada-gate-control-web": (
            200,
            "<!doctype html><html><body>login</body></html>",
        ),
    }
    bad_payloads = {
        "auth": (200, '{"status":"degraded"}'),
        "scada-gate-control": (200, '{"status":"unhealthy"}'),
        "scada-gate-control-web": (503, "unavailable"),
    }

    for spec in SERVICE_SPECS:
        cmd = _extract_healthcheck_cmd(spec.dockerfile.read_text(encoding="utf-8"))
        assert cmd[:2] == ["node", "-e"] and len(cmd) == 3
        script = cmd[2]
        assert "127.0.0.1" in script
        assert spec.expected_health_path in script
        assert "timeout" in script and "destroy" in script

        # 1. Good response -> exit 0 even when hostile HTTP_PROXY is set in env.
        good_status, good_body = good_payloads[spec.name]

        def _make_good_handler(
            expected_path: str = spec.expected_health_path,
            status_code: int = good_status,
            body_text: str = good_body,
        ) -> type[BaseHTTPRequestHandler]:
            class Handler(BaseHTTPRequestHandler):
                def do_GET(self) -> None:
                    code = status_code if self.path == expected_path else 404
                    payload = body_text.encode("utf-8")
                    self.send_response(code)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)

                def log_message(self, format: str, *args: object) -> None:
                    return

            return Handler

        server, port, _thread = _start_fixture_http_server(_make_good_handler)
        try:
            probe_env = dict(os.environ)
            probe_env.update(
                {
                    "PORT": str(port),
                    "HTTP_PROXY": "http://127.0.0.1:1",
                    "http_proxy": "http://127.0.0.1:1",
                }
            )
            proc = subprocess.run(
                [node_bin, "-e", script],
                env=probe_env,
                capture_output=True,
                text=True,
                timeout=10.0,
            )
            assert (
                proc.returncode == 0
            ), f"{spec.name} healthy probe failed: {proc.stderr}"
        finally:
            server.shutdown()
            server.server_close()

        # 2. Bad response -> exit non-zero.
        bad_status, bad_body = bad_payloads[spec.name]

        def _make_bad_handler(
            status_code: int = bad_status,
            body_text: str = bad_body,
        ) -> type[BaseHTTPRequestHandler]:
            class Handler(BaseHTTPRequestHandler):
                def do_GET(self) -> None:
                    payload = body_text.encode("utf-8")
                    self.send_response(status_code)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)

                def log_message(self, format: str, *args: object) -> None:
                    return

            return Handler

        bad_server, bad_port, _bad_thread = _start_fixture_http_server(
            _make_bad_handler
        )
        try:
            bad_env = dict(os.environ)
            bad_env["PORT"] = str(bad_port)
            bad_proc = subprocess.run(
                [node_bin, "-e", script],
                env=bad_env,
                capture_output=True,
                text=True,
                timeout=10.0,
            )
            assert (
                bad_proc.returncode != 0
            ), f"{spec.name} unhealthy probe unexpectedly passed"
        finally:
            bad_server.shutdown()
            bad_server.server_close()

        # 3. Stalled TCP listener (accepts connection, never sends bytes) -> timeout destroys socket & exits non-zero.
        stall_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        stall_sock.bind(("127.0.0.1", 0))
        stall_sock.listen(1)
        stall_port = stall_sock.getsockname()[1]
        accepted: list[socket.socket] = []

        def _accept_and_hold() -> None:
            try:
                conn, _ = stall_sock.accept()
                accepted.append(conn)
            except OSError:
                return

        holder = threading.Thread(target=_accept_and_hold, daemon=True)
        holder.start()
        try:
            stall_env = dict(os.environ)
            stall_env["PORT"] = str(stall_port)
            stall_proc = subprocess.run(
                [node_bin, "-e", script],
                env=stall_env,
                capture_output=True,
                text=True,
                timeout=8.0,
            )
            assert (
                stall_proc.returncode != 0
            ), f"{spec.name} stalled probe must exit non-zero"
        finally:
            for conn in accepted:
                conn.close()
            stall_sock.close()


def test_t05_dockerignore_deny_by_default_allowlists_and_reexclusions() -> None:
    expected_included: dict[str, tuple[str, ...]] = {
        "auth": (
            "shared/nodejs/package.json",
            "services/auth/package.json",
            "services/auth/package-lock.json",
            "services/auth/src/index.js",
            "services/auth/src/routes/health.routes.js",
        ),
        "scada-gate-control": (
            "package.json",
            "package-lock.json",
            "tsconfig.json",
            "src/index.ts",
            "src/config.ts",
            "src/api/server.ts",
        ),
        "scada-gate-control-web": (
            "package.json",
            "package-lock.json",
            "next.config.ts",
            "postcss.config.mjs",
            "tsconfig.json",
            "public/globe.svg",
            "src/app/layout.tsx",
            "src/app/login/page.tsx",
            "src/lib/scada-proxy.ts",
        ),
    }

    expected_excluded: dict[str, tuple[str, ...]] = {
        "auth": (
            "services/auth/src_typescript_backup/index.ts",
            "services/auth/typescript_config_backup/tsconfig.json",
            "services/auth/tests/token-signer.test.js",
            "services/auth/src/index.d.ts",
            "services/auth/src/index.js.map",
            "shared/nodejs/src/utils/cache.spec.ts",
            "services/auth/.env",
            "services/auth/.env.production",
            "services/auth/src/server.key",
            "services/auth/src/ca.pem",
            "services/auth/node_modules/express/index.js",
            "services/canal-control-api/src/canal_control_api/main.py",
        ),
        "scada-gate-control": (
            "src/domain/__fixtures__/approved-field-artifact.example.json",
            "src/config.spec.ts",
            "src/api/server.spec.ts",
            "src/api/test-helpers.test-helpers.ts",
            ".env",
            ".env.local",
            "src/tls/client.key",
            "src/tls/ca.crt",
            "node_modules/express/index.js",
            "dist/index.js",
            "ecosystem.config.js",
            "README.md",
        ),
        "scada-gate-control-web": (
            "src/app/page.test.tsx",
            "src/lib/scada-proxy.test.ts",
            "vitest.config.ts",
            "vitest.setup.ts",
            "eslint.config.mjs",
            "next-env.d.ts",
            ".env",
            ".env.production",
            "src/tls/server.pem",
            "node_modules/next/package.json",
            ".next/BUILD_ID",
            "README.md",
        ),
    }

    for spec in SERVICE_SPECS:
        assert spec.dockerignore.is_file(), f"missing dockerignore: {spec.dockerignore}"
        rules = [
            line.strip()
            for line in spec.dockerignore.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        assert (
            rules and rules[0] == "*"
        ), f"{spec.name}: {spec.dockerignore.name} must start with deny-all '*'"

        for rel in expected_included[spec.name]:
            real_file = spec.build_context / rel
            assert (
                real_file.is_file()
            ), f"{spec.name}: required build asset missing on disk: {rel}"
            assert not _is_ignored(
                rel, rules
            ), f"{spec.name}: required build asset was ignored: {rel}"

        for sentinel in expected_excluded[spec.name]:
            assert _is_ignored(
                sentinel, rules
            ), f"{spec.name}: forbidden/non-runtime sentinel was NOT ignored: {sentinel}"

    # Verify BuildKit glob semantics directly: single `*` does not cross `/`, while `**/` and `**/dir/**` do.
    assert _is_ignored("src/tls/client.key", ["*", "!src/**", "*.key"]) is False
    assert _is_ignored("src/tls/client.key", ["*", "!src/**", "**/*.key"]) is True
    assert (
        _is_ignored(
            "src/domain/__fixtures__/a.json", ["*", "!src/**", "**/__fixtures__/**"]
        )
        is True
    )


def test_t06_protected_lockfiles_and_service_manifest_contracts() -> None:
    hygiene = _load_python_module("w3_s1a_repo_hygiene_t06", HYGIENE_MANIFEST_PATH)

    for rel_path in PROTECTED_SERVICE_MANIFESTS:
        assert (REPO_ROOT / rel_path).is_file(), f"missing service manifest: {rel_path}"

    # Verify all 3 lockfiles remain valid v3+ npm lockfiles and registered in PROTECTED_LOCKFILES.
    for lock_rel in (
        "services/auth/package-lock.json",
        "services/scada-gate-control/package-lock.json",
        "services/scada-gate-control-web/package-lock.json",
    ):
        assert (
            lock_rel in hygiene.PROTECTED_LOCKFILES
        ), f"{lock_rel} must remain listed in PROTECTED_LOCKFILES"
        lock_data = json.loads((REPO_ROOT / lock_rel).read_text(encoding="utf-8"))
        assert (
            lock_data.get("lockfileVersion", 0) >= 3
        ), f"unexpected lockfileVersion in {lock_rel}"

    # Durable entrypoint and dependency contracts assumed by the 3 Dockerfiles.
    auth_pkg = json.loads(
        (REPO_ROOT / "services/auth/package.json").read_text(encoding="utf-8")
    )
    assert auth_pkg.get("main") == "src/index.js"
    assert (
        auth_pkg.get("dependencies", {}).get("@munbon/shared")
        == "file:../../shared/nodejs"
    )
    shared_pkg = json.loads(
        (REPO_ROOT / "shared/nodejs/package.json").read_text(encoding="utf-8")
    )
    assert shared_pkg.get("name") == "@munbon/shared"

    scada_pkg = json.loads(
        (REPO_ROOT / "services/scada-gate-control/package.json").read_text(
            encoding="utf-8"
        )
    )
    assert scada_pkg.get("main") == "dist/index.js"
    assert scada_pkg.get("scripts", {}).get("build") == "tsc"

    web_pkg = json.loads(
        (REPO_ROOT / "services/scada-gate-control-web/package.json").read_text(
            encoding="utf-8"
        )
    )
    assert str(web_pkg.get("dependencies", {}).get("next", "")).startswith("16.")
    assert "typescript" in web_pkg.get("devDependencies", {})


def test_t07_secret_scanner_and_repo_hygiene_self_check_on_slice_files() -> None:
    scanner = _load_python_module("w3_s1a_secret_scanner", SCANNER_PATH)
    hygiene = _load_python_module("w3_s1a_repo_hygiene", HYGIENE_MANIFEST_PATH)

    head_ref = subprocess.check_output(
        ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], text=True
    ).strip()
    policy = scanner._load_policy(REPO_ROOT, head_ref, object_id_length=40)

    slice_paths: list[Path] = [Path(__file__).resolve()]
    for spec in SERVICE_SPECS:
        assert spec.dockerfile.is_file(), f"missing Dockerfile: {spec.dockerfile}"
        assert spec.dockerignore.is_file(), f"missing dockerignore: {spec.dockerignore}"
        slice_paths.extend([spec.dockerfile, spec.dockerignore])
    if CODING_LOG_PATH.is_file():
        slice_paths.append(CODING_LOG_PATH)

    blocked: list[str] = []
    for path in slice_paths:
        rel = path.relative_to(REPO_ROOT).as_posix()
        for finding in scanner._classify_blob(
            rel, path.read_bytes(), policy, frozenset()
        ):
            if finding.status == "blocked":
                blocked.append(f"{rel}:{finding.rule}")
    assert blocked == [], f"blocked secret-scan findings in W3-S1a slice: {blocked}"

    # Verify all 3 Dockerfiles are clean under W1-S1a/b/c forbidden fragment rules.
    forbidden = (
        *hygiene.S1A_FORBIDDEN_FRAGMENTS,
        *hygiene.S1B_FORBIDDEN_FRAGMENTS,
        *hygiene.S1C_FORBIDDEN_FRAGMENTS,
    )
    purged_hits: list[str] = []
    for spec in SERVICE_SPECS:
        rel = spec.dockerfile.relative_to(REPO_ROOT).as_posix()
        assert hygiene._is_live_code_path(
            rel
        ), f"{rel} should be classified as live code"
        for line_no, raw in enumerate(
            spec.dockerfile.read_text("utf-8").splitlines(), start=1
        ):
            stripped = hygiene._strip_comment(raw, spec.dockerfile)
            for fragment in forbidden:
                if fragment in stripped:
                    purged_hits.append(f"{rel}:{line_no}:{fragment}")
    assert purged_hits == [], f"forbidden fragments in Dockerfiles: {purged_hits}"


def test_t08_live_smoke_harness_local_docker_guard_and_fail_closed_cleanup() -> None:
    import pytest

    # 1. Rejects remote DOCKER_HOST (ssh://, tcp://, unix://host/...) and non-local DOCKER_CONTEXT.
    for remote in (
        "ssh://operator@host.invalid",
        "tcp://127.0.0.1:2375",
        "unix://remote-host/var/run/docker.sock",
    ):
        with pytest.raises(RuntimeError, match="Refusing remote DOCKER_HOST"):
            _assert_local_docker_host({"DOCKER_HOST": remote})
    with pytest.raises(RuntimeError, match="Refusing non-local DOCKER_CONTEXT"):
        _assert_local_docker_host({"DOCKER_CONTEXT": "remote-prod"})
    _assert_local_docker_host({})
    _assert_local_docker_host({"DOCKER_HOST": "unix:///var/run/docker.sock"})
    _assert_local_docker_host({"DOCKER_CONTEXT": "orbstack"})

    # 2. Mid-run failure still removes all started containers and built ephemeral images
    #    without `-f` on `docker image rm`, and never places secret values in argv.
    calls: list[list[str]] = []
    iid_counter = 0

    def fake_runner(
        argv: Sequence[str],
        *,
        cwd: str,
        env: dict[str, str],
        capture_output: bool,
        text: bool,
        timeout: float,
    ) -> subprocess.CompletedProcess[str]:
        nonlocal iid_counter
        cmd = list(argv)
        calls.append(cmd)
        assert cwd == str(REPO_ROOT)
        assert capture_output is True and text is True and timeout > 0

        # Ensure every docker run `-e` flag passes a bare KEY name, never `-e KEY=value`.
        if cmd[:2] == ["docker", "run"]:
            image_pos = next(
                (
                    i
                    for i, tok in enumerate(cmd[2:], start=2)
                    if tok.startswith("sha256:")
                ),
                len(cmd),
            )
            for idx, flag in enumerate(cmd[:image_pos]):
                if flag == "-e" and idx + 1 < image_pos:
                    env_arg = cmd[idx + 1]
                    assert (
                        "=" not in env_arg
                    ), f"inline env value leaked into CLI argv: {env_arg}"

        if cmd[:2] == ["docker", "build"]:
            assert "--platform" in cmd and "linux/amd64" in cmd
            iid_idx = cmd.index("--iidfile") + 1
            iid_counter += 1
            fake_iid = f"sha256:{str(iid_counter) * 64}"
            Path(cmd[iid_idx]).write_text(fake_iid + "\n", encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        if cmd[:3] == ["docker", "image", "inspect"]:
            meta = [
                {
                    "Os": "linux",
                    "Architecture": "amd64",
                    "Config": {
                        "User": EXPECTED_USER_SPEC,
                        "Env": [
                            "NODE_ENV=production",
                            "HOME=/tmp",
                            "SCADA_WEB_ALLOW_OPERATOR_COMMANDS=false",
                        ],
                    },
                }
            ]
            return subprocess.CompletedProcess(cmd, 0, json.dumps(meta), "")

        if cmd[:2] == ["docker", "run"] and "-d" in cmd:
            return subprocess.CompletedProcess(cmd, 0, "cid-scada-smoke\n", "")

        if cmd[:2] == ["docker", "run"] and "node" in cmd and "-e" in cmd:
            return subprocess.CompletedProcess(
                cmd, 0, '{"uid":10001,"gid":10001,"baked":0}\n', ""
            )

        if cmd[:2] == ["docker", "run"]:
            if "JWT_SECRET" in cmd and "DATABASE_URL" in cmd:
                return subprocess.CompletedProcess(
                    cmd, 1, "", "Database connection failed"
                )
            if "MODBUS_HOST" in cmd:
                return subprocess.CompletedProcess(
                    cmd, 1, "", "DATABASE_URL is required for durable audit"
                )
            # First empty-env call for auth vs scada.
            if cmd[-1].endswith("1" * 64):
                return subprocess.CompletedProcess(
                    cmd, 1, "", 'Config validation error: "DATABASE_URL" is required'
                )
            return subprocess.CompletedProcess(
                cmd, 1, "", "Missing required environment variable: MODBUS_HOST"
            )

        if cmd[:2] == ["docker", "exec"]:
            # Fail on the second exec (after healthcheck succeeds) to verify cleanup on error.
            exec_calls = [c for c in calls if c[:2] == ["docker", "exec"]]
            if len(exec_calls) == 1:
                return subprocess.CompletedProcess(cmd, 0, "", "")
            return subprocess.CompletedProcess(
                cmd, 22, "", "forced mid-run smoke failure"
            )

        if cmd[:2] == ["docker", "rm"]:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=30.0)

        if cmd[:3] == ["docker", "image", "rm"]:
            assert "-f" not in cmd, "docker image rm must not use -f"
            return subprocess.CompletedProcess(cmd, 0, "", "")

        raise AssertionError(f"Unexpected docker command in test: {cmd}")

    with pytest.raises(RuntimeError, match="forced mid-run smoke failure") as exc_info:
        run_live_docker_smoke(
            env={"PATH": os.environ.get("PATH", "")}, runner=fake_runner
        )
    assert "container rm raised (cid-scada-smoke)" in str(exc_info.value)

    rm_containers = [c for c in calls if c[:3] == ["docker", "rm", "-f"]]
    rm_images = [c for c in calls if c[:3] == ["docker", "image", "rm"]]
    assert rm_containers == [["docker", "rm", "-f", "cid-scada-smoke"]]
    assert len(rm_images) == 3
    assert [c[3] for c in rm_images] == [
        f"sha256:{'3' * 64}",
        f"sha256:{'2' * 64}",
        f"sha256:{'1' * 64}",
    ]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="W3-S1a live linux/amd64 Docker smoke runner"
    )
    parser.add_argument(
        "--live-docker-smoke",
        action="store_true",
        help="Build all 3 linux/amd64 images on local Docker/OrbStack, run air-gapped smoke checks, and clean up.",
    )
    args = parser.parse_args(argv)
    if not args.live_docker_smoke:
        parser.error("Pass --live-docker-smoke to run the real Docker smoke harness")
    images = run_live_docker_smoke()
    print(json.dumps({"status": "ok", "verified_and_cleaned_images": images}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
