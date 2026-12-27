"""Hygiene, secret-scan, and dependency-boundary checks for canal-control-api (T18)."""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

SERVICE_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = SERVICE_ROOT.parents[1]
SCANNER_PATH = REPO_ROOT / "tools" / "security" / "scan_tracked_secrets.py"

BANNED_RUNTIME_PACKAGES = frozenset(
    {
        "motor",
        "aioredis",
        "geopandas",
        "shapely",
        "pyproj",
        "scikit-learn",
        "joblib",
        "alembic",
        "passlib",
        "python-jose",
    }
)
BANNED_RUNTIME_PREFIXES = ("opentelemetry-",)

EXPECTED_RUNTIME_PINS: dict[str, tuple[str, frozenset[str]]] = {
    "fastapi": ("0.109.0", frozenset()),
    "uvicorn": ("0.27.0", frozenset({"standard"})),
    "pydantic": ("2.5.3", frozenset()),
    "pydantic-settings": ("2.1.0", frozenset()),
    "strawberry-graphql": ("0.322.2", frozenset({"fastapi"})),
    "python-multipart": ("0.0.32", frozenset()),
    "asyncpg": ("0.29.0", frozenset()),
    "psycopg2-binary": ("2.9.9", frozenset()),
    "sqlalchemy": ("2.0.23", frozenset({"asyncio"})),
    "redis": ("5.0.1", frozenset({"hiredis"})),
    "httpx": ("0.26.0", frozenset()),
    "aiohttp": ("3.9.1", frozenset()),
    "websockets": ("12.0", frozenset()),
    "numpy": ("1.26.3", frozenset()),
    "pandas": ("2.1.4", frozenset()),
    "scipy": ("1.11.4", frozenset()),
    "networkx": ("3.2.1", frozenset()),
    "geoalchemy2": ("0.14.2", frozenset()),
    "pulp": ("2.7.0", frozenset()),
    "ortools": ("9.7.2996", frozenset()),
    "protobuf": ("7.37.1", frozenset()),
    "reportlab": ("4.0.7", frozenset()),
    "pillow": ("10.1.0", frozenset()),
    "pyjwt": ("2.8.0", frozenset()),
    "structlog": ("24.1.0", frozenset()),
    "loguru": ("0.7.3", frozenset()),
    "prometheus-client": ("0.19.0", frozenset()),
    "aiocron": ("1.8", frozenset()),
    "aiodataloader": ("0.4.0", frozenset()),
    "python-dotenv": ("1.0.0", frozenset()),
    "python-dateutil": ("2.8.2", frozenset()),
    "pytz": ("2023.3", frozenset()),
}

_PIN_RE = re.compile(r"^([A-Za-z0-9_.-]+)(?:\[([A-Za-z0-9_,.-]+)\])?==([A-Za-z0-9_.+-]+)$")


def _parsed_requirements(path: Path) -> dict[str, tuple[str, frozenset[str]]]:
    parsed: dict[str, tuple[str, frozenset[str]]] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        match = _PIN_RE.fullmatch(line)
        assert match is not None, f"requirement must be exact == pin: {raw!r}"
        name = match.group(1).lower().replace("_", "-")
        extras = frozenset(
            e.strip().lower().replace("_", "-")
            for e in (match.group(2) or "").split(",")
            if e.strip()
        )
        version = match.group(3)
        assert name not in parsed, f"duplicate requirement entry: {name}"
        parsed[name] = (version, extras)
    return parsed


def test_runtime_requirements_exact_pins_and_no_banned_bloat():
    req = SERVICE_ROOT / "requirements.txt"
    assert req.is_file(), f"missing {req}"
    parsed = _parsed_requirements(req)

    for name in parsed:
        assert name not in BANNED_RUNTIME_PACKAGES, f"banned runtime package: {name}"
        assert not name.startswith(BANNED_RUNTIME_PREFIXES), f"banned prefix package: {name}"

    assert parsed == EXPECTED_RUNTIME_PINS


def test_requirements_parser_rejects_directives(tmp_path: Path):
    import pytest

    for bad in ("-r extra.txt\n", "-e ./local-pkg\n", "-c constraints.txt\n"):
        bad_file = tmp_path / "req.txt"
        bad_file.write_text(bad, encoding="utf-8")
        with pytest.raises(AssertionError, match="exact == pin"):
            _parsed_requirements(bad_file)


def test_service_and_shared_secrets_have_zero_forbidden_names_and_secret_findings():
    forbidden = (
        "shared" + "/" + "python",
        "munbon" + "_" + "shared",
        "munbon" + "-" + "shared",
    )
    skip_dirs = {"__pycache__", ".pytest_cache"}
    targets = [
        p
        for p in sorted(SERVICE_ROOT.rglob("*"))
        if p.is_file() and not (skip_dirs & set(p.parts))
    ]
    targets.append(
        REPO_ROOT / "packages/water-planning-core/src/water_planning_core/core/secrets.py"
    )

    for path in targets:
        if path.suffix in {".py", ".toml", ".md", ".txt", ".ini"}:
            text = path.read_text(encoding="utf-8", errors="replace")
            for token in forbidden:
                assert token not in text, f"{path}: forbidden token {token}"

    spec = importlib.util.spec_from_file_location("w2_s1a_secret_scanner", SCANNER_PATH)
    assert spec is not None and spec.loader is not None
    scanner = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = scanner
    spec.loader.exec_module(scanner)

    base_ref = subprocess.check_output(
        ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], text=True
    ).strip()
    policy = scanner._load_policy(REPO_ROOT, base_ref, object_id_length=40)

    blocked: list[str] = []
    for path in targets:
        rel = path.relative_to(REPO_ROOT).as_posix()
        for finding in scanner._classify_blob(rel, path.read_bytes(), policy, frozenset()):
            if finding.status == "blocked":
                blocked.append(f"{rel}:{finding.rule}")
    assert blocked == [], f"blocked secret-scan findings: {blocked}"
