"""V2 section 6 P06-H offline & behavioral contract tests for hosted backend CI workflows."""

from __future__ import annotations

from collections import Counter
import hashlib
import importlib.util
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"
AGGREGATOR = WORKFLOWS / "ci-required-gate.yml"
SERVICE_GATES = WORKFLOWS / "service-quality-gates.yml"
CONTROL_PLANE = WORKFLOWS / "control-plane-hardening-tests.yml"
DETECTOR = ROOT / "tools/ci/detect_changed_suites.py"
RUNNER = ROOT / "tools/dev/qualify_disposable_databases.py"
SCANNER = ROOT / "tools/security/scan_tracked_secrets.py"
HYGIENE_TEST = ROOT / "tests/planning/test_repo_hygiene_manifest.py"
CODING_LOG = (
    ROOT / "coding-logs/2026-12-31-22-30-00 Coding Log (p06-h-service-quality-gates).md"
)

TIMESCALE_PINNED_DIGEST = (
    "timescale/timescaledb-ha@sha256:"
    "3a447f43528da6f6126d303041a28e2fd438b0f82c0c08053a259cfa9ea9c1b9"
)
MSSQL_PINNED_DIGEST = (
    "mcr.microsoft.com/mssql/server@sha256:"
    "aa8b3d8c1fcfbc2613c30c9f47df4cdb83cca7d1af3793809be23d9268dc8aff"
)


def _load_yaml(path: Path) -> dict[str, Any]:
    assert path.is_file(), f"missing workflow file: {path.relative_to(ROOT)}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _workflow_on(data: dict[str, Any]) -> dict[str, Any]:
    on_section = data.get("on", data.get(True))
    assert isinstance(on_section, dict), "workflow must define an `on:` mapping"
    return on_section


def _load_module(name: str, path: Path) -> Any:
    assert path.is_file(), f"missing module: {path.relative_to(ROOT)}"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop(name, None)
    return mod


def _clean_git_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | {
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


def _all_run_blocks(workflow: dict[str, Any]) -> list[tuple[str, str, str]]:
    blocks: list[tuple[str, str, str]] = []
    for job_name, job in workflow.get("jobs", {}).items():
        if not isinstance(job, dict):
            continue
        for idx, step in enumerate(job.get("steps", [])):
            if isinstance(step, dict) and isinstance(step.get("run"), str):
                blocks.append((job_name, str(step.get("name", f"step-{idx}")), step["run"]))
    return blocks


def _find_step(job: dict[str, Any], name_substring: str) -> dict[str, Any]:
    for step in job.get("steps", []):
        if isinstance(step, dict) and name_substring in str(step.get("name", "")):
            return step
    raise AssertionError(f"missing step containing {name_substring!r}")


def _extract_heredoc(script: str, marker: str) -> str:
    pattern = re.compile(
        rf"<<'{re.escape(marker)}'\n(?P<body>.*?)\n[ \t]*{re.escape(marker)}(?:\n|\Z)",
        re.DOTALL,
    )
    match = pattern.search(script)
    assert match is not None, f"missing heredoc <<'{marker}'"
    return textwrap.dedent(match.group("body"))


def _eval_gh_job_if(
    expr: str,
    *,
    event_name: str,
    dispatch_result: str,
    run_service_gates: bool | None = None,
    run_planning_gates: bool | None = None,
    cancelled: bool = False,
) -> bool:
    """Evaluate a GitHub Actions job `if:` expression using exact GHA semantics.

    Note: inside a reusable workflow called via `workflow_call` from a PR workflow,
    GitHub Actions sets `github.event_name` to `'pull_request'`, NEVER `'workflow_call'`.
    """
    normalized = " ".join(expr.split())
    py_expr = normalized
    replacements = (
        ("always()", "True"),
        ("!cancelled()", str(not cancelled)),
        ("github.event_name", repr(event_name)),
        ("needs.validate-dispatch-base.result", repr(dispatch_result)),
        (
            "inputs.run_service_gates",
            repr(bool(run_service_gates)) if run_service_gates is not None else "False",
        ),
        (
            "inputs.run_planning_gates",
            repr(bool(run_planning_gates)) if run_planning_gates is not None else "False",
        ),
        ("&&", " and "),
        ("||", " or "),
    )
    for src, dst in replacements:
        py_expr = py_expr.replace(src, dst)
    assert not re.search(r"\b(github|needs|inputs|steps|runner)\b", py_expr), (
        f"unrecognized GHA expression token in {py_expr!r}"
    )
    return bool(eval(py_expr, {"__builtins__": {}}, {}))


def _normalize_shell_script(script: str) -> str:
    """Single-pass POSIX shell normalizer: strip comments, consume quoted heredocs, join genuine continuations.

    Maintains quote state across physical lines so multiline quoted strings cannot spoof heredocs,
    ignores trailing backslashes inside `#` comments (matching Bash execution semantics), joins only
    genuine executable/double-quoted continuations, and fails closed on unquoted heredocs (whose
    bodies allow executable `$()` / backtick expansion) or unterminated quotes/heredocs.
    """
    text = script.replace("\r\n", "\n")
    out: list[str] = []
    pending_heredocs: list[tuple[str, bool, bool]] = []
    in_single = False
    in_double = False
    i = 0
    n = len(text)

    def _consume_heredoc_bodies(pos: int) -> int:
        for delim, strip_tabs, quoted_delim in pending_heredocs:
            assert quoted_delim, (
                f"unquoted heredoc <<{delim} allows shell expansion in body (fail-closed)"
            )
            found = False
            while pos < n:
                nl = text.find("\n", pos)
                if nl == -1:
                    body_line = text[pos:n]
                    pos = n
                else:
                    body_line = text[pos:nl]
                    pos = nl + 1
                candidate = body_line.lstrip("\t") if strip_tabs else body_line
                if candidate == delim:
                    found = True
                    break
            assert found, f"unterminated heredoc {delim!r}"
        pending_heredocs.clear()
        return pos

    while i < n:
        ch = text[i]
        if in_single:
            out.append(ch)
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == "\\" and i + 1 < n:
                if text[i + 1] == "\n":
                    i += 2
                    continue
                out.append(ch)
                out.append(text[i + 1])
                i += 2
                continue
            out.append(ch)
            if ch == '"':
                in_double = False
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            if text[i + 1] == "\n":
                i += 2
                continue
            out.append(ch)
            out.append(text[i + 1])
            i += 2
            continue
        if ch == "'":
            in_single = True
            out.append(ch)
            i += 1
            continue
        if ch == '"':
            in_double = True
            out.append(ch)
            i += 1
            continue
        if ch == "#" and (not out or out[-1] in (" ", "\t", "\n", ";", "&", "|", "(", ")")):
            # Shell comments run to the next literal newline; a trailing `\` inside a comment
            # is NOT a line continuation in Bash and must never absorb the next executable line.
            nl = text.find("\n", i)
            i = n if nl == -1 else nl
            continue
        if ch == "<" and i + 1 < n and text[i + 1] == "<":
            if i + 2 < n and text[i + 2] == "<":
                out.append("<<<")
                i += 3
                continue
            j = i + 2
            strip_tabs = False
            if j < n and text[j] == "-":
                strip_tabs = True
                j += 1
            while j < n and text[j] in (" ", "\t"):
                j += 1
            word: list[str] = []
            quoted_delim = False
            w_single = False
            w_double = False
            while j < n:
                wch = text[j]
                if w_single:
                    if wch == "'":
                        w_single = False
                    else:
                        word.append(wch)
                    j += 1
                    continue
                if w_double:
                    if wch == "\\" and j + 1 < n and text[j + 1] in ('"', "\\", "$", "`"):
                        word.append(text[j + 1])
                        j += 2
                        continue
                    if wch == '"':
                        w_double = False
                    else:
                        word.append(wch)
                    j += 1
                    continue
                if wch in (" ", "\t", "\n", ";", "&", "|", "<", ">", "(", ")", "#"):
                    break
                if wch == "\\" and j + 1 < n and text[j + 1] != "\n":
                    quoted_delim = True
                    word.append(text[j + 1])
                    j += 2
                    continue
                if wch == "'":
                    quoted_delim = True
                    w_single = True
                    j += 1
                    continue
                if wch == '"':
                    quoted_delim = True
                    w_double = True
                    j += 1
                    continue
                word.append(wch)
                j += 1
            assert not w_single and not w_double, "unterminated quote in heredoc delimiter"
            assert word, "missing heredoc delimiter"
            pending_heredocs.append(("".join(word), strip_tabs, quoted_delim))
            out.append(text[i:j])
            i = j
            continue
        if ch == "\n":
            out.append("\n")
            i += 1
            if pending_heredocs:
                i = _consume_heredoc_bodies(i)
            continue
        out.append(ch)
        i += 1

    assert not in_single and not in_double, "unterminated quote in shell script"
    assert not pending_heredocs, f"unterminated heredoc(s): {pending_heredocs!r}"
    return "".join(out)


def _iter_shell_simple_commands(script: str) -> list[str]:
    """Split a shell script into individual simple commands across newlines, ;, &&, ||, |, and &."""
    logical = _normalize_shell_script(script)
    commands: list[str] = []
    buf: list[str] = []
    in_single = False
    in_double = False
    i = 0
    n = len(logical)

    def _flush() -> None:
        raw = "".join(buf).strip()
        buf.clear()
        if not raw:
            return
        while True:
            stripped = re.sub(r"^(?:(?:if|then|elif|else|do)\b|!|\()\s*", "", raw)
            if stripped == raw:
                break
            raw = stripped
        raw = raw.rstrip(")").strip()
        if raw:
            commands.append(raw)

    while i < n:
        ch = logical[i]
        nxt = logical[i + 1] if i + 1 < n else ""
        if in_single:
            buf.append(ch)
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == "\\" and i + 1 < n:
                buf.append(ch)
                buf.append(nxt)
                i += 2
                continue
            buf.append(ch)
            if ch == '"':
                in_double = False
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            buf.append(ch)
            buf.append(nxt)
            i += 2
            continue
        if ch == "'":
            in_single = True
            buf.append(ch)
            i += 1
            continue
        if ch == '"':
            in_double = True
            buf.append(ch)
            i += 1
            continue
        if ch == "#" and (not buf or buf[-1] in (" ", "\t", "\n")):
            nl = logical.find("\n", i)
            i = n if nl == -1 else nl
            continue
        if ch in ("\n", ";"):
            _flush()
            i += 1
            continue
        if (ch == "&" and nxt == "&") or (ch == "|" and nxt == "|"):
            _flush()
            i += 2
            continue
        if ch == "|":
            _flush()
            i += 1
            continue
        if ch == "&" and (i == 0 or logical[i - 1] not in (">", "<")):
            _flush()
            i += 1
            continue
        buf.append(ch)
        i += 1
    _flush()
    return commands


def _split_shell_words_with_expansion(command: str, env_map: dict[str, Any]) -> list[str]:
    """Tokenize a shell simple command with POSIX single/double quote variable expansion semantics."""
    words: list[str] = []
    cur: list[str] = []
    has_word = False
    in_single = False
    in_double = False
    i = 0
    n = len(command)

    def _read_var(pos: int) -> tuple[str, int]:
        if pos + 1 < n and command[pos + 1] == "{":
            close = command.find("}", pos + 2)
            if close != -1:
                var_name = command[pos + 2 : close]
                if var_name in env_map:
                    return str(env_map[var_name]), close + 1
                return command[pos : close + 1], close + 1
        m = re.match(r"\$([A-Za-z_][A-Za-z0-9_]*)", command[pos:])
        if m is not None:
            var_name = m.group(1)
            if var_name in env_map:
                return str(env_map[var_name]), pos + m.end()
            return m.group(0), pos + m.end()
        return "$", pos + 1

    while i < n:
        ch = command[i]
        if in_single:
            if ch == "'":
                in_single = False
            else:
                cur.append(ch)
            i += 1
            continue
        if in_double:
            if ch == '"':
                in_double = False
                i += 1
                continue
            if ch == "\\" and i + 1 < n and command[i + 1] in ('"', "\\", "$", "`"):
                cur.append(command[i + 1])
                i += 2
                continue
            if ch == "$":
                expanded, i = _read_var(i)
                cur.append(expanded)
                continue
            cur.append(ch)
            i += 1
            continue
        if ch in (" ", "\t"):
            if has_word:
                words.append("".join(cur))
                cur.clear()
                has_word = False
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            cur.append(command[i + 1])
            has_word = True
            i += 2
            continue
        if ch == "'":
            in_single = True
            has_word = True
            i += 1
            continue
        if ch == '"':
            in_double = True
            has_word = True
            i += 1
            continue
        if ch == "$":
            expanded, i = _read_var(i)
            cur.append(expanded)
            has_word = True
            continue
        cur.append(ch)
        has_word = True
        i += 1

    assert not in_single and not in_double, f"unterminated quote in shell command: {command!r}"
    if has_word:
        words.append("".join(cur))
    return words


def _split_shell_raw_tokens(command: str) -> list[str]:
    """Split a shell simple command into raw words preserving quotes."""
    words: list[str] = []
    cur: list[str] = []
    in_single = False
    in_double = False
    i = 0
    n = len(command)
    while i < n:
        ch = command[i]
        if in_single:
            cur.append(ch)
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == "\\" and i + 1 < n:
                cur.append(ch)
                cur.append(command[i + 1])
                i += 2
                continue
            cur.append(ch)
            if ch == '"':
                in_double = False
            i += 1
            continue
        if ch in (" ", "\t"):
            if cur:
                words.append("".join(cur))
                cur.clear()
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            cur.append(ch)
            cur.append(command[i + 1])
            i += 2
            continue
        if ch == "'":
            in_single = True
        elif ch == '"':
            in_double = True
        cur.append(ch)
        i += 1
    assert not in_single and not in_double, f"unterminated quote in shell command: {command!r}"
    if cur:
        words.append("".join(cur))
    return words


def _extract_python_heredoc_args(script: str, marker: str = "PY") -> list[str]:
    logical = _normalize_shell_script(script)
    pattern = re.compile(
        rf"(?m)^[ \t]*python3\s+-(?P<args>[^\n]*?)<<'{re.escape(marker)}'"
    )
    matches = list(pattern.finditer(logical))
    assert len(matches) == 1, f"expected 1 python3 - ... <<'{marker}' invocation, got {len(matches)}"
    return shlex.split(matches[0].group("args"))


def _validate_docker_run_bindings(
    all_scripts: list[str],
    env_map: dict[str, Any],
    *,
    job_name: str,
    expected_container: str,
    expected_owner_key: str,
    expected_owner_value: str,
    expected_port_binding: str,
) -> None:
    docker_run_occurrences = 0
    docker_run_cmds: list[list[str]] = []
    docker_ref_re = re.compile(r"(?i)\bdocker\b|DOCKER_BIN")
    redir_tok_re = re.compile(r"^(?:\d*[<>]+.*|\d*>&\d*)$")
    for script in all_scripts:
        executable_text = _normalize_shell_script(script)
        docker_run_occurrences += len(re.findall(r"\bdocker(?:\s+container)?\s+run\b", executable_text))
        for cmd in _iter_shell_simple_commands(script):
            if not docker_ref_re.search(cmd):
                continue
            raw_tokens = _split_shell_raw_tokens(cmd)
            assert raw_tokens, f"{job_name} empty docker-referencing command"
            if len(raw_tokens) == 1 and raw_tokens[0] == 'DOCKER_BIN="$(command -v docker)"':
                continue
            if (
                len(raw_tokens) >= 3
                and raw_tokens[0] == "python3"
                and raw_tokens[1] == "-"
                and raw_tokens[-1] == "<<'PY'"
                and "$(" not in cmd
                and "`" not in cmd
            ):
                continue
            assert "$(" not in cmd and "`" not in cmd, (
                f"{job_name} docker command must not embed command substitution: {cmd!r}"
            )
            words = _split_shell_words_with_expansion(cmd, env_map)
            idx = 0
            while idx < len(words) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[idx]):
                idx += 1
            assert idx + 1 < len(words) and words[idx] == "docker", (
                f"{job_name} contains unallowlisted docker reference (fail-closed): {cmd!r}"
            )
            subcmd = words[idx + 1]
            if subcmd == "run":
                docker_run_cmds.append(words[idx:])
                continue
            if subcmd == "pull":
                continue
            if subcmd == "network" and idx + 2 < len(words) and words[idx + 2] in ("create", "rm"):
                continue
            if subcmd == "rm" and all(
                not t.startswith("--") or t == "--force"
                for t in words[idx + 2 :]
                if not redir_tok_re.match(t)
            ):
                continue
            raise AssertionError(
                f"{job_name} contains unallowlisted docker subcommand (fail-closed): {cmd!r}"
            )

    assert docker_run_occurrences == 1, (
        f"{job_name} must contain exactly one non-comment docker run occurrence across all steps "
        f"(catches wrappers and command substitution), got {docker_run_occurrences}"
    )
    assert len(docker_run_cmds) == 1, (
        f"{job_name} must contain exactly one direct docker run command across all steps, "
        f"got {len(docker_run_cmds)}"
    )
    tokens = docker_run_cmds[0]
    ports: list[str] = []
    labels: list[str] = []
    names: list[str] = []
    i = 2  # skip "docker", "run"
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("-p", "--publish") and i + 1 < len(tokens):
            ports.append(tokens[i + 1])
            i += 2
            continue
        if tok.startswith("--publish="):
            ports.append(tok.split("=", 1)[1])
            i += 1
            continue
        if tok.startswith("-p") and len(tok) > 2:
            ports.append(tok[2:])
            i += 1
            continue
        if tok in ("--label", "-l") and i + 1 < len(tokens):
            labels.append(tokens[i + 1])
            i += 2
            continue
        if tok.startswith("--label="):
            labels.append(tok.split("=", 1)[1])
            i += 1
            continue
        if tok == "--name" and i + 1 < len(tokens):
            names.append(tokens[i + 1])
            i += 2
            continue
        if tok.startswith("--name="):
            names.append(tok.split("=", 1)[1])
            i += 1
            continue
        if tok in ("--network", "--net") and i + 1 < len(tokens):
            assert tokens[i + 1] != "host", f"{job_name} uses host network"
            i += 2
            continue
        if tok in ("--network=host", "--net=host"):
            raise AssertionError(f"{job_name} uses host network")
        i += 1

    assert names == [expected_container], (
        f"{job_name} docker --name {names!r} does not match profile {expected_container!r}"
    )
    assert ports == [expected_port_binding], (
        f"{job_name} docker published ports {ports!r} do not match profile {expected_port_binding!r}"
    )
    owner_prefix = f"{expected_owner_key}="
    owner_labels = [lbl for lbl in labels if lbl.startswith(owner_prefix)]
    expected_label = f"{expected_owner_key}={expected_owner_value}"
    assert owner_labels == [expected_label], (
        f"{job_name} docker ownership labels {owner_labels!r} do not match profile {expected_label!r}"
    )


def _validate_pm2_lab_home_expr(raw_rhs: str, context: str) -> str:
    """Validate a PM2_LAB_HOME shell RHS is double/unquoted directly under RUNNER_TEMP with no traversal."""
    assert not (raw_rhs.startswith("'") and raw_rhs.endswith("'")), (
        f"{context}: PM2_LAB_HOME must not be single-quoted (blocks RUNNER_TEMP expansion): {raw_rhs!r}"
    )
    unquoted = raw_rhs[1:-1] if (raw_rhs.startswith('"') and raw_rhs.endswith('"')) else raw_rhs
    m = re.fullmatch(r"\$\{?RUNNER_TEMP\}?/(?P<leaf>[A-Za-z0-9][A-Za-z0-9._-]*)", unquoted)
    assert m is not None, (
        f"{context}: PM2_LAB_HOME must live directly under RUNNER_TEMP (outside repo and ~/.pm2), "
        f"got {raw_rhs!r}"
    )
    leaf = m.group("leaf")
    assert ".." not in leaf, f"{context}: PM2_LAB_HOME must not contain path traversal '..': {raw_rhs!r}"
    return unquoted


def _is_valid_pm2_home_rhs(raw_rhs: str) -> bool:
    """Return True iff raw_rhs expands strictly to $PM2_LAB_HOME (never single-quoted or redirected)."""
    return raw_rhs in ('"$PM2_LAB_HOME"', '"${PM2_LAB_HOME}"', "$PM2_LAB_HOME", "${PM2_LAB_HOME}")


def _validate_bootstrap_destinations(
    ts_run_script: str,
    ts_teardown_script: str,
    ts_other_scripts: list[str],
    ts_env: dict[str, Any],
    mssql_run_script: str,
    mssql_other_scripts: list[str],
    mssql_env: dict[str, Any],
    ts_profile: dict[str, Any],
    mssql_profile: dict[str, Any],
    p06l: Any,
) -> None:
    """Validate Docker bindings, PM2 isolation, client bootstrap commands, DSNs, and profiles across all steps."""
    ts_all_scripts = [ts_run_script, ts_teardown_script, *ts_other_scripts]
    mssql_all_scripts = [mssql_run_script, *mssql_other_scripts]

    ts_targets = ts_profile["targets"]
    ts_sensor = ts_targets["sensor"]
    ts_host = str(ts_sensor["host"])
    ts_port = int(ts_sensor["port"])
    ts_container_port = str(ts_sensor["container_port"]).split("/", 1)[0]
    for role in ("sensor", "sensor_db", "config_db"):
        t = ts_targets[role]
        assert t["host"] == ts_host == "127.0.0.1"
        assert int(t["port"]) == ts_port == 15439
        assert str(t["container_port"]) == "5432/tcp"
        assert t["container_name"] == ts_sensor["container_name"]
        assert t["owner_label_key"] == ts_sensor["owner_label_key"] == "munbon.lab.owner"

    mssql_target = mssql_profile["targets"]["mssql"]
    mssql_host = str(mssql_target["host"])
    mssql_port = int(mssql_target["port"])
    mssql_container_port = str(mssql_target["container_port"]).split("/", 1)[0]
    assert mssql_host == "127.0.0.1"
    assert mssql_port == 14330
    assert str(mssql_target["container_port"]) == "1433/tcp"

    # 1. Exact Docker ownership-label, container-name, and published-port bindings across ALL steps.
    _validate_docker_run_bindings(
        ts_all_scripts,
        ts_env,
        job_name="timescaledb",
        expected_container=str(ts_sensor["container_name"]),
        expected_owner_key=str(ts_sensor["owner_label_key"]),
        expected_owner_value=str(ts_profile["owner_marker"]),
        expected_port_binding=f"{ts_host}:{ts_port}:{ts_container_port}",
    )
    _validate_docker_run_bindings(
        mssql_all_scripts,
        mssql_env,
        job_name="mssql",
        expected_container=str(mssql_target["container_name"]),
        expected_owner_key=str(mssql_target["owner_label_key"]),
        expected_owner_value=str(mssql_profile["owner_marker"]),
        expected_port_binding=f"{mssql_host}:{mssql_port}:{mssql_container_port}",
    )

    # 2. TimescaleDB: fail closed on ANY non-comment psql/PSQL_BIN reference across ALL steps
    #    (every executable psql command must pass loopback host/port/no-URI validation; non-executing
    #    references must match the exact allowlist) and on any unallowlisted heredoc consumer.
    for script in ts_all_scripts:
        for cmd in _iter_shell_simple_commands(script):
            if "<<" in cmd and "<<<" not in cmd:
                raw_h = _split_shell_raw_tokens(cmd)
                h_idx = 0
                while h_idx < len(raw_h) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", raw_h[h_idx]):
                    h_idx += 1
                h_exec = raw_h[h_idx].strip("\"'") if h_idx < len(raw_h) else ""
                assert (
                    (h_exec == "python3" and raw_h[-1] == "<<'PY'")
                    or h_exec in ("psql", "$PSQL_BIN", "${PSQL_BIN}")
                    or h_exec.endswith("/psql")
                ), f"timescaledb job contains unallowlisted heredoc consumer (fail-closed): {cmd!r}"
    for script in mssql_all_scripts:
        for cmd in _iter_shell_simple_commands(script):
            if "<<" in cmd and "<<<" not in cmd:
                raw_h = _split_shell_raw_tokens(cmd)
                h_idx = 0
                while h_idx < len(raw_h) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", raw_h[h_idx]):
                    h_idx += 1
                h_exec = raw_h[h_idx].strip("\"'") if h_idx < len(raw_h) else ""
                assert (h_exec == "python3" and raw_h[-1] == "<<'PY'") or (
                    h_exec == "node" and raw_h[-1] == "<<'NODE'"
                ), f"mssql job contains unallowlisted heredoc consumer (fail-closed): {cmd!r}"
    assert "PGHOST" not in ts_env and "PGPORT" not in ts_env, (
        "timescaledb job env must not set PGHOST or PGPORT"
    )
    for script in ts_all_scripts:
        executable_text = _normalize_shell_script(script)
        assert "PGHOST" not in executable_text and "PGPORT" not in executable_text, (
            "timescaledb job steps must not set PGHOST or PGPORT"
        )
    redir_tok_re = re.compile(r"^(?:\d*[<>]+.*|\d*>&\d*)$")
    psql_ref_re = re.compile(r"(?i)\bpsql\b|PSQL_BIN")
    psql_count = 0
    for script in ts_all_scripts:
        for cmd in _iter_shell_simple_commands(script):
            if not psql_ref_re.search(cmd):
                continue
            raw_tokens = _split_shell_raw_tokens(cmd)
            assert raw_tokens, f"empty psql-referencing command: {cmd!r}"
            # Allowlist exact non-executing psql/PSQL_BIN references.
            if (
                len(raw_tokens) >= 3
                and raw_tokens[:3] == ["command", "-v", "psql"]
                and all(redir_tok_re.match(tok) for tok in raw_tokens[3:])
            ):
                continue
            if len(raw_tokens) == 1 and raw_tokens[0] == 'PSQL_BIN="$(command -v psql)"':
                continue
            if (
                len(raw_tokens) == 3
                and raw_tokens[0] == "echo"
                and raw_tokens[1].startswith('"BLOCKED:')
                and raw_tokens[2] == ">&2"
                and "$(" not in cmd
                and "`" not in cmd
            ):
                continue
            if (
                len(raw_tokens) >= 3
                and raw_tokens[0] == "python3"
                and raw_tokens[1] == "-"
                and raw_tokens[-1] == "<<'PY'"
                and "$(" not in cmd
                and "`" not in cmd
            ):
                continue

            # Every remaining psql reference MUST be a direct executable psql invocation with no nested
            # command substitution, validated strictly for loopback host/port and zero raw URIs.
            assert "$(" not in cmd and "`" not in cmd, (
                f"timescaledb psql command must not embed command substitution: {cmd!r}"
            )
            idx = 0
            while idx < len(raw_tokens) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", raw_tokens[idx]):
                idx += 1
            assert idx < len(raw_tokens), f"unvalidated psql assignment-only command: {cmd!r}"
            exec_tok = raw_tokens[idx].strip("\"'")
            assert exec_tok in ("psql", "$PSQL_BIN", "${PSQL_BIN}") or exec_tok.endswith("/psql"), (
                f"unallowlisted non-direct psql reference in timescaledb job: {cmd!r}"
            )
            psql_count += 1
            tokens = _split_shell_words_with_expansion(cmd, ts_env)
            hosts: list[str] = []
            ports: list[str] = []
            t_idx = idx + 1
            while t_idx < len(tokens):
                tok = tokens[t_idx]
                if tok in ("-h", "--host") and t_idx + 1 < len(tokens):
                    hosts.append(tokens[t_idx + 1])
                    t_idx += 2
                    continue
                if tok.startswith("--host="):
                    hosts.append(tok.split("=", 1)[1])
                    t_idx += 1
                    continue
                if tok.startswith("-h") and len(tok) > 2:
                    hosts.append(tok[2:])
                    t_idx += 1
                    continue
                if tok in ("-p", "--port") and t_idx + 1 < len(tokens):
                    ports.append(tokens[t_idx + 1])
                    t_idx += 2
                    continue
                if tok.startswith("--port="):
                    ports.append(tok.split("=", 1)[1])
                    t_idx += 1
                    continue
                if tok.startswith("-p") and len(tok) > 2:
                    ports.append(tok[2:])
                    t_idx += 1
                    continue
                assert not re.match(r"postgres(?:ql)?://", tok), (
                    f"psql must not pass raw URI overriding loopback host/port: {cmd!r}"
                )
                t_idx += 1
            assert hosts and all(h == ts_host for h in hosts), (
                f"every psql -h/--host token must be loopback {ts_host!r}, got {hosts!r} in {cmd!r}"
            )
            assert ports and all(p == str(ts_port) for p in ports), (
                f"every psql -p/--port token must be {ts_port!r}, got {ports!r} in {cmd!r}"
            )
    assert psql_count >= 5, f"expected >=5 psql bootstrap invocations, got {psql_count}"

    # Ensure MSSQL job steps contain zero non-comment psql/PSQL_BIN references.
    for script in mssql_all_scripts:
        for cmd in _iter_shell_simple_commands(script):
            assert not psql_ref_re.search(cmd), f"unexpected psql reference in mssql job: {cmd!r}"

    # 3. TimescaleDB PM2 isolation across ALL steps (strict fail-closed allowlist):
    #    Every non-comment, heredoc-stripped simple command referencing PM2_BIN, PM2_HOME,
    #    PM2_LAB_HOME, or \bpm2\b MUST match one of the exact isolated allowlisted forms.
    #    Any wrapper (env ...), quoted export, wrong adjacent --name, or unallowlisted reference
    #    fails closed immediately.
    assert "PM2_HOME" not in ts_env and "PM2_LAB_HOME" not in ts_env, (
        "timescaledb job env must not set PM2_HOME or PM2_LAB_HOME"
    )
    for script in ts_all_scripts:
        assert "$HOME/.pm2" not in script and "~/.pm2" not in script, (
            "timescaledb job steps must not reference operator ~/.pm2"
        )

    pm2_ref_re = re.compile(r"(?i)\bpm2\b|PM2_BIN|PM2_HOME|PM2_LAB_HOME")
    allowed_pm2_bin_rhs = {
        '"${GITHUB_WORKSPACE}/services/sensor-data/node_modules/.bin/pm2"',
        '"$GITHUB_WORKSPACE/services/sensor-data/node_modules/.bin/pm2"',
    }
    pm2_lab_assigns_by_step: list[tuple[str, list[str]]] = []
    pm2_start_seen = False
    pm2_kill_seen = False
    pm2_target = str(ts_sensor["pm2_target"])

    labeled_ts_scripts: list[tuple[str, str]] = [
        ("run", ts_run_script),
        ("teardown", ts_teardown_script),
        *((f"other-{i}", s) for i, s in enumerate(ts_other_scripts)),
    ]
    for step_label, script in labeled_ts_scripts:
        step_pm2_lab_vals: list[str] = []
        for cmd in _iter_shell_simple_commands(script):
            if not pm2_ref_re.search(cmd):
                continue
            assert "$(" not in cmd and "`" not in cmd, (
                f"{step_label} step PM2 command must not embed command substitution: {cmd!r}"
            )
            raw_tokens = _split_shell_raw_tokens(cmd)
            assert raw_tokens, f"{step_label} step empty PM2 command"

            # Form 1: Pure PM2_LAB_HOME=<rhs> assignment (run & teardown steps only).
            if len(raw_tokens) == 1 and raw_tokens[0].startswith("PM2_LAB_HOME="):
                assert step_label in ("run", "teardown"), (
                    f"unexpected PM2_LAB_HOME assignment in {step_label} step: {cmd!r}"
                )
                _, v = raw_tokens[0].split("=", 1)
                step_pm2_lab_vals.append(_validate_pm2_lab_home_expr(v, f"{step_label} step"))
                continue

            # Form 2: Pure PM2_BIN=<rhs> assignment (run & teardown steps only).
            if len(raw_tokens) == 1 and raw_tokens[0].startswith("PM2_BIN="):
                assert step_label in ("run", "teardown"), (
                    f"unexpected PM2_BIN assignment in {step_label} step: {cmd!r}"
                )
                _, v = raw_tokens[0].split("=", 1)
                assert v in allowed_pm2_bin_rhs, (
                    f"{step_label} step assigns unexpected PM2_BIN={v!r}"
                )
                continue

            # Form 3: mkdir -p "$PM2_LAB_HOME" (run step only).
            if (
                step_label == "run"
                and len(raw_tokens) == 3
                and raw_tokens[:2] == ["mkdir", "-p"]
                and _is_valid_pm2_home_rhs(raw_tokens[2])
            ):
                continue

            # Form 4: Isolated PM2_HOME="$PM2_LAB_HOME" "$PM2_BIN" start ... --name <pm2_target> (run step only).
            if (
                step_label == "run"
                and len(raw_tokens) >= 4
                and raw_tokens[0].startswith("PM2_HOME=")
                and raw_tokens[1] in ('"$PM2_BIN"', '"${PM2_BIN}"')
                and raw_tokens[2].strip("\"'") == "start"
            ):
                _, pm2_home_rhs = raw_tokens[0].split("=", 1)
                assert _is_valid_pm2_home_rhs(pm2_home_rhs), (
                    f"run step PM2 start assigns invalid PM2_HOME={pm2_home_rhs!r}"
                )
                sub_args = [t.strip("\"'") for t in raw_tokens[2:]]
                name_values: list[str] = []
                a_idx = 1
                while a_idx < len(sub_args):
                    arg = sub_args[a_idx]
                    if arg == "--":
                        break
                    if arg == "--name":
                        assert a_idx + 1 < len(sub_args), (
                            f"timescaledb run PM2 start --name missing argument: {cmd!r}"
                        )
                        name_values.append(sub_args[a_idx + 1])
                        a_idx += 2
                        continue
                    if arg.startswith("--name="):
                        name_values.append(arg.split("=", 1)[1])
                        a_idx += 1
                        continue
                    a_idx += 1
                assert name_values == [pm2_target], (
                    f"timescaledb run PM2 start --name value {name_values!r} does not match "
                    f"profile target {pm2_target!r}: {cmd!r}"
                )
                pm2_start_seen = True
                continue

            # Form 5: python3 - ... "$PM2_BIN" "$PM2_LAB_HOME" <<'PY' (run step only).
            if (
                step_label == "run"
                and len(raw_tokens) >= 3
                and raw_tokens[0] == "python3"
                and raw_tokens[1] == "-"
                and raw_tokens[-1] == "<<'PY'"
                and "PM2_HOME" not in cmd
            ):
                continue

            # Form 6: Teardown existence guards [ -d "$PM2_LAB_HOME" ] and [ -x "$PM2_BIN" ].
            if step_label == "teardown" and (
                (
                    len(raw_tokens) == 4
                    and raw_tokens[0] == "["
                    and raw_tokens[1] == "-d"
                    and _is_valid_pm2_home_rhs(raw_tokens[2])
                    and raw_tokens[3] == "]"
                )
                or (
                    len(raw_tokens) == 4
                    and raw_tokens[0] == "["
                    and raw_tokens[1] == "-x"
                    and raw_tokens[2] in ('"$PM2_BIN"', '"${PM2_BIN}"')
                    and raw_tokens[3] == "]"
                )
            ):
                continue

            # Form 7: Isolated PM2_HOME="$PM2_LAB_HOME" "$PM2_BIN" kill [redirs] (teardown step only).
            if (
                step_label == "teardown"
                and len(raw_tokens) >= 3
                and raw_tokens[0].startswith("PM2_HOME=")
                and raw_tokens[1] in ('"$PM2_BIN"', '"${PM2_BIN}"')
                and raw_tokens[2].strip("\"'") == "kill"
                and all(redir_tok_re.match(tok) for tok in raw_tokens[3:])
            ):
                _, pm2_home_rhs = raw_tokens[0].split("=", 1)
                assert _is_valid_pm2_home_rhs(pm2_home_rhs), (
                    f"teardown step PM2 kill assigns invalid PM2_HOME={pm2_home_rhs!r}"
                )
                pm2_kill_seen = True
                continue

            # Form 8: Teardown rm -rf "$PM2_LAB_HOME" (teardown step only).
            if (
                step_label == "teardown"
                and len(raw_tokens) == 3
                and raw_tokens[:2] == ["rm", "-rf"]
                and _is_valid_pm2_home_rhs(raw_tokens[2])
            ):
                continue

            # Form 9: npm --prefix infra/pm2 ci --ignore-scripts (dependency install step only).
            if step_label.startswith("other-") and raw_tokens == [
                "npm",
                "--prefix",
                "infra/pm2",
                "ci",
                "--ignore-scripts",
            ]:
                continue

            raise AssertionError(
                f"{step_label} step contains unallowlisted PM2 reference (fail-closed): {cmd!r}"
            )

        pm2_lab_assigns_by_step.append((step_label, step_pm2_lab_vals))

    # Ensure MSSQL job steps contain zero non-comment PM2 references.
    for script in mssql_all_scripts:
        for cmd in _iter_shell_simple_commands(script):
            assert not pm2_ref_re.search(cmd), f"unexpected PM2 reference in mssql job: {cmd!r}"

    assigns_map = dict(pm2_lab_assigns_by_step)
    assert len(assigns_map["run"]) == 1, (
        f"expected exactly 1 PM2_LAB_HOME assignment in run step, got {assigns_map['run']!r}"
    )
    assert len(assigns_map["teardown"]) == 1, (
        f"expected exactly 1 PM2_LAB_HOME assignment in teardown step, got {assigns_map['teardown']!r}"
    )
    assert assigns_map["run"][0] == assigns_map["teardown"][0], (
        f"run PM2_LAB_HOME {assigns_map['run'][0]!r} does not match teardown {assigns_map['teardown'][0]!r}"
    )
    for label, vals in pm2_lab_assigns_by_step:
        if label not in ("run", "teardown"):
            assert vals == [], f"unexpected PM2_LAB_HOME assignment in {label} step: {vals!r}"
    assert pm2_start_seen, 'timescaledb run step must launch PM2_HOME="$PM2_LAB_HOME" "$PM2_BIN" start'
    assert pm2_kill_seen, 'timescaledb teardown step must run PM2_HOME="$PM2_LAB_HOME" "$PM2_BIN" kill'

    ts_py_args = _extract_python_heredoc_args(ts_run_script, "PY")
    assert len(ts_py_args) == 10, f"expected 10 args to timescaledb <<'PY' generator, got {len(ts_py_args)}"
    assert ts_py_args[2] == "$TS_OWNER", f"3rd <<'PY' arg must be $TS_OWNER, got {ts_py_args[2]!r}"
    assert ts_py_args[3] == "$TS_CONTAINER", f"4th <<'PY' arg must be $TS_CONTAINER, got {ts_py_args[3]!r}"
    assert ts_py_args[4] == "$TS_IMAGE_DIGEST", (
        f"5th <<'PY' arg must be $TS_IMAGE_DIGEST, got {ts_py_args[4]!r}"
    )
    assert ts_py_args[8] == "$PM2_BIN", f"9th <<'PY' arg must be $PM2_BIN, got {ts_py_args[8]!r}"
    assert ts_py_args[9] == "$PM2_LAB_HOME", (
        f"10th <<'PY' arg must be $PM2_LAB_HOME, got {ts_py_args[9]!r}"
    )

    mssql_py_args = _extract_python_heredoc_args(mssql_run_script, "PY")
    assert len(mssql_py_args) == 7, (
        f"expected 7 args to mssql <<'PY' generator, got {len(mssql_py_args)}"
    )
    assert mssql_py_args[2] == "$MSSQL_OWNER"
    assert mssql_py_args[3] == "$MSSQL_CONTAINER"
    assert mssql_py_args[4] == "$MSSQL_IMAGE_DIGEST"

    # 4. TimescaleDB: every exported LAB_*_URL DSN must parse cleanly through P06-L's own validator.
    dsn_exports = dict(re.findall(r'export\s+(LAB_[A-Z_]+_URL)="([^"]+)"', ts_run_script))
    expected_dsn_roles = {
        "LAB_SENSOR_URL": "sensor",
        "LAB_SMARTFARM_SENSOR_URL": "sensor_db",
        "LAB_SMARTFARM_CONFIG_URL": "config_db",
    }
    assert set(dsn_exports) == set(expected_dsn_roles), (
        f"unexpected DSN exports: {sorted(dsn_exports)}"
    )
    for env_key, role in expected_dsn_roles.items():
        target = ts_profile["targets"][role]
        materialized = dsn_exports[env_key].replace("${LAB_TS_AUTH}", "0123456789abcdef" * 2)
        parsed = p06l.parse_and_validate_pg_dsn(
            materialized,
            expected_host=target["host"],
            expected_port=target["port"],
            expected_db=target["database"],
        )
        assert parsed.host == "127.0.0.1"
        assert parsed.port == 15439

    # 5. MSSQL: extracted node-mssql bootstrap must connect strictly to 127.0.0.1:14330.
    node_script = _extract_heredoc(mssql_run_script, "NODE")
    server_m = re.search(r'server:\s*"([^"]+)"', node_script)
    port_m = re.search(r"port:\s*(\d+)", node_script)
    assert server_m is not None and server_m.group(1) == "127.0.0.1", (
        f"node-mssql bootstrap server must be loopback 127.0.0.1 (got {server_m and server_m.group(1)!r})"
    )
    assert port_m is not None and int(port_m.group(1)) == 14330, (
        f"node-mssql bootstrap port must be 14330 (got {port_m and port_m.group(1)!r})"
    )


def _extract_ts_function_body(source: str, func_name: str) -> str:
    """Extract the balanced brace body of a top-level TypeScript function."""
    sig = re.search(rf"(?m)^(?:export\s+)?(?:async\s+)?function\s+{re.escape(func_name)}\s*\(", source)
    assert sig is not None, f"missing TypeScript function {func_name!r}"
    # Advance past parameter list parentheses, then locate the opening '{' of the body.
    idx = sig.end() - 1
    paren_depth = 0
    while idx < len(source):
        ch = source[idx]
        if ch == "(":
            paren_depth += 1
        elif ch == ")":
            paren_depth -= 1
            if paren_depth == 0:
                idx += 1
                break
        idx += 1
    body_start = source.find("{", idx)
    assert body_start != -1, f"missing opening brace for {func_name!r}"

    depth = 0
    i = body_start
    quote: str | None = None
    while i < len(source):
        ch = source[i]
        nxt = source[i + 1] if i + 1 < len(source) else ""
        if quote is not None:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch == "/" and nxt == "/":
            nl = source.find("\n", i)
            i = len(source) if nl == -1 else nl + 1
            continue
        if ch == "/" and nxt == "*":
            end_c = source.find("*/", i + 2)
            i = len(source) if end_c == -1 else end_c + 2
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return source[body_start : i + 1]
        i += 1
    raise AssertionError(f"unterminated function body for {func_name!r}")


def _validate_notifier_integration_config(spec_text: str) -> None:
    """Parse and validate actual server bindings, dashboard URL, transport hosts, and recipients."""
    # Verify EACH loopback server helper individually binds strictly to 127.0.0.1.
    for fn_name in ("startSmtpSink", "startDashboardServer", "startSshServer"):
        fn_body = _extract_ts_function_body(spec_text, fn_name)
        listen_calls = re.findall(r"([A-Za-z_$][A-Za-z0-9_$]*)\.listen\(([^)]*)\)", fn_body)
        assert len(listen_calls) == 1, (
            f"{fn_name}() must contain exactly one server.listen(...) call, got {listen_calls!r}"
        )
        receiver, raw_args = listen_calls[0]
        assert receiver == "server" and re.fullmatch(
            r'0,\s*"127\.0\.0\.1"(?:,\s*resolve)?', raw_args.strip()
        ), f'{fn_name}() must bind strictly with server.listen(0, "127.0.0.1"), got {receiver}.listen({raw_args})'

    # Verify startDashboardServer() returns strictly loopback baseUrl: `http://127.0.0.1:${port}`.
    dash_fn_body = _extract_ts_function_body(spec_text, "startDashboardServer")
    base_url_exprs = re.findall(
        r"\bbaseUrl\s*:\s*(`[^`]*`|'[^']*'|\"[^\"]*\"|[^,\n}]+)", dash_fn_body
    )
    assert len(base_url_exprs) == 1, (
        f"startDashboardServer() must define exactly one baseUrl property, got {base_url_exprs!r}"
    )
    assert base_url_exprs[0].strip() == "`http://127.0.0.1:${port}`", (
        "startDashboardServer() baseUrl must be `http://127.0.0.1:${port}`, "
        f"got {base_url_exprs[0].strip()!r}"
    )

    config_m = re.search(r"baseConfig\s*=\s*\{(?P<body>.*?)\n\s*\};", spec_text, re.DOTALL)
    assert config_m is not None, "unable to locate baseConfig in report-flow.spec.ts"
    body = config_m.group("body")

    smtp_m = re.search(r"smtp:\s*\{(?P<block>.*?)\n\s*\},", body, re.DOTALL)
    email_m = re.search(r"email:\s*\{(?P<block>.*?)\},", body, re.DOTALL)
    ssh_m = re.search(r"ssh:\s*\{(?P<block>.*?)\n\s*\},", body, re.DOTALL)
    dash_m = re.search(r"dashboards:\s*\{(?P<block>.*?)\n\s*\},", body, re.DOTALL)
    assert smtp_m and email_m and ssh_m and dash_m, "missing transport section in baseConfig"

    smtp_host = re.search(r'host:\s*"([^"]+)"', smtp_m.group("block"))
    smtp_user = re.search(r'user:\s*"([^"]+)"', smtp_m.group("block"))
    smtp_from = re.search(r'from:\s*"([^"]+)"', smtp_m.group("block"))
    email_to = re.search(r'to:\s*"([^"]+)"', email_m.group("block"))
    ssh_host = re.search(r'host:\s*"([^"]+)"', ssh_m.group("block"))
    moisture_url = re.search(r'moistureUrl:\s*`([^`]+)`', dash_m.group("block"))
    water_url = re.search(r'waterLevelUrl:\s*`([^`]+)`', dash_m.group("block"))

    assert smtp_host and smtp_host.group(1) == "127.0.0.1", "SMTP host must be loopback 127.0.0.1"
    assert ssh_host and ssh_host.group(1) == "127.0.0.1", "SSH host must be loopback 127.0.0.1"
    assert smtp_user and smtp_user.group(1).endswith("@example.local"), (
        "SMTP user must be synthetic @example.local"
    )
    assert smtp_from and "@example.local>" in smtp_from.group(1), (
        "SMTP from address must be synthetic @example.local"
    )
    assert email_to and re.fullmatch(r"[A-Za-z0-9._%+-]+@example\.local", email_to.group(1)), (
        f"email.to must be a single synthetic @example.local recipient (got {email_to and email_to.group(1)!r})"
    )
    assert moisture_url and moisture_url.group(1).startswith("${dashboard.baseUrl}/"), (
        "moistureUrl must target local loopback dashboard server"
    )
    assert water_url and water_url.group(1).startswith("${dashboard.baseUrl}/"), (
        "waterLevelUrl must target local loopback dashboard server"
    )


def _resolve_comparison_merge_base(
    repo: Path, refs: tuple[str, ...] = ("origin/main", "main")
) -> str:
    """Resolve authoritative merge-base against origin/main (falling back only to main); fail closed."""
    for ref in refs:
        proc = subprocess.run(
            ["git", "-C", str(repo), "merge-base", "HEAD", ref],
            env=_clean_git_env(),
            capture_output=True,
            text=True,
            check=False,
        )
        candidate = proc.stdout.strip()
        if proc.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", candidate):
            return candidate
    raise AssertionError(
        "BLOCKED: unable to resolve authoritative comparison merge-base against origin/main or main"
    )


def _hashed_blocked_line_counts(
    scanner: Any, rel_path: str, blob: bytes, policy: Any
) -> Counter[tuple[str, str]]:
    """Compute SHA-256-hashed (rule, line) multiset without retaining raw blocked bytes in keys."""
    lines = blob.splitlines()
    counts: Counter[tuple[str, str]] = Counter()
    for finding in scanner._classify_blob(rel_path, blob, policy, frozenset()):
        if finding.status == "blocked":
            raw_line = lines[finding.line - 1].strip() if 1 <= finding.line <= len(lines) else b""
            digest = hashlib.sha256(finding.rule.encode("utf-8") + b"\x00" + raw_line).hexdigest()
            del raw_line
            counts[(finding.rule, digest)] += 1
    return counts


def _find_new_blocked_rule_counts(
    scanner: Any, rel_path: str, base_bytes: bytes, cur_bytes: bytes, policy: Any
) -> list[tuple[str, int]]:
    """Compute sanitized (rule, count) summary of newly introduced blocked lines."""
    added = _hashed_blocked_line_counts(scanner, rel_path, cur_bytes, policy) - (
        _hashed_blocked_line_counts(scanner, rel_path, base_bytes, policy)
    )
    rule_counts: Counter[str] = Counter()
    for (rule, _digest), count in added.items():
        rule_counts[rule] += count
    return sorted(rule_counts.items())


def _scan_zero_total_targets(
    scanner: Any,
    repo: Path,
    targets: tuple[str, ...],
    policy: Any,
) -> list[tuple[str, int, str, str]]:
    """Scan zero-total target files inside a private frame and return sanitized metadata only."""
    blocked: list[tuple[str, int, str, str]] = []
    for rel in targets:
        path = repo / rel
        assert path.is_file(), f"missing target for secret self-scan: {rel}"
        blob: bytes | None = None
        try:
            blob = path.read_bytes()
            findings = scanner._classify_blob(rel, blob, policy, frozenset())
        except Exception as exc:
            blocked.append((rel, 0, f"scanner_error:{type(exc).__name__}", "blocked"))
            continue
        finally:
            blob = None
            del blob
        blocked.extend(
            (f.file, f.line, f.rule, f.status)
            for f in findings
            if f.status == "blocked"
        )
    return blocked


def _scan_workflow_step_blocked_findings(
    scanner: Any,
    workflow_bytes: bytes,
    rel_path: str,
    job_name: str,
    step_name_substring: str,
    policy: Any,
) -> tuple[list[tuple[int, str]], str | None]:
    """Parse workflow YAML and scan one step inside a private frame without raising while raw locals exist.

    Returns `(step_blocked, error_code)` containing sanitized metadata only.
    """
    doc: Any = None
    step: Any = None
    step_bytes: bytes | None = None
    try:
        try:
            text = workflow_bytes.decode("utf-8")
        except UnicodeDecodeError:
            return [], "invalid_workflow_utf8"
        try:
            doc = yaml.safe_load(text)
        except yaml.YAMLError:
            return [], "invalid_workflow_yaml"
        except Exception:
            return [], "invalid_workflow_yaml_constructor"
        finally:
            del text
        if not isinstance(doc, dict):
            return [], "invalid_workflow_yaml_root"
        jobs = doc.get("jobs")
        if not isinstance(jobs, dict):
            return [], "missing_workflow_job"
        job = jobs.get(job_name)
        if not isinstance(job, dict):
            return [], "missing_workflow_job"
        steps = job.get("steps")
        if not isinstance(steps, list):
            return [], "missing_ledger_step"
        for candidate in steps:
            if isinstance(candidate, dict) and step_name_substring in str(candidate.get("name", "")):
                step = candidate
                break
        if step is None:
            return [], "missing_ledger_step"
        try:
            step_bytes = yaml.safe_dump(step).encode("utf-8")
        except Exception:
            return [], "workflow_step_serialize_error"
        try:
            findings = scanner._classify_blob(rel_path, step_bytes, policy, frozenset())
        except Exception:
            return [], "workflow_step_scanner_error"
        return (
            [(f.line, f.rule) for f in findings if f.status == "blocked"],
            None,
        )
    except Exception:
        return [], "workflow_step_scan_error"
    finally:
        doc = None
        step = None
        step_bytes = None
        del doc, step, step_bytes


def _scan_control_plane_workflow_sanitized(
    scanner: Any,
    repo: Path,
    rel_path: str,
    base_oid: str,
    policy: Any,
    *,
    structured_probe_parts: tuple[str, ...] | None = None,
    probe_mode: str = "normal",
) -> tuple[list[tuple[int, str]], list[tuple[str, int]], str | None]:
    """Read, parse, and scan control-plane workflow in a private frame; never raises with raw bytes live.

    Returns `(step_blocked, added_summary, error_code)` using sanitized metadata only.
    """
    base_bytes: bytes | None = None
    cur_bytes: bytes | None = None
    try:
        base_proc = subprocess.run(
            ["git", "-C", str(repo), "cat-file", "blob", f"{base_oid}:{rel_path}"],
            env=_clean_git_env(),
            capture_output=True,
            check=False,
        )
        if base_proc.returncode != 0:
            return [], [], "missing_base_workflow_blob"
        base_bytes = base_proc.stdout
        del base_proc
        try:
            cur_bytes = (repo / rel_path).read_bytes()
        except OSError:
            return [], [], "missing_workflow_file"
        if structured_probe_parts is not None:
            marker = "".join(structured_probe_parts)
            try:
                if probe_mode == "normal":
                    cur_text = cur_bytes.decode("utf-8")
                    wf_mutated = cur_text.replace(
                        "name: control-plane-hardening-tests",
                        f"name: control-plane-hardening-tests {marker}",
                        1,
                    )
                    if wf_mutated == cur_text:
                        return [], [], "noop_workflow_name_probe"
                    mutated_text = wf_mutated.replace(
                        "name: Campaign ledger is valid and append-only",
                        f"name: Campaign ledger is valid and append-only {marker}",
                        1,
                    )
                    if mutated_text == wf_mutated:
                        return [], [], "noop_ledger_step_probe"
                    cur_bytes = mutated_text.encode("utf-8")
                    del cur_text, wf_mutated, mutated_text
                elif probe_mode == "missing_ledger_step":
                    cur_text = cur_bytes.decode("utf-8")
                    wf_mutated = cur_text.replace(
                        "name: control-plane-hardening-tests",
                        f"name: control-plane-hardening-tests {marker}",
                        1,
                    )
                    if wf_mutated == cur_text:
                        return [], [], "noop_workflow_name_probe"
                    mutated_text = wf_mutated.replace(
                        "name: Campaign ledger is valid and append-only",
                        "name: Renamed ledger step",
                        1,
                    )
                    if mutated_text == wf_mutated:
                        return [], [], "noop_ledger_step_rename_probe"
                    cur_bytes = mutated_text.encode("utf-8")
                    del cur_text, wf_mutated, mutated_text
                elif probe_mode == "invalid_workflow_yaml_root":
                    cur_bytes = f"- non-mapping-root {marker}\n".encode("utf-8")
                elif probe_mode == "invalid_workflow_yaml":
                    cur_bytes = f"name: [unterminated {marker}\n".encode("utf-8")
                elif probe_mode == "invalid_workflow_utf8":
                    cur_bytes = b"\xff\xfe name: " + marker.encode("utf-8") + b"\n"
                elif probe_mode == "invalid_workflow_yaml_date":
                    cur_bytes = f"name: {marker}\nbad_date: 2026-02-30\n".encode("utf-8")
                else:
                    return [], [], "unknown_probe_mode"
            except Exception:
                return [], [], "workflow_probe_construction_error"
            finally:
                marker = ""
                del marker
        step_blocked, error_code = _scan_workflow_step_blocked_findings(
            scanner,
            cur_bytes,
            rel_path,
            "control-plan-local-harness-tests",
            "Campaign ledger is valid and append-only",
            policy,
        )
        if error_code is not None:
            return [], [], error_code
        try:
            added_summary = _find_new_blocked_rule_counts(
                scanner, rel_path, base_bytes, cur_bytes, policy
            )
        except Exception:
            return [], [], "workflow_scanner_error"
        return step_blocked, added_summary, None
    except Exception:
        return [], [], "workflow_scan_unexpected_error"
    finally:
        base_bytes = None
        cur_bytes = None
        del base_bytes, cur_bytes


def _assert_no_new_blocked_findings(
    rel_path: str, added_summary: list[tuple[str, int]]
) -> None:
    """Fail closed with sanitized (rule, count) summaries only — no raw bytes in frame locals."""
    if added_summary:
        raise AssertionError(
            f"{rel_path} introduced new blocked secret findings (rule, count): {added_summary}"
        )


def _assert_control_plane_scan_clean(
    rel_path: str,
    step_blocked: list[tuple[int, str]],
    added_summary: list[tuple[str, int]],
    error_code: str | None,
) -> None:
    """Raise sanitized assertions ONLY AFTER raw-bearing helper frames have returned."""
    if error_code is not None:
        raise AssertionError(
            f"{rel_path} structural workflow scan failed (error_code={error_code!r}, "
            f"new_blocked_rule_counts={added_summary})"
        )
    if step_blocked:
        raise AssertionError(f"blocked finding in P06-H ledger step: {step_blocked}")
    _assert_no_new_blocked_findings(rel_path, added_summary)


def _assert_exc_redacts_marker(
    excinfo: pytest.ExceptionInfo[AssertionError],
    probe_parts: tuple[str, ...],
    expected_substring: str,
) -> None:
    """Verify neither assertion text nor pytest --showlocals traceback discloses the synthetic marker."""
    rendered_traceback = str(excinfo.getrepr(showlocals=True))
    err_msg = str(excinfo.value)
    marker = "".join(probe_parts)
    assert expected_substring in err_msg, (
        f"expected {expected_substring!r} in failure message, got {err_msg!r}"
    )
    assert marker not in err_msg, "failure message disclosed raw blocked credential"
    assert marker not in rendered_traceback, (
        "pytest --showlocals traceback disclosed raw blocked credential"
    )


def test_relevant_service_changes_trigger_all_required_gates(tmp_path: Path):
    """V2 P06-H #1: relevant service, planning, and hygiene changes trigger all required hosted gates."""
    det = _load_module("_p06h_detect", DETECTOR)
    hygiene = _load_module("_p06h_hygiene", HYGIENE_TEST)
    wf = _load_yaml(SERVICE_GATES)
    agg = _load_yaml(AGGREGATOR)

    on_section = _workflow_on(wf)
    assert "workflow_call" in on_section
    assert "push" in on_section
    assert "workflow_dispatch" in on_section
    assert "pull_request" not in on_section
    assert "pull_request_target" not in on_section
    assert wf.get("permissions") == {"contents": "read"}
    assert on_section["push"]["branches"] == ["main"]

    assert on_section["push"]["paths"] == list(det.PLANNING_GATES_PATHS)
    # Confirm every SERVICE_QUALITY_GATES_PATHS rule is also covered by push.paths.
    for pat in det.SERVICE_QUALITY_GATES_PATHS:
        sample = pat[:-3] + "/file.txt" if pat.endswith("/**") else pat
        assert det.matches_path_rules(sample, on_section["push"]["paths"]), (
            f"service path {pat!r} not covered by service-quality-gates.yml push.paths"
        )

    # Independently derive protected hygiene surfaces from test_repo_hygiene_manifest.py
    # and prove EVERY ONE triggers planning_gates.
    for root_file in hygiene.PINNED_ROOT_FILES:
        assert det.classify_changed_paths([root_file])["planning_gates"] is True, (
            f"pinned root file {root_file!r} failed to trigger planning_gates"
        )
    for purged_dir in hygiene.S1A_PURGED_CODE_DIRS:
        sample = f"{purged_dir}/reintroduced.py"
        assert det.classify_changed_paths([sample])["planning_gates"] is True, (
            f"purged dir path {sample!r} failed to trigger planning_gates"
        )
    for retired_dir in hygiene.C1_RETIRED_DIRS:
        sample = f"{retired_dir}/reintroduced.csv"
        assert det.classify_changed_paths([sample])["planning_gates"] is True, (
            f"retired C1 dir path {sample!r} failed to trigger planning_gates"
        )

    # Verify real Git commits trigger exact required suites via detect_changed_suites.py.
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "--initial-branch=main")
    _git(repo, "config", "user.name", "P06-H Test")
    _git(repo, "config", "user.email", "p06h@example.invalid")
    (repo / "docs/notes").mkdir(parents=True)
    (repo / "docs/notes/unrelated.md").write_text("base\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")

    cases: list[tuple[str, dict[str, bool]]] = [
        (
            "services/smartfarm-water-control/src/index.js",
            {
                "control_plane": False,
                "flow_monitoring": False,
                "service_quality_gates": True,
                "planning_gates": True,
            },
        ),
        (
            "services/daily-chart-notifier/src/runner.ts",
            {
                "control_plane": False,
                "flow_monitoring": False,
                "service_quality_gates": True,
                "planning_gates": True,
            },
        ),
        (
            "services/sensor-data/src/index.ts",
            {
                "control_plane": False,
                "flow_monitoring": False,
                "service_quality_gates": True,
                "planning_gates": True,
            },
        ),
        (
            "tools/dev/qualify_disposable_databases.py",
            {
                "control_plane": False,
                "flow_monitoring": False,
                "service_quality_gates": True,
                "planning_gates": True,
            },
        ),
        (
            "tools/dev/fixtures/smartfarm_sensor_lab_schema.sql",
            {
                "control_plane": False,
                "flow_monitoring": False,
                "service_quality_gates": True,
                "planning_gates": True,
            },
        ),
        (
            "tools/dev/release_manifest.py",
            {
                "control_plane": False,
                "flow_monitoring": False,
                "service_quality_gates": False,
                "planning_gates": True,
            },
        ),
        (
            "tools/check.sh",
            {
                "control_plane": False,
                "flow_monitoring": False,
                "service_quality_gates": False,
                "planning_gates": True,
            },
        ),
        (
            "shared/nodejs/package.json",
            {
                "control_plane": False,
                "flow_monitoring": False,
                "service_quality_gates": False,
                "planning_gates": True,
            },
        ),
        (
            "shared/python/example.py",
            {
                "control_plane": False,
                "flow_monitoring": False,
                "service_quality_gates": False,
                "planning_gates": True,
            },
        ),
        (
            "infrastructure/x.yml",
            {
                "control_plane": False,
                "flow_monitoring": False,
                "service_quality_gates": False,
                "planning_gates": True,
            },
        ),
        (
            "SCADA Section Detailed Information 2025-07-13 V0.95 SL.xlsx",
            {
                "control_plane": False,
                "flow_monitoring": False,
                "service_quality_gates": False,
                "planning_gates": True,
            },
        ),
        (
            "unapproved-root-file.sh",
            {
                "control_plane": False,
                "flow_monitoring": False,
                "service_quality_gates": False,
                "planning_gates": True,
            },
        ),
        (
            "tests/planning/test_completion_register.py",
            {
                "control_plane": False,
                "flow_monitoring": False,
                "service_quality_gates": False,
                "planning_gates": True,
            },
        ),
        (
            "docs/development/DEVELOPMENT_COMPLETION_REGISTER.md",
            {
                "control_plane": False,
                "flow_monitoring": False,
                "service_quality_gates": False,
                "planning_gates": True,
            },
        ),
        (
            ".github/workflows/service-quality-gates.yml",
            {
                "control_plane": True,
                "flow_monitoring": False,
                "service_quality_gates": True,
                "planning_gates": True,
            },
        ),
        (
            "tools/ci/detect_changed_suites.py",
            {
                "control_plane": True,
                "flow_monitoring": True,
                "service_quality_gates": True,
                "planning_gates": True,
            },
        ),
        (
            "docs/notes/unrelated.md",
            {
                "control_plane": False,
                "flow_monitoring": False,
                "service_quality_gates": False,
                "planning_gates": False,
            },
        ),
    ]

    for idx, (rel_path, expected) in enumerate(cases):
        _git(repo, "checkout", "-B", f"case-{idx}", base)
        target = repo / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"change-{idx}\n", encoding="utf-8")
        _git(repo, "add", rel_path)
        _git(repo, "commit", "-m", f"touch {rel_path}")
        head = _git(repo, "rev-parse", "HEAD")

        proc = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                str(DETECTOR),
                "--repo",
                str(repo),
                f"--base={base}",
                f"--head={head}",
            ],
            env=_clean_git_env(),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"{rel_path}: {proc.stderr}"
        assert json.loads(proc.stdout) == expected, f"wrong flags for {rel_path}"

    # Verify required jobs exist, have bounded timeouts, pin cache-dependency-path on setup-node,
    # and evaluate `if:` with TRUE GitHub Actions caller event semantics (`event_name='pull_request'`).
    jobs = wf["jobs"]
    expected_service_jobs = {
        "smartfarm-water-control-unit",
        "daily-chart-notifier-gates",
        "sensor-data-unit",
        "disposable-db-timescaledb-gates",
        "disposable-db-mssql-gate",
    }
    expected_planning_jobs = {"planning-and-ci-contract-tests"}
    exec_jobs = expected_service_jobs | expected_planning_jobs
    assert set(jobs) == {"validate-dispatch-base"} | exec_jobs

    for job_name, job in jobs.items():
        assert isinstance(job.get("timeout-minutes"), int) and 1 <= job["timeout-minutes"] <= 30, (
            f"{job_name} must define bounded timeout-minutes (1..30)"
        )
        assert "permissions" not in job, f"{job_name} must not override top-level read permissions"
        if job_name in exec_jobs:
            assert "workflow_call" not in job["if"], (
                f"{job_name} must not check github.event_name against 'workflow_call' "
                "(reusable workflows inherit caller event_name='pull_request')"
            )
        for step in job.get("steps", []):
            if isinstance(step, dict) and str(step.get("uses", "")).startswith("actions/setup-node@"):
                with_cfg = step.get("with") or {}
                if with_cfg.get("cache") == "npm":
                    assert with_cfg.get("cache-dependency-path"), (
                        f"{job_name} setup-node with cache=npm must specify cache-dependency-path"
                    )

    # Simulate BOTH caller jobs from ci-required-gate.yml under actual `event_name='pull_request'`.
    sqg_with = agg["jobs"]["service-quality-gates"]["with"]
    plan_with = agg["jobs"]["planning-gates"]["with"]
    sqg_selected = {
        name
        for name in exec_jobs
        if _eval_gh_job_if(
            jobs[name]["if"],
            event_name="pull_request",
            dispatch_result="skipped",
            run_service_gates=sqg_with["run_service_gates"],
            run_planning_gates=sqg_with["run_planning_gates"],
        )
    }
    plan_selected = {
        name
        for name in exec_jobs
        if _eval_gh_job_if(
            jobs[name]["if"],
            event_name="pull_request",
            dispatch_result="skipped",
            run_service_gates=plan_with["run_service_gates"],
            run_planning_gates=plan_with["run_planning_gates"],
        )
    }
    assert sqg_selected == expected_service_jobs, f"service caller selected wrong jobs: {sqg_selected}"
    assert plan_selected == expected_planning_jobs, f"planning caller selected wrong jobs: {plan_selected}"
    assert sqg_selected.isdisjoint(plan_selected), "caller job sets must be strictly disjoint"
    assert (sqg_selected | plan_selected) == exec_jobs

    # Also verify push, workflow_dispatch success, workflow_dispatch failure, and cancelled.
    for name in exec_jobs:
        job = jobs[name]
        assert job["needs"] == ["validate-dispatch-base"]
        expr = job["if"]
        assert "always()" in expr and "!cancelled()" in expr
        assert _eval_gh_job_if(expr, event_name="push", dispatch_result="skipped") is True
        assert _eval_gh_job_if(expr, event_name="workflow_dispatch", dispatch_result="success") is True
        assert _eval_gh_job_if(expr, event_name="workflow_dispatch", dispatch_result="failure") is False
        assert (
            _eval_gh_job_if(
                expr, event_name="push", dispatch_result="skipped", cancelled=True
            )
            is False
        )

    # Verify artifact upload steps live solely in service jobs (never duplicated in planning caller).
    artifact_upload_jobs = {
        name
        for name, job in jobs.items()
        if any(
            isinstance(s, dict) and str(s.get("uses", "")).startswith("actions/upload-artifact@")
            for s in job.get("steps", [])
        )
    }
    assert artifact_upload_jobs <= sqg_selected
    assert artifact_upload_jobs.isdisjoint(plan_selected)

    # Verify versioned entrypoints are reused directly.
    sf_runs = "\n".join(s.get("run", "") for s in jobs["smartfarm-water-control-unit"]["steps"])
    assert "npm run test:unit" in sf_runs
    assert "npm run typecheck" in sf_runs
    assert "npm run lint" in sf_runs
    assert "npm run verify" in sf_runs

    notifier_runs = "\n".join(s.get("run", "") for s in jobs["daily-chart-notifier-gates"]["steps"])
    assert "node scripts/build-clean.mjs" in notifier_runs
    assert "npm run test:artifact" in notifier_runs
    assert "npm run test:integration" in notifier_runs

    sensor_runs = "\n".join(s.get("run", "") for s in jobs["sensor-data-unit"]["steps"])
    assert "npm run test:unit -- --runInBand" in sensor_runs
    assert "npm run build" in sensor_runs

    ts_runs = "\n".join(s.get("run", "") for s in jobs["disposable-db-timescaledb-gates"]["steps"])
    assert "tools/dev/qualify_disposable_databases.py" in ts_runs
    for suite in ("sensor", "smartfarm", "smartfarm-preflight"):
        assert f"--suite {suite}" in ts_runs

    mssql_runs = "\n".join(s.get("run", "") for s in jobs["disposable-db-mssql-gate"]["steps"])
    assert "tools/dev/qualify_disposable_databases.py" in mssql_runs
    assert "--suite smartfarm-mssql" in mssql_runs

    plan_runs = "\n".join(s.get("run", "") for s in jobs["planning-and-ci-contract-tests"]["steps"])
    assert "tests/planning/" in plan_runs
    assert "tests/ci/" in plan_runs
    assert "tests/dev/test_disposable_database_runner.py" in plan_runs

    # Zero expression interpolation inside run: blocks across all governed workflows.
    for path, doc in ((AGGREGATOR, agg), (SERVICE_GATES, wf), (CONTROL_PLANE, _load_yaml(CONTROL_PLANE))):
        for job_name, step_name, run_script in _all_run_blocks(doc):
            assert "${{" not in run_script, (
                f"{path.name}::{job_name}::{step_name} interpolates GitHub expression inside run:"
            )


def test_required_summary_always_has_a_terminal_result():
    """V2 P06-H #2: always-running PR aggregator produces a terminal fail-closed result."""
    agg = _load_yaml(AGGREGATOR)
    wf = _load_yaml(SERVICE_GATES)

    on_section = _workflow_on(agg)
    assert "pull_request" in on_section
    assert "pull_request_target" not in on_section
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

    sqg = jobs["service-quality-gates"]
    assert sqg["uses"] == "./.github/workflows/service-quality-gates.yml"
    assert sqg["if"] == "needs.changes.outputs.service_quality_gates == 'true'"
    assert sqg["with"] == {"run_service_gates": True, "run_planning_gates": False}
    assert "secrets" not in sqg

    pg = jobs["planning-gates"]
    assert pg["uses"] == "./.github/workflows/service-quality-gates.yml"
    assert pg["if"] == "needs.changes.outputs.planning_gates == 'true'"
    assert pg["with"] == {"run_service_gates": False, "run_planning_gates": True}
    assert "secrets" not in pg

    conc_group = str(wf.get("concurrency", {}).get("group", ""))
    assert "inputs.run_service_gates" in conc_group
    assert "inputs.run_planning_gates" in conc_group

    gate = jobs["ci-required-gate"]
    assert gate["if"] == "always()"
    assert gate["needs"] == [
        "changes",
        "control-plane-hardening",
        "flow-monitoring",
        "service-quality-gates",
        "planning-gates",
    ]
    script = gate["steps"][0]["run"]

    for mask in range(16):
        flags = [(mask >> bit) & 1 == 1 for bit in range(4)]
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "CHANGES_RESULT": "success",
            "CP_REQUIRED": "true" if flags[0] else "false",
            "CP_RESULT": "success" if flags[0] else "skipped",
            "FM_REQUIRED": "true" if flags[1] else "false",
            "FM_RESULT": "success" if flags[1] else "skipped",
            "SQG_REQUIRED": "true" if flags[2] else "false",
            "SQG_RESULT": "success" if flags[2] else "skipped",
            "PLAN_REQUIRED": "true" if flags[3] else "false",
            "PLAN_RESULT": "success" if flags[3] else "skipped",
        }
        proc = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=False)
        assert proc.returncode == 0, f"mask={mask} failed: {proc.stderr}"

    base_ok = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "CHANGES_RESULT": "success",
        "CP_REQUIRED": "false",
        "CP_RESULT": "skipped",
        "FM_REQUIRED": "false",
        "FM_RESULT": "skipped",
        "SQG_REQUIRED": "false",
        "SQG_RESULT": "skipped",
        "PLAN_REQUIRED": "false",
        "PLAN_RESULT": "skipped",
    }
    bad_mutations = [
        {"CHANGES_RESULT": "failure"},
        {"CHANGES_RESULT": "cancelled"},
        {"CHANGES_RESULT": ""},
        {"SQG_REQUIRED": "true", "SQG_RESULT": "failure"},
        {"SQG_REQUIRED": "true", "SQG_RESULT": "cancelled"},
        {"SQG_REQUIRED": "true", "SQG_RESULT": "skipped"},
        {"SQG_REQUIRED": "false", "SQG_RESULT": "success"},
        {"SQG_REQUIRED": ""},
        {"PLAN_REQUIRED": "true", "PLAN_RESULT": "failure"},
        {"PLAN_REQUIRED": "true", "PLAN_RESULT": "cancelled"},
        {"PLAN_REQUIRED": "true", "PLAN_RESULT": "skipped"},
        {"PLAN_REQUIRED": "false", "PLAN_RESULT": "success"},
        {"PLAN_REQUIRED": "invalid"},
    ]
    for mutation in bad_mutations:
        env = base_ok | mutation
        proc = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=False)
        assert proc.returncode == 1, f"expected rc=1 for mutation={mutation}, got rc={proc.returncode}"


def test_manual_ledger_gate_requires_explicit_valid_base(tmp_path: Path):
    """V2 P06-H #3: manual workflow_dispatch gates require an explicit valid ancestor base SHA."""
    cp = _load_yaml(CONTROL_PLANE)
    sqg = _load_yaml(SERVICE_GATES)

    for path, doc in ((CONTROL_PLANE, cp), (SERVICE_GATES, sqg)):
        on_section = _workflow_on(doc)
        assert "workflow_dispatch" in on_section, f"{path.name} missing workflow_dispatch"
        base_input = on_section["workflow_dispatch"]["inputs"]["base"]
        assert base_input["required"] is True
        assert base_input["type"] == "string"

    # Build a real temporary Git repository with base -> head, descendant, orphan, and ledger.
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "--initial-branch=main")
    _git(repo, "config", "user.name", "Ledger Test")
    _git(repo, "config", "user.email", "ledger@example.invalid")

    (repo / "tools/ci").mkdir(parents=True)
    (repo / "tools/ci/detect_changed_suites.py").write_text(
        DETECTOR.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (repo / "ops/control-plan-read-local").mkdir(parents=True)
    (repo / "ops/control-plan-read-local/orchestrate.py").write_text(
        "import argparse, pathlib, sys\n"
        "p = argparse.ArgumentParser()\n"
        "p.add_argument('cmd')\n"
        "p.add_argument('--campaign-ledger', required=True)\n"
        "p.add_argument('--base-campaign-ledger', required=True)\n"
        "a = p.parse_args()\n"
        "cur = pathlib.Path(a.campaign_ledger).read_text(encoding='utf-8').splitlines()\n"
        "base = pathlib.Path(a.base_campaign_ledger).read_text(encoding='utf-8').splitlines()\n"
        "if len(cur) < len(base) or cur[:len(base)] != base:\n"
        "    sys.stderr.write('ledger_not_append_only\\n')\n"
        "    raise SystemExit(1)\n",
        encoding="utf-8",
    )
    (repo / "docs/operations").mkdir(parents=True)
    ledger = repo / "docs/operations/control-plan-campaign-ledger.jsonl"
    ledger.write_text('{"seq":1}\n', encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base commit")
    base_sha = _git(repo, "rev-parse", "HEAD")

    ledger.write_text('{"seq":1}\n{"seq":2}\n', encoding="utf-8")
    _git(repo, "add", str(ledger.relative_to(repo)))
    _git(repo, "commit", "-m", "append ledger")
    head_sha = _git(repo, "rev-parse", "HEAD")

    _git(repo, "checkout", "-b", "descendant", head_sha)
    (repo / "extra.txt").write_text("future\n", encoding="utf-8")
    _git(repo, "add", "extra.txt")
    _git(repo, "commit", "-m", "descendant commit")
    descendant_sha = _git(repo, "rev-parse", "HEAD")

    _git(repo, "checkout", "--orphan", "unrelated")
    _git(repo, "rm", "-rf", ".")
    (repo / "orphan.txt").write_text("orphan\n", encoding="utf-8")
    _git(repo, "add", "orphan.txt")
    _git(repo, "commit", "-m", "orphan")
    orphan_sha = _git(repo, "rev-parse", "HEAD")

    _git(repo, "checkout", "main")
    tree_sha = _git(repo, "rev-parse", "HEAD^{tree}")
    blob_sha = _git(repo, "rev-parse", "HEAD:docs/operations/control-plan-campaign-ledger.jsonl")

    # 1. Direct CLI test of detect_changed_suites.py --validate-base (fail-closed, non-echoing).
    secret_sentinel = "SENSITIVE_FAKE_TOKEN_VALUE_98765"
    bad_bases = (
        "",
        "   ",
        "HEAD",
        "main",
        base_sha[:12],
        base_sha.upper(),
        "0" * 40,
        "deadbeef" * 5,
        "--all",
        "--validate-base",
        tree_sha,
        blob_sha,
        head_sha,
        descendant_sha,
        orphan_sha,
        secret_sentinel,
    )
    for bad in bad_bases:
        proc = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                str(DETECTOR),
                "--validate-base",
                "--repo",
                str(repo),
                f"--base={bad}",
                f"--head={head_sha}",
            ],
            env=_clean_git_env(),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 2, f"expected rc=2 for bad base {bad!r}"
        assert secret_sentinel not in proc.stderr and secret_sentinel not in proc.stdout

    good_proc = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            str(DETECTOR),
            "--validate-base",
            "--repo",
            str(repo),
            f"--base={base_sha}",
            f"--head={head_sha}",
        ],
        env=_clean_git_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert good_proc.returncode == 0, good_proc.stderr

    py_bin_dir = tmp_path / "py_bin"
    py_bin_dir.mkdir()
    (py_bin_dir / "python").symlink_to(sys.executable)
    (py_bin_dir / "python3").symlink_to(sys.executable)

    # 2. Execute extracted validate-dispatch-base step from service-quality-gates.yml.
    sqg_dispatch_job = sqg["jobs"]["validate-dispatch-base"]
    sqg_checkout = sqg_dispatch_job["steps"][0]
    assert sqg_checkout["uses"] == "actions/checkout@v4"
    assert sqg_checkout["with"]["fetch-depth"] == 0
    assert sqg_checkout["with"]["persist-credentials"] is False
    sqg_validate_step = _find_step(sqg_dispatch_job, "Validate explicit ancestor base SHA")
    assert sqg_validate_step["env"] == {
        "DISPATCH_BASE": "${{ inputs.base || github.event.inputs.base }}"
    }
    sqg_validate_script = sqg_validate_step["run"]

    def _run_sqg_dispatch(dispatch_base: str) -> subprocess.CompletedProcess[str]:
        env = _clean_git_env() | {
            "PATH": f"{py_bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            "GITHUB_WORKSPACE": str(repo),
            "DISPATCH_BASE": dispatch_base,
        }
        return subprocess.run(
            ["bash", "-c", sqg_validate_script],
            cwd=str(repo),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    assert _run_sqg_dispatch(base_sha).returncode == 0
    for bad in ("", "0" * 40, "HEAD", head_sha, descendant_sha, orphan_sha, "--all", tree_sha, blob_sha):
        res = _run_sqg_dispatch(bad)
        assert res.returncode != 0, f"service-quality-gates dispatch guard accepted bad base {bad!r}"

    # 3. Execute extracted Campaign ledger step from control-plane-hardening-tests.yml.
    harness_job = cp["jobs"]["control-plan-local-harness-tests"]
    assert harness_job["steps"][0]["with"]["fetch-depth"] == 0
    ledger_step = _find_step(harness_job, "Campaign ledger is valid and append-only")
    assert ledger_step["env"] == {
        "EVENT_NAME": "${{ github.event_name }}",
        "DISPATCH_BASE": "${{ inputs.base || github.event.inputs.base }}",
        "DEFAULT_BASE": "${{ github.event.pull_request.base.sha || github.event.before }}",
    }
    ledger_script = ledger_step["run"]
    assert "tools/ci/detect_changed_suites.py" in ledger_script
    assert "--validate-base" in ledger_script
    assert 'git cat-file -e "${BASE_SHA}^{commit}"' in ledger_script
    assert "campaign_ledger_base_commit_unavailable" in ledger_script

    runner_temp = tmp_path / "runner_temp"
    runner_temp.mkdir()

    def _run_ledger_step(
        event_name: str, dispatch_base: str, default_base: str
    ) -> subprocess.CompletedProcess[str]:
        env = _clean_git_env() | {
            "PATH": f"{py_bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            "GITHUB_WORKSPACE": str(repo),
            "RUNNER_TEMP": str(runner_temp),
            "EVENT_NAME": event_name,
            "DISPATCH_BASE": dispatch_base,
            "DEFAULT_BASE": default_base,
        }
        return subprocess.run(
            ["bash", "-c", ledger_script],
            cwd=str(repo),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    ok_res = _run_ledger_step("workflow_dispatch", base_sha, "")
    assert ok_res.returncode == 0, ok_res.stderr

    for bad in ("", "0" * 40, "HEAD", head_sha, descendant_sha, orphan_sha, "--all"):
        res = _run_ledger_step("workflow_dispatch", bad, "")
        assert res.returncode != 0, f"manual ledger gate unexpectedly passed for base={bad!r}"
        assert "campaign_ledger_base_commit_unavailable" in res.stderr

    # A mutated/truncated ledger must fail against true ancestor AND cannot bypass via self-SHA.
    ledger.write_text('{"seq":999}\n', encoding="utf-8")
    _git(repo, "add", str(ledger.relative_to(repo)))
    _git(repo, "commit", "-m", "corrupt ledger")
    corrupt_head = _git(repo, "rev-parse", "HEAD")

    assert _run_ledger_step("workflow_dispatch", base_sha, "").returncode != 0
    assert _run_ledger_step("workflow_dispatch", corrupt_head, "").returncode != 0


def test_database_jobs_only_use_disposable_loopback_targets(tmp_path: Path):
    """V2 P06-H #4: DB jobs generate valid P06-L loopback profiles and bootstrap strictly on loopback."""
    wf = _load_yaml(SERVICE_GATES)
    raw_yaml = SERVICE_GATES.read_text(encoding="utf-8")
    p06l = _load_module("_p06h_runner", RUNNER)

    # Never expose production secrets or pull_request_target.
    assert "${{ secrets." not in raw_yaml
    assert not re.search(r"\$\{\{[^}]*\bsecrets\.", raw_yaml)
    assert "secrets:" not in raw_yaml
    assert "secrets." not in re.sub(r"secrets\.token_hex\(\d+\)", "", raw_yaml)
    assert "pull_request_target" not in raw_yaml

    ts_job = wf["jobs"]["disposable-db-timescaledb-gates"]
    mssql_job = wf["jobs"]["disposable-db-mssql-gate"]
    ts_run_step = _find_step(ts_job, "Run P06-L disposable TimescaleDB gates")
    ts_teardown_step = _find_step(ts_job, "Teardown disposable TimescaleDB container")
    mssql_run_step = _find_step(mssql_job, "Run P06-L disposable SQL Server 2022 gate")
    ts_run_script = ts_run_step["run"]
    ts_teardown_script = ts_teardown_step["run"]
    mssql_run_script = mssql_run_step["run"]
    ts_text = "\n".join(s.get("run", "") for s in ts_job["steps"])
    mssql_text = "\n".join(s.get("run", "") for s in mssql_job["steps"])

    # Pinned digests (no mutable floating tags).
    assert ts_run_step["env"]["TS_IMAGE_DIGEST"] == TIMESCALE_PINNED_DIGEST
    assert mssql_run_step["env"]["MSSQL_IMAGE_DIGEST"] == MSSQL_PINNED_DIGEST
    assert "timescale/timescaledb-ha:pg15" not in ts_text
    assert "mssql/server:2022-latest" not in mssql_text

    # Loopback-only published ports, isolated bridge subnets, zero inline DDL, always() teardown.
    for job_name, text, job in (
        ("timescaledb", ts_text, ts_job),
        ("mssql", mssql_text, mssql_job),
    ):
        assert "--network host" not in text and "--net=host" not in text, f"{job_name} uses host network"
        docker_run_match = re.search(r"docker run\b(?:[^\n]*\\\n)*[^\n]*", text)
        assert docker_run_match is not None, f"{job_name} missing docker run command"
        docker_run_cmd = docker_run_match.group(0)
        port_flags = re.findall(r"(?:-p|--publish)\s+(\S+)", docker_run_cmd)
        assert port_flags, f"{job_name} must publish an explicit loopback port"
        for binding in port_flags:
            assert binding.startswith("127.0.0.1:"), (
                f"{job_name} port binding must be loopback-only (got {binding!r})"
            )
        assert '--label "munbon.lab.owner=' in docker_run_cmd, (
            f"{job_name} docker run must set munbon.lab.owner ownership label"
        )
        assert re.search(r"--subnet\s+172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+/\d+", text), (
            f"{job_name} must create an isolated 172.16.0.0/12 Docker bridge subnet"
        )
        assert "CREATE TABLE" not in text.upper(), f"{job_name} duplicates table DDL in YAML"
        assert "CREATE SCHEMA" not in text.upper(), f"{job_name} duplicates schema DDL in YAML"
        assert "git -C" in text and "rev-parse HEAD" in text
        assert any(
            isinstance(s, dict) and s.get("if") == "always()" and "docker rm -f" in str(s.get("run", ""))
            for s in job["steps"]
        ), f"{job_name} missing if: always() container cleanup"

    assert "tools/dev/fixtures/smartfarm_sensor_lab_schema.sql" in ts_text
    assert "tools/dev/fixtures/smartfarm_config_lab_schema.sql" in ts_text
    assert "tools/dev/fixtures/smartfarm_mssql_lab_schema.sql" in mssql_text
    assert "sqlcmd" not in mssql_text
    assert "String.fromCharCode" not in mssql_text

    # Execute the ACTUAL extracted <<'PY' profile generators from service-quality-gates.yml
    # and validate their generated JSON directly through P06-L's load_and_validate_profile().
    fake_sha = "a" * 40
    ts_py = _extract_heredoc(ts_run_step["run"], "PY")
    mssql_py = _extract_heredoc(mssql_run_step["run"], "PY")
    ts_profile_path = tmp_path / "generated-ts-profile.json"
    mssql_profile_path = tmp_path / "generated-mssql-profile.json"
    pm2_lab_home = str(tmp_path / "runner-temp-pm2-lab")

    ts_gen = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            ts_py,
            str(ts_profile_path),
            fake_sha,
            ts_run_step["env"]["TS_OWNER"],
            ts_run_step["env"]["TS_CONTAINER"],
            ts_run_step["env"]["TS_IMAGE_DIGEST"],
            "/usr/bin/docker",
            "/usr/bin/psql",
            "/usr/local/bin",
            "/workspace/services/sensor-data/node_modules/.bin/pm2",
            pm2_lab_home,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ts_gen.returncode == 0, ts_gen.stderr
    mssql_gen = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            mssql_py,
            str(mssql_profile_path),
            fake_sha,
            mssql_run_step["env"]["MSSQL_OWNER"],
            mssql_run_step["env"]["MSSQL_CONTAINER"],
            mssql_run_step["env"]["MSSQL_IMAGE_DIGEST"],
            "/usr/bin/docker",
            "/usr/local/bin",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert mssql_gen.returncode == 0, mssql_gen.stderr

    for suite in ("sensor", "smartfarm", "smartfarm-preflight"):
        p06l.load_and_validate_profile(ts_profile_path, suite, fake_sha)
    p06l.load_and_validate_profile(mssql_profile_path, "smartfarm-mssql", fake_sha)

    ts_profile = json.loads(ts_profile_path.read_text(encoding="utf-8"))
    mssql_profile = json.loads(mssql_profile_path.read_text(encoding="utf-8"))
    assert ts_profile["owner_marker"] == ts_run_step["env"]["TS_OWNER"]
    assert mssql_profile["owner_marker"] == mssql_run_step["env"]["MSSQL_OWNER"]
    assert ts_profile["targets"]["sensor"]["pm2_home"] == pm2_lab_home
    assert ts_profile["targets"]["sensor"]["pm2_target"] == "sensor-data-lab-dummy"

    ts_other_scripts = [
        s["run"]
        for s in ts_job["steps"]
        if isinstance(s, dict)
        and isinstance(s.get("run"), str)
        and s is not ts_run_step
        and s is not ts_teardown_step
    ]
    mssql_other_scripts = [
        s["run"]
        for s in mssql_job["steps"]
        if isinstance(s, dict)
        and isinstance(s.get("run"), str)
        and s is not mssql_run_step
    ]

    # Cross-check Docker bindings, PM2 isolation, psql/node-mssql bootstrap, and DSNs across ALL steps.
    _validate_bootstrap_destinations(
        ts_run_script,
        ts_teardown_script,
        ts_other_scripts,
        ts_run_step["env"],
        mssql_run_script,
        mssql_other_scripts,
        mssql_run_step["env"],
        ts_profile,
        mssql_profile,
        p06l,
    )

    # Mutation proofs: all off-loopback, step-wide, chained, PM2-isolation, Docker-label/quoting,
    # published-port, and trailing psql overrides must fail.
    db_mutations: list[tuple[str, str, str, str]] = [
        (
            "first psql -h off-loopback",
            ts_run_script.replace("-h 127.0.0.1 -p 15439", "-h 192.0.2.10 -p 15439", 1),
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "trailing psql -h off-loopback override",
            ts_run_script.replace(
                '-d postgres -At -c "SELECT 1"',
                '-d postgres -h 192.0.2.10 -At -c "SELECT 1"',
                1,
            ),
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "chained && psql off-loopback command on same line",
            ts_run_script.replace(
                '-c "CREATE DATABASE ${db};"',
                '-c "CREATE DATABASE ${db};" && psql -h 192.0.2.10 -p 15439 -U postgres -c "SELECT 1"',
                1,
            ),
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "off-loopback psql inserted in TimescaleDB teardown step",
            ts_run_script,
            ts_teardown_script + '\npsql -h 192.0.2.10 -p 15439 -U postgres -c "SELECT 1"\n',
            mssql_run_script,
        ),
        (
            "commented heredoc followed by executable off-loopback psql (R4-H1 paired)",
            ts_run_script
            + "\n# psql <<'SQL'\npsql -h 192.0.2.31 -p 15439 -d postgres <<'SQL'\nSELECT 1;\nSQL\n",
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "executable off-loopback psql heredoc without preceding comment (R4-H1 paired)",
            ts_run_script
            + "\npsql -h 192.0.2.31 -p 15439 -d postgres <<'SQL'\nSELECT 1;\nSQL\n",
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "quoted heredoc lookalike followed by executable off-loopback psql (R4-H1)",
            ts_run_script
            + "\necho \"note <<'SQL'\"\npsql -h 192.0.2.31 -p 15439 -d postgres <<'SQL'\nSELECT 1;\nSQL\n",
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "env-wrapped off-loopback psql invocation (R4-H1)",
            ts_run_script + '\nenv psql -h 192.0.2.31 -p 15439 -d postgres -c "SELECT 1"\n',
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "comment ending in backslash before executable off-loopback psql (R5-H1)",
            ts_run_script
            + "\n# harmless comment \\\npsql -h 192.0.2.31 -p 15439 -d postgres <<'SQL'\nSELECT 1;\nSQL\n",
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "multiline quoted heredoc lookalike before executable off-loopback psql (R5-H1)",
            ts_run_script
            + "\necho \"line1\n<<'SQL'\"\npsql -h 192.0.2.31 -p 15439 -d postgres <<'SQL'\nSELECT 1;\nSQL\n",
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "unquoted heredoc with executable command substitution (R5-H1)",
            ts_run_script
            + "\ncat <<SQL\n$(psql -h 192.0.2.31 -p 15439 -d postgres -c 'SELECT 1')\nSQL\n",
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "removing PM2_HOME assignment on start",
            ts_run_script.replace('PM2_HOME="$PM2_LAB_HOME" "$PM2_BIN" start', '"$PM2_BIN" start', 1),
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "removing PM2_HOME assignment on teardown",
            ts_run_script,
            ts_teardown_script.replace('PM2_HOME="$PM2_LAB_HOME" "$PM2_BIN" kill', '"$PM2_BIN" kill', 1),
            mssql_run_script,
        ),
        (
            "env-wrapped operator PM2 kill before legitimate teardown kill (R4-H2)",
            ts_run_script,
            ts_teardown_script.replace(
                'PM2_HOME="$PM2_LAB_HOME" "$PM2_BIN" kill',
                'env PM2_HOME="/var/tmp/operator-pm2" "$PM2_BIN" kill\n  PM2_HOME="$PM2_LAB_HOME" "$PM2_BIN" kill',
                1,
            ),
            mssql_run_script,
        ),
        (
            "quoted export PM2_LAB_HOME targeting operator directory (R4-H2)",
            ts_run_script + '\nexport "PM2_LAB_HOME=/var/tmp/operator-pm2"\n',
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "comment ending in backslash before PM2 operator wrapper in teardown (R5-H2)",
            ts_run_script,
            ts_teardown_script.replace(
                'PM2_HOME="$PM2_LAB_HOME" "$PM2_BIN" kill',
                '# cleanup note \\\n  env PM2_HOME="/var/tmp/operator-pm2" "$PM2_BIN" kill\n  PM2_HOME="$PM2_LAB_HOME" "$PM2_BIN" kill',
                1,
            ),
            mssql_run_script,
        ),
        (
            "comment ending in backslash before quoted export PM2_LAB_HOME (R5-H2)",
            ts_run_script + '\n# harmless note \\\nexport "PM2_LAB_HOME=/var/tmp/operator-pm2"\n',
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "wrong PM2 --name target with expected target elsewhere in args (R4-H2)",
            ts_run_script.replace(
                "--name sensor-data-lab-dummy -- -c 'while :; do sleep 60; done'",
                "--name wrong-target -- -c 'echo sensor-data-lab-dummy'",
                1,
            ),
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "redirecting PM2_LAB_HOME to $HOME/.pm2",
            ts_run_script.replace(
                'PM2_LAB_HOME="${RUNNER_TEMP}/p06h-pm2-lab"',
                'PM2_LAB_HOME="$HOME/.pm2"',
                1,
            ),
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "subsequent export PM2_HOME targeting operator directory",
            ts_run_script + '\nexport PM2_HOME="/var/tmp/operator-pm2"\n',
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "PM2_LAB_HOME path traversal outside RUNNER_TEMP",
            ts_run_script.replace(
                'PM2_LAB_HOME="${RUNNER_TEMP}/p06h-pm2-lab"',
                'PM2_LAB_HOME="${RUNNER_TEMP}/.."',
                1,
            ),
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "passing wrong 10th arg to <<'PY' profile generator",
            ts_run_script.replace(
                '"$PM2_BIN" "$PM2_LAB_HOME" <<\'PY\'',
                '"$PM2_BIN" "/tmp/wrong-pm2" <<\'PY\'',
                1,
            ),
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "single-quoted TimescaleDB Docker --name variable",
            ts_run_script.replace('--name "$TS_CONTAINER"', "--name '$TS_CONTAINER'", 1),
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "single-quoted MSSQL Docker --name variable",
            ts_run_script,
            ts_teardown_script,
            mssql_run_script.replace('--name "$MSSQL_CONTAINER"', "--name '$MSSQL_CONTAINER'", 1),
        ),
        (
            "second unvalidated docker run in TimescaleDB step",
            ts_run_script + "\ndocker run -d -p 0.0.0.0:9999:5432 alpine\n",
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "second docker run inside command substitution cid=$(docker run ...) (R3-L1)",
            ts_run_script + "\ncid=$(docker run -d alpine)\n",
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "second docker run prefixed by env (R3-L1)",
            ts_run_script + "\nenv docker run -d alpine\n",
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "comment ending in backslash before cid=$(docker run ...) (R5/R3-L1)",
            ts_run_script + "\n# harmless note \\\ncid=$(docker run -d alpine)\n",
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "comment ending in backslash before env docker run (R5/R3-L1)",
            ts_run_script + "\n# harmless note \\\nenv docker run -d alpine\n",
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "changing TimescaleDB Docker --label owner value",
            ts_run_script.replace(
                '--label "munbon.lab.owner=${TS_OWNER}"',
                '--label "munbon.lab.owner=wrong-owner"',
                1,
            ),
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "changing MSSQL Docker --label owner value",
            ts_run_script,
            ts_teardown_script,
            mssql_run_script.replace(
                '--label "munbon.lab.owner=${MSSQL_OWNER}"',
                '--label "munbon.lab.owner=wrong-owner"',
                1,
            ),
        ),
        (
            "changing published TimescaleDB host port to 15438",
            ts_run_script.replace("-p 127.0.0.1:15439:5432", "-p 127.0.0.1:15438:5432", 1),
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "off-loopback TimescaleDB DSN host",
            ts_run_script.replace("@127.0.0.1:15439/sensor_data_lab", "@192.0.2.10:15439/sensor_data_lab", 1),
            ts_teardown_script,
            mssql_run_script,
        ),
        (
            "off-loopback node-mssql server host",
            ts_run_script,
            ts_teardown_script,
            mssql_run_script.replace('server: "127.0.0.1"', 'server: "192.0.2.20"', 1),
        ),
    ]
    for desc, m_ts_run, m_ts_td, m_mssql_run in db_mutations:
        assert (m_ts_run, m_ts_td, m_mssql_run) != (
            ts_run_script,
            ts_teardown_script,
            mssql_run_script,
        ), f"DB mutation proof {desc!r} was a no-op"
        failed = False
        try:
            _validate_bootstrap_destinations(
                m_ts_run,
                m_ts_td,
                ts_other_scripts,
                ts_run_step["env"],
                m_mssql_run,
                mssql_other_scripts,
                mssql_run_step["env"],
                ts_profile,
                mssql_profile,
                p06l,
            )
        except (AssertionError, p06l.QualificationError):
            failed = True
        assert failed, f"DB isolation mutation unexpectedly survived: {desc}"


def test_notification_jobs_cannot_use_real_recipients():
    """V2 P06-H #5: daily-chart-notifier hosted job uses Node 22 and enforces loopback/synthetic recipients."""
    wf = _load_yaml(SERVICE_GATES)
    job = wf["jobs"]["daily-chart-notifier-gates"]

    node_steps = [
        s for s in job["steps"] if isinstance(s, dict) and str(s.get("uses", "")).startswith("actions/setup-node@")
    ]
    assert len(node_steps) == 1
    assert str(node_steps[0]["with"]["node-version"]) == "22"

    forbidden_env_keys = {
        "EMAIL_TO",
        "SMTP_HOST",
        "SMTP_PORT",
        "SMTP_USER",
        "SMTP_PASS",
        "SMTP_FROM",
        "SSH_HOST",
        "SSH_USER",
        "SSH_KEY_PATH",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_CHAT_ID",
        "RUN_IMMEDIATELY",
    }
    # Check workflow-level, job-level, and step-level env inheritance.
    all_env_keys = set((wf.get("env") or {}).keys()) | set((job.get("env") or {}).keys())
    all_text_parts: list[str] = []
    for step in job["steps"]:
        if isinstance(step, dict):
            all_env_keys.update((step.get("env") or {}).keys())
            if isinstance(step.get("run"), str):
                all_text_parts.append(step["run"])
    combined = "\n".join(all_text_parts)

    assert not (all_env_keys & forbidden_env_keys), (
        f"notification job sets forbidden live env keys: {sorted(all_env_keys & forbidden_env_keys)}"
    )
    for forbidden_fragment in (
        "smtp.gmail.com",
        "gmail.com",
        "npm start",
        "node dist/index.js",
        "RUN_IMMEDIATELY",
        "EMAIL_TO=",
        "SMTP_USER=",
        "SMTP_PASS=",
        "SSH_HOST=",
        "TELEGRAM_",
        "secrets.",
    ):
        assert forbidden_fragment not in combined, (
            f"notification job must not contain {forbidden_fragment!r}"
        )

    emails = re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", combined)
    assert emails == [], f"notification job contains unexpected email literal(s): {emails}"

    for required_cmd in (
        "npm ci --ignore-scripts",
        "npm run type-check",
        "npm run lint",
        "npm run format:check",
        "TZ=UTC npm test",
        "TZ=Asia/Bangkok npm test",
        "node scripts/build-clean.mjs",
        "npm run test:artifact",
        "npm run test:integration",
    ):
        assert required_cmd in combined, f"missing required notifier command: {required_cmd}"

    # Verify the actual integration fixture's parsed SMTP/SSH/email/dashboard config.
    spec_text = (ROOT / "services/daily-chart-notifier/test/integration/report-flow.spec.ts").read_text(
        encoding="utf-8"
    )
    _validate_notifier_integration_config(spec_text)

    # Mutation proofs: mutating SMTP/SSH host, recipient, dashboard URL, dashboard baseUrl,
    # or dashboard server.listen bind address must fail.
    notifier_mutations: list[tuple[str, str]] = [
        (
            "external SMTP host",
            spec_text.replace('host: "127.0.0.1",', 'host: "smtp.external.invalid",', 1),
        ),
        (
            "external email recipient",
            spec_text.replace('to: "ops@example.local"', 'to: "ops@external.invalid"', 1),
        ),
        (
            "external SSH host",
            spec_text.replace(
                'host: "127.0.0.1",\n        port: sshServer.port,',
                'host: "ssh.external.invalid",\n        port: sshServer.port,',
                1,
            ),
        ),
        (
            "external moistureUrl",
            spec_text.replace(
                "${dashboard.baseUrl}/moisture.html",
                "https://dashboard.external.invalid/moisture.html",
                1,
            ),
        ),
        (
            "external startDashboardServer baseUrl",
            spec_text.replace(
                "baseUrl: `http://127.0.0.1:${port}`",
                "baseUrl: `https://dashboard.external.invalid`",
                1,
            ),
        ),
        (
            "startDashboardServer bind address 0.0.0.0",
            spec_text.replace(
                'await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));\n'
                "  const { port } = server.address() as AddressInfo;\n\n"
                "  return {\n"
                "    baseUrl:",
                'await new Promise<void>((resolve) => server.listen(0, "0.0.0.0", resolve));\n'
                "  const { port } = server.address() as AddressInfo;\n\n"
                "  return {\n"
                "    baseUrl:",
                1,
            ),
        ),
    ]
    for desc, mutated_spec in notifier_mutations:
        assert mutated_spec != spec_text, f"notifier mutation proof {desc!r} was a no-op"
        failed = False
        try:
            _validate_notifier_integration_config(mutated_spec)
        except AssertionError:
            failed = True
        assert failed, f"notification safety mutation unexpectedly survived: {desc}"


def test_missing_fixture_is_blocked_not_passed_or_skipped(tmp_path: Path):
    """V2 P06-H #6: missing DB fixtures or missing/broken Chrome binary fail closed (BLOCKED), never pass or skip."""
    wf = _load_yaml(SERVICE_GATES)

    # 1. TimescaleDB fixture precheck fails closed with BLOCKED when SQL fixtures are missing or empty.
    ts_precheck = _find_step(wf["jobs"]["disposable-db-timescaledb-gates"], "Verify required disposable DB fixtures")
    empty_ws = tmp_path / "ws-missing-ts"
    empty_ws.mkdir()
    res_ts_missing = subprocess.run(
        ["bash", "-c", ts_precheck["run"]],
        cwd=str(empty_ws),
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GITHUB_WORKSPACE": str(empty_ws)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_ts_missing.returncode != 0
    assert "BLOCKED" in res_ts_missing.stderr

    (empty_ws / "tools/dev/fixtures").mkdir(parents=True)
    (empty_ws / "tools/dev/fixtures/smartfarm_sensor_lab_schema.sql").write_text("", encoding="utf-8")
    (empty_ws / "tools/dev/fixtures/smartfarm_config_lab_schema.sql").write_text("-- ok\n", encoding="utf-8")
    res_ts_empty = subprocess.run(
        ["bash", "-c", ts_precheck["run"]],
        cwd=str(empty_ws),
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GITHUB_WORKSPACE": str(empty_ws)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_ts_empty.returncode != 0
    assert "BLOCKED" in res_ts_empty.stderr

    # 2. MSSQL fixture precheck fails closed with BLOCKED when fixture is missing or empty.
    mssql_precheck = _find_step(wf["jobs"]["disposable-db-mssql-gate"], "Verify required disposable MSSQL fixture")
    empty_mssql_ws = tmp_path / "ws-missing-mssql"
    empty_mssql_ws.mkdir()
    res_mssql_missing = subprocess.run(
        ["bash", "-c", mssql_precheck["run"]],
        cwd=str(empty_mssql_ws),
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GITHUB_WORKSPACE": str(empty_mssql_ws)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_mssql_missing.returncode != 0
    assert "BLOCKED" in res_mssql_missing.stderr

    # 3. Notifier Chrome probe fails closed with BLOCKED when absent OR when only a broken Snap stub exists.
    chrome_step = _find_step(wf["jobs"]["daily-chart-notifier-gates"], "Resolve runnable Chromium/Chrome executable")
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    stub = fake_bin / "chromium-browser"
    stub.write_text("#!/bin/sh\necho 'snap stub broken' >&2\nexit 1\n", encoding="utf-8")
    stub.chmod(stat.S_IRWXU)
    gh_env_file = tmp_path / "github_env.txt"
    gh_env_file.write_text("", encoding="utf-8")

    res_chrome_stub = subprocess.run(
        ["/bin/bash", "-c", chrome_step["run"]],
        cwd=str(tmp_path),
        env={"PATH": str(fake_bin), "GITHUB_ENV": str(gh_env_file)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_chrome_stub.returncode != 0
    assert "BLOCKED" in res_chrome_stub.stderr
    assert gh_env_file.read_text(encoding="utf-8") == ""

    good_chrome = fake_bin / "google-chrome"
    good_chrome.write_text("#!/bin/sh\necho 'Google Chrome 130.0.0.0'\nexit 0\n", encoding="utf-8")
    good_chrome.chmod(stat.S_IRWXU)
    res_chrome_ok = subprocess.run(
        ["/bin/bash", "-c", chrome_step["run"]],
        cwd=str(tmp_path),
        env={"PATH": str(fake_bin), "GITHUB_ENV": str(gh_env_file)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_chrome_ok.returncode == 0, res_chrome_ok.stderr
    assert f"PUPPETEER_EXECUTABLE_PATH={good_chrome}" in gh_env_file.read_text(encoding="utf-8")

    # 4. P06-L runner exits non-zero (rc=2, BLOCKED) when profile/fixture prerequisite is absent.
    bad_p06l = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            str(RUNNER),
            "--profile",
            str(tmp_path / "nonexistent-profile.json"),
            "--suite",
            "smartfarm",
            "--evidence-dir",
            str(tmp_path / "ev"),
            "--repo",
            str(ROOT),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad_p06l.returncode == 2
    assert "BLOCKED" in bad_p06l.stderr


def test_touched_p06h_artifacts_pass_secret_scanner_with_zero_blocked(tmp_path: Path):
    """Guard against secret-scanner regressions across all 9 P06-H artifacts (incl. Coding Log)."""
    scanner = _load_module("_p06h_scanner", SCANNER)
    head_oid = _git(ROOT, "rev-parse", "HEAD")
    policy = scanner._load_policy(ROOT, head_oid, object_id_length=len(head_oid))
    targets_zero_total = (
        ".github/workflows/service-quality-gates.yml",
        ".github/workflows/ci-required-gate.yml",
        "tools/ci/detect_changed_suites.py",
        "tests/ci/test_workflow_contracts.py",
        "tests/planning/test_ci_required_gate.py",
        "tests/planning/test_repo_hygiene_manifest.py",
        "CLAUDE.md",
        str(CODING_LOG.relative_to(ROOT)),
    )
    blocked = _scan_zero_total_targets(scanner, ROOT, targets_zero_total, policy)
    assert blocked == [], f"blocked secret-scan findings in P06-H artifacts: {blocked}"

    # Authoritative merge-base comparison & step scan — all raw workflow/step bytes stay strictly
    # inside private helper frames that return BEFORE any assertion executes.
    cp_rel = ".github/workflows/control-plane-hardening-tests.yml"
    base_oid = _resolve_comparison_merge_base(ROOT)
    step_blocked, added_summary, error_code = _scan_control_plane_workflow_sanitized(
        scanner, ROOT, cp_rel, base_oid, policy
    )
    _assert_control_plane_scan_clean(cp_rel, step_blocked, added_summary, error_code)

    # Self-checks (R2-H1): structured YAML mutations AND structural failure paths (missing ledger step,
    # invalid non-dict YAML root, malformed YAML) MUST fail closed WITHOUT disclosing raw blocked values
    # in assertion text OR pytest --showlocals tracebacks.
    probe_parts = ("AK", "IA", "0123456789", "ABCDEF")
    probe_step_blocked, probe_added, probe_err = _scan_control_plane_workflow_sanitized(
        scanner, ROOT, cp_rel, base_oid, policy, structured_probe_parts=probe_parts
    )
    assert probe_err is None
    assert probe_step_blocked, "structured YAML ledger-step blocked credential was not detected"
    with pytest.raises(AssertionError) as excinfo:
        _assert_no_new_blocked_findings(cp_rel, probe_added)
    _assert_exc_redacts_marker(excinfo, probe_parts, "(rule, count):")

    # R2-H1 structural probe (a): workflow marker + renamed/missing ledger step ("missing_ledger_step").
    miss_step_blocked, miss_added, miss_err = _scan_control_plane_workflow_sanitized(
        scanner,
        ROOT,
        cp_rel,
        base_oid,
        policy,
        structured_probe_parts=probe_parts,
        probe_mode="missing_ledger_step",
    )
    assert miss_err == "missing_ledger_step"
    with pytest.raises(AssertionError) as miss_excinfo:
        _assert_control_plane_scan_clean(cp_rel, miss_step_blocked, miss_added, miss_err)
    _assert_exc_redacts_marker(miss_excinfo, probe_parts, "missing_ledger_step")

    # R2-H1 structural probe (b): invalid non-dict YAML document containing blocked marker.
    root_step_blocked, root_added, root_err = _scan_control_plane_workflow_sanitized(
        scanner,
        ROOT,
        cp_rel,
        base_oid,
        policy,
        structured_probe_parts=probe_parts,
        probe_mode="invalid_workflow_yaml_root",
    )
    assert root_err == "invalid_workflow_yaml_root"
    with pytest.raises(AssertionError) as root_excinfo:
        _assert_control_plane_scan_clean(cp_rel, root_step_blocked, root_added, root_err)
    _assert_exc_redacts_marker(root_excinfo, probe_parts, "invalid_workflow_yaml_root")

    # R2-H1 structural probe (c): malformed YAML syntax containing blocked marker.
    syntax_step_blocked, syntax_added, syntax_err = _scan_control_plane_workflow_sanitized(
        scanner,
        ROOT,
        cp_rel,
        base_oid,
        policy,
        structured_probe_parts=probe_parts,
        probe_mode="invalid_workflow_yaml",
    )
    assert syntax_err == "invalid_workflow_yaml"
    with pytest.raises(AssertionError) as syntax_excinfo:
        _assert_control_plane_scan_clean(cp_rel, syntax_step_blocked, syntax_added, syntax_err)
    _assert_exc_redacts_marker(syntax_excinfo, probe_parts, "invalid_workflow_yaml")

    # R2-H1 structural probe (d): invalid UTF-8 bytes containing blocked marker must return
    # immediately without invoking scanner._classify_blob (no ScanFailure with raw locals).
    utf8_step_blocked, utf8_added, utf8_err = _scan_control_plane_workflow_sanitized(
        scanner,
        ROOT,
        cp_rel,
        base_oid,
        policy,
        structured_probe_parts=probe_parts,
        probe_mode="invalid_workflow_utf8",
    )
    assert utf8_err == "invalid_workflow_utf8"
    with pytest.raises(AssertionError) as utf8_excinfo:
        _assert_control_plane_scan_clean(cp_rel, utf8_step_blocked, utf8_added, utf8_err)
    _assert_exc_redacts_marker(utf8_excinfo, probe_parts, "invalid_workflow_utf8")

    # R2-H1 structural probe (e): impossible YAML calendar date (yaml.safe_load ValueError)
    # containing blocked marker must return sanitized error_code without raw locals.
    date_step_blocked, date_added, date_err = _scan_control_plane_workflow_sanitized(
        scanner,
        ROOT,
        cp_rel,
        base_oid,
        policy,
        structured_probe_parts=probe_parts,
        probe_mode="invalid_workflow_yaml_date",
    )
    assert date_err == "invalid_workflow_yaml_constructor"
    with pytest.raises(AssertionError) as date_excinfo:
        _assert_control_plane_scan_clean(cp_rel, date_step_blocked, date_added, date_err)
    _assert_exc_redacts_marker(date_excinfo, probe_parts, "invalid_workflow_yaml_constructor")

    # Self-check (R2-M1): missing merge-base MUST fail closed rather than silently skipping.
    no_base_repo = tmp_path / "no-base-repo"
    no_base_repo.mkdir()
    _git(no_base_repo, "init", "--initial-branch=feature-only")
    _git(no_base_repo, "config", "user.name", "MergeBase Test")
    _git(no_base_repo, "config", "user.email", "mb@example.invalid")
    (no_base_repo / "a.txt").write_text("x\n", encoding="utf-8")
    _git(no_base_repo, "add", "a.txt")
    _git(no_base_repo, "commit", "-m", "init")
    mb_failed = False
    try:
        _resolve_comparison_merge_base(no_base_repo)
    except AssertionError as exc:
        mb_failed = "BLOCKED" in str(exc)
    assert mb_failed, "missing origin/main and main merge-base did not fail closed"

    # Fallback to local `main` when `origin/main` is absent must still resolve cleanly.
    _git(no_base_repo, "branch", "main")
    assert _resolve_comparison_merge_base(no_base_repo) == _git(no_base_repo, "rev-parse", "main")
