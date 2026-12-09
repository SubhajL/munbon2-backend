"""Turn private legacy literals read from stdin into the digest policy JSON.

Input records are ``rule\\0literal\\0`` and arrive only on stdin; arguments are
refused so a literal can never travel through argv. No input byte is echoed.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import re
import sys
from types import ModuleType

RULES = (b"legacy-host", b"legacy-password")
ALPHABET_ORDER = ("ipv4", "alnum", "visible-ascii", "utf8")
ERROR_LINE = "invalid literal input\n"


class _InvalidInput(Exception):
    pass


def _scanner() -> ModuleType:
    path = Path(__file__).resolve().with_name("scan_tracked_secrets.py")
    spec = importlib.util.spec_from_file_location("s01_scan_tracked_secrets", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def select_alphabet(literal: bytes, alphabets: dict[str, bytes]) -> str:
    return next(
        name for name in ALPHABET_ORDER if re.fullmatch(alphabets[name] + b"+", literal)
    )


def _records(data: bytes) -> list[tuple[str, bytes]]:
    fields = data.split(b"\0")
    if len(fields) < 3 or len(fields) % 2 == 0 or fields[-1] != b"":
        raise _InvalidInput
    records = []
    for rule, literal in zip(fields[0:-1:2], fields[1:-1:2]):
        if rule not in RULES or not 4 <= len(literal) <= 256:
            raise _InvalidInput
        if b"\r" in literal or b"\n" in literal:
            raise _InvalidInput
        try:
            literal.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise _InvalidInput from exc
        records.append((rule.decode("ascii"), literal))
    return records


def _entries(data: bytes, scanner: ModuleType) -> list[dict[str, object]]:
    entries = []
    digests: set[str] = set()
    counts = {rule.decode("ascii"): 0 for rule in RULES}
    for rule, literal in _records(data):
        alphabet = select_alphabet(literal, scanner.LEGACY_ALPHABETS)
        digest = scanner._legacy_digest(literal).hex()
        if digest in digests or (rule == "legacy-host" and alphabet != "ipv4"):
            raise _InvalidInput
        digests.add(digest)
        counts[rule] += 1
        entries.append(
            {
                "alphabet": alphabet,
                "length": len(literal),
                "rule": rule,
                "sha256": digest,
            }
        )
    if counts["legacy-host"] != 1 or counts["legacy-password"] < 1:
        raise _InvalidInput
    return sorted(entries, key=lambda entry: (entry["rule"], entry["sha256"]))


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    scanner = _scanner()
    try:
        if arguments:
            raise _InvalidInput
        document = {
            "literals": _entries(sys.stdin.buffer.read(), scanner),
            "schema": scanner.LEGACY_POLICY_SCHEMA,
        }
        text = json.dumps(document, sort_keys=True, indent=2) + "\n"
        scanner._parse_legacy_digests(text)
    except (_InvalidInput, scanner.ScanFailure):
        sys.stderr.write(ERROR_LINE)
        return 2
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
