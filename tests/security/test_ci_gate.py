"""Acceptance and unit tests for the S8 blocking CI secret-scan gate."""

from __future__ import annotations

from collections import Counter
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(os.environ.get("S01_SCANNER_ROOT", Path(__file__).resolve().parents[2]))
SCANNER = ROOT / "tools/security/scan_tracked_secrets.py"
GATE = ROOT / "tools/security/ci_gate.py"

LEGACY_CRED = "legacy-" + "fixture-password"
LEGACY_HOST = "192.0.2.74"
AWS_CANARY = "AKIA" + "1234567890ABCDEF"
KEY_MARKER = "BEGIN " + "RSA PRIVATE KEY"
POLICY_PATH = ".security/legacy-literal-digests.json"
POLICY_SCHEMA = "munbon-legacy-literal-digests/v1"
LEGACY_DIGEST_DOMAIN = b"munbon-legacy-literal/v1\x00"
BASELINE_PATH = ".security/full-tree-baseline.txt"
PNG_HEADER = b"\x89PNG\r\n\x1a\n"


def _literal_line(tag: str) -> str:
    return "service_" + "pass" + f'word = "s01-syn-{tag}"\n'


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
    credential_alphabet: str = "visible-ascii",
    host: str = LEGACY_HOST,
) -> str:
    return json.dumps(
        {
            "schema": POLICY_SCHEMA,
            "literals": [
                _legacy_entry("legacy-password", credential_alphabet, credential),
                _legacy_entry("legacy-host", "ipv4", host),
            ],
        }
    )


def _load_gate():
    if not GATE.is_file():
        pytest.fail(
            "required ci_gate does not exist (expected behavior RED)", pytrace=False
        )
    spec = importlib.util.spec_from_file_location("s01_ci_gate", GATE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _run_gate(
    args: list[str], *, gate_path: Path | None = None
) -> subprocess.CompletedProcess[bytes]:
    target = GATE if gate_path is None else gate_path
    if not target.is_file():
        pytest.fail(
            "required ci_gate does not exist (expected behavior RED)", pytrace=False
        )
    return subprocess.run(
        [sys.executable, "-I", "-B", str(target), *args],
        capture_output=True,
        timeout=60,
    )


def _finding(
    file: str,
    line: int,
    rule: str,
    status: str = "blocked",
    classification: str = "credential-candidate",
) -> dict[str, object]:
    return {
        "file": file,
        "line": line,
        "rule": rule,
        "classification": classification,
        "status": status,
    }


def _report(
    findings: list[dict[str, object]],
    *,
    status: str | None = None,
    errors: list[str] | None = None,
) -> dict[str, object]:
    resolved_status = status
    if resolved_status is None:
        resolved_status = (
            "blocked"
            if any(row["status"] == "blocked" for row in findings)
            else "clean"
        )
    return {
        "status": resolved_status,
        "findings": findings,
        "errors": [] if errors is None else errors,
    }


class GateRepository:
    """Clean temporary git repository with optional isolated tools copy."""

    def __init__(self, root: Path, *, with_policy: bool = True) -> None:
        self.path = root / "repo"
        self.tools_dir = root / "tools"
        self.path.mkdir(parents=True)
        self.tools_dir.mkdir(parents=True)
        if not GATE.is_file():
            pytest.fail(
                "required ci_gate does not exist (expected behavior RED)", pytrace=False
            )
        shutil.copy2(SCANNER, self.tools_dir / "scan_tracked_secrets.py")
        shutil.copy2(GATE, self.tools_dir / "ci_gate.py")
        self.gate_script = self.tools_dir / "ci_gate.py"

        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "s01@example.invalid")
        self.git("config", "user.name", "Synthetic S01 Fixture")
        if with_policy:
            self.put(POLICY_PATH, _policy_text())
        self.put(BASELINE_PATH, "# synthetic approved carriers\n")
        self.put("README.md", "clean start\n")
        self.initial = self.commit("init")

    def git(self, *args: str) -> str:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_SYSTEM=os.devnull,
        )
        result = subprocess.run(
            ["git", "-C", str(self.path), *args],
            capture_output=True,
            env=env,
            timeout=20,
        )
        if result.returncode:
            pytest.fail("synthetic Git fixture setup failed", pytrace=False)
        return result.stdout.decode().strip()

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

    def run_gate(
        self, subcommand: str, base: str, head: str, *, event: str | None = None
    ) -> subprocess.CompletedProcess[bytes]:
        args = [
            subcommand,
            "--repo",
            str(self.path),
            "--base",
            base,
            "--head",
            head,
        ]
        if event is not None:
            args.extend(["--event", event])
        return _run_gate(args, gate_path=self.gate_script)


# ---------------------------------------------------------------------------
# Unit tests: T10-T13 & run_scan contract
# ---------------------------------------------------------------------------


def test_t10_new_blocked_reports_endpoint_growth_per_file_rule() -> None:
    gate = _load_gate()
    GF = gate.GateFinding

    base = _report(
        [
            _finding("a.py", 1, "literal-assignment"),
            _finding("a.py", 2, "literal-assignment"),
        ]
    )
    head = _report(
        [
            _finding("a.py", 1, "literal-assignment"),
            _finding("a.py", 2, "literal-assignment"),
            _finding("a.py", 3, "literal-assignment"),
        ]
    )
    assert gate.new_blocked(base, head, _report([])) == [
        GF("new-blocked", "a.py", "literal-assignment", 1)
    ]

    # Equal counts at shifted lines -> none.
    shifted_head = _report(
        [
            _finding("a.py", 10, "literal-assignment"),
            _finding("a.py", 20, "literal-assignment"),
        ]
    )
    assert gate.new_blocked(base, shifted_head, _report([])) == []

    # Allowed-only growth -> none.
    allowed_head = _report(
        [
            _finding("a.py", 1, "literal-assignment"),
            _finding("a.py", 2, "literal-assignment"),
            _finding("a.py", 3, "literal-assignment", status="allowed"),
        ]
    )
    assert gate.new_blocked(base, allowed_head, _report([])) == []

    # New file -> new-blocked.
    new_file_head = _report(
        [
            _finding("a.py", 1, "literal-assignment"),
            _finding("a.py", 2, "literal-assignment"),
            _finding("new.py", 4, "literal-assignment"),
        ]
    )
    assert gate.new_blocked(base, new_file_head, _report([])) == [
        GF("new-blocked", "new.py", "literal-assignment", 1)
    ]

    # H-1 line-identity keys: swap-in-place, pure move, and duplicate addition.
    single_base = _report([_finding("a.py", 1, "literal-assignment")])
    single_head = _report([_finding("a.py", 1, "literal-assignment")])
    swap = gate.new_blocked(
        single_base,
        single_head,
        _report([]),
        base_line_keys=Counter({("a.py", "literal-assignment", b"k1"): 1}),
        head_line_keys=Counter({("a.py", "literal-assignment", b"k2"): 1}),
    )
    assert swap == [GF("new-blocked", "a.py", "literal-assignment", 1)]

    move = gate.new_blocked(
        single_base,
        _report([_finding("a.py", 5, "literal-assignment")]),
        _report([]),
        base_line_keys=Counter({("a.py", "literal-assignment", b"k1"): 1}),
        head_line_keys=Counter({("a.py", "literal-assignment", b"k1"): 1}),
    )
    assert move == []

    duplicate_add = gate.new_blocked(
        single_base,
        _report(
            [
                _finding("a.py", 1, "literal-assignment"),
                _finding("a.py", 2, "literal-assignment"),
            ]
        ),
        _report([]),
        base_line_keys=Counter({("a.py", "literal-assignment", b"k1"): 1}),
        head_line_keys=Counter({("a.py", "literal-assignment", b"k1"): 2}),
    )
    assert duplicate_add == [GF("new-blocked", "a.py", "literal-assignment", 1)]

    with pytest.raises(gate.GateError):
        gate.new_blocked(
            single_base,
            single_head,
            _report([]),
            base_line_keys=Counter(),
            head_line_keys=None,
        )


def test_t11_history_only_blocked_rows_fail_unless_present_at_base() -> None:
    gate = _load_gate()
    GF = gate.GateFinding

    history = _report([_finding("b.py", 3, "aws-access-key")])
    assert gate.new_blocked(_report([]), _report([]), history) == [
        GF("history-blocked", "b.py", "aws-access-key", 1)
    ]

    base_with_aws = _report([_finding("b.py", 3, "aws-access-key")])
    assert gate.new_blocked(base_with_aws, _report([]), history) == []

    # Push semantics: history is None.
    assert gate.new_blocked(_report([]), _report([]), None) == []


def test_t12_redacted_labels_aggregate_and_fail_closed_in_history() -> None:
    gate = _load_gate()
    GF = gate.GateFinding

    base = _report([_finding("./[redacted-path:1]", 1, "opaque-asset")])
    head = _report(
        [
            _finding("./[redacted-path:1]", 1, "opaque-asset"),
            _finding("[redacted-path]", 1, "opaque-asset"),
        ]
    )
    assert gate.blocked_counts(head) == Counter(
        {("[redacted-path]", "opaque-asset"): 2}
    )
    assert gate._group_non_redacted_lines(head) == {}
    mixed = _report(
        [
            _finding("./[redacted-path:1]", 1, "opaque-asset"),
            _finding("[redacted-path]", 1, "opaque-asset"),
            _finding("visible.py", 7, "literal-assignment"),
            _finding("visible.py", 8, "literal-assignment", status="allowed"),
        ]
    )
    assert gate._group_non_redacted_lines(mixed) == {
        ("visible.py", "literal-assignment"): Counter({7: 1})
    }
    assert gate.new_blocked(base, head, _report([])) == [
        GF("new-blocked", "[redacted-path]", "opaque-asset", 1)
    ]
    assert gate.new_blocked(
        base,
        head,
        _report([]),
        base_line_keys=Counter({("other.py", "literal-assignment", b"k1"): 1}),
        head_line_keys=Counter({("other.py", "literal-assignment", b"k1"): 1}),
    ) == [GF("new-blocked", "[redacted-path]", "opaque-asset", 1)]

    # Redacted row in history always fails closed, even when base had a redacted row.
    history = _report([_finding("./[redacted-path:2]", 1, "opaque-asset")])
    assert gate.new_blocked(base, base, history) == [
        GF("history-blocked", "[redacted-path]", "opaque-asset", 1)
    ]


def test_t13_full_tree_violations_zero_tolerance_host_and_stale_baseline() -> None:
    gate = _load_gate()
    GF = gate.GateFinding

    assert gate.full_tree_violations(
        _report([_finding("a.txt", 1, "legacy-password")]), frozenset()
    ) == [GF("zero-tolerance", "a.txt", "legacy-password", 1)]

    assert gate.full_tree_violations(
        _report([_finding("b.txt", 2, "aws-access-key")]), frozenset()
    ) == [GF("zero-tolerance", "b.txt", "aws-access-key", 1)]

    assert gate.full_tree_violations(
        _report([_finding("c.pem", 1, "private-key")]), frozenset()
    ) == [GF("zero-tolerance", "c.pem", "private-key", 1)]

    assert gate.full_tree_violations(
        _report([_finding("d.sh", 4, "legacy-host", classification="legacy-host")]),
        frozenset(),
    ) == [GF("legacy-host", "d.sh", "legacy-host", 1)]

    assert gate.full_tree_violations(_report([]), frozenset({"x.sh"})) == [
        GF("stale-baseline", "x.sh", "legacy-host", 1)
    ]

    assert (
        gate.full_tree_violations(
            _report(
                [
                    _finding(
                        "x.sh",
                        4,
                        "legacy-host",
                        status="allowed",
                        classification="legacy-host",
                    )
                ]
            ),
            frozenset({"x.sh"}),
        )
        == []
    )

    assert (
        gate.full_tree_violations(
            _report([_finding("e.py", 5, "literal-assignment")]), frozenset()
        )
        == []
    )

    # Sensitive-named baselined legacy-host rows resolve to [redacted-path].
    sensitive_path = "dir/" + "pass" + "word=1.sh"
    assert (
        gate.full_tree_violations(
            _report(
                [
                    _finding(
                        "./[redacted-path:1]",
                        1,
                        "legacy-host",
                        status="allowed",
                        classification="legacy-host",
                    )
                ]
            ),
            frozenset({sensitive_path}),
            redacted_baseline_paths=frozenset({sensitive_path}),
        )
        == []
    )
    stale_redacted = gate.full_tree_violations(
        _report([]),
        frozenset({sensitive_path}),
        redacted_baseline_paths=frozenset({sensitive_path}),
    )
    assert stale_redacted == [GF("stale-baseline", "[redacted-path]", "legacy-host", 1)]
    assert sensitive_path not in repr(stale_redacted)

    sensitive_path_2 = "dir/" + "pass" + "word=2.sh"
    stale_redacted_two = gate.full_tree_violations(
        _report([]),
        frozenset({sensitive_path, sensitive_path_2}),
        redacted_baseline_paths=frozenset({sensitive_path, sensitive_path_2}),
    )
    assert stale_redacted_two == [
        GF("stale-baseline", "[redacted-path]", "legacy-host", 2)
    ]


def test_run_scan_error_contracts(tmp_path: Path) -> None:
    gate = _load_gate()
    repo = tmp_path / "repo"
    repo.mkdir()

    def write_fake_scanner(name: str, body: str) -> Path:
        script = tmp_path / name
        script.write_text(body, encoding="utf-8")
        return script

    error_scanner = write_fake_scanner(
        "err.py",
        'import json, sys\nprint(json.dumps({"status":"error","findings":[],"errors":["INVALID_POLICY"]}))\nsys.exit(2)\n',
    )
    with pytest.raises(gate.GateError):
        gate.run_scan(error_scanner, repo, "a" * 40, ["tree", "--ref", "a" * 40])

    mismatch_scanner = write_fake_scanner(
        "mismatch.py",
        'import json, sys\nprint(json.dumps({"status":"clean","findings":[],"errors":[]}))\nsys.exit(1)\n',
    )
    with pytest.raises(gate.GateError):
        gate.run_scan(mismatch_scanner, repo, "a" * 40, ["tree", "--ref", "a" * 40])

    bad_json_scanner = write_fake_scanner(
        "badjson.py",
        'import sys\nprint("not json")\nsys.exit(0)\n',
    )
    with pytest.raises(gate.GateError):
        gate.run_scan(bad_json_scanner, repo, "a" * 40, ["tree", "--ref", "a" * 40])

    extra_keys_scanner = write_fake_scanner(
        "extrakeys.py",
        'import json, sys\nprint(json.dumps({"status":"clean","findings":[],"errors":[],"extra":1}))\nsys.exit(0)\n',
    )
    with pytest.raises(gate.GateError):
        gate.run_scan(extra_keys_scanner, repo, "a" * 40, ["tree", "--ref", "a" * 40])

    stderr_scanner = write_fake_scanner(
        "stderr.py",
        'import json, sys\nsys.stderr.write("noise\\n")\nprint(json.dumps({"status":"clean","findings":[],"errors":[]}))\nsys.exit(0)\n',
    )
    with pytest.raises(gate.GateError):
        gate.run_scan(stderr_scanner, repo, "a" * 40, ["tree", "--ref", "a" * 40])

    sleep_scanner = write_fake_scanner(
        "sleep.py",
        "import time\ntime.sleep(5)\n",
    )
    with pytest.raises(gate.GateError):
        gate.run_scan(
            sleep_scanner,
            repo,
            "a" * 40,
            ["tree", "--ref", "a" * 40],
            timeout=0.1,
        )

    nan_scanner = write_fake_scanner(
        "nan.py",
        'import sys\nprint(\'{"status":"clean","findings":[],"errors":[NaN]}\')\nsys.exit(0)\n',
    )
    with pytest.raises(gate.GateError):
        gate.run_scan(nan_scanner, repo, "a" * 40, ["tree", "--ref", "a" * 40])

    blocked_empty_scanner = write_fake_scanner(
        "blocked_empty.py",
        'import json, sys\nprint(json.dumps({"status":"blocked","findings":[],"errors":[]}))\nsys.exit(1)\n',
    )
    with pytest.raises(gate.GateError):
        gate.run_scan(
            blocked_empty_scanner, repo, "a" * 40, ["tree", "--ref", "a" * 40]
        )

    clean_with_blocked_scanner = write_fake_scanner(
        "clean_blocked.py",
        'import json, sys\nprint(json.dumps({"status":"clean","findings":[{"file":"a.py","line":1,"rule":"literal-assignment","classification":"credential-candidate","status":"blocked"}],"errors":[]}))\nsys.exit(0)\n',
    )
    with pytest.raises(gate.GateError):
        gate.run_scan(
            clean_with_blocked_scanner, repo, "a" * 40, ["tree", "--ref", "a" * 40]
        )

    clean_errors_scanner = write_fake_scanner(
        "clean_errors.py",
        'import json, sys\nprint(json.dumps({"status":"clean","findings":[],"errors":["WARN"]}))\nsys.exit(0)\n',
    )
    with pytest.raises(gate.GateError):
        gate.run_scan(clean_errors_scanner, repo, "a" * 40, ["tree", "--ref", "a" * 40])

    for idx, bad_finding in enumerate(
        [
            {
                "file": "a.py",
                "line": 0,
                "rule": "aws-access-key",
                "classification": "c",
                "status": "blocked",
            },
            {
                "file": "a.py",
                "line": True,
                "rule": "aws-access-key",
                "classification": "c",
                "status": "blocked",
            },
            {
                "file": "",
                "line": 1,
                "rule": "aws-access-key",
                "classification": "c",
                "status": "blocked",
            },
            {
                "file": "a.py",
                "line": 1,
                "rule": "aws-access-key\tfake",
                "classification": "c",
                "status": "blocked",
            },
        ]
    ):
        bad_row_scanner = write_fake_scanner(
            f"badrow_{idx}.py",
            f'import json, sys\nprint(json.dumps({{"status":"blocked","findings":[{json.dumps(bad_finding)}],"errors":[]}}))\nsys.exit(1)\n',
        )
        with pytest.raises(gate.GateError):
            gate.run_scan(bad_row_scanner, repo, "a" * 40, ["tree", "--ref", "a" * 40])

    with pytest.raises(gate.GateError):
        gate.run_scan(
            tmp_path / "missing.py", repo, "a" * 40, ["tree", "--ref", "a" * 40]
        )

    with pytest.raises(gate.GateError):
        gate.run_scan(error_scanner, repo, "a\x00b", ["tree", "--ref", "a" * 40])

    filtered_error_scanner = write_fake_scanner(
        "filtered_err.py",
        'import json, sys\nprint(json.dumps({"status":"error","findings":[],"errors":["bad-lowercase","INVALID_POLICY"]}))\nsys.exit(2)\n',
    )
    with pytest.raises(gate.GateError, match=r"^scanner failed: INVALID_POLICY$"):
        gate.run_scan(
            filtered_error_scanner, repo, "a" * 40, ["tree", "--ref", "a" * 40]
        )


# ---------------------------------------------------------------------------
# Integration tests: T14-1..T14-16 & T15
# ---------------------------------------------------------------------------


def test_t14_1_edit_unrelated_line_with_preexisting_literal(tmp_path: Path) -> None:
    repo = GateRepository(tmp_path)
    repo.put("cfg.py", _literal_line("preexisting") + "ok = 1\n")
    base = repo.commit("base")
    repo.put("cfg.py", _literal_line("preexisting") + "ok = 2\n")
    head = repo.commit("edit unrelated")

    res = repo.run_gate("diff", base, head)
    assert res.returncode == 0


def test_t14_2_add_second_literal_to_existing_file(tmp_path: Path) -> None:
    repo = GateRepository(tmp_path)
    repo.put("cfg.py", _literal_line("one"))
    base = repo.commit("base")
    repo.put("cfg.py", _literal_line("one") + _literal_line("two"))
    head = repo.commit("add second")

    res = repo.run_gate("diff", base, head)
    assert res.returncode == 1
    out = res.stdout.decode("utf-8")
    assert f'new-blocked\t{json.dumps("cfg.py")}\tliteral-assignment\t1' in out


def test_t14_3_history_add_then_remove_aws_key(tmp_path: Path) -> None:
    repo = GateRepository(tmp_path)
    base = repo.initial
    repo.put("leak.txt", f"key = '{AWS_CANARY}'\n")
    repo.commit("add key")
    repo.put("leak.txt", "key = ''\n")
    head = repo.commit("remove key")

    res = repo.run_gate("diff", base, head)
    assert res.returncode == 1
    out = res.stdout.decode("utf-8")
    assert f'history-blocked\t{json.dumps("leak.txt")}\taws-access-key\t1' in out


def test_t14_4_head_baseline_expansion_fails_closed(tmp_path: Path) -> None:
    repo = GateRepository(tmp_path)
    base = repo.initial
    repo.put(BASELINE_PATH, "added.sh\n")
    head = repo.commit("expand baseline")

    assert repo.run_gate("diff", base, head).returncode == 2
    assert repo.run_gate("full-tree", base, head).returncode == 2


def test_t14_5_full_tree_preexisting_literal_only_passes(tmp_path: Path) -> None:
    repo = GateRepository(tmp_path)
    repo.put("legacy.py", _literal_line("preexisting"))
    head = repo.commit("preexisting literal")

    res = repo.run_gate("full-tree", repo.initial, head)
    assert res.returncode == 0
    assert "PASS" in res.stdout.decode("utf-8")


def test_t14_6_full_tree_unbaselined_legacy_host_fails(tmp_path: Path) -> None:
    repo = GateRepository(tmp_path)
    repo.put("host.sh", f"HOST={LEGACY_HOST}\n")
    head = repo.commit("unbaselined host")

    res = repo.run_gate("full-tree", repo.initial, head)
    assert res.returncode == 1
    out = res.stdout.decode("utf-8")
    assert f'legacy-host\t{json.dumps("host.sh")}\tlegacy-host\t1' in out


def test_t14_7_full_tree_stale_baseline_entry_fails(tmp_path: Path) -> None:
    repo = GateRepository(tmp_path)
    repo.put(BASELINE_PATH, "host.sh\n")
    repo.put("host.sh", f"HOST={LEGACY_HOST}\n")
    base = repo.commit("base with host")
    repo.put("host.sh", "HOST=localhost\n")
    head = repo.commit("cleaned host but kept baseline")

    res = repo.run_gate("full-tree", base, head)
    assert res.returncode == 1
    out = res.stdout.decode("utf-8")
    assert f'stale-baseline\t{json.dumps("host.sh")}\tlegacy-host\t1' in out


def test_t14_8_base_missing_policy_exits_two(tmp_path: Path) -> None:
    repo = GateRepository(tmp_path, with_policy=False)
    base = repo.initial
    repo.put(POLICY_PATH, _policy_text())
    head = repo.commit("add policy in head")

    assert repo.run_gate("diff", base, head).returncode == 2
    assert repo.run_gate("full-tree", base, head).returncode == 2


def test_t14_9_h1_swap_in_place_fails(tmp_path: Path) -> None:
    repo = GateRepository(tmp_path)
    repo.put("cfg.py", _literal_line("old-value"))
    base = repo.commit("base")
    repo.put("cfg.py", _literal_line("new-secret-value"))
    head = repo.commit("swap in place")

    res = repo.run_gate("diff", base, head)
    assert res.returncode == 1
    out = res.stdout.decode("utf-8")
    assert f'new-blocked\t{json.dumps("cfg.py")}\tliteral-assignment\t1' in out


def test_t14_10_h1_pure_move_passes(tmp_path: Path) -> None:
    repo = GateRepository(tmp_path)
    repo.put("cfg.py", _literal_line("keep-me") + "alpha = 1\nbeta = 2\n")
    base = repo.commit("base")
    repo.put("cfg.py", "alpha = 1\nbeta = 2\n" + _literal_line("keep-me"))
    head = repo.commit("pure move")

    res = repo.run_gate("diff", base, head)
    assert res.returncode == 0


def test_t14_11_h1_rename_fails_closed_documented(tmp_path: Path) -> None:
    repo = GateRepository(tmp_path)
    repo.put("old.py", _literal_line("moved-file"))
    base = repo.commit("base")
    repo.remove("old.py")
    repo.put("new.py", _literal_line("moved-file"))
    head = repo.commit("rename")

    res = repo.run_gate("diff", base, head)
    assert res.returncode == 1
    out = res.stdout.decode("utf-8")
    assert f'new-blocked\t{json.dumps("new.py")}\tliteral-assignment\t1' in out


def test_t14_12_h1_merge_from_main_passes(tmp_path: Path) -> None:
    repo = GateRepository(tmp_path)
    m0 = repo.initial
    repo.git("checkout", "-b", "feature", m0)
    repo.put("feature.txt", "clean feature\n")
    f1 = repo.commit("feature commit")

    repo.git("checkout", "main")
    repo.put("main_legacy.py", _literal_line("from-main"))
    m1 = repo.commit("main advances")

    repo.git("checkout", "feature")
    repo.git("merge", "--no-ff", "-m", "merge main", m1)
    f2 = repo.git("rev-parse", "HEAD")
    assert f1 != f2

    res = repo.run_gate("diff", m1, f2)
    assert res.returncode == 0


def test_t14_13_h1_opaque_blob_unchanged_vs_modified(tmp_path: Path) -> None:
    repo = GateRepository(tmp_path)
    repo.put("asset.png", PNG_HEADER + b"\xff\xfe\x00\x01")
    base = repo.commit("base png")

    repo.put("clean.txt", "ok\n")
    head_same = repo.commit("other file")
    assert repo.run_gate("diff", base, head_same).returncode == 0

    repo.put("asset.png", PNG_HEADER + b"\xff\xfe\x00\x02")
    head_mod = repo.commit("modified png")
    res_mod = repo.run_gate("diff", base, head_mod)
    assert res_mod.returncode == 1
    assert (
        f'new-blocked\t{json.dumps("asset.png")}\topaque-asset\t1'
        in res_mod.stdout.decode("utf-8")
    )


def test_t14_14_m5_push_skips_history_but_enforces_endpoints(tmp_path: Path) -> None:
    repo = GateRepository(tmp_path)
    repo.put("cfg.py", _literal_line("existing"))
    base = repo.commit("base")

    repo.put("leak.txt", f"key = '{AWS_CANARY}'\n")
    repo.commit("add key")
    repo.put("leak.txt", "key = ''\n")
    head_hist = repo.commit("remove key")

    assert repo.run_gate("diff", base, head_hist, event="pull_request").returncode == 1
    assert repo.run_gate("diff", base, head_hist, event="push").returncode == 0

    repo.put("cfg.py", _literal_line("swapped"))
    head_swap = repo.commit("swap")
    assert repo.run_gate("diff", base, head_swap, event="push").returncode == 1


def test_t14_15_m6_json_dumps_escapes_control_chars_in_paths(tmp_path: Path) -> None:
    repo = GateRepository(tmp_path)
    weird_path = 'dir/a\tb"c.py'
    base = repo.initial
    repo.put(weird_path, _literal_line("weird"))
    head = repo.commit("weird path")

    res = repo.run_gate("diff", base, head)
    assert res.returncode == 1
    lines = [
        line
        for line in res.stdout.decode("utf-8").splitlines()
        if line.startswith("new-blocked\t")
    ]
    assert len(lines) == 1
    parts = lines[0].split("\t")
    assert len(parts) == 4
    assert parts[1] == json.dumps(weird_path, ensure_ascii=True)


def test_t14_16_top_level_exceptions_and_bad_args_exit_two(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gate = _load_gate()
    repo = GateRepository(tmp_path)

    bad_args = _run_gate(["diff", "--repo", str(repo.path)], gate_path=repo.gate_script)
    assert bad_args.returncode == 2

    bad_event = _run_gate(
        [
            "diff",
            "--repo",
            str(repo.path),
            "--base",
            repo.initial,
            "--head",
            repo.initial,
            "--event",
            "bogus",
        ],
        gate_path=repo.gate_script,
    )
    assert bad_event.returncode == 2

    bad_ref = repo.run_gate("diff", "nonexistent-ref", repo.initial)
    assert bad_ref.returncode == 2

    help_res = _run_gate(["--help"], gate_path=repo.gate_script)
    assert help_res.returncode == 0
    assert b"usage: ci_gate.py" in help_res.stdout

    short_help_res = _run_gate(["-h"], gate_path=repo.gate_script)
    assert short_help_res.returncode == 0

    dup_opt = _run_gate(
        [
            "diff",
            "--repo",
            str(repo.path),
            "--repo",
            str(repo.path),
            "--base",
            repo.initial,
            "--head",
            repo.initial,
        ],
        gate_path=repo.gate_script,
    )
    assert dup_opt.returncode == 2

    dash_opt = _run_gate(
        [
            "diff",
            "--repo",
            str(repo.path),
            "--base",
            "-flag",
            "--head",
            repo.initial,
        ],
        gate_path=repo.gate_script,
    )
    assert dash_opt.returncode == 2

    empty_opt = _run_gate(
        [
            "diff",
            "--repo",
            str(repo.path),
            "--base",
            "",
            "--head",
            repo.initial,
        ],
        gate_path=repo.gate_script,
    )
    assert empty_opt.returncode == 2

    sym_res = repo.run_gate("diff", "HEAD", "main")
    assert sym_res.returncode == 0

    nul_code = gate.main(
        [
            "diff",
            "--repo",
            str(repo.path),
            "--base",
            "a\x00b",
            "--head",
            repo.initial,
        ]
    )
    assert nul_code == 2
    capsys.readouterr()

    (repo.tools_dir / "scan_tracked_secrets.py").unlink()
    missing_scanner = repo.run_gate("diff", repo.initial, repo.initial)
    assert missing_scanner.returncode == 2

    def boom(*_args, **_kwargs):
        raise RuntimeError("sensitive internal detail")

    monkeypatch.setattr(gate, "_resolve_commit", boom)
    code = gate.main(
        [
            "diff",
            "--repo",
            str(repo.path),
            "--base",
            repo.initial,
            "--head",
            repo.initial,
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert "Traceback" not in captured.err
    assert "sensitive internal detail" not in captured.err


def test_t15_gate_output_contains_no_values(tmp_path: Path) -> None:
    repo = GateRepository(tmp_path)
    repo.put("cfg.py", _literal_line("base-val"))
    base = repo.commit("base")

    repo.put("cfg.py", _literal_line("base-val") + _literal_line("added-secret-xyz"))
    repo.put("host.sh", f"HOST={LEGACY_HOST}\n")
    repo.put("cred.txt", f"val = '{LEGACY_CRED}'\n")
    repo.put("aws.txt", f"key = '{AWS_CANARY}'\n")
    repo.put("key.pem", f"-----{KEY_MARKER}-----\n")
    head = repo.commit("all violations")

    for subcommand in ("diff", "full-tree"):
        res = repo.run_gate(subcommand, base, head)
        assert res.returncode == 1
        combined = res.stdout + res.stderr
        for needle in (
            LEGACY_CRED.encode(),
            LEGACY_HOST.encode(),
            AWS_CANARY.encode(),
            KEY_MARKER.encode(),
            b"s01-syn-added-secret-xyz",
        ):
            present = needle in combined
            assert not present, "gate output unexpectedly contained a synthetic literal"


def test_t14_17_h1_crlf_bom_trailing_newline_and_duplicate_line(tmp_path: Path) -> None:
    repo = GateRepository(tmp_path)
    repo.put("cfg.py", _literal_line("same-line") + "ok = 1\n")
    base = repo.commit("base")

    # Convert LF -> CRLF, add UTF-8 BOM, and add a trailing blank line: same digest -> 0.
    crlf_bom = b"\xef\xbb\xbf" + (_literal_line("same-line") + "ok = 1\n\n").replace(
        "\n", "\r\n"
    ).encode("utf-8")
    repo.put("cfg.py", crlf_bom)
    head_clean = repo.commit("crlf bom")
    assert repo.run_gate("diff", base, head_clean).returncode == 0

    # Duplicate the existing blocked line -> count 1 -> 2 -> exit 1.
    repo.put("cfg.py", _literal_line("same-line") * 2 + "ok = 1\n")
    head_dup = repo.commit("duplicate blocked line")
    res_dup = repo.run_gate("diff", base, head_dup)
    assert res_dup.returncode == 1
    assert (
        f'new-blocked\t{json.dumps("cfg.py")}\tliteral-assignment\t1'
        in res_dup.stdout.decode("utf-8")
    )


def test_t14_18_redacted_paths_e2e_diff_and_full_tree(tmp_path: Path) -> None:
    repo = GateRepository(tmp_path)
    sens_txt = "dir/" + "pass" + "word=1.py"
    sens_png1 = "dir/" + "pass" + "word=1.png"
    sens_png2 = "dir/" + "pass" + "word=2.png"
    repo.put(sens_txt, _literal_line("sens-base"))
    repo.put(sens_png1, PNG_HEADER + b"\xff\xfe\x01")
    repo.put(sens_png2, PNG_HEADER + b"\xff\xfe\x02")
    base = repo.commit("base sensitive")

    # Clean edit to an unrelated file must pass even when base & head both carry
    # redacted paths (verifies _group_non_redacted_lines skips redacted blobs).
    repo.put("clean.txt", "ok\n")
    head_unrelated = repo.commit("unrelated")
    assert repo.run_gate("diff", base, head_unrelated).returncode == 0
    assert repo.run_gate("full-tree", base, head_unrelated).returncode == 0

    # Touching a sensitive-named file in diff fails closed on pull_request and
    # leaks zero filename bytes.
    repo.put(sens_txt, _literal_line("sens-base") + "note = 'ok'\n")
    head_touched = repo.commit("touched sensitive")
    res_pr = repo.run_gate("diff", base, head_touched, event="pull_request")
    assert res_pr.returncode == 1
    out_pr = res_pr.stdout.decode("utf-8")
    assert 'history-blocked\t"[redacted-path]"' in out_pr
    assert ("pass" + "word=") not in out_pr

    # Adding another blocked row under sensitive path fails on both push and PR.
    repo.put(sens_txt, _literal_line("sens-base") + _literal_line("sens-extra"))
    head_added = repo.commit("added in sensitive")
    for event_name in ("push", "pull_request"):
        res_added = repo.run_gate("diff", base, head_added, event=event_name)
        assert res_added.returncode == 1
        assert (
            'new-blocked\t"[redacted-path]"\tliteral-assignment\t1'
            in res_added.stdout.decode("utf-8")
        )

    # E2E full-tree wiring for sensitive-named baselined legacy-host carrier.
    sens_host = "dir/" + "pass" + "word=host.sh"
    repo.put(BASELINE_PATH, f"{sens_host}\n")
    repo.put(sens_host, f"HOST={LEGACY_HOST}\n")
    base_sens_host = repo.commit("base sensitive baselined host")
    assert repo.run_gate("full-tree", base_sens_host, base_sens_host).returncode == 0

    repo.put(sens_host, "HOST=localhost\n")
    head_stale_sens = repo.commit("cleaned sensitive host left in baseline")
    res_stale = repo.run_gate("full-tree", base_sens_host, head_stale_sens)
    assert res_stale.returncode == 1
    out_stale = res_stale.stdout.decode("utf-8")
    assert 'stale-baseline\t"[redacted-path]"\tlegacy-host\t1' in out_stale
    assert sens_host not in out_stale
    assert sens_host not in res_stale.stderr.decode("utf-8")


def test_t14_19_full_tree_zero_tolerance_and_baseline_edges(tmp_path: Path) -> None:
    repo = GateRepository(tmp_path)
    repo.put(BASELINE_PATH, "host.sh\n")
    repo.put("host.sh", f"HOST={LEGACY_HOST}\n")
    base = repo.commit("base with baselined host")

    # Clean shrink: clean host.sh AND remove baseline entry -> exit 0.
    repo.put("host.sh", "HOST=localhost\n")
    repo.put(BASELINE_PATH, "# shrunk\n")
    head_shrunk = repo.commit("clean shrink")
    assert repo.run_gate("full-tree", base, head_shrunk).returncode == 0

    # Missing baseline at head -> treated as empty -> exit 0.
    repo.remove(BASELINE_PATH)
    head_no_baseline = repo.commit("remove baseline")
    assert repo.run_gate("full-tree", base, head_no_baseline).returncode == 0

    # Independent zero-tolerance rules without any legacy-host present.
    repo.put("cred.txt", f"v = '{LEGACY_CRED}'\n")
    repo.put("aws.txt", f"k = '{AWS_CANARY}'\n")
    repo.put("k.pem", f"-----{KEY_MARKER}-----\n")
    head_zt = repo.commit("zero tolerance")
    res_zt = repo.run_gate("full-tree", base, head_zt)
    assert res_zt.returncode == 1
    out_zt = res_zt.stdout.decode("utf-8")
    assert 'zero-tolerance\t"cred.txt"\tlegacy-password\t1' in out_zt
    assert 'zero-tolerance\t"aws.txt"\taws-access-key\t1' in out_zt
    assert 'zero-tolerance\t"k.pem"\tprivate-key\t1' in out_zt

    # Symlink at baseline path in head -> exit 2.
    repo.remove("cred.txt")
    repo.remove("aws.txt")
    repo.remove("k.pem")
    os.symlink("README.md", repo.path / BASELINE_PATH)
    head_sym = repo.commit("symlink baseline")
    assert repo.run_gate("full-tree", base, head_sym).returncode == 2

    # Directory at baseline path in head -> exit 2.
    (repo.path / BASELINE_PATH).unlink()
    repo.put(f"{BASELINE_PATH}/nested.txt", "x\n")
    head_dir = repo.commit("dir baseline")
    assert repo.run_gate("full-tree", base, head_dir).returncode == 2
