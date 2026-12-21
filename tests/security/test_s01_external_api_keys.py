"""Acceptance tests for S01 slice D2: removed API-key literals and retired external-api paths."""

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

ROOT = Path(__file__).resolve().parents[2]
SCANNER_PATH = ROOT / "tools/security/scan_tracked_secrets.py"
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
# Surviving non-Track-C2 historical docs, Lambda deployment files, and tunnel helper.
# No new carrier may be added anywhere in the repository.
V2_KEY_FROZEN_HISTORICAL_CARRIERS: frozenset[str] = frozenset(
    {
        "docs/CLAUDE_INSTANCES_MASTER.md",
        "docs/CLAUDE_INSTANCE_3_EXTERNAL_API.md",
        "docs/START_MICROSERVICES.md",
        "docs/services/sensor-data/AOS_API_SUCCESS.md",
        "docs/services/sensor-data/AOS_MSSQL_SETUP.md",
        "docs/services/sensor-data/API_ENDPOINTS_COMPLETE.md",
        "docs/services/sensor-data/CLOUDFLARE_TUNNEL_TROUBLESHOOTING.md",
        "docs/services/sensor-data/DATA_API_COMPLETE_SETUP.md",
        "docs/services/sensor-data/DEPLOYED_API_ENDPOINTS.md",
        "docs/services/sensor-data/DYNAMIC_API_KEY_OPTIONS.md",
        "docs/services/sensor-data/EXTERNAL_API_SUMMARY.md",
        "docs/services/sensor-data/TUNNEL_PERMANENT_SETUP.md",
        "docs/services/sensor-data/deployments/aws-lambda/STEP_BY_STEP_PROXY_SETUP.md",
        "docs/services/sensor-data/vercel-deployment/README.md",
        "services/sensor-data/deployments/aws-lambda/deploy-data-api-proxy.sh",
        "services/sensor-data/deployments/aws-lambda/fix-tunnel-url.sh",
        "services/sensor-data/deployments/aws-lambda/lambda-proxy-env.txt",
        "services/sensor-data/deployments/aws-lambda/serverless-data-api.yml",
        "services/sensor-data/deployments/aws-lambda/setup-lambda-proxy-free.sh",
        "services/sensor-data/deployments/aws-lambda/update-tunnel-url.sh",
        "services/sensor-data/update-tunnel-url.js",
    }
)
RETIRED_EXTERNAL_API_KEY_DIRS = ("services/external-api",)
RETIRED_EXTERNAL_API_KEY_FILES = (
    "services/external-api/package.json",
    "services/external-api/src/external-api-keys.js",
    "services/external-api/src/external-api-v2-ec2-multi-db.js",
    "services/external-api/src/external-api-v2-ec2.js",
    "deploy-external-api-v2-ec2.sh",
    "services/sensor-data/test-deployed-api.sh",
)

SYNTHETIC_LITERAL = b"s01-synthetic-literal-00001"
SYNTHETIC_LENGTHS = (len(SYNTHETIC_LITERAL), len(SYNTHETIC_LITERAL) + 1)
SYNTHETIC_DIGESTS = frozenset(
    {hashlib.sha256(LEGACY_DIGEST_DOMAIN + SYNTHETIC_LITERAL).hexdigest()}
)

INHERITED_GIT_VARIABLES = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
)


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


def _clean_git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_SYSTEM=os.devnull,
    )
    return env


def _tracked_contents(
    root: Path, pathspecs: tuple[str, ...] = ()
) -> list[tuple[str, bytes]]:
    env = _clean_git_env()
    listing = subprocess.run(
        [
            "git",
            "--literal-pathspecs",
            "-C",
            str(root),
            "ls-files",
            "-s",
            "-z",
            "--error-unmatch",
            "--",
            *pathspecs,
        ],
        env=env,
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
        ["git", "-C", str(root), "cat-file", "--batch"],
        env=env,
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
    subprocess.run(
        ["git", "-C", str(repo), *args],
        env=_clean_git_env(),
        check=True,
        capture_output=True,
    )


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

    def test_ignores_inherited_git_index_and_glob_pathspecs(
        self, tmp_path, monkeypatch
    ):
        repo = self._repo(tmp_path, self.CLEAN)
        bracket_name = "[carrier].txt"
        (repo / bracket_name).write_bytes(SYNTHETIC_LITERAL)
        _git(repo, "add", "--", bracket_name)
        monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "bogus-index"))
        monkeypatch.setenv("GIT_GLOB_PATHSPECS", "1")
        contents = _tracked_contents(repo, (bracket_name,))
        assert _carriers(contents, SYNTHETIC_DIGESTS, SYNTHETIC_LENGTHS) == [
            bracket_name
        ]


def test_removed_lambda_api_keys_are_absent_from_every_tracked_file():
    contents = _tracked_contents(ROOT)
    assert _carriers(contents, LAMBDA_KEY_DIGESTS, LAMBDA_KEY_LENGTHS) == []


def _git_ls_files(
    root: Path, *extra_args: str, pathspecs: tuple[str, ...]
) -> list[str]:
    command = [
        "git",
        "--literal-pathspecs",
        "-c",
        f"core.excludesFile={os.devnull}",
        "-C",
        str(root),
        "ls-files",
        "-z",
        *extra_args,
        "--",
        *pathspecs,
    ]
    output = subprocess.check_output(command, env=_clean_git_env())
    if not output:
        return []
    return sorted(
        entry.decode("utf-8", errors="surrogateescape")
        for entry in output.split(b"\x00")
        if entry
    )


def test_v2_external_api_keys_do_not_spread_beyond_frozen_historical_carriers():
    contents = _tracked_contents(ROOT)
    found = set(_carriers(contents, V2_KEY_DIGESTS, V2_KEY_LENGTHS))
    unexpected = sorted(found - V2_KEY_FROZEN_HISTORICAL_CARRIERS)
    assert unexpected == [], (
        f"compromised V2 key literal appeared outside frozen historical carriers: {unexpected}"
    )


def test_retired_external_api_key_paths_are_absent():
    linked_dirs = [
        d for d in RETIRED_EXTERNAL_API_KEY_DIRS if os.path.islink(ROOT / d)
    ]
    assert linked_dirs == [], (
        f"retired external-api dir must not be a symlink: {linked_dirs}"
    )
    tracked_dirs = _git_ls_files(ROOT, pathspecs=RETIRED_EXTERNAL_API_KEY_DIRS)
    assert tracked_dirs == [], (
        f"retired external-api dir remains tracked: {tracked_dirs[:10]}"
    )
    untracked_dirs = _git_ls_files(
        ROOT,
        "--others",
        "--exclude-standard",
        pathspecs=RETIRED_EXTERNAL_API_KEY_DIRS,
    )
    assert untracked_dirs == [], (
        f"retired external-api dir has unignored leftovers: {untracked_dirs[:10]}"
    )
    tracked_files = _git_ls_files(ROOT, pathspecs=RETIRED_EXTERNAL_API_KEY_FILES)
    assert tracked_files == [], (
        f"retired external-api key-guarded files remain tracked: {tracked_files}"
    )
    present = [rel for rel in RETIRED_EXTERNAL_API_KEY_FILES if os.path.lexists(ROOT / rel)]
    assert present == [], (
        f"retired external-api key-guarded files remain on disk: {present}"
    )
