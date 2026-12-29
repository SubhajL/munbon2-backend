"""Zero-upward-import and S1A naming hygiene guards for water_planning_core."""

from __future__ import annotations

import ast
from pathlib import Path
import subprocess
import sys


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PACKAGE_ROOT / "src"
PKG_DIR = SRC_DIR / "water_planning_core"

FORBIDDEN_UPWARD_ROOTS = frozenset(
    {
        "config",
        "db",
        "services",
        "clients",
        "schemas",
        "api",
        "core",
        "dataloaders",
        "main",
        "src",
    }
)

FOUNDATION_MODULES = (
    "water_planning_core",
    "water_planning_core.db.postgres_dsn",
    "water_planning_core.core.logging",
    "water_planning_core.core.secrets",
    "water_planning_core.schemas",
    "water_planning_core.schemas.auth",
    "water_planning_core.schemas.delivery",
    "water_planning_core.schemas.demand",
    "water_planning_core.schemas.section",
    "water_planning_core.schemas.spatial",
    "water_planning_core.db.models",
    "water_planning_core.db.repository",
)

W1_S2C_MODULES = (
    "water_planning_core.api",
    "water_planning_core.api.auth",
    "water_planning_core.api.http_metrics",
    "water_planning_core.clients",
    "water_planning_core.clients.gis_client",
    "water_planning_core.clients.ros_client",
    "water_planning_core.clients.scheduler_principal_client",
    "water_planning_core.services",
    "water_planning_core.services.cache_manager",
    "water_planning_core.services.delivery_optimizer",
    "water_planning_core.services.demand_aggregator",
    "water_planning_core.services.feedback_manager",
    "water_planning_core.services.integration_client",
    "water_planning_core.services.priority_engine",
    "water_planning_core.services.priority_resolution",
    "water_planning_core.services.query_optimizer",
    "water_planning_core.services.ros_sync_service",
    "water_planning_core.services.spatial_mapping",
)

ALL_PACKAGE_MODULES = FOUNDATION_MODULES + W1_S2C_MODULES


def test_no_upward_service_imports_in_package_source():
    py_files = sorted(PKG_DIR.rglob("*.py"))
    assert py_files, "expected water_planning_core source files"

    offenders: list[str] = []
    for path in py_files:
        rel = path.relative_to(PACKAGE_ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    if top in FORBIDDEN_UPWARD_ROOTS:
                        offenders.append(f"{rel}:{node.lineno}:import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split(".", 1)[0]
                if top in FORBIDDEN_UPWARD_ROOTS:
                    offenders.append(f"{rel}:{node.lineno}:from {node.module} import ...")

    assert offenders == [], f"upward service imports found: {offenders}"


def test_all_package_modules_import_in_isolated_python_mode(tmp_path: Path):
    import_stmt = "; ".join(f"import {mod}" for mod in ALL_PACKAGE_MODULES)
    proc = subprocess.run(
        [sys.executable, "-I", "-c", import_stmt],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"isolated import failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}"


def test_importing_all_package_modules_keeps_logging_unconfigured(tmp_path: Path):
    imports = "\n".join(f"import {mod}" for mod in ALL_PACKAGE_MODULES)
    script = (
        f"{imports}\n"
        "from water_planning_core.core import logging as wpc_logging\n"
        "assert wpc_logging._configured_state is None, wpc_logging._configured_state\n"
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-c", script],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"lazy logging violated:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}"


def test_package_contains_no_s1a_forbidden_names():
    forbidden = (
        "shared" + "/" + "python",
        "munbon" + "_" + "shared",
        "munbon" + "-" + "shared",
    )
    offenders: list[str] = []
    for path in sorted(PACKAGE_ROOT.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        if path.suffix not in {".py", ".toml", ".md", ".txt"}:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for token in forbidden:
            if token in text:
                offenders.append(f"{path.relative_to(PACKAGE_ROOT).as_posix()}:{token}")
    assert offenders == [], f"forbidden S1A names found: {offenders}"


def test_core_logging_accepts_explicit_args_without_config_module():
    from water_planning_core.core import logging as wpc_logging

    logger = wpc_logging.get_logger(
        "test.wpc", log_level="WARNING", environment="production"
    )
    assert logger is not None


def test_repository_import_before_logging_honors_debug_and_error_levels(tmp_path: Path):
    script = (
        "import logging\n"
        "from water_planning_core.db import repository  # noqa: F401\n"
        "from water_planning_core.core import logging as wpc_logging\n"
        "wpc_logging.setup_logging(log_level='DEBUG', environment='development')\n"
        "assert logging.getLogger().level == logging.DEBUG, logging.getLogger().level\n"
        "log = wpc_logging.get_logger('probe')\n"
        "log.debug('probe_debug_ok')\n"
        "wpc_logging.get_logger('probe2', log_level='ERROR')\n"
        "assert wpc_logging._configured_state == ('ERROR', 'development'), wpc_logging._configured_state\n"
        "assert logging.getLogger().level == logging.ERROR, logging.getLogger().level\n"
        "log.info('probe_info_suppressed')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-c", script],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"STDOUT={proc.stdout}\nSTDERR={proc.stderr}"
    assert "probe_debug_ok" in proc.stdout
    assert "probe_info_suppressed" not in proc.stdout


def test_package_files_pass_tracked_secret_scanner():
    import importlib.util

    repo_root = PACKAGE_ROOT.parents[1]
    scanner_path = repo_root / "tools" / "security" / "scan_tracked_secrets.py"
    spec = importlib.util.spec_from_file_location("wpc_scan_tracked_secrets", scanner_path)
    assert spec is not None and spec.loader is not None
    scanner = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = scanner
    spec.loader.exec_module(scanner)

    base_ref = subprocess.check_output(
        ["git", "-C", str(repo_root), "rev-parse", "HEAD"], text=True
    ).strip()
    policy = scanner._load_policy(repo_root, base_ref, object_id_length=40)

    targets = [
        path
        for path in sorted(PACKAGE_ROOT.rglob("*"))
        if path.is_file() and "__pycache__" not in path.parts
    ]
    targets.append(repo_root / "services" / "bff-water-planning" / "src" / "schemas" / "auth.py")
    targets.append(repo_root / "services" / "ros-gis-integration" / "src" / "schemas" / "auth.py")

    blocked = []
    for path in targets:
        rel = path.relative_to(repo_root).as_posix()
        for finding in scanner._classify_blob(rel, path.read_bytes(), policy, frozenset()):
            if finding.status == "blocked":
                blocked.append(f"{rel}:{finding.rule}")
    assert blocked == [], f"blocked secret-scan findings: {blocked}"


def test_assert_strong_secret_accepts_strong_value():
    from water_planning_core.core.secrets import assert_strong_secret

    candidate = "K7x!p9Qz2mN4vR8tL3wY6bF1cH5jD0sA"
    assert assert_strong_secret(candidate, "jwt_secret_key") == candidate


def test_assert_strong_secret_rejects_weak_short_repeated_and_low_diversity():
    import pytest

    from water_planning_core.core.secrets import assert_strong_secret

    for bad in (
        "",
        "   ",
        "too-short-secret-value",
        "change-me",
        "ab" * 16,
        "abcd" * 8,
        "a" * 30 + "bc",
    ):
        with pytest.raises(ValueError):
            assert_strong_secret(bad, "jwt_secret_key")

    with pytest.raises(ValueError, match="diversity"):
        assert_strong_secret("a" * 29 + "bcd", "jwt_secret_key")
