"""Acceptance tests for S01 slice D2: removed API-key literals and the smoke-test key input."""

from __future__ import annotations

import functools
import hashlib
import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from test_s01_runtime_credentials import _fake_tools, _records

ROOT = Path(__file__).resolve().parents[2]
SCANNER_PATH = ROOT / "tools/security/scan_tracked_secrets.py"
SMOKE_SCRIPT = ROOT / "services/sensor-data/test-deployed-api.sh"
LEGACY_DIGEST_DOMAIN = b"munbon-legacy-literal/v1\x00"
KEY_ALPHABET = rb"[a-z0-9-]"
GITLINK_MODE = b"160000"

# sha256(LEGACY_DIGEST_DOMAIN + key) for EXTERNAL_API_KEYS #0-#2 of the Lambda updater.
LAMBDA_KEY_DIGESTS = frozenset(
    {
        "e3bb7e29e0a493543588af4d3dda295a74513c438a7eb2ded93a3eda26bb7d85",
        "90a79afcbc135ffda367e49c803737f7b7913df750e5d49de7442d0231c2aa0d",
        "255afb87b697c89e52299b215374b43930de26e1a9455f0933cae9388950eb9a",
    }
)
LAMBDA_KEY_LENGTHS = (27, 28)
# The same digest of the three keys in the external-api V2 VALID_API_KEYS maps.
V2_KEY_DIGESTS = frozenset(
    {
        "81c97aa478ffa557da5013b653e65188a6d90f584e15aa272c02e6542bb00c01",
        "adf7efa8a23ad4d9df7ba2ece200388d254ed5158f64dd0bba9a71740bb7b887",
        "960510257ee413c6ce34238e421aa1f88b33527c78e80756c0fdd56527046a46",
    }
)
V2_KEY_LENGTHS = (15, 16)
V2_KEY_PATHSPECS = ("services/external-api", "deploy-external-api-v2-ec2.sh")

SYNTHETIC_LITERAL = b"s01-synthetic-literal-00001"
SYNTHETIC_LENGTHS = (len(SYNTHETIC_LITERAL), len(SYNTHETIC_LITERAL) + 1)
SYNTHETIC_DIGESTS = frozenset(
    {hashlib.sha256(LEGACY_DIGEST_DOMAIN + SYNTHETIC_LITERAL).hexdigest()}
)

SMOKE_KEY_INPUT = "EXTERNAL_API_KEY"
SMOKE_KEY_HEADER = "X-API-Key"
# Every character the smoke-test key alphabet allows.
SMOKE_KEY_VALUE = (
    "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz._~+/=-"
)
INHERITED_GIT_VARIABLES = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
)
# test-deployed-api.sh probes nine data endpoints and two error cases with the key,
# plus one unauthenticated request.
AUTHENTICATED_CALLS = 11
UNAUTHENTICATED_CALLS = 1


@functools.lru_cache(maxsize=1)
def _scanner_module():
    spec = importlib.util.spec_from_file_location(
        "s01_external_api_keys_scanner", SCANNER_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@functools.lru_cache(maxsize=None)
def _key_matcher(digests: frozenset[str], lengths: tuple[int, ...]):
    scanner = _scanner_module()
    raw_digests = frozenset(bytes.fromhex(digest) for digest in digests)
    return scanner.LegacyMatcher(
        tuple(
            scanner.LegacyLiteralGroup(
                length,
                re.compile(KEY_ALPHABET + b"{%d,}" % length),
                raw_digests,
            )
            for length in lengths
        )
    )


def _carries_literal(
    data: bytes, digests: frozenset[str], lengths: tuple[int, ...]
) -> bool:
    return _scanner_module()._legacy_match(data, _key_matcher(digests, lengths))


def _tracked_contents(
    root: Path, pathspecs: tuple[str, ...] = ()
) -> list[tuple[str, bytes]]:
    listing = subprocess.run(
        ["git", "ls-files", "-s", "-z", "--error-unmatch", "--", *pathspecs],
        cwd=root,
        capture_output=True,
        check=True,
    ).stdout
    entries = []
    for record in filter(None, listing.split(b"\0")):
        meta, path = record.split(b"\t", 1)
        mode, object_id, _stage = meta.split(b" ")
        if mode != GITLINK_MODE:
            entries.append((os.fsdecode(path), object_id))
    batch = subprocess.run(
        ["git", "cat-file", "--batch"],
        cwd=root,
        input=b"".join(object_id + b"\n" for _, object_id in entries),
        capture_output=True,
        check=True,
    ).stdout
    contents, offset = [], 0
    for path, _ in entries:
        header_end = batch.index(b"\n", offset)
        size = int(batch[offset:header_end].rsplit(b" ", 1)[1])
        start = header_end + 1
        contents.append((path, batch[start : start + size]))
        offset = start + size + 1
        working = root / path
        if working.is_file() and not working.is_symlink():
            contents.append((path, working.read_bytes()))
    return contents


def _carriers(
    contents: list[tuple[str, bytes]],
    digests: frozenset[str],
    lengths: tuple[int, ...],
) -> list[str]:
    return sorted(
        {path for path, data in contents if _carries_literal(data, digests, lengths)}
    )


class TestCarriesLiteral:
    @pytest.mark.parametrize(
        ("data", "expected"),
        [
            (SYNTHETIC_LITERAL, True),
            (b"x" + SYNTHETIC_LITERAL + b"0", True),
            (b'KEYS="' + SYNTHETIC_LITERAL + b',other"', True),
            (SYNTHETIC_LITERAL[:-1] + b"2", False),
            (SYNTHETIC_LITERAL[:10] + b"\n" + SYNTHETIC_LITERAL[10:], False),
            (SYNTHETIC_LITERAL.upper(), False),
        ],
        ids=[
            "exact",
            "inside-longer-run",
            "inside-list",
            "one-byte-off",
            "split",
            "upper",
        ],
    )
    def test_matches_only_a_contiguous_case_exact_occurrence(self, data, expected):
        assert _carries_literal(data, SYNTHETIC_DIGESTS, SYNTHETIC_LENGTHS) is expected

    def test_matches_non_first_length_in_lengths_tuple(self):
        lengths = (len(SYNTHETIC_LITERAL) + 1, len(SYNTHETIC_LITERAL))
        assert _carries_literal(SYNTHETIC_LITERAL, SYNTHETIC_DIGESTS, lengths) is True


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


class TestTrackedContents:
    CARRIER = "carrier.txt"
    CLEAN = b"clean\n"

    @pytest.fixture(autouse=True)
    def _isolated_git_environment(self, monkeypatch):
        for name in INHERITED_GIT_VARIABLES:
            monkeypatch.delenv(name, raising=False)

    def _repo(self, tmp_path: Path, staged: bytes) -> Path:
        repo = tmp_path / "repo"
        repo.mkdir()
        _git(repo, "init", "-q")
        (repo / self.CARRIER).write_bytes(staged)
        _git(repo, "add", self.CARRIER)
        return repo

    @pytest.mark.parametrize(
        ("staged", "working", "expected"),
        [
            (SYNTHETIC_LITERAL, CLEAN, [CARRIER]),
            (CLEAN, SYNTHETIC_LITERAL, [CARRIER]),
            (SYNTHETIC_LITERAL, None, [CARRIER]),
            (CLEAN, CLEAN, []),
        ],
        ids=["staged-only", "working-only", "deleted-from-working-copy", "clean"],
    )
    def test_reports_a_carrier_held_by_the_index_or_the_working_copy(
        self, tmp_path, staged, working, expected
    ):
        repo = self._repo(tmp_path, staged)
        if working is None:
            (repo / self.CARRIER).unlink()
        else:
            (repo / self.CARRIER).write_bytes(working)
        contents = _tracked_contents(repo)
        assert _carriers(contents, SYNTHETIC_DIGESTS, SYNTHETIC_LENGTHS) == expected

    def test_fails_when_a_pathspec_matches_no_tracked_file(self, tmp_path):
        repo = self._repo(tmp_path, self.CLEAN)
        with pytest.raises(subprocess.CalledProcessError):
            _tracked_contents(repo, ("renamed-away.sh",))


def test_removed_lambda_api_keys_are_absent_from_every_tracked_file():
    contents = _tracked_contents(ROOT)
    assert _carriers(contents, LAMBDA_KEY_DIGESTS, LAMBDA_KEY_LENGTHS) == []


def test_external_api_service_and_deployer_carry_no_v2_key_literal():
    contents = _tracked_contents(ROOT, V2_KEY_PATHSPECS)
    assert _carriers(contents, V2_KEY_DIGESTS, V2_KEY_LENGTHS) == []


def _run_smoke_script(
    tmp_path: Path, key_pairs: list[tuple[str, str]]
) -> tuple[subprocess.CompletedProcess, list[dict]]:
    fakes = _fake_tools(tmp_path, ("curl", "jq"))
    log = tmp_path / "capture.jsonl"
    env = dict(
        [
            ("PATH", f"{fakes}:/usr/bin:/bin"),
            ("HOME", str(tmp_path)),
            ("S01_CAPTURE_LOG", str(log)),
            *key_pairs,
        ]
    )
    result = subprocess.run(
        ["/bin/bash", str(SMOKE_SCRIPT)],
        cwd=tmp_path,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return result, [record for record in _records(log) if record["name"] == "curl"]


def _header_arguments(argv: list[str]) -> list[str]:
    return [argv[index + 1] for index, arg in enumerate(argv[:-1]) if arg == "-H"]


class TestSmokeScriptKeyInput:
    @pytest.mark.parametrize(
        "key_pairs",
        [
            [],
            [(SMOKE_KEY_INPUT, "")],
            [(SMOKE_KEY_INPUT, "   ")],
            [(SMOKE_KEY_INPUT, "s01-syn-a,s01-syn-b")],
            [(SMOKE_KEY_INPUT, "s01-syn a")],
            [(SMOKE_KEY_INPUT, "s01-syn-a\nX-Injected:1")],
            [(SMOKE_KEY_INPUT, "s01-syn-a\rX-Injected:1")],
            # In EUC locales bash reads a high byte plus newline as one character.
            [
                (SMOKE_KEY_INPUT, "s01-syn-a\udca4\nX-Injected:1"),
                ("LC_ALL", "ko_KR.eucKR"),
            ],
        ],
        ids=[
            "unset",
            "empty",
            "blank",
            "list",
            "inner-space",
            "newline-injection",
            "carriage-return-injection",
            "euc-newline-injection",
        ],
    )
    def test_refuses_before_any_request_without_a_single_key(self, tmp_path, key_pairs):
        result, calls = _run_smoke_script(tmp_path, key_pairs)
        assert result.returncode != 0
        assert calls == []
        assert SMOKE_KEY_INPUT in result.stderr

    def test_sends_the_provided_key_as_a_header_read_from_curl_stdin(self, tmp_path):
        result, calls = _run_smoke_script(
            tmp_path, [(SMOKE_KEY_INPUT, SMOKE_KEY_VALUE)]
        )
        authenticated = [call for call in calls if call["stdin"]]
        unauthenticated = [call for call in calls if not call["stdin"]]
        assert result.returncode == 0
        assert [call["stdin"] for call in authenticated] == [
            f"{SMOKE_KEY_HEADER}: {SMOKE_KEY_VALUE}\n"
        ] * AUTHENTICATED_CALLS
        assert [_header_arguments(call["argv"]) for call in authenticated] == [
            ["@-"]
        ] * AUTHENTICATED_CALLS
        assert [_header_arguments(call["argv"]) for call in unauthenticated] == [
            []
        ] * UNAUTHENTICATED_CALLS
        assert not any(SMOKE_KEY_VALUE in arg for call in calls for arg in call["argv"])
        assert SMOKE_KEY_VALUE not in result.stdout + result.stderr
