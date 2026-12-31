"""Offline P08-draft dark-release manifest generator and contract validator.

Stdlib-only module bound to a single resolved Git commit. Generates and
validates sanitized ``DRAFT / BLOCKED`` manifests for ``munbon2-backend``.
Never certifies ``P08-final`` or grants operational/deployment authority.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from typing import Any, NoReturn

SCHEMA_VERSION = "munbon-p08-release-manifest/v1"
MANIFEST_STAGE_DRAFT = "P08-draft"
CERTIFICATION_STATUS_DRAFT_BLOCKED = "DRAFT / BLOCKED"

REGISTER_REL_PATH = "docs/development/DEVELOPMENT_COMPLETION_REGISTER.md"
LOCAL_RC_1_PINNED_BACKEND_SHA = "deb416afb5b5ba72fd05d3839bafe7fd78b45dbb"
LOCAL_RC_1_PINNED_FRONTEND_SHA = "067b3e22401854f8c6d6db42dc0c5c1872fca6f8"
LOCAL_RC_1_HISTORICAL_BACKEND_SHA = "a26c0fd000b0b6da443135ffeadb992eded8fb5b"
LOCAL_RC_2_PINNED_BACKEND_SHA = "4377960a608fdf394555434b35b1e6ef6c7f690f"
LOCAL_RC_2_REGISTER_SOURCE_SHA = "7a8ce160084d1f0fc4c3b546d1cdbfe6a6686dcf"

REQUIRED_SERVICE_IDS: tuple[str, ...] = (
    "canal-control-api",
    "auth",
    "scada-gate-control",
    "scada-gate-control-web",
    "sensor-data",
    "smartfarm-water-control",
    "daily-chart-notifier",
    "smart-cms-app",
    "smartfarm-dark-pm2",
)

DEFERRED_UNACCEPTED_GATE_IDS: tuple[str, ...] = (
    "C-FIELD",
    "C-PROD",
    "C-W4",
    "C-OPT",
    "F-02",
    "F-05",
    "F-06",
    "F-09",
    "F-08-ingest",
    "W2-S1g-SENSOR",
)

SECURITY_GATE_IDS: tuple[str, ...] = (
    "S01",
    "E1",
    "E2",
    "O-SEC",
    "O-HIST",
    "F-07-security",
)

PROTECTION_GATE_IDS: tuple[str, ...] = (
    "O-PROT-1",
    "O-PROT-2",
)

AUTHORITY_FLAG_NAMES: tuple[str, ...] = (
    "deployment_authorized",
    "activation_authorized",
    "field_command_authorized",
    "valve_command_authorized",
    "external_notification_authorized",
    "production_db_mutation_authorized",
    "aws_actions_authorized",
    "credential_or_history_mutation_authorized",
)

REQUIRED_DB_SUITES_BY_SERVICE: dict[str, tuple[str, ...]] = {
    "canal-control-api": ("scheduler", "scheduler-migrations", "bff", "ros", "flow"),
    "auth": (),
    "scada-gate-control": ("scada",),
    "scada-gate-control-web": (),
    "sensor-data": ("sensor",),
    "smartfarm-water-control": ("smartfarm", "smartfarm-mssql"),
    "daily-chart-notifier": (),
    "smart-cms-app": (),
    "smartfarm-dark-pm2": ("smartfarm-preflight",),
}

REQUIRED_SMARTFARM_HELD_CODES: tuple[str, ...] = (
    "VALVE_COMMAND_UNCERTAIN",
    "POST_SEND_BOOKKEEPING_FAILED",
    "UNRESOLVED_IN_FLIGHT_RESTART",
    "PRE_SEND_VALIDATION_FAILED",
    "RETRY_LIMIT_EXCEEDED",
)

# (manifest_path, family, version, expected_member_count, set_hash_mode)
REQUIRED_CONTRACT_MANIFESTS: tuple[tuple[str, str, int, int, str], ...] = (
    ("contracts/control-commissioning/v1/manifest.json", "control-commissioning", 1, 4, "json_records"),
    ("contracts/control-plan-evidence/v1/manifest.json", "control-plan-evidence", 1, 16, "json_records"),
    ("contracts/control-plans/v2/manifest.json", "control-plans", 2, 21, "json_records"),
    ("contracts/machine-boundary/v1/manifest.json", "machine-boundary", 1, 39, "prefixed_lines:v1_boundary"),
    ("contracts/machine-execution/v1/manifest.json", "machine-execution", 1, 2, "prefixed_lines:v1_execution"),
    ("contracts/planning-depth-roster/v1/manifest.json", "planning-depth-roster", 1, 8, "json_records"),
    ("contracts/planning-depth-submissions/v1/manifest.json", "planning-depth-submissions", 1, 20, "json_records"),
    ("contracts/planning-depth-submissions/v2/manifest.json", "planning-depth-submissions", 2, 15, "json_records"),
    ("contracts/rid-calendar/v1/manifest.json", "rid-calendar", 1, 5, "json_records"),
)

_RECORD_COLUMNS = (
    "ID",
    "Owner",
    "Source",
    "Local",
    "Runtime",
    "Production",
    "Family",
    "Evidence",
    "Disposition",
)
_GATE_COLUMNS = ("ID", "Next gate", "Authorization", "Done criterion")
_EVIDENCE_COLUMNS = ("ID", "Source refs", "Date", "Origin", "Candidate", "Family")
_SOURCE_STATES = frozenset(
    {"planned", "source-partial", "source-complete", "deferred-by-design", "not-applicable"}
)
_LOCAL_STATES = frozenset({"pending", "historical-pass", "local-gates-passed", "not-applicable"})
_RUNTIME_STATES = frozenset(
    {"not-reverified", "historical-accepted", "local-rc-accepted", "not-applicable"}
)
_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
_SHA64_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_IDENT_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")
_MIGRATION_PREFIX_RE = re.compile(r"^(\d+)_[A-Za-z0-9_]+$")
_URL_SCHEME_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9+.\-]{1,15}://")
_CREDENTIAL_MARKER_RE = re.compile(
    r"(?:AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|Bearer\s+[A-Za-z0-9._\-]{12,})"
)
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_MAX_BLOB_BYTES = 16 * 1024 * 1024
_MAX_NESTING_DEPTH = 32
_DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[2]

_ROOT_ALLOWED_KEYS = frozenset(
    {
        "schema_version",
        "manifest_stage",
        "certification_status",
        "release_ready",
        "candidate",
        "evidence_boundaries",
        "authority_flags",
        "operator_authority_record",
        "services",
        "deferred_and_unaccepted_gates",
        "blockers",
    }
)

_BASE_SERVICE_ALLOWED_KEYS = frozenset(
    {
        "service_id",
        "repo_scope",
        "artifact_kind",
        "source_sha",
        "dependency_inputs",
        "dependency_closure_status",
        "built_artifact_status",
        "schema_contract_set",
        "test_evidence",
        "accepted_environment",
        "dark_flags",
        "policy_prohibitions",
        "held_outcome_visibility",
        "authority_flags",
    }
)
_SMARTFARM_PM2_SERVICE_ALLOWED_KEYS = _BASE_SERVICE_ALLOWED_KEYS | frozenset(
    {"smartfarm_dark_pm2_contract"}
)

_SERVICE_DEPENDENCY_INPUTS: dict[str, tuple[str, ...]] = {
    "canal-control-api": (
        "services/canal-control-api/requirements.txt",
        "services/canal-control-api/requirements-dev.txt",
        "services/canal-control-api/pyproject.toml",
        "packages/water-planning-core/pyproject.toml",
        "services/ros-gis-integration/pyproject.toml",
        "services/bff-water-planning/pyproject.toml",
        "services/flow-monitoring/pyproject.toml",
        "services/scheduler/pyproject.toml",
        "services/canal-control-api/Dockerfile",
    ),
    "auth": (
        "services/auth/package-lock.json",
        "services/auth/package.json",
        "shared/nodejs/package.json",
    ),
    "scada-gate-control": (
        "services/scada-gate-control/package-lock.json",
        "services/scada-gate-control/package.json",
    ),
    "scada-gate-control-web": (
        "services/scada-gate-control-web/package-lock.json",
        "services/scada-gate-control-web/package.json",
    ),
    "sensor-data": (
        "services/sensor-data/package-lock.json",
        "services/sensor-data/package.json",
    ),
    "smartfarm-water-control": (
        "services/smartfarm-water-control/package-lock.json",
        "services/smartfarm-water-control/package.json",
    ),
    "daily-chart-notifier": (
        "services/daily-chart-notifier/package-lock.json",
        "services/daily-chart-notifier/package.json",
        "services/daily-chart-notifier/scripts/build-clean.mjs",
    ),
    "smartfarm-dark-pm2": (
        "infra/pm2/package-lock.json",
        "infra/pm2/package.json",
        "infra/pm2/ecosystem-smartfarm.config.js",
        "infra/pm2/build-smartfarm-config.ts",
        "infra/pm2/smartfarm-deployment-preflight.ts",
        "infra/pm2/preflight-smartfarm-cli.ts",
        "services/smartfarm-water-control/package-lock.json",
        "services/smartfarm-water-control/src/index.js",
        "services/smartfarm-water-control/src/runtime/smartfarmRuntime.js",
        "services/smartfarm-water-control/src/config/index.js",
        "services/smartfarm-water-control/scripts/start-smartfarm-workers.js",
        "services/smartfarm-water-control/scripts/listen-worker.js",
        "services/smartfarm-water-control/scripts/run-waterlevel-listener.js",
        "services/smartfarm-water-control/scripts/start-zip-watcher.js",
        "services/smartfarm-water-control/scripts/apply-outbox-migrations.js",
    ),
}

_SERVICE_ARTIFACT_KINDS: dict[str, str] = {
    "canal-control-api": "python-modular-monolith-container",
    "auth": "node-express-auth-service",
    "scada-gate-control": "node-ts-scada-modbus-service",
    "scada-gate-control-web": "nextjs16-scada-operator-proxy-ui",
    "sensor-data": "node-ts-iot-ingestion-and-chart-api",
    "smartfarm-water-control": "node-smartfarm-outbox-and-valve-adapter",
    "daily-chart-notifier": "node-ts-clean-email-scheduler",
    "smart-cms-app": "external-frontend-control-plan-ui",
    "smartfarm-dark-pm2": "independent-p02d-smartfarm-dark-pm2-artifact",
}

_SERVICE_REGISTER_IDS: dict[str, tuple[str, ...]] = {
    "canal-control-api": ("W2-S1", "W2-S2", "CP-SOURCE", "F-01", "F-04"),
    "auth": ("CP-SOURCE", "S01"),
    "scada-gate-control": ("W1-S3", "CP-SOURCE"),
    "scada-gate-control-web": ("W1-S3", "CP-SOURCE"),
    "sensor-data": ("P06-S", "SEN-GATE", "SEN-ACK"),
    "smartfarm-water-control": ("P02", "LEGACY-SF"),
    "daily-chart-notifier": ("P03", "P04"),
    "smart-cms-app": ("FE-SOURCE", "LOCAL-FE-CI-1", "LOCAL-FE-CI-2", "P05"),
    "smartfarm-dark-pm2": ("P02-D", "P06-L"),
}

_EXPECTED_DARK_FLAGS: dict[str, dict[str, Any]] = {
    "canal-control-api": {
        "GATES_API_ENABLED": False,
        "CONTROL_EXECUTION_MODE": "disabled",
        "CONTROL_READBACK_RECONCILIATION_MODE": "off",
        "CONTROL_WORKER_HEALTH_GATES_READINESS": False,
        "DAILY_REQUIREMENT_ENABLED": False,
        "DAILY_REQUIREMENT_STARTUP_CATCHUP_ENABLED": False,
        "DAILY_REQUIREMENT_SCHEDULE_ENABLED": False,
        "ROS_LEGACY_SYNC_ENABLED": False,
        "BFF_LEGACY_SYNC_ENABLED": False,
        "BFF_DAILY_DEMAND_SCHEDULER_ENABLED": False,
        "PLANNING_DEPTH_WRITES_ENABLED": False,
        "HYDRAULIC_COMMANDABILITY_APPROVAL_PATH": None,
    },
    "auth": {
        "NODE_ENV": "production",
        "HOST": "127.0.0.1",
    },
    "scada-gate-control": {
        "ALLOW_MACHINE_COMMANDS": False,
        "ALLOW_IN_MEMORY_AUDIT": False,
        "SCADA_APPROVED_FIELD_BUNDLE_PATH": None,
    },
    "scada-gate-control-web": {
        "SCADA_WEB_ALLOW_OPERATOR_COMMANDS": False,
        "NEXT_PUBLIC_DEV_TOKEN": "",
        "NEXT_PUBLIC_API_BASE_URL": "",
    },
    "sensor-data": {
        "ENABLE_DUAL_WRITE": False,
    },
    "smartfarm-water-control": {
        "SMARTFARM_ALLOW_VALVE_COMMANDS": False,
        "ENABLE_CONTROL_CRON": False,
        "ENABLE_PLANNING_CRON": False,
        "ENABLE_PROGRESS_CRON": False,
    },
    "daily-chart-notifier": {
        "RUN_IMMEDIATELY": False,
    },
    "smart-cms-app": {
        "NEXT_PUBLIC_CONTROL_PLAN_READS": False,
        "NEXT_PUBLIC_CONTROL_PLAN_EVIDENCE_READS": False,
        "NEXT_PUBLIC_WATER_PLANNING_V2": False,
        "NEXT_PUBLIC_WATER_PLANNING_SUBMIT_ENABLED": False,
    },
    "smartfarm-dark-pm2": {
        "SMARTFARM_ALLOW_VALVE_COMMANDS": False,
        "ENABLE_CONTROL_CRON": False,
        "ENABLE_PLANNING_CRON": False,
        "ENABLE_PROGRESS_CRON": False,
    },
}

_EXPECTED_POLICY_PROHIBITIONS: dict[str, dict[str, Any]] = {
    "canal-control-api": {
        "implicit_dotenv_disabled": True,
        "redis_db4_scheduler_isolation_required": True,
    },
    "auth": {
        "actuation_flags_applicable": False,
        "external_smtp_delivery_authorized": False,
    },
    "scada-gate-control": {
        "manual_operator_routes_distinct_from_machine_gate": True,
        "modbus_field_actuation_authorized": False,
    },
    "scada-gate-control-web": {
        "same_origin_proxy_only": True,
        "browser_direct_scada_prohibited": True,
    },
    "sensor-data": {
        "admin_token_fail_closed": True,
        "aws_sqs_dlq_mutation_authorized": False,
    },
    "smartfarm-water-control": {
        "dark_mssql_contact_prohibited": True,
        "outbox_sole_automatic_sensor_path": True,
    },
    "daily-chart-notifier": {
        "scheduled_cron_execution_authorized": False,
        "external_email_delivery_authorized": False,
        "ignored_local_telegram_artifact_excluded": True,
    },
    "smart-cms-app": {
        "build_time_next_public_flags_must_be_false": True,
        "write_path_env_vars_stripped_when_dark": True,
    },
    "smartfarm-dark-pm2": {
        "control_plane_pm2_substitution_prohibited": True,
        "dark_mssql_env_keys_prohibited": True,
    },
}

_DEFERRED_CLASSIFICATIONS: dict[str, str] = {
    "C-FIELD": "deferred_field_only",
    "C-PROD": "deferred_production_authority",
    "C-W4": "deferred_by_design",
    "C-OPT": "deferred_by_design",
    "F-02": "field_only_unaccepted",
    "F-05": "field_only_unaccepted",
    "F-06": "deferred_legacy_debt",
    "F-09": "deferred_legacy_debt",
    "F-08-ingest": "deferred_scaffold",
    "W2-S1g-SENSOR": "deferred_post_w2_telemetry_schema",
}

_HISTORICAL_P06L_SUITES = frozenset({"sensor", "smartfarm", "smartfarm-mssql", "smartfarm-preflight"})


class ManifestValidationError(ValueError):
    """Raised on unrecoverable candidate, register, or manifest errors."""

    def __init__(self, code: str, subject: str = "manifest") -> None:
        self.code = code
        self.subject = subject
        super().__init__(f"{code}:{subject}")


@dataclass(frozen=True)
class ValidationIssue:
    code: str
    subject: str
    category: str


@dataclass(frozen=True)
class ValidationResult:
    structurally_valid: bool
    certification_status: str
    release_ready: bool
    operational_authority: bool
    errors: tuple[ValidationIssue, ...]
    blockers: tuple[ValidationIssue, ...]


def _clean_git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_SYSTEM=os.devnull,
    )
    return env


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _strict_equal(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, Mapping):
        if set(left.keys()) != set(right.keys()):
            return False
        return all(_strict_equal(left[k], right[k]) for k in left)
    if isinstance(left, list):
        if len(left) != len(right):
            return False
        return all(_strict_equal(a, b) for a, b in zip(left, right, strict=True))
    if isinstance(left, float):
        return math.isfinite(left) and math.isfinite(right) and left == right
    return bool(left == right)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_norm_lf(data: bytes) -> str:
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def _strict_json_loads(raw: bytes | str, subject: str) -> Any:
    def _reject_dup_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ManifestValidationError("DUPLICATE_JSON_KEY", subject)
            result[key] = value
        return result

    def _reject_nonfinite(_constant: str) -> Any:
        raise ManifestValidationError("NONFINITE_JSON_NUMBER", subject)

    if isinstance(raw, bytes):
        if len(raw) > _MAX_BLOB_BYTES:
            raise ManifestValidationError("INPUT_TOO_LARGE", subject)
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ManifestValidationError("INVALID_JSON", subject) from exc
    else:
        if len(raw.encode("utf-8")) > _MAX_BLOB_BYTES:
            raise ManifestValidationError("INPUT_TOO_LARGE", subject)
        text = raw

    try:
        return json.loads(
            text,
            object_pairs_hook=_reject_dup_keys,
            parse_constant=_reject_nonfinite,
        )
    except ManifestValidationError:
        raise
    except (json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise ManifestValidationError("INVALID_JSON", subject) from exc


def _resolve_repo_root(repo_root: Path | None) -> Path:
    explicit = repo_root is not None
    candidate = _DEFAULT_REPO_ROOT if repo_root is None else repo_root
    if explicit and candidate.is_symlink():
        raise ManifestValidationError("INVALID_GIT_REPO", "repo_root")
    try:
        st = os.lstat(candidate)
    except OSError as exc:
        raise ManifestValidationError("INVALID_GIT_REPO", "repo_root") from exc
    if not stat.S_ISDIR(st.st_mode):
        raise ManifestValidationError("INVALID_GIT_REPO", "repo_root")

    resolved_candidate = candidate.resolve()
    proc = subprocess.run(
        ["git", "-C", str(resolved_candidate), "rev-parse", "--show-toplevel"],
        env=_clean_git_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise ManifestValidationError("INVALID_GIT_REPO", "repo_root")
    toplevel = Path(proc.stdout.strip()).resolve()
    if explicit and resolved_candidate != toplevel:
        raise ManifestValidationError("INVALID_GIT_REPO", "repo_root")
    return toplevel


def _resolve_head_commit(repo_root: Path) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "--verify", "HEAD^{commit}"],
        env=_clean_git_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    sha = proc.stdout.strip()
    if proc.returncode != 0 or not _SHA40_RE.fullmatch(sha) or sha == "0" * 40:
        raise ManifestValidationError("INVALID_GIT_HEAD", "repo_root")
    return sha


def _bind_candidate(
    repo_root: Path | None,
    backend_sha: str | None,
    frontend_sha: str | None,
    frontend_package_lock_sha256: str | None,
) -> tuple[Path, str, str, str | None]:
    root = _resolve_repo_root(repo_root)
    head_sha = _resolve_head_commit(root)
    if backend_sha is not None:
        if not isinstance(backend_sha, str) or not _SHA40_RE.fullmatch(backend_sha) or backend_sha == "0" * 40:
            raise ManifestValidationError("INVALID_CANDIDATE_SHA", "backend_sha")
        if backend_sha != head_sha:
            raise ManifestValidationError("CANDIDATE_SHA_MISMATCH", "backend_sha")

    resolved_fe_sha = LOCAL_RC_1_PINNED_FRONTEND_SHA if frontend_sha is None else frontend_sha
    if (
        not isinstance(resolved_fe_sha, str)
        or not _SHA40_RE.fullmatch(resolved_fe_sha)
        or resolved_fe_sha == "0" * 40
    ):
        raise ManifestValidationError("INVALID_FRONTEND_SHA", "frontend_sha")

    if frontend_package_lock_sha256 is not None:
        if (
            not isinstance(frontend_package_lock_sha256, str)
            or not _SHA64_RE.fullmatch(frontend_package_lock_sha256)
            or frontend_package_lock_sha256 == "0" * 64
        ):
            raise ManifestValidationError("INVALID_FRONTEND_LOCK_SHA", "frontend_package_lock_sha256")

    return root, head_sha, resolved_fe_sha, frontend_package_lock_sha256


def _validate_rel_path(rel_path: str) -> str:
    if (
        not isinstance(rel_path, str)
        or not rel_path
        or rel_path.startswith("/")
        or rel_path.endswith("/")
        or "\\" in rel_path
        or _CONTROL_CHAR_RE.search(rel_path)
    ):
        raise ManifestValidationError("UNSAFE_REL_PATH", "path")
    segments = rel_path.split("/")
    if any(seg in {"", ".", ".."} for seg in segments):
        raise ManifestValidationError("UNSAFE_REL_PATH", "path")
    return rel_path


def _validate_safe_ident(value: Any, subject: str) -> str:
    if not isinstance(value, str) or not _SAFE_IDENT_RE.fullmatch(value):
        raise ManifestValidationError("UNSAFE_IDENTIFIER", subject)
    return value


@dataclass(frozen=True)
class _TreeEntry:
    path: str
    mode: str
    obj_type: str
    oid: str
    size: int


class _CandidateTree:
    """Read-only view of a single resolved Git commit tree using batched Git I/O."""

    def __init__(self, repo_root: Path, commit_sha: str) -> None:
        self.repo_root = repo_root
        self.commit_sha = commit_sha
        self._entries: dict[str, _TreeEntry] = {}
        self._blobs: dict[str, bytes] = {}
        self._load_tree()

    def _load_tree(self) -> None:
        proc = subprocess.run(
            [
                "git",
                "--literal-pathspecs",
                "-C",
                str(self.repo_root),
                "--no-lazy-fetch",
                "--no-replace-objects",
                "ls-tree",
                "-r",
                "-l",
                "-z",
                self.commit_sha,
            ],
            env=_clean_git_env(),
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            raise ManifestValidationError("CANDIDATE_TREE_ERROR", "tree")
        for raw_entry in proc.stdout.split(b"\x00"):
            if not raw_entry:
                continue
            meta_bytes, sep, path_bytes = raw_entry.partition(b"\t")
            if not sep:
                raise ManifestValidationError("CANDIDATE_TREE_ERROR", "tree")
            meta_parts = meta_bytes.decode("ascii", errors="strict").split()
            if len(meta_parts) != 4:
                raise ManifestValidationError("CANDIDATE_TREE_ERROR", "tree")
            mode, obj_type, oid, size_str = meta_parts
            if not _SHA40_RE.fullmatch(oid):
                raise ManifestValidationError("CANDIDATE_TREE_ERROR", "tree")
            size = int(size_str) if size_str.isdigit() else -1
            rel_path = path_bytes.decode("utf-8", errors="strict")
            self._entries[rel_path] = _TreeEntry(
                path=rel_path,
                mode=mode,
                obj_type=obj_type,
                oid=oid,
                size=size,
            )

    def _require_regular(self, rel_path: str) -> _TreeEntry:
        clean_path = _validate_rel_path(rel_path)
        entry = self._entries.get(clean_path)
        if entry is None:
            raise ManifestValidationError("CANDIDATE_BLOB_MISSING", clean_path)
        if entry.mode not in {"100644", "100755"} or entry.obj_type != "blob" or entry.size < 0:
            raise ManifestValidationError("NON_REGULAR_CANDIDATE_ENTRY", clean_path)
        if entry.size > _MAX_BLOB_BYTES:
            raise ManifestValidationError("CANDIDATE_BLOB_TOO_LARGE", clean_path)
        return entry

    def has_regular_file(self, rel_path: str) -> bool:
        try:
            self._require_regular(rel_path)
        except ManifestValidationError:
            return False
        return True

    def list_regular_files(self, prefix: str) -> list[str]:
        clean_prefix = _validate_rel_path(prefix)
        dir_prefix = clean_prefix + "/"
        matched: list[str] = []
        for path, entry in self._entries.items():
            if path == clean_prefix or path.startswith(dir_prefix):
                if entry.mode not in {"100644", "100755"} or entry.obj_type != "blob":
                    raise ManifestValidationError("NON_REGULAR_CANDIDATE_ENTRY", path)
                matched.append(path)
        return sorted(matched)

    def prefetch(self, rel_paths: Sequence[str]) -> None:
        to_fetch: list[_TreeEntry] = []
        seen_oids: set[str] = set()
        for rel_path in rel_paths:
            entry = self._require_regular(rel_path)
            if entry.oid not in self._blobs and entry.oid not in seen_oids:
                seen_oids.add(entry.oid)
                to_fetch.append(entry)
        if not to_fetch:
            return

        stdin_payload = "".join(f"{entry.oid}\n" for entry in to_fetch).encode("ascii")
        proc = subprocess.run(
            [
                "git",
                "-C",
                str(self.repo_root),
                "--no-lazy-fetch",
                "--no-replace-objects",
                "cat-file",
                "--batch",
            ],
            input=stdin_payload,
            env=_clean_git_env(),
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            raise ManifestValidationError("CANDIDATE_BLOB_ERROR", "batch")

        out = proc.stdout
        offset = 0
        for entry in to_fetch:
            nl = out.find(b"\n", offset)
            if nl == -1:
                raise ManifestValidationError("CANDIDATE_BLOB_ERROR", entry.path)
            header = out[offset:nl].decode("ascii", errors="strict").split(" ")
            if len(header) != 3 or header[0] != entry.oid or header[1] != "blob" or not header[2].isdigit():
                raise ManifestValidationError("CANDIDATE_BLOB_ERROR", entry.path)
            size = int(header[2])
            if size != entry.size or size > _MAX_BLOB_BYTES:
                raise ManifestValidationError("CANDIDATE_BLOB_ERROR", entry.path)
            start = nl + 1
            end = start + size
            if end >= len(out) or out[end : end + 1] != b"\n":
                raise ManifestValidationError("CANDIDATE_BLOB_ERROR", entry.path)
            self._blobs[entry.oid] = out[start:end]
            offset = end + 1
        if offset != len(out):
            raise ManifestValidationError("CANDIDATE_BLOB_ERROR", "batch")

    def read_blob(self, rel_path: str) -> bytes:
        entry = self._require_regular(rel_path)
        if entry.oid not in self._blobs:
            self.prefetch([entry.path])
        return self._blobs[entry.oid]


def _parse_markdown_table(body: str, heading: str, columns: tuple[str, ...]) -> dict[str, dict[str, str]]:
    marker = f"## {heading}\n"
    if body.count(marker) != 1:
        raise ManifestValidationError("REGISTER_PARSE_ERROR", heading)
    section = body.split(marker, 1)[1].split("\n## ", 1)[0]
    lines = [line.strip() for line in section.splitlines() if line.startswith("|")]
    cells = [[cell.strip() for cell in line.strip("|").split("|")] for line in lines]
    if len(cells) < 3 or tuple(cells[0]) != columns:
        raise ManifestValidationError("REGISTER_PARSE_ERROR", heading)
    if not all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells[1]):
        raise ManifestValidationError("REGISTER_PARSE_ERROR", heading)
    records: dict[str, dict[str, str]] = {}
    for values in cells[2:]:
        if len(values) != len(columns) or not all(values):
            raise ManifestValidationError("REGISTER_PARSE_ERROR", heading)
        row = dict(zip(columns, values, strict=True))
        row_id = _validate_safe_ident(row["ID"], "register_id")
        if row_id in records:
            raise ManifestValidationError("REGISTER_PARSE_ERROR", row_id)
        records[row_id] = row
    return records


def _parse_completion_register(
    tree: _CandidateTree,
) -> tuple[str, str, dict[str, dict[str, Any]], dict[str, dict[str, str]]]:
    raw_bytes = tree.read_blob(REGISTER_REL_PATH)
    register_sha256 = _sha256_bytes(raw_bytes)
    try:
        body = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ManifestValidationError("REGISTER_PARSE_ERROR", REGISTER_REL_PATH) from exc

    snapshots = re.findall(r"Status snapshot:\s*(\d{4}-\d{2}-\d{2})", body)
    if len(snapshots) != 1:
        raise ManifestValidationError("REGISTER_PARSE_ERROR", "snapshot_date")
    snapshot_date = snapshots[0]

    records = _parse_markdown_table(body, "Completion register", _RECORD_COLUMNS)
    gates = _parse_markdown_table(body, "Remaining gates", _GATE_COLUMNS)
    evidence = _parse_markdown_table(body, "Evidence catalogue", _EVIDENCE_COLUMNS)
    if records.keys() != gates.keys():
        raise ManifestValidationError("REGISTER_PARSE_ERROR", "table_join")

    joined: dict[str, dict[str, Any]] = {}
    for record_id, record in records.items():
        ev_id = record["Evidence"]
        if ev_id not in evidence:
            raise ManifestValidationError("REGISTER_PARSE_ERROR", record_id)
        if record["Source"] not in _SOURCE_STATES:
            raise ManifestValidationError("REGISTER_PARSE_ERROR", record_id)
        if record["Local"] not in _LOCAL_STATES or record["Runtime"] not in _RUNTIME_STATES:
            raise ManifestValidationError("REGISTER_PARSE_ERROR", record_id)
        if record["Production"] not in {"unaccepted", "not-applicable"}:
            raise ManifestValidationError("REGISTER_PARSE_ERROR", record_id)
        ev = evidence[ev_id]
        refs = re.findall(r"`(repo|frontend|local|external):([^`]+)`", ev["Source refs"])
        if not refs or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", ev["Date"]):
            raise ManifestValidationError("REGISTER_PARSE_ERROR", ev_id)
        if ev["Family"] != record["Family"]:
            raise ManifestValidationError("REGISTER_PARSE_ERROR", record_id)
        for kind, location in refs:
            if kind == "repo" and not tree.has_regular_file(location):
                raise ManifestValidationError("REGISTER_PARSE_ERROR", ev_id)
        if record["Source"] == "source-complete" and not any(kind in {"repo", "frontend"} for kind, _ in refs):
            raise ManifestValidationError("REGISTER_PARSE_ERROR", record_id)
        merged: dict[str, Any] = dict(record)
        merged.update(gates[record_id])
        merged["evidence_record"] = ev
        joined[record_id] = merged

    service_register_ids = {rid for rids in _SERVICE_REGISTER_IDS.values() for rid in rids}
    required_ids = (
        set(SECURITY_GATE_IDS)
        | set(PROTECTION_GATE_IDS)
        | service_register_ids
        | {"O-CI", "LOCAL-RC-1", "P08-draft", "P08-final", "W2-S1", "W2-S2"}
        | (set(DEFERRED_UNACCEPTED_GATE_IDS) - {"W2-S1g-SENSOR"})
    )
    missing_ids = sorted(required_ids - set(joined))
    if missing_ids:
        raise ManifestValidationError("REGISTER_PARSE_ERROR", missing_ids[0])

    # Cross-check exact runtime provenance against register evidence (H3).
    rc1_row = joined["LOCAL-RC-1"]
    rc1_ev = rc1_row["evidence_record"]
    expected_rc1_candidate = (
        f"backend={LOCAL_RC_1_PINNED_BACKEND_SHA}; frontend={LOCAL_RC_1_PINNED_FRONTEND_SHA}"
    )
    if (
        rc1_row["Evidence"] != "EV-RC"
        or rc1_row["Family"] != "local-rc"
        or rc1_row["Local"] != "local-gates-passed"
        or rc1_row["Runtime"] != "local-rc-accepted"
        or rc1_row["Production"] != "unaccepted"
        or rc1_ev["Origin"] != "exact-sha-local-rc"
        or rc1_ev["Candidate"] != expected_rc1_candidate
    ):
        raise ManifestValidationError("REGISTER_PROVENANCE_DRIFT", "LOCAL-RC-1")

    # Verify no other row claims local-rc-accepted or historical-accepted.
    for row_id, row in joined.items():
        if row_id != "LOCAL-RC-1" and row["Runtime"] in {"local-rc-accepted", "historical-accepted"}:
            raise ManifestValidationError("REGISTER_PROVENANCE_DRIFT", row_id)

    w2_s2_row = joined["W2-S2"]
    w2_s2_ev = w2_s2_row["evidence_record"]
    if (
        w2_s2_row["Evidence"] != "EV-W2-S2"
        or w2_s2_row["Family"] != "source"
        or w2_s2_row["Production"] != "unaccepted"
        or f"backend={LOCAL_RC_2_REGISTER_SOURCE_SHA}" not in w2_s2_ev["Candidate"]
    ):
        raise ManifestValidationError("REGISTER_PROVENANCE_DRIFT", "W2-S2")

    # W2-S1g-SENSOR must remain visibly open with zero conflicting closed/resolved status.
    w2_sensor_open_re = re.compile(r"W2-S1g-SENSOR`?\s+(?:remains?\s+)?open", re.IGNORECASE)
    w2_sensor_closed_re = re.compile(
        r"W2-S1g-SENSOR`?\s+(?:is\s+)?(?:closed|resolved|complete|completed|accepted|done)",
        re.IGNORECASE,
    )
    w2_texts = (
        joined["W2-S1"]["Disposition"],
        joined["W2-S1"]["Next gate"],
        w2_s2_row["Disposition"],
        w2_s2_row["Next gate"],
        w2_s2_ev["Candidate"],
    )
    if (
        not w2_sensor_open_re.search(w2_s2_row["Disposition"])
        or not w2_sensor_open_re.search(w2_s2_ev["Candidate"])
        or any(w2_sensor_closed_re.search(txt) for txt in w2_texts)
    ):
        raise ManifestValidationError("REGISTER_PROVENANCE_DRIFT", "W2-S1g-SENSOR")

    return register_sha256, snapshot_date, joined, evidence


def _recompute_contract_set_sha256(
    manifest_doc: Mapping[str, Any],
    base_dir: str,
    tree: _CandidateTree,
    mode: str,
) -> str:
    if mode == "json_records":
        records: list[dict[str, Any]] = []
        for list_key in ("schemas", "fixtures", "documents"):
            for entry in manifest_doc.get(list_key, []):
                rec = dict(entry)
                rec["sha256"] = _sha256_norm_lf(tree.read_blob(f"{base_dir}/{entry['relative_path']}"))
                records.append(rec)
        encoded = json.dumps(
            records, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    if mode == "prefixed_lines:v1_boundary":
        prefix = b"munbon:machine-boundary-contract-set:v1\n"
    elif mode == "prefixed_lines:v1_execution":
        prefix = b"munbon:machine-execution-contract-set:v1\n"
    else:
        raise ManifestValidationError("CONTRACT_MANIFEST_INVALID", base_dir)

    records = []
    for entry in manifest_doc.get("schemas", []):
        records.append(
            {
                "relative_path": entry["relative_path"],
                "sha256": _sha256_norm_lf(tree.read_blob(f"{base_dir}/{entry['relative_path']}")),
            }
        )
    for entry in manifest_doc.get("fixtures", []):
        records.append(
            {
                "relative_path": entry["relative_path"],
                "schema": entry["schema"],
                "expected_valid": entry["expected_valid"],
                "sha256": _sha256_norm_lf(tree.read_blob(f"{base_dir}/{entry['relative_path']}")),
            }
        )
    canonical_lines = sorted(
        json.dumps(rec, sort_keys=True, separators=(",", ":"), ensure_ascii=True) for rec in records
    )
    payload = prefix + "".join(line + "\n" for line in canonical_lines).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _collect_contract_manifests(tree: _CandidateTree) -> list[dict[str, Any]]:
    tree.prefetch([item[0] for item in REQUIRED_CONTRACT_MANIFESTS])
    parsed_manifests: list[tuple[str, str, int, int, str, bytes, dict[str, Any], list[tuple[str, str]]]] = []
    all_member_paths: list[str] = []

    for rel_manifest, expected_family, expected_version, expected_count, hash_mode in REQUIRED_CONTRACT_MANIFESTS:
        raw = tree.read_blob(rel_manifest)
        doc = _strict_json_loads(raw, rel_manifest)
        if not isinstance(doc, dict):
            raise ManifestValidationError("CONTRACT_MANIFEST_INVALID", rel_manifest)
        if (
            doc.get("contract_family") != expected_family
            or not _is_strict_int(doc.get("contract_version"))
            or doc.get("contract_version") != expected_version
        ):
            raise ManifestValidationError("CONTRACT_MANIFEST_INVALID", rel_manifest)
        set_sha = doc.get("contract_set_sha256")
        if not isinstance(set_sha, str) or not _SHA64_RE.fullmatch(set_sha):
            raise ManifestValidationError("CONTRACT_MANIFEST_INVALID", rel_manifest)

        base_dir = Path(rel_manifest).parent.as_posix()
        seen_members: set[str] = set()
        members: list[tuple[str, str]] = []
        is_prefixed = hash_mode.startswith("prefixed_lines:")
        if is_prefixed and "documents" in doc:
            raise ManifestValidationError("CONTRACT_MANIFEST_INVALID", rel_manifest)
        allowed_lists = ("schemas", "fixtures") if is_prefixed else ("schemas", "fixtures", "documents")
        for list_key in allowed_lists:
            items = doc.get(list_key, [])
            if not isinstance(items, list):
                raise ManifestValidationError("CONTRACT_MANIFEST_INVALID", rel_manifest)
            for item in items:
                if not isinstance(item, dict):
                    raise ManifestValidationError("CONTRACT_MANIFEST_INVALID", rel_manifest)
                member_rel = item.get("relative_path")
                declared_sha = item.get("sha256")
                if not isinstance(member_rel, str) or not isinstance(declared_sha, str) or not _SHA64_RE.fullmatch(declared_sha):
                    raise ManifestValidationError("CONTRACT_MANIFEST_INVALID", rel_manifest)
                if list_key == "fixtures":
                    if is_prefixed and (
                        not isinstance(item.get("schema"), str)
                        or not isinstance(item.get("expected_valid"), bool)
                    ):
                        raise ManifestValidationError("CONTRACT_MANIFEST_INVALID", rel_manifest)
                    if "expected_valid" in item and not isinstance(item["expected_valid"], bool):
                        raise ManifestValidationError("CONTRACT_MANIFEST_INVALID", rel_manifest)
                    if "expected_schema_valid" in item and not isinstance(item["expected_schema_valid"], bool):
                        raise ManifestValidationError("CONTRACT_MANIFEST_INVALID", rel_manifest)
                clean_member = _validate_rel_path(member_rel)
                if clean_member in seen_members:
                    raise ManifestValidationError("CONTRACT_MANIFEST_DUPLICATE_MEMBER", rel_manifest)
                seen_members.add(clean_member)
                full_member = f"{base_dir}/{clean_member}"
                members.append((full_member, declared_sha))
                all_member_paths.append(full_member)

        if len(seen_members) != expected_count:
            raise ManifestValidationError("CONTRACT_MEMBER_COUNT_MISMATCH", rel_manifest)

        # Ensure no unlisted JSON contract files exist in the versioned directory.
        dir_json_files = {
            path[len(base_dir) + 1 :]
            for path in tree.list_regular_files(base_dir)
            if path.endswith(".json") and path != rel_manifest
        }
        if not dir_json_files.issubset(seen_members):
            raise ManifestValidationError("CONTRACT_UNLISTED_MEMBER", rel_manifest)

        parsed_manifests.append(
            (rel_manifest, expected_family, expected_version, len(seen_members), hash_mode, raw, doc, members)
        )

    tree.prefetch(all_member_paths)
    bound: list[dict[str, Any]] = []
    for rel_manifest, family, version, member_count, hash_mode, raw, doc, members in parsed_manifests:
        base_dir = Path(rel_manifest).parent.as_posix()
        for full_member, declared_sha in members:
            if _sha256_norm_lf(tree.read_blob(full_member)) != declared_sha:
                raise ManifestValidationError("CONTRACT_MEMBER_DRIFT", full_member)
        recomputed_set_sha = _recompute_contract_set_sha256(doc, base_dir, tree, hash_mode)
        if recomputed_set_sha != doc["contract_set_sha256"]:
            raise ManifestValidationError("CONTRACT_SET_DIGEST_DRIFT", rel_manifest)
        bound.append(
            {
                "path": rel_manifest,
                "contract_family": family,
                "contract_version": version,
                "manifest_sha256": _sha256_bytes(raw),
                "contract_set_sha256": recomputed_set_sha,
                "verified_member_count": member_count,
            }
        )
    return bound


def _collect_paired_sql_migrations(
    tree: _CandidateTree,
    domain: str,
    directory: str,
    expected_count: int,
) -> list[dict[str, Any]]:
    entries = tree.list_regular_files(directory)
    direct_sql = [
        Path(path).name
        for path in entries
        if Path(path).parent.as_posix() == directory and path.endswith(".sql")
    ]
    up_ids: set[str] = set()
    down_ids: set[str] = set()
    for name in direct_sql:
        if name.endswith(".up.sql"):
            mig_id = _validate_safe_ident(name[: -len(".up.sql")], domain)
            up_ids.add(mig_id)
        elif name.endswith(".down.sql"):
            mig_id = _validate_safe_ident(name[: -len(".down.sql")], domain)
            down_ids.add(mig_id)
        else:
            raise ManifestValidationError("MIGRATION_UNPAIRED_SQL", domain)

    if up_ids != down_ids:
        raise ManifestValidationError("MIGRATION_UNPAIRED_SQL", domain)
    sorted_ids = sorted(up_ids)
    if len(sorted_ids) != expected_count:
        raise ManifestValidationError("MIGRATION_COUNT_MISMATCH", domain)

    sql_paths: list[str] = []
    for mig_id in sorted_ids:
        sql_paths.append(f"{directory}/{mig_id}.up.sql")
        sql_paths.append(f"{directory}/{mig_id}.down.sql")
    tree.prefetch(sql_paths)

    records: list[dict[str, Any]] = []
    for mig_id in sorted_ids:
        up_path = f"{directory}/{mig_id}.up.sql"
        down_path = f"{directory}/{mig_id}.down.sql"
        up_bytes = tree.read_blob(up_path)
        down_bytes = tree.read_blob(down_path)
        combined_sha = _sha256_bytes(b"up\x00" + up_bytes + b"\x00down\x00" + down_bytes)
        records.append(
            {
                "domain": domain,
                "migration_id": mig_id,
                "kind": "paired_sql",
                "paths": [up_path, down_path],
                "sha256": combined_sha,
                "applied_state": "unverified_offline",
            }
        )
    return records


def _collect_bff_manifest_migrations(tree: _CandidateTree) -> list[dict[str, Any]]:
    directory = "services/bff-water-planning/migrations"
    manifest_path = f"{directory}/manifest.json"
    raw = tree.read_blob(manifest_path)
    doc = _strict_json_loads(raw, manifest_path)
    if not isinstance(doc, dict) or set(doc.keys()) != {
        "manifest_version",
        "owned_migration_number_min",
        "migrations",
    }:
        raise ManifestValidationError("MIGRATION_MANIFEST_INVALID", manifest_path)
    owned_min = doc["owned_migration_number_min"]
    migrations = doc["migrations"]
    if (
        not _is_strict_int(doc["manifest_version"])
        or doc["manifest_version"] != 1
        or not _is_strict_int(owned_min)
        or owned_min < 0
        or not isinstance(migrations, list)
        or len(migrations) != 4
    ):
        raise ManifestValidationError("MIGRATION_MANIFEST_INVALID", manifest_path)

    validated: list[tuple[str, str, str]] = []
    seen_ids: set[str] = set()
    seen_files: set[str] = set()
    last_num = -1
    for entry in migrations:
        if not isinstance(entry, dict) or set(entry.keys()) != {"migration_id", "filename", "sha256"}:
            raise ManifestValidationError("MIGRATION_MANIFEST_INVALID", manifest_path)
        mig_id = _validate_safe_ident(entry["migration_id"], manifest_path)
        filename = entry["filename"]
        declared_sha = entry["sha256"]
        if (
            not isinstance(filename, str)
            or "/" in filename
            or "\\" in filename
            or not filename.endswith(".sql")
            or Path(filename).stem != mig_id
            or not isinstance(declared_sha, str)
            or not _SHA64_RE.fullmatch(declared_sha)
        ):
            raise ManifestValidationError("MIGRATION_MANIFEST_INVALID", manifest_path)
        num_match = _MIGRATION_PREFIX_RE.fullmatch(mig_id)
        if num_match is None:
            raise ManifestValidationError("MIGRATION_MANIFEST_INVALID", manifest_path)
        mig_num = int(num_match.group(1))
        if mig_num < owned_min or mig_num <= last_num:
            raise ManifestValidationError("MIGRATION_MANIFEST_INVALID", manifest_path)
        last_num = mig_num
        if mig_id in seen_ids or filename in seen_files:
            raise ManifestValidationError("MIGRATION_MANIFEST_DUPLICATE", manifest_path)
        seen_ids.add(mig_id)
        seen_files.add(filename)
        validated.append((mig_id, f"{directory}/{filename}", declared_sha))

    # Reject any unmanifested SQL file in the BFF migrations directory.
    dir_sql_files = {
        Path(path).name
        for path in tree.list_regular_files(directory)
        if Path(path).parent.as_posix() == directory and path.endswith(".sql")
    }
    if dir_sql_files != seen_files:
        raise ManifestValidationError("MIGRATION_UNMANIFESTED_SQL", manifest_path)

    tree.prefetch([sql_path for _, sql_path, _ in validated])
    records: list[dict[str, Any]] = []
    for mig_id, sql_path, declared_sha in validated:
        actual_sha = _sha256_bytes(tree.read_blob(sql_path))
        if actual_sha != declared_sha:
            raise ManifestValidationError("MIGRATION_DIGEST_DRIFT", sql_path)
        records.append(
            {
                "domain": "bff",
                "migration_id": mig_id,
                "kind": "manifest_sql",
                "paths": [sql_path, manifest_path],
                "sha256": actual_sha,
                "applied_state": "unverified_offline",
            }
        )
    return records


def _collect_smartfarm_outbox_migrations(tree: _CandidateTree) -> list[dict[str, Any]]:
    directory = "services/smartfarm-water-control/migrations/outbox"
    manifest_path = f"{directory}/manifest.json"
    raw = tree.read_blob(manifest_path)
    declared = _strict_json_loads(raw, manifest_path)
    if not isinstance(declared, dict) or "001_sensor_delivery_state" not in declared:
        raise ManifestValidationError("MIGRATION_MANIFEST_INVALID", manifest_path)
    paired = _collect_paired_sql_migrations(tree, "smartfarm-outbox", directory, 1)
    paired_ids = {item["migration_id"] for item in paired}
    if set(declared.keys()) != paired_ids:
        raise ManifestValidationError("MIGRATION_MANIFEST_INVALID", manifest_path)
    records: list[dict[str, Any]] = []
    for item in paired:
        mig_id = item["migration_id"]
        if declared.get(mig_id) != item["sha256"]:
            raise ManifestValidationError("MIGRATION_DIGEST_DRIFT", manifest_path)
        records.append(
            {
                "domain": "smartfarm-outbox",
                "migration_id": mig_id,
                "kind": "outbox_paired_manifest",
                "paths": [*item["paths"], manifest_path],
                "sha256": item["sha256"],
                "applied_state": "unverified_offline",
            }
        )
    return records


def _verify_held_outcome_sources(tree: _CandidateTree) -> None:
    held_paths = (
        "services/smartfarm-water-control/src/services/sensorDeliveryOutcome.js",
        "services/smartfarm-water-control/src/services/outboxPoller.js",
        "services/smartfarm-water-control/src/repository/timescaleRepository.js",
        "services/scheduler/migrations/0009_open_loop_execution.up.sql",
        "services/scheduler/migrations/0013_operator_approved_execution.up.sql",
    )
    tree.prefetch(held_paths)
    sf_outcome = tree.read_blob(held_paths[0]).decode("utf-8")
    sf_poller = tree.read_blob(held_paths[1]).decode("utf-8")
    sf_repo = tree.read_blob(held_paths[2]).decode("utf-8")
    sf_combined = sf_outcome + "\n" + sf_poller + "\n" + sf_repo
    for code in REQUIRED_SMARTFARM_HELD_CODES:
        if code not in sf_combined:
            raise ManifestValidationError("HELD_OUTCOME_SOURCE_MISSING", code)
    if "'held'" not in sf_outcome and '"held"' not in sf_outcome:
        raise ManifestValidationError("HELD_OUTCOME_SOURCE_MISSING", "held")

    sched_0009 = tree.read_blob(held_paths[3]).decode("utf-8")
    sched_0013 = tree.read_blob(held_paths[4]).decode("utf-8")
    if "'held'" not in sched_0009 or "'execution_in_doubt'" not in sched_0013:
        raise ManifestValidationError("HELD_OUTCOME_SOURCE_MISSING", "execution_in_doubt")


def _default_authority_flags() -> dict[str, bool]:
    return {name: False for name in AUTHORITY_FLAG_NAMES}


def _build_required_db_suites(service_id: str, candidate_sha: str) -> dict[str, dict[str, Any]]:
    suites: dict[str, dict[str, Any]] = {}
    for suite_id in REQUIRED_DB_SUITES_BY_SERVICE[service_id]:
        suites[suite_id] = {
            "suite_id": suite_id,
            "required": True,
            "candidate_sha": candidate_sha,
            "status": "not_run_for_candidate",
            "passed_runs": 0,
            "required_runs": 3,
            "skipped_count": 0,
            "failed_count": 0,
            "distinct_run_ids": [],
            "accepted": False,
            "historical_reference_sha": (
                LOCAL_RC_1_PINNED_BACKEND_SHA if suite_id in _HISTORICAL_P06L_SUITES else None
            ),
        }
    return suites


def _build_held_outcome_visibility(service_id: str) -> dict[str, Any]:
    if service_id in {"smartfarm-water-control", "smartfarm-dark-pm2"}:
        return {
            "applicable": True,
            "visible": True,
            "auto_replay_prohibited": True,
            "coerced_to_processed": False,
            "unknown_counts_remain_unknown": True,
            "operator_reconciliation_required": True,
            "held_statuses": ["held"],
            "required_reason_codes": list(REQUIRED_SMARTFARM_HELD_CODES),
            "additional_reason_codes_preserved": True,
            "distinct_in_doubt_status": None,
            "ack_boundary": None,
        }
    if service_id in {"canal-control-api", "scada-gate-control"}:
        return {
            "applicable": True,
            "visible": True,
            "auto_replay_prohibited": True,
            "coerced_to_processed": False,
            "unknown_counts_remain_unknown": True,
            "operator_reconciliation_required": True,
            "held_statuses": ["held"],
            "required_reason_codes": [],
            "additional_reason_codes_preserved": True,
            "distinct_in_doubt_status": "execution_in_doubt",
            "ack_boundary": None,
        }
    if service_id == "sensor-data":
        return {
            "applicable": True,
            "visible": True,
            "auto_replay_prohibited": False,
            "coerced_to_processed": False,
            "unknown_counts_remain_unknown": True,
            "operator_reconciliation_required": True,
            "held_statuses": ["unacknowledged_on_persistence_failure"],
            "required_reason_codes": [],
            "additional_reason_codes_preserved": True,
            "distinct_in_doubt_status": None,
            "ack_boundary": {
                "persistence_failure_deletes_sqs_message": False,
                "post_persistence_ack_failure_redelivery_idempotent": True,
                "aws_sqs_dlq_redrive_policy_confirmed": False,
            },
        }
    return {
        "applicable": False,
        "visible": True,
        "auto_replay_prohibited": True,
        "coerced_to_processed": False,
        "unknown_counts_remain_unknown": True,
        "operator_reconciliation_required": False,
        "held_statuses": [],
        "required_reason_codes": [],
        "additional_reason_codes_preserved": True,
        "distinct_in_doubt_status": None,
        "ack_boundary": None,
    }


def _build_smartfarm_dark_pm2_contract() -> dict[str, Any]:
    return {
        "register_id": "P02-D",
        "distinct_from_control_plane_pm2": True,
        "distinct_from_app_artifact": True,
        "ecosystem_path": "infra/pm2/ecosystem-smartfarm.config.js",
        "preflight_path": "infra/pm2/smartfarm-deployment-preflight.ts",
        "compiled_entrypoint_path": "infra/pm2/dist/build-smartfarm-config.js",
        "compiled_artifact_verified": False,
        "single_outbox_consumer_owner": "smartfarm-workers",
        "zero_dark_mssql_contact_required": True,
        "zero_dark_mssql_contact_current_candidate_verified": False,
        "zero_dark_mssql_contact_historical_sha": LOCAL_RC_1_PINNED_BACKEND_SHA,
        "processes": {
            "smartfarm-api": {
                "script": "src/index.js",
                "SMARTFARM_ALLOW_VALVE_COMMANDS": False,
                "SMARTFARM_SKIP_DOTENV": True,
                "SMARTFARM_RUNTIME_MODE": "api",
                "SMARTFARM_HTTP_HOST": "127.0.0.1",
                "ENABLE_OUTBOX_POLLER": False,
                "ENABLE_DB_LISTENER": False,
                "ENABLE_CONTROL_CRON": False,
                "ENABLE_PLANNING_CRON": False,
                "ENABLE_PROGRESS_CRON": False,
                "OUTBOX_CLEANUP_ENABLED": False,
                "mssql_env_keys_allowed": False,
            },
            "smartfarm-workers": {
                "script": "scripts/start-smartfarm-workers.js",
                "SMARTFARM_ALLOW_VALVE_COMMANDS": False,
                "SMARTFARM_SKIP_DOTENV": True,
                "ENABLE_OUTBOX_POLLER": True,
                "ENABLE_DB_LISTENER": True,
                "WL_LISTEN": True,
                "OUTBOX_CLEANUP_ENABLED_POLICY": "inherited_default_true_in_config_index",
                "mssql_env_keys_allowed": False,
            },
        },
    }


def _derive_blockers(
    register_records: Mapping[str, Mapping[str, Any]],
    candidate_backend_sha: str,
    candidate_frontend_sha: str,
    frontend_package_lock_sha256: str | None,
) -> list[dict[str, str]]:
    blockers: list[dict[str, str]] = [
        {
            "code": "DRAFT_STAGE_NOT_FINAL",
            "subject": "P08-draft",
            "category": "certification",
        }
    ]

    for gate_id in ("E1", "E2", "O-SEC", "O-HIST", "F-07-security"):
        row = register_records[gate_id]
        if row["Production"] != "accepted" or row["Local"] != "local-gates-passed" or gate_id == "F-07-security":
            blockers.append(
                {
                    "code": "SECURITY_OR_HISTORY_GATE_OPEN",
                    "subject": gate_id,
                    "category": "security",
                }
            )

    blockers.extend(
        [
            {
                "code": "MAIN_PROTECTION_UNVERIFIED",
                "subject": "O-PROT-1:backend",
                "category": "governance",
            },
            {
                "code": "MAIN_PROTECTION_UNVERIFIED",
                "subject": "O-PROT-1:frontend",
                "category": "governance",
            },
            {
                "code": "MAIN_PROTECTION_UNVERIFIED",
                "subject": "O-PROT-2",
                "category": "governance",
            },
            {
                "code": "HOSTED_CI_BLOCKED",
                "subject": "O-CI",
                "category": "hosted_ci",
            },
        ]
    )

    if not (
        candidate_backend_sha == LOCAL_RC_1_PINNED_BACKEND_SHA
        and candidate_frontend_sha == LOCAL_RC_1_PINNED_FRONTEND_SHA
    ):
        blockers.append(
            {
                "code": "COMBINED_RUNTIME_UNACCEPTED_FOR_CANDIDATE",
                "subject": "LOCAL-RC-1",
                "category": "runtime",
            }
        )
    if candidate_backend_sha != LOCAL_RC_2_PINNED_BACKEND_SHA:
        blockers.append(
            {
                "code": "CANAL_RUNTIME_UNACCEPTED_FOR_CANDIDATE",
                "subject": "LOCAL-RC-2",
                "category": "runtime",
            }
        )

    if frontend_package_lock_sha256 is None:
        blockers.append(
            {
                "code": "EXTERNAL_FRONTEND_LOCK_UNVERIFIED",
                "subject": "smart-cms-app",
                "category": "dependency",
            }
        )
    blockers.append(
        {
            "code": "SMARTFARM_COMPILED_PM2_UNVERIFIED",
            "subject": "smartfarm-dark-pm2",
            "category": "artifact",
        }
    )

    for service_id in REQUIRED_SERVICE_IDS:
        for suite_id in REQUIRED_DB_SUITES_BY_SERVICE[service_id]:
            blockers.append(
                {
                    "code": "REQUIRED_DB_INTEGRATION_INCOMPLETE",
                    "subject": f"{service_id}:{suite_id}",
                    "category": "database_qualification",
                }
            )

    return sorted(blockers, key=lambda b: (b["category"], b["code"], b["subject"]))


def _scan_sanitization(
    obj: Any,
    trusted_path: str,
    errors: list[ValidationIssue],
    *,
    trusted_ref: Any = None,
    depth: int = 0,
) -> None:
    if depth > _MAX_NESTING_DEPTH:
        errors.append(ValidationIssue("EXCESSIVE_NESTING", trusted_path, "sanitization"))
        return
    if isinstance(obj, float):
        if not math.isfinite(obj):
            errors.append(ValidationIssue("UNSANITIZED_CONTENT", trusted_path, "sanitization"))
        return
    if isinstance(obj, str):
        if (
            _URL_SCHEME_RE.search(obj)
            or _CREDENTIAL_MARKER_RE.search(obj)
            or _CONTROL_CHAR_RE.search(obj)
        ):
            errors.append(ValidationIssue("UNSANITIZED_CONTENT", trusted_path, "sanitization"))
        return
    if isinstance(obj, Mapping):
        ref_map = trusted_ref if isinstance(trusted_ref, Mapping) else None
        for key, value in obj.items():
            if not isinstance(key, str):
                errors.append(ValidationIssue("UNSANITIZED_CONTENT", trusted_path, "sanitization"))
                continue
            key_dirty = (
                _URL_SCHEME_RE.search(key) is not None
                or _CREDENTIAL_MARKER_RE.search(key) is not None
                or _CONTROL_CHAR_RE.search(key) is not None
            )
            if key_dirty:
                errors.append(ValidationIssue("UNSANITIZED_CONTENT", trusted_path, "sanitization"))
                child_path = f"{trusted_path}.<key>"
                child_ref = None
            elif ref_map is not None and key in ref_map:
                child_path = f"{trusted_path}.{key}"
                child_ref = ref_map[key]
            else:
                child_path = f"{trusted_path}.<key>"
                child_ref = None
            _scan_sanitization(value, child_path, errors, trusted_ref=child_ref, depth=depth + 1)
        return
    if isinstance(obj, list):
        ref_list = trusted_ref if isinstance(trusted_ref, list) else None
        for idx, item in enumerate(obj):
            child_ref = ref_list[idx] if ref_list is not None and idx < len(ref_list) else None
            _scan_sanitization(
                item,
                f"{trusted_path}[{idx}]",
                errors,
                trusted_ref=child_ref,
                depth=depth + 1,
            )


def create_development_release_manifest(
    *,
    repo_root: Path | None = None,
    backend_sha: str | None = None,
    frontend_sha: str | None = None,
    frontend_package_lock_sha256: str | None = None,
) -> dict[str, Any]:
    """Create a candidate-bound, sanitized ``P08-draft`` release manifest."""
    root, commit_sha, resolved_fe_sha, resolved_fe_lock = _bind_candidate(
        repo_root,
        backend_sha,
        frontend_sha,
        frontend_package_lock_sha256,
    )
    tree = _CandidateTree(root, commit_sha)

    register_sha256, snapshot_date, records, evidence = _parse_completion_register(tree)
    contract_manifests = _collect_contract_manifests(tree)
    _verify_held_outcome_sources(tree)

    v1_entries = tree.list_regular_files("contracts/control-plans/v1")
    if not v1_entries or any(path.endswith("/manifest.json") for path in v1_entries):
        raise ManifestValidationError("CONTRACT_HISTORICAL_SURFACE_DRIFT", "contracts/control-plans/v1")

    canal_migrations = [
        *_collect_paired_sql_migrations(tree, "ros-gis", "services/ros-gis-integration/migrations", 4),
        *_collect_bff_manifest_migrations(tree),
        *_collect_paired_sql_migrations(tree, "flow", "services/flow-monitoring/migrations", 3),
        *_collect_paired_sql_migrations(tree, "scheduler", "services/scheduler/migrations", 13),
    ]
    smartfarm_migrations = _collect_smartfarm_outbox_migrations(tree)
    sensor_migrations = _collect_paired_sql_migrations(
        tree, "sensor-data", "services/sensor-data/sql/migrations", 1
    )

    tree.prefetch(
        [
            rel_path
            for paths in _SERVICE_DEPENDENCY_INPUTS.values()
            for rel_path in paths
        ]
    )

    contracts_by_service: dict[str, list[dict[str, Any]]] = {
        "canal-control-api": contract_manifests,
        "scada-gate-control": [
            item
            for item in contract_manifests
            if item["contract_family"] in {"machine-boundary", "machine-execution", "control-commissioning"}
        ],
        "scada-gate-control-web": [
            item
            for item in contract_manifests
            if item["contract_family"] in {"machine-boundary", "control-plan-evidence"}
        ],
    }
    migrations_by_service: dict[str, list[dict[str, Any]]] = {
        "canal-control-api": canal_migrations,
        "sensor-data": sensor_migrations,
        "smartfarm-water-control": smartfarm_migrations,
        "smartfarm-dark-pm2": smartfarm_migrations,
    }

    services: dict[str, dict[str, Any]] = {}
    for service_id in REQUIRED_SERVICE_IDS:
        is_frontend = service_id == "smart-cms-app"
        svc_sha = resolved_fe_sha if is_frontend else commit_sha
        if is_frontend:
            dep_inputs = [
                {
                    "path": "frontend:package-lock.json",
                    "sha256": resolved_fe_lock,
                    "status": (
                        "externally_supplied_sha256"
                        if resolved_fe_lock is not None
                        else "external_unverified"
                    ),
                }
            ]
        else:
            dep_inputs = [
                {
                    "path": rel_path,
                    "sha256": _sha256_bytes(tree.read_blob(rel_path)),
                    "status": "verified_committed_blob",
                }
                for rel_path in _SERVICE_DEPENDENCY_INPUTS[service_id]
            ]

        reg_ids = list(_SERVICE_REGISTER_IDS[service_id])
        svc_entry: dict[str, Any] = {
            "service_id": service_id,
            "repo_scope": "frontend" if is_frontend else "backend",
            "artifact_kind": _SERVICE_ARTIFACT_KINDS[service_id],
            "source_sha": svc_sha,
            "dependency_inputs": dep_inputs,
            "dependency_closure_status": "external_unverified" if is_frontend else "unverified_for_candidate",
            "built_artifact_status": "external_unverified" if is_frontend else "not_built_in_clean_checkout",
            "schema_contract_set": {
                "contract_manifests": contracts_by_service.get(service_id, []),
                "unmanifested_historical_surfaces": (
                    ["contracts/control-plans/v1"] if service_id == "canal-control-api" else []
                ),
                "migrations": migrations_by_service.get(service_id, []),
                "external_contract_refs": (
                    ["frontend:package.json", "frontend:scripts/local-fe-ci-all.mjs"]
                    if is_frontend
                    else []
                ),
            },
            "test_evidence": {
                "register_ids": reg_ids,
                "source_statuses": {rid: records[rid]["Source"] for rid in reg_ids},
                "local_statuses": {rid: records[rid]["Local"] for rid in reg_ids},
                "required_db_suites": _build_required_db_suites(service_id, svc_sha),
                "hosted_ci": {
                    "gate_id": "O-CI",
                    "status": "blocked",
                    "nonzero_step_run_verified": False,
                },
            },
            "accepted_environment": {
                "accepted": False,
                "environment": None,
                "runtime_family": None,
                "pinned_backend_sha": None,
                "pinned_frontend_sha": None,
                "transfers_to_candidate": False,
            },
            "dark_flags": dict(_EXPECTED_DARK_FLAGS[service_id]),
            "policy_prohibitions": dict(_EXPECTED_POLICY_PROHIBITIONS[service_id]),
            "held_outcome_visibility": _build_held_outcome_visibility(service_id),
            "authority_flags": _default_authority_flags(),
        }
        if service_id == "smartfarm-dark-pm2":
            svc_entry["smartfarm_dark_pm2_contract"] = _build_smartfarm_dark_pm2_contract()
        services[service_id] = svc_entry

    rc1_applies = (
        commit_sha == LOCAL_RC_1_PINNED_BACKEND_SHA
        and resolved_fe_sha == LOCAL_RC_1_PINNED_FRONTEND_SHA
    )
    rc2_applies = commit_sha == LOCAL_RC_2_PINNED_BACKEND_SHA

    o_prot_1_disp = records["O-PROT-1"]["Disposition"]
    backend_codeowners = "require_code_owner_reviews: true" in o_prot_1_disp
    backend_enforce_admins = "enforce_admins: true" in o_prot_1_disp

    security_gates = {
        gate_id: {
            "source": records[gate_id]["Source"],
            "local": records[gate_id]["Local"],
            "production": records[gate_id]["Production"],
            "closed_for_release": False,
        }
        for gate_id in SECURITY_GATE_IDS
    }

    deferred_gates: dict[str, dict[str, Any]] = {}
    for gate_id in DEFERRED_UNACCEPTED_GATE_IDS:
        if gate_id == "W2-S1g-SENSOR":
            deferred_gates[gate_id] = {
                "accepted": False,
                "classification": _DEFERRED_CLASSIFICATIONS[gate_id],
                "register_source": "open_in_wave2_register",
                "register_production": "unaccepted",
            }
        else:
            deferred_gates[gate_id] = {
                "accepted": False,
                "classification": _DEFERRED_CLASSIFICATIONS[gate_id],
                "register_source": records[gate_id]["Source"],
                "register_production": records[gate_id]["Production"],
            }

    manifest: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "manifest_stage": MANIFEST_STAGE_DRAFT,
        "certification_status": CERTIFICATION_STATUS_DRAFT_BLOCKED,
        "release_ready": False,
        "candidate": {
            "backend_sha": commit_sha,
            "frontend_sha": resolved_fe_sha,
            "register_path": REGISTER_REL_PATH,
            "register_sha256": register_sha256,
            "register_snapshot_date": snapshot_date,
            "register_record_count": len(records),
            "register_evidence_count": len(evidence),
        },
        "evidence_boundaries": {
            "source_green": {
                "scope": "source_and_local_static_only",
                "grants_runtime_acceptance": False,
                "grants_hosted_ci_acceptance": False,
                "grants_operational_authority": False,
                "s01_source_clearance": {
                    "register_id": "S01",
                    "source_status": records["S01"]["Source"],
                    "local_status": records["S01"]["Local"],
                    "baseline_entries": 0,
                    "proves_credential_rotation": False,
                    "proves_history_closure": False,
                },
            },
            "local_runtime": {
                "LOCAL-RC-1": {
                    "register_id": "LOCAL-RC-1",
                    "evidence_id": records["LOCAL-RC-1"]["Evidence"],
                    "pinned_backend_sha": LOCAL_RC_1_PINNED_BACKEND_SHA,
                    "pinned_frontend_sha": LOCAL_RC_1_PINNED_FRONTEND_SHA,
                    "historical_predecessor_backend_sha": LOCAL_RC_1_HISTORICAL_BACKEND_SHA,
                    "environment": "orbstack-debian12-arm64-local-rc1",
                    "scope": "combined_control_plan_local_rc1",
                    "campaign_ledger_eligible": False,
                    "aws_actions_authorized": False,
                    "applies_to_candidate": rc1_applies,
                    "transfers_to_newer_sha": False,
                },
                "LOCAL-RC-2": {
                    "register_id": "W2-S2",
                    "evidence_id": records["W2-S2"]["Evidence"],
                    "source_register_sha": LOCAL_RC_2_REGISTER_SOURCE_SHA,
                    "pinned_backend_sha": LOCAL_RC_2_PINNED_BACKEND_SHA,
                    "pinned_frontend_sha": None,
                    "environment": "gce-e2-medium-4gb-linux-x86_64",
                    "scope": "canal-control-api-disposable-stack-only",
                    "applies_to_candidate": rc2_applies,
                    "transfers_to_newer_sha": False,
                },
            },
            "hosted_ci": {
                "gate_id": "O-CI",
                "status": "blocked",
                "register_local_status": records["O-CI"]["Local"],
                "register_production_status": records["O-CI"]["Production"],
                "nonzero_step_run_verified": False,
                "billing_lock_exception_grants_ci_acceptance": False,
            },
            "security_and_history": {
                "s01_source_complete": records["S01"]["Source"] == "source-complete",
                "unqualified_completion_blocked": True,
                "gates": security_gates,
            },
            "branch_protection": {
                "final_handoff_blocked": True,
                "O-PROT-1": {
                    "register_local_status": records["O-PROT-1"]["Local"],
                    "register_production_status": records["O-PROT-1"]["Production"],
                    "backend_require_code_owner_reviews": backend_codeowners,
                    "backend_enforce_admins": backend_enforce_admins,
                    "backend_effective_verified": False,
                    "frontend_effective_verified": False,
                    "frontend_blocker": "github_free_plan_http_403_or_upstream_perms",
                },
                "O-PROT-2": {
                    "register_local_status": records["O-PROT-2"]["Local"],
                    "register_production_status": records["O-PROT-2"]["Production"],
                    "required_checks_bound_backend": False,
                    "required_checks_bound_frontend": False,
                    "trusted_app_id_verified": False,
                    "depends_on_live_o_ci": True,
                },
            },
            "operational_authority": {
                "all_false_by_default": True,
                "separate_operator_record_present": False,
                "source_merge_grants_authority": False,
                "draft_manifest_grants_authority": False,
            },
        },
        "authority_flags": _default_authority_flags(),
        "operator_authority_record": None,
        "services": services,
        "deferred_and_unaccepted_gates": deferred_gates,
        "blockers": _derive_blockers(records, commit_sha, resolved_fe_sha, resolved_fe_lock),
    }

    if _resolve_head_commit(root) != commit_sha:
        raise ManifestValidationError("CANDIDATE_HEAD_MOVED", "repo_root")

    gen_sanitization_errors: list[ValidationIssue] = []
    _scan_sanitization(manifest, "manifest", gen_sanitization_errors)
    if gen_sanitization_errors:
        raise ManifestValidationError("GENERATED_MANIFEST_UNSANITIZED", "manifest")
    return manifest


def _check_closed_keys(
    mapping: Mapping[str, Any],
    allowed: frozenset[str] | set[str],
    container_subject: str,
    errors: list[ValidationIssue],
) -> None:
    if any(key not in allowed for key in mapping):
        errors.append(ValidationIssue("UNKNOWN_FIELD", container_subject, "schema"))


def _validate_authority_map(
    flags: Any,
    prefix: str,
    errors: list[ValidationIssue],
) -> None:
    if not isinstance(flags, Mapping):
        errors.append(ValidationIssue("AUTHORITY_FLAG_MISSING", prefix, "authority"))
        return
    _check_closed_keys(flags, set(AUTHORITY_FLAG_NAMES), f"{prefix}.authority_flags", errors)
    for name in AUTHORITY_FLAG_NAMES:
        if name not in flags:
            errors.append(ValidationIssue("AUTHORITY_FLAG_MISSING", f"{prefix}.{name}", "authority"))
        elif flags[name] is not False:
            errors.append(ValidationIssue("AUTHORITY_FLAG_FORBIDDEN", f"{prefix}.{name}", "authority"))


def _validate_required_db_suites(
    service_id: str,
    expected_sha: str,
    suites: Any,
    ref_suites: Mapping[str, Mapping[str, Any]],
    errors: list[ValidationIssue],
) -> None:
    expected_suite_ids = REQUIRED_DB_SUITES_BY_SERVICE[service_id]
    if not isinstance(suites, Mapping):
        errors.append(ValidationIssue("REQUIRED_DB_SUITE_MISSING", service_id, "database_qualification"))
        return
    _check_closed_keys(suites, set(expected_suite_ids), f"{service_id}.required_db_suites", errors)
    for suite_id in expected_suite_ids:
        subject = f"{service_id}:{suite_id}"
        if suite_id not in suites or not isinstance(suites[suite_id], Mapping):
            errors.append(ValidationIssue("REQUIRED_DB_SUITE_MISSING", subject, "database_qualification"))
            continue
        rec = suites[suite_id]
        ref_rec = ref_suites[suite_id]
        _check_closed_keys(rec, set(ref_rec.keys()), subject, errors)

        had_specific_error = False
        if rec.get("required") is not True:
            errors.append(ValidationIssue("REQUIRED_DB_DOWNGRADE_FORBIDDEN", subject, "database_qualification"))
            had_specific_error = True
        if rec.get("suite_id") != suite_id or rec.get("candidate_sha") != expected_sha:
            errors.append(ValidationIssue("REQUIRED_DB_EVIDENCE_INVALID", subject, "database_qualification"))
            had_specific_error = True

        passed_runs = rec.get("passed_runs")
        required_runs = rec.get("required_runs")
        skipped_count = rec.get("skipped_count")
        failed_count = rec.get("failed_count")
        distinct_run_ids = rec.get("distinct_run_ids")
        accepted = rec.get("accepted")

        counts_ok = all(
            _is_strict_int(val) and val >= 0
            for val in (passed_runs, required_runs, skipped_count, failed_count)
        )
        if not counts_ok or required_runs != 3:
            errors.append(ValidationIssue("REQUIRED_DB_EVIDENCE_INVALID", subject, "database_qualification"))
            continue

        if skipped_count > 0:
            errors.append(ValidationIssue("REQUIRED_DB_SKIP_FORBIDDEN", subject, "database_qualification"))
            had_specific_error = True

        if not isinstance(distinct_run_ids, list) or not all(
            isinstance(run_id, str) and bool(run_id) for run_id in distinct_run_ids
        ):
            errors.append(ValidationIssue("REQUIRED_DB_EVIDENCE_INVALID", subject, "database_qualification"))
            continue
        if len(set(distinct_run_ids)) != len(distinct_run_ids):
            errors.append(ValidationIssue("REQUIRED_DB_EVIDENCE_INVALID", subject, "database_qualification"))
            had_specific_error = True
        if passed_runs != len(distinct_run_ids):
            errors.append(ValidationIssue("REQUIRED_DB_EVIDENCE_INVALID", subject, "database_qualification"))
            had_specific_error = True

        if not isinstance(accepted, bool):
            errors.append(ValidationIssue("REQUIRED_DB_EVIDENCE_INVALID", subject, "database_qualification"))
            continue

        if accepted is True:
            if (
                rec.get("status") != "passed"
                or passed_runs < 3
                or len(set(distinct_run_ids)) < 3
                or failed_count > 0
                or skipped_count > 0
                or rec.get("candidate_sha") != expected_sha
            ):
                errors.append(ValidationIssue("REQUIRED_DB_EVIDENCE_INVALID", subject, "database_qualification"))
                had_specific_error = True
            else:
                errors.append(ValidationIssue("DRAFT_ONLY_CERTIFICATION_REQUIRED", subject, "certification"))
                had_specific_error = True

        if not had_specific_error and not _strict_equal(rec, ref_rec):
            errors.append(ValidationIssue("REQUIRED_DB_EVIDENCE_INVALID", subject, "database_qualification"))


def _validate_held_outcome(
    service_id: str,
    submitted: Any,
    reference: Mapping[str, Any],
    errors: list[ValidationIssue],
) -> None:
    if not isinstance(submitted, Mapping):
        errors.append(ValidationIssue("HELD_OUTCOME_VISIBILITY_VIOLATION", service_id, "held_outcomes"))
        return
    _check_closed_keys(submitted, set(reference.keys()), f"{service_id}.held_outcome_visibility", errors)
    if (
        submitted.get("visible") is not True
        or submitted.get("coerced_to_processed") is not False
        or submitted.get("unknown_counts_remain_unknown") is not True
    ):
        errors.append(ValidationIssue("HELD_OUTCOME_VISIBILITY_VIOLATION", service_id, "held_outcomes"))
        return

    codes = submitted.get("required_reason_codes")
    statuses = submitted.get("held_statuses")
    if (
        not isinstance(codes, list)
        or not all(isinstance(code, str) for code in codes)
        or not isinstance(statuses, list)
        or not all(isinstance(st, str) for st in statuses)
    ):
        errors.append(ValidationIssue("HELD_OUTCOME_VISIBILITY_VIOLATION", service_id, "held_outcomes"))
        return

    if service_id in {"smartfarm-water-control", "smartfarm-dark-pm2"}:
        if (
            submitted.get("applicable") is not True
            or submitted.get("auto_replay_prohibited") is not True
            or submitted.get("operator_reconciliation_required") is not True
            or submitted.get("additional_reason_codes_preserved") is not True
            or "held" not in statuses
            or not set(REQUIRED_SMARTFARM_HELD_CODES).issubset(set(codes))
        ):
            errors.append(ValidationIssue("HELD_OUTCOME_VISIBILITY_VIOLATION", service_id, "held_outcomes"))
            return
    elif service_id in {"canal-control-api", "scada-gate-control"}:
        if (
            submitted.get("applicable") is not True
            or submitted.get("auto_replay_prohibited") is not True
            or submitted.get("operator_reconciliation_required") is not True
            or submitted.get("distinct_in_doubt_status") != "execution_in_doubt"
            or "held" not in statuses
        ):
            errors.append(ValidationIssue("HELD_OUTCOME_VISIBILITY_VIOLATION", service_id, "held_outcomes"))
            return
    elif service_id == "sensor-data":
        if (
            submitted.get("applicable") is not True
            or not _strict_equal(submitted.get("ack_boundary"), reference["ack_boundary"])
        ):
            errors.append(ValidationIssue("HELD_OUTCOME_VISIBILITY_VIOLATION", service_id, "held_outcomes"))
            return

    if not _strict_equal(submitted, reference):
        errors.append(ValidationIssue("HELD_OUTCOME_VISIBILITY_VIOLATION", service_id, "held_outcomes"))


def validate_release_manifest(
    manifest: Mapping[str, Any],
    *,
    repo_root: Path | None = None,
    frontend_sha: str | None = None,
    frontend_package_lock_sha256: str | None = None,
) -> ValidationResult:
    """Validate a submitted ``P08-draft`` manifest against candidate Git truth."""
    reference = create_development_release_manifest(
        repo_root=repo_root,
        frontend_sha=frontend_sha,
        frontend_package_lock_sha256=frontend_package_lock_sha256,
    )
    trusted_blockers = tuple(
        ValidationIssue(code=b["code"], subject=b["subject"], category=b["category"])
        for b in reference["blockers"]
    )
    errors: list[ValidationIssue] = []

    if not isinstance(manifest, Mapping):
        errors.append(ValidationIssue("INVALID_MANIFEST_TYPE", "manifest", "schema"))
        return ValidationResult(
            structurally_valid=False,
            certification_status=CERTIFICATION_STATUS_DRAFT_BLOCKED,
            release_ready=False,
            operational_authority=False,
            errors=tuple(errors),
            blockers=trusted_blockers,
        )

    _check_closed_keys(manifest, _ROOT_ALLOWED_KEYS, "manifest", errors)
    _scan_sanitization(manifest, "manifest", errors, trusted_ref=reference)

    if manifest.get("schema_version") != SCHEMA_VERSION:
        errors.append(ValidationIssue("SCHEMA_VERSION_MISMATCH", "schema_version", "schema"))
    if (
        manifest.get("manifest_stage") != MANIFEST_STAGE_DRAFT
        or manifest.get("certification_status") != CERTIFICATION_STATUS_DRAFT_BLOCKED
        or manifest.get("release_ready") is not False
    ):
        errors.append(ValidationIssue("DRAFT_ONLY_CERTIFICATION_REQUIRED", "manifest", "certification"))

    if not _strict_equal(manifest.get("candidate"), reference["candidate"]):
        errors.append(ValidationIssue("CANDIDATE_IDENTITY_MISMATCH", "candidate", "candidate"))

    if "operator_authority_record" not in manifest:
        errors.append(ValidationIssue("AUTHORITY_RECORD_MISSING", "operator_authority_record", "authority"))
    elif manifest["operator_authority_record"] is not None:
        errors.append(
            ValidationIssue("AUTHORITY_RECORD_FORBIDDEN_IN_DRAFT", "operator_authority_record", "authority")
        )
    _validate_authority_map(manifest.get("authority_flags"), "root", errors)

    # Validate evidence boundaries with closed schemas & strict type parity
    boundaries = manifest.get("evidence_boundaries")
    ref_boundaries = reference["evidence_boundaries"]
    if not isinstance(boundaries, Mapping):
        errors.append(ValidationIssue("EVIDENCE_BOUNDARIES_MISSING", "evidence_boundaries", "schema"))
    else:
        _check_closed_keys(boundaries, set(ref_boundaries.keys()), "evidence_boundaries", errors)

        if not _strict_equal(boundaries.get("source_green"), ref_boundaries["source_green"]):
            errors.append(ValidationIssue("SOURCE_BOUNDARY_MISMATCH", "source_green", "boundaries"))
        if not _strict_equal(boundaries.get("operational_authority"), ref_boundaries["operational_authority"]):
            errors.append(ValidationIssue("AUTHORITY_BOUNDARY_MISMATCH", "operational_authority", "authority"))

        local_rt = boundaries.get("local_runtime")
        ref_rt = ref_boundaries["local_runtime"]
        if not isinstance(local_rt, Mapping):
            errors.append(ValidationIssue("LOCAL_RUNTIME_PIN_MISMATCH", "local_runtime", "runtime"))
        else:
            _check_closed_keys(local_rt, set(ref_rt.keys()), "evidence_boundaries.local_runtime", errors)
            for rc_key in ("LOCAL-RC-1", "LOCAL-RC-2"):
                sub_rc = local_rt.get(rc_key)
                ref_rc = ref_rt[rc_key]
                if not isinstance(sub_rc, Mapping):
                    errors.append(ValidationIssue("LOCAL_RUNTIME_PIN_MISMATCH", rc_key, "runtime"))
                    continue
                if sub_rc.get("applies_to_candidate") is not ref_rc["applies_to_candidate"] or sub_rc.get(
                    "transfers_to_newer_sha"
                ) is not False:
                    errors.append(ValidationIssue("ACCEPTANCE_SHA_TRANSFER", rc_key, "runtime"))
                if not _strict_equal(sub_rc, ref_rc):
                    errors.append(ValidationIssue("LOCAL_RUNTIME_PIN_MISMATCH", rc_key, "runtime"))

        if not _strict_equal(boundaries.get("hosted_ci"), ref_boundaries["hosted_ci"]):
            errors.append(ValidationIssue("HOSTED_CI_STATE_MISMATCH", "O-CI", "hosted_ci"))

        sec = boundaries.get("security_and_history")
        ref_sec = ref_boundaries["security_and_history"]
        if not isinstance(sec, Mapping):
            errors.append(ValidationIssue("SECURITY_STATE_MISMATCH", "security_and_history", "security"))
        else:
            _check_closed_keys(sec, set(ref_sec.keys()), "evidence_boundaries.security_and_history", errors)
            if (
                sec.get("unqualified_completion_blocked") is not True
                or sec.get("s01_source_complete") is not ref_sec["s01_source_complete"]
            ):
                errors.append(ValidationIssue("SECURITY_STATE_MISMATCH", "security_and_history", "security"))
            sec_gates = sec.get("gates")
            if not isinstance(sec_gates, Mapping):
                errors.append(ValidationIssue("SECURITY_STATE_MISMATCH", "security_and_history", "security"))
            else:
                _check_closed_keys(
                    sec_gates,
                    set(SECURITY_GATE_IDS),
                    "evidence_boundaries.security_and_history.gates",
                    errors,
                )
                for gate_id in SECURITY_GATE_IDS:
                    if not _strict_equal(sec_gates.get(gate_id), ref_sec["gates"][gate_id]):
                        errors.append(ValidationIssue("SECURITY_STATE_MISMATCH", gate_id, "security"))

        prot = boundaries.get("branch_protection")
        ref_prot = ref_boundaries["branch_protection"]
        if not isinstance(prot, Mapping):
            errors.append(ValidationIssue("PROTECTION_STATE_MISMATCH", "branch_protection", "governance"))
        else:
            _check_closed_keys(prot, set(ref_prot.keys()), "evidence_boundaries.branch_protection", errors)
            if prot.get("final_handoff_blocked") is not True:
                errors.append(ValidationIssue("PROTECTION_STATE_MISMATCH", "branch_protection", "governance"))
            for prot_id in PROTECTION_GATE_IDS:
                if not _strict_equal(prot.get(prot_id), ref_prot[prot_id]):
                    errors.append(ValidationIssue("PROTECTION_STATE_MISMATCH", prot_id, "governance"))

    # Validate services
    services = manifest.get("services")
    ref_services = reference["services"]
    if not isinstance(services, Mapping):
        errors.append(ValidationIssue("SERVICE_ARTIFACT_MISSING", "services", "artifacts"))
    else:
        _check_closed_keys(services, set(ref_services.keys()), "services", errors)
        for service_id in REQUIRED_SERVICE_IDS:
            if service_id not in services or not isinstance(services[service_id], Mapping):
                errors.append(ValidationIssue("SERVICE_ARTIFACT_MISSING", service_id, "artifacts"))
                continue
            sub_svc = services[service_id]
            ref_svc = ref_services[service_id]
            allowed_svc_keys = (
                _SMARTFARM_PM2_SERVICE_ALLOWED_KEYS
                if service_id == "smartfarm-dark-pm2"
                else _BASE_SERVICE_ALLOWED_KEYS
            )
            _check_closed_keys(sub_svc, allowed_svc_keys, f"services.{service_id}", errors)

            if (
                sub_svc.get("service_id") != service_id
                or sub_svc.get("repo_scope") != ref_svc["repo_scope"]
                or sub_svc.get("artifact_kind") != ref_svc["artifact_kind"]
                or sub_svc.get("source_sha") != ref_svc["source_sha"]
            ):
                errors.append(ValidationIssue("SERVICE_IDENTITY_MISMATCH", service_id, "artifacts"))
            if not _strict_equal(sub_svc.get("dependency_inputs"), ref_svc["dependency_inputs"]):
                errors.append(ValidationIssue("DEPENDENCY_DIGEST_MISMATCH", service_id, "artifacts"))
            if (
                sub_svc.get("dependency_closure_status") != ref_svc["dependency_closure_status"]
                or sub_svc.get("built_artifact_status") != ref_svc["built_artifact_status"]
            ):
                errors.append(ValidationIssue("ARTIFACT_STATUS_MISMATCH", service_id, "artifacts"))

            sub_contracts = sub_svc.get("schema_contract_set")
            ref_contracts = ref_svc["schema_contract_set"]
            if not isinstance(sub_contracts, Mapping):
                errors.append(ValidationIssue("CONTRACT_SET_MISMATCH", service_id, "contracts"))
            else:
                _check_closed_keys(
                    sub_contracts,
                    set(ref_contracts.keys()),
                    f"services.{service_id}.schema_contract_set",
                    errors,
                )
                if (
                    not _strict_equal(
                        sub_contracts.get("contract_manifests"), ref_contracts["contract_manifests"]
                    )
                    or not _strict_equal(
                        sub_contracts.get("unmanifested_historical_surfaces"),
                        ref_contracts["unmanifested_historical_surfaces"],
                    )
                    or not _strict_equal(
                        sub_contracts.get("external_contract_refs"),
                        ref_contracts["external_contract_refs"],
                    )
                ):
                    errors.append(ValidationIssue("CONTRACT_SET_MISMATCH", service_id, "contracts"))
                if not _strict_equal(sub_contracts.get("migrations"), ref_contracts["migrations"]):
                    errors.append(ValidationIssue("MIGRATION_SET_MISMATCH", service_id, "migrations"))

            sub_env = sub_svc.get("accepted_environment")
            if not isinstance(sub_env, Mapping) or not _strict_equal(sub_env, ref_svc["accepted_environment"]):
                errors.append(ValidationIssue("ACCEPTANCE_SHA_TRANSFER", service_id, "runtime"))

            if not _strict_equal(sub_svc.get("dark_flags"), ref_svc["dark_flags"]):
                errors.append(ValidationIssue("DARK_FLAG_VIOLATION", service_id, "dark_flags"))
            if not _strict_equal(sub_svc.get("policy_prohibitions"), ref_svc["policy_prohibitions"]):
                errors.append(ValidationIssue("POLICY_PROHIBITION_VIOLATION", service_id, "dark_flags"))

            _validate_held_outcome(
                service_id,
                sub_svc.get("held_outcome_visibility"),
                ref_svc["held_outcome_visibility"],
                errors,
            )
            _validate_authority_map(sub_svc.get("authority_flags"), service_id, errors)

            sub_test = sub_svc.get("test_evidence")
            ref_test = ref_svc["test_evidence"]
            if not isinstance(sub_test, Mapping):
                errors.append(ValidationIssue("TEST_EVIDENCE_MISSING", service_id, "test_evidence"))
            else:
                _check_closed_keys(sub_test, set(ref_test.keys()), f"services.{service_id}.test_evidence", errors)
                if (
                    not _strict_equal(sub_test.get("register_ids"), ref_test["register_ids"])
                    or not _strict_equal(sub_test.get("source_statuses"), ref_test["source_statuses"])
                    or not _strict_equal(sub_test.get("local_statuses"), ref_test["local_statuses"])
                ):
                    errors.append(ValidationIssue("TEST_EVIDENCE_MISMATCH", service_id, "test_evidence"))
                if not _strict_equal(sub_test.get("hosted_ci"), ref_test["hosted_ci"]):
                    errors.append(ValidationIssue("HOSTED_CI_STATE_MISMATCH", service_id, "hosted_ci"))
                _validate_required_db_suites(
                    service_id,
                    ref_svc["source_sha"],
                    sub_test.get("required_db_suites"),
                    ref_test["required_db_suites"],
                    errors,
                )

            if service_id == "smartfarm-dark-pm2":
                if not _strict_equal(
                    sub_svc.get("smartfarm_dark_pm2_contract"),
                    ref_svc["smartfarm_dark_pm2_contract"],
                ):
                    errors.append(
                        ValidationIssue("SMARTFARM_DARK_ARTIFACT_VIOLATION", service_id, "smartfarm")
                    )

    # Validate deferred & field-only unaccepted gates
    deferred = manifest.get("deferred_and_unaccepted_gates")
    ref_deferred = reference["deferred_and_unaccepted_gates"]
    if not isinstance(deferred, Mapping):
        errors.append(ValidationIssue("DEFERRED_GATE_VIOLATION", "deferred_and_unaccepted_gates", "deferred"))
    else:
        _check_closed_keys(deferred, set(ref_deferred.keys()), "deferred_and_unaccepted_gates", errors)
        for gate_id in DEFERRED_UNACCEPTED_GATE_IDS:
            if not _strict_equal(deferred.get(gate_id), ref_deferred[gate_id]):
                errors.append(ValidationIssue("DEFERRED_GATE_VIOLATION", gate_id, "deferred"))

    if not _strict_equal(manifest.get("blockers"), reference["blockers"]):
        errors.append(ValidationIssue("BLOCKER_LIST_MISMATCH", "blockers", "certification"))

    return ValidationResult(
        structurally_valid=len(errors) == 0,
        certification_status=CERTIFICATION_STATUS_DRAFT_BLOCKED,
        release_ready=False,
        operational_authority=False,
        errors=tuple(errors),
        blockers=trusted_blockers,
    )


class _SilentArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that never echoes untrusted CLI arguments to stderr."""

    def error(self, _message: str) -> NoReturn:
        raise ManifestValidationError("CLI_ARGUMENT_ERROR", "cli")


def _read_bounded_manifest_bytes(manifest_path: Path | None) -> bytes:
    if manifest_path is None:
        raw = sys.stdin.buffer.read(_MAX_BLOB_BYTES + 1)
        if len(raw) > _MAX_BLOB_BYTES:
            raise ManifestValidationError("INPUT_TOO_LARGE", "manifest_input")
        return raw

    if manifest_path.is_symlink():
        raise ManifestValidationError("UNSAFE_MANIFEST_INPUT", "manifest_input")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(manifest_path, flags)
    except OSError as exc:
        raise ManifestValidationError("IO_ERROR", "manifest_input") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ManifestValidationError("UNSAFE_MANIFEST_INPUT", "manifest_input")
        if st.st_size > _MAX_BLOB_BYTES:
            raise ManifestValidationError("INPUT_TOO_LARGE", "manifest_input")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > _MAX_BLOB_BYTES:
                raise ManifestValidationError("INPUT_TOO_LARGE", "manifest_input")
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _build_arg_parser() -> _SilentArgumentParser:
    parser = _SilentArgumentParser(
        prog="release_manifest.py",
        description="Offline P08-draft dark-release manifest generator and validator.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    gen = sub.add_parser("generate", help="Emit sanitized P08-draft manifest JSON to stdout.")
    gen.add_argument("--repo", type=Path, default=None, help="Git repository root.")
    gen.add_argument("--backend-sha", type=str, default=None, help="Expected 40-char HEAD commit SHA.")
    gen.add_argument("--frontend-sha", type=str, default=None, help="Pinned 40-char frontend SHA.")
    gen.add_argument(
        "--frontend-lock-sha256",
        type=str,
        default=None,
        help="Externally verified 64-char SHA-256 of frontend package-lock.json.",
    )

    val = sub.add_parser("validate", help="Validate a P08-draft manifest JSON file or stdin.")
    val.add_argument("--repo", type=Path, default=None, help="Git repository root.")
    val.add_argument("--manifest", type=Path, default=None, help="Path to manifest JSON (reads stdin if omitted).")
    val.add_argument("--frontend-sha", type=str, default=None, help="Pinned 40-char frontend SHA.")
    val.add_argument(
        "--frontend-lock-sha256",
        type=str,
        default=None,
        help="Externally verified 64-char SHA-256 of frontend package-lock.json.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_arg_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
        if args.command == "generate":
            manifest = create_development_release_manifest(
                repo_root=args.repo,
                backend_sha=args.backend_sha,
                frontend_sha=args.frontend_sha,
                frontend_package_lock_sha256=args.frontend_lock_sha256,
            )
            sys.stdout.write(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
            return 0

        raw_bytes = _read_bounded_manifest_bytes(args.manifest)
        payload = _strict_json_loads(raw_bytes, "manifest_input")
        result = validate_release_manifest(
            payload,
            repo_root=args.repo,
            frontend_sha=args.frontend_sha,
            frontend_package_lock_sha256=args.frontend_lock_sha256,
        )
        out = {
            "structurally_valid": result.structurally_valid,
            "certification_status": result.certification_status,
            "release_ready": result.release_ready,
            "operational_authority": result.operational_authority,
            "errors": [asdict(item) for item in result.errors],
            "blockers": [asdict(item) for item in result.blockers],
        }
        sys.stdout.write(json.dumps(out, indent=2, sort_keys=True) + "\n")
        return 0 if result.structurally_valid else 1
    except ManifestValidationError as exc:
        err_payload = {
            "structurally_valid": False,
            "certification_status": CERTIFICATION_STATUS_DRAFT_BLOCKED,
            "release_ready": False,
            "operational_authority": False,
            "errors": [{"code": exc.code, "subject": exc.subject, "category": "fatal"}],
        }
        sys.stdout.write(json.dumps(err_payload, indent=2, sort_keys=True) + "\n")
        return 1
    except OSError:
        err_payload = {
            "structurally_valid": False,
            "certification_status": CERTIFICATION_STATUS_DRAFT_BLOCKED,
            "release_ready": False,
            "operational_authority": False,
            "errors": [{"code": "IO_ERROR", "subject": "manifest_input", "category": "fatal"}],
        }
        sys.stdout.write(json.dumps(err_payload, indent=2, sort_keys=True) + "\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
