"""Contract, static hygiene, and real linux/amd64 container dark-mode smoke tests for W3-S1b.

Covers the three IoT / SmartFarm / Notifier Node.js service Dockerfiles:
- services/sensor-data/{Dockerfile,.dockerignore}
- services/smartfarm-water-control/{Dockerfile,.dockerignore}
- services/daily-chart-notifier/{Dockerfile,.dockerignore}

Note on scope: container runtime checks run hermetically under `--network=none` as dark-mode
component/startup smokes with zero external DB, MSSQL, AWS, or SMTP contact. Live disposable
TimescaleDB/MSSQL integration qualification (`P06-L`) remains separately gated.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import re
import secrets
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator, Sequence

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCANNER_PATH = ROOT / "tools/security/scan_tracked_secrets.py"

EXPECTED_SYNTAX = (
    "# syntax=docker/dockerfile:1.7"
    "@sha256:a57df69d0ea827fb7266491f2813635de6f17269be881f696fbfdf2d83dda33e"
)
EXPECTED_BASE_IMAGE = (
    "node:22-bookworm-slim"
    "@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e"
)
EXPECTED_UID_GID = "10001:10001"
EXPECTED_RUN_LABEL_KEY = "munbon.w3s1b.run"

SERVICES = (
    "sensor-data",
    "smartfarm-water-control",
    "daily-chart-notifier",
)

EXPECTED_NOTIFIER_JS_FILES = (
    "config.js",
    "email.js",
    "index.js",
    "log-fetcher.js",
    "log-window.js",
    "runner.js",
    "scheduler.js",
    "screenshot.js",
    "types.js",
    "utils/logger.js",
    "utils/temp.js",
    "utils/time.js",
)

EXPECTED_SMARTFARM_DARK_ENV = {
    "NODE_ENV": "production",
    "HOME": "/tmp",
    "TZ": "Asia/Bangkok",
    "SMARTFARM_RUNTIME_MODE": "api",
    "SMARTFARM_HTTP_HOST": "127.0.0.1",
    "SMARTFARM_ALLOW_VALVE_COMMANDS": "false",
    "SMARTFARM_SKIP_DOTENV": "true",
    "ENABLE_CONTROL_CRON": "false",
    "ENABLE_PLANNING_CRON": "false",
    "ENABLE_PROGRESS_CRON": "false",
    "ZIP_WATCH_DIR": "/tmp/datauploads",
}

EXPECTED_SENSOR_DARK_ENV = {
    "NODE_ENV": "production",
    "HOME": "/tmp",
    "ENABLE_DUAL_WRITE": "false",
}

EXPECTED_NOTIFIER_DARK_ENV = {
    "NODE_ENV": "production",
    "HOME": "/tmp",
    "TZ": "Asia/Bangkok",
    "RUN_IMMEDIATELY": "false",
    "PUPPETEER_SKIP_CHROMIUM_DOWNLOAD": "true",
    "PUPPETEER_SKIP_DOWNLOAD": "true",
    "PUPPETEER_EXECUTABLE_PATH": "/usr/bin/chromium",
    "XDG_CACHE_HOME": "/tmp/.cache",
    "XDG_CONFIG_HOME": "/tmp/.config",
    "DBUS_SESSION_BUS_ADDRESS": "/dev/null",
}

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

_CREDENTIAL_URI_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s:@]+):([^/\s@]+)@")
_SENSITIVE_KV_RE = re.compile(
    r"(?i)([\"']?[a-z0-9_.-]*(?:pass(?:word)?|secret|token|api[_-]?key|authorization|cookie)[a-z0-9_.-]*[\"']?)"
    r"(\s*[:=]\s*)(?:(?:\"[^\"]*\")|(?:'[^']*')|([^\s,;}]+))"
)
_AUTH_SCHEME_RE = re.compile(r"(?i)\b((?:bearer|basic)\s+)[A-Za-z0-9._~+/=-]+")


@dataclass(frozen=True)
class BuiltImage:
    service: str
    tag: str
    image_id: str


def _dockerfile_path(service: str) -> Path:
    return ROOT / "services" / service / "Dockerfile"


def _dockerignore_path(service: str) -> Path:
    return ROOT / "services" / service / ".dockerignore"


def _sanitize_diagnostic(text: str, *, max_chars: int = 320) -> str:
    """Redact credential-bearing patterns and bound length before surfacing in test failures."""
    cleaned = _CREDENTIAL_URI_RE.sub(r"\1[redacted]:[redacted]@", text or "")
    cleaned = _AUTH_SCHEME_RE.sub(r"\1[redacted]", cleaned)
    cleaned = _SENSITIVE_KV_RE.sub(r"\1\2[redacted]", cleaned)
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > max_chars:
        return f"{cleaned[:max_chars]}... [truncated]"
    return cleaned


def _format_safe_failure(
    service: str,
    operation: str,
    proc: subprocess.CompletedProcess[str],
) -> str:
    summary = _sanitize_diagnostic(proc.stderr or proc.stdout)
    return f"{service} {operation} failed (rc={proc.returncode}): {summary}"


def _read_dockerignore_rules(path: Path) -> list[str]:
    assert path.is_file(), f"missing {path}"
    rules: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        rules.append(line)
    return rules


def _compile_dockerignore_regex(pat: str) -> re.Pattern[str]:
    """Compile a Docker/BuildKit .dockerignore pattern faithfully (single '*' never crosses '/')."""
    normalized = pat.strip().lstrip("/")
    if normalized.endswith("/") and normalized != "/":
        normalized = normalized.rstrip("/")

    out: list[str] = ["^"]
    idx = 0
    length = len(normalized)
    while idx < length:
        if normalized.startswith("**/", idx):
            out.append("(?:.*/)?")
            idx += 3
        elif normalized[idx : idx + 2] == "**":
            out.append(".*")
            idx += 2
        elif normalized[idx] == "*":
            out.append("[^/]*")
            idx += 1
        elif normalized[idx] == "?":
            out.append("[^/]")
            idx += 1
        else:
            out.append(re.escape(normalized[idx]))
            idx += 1
    out.append("(?:/.*)?$")
    return re.compile("".join(out))


def _match_dockerignore_pattern(rel_path: str, pat: str) -> bool:
    rel = rel_path.lstrip("/")
    return _compile_dockerignore_regex(pat).match(rel) is not None


def _is_ignored(rel_path: str, rules: list[str]) -> bool:
    """Evaluate Dockerignore pattern ordering (last matching rule wins)."""
    ignored = False
    for raw in rules:
        negated = raw.startswith("!")
        pat = raw[1:] if negated else raw
        if _match_dockerignore_pattern(rel_path, pat):
            ignored = not negated
    return ignored


def _parse_dockerfile_instructions(text: str) -> list[tuple[str, str]]:
    """Parse logical Dockerfile instructions, joining backslash continuations and skipping heredocs."""
    instructions: list[tuple[str, str]] = []
    lines = text.splitlines()
    idx = 0
    while idx < len(lines):
        raw = lines[idx].strip()
        idx += 1
        if not raw or raw.startswith("#"):
            continue
        buf = raw
        heredoc_end: str | None = None
        while True:
            hd = re.search(r"<<-?\s*['\"]?([A-Za-z0-9_]+)['\"]?", buf)
            if hd and heredoc_end is None:
                heredoc_end = hd.group(1)
            if buf.endswith("\\") and idx < len(lines):
                buf = buf[:-1].rstrip() + " " + lines[idx].strip()
                idx += 1
            else:
                break
        if heredoc_end is not None:
            while idx < len(lines) and lines[idx].strip() != heredoc_end:
                idx += 1
            if idx < len(lines) and lines[idx].strip() == heredoc_end:
                idx += 1
        parts = buf.split(None, 1)
        if parts:
            instructions.append((parts[0].upper(), parts[1] if len(parts) > 1 else ""))
    return instructions


def _run_cmd(
    cmd: Sequence[str],
    *,
    timeout: float = 120.0,
    cwd: Path = ROOT,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(cmd),
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _run_container(
    image: BuiltImage,
    run_id: str,
    args: Sequence[str],
    *,
    env: dict[str, str] | None = None,
    entrypoint: str | None = None,
    network: str = "none",
    timeout: float = 60.0,
) -> subprocess.CompletedProcess[str]:
    container_name = f"munbon-w3s1b-{image.service}-{run_id}-{secrets.token_hex(4)}"
    cmd = [
        "docker",
        "run",
        "--name",
        container_name,
        "--platform",
        "linux/amd64",
        "--network",
        network,
        "--label",
        f"{EXPECTED_RUN_LABEL_KEY}={run_id}",
    ]
    if entrypoint is not None:
        cmd.extend(["--entrypoint", entrypoint])
    for key, val in (env or {}).items():
        cmd.extend(["-e", f"{key}={val}"])
    cmd.append(image.tag)
    cmd.extend(args)

    try:
        return _run_cmd(cmd, timeout=timeout)
    finally:
        rm = _run_cmd(["docker", "rm", "-f", container_name], timeout=30.0)
        if rm.returncode != 0:
            err = (rm.stderr or "").lower()
            if "no such container" not in err:
                raise RuntimeError(
                    _format_safe_failure(image.service, f"container rm {container_name}", rm)
                )


def _inspect_image(tag: str, *, service: str = "image") -> dict[str, object]:
    proc = _run_cmd(["docker", "image", "inspect", tag], timeout=30.0)
    assert proc.returncode == 0, _format_safe_failure(service, "docker image inspect", proc)
    payload = json.loads(proc.stdout)
    assert isinstance(payload, list) and len(payload) == 1
    return payload[0]


def _parse_env_list(raw_env: Sequence[str]) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for item in raw_env:
        if "=" in item:
            key, val = item.split("=", 1)
            parsed[key] = val
    return parsed


def _remove_owned_image(
    image: BuiltImage,
    *,
    runner: Callable[[Sequence[str]], subprocess.CompletedProcess[str]] | None = None,
) -> None:
    """Fail-closed image teardown verifying tag ownership against expected immutable ID."""
    exec_fn = runner or (lambda cmd: _run_cmd(cmd, timeout=60.0))
    inspect = exec_fn(["docker", "image", "inspect", "--format", "{{.Id}}", image.tag])
    if inspect.returncode != 0:
        err = (inspect.stderr or "").lower()
        if "no such image" in err or "no such object" in err:
            return
        raise RuntimeError(
            _format_safe_failure(image.service, f"inspect {image.tag} before teardown", inspect)
        )
    actual_id = inspect.stdout.strip()
    if not image.image_id.startswith("sha256:"):
        raise RuntimeError(
            f"refusing to remove {image.tag}: missing immutable expected image ID"
        )
    if actual_id != image.image_id:
        raise RuntimeError(
            f"refusing to remove {image.tag}: expected ID {image.image_id}, found {actual_id}"
        )
    rm = exec_fn(["docker", "rmi", image.tag])
    if rm.returncode != 0:
        raise RuntimeError(_format_safe_failure(image.service, f"rmi {image.tag}", rm))


def _teardown_run_resources(
    run_id: str,
    owned_images: Sequence[BuiltImage],
    *,
    runner: Callable[[Sequence[str]], subprocess.CompletedProcess[str]] | None = None,
) -> list[str]:
    """Remove all containers tagged with run_id and all owned images; return any cleanup errors."""
    exec_fn = runner or (lambda cmd: _run_cmd(cmd, timeout=60.0))
    errors: list[str] = []

    try:
        ps = exec_fn(
            ["docker", "ps", "-aq", "--filter", f"label={EXPECTED_RUN_LABEL_KEY}={run_id}"]
        )
    except Exception as exc:
        errors.append(f"teardown docker ps raised {type(exc).__name__}: {_sanitize_diagnostic(str(exc))}")
    else:
        if ps.returncode != 0:
            errors.append(_format_safe_failure("teardown", "docker ps", ps))
        else:
            for cid in [line.strip() for line in ps.stdout.splitlines() if line.strip()]:
                try:
                    rm = exec_fn(["docker", "rm", "-f", cid])
                except Exception as exc:
                    errors.append(
                        f"teardown docker rm {cid} raised {type(exc).__name__}: "
                        f"{_sanitize_diagnostic(str(exc))}"
                    )
                    continue
                if rm.returncode != 0 and "no such container" not in (rm.stderr or "").lower():
                    errors.append(_format_safe_failure("teardown", f"docker rm {cid}", rm))

    for img in reversed(list(owned_images)):
        try:
            _remove_owned_image(img, runner=exec_fn)
        except Exception as exc:
            errors.append(str(exc))

    return errors


def _load_scanner():
    module_name = "w3_s1b_scan_tracked_secrets"
    spec = importlib.util.spec_from_file_location(module_name, SCANNER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def w3_s1b_run_id() -> str:
    return secrets.token_hex(6)


@pytest.fixture(scope="module")
def built_images(w3_s1b_run_id: str) -> Iterator[dict[str, BuiltImage]]:
    docker_info = _run_cmd(["docker", "info", "--format", "{{.ServerVersion}}"], timeout=15.0)
    assert docker_info.returncode == 0, _format_safe_failure("docker", "info", docker_info)

    images: dict[str, BuiltImage] = {}
    pending_cleanup: list[BuiltImage] = []
    setup_error: BaseException | None = None
    try:
        for service in SERVICES:
            df = _dockerfile_path(service)
            assert df.is_file(), f"missing Dockerfile: {df}"
            assert _dockerignore_path(service).is_file(), (
                f"missing .dockerignore: {_dockerignore_path(service)}"
            )
            tag = f"munbon-w3-s1b-{service}:{w3_s1b_run_id}"
            ctx_dir = ROOT / "services" / service
            with tempfile.TemporaryDirectory(prefix="munbon-w3s1b-iid-") as iid_dir:
                iid_file = Path(iid_dir) / f"{service}.iid"
                build = _run_cmd(
                    [
                        "docker",
                        "build",
                        "--platform",
                        "linux/amd64",
                        "--iidfile",
                        str(iid_file),
                        "-t",
                        tag,
                        "-f",
                        str(df),
                        str(ctx_dir),
                    ],
                    timeout=600.0,
                )
                assert build.returncode == 0, _format_safe_failure(service, "docker build", build)
                built_id = iid_file.read_text(encoding="utf-8").strip()
            assert built_id.startswith("sha256:"), f"unexpected iidfile id: {built_id}"
            # Register immutable build ID immediately before inspect so ownership is always
            # cryptographically verified during teardown even if inspect fails.
            built = BuiltImage(service=service, tag=tag, image_id=built_id)
            pending_cleanup.append(built)

            meta = _inspect_image(tag, service=service)
            inspected_id = str(meta["Id"])
            assert inspected_id == built_id, (
                f"{service} inspected id {inspected_id} != built iidfile id {built_id}"
            )
            images[service] = built
        yield images
    except BaseException as exc:
        setup_error = exc
        raise
    finally:
        teardown_errors = _teardown_run_resources(w3_s1b_run_id, pending_cleanup)
        if teardown_errors:
            if setup_error is not None:
                raise RuntimeError(
                    f"teardown errors after setup failure: {teardown_errors}"
                ) from setup_error
            raise AssertionError(f"image/container teardown errors: {teardown_errors}")


# ---------------------------------------------------------------------------
# T1: Static Dockerfile Contracts (Per-Instruction Enforcement)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("service", SERVICES)
def test_t1_dockerfile_base_pin_multistage_nonroot_and_production_env(service: str):
    df = _dockerfile_path(service)
    assert df.is_file(), f"missing Dockerfile: {df}"
    text = df.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert lines and lines[0].strip() == EXPECTED_SYNTAX, (
        f"{service}/Dockerfile must start with pinned syntax directive {EXPECTED_SYNTAX}"
    )

    instructions = _parse_dockerfile_instructions(text)
    from_args = [arg for op, arg in instructions if op == "FROM"]
    assert len(from_args) >= 2, f"{service}/Dockerfile must be multi-stage (got {from_args})"
    for arg in from_args:
        assert EXPECTED_BASE_IMAGE in arg, (
            f"{service}/Dockerfile FROM must pin {EXPECTED_BASE_IMAGE}: {arg}"
        )
        assert " AS " in arg.upper(), f"{service}/Dockerfile FROM must name stage: {arg}"
        assert "--platform=" not in arg.lower(), (
            f"{service}/Dockerfile should use multi-arch OCI index without const --platform: {arg}"
        )

    assert all(op != "ADD" for op, _ in instructions), f"{service}/Dockerfile must not use ADD"
    assert "--allow-unauthenticated" not in text

    # Every `npm ci` command across all stages MUST include `--ignore-scripts`.
    npm_ci_runs = [arg for op, arg in instructions if op == "RUN" and "npm ci" in arg]
    assert npm_ci_runs, f"{service}/Dockerfile must invoke npm ci"
    for run_arg in npm_ci_runs:
        assert "--ignore-scripts" in run_arg, (
            f"{service}/Dockerfile npm ci missing --ignore-scripts: {run_arg}"
        )

    # Split instructions by stage and inspect the final runtime stage strictly.
    last_from_idx = max(i for i, (op, _) in enumerate(instructions) if op == "FROM")
    runtime_ops = instructions[last_from_idx + 1 :]
    runtime_copies = [arg for op, arg in runtime_ops if op == "COPY"]
    assert runtime_copies, f"{service}/Dockerfile runtime stage must COPY artifacts"
    for copy_arg in runtime_copies:
        assert "--chown=root:root" in copy_arg, (
            f"{service}/Dockerfile runtime COPY missing --chown=root:root: {copy_arg}"
        )

    runtime_users = [arg.strip() for op, arg in runtime_ops if op == "USER"]
    assert runtime_users and runtime_users[-1] == EXPECTED_UID_GID, (
        f"{service}/Dockerfile runtime final USER must be {EXPECTED_UID_GID}: {runtime_users}"
    )

    runtime_env = " ".join(arg for op, arg in runtime_ops if op == "ENV")
    assert "NODE_ENV=production" in runtime_env
    assert "HOME=/tmp" in runtime_env


def test_t1_service_specific_dockerfile_contracts():
    sensor_text = _dockerfile_path("sensor-data").read_text(encoding="utf-8")
    assert "npm run build" in sensor_text
    assert "ENABLE_DUAL_WRITE=false" in sensor_text
    assert 'ENTRYPOINT ["/usr/local/bin/sensor-data-entrypoint.sh"]' in sensor_text
    assert 'CMD ["node", "dist/cmd/server/main.js"]' in sensor_text
    assert "dist/cmd/consumer/main.js" in sensor_text
    assert "Missing required lockfile package" in sensor_text
    assert "HEALTHCHECK" not in sensor_text

    sf_text = _dockerfile_path("smartfarm-water-control").read_text(encoding="utf-8")
    for key, val in EXPECTED_SMARTFARM_DARK_ENV.items():
        assert f"{key}={val}" in sf_text, f"smartfarm Dockerfile missing {key}={val}"
    assert "npm ci --omit=dev --ignore-scripts" in sf_text
    assert "/app/logs" in sf_text
    assert 'CMD ["node", "src/index.js"]' in sf_text
    assert "HEALTHCHECK" not in sf_text

    notifier_text = _dockerfile_path("daily-chart-notifier").read_text(encoding="utf-8")
    assert "npm run build" in notifier_text
    assert "npm ci --omit=dev --ignore-scripts" in notifier_text
    assert "DEBIAN_FRONTEND=noninteractive" in notifier_text
    for key, val in EXPECTED_NOTIFIER_DARK_ENV.items():
        assert f"{key}={val}" in notifier_text, f"notifier Dockerfile missing {key}={val}"
    assert "chromium" in notifier_text
    assert "tini" in notifier_text
    assert "--no-install-recommends" in notifier_text
    assert "test ! -e /usr/lib/chromium/chrome-sandbox" in notifier_text
    assert 'ENTRYPOINT ["/usr/bin/tini", "--"]' in notifier_text
    assert 'CMD ["node", "dist/index.js"]' in notifier_text
    assert "EXPOSE" not in notifier_text
    assert "HEALTHCHECK" not in notifier_text


# ---------------------------------------------------------------------------
# T2: Static .dockerignore Deny-by-Default Contracts & Matcher Fidelity
# ---------------------------------------------------------------------------


def test_t2_dockerignore_matcher_buildkit_fidelity():
    # Double-star directory pattern must match nested files.
    assert _match_dockerignore_pattern("src/services/__tests__/a.js", "**/__tests__/**") is True
    assert _match_dockerignore_pattern("__tests__/a.js", "**/__tests__/**") is True
    # Single '*' MUST NOT cross '/' (unlike naive fnmatch.fnmatch).
    assert _match_dockerignore_pattern("certs/client.key", "*.key") is False
    assert _match_dockerignore_pattern("client.key", "*.key") is True
    assert _match_dockerignore_pattern("certs/client.key", "**/*.key") is True
    assert _match_dockerignore_pattern("src/nested/foo.ts", "src/**/*.ts") is True
    assert _match_dockerignore_pattern("src/nested/foo.json", "src/**/*.ts") is False


@pytest.mark.parametrize("service", SERVICES)
def test_t2_dockerignore_deny_by_default_and_secret_exclusions(service: str):
    path = _dockerignore_path(service)
    rules = _read_dockerignore_rules(path)
    assert rules[0] == "*", f"{service}/.dockerignore must start with deny-by-default '*'"

    for forbidden in (
        ".env",
        ".env.local",
        ".env.ec2",
        ".env.production",
        "src/.env",
        "src/.npmrc",
        "src/credentials.json",
        "src/secret-config.ts",
        "src/secret-config.js",
        "public/credentials.json",
        "migrations/outbox/.env",
        "migrations/outbox/credentials.json",
        "secrets.pem",
        "th-lab01.pem",
        "certs/client.key",
        "certs/ca.crt",
        "bundle.p12",
        "cert.pfx",
        "node_modules/express/index.js",
        "dist/index.js",
        "dist/telegram.js",
        ".dist-staging-1/index.js",
        ".git/config",
        ".DS_Store",
    ):
        assert _is_ignored(forbidden, rules), (
            f"{service}/.dockerignore must exclude {forbidden!r}"
        )


def test_t2_service_specific_dockerignore_allow_and_deny():
    sd_rules = _read_dockerignore_rules(_dockerignore_path("sensor-data"))
    for allowed in (
        "package.json",
        "package-lock.json",
        "tsconfig.json",
        "src/cmd/server/main.ts",
        "src/cmd/consumer/main.ts",
        "src/routes/index.ts",
        "src/transformers/moisture-chart-formatter.ts",
    ):
        assert not _is_ignored(allowed, sd_rules), f"sensor-data must include {allowed!r}"
    for denied in (
        "src/cmd/consumer/main-fixed.ts",
        "src/cmd/consumer/main-original.ts",
        "src/simple-http-server.ts",
        "src/simple-http-server-textplain.ts",
        "src/services/sqs-processor-helpers-fixed.ts",
        "src/services/sqs-processor-helpers-fixed-v2.ts",
        "src/services/sqs-processor-helpers.backup.ts",
        "src/unified-api.js",
        "src/fe/water-level-chart.html",
        "src/simple-http-server-enhanced.ts.skip",
        "src/routes/sql-safety.routes.spec.ts",
        "src/routes/water-level.routes.test.ts",
        "src/utils/__tests__/moisture-parse.test.js",
        "test/integration/foo.spec.ts",
        "ecosystem.config.js",
        "data/sample.json",
    ):
        assert _is_ignored(denied, sd_rules), f"sensor-data must exclude {denied!r}"

    sf_rules = _read_dockerignore_rules(_dockerignore_path("smartfarm-water-control"))
    for allowed in (
        "package.json",
        "package-lock.json",
        "src/index.js",
        "src/runtime/smartfarmRuntime.js",
        "src/config/index.js",
        "scripts/listen-worker.js",
        "scripts/start-smartfarm-workers.js",
        "scripts/run-waterlevel-listener.js",
        "scripts/start-zip-watcher.js",
        "scripts/apply-outbox-migrations.js",
        "config/device-mapping.json",
        "public/health-dashboard.html",
        "migrations/outbox/manifest.json",
        "migrations/outbox/001_sensor_delivery_state.up.sql",
        "migrations/outbox/001_sensor_delivery_state.down.sql",
    ):
        assert not _is_ignored(allowed, sf_rules), f"smartfarm must include {allowed!r}"
    for denied in (
        "scripts/setup-databases.js",
        "scripts/quick-start.sh",
        "scripts/test-ros-integration.js",
        "scripts/test-sensor-integration.js",
        "src/index.cron.spec.js",
        "src/config/index.spec.js",
        "src/services/__tests__/valveCommand.lab.spec.js",
        "public/other.json",
        "tests/unit/foo.test.js",
        "logs/combined.log",
        "datauploads/batch.zip",
    ):
        assert _is_ignored(denied, sf_rules), f"smartfarm must exclude {denied!r}"

    dn_rules = _read_dockerignore_rules(_dockerignore_path("daily-chart-notifier"))
    for allowed in (
        "package.json",
        "package-lock.json",
        "tsconfig.json",
        "scripts/build-clean.mjs",
        "src/index.ts",
        "src/scheduler.ts",
        "src/screenshot.ts",
        "src/utils/time.ts",
    ):
        assert not _is_ignored(allowed, dn_rules), f"notifier must include {allowed!r}"
    for denied in (
        "dist/index.js",
        "dist/telegram.js",
        "src/config.spec.ts",
        "src/scheduler.spec.ts",
        "test/artifact/build-parity.test.mjs",
        "test/integration/report-flow.spec.ts",
        "ecosystem.config.js",
    ):
        assert _is_ignored(denied, dn_rules), f"notifier must exclude {denied!r}"


# ---------------------------------------------------------------------------
# T3: Secret-Scanner Self-Check on W3-S1b Files
# ---------------------------------------------------------------------------


def test_t3_w3_s1b_files_have_zero_blocked_secret_findings():
    scanner = _load_scanner()
    head_oid = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True
    ).strip()
    policy = scanner._load_policy(ROOT, head_oid, object_id_length=len(head_oid))
    targets = [
        "services/sensor-data/Dockerfile",
        "services/sensor-data/.dockerignore",
        "services/smartfarm-water-control/Dockerfile",
        "services/smartfarm-water-control/.dockerignore",
        "services/daily-chart-notifier/Dockerfile",
        "services/daily-chart-notifier/.dockerignore",
        "tests/dev/test_w3_s1b_iot_node_dockerfiles.py",
    ]
    blocked: list[tuple[str, int, str, str]] = []
    for rel in targets:
        path = ROOT / rel
        assert path.is_file(), f"missing {rel}"
        findings = scanner._classify_blob(rel, path.read_bytes(), policy, frozenset())
        blocked.extend(
            (f.file, f.line, f.rule, f.status) for f in findings if f.status == "blocked"
        )
    assert blocked == [], f"blocked secret findings in W3-S1b files: {blocked}"


# ---------------------------------------------------------------------------
# T4 & T5: Built linux/amd64 Architecture, Node 22, Non-Root & Per-File Hygiene
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("service", SERVICES)
def test_t4_built_images_are_linux_amd64_node22_with_dark_env(
    built_images: dict[str, BuiltImage],
    w3_s1b_run_id: str,
    service: str,
):
    image = built_images[service]
    meta = _inspect_image(image.tag, service=service)
    assert meta["Os"] == "linux"
    assert meta["Architecture"] == "amd64"

    config = meta["Config"]
    assert isinstance(config, dict)
    assert config.get("User") == EXPECTED_UID_GID
    env_map = _parse_env_list(config.get("Env") or [])
    assert env_map.get("NODE_ENV") == "production"
    assert env_map.get("HOME") == "/tmp"

    probe = _run_container(
        image,
        w3_s1b_run_id,
        [
            "node",
            "-e",
            (
                "console.log(JSON.stringify({"
                "arch: process.arch,"
                "platform: process.platform,"
                "nodeVersion: process.versions.node,"
                "uid: process.getuid(),"
                "gid: process.getgid(),"
                "nodeEnv: process.env.NODE_ENV"
                "}))"
            ),
        ],
    )
    assert probe.returncode == 0, _format_safe_failure(service, "runtime probe", probe)
    info = json.loads(probe.stdout.strip())
    assert info["arch"] == "x64"
    assert info["platform"] == "linux"
    major = int(info["nodeVersion"].split(".")[0])
    assert major == 22, f"{service} expected Node 22.x (>=18 <23), got {info['nodeVersion']}"
    assert info["uid"] == 10001
    assert info["gid"] == 10001
    assert info["nodeEnv"] == "production"


@pytest.mark.parametrize("service", SERVICES)
def test_t5_images_have_nonroot_ownership_and_zero_baked_secrets_or_telegram(
    built_images: dict[str, BuiltImage],
    w3_s1b_run_id: str,
    service: str,
):
    image = built_images[service]
    allow_logs = "true" if service == "smartfarm-water-control" else "false"
    audit_script = f"""
const fs = require('fs');
const path = require('path');

const allowLogs = {allow_logs};
const appStat = fs.lstatSync('/app');
const appIssues = [];
const nmIssues = [];
const ownershipIssues = [];
let logsChecked = false;

function walk(dir, inNodeModules) {{
  for (const entry of fs.readdirSync(dir, {{ withFileTypes: true }})) {{
    const full = path.join(dir, entry.name);
    const rel = path.relative('/app', full).replace(/\\\\/g, '/');
    const lower = entry.name.toLowerCase();
    const nextInNm = inNodeModules || rel === 'node_modules' || rel.startsWith('node_modules/');
    const st = fs.lstatSync(full);

    if (!st.isSymbolicLink()) {{
      if (allowLogs && rel === 'logs') {{
        logsChecked = true;
        if (st.uid !== 10001 || st.gid !== 10001 || (st.mode & 0o777) !== 0o750) {{
          ownershipIssues.push(`logs:${{st.uid}}:${{st.gid}}:${{(st.mode & 0o777).toString(8)}}`);
        }}
      }} else if (st.uid !== 0 || st.gid !== 0 || (st.mode & 0o022) !== 0) {{
        ownershipIssues.push(`${{rel}}:${{st.uid}}:${{st.gid}}:${{(st.mode & 0o777).toString(8)}}`);
      }}
    }}

    if (!nextInNm) {{
      if (
        lower.startsWith('.env') ||
        lower === '.npmrc' ||
        lower.includes('credentials') ||
        /\\.(pem|key|p12|pfx|crt)$/.test(lower) ||
        lower.includes('telegram') ||
        /\\.(spec|test)\\.[cm]?[jt]s$/.test(lower) ||
        entry.name === '__tests__'
      ) {{
        appIssues.push(rel);
      }}
    }} else if (lower.startsWith('.env') || lower.includes('telegram')) {{
      nmIssues.push(rel);
    }}

    if (entry.isDirectory() && !st.isSymbolicLink()) {{
      walk(full, nextInNm);
    }}
  }}
}}

walk('/app', false);
console.log(JSON.stringify({{
  appUid: appStat.uid,
  appGid: appStat.gid,
  appMode: appStat.mode & 0o777,
  logsChecked,
  appIssues,
  nmIssues,
  ownershipIssues: ownershipIssues.slice(0, 20),
}}));
"""
    proc = _run_container(image, w3_s1b_run_id, ["node", "-e", audit_script])
    assert proc.returncode == 0, _format_safe_failure(service, "hygiene audit", proc)
    result = json.loads(proc.stdout.strip())
    assert result["appUid"] == 0 and result["appGid"] == 0 and result["appMode"] == 0o755
    if service == "smartfarm-water-control":
        assert result["logsChecked"] is True
    assert result["ownershipIssues"] == [], (
        f"{service} non-root/writable ownership violations: {result['ownershipIssues']}"
    )
    assert result["appIssues"] == [], f"{service} unexpected files in /app: {result['appIssues']}"
    assert result["nmIssues"] == [], (
        f"{service} unexpected .env/telegram files in /app/node_modules: {result['nmIssues']}"
    )


# ---------------------------------------------------------------------------
# T6: sensor-data Entrypoints, Pruned Runtime Deps & Fail-Closed Dark Smoke
# ---------------------------------------------------------------------------


def test_t6_sensor_data_entrypoints_pruned_deps_and_fail_closed(
    built_images: dict[str, BuiltImage],
    w3_s1b_run_id: str,
):
    image = built_images["sensor-data"]
    meta = _inspect_image(image.tag, service="sensor-data")
    config = meta["Config"]
    assert isinstance(config, dict)
    assert config.get("Entrypoint") == ["/usr/local/bin/sensor-data-entrypoint.sh"]
    assert config.get("Cmd") == ["node", "dist/cmd/server/main.js"]
    env_map = _parse_env_list(config.get("Env") or [])
    for key, val in EXPECTED_SENSOR_DARK_ENV.items():
        assert env_map.get(key) == val

    # 1. Verify syntax of both entrypoints, live module resolution, pruned dev tools,
    #    and dead-file exclusion.
    check_script = r"""
const fs = require('fs');
const { execFileSync } = require('child_process');

execFileSync(process.execPath, ['--check', '/app/dist/cmd/server/main.js']);
execFileSync(process.execPath, ['--check', '/app/dist/cmd/consumer/main.js']);

require('cors');
require('helmet');
require('swagger-ui-express');
require('pino-pretty');
require('dayjs/plugin/utc');
require('dayjs/plugin/timezone');
require('pm2');
require('/app/dist/cmd/consumer/main.js');
require('/app/dist/routes/index.js');
require('/app/dist/config/swagger.js');
require('/app/dist/middleware/error-handler.js');
require('/app/dist/repository/smartfarm.repository.js');
require('/app/dist/transformers/moisture-chart-formatter.js');
require('/app/dist/services/service-manager.service.js');

const mustBeAbsent = [
  '/app/node_modules/typescript',
  '/app/node_modules/jest',
  '/app/node_modules/eslint',
  '/app/node_modules/nodemon',
  '/app/dist/simple-http-server.js',
  '/app/dist/simple-http-server-textplain.js',
  '/app/dist/cmd/consumer/main-fixed.js',
  '/app/dist/cmd/consumer/main-original.js',
  '/app/src',
];
const stillPresent = mustBeAbsent.filter((p) => fs.existsSync(p));

process.env.ENABLE_DUAL_WRITE = 'true';
delete process.env.EC2_DB_HOST;
delete process.env.EC2_HOST;
delete process.env.EC2_DB_PASSWORD;
const { getDualWriteConfig, validateEc2Config } = require('/app/dist/config/dual-write.config.js');
let dualWriteThrew = false;
try {
  getDualWriteConfig();
} catch (err) {
  dualWriteThrew = String(err.message || err).includes('EC2_DB_HOST');
}
const validation = validateEc2Config();
console.log(JSON.stringify({ stillPresent, dualWriteThrew, validationValid: validation.valid }));
"""
    probe = _run_container(image, w3_s1b_run_id, ["node", "-e", check_script])
    assert probe.returncode == 0, _format_safe_failure("sensor-data", "module/prune check", probe)
    payload = json.loads(probe.stdout.strip().splitlines()[-1])
    assert payload["stillPresent"] == [], f"unexpected files in sensor-data: {payload}"
    assert payload["dualWriteThrew"] is True
    assert payload["validationValid"] is False

    # 2. Fail-closed entrypoint validation BEFORE DB/SQS/listener init for missing/blank env.
    pw_env_key = "TIMESCALE_" + "PASSWORD"
    base_db_env = dict(
        [
            ("TIMESCALE_HOST", "127.0.0.1"),
            ("TIMESCALE_DB", "stub_sensor"),
            ("TIMESCALE_USER", "stub_user"),
            (pw_env_key, "stub-placeholder-value"),
        ]
    )

    # Server: empty env and whitespace-only required var fail closed immediately.
    server_empty = _run_container(image, w3_s1b_run_id, [], timeout=15.0)
    assert server_empty.returncode == 1
    assert "CONFIG_ERROR: missing required environment variable(s):" in server_empty.stderr
    assert "TIMESCALE_HOST" in server_empty.stderr
    assert "Connecting to TimescaleDB" not in server_empty.stdout

    server_blank_pw = _run_container(
        image,
        w3_s1b_run_id,
        [],
        env={**base_db_env, pw_env_key: "   \t  "},
        timeout=15.0,
    )
    assert server_blank_pw.returncode == 1
    assert "TIMESCALE_PASSWORD" in server_blank_pw.stderr
    assert "Connecting to TimescaleDB" not in server_blank_pw.stdout

    # Consumer: missing SQS_QUEUE_URL fails closed immediately EVEN when all DB vars are valid.
    consumer_no_sqs = _run_container(
        image,
        w3_s1b_run_id,
        ["node", "dist/cmd/consumer/main.js"],
        env=base_db_env,
        timeout=15.0,
    )
    assert consumer_no_sqs.returncode == 1
    assert "CONFIG_ERROR: missing required environment variable(s): SQS_QUEUE_URL" in (
        consumer_no_sqs.stderr
    )
    assert "Initializing" not in consumer_no_sqs.stdout

    # Consumer: ENABLE_DUAL_WRITE=true without EC2_DB_HOST fails closed immediately.
    consumer_dual_no_ec2 = _run_container(
        image,
        w3_s1b_run_id,
        ["node", "dist/cmd/consumer/main.js"],
        env={
            **base_db_env,
            "SQS_QUEUE_URL": "https://sqs.ap-southeast-1.amazonaws.com/000000000000/stub-q",
            "ENABLE_DUAL_WRITE": "true",
        },
        timeout=15.0,
    )
    assert consumer_dual_no_ec2.returncode == 1
    assert "EC2_DB_HOST or EC2_HOST" in consumer_dual_no_ec2.stderr

    # 3. Real dist/cmd/server/main.js and dist/cmd/consumer/main.js execution past validator
    #    under --network=none confirms both roles load all runtime dependencies cleanly and fail
    #    closed on isolated DB connection refusal (no MODULE_NOT_FOUND).
    server_boot = _run_container(
        image,
        w3_s1b_run_id,
        [],
        env=base_db_env,
        timeout=25.0,
    )
    assert server_boot.returncode == 1
    combined_server = f"{server_boot.stdout}\n{server_boot.stderr}"
    assert "Connecting to TimescaleDB" in combined_server
    assert "Cannot find module" not in combined_server
    assert "MODULE_NOT_FOUND" not in combined_server

    consumer_boot = _run_container(
        image,
        w3_s1b_run_id,
        ["node", "dist/cmd/consumer/main.js"],
        env={
            **base_db_env,
            "SQS_QUEUE_URL": "https://sqs.ap-southeast-1.amazonaws.com/000000000000/stub-q",
        },
        timeout=50.0,
    )
    assert consumer_boot.returncode == 1
    combined_consumer = f"{consumer_boot.stdout}\n{consumer_boot.stderr}"
    assert "Initializing single-write repository" in combined_consumer
    assert "Failed to start consumer" in combined_consumer
    assert "Cannot find module" not in combined_consumer
    assert "MODULE_NOT_FOUND" not in combined_consumer

    # Alternate Node flag invocation form still enforces the fail-closed entrypoint validator.
    flagged_missing = _run_container(
        image,
        w3_s1b_run_id,
        ["node", "--enable-source-maps", "dist/cmd/server/main.js"],
        timeout=15.0,
    )
    assert flagged_missing.returncode == 1
    assert "CONFIG_ERROR: missing required environment variable(s):" in flagged_missing.stderr


# ---------------------------------------------------------------------------
# T7: smartfarm-water-control Dark-Mode, Default-Deny & Zero-MSSQL Component Smoke
# ---------------------------------------------------------------------------


def test_t7_smartfarm_default_deny_dark_mode_workers_and_zero_mssql(
    built_images: dict[str, BuiltImage],
    w3_s1b_run_id: str,
):
    image = built_images["smartfarm-water-control"]
    meta = _inspect_image(image.tag, service="smartfarm-water-control")
    config = meta["Config"]
    assert isinstance(config, dict)
    env_map = _parse_env_list(config.get("Env") or [])
    for key, val in EXPECTED_SMARTFARM_DARK_ENV.items():
        assert env_map.get(key) == val, f"smartfarm env mismatch for {key}: {env_map.get(key)!r}"
    assert "ENABLE_DB_LISTENER" not in env_map, (
        "ENABLE_DB_LISTENER should stay unset so listen-worker.js preserves its worker default"
    )

    # 1. API default CMD fails closed without required DB env.
    api_run = _run_container(image, w3_s1b_run_id, [], timeout=20.0)
    assert api_run.returncode == 1
    assert "Missing required configuration: timescale.host" in f"{api_run.stdout}\n{api_run.stderr}"

    # 2. Outbox listen-worker override fails closed without required DB env.
    worker_run = _run_container(
        image, w3_s1b_run_id, ["node", "scripts/listen-worker.js"], timeout=20.0
    )
    assert worker_run.returncode == 1
    assert "Missing required configuration: timescale.host" in (
        f"{worker_run.stdout}\n{worker_run.stderr}"
    )

    # 3. Migration CLI override fails closed without required DB env.
    mig_run = _run_container(
        image,
        w3_s1b_run_id,
        ["node", "scripts/apply-outbox-migrations.js", "status"],
        timeout=20.0,
    )
    assert mig_run.returncode == 1
    assert "TIMESCALE_HOST, TIMESCALE_DB, and TIMESCALE_USER are required" in (
        f"{mig_run.stdout}\n{mig_run.stderr}"
    )

    # 4a. Multi-worker supervisor exits non-zero when child workers fail closed.
    workers_run = _run_container(
        image,
        w3_s1b_run_id,
        ["node", "scripts/start-smartfarm-workers.js"],
        timeout=30.0,
    )
    assert workers_run.returncode != 0
    combined_workers = f"{workers_run.stdout}\n{workers_run.stderr}"
    assert "exited unexpectedly" in combined_workers
    assert (
        "[listen-worker]" in combined_workers or "[waterlevel-listener]" in combined_workers
    )

    # 4b. Deterministic start-zip-watcher.js SIGTERM probe as UID 10001 (avoids startup race).
    zip_watcher_probe = r"""
const fs = require('fs');
const { spawn } = require('child_process');

const child = spawn(process.execPath, ['/app/scripts/start-zip-watcher.js'], {
  env: process.env,
  stdio: ['ignore', 'pipe', 'pipe'],
});

let out = '';
let sentTerm = false;
const timer = setTimeout(() => {
  child.kill('SIGKILL');
  process.exit(2);
}, 15000);

const onChunk = (buf) => {
  out += String(buf);
  if (!sentTerm && out.includes('Watching /tmp/datauploads')) {
    sentTerm = true;
    child.kill('SIGTERM');
  }
};
child.stdout.on('data', onChunk);
child.stderr.on('data', onChunk);
child.on('exit', (code) => {
  clearTimeout(timer);
  console.log(JSON.stringify({
    code,
    sawWatching: out.includes('Watching /tmp/datauploads'),
    sawStopped: out.includes('ZipWatcher stopped'),
    dirsExist: (
      fs.existsSync('/tmp/datauploads/processed') &&
      fs.existsSync('/tmp/datauploads/failed')
    ),
  }));
});
"""
    zip_run = _run_container(image, w3_s1b_run_id, ["node", "-e", zip_watcher_probe], timeout=25.0)
    assert zip_run.returncode == 0, _format_safe_failure("smartfarm", "zip-watcher probe", zip_run)
    zip_payload = json.loads(zip_run.stdout.strip().splitlines()[-1])
    assert zip_payload == {
        "code": 0,
        "sawWatching": True,
        "sawStopped": True,
        "dirsExist": True,
    }

    # 5. In-container dark-mode COMPONENT smoke (not a live TimescaleDB integration test):
    #    exercises BOTH `mode: 'api'` AND `mode: 'sensor-worker'` using the real DatabaseConfig
    #    and real `mssql` module with throw-on-call spies proving zero initializeMSSQL /
    #    mssql.connect invocations, ValveCommandDisabledError, disabled crons, outbox manifest
    #    parity, writable /app/logs as UID 10001, and excluded dev/MSSQL-setup scripts.
    runtime_probe_script = r"""
const fs = require('fs');
const mssql = require('mssql');
const { loadConfiguration } = require('/app/src/config');
const { DatabaseConfig } = require('/app/src/config/database');
const { createSmartfarmRuntime } = require('/app/src/runtime/smartfarmRuntime');
const { ValveCommandDisabledError } = require('/app/src/services/sensorDeliveryOutcome');
const {
  buildExpectedManifest,
  readOutboxManifest,
} = require('/app/src/migrations/outboxMigrationRunner');
const logger = require('/app/src/utils/logger');

(async () => {
  const mustBeAbsent = [
    '/app/scripts/setup-databases.js',
    '/app/scripts/quick-start.sh',
    '/app/scripts/test-ros-integration.js',
    '/app/scripts/test-sensor-integration.js',
    '/app/node_modules/jest',
    '/app/node_modules/typescript',
  ];
  const stillPresent = mustBeAbsent.filter((p) => fs.existsSync(p));

  const expectedManifest = buildExpectedManifest();
  const diskManifest = readOutboxManifest();
  const manifestMatches = JSON.stringify(expectedManifest) === JSON.stringify(diskManifest);

  let mssqlConnectCalls = 0;
  let mssqlInitCalls = 0;
  mssql.connect = async () => {
    mssqlConnectCalls += 1;
    throw new Error('mssql.connect MUST NOT BE CALLED IN DARK MODE');
  };

  const stubPool = {
    connect: async () => ({
      query: async () => ({ rows: [] }),
      release: () => {},
    }),
    query: async () => ({ rows: [] }),
    end: async () => {},
  };

  function createSpiedDb() {
    const db = new DatabaseConfig();
    db.initializeTimescaleDB = async () => stubPool;
    const origInitMssql = db.initializeMSSQL.bind(db);
    db.initializeMSSQL = async (...args) => {
      mssqlInitCalls += 1;
      return origInitMssql(...args);
    };
    return db;
  }

  function makeCfg(overrides = {}) {
    const cfg = loadConfiguration(process.env);
    cfg.timescale.host = '127.0.0.1';
    cfg.timescale.database = 'stub_sensor';
    cfg.timescale.user = 'stub_user';
    cfg.configDb.host = '127.0.0.1';
    cfg.configDb.database = 'stub_config';
    cfg.configDb.user = 'stub_user';
    return Object.assign(cfg, overrides);
  }

  // (a) API mode dark smoke
  const apiCfg = makeCfg();
  const apiRuntime = createSmartfarmRuntime(
    {
      mode: 'api',
      db: createSpiedDb(),
      configPoolFactory: () => stubPool,
      loadPlotConfigs: async () => [],
      loadControlModes: async () => {},
    },
    apiCfg
  );
  await apiRuntime.startRuntime();
  const apiAllowCommands = apiRuntime.services.valveCommand.isEnabled();
  const apiOutboxNull = apiRuntime.outboxPoller === null && apiRuntime.listener === null;
  const apiInitialPlanningTimerNull = apiRuntime.initialPlanningTimer === null;
  let apiDisabledErrName = null;
  try {
    await apiRuntime.services.valveCommand.sendValveCommand('plot-1', 1, new Date(), 'dark-smoke');
  } catch (err) {
    apiDisabledErrName = err instanceof ValveCommandDisabledError ? err.name : String(err);
  }
  await apiRuntime.stopRuntime();

  // (b) Durable outbox worker mode dark smoke (mirrors scripts/listen-worker.js)
  const workerCfg = makeCfg();
  workerCfg.outbox.enabled = true;
  workerCfg.listener.enabled = false;
  const workerRuntime = createSmartfarmRuntime(
    {
      mode: 'sensor-worker',
      db: createSpiedDb(),
      configPoolFactory: () => stubPool,
      loadPlotConfigs: async () => [],
      loadControlModes: async () => {},
      verifyOutboxSchemaReadiness: async () => ({ ok: true, appliedCount: 1, triggers: [] }),
      holdUnresolvedDeliveries: async () => 0,
    },
    workerCfg
  );
  await workerRuntime.startRuntime();
  const workerAllowCommands = workerRuntime.services.valveCommand.isEnabled();
  const workerOutboxActive = workerRuntime.outboxPoller !== null;
  let workerDisabledErrName = null;
  try {
    await workerRuntime.services.valveCommand.sendValveCommand('plot-1', 1, new Date(), 'dark-worker');
  } catch (err) {
    workerDisabledErrName = err instanceof ValveCommandDisabledError ? err.name : String(err);
  }
  await workerRuntime.stopRuntime();

  logger.info('w3-s1b-dark-log-write-check');
  const fileTransports = logger.transports.filter((t) => typeof t.filename === 'string');
  const combinedLogPath = '/app/logs/combined.log';
  const deadline = Date.now() + 3000;
  let logsWritable = false;
  while (Date.now() < deadline) {
    if (
      fileTransports.length === 2 &&
      fs.existsSync(combinedLogPath) &&
      fs.readFileSync(combinedLogPath, 'utf8').includes('w3-s1b-dark-log-write-check')
    ) {
      logsWritable = true;
      break;
    }
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  logger.end();

  console.log(JSON.stringify({
    stillPresent,
    manifestMatches,
    mssqlInitCalls,
    mssqlConnectCalls,
    apiAllowCommands,
    apiOutboxNull,
    apiInitialPlanningTimerNull,
    apiDisabledErrName,
    workerAllowCommands,
    workerOutboxActive,
    workerDisabledErrName,
    logsWritable,
    cron: apiCfg.cron,
  }));
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    probe = _run_container(image, w3_s1b_run_id, ["node", "-e", runtime_probe_script], timeout=30.0)
    assert probe.returncode == 0, _format_safe_failure("smartfarm", "dark runtime probe", probe)
    payload = json.loads(probe.stdout.strip().splitlines()[-1])
    assert payload["stillPresent"] == []
    assert payload["manifestMatches"] is True
    assert payload["mssqlInitCalls"] == 0
    assert payload["mssqlConnectCalls"] == 0
    assert payload["apiAllowCommands"] is False
    assert payload["apiOutboxNull"] is True
    assert payload["apiInitialPlanningTimerNull"] is True
    assert payload["apiDisabledErrName"] == "ValveCommandDisabledError"
    assert payload["workerAllowCommands"] is False
    assert payload["workerOutboxActive"] is True
    assert payload["workerDisabledErrName"] == "ValveCommandDisabledError"
    assert payload["logsWritable"] is True
    assert payload["cron"] == {"control": False, "planning": False, "progress": False}


# ---------------------------------------------------------------------------
# T8: daily-chart-notifier Email-Only Inertness & Headless Chromium Smoke
# ---------------------------------------------------------------------------


def test_t8_daily_chart_notifier_email_only_inert_and_headless_chromium_smoke(
    built_images: dict[str, BuiltImage],
    w3_s1b_run_id: str,
):
    image = built_images["daily-chart-notifier"]
    meta = _inspect_image(image.tag, service="daily-chart-notifier")
    config = meta["Config"]
    assert isinstance(config, dict)
    assert config.get("Entrypoint") == ["/usr/bin/tini", "--"]
    assert config.get("Cmd") == ["node", "dist/index.js"]
    assert not config.get("ExposedPorts"), "daily-chart-notifier must not expose HTTP ports"

    env_map = _parse_env_list(config.get("Env") or [])
    for key, val in EXPECTED_NOTIFIER_DARK_ENV.items():
        assert env_map.get(key) == val, f"notifier env mismatch for {key}: {env_map.get(key)!r}"

    # 1. Default CMD fails closed with ConfigError when required env vars are missing.
    empty_run = _run_container(image, w3_s1b_run_id, [], timeout=20.0)
    assert empty_run.returncode == 1
    log_lines = [line for line in empty_run.stdout.splitlines() if line.strip().startswith("{")]
    assert log_lines, _format_safe_failure("daily-chart-notifier", "empty-env fail-closed", empty_run)
    err_log = json.loads(log_lines[-1])
    assert err_log.get("name") == "daily-chart-notifier"
    assert err_log.get("msg") == "Failed to start scheduler"
    assert (err_log.get("error") or {}).get("name") == "ConfigError"
    assert int(err_log.get("pid", 0)) > 1, f"expected tini PID 1 reaping node (pid > 1): {err_log}"

    # 2. Verify zero setuid/setgid Chromium binaries, exact email-only manifest, inert import,
    #    ssh2/nodemailer loadability, temp workspace cleanup, and real headless Chromium PNG
    #    screenshot (Latin + Thai) under --network=none as non-root UID 10001.
    setuid_check = _run_container(
        image,
        w3_s1b_run_id,
        ["find", "/usr/lib/chromium", "/usr/bin/chromium", "-perm", "/6000"],
        timeout=15.0,
    )
    assert setuid_check.returncode == 0, _format_safe_failure(
        "daily-chart-notifier", "chromium setuid audit", setuid_check
    )
    assert setuid_check.stderr.strip() == "", _format_safe_failure(
        "daily-chart-notifier", "chromium setuid audit stderr", setuid_check
    )
    assert setuid_check.stdout.strip() == "", (
        f"unexpected setuid/setgid chromium binary: {setuid_check.stdout.strip()}"
    )

    chromium_smoke_script = r"""
const fs = require('fs');
const path = require('path');

function listFiles(dir, base = dir) {
  const out = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      out.push(...listFiles(full, base));
    } else {
      out.push(path.relative(base, full).replace(/\\/g, '/'));
    }
  }
  return out.sort();
}

(async () => {
  const distFiles = listFiles('/app/dist');
  const srcExists = fs.existsSync('/app/src');
  const scriptsExists = fs.existsSync('/app/scripts');

  const entry = require('/app/dist/index.js');
  let missingEnvMessage = '';
  try {
    entry.loadConfig();
  } catch (err) {
    missingEnvMessage = String(err.message || err);
  }
  const logFetcher = require('/app/dist/log-fetcher.js');
  const emailMod = require('/app/dist/email.js');
  const { captureScreenshots } = require('/app/dist/screenshot.js');
  const { createTempWorkspace } = require('/app/dist/utils/temp.js');

  const ws = createTempWorkspace('munbon-w3s1b-smoke');
  let pngBase64Header = '';
  let pngSize = 0;
  const workspaceDir = ws.dir;
  try {
    const html = '<!doctype html><html><body><h1>Munbon รายงานประจำวัน Smoke</h1></body></html>';
    const url = 'data:text/html;charset=utf-8,' + encodeURIComponent(html);
    const paths = await captureScreenshots([url], ws.screenshotDir, { renderWaitMs: 0 });
    if (paths.length !== 1) {
      throw new Error('Expected 1 screenshot, got ' + paths.length);
    }
    const buf = fs.readFileSync(paths[0]);
    pngSize = buf.length;
    pngBase64Header = buf.subarray(0, 24).toString('base64');
  } finally {
    ws.cleanup();
  }

  console.log(JSON.stringify({
    distFiles,
    srcExists,
    scriptsExists,
    exports: Object.keys(entry).sort(),
    hasLogFetcher: typeof logFetcher.fetchPm2Logs === 'function',
    hasSendEmail: typeof emailMod.sendEmail === 'function',
    missingEnvMessage,
    pngSize,
    pngBase64Header,
    workspaceCleaned: !fs.existsSync(workspaceDir),
  }));
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    smoke = _run_container(
        image,
        w3_s1b_run_id,
        ["node", "-e", chromium_smoke_script],
        timeout=90.0,
    )
    assert smoke.returncode == 0, _format_safe_failure("daily-chart-notifier", "Chromium smoke", smoke)
    payload = json.loads(smoke.stdout.strip().splitlines()[-1])

    assert payload["srcExists"] is False
    assert payload["scriptsExists"] is False
    assert payload["hasLogFetcher"] is True
    assert payload["hasSendEmail"] is True
    assert "Missing required environment variable: SMTP_USER" in payload["missingEnvMessage"]
    assert payload["workspaceCleaned"] is True
    assert payload["exports"] == [
        "DAILY_CRON_SCHEDULE",
        "createReportScheduler",
        "loadConfig",
        "main",
        "runDailyJob",
    ]

    dist_files: list[str] = payload["distFiles"]
    js_files = tuple(sorted(f for f in dist_files if f.endswith(".js")))
    assert js_files == EXPECTED_NOTIFIER_JS_FILES, (
        f"unexpected daily-chart-notifier dist JS files: {js_files}"
    )
    allowed_non_js = {
        f"{stem}{ext}"
        for js_name in EXPECTED_NOTIFIER_JS_FILES
        for stem in (js_name[:-3],)
        for ext in (".js.map", ".d.ts", ".d.ts.map")
    }
    stray_dist = [f for f in dist_files if not f.endswith(".js") and f not in allowed_non_js]
    assert stray_dist == [], f"unexpected non-manifest files in /app/dist: {stray_dist}"

    header = base64.b64decode(payload["pngBase64Header"])
    assert header[:8] == PNG_MAGIC, f"invalid PNG signature: {header[:8]!r}"
    assert header[12:16] == b"IHDR", f"missing IHDR chunk: {header[12:16]!r}"
    width, height = struct.unpack(">II", header[16:24])
    assert width == 1920
    assert height >= 1080
    assert payload["pngSize"] > 1000


# ---------------------------------------------------------------------------
# T9: Container Hygiene, Fail-Closed Teardown & Diagnostic Redaction Tests
# ---------------------------------------------------------------------------


def test_t9_no_leaked_containers_fail_closed_teardown_and_safe_diagnostics(
    built_images: dict[str, BuiltImage],
    w3_s1b_run_id: str,
):
    assert set(built_images) == set(SERVICES)
    ps = _run_cmd(
        ["docker", "ps", "-aq", "--filter", f"label={EXPECTED_RUN_LABEL_KEY}={w3_s1b_run_id}"],
        timeout=30.0,
    )
    assert ps.returncode == 0
    leaked = [line.strip() for line in ps.stdout.splitlines() if line.strip()]
    assert leaked == [], f"leaked test containers for run {w3_s1b_run_id}: {leaked}"

    # 1. Fail-closed image ownership & teardown error aggregation tests.
    owned = BuiltImage(service="sensor-data", tag="munbon-w3-s1b-test:1", image_id="sha256:aaa")

    def _mismatched(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(cmd), 0, stdout="sha256:bbb\n", stderr="")

    with pytest.raises(RuntimeError, match="refusing to remove"):
        _remove_owned_image(owned, runner=_mismatched)

    def _daemon_err(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(cmd), 1, stdout="", stderr="permission denied\n")

    with pytest.raises(RuntimeError, match="inspect munbon-w3-s1b-test:1 before teardown failed"):
        _remove_owned_image(owned, runner=_daemon_err)

    def _missing(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            list(cmd), 1, stdout="", stderr="Error: No such image: munbon-w3-s1b-test:1\n"
        )

    _remove_owned_image(owned, runner=_missing)

    # Missing immutable ID must fail closed (never blindly rmi without verified ownership).
    unverified = BuiltImage(service="sensor-data", tag="munbon-w3-s1b-test:pending", image_id="")
    with pytest.raises(RuntimeError, match="missing immutable expected image ID"):
        _remove_owned_image(unverified, runner=_mismatched)

    removed_cmds: list[list[str]] = []

    def _happy(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        removed_cmds.append(list(cmd))
        if cmd[:2] == ["docker", "ps"]:
            return subprocess.CompletedProcess(list(cmd), 0, stdout="cid123\n", stderr="")
        if cmd[:2] == ["docker", "rm"]:
            return subprocess.CompletedProcess(list(cmd), 0, stdout="cid123\n", stderr="")
        if cmd[:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(list(cmd), 0, stdout="sha256:aaa\n", stderr="")
        return subprocess.CompletedProcess(list(cmd), 0, stdout="Untagged\n", stderr="")

    assert _teardown_run_resources("run1", [owned], runner=_happy) == []
    assert ["docker", "rm", "-f", "cid123"] in removed_cmds
    assert ["docker", "rmi", "munbon-w3-s1b-test:1"] in removed_cmds

    # Enumeration TimeoutExpired MUST be recorded AND must NOT prevent image cleanup.
    timeout_removed: list[list[str]] = []

    def _timeout_ps_then_clean_image(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        timeout_removed.append(list(cmd))
        if cmd[:2] == ["docker", "ps"]:
            raise subprocess.TimeoutExpired(cmd=list(cmd), timeout=30.0)
        if cmd[:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(list(cmd), 0, stdout="sha256:aaa\n", stderr="")
        return subprocess.CompletedProcess(list(cmd), 0, stdout="Untagged\n", stderr="")

    timeout_errs = _teardown_run_resources("run-to", [owned], runner=_timeout_ps_then_clean_image)
    assert len(timeout_errs) == 1
    assert "TimeoutExpired" in timeout_errs[0]
    assert ["docker", "rmi", "munbon-w3-s1b-test:1"] in timeout_removed

    # Enumeration and removal failures MUST be surfaced, never swallowed.
    def _failing_enum_and_rm(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        if cmd[:2] == ["docker", "ps"]:
            return subprocess.CompletedProcess(list(cmd), 1, stdout="", stderr="daemon down")
        if cmd[:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(list(cmd), 0, stdout="sha256:aaa\n", stderr="")
        return subprocess.CompletedProcess(list(cmd), 1, stdout="", stderr="image busy")

    errs = _teardown_run_resources("run2", [owned], runner=_failing_enum_and_rm)
    assert len(errs) == 2
    assert any("docker ps failed" in e for e in errs)
    assert any("rmi munbon-w3-s1b-test:1 failed" in e for e in errs)

    # 2. Safe diagnostic redaction removes synthetic credential-like values (URI, Bearer, Basic, JSON).
    synthetic_pw = "synthetic-pw-sentinel-value"
    synthetic_tok = "synthetic-tok-sentinel-value"
    synthetic_basic = "c3ludGhldGljLWJhc2ljLXRva2Vu"
    pg_scheme = "postgres" + "://"
    key_label = "api" + "_key"
    pw_label = "pass" + "word"
    raw_proc = subprocess.CompletedProcess(
        ["docker", "run"],
        1,
        stdout="",
        stderr=(
            f"connect failed {pg_scheme}demo:{synthetic_pw}@db.example.invalid:5432/app "
            f"Authorization: Bearer {synthetic_tok} Authorization: Basic {synthetic_basic} "
            f'{key_label}={synthetic_tok} {{"{pw_label}": "{synthetic_pw}", "{key_label}": "{synthetic_tok}"}}'
        ),
    )
    safe_msg = _format_safe_failure("sensor-data", "smoke", raw_proc)
    assert synthetic_pw not in safe_msg
    assert synthetic_tok not in safe_msg
    assert synthetic_basic not in safe_msg
    assert "[redacted]" in safe_msg
    assert "rc=1" in safe_msg
