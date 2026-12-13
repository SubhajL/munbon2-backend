"""Blocking CI secret-scan gate over immutable base/head Git commits.

Note on renames: Git tree diffs run with ``diff.renames=false``, so moving a
blocked line to a new file path is treated fail-closed as ``new-blocked`` at
the destination path.

Note on redacted paths: because ``ci_gate`` consumes redacted scanner JSON
reports, sensitive filenames normalize to ``[redacted-path]``. On
``pull_request``, any redacted finding in commit history fails closed; on
``push`` (where history is skipped), redacted paths use aggregate endpoint
counts rather than per-line keys.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import hashlib
import hmac
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from types import ModuleType
from typing import Mapping, Sequence

ZERO_TOLERANCE_RULES = frozenset({"legacy-password", "aws-access-key", "private-key"})
SCAN_TIMEOUT_SECONDS = 900.0
GIT_TIMEOUT_SECONDS = 60.0
REDACTED_PATH = "[redacted-path]"
BASELINE_PATH = ".security/full-tree-baseline.txt"
VALID_BLOB_MODES = frozenset({"100644", "100755"})
_REDACTED_LABEL_RE = re.compile(r"^(?:\./)?\[redacted-path(?::[1-9][0-9]*)?\]\Z")
_ERROR_CODE_RE = re.compile(r"[A-Z0-9_]+")
_RULE_RE = re.compile(r"[a-z0-9-]+")
_HEX_OID_RE = re.compile(r"[0-9a-f]+")

LineIdentityKey = tuple[str, str, bytes]


class GateError(Exception):
    """Fail-closed operational or contract error (exit code 2)."""


@dataclass(frozen=True, order=True)
class GateFinding:
    """One blocking gate violation reported without secret values."""

    kind: str
    file: str
    rule: str
    count: int


@dataclass(frozen=True)
class _ParsedArgs:
    command: str
    repo: str
    base: str
    head: str
    event: str


def _reject_json_constant(_value: str) -> object:
    raise GateError("invalid JSON constant in scanner output")


def _load_scanner(scanner_path: Path | None = None) -> ModuleType:
    """Load the sibling scanner module for shared baseline and decode rules."""

    target = (
        Path(__file__).resolve().with_name("scan_tracked_secrets.py")
        if scanner_path is None
        else scanner_path
    )
    if not target.is_file():
        raise GateError("missing sibling scanner")
    spec = importlib.util.spec_from_file_location("s01_scan_tracked_secrets", target)
    if spec is None or spec.loader is None:
        raise GateError("unable to load sibling scanner")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        sys.modules.pop(spec.name, None)
        raise GateError("failed to initialize sibling scanner") from exc
    return module


def _git_env() -> dict[str, str]:
    """Return a deterministic Git environment free of inherited GIT_* overrides."""

    environment = {
        key: value for key, value in os.environ.items() if not key.startswith("GIT_")
    }
    environment.update(
        {
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_SYSTEM": os.devnull,
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_PAGER": "cat",
            "GIT_TERMINAL_PROMPT": "0",
            "LC_ALL": "C",
            "LANG": "C",
        }
    )
    return environment


def _git(
    repo: Path,
    arguments: Sequence[str],
    *,
    timeout: float = GIT_TIMEOUT_SECONDS,
) -> bytes:
    """Run one bounded non-shell Git command and hide diagnostics."""

    command = [
        "git",
        "--no-replace-objects",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.commitGraph=false",
        "-c",
        "diff.external=",
        "-c",
        "diff.renames=false",
        "-C",
        str(repo),
        *arguments,
    ]
    try:
        result = subprocess.run(
            command,
            cwd=str(repo),
            env=_git_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
        )
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise GateError("git command failed") from exc
    if result.returncode != 0:
        raise GateError("git command failed")
    return result.stdout


def _is_full_oid(value: str) -> bool:
    return (
        len(value) in {40, 64}
        and _HEX_OID_RE.fullmatch(value) is not None
        and value != "0" * len(value)
    )


def _resolve_commit(repo: Path, ref: str) -> str:
    """Resolve a ref to a full lowercase commit OID."""

    if not ref or "\x00" in ref:
        raise GateError("invalid commit reference")
    stdout = _git(
        repo, ["rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"]
    )
    commit = stdout.decode("ascii", errors="strict").rstrip("\n")
    if not _is_full_oid(commit):
        raise GateError("invalid commit reference")
    return commit


def _tree_blob_oids(repo: Path, commit: str) -> dict[str, str]:
    """Return path -> blob OID for all regular file blobs in a commit tree."""

    raw = _git(repo, ["ls-tree", "-r", "-z", "--full-tree", commit])
    entries: dict[str, str] = {}
    for record in raw.split(b"\0"):
        if not record:
            continue
        try:
            metadata, path_bytes = record.split(b"\t", 1)
            mode_bytes, kind_bytes, oid_bytes = metadata.split(b" ", 2)
            path = path_bytes.decode("utf-8")
            mode = mode_bytes.decode("ascii")
            kind = kind_bytes.decode("ascii")
            oid = oid_bytes.decode("ascii")
        except (ValueError, UnicodeDecodeError) as exc:
            raise GateError("malformed tree entry") from exc
        if kind == "blob" and mode in VALID_BLOB_MODES:
            if not _is_full_oid(oid):
                raise GateError("malformed tree entry")
            entries[path] = oid
    return entries


def _read_blob_bounded(repo: Path, oid: str, max_bytes: int) -> bytes:
    """Read a Git blob after verifying its size fits within max_bytes."""

    size_raw = _git(repo, ["cat-file", "-s", oid])
    try:
        size = int(size_raw.decode("ascii").strip())
    except (UnicodeDecodeError, ValueError) as exc:
        raise GateError("unable to read blob size") from exc
    if size < 0 or size > max_bytes:
        raise GateError("blob exceeds maximum allowed size")
    data = _git(repo, ["cat-file", "blob", oid])
    if len(data) != size:
        raise GateError("blob size mismatch")
    return data


def _load_head_baseline(
    repo: Path, head_sha: str, scanner: ModuleType
) -> frozenset[str]:
    """Load and parse head's baseline file via the sibling scanner."""

    raw = _git(repo, ["ls-tree", "-z", "--full-tree", head_sha, "--", BASELINE_PATH])
    records = [record for record in raw.split(b"\0") if record]
    if not records:
        return frozenset()
    if len(records) != 1:
        raise GateError("invalid baseline entry")
    try:
        metadata, path_bytes = records[0].split(b"\t", 1)
        mode_bytes, kind_bytes, oid_bytes = metadata.split(b" ", 2)
        path = path_bytes.decode("utf-8")
        mode = mode_bytes.decode("ascii")
        kind = kind_bytes.decode("ascii")
        oid = oid_bytes.decode("ascii")
    except (ValueError, UnicodeDecodeError) as exc:
        raise GateError("invalid baseline entry") from exc
    if (
        path != BASELINE_PATH
        or kind != "blob"
        or mode not in VALID_BLOB_MODES
        or not _is_full_oid(oid)
    ):
        raise GateError("invalid baseline entry")
    data = _read_blob_bounded(repo, oid, scanner.MAX_BLOB_SIZE)
    try:
        return scanner._parse_baseline(data)
    except scanner.ScanFailure as exc:
        raise GateError(f"invalid baseline: {exc.code}") from exc


def _validate_report(report: object, returncode: int) -> dict[str, object]:
    """Validate scanner report JSON shape and exit-code parity."""

    if not isinstance(report, dict) or set(report) != {"status", "findings", "errors"}:
        raise GateError("malformed scanner report shape")
    status = report["status"]
    findings = report["findings"]
    errors = report["errors"]
    if not isinstance(findings, list) or not isinstance(errors, list):
        raise GateError("malformed scanner report shape")
    if status == "error":
        codes = [
            item
            for item in errors
            if isinstance(item, str) and _ERROR_CODE_RE.fullmatch(item)
        ]
        detail = ",".join(codes) if codes else "error"
        raise GateError(f"scanner failed: {detail}")
    if status not in {"clean", "blocked"} or errors:
        raise GateError("malformed scanner report status")
    expected_code = 0 if status == "clean" else 1
    if returncode != expected_code:
        raise GateError("scanner exit code mismatch")

    has_blocked = False
    for row in findings:
        if not isinstance(row, dict) or set(row) != {
            "file",
            "line",
            "rule",
            "classification",
            "status",
        }:
            raise GateError("malformed scanner finding")
        file_val = row["file"]
        line_val = row["line"]
        rule_val = row["rule"]
        class_val = row["classification"]
        row_status = row["status"]
        if (
            not isinstance(file_val, str)
            or not file_val
            or type(line_val) is not int
            or line_val < 1
            or not isinstance(rule_val, str)
            or _RULE_RE.fullmatch(rule_val) is None
            or not isinstance(class_val, str)
            or row_status not in {"allowed", "blocked"}
        ):
            raise GateError("malformed scanner finding")
        if row_status == "blocked":
            has_blocked = True
    if has_blocked != (status == "blocked"):
        raise GateError("scanner status/findings mismatch")
    return report


def run_scan(
    scanner: Path,
    repo: Path,
    policy_ref: str,
    selector: Sequence[str],
    *,
    timeout: float = SCAN_TIMEOUT_SECONDS,
) -> dict[str, object]:
    """Execute the sibling scanner in isolated mode and validate its report."""

    if not scanner.is_file():
        raise GateError("missing scanner executable")
    command = [
        sys.executable,
        "-I",
        "-B",
        str(scanner),
        "--repo",
        str(repo),
        "--policy-ref",
        policy_ref,
        "--mode",
        *selector,
    ]
    try:
        result = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
        )
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise GateError("scanner execution failed") from exc

    if result.stderr:
        raise GateError("scanner emitted stderr")
    try:
        payload = result.stdout.decode("utf-8")
        report = json.loads(payload, parse_constant=_reject_json_constant)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise GateError("scanner produced invalid JSON") from exc
    return _validate_report(report, result.returncode)


def normalize_path(path: str) -> str:
    """Normalize per-origin redacted opaque labels to a single bucket."""

    return REDACTED_PATH if _REDACTED_LABEL_RE.fullmatch(path) else path


def blocked_counts(report: Mapping[str, object]) -> Counter[tuple[str, str]]:
    """Count blocked findings keyed by (normalized_file, rule)."""

    counts: Counter[tuple[str, str]] = Counter()
    findings = report["findings"]
    assert isinstance(findings, list)
    for row in findings:
        assert isinstance(row, dict)
        if row["status"] == "blocked":
            file_key = normalize_path(str(row["file"]))
            counts[(file_key, str(row["rule"]))] += 1
    return counts


def _group_non_redacted_lines(
    report: Mapping[str, object],
) -> dict[tuple[str, str], Counter[int]]:
    grouped: dict[tuple[str, str], Counter[int]] = {}
    findings = report["findings"]
    assert isinstance(findings, list)
    for row in findings:
        assert isinstance(row, dict)
        if row["status"] != "blocked":
            continue
        file_name = normalize_path(str(row["file"]))
        if file_name == REDACTED_PATH:
            continue
        pair = (file_name, str(row["rule"]))
        grouped.setdefault(pair, Counter())[int(row["line"])] += 1
    return grouped


def _blob_line_digests(
    repo: Path,
    oid: str,
    path: str,
    line_counts: Counter[int],
    scanner: ModuleType,
    run_salt: bytes,
    line_cache: dict[tuple[str, str], tuple[str, list[str] | None, bytes | None]],
) -> Counter[bytes]:
    """Compute salted HMAC-SHA256 digests matching scanner decoding semantics."""

    suffix = Path(path).suffix
    cache_key = (oid, suffix)
    cached = line_cache.get(cache_key)
    if cached is None:
        data = _read_blob_bounded(repo, oid, scanner.MAX_BLOB_SIZE)
        try:
            text = scanner._decode_scan_bytes(data)
            lines = [
                raw[:-1] if raw.endswith("\r") else raw for raw in text.split("\n")
            ]
            cached = ("text", lines, None)
        except scanner.ScanFailure as exc:
            if exc.code != "UNSUPPORTED_ENCODING":
                raise GateError(f"blob decode failed: {exc.code}") from exc
            signature = scanner._OPAQUE_SIGNATURES.get(suffix)
            if signature is None or not data.startswith(signature):
                raise GateError("unsupported opaque blob in diff") from exc
            opaque_digest = hmac.new(
                run_salt, b"opaque\0" + data, hashlib.sha256
            ).digest()
            cached = ("opaque", None, opaque_digest)
        line_cache[cache_key] = cached

    kind, lines, opaque_digest = cached
    digests: Counter[bytes] = Counter()
    if kind == "opaque":
        assert opaque_digest is not None
        for line_no, count in line_counts.items():
            if line_no != 1:
                raise GateError("invalid line number for opaque blob")
            digests[opaque_digest] += count
        return digests

    assert lines is not None
    for line_no, count in line_counts.items():
        if line_no < 1 or line_no > len(lines):
            raise GateError("finding line number out of bounds")
        payload = b"text\0" + lines[line_no - 1].encode("utf-8")
        digest = hmac.new(run_salt, payload, hashlib.sha256).digest()
        digests[digest] += count
    return digests


def _endpoint_line_keys(
    repo: Path,
    base_sha: str,
    head_sha: str,
    base_report: Mapping[str, object],
    head_report: Mapping[str, object],
    scanner: ModuleType,
    run_salt: bytes,
) -> tuple[Counter[LineIdentityKey], Counter[LineIdentityKey]]:
    """Build per-run salted line-identity key multisets for base and head."""

    base_grouped = _group_non_redacted_lines(base_report)
    head_grouped = _group_non_redacted_lines(head_report)
    base_keys: Counter[LineIdentityKey] = Counter()
    head_keys: Counter[LineIdentityKey] = Counter()

    for (path, rule), head_lines in head_grouped.items():
        if (path, rule) not in base_grouped:
            head_keys[(path, rule, b"")] += sum(head_lines.values())

    shared_pairs = sorted(set(base_grouped) & set(head_grouped))
    if not shared_pairs:
        return base_keys, head_keys

    base_oids = _tree_blob_oids(repo, base_sha)
    head_oids = _tree_blob_oids(repo, head_sha)
    line_cache: dict[tuple[str, str], tuple[str, list[str] | None, bytes | None]] = {}

    for path, rule in shared_pairs:
        base_lines = base_grouped[(path, rule)]
        head_lines = head_grouped[(path, rule)]
        base_oid = base_oids.get(path)
        head_oid = head_oids.get(path)
        if base_oid is None or head_oid is None:
            raise GateError("missing tree blob for reported finding")
        if base_oid == head_oid and base_lines == head_lines:
            continue
        base_digests = _blob_line_digests(
            repo,
            base_oid,
            path,
            base_lines,
            scanner,
            run_salt,
            line_cache,
        )
        head_digests = _blob_line_digests(
            repo,
            head_oid,
            path,
            head_lines,
            scanner,
            run_salt,
            line_cache,
        )
        for digest, count in base_digests.items():
            base_keys[(path, rule, digest)] += count
        for digest, count in head_digests.items():
            head_keys[(path, rule, digest)] += count

    return base_keys, head_keys


def new_blocked(
    base: Mapping[str, object],
    head: Mapping[str, object],
    history: Mapping[str, object] | None,
    *,
    base_line_keys: Counter[LineIdentityKey] | None = None,
    head_line_keys: Counter[LineIdentityKey] | None = None,
) -> list[GateFinding]:
    """Compute endpoint new-blocked and history-blocked gate violations."""

    if (base_line_keys is None) != (head_line_keys is None):
        raise GateError("incomplete line-identity keys")

    base_counts = blocked_counts(base)
    head_counts = blocked_counts(head)
    endpoint_deltas: Counter[tuple[str, str]] = Counter()

    if base_line_keys is not None and head_line_keys is not None:
        for (path, rule, _digest), count in (head_line_keys - base_line_keys).items():
            if path != REDACTED_PATH and count > 0:
                endpoint_deltas[(path, rule)] += count
        for (path, rule), head_count in head_counts.items():
            if path == REDACTED_PATH:
                delta = head_count - base_counts[(path, rule)]
                if delta > 0:
                    endpoint_deltas[(path, rule)] = delta
    else:
        for key, head_count in head_counts.items():
            delta = head_count - base_counts[key]
            if delta > 0:
                endpoint_deltas[key] = delta

    findings = [
        GateFinding("new-blocked", path, rule, delta)
        for (path, rule), delta in endpoint_deltas.items()
    ]
    reported_new = set(endpoint_deltas)

    if history is not None:
        history_counts = blocked_counts(history)
        for (path, rule), count in history_counts.items():
            if (path, rule) in reported_new:
                continue
            if path == REDACTED_PATH or base_counts[(path, rule)] == 0:
                findings.append(GateFinding("history-blocked", path, rule, count))

    return sorted(findings)


def full_tree_violations(
    head: Mapping[str, object],
    baseline: frozenset[str],
    *,
    redacted_baseline_paths: frozenset[str] = frozenset(),
) -> list[GateFinding]:
    """Compute zero-tolerance, unbaselined legacy-host, and stale-baseline issues."""

    zero_counts: Counter[tuple[str, str]] = Counter()
    host_counts: Counter[str] = Counter()
    legacy_host_files: set[str] = set()

    raw_findings = head["findings"]
    assert isinstance(raw_findings, list)
    for row in raw_findings:
        assert isinstance(row, dict)
        raw_file = str(row["file"])
        norm_file = normalize_path(raw_file)
        rule = str(row["rule"])
        status = str(row["status"])
        if rule == "legacy-host":
            legacy_host_files.add(norm_file)
            if status == "blocked":
                host_counts[norm_file] += 1
        elif status == "blocked" and rule in ZERO_TOLERANCE_RULES:
            zero_counts[(norm_file, rule)] += 1

    violations = [
        GateFinding("zero-tolerance", path, rule, count)
        for (path, rule), count in zero_counts.items()
    ]
    for path, count in host_counts.items():
        violations.append(GateFinding("legacy-host", path, "legacy-host", count))
    stale_redacted_count = 0
    for path in baseline:
        if path in redacted_baseline_paths:
            if REDACTED_PATH not in legacy_host_files:
                stale_redacted_count += 1
        elif path not in legacy_host_files:
            violations.append(GateFinding("stale-baseline", path, "legacy-host", 1))
    if stale_redacted_count > 0:
        violations.append(
            GateFinding(
                "stale-baseline", REDACTED_PATH, "legacy-host", stale_redacted_count
            )
        )

    return sorted(violations)


def _parse_args(argv: list[str] | None) -> _ParsedArgs | None:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments in (["--help"], ["-h"]):
        sys.stdout.write(
            "usage: ci_gate.py {diff|full-tree} --repo ROOT --base COMMIT "
            "--head COMMIT [--event {pull_request|push}]\n"
        )
        return None
    if not arguments or arguments[0] not in {"diff", "full-tree"}:
        raise GateError("invalid arguments")
    command = arguments[0]
    option_names = {"--repo", "--base", "--head", "--event"}
    values: dict[str, str] = {}
    index = 1
    while index < len(arguments):
        option = arguments[index]
        if option not in option_names or index + 1 >= len(arguments):
            raise GateError("invalid arguments")
        value = arguments[index + 1]
        if not value or "\x00" in value or value.startswith("-") or option in values:
            raise GateError("invalid arguments")
        values[option] = value
        index += 2
    if {"--repo", "--base", "--head"} - set(values):
        raise GateError("missing required arguments")
    event = values.get("--event", "pull_request")
    if event not in {"pull_request", "push"}:
        raise GateError("invalid event")
    return _ParsedArgs(
        command=command,
        repo=values["--repo"],
        base=values["--base"],
        head=values["--head"],
        event=event,
    )


def _format_violation(finding: GateFinding) -> str:
    return (
        f"{finding.kind}\t{json.dumps(finding.file, ensure_ascii=True)}\t"
        f"{finding.rule}\t{finding.count}\n"
    )


def _run_gate(parsed: _ParsedArgs) -> tuple[list[GateFinding], str]:
    repo_path = Path(parsed.repo).resolve()
    if not repo_path.is_dir():
        raise GateError("invalid repository path")

    scanner_path = Path(__file__).resolve().with_name("scan_tracked_secrets.py")
    scanner = _load_scanner(scanner_path)
    base_sha = _resolve_commit(repo_path, parsed.base)
    head_sha = _resolve_commit(repo_path, parsed.head)

    if parsed.command == "diff":
        base_report = run_scan(
            scanner_path, repo_path, base_sha, ["tree", "--ref", base_sha]
        )
        head_report = run_scan(
            scanner_path, repo_path, base_sha, ["tree", "--ref", head_sha]
        )
        history_report = (
            run_scan(
                scanner_path,
                repo_path,
                base_sha,
                ["range", "--base", base_sha, "--head", head_sha],
            )
            if parsed.event == "pull_request"
            else None
        )
        base_keys, head_keys = _endpoint_line_keys(
            repo_path,
            base_sha,
            head_sha,
            base_report,
            head_report,
            scanner,
            os.urandom(32),
        )
        violations = new_blocked(
            base_report,
            head_report,
            history_report,
            base_line_keys=base_keys,
            head_line_keys=head_keys,
        )
        status_word = "PASS" if not violations else "FAIL"
        summary = (
            f"{status_word} diff ({parsed.event}): "
            f"{len(violations)} blocking violation(s)\n"
        )
        return violations, summary

    head_report = run_scan(
        scanner_path, repo_path, base_sha, ["tree", "--ref", head_sha]
    )
    baseline = _load_head_baseline(repo_path, head_sha, scanner)
    redacted_baseline_paths: frozenset[str] = frozenset()
    if baseline:
        try:
            policy = scanner._load_policy(
                repo_path, base_sha, object_id_length=len(base_sha)
            )
        except scanner.ScanFailure as exc:
            raise GateError(f"invalid policy: {exc.code}") from exc
        redacted_baseline_paths = frozenset(
            path
            for path in baseline
            if scanner._filename_is_sensitive(path, policy)
            or scanner._opaque_filename_is_sensitive(path, policy)
        )
    violations = full_tree_violations(
        head_report, baseline, redacted_baseline_paths=redacted_baseline_paths
    )
    non_blocking = sum(
        1
        for row in head_report["findings"]  # type: ignore[index]
        if row["status"] == "blocked"
        and row["rule"] not in ZERO_TOLERANCE_RULES
        and row["rule"] != "legacy-host"
    )
    status_word = "PASS" if not violations else "FAIL"
    summary = (
        f"{status_word} full-tree: {len(violations)} blocking violation(s), "
        f"{non_blocking} non-blocking blocked finding(s)\n"
    )
    return violations, summary


def main(argv: list[str] | None = None) -> int:
    """Run the CI gate CLI; return 0 pass, 1 violation, or 2 error."""

    try:
        parsed = _parse_args(argv)
        if parsed is None:
            return 0
        violations, summary = _run_gate(parsed)
        for finding in violations:
            sys.stdout.write(_format_violation(finding))
        sys.stdout.write(summary)
    except GateError as exc:
        sys.stderr.write(f"ERROR ci_gate: {exc}\n")
        return 2
    except Exception:
        sys.stderr.write("ERROR ci_gate: internal error\n")
        return 2

    return 0 if not violations else 1


if __name__ == "__main__":
    raise SystemExit(main())
