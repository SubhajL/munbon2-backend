"""Acceptance tests for S9 (E3): secret-scan CI workflow and repo fragment clearance."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from types import ModuleType

import pytest
import yaml

ROOT = Path(os.environ.get("S01_SCANNER_ROOT", Path(__file__).resolve().parents[2]))
WORKFLOW_PATH = ROOT / ".github/workflows/secret-scan.yml"
SCANNER_PATH = ROOT / "tools/security/scan_tracked_secrets.py"
GATE_PATH = ROOT / "tools/security/ci_gate.py"
REAL_POLICY_PATH = ROOT / ".security/legacy-literal-digests.json"
REAL_BASELINE_PATH = ROOT / ".security/full-tree-baseline.txt"

POLICY_REL = ".security/legacy-literal-digests.json"
BASELINE_REL = ".security/full-tree-baseline.txt"
POLICY_SCHEMA = "munbon-legacy-literal-digests/v1"
LEGACY_DIGEST_DOMAIN = b"munbon-legacy-literal/v1\x00"

LEGACY_CRED = "legacy-" + "fixture-password"
LEGACY_HOST = "192.0.2.74"
AWS_CANARY = "AKIA" + "1234567890ABCDEF"

STEP_NAMES = {
    "scan-diff": "Gate new blocked findings against the base commit",
    "full-tree-baseline": (
        "Gate the full tree against zero-tolerance rules and the baseline"
    ),
}
_SPLIT_VAR_RE = re.compile(r"^\s*(?:pw|ip|hard)=")
_NON_HOST_CHARS_RE = re.compile(r"[^0-9.]")
_CRED_STRIP_RE = re.compile(r"""[\s"'\\`+]""")


def _literal_line(tag: str) -> str:
    return "service_" + "pass" + f'word = "s01-syn-{tag}"\n'


def _load_scanner() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "s01_scan_tracked_secrets", SCANNER_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _load_workflow() -> tuple[str, dict[str, object]]:
    raw = WORKFLOW_PATH.read_text(encoding="utf-8")
    doc = yaml.safe_load(raw)
    assert isinstance(doc, dict)
    return raw, doc


def _find_gate_step(doc: dict[str, object], job_name: str) -> dict[str, object]:
    jobs = doc.get("jobs")
    if not isinstance(jobs, dict) or not isinstance(jobs.get(job_name), dict):
        pytest.fail(
            "WF1 gate step missing from secret-scan.yml (expected behavior RED)",
            pytrace=False,
        )
    steps = jobs[job_name].get("steps")
    if not isinstance(steps, list):
        pytest.fail(
            "WF1 gate step missing from secret-scan.yml (expected behavior RED)",
            pytrace=False,
        )
    expected_name = STEP_NAMES[job_name]
    for step in steps:
        if isinstance(step, dict) and step.get("name") == expected_name:
            return step
    pytest.fail(
        "WF1 gate step missing from secret-scan.yml (expected behavior RED)",
        pytrace=False,
    )


def _extract_gate_scripts(doc: dict[str, object]) -> tuple[str, str]:
    diff_step = _find_gate_step(doc, "scan-diff")
    full_step = _find_gate_step(doc, "full-tree-baseline")
    diff_run = diff_step.get("run")
    full_run = full_step.get("run")
    if not isinstance(diff_run, str) or not isinstance(full_run, str):
        pytest.fail(
            "WF1 gate step missing from secret-scan.yml (expected behavior RED)",
            pytrace=False,
        )
    return diff_run, full_run


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_SYSTEM=os.devnull,
        GIT_TERMINAL_PROMPT="0",
    )
    return env


def _legacy_entry(rule: str, alphabet: str, value: str) -> dict[str, object]:
    raw = value.encode("utf-8")
    return {
        "rule": rule,
        "alphabet": alphabet,
        "length": len(raw),
        "sha256": hashlib.sha256(LEGACY_DIGEST_DOMAIN + raw).hexdigest(),
    }


def _policy_text(
    credential: str = LEGACY_CRED,
    host: str = LEGACY_HOST,
) -> str:
    return json.dumps(
        {
            "schema": POLICY_SCHEMA,
            "literals": [
                _legacy_entry("legacy-password", "visible-ascii", credential),
                _legacy_entry("legacy-host", "ipv4", host),
            ],
        }
    )


class _WorkflowRepo:
    """Isolated temporary git repository for executing extracted WF1 scripts."""

    def __init__(self, root: Path, *, with_tools: bool = True) -> None:
        self.path = root / "repo"
        self.runner_temp = root / "runner_temp"
        self.path.mkdir(parents=True)
        self.runner_temp.mkdir(parents=True)

        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "s01@example.invalid")
        self.git("config", "user.name", "Synthetic S01 Fixture")

        if with_tools:
            self.seed_tools_and_baseline()
        else:
            self.put("README.md", "pre-gate base\n")
        self.base = self.commit("base")

    def seed_tools_and_baseline(self) -> None:
        self.put("tools/security/scan_tracked_secrets.py", SCANNER_PATH.read_bytes())
        self.put("tools/security/ci_gate.py", GATE_PATH.read_bytes())
        self.put(POLICY_REL, _policy_text())
        self.put(BASELINE_REL, "# approved synthetic baseline\nlegacy.txt\n")
        self.put("legacy.txt", f"legacy_endpoint={LEGACY_HOST}\n")
        self.put("clean.txt", "clean start\n")

    def git(self, *args: str) -> str:
        result = subprocess.run(
            ["git", "-C", str(self.path), *args],
            capture_output=True,
            env=_git_env(),
            timeout=20,
        )
        if result.returncode != 0:
            pytest.fail("synthetic Git setup failed", pytrace=False)
        return result.stdout.decode("utf-8").strip()

    def put(self, relpath: str, content: str | bytes) -> None:
        target = self.path / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = content.encode("utf-8") if isinstance(content, str) else content
        target.write_bytes(raw)

    def remove(self, relpath: str) -> None:
        (self.path / relpath).unlink()

    def commit(self, message: str = "fixture commit") -> str:
        self.git("add", "-A")
        self.git("commit", "-qm", message, "--allow-empty")
        return self.git("rev-parse", "HEAD")


def _install_python_shim(bin_dir: Path) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    shim = bin_dir / "python3"
    shim.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(0o755)


def _run_wf_script(
    script: str,
    repo: _WorkflowRepo,
    bin_dir: Path,
    *,
    base: str,
    head: str,
    event_name: str = "pull_request",
) -> subprocess.CompletedProcess[str]:
    env = _git_env()
    env["PATH"] = f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}"
    env["EVENT_BASE"] = base
    env["HEAD_SHA"] = head
    env["EVENT_NAME"] = event_name
    env["GITHUB_WORKSPACE"] = str(repo.path)
    env["RUNNER_TEMP"] = str(repo.runner_temp)
    result = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
        cwd=str(repo.path),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    combined = f"{result.stdout}\n{result.stderr}"
    for secret in (LEGACY_CRED, LEGACY_HOST, AWS_CANARY, "s01-syn-"):
        present = secret in combined
        assert not present, "workflow output leaked a secret value"
    assert list(repo.runner_temp.iterdir()) == []
    return result


def test_t16_repo_has_no_legacy_literal_fragments_or_workflow_split_vars() -> None:
    scanner = _load_scanner()
    cred_matcher, host_matcher = scanner._parse_legacy_digests(
        REAL_POLICY_PATH.read_text(encoding="utf-8")
    )
    baseline = scanner._parse_baseline(REAL_BASELINE_PATH.read_bytes())

    workflow_lines = WORKFLOW_PATH.read_text(encoding="utf-8").splitlines()
    split_var_lines = [
        lineno
        for lineno, line in enumerate(workflow_lines, start=1)
        if _SPLIT_VAR_RE.match(line)
    ]

    listed = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z"],
        capture_output=True,
        env=_git_env(),
        check=True,
        timeout=30,
    )
    tracked_paths = [
        item.decode("utf-8") for item in listed.stdout.split(b"\0") if item
    ]

    host_hits: list[str] = []
    cred_hits: list[str] = []

    for rel_path in tracked_paths:
        full_path = ROOT / rel_path
        if full_path.is_symlink() or not full_path.is_file():
            continue
        raw = full_path.read_bytes()
        try:
            text = scanner._decode_scan_bytes(raw)
        except scanner.ScanFailure as exc:
            if exc.code == "UNSUPPORTED_ENCODING":
                continue
            raise

        check_host = rel_path not in baseline
        lines = [
            item[:-1] if item.endswith("\r") else item for item in text.split("\n")
        ]
        for lineno, line in enumerate(lines, start=1):
            if check_host:
                host_only = _NON_HOST_CHARS_RE.sub("", line)
                if host_only and scanner._legacy_match(
                    host_only.encode("ascii"), host_matcher
                ):
                    host_hits.append(f"{rel_path}:{lineno}")
            cred_stripped = _CRED_STRIP_RE.sub("", line)
            if cred_stripped and scanner._legacy_match(
                cred_stripped.encode("utf-8"), cred_matcher
            ):
                cred_hits.append(f"{rel_path}:{lineno}")

    assert not split_var_lines and not host_hits and not cred_hits, (
        f"split_var_lines={split_var_lines}; "
        f"host_hits={host_hits}; "
        f"cred_hits={cred_hits}"
    )


def test_t17_workflow_structure_and_triggers() -> None:
    raw, doc = _load_workflow()
    triggers = doc["on"] if "on" in doc else doc.get(True)

    assert isinstance(triggers, dict)
    assert set(triggers) == {"pull_request", "push"}
    assert triggers["pull_request"] is None
    assert triggers["push"] == {"branches": ["main"]}
    assert doc.get("permissions") == {"contents": "read"}

    jobs = doc.get("jobs")
    assert isinstance(jobs, dict)
    assert set(jobs) == {"scan-diff", "full-tree-baseline"}

    for job_name in ("scan-diff", "full-tree-baseline"):
        job = jobs[job_name]
        assert isinstance(job, dict)
        steps = job.get("steps")
        assert isinstance(steps, list)
        checkout_steps = [
            step
            for step in steps
            if isinstance(step, dict) and step.get("uses") == "actions/checkout@v4"
        ]
        assert len(checkout_steps) == 1
        assert checkout_steps[0].get("with") == {"fetch-depth": 0}

        gate_step = _find_gate_step(doc, job_name)
        env = gate_step.get("env")
        assert isinstance(env, dict)
        assert set(env) == {"EVENT_BASE", "HEAD_SHA", "EVENT_NAME"}
        assert (
            env["EVENT_BASE"]
            == "${{ github.event.pull_request.base.sha || github.event.before }}"
        )
        assert (
            env["HEAD_SHA"] == "${{ github.event.pull_request.head.sha || github.sha }}"
        )
        assert env["EVENT_NAME"] == "${{ github.event_name }}"

        run_script = gate_step.get("run")
        assert isinstance(run_script, str)
        assert "cat-file blob" in run_script
        assert "git show" not in run_script
        syntax = subprocess.run(
            ["bash", "-n"],
            input=run_script,
            text=True,
            capture_output=True,
            check=False,
            timeout=15,
        )
        assert syntax.returncode == 0, f"{job_name} bash -n failed: {syntax.stderr}"

    header_comments = "\n".join(
        line for line in raw.splitlines() if line.startswith("#")
    ).lower()
    assert "codeowners" in header_comments
    assert "branch protection" in header_comments


def test_t18_workflow_run_blocks_gate_synthetic_repository(tmp_path: Path) -> None:
    _, doc = _load_workflow()
    diff_script, full_script = _extract_gate_scripts(doc)

    bin_dir = tmp_path / "bin"
    _install_python_shim(bin_dir)

    # 1. Clean change -> both exit 0.
    clean_repo = _WorkflowRepo(tmp_path / "clean")
    clean_repo.put("clean.txt", "clean update\n")
    clean_head = clean_repo.commit("clean edit")
    assert (
        _run_wf_script(
            diff_script, clean_repo, bin_dir, base=clean_repo.base, head=clean_head
        ).returncode
        == 0
    )
    assert (
        _run_wf_script(
            full_script, clean_repo, bin_dir, base=clean_repo.base, head=clean_head
        ).returncode
        == 0
    )

    # 2. New blocked literal -> diff exits 1, full-tree exits 0.
    blocked_repo = _WorkflowRepo(tmp_path / "new-blocked")
    blocked_repo.put("app/new_secret.py", _literal_line("new"))
    blocked_head = blocked_repo.commit("add blocked literal")
    assert (
        _run_wf_script(
            diff_script,
            blocked_repo,
            bin_dir,
            base=blocked_repo.base,
            head=blocked_head,
        ).returncode
        == 1
    )
    assert (
        _run_wf_script(
            full_script,
            blocked_repo,
            bin_dir,
            base=blocked_repo.base,
            head=blocked_head,
        ).returncode
        == 0
    )

    # 3. Legacy host outside baseline -> both exit 1.
    host_repo = _WorkflowRepo(tmp_path / "unbaselined-host")
    host_repo.put("outside.txt", f"endpoint={LEGACY_HOST}\n")
    host_head = host_repo.commit("add host outside baseline")
    assert (
        _run_wf_script(
            diff_script, host_repo, bin_dir, base=host_repo.base, head=host_head
        ).returncode
        == 1
    )
    assert (
        _run_wf_script(
            full_script, host_repo, bin_dir, base=host_repo.base, head=host_head
        ).returncode
        == 1
    )

    # 4. History add-then-remove AWS key (M-5): pull_request exits 1, push exits 0.
    hist_repo = _WorkflowRepo(tmp_path / "history-aws")
    hist_repo.put("transient.py", f'aws_id = "{AWS_CANARY}"\n')
    hist_repo.commit("add aws key")
    hist_repo.remove("transient.py")
    hist_head = hist_repo.commit("remove aws key")
    assert (
        _run_wf_script(
            diff_script,
            hist_repo,
            bin_dir,
            base=hist_repo.base,
            head=hist_head,
            event_name="pull_request",
        ).returncode
        == 1
    )
    assert (
        _run_wf_script(
            diff_script,
            hist_repo,
            bin_dir,
            base=hist_repo.base,
            head=hist_head,
            event_name="push",
        ).returncode
        == 0
    )

    # 5. Head rewrites ci_gate.py and scan_tracked_secrets.py and adds blocked literal
    #    and unbaselined host -> both jobs still exit 1 via base-commit tools.
    tamper_repo = _WorkflowRepo(tmp_path / "head-tamper")
    tamper_repo.put("tools/security/ci_gate.py", "raise SystemExit(0)\n")
    tamper_repo.put("tools/security/scan_tracked_secrets.py", "raise SystemExit(0)\n")
    tamper_repo.put("tamper.py", _literal_line("tamper"))
    tamper_repo.put("tamper_host.txt", f"endpoint={LEGACY_HOST}\n")
    tamper_head = tamper_repo.commit("tamper head ci_gate and scanner")
    assert (
        _run_wf_script(
            diff_script, tamper_repo, bin_dir, base=tamper_repo.base, head=tamper_head
        ).returncode
        == 1
    )
    assert (
        _run_wf_script(
            full_script, tamper_repo, bin_dir, base=tamper_repo.base, head=tamper_head
        ).returncode
        == 1
    )

    # 6. Diverged main: main advances with a new blocked literal after PR branched
    #    cleanly -> merge-base anchors diff on fork point so both jobs exit 0.
    diverged_repo = _WorkflowRepo(tmp_path / "diverged-main")
    diverged_repo.git("checkout", "-qb", "feature", diverged_repo.base)
    diverged_repo.put("feature.txt", "clean feature work\n")
    pr_head = diverged_repo.commit("feature change")
    diverged_repo.git("checkout", "-q", "main")
    diverged_repo.put("main_only.py", _literal_line("main-only"))
    main_head = diverged_repo.commit("main advances")
    diverged_repo.git("checkout", "-q", "feature")
    assert (
        _run_wf_script(
            diff_script, diverged_repo, bin_dir, base=main_head, head=pr_head
        ).returncode
        == 0
    )
    assert (
        _run_wf_script(
            full_script, diverged_repo, bin_dir, base=main_head, head=pr_head
        ).returncode
        == 0
    )

    # 7. Base commit lacks tools/security/ci_gate.py, or EVENT_BASE is zero,
    #    missing, or orphan -> both exit 2 with rebase message.
    missing_base_repo = _WorkflowRepo(tmp_path / "missing-base", with_tools=False)
    missing_base_repo.seed_tools_and_baseline()
    missing_head = missing_base_repo.commit("add tools only on head")
    missing_base_repo.git("checkout", "--orphan", "orphan")
    missing_base_repo.put("orphan.txt", "disjoint history\n")
    orphan_head = missing_base_repo.commit("orphan commit")
    missing_base_repo.git("checkout", "-q", "main")
    for unavailable_base in (
        missing_base_repo.base,
        "0" * 40,
        "",
        "f" * 40,
        orphan_head,
    ):
        for script in (diff_script, full_script):
            res = _run_wf_script(
                script,
                missing_base_repo,
                bin_dir,
                base=unavailable_base,
                head=missing_head,
            )
            assert res.returncode == 2
            assert "rebase onto main" in res.stderr
