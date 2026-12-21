"""Phase 3B W1-S1a repository hygiene manifest and live-reference guards.

Uses ``git --literal-pathspecs ls-files`` rather than filesystem existence for
gitignored IDE/tool directories (e.g. ``.claude/``, ``.cursor/``, ``.roo/``,
``.taskmaster/``) and build caches so untracked local files never cause
false-positive failures.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCANNER_PATH = ROOT / "tools/security/scan_tracked_secrets.py"

ACTIVE_SERVICES = (
    "auth",
    "bff-water-planning",
    "daily-chart-notifier",
    "flow-monitoring",
    "ros-gis-integration",
    "scada-gate-control",
    "scada-gate-control-web",
    "scheduler",
    "sensor-data",
    "smartfarm-water-control",
)

PINNED_LEGACY_SERVICES = (
    "awd-control",
    "gis",
    "rid-ms",
    "ros",
    "water-accounting",
)

S01_WAVE1C_PINNED_SERVICES = (
    "bff-water-control",
    "external-api",
    "sensor-location-mapping",
)

PROTECTED_LOCKFILES = (
    "services/auth/package-lock.json",
    "infra/pm2/package-lock.json",
    "services/scada-gate-control/package-lock.json",
    "services/scada-gate-control-web/package-lock.json",
    "ops/control-plan-read-local/dependency-roots/package-lock.json",
    "services/sensor-data/package-lock.json",
)

PINNED_ROOT_FILES = (
    ".env.example",
    ".gitattributes",
    ".gitignore",
    "AGENTS.md",
    "CLAUDE.md",
    "CONTEXT.md",
    "Makefile",
    "PR_PHASE_PLAN.md",
    "README.md",
    "WARP.md",
    "canal_sections_6zones_final.json",
    "ecosystem.config.js",
    "pm2-services.ecosystem.config.js",
    "SCADA Section Detailed Information 2025-07-13 V0.95 SL.xlsx",
    "frontend-moisture-graphs.html",
    "frontend-water-level-graphs.html",
)

S1A_PURGED_CODE_DIRS = (
    "services/gravity-optimizer",
    "services/mock-server",
    "services/moisture-monitoring",
    "services/scada-integration",
    "services/sensor-network-management",
    "services/water-level-monitoring",
    "services/water-simulation",
    "services/weather-monitoring",
    "infrastructure",
    "shared/python",
    "guidelines",
    "templates",
)

S1A_PURGED_GITIGNORED_OR_TOOL_DIRS = (
    "k8s",
    "debug-utils",
    "mobile-apps",
    "tasks",
    ".claude",
    ".cursor",
    ".roo",
    ".taskmaster",
    "docs/test-venv",
)

S1A_PURGED_EXACT_FILES = (
    "services/bff-water-planning/start_with_mock.sh",
    "services/bff-water-planning/test_mock_integration.py",
)

S1A_PURGED_PREFIXES = (
    *S1A_PURGED_CODE_DIRS,
    *S1A_PURGED_GITIGNORED_OR_TOOL_DIRS,
    *S1A_PURGED_EXACT_FILES,
)

S1A_FORBIDDEN_FRAGMENTS = (
    "services/gravity-optimizer",
    "services/mock-server",
    "../mock-server",
    "services/moisture-monitoring",
    "services/scada-integration",
    "services/sensor-network-management",
    "services/water-level-monitoring",
    "services/water-simulation",
    "services/weather-monitoring",
    "infrastructure/kubernetes",
    "infrastructure/kong",
    "infrastructure/aws",
    "k8s/",
    "shared/python",
    "munbon_shared",
    "munbon-shared",
    "guidelines/",
    "templates/",
    "debug-utils/",
    "mobile-apps/",
    "docs/test-venv",
    ".roo/",
    ".taskmaster/",
    "start_with_mock.sh",
    "test_mock_integration.py",
)

S1A_SLICE_SELF_SCAN_PATHS = (
    "Makefile",
    "CLAUDE.md",
    "tests/planning/test_repo_hygiene_manifest.py",
)

LIVE_CODE_SUFFIXES = {
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".mjs",
    ".cjs",
    ".json",
    ".yml",
    ".yaml",
    ".sh",
    ".sql",
}

HASH_COMMENT_SUFFIXES = {".py", ".sh", ".yml", ".yaml", ".txt"}
SLASH_COMMENT_SUFFIXES = {".ts", ".tsx", ".js", ".mjs", ".cjs"}
ACTIVE_ROOT_CONFIGS = {"Makefile", "ecosystem.config.js", "pm2-services.ecosystem.config.js"}


def tracked_paths(root: Path, *pathspecs: str) -> list[str]:
    """Return sorted index-tracked paths matching literal ``pathspecs``."""
    command = ["git", "--literal-pathspecs", "-C", str(root), "ls-files", "-z"]
    if pathspecs:
        command.append("--")
        command.extend(pathspecs)
    output = subprocess.check_output(command)
    if not output:
        return []
    return sorted(
        entry.decode("utf-8", errors="surrogateescape")
        for entry in output.split(b"\x00")
        if entry
    )


def unignored_untracked_paths(root: Path, *pathspecs: str) -> list[str]:
    """Return sorted unignored untracked paths matching literal ``pathspecs``."""
    command = [
        "git",
        "--literal-pathspecs",
        "-C",
        str(root),
        "ls-files",
        "--others",
        "--exclude-standard",
        "-z",
    ]
    if pathspecs:
        command.append("--")
        command.extend(pathspecs)
    output = subprocess.check_output(command)
    if not output:
        return []
    return sorted(
        entry.decode("utf-8", errors="surrogateescape")
        for entry in output.split(b"\x00")
        if entry
    )


def _is_active_service_root_file(name: str, suffix: str) -> bool:
    if name in {"package.json", "Dockerfile"}:
        return True
    if name.startswith("requirements") and suffix == ".txt":
        return True
    if name.startswith("ecosystem") and name.endswith(".config.js"):
        return True
    if name.startswith("tsconfig") and suffix == ".json":
        return True
    if name.startswith("next.config."):
        return True
    if name.startswith("docker-compose") and suffix in {".yml", ".yaml"}:
        return True
    return suffix in {".sh", ".py"}


def _is_live_code_path(rel_path: str) -> bool:
    if rel_path in ACTIVE_ROOT_CONFIGS:
        return True
    path = Path(rel_path)
    if path.name == "package-lock.json":
        return False
    if rel_path.startswith(("ops/", "infra/")):
        return path.suffix in LIVE_CODE_SUFFIXES
    if rel_path.startswith(".github/workflows/"):
        return path.suffix in {".yml", ".yaml"}
    parts = path.parts
    if len(parts) >= 3 and parts[0] == "services" and parts[1] in ACTIVE_SERVICES:
        if len(parts) == 3:
            return _is_active_service_root_file(path.name, path.suffix)
        if parts[2] in {"src", "scripts", "migrations", "config"}:
            return path.suffix in LIVE_CODE_SUFFIXES
    return False


def live_code_files(root: Path) -> list[Path]:
    """Enumerate tracked executable/config files in active control-plane surfaces."""
    return [root / rel for rel in tracked_paths(root) if _is_live_code_path(rel)]


def _strip_comment(line: str, path: Path) -> str:
    """Strip line comments while preserving ``#``, ``//``, and ``--`` inside quotes."""
    if path.name == "Makefile" or path.name == "Dockerfile" or path.suffix in HASH_COMMENT_SUFFIXES:
        marker = "#"
    elif path.suffix in SLASH_COMMENT_SUFFIXES:
        marker = "//"
    elif path.suffix == ".sql":
        marker = "--"
    else:
        return line

    quote: str | None = None
    escaped = False
    index = 0
    length = len(line)
    while index < length:
        ch = line[index]
        if escaped:
            escaped = False
            index += 1
            continue
        if quote is not None:
            if ch == "\\" and quote in {'"', "'", "`"}:
                escaped = True
            elif ch == quote:
                quote = None
            index += 1
            continue
        if ch in {'"', "'", "`"}:
            quote = ch
            index += 1
            continue
        if marker == "#" and ch == "#":
            return line[:index]
        if marker == "//" and line[index : index + 2] == "//":
            return line[:index]
        if marker == "--" and line[index : index + 2] == "--":
            return line[:index]
        index += 1
    return line


def _fragment_pattern(fragment: str) -> re.Pattern[str]:
    if fragment.endswith("/"):
        return re.compile(rf"(?<![A-Za-z0-9_.\-]){re.escape(fragment)}")
    return re.compile(
        rf"(?<![A-Za-z0-9_.\-]){re.escape(fragment)}(?![A-Za-z0-9_\-])"
    )


def find_purged_references(root: Path, fragments: tuple[str, ...]) -> list[str]:
    """Scan non-comment lines of active executable/config files for purged path fragments."""
    patterns = [(fragment, _fragment_pattern(fragment)) for fragment in fragments]
    offenders: list[str] = []
    for path in live_code_files(root):
        rel = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        for lineno, raw_line in enumerate(text.splitlines(), 1):
            code = _strip_comment(raw_line, path)
            if not code.strip():
                continue
            for fragment, pattern in patterns:
                if pattern.search(code):
                    offenders.append(f"{rel}:{lineno}:{fragment}")
    return offenders


def _load_scanner():
    module_name = "w1_s1a_scan_tracked_secrets"
    spec = importlib.util.spec_from_file_location(module_name, SCANNER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def test_w1_s1a_purged_trees_are_not_tracked():
    remaining = tracked_paths(ROOT, *S1A_PURGED_PREFIXES)
    assert remaining == [], (
        f"W1-S1a purged paths remain tracked ({len(remaining)} files); "
        f"sample: {remaining[:10]}"
    )
    stray = unignored_untracked_paths(
        ROOT, *S1A_PURGED_CODE_DIRS, *S1A_PURGED_EXACT_FILES
    )
    assert stray == [], (
        f"W1-S1a purged code paths have unignored leftovers on disk: {stray[:10]}"
    )


def test_makefile_is_clean_and_slice_files_have_zero_blocked_secret_findings():
    makefile = ROOT / "Makefile"
    text = makefile.read_text(encoding="utf-8")
    targets = [
        match.group(1)
        for line in text.splitlines()
        if (match := re.match(r"^([A-Za-z0-9_.-]+)\s*:", line))
        and match.group(1) != ".PHONY"
    ]
    assert targets == ["help", "test-root", "check-contracts"], (
        f"unexpected Makefile targets: {targets}"
    )
    for stale_fragment in (
        "infrastructure/kubernetes",
        "docker-compose",
        "kubectl",
        "templates",
        "services/*/*",
    ):
        assert stale_fragment not in text, (
            f"Makefile still contains stale fragment: {stale_fragment}"
        )

    scanner = _load_scanner()
    head_oid = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True
    ).strip()
    policy = scanner._load_policy(ROOT, head_oid, object_id_length=len(head_oid))
    blocked: list[tuple[str, int, str, str]] = []
    for rel_path in S1A_SLICE_SELF_SCAN_PATHS:
        findings = scanner._classify_blob(
            rel_path, (ROOT / rel_path).read_bytes(), policy, frozenset()
        )
        blocked.extend(
            (finding.file, finding.line, finding.rule, finding.status)
            for finding in findings
            if finding.status == "blocked"
        )
    assert sorted(blocked) == [], (
        f"W1-S1a slice files have blocked secret-scan findings: {sorted(blocked)}"
    )


def test_keepers_and_claude_md_accuracy():
    expected_services = (
        set(ACTIVE_SERVICES)
        | set(PINNED_LEGACY_SERVICES)
        | set(S01_WAVE1C_PINNED_SERVICES)
    )
    actual_services = {
        Path(rel).parts[1]
        for rel in tracked_paths(ROOT, "services")
        if len(Path(rel).parts) >= 2
    }
    assert actual_services == expected_services, (
        f"tracked services/* mismatch: "
        f"extra={sorted(actual_services - expected_services)}, "
        f"missing={sorted(expected_services - actual_services)}"
    )
    assert tracked_paths(ROOT, "shared/nodejs/package.json") == [
        "shared/nodejs/package.json"
    ]
    assert len(tracked_paths(ROOT, "services/sensor-data/data")) >= 26
    missing_lockfiles = [
        rel for rel in PROTECTED_LOCKFILES if not tracked_paths(ROOT, rel)
    ]
    assert missing_lockfiles == [], f"protected lockfiles missing: {missing_lockfiles}"
    missing_root = [rel for rel in PINNED_ROOT_FILES if not tracked_paths(ROOT, rel)]
    assert missing_root == [], f"pinned root files missing: {missing_root}"

    claude = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    for stale_claim in (
        "48 microservices",
        "typescript-common",
        "~18 services",
        "~9 services",
    ):
        assert stale_claim not in claude, f"CLAUDE.md retains stale claim: {stale_claim}"
    assert f"{len(expected_services)} tracked dirs" in claude
    assert "shared/nodejs" in claude
    assert "services/gis" in claude
    for service in sorted(expected_services):
        assert service in claude, f"CLAUDE.md missing tracked service: {service}"


def test_no_live_code_references_to_w1_s1a_purged_paths():
    offenders = find_purged_references(ROOT, S1A_FORBIDDEN_FRAGMENTS)
    assert offenders == [], f"active code references purged W1-S1a paths: {offenders}"


def test_tracked_paths_and_live_scanner_handle_edge_cases(tmp_path):
    repo = tmp_path / "scratch"
    repo.mkdir()
    subprocess.run(["git", "init", "--quiet", str(repo)], check=True)
    (repo / ".gitignore").write_text(
        ".claude/\n**/node_modules/\n", encoding="utf-8"
    )
    (repo / ".claude").mkdir()
    (repo / ".claude/settings.json").write_text("{}\n", encoding="utf-8")
    (repo / "services/mock-server/node_modules/pkg").mkdir(parents=True)
    (repo / "services/mock-server/node_modules/pkg/index.js").write_text(
        "module.exports = {};\n", encoding="utf-8"
    )

    assert tracked_paths(repo, ".claude") == []
    assert unignored_untracked_paths(repo, "services/mock-server") == []

    (repo / "services/mock-server/stray.py").write_text("x = 1\n", encoding="utf-8")
    assert unignored_untracked_paths(repo, "services/mock-server") == [
        "services/mock-server/stray.py"
    ]

    (repo / ".claude/leaked.json").write_text("{}\n", encoding="utf-8")
    bracket_file = repo / "services/scada-gate-control-web/src/[gateId].ts"
    bracket_file.parent.mkdir(parents=True)
    bracket_file.write_text("export const x = 1;\n", encoding="utf-8")

    # Quote-masked '#' and '//' plus .sql / requirements.txt / ecosystem.config.js coverage
    req = repo / "services/bff-water-planning/requirements.txt"
    req.parent.mkdir(parents=True)
    req.write_text("munbon-shared==1.0.0\n", encoding="utf-8")
    sql = repo / "services/bff-water-planning/migrations/001.sql"
    sql.parent.mkdir(parents=True)
    sql.write_text("-- shared/python\nSELECT 'shared/python';\n", encoding="utf-8")
    eco = repo / "services/sensor-data/ecosystem.config.js"
    eco.parent.mkdir(parents=True)
    eco.write_text(
        'const url = "http://x#frag"; const p = "../mock-server";\n'
        'const q = "//comment-like" + "services/mock-server";\n'
        "// services/weather-monitoring\n",
        encoding="utf-8",
    )
    py_file = repo / "services/scheduler/src/mod.py"
    py_file.parent.mkdir(parents=True)
    py_file.write_text(
        'x = "a#b"; y = "services/mock-server"\n# services/weather-monitoring\n',
        encoding="utf-8",
    )

    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "add",
            "-f",
            ".claude/leaked.json",
            "services/scada-gate-control-web/src/[gateId].ts",
            "services/bff-water-planning/requirements.txt",
            "services/bff-water-planning/migrations/001.sql",
            "services/sensor-data/ecosystem.config.js",
            "services/scheduler/src/mod.py",
        ],
        check=True,
    )

    assert tracked_paths(repo, ".claude") == [".claude/leaked.json"]
    assert tracked_paths(
        repo, "services/scada-gate-control-web/src/[gateId].ts"
    ) == ["services/scada-gate-control-web/src/[gateId].ts"]
    offenders = find_purged_references(repo, S1A_FORBIDDEN_FRAGMENTS)
    assert offenders == [
        "services/bff-water-planning/migrations/001.sql:2:shared/python",
        "services/bff-water-planning/requirements.txt:1:munbon-shared",
        "services/scheduler/src/mod.py:1:services/mock-server",
        "services/sensor-data/ecosystem.config.js:1:../mock-server",
        "services/sensor-data/ecosystem.config.js:2:services/mock-server",
    ]
