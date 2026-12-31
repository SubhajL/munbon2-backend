"""Canonical Wave 2.5 model integrity, shadowed-args guard, and DDL ownership tests."""

from __future__ import annotations

import ast
from pathlib import Path
import re


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PACKAGE_ROOT.parents[1]
BFF_ROOT = REPO_ROOT / "services" / "bff-water-planning"
ROS_ROOT = REPO_ROOT / "services" / "ros-gis-integration"

_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)

_DDL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "schema",
        re.compile(
            r"\b(?:CREATE|DROP)\s+SCHEMA\s+(?:IF\s+(?:NOT\s+)?EXISTS\s+)?"
            r"([a-zA-Z_][a-zA-Z0-9_]*)",
            re.IGNORECASE,
        ),
    ),
    (
        "object",
        re.compile(
            r"\bCREATE\s+(?:OR\s+REPLACE\s+)?"
            r"(?:TABLE|VIEW|MATERIALIZED\s+VIEW|FUNCTION|SEQUENCE|TYPE)\s+"
            r"(?:IF\s+NOT\s+EXISTS\s+)?([a-zA-Z_][a-zA-Z0-9_.]*)",
            re.IGNORECASE,
        ),
    ),
    (
        "object",
        re.compile(
            r"\bALTER\s+(?:TABLE|VIEW|MATERIALIZED\s+VIEW|INDEX|SEQUENCE|FUNCTION)\s+"
            r"(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?([a-zA-Z_][a-zA-Z0-9_.]*)",
            re.IGNORECASE,
        ),
    ),
    (
        "object",
        re.compile(
            r"\bDROP\s+(?:TABLE|VIEW|MATERIALIZED\s+VIEW|INDEX|FUNCTION|SEQUENCE|TYPE)\s+"
            r"(?:IF\s+EXISTS\s+)?([a-zA-Z_][a-zA-Z0-9_.]*)",
            re.IGNORECASE,
        ),
    ),
    (
        "object",
        re.compile(
            r"\bCREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:CONCURRENTLY\s+)?"
            r"(?:IF\s+NOT\s+EXISTS\s+)?(?:[a-zA-Z_][a-zA-Z0-9_]*\s+)?ON\s+"
            r"(?:ONLY\s+)?([a-zA-Z_][a-zA-Z0-9_.]*)",
            re.IGNORECASE,
        ),
    ),
    (
        "object",
        re.compile(
            r"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:CONSTRAINT\s+)?TRIGGER\s+"
            r"[a-zA-Z_][a-zA-Z0-9_]*\b.*?\bON\s+([a-zA-Z_][a-zA-Z0-9_.]*)",
            re.IGNORECASE | re.DOTALL,
        ),
    ),
    (
        "object",
        re.compile(
            r"\bDROP\s+TRIGGER\s+(?:IF\s+EXISTS\s+)?[a-zA-Z_][a-zA-Z0-9_]*\s+"
            r"ON\s+([a-zA-Z_][a-zA-Z0-9_.]*)",
            re.IGNORECASE,
        ),
    ),
    (
        "object",
        re.compile(
            r"(?<!BEFORE\s)(?<!OR\s)\bTRUNCATE\s+(?:TABLE\s+)?(?:ONLY\s+)?(?!ON\b)([a-zA-Z_][a-zA-Z0-9_.]*)",
            re.IGNORECASE,
        ),
    ),
)


def _strip_sql_comments(sql: str) -> str:
    without_block = _BLOCK_COMMENT_RE.sub(" ", sql)
    return "\n".join(line.split("--", 1)[0] for line in without_block.splitlines())


def _extract_ddl_targets(sql: str) -> list[tuple[str, str]]:
    cleaned = _strip_sql_comments(sql)
    targets: list[tuple[str, str]] = []
    for kind, pattern in _DDL_PATTERNS:
        for match in pattern.finditer(cleaned):
            targets.append((kind, match.group(1).lower()))
    return targets


def _assert_ddl_targets_owned(
    filename: str,
    sql: str,
    *,
    allowed_schemas: set[str],
    allowed_objects: set[str] | None = None,
) -> None:
    targets = _extract_ddl_targets(sql)
    assert targets, f"no DDL targets extracted from {filename}"
    for kind, raw_target in targets:
        if kind == "schema":
            assert raw_target in allowed_schemas, (
                f"{filename} touches unowned schema {raw_target}"
            )
            continue
        assert "." in raw_target, (
            f"{filename} contains unqualified DDL target {raw_target}"
        )
        schema, _ = raw_target.split(".", 1)
        if allowed_objects is not None and raw_target in allowed_objects:
            continue
        assert schema in allowed_schemas - {"gis"}, (
            f"{filename} touches unowned object {raw_target}"
        )


def test_canonical_models_export_wave_2_5_and_legacy_classes():
    from water_planning_core.db import models

    expected = (
        "Base",
        "VersionedBase",
        "GATE_ID_PATTERN",
        "_VALIDITY_RANGE",
        "DatasetVersion",
        "SectionMasterVersion",
        "GateMappingVersion",
        "Section",
        "Demand",
        "SectionPerformance",
        "GateMapping",
        "GateDemand",
        "WeatherAdjustment",
    )
    for name in expected:
        assert hasattr(models, name), f"missing {name} in water_planning_core.db.models"

    assert models.VersionedBase is not models.Base
    assert set(models.VersionedBase.metadata.tables) == {
        "ros_gis.dataset_versions",
        "ros_gis.section_master_history",
        "ros_gis.gate_mapping_history",
    }


def test_no_model_class_shadows_table_args_and_constraints_are_live():
    models_path = PACKAGE_ROOT / "src" / "water_planning_core" / "db" / "models.py"
    tree = ast.parse(models_path.read_text(encoding="utf-8"), filename=str(models_path))
    shadowed: list[str] = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        count = 0
        for stmt in node.body:
            if isinstance(stmt, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "__table_args__"
                for target in stmt.targets
            ):
                count += 1
        if count > 1:
            shadowed.append(f"{node.name}:{count}")
    assert shadowed == [], f"shadowed __table_args__ assignments: {shadowed}"

    from sqlalchemy import CheckConstraint, UniqueConstraint
    from water_planning_core.db import models

    section_checks = {
        c.name for c in models.Section.__table__.constraints if isinstance(c, CheckConstraint)
    }
    assert "chk_sections_polygonal_geometry" in section_checks

    demand_checks = [
        str(c.sqltext)
        for c in models.Demand.__table__.constraints
        if isinstance(c, CheckConstraint)
    ]
    assert len(demand_checks) == 3

    perf_checks = [
        str(c.sqltext)
        for c in models.SectionPerformance.__table__.constraints
        if isinstance(c, CheckConstraint)
    ]
    assert len(perf_checks) == 1

    gm_indexes = {idx.name for idx in models.GateMapping.__table__.indexes}
    assert "uq_gate_mappings_one_primary_per_section" in gm_indexes
    gm_uniques = [
        c for c in models.GateMapping.__table__.constraints if isinstance(c, UniqueConstraint)
    ]
    assert gm_uniques

    gd_uniques = [
        c for c in models.GateDemand.__table__.constraints if isinstance(c, UniqueConstraint)
    ]
    assert gd_uniques


def test_strict_per_schema_ddl_ownership():
    assert list(PACKAGE_ROOT.rglob("*.sql")) == [], (
        "packages/water-planning-core must own zero .sql migrations"
    )

    ros_up_files = sorted((ROS_ROOT / "migrations").glob("*.up.sql"))
    ros_down_files = sorted((ROS_ROOT / "migrations").glob("*.down.sql"))
    assert len(ros_up_files) >= 4
    assert len(ros_down_files) == len(ros_up_files)
    for sql_file in (*ros_up_files, *ros_down_files):
        _assert_ddl_targets_owned(
            sql_file.name,
            sql_file.read_text(encoding="utf-8"),
            allowed_schemas={"ros_gis"},
        )

    bff_sql_files = sorted((BFF_ROOT / "migrations").glob("*.sql"))
    assert len(bff_sql_files) >= 4
    for sql_file in bff_sql_files:
        _assert_ddl_targets_owned(
            sql_file.name,
            sql_file.read_text(encoding="utf-8"),
            allowed_schemas={"water_planning", "gis"},
            allowed_objects={"gis.crop_registry"},
        )

    bff_dbm = BFF_ROOT / "src" / "db" / "database_manager.py"
    tree = ast.parse(bff_dbm.read_text(encoding="utf-8"), filename=str(bff_dbm))
    create_all_calls = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and node.attr == "create_all"
    ]
    assert create_all_calls == [], f"BFF database_manager.py calls create_all at {create_all_calls}"


def test_ddl_ownership_parser_rejects_cross_schema_and_unqualified_ddl():
    import pytest

    for bad_sql in (
        "CREATE INDEX idx_bad ON ros_gis.sections (zone);",
        "CREATE TRIGGER trg_bad BEFORE INSERT ON ros_gis.sections FOR EACH ROW EXECUTE FUNCTION x();",
        "CREATE SCHEMA IF NOT EXISTS ros_gis;",
        "CREATE TABLE orphan (id INT);",
    ):
        with pytest.raises(AssertionError):
            _assert_ddl_targets_owned(
                "bad_bff.sql",
                bad_sql,
                allowed_schemas={"water_planning", "gis"},
                allowed_objects={"gis.crop_registry"},
            )

    with pytest.raises(AssertionError):
        _assert_ddl_targets_owned(
            "bad_ros.sql",
            "DROP TABLE water_planning.planning_depth_submissions;",
            allowed_schemas={"ros_gis"},
        )


def test_ci_workflow_wires_water_planning_core_in_all_bff_and_ros_jobs():
    import ast

    import yaml

    wf_path = REPO_ROOT / ".github" / "workflows" / "control-plane-hardening-tests.yml"
    wf = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
    on_block = wf.get("on") or wf[True]
    assert "workflow_call" in on_block
    assert "pull_request" not in on_block
    assert "packages/water-planning-core/**" in on_block["push"]["paths"]

    agg_path = REPO_ROOT / ".github" / "workflows" / "ci-required-gate.yml"
    agg = yaml.safe_load(agg_path.read_text(encoding="utf-8"))
    assert (
        agg["jobs"]["control-plane-hardening"]["uses"]
        == "./.github/workflows/control-plane-hardening-tests.yml"
    )
    detector_ast = ast.parse(
        (REPO_ROOT / "tools" / "ci" / "detect_changed_suites.py").read_text(
            encoding="utf-8"
        )
    )
    cp_paths = next(
        ast.literal_eval(node.value)
        for node in detector_ast.body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "CONTROL_PLANE_PATHS"
    )
    assert "packages/water-planning-core/**" in cp_paths

    jobs = wf["jobs"]
    for job_name in (
        "bff-tests",
        "ros-tests",
        "ros-postgis-integration",
        "bff-postgres-integration",
    ):
        runs = "\n".join(step.get("run", "") for step in jobs[job_name]["steps"])
        assert "pip install --no-index --no-build-isolation --no-deps ../../packages/water-planning-core" in runs, job_name
        assert "python -m pip check" in runs, job_name

    for job_name in ("bff-tests", "ros-tests"):
        runs = "\n".join(step.get("run", "") for step in jobs[job_name]["steps"])
        assert "../../packages/water-planning-core/tests" in runs, job_name

    harness_runs = "\n".join(
        step.get("run", "") for step in jobs["control-plan-local-harness-tests"]["steps"]
    )
    assert "pip install --no-index --no-build-isolation --no-deps packages/water-planning-core" in harness_runs
    assert "python -m pip check" in harness_runs
    assert "ops/control-plan-read-runtime/tests/test_runtime_artifacts.py" in harness_runs
    assert "ops/control-plan-read-runtime/tests/test_apply_bff_migration.py" in harness_runs

    for scheduler_job in ("scheduler-tests", "scheduler-postgres-integration"):
        runs = "\n".join(step.get("run", "") for step in jobs[scheduler_job]["steps"])
        assert "pip install --no-index --no-build-isolation --no-deps ../../packages/water-planning-core" in runs, scheduler_job
        assert "python -m pip check" in runs, scheduler_job
        assert "water-planning-core/tests" not in runs, scheduler_job
