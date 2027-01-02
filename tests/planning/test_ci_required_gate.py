"""Offline contract tests for the always-running CI required gate workflow."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"
AGGREGATOR = WORKFLOWS / "ci-required-gate.yml"
CONTROL_PLANE = WORKFLOWS / "control-plane-hardening-tests.yml"
FLOW_MONITORING = WORKFLOWS / "flow-monitoring-tests.yml"
SERVICE_GATES = WORKFLOWS / "service-quality-gates.yml"
SECRET_SCAN = WORKFLOWS / "secret-scan.yml"
DETECTOR = ROOT / "tools/ci/detect_changed_suites.py"
CODEOWNERS = ROOT / ".github/CODEOWNERS"


def _load_yaml(path: Path) -> dict[str, Any]:
    assert path.is_file(), f"missing workflow file: {path.relative_to(ROOT)}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _load_detector() -> Any:
    assert DETECTOR.is_file(), "missing tools/ci/detect_changed_suites.py"
    spec = importlib.util.spec_from_file_location("_ci_detect_changed_suites", DETECTOR)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_ci_detect_changed_suites"] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop("_ci_detect_changed_suites", None)
    return mod


def _workflow_on_section(data: dict[str, Any]) -> dict[str, Any]:
    # PyYAML 1.1 parses bare `on:` as boolean True.
    on_section = data.get("on", data.get(True))
    assert isinstance(on_section, dict), "workflow must define an `on:` mapping"
    return on_section


def _clean_git_env() -> dict[str, str]:
    return {
        k: v for k, v in os.environ.items() if not k.startswith("GIT_")
    } | {
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
    }


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        env=_clean_git_env(),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def test_ci_required_gate_is_unfiltered_and_fail_closed():
    agg = _load_yaml(AGGREGATOR)
    on_section = _workflow_on_section(agg)
    assert "pull_request" in on_section
    pr_cfg = on_section["pull_request"]
    assert pr_cfg is None or (
        isinstance(pr_cfg, dict)
        and "paths" not in pr_cfg
        and "paths-ignore" not in pr_cfg
        and "branches" not in pr_cfg
    )
    assert agg.get("permissions") == {"contents": "read"}

    jobs = agg["jobs"]
    assert set(jobs) == {
        "changes",
        "control-plane-hardening",
        "flow-monitoring",
        "service-quality-gates",
        "planning-gates",
        "ci-required-gate",
    }

    changes = jobs["changes"]
    assert changes["outputs"] == {
        "control_plane": "${{ steps.detect.outputs.control_plane }}",
        "flow_monitoring": "${{ steps.detect.outputs.flow_monitoring }}",
        "service_quality_gates": "${{ steps.detect.outputs.service_quality_gates }}",
        "planning_gates": "${{ steps.detect.outputs.planning_gates }}",
    }
    checkout_step = changes["steps"][0]
    assert checkout_step["uses"] == "actions/checkout@v4"
    assert checkout_step["with"] == {"fetch-depth": 0, "persist-credentials": False}
    for step in changes["steps"]:
        if "uses" in step:
            assert step["uses"] == "actions/checkout@v4"
    detect_step = next(s for s in changes["steps"] if s.get("id") == "detect")
    assert detect_step["env"] == {
        "EVENT_BASE": "${{ github.event.pull_request.base.sha }}",
        "HEAD_SHA": "${{ github.event.pull_request.head.sha }}",
    }
    assert "tools/ci/detect_changed_suites.py" in detect_step["run"]
    assert '--github-output "$GITHUB_OUTPUT"' in detect_step["run"]
    assert '--base="$EVENT_BASE"' in detect_step["run"]
    assert '--head="$HEAD_SHA"' in detect_step["run"]

    cp = jobs["control-plane-hardening"]
    assert cp["needs"] == "changes"
    assert cp["if"] == "needs.changes.outputs.control_plane == 'true'"
    assert cp["uses"] == "./.github/workflows/control-plane-hardening-tests.yml"
    assert "secrets" not in cp

    fm = jobs["flow-monitoring"]
    assert fm["needs"] == "changes"
    assert fm["if"] == "needs.changes.outputs.flow_monitoring == 'true'"
    assert fm["uses"] == "./.github/workflows/flow-monitoring-tests.yml"
    assert "secrets" not in fm

    sqg = jobs["service-quality-gates"]
    assert sqg["needs"] == "changes"
    assert sqg["if"] == "needs.changes.outputs.service_quality_gates == 'true'"
    assert sqg["uses"] == "./.github/workflows/service-quality-gates.yml"
    assert sqg["with"] == {"run_service_gates": True, "run_planning_gates": False}
    assert "secrets" not in sqg

    pg = jobs["planning-gates"]
    assert pg["needs"] == "changes"
    assert pg["if"] == "needs.changes.outputs.planning_gates == 'true'"
    assert pg["uses"] == "./.github/workflows/service-quality-gates.yml"
    assert pg["with"] == {"run_service_gates": False, "run_planning_gates": True}
    assert "secrets" not in pg

    gate = jobs["ci-required-gate"]
    assert gate["if"] == "always()"
    assert gate["needs"] == [
        "changes",
        "control-plane-hardening",
        "flow-monitoring",
        "service-quality-gates",
        "planning-gates",
    ]
    assert len(gate["steps"]) == 1
    gate_env = gate["steps"][0]["env"]
    assert gate_env == {
        "CHANGES_RESULT": "${{ needs.changes.result }}",
        "CP_REQUIRED": "${{ needs.changes.outputs.control_plane }}",
        "CP_RESULT": "${{ needs.control-plane-hardening.result }}",
        "FM_REQUIRED": "${{ needs.changes.outputs.flow_monitoring }}",
        "FM_RESULT": "${{ needs.flow-monitoring.result }}",
        "SQG_REQUIRED": "${{ needs.changes.outputs.service_quality_gates }}",
        "SQG_RESULT": "${{ needs.service-quality-gates.result }}",
        "PLAN_REQUIRED": "${{ needs.changes.outputs.planning_gates }}",
        "PLAN_RESULT": "${{ needs.planning-gates.result }}",
    }


def test_called_workflows_use_workflow_call_without_duplicate_pr_trigger_and_no_path_drift():
    det = _load_detector()
    cp = _load_yaml(CONTROL_PLANE)
    fm = _load_yaml(FLOW_MONITORING)
    sqg = _load_yaml(SERVICE_GATES)
    sec = _load_yaml(SECRET_SCAN)

    cp_on = _workflow_on_section(cp)
    fm_on = _workflow_on_section(fm)
    sqg_on = _workflow_on_section(sqg)
    sec_on = _workflow_on_section(sec)

    assert "workflow_call" in cp_on
    assert "pull_request" not in cp_on
    assert "workflow_call" in fm_on
    assert "pull_request" not in fm_on
    assert "workflow_call" in sqg_on
    assert "pull_request" not in sqg_on
    assert "pull_request" in sec_on
    assert sec_on["pull_request"] is None

    assert set(cp_on["push"]["paths"]) == set(det.CONTROL_PLANE_PATHS)
    assert set(fm_on["push"]["paths"]) == set(det.FLOW_MONITORING_PATHS)
    assert sqg_on["push"]["paths"] == list(det.PLANNING_GATES_PATHS)
    for pat in det.SERVICE_QUALITY_GATES_PATHS:
        sample = pat[:-3] + "/file.txt" if pat.endswith("/**") else pat
        assert det.matches_path_rules(sample, sqg_on["push"]["paths"])
    assert "tools/ci/**" in det.CONTROL_PLANE_PATHS
    assert "tools/ci/**" in det.FLOW_MONITORING_PATHS
    assert "tools/ci/**" in det.SERVICE_QUALITY_GATES_PATHS
    assert det.matches_path_rules("tools/ci/detect_changed_suites.py", det.PLANNING_GATES_PATHS)
    assert det.matches_path_rules("shared/nodejs/package.json", det.PLANNING_GATES_PATHS)
    assert ".github/workflows/ci-required-gate.yml" in det.FLOW_MONITORING_PATHS
    assert ".github/workflows/ci-required-gate.yml" in det.SERVICE_QUALITY_GATES_PATHS


def test_codeowners_guards_tools_ci():
    lines = [
        line.strip().split()
        for line in CODEOWNERS.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    mapping = {parts[0]: parts[1:] for parts in lines}
    assert "@SubhajL" in mapping.get("/tools/ci/", [])
    assert "@SubhajL" in mapping.get("/.github/workflows/", [])


@pytest.mark.parametrize(
    (
        "changes_result",
        "cp_req",
        "cp_res",
        "fm_req",
        "fm_res",
        "sqg_req",
        "sqg_res",
        "plan_req",
        "plan_res",
        "expected_rc",
    ),
    [
        ("success", "false", "skipped", "false", "skipped", "false", "skipped", "false", "skipped", 0),
        ("success", "true", "success", "false", "skipped", "false", "skipped", "false", "skipped", 0),
        ("success", "false", "skipped", "true", "success", "false", "skipped", "false", "skipped", 0),
        ("success", "false", "skipped", "false", "skipped", "true", "success", "false", "skipped", 0),
        ("success", "false", "skipped", "false", "skipped", "false", "skipped", "true", "success", 0),
        ("success", "true", "success", "true", "success", "true", "success", "true", "success", 0),
        ("failure", "false", "skipped", "false", "skipped", "false", "skipped", "false", "skipped", 1),
        ("cancelled", "false", "skipped", "false", "skipped", "false", "skipped", "false", "skipped", 1),
        ("", "false", "skipped", "false", "skipped", "false", "skipped", "false", "skipped", 1),
        ("success", "true", "failure", "false", "skipped", "false", "skipped", "false", "skipped", 1),
        ("success", "true", "cancelled", "false", "skipped", "false", "skipped", "false", "skipped", 1),
        ("success", "true", "skipped", "false", "skipped", "false", "skipped", "false", "skipped", 1),
        ("success", "false", "failure", "false", "skipped", "false", "skipped", "false", "skipped", 1),
        ("success", "false", "success", "false", "skipped", "false", "skipped", "false", "skipped", 1),
        ("success", "false", "skipped", "true", "failure", "false", "skipped", "false", "skipped", 1),
        ("success", "false", "skipped", "true", "cancelled", "false", "skipped", "false", "skipped", 1),
        ("success", "false", "skipped", "true", "skipped", "false", "skipped", "false", "skipped", 1),
        ("success", "false", "skipped", "false", "failure", "false", "skipped", "false", "skipped", 1),
        ("success", "false", "skipped", "false", "success", "false", "skipped", "false", "skipped", 1),
        ("success", "false", "skipped", "false", "skipped", "true", "failure", "false", "skipped", 1),
        ("success", "false", "skipped", "false", "skipped", "true", "skipped", "false", "skipped", 1),
        ("success", "false", "skipped", "false", "skipped", "false", "success", "false", "skipped", 1),
        ("success", "false", "skipped", "false", "skipped", "false", "skipped", "true", "failure", 1),
        ("success", "false", "skipped", "false", "skipped", "false", "skipped", "true", "skipped", 1),
        ("success", "false", "skipped", "false", "skipped", "false", "skipped", "false", "success", 1),
        ("success", "", "skipped", "false", "skipped", "false", "skipped", "false", "skipped", 1),
        ("success", "yes", "success", "false", "skipped", "false", "skipped", "false", "skipped", 1),
        ("success", "false", "skipped", "", "skipped", "false", "skipped", "false", "skipped", 1),
        ("success", "false", "skipped", "maybe", "success", "false", "skipped", "false", "skipped", 1),
        ("success", "false", "skipped", "false", "skipped", "", "skipped", "false", "skipped", 1),
        ("success", "false", "skipped", "false", "skipped", "false", "skipped", "", "skipped", 1),
    ],
)
def test_ci_required_gate_shell_truth_table(
    changes_result: str,
    cp_req: str,
    cp_res: str,
    fm_req: str,
    fm_res: str,
    sqg_req: str,
    sqg_res: str,
    plan_req: str,
    plan_res: str,
    expected_rc: int,
):
    agg = _load_yaml(AGGREGATOR)
    script = agg["jobs"]["ci-required-gate"]["steps"][0]["run"]
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "CHANGES_RESULT": changes_result,
        "CP_REQUIRED": cp_req,
        "CP_RESULT": cp_res,
        "FM_REQUIRED": fm_req,
        "FM_RESULT": fm_res,
        "SQG_REQUIRED": sqg_req,
        "SQG_RESULT": sqg_res,
        "PLAN_REQUIRED": plan_req,
        "PLAN_RESULT": plan_res,
    }
    proc = subprocess.run(
        ["bash", "-c", script],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == expected_rc, (
        f"unexpected rc={proc.returncode} stdout={proc.stdout!r} stderr={proc.stderr!r}"
    )


def test_detect_changed_suites_pattern_matcher_and_classifier():
    det = _load_detector()
    assert det.matches_workflow_pattern("CLAUDE.md", "**")
    assert det.matches_path_rules("CLAUDE.md", det.PLANNING_GATES_PATHS)
    assert not det.matches_path_rules("docs/notes/unrelated.md", det.PLANNING_GATES_PATHS)
    assert det.matches_workflow_pattern("services/scheduler/src/a.py", "services/scheduler/**")
    assert not det.matches_workflow_pattern(
        "services/scheduler-extra/src/a.py", "services/scheduler/**"
    )
    assert det.matches_workflow_pattern("CLAUDE.md", "CLAUDE.md")
    assert not det.matches_workflow_pattern("services/scheduler/CLAUDE.md", "CLAUDE.md")
    assert not det.matches_workflow_pattern(".github/workflows/x.yml", "CLAUDE.md")

    with pytest.raises(ValueError):
        det.matches_workflow_pattern("/abs/path.py", "services/scheduler/**")
    with pytest.raises(ValueError):
        det.matches_workflow_pattern("services/../secret.py", "services/scheduler/**")
    with pytest.raises(ValueError):
        det.matches_workflow_pattern("services/a.py", "services/*.py")

    assert det.classify_changed_paths(["docs/notes/unrelated.md"]) == {
        "control_plane": False,
        "flow_monitoring": False,
        "service_quality_gates": False,
        "planning_gates": False,
    }
    assert det.classify_changed_paths(["docs/development/DEVELOPMENT_COMPLETION_REGISTER.md"]) == {
        "control_plane": False,
        "flow_monitoring": False,
        "service_quality_gates": False,
        "planning_gates": True,
    }
    assert det.classify_changed_paths(["services/scheduler/src/services/clients/scada_http.py"]) == {
        "control_plane": True,
        "flow_monitoring": False,
        "service_quality_gates": False,
        "planning_gates": True,
    }
    assert det.classify_changed_paths(["services/flow-monitoring/src/main.py"]) == {
        "control_plane": True,
        "flow_monitoring": True,
        "service_quality_gates": False,
        "planning_gates": True,
    }
    assert det.classify_changed_paths(["canal_sections_6zones_final.json"]) == {
        "control_plane": False,
        "flow_monitoring": True,
        "service_quality_gates": False,
        "planning_gates": True,
    }
    assert det.classify_changed_paths(["tools/ci/detect_changed_suites.py"]) == {
        "control_plane": True,
        "flow_monitoring": True,
        "service_quality_gates": True,
        "planning_gates": True,
    }
    assert det.classify_changed_paths([".github/workflows/ci-required-gate.yml"]) == {
        "control_plane": True,
        "flow_monitoring": True,
        "service_quality_gates": True,
        "planning_gates": True,
    }
    assert det.classify_changed_paths([".github/workflows/flow-monitoring-tests.yml"]) == {
        "control_plane": True,
        "flow_monitoring": True,
        "service_quality_gates": False,
        "planning_gates": True,
    }
    assert det.classify_changed_paths(["shared/nodejs/package.json"]) == {
        "control_plane": False,
        "flow_monitoring": False,
        "service_quality_gates": False,
        "planning_gates": True,
    }
    assert det.classify_changed_paths(["services/scheduler-extra/a.py"]) == {
        "control_plane": False,
        "flow_monitoring": False,
        "service_quality_gates": False,
        "planning_gates": True,
    }


def test_detect_changed_suites_git_rename_utf8_and_fail_closed(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "--initial-branch=main")
    _git(repo, "config", "user.name", "CI Test")
    _git(repo, "config", "user.email", "ci-test" + "@" + "example.invalid")

    src = repo / "services/flow-monitoring/src/old file.py"
    src.parent.mkdir(parents=True)
    src.write_text("x = 1\n", encoding="utf-8")
    utf8_src = repo / "services/flow-monitoring/src/caf\u00e9.py"
    utf8_src.write_text("y = 2\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")

    _git(repo, "checkout", "-b", "feature")
    dst = repo / "docs/moved file.py"
    dst.parent.mkdir(parents=True)
    _git(repo, "mv", "services/flow-monitoring/src/old file.py", "docs/moved file.py")
    _git(repo, "mv", "services/flow-monitoring/src/caf\u00e9.py", "docs/caf\u00e9.py")
    _git(repo, "commit", "-m", "move out")
    head = _git(repo, "rev-parse", "HEAD")

    det = _load_detector()
    changed = det.changed_paths_between(repo, base, head)
    assert "services/flow-monitoring/src/caf\u00e9.py" in changed
    assert "docs/caf\u00e9.py" in changed

    # Non-commit objects (tree/blob) and option-shaped refs must fail closed.
    tree_sha = _git(repo, "rev-parse", "HEAD^{tree}")
    blob_sha = _git(repo, "rev-parse", "HEAD:docs/caf\u00e9.py")

    # Unrelated history must fail closed.
    _git(repo, "checkout", "--orphan", "unrelated")
    _git(repo, "rm", "-rf", ".")
    (repo / "README.txt").write_text("orphan\n", encoding="utf-8")
    _git(repo, "add", "README.txt")
    _git(repo, "commit", "-m", "orphan")
    orphan = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "feature")

    out_file = tmp_path / "github_output.txt"
    proc = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            str(DETECTOR),
            "--repo",
            str(repo),
            "--base",
            base,
            "--head",
            head,
            "--github-output",
            str(out_file),
        ],
        env=_clean_git_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert out_file.read_text(encoding="utf-8") == (
        "control_plane=true\n"
        "flow_monitoring=true\n"
        "service_quality_gates=false\n"
        "planning_gates=true\n"
    )

    # Stdout JSON mode
    proc_json = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            str(DETECTOR),
            "--repo",
            str(repo),
            "--base",
            base,
            "--head",
            head,
        ],
        env=_clean_git_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_json.returncode == 0, proc_json.stderr
    assert json.loads(proc_json.stdout) == {
        "control_plane": True,
        "flow_monitoring": True,
        "service_quality_gates": False,
        "planning_gates": True,
    }

    # Fail closed on zero base, invalid base, flag-shaped refs (both base and head),
    # non-commit objects, and unrelated histories. Use `--base=`/`--head=` so argparse
    # forwards flag-shaped inputs straight into `_validate_git_ref()`.
    for bad_base, bad_head, expected_stderr in (
        ("0" * 40, head, "base commit is unavailable"),
        ("deadbeef" * 5, head, "git command failed"),
        ("--independent", head, "base commit is invalid"),
        ("--fork-point", head, "base commit is invalid"),
        ("--octopus", head, "base commit is invalid"),
        ("--all", head, "base commit is invalid"),
        (base, "--independent", "head commit is invalid"),
        (base, "--all", "head commit is invalid"),
        (base, "", "head commit is invalid"),
        (base, tree_sha, "git command failed"),
        (base, blob_sha, "git command failed"),
        (tree_sha, head, "git command failed"),
        (blob_sha, head, "git command failed"),
        (base, orphan, "git command failed"),
    ):
        bad_proc = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                str(DETECTOR),
                "--repo",
                str(repo),
                f"--base={bad_base}",
                f"--head={bad_head}",
            ],
            env=_clean_git_env(),
            capture_output=True,
            text=True,
            check=False,
        )
        assert bad_proc.returncode == 2, f"expected rc=2 for base={bad_base!r} head={bad_head!r}"
        assert expected_stderr in bad_proc.stderr, (
            f"missing {expected_stderr!r} in {bad_proc.stderr!r}"
        )

    for flag_ref in ("--independent", "--fork-point", "--octopus", "--all"):
        with pytest.raises(RuntimeError, match="base commit is invalid"):
            det.changed_paths_between(repo, flag_ref, head)
        with pytest.raises(RuntimeError, match="head commit is invalid"):
            det.changed_paths_between(repo, base, flag_ref)
