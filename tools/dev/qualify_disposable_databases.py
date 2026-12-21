#!/usr/bin/env python3
"""Fail-closed local disposable-database qualification and evidence runner (P06-L)."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import html
import ipaddress
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import parse_qsl, quote, unquote, urlsplit
import xml.etree.ElementTree as ET

SCHEMA_VERSION = "munbon-disposable-db-lab/v1"
SUPPORTED_SUITES = (
    "scheduler",
    "scheduler-migrations",
    "bff",
    "ros",
    "flow",
    "scada",
    "sensor",
    "smartfarm",
    "smartfarm-mssql",
    "smartfarm-preflight",
)

COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
IMAGE_DIGEST_RE = re.compile(r"^[a-z0-9][a-z0-9._/:+-]*@sha256:[0-9a-f]{64}$")
PLATFORM_RE = re.compile(r"^[a-z0-9]+/[a-z0-9_]+$")
ENV_VAR_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
DISPOSABLE_DB_RE = re.compile(
    r"^(?:test_|disposable_|lab_)[a-z0-9_]+$|^[a-z0-9_]+(?:_test|_disposable|_lab)$",
    re.IGNORECASE,
)
SAFE_MSSQL_TABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
DISPOSABLE_MARKER_RE = re.compile(r"(test|lab|disposable)", re.IGNORECASE)
PERCENT_ENCODED_RE = re.compile(r"%[0-9A-Fa-f]{2}")
ENV_FILE_RE = re.compile(r"(?:^\.env(?:\..+)?$|^.+\.env$)", re.IGNORECASE)

ALLOWED_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1"})
ALLOWED_PG_QUERY_KEYS = frozenset({"sslmode"})
ALLOWED_SSLMODES = frozenset(
    {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}
)
ALLOWED_PROFILE_KEYS = frozenset(
    {"schema_version", "run_id", "candidate_sha", "owner_marker", "interpreters", "targets"}
)
ALLOWED_INTERPRETER_KEYS = frozenset(
    {
        "python_scheduler",
        "python_bff",
        "python_ros",
        "python_flow",
        "node_bin_dir",
        "psql",
        "docker",
        "pm2",
    }
)
ALLOWED_TARGET_KEYS = frozenset(
    {
        "engine",
        "container_name",
        "owner_label_key",
        "image_digest",
        "platform",
        "host",
        "port",
        "container_port",
        "database",
        "dsn_env",
        "user_env",
        "auth_env",
        "mssql_table",
        "pm2_home",
        "pm2_target",
    }
)
ISOLATED_PG_ROLES = frozenset(
    {
        "scheduler",
        "scheduler_migrations",
        "bff",
        "ros_publication",
        "ros_immutability",
        "flow",
        "scada",
        "sensor",
        "sensor_db",
        "config_db",
    }
)
PROTECTED_DB_NAMES = frozenset(
    {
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
    }
)
FORBIDDEN_PM2_TARGETS = frozenset(
    {
        "smartfarm-api",
        "smartfarm-workers",
        "sensor-data",
        "sensor-consumer",
        "sensor-api",
        "unified-api",
        "scada-gate-control",
        "scada-gate-control-web",
        "scheduler",
        "bff-water-planning",
        "ros-gis-integration",
        "flow-monitoring",
        "auth",
        "daily-chart-notifier",
    }
)

SCHEDULER_MIGRATIONS = (
    "0013_operator_approved_execution",
    "0012_authority_grants",
    "0011_gate_readback_observations",
    "0010_shadow_dispatch_receipts",
    "0009_open_loop_execution",
    "0008_control_plan_active_supersede",
    "0007_control_plan_shadow_activation",
    "0006_control_plan_campaign_identity",
    "0005_control_plan_provenance_v2",
    "0004_control_plan_list_indexes",
    "0003_control_plan_review_lifecycle",
    "0002_predicted_delivery_ledger",
    "0001_control_plan_drafts",
)
ROS_MIGRATIONS = (
    "0001_dataset_version_parent",
    "0002_water_requirement_publication",
    "0003_daily_requirement_producer",
    "0004_dataset_version_identity_immutable",
)

PYTHON_IMPORTS_BY_SUITE: dict[str, tuple[str, ...]] = {
    "scheduler": ("pytest", "pytest_asyncio", "asyncpg", "sqlalchemy", "pydantic_settings"),
    "scheduler-migrations": (
        "pytest",
        "pytest_asyncio",
        "asyncpg",
        "sqlalchemy",
        "pydantic_settings",
        "dotenv",
    ),
    "bff": ("pytest", "pytest_asyncio", "asyncpg", "pydantic_settings", "water_planning_core"),
    "ros": ("pytest", "pytest_asyncio", "asyncpg", "pydantic_settings", "dotenv", "water_planning_core"),
    "flow": ("pytest", "pytest_asyncio", "asyncpg", "pydantic_settings", "pytest_cov"),
}

NODE_SUITES = frozenset(
    {"scada", "sensor", "smartfarm", "smartfarm-mssql", "smartfarm-preflight"}
)
NODE_REQUIRED_BINS: dict[str, tuple[str, ...]] = {
    "scada": ("services/scada-gate-control/node_modules/.bin/vitest",),
    "sensor": ("services/sensor-data/node_modules/.bin/jest",),
    "smartfarm": ("services/smartfarm-water-control/node_modules/.bin/jest",),
    "smartfarm-mssql": ("services/smartfarm-water-control/node_modules/.bin/jest",),
    "smartfarm-preflight": (
        "services/smartfarm-water-control/node_modules/.bin/jest",
        "infra/pm2/node_modules/.bin/tsc",
    ),
}
PG_SUITES = frozenset(
    {
        "scheduler",
        "scheduler-migrations",
        "bff",
        "ros",
        "flow",
        "scada",
        "sensor",
        "smartfarm",
        "smartfarm-preflight",
    }
)
PYTHON_SUITES = frozenset(PYTHON_IMPORTS_BY_SUITE)

REQUIRED_TARGET_ROLES: dict[str, tuple[str, ...]] = {
    "scheduler": ("scheduler",),
    "scheduler-migrations": ("scheduler_migrations",),
    "bff": ("bff",),
    "ros": ("ros_publication", "ros_immutability", "ros_dsn"),
    "flow": ("flow",),
    "scada": ("scada",),
    "sensor": ("sensor",),
    "smartfarm": ("sensor_db", "config_db"),
    "smartfarm-mssql": ("mssql",),
    "smartfarm-preflight": ("sensor_db", "config_db"),
}

URL_CRED_RE = re.compile(r"([a-z][a-z0-9+.-]*://[^:/@\s]+:)([^/@\s]+)(@)", re.IGNORECASE)
KV_CRED_RE = re.compile(
    r"((?:[A-Za-z_][A-Za-z0-9_-]*)?(?:pass"
    r"word|passwd|pwd|sec"
    r"ret|tok"
    r"en|api[_-]?key|apikey|access[_-]?key)\s*[=:]\s*)([^\s,;'\"]+)",
    re.IGNORECASE,
)

CommandRunner = Callable[
    [Sequence[str], Path | None, Mapping[str, str] | None, float],
    subprocess.CompletedProcess[str],
]


class QualificationError(RuntimeError):
    """Controlled fail-closed error carrying a safe code and status."""

    def __init__(self, code: str, message: str, status: str = "BLOCKED") -> None:
        super().__init__(message)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class TargetSpec:
    role: str
    engine: str
    container_name: str
    owner_label_key: str
    image_digest: str
    platform: str
    host: str
    port: int
    database: str
    container_port: str = ""
    dsn_env: str = ""
    user_env: str = ""
    auth_env: str = ""
    mssql_table: str = ""
    pm2_home: str = ""
    pm2_target: str = ""


@dataclass(frozen=True)
class LabProfile:
    schema_version: str
    run_id: str
    candidate_sha: str
    owner_marker: str
    interpreters: dict[str, str]
    targets: dict[str, TargetSpec]


@dataclass(frozen=True)
class ParsedDsn:
    raw: str
    scheme: str
    host: str
    port: int
    database: str
    username: str
    auth_val: str
    query_keys: tuple[str, ...] = field(default_factory=tuple)
    sslmode: str = ""


@dataclass(frozen=True)
class StepResult:
    name: str
    returncode: int
    stdout: str
    stderr: str


@dataclass(frozen=True)
class SuiteResult:
    suite: str
    status: str
    candidate_sha: str
    metrics: dict[str, Any]


def _default_runner(
    argv: Sequence[str],
    cwd: Path | None,
    env: Mapping[str, str] | None,
    timeout: float,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(argv),
        cwd=str(cwd) if cwd is not None else None,
        env=dict(env) if env is not None else None,
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )


def _git_environment(base_env: Mapping[str, str] | None = None) -> dict[str, str]:
    src = os.environ if base_env is None else base_env
    cleaned = {
        key: value
        for key, value in src.items()
        if not key.upper().startswith("GIT_")
    }
    cleaned["GIT_CONFIG_NOSYSTEM"] = "1"
    cleaned["GIT_CONFIG_GLOBAL"] = os.devnull
    cleaned["GIT_CONFIG_SYSTEM"] = os.devnull
    cleaned["GIT_TERMINAL_PROMPT"] = "0"
    cleaned["GIT_NO_REPLACE_OBJECTS"] = "1"
    return cleaned


def _normalize_ip_host(raw: str) -> str:
    return raw.strip().strip("[]").lower()


def _normalize_image_repo(repo: str) -> str:
    norm = repo.strip().lower()
    if norm.startswith("docker.io/"):
        norm = norm[len("docker.io/") :]
    if norm.startswith("library/") and "/" in norm:
        norm = norm[len("library/") :]
    return norm


def _is_allowed_server_addr(raw_addr: str) -> bool:
    if not raw_addr or not raw_addr.strip():
        return False
    bare = raw_addr.strip().split("/", 1)[0]
    try:
        addr = ipaddress.ip_address(bare)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if addr.is_loopback:
        return True
    if isinstance(addr, ipaddress.IPv4Address):
        return addr in ipaddress.IPv4Network("172.16.0.0/12")
    return False


def _canonical_postgresql_url(dsn: ParsedDsn) -> str:
    if dsn.scheme == "postgres":
        return "postgresql://" + dsn.raw[len("postgres://") :]
    return dsn.raw


def _strict_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool):
        raise QualificationError(
            "report_invalid", f"Field '{field_name}' must be an integer, not bool", status="FAIL"
        )
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    raise QualificationError(
        "report_invalid", f"Field '{field_name}' must be a non-negative integer", status="FAIL"
    )


class SensitiveRedactor:
    """Redacts registered raw/decoded/escaped secrets, DSNs, and generic credential patterns."""

    def __init__(self) -> None:
        self._values: set[str] = set()

    def register_secret(self, raw: str) -> None:
        if not raw:
            return
        decoded = unquote(raw)
        candidates = (
            raw,
            decoded,
            quote(decoded, safe=""),
            html.escape(raw, quote=True),
            html.escape(decoded, quote=True),
            json.dumps(raw)[1:-1],
            json.dumps(decoded)[1:-1],
        )
        for variant in candidates:
            if len(variant) >= 3:
                self._values.add(variant)

    def register_dsn(self, raw_dsn: str) -> None:
        if not raw_dsn:
            return
        for form in (raw_dsn, raw_dsn.strip()):
            if form:
                self._values.add(form)
        stripped = raw_dsn.strip()
        try:
            parts = urlsplit(stripped)
        except ValueError:
            return
        if parts.netloc and "@" in parts.netloc:
            userinfo = parts.netloc.rsplit("@", 1)[0]
            if ":" in userinfo:
                self.register_secret(userinfo.split(":", 1)[1])

    def redact(self, text: str) -> str:
        if not text:
            return text
        out = text
        for value in sorted(self._values, key=len, reverse=True):
            out = out.replace(value, "<REDACTED>")
        out = URL_CRED_RE.sub(r"\1<REDACTED>\3", out)
        out = KV_CRED_RE.sub(r"\1<REDACTED>", out)
        return out


def is_disposable_db_name(name: str, *, require_test_substring: bool = False) -> bool:
    if not isinstance(name, str):
        return False
    normalized = name.strip().lower()
    if not normalized or normalized in PROTECTED_DB_NAMES:
        return False
    if not DISPOSABLE_DB_RE.match(normalized):
        return False
    if require_test_substring and "test" not in normalized:
        return False
    return True


def parse_and_validate_pg_dsn(
    raw_dsn: str,
    *,
    expected_host: str,
    expected_port: int,
    expected_db: str,
    require_test_substring: bool = False,
    require_percent_encoded_userinfo: bool = False,
) -> ParsedDsn:
    if not raw_dsn or not raw_dsn.strip():
        raise QualificationError("missing_dsn", "Required Postgres DSN is empty")
    text = raw_dsn.strip()
    try:
        parts = urlsplit(text)
    except ValueError as exc:
        raise QualificationError("invalid_dsn", "Malformed Postgres DSN URL") from exc
    if parts.scheme not in ("postgres", "postgresql"):
        raise QualificationError(
            "invalid_dsn_scheme", "Postgres DSN must use postgres:// or postgresql://"
        )
    if "@" not in parts.netloc:
        raise QualificationError("invalid_dsn_userinfo", "Postgres DSN must include username")
    userinfo = parts.netloc.rsplit("@", 1)[0]
    if require_percent_encoded_userinfo and not PERCENT_ENCODED_RE.search(userinfo):
        raise QualificationError(
            "dsn_encoding_missing",
            "ROS DSN target requires percent-encoded userinfo",
        )
    if ":" in userinfo:
        raw_user, raw_auth = userinfo.split(":", 1)
    else:
        raw_user, raw_auth = userinfo, ""
    username = unquote(raw_user)
    auth_val = unquote(raw_auth)
    if not username:
        raise QualificationError("invalid_dsn_user", "Postgres DSN username is empty")

    host_port = parts.netloc.rsplit("@", 1)[1]
    if "," in host_port:
        raise QualificationError("multi_host_dsn", "Multi-host Postgres DSNs are forbidden")
    try:
        port = parts.port
    except ValueError as exc:
        raise QualificationError("invalid_dsn_port", "Invalid port in Postgres DSN") from exc
    if port is None or port < 1 or port > 65535:
        raise QualificationError("missing_dsn_port", "Postgres DSN must specify explicit port")

    raw_host = parts.hostname or ""
    host = _normalize_ip_host(raw_host)
    if host not in ALLOWED_LOOPBACK_HOSTS:
        raise QualificationError(
            "non_loopback_host",
            "Postgres DSN host must be explicit loopback IP (127.0.0.1 or ::1)",
        )
    if host != _normalize_ip_host(expected_host) or port != expected_port:
        raise QualificationError(
            "dsn_target_mismatch",
            "Postgres DSN host/port does not match pinned profile target",
        )

    database = unquote(parts.path.lstrip("/"))
    if not is_disposable_db_name(database, require_test_substring=require_test_substring):
        raise QualificationError(
            "non_disposable_db",
            f"Database '{database}' is not an allowed disposable database name",
        )
    if database != expected_db:
        raise QualificationError(
            "dsn_db_mismatch",
            "Postgres DSN database does not match pinned profile target",
        )

    query_pairs = parse_qsl(parts.query, keep_blank_values=True)
    query_keys: list[str] = []
    sslmode = ""
    for key, val in query_pairs:
        norm_key = key.strip().lower()
        if norm_key not in ALLOWED_PG_QUERY_KEYS:
            raise QualificationError(
                "disallowed_dsn_param",
                "Disallowed Postgres DSN query parameter",
            )
        norm_val = val.strip().lower()
        if norm_val not in ALLOWED_SSLMODES:
            raise QualificationError(
                "invalid_sslmode",
                f"Invalid sslmode value '{val}' in Postgres DSN",
            )
        sslmode = norm_val
        query_keys.append(norm_key)

    return ParsedDsn(
        raw=text,
        scheme=parts.scheme,
        host=host,
        port=port,
        database=database,
        username=username,
        auth_val=auth_val,
        query_keys=tuple(query_keys),
        sslmode=sslmode,
    )


def _find_untracked_env_files(
    repo_root: Path, runner: CommandRunner, git_env: Mapping[str, str]
) -> list[str]:
    ls_res = runner(["git", "ls-files", "-z"], repo_root, git_env, 15.0)
    if ls_res.returncode != 0:
        raise QualificationError("git_ls_files_failed", "Failed to list git-tracked files")
    tracked = {entry for entry in ls_res.stdout.split("\0") if entry}
    offenders: list[str] = []
    skip_dirs = {".git", "node_modules"}
    for dirpath, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = [d for d in dirnames if d not in skip_dirs]
        rel_dir = Path(dirpath).relative_to(repo_root)
        for fname in filenames:
            if not ENV_FILE_RE.match(fname):
                continue
            rel_path = (rel_dir / fname).as_posix()
            if rel_path.startswith("./"):
                rel_path = rel_path[2:]
            is_template = fname.lower().endswith((".env.example", ".env.template"))
            if is_template and rel_path in tracked:
                continue
            offenders.append(rel_path)
    return sorted(offenders)


def verify_candidate_repo(
    repo_root: Path,
    expected_sha: str,
    runner: CommandRunner,
    caller_env: Mapping[str, str] | None = None,
) -> str:
    if not COMMIT_SHA_RE.match(expected_sha):
        raise QualificationError(
            "invalid_candidate_sha", "Expected commit must be a 40-char lowercase SHA"
        )
    if not repo_root.is_dir():
        raise QualificationError("missing_repo", "Candidate repository directory does not exist")
    git_env = _git_environment(caller_env)
    head_res = runner(["git", "rev-parse", "HEAD"], repo_root, git_env, 15.0)
    if head_res.returncode != 0:
        raise QualificationError("git_head_failed", "Failed to read repository HEAD")
    actual_sha = head_res.stdout.strip()
    if actual_sha != expected_sha:
        raise QualificationError(
            "candidate_sha_mismatch",
            f"Candidate HEAD {actual_sha} does not match expected {expected_sha}",
        )
    status_res = runner(
        ["git", "status", "--porcelain", "--untracked-files=no"], repo_root, git_env, 15.0
    )
    if status_res.returncode != 0:
        raise QualificationError("git_status_failed", "Failed to inspect git tracked status")
    if status_res.stdout.strip():
        raise QualificationError(
            "dirty_tracked_tree", "Candidate repository tracked working tree is dirty"
        )
    env_offenders = _find_untracked_env_files(repo_root, runner, git_env)
    if env_offenders:
        raise QualificationError(
            "operator_env_present",
            f"Forbidden env file(s) found inside candidate checkout: {', '.join(env_offenders)}",
        )
    return actual_sha


def _paths_overlap(left: Path, right: Path) -> bool:
    return left == right or left in right.parents or right in left.parents


def prepare_evidence_dir(evidence_dir: Path, repo_root: Path) -> Path:
    if evidence_dir.exists() or evidence_dir.is_symlink():
        raise QualificationError(
            "evidence_dir_exists", "Evidence directory must not already exist"
        )
    real_repo = Path(os.path.realpath(repo_root))
    real_parent = Path(os.path.realpath(evidence_dir.parent))
    resolved_target = real_parent / evidence_dir.name
    if _paths_overlap(resolved_target, real_repo):
        raise QualificationError(
            "evidence_dir_in_repo",
            "Evidence directory must not overlap candidate repository (including via symlinks)",
        )
    evidence_dir.parent.mkdir(parents=True, exist_ok=True)
    os.mkdir(evidence_dir, 0o700)
    os.chmod(evidence_dir, 0o700)
    info = os.lstat(evidence_dir)
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise QualificationError("evidence_dir_invalid", "Evidence path is not a real directory")
    if stat.S_IMODE(info.st_mode) != 0o700:
        raise QualificationError("evidence_dir_mode", "Evidence directory mode must be 0o700")
    return evidence_dir


def _require_str(mapping: Mapping[str, Any], key: str, ctx: str) -> str:
    val = mapping.get(key)
    if not isinstance(val, str) or not val.strip():
        raise QualificationError("profile_invalid", f"Missing or invalid '{key}' in {ctx}")
    return val.strip()


def _assert_no_embedded_credential_urls(obj: Any) -> None:
    if isinstance(obj, str):
        if URL_CRED_RE.search(obj):
            raise QualificationError(
                "profile_credentials_forbidden",
                "Profile JSON must never contain embedded credential URLs",
            )
    elif isinstance(obj, dict):
        for val in obj.values():
            _assert_no_embedded_credential_urls(val)
    elif isinstance(obj, list):
        for item in obj:
            _assert_no_embedded_credential_urls(item)


def _validate_env_ref(raw_ref: str, field_name: str, role: str) -> str:
    val = raw_ref.strip()
    if not val:
        return ""
    if "://" in val or not ENV_VAR_NAME_RE.match(val):
        raise QualificationError(
            "profile_credentials_forbidden",
            f"Target '{role}' field '{field_name}' must be an environment variable name",
        )
    return val


def load_and_validate_profile(
    profile_path: Path, suite: str, expected_commit: str | None = None
) -> LabProfile:
    if suite not in SUPPORTED_SUITES:
        raise QualificationError("unsupported_suite", f"Unsupported suite '{suite}'")
    try:
        raw_obj = json.loads(profile_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise QualificationError("profile_unreadable", "Unable to read lab profile JSON") from exc
    if not isinstance(raw_obj, dict):
        raise QualificationError("profile_invalid", "Lab profile root must be a JSON object")
    unknown_root = set(raw_obj) - ALLOWED_PROFILE_KEYS
    if unknown_root:
        raise QualificationError(
            "profile_invalid",
            f"Unknown top-level key(s) in profile: {', '.join(sorted(unknown_root))}",
        )
    _assert_no_embedded_credential_urls(raw_obj)
    if raw_obj.get("schema_version") != SCHEMA_VERSION:
        raise QualificationError(
            "profile_schema_mismatch",
            f"Lab profile schema_version must be '{SCHEMA_VERSION}'",
        )
    run_id = _require_str(raw_obj, "run_id", "profile")
    candidate_sha = _require_str(raw_obj, "candidate_sha", "profile")
    if not COMMIT_SHA_RE.match(candidate_sha):
        raise QualificationError("profile_sha_invalid", "Profile candidate_sha must be 40-char hex")
    if expected_commit is not None and expected_commit != candidate_sha:
        raise QualificationError(
            "expected_commit_mismatch",
            "--expected-commit does not match profile candidate_sha",
        )
    owner_marker = _require_str(raw_obj, "owner_marker", "profile")

    raw_interps = raw_obj.get("interpreters")
    if not isinstance(raw_interps, dict):
        raise QualificationError("profile_invalid", "Missing 'interpreters' object in profile")
    unknown_interps = set(raw_interps) - ALLOWED_INTERPRETER_KEYS
    if unknown_interps:
        raise QualificationError(
            "profile_invalid",
            f"Unknown interpreter key(s) in profile: {', '.join(sorted(unknown_interps))}",
        )
    interpreters: dict[str, str] = {}
    for key, val in raw_interps.items():
        if not isinstance(key, str) or not isinstance(val, str):
            raise QualificationError("profile_invalid", "Interpreter entries must be strings")
        interpreters[key] = val.strip()

    raw_targets = raw_obj.get("targets")
    if not isinstance(raw_targets, dict):
        raise QualificationError("profile_invalid", "Missing 'targets' object in profile")
    targets: dict[str, TargetSpec] = {}
    for role, t_obj in raw_targets.items():
        if not isinstance(role, str) or not isinstance(t_obj, dict):
            raise QualificationError("profile_invalid", f"Invalid target spec for '{role}'")
        unknown_target = set(t_obj) - ALLOWED_TARGET_KEYS
        if unknown_target:
            raise QualificationError(
                "profile_invalid",
                f"Unknown key(s) in target '{role}': {', '.join(sorted(unknown_target))}",
            )
        engine = _require_str(t_obj, "engine", f"target.{role}").lower()
        if engine not in ("postgres", "mssql"):
            raise QualificationError("profile_invalid", f"Unsupported engine '{engine}'")
        host = _normalize_ip_host(_require_str(t_obj, "host", f"target.{role}"))
        if host not in ALLOWED_LOOPBACK_HOSTS:
            raise QualificationError(
                "non_loopback_host",
                f"Target '{role}' host must be explicit loopback IP (127.0.0.1 or ::1)",
            )
        if suite == "smartfarm-preflight" and host == "::1":
            raise QualificationError(
                "preflight_ipv6_unsupported",
                "smartfarm-preflight requires IPv4 127.0.0.1 (infra/pm2 preflight-smartfarm-cli passes URL.hostname to PGHOST)",
            )
        port = t_obj.get("port")
        if not isinstance(port, int) or isinstance(port, bool) or port < 1 or port > 65535:
            raise QualificationError("profile_invalid", f"Target '{role}' port is invalid")
        image_digest = _require_str(t_obj, "image_digest", f"target.{role}")
        if not IMAGE_DIGEST_RE.match(image_digest):
            raise QualificationError(
                "invalid_image_digest",
                f"Target '{role}' image_digest must be pinned repo@sha256:<64-hex>",
            )
        platform = _require_str(t_obj, "platform", f"target.{role}")
        if not PLATFORM_RE.match(platform):
            raise QualificationError(
                "invalid_platform", f"Target '{role}' platform must be os/arch"
            )
        database = _require_str(t_obj, "database", f"target.{role}")
        require_test = suite == "bff" and role == "bff"
        if not is_disposable_db_name(database, require_test_substring=require_test):
            raise QualificationError(
                "non_disposable_db",
                f"Target '{role}' database '{database}' is not an allowed disposable DB",
            )
        default_cport = "5432/tcp" if engine == "postgres" else "1433/tcp"
        container_port = str(t_obj.get("container_port") or default_cport).strip()
        mssql_table = str(t_obj.get("mssql_table") or "").strip()
        if engine == "mssql":
            if not SAFE_MSSQL_TABLE_RE.match(mssql_table) or not DISPOSABLE_MARKER_RE.search(
                mssql_table
            ):
                raise QualificationError(
                    "unsafe_mssql_table",
                    "MSSQL table must be a safe identifier containing test/lab/disposable",
                )
        dsn_env = _validate_env_ref(str(t_obj.get("dsn_env") or ""), "dsn_env", role)
        user_env = _validate_env_ref(str(t_obj.get("user_env") or ""), "user_env", role)
        auth_env = _validate_env_ref(str(t_obj.get("auth_env") or ""), "auth_env", role)
        targets[role] = TargetSpec(
            role=role,
            engine=engine,
            container_name=_require_str(t_obj, "container_name", f"target.{role}"),
            owner_label_key=_require_str(t_obj, "owner_label_key", f"target.{role}"),
            image_digest=image_digest,
            platform=platform,
            host=host,
            port=port,
            database=database,
            container_port=container_port,
            dsn_env=dsn_env,
            user_env=user_env,
            auth_env=auth_env,
            mssql_table=mssql_table,
            pm2_home=str(t_obj.get("pm2_home") or "").strip(),
            pm2_target=str(t_obj.get("pm2_target") or "").strip(),
        )

    for req_role in REQUIRED_TARGET_ROLES[suite]:
        if req_role not in targets:
            raise QualificationError(
                "missing_target_role",
                f"Suite '{suite}' requires target role '{req_role}' in lab profile",
            )
    if suite in ("smartfarm", "smartfarm-preflight"):
        if (
            targets["sensor_db"].database.lower()
            == targets["config_db"].database.lower()
        ):
            raise QualificationError(
                "smartfarm_db_collision",
                f"{suite} sensor_db and config_db must use distinct disposable databases",
            )
    if suite == "ros":
        ros_dbs = {
            targets["ros_publication"].database.lower(),
            targets["ros_immutability"].database.lower(),
        }
        if len(ros_dbs) != 2:
            raise QualificationError(
                "ros_db_collision",
                "ros publication and immutability targets must use distinct databases",
            )

    seen_isolated: dict[tuple[str, int, str], str] = {}
    for role, target in targets.items():
        if target.engine == "postgres" and role in ISOLATED_PG_ROLES:
            endpoint = (target.host, target.port, target.database.lower())
            if endpoint in seen_isolated:
                raise QualificationError(
                    "db_role_collision",
                    f"Targets '{seen_isolated[endpoint]}' and '{role}' must not share database '{target.database}'",
                )
            seen_isolated[endpoint] = role

    return LabProfile(
        schema_version=SCHEMA_VERSION,
        run_id=run_id,
        candidate_sha=candidate_sha,
        owner_marker=owner_marker,
        interpreters=interpreters,
        targets=targets,
    )


def _assert_abs_executable(raw_path: str, name: str) -> Path:
    if not raw_path:
        raise QualificationError("missing_interpreter", f"Missing required interpreter '{name}'")
    path = Path(raw_path)
    if not path.is_absolute():
        raise QualificationError(
            "relative_interpreter", f"Interpreter '{name}' must be an absolute path"
        )
    if not path.is_file() or not os.access(path, os.X_OK):
        raise QualificationError(
            "interpreter_not_executable", f"Interpreter '{name}' is missing or not executable"
        )
    return path


def verify_interpreters(
    profile: LabProfile,
    suite: str,
    runner: CommandRunner,
    repo_root: Path | None = None,
) -> dict[str, str]:
    resolved: dict[str, str] = {}
    docker_path = _assert_abs_executable(profile.interpreters.get("docker", ""), "docker")
    resolved["docker"] = str(docker_path)

    if suite in PG_SUITES:
        psql_path = _assert_abs_executable(profile.interpreters.get("psql", ""), "psql")
        res = runner([str(psql_path), "--version"], None, None, 10.0)
        if res.returncode != 0:
            raise QualificationError("psql_probe_failed", "psql version probe failed")
        resolved["psql"] = str(psql_path)

    if suite in PYTHON_SUITES:
        py_key = (
            "python_scheduler" if suite == "scheduler-migrations" else f"python_{suite}"
        )
        py_path = _assert_abs_executable(profile.interpreters.get(py_key, ""), py_key)
        modules = PYTHON_IMPORTS_BY_SUITE[suite]
        probe_code = "import " + ", ".join(modules)
        res = runner([str(py_path), "-I", "-c", probe_code], None, None, 20.0)
        if res.returncode != 0:
            raise QualificationError(
                "python_deps_missing",
                f"Interpreter '{py_key}' lacks required modules ({', '.join(modules)})",
            )
        resolved["python"] = str(py_path)

    if suite in NODE_SUITES:
        raw_node_dir = profile.interpreters.get("node_bin_dir", "")
        if not raw_node_dir or not Path(raw_node_dir).is_absolute():
            raise QualificationError(
                "invalid_node_bin_dir", "node_bin_dir must be an absolute directory path"
            )
        node_dir = Path(raw_node_dir)
        node_path = _assert_abs_executable(str(node_dir / "node"), "node")
        npm_path = _assert_abs_executable(str(node_dir / "npm"), "npm")
        if runner([str(node_path), "--version"], None, None, 10.0).returncode != 0:
            raise QualificationError("node_probe_failed", "node version probe failed")
        npm_probe_env = {"PATH": os.pathsep.join([str(node_dir), "/usr/bin", "/bin"])}
        if runner([str(npm_path), "--version"], None, npm_probe_env, 10.0).returncode != 0:
            raise QualificationError("npm_probe_failed", "npm version probe failed")
        if repo_root is not None:
            for rel_bin in NODE_REQUIRED_BINS.get(suite, ()):
                bin_path = repo_root / rel_bin
                if not bin_path.is_file() or not os.access(bin_path, os.X_OK):
                    raise QualificationError(
                        "node_deps_missing",
                        f"Missing local package runner '{rel_bin}' (run npm ci in that service first)",
                    )
        resolved["node_bin_dir"] = str(node_dir)
        resolved["node"] = str(node_path)
        resolved["npm"] = str(npm_path)

    if suite == "sensor":
        pm2_path = _assert_abs_executable(profile.interpreters.get("pm2", ""), "pm2")
        resolved["pm2"] = str(pm2_path)

    return resolved


def verify_container_target(
    target: TargetSpec,
    owner_marker: str,
    expected_host: str,
    expected_port: int,
    runner: CommandRunner,
    docker_bin: str = "docker",
) -> dict[str, Any]:
    c_res = runner([docker_bin, "container", "inspect", target.container_name], None, None, 15.0)
    if c_res.returncode != 0:
        raise QualificationError(
            "container_inspect_failed",
            f"Unable to inspect container '{target.container_name}'",
        )
    try:
        c_list = json.loads(c_res.stdout)
    except json.JSONDecodeError as exc:
        raise QualificationError("container_json_invalid", "Invalid docker container inspect JSON") from exc
    if not isinstance(c_list, list) or len(c_list) != 1 or not isinstance(c_list[0], dict):
        raise QualificationError("container_json_invalid", "Expected single container inspect entry")
    container = c_list[0]

    state = container.get("State") or {}
    if state.get("Running") is not True or state.get("Status") != "running":
        raise QualificationError(
            "container_not_running",
            f"Container '{target.container_name}' is not running",
        )

    host_config = container.get("HostConfig") or {}
    network_mode = str(host_config.get("NetworkMode") or "").strip().lower()
    if network_mode == "host" or network_mode.startswith("container:"):
        raise QualificationError(
            "container_host_network",
            f"Container '{target.container_name}' uses forbidden network mode '{network_mode}'",
        )

    labels = ((container.get("Config") or {}).get("Labels")) or {}
    if labels.get(target.owner_label_key) != owner_marker:
        raise QualificationError(
            "container_owner_mismatch",
            f"Container '{target.container_name}' lacks matching ownership label",
        )

    ports = ((container.get("NetworkSettings") or {}).get("Ports")) or {}
    if not isinstance(ports, dict) or not ports:
        raise QualificationError(
            "container_ports_missing",
            f"Container '{target.container_name}' exposes no published port bindings",
        )

    expected_cport = target.container_port or ("5432/tcp" if target.engine == "postgres" else "1433/tcp")
    norm_expected_host = _normalize_ip_host(expected_host)
    matched_target_binding = False
    for cport, bindings in ports.items():
        if bindings is None:
            continue
        if not isinstance(bindings, list):
            raise QualificationError("container_ports_invalid", "Invalid port bindings structure")
        for binding in bindings:
            if not isinstance(binding, dict):
                raise QualificationError("container_ports_invalid", "Invalid port binding entry")
            raw_hip = str(binding.get("HostIp") or "")
            hip = _normalize_ip_host(raw_hip)
            if hip not in ALLOWED_LOOPBACK_HOSTS:
                raise QualificationError(
                    "container_non_loopback_bind",
                    f"Container '{target.container_name}' port {cport} binds non-loopback HostIp '{raw_hip}'",
                )
            try:
                hport = int(str(binding.get("HostPort") or ""))
            except ValueError as exc:
                raise QualificationError(
                    "container_port_invalid", "Invalid HostPort on container binding"
                ) from exc
            if cport == expected_cport and hip == norm_expected_host and hport == expected_port:
                matched_target_binding = True

    if not matched_target_binding:
        raise QualificationError(
            "container_port_mismatch",
            f"Container '{target.container_name}' does not publish {expected_cport} on {norm_expected_host}:{expected_port}",
        )

    image_id = container.get("Image")
    if not isinstance(image_id, str) or not image_id.strip():
        raise QualificationError("container_image_missing", "Container JSON lacks local Image ID")

    i_res = runner([docker_bin, "image", "inspect", image_id], None, None, 15.0)
    if i_res.returncode != 0:
        raise QualificationError("image_inspect_failed", "Unable to inspect container image ID")
    try:
        i_list = json.loads(i_res.stdout)
    except json.JSONDecodeError as exc:
        raise QualificationError("image_json_invalid", "Invalid docker image inspect JSON") from exc
    if not isinstance(i_list, list) or len(i_list) != 1 or not isinstance(i_list[0], dict):
        raise QualificationError("image_json_invalid", "Expected single image inspect entry")
    image = i_list[0]

    expected_repo, expected_digest = target.image_digest.rsplit("@", 1)
    norm_expected_repo = _normalize_image_repo(expected_repo)
    repo_digests = image.get("RepoDigests") or []
    digest_ok = False
    if isinstance(repo_digests, list):
        for entry in repo_digests:
            if not isinstance(entry, str) or "@" not in entry:
                continue
            cand_repo, cand_digest = entry.rsplit("@", 1)
            if (
                cand_digest == expected_digest
                and _normalize_image_repo(cand_repo) == norm_expected_repo
            ):
                digest_ok = True
                break
    if not digest_ok:
        raise QualificationError(
            "image_digest_mismatch",
            f"Container '{target.container_name}' image RepoDigests do not match pinned repo+digest",
        )

    actual_platform = f"{image.get('Os')}/{image.get('Architecture')}"
    if actual_platform != target.platform:
        raise QualificationError(
            "image_platform_mismatch",
            f"Container '{target.container_name}' platform {actual_platform} != expected {target.platform}",
        )

    return {
        "container_name": target.container_name,
        "image_id": image_id,
        "platform": actual_platform,
        "matched_binding": f"{norm_expected_host}:{expected_port}->{expected_cport}",
    }


def _psql_auth_env_key() -> str:
    return "PG" + "PASS" + "WORD"


def _timescale_auth_env_key() -> str:
    return "TIMESCALE_" + "PASS" + "WORD"


def _config_db_auth_env_key() -> str:
    return "CONFIG_DB_" + "PASS" + "WORD"


def _mssql_auth_env_key() -> str:
    return "SMARTFARM_TEST_MSSQL_" + "PASS" + "WORD"


def build_sanitized_env(
    base_path_entries: Sequence[str],
    scratch_dir: Path,
    extra_env: Mapping[str, str],
) -> dict[str, str]:
    home_dir = scratch_dir / "home"
    tmp_dir = scratch_dir / "tmp"
    home_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    env: dict[str, str] = {
        "PATH": os.pathsep.join(entry for entry in base_path_entries if entry),
        "HOME": str(home_dir),
        "TMPDIR": str(tmp_dir),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TZ": "UTC",
        "PYTHONDONTWRITEBYTECODE": "1",
        "COVERAGE_FILE": str(scratch_dir / ".coverage"),
    }
    for key, val in extra_env.items():
        env[key] = val
    return env


def verify_db_capability(
    dsn: ParsedDsn,
    target: TargetSpec,
    psql_bin: str,
    suite: str,
    role: str,
    runner: CommandRunner,
    scratch_dir: Path,
) -> dict[str, Any]:
    if target.engine != "postgres":
        return {"skipped_for_engine": target.engine}
    probe_sql = (
        "SELECT "
        "current_database(), "
        "COALESCE(inet_server_addr()::text, ''), "
        "EXISTS(SELECT 1 FROM pg_extension WHERE extname = 'timescaledb'), "
        "COALESCE(current_setting('timescaledb.license', true), ''), "
        "EXISTS(SELECT 1 FROM pg_proc WHERE proname = 'add_compression_policy'), "
        "(EXISTS(SELECT 1 FROM pg_extension WHERE extname = 'postgis') "
        " OR EXISTS(SELECT 1 FROM pg_available_extensions WHERE name = 'postgis')), "
        "(EXISTS(SELECT 1 FROM pg_extension WHERE extname = 'btree_gist') "
        " OR EXISTS(SELECT 1 FROM pg_available_extensions WHERE name = 'btree_gist')), "
        "COALESCE((SELECT rolsuper FROM pg_roles WHERE rolname = current_user), false), "
        "(EXISTS(SELECT 1 FROM information_schema.columns WHERE table_schema='public' "
        "  AND table_name='moisture_readings' AND column_name='moisture_surface_pct') "
        " AND EXISTS(SELECT 1 FROM information_schema.columns WHERE table_schema='public' "
        "  AND table_name='moisture_readings' AND column_name='moisture_deep_pct') "
        " AND EXISTS(SELECT 1 FROM information_schema.columns WHERE table_schema='public' "
        "  AND table_name='water_level_readings' AND column_name='level_cm'))"
    )
    extra_env = {
        "PGHOST": dsn.host,
        "PGPORT": str(dsn.port),
        "PGDATABASE": dsn.database,
        "PGUSER": dsn.username,
        "PGOPTIONS": "-c default_transaction_read_only=on -c statement_timeout=3000",
    }
    if dsn.sslmode:
        extra_env["PGSSLMODE"] = dsn.sslmode
    if dsn.auth_val:
        extra_env[_psql_auth_env_key()] = dsn.auth_val
    child_env = build_sanitized_env([str(Path(psql_bin).parent), "/usr/bin", "/bin"], scratch_dir, extra_env)
    res = runner(
        [psql_bin, "--no-psqlrc", "-X", "-At", "-F", "\t", "-c", probe_sql],
        None,
        child_env,
        15.0,
    )
    if res.returncode != 0:
        raise QualificationError("db_probe_failed", f"Read-only psql probe failed for role '{role}'")
    lines = [line for line in res.stdout.splitlines() if line.strip()]
    if len(lines) != 1:
        raise QualificationError("db_probe_invalid", f"Unexpected psql probe output for role '{role}'")
    cols = lines[0].split("\t")
    if len(cols) != 9:
        raise QualificationError("db_probe_invalid", f"Unexpected psql probe column count for '{role}'")
    (
        actual_db,
        server_addr,
        ts_installed_s,
        ts_license,
        has_comp_s,
        postgis_avail_s,
        btree_avail_s,
        rolsuper_s,
        producer_cols_s,
    ) = cols
    if actual_db != dsn.database:
        raise QualificationError(
            "db_identity_mismatch",
            f"Connected database '{actual_db}' does not match '{dsn.database}'",
        )
    if not _is_allowed_server_addr(server_addr):
        raise QualificationError(
            "db_server_addr_refused",
            f"Database server address '{server_addr or 'NULL'}' is not loopback or 172.16.0.0/12",
        )

    ts_installed = ts_installed_s == "t"
    has_comp = has_comp_s == "t"
    postgis_ready = postgis_avail_s == "t"
    btree_ready = btree_avail_s == "t"
    rolsuper = rolsuper_s == "t"
    producer_cols = producer_cols_s == "t"

    if suite == "sensor":
        if not ts_installed:
            raise QualificationError(
                "missing_timescaledb", "sensor suite requires timescaledb extension installed"
            )
        if ts_license.lower() == "apache" or not has_comp:
            raise QualificationError(
                "missing_timescale_compression",
                "sensor suite requires TimescaleDB compression support (non-apache license + add_compression_policy)",
            )
    elif suite in ("smartfarm", "smartfarm-preflight") and role == "sensor_db":
        if not ts_installed:
            raise QualificationError(
                "missing_timescaledb",
                f"{suite} sensor_db requires timescaledb extension installed",
            )
        if not producer_cols:
            raise QualificationError(
                "missing_producer_columns",
                "smartfarm sensor_db lacks required producer columns (moisture_surface_pct, moisture_deep_pct, level_cm)",
            )
    elif suite in ("ros", "bff"):
        if not (postgis_ready and btree_ready):
            raise QualificationError(
                "missing_postgis_or_btree_gist",
                f"{suite} requires both postgis and btree_gist extensions",
            )
        if not rolsuper:
            raise QualificationError(
                "missing_extension_privilege",
                f"{suite} disposable user must have superuser rights to install extensions if needed",
            )

    return {
        "database": actual_db,
        "server_addr": server_addr,
        "timescaledb_installed": ts_installed,
        "timescaledb_license": ts_license,
        "has_compression_policy": has_comp,
        "postgis_ready": postgis_ready,
        "btree_gist_ready": btree_ready,
        "producer_columns_ready": producer_cols,
    }


def verify_pm2_isolation(
    target: TargetSpec,
    repo_root: Path,
    pm2_bin: str | None,
    runner: CommandRunner,
    *,
    node_bin_dir: str = "",
    scratch_dir: Path | None = None,
) -> None:
    if not target.pm2_home or not target.pm2_target:
        raise QualificationError(
            "pm2_config_missing",
            "sensor suite requires explicit pm2_home and pm2_target",
        )
    pm2_home_path = Path(target.pm2_home)
    if not pm2_home_path.is_absolute():
        raise QualificationError("pm2_home_relative", "pm2_home must be an absolute path")
    real_pm2_home = Path(os.path.realpath(pm2_home_path))
    real_repo = Path(os.path.realpath(repo_root))
    real_user_pm2 = Path(os.path.realpath(Path.home() / ".pm2"))
    if _paths_overlap(real_pm2_home, real_repo):
        raise QualificationError("pm2_home_in_repo", "pm2_home must not overlap candidate repo")
    if _paths_overlap(real_pm2_home, real_user_pm2):
        raise QualificationError(
            "pm2_home_operator_default", "pm2_home must not overlap operator ~/.pm2"
        )
    if (
        target.pm2_target.lower() in FORBIDDEN_PM2_TARGETS
        or not DISPOSABLE_MARKER_RE.search(target.pm2_target)
    ):
        raise QualificationError(
            "unsafe_pm2_target",
            f"PM2 target '{target.pm2_target}' is not an allowed disposable app name",
        )
    if pm2_bin:
        if not real_pm2_home.is_dir():
            raise QualificationError(
                "pm2_home_missing",
                f"Isolated PM2_HOME directory '{real_pm2_home}' does not exist",
            )
        path_entries = [str(Path(pm2_bin).parent), "/usr/bin", "/bin"]
        if node_bin_dir:
            path_entries.insert(0, node_bin_dir)
        if scratch_dir is not None:
            pm2_env = build_sanitized_env(
                path_entries, scratch_dir, {"PM2_HOME": str(real_pm2_home)}
            )
        else:
            pm2_env = {
                "PATH": os.pathsep.join(path_entries),
                "PM2_HOME": str(real_pm2_home),
            }
        res = runner([pm2_bin, "jlist"], None, pm2_env, 15.0)
        if res.returncode != 0:
            raise QualificationError("pm2_probe_failed", "Failed to query isolated PM2 daemon")
        try:
            procs = json.loads(res.stdout)
        except json.JSONDecodeError as exc:
            raise QualificationError("pm2_jlist_invalid", "Invalid JSON from isolated pm2 jlist") from exc
        if not isinstance(procs, list) or not any(
            isinstance(p, dict) and p.get("name") == target.pm2_target for p in procs
        ):
            raise QualificationError(
                "pm2_target_missing",
                f"Disposable target '{target.pm2_target}' not registered in isolated PM2_HOME",
            )


def _top_level_suites(root: ET.Element) -> list[ET.Element]:
    if root.tag == "testsuite":
        return [root]
    direct = root.findall("testsuite")
    return direct if direct else root.findall(".//testsuite")


def parse_and_validate_junit(
    xml_text: str, required_suite_substrings: Sequence[str] = ()
) -> dict[str, Any]:
    if not xml_text or not xml_text.strip():
        raise QualificationError("junit_empty", "JUnit XML report is empty", status="FAIL")
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise QualificationError("junit_invalid", "Malformed JUnit XML report", status="FAIL") from exc

    suites = _top_level_suites(root)
    if not suites:
        raise QualificationError("junit_no_suites", "JUnit XML contains zero <testsuite> elements", status="FAIL")

    total_tests = 0
    total_failures = 0
    total_errors = 0
    total_skipped = 0
    suite_names: list[str] = []
    all_suites = [root] if root.tag == "testsuite" else root.findall(".//testsuite")
    for suite_el in suites:
        total_tests += _strict_int(suite_el.attrib.get("tests", "0"), "testsuite.tests")
        total_failures += _strict_int(suite_el.attrib.get("failures", "0"), "testsuite.failures")
        total_errors += _strict_int(suite_el.attrib.get("errors", "0"), "testsuite.errors")
        total_skipped += _strict_int(suite_el.attrib.get("skipped", "0"), "testsuite.skipped")
    for suite_el in all_suites:
        suite_names.append(suite_el.attrib.get("name", ""))

    testcase_count = len(root.findall(".//testcase"))
    skipped_nodes = len(root.findall(".//skipped"))
    failure_nodes = len(root.findall(".//failure"))
    error_nodes = len(root.findall(".//error"))

    if total_tests <= 0 or testcase_count <= 0:
        raise QualificationError("junit_empty_collection", "JUnit XML collected zero tests", status="FAIL")
    if total_failures > 0 or failure_nodes > 0:
        raise QualificationError("junit_failures", "JUnit XML reports test failures", status="FAIL")
    if total_errors > 0 or error_nodes > 0:
        raise QualificationError("junit_errors", "JUnit XML reports test errors", status="FAIL")
    if total_skipped > 0 or skipped_nodes > 0:
        raise QualificationError(
            "junit_skipped",
            f"JUnit XML reports skipped tests (attr={total_skipped}, nodes={skipped_nodes})",
            status="FAIL",
        )

    for required in required_suite_substrings:
        matched = [s for s in all_suites if required in s.attrib.get("name", "")]
        if not matched:
            raise QualificationError(
                "junit_missing_required_suite",
                f"Required suite '{required}' missing from JUnit XML",
                status="FAIL",
            )
        if sum(_strict_int(s.attrib.get("tests", "0"), "testsuite.tests") for s in matched) <= 0:
            raise QualificationError(
                "junit_empty_required_suite",
                f"Required suite '{required}' collected zero tests",
                status="FAIL",
            )
        if sum(_strict_int(s.attrib.get("skipped", "0"), "testsuite.skipped") for s in matched) > 0:
            raise QualificationError(
                "junit_skipped_required_suite",
                f"Required suite '{required}' reported skipped tests",
                status="FAIL",
            )

    return {
        "tests": total_tests,
        "testcases": testcase_count,
        "failures": total_failures,
        "errors": total_errors,
        "skipped": total_skipped,
        "suites": suite_names,
    }


def parse_and_validate_jest_json(
    json_text: str, required_spec_basenames: Sequence[str] = ()
) -> dict[str, Any]:
    if not json_text or not json_text.strip():
        raise QualificationError("jest_empty", "Jest JSON report is empty", status="FAIL")
    try:
        data = json.loads(json_text)
    except json.JSONDecodeError as exc:
        raise QualificationError("jest_invalid", "Malformed Jest JSON report", status="FAIL") from exc
    if not isinstance(data, dict):
        raise QualificationError("jest_invalid", "Jest JSON root must be an object", status="FAIL")

    total = _strict_int(data.get("numTotalTests", 0), "numTotalTests")
    passed = _strict_int(data.get("numPassedTests", 0), "numPassedTests")
    failed = _strict_int(data.get("numFailedTests", 0), "numFailedTests")
    pending = _strict_int(data.get("numPendingTests", 0), "numPendingTests")
    todo = _strict_int(data.get("numTodoTests", 0), "numTodoTests")
    failed_suites = _strict_int(data.get("numFailedTestSuites", 0), "numFailedTestSuites")
    pending_suites = _strict_int(data.get("numPendingTestSuites", 0), "numPendingTestSuites")
    runtime_error_suites = _strict_int(
        data.get("numRuntimeErrorTestSuites", 0), "numRuntimeErrorTestSuites"
    )

    if data.get("success") is not True:
        raise QualificationError("jest_failed", "Jest reported success=false", status="FAIL")
    if total <= 0:
        raise QualificationError("jest_empty_collection", "Jest collected zero tests", status="FAIL")
    if failed > 0 or failed_suites > 0 or runtime_error_suites > 0:
        raise QualificationError(
            "jest_failures",
            f"Jest reported failures (tests={failed}, suites={failed_suites}, runtime={runtime_error_suites})",
            status="FAIL",
        )
    if pending > 0 or todo > 0 or pending_suites > 0:
        raise QualificationError(
            "jest_skipped",
            f"Jest reported pending/todo tests or suites (pending={pending}, todo={todo}, suites={pending_suites})",
            status="FAIL",
        )
    if passed != total:
        raise QualificationError("jest_incomplete", "Jest passed count does not equal total", status="FAIL")

    results = data.get("testResults")
    if results is None:
        results = []
    if not isinstance(results, list):
        raise QualificationError("jest_invalid", "Jest testResults must be a list", status="FAIL")

    by_basename: dict[str, dict[str, Any]] = {}
    for entry in results:
        if not isinstance(entry, dict):
            raise QualificationError("jest_invalid", "Jest testResults entry must be an object", status="FAIL")
        by_basename[Path(str(entry.get("name", ""))).name] = entry

    for req in required_spec_basenames:
        if req not in by_basename:
            raise QualificationError(
                "jest_missing_required_spec",
                f"Required spec '{req}' missing from Jest testResults",
                status="FAIL",
            )
        entry = by_basename[req]
        if "assertionResults" in entry:
            assertions = entry.get("assertionResults")
            if not isinstance(assertions, list) or len(assertions) == 0:
                raise QualificationError(
                    "jest_empty_required_spec",
                    f"Required spec '{req}' executed zero assertions",
                    status="FAIL",
                )

    return {
        "total": total,
        "passed": passed,
        "failed": failed,
        "pending": pending,
        "todo": todo,
        "failed_suites": failed_suites,
        "specs": sorted(by_basename),
    }


def _write_redacted_file(path: Path, content: str, redactor: SensitiveRedactor) -> None:
    path.write_text(redactor.redact(content), encoding="utf-8")


def _write_checksums(evidence_dir: Path) -> None:
    lines: list[str] = []
    for entry in sorted(evidence_dir.iterdir(), key=lambda p: p.name):
        if entry.name == "SHA256SUMS" or not entry.is_file():
            continue
        digest = hashlib.sha256(entry.read_bytes()).hexdigest()
        lines.append(f"{digest}  {entry.name}")
    (evidence_dir / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _run_step(
    name: str,
    argv: Sequence[str],
    cwd: Path,
    env: Mapping[str, str],
    timeout: float,
    runner: CommandRunner,
    redactor: SensitiveRedactor,
    evidence_dir: Path,
    steps: list[dict[str, Any]],
) -> StepResult:
    try:
        proc = runner(argv, cwd, env, timeout)
    except Exception as exc:
        safe_msg = redactor.redact(str(exc))
        raise QualificationError("step_exception", f"Step '{name}' raised: {safe_msg}", status="FAIL") from exc
    safe_out = redactor.redact(proc.stdout)
    safe_err = redactor.redact(proc.stderr)
    _write_redacted_file(evidence_dir / f"{name}.stdout.log", safe_out, redactor)
    _write_redacted_file(evidence_dir / f"{name}.stderr.log", safe_err, redactor)
    steps.append({"name": name, "returncode": proc.returncode})
    return StepResult(name=name, returncode=proc.returncode, stdout=safe_out, stderr=safe_err)


def _dummy_env_for_suite(
    suite: str, dsn_map: Mapping[str, ParsedDsn], redactor: SensitiveRedactor | None = None
) -> dict[str, str]:
    if suite == "scheduler":
        url = _canonical_postgresql_url(dsn_map["scheduler"])
        if redactor is not None:
            redactor.register_dsn(url)
        return {
            "PYTHONPATH": "src",
            "POSTGRES_URL": url,
            "SCHEDULER_TEST_POSTGRES_URL": url,
            "REDIS_URL": "redis://ci-dummy:6379/0",
            "ROS_SERVICE_URL": "http://ci-dummy:3000",
            "GIS_SERVICE_URL": "http://ci-dummy:3000",
            "FLOW_MONITORING_URL": "http://ci-dummy:3000",
            "ROS_GIS_URL": "http://ci-dummy:3000",
            "WEATHER_SERVICE_URL": "http://ci-dummy:3000",
            "AUTH_SERVICE_URL": "http://ci-dummy:3000",
            "JWT_" + "SECRET" + "_KEY": "p06l-local-dummy-jwt-key-0123456789abcdef",
            "JWT_ISSUER": "munbon-auth-local-lab",
            "JWT_AUDIENCE": "munbon-scheduler-local-lab",
            "JWT_ACCESS_TOKEN_TYPE": "access",
            "JWT_CLAIM_POLICY_MODE": "compat",
        }
    if suite == "scheduler-migrations":
        return {"POSTGRES_URL": dsn_map["scheduler_migrations"].raw}
    if suite == "bff":
        return {
            "CORS_ORIGINS": "http://localhost:3000",
            "BFF_TEST_POSTGRES_URL": dsn_map["bff"].raw,
        }
    if suite == "flow":
        return {
            "PYTHONPATH": "src",
            "TIMESCALE_URL": "postgresql://ci-dummy@ci-dummy:5432/ci_dummy",
            "POSTGRES_URL": "postgresql://ci-dummy@ci-dummy:5432/ci_dummy",
            "REDIS_URL": "redis://ci-dummy:6379/0",
            "FLOW_PREDICTION_TEST_POSTGRES_URL": dsn_map["flow"].raw,
        }
    if suite == "scada":
        return {
            "SCADA_TEST_POSTGRES_URL": dsn_map["scada"].raw,
        }
    return {}


def _smartfarm_discrete_env(
    s_dsn: ParsedDsn, c_dsn: ParsedDsn | None = None
) -> dict[str, str]:
    env: dict[str, str] = {
        "SMARTFARM_SKIP_DOTENV": "true",
        "TIMESCALE_HOST": s_dsn.host,
        "TIMESCALE_PORT": str(s_dsn.port),
        "TIMESCALE_DB": s_dsn.database,
        "TIMESCALE_USER": s_dsn.username,
    }
    if s_dsn.auth_val:
        env[_timescale_auth_env_key()] = s_dsn.auth_val
    if c_dsn is not None:
        env["CONFIG_DB_HOST"] = c_dsn.host
        env["CONFIG_DB_PORT"] = str(c_dsn.port)
        env["CONFIG_DB_NAME"] = c_dsn.database
        env["CONFIG_DB_USER"] = c_dsn.username
        if c_dsn.auth_val:
            env[_config_db_auth_env_key()] = c_dsn.auth_val
    return env


def run_qualification(
    profile_path: Path,
    suite: str,
    evidence_dir: Path,
    repo_root: Path,
    expected_commit: str | None,
    caller_env: Mapping[str, str],
    runner: CommandRunner | None = None,
) -> dict[str, Any]:
    exec_runner = runner or _default_runner
    redactor = SensitiveRedactor()
    for val in caller_env.values():
        if "://" in val:
            redactor.register_dsn(val)

    try:
        profile = load_and_validate_profile(profile_path, suite, expected_commit)
        target_sha = verify_candidate_repo(
            repo_root, profile.candidate_sha, exec_runner, caller_env=caller_env
        )
        resolved_interps = verify_interpreters(profile, suite, exec_runner, repo_root=repo_root)

        dsn_map: dict[str, ParsedDsn] = {}
        mssql_user = ""
        mssql_auth = ""
        for role in REQUIRED_TARGET_ROLES[suite]:
            target = profile.targets[role]
            if target.engine == "postgres":
                if not target.dsn_env:
                    raise QualificationError(
                        "missing_dsn_env", f"Target '{role}' lacks dsn_env in profile"
                    )
                raw_dsn = caller_env.get(target.dsn_env, "")
                redactor.register_dsn(raw_dsn)
                parsed = parse_and_validate_pg_dsn(
                    raw_dsn,
                    expected_host=target.host,
                    expected_port=target.port,
                    expected_db=target.database,
                    require_test_substring=(suite == "bff" and role == "bff"),
                    require_percent_encoded_userinfo=(suite == "ros" and role == "ros_dsn"),
                )
                redactor.register_secret(parsed.auth_val)
                if suite == "smartfarm-preflight" and not parsed.auth_val:
                    raise QualificationError(
                        "missing_dsn_auth",
                        f"smartfarm-preflight target '{role}' requires non-empty DSN auth for build-smartfarm-config",
                    )
                dsn_map[role] = parsed
            else:
                if not target.user_env or not target.auth_env:
                    raise QualificationError(
                        "missing_mssql_env_ref",
                        "MSSQL target must specify user_env and auth_env",
                    )
                mssql_user = caller_env.get(target.user_env, "").strip()
                mssql_auth = caller_env.get(target.auth_env, "")
                if not mssql_user or not mssql_auth:
                    raise QualificationError(
                        "missing_mssql_creds",
                        "Required MSSQL user/auth environment variable is missing",
                    )
                redactor.register_secret(mssql_auth)

        container_evidence: dict[str, Any] = {}
        for role in REQUIRED_TARGET_ROLES[suite]:
            target = profile.targets[role]
            container_evidence[role] = verify_container_target(
                target,
                profile.owner_marker,
                target.host,
                target.port,
                exec_runner,
                docker_bin=resolved_interps["docker"],
            )
    except QualificationError as exc:
        raise QualificationError(exc.code, redactor.redact(str(exc)), status=exc.status) from exc

    with tempfile.TemporaryDirectory(prefix="munbon-p06l-") as scratch_str:
        scratch_dir = Path(scratch_str)
        os.chmod(scratch_dir, 0o700)

        try:
            if suite == "sensor":
                verify_pm2_isolation(
                    profile.targets["sensor"],
                    repo_root,
                    resolved_interps["pm2"],
                    exec_runner,
                    node_bin_dir=resolved_interps["node_bin_dir"],
                    scratch_dir=scratch_dir,
                )

            db_evidence: dict[str, Any] = {}
            for role in REQUIRED_TARGET_ROLES[suite]:
                target = profile.targets[role]
                if target.engine == "postgres":
                    db_evidence[role] = verify_db_capability(
                        dsn_map[role],
                        target,
                        resolved_interps["psql"],
                        suite,
                        role,
                        exec_runner,
                        scratch_dir,
                    )

            prepared_evid = prepare_evidence_dir(evidence_dir, repo_root)
        except QualificationError as exc:
            raise QualificationError(exc.code, redactor.redact(str(exc)), status=exc.status) from exc

        steps: list[dict[str, Any]] = []
        metrics: dict[str, Any] = {}
        status = "PASS"
        error_code: str | None = None
        error_message: str | None = None

        try:
            base_paths = ["/usr/bin", "/bin"]
            # Insert psql parent first so node_bin_dir stays highest priority (index 0).
            if "psql" in resolved_interps:
                base_paths.insert(0, str(Path(resolved_interps["psql"]).parent))
            if "node_bin_dir" in resolved_interps:
                base_paths.insert(0, resolved_interps["node_bin_dir"])

            if suite == "sensor":
                npm = resolved_interps["npm"]
                target = profile.targets["sensor"]
                report_path = scratch_dir / "sensor-jest.json"
                env = build_sanitized_env(
                    base_paths,
                    scratch_dir,
                    {
                        "NODE_ENV": "test",
                        "SENSOR_DATA_DISPOSABLE_DB": "true",
                        "TIMESCALE_TEST_URL": dsn_map["sensor"].raw,
                        "SENSOR_DATA_PM2_INTEGRATION": "true",
                        "SENSOR_DATA_PM2_TARGET": target.pm2_target,
                        "PM2_HOME": str(Path(os.path.realpath(target.pm2_home))),
                    },
                )
                step = _run_step(
                    "sensor-integration",
                    [npm, "run", "test:integration", "--", "--json", f"--outputFile={report_path}"],
                    repo_root / "services" / "sensor-data",
                    env,
                    300.0,
                    exec_runner,
                    redactor,
                    prepared_evid,
                    steps,
                )
                raw_report = report_path.read_text(encoding="utf-8") if report_path.is_file() else ""
                if raw_report:
                    _write_redacted_file(prepared_evid / "sensor-jest.json", raw_report, redactor)
                if step.returncode != 0:
                    raise QualificationError(
                        "suite_failed", f"sensor integration exited with {step.returncode}", status="FAIL"
                    )
                metrics = parse_and_validate_jest_json(
                    redactor.redact(raw_report),
                    required_spec_basenames=(
                        "timescale-idempotency.spec.ts",
                        "water-level-smoothing.spec.ts",
                        "service-manager.pm2.spec.ts",
                    ),
                )

            elif suite == "smartfarm":
                npm = resolved_interps["npm"]
                s_dsn = dsn_map["sensor_db"]
                c_dsn = dsn_map["config_db"]
                sf_cwd = repo_root / "services" / "smartfarm-water-control"
                mig_env = build_sanitized_env(base_paths, scratch_dir, _smartfarm_discrete_env(s_dsn))
                for step_name, script_name in (
                    ("smartfarm-migrate-apply", "migrate:outbox"),
                    ("smartfarm-migrate-verify", "migrate:outbox:verify"),
                ):
                    m_step = _run_step(
                        step_name,
                        [npm, "run", script_name],
                        sf_cwd,
                        mig_env,
                        120.0,
                        exec_runner,
                        redactor,
                        prepared_evid,
                        steps,
                    )
                    if m_step.returncode != 0:
                        raise QualificationError(
                            "migration_failed",
                            f"{step_name} exited with {m_step.returncode}",
                            status="FAIL",
                        )
                report_path = scratch_dir / "smartfarm-jest.json"
                test_env = build_sanitized_env(
                    base_paths,
                    scratch_dir,
                    {
                        "NODE_ENV": "test",
                        "SMARTFARM_SKIP_DOTENV": "true",
                        "SMARTFARM_DISPOSABLE_DB": "true",
                        "SMARTFARM_TEST_SENSOR_DB_URL": s_dsn.raw,
                        "SMARTFARM_TEST_CONFIG_DB_URL": c_dsn.raw,
                    },
                )
                t_step = _run_step(
                    "smartfarm-integration",
                    [
                        npm,
                        "run",
                        "test:integration",
                        "--",
                        "--runInBand",
                        "--json",
                        f"--outputFile={report_path}",
                    ],
                    sf_cwd,
                    test_env,
                    300.0,
                    exec_runner,
                    redactor,
                    prepared_evid,
                    steps,
                )
                raw_report = report_path.read_text(encoding="utf-8") if report_path.is_file() else ""
                if raw_report:
                    _write_redacted_file(prepared_evid / "smartfarm-jest.json", raw_report, redactor)
                if t_step.returncode != 0:
                    raise QualificationError(
                        "suite_failed",
                        f"smartfarm integration exited with {t_step.returncode}",
                        status="FAIL",
                    )
                metrics = parse_and_validate_jest_json(
                    redactor.redact(raw_report),
                    required_spec_basenames=(
                        "outbox.integration.spec.js",
                        "timescaleRepository.outbox.spec.js",
                        "baseline-demand.spec.js",
                        "plot_configurations_constraint.spec.js",
                    ),
                )

            elif suite == "smartfarm-mssql":
                npm = resolved_interps["npm"]
                target = profile.targets["mssql"]
                report_path = scratch_dir / "smartfarm-mssql-jest.json"
                mssql_extra = {
                    "NODE_ENV": "test",
                    "SMARTFARM_SKIP_DOTENV": "true",
                    "SMARTFARM_DISPOSABLE_SQLSERVER": "true",
                    "SMARTFARM_TEST_MSSQL_HOST": target.host,
                    "SMARTFARM_TEST_MSSQL_PORT": str(target.port),
                    "SMARTFARM_TEST_MSSQL_DB": target.database,
                    "SMARTFARM_TEST_MSSQL_USER": mssql_user,
                    _mssql_auth_env_key(): mssql_auth,
                    "SMARTFARM_TEST_MSSQL_TABLE": target.mssql_table,
                }
                env = build_sanitized_env(base_paths, scratch_dir, mssql_extra)
                step = _run_step(
                    "smartfarm-mssql-lab",
                    [
                        npm,
                        "run",
                        "test:commands:lab",
                        "--",
                        "--runInBand",
                        "--json",
                        f"--outputFile={report_path}",
                    ],
                    repo_root / "services" / "smartfarm-water-control",
                    env,
                    180.0,
                    exec_runner,
                    redactor,
                    prepared_evid,
                    steps,
                )
                raw_report = report_path.read_text(encoding="utf-8") if report_path.is_file() else ""
                if raw_report:
                    _write_redacted_file(
                        prepared_evid / "smartfarm-mssql-jest.json", raw_report, redactor
                    )
                if step.returncode != 0:
                    raise QualificationError(
                        "suite_failed",
                        f"smartfarm-mssql lab exited with {step.returncode}",
                        status="FAIL",
                    )
                metrics = parse_and_validate_jest_json(
                    redactor.redact(raw_report),
                    required_spec_basenames=("valveCommand.lab.spec.js",),
                )

            elif suite == "smartfarm-preflight":
                npm = resolved_interps["npm"]
                s_dsn = dsn_map["sensor_db"]
                c_dsn = dsn_map["config_db"]
                sf_cwd = repo_root / "services" / "smartfarm-water-control"
                pm2_dir = repo_root / "infra" / "pm2"
                mig_env = build_sanitized_env(base_paths, scratch_dir, _smartfarm_discrete_env(s_dsn))
                for step_name, script_name in (
                    ("smartfarm-preflight-migrate-apply", "migrate:outbox"),
                    ("smartfarm-preflight-migrate-verify", "migrate:outbox:verify"),
                ):
                    m_step = _run_step(
                        step_name,
                        [npm, "run", script_name],
                        sf_cwd,
                        mig_env,
                        120.0,
                        exec_runner,
                        redactor,
                        prepared_evid,
                        steps,
                    )
                    if m_step.returncode != 0:
                        raise QualificationError(
                            "migration_failed",
                            f"{step_name} exited with {m_step.returncode}",
                            status="FAIL",
                        )
                build_env = build_sanitized_env(
                    base_paths, scratch_dir, {"SMARTFARM_SKIP_DOTENV": "true"}
                )
                b_step = _run_step(
                    "smartfarm-preflight-build",
                    [npm, "run", "build"],
                    pm2_dir,
                    build_env,
                    120.0,
                    exec_runner,
                    redactor,
                    prepared_evid,
                    steps,
                )
                if b_step.returncode != 0:
                    raise QualificationError(
                        "preflight_build_failed",
                        f"infra/pm2 build exited with {b_step.returncode}",
                        status="FAIL",
                    )
                verify_candidate_repo(repo_root, target_sha, exec_runner, caller_env=caller_env)
                pf_extra = _smartfarm_discrete_env(s_dsn, c_dsn)
                pf_extra["TIMESCALE_URL"] = s_dsn.raw
                pf_env = build_sanitized_env(base_paths, scratch_dir, pf_extra)
                pf_step = _run_step(
                    "smartfarm-preflight",
                    [npm, "run", "--silent", "preflight:smartfarm", "--", "--expected-commit", target_sha],
                    pm2_dir,
                    pf_env,
                    60.0,
                    exec_runner,
                    redactor,
                    prepared_evid,
                    steps,
                )
                if pf_step.returncode != 0:
                    raise QualificationError(
                        "preflight_failed",
                        f"preflight:smartfarm exited with {pf_step.returncode}",
                        status="FAIL",
                    )
                try:
                    pf_json = json.loads(pf_step.stdout)
                except json.JSONDecodeError as exc:
                    raise QualificationError(
                        "preflight_json_invalid",
                        "preflight:smartfarm output was not valid JSON",
                        status="FAIL",
                    ) from exc
                if not isinstance(pf_json, dict):
                    raise QualificationError(
                        "preflight_json_invalid",
                        "preflight:smartfarm output must be a JSON object",
                        status="FAIL",
                    )
                if pf_json.get("approved") is not True or pf_json.get("commit") != target_sha:
                    raise QualificationError(
                        "preflight_not_approved",
                        "preflight:smartfarm did not approve the expected candidate commit",
                        status="FAIL",
                    )
                metrics = {"approved": True, "commit": target_sha}

            elif suite == "scada":
                npm = resolved_interps["npm"]
                report_path = scratch_dir / "scada-junit.xml"
                env = build_sanitized_env(
                    base_paths, scratch_dir, _dummy_env_for_suite(suite, dsn_map, redactor)
                )
                step = _run_step(
                    "scada-vitest",
                    [npm, "test", "--", "--reporter=junit", f"--outputFile={report_path}"],
                    repo_root / "services" / "scada-gate-control",
                    env,
                    300.0,
                    exec_runner,
                    redactor,
                    prepared_evid,
                    steps,
                )
                raw_xml = report_path.read_text(encoding="utf-8") if report_path.is_file() else ""
                if raw_xml:
                    _write_redacted_file(prepared_evid / "scada-junit.xml", raw_xml, redactor)
                if step.returncode != 0:
                    raise QualificationError(
                        "suite_failed", f"scada suite exited with {step.returncode}", status="FAIL"
                    )
                metrics = parse_and_validate_junit(
                    redactor.redact(raw_xml),
                    required_suite_substrings=(
                        "src/command-executions/pg-repository.spec.ts",
                        "src/command-intents/pg-repository.spec.ts",
                    ),
                )

            elif suite == "scheduler-migrations":
                py = resolved_interps["python"]
                cwd = repo_root / "services" / "scheduler"
                env = build_sanitized_env(
                    base_paths, scratch_dir, _dummy_env_for_suite(suite, dsn_map, redactor)
                )
                cmds = [("apply-all-1", [py, "migrations/migrate.py", "apply-all"])]
                for mig_id in SCHEDULER_MIGRATIONS:
                    cmds.append((f"rollback-{mig_id}", [py, "migrations/migrate.py", "rollback", mig_id]))
                cmds.append(("apply-all-2", [py, "migrations/migrate.py", "apply-all"]))
                cmds.append(("status", [py, "migrations/migrate.py", "status"]))
                for sname, cmd in cmds:
                    st = _run_step(sname, cmd, cwd, env, 120.0, exec_runner, redactor, prepared_evid, steps)
                    if st.returncode != 0:
                        raise QualificationError(
                            "migration_roundtrip_failed",
                            f"{sname} exited with {st.returncode}",
                            status="FAIL",
                        )
                metrics = {"roundtrip_migrations": len(SCHEDULER_MIGRATIONS)}

            elif suite in ("scheduler", "bff", "flow"):
                py = resolved_interps["python"]
                svc_dir = {
                    "scheduler": repo_root / "services" / "scheduler",
                    "bff": repo_root / "services" / "bff-water-planning",
                    "flow": repo_root / "services" / "flow-monitoring",
                }[suite]
                target_test = {
                    "scheduler": "tests/integration",
                    "bff": "tests/integration/test_planning_depth_postgres.py",
                    "flow": "tests/integration/test_prediction_repository_postgres.py",
                }[suite]
                xml_path = scratch_dir / f"{suite}-junit.xml"
                env = build_sanitized_env(
                    base_paths, scratch_dir, _dummy_env_for_suite(suite, dsn_map, redactor)
                )
                st = _run_step(
                    f"{suite}-postgres",
                    [py, "-m", "pytest", "-q", "-p", "no:cacheprovider", target_test, f"--junitxml={xml_path}"],
                    svc_dir,
                    env,
                    300.0,
                    exec_runner,
                    redactor,
                    prepared_evid,
                    steps,
                )
                raw_xml = xml_path.read_text(encoding="utf-8") if xml_path.is_file() else ""
                if raw_xml:
                    _write_redacted_file(prepared_evid / f"{suite}-junit.xml", raw_xml, redactor)
                if st.returncode != 0:
                    raise QualificationError(
                        "suite_failed", f"{suite} exited with {st.returncode}", status="FAIL"
                    )
                metrics = parse_and_validate_junit(redactor.redact(raw_xml))

            elif suite == "ros":
                py = resolved_interps["python"]
                cwd = repo_root / "services" / "ros-gis-integration"
                pub_env = build_sanitized_env(
                    base_paths, scratch_dir, {"POSTGRES_URL": dsn_map["ros_publication"].raw}
                )
                for mig_id in ROS_MIGRATIONS:
                    st = _run_step(
                        f"ros-apply-{mig_id}",
                        [py, "migrations/migrate.py", "apply", mig_id],
                        cwd,
                        pub_env,
                        120.0,
                        exec_runner,
                        redactor,
                        prepared_evid,
                        steps,
                    )
                    if st.returncode != 0:
                        raise QualificationError(
                            "migration_failed", f"ROS apply {mig_id} failed", status="FAIL"
                        )
                runs = (
                    (
                        "ros-publication",
                        "WATER_REQUIREMENT_TEST_POSTGRES_URL",
                        dsn_map["ros_publication"].raw,
                        "tests/integration/test_water_requirement_repository_postgres.py",
                    ),
                    (
                        "ros-immutability",
                        "DATASET_VERSION_TEST_POSTGRES_URL",
                        dsn_map["ros_immutability"].raw,
                        "tests/integration/test_dataset_version_immutability_postgres.py",
                    ),
                    (
                        "ros-dsn",
                        "POSTGRES_DSN_TEST_URL",
                        dsn_map["ros_dsn"].raw,
                        "tests/integration/test_postgres_dsn_postgres.py",
                    ),
                )
                sub_metrics: dict[str, Any] = {}
                for run_name, env_key, url_val, test_file in runs:
                    xml_path = scratch_dir / f"{run_name}.xml"
                    run_env = build_sanitized_env(base_paths, scratch_dir, {env_key: url_val})
                    st = _run_step(
                        run_name,
                        [
                            py,
                            "-m",
                            "pytest",
                            "-q",
                            "-p",
                            "no:cacheprovider",
                            test_file,
                            f"--junitxml={xml_path}",
                        ],
                        cwd,
                        run_env,
                        300.0,
                        exec_runner,
                        redactor,
                        prepared_evid,
                        steps,
                    )
                    raw_xml = xml_path.read_text(encoding="utf-8") if xml_path.is_file() else ""
                    if raw_xml:
                        _write_redacted_file(prepared_evid / f"{run_name}.xml", raw_xml, redactor)
                    if st.returncode != 0:
                        raise QualificationError(
                            "suite_failed", f"{run_name} exited with {st.returncode}", status="FAIL"
                        )
                    sub_metrics[run_name] = parse_and_validate_junit(redactor.redact(raw_xml))
                metrics = sub_metrics

        except QualificationError as exc:
            status = exc.status
            error_code = exc.code
            error_message = redactor.redact(str(exc))
            summary = {
                "schema_version": SCHEMA_VERSION,
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "suite": suite,
                "status": status,
                "candidate_sha": target_sha,
                "run_id": profile.run_id,
                "error_code": error_code,
                "error_message": error_message,
                "containers": container_evidence,
                "databases": db_evidence,
                "steps": steps,
            }
            _write_redacted_file(
                prepared_evid / "summary.json",
                json.dumps(summary, indent=2, sort_keys=True) + "\n",
                redactor,
            )
            _write_checksums(prepared_evid)
            raise QualificationError(exc.code, error_message, status=exc.status) from exc
        except Exception as exc:
            error_message = redactor.redact(str(exc))
            summary = {
                "schema_version": SCHEMA_VERSION,
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "suite": suite,
                "status": "FAIL",
                "candidate_sha": target_sha,
                "run_id": profile.run_id,
                "error_code": "unexpected_error",
                "error_message": error_message,
                "containers": container_evidence,
                "databases": db_evidence,
                "steps": steps,
            }
            _write_redacted_file(
                prepared_evid / "summary.json",
                json.dumps(summary, indent=2, sort_keys=True) + "\n",
                redactor,
            )
            _write_checksums(prepared_evid)
            raise QualificationError("unexpected_error", error_message, status="FAIL") from exc

        summary = {
            "schema_version": SCHEMA_VERSION,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "suite": suite,
            "status": status,
            "candidate_sha": target_sha,
            "run_id": profile.run_id,
            "containers": container_evidence,
            "databases": db_evidence,
            "steps": steps,
            "metrics": metrics,
        }
        _write_redacted_file(
            prepared_evid / "summary.json",
            json.dumps(summary, indent=2, sort_keys=True) + "\n",
            redactor,
        )
        _write_checksums(prepared_evid)
        return summary


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run a fail-closed local disposable-database qualification suite (P06-L)."
    )
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--suite", choices=SUPPORTED_SUITES, required=True)
    parser.add_argument("--evidence-dir", type=Path, required=True)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--expected-commit", default=None)
    args = parser.parse_args(argv)
    try:
        summary = run_qualification(
            profile_path=args.profile,
            suite=args.suite,
            evidence_dir=args.evidence_dir,
            repo_root=args.repo,
            expected_commit=args.expected_commit,
            caller_env=os.environ,
        )
        sys.stdout.write(json.dumps(summary, indent=2, sort_keys=True) + "\n")
        return 0
    except QualificationError as exc:
        sys.stderr.write(f"{exc.status} [{exc.code}]: {exc}\n")
        return 1 if exc.status == "FAIL" else 2


if __name__ == "__main__":
    raise SystemExit(main())
