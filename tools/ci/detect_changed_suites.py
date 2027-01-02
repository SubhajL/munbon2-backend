"""Determine which path-scoped CI suites must run for a pull request diff.

Stdlib-only helper executed by `.github/workflows/ci-required-gate.yml`,
`.github/workflows/service-quality-gates.yml`, and
`.github/workflows/control-plane-hardening-tests.yml` so the always-running
required check can replace top-level `paths:` filters without third-party
actions or duplicate PR workflow runs, and manual `workflow_dispatch` runs
enforce explicit ancestor base validation.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Sequence

CONTROL_PLANE_PATHS: tuple[str, ...] = (
    "services/scheduler/**",
    "services/bff-water-planning/**",
    "services/flow-monitoring/**",
    "services/canal-control-api/**",
    "services/ros-gis-integration/**",
    "packages/water-planning-core/**",
    "ops/control-plan-read-local/**",
    "ops/control-plan-read-runtime/**",
    "ops/canal-monolith-local-rc2/**",
    ".dockerignore",
    "docs/operations/control-plan-campaign-ledger.jsonl",
    "docs/operations/CONTROL_PLAN_ALL_STAGES_LOCAL_ACCEPTANCE.md",
    "services/scada-gate-control/**",
    "services/scada-gate-control-web/**",
    "contracts/control-plans/**",
    "contracts/control-plan-evidence/**",
    "contracts/planning-depth-submissions/**",
    "contracts/planning-depth-roster/**",
    "contracts/rid-calendar/**",
    "contracts/machine-boundary/**",
    "contracts/control-commissioning/**",
    "infra/pm2/**",
    "infra/monitoring/**",
    "scripts/check-machine-boundary-contracts.sh",
    ".github/workflows/**",
    "tools/ci/**",
    ".security/full-tree-baseline.txt",
    "CLAUDE.md",
)

FLOW_MONITORING_PATHS: tuple[str, ...] = (
    "services/flow-monitoring/**",
    ".github/workflows/flow-monitoring-tests.yml",
    ".github/workflows/ci-required-gate.yml",
    "tools/ci/**",
    "canal_sections_6zones_final.json",
)

SERVICE_QUALITY_GATES_PATHS: tuple[str, ...] = (
    "services/smartfarm-water-control/**",
    "services/daily-chart-notifier/**",
    "services/sensor-data/**",
    "infra/pm2/**",
    "tools/dev/qualify_disposable_databases.py",
    "tools/dev/fixtures/**",
    "tests/dev/test_disposable_database_runner.py",
    ".github/workflows/service-quality-gates.yml",
    ".github/workflows/ci-required-gate.yml",
    "tools/ci/**",
)

PLANNING_GATES_PATHS: tuple[str, ...] = (
    "**",
    "!docs/notes/**",
)

_ZERO_SHA = "0" * 40
_FULL_HEX_SHA_RE = re.compile(r"^[0-9a-f]{40}\Z")


def _clean_git_env() -> dict[str, str]:
    return {
        key: val
        for key, val in os.environ.items()
        if not key.startswith("GIT_")
    } | {
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
    }


def matches_workflow_pattern(rel_path: str, pattern: str) -> bool:
    """Match a repository-relative POSIX path against `**`, exact, or `prefix/**`."""
    if (
        not isinstance(rel_path, str)
        or not rel_path
        or rel_path.startswith("/")
        or ".." in rel_path.split("/")
    ):
        raise ValueError("changed path must be a non-empty relative POSIX path")
    if pattern == "**":
        return True
    if pattern.endswith("/**"):
        prefix = pattern[:-3]
        if not prefix or any(ch in prefix for ch in ("*", "?", "[")):
            raise ValueError("unsupported wildcard in workflow pattern")
        return rel_path.startswith(prefix + "/")
    if any(ch in pattern for ch in ("*", "?", "[")):
        raise ValueError("unsupported wildcard in workflow pattern")
    return rel_path == pattern


def matches_path_rules(rel_path: str, rules: Sequence[str]) -> bool:
    """Evaluate ordered GitHub Actions `paths:` rules (supporting `!` negations)."""
    matched = False
    for rule in rules:
        if rule.startswith("!"):
            if matches_workflow_pattern(rel_path, rule[1:]):
                matched = False
        elif matches_workflow_pattern(rel_path, rule):
            matched = True
    return matched


def classify_changed_paths(changed_paths: Sequence[str]) -> dict[str, bool]:
    """Return suite selection flags for the given changed repository paths."""
    control_plane = any(
        matches_path_rules(path, CONTROL_PLANE_PATHS) for path in changed_paths
    )
    flow_monitoring = any(
        matches_path_rules(path, FLOW_MONITORING_PATHS) for path in changed_paths
    )
    service_quality_gates = any(
        matches_path_rules(path, SERVICE_QUALITY_GATES_PATHS) for path in changed_paths
    )
    planning_gates = any(
        matches_path_rules(path, PLANNING_GATES_PATHS) for path in changed_paths
    )
    return {
        "control_plane": control_plane,
        "flow_monitoring": flow_monitoring,
        "service_quality_gates": service_quality_gates,
        "planning_gates": planning_gates,
    }


def _validate_git_ref(ref: str, label: str) -> str:
    if (
        not isinstance(ref, str)
        or not ref
        or ref.startswith("-")
        or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in ref)
    ):
        raise RuntimeError(f"{label} commit is invalid")
    return ref


def _validate_strict_commit_sha(ref: str, label: str) -> str:
    if not isinstance(ref, str) or not _FULL_HEX_SHA_RE.match(ref):
        raise RuntimeError(f"{label} commit must be a 40-character lowercase hex SHA")
    if ref == _ZERO_SHA:
        raise RuntimeError(f"{label} commit is unavailable")
    return ref


def _run_git(repo: Path, *args: str) -> bytes:
    proc = subprocess.run(
        ["git", "-C", str(repo), "--no-lazy-fetch", "--no-replace-objects", *args],
        env=_clean_git_env(),
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git command failed (rc={proc.returncode})")
    return proc.stdout


def validate_explicit_base(repo: Path, base_ref: str, head_ref: str) -> tuple[str, str]:
    """Validate an explicit 40-char ancestor base SHA against head commit (fail closed)."""
    base_sha = _validate_strict_commit_sha(base_ref, "base")
    head_sha = _validate_strict_commit_sha(head_ref, "head")

    for sha, label in ((base_sha, "base"), (head_sha, "head")):
        obj_type = _run_git(repo, "cat-file", "-t", sha).decode("utf-8").strip()
        if obj_type != "commit":
            raise RuntimeError(f"{label} object is not a commit")
        resolved = (
            _run_git(repo, "rev-parse", "--verify", "--end-of-options", f"{sha}^{{commit}}")
            .decode("utf-8")
            .strip()
        )
        if resolved != sha:
            raise RuntimeError(f"{label} commit resolution mismatch")

    if base_sha == head_sha:
        raise RuntimeError("base commit must differ from head commit")

    ancestry = subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "--no-lazy-fetch",
            "--no-replace-objects",
            "merge-base",
            "--is-ancestor",
            "--end-of-options",
            base_sha,
            head_sha,
        ],
        env=_clean_git_env(),
        capture_output=True,
        check=False,
    )
    if ancestry.returncode != 0:
        raise RuntimeError("base commit is not an ancestor of head commit")
    return base_sha, head_sha


def changed_paths_between(repo: Path, base_ref: str, head_ref: str) -> list[str]:
    """Return repository-relative changed paths from merge-base(base, head) to head."""
    base_ref = _validate_git_ref(base_ref, "base")
    head_ref = _validate_git_ref(head_ref, "head")
    if base_ref == _ZERO_SHA:
        raise RuntimeError("base commit is unavailable")
    merge_base = (
        _run_git(repo, "merge-base", "--end-of-options", base_ref, head_ref)
        .decode("utf-8")
        .strip()
    )
    if not merge_base:
        raise RuntimeError("merge-base is unavailable")
    head_commit = (
        _run_git(
            repo,
            "rev-parse",
            "--verify",
            "--end-of-options",
            f"{head_ref}^{{commit}}",
        )
        .decode("utf-8")
        .strip()
    )
    raw = _run_git(
        repo,
        "diff",
        "--name-only",
        "--no-renames",
        "-z",
        merge_base,
        head_commit,
    )
    return [entry.decode("utf-8") for entry in raw.split(b"\0") if entry]


def _write_github_output(output_path: Path, flags: dict[str, bool]) -> None:
    lines = [
        f"control_plane={'true' if flags['control_plane'] else 'false'}",
        f"flow_monitoring={'true' if flags['flow_monitoring'] else 'false'}",
        f"service_quality_gates={'true' if flags['service_quality_gates'] else 'false'}",
        f"planning_gates={'true' if flags['planning_gates'] else 'false'}",
    ]
    with output_path.open("a", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--github-output", type=Path, default=None)
    parser.add_argument("--validate-base", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.validate_base:
            base_sha, head_sha = validate_explicit_base(args.repo, args.base, args.head)
            sys.stdout.write(json.dumps({"base": base_sha, "head": head_sha}) + "\n")
            return 0
        paths = changed_paths_between(args.repo, args.base, args.head)
        flags = classify_changed_paths(paths)
        if args.github_output is not None:
            _write_github_output(args.github_output, flags)
        else:
            sys.stdout.write(json.dumps(flags) + "\n")
    except (OSError, RuntimeError, UnicodeDecodeError, ValueError) as exc:
        sys.stderr.write(f"detect_changed_suites error: {exc}\n")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
