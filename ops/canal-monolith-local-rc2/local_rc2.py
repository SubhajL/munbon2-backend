#!/usr/bin/env python3
"""Disposable LOCAL-RC-2 harness for the Munbon Canal Modular Monolith (W2-S2b).

Stdlib-only Python 3.11+ CLI that bootstraps ephemeral TLS certs (with ca.key kept
outside DB mounts) and a mode-0600 env file OUTSIDE the git repository, drives the
pinned linux/amd64 Compose matrix with isolated ambient env and per-run Compose
project identity, verifies idempotent migrations, PGSSLROOTCERT TLS enforcement,
exact Prometheus metrics, positive/negative RBAC, Redis DB 4 revocation isolation,
container memory + Linux process VmRSS, and DB connection ceilings, then performs
fail-closed teardown.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import http.client
import json
import os
import platform
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

OPS_DIR = Path(__file__).resolve().parent
REPO_ROOT = OPS_DIR.parents[1]
PROJECT_PREFIX = "munbon-canal-local-rc2-"
OWNER_MARKER_NAME = ".rc2-owner"

POOL_CEILINGS: dict[str, int] = {
    "gce-4gb": 24,
    "gce-8gb": 44,
}
PROFILE_FILES: dict[str, str] = {
    "gce-4gb": "docker-compose.gce-4gb.yml",
    "gce-8gb": "docker-compose.gce-8gb.yml",
}
PROFILE_MEM_MIB: dict[str, float] = {
    "gce-4gb": 1536.0,
    "gce-8gb": 3072.0,
}
EXPECTED_MIGRATION_COUNTS: dict[str, int] = {
    "ros_gis": 4,
    "bff": 4,
    "flow": 3,
    "scheduler": 13,
}
_REQUIRED_INFO_METRICS = (
    "canal_control_api_info",
    "bff_water_planning_service_info",
    "ros_gis_integration_service_info",
    "flow_monitoring_service_info",
)
_SCRAPE_ERROR_DOMAINS = ("host", "flow", "ros_gis", "bff", "scheduler")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})
_ALLOWED_AMBIENT_ENV_KEYS = ("PATH", "HOME", "DOCKER_CONFIG", "TMPDIR", "TERM")
_PROJECT_NAME_RE = re.compile(r"^munbon-canal-local-rc2-[0-9a-f]{12}$")
_TIMESCALE_PINNED_REF = (
    "timescale/timescaledb-ha:pg15"
    "@sha256:3a447f43528da6f6126d303041a28e2fd438b0f82c0c08053a259cfa9ea9c1b9"
)
_REDIS_PINNED_REF = (
    "redis:7-alpine"
    "@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe"
)
_SAMPLE_LINE_RE = re.compile(
    r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{([^}]*)\})?\s+"
    r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?|[+-]?Inf|NaN)(?:\s+\d+)?$"
)
_LABEL_PAIR_RE = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:\\.|[^"\\])*)"')
_STATUS_LINE_RE = re.compile(r"^(ros_gis|bff|flow|scheduler):\s+(\d+)\s+applied$")
_IMAGE_ID_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_CONTAINER_ID_RE = re.compile(r"^[0-9a-f]{12,64}$")


def _inspect_image_id(
    image_ref: str,
    *,
    docker_env: dict[str, str],
    operation: str,
) -> str:
    """Resolve and validate an immutable sha256 image ID for image_ref."""
    img_id = _run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", image_ref],
        check=True,
        env=docker_env,
        operation=operation,
    ).stdout.strip()
    if _IMAGE_ID_RE.fullmatch(img_id) is None:
        raise RuntimeError(f"invalid image id returned during {operation}")
    return img_id


def _inspect_ephemeral_image_id(
    expected_img: str,
    *,
    docker_env: dict[str, str],
    operation: str,
) -> str | None:
    """Return sole full image ID if present, None if absent; fail closed on malformed/ambiguous output or Docker errors."""
    out = _run(
        ["docker", "images", "-q", "--no-trunc", expected_img],
        check=True,
        env=docker_env,
        operation=operation,
    ).stdout.strip()
    if not out:
        return None
    unique_ids = sorted({ln.strip() for ln in out.splitlines() if ln.strip()})
    if len(unique_ids) != 1 or _IMAGE_ID_RE.fullmatch(unique_ids[0]) is None:
        raise RuntimeError(f"malformed or ambiguous image listing during {operation}")
    return unique_ids[0]


def _inspect_container_image_id(
    container_ref: str,
    *,
    docker_env: dict[str, str],
    operation: str,
) -> str:
    """Resolve and validate the immutable sha256 image ID on a container."""
    img_id = _run(
        ["docker", "container", "inspect", "--format", "{{.Image}}", container_ref],
        check=True,
        env=docker_env,
        operation=operation,
    ).stdout.strip()
    if _IMAGE_ID_RE.fullmatch(img_id) is None:
        raise RuntimeError(f"invalid image id on container during {operation}")
    return img_id


def _remove_container_checked(
    container_ref: str,
    *,
    docker_env: dict[str, str],
    redact_values: tuple[str, ...] = (),
    operation: str,
) -> None:
    """Force-remove a temporary container by immutable ID, confirming absence via checked query."""
    if _CONTAINER_ID_RE.fullmatch(container_ref) is None:
        raise RuntimeError(f"invalid container id during {operation}")
    res = _run(
        ["docker", "rm", "-f", container_ref],
        check=False,
        env=docker_env,
        redact_values=redact_values,
        operation=operation,
    )
    if res.returncode == 0:
        return
    remaining = _run(
        ["docker", "ps", "-aq", "--no-trunc", "--filter", f"id={container_ref}"],
        check=True,
        env=docker_env,
        redact_values=redact_values,
        operation=f"{operation} verify absent",
    ).stdout.strip()
    if remaining:
        raise RuntimeError(f"{operation} failed (rc={res.returncode})")


def _warn_best_effort(message: str) -> None:
    """Emit a diagnostic warning to stderr without overriding an active exception."""
    try:
        sys.stderr.write(message)
        sys.stderr.flush()
    except Exception:
        pass


def _verify_api_container_image(
    state_dir: Path,
    profile: str,
    project_name: str,
    env: dict[str, str],
    redact_values: tuple[str, ...],
    *,
    docker_env: dict[str, str],
    expected_image_id: str | None = None,
    expected_container_id: str | None = None,
) -> tuple[str, str]:
    """Confirm the running canal-control-api container matches ID, tag, and expected image ID."""
    cids = [
        ln.strip()
        for ln in _run(
            _compose_cmd(state_dir, profile, project_name, "ps", "-q", "canal-control-api"),
            env=env,
            redact_values=redact_values,
            operation="compose ps canal-control-api",
        ).stdout.splitlines()
        if ln.strip()
    ]
    if len(set(cids)) != 1:
        raise RuntimeError("expected exactly one running canal-control-api container")
    cid = cids[0]
    if _CONTAINER_ID_RE.fullmatch(cid) is None:
        raise RuntimeError("invalid container id for running canal-control-api container")
    if expected_container_id is not None and cid != expected_container_id:
        raise RuntimeError("running canal-control-api container was replaced during verification")
    container_img_id = _run(
        ["docker", "container", "inspect", "--format", "{{.Image}}", cid],
        check=True,
        env=docker_env,
        operation="inspect canal-control-api container image",
    ).stdout.strip()
    if _IMAGE_ID_RE.fullmatch(container_img_id) is None:
        raise RuntimeError("invalid image id on running canal-control-api container")
    tag_img_id = _inspect_image_id(
        _expected_image_tag(project_name),
        docker_env=docker_env,
        operation="verify canal-control-api tag image id",
    )
    if container_img_id != tag_img_id:
        raise RuntimeError("running canal-control-api container image id does not match tag")
    if expected_image_id is not None and container_img_id != expected_image_id:
        raise RuntimeError("running canal-control-api container image id does not match built image")
    return cid, container_img_id


@contextmanager
def _private_umask() -> Iterator[None]:
    prev = os.umask(0o077)
    try:
        yield
    finally:
        os.umask(prev)


def _assert_not_symlink(path: Path, label: str) -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing symlink for {label}")


def _ensure_outside_repo(state_dir: Path) -> Path:
    raw = state_dir.expanduser()
    _assert_not_symlink(raw, "state directory")
    resolved = raw.resolve()
    repo_resolved = REPO_ROOT.resolve()
    if resolved == repo_resolved or repo_resolved in resolved.parents:
        raise ValueError("LOCAL-RC-2 state directory must be outside the repository")
    return resolved


def _write_exclusive_mode_600(path: Path, content: str) -> None:
    _assert_not_symlink(path, path.name)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    with _private_umask():
        fd = os.open(path, flags, 0o600)
        wrapped = False
        try:
            os.fchmod(fd, 0o600)
            fh = os.fdopen(fd, "w", encoding="utf-8")
            wrapped = True
            with fh:
                fh.write(content)
        except Exception:
            if not wrapped:
                os.close(fd)
            raise


def _generate_tls_bundle(ca_dir: Path, tls_dir: Path) -> None:
    """Create ca.key inside ca_dir (never mounted into DBs) and server bundle in tls_dir."""
    _assert_not_symlink(ca_dir, "CA directory")
    _assert_not_symlink(tls_dir, "TLS directory")
    with _private_umask():
        ca_dir.mkdir(mode=0o700, parents=False, exist_ok=False)
        tls_dir.mkdir(mode=0o700, parents=False, exist_ok=False)
        os.chmod(ca_dir, 0o700)
        os.chmod(tls_dir, 0o700)

    ca_key = ca_dir / "ca.key"
    ca_crt = tls_dir / "ca.crt"
    ca_srl = ca_dir / "ca.srl"
    srv_key = tls_dir / "server.key"
    srv_csr = ca_dir / "server.csr"
    srv_crt = tls_dir / "server.crt"
    ext_file = ca_dir / "san.cnf"

    _write_exclusive_mode_600(
        ext_file,
        "[req]\n"
        "distinguished_name=dn\n"
        "[dn]\n"
        "[v3_ext]\n"
        "basicConstraints=CA:FALSE\n"
        "keyUsage=digitalSignature,keyEncipherment\n"
        "extendedKeyUsage=serverAuth\n"
        "subjectAltName=DNS:postgis,DNS:timescaledb,DNS:localhost,IP:127.0.0.1\n",
    )

    def _openssl(*args: str) -> None:
        with _private_umask():
            proc = subprocess.run(
                ["openssl", *args],
                capture_output=True,
                text=True,
                check=False,
            )
        if proc.returncode != 0:
            raise RuntimeError(f"openssl failed (rc={proc.returncode})")

    try:
        _openssl("genrsa", "-out", str(ca_key), "2048")
        os.chmod(ca_key, 0o600)
        _openssl(
            "req",
            "-x509",
            "-new",
            "-nodes",
            "-key",
            str(ca_key),
            "-sha256",
            "-days",
            "2",
            "-subj",
            "/CN=munbon-local-rc2-ca",
            "-out",
            str(ca_crt),
        )
        os.chmod(ca_crt, 0o644)

        _openssl("genrsa", "-out", str(srv_key), "2048")
        os.chmod(srv_key, 0o600)
        _openssl(
            "req",
            "-new",
            "-key",
            str(srv_key),
            "-subj",
            "/CN=postgis",
            "-out",
            str(srv_csr),
        )
        _openssl(
            "x509",
            "-req",
            "-in",
            str(srv_csr),
            "-CA",
            str(ca_crt),
            "-CAkey",
            str(ca_key),
            "-CAserial",
            str(ca_srl),
            "-CAcreateserial",
            "-out",
            str(srv_crt),
            "-days",
            "2",
            "-sha256",
            "-extfile",
            str(ext_file),
            "-extensions",
            "v3_ext",
        )
        os.chmod(srv_crt, 0o644)
    finally:
        for leftover in (srv_csr, ext_file, ca_srl):
            leftover.unlink(missing_ok=True)


def _strong_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def bootstrap_state(
    state_dir: Path,
    *,
    profile: str = "gce-4gb",
    host_port: int = 18000,
) -> dict[str, Any]:
    """Generate ephemeral TLS certs and a mode-0600 Compose .env outside the repo."""
    if profile not in PROFILE_FILES:
        raise ValueError(f"Unsupported profile: {profile!r}")
    if not (1024 <= host_port <= 65535):
        raise ValueError(f"Invalid host port: {host_port}")

    target_dir = _ensure_outside_repo(state_dir)
    if target_dir.exists():
        if not target_dir.is_dir():
            raise ValueError("LOCAL-RC-2 state path is not a directory")
        if any(target_dir.iterdir()):
            raise ValueError("LOCAL-RC-2 state directory must be empty before bootstrap")
    else:
        with _private_umask():
            target_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
    os.chmod(target_dir, 0o700)

    ca_dir = target_dir / "ca"
    tls_dir = target_dir / "tls"
    _generate_tls_bundle(ca_dir, tls_dir)

    project_name = PROJECT_PREFIX + secrets.token_hex(6)
    image_tag = f"munbon-canal-control-api:{project_name}"
    pg_user = "munbon_rc2"
    pg_db = "munbon_canal_rc2"
    pg_cred = _strong_token(24)
    ts_user = "munbon_ts_rc2"
    ts_db = "munbon_flow_ts_rc2"
    ts_cred = _strong_token(24)
    redis_cred = _strong_token(24)
    jwt_key = _strong_token(40)
    internal_tok = _strong_token(32)

    if any(ch.isspace() for ch in redis_cred):
        raise ValueError("Generated Redis credential contains invalid whitespace")

    pg_prefix = "postgresql" + "://"
    redis_prefix = "redis" + "://"
    pg_url = f"{pg_prefix}{pg_user}:{pg_cred}@postgis:5432/{pg_db}?sslmode=verify-full"
    ts_url = f"{pg_prefix}{ts_user}:{ts_cred}@timescaledb:5432/{ts_db}?sslmode=verify-full"
    redis_base = f"{redis_prefix}:{redis_cred}@redis:6379/0"

    env_entries: list[tuple[str, str]] = [
        ("COMPOSE_PROJECT_NAME", project_name),
        ("CANAL_IMAGE", image_tag),
        ("ENVIRONMENT", "production"),
        ("LOG_LEVEL", "INFO"),
        ("POOL_PROFILE", profile),
        ("CANAL_HOST_PORT", str(host_port)),
        ("POSTGRES_USER", pg_user),
        ("POSTGRES_" + "PASSWORD", pg_cred),
        ("POSTGRES_DB", pg_db),
        ("POSTGRES_URL", pg_url),
        ("TIMESCALE_USER", ts_user),
        ("TIMESCALE_" + "PASSWORD", ts_cred),
        ("TIMESCALE_DB", ts_db),
        ("TIMESCALE_URL", ts_url),
        ("REDIS_" + "PASSWORD", redis_cred),
        ("REDIS_BASE_URL", redis_base),
        ("PGSSLROOTCERT", "/run/secrets/pg-ca.crt"),
        ("CANAL_PG_CA_CERT_HOST_PATH", str(tls_dir / "ca.crt")),
        ("LOCAL_RC2_TLS_DIR", str(tls_dir)),
        ("CORS_ORIGINS", "https://ops.example.invalid"),
        ("JWT_SECRET_KEY", jwt_key),
        ("JWT_ISSUER", "munbon-auth-rc2"),
        ("JWT_AUDIENCE", "munbon-canal-rc2"),
        ("JWT_CLAIM_POLICY_MODE", "strict"),
        ("FLOW_MONITORING_INTERNAL_" + "TOKEN", internal_tok),
    ]
    env_file = target_dir / ".env"
    _write_exclusive_mode_600(env_file, "\n".join(f"{k}={v}" for k, v in env_entries) + "\n")
    _write_exclusive_mode_600(target_dir / OWNER_MARKER_NAME, project_name + "\n")
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600

    return {
        "state_dir": str(target_dir),
        "env_file": str(env_file),
        "project_name": project_name,
        "image_tag": image_tag,
        "profile": profile,
        "host_port": host_port,
        "tls_enabled": True,
        "sslmode": "verify-full",
    }


def _read_env_file(env_file: Path) -> dict[str, str]:
    _assert_not_symlink(env_file, ".env")
    values: dict[str, str] = {}
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        values[key] = val
    return values


def _verify_owner_and_project(state_dir: Path) -> tuple[str, dict[str, str]]:
    env_vals = _read_env_file(state_dir / ".env")
    marker = state_dir / OWNER_MARKER_NAME
    _assert_not_symlink(marker, OWNER_MARKER_NAME)
    owner_project = marker.read_text(encoding="utf-8").strip()
    project_name = env_vals.get("COMPOSE_PROJECT_NAME", "")
    if not _PROJECT_NAME_RE.fullmatch(project_name) or owner_project != project_name:
        raise ValueError("LOCAL-RC-2 ownership marker does not match COMPOSE_PROJECT_NAME")
    return project_name, env_vals


def _expected_image_tag(project_name: str) -> str:
    return f"munbon-canal-control-api:{project_name}"


def _validate_local_docker_host(raw_host: str) -> str:
    host = raw_host.strip()
    if not host:
        raise ValueError("Empty DOCKER_HOST is not allowed")
    parsed = urllib.parse.urlsplit(host)
    scheme = parsed.scheme.lower()
    if scheme == "unix":
        if parsed.netloc != "" or not parsed.path:
            raise ValueError("unix:// DOCKER_HOST must have empty netloc and non-empty path")
        return host
    if scheme == "tcp" and (parsed.hostname or "").lower() in _LOOPBACK_HOSTS:
        return host
    raise ValueError(f"Refusing non-local DOCKER_HOST scheme/host: {scheme or 'unknown'}")


def _docker_base_env() -> dict[str, str]:
    """Resolve and validate a single local-only Docker endpoint (R2-H1)."""
    env: dict[str, str] = {}
    for key in _ALLOWED_AMBIENT_ENV_KEYS:
        if key in os.environ:
            env[key] = os.environ[key]

    raw_host = os.environ.get("DOCKER_HOST", "").strip()
    if raw_host:
        env["DOCKER_HOST"] = _validate_local_docker_host(raw_host)
        return env

    # DOCKER_HOST unset: inspect active DOCKER_CONTEXT (or currentContext) and pin its validated Host.
    inspect_env = dict(env)
    docker_ctx = os.environ.get("DOCKER_CONTEXT", "").strip()
    if docker_ctx:
        inspect_env["DOCKER_CONTEXT"] = docker_ctx
    proc = subprocess.run(
        ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
        capture_output=True,
        text=True,
        check=False,
        env=inspect_env,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RuntimeError(f"failed to resolve active Docker context endpoint (rc={proc.returncode})")
    env["DOCKER_HOST"] = _validate_local_docker_host(proc.stdout.strip())
    return env


def _detect_local_db_platform(docker_env: dict[str, str]) -> str:
    machine = platform.machine().lower()
    if machine not in {"arm64", "aarch64"}:
        return "linux/amd64"
    for ref in (_TIMESCALE_PINNED_REF, _REDIS_PINNED_REF):
        proc = subprocess.run(
            ["docker", "image", "inspect", ref, "--format", "{{.Architecture}}"],
            capture_output=True,
            text=True,
            check=False,
            env=docker_env,
        )
        if proc.returncode != 0 or proc.stdout.strip() != "arm64":
            return "linux/amd64"
    return "linux/arm64"


def _compose_env(
    state_dir: Path,
    *,
    docker_env: dict[str, str] | None = None,
    extra: dict[str, str] | None = None,
    db_platform: str | None = None,
) -> dict[str, str]:
    """Build a minimal subprocess env so ambient shell vars or .env cannot override Docker endpoint."""
    env = dict(_docker_base_env() if docker_env is None else docker_env)
    env_vals = _read_env_file(state_dir / ".env")
    for key in env_vals:
        if key.upper().startswith("DOCKER_"):
            raise ValueError("LOCAL-RC-2 .env must not override DOCKER_* transport settings")
    env.update(env_vals)
    if db_platform:
        env["LOCAL_RC2_DB_PLATFORM"] = db_platform
    if extra:
        env.update(extra)
    return env


def _secret_values_from_env(env_vals: dict[str, str]) -> tuple[str, ...]:
    keys = (
        "POSTGRES_" + "PASSWORD",
        "TIMESCALE_" + "PASSWORD",
        "REDIS_" + "PASSWORD",
        "JWT_SECRET_KEY",
        "FLOW_MONITORING_INTERNAL_" + "TOKEN",
        "POSTGRES_URL",
        "TIMESCALE_URL",
        "REDIS_BASE_URL",
    )
    return tuple(v for k in keys if (v := env_vals.get(k, "")))


def _redact_text(text: str, redact_values: tuple[str, ...]) -> str:
    out = text
    for secret in redact_values:
        if secret:
            out = out.replace(secret, "[REDACTED]")
    return out


def _compose_cmd(state_dir: Path, profile: str, project_name: str, *args: str) -> list[str]:
    if profile not in PROFILE_FILES:
        raise ValueError(f"Unsupported profile: {profile!r}")
    if not _PROJECT_NAME_RE.fullmatch(project_name):
        raise ValueError("Invalid Compose project name")
    return [
        "docker",
        "compose",
        "-p",
        project_name,
        "-f",
        str(OPS_DIR / "docker-compose.yml"),
        "-f",
        str(OPS_DIR / PROFILE_FILES[profile]),
        "-f",
        str(OPS_DIR / "docker-compose.local-rc2.yml"),
        "--env-file",
        str(state_dir / ".env"),
        *args,
    ]


def _run(
    cmd: list[str],
    *,
    check: bool = True,
    env: dict[str, str] | None = None,
    redact_values: tuple[str, ...] = (),
    operation: str | None = None,
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False, env=env)
    if check and proc.returncode != 0:
        label = operation or " ".join(cmd[:3])
        stderr_hint = _redact_text(proc.stderr.strip(), redact_values)
        stderr_hint = stderr_hint.splitlines()[-1][:160] if stderr_hint else "no stderr"
        raise RuntimeError(f"command failed (rc={proc.returncode}): {label} ({stderr_hint})")
    return proc


def _validate_rendered_compose(state_dir: Path, profile: str, project_name: str, env: dict[str, str], env_vals: dict[str, str]) -> None:
    """Validate rendered Compose config matches generated disposable endpoints before mutation."""
    redactions = _secret_values_from_env(env_vals)
    proc = _run(
        _compose_cmd(state_dir, profile, project_name, "--profile", "migrate", "config", "--format", "json"),
        env=env,
        redact_values=redactions,
        operation="compose config validation",
    )
    rendered = json.loads(proc.stdout)
    services = rendered.get("services", {})
    app = services.get("canal-control-api", {})
    mig = services.get("canal-migrate", {})

    for name, svc in (("canal-control-api", app), ("canal-migrate", mig)):
        svc_env = svc.get("environment", {})
        for dsn_key, expected_host in (("POSTGRES_URL", "postgis"), ("TIMESCALE_URL", "timescaledb")):
            actual = svc_env.get(dsn_key, "")
            expected = env_vals[dsn_key]
            if actual != expected:
                raise RuntimeError(f"{name} rendered {dsn_key} mismatch")
            parsed = urllib.parse.urlsplit(actual)
            query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
            sslmodes = [v for k, v in query if k == "sslmode"]
            if parsed.hostname != expected_host or sslmodes != ["verify-full"]:
                raise RuntimeError(f"{name} rendered {dsn_key} violates verify-full/host contract")
        if svc_env.get("PGSSLROOTCERT") != "/run/secrets/pg-ca.crt":
            raise RuntimeError(f"{name} rendered PGSSLROOTCERT mismatch")

    if app.get("environment", {}).get("POOL_PROFILE") != profile:
        raise RuntimeError("rendered POOL_PROFILE mismatch")
    app_img = app.get("image")
    mig_img = mig.get("image")
    expected_img = _expected_image_tag(project_name)
    if env_vals.get("CANAL_IMAGE") != expected_img or app_img != expected_img or mig_img != expected_img:
        raise RuntimeError("canal-control-api and canal-migrate must share the exact project-specific image reference")
    expected_mem_bytes = int(PROFILE_MEM_MIB[profile] * 1024 * 1024)
    if int(app.get("mem_limit", 0)) != expected_mem_bytes:
        raise RuntimeError(f"rendered mem_limit mismatch for {profile}")


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        raise RuntimeError(f"unexpected HTTP redirect ({code}) rejected")


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _sign_hs256_jwt(payload: dict[str, Any], signing_key: str) -> str:
    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
    body = _b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header}.{body}".encode("ascii")
    sig = hmac.new(signing_key.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{header}.{body}.{_b64url(sig)}"


def _jti_identity_digest(jti: str, issuer: str) -> str:
    return hashlib.sha256((issuer + "\x00" + jti).encode("utf-8")).hexdigest()


def _http_request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 10.0,
) -> tuple[int, dict[str, str], str]:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "http" or parsed.hostname not in _LOOPBACK_HOSTS:
        raise ValueError("HTTP probe target must be loopback http://")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirectHandler())
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with opener.open(req, timeout=timeout) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, hdrs, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        with exc:
            hdrs = {k.lower(): v for k, v in exc.headers.items()}
            return exc.code, hdrs, exc.read().decode("utf-8", errors="replace")


def _parse_strict_labels(raw_labels: str) -> dict[str, str]:
    labels: dict[str, str] = {}
    pos = 0
    length = len(raw_labels)
    while pos < length:
        while pos < length and raw_labels[pos].isspace():
            pos += 1
        if pos == length:
            break
        match = _LABEL_PAIR_RE.match(raw_labels, pos)
        if not match:
            raise RuntimeError(f"malformed Prometheus label syntax: {raw_labels!r}")
        key, val = match.group(1), match.group(2)
        if key in labels:
            raise RuntimeError(f"duplicate Prometheus label key: {key}")
        labels[key] = val
        pos = match.end()
        while pos < length and raw_labels[pos].isspace():
            pos += 1
        if pos < length:
            if raw_labels[pos] != ",":
                raise RuntimeError(f"malformed Prometheus label separator: {raw_labels!r}")
            pos += 1
            while pos < length and raw_labels[pos].isspace():
                pos += 1
            # Prometheus text exposition permits a trailing comma before '}'.
    return labels


def _parse_prometheus_samples(text: str) -> list[tuple[str, dict[str, str], float]]:
    required_prefixes = (
        *_REQUIRED_INFO_METRICS,
        "scheduler_metrics_scrape_error",
        "canal_control_api_domain_metrics_scrape_error",
    )
    samples: list[tuple[str, dict[str, str], float]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = _SAMPLE_LINE_RE.fullmatch(line)
        if not match:
            for req in required_prefixes:
                if (
                    line == req
                    or line.startswith(req + "{")
                    or (line.startswith(req) and len(line) > len(req) and line[len(req)].isspace())
                ):
                    raise RuntimeError(f"malformed required Prometheus sample line: {req}")
            continue
        name, raw_labels, raw_val = match.groups()
        if raw_labels is None:
            labels: dict[str, str] = {}
        elif name in required_prefixes:
            labels = _parse_strict_labels(raw_labels)
        else:
            labels = {m.group(1): m.group(2) for m in _LABEL_PAIR_RE.finditer(raw_labels)}
        samples.append((name, labels, float(raw_val)))
    return samples


def _assert_metrics_exposition(metrics_text: str) -> None:
    samples = _parse_prometheus_samples(metrics_text)
    sample_names = {name for name, _, _ in samples}
    for metric_name in _REQUIRED_INFO_METRICS:
        if metric_name not in sample_names:
            raise RuntimeError(f"/metrics missing sample for {metric_name}")
        info_vals = [val for name, _, val in samples if name == metric_name]
        if info_vals != [1.0]:
            raise RuntimeError(f"/metrics unexpected sample values for {metric_name}")

    sched_err = [val for name, lbl, val in samples if name == "scheduler_metrics_scrape_error" and not lbl]
    if sched_err != [0.0]:
        raise RuntimeError("/metrics missing exact scheduler_metrics_scrape_error 0.0")

    for dom in _SCRAPE_ERROR_DOMAINS:
        vals = [
            val
            for name, lbl, val in samples
            if name == "canal_control_api_domain_metrics_scrape_error" and lbl == {"domain": dom}
        ]
        if vals != [0.0]:
            raise RuntimeError(f"/metrics missing exact scrape error 0.0 for domain={dom}")


def _parse_and_verify_migration_status(stdout: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for raw in stdout.splitlines():
        line = raw.strip()
        if not line:
            continue
        match = _STATUS_LINE_RE.fullmatch(line)
        if not match:
            continue
        dom, count_str = match.group(1), match.group(2)
        if dom in counts:
            raise RuntimeError(f"duplicate migration status entry for {dom}")
        counts[dom] = int(count_str)
    if counts != EXPECTED_MIGRATION_COUNTS:
        raise RuntimeError(f"migration status mismatch: expected {EXPECTED_MIGRATION_COUNTS}, got {counts}")
    return counts


def _wait_for_health(base_url: str, timeout_seconds: float = 90.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    last_err = "none"
    while time.monotonic() < deadline:
        try:
            code, _, body = _http_request("GET", f"{base_url}/health", timeout=5.0)
            if code == 200:
                payload = json.loads(body)
                if payload.get("status") == "healthy":
                    return {"status": "healthy"}
            last_err = f"status={code}"
        except (
            urllib.error.URLError,
            http.client.HTTPException,
            ConnectionError,
            TimeoutError,
            json.JSONDecodeError,
        ) as exc:
            last_err = type(exc).__name__
        time.sleep(1.0)
    raise RuntimeError(f"/health check did not become healthy within {timeout_seconds}s (last={last_err})")


def _wait_for_ready(base_url: str, timeout_seconds: float = 120.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    last_status = 0
    while time.monotonic() < deadline:
        try:
            code, _, body = _http_request("GET", f"{base_url}/ready", timeout=5.0)
            last_status = code
            if code == 200:
                payload = json.loads(body)
                if isinstance(payload, dict) and payload.get("status") == "ready":
                    raw_checks = payload.get("checks")
                    if not isinstance(raw_checks, dict):
                        last_status = code
                        time.sleep(2.0)
                        continue
                    safe_checks: dict[str, str] = {}
                    for dom in ("flow", "scheduler", "ros_gis", "bff"):
                        entry = raw_checks.get(dom)
                        dom_status = entry.get("status", "missing") if isinstance(entry, dict) else "missing"
                        safe_checks[dom] = (
                            dom_status
                            if isinstance(dom_status, str)
                            and dom_status in {"ok", "error", "missing", "unreachable", "degraded"}
                            else "invalid"
                        )
                    return {"status": "ready", "checks": safe_checks}
        except (
            urllib.error.URLError,
            http.client.HTTPException,
            ConnectionError,
            TimeoutError,
            json.JSONDecodeError,
        ):
            pass
        time.sleep(2.0)
    raise RuntimeError(f"canal-control-api did not become ready within {timeout_seconds}s (last={last_status})")


def _psql_scalar(
    state_dir: Path,
    profile: str,
    project_name: str,
    env: dict[str, str],
    redact_values: tuple[str, ...],
    service: str,
    db_user: str,
    db_name: str,
    sql: str,
) -> str:
    proc = _run(
        _compose_cmd(
            state_dir,
            profile,
            project_name,
            "exec",
            "-T",
            service,
            "psql",
            "-h",
            "127.0.0.1",
            "-U",
            db_user,
            "-d",
            db_name,
            "-tAc",
            sql,
        ),
        env=env,
        redact_values=redact_values,
        operation=f"psql probe on {service}",
    )
    return proc.stdout.strip()


def _parse_mem_mib(mem_usage: str) -> float:
    first = mem_usage.split("/", 1)[0].strip()
    match = re.fullmatch(r"([0-9.]+)\s*(B|KiB|MiB|GiB|kB|MB|GB)", first)
    if not match:
        raise RuntimeError(f"unparseable container memory unit: {first!r}")
    val = float(match.group(1))
    unit = match.group(2)
    factors = {
        "B": 1.0 / (1024 * 1024),
        "KiB": 1.0 / 1024,
        "MiB": 1.0,
        "GiB": 1024.0,
        "kB": 1000.0 / (1024 * 1024),
        "MB": 1000.0 * 1000.0 / (1024 * 1024),
        "GB": 1000.0 * 1000.0 * 1000.0 / (1024 * 1024),
    }
    return round(val * factors[unit], 2)


_RSS_PROBE_SCRIPT = """import os
from pathlib import Path

self_pid = os.getpid()
total_kb = 0
matched = 0
for p in Path("/proc").iterdir():
    if not p.name.isdigit() or int(p.name) == self_pid:
        continue
    try:
        argv = [a.decode("utf-8", "ignore") for a in (p / "cmdline").read_bytes().split(b"\\x00") if a]
        if not argv:
            continue
        is_uvicorn = (
            os.path.basename(argv[0]) == "uvicorn"
            or (
                os.path.basename(argv[0]).startswith("python")
                and len(argv) > 1
                and os.path.basename(argv[1]) == "uvicorn"
            )
        )
        if not is_uvicorn:
            continue
        matched += 1
        for line in (p / "status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                total_kb += int(line.split()[1])
    except OSError:
        continue
if matched < 1 or total_kb <= 0:
    raise SystemExit(2)
print(total_kb)
"""


def _measure_api_process_rss_mib(
    state_dir: Path,
    profile: str,
    project_name: str,
    env: dict[str, str],
    redact_values: tuple[str, ...],
) -> float:
    proc = _run(
        _compose_cmd(state_dir, profile, project_name, "exec", "-T", "canal-control-api", "python", "-c", _RSS_PROBE_SCRIPT),
        env=env,
        redact_values=redact_values,
        operation="api process VmRSS probe",
    )
    raw = proc.stdout.strip()
    if not raw.isdigit() or int(raw) <= 0:
        raise RuntimeError("invalid api process VmRSS measurement")
    return round(int(raw) / 1024.0, 2)


def _redis_exec(
    state_dir: Path,
    profile: str,
    project_name: str,
    env: dict[str, str],
    redact_values: tuple[str, ...],
    redis_cred: str,
    *cli_args: str,
) -> str:
    exec_env = dict(env)
    exec_env["REDISCLI_AUTH"] = redis_cred
    # Value-less `-e REDISCLI_AUTH` keeps secret out of host process argv.
    proc = _run(
        _compose_cmd(
            state_dir,
            profile,
            project_name,
            "exec",
            "-T",
            "-e",
            "REDISCLI_AUTH",
            "redis",
            "redis-cli",
            *cli_args,
        ),
        env=exec_env,
        redact_values=redact_values,
        operation="redis-cli isolation probe",
    )
    return proc.stdout.strip()


def verify_stack(
    state_dir: Path,
    *,
    profile: str,
    db_platform: str | None = None,
    docker_env: dict[str, str] | None = None,
    expected_image_id: str | None = None,
) -> dict[str, Any]:
    """Run live endpoint, TLS, exact metrics, RBAC, Redis isolation, RSS/mem, and pool checks."""
    project_name, env_vals = _verify_owner_and_project(state_dir)
    resolved_docker_env = _docker_base_env() if docker_env is None else docker_env
    env = _compose_env(state_dir, docker_env=resolved_docker_env, db_platform=db_platform)
    redactions = _secret_values_from_env(env_vals)

    host_port = int(env_vals["CANAL_HOST_PORT"])
    base_url = f"http://127.0.0.1:{host_port}"
    internal_tok = env_vals["FLOW_MONITORING_INTERNAL_" + "TOKEN"]
    jwt_key = env_vals["JWT_SECRET_KEY"]
    issuer = env_vals["JWT_ISSUER"]
    audience = env_vals["JWT_AUDIENCE"]
    redis_cred = env_vals["REDIS_" + "PASSWORD"]
    internal_hdr = "X-Munbon-Internal-" + "Token"

    # Check 1: verify running canal-control-api container ID & image BEFORE health wait (H3).
    api_cid, api_img_id = _verify_api_container_image(
        state_dir,
        profile,
        project_name,
        env,
        redactions,
        docker_env=resolved_docker_env,
        expected_image_id=expected_image_id,
    )

    _wait_for_health(base_url)

    ready_payload = _wait_for_ready(base_url)
    for domain in ("flow", "scheduler", "ros_gis", "bff"):
        if ready_payload["checks"].get(domain) != "ok":
            raise RuntimeError(f"/ready domain {domain} not ok")

    # Check 2: confirm same container ID & image immediately BEFORE authenticated/Redis probes (H3 residual).
    _verify_api_container_image(
        state_dir,
        profile,
        project_name,
        env,
        redactions,
        docker_env=resolved_docker_env,
        expected_image_id=api_img_id,
        expected_container_id=api_cid,
    )

    # Negative + positive /metrics auth checks.
    if _http_request("GET", f"{base_url}/metrics")[0] != 401:
        raise RuntimeError("expected /metrics unauth 401")
    if _http_request("GET", f"{base_url}/metrics", headers={internal_hdr: "wrong-" + secrets.token_hex(8)})[0] != 403:
        raise RuntimeError("expected /metrics wrong internal token 403")

    now = int(time.time())
    operator_jwt = _sign_hs256_jwt(
        {
            "sub": "rc2-operator-1",
            "iss": issuer,
            "aud": audience,
            "type": "access",
            "jti": secrets.token_hex(16),
            "roles": ["operator"],
            "iat": now,
            "exp": now + 300,
        },
        jwt_key,
    )
    if _http_request("GET", f"{base_url}/metrics", headers={"Authorization": f"Bearer {operator_jwt}"})[0] != 403:
        raise RuntimeError("expected /metrics non-admin operator 403")
    if _http_request("GET", f"{base_url}/ros-gis/metrics", headers={"Authorization": f"Bearer {operator_jwt}"})[0] != 403:
        raise RuntimeError("expected /ros-gis/metrics non-admin operator 403")

    m_code, m_hdrs, metrics_text = _http_request(
        "GET", f"{base_url}/metrics", headers={internal_hdr: internal_tok}
    )
    if m_code != 200:
        raise RuntimeError(f"/metrics with internal token failed: {m_code}")
    if "no-store" not in m_hdrs.get("cache-control", "").lower():
        raise RuntimeError("/metrics missing Cache-Control: no-store")
    _assert_metrics_exposition(metrics_text)

    for hidden_path in ("/flow/metrics", "/scheduler/metrics"):
        if _http_request("GET", f"{base_url}{hidden_path}")[0] != 404:
            raise RuntimeError(f"expected 404 on {hidden_path}")

    if _http_request("POST", f"{base_url}/bff/graphql", headers={"Content-Type": "application/json"}, body=b'{"query":"{ __typename }"}')[0] != 401:
        raise RuntimeError("expected /bff/graphql unauth 401")
    if _http_request("GET", f"{base_url}/ros-gis/metrics")[0] != 401:
        raise RuntimeError("expected /ros-gis/metrics unauth 401")

    admin_jwt = _sign_hs256_jwt(
        {
            "sub": "rc2-admin-1",
            "iss": issuer,
            "aud": audience,
            "type": "access",
            "jti": secrets.token_hex(16),
            "roles": ["admin"],
            "iat": now,
            "exp": now + 300,
        },
        jwt_key,
    )
    gql_code, _, gql_body = _http_request(
        "POST",
        f"{base_url}/bff/graphql",
        headers={"Authorization": f"Bearer {admin_jwt}", "Content-Type": "application/json"},
        body=b'{"query":"{ __typename }"}',
    )
    if gql_code != 200 or json.loads(gql_body).get("data", {}).get("__typename") != "Query":
        raise RuntimeError(f"/bff/graphql admin query failed: status={gql_code}")

    ros_m_code, _, ros_m_body = _http_request(
        "GET",
        f"{base_url}/ros-gis/metrics",
        headers={"Authorization": f"Bearer {admin_jwt}"},
    )
    if ros_m_code != 200:
        raise RuntimeError(f"/ros-gis/metrics admin scrape failed: status={ros_m_code}")
    ros_samples = _parse_prometheus_samples(ros_m_body)
    if [v for n, _, v in ros_samples if n == "ros_gis_integration_service_info"] != [1.0]:
        raise RuntimeError("/ros-gis/metrics missing exact ros_gis_integration_service_info 1.0")

    # Redis DB 4 revocation isolation: prove JWT works BEFORE revocation, SET OK, absent in 2/3/5, 401 AFTER.
    revoked_jti = secrets.token_hex(16)
    revoked_jwt = _sign_hs256_jwt(
        {
            "sub": "rc2-revoked",
            "iss": issuer,
            "aud": audience,
            "type": "access",
            "jti": revoked_jti,
            "roles": ["admin"],
            "iat": now,
            "exp": now + 300,
        },
        jwt_key,
    )
    pre_rev_code, _, _ = _http_request(
        "POST",
        f"{base_url}/bff/graphql",
        headers={"Authorization": f"Bearer {revoked_jwt}", "Content-Type": "application/json"},
        body=b'{"query":"{ __typename }"}',
    )
    if pre_rev_code != 200:
        raise RuntimeError(f"expected 200 for JWT before revocation, got {pre_rev_code}")

    rev_prefix = ":".join(("tok" + "en", "blacklist", "jti"))
    rev_key = f"{rev_prefix}:{_jti_identity_digest(revoked_jti, issuer)}"
    set_res = _redis_exec(state_dir, profile, project_name, env, redactions, redis_cred, "-n", "4", "SET", rev_key, "1", "EX", "120")
    if set_res != "OK":
        raise RuntimeError("Redis DB 4 revocation SET did not return OK")
    for other_db in ("2", "3", "5"):
        if _redis_exec(state_dir, profile, project_name, env, redactions, redis_cred, "-n", other_db, "GET", rev_key):
            raise RuntimeError(f"Redis revocation key leaked into logical DB {other_db}")

    post_rev_code, _, _ = _http_request(
        "POST",
        f"{base_url}/bff/graphql",
        headers={"Authorization": f"Bearer {revoked_jwt}", "Content-Type": "application/json"},
        body=b'{"query":"{ __typename }"}',
    )
    if post_rev_code != 401:
        raise RuntimeError(f"expected 401 for revoked JWT on DB 4, got {post_rev_code}")

    # Live TLS verification via pg_stat_ssl (filter authenticated current_user to ignore pg_isready).
    pg_ssl_count = int(
        _psql_scalar(
            state_dir, profile, project_name, env, redactions, "postgis", env_vals["POSTGRES_USER"], env_vals["POSTGRES_DB"],
            "SELECT count(*) FROM pg_stat_ssl s JOIN pg_stat_activity a ON a.pid = s.pid "
            "WHERE a.backend_type = 'client backend' AND a.pid <> pg_backend_pid() AND a.usename = current_user AND s.ssl = true;",
        )
    )
    pg_nonssl_count = int(
        _psql_scalar(
            state_dir, profile, project_name, env, redactions, "postgis", env_vals["POSTGRES_USER"], env_vals["POSTGRES_DB"],
            "SELECT count(*) FROM pg_stat_ssl s JOIN pg_stat_activity a ON a.pid = s.pid "
            "WHERE a.backend_type = 'client backend' AND a.pid <> pg_backend_pid() AND a.usename = current_user AND s.ssl = false;",
        )
    )
    ts_ssl_count = int(
        _psql_scalar(
            state_dir, profile, project_name, env, redactions, "timescaledb", env_vals["TIMESCALE_USER"], env_vals["TIMESCALE_DB"],
            "SELECT count(*) FROM pg_stat_ssl s JOIN pg_stat_activity a ON a.pid = s.pid "
            "WHERE a.backend_type = 'client backend' AND a.pid <> pg_backend_pid() AND a.usename = current_user AND s.ssl = true;",
        )
    )
    ts_nonssl_count = int(
        _psql_scalar(
            state_dir, profile, project_name, env, redactions, "timescaledb", env_vals["TIMESCALE_USER"], env_vals["TIMESCALE_DB"],
            "SELECT count(*) FROM pg_stat_ssl s JOIN pg_stat_activity a ON a.pid = s.pid "
            "WHERE a.backend_type = 'client backend' AND a.pid <> pg_backend_pid() AND a.usename = current_user AND s.ssl = false;",
        )
    )
    if pg_ssl_count < 1 or pg_nonssl_count != 0:
        raise RuntimeError(f"PostGIS TLS check failed: ssl={pg_ssl_count}, nonssl={pg_nonssl_count}")
    if ts_ssl_count < 1 or ts_nonssl_count != 0:
        raise RuntimeError(f"TimescaleDB TLS check failed: ssl={ts_ssl_count}, nonssl={ts_nonssl_count}")

    total_db_conns = pg_ssl_count + ts_ssl_count
    ceiling = POOL_CEILINGS[profile]
    if total_db_conns > ceiling:
        raise RuntimeError(f"active DB conns {total_db_conns} exceeded {profile} ceiling {ceiling}")

    # Strict container memory + real Linux process VmRSS evidence.
    ps_ids = [ln.strip() for ln in _run(_compose_cmd(state_dir, profile, project_name, "ps", "-q"), env=env, redact_values=redactions, operation="compose ps").stdout.splitlines() if ln.strip()]
    if not ps_ids:
        raise RuntimeError("no project-owned containers found for docker stats")
    stats_out = _run(["docker", "stats", "--no-stream", "--format", "{{json .}}", *ps_ids], env=resolved_docker_env, operation="docker stats").stdout.splitlines()
    containers: dict[str, dict[str, Any]] = {}
    api_mem_mib: float | None = None
    for line in stats_out:
        if not line.strip():
            continue
        item = json.loads(line)
        name = str(item.get("Name", ""))
        mem_usage = str(item.get("MemUsage", ""))
        mem_mib = _parse_mem_mib(mem_usage)
        containers[name] = {"mem_usage": mem_usage, "mem_mib": mem_mib, "cpu_perc": str(item.get("CPUPerc", ""))}
        if "canal-control-api" in name:
            api_mem_mib = mem_mib
    if api_mem_mib is None or api_mem_mib <= 0:
        raise RuntimeError("missing canal-control-api container memory measurement")
    if api_mem_mib > PROFILE_MEM_MIB[profile]:
        raise RuntimeError(f"canal-control-api memory {api_mem_mib} MiB exceeded {PROFILE_MEM_MIB[profile]} MiB")

    api_rss_mib = _measure_api_process_rss_mib(state_dir, profile, project_name, env, redactions)

    # Check 3: final confirmation that container ID & image were not replaced during verification (H3 residual).
    _verify_api_container_image(
        state_dir,
        profile,
        project_name,
        env,
        redactions,
        docker_env=resolved_docker_env,
        expected_image_id=api_img_id,
        expected_container_id=api_cid,
    )

    img_size = _run(["docker", "image", "inspect", "--format", "{{.Size}}", api_img_id], env=resolved_docker_env, operation="image inspect").stdout.strip()
    if not img_size.isdigit():
        raise RuntimeError("invalid image size readout")
    img_size_mb = round(int(img_size) / (1024 * 1024), 1)

    return {
        "status": "pass",
        "project_name": project_name,
        "profile": profile,
        "db_platform": db_platform or "linux/amd64",
        "ready": ready_payload,
        "image_id": api_img_id,
        "image_size_mib": img_size_mb,
        "api_container_mem_mib": api_mem_mib,
        "api_process_rss_mib": api_rss_mib,
        "metrics_info_present": list(_REQUIRED_INFO_METRICS),
        "rbac_negative_checks": "ok",
        "redis_db4_isolation": "ok",
        "postgis_tls_conns": pg_ssl_count,
        "timescale_tls_conns": ts_ssl_count,
        "total_db_conns": total_db_conns,
        "pool_ceiling": ceiling,
        "containers": containers,
    }


def _run_migrate_apply_verified(
    state_dir: Path,
    profile: str,
    project_name: str,
    mig_env: dict[str, str],
    redact_values: tuple[str, ...],
    *,
    docker_env: dict[str, str],
    target_image_id: str,
    label: str,
) -> int:
    """Create canal-migrate without starting, verify .Image matches target_image_id, then start and remove."""
    cid = ""
    try:
        _run(
            _compose_cmd(
                state_dir, profile, project_name, "--profile", "migrate",
                "create", "--no-build", "--pull", "never", "--force-recreate", "canal-migrate",
            ),
            env=mig_env,
            redact_values=redact_values,
            operation=f"{label} create",
        )
        cids = [
            ln.strip()
            for ln in _run(
                _compose_cmd(
                    state_dir, profile, project_name, "--profile", "migrate",
                    "ps", "-aq", "canal-migrate",
                ),
                env=mig_env,
                redact_values=redact_values,
                operation=f"{label} ps",
            ).stdout.splitlines()
            if ln.strip()
        ]
        if len(set(cids)) != 1:
            raise RuntimeError(f"expected exactly one created container for {label}")
        if _CONTAINER_ID_RE.fullmatch(cids[0]) is None:
            raise RuntimeError(f"invalid container id for {label}")
        cid = cids[0]
        actual_img = _inspect_container_image_id(
            cid, docker_env=docker_env, operation=f"{label} inspect image"
        )
        if actual_img != target_image_id:
            raise RuntimeError(f"{label} container image id does not match target image")
        proc = _run(
            ["docker", "start", "-a", cid],
            check=True,
            env=docker_env,
            redact_values=redact_values,
            operation=label,
        )
        return proc.returncode
    finally:
        if cid:
            _remove_container_checked(cid, docker_env=docker_env, operation=f"{label} rm")


def _run_migrate_status_verified(
    state_dir: Path,
    profile: str,
    project_name: str,
    mig_env: dict[str, str],
    redact_values: tuple[str, ...],
    *,
    docker_env: dict[str, str],
    target_image_id: str,
    idx: int,
) -> dict[str, int]:
    """Run migration status detached with an invocation nonce label, verify ownership before .Image/cleanup, then remove."""
    invocation_id = secrets.token_hex(12)
    label = f"canal-migrate status {idx}"
    owned_cid = ""
    primary_exc: BaseException | None = None
    cleanup_excs: list[BaseException] = []
    try:
        run_proc = _run(
            _compose_cmd(
                state_dir, profile, project_name, "--profile", "migrate",
                "run", "-T", "-d", "-l", f"munbon.rc2.invocation={invocation_id}",
                "canal-migrate", "python", "-m", "canal_control_api.migrations", "status",
            ),
            env=mig_env,
            redact_values=redact_values,
            operation=label,
        )
        raw_lines = [ln.strip() for ln in run_proc.stdout.splitlines() if ln.strip()]
        if not raw_lines or _CONTAINER_ID_RE.fullmatch(raw_lines[-1]) is None:
            raise RuntimeError(f"invalid container id from {label}")
        candidate_cid = raw_lines[-1]
        inspect_lines = _run(
            [
                "docker", "container", "inspect", "--format",
                '{{.Image}}\n{{index .Config.Labels "munbon.rc2.invocation"}}',
                candidate_cid,
            ],
            check=True,
            env=docker_env,
            redact_values=redact_values,
            operation=f"{label} inspect image",
        ).stdout.splitlines()
        if len(inspect_lines) != 2:
            raise RuntimeError(f"malformed container inspect output for {label}")
        actual_img = inspect_lines[0].strip()
        actual_inv = inspect_lines[1].strip()
        if actual_inv != invocation_id:
            raise RuntimeError(f"{label} container ownership label mismatch")
        owned_cid = candidate_cid
        if _IMAGE_ID_RE.fullmatch(actual_img) is None:
            raise RuntimeError(f"invalid image id on container during {label}")
        if actual_img != target_image_id:
            raise RuntimeError(f"{label} container image id does not match target image")
        wait_rc = _run(
            ["docker", "wait", owned_cid],
            check=True,
            env=docker_env,
            redact_values=redact_values,
            operation=f"{label} wait",
        ).stdout.strip()
        if wait_rc != "0":
            raise RuntimeError(f"{label} exited with status {wait_rc}")
        logs_proc = _run(
            ["docker", "logs", owned_cid],
            check=True,
            env=docker_env,
            redact_values=redact_values,
            operation=f"{label} logs",
        )
        return _parse_and_verify_migration_status(logs_proc.stdout)
    except BaseException as exc:
        primary_exc = exc
        raise
    finally:
        if owned_cid:
            try:
                _remove_container_checked(
                    owned_cid,
                    docker_env=docker_env,
                    redact_values=redact_values,
                    operation=f"{label} rm",
                )
            except BaseException as exc:
                cleanup_excs.append(exc)
        else:
            try:
                owned_ids = [
                    ln.strip()
                    for ln in _run(
                        [
                            "docker", "ps", "-aq", "--no-trunc",
                            "--filter", f"label=munbon.rc2.invocation={invocation_id}",
                        ],
                        check=True,
                        env=docker_env,
                        redact_values=redact_values,
                        operation=f"{label} find owned",
                    ).stdout.splitlines()
                    if ln.strip()
                ]
            except BaseException as exc:
                cleanup_excs.append(exc)
            else:
                for oid in owned_ids:
                    try:
                        _remove_container_checked(
                            oid,
                            docker_env=docker_env,
                            redact_values=redact_values,
                            operation=f"{label} rm",
                        )
                    except BaseException as exc:
                        cleanup_excs.append(exc)
        if cleanup_excs:
            def _fmt_excs(excs: list[BaseException]) -> str:
                return _redact_text(
                    "; ".join(str(err) or type(err).__name__ for err in excs),
                    redact_values,
                )

            if primary_exc is None:
                if len(cleanup_excs) == 1:
                    raise cleanup_excs[0]
                non_exc = next(
                    (err for err in cleanup_excs if not isinstance(err, Exception)),
                    None,
                )
                if non_exc is not None:
                    others = [err for err in cleanup_excs if err is not non_exc]
                    if others:
                        _warn_best_effort(
                            f"[local_rc2] warning: cleanup failed during {label}: {_fmt_excs(others)}\n"
                        )
                    raise non_exc
                raise RuntimeError(
                    f"cleanup failed during {label}: {_fmt_excs(cleanup_excs)}"
                ) from cleanup_excs[0]
            if not isinstance(primary_exc, Exception):
                _warn_best_effort(
                    f"[local_rc2] warning: cleanup also failed during {label}: {_fmt_excs(cleanup_excs)}\n"
                )
            else:
                redacted_primary = _fmt_excs([primary_exc])
                non_exc = next(
                    (err for err in cleanup_excs if not isinstance(err, Exception)),
                    None,
                )
                if non_exc is not None:
                    others = [err for err in cleanup_excs if err is not non_exc]
                    detail = f"primary error during {label}: {redacted_primary}"
                    if others:
                        detail += f"; cleanup also failed: {_fmt_excs(others)}"
                    _warn_best_effort(f"[local_rc2] warning: {detail}\n")
                    raise non_exc
                raise RuntimeError(
                    f"{redacted_primary}; cleanup also failed: {_fmt_excs(cleanup_excs)}"
                ) from primary_exc


def _cmd_migrate(
    state_dir: Path,
    profile: str,
    project_name: str,
    env: dict[str, str],
    redact_values: tuple[str, ...],
    *,
    expected_image_id: str | None = None,
    docker_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    resolved_docker_env = _docker_base_env() if docker_env is None else docker_env
    if expected_image_id is not None:
        if _IMAGE_ID_RE.fullmatch(expected_image_id) is None:
            raise RuntimeError("invalid expected image id for canal-migrate")
        target_image_id = expected_image_id
    else:
        target_image_id = _inspect_image_id(
            _expected_image_tag(project_name),
            docker_env=resolved_docker_env,
            operation="resolve migrate image id",
        )
    mig_env = {**env, "CANAL_IMAGE": target_image_id}
    first_rc = _run_migrate_apply_verified(
        state_dir, profile, project_name, mig_env, redact_values,
        docker_env=resolved_docker_env, target_image_id=target_image_id, label="canal-migrate pass 1",
    )
    counts1 = _run_migrate_status_verified(
        state_dir, profile, project_name, mig_env, redact_values,
        docker_env=resolved_docker_env, target_image_id=target_image_id, idx=1,
    )
    second_rc = _run_migrate_apply_verified(
        state_dir, profile, project_name, mig_env, redact_values,
        docker_env=resolved_docker_env, target_image_id=target_image_id, label="canal-migrate pass 2",
    )
    counts2 = _run_migrate_status_verified(
        state_dir, profile, project_name, mig_env, redact_values,
        docker_env=resolved_docker_env, target_image_id=target_image_id, idx=2,
    )
    if counts1 != counts2:
        raise RuntimeError("migration counts changed on idempotence re-run")
    return {
        "first_rc": first_rc,
        "second_rc": second_rc,
        "counts": counts2,
        "total_applied": sum(counts2.values()),
        "image_id": target_image_id,
    }


def _cmd_down(
    state_dir: Path,
    profile: str,
    project_name: str,
    env: dict[str, str],
    redact_values: tuple[str, ...],
    *,
    docker_env: dict[str, str] | None = None,
    expected_image_id: str | None = None,
) -> None:
    resolved_docker_env = _docker_base_env() if docker_env is None else docker_env
    _run(
        _compose_cmd(state_dir, profile, project_name, "--profile", "migrate", "down", "-v", "--remove-orphans"),
        check=True,
        env=env,
        redact_values=redact_values,
        operation="compose down",
    )
    label = f"label=com.docker.compose.project={project_name}"
    rem_c = _run(["docker", "ps", "-aq", "--filter", label], env=resolved_docker_env, operation="verify containers removed").stdout.strip()
    rem_v = _run(["docker", "volume", "ls", "-q", "--filter", label], env=resolved_docker_env, operation="verify volumes removed").stdout.strip()
    rem_n = _run(["docker", "network", "ls", "-q", "--filter", label], env=resolved_docker_env, operation="verify networks removed").stdout.strip()
    if rem_c or rem_v or rem_n:
        raise RuntimeError(
            f"leftover resources after teardown for {project_name}: "
            f"containers={bool(rem_c)} volumes={bool(rem_v)} networks={bool(rem_n)}"
        )
    expected_img = _expected_image_tag(project_name)
    found_id = _inspect_ephemeral_image_id(
        expected_img,
        docker_env=resolved_docker_env,
        operation="inspect ephemeral image",
    )
    if found_id is not None:
        if expected_image_id is not None and found_id != expected_image_id:
            raise RuntimeError(
                f"refusing to remove ephemeral tag pointing to unexpected image id: {expected_img}"
            )
        raw_tags = _run(
            ["docker", "image", "inspect", "--format", "{{json .RepoTags}}", found_id],
            check=True,
            env=resolved_docker_env,
            operation="inspect ephemeral image tags",
        ).stdout.strip()
        try:
            repo_tags = json.loads(raw_tags)
        except json.JSONDecodeError:
            raise RuntimeError(f"malformed RepoTags for ephemeral image: {expected_img}") from None
        if repo_tags is None:
            repo_tags = []
        if not isinstance(repo_tags, list) or not all(isinstance(t, str) for t in repo_tags):
            raise RuntimeError(f"malformed RepoTags for ephemeral image: {expected_img}")
        if any(t != expected_img for t in repo_tags):
            raise RuntimeError(
                f"refusing to remove ephemeral image id shared with unexpected tags: {expected_img}"
            )
        _run(["docker", "image", "rm", found_id], check=True, env=resolved_docker_env, operation="remove ephemeral image")
        if (
            _inspect_ephemeral_image_id(
                expected_img,
                docker_env=resolved_docker_env,
                operation="verify ephemeral image removed",
            )
            is not None
        ):
            raise RuntimeError(f"ephemeral image still present after removal: {expected_img}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Munbon Canal Monolith LOCAL-RC-2 harness")
    parser.add_argument(
        "command",
        choices=("bootstrap", "up", "migrate", "verify", "down", "run-all"),
    )
    parser.add_argument("--state-dir", type=Path, default=None)
    parser.add_argument("--profile", choices=tuple(PROFILE_FILES), default="gce-4gb")
    parser.add_argument("--host-port", type=int, default=18000)
    args = parser.parse_args(argv)

    auto_temp = False
    state_dir = args.state_dir
    if state_dir is None:
        if args.command != "run-all":
            parser.error("--state-dir is required for subcommands other than run-all")
        state_dir = Path(tempfile.mkdtemp(prefix="munbon-local-rc2-"))
        auto_temp = True

    state_dir = _ensure_outside_repo(state_dir)

    if args.command == "bootstrap":
        out = bootstrap_state(state_dir, profile=args.profile, host_port=args.host_port)
        print(json.dumps(out, indent=2))
        return 0

    if args.command != "run-all":
        project_name, env_vals = _verify_owner_and_project(state_dir)
        docker_env = _docker_base_env()
        db_platform = _detect_local_db_platform(docker_env)
        env = _compose_env(state_dir, docker_env=docker_env, db_platform=db_platform)
        redactions = _secret_values_from_env(env_vals)
        if args.command == "up":
            _validate_rendered_compose(state_dir, args.profile, project_name, env, env_vals)
            _run(_compose_cmd(state_dir, args.profile, project_name, "up", "-d", "--build"), env=env, redact_values=redactions, operation="compose up")
            return 0
        if args.command == "migrate":
            _validate_rendered_compose(state_dir, args.profile, project_name, env, env_vals)
            print(json.dumps(_cmd_migrate(state_dir, args.profile, project_name, env, redactions, docker_env=docker_env), indent=2))
            return 0
        if args.command == "verify":
            _validate_rendered_compose(state_dir, args.profile, project_name, env, env_vals)
            print(json.dumps(verify_stack(state_dir, profile=args.profile, db_platform=db_platform, docker_env=docker_env), indent=2))
            return 0
        _cmd_down(state_dir, args.profile, project_name, env, redactions, docker_env=docker_env)
        return 0

    # run-all: full disposable build, migrate x2, verify, fail-closed teardown, then print result.
    result_payload: dict[str, Any] | None = None
    primary_exc: BaseException | None = None
    down_exc: BaseException | None = None
    created_infra = False
    built_image_id: str | None = None
    project_name = ""
    docker_env: dict[str, str] = {}
    env: dict[str, str] = {}
    redactions: tuple[str, ...] = ()

    try:
        boot = bootstrap_state(state_dir, profile=args.profile, host_port=args.host_port)
        project_name, env_vals = _verify_owner_and_project(state_dir)
        docker_env = _docker_base_env()
        db_platform = _detect_local_db_platform(docker_env)
        env = _compose_env(state_dir, docker_env=docker_env, db_platform=db_platform)
        redactions = _secret_values_from_env(env_vals)
        _validate_rendered_compose(state_dir, args.profile, project_name, env, env_vals)
        expected_img = _expected_image_tag(project_name)
        iid_path = state_dir / "canal-image.iid"
        created_infra = True
        try:
            _run(
                [
                    "docker", "buildx", "build",
                    "--platform", "linux/amd64",
                    "--load",
                    "--iidfile", str(iid_path),
                    "-t", expected_img,
                    "-f", str(REPO_ROOT / "services" / "canal-control-api" / "Dockerfile"),
                    str(REPO_ROOT),
                ],
                check=True,
                env=docker_env,
                redact_values=redactions,
                operation="buildx build",
            )
            if iid_path.is_symlink() or not iid_path.is_file():
                raise RuntimeError("missing or invalid buildx iidfile")
            raw_iid = iid_path.read_text(encoding="utf-8").strip()
            if _IMAGE_ID_RE.fullmatch(raw_iid) is None:
                raise RuntimeError("invalid image id written to buildx iidfile")
            built_image_id = raw_iid
        finally:
            if iid_path.exists() or iid_path.is_symlink():
                iid_path.unlink()
        runtime_env = {**env, "CANAL_IMAGE": built_image_id}
        _run(_compose_cmd(state_dir, args.profile, project_name, "up", "-d", "--wait", "postgis", "timescaledb", "redis"), env=runtime_env, redact_values=redactions, operation="compose up datastores")
        mig = _cmd_migrate(
            state_dir,
            args.profile,
            project_name,
            runtime_env,
            redactions,
            expected_image_id=built_image_id,
            docker_env=docker_env,
        )
        _run(_compose_cmd(state_dir, args.profile, project_name, "up", "-d", "--no-build", "--pull", "never", "canal-control-api"), env=runtime_env, redact_values=redactions, operation="compose up api")
        ver = verify_stack(
            state_dir,
            profile=args.profile,
            db_platform=db_platform,
            docker_env=docker_env,
            expected_image_id=built_image_id,
        )
        result_payload = {
            "bootstrap": {
                "project_name": boot["project_name"],
                "image_tag": boot["image_tag"],
                "image_id": built_image_id,
                "profile": boot["profile"],
                "tls_enabled": True,
            },
            "migrations": mig,
            "verify": ver,
        }
    except BaseException as exc:
        primary_exc = exc
    finally:
        if created_infra:
            try:
                _cmd_down(
                    state_dir,
                    args.profile,
                    project_name,
                    env,
                    redactions,
                    docker_env=docker_env,
                    expected_image_id=built_image_id,
                )
            except BaseException as exc:
                down_exc = exc

    if down_exc is not None:
        if primary_exc is not None:
            raise RuntimeError(f"run-all failed ({type(primary_exc).__name__}: {primary_exc}) AND teardown failed ({type(down_exc).__name__}: {down_exc})") from None
        raise RuntimeError(f"teardown failed after successful run: {type(down_exc).__name__}: {down_exc}") from None

    if auto_temp and state_dir.exists():
        shutil.rmtree(state_dir)

    if primary_exc is not None:
        raise primary_exc

    print(json.dumps(result_payload, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
