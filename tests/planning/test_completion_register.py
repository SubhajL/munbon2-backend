"""Offline documentation/ignore contracts for the approved P01 candidate."""

import ast
import copy
import importlib.util
import os
import re
import secrets
import subprocess
import sys
import traceback
import unicodedata
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
REGISTER = ROOT / "docs/development/DEVELOPMENT_COMPLETION_REGISTER.md"
INDEX = ROOT / "docs/development/PLAN_SUPERSESSION_INDEX.md"
BACKEND = "99a00692a3343c1207f0c6eb616beb780651b9e7"
ACCEPTED_BACKEND = "a26c0fd000b0b6da443135ffeadb992eded8fb5b"
ACCEPTED_RC_BACKEND = "deb416afb5b5ba72fd05d3839bafe7fd78b45dbb"
W1_S4_GATE2_BACKEND = "1c54b788dc730855f9f707ecaf604667b0f147b8"
W1_S4_C1_SOURCE = "37700d521f841693e420cc3416ab788293053f95"
P3C_0_SYNC_BASE = "a97bb881fb407133b4752035e538a02a2c241bcd"
WAVE_B_SYNC_BASE = "7e2236f177d74fa28d86bb16da377b5dc97c73c6"
WAVE_B_W3_S1A_SHA = "46bbed46f391cb6d97073c0b32b5554d21ee0207"
WAVE_B_W3_S1B_SHA = "8da49750413e5d476659ac157c6166dce0f20e00"
WAVE_B_P06H_SHA = "7e2236f177d74fa28d86bb16da377b5dc97c73c6"
FRONTEND = "067b3e22401854f8c6d6db42dc0c5c1872fca6f8"
WORK_IDS = {
    "P01",
    "S01",
    "P02",
    "P02-D",
    "P03",
    "P04",
    "P05",
    "P06-L",
    "P06-S",
    "P06-H",
    "P07",
    "P08-draft",
    "P08-final",
    "F-01",
    "F-04",
    "F-02",
    "F-05",
    "F-06",
    "F-09",
    "F-07-data",
    "F-07-security",
    "F-08-boot",
    "F-08-ingest",
    "E1",
    "E2",
    "O-SEC",
    "O-HIST",
    "O-PROT-1",
    "O-PROT-2",
    "O-CI",
    "SEN-GATE",
    "SEN-ACK",
    "LEGACY-SF",
    "CP-SOURCE",
    "FE-SOURCE",
    "LOCAL-FE-CI-1",
    "LOCAL-FE-CI-2",
    "LOCAL-RC-1",
    "HIST-CAMPAIGN",
    "C-FIELD",
    "C-PROD",
    "C-W4",
    "C-OPT",
    "W1-S1",
    "W1-S2",
    "W1-S3",
    "W1-S4c",
    "W1-S4d-2",
    "W1-S4e-C1",
    "W2-S1",
    "W2-S2",
    "W3-S1a",
    "W3-S1b",
}
PLAN_IDS = {
    "V2",
    "OCT31",
    "AUG22",
    "AUG01",
    "JUL22",
    "JUL23",
    "FLOW-PROGRAM",
    "FLOW-WAVES",
    "FLOW-MASTER",
    "FLOW-REVIEW",
    "FLOW-HANDOFF",
    "PHASES",
    "TASKS",
    "LOCAL-ACCEPTANCE",
    "CAMPAIGN",
    "DARK-DEPLOYMENT",
}
CURRENT_GUIDES = (
    "AGENTS.md",
    "CONTEXT.md",
    "README.md",
    "PR_PHASE_PLAN.md",
    "docs/TASK_STATUS_TRACKING.md",
    "services/flow-monitoring/CLAUDE.md",
    "services/daily-chart-notifier/CLAUDE.md",
    "services/flow-monitoring/docs/remediation/REMEDIATION_MASTER.md",
    "services/flow-monitoring/docs/remediation/PR_REVIEW_GUIDE.md",
    "services/flow-monitoring/docs/remediation/HANDOFF.md",
)
RECORD_COLUMNS = (
    "ID",
    "Owner",
    "Source",
    "Local",
    "Runtime",
    "Production",
    "Family",
    "Evidence",
    "Disposition",
)
GATE_COLUMNS = ("ID", "Next gate", "Authorization", "Done criterion")
EVIDENCE_COLUMNS = ("ID", "Source refs", "Date", "Origin", "Candidate", "Family")
SOURCE_STATES = {
    "planned",
    "source-partial",
    "source-complete",
    "deferred-by-design",
    "not-applicable",
}
LOCAL_STATES = {"pending", "historical-pass", "local-gates-passed", "not-applicable"}
RUNTIME_STATES = {
    "not-reverified",
    "historical-accepted",
    "local-rc-accepted",
    "not-applicable",
}
NEW_PATHS = (
    "docs/development/DEVELOPMENT_COMPLETION_REGISTER.md",
    "docs/development/PLAN_SUPERSESSION_INDEX.md",
    "tests/planning/test_completion_register.py",
)


def parse_table(body: str, heading: str, columns: tuple[str, ...]) -> dict:
    marker = f"## {heading}\n"
    if body.count(marker) != 1:
        raise ValueError(f"missing or duplicate heading: {heading}")
    section = body.split(marker, 1)[1].split("\n## ", 1)[0]
    lines = [line.strip() for line in section.splitlines() if line.startswith("|")]
    cells = [[cell.strip() for cell in line.strip("|").split("|")] for line in lines]
    if len(cells) < 3 or tuple(cells[0]) != columns:
        raise ValueError(f"missing or invalid columns: {heading}")
    if not all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells[1]):
        raise ValueError("invalid table separator")
    records = {}
    for values in cells[2:]:
        if len(values) != len(columns) or not all(values):
            raise ValueError("missing record field")
        record = dict(zip(columns, values, strict=True))
        if record["ID"] in records:
            raise ValueError("duplicate record ID")
        records[record["ID"]] = record
    return records


def load_completion_register(body: str | None = None) -> dict:
    if body is None:
        assert REGISTER.is_file(), "P01 authoritative register is missing"
        body = REGISTER.read_text(encoding="utf-8")
    records = parse_table(body, "Completion register", RECORD_COLUMNS)
    gates = parse_table(body, "Remaining gates", GATE_COLUMNS)
    evidence = parse_table(body, "Evidence catalogue", EVIDENCE_COLUMNS)
    if records.keys() != gates.keys():
        raise ValueError("register/gate ID mismatch")
    for record_id, record in records.items():
        if record["Evidence"] not in evidence:
            raise ValueError("missing evidence identity")
        if record["Source"] not in SOURCE_STATES:
            raise ValueError("invalid source state")
        if (
            record["Local"] not in LOCAL_STATES
            or record["Runtime"] not in RUNTIME_STATES
        ):
            raise ValueError("invalid local/runtime state")
        if record["Production"] not in {"unaccepted", "not-applicable"}:
            raise ValueError("P01 cannot grant production acceptance or activation")
        record.update(gates[record_id])
        record["evidence_record"] = evidence[record["Evidence"]]
    return records


def validate_evidence_references(records: dict, root: Path = ROOT) -> None:
    for record_id, record in records.items():
        evidence = record["evidence_record"]
        refs = re.findall(
            r"`(repo|frontend|local|external):([^`]+)`", evidence["Source refs"]
        )
        if not refs or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", evidence["Date"]):
            raise ValueError("missing typed evidence reference/date")
        if evidence["Family"] != record["Family"]:
            raise ValueError("evidence family mismatch")
        for kind, location in refs:
            if kind == "repo":
                path = Path(location)
                if (
                    path.is_absolute()
                    or ".." in path.parts
                    or not (root / path).is_file()
                ):
                    raise ValueError("missing or unsafe repository source reference")
        if record["Source"] == "source-complete" and not any(
            kind in {"repo", "frontend"} for kind, _ in refs
        ):
            raise ValueError("source-complete needs source evidence")
        if record["Runtime"] == "local-rc-accepted":
            if (
                record_id != "LOCAL-RC-1"
                or record["Family"] != "local-rc"
                or record["Local"] != "local-gates-passed"
                or record["Production"] != "unaccepted"
                or evidence["Origin"] != "exact-sha-local-rc"
                or evidence["Candidate"]
                != f"backend={ACCEPTED_RC_BACKEND}; frontend={FRONTEND}"
            ):
                raise ValueError("runtime acceptance cannot transfer candidate/family")
        if record["Runtime"] == "historical-accepted":
            if (
                record_id != "LOCAL-RC-1"
                or record["Family"] != "local-rc"
                or record["Production"] != "unaccepted"
                or evidence["Candidate"]
                != f"backend={ACCEPTED_BACKEND}; frontend={FRONTEND}"
            ):
                raise ValueError("runtime acceptance cannot transfer candidate/family")
        if record["Local"] == "historical-pass" and evidence["Origin"] not in {
            "retained-V2-audit",
            "retained-acceptance",
            "retained-campaign",
        }:
            raise ValueError("historical pass needs retained evidence origin")


def test_register_has_one_disposition_per_reconciled_plan():
    records = load_completion_register()
    assert set(records) == WORK_IDS
    validate_evidence_references(records)
    assert INDEX.is_file(), "P01 supersession index is missing"
    plans = parse_table(
        INDEX.read_text(encoding="utf-8"),
        "Plan supersession",
        ("ID", "Artifact", "Storage", "Disposition", "Current authority"),
    )
    assert set(plans) == PLAN_IDS
    for record in plans.values():
        assert record["Current authority"] == "DEVELOPMENT_COMPLETION_REGISTER.md"
        if record["Storage"] == "tracked":
            assert (ROOT / record["Artifact"].strip("`")).is_file()
        else:
            assert record["Storage"] == "retained-local"
            assert (
                "](" not in record["Artifact"]
            ), "local-only artifact is not a repository link"
    assert (
        plans["OCT31"]["Disposition"]
        == "Superseded prospectively by V2; preserve unchanged"
    )


def test_source_and_activation_states_are_distinct():
    records = load_completion_register()
    for record_id in ("CP-SOURCE", "FE-SOURCE", "LOCAL-FE-CI-1", "LOCAL-FE-CI-2"):
        assert records[record_id]["Source"] == "source-complete"
        assert records[record_id]["Production"] == "unaccepted"
        assert records[record_id]["Runtime"] == "not-reverified"
    assert {
        rid
        for rid, record in records.items()
        if record["Runtime"] in {"local-rc-accepted", "historical-accepted"}
    } == {"LOCAL-RC-1"}
    assert all(record["Production"] != "activated" for record in records.values())


def test_completed_control_plan_items_reference_existing_wiring():
    records = load_completion_register()
    assert records["CP-SOURCE"]["Family"] == "source"
    tree = ast.parse((ROOT / "services/bff-water-planning/src/main.py").read_text())
    registered = {
        ast.unparse(call.args[0])
        for call in ast.walk(tree)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == "include_router"
        and call.args
    }
    assert {
        "control_plans.router",
        "planning_depth_roster.router",
        "planning_depths.router",
        "planning_depths_v2.router",
    } <= registered
    pm2 = (ROOT / "infra/pm2/build-irrigation-config.ts").read_text()
    assert "name: 'scheduler-control-dispatch'" in pm2
    assert "args: '-m jobs.shadow_dispatch_once'" in pm2
    suite = ast.parse(
        (ROOT / "ops/control-plan-read-local/run-stage-suite.py").read_text()
    )
    stage_order = next(
        ast.literal_eval(node.value)
        for node in suite.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "STAGE_ORDER"
            for target in node.targets
        )
    )
    assert stage_order == (
        "LOCAL-BASE-0",
        "LOCAL-RTA-1",
        "LOCAL-AC-1",
        "LOCAL-READ-ACT-1",
        "LOCAL-EVIDENCE-1",
        "LOCAL-GO-READ-1",
        "LOCAL-WRITE-FOUNDATION-1",
        "LOCAL-WRITE-UI-1",
        "LOCAL-PERSIST-ONLY-1",
        "LOCAL-WRITE-ACT-1",
    )
    baselines = [
        keyword.value
        for node in ast.walk(
            ast.parse(
                (
                    ROOT / "services/scheduler/src/jobs/shadow_dispatch_once.py"
                ).read_text()
            )
        )
        if isinstance(node, ast.Call)
        for keyword in node.keywords
        if keyword.arg == "baselines"
    ]
    assert any(isinstance(value, ast.Dict) and not value.keys for value in baselines)


def test_historical_campaign_and_rc_remain_separate():
    records = load_completion_register()
    assert records["LOCAL-RC-1"]["Family"] == "local-rc"
    assert records["LOCAL-RC-1"]["Runtime"] == "local-rc-accepted"
    assert "later code SHAs" not in records["LOCAL-RC-1"]["Disposition"]
    assert "any later SHA" in records["LOCAL-RC-1"]["Disposition"]
    assert records["HIST-CAMPAIGN"]["Family"] == "frozen-campaign"
    body = REGISTER.read_text()
    for token in (
        "campaign_ledger_eligible=false",
        "2026-08-20-nine-stage-orbstack-7f032c4c-attempt-1",
        "11 passed",
        "9 passed",
        BACKEND,
        ACCEPTED_BACKEND,
        ACCEPTED_RC_BACKEND,
        FRONTEND,
    ):
        assert token in body
    assert "No runtime acceptance transfers" in body


def test_deferred_w4_is_not_counted_as_missing_mvp():
    records = load_completion_register()
    for record_id in ("C-W4", "C-OPT"):
        assert records[record_id]["Source"] == "deferred-by-design"
        assert (
            records[record_id]["Disposition"] == "Excluded from the named dark release"
        )
    assert "persist-only" in records["C-W4"]["Next gate"]


def test_all_six_reviewed_remediation_ids_have_dispositions():
    records = load_completion_register()
    assert records["F-02"]["Source"] == "source-complete"
    assert records["F-05"]["Production"] == "unaccepted"
    for record_id in ("F-06", "F-09"):
        assert records[record_id]["Source"] == "source-partial"
        assert "legacy" in records[record_id]["Disposition"].lower()
    assert records["F-07-data"]["Source"] == "source-complete"
    assert (
        records["F-07-security"]["Disposition"]
        == "Security-open; source scan cannot prove rotation"
    )
    assert records["F-08-boot"]["Source"] == "source-complete"
    assert records["F-08-ingest"]["Source"] == "source-partial"
    assert "logging scaffold" in records["F-08-ingest"]["Disposition"]


def test_security_and_main_protection_are_required_release_rows():
    records = load_completion_register()
    for record_id in ("E1", "E2", "O-SEC", "O-HIST", "O-PROT-1"):
        assert records[record_id]["Owner"] == "Project owner (user)"
        assert records[record_id]["Production"] == "unaccepted"
    for record_id in ("S01", "O-SEC", "O-HIST", "O-CI", "O-PROT-1", "O-PROT-2"):
        assert record_id in records["P08-final"]["Next gate"]
    assert "documented-executed" in records["E2"]["Disposition"]
    assert "not freshly queried" in REGISTER.read_text()


def test_documentation_points_to_one_current_status_owner():
    for relative in CURRENT_GUIDES:
        body = (ROOT / relative).read_text()
        assert re.search(
            r"\[[^\]]+\]\(([^)]+DEVELOPMENT_COMPLETION_REGISTER\.md)\)", body
        ), f"missing current-status link: {relative}"
        link = re.search(r"\]\(([^)]+DEVELOPMENT_COMPLETION_REGISTER\.md)\)", body)[1]
        assert ((ROOT / relative).parent / link).resolve() == REGISTER
    agents = (ROOT / "AGENTS.md").read_text()
    assert "CLAUDE.md" in agents and "turbo typecheck" not in agents
    context = (ROOT / "CONTEXT.md").read_text(encoding="utf-8")
    assert "no root workspace" in context
    assert "Sensor Data Service (Go)" not in context
    assert "smartfarm-water-control" in context and "Irrigation Canal" in context
    assert "Updated: 2026-12-20" in context
    assert "Updated: 2026-12-13" not in context
    assert f"Accepted runtime remains backend `{ACCEPTED_BACKEND}`" not in context
    assert (
        f"Current exact-SHA accepted local runtime is backend `{ACCEPTED_RC_BACKEND}` with frontend `{FRONTEND}`"
        in context
    )
    assert (
        f"backend `{ACCEPTED_BACKEND}` with the same frontend is retained as the historical local-RC predecessor"
        in context
    )
    assert f"Backend `{BACKEND}`" in context
    assert "2026-12-20" in context and "11/11 passed" in context
    assert "campaign_ledger_eligible=false" in context
    assert "aws_actions_authorized=false" in context
    assert "No runtime acceptance transfers to a new combined candidate SHA" in context
    assert "local-RC acceptance grants no deployment, activation, or AWS authority" in context
    flow = (ROOT / "services/flow-monitoring/CLAUDE.md").read_text()
    assert "the wired gate flow law is inverted" not in flow
    assert "`_get_canal_capacity` returns a hardcoded `15.0`" not in flow
    notifier = (ROOT / "services/daily-chart-notifier/CLAUDE.md").read_text()
    assert "ignored local" in notifier and "committed `dist/`" not in notifier
    readme = (ROOT / "README.md").read_text()
    assert "Delete their local copies" not in readme
    assert "rotation" in readme and "history" in readme
    claude = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    assert "blanket docs/ rule" not in claude


def test_sensor_data_is_qualified_or_explicitly_blocked():
    records = load_completion_register()
    for record_id in ("SEN-GATE", "SEN-ACK", "P06-S"):
        assert records[record_id]["Source"] == "source-complete"
        assert records[record_id]["Local"] == "local-gates-passed"
        assert records[record_id]["Runtime"] == "not-reverified"
        assert records[record_id]["Production"] == "unaccepted"
        assert "P06" in records[record_id]["Next gate"]
        assert "PR #232" in records[record_id]["Next gate"]
        assert "4e4f4f3f" in records[record_id]["Disposition"]
        assert "PR #237" in records[record_id]["Disposition"]
        assert "13/13" in records[record_id]["Disposition"]
    assert "DeleteMessage" in records["SEN-ACK"]["Disposition"]
    assert records["P06-L"]["Source"] == "source-complete"
    assert records["P06-L"]["Local"] == "local-gates-passed"
    assert records["P06-L"]["Runtime"] == "not-reverified"
    assert records["P06-L"]["Production"] == "unaccepted"
    assert "12/12" in records["P06-L"]["Disposition"]
    assert "runner" in records["P06-L"]["Next gate"].lower()


@pytest.mark.parametrize(
    "mutation", ["duplicate", "missing-field", "unknown-state", "activation"]
)
def test_register_parser_rejects_incomplete_or_ambiguous_records(mutation):
    row = "| SAMPLE | Project owner (user) | planned | pending | not-reverified | unaccepted | source | EV | Planned |"
    body = (
        "## Completion register\n| "
        + " | ".join(RECORD_COLUMNS)
        + " |\n| "
        + " | ".join("---" for _ in RECORD_COLUMNS)
        + " |\n"
        + row
        + "\n"
        "## Remaining gates\n| ID | Next gate | Authorization | Done criterion |\n"
        "| --- | --- | --- | --- |\n| SAMPLE | Gate | Approval | Proof |\n"
        "## Evidence catalogue\n| ID | Source refs | Date | Origin | Candidate | Family |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
        "| EV | `repo:README.md` | 2026-11-02 | source-inspected | baseline | source |\n"
    )
    if mutation == "duplicate":
        body = body.replace(row, row + "\n" + row)
    elif mutation == "missing-field":
        body = body.replace("| Planned |", "|  |")
    elif mutation == "unknown-state":
        body = body.replace("| planned |", "| complete |")
    else:
        body = body.replace("| unaccepted |", "| activated |")
    with pytest.raises(ValueError):
        load_completion_register(body)


@pytest.mark.parametrize(
    ("mutation", "expected_error"),
    [
        ("no-evidence", "missing typed evidence reference/date"),
        ("missing-source", "missing or unsafe repository source reference"),
        ("wrong-sha", "runtime acceptance cannot transfer candidate/family"),
        ("stale-rc-sha", "runtime acceptance cannot transfer candidate/family"),
        ("wrong-family", "runtime acceptance cannot transfer candidate/family"),
        ("row-transfer", "runtime acceptance cannot transfer candidate/family"),
        (
            "historical-accepted-wrong-sha",
            "runtime acceptance cannot transfer candidate/family",
        ),
    ],
)
def test_completed_claims_reject_missing_evidence_or_candidate_transfer(
    mutation, expected_error
):
    records = copy.deepcopy(load_completion_register())
    evidence = records["LOCAL-RC-1"]["evidence_record"]
    if mutation == "no-evidence":
        evidence["Source refs"] = "none"
    elif mutation == "missing-source":
        evidence["Source refs"] = "`repo:nonexistent/source.py`"
    elif mutation == "wrong-sha":
        evidence["Candidate"] = f"backend={BACKEND}; frontend={FRONTEND}"
    elif mutation == "stale-rc-sha":
        evidence["Candidate"] = f"backend={ACCEPTED_BACKEND}; frontend={FRONTEND}"
    elif mutation == "wrong-family":
        records["LOCAL-RC-1"]["Family"] = "frozen-campaign"
        evidence["Family"] = "frozen-campaign"
    elif mutation == "row-transfer":
        records["C-PROD"]["Family"] = "local-rc"
        records["C-PROD"]["Runtime"] = "local-rc-accepted"
        records["C-PROD"]["Local"] = "local-gates-passed"
        records["C-PROD"]["evidence_record"] = copy.deepcopy(evidence)
    else:
        records["LOCAL-RC-1"]["Runtime"] = "historical-accepted"
        evidence["Candidate"] = f"backend={ACCEPTED_RC_BACKEND}; frontend={FRONTEND}"
    with pytest.raises(ValueError, match=expected_error):
        validate_evidence_references(records)


@pytest.fixture
def ignore_sandbox(tmp_path):
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text((ROOT / ".gitignore").read_text())
    return tmp_path


def is_ignored(root: Path, path: str) -> bool:
    result = subprocess.run(
        [
            "git",
            "-c",
            "core.excludesFile=/dev/null",
            "-c",
            "core.ignoreCase=false",
            "check-ignore",
            "--no-index",
            "-q",
            "--",
            path,
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode in (0, 1), result.stderr
    return result.returncode == 0


@pytest.mark.parametrize("path", NEW_PATHS)
def test_p01_paths_are_trackable_without_force_add(ignore_sandbox, path):
    assert not is_ignored(ignore_sandbox, path), f"approved P01 path is ignored: {path}"


@pytest.mark.parametrize(
    "path",
    [
        "docs/development/.env",
        "tests/planning/.env.local",
        "docs/development/operator.pem",
        "tests/planning/operator.key",
        "docs/development/credentials.json",
        "docs/credentials-prod.json",
        "credentials.yaml",
        "services/scheduler/tests/credentials-fixture.json",
        "services/scheduler/tests/credentials_dev.json",
        "services/ros/tests/credentials_dev.json",
        "services/scheduler/tests/override.local.js",
        "services/ros/tests/foo.local.js",
        "tests/planning/snapshot.sql",
        "services/ros-gis-integration/migrations/production-dump.sql",
        "db-dump.sql",
        "services/scheduler/tests/seed.sql",
        "tests/planning/__pycache__/test_completion_register.pyc",
        "services/scheduler/tests/private.key",
        "services/scheduler/tests/.env",
        "k3s-kubeconfig.yaml",
        "docs/k3s-kubeconfig.yaml",
        "scripts/prod-kubeconfig.yaml",
        "kubeconfig.yaml",
        "kubeconfig",
        "backup.dump",
        "db.bak",
        "db.backup",
        "docs/Anydesk.md",
        "docs/TAILSCALE_SCADA_SUBNET_ROUTER.md",
        "docs/.todos-cache",
        "docs/local_photo.jpg",
        "docs/sub/local_photo.jpg",
        "docs/local_sheet.xlsx",
        "docs/sub/local_sheet.xlsx",
        "docs/งาน IOT/sample.xlsx",
        "docs/test-venv/lib/python3.13/site-packages/pkg.py",
        "docs/mb2-devlogs.md",
        "docs/development/MB2-final-devlog.md",
        "docs/development/CODEBASE_REVIEW_2026-12-07.md",
        "scripts/setup-windows-remote-access.ps1",
        "scripts/populate-munbon-areas.sh",
        "services/bff-water-planning/scripts/deploy_bff_service.sh",
        "services/bff-water-control/scripts/populate-water-control-algorithms.js",
        "services/bff-water-planning/.github/workflows/deploy.yml",
        "services/smartfarm-water-control/docs/BASELINE-WATER-DEMANDS.md",
        "services/smartfarm-water-control/scripts/complete-migration-to-munbon-dev.js",
        "docs/claude-sessions/activity.log",
    ],
)
def test_gitignore_preserves_secret_and_local_hygiene_guards(ignore_sandbox, path):
    assert is_ignored(ignore_sandbox, path), f"unapproved path became trackable: {path}"


@pytest.mark.parametrize(
    "path",
    [
        ".github/CODEOWNERS",
        ".github/workflows/secret-scan.yml",
        "docs/development/SENSOR_CHART_PR_DISPOSITION.md",
        "docs/claude-sessions/README.md",
        "docs/unrelated.md",
        "tests/unrelated.py",
        "scripts/new_helper.py",
        "services/bff-water-planning/migrations/011_example.sql",
        "services/flow-monitoring/scripts/build_scada_config.py",
        "services/scheduler/scripts/ops/ec2_connection_probe.py",
        "services/ros-gis-integration/migrations/0001_dataset_version_parent.up.sql",
        "services/auth/tests/token-signer.test.js",
        "services/bff-water-planning/scripts/load_crop_registry.py",
    ],
)
def test_step_0_3_unignored_repo_paths_are_trackable(ignore_sandbox, path):
    assert not is_ignored(
        ignore_sandbox, path
    ), f"repo path is unexpectedly ignored: {path}"


def test_s01_and_p01_status_and_zero_baseline():
    records = load_completion_register()
    assert records["P01"]["Source"] == "source-complete"
    assert records["P01"]["Local"] == "local-gates-passed"
    assert records["P01"]["Production"] == "not-applicable"
    assert "exact ignore exceptions" not in records["P01"]["Done criterion"]
    assert records["S01"]["Source"] == "source-complete"
    assert records["S01"]["Local"] == "local-gates-passed"
    assert records["S01"]["Production"] == "unaccepted"
    body = REGISTER.read_text(encoding="utf-8")
    for token in (
        "Path B",
        "2026-12-13",
        "PR #203",
        "9f16f7cc",
        "PRs #204–#222",
        "T-END",
    ):
        assert token in body
    baseline_lines = [
        line.strip()
        for line in (ROOT / ".security/full-tree-baseline.txt")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert baseline_lines == []
    for gate_id in ("O-SEC", "O-HIST", "O-CI", "O-PROT-1", "O-PROT-2"):
        assert records[gate_id]["Production"] == "unaccepted"


def test_p07_disposition_and_legacy_sf_retirement():
    assert not (ROOT / "services/smart-farm-water-control/.env.example").exists()
    disposition_path = ROOT / "docs/development/SENSOR_CHART_PR_DISPOSITION.md"
    assert disposition_path.is_file()
    disposition = disposition_path.read_text(encoding="utf-8")
    for token in (
        "#1",
        "#2",
        "#3",
        "11-17-feat_sensor-data_add_water_level_smoothing_with_hampel_filter_ema",
        "11-18-frontend-water-level-graphs_fixed",
        "11-18-fix_sensor-data_fix_timestamp_format_and_update_frontend_x-axis_for_moisture_water-level_graphs",
        "fdc102ab",
    ):
        assert token in disposition
    records = load_completion_register()
    assert records["LEGACY-SF"]["Source"] == "source-complete"
    assert records["LEGACY-SF"]["Local"] == "local-gates-passed"
    context = (ROOT / "CONTEXT.md").read_text(encoding="utf-8")
    assert "retired" in context.lower()
    assert "one tracked template" not in context


def test_codeowners_guards_security_and_ci_paths():
    codeowners_path = ROOT / ".github/CODEOWNERS"
    assert codeowners_path.is_file()
    lines = [
        line.strip().split()
        for line in codeowners_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    mapping = {parts[0]: parts[1:] for parts in lines}
    for guarded_path in (
        "/.github/workflows/",
        "/.security/",
        "/.github/CODEOWNERS",
        "/tools/security/",
        "/tests/security/",
    ):
        assert "@SubhajL" in mapping.get(guarded_path, [])


@pytest.mark.parametrize(
    "path",
    [
        "ops/control-plan-read-local/tests/test_local_artifacts.py",
        "services/scheduler/tests/unit/test_control_plan_campaign_identity.py",
        "services/flow-monitoring/docs/remediation/HANDOFF.md",
        "services/bff-water-planning/migrations/009_crop_registry.sql",
    ],
)
def test_p01_allowlist_preserves_existing_scoped_exceptions(ignore_sandbox, path):
    assert not is_ignored(ignore_sandbox, path)


@pytest.mark.parametrize(
    "path", ["AGENTS.md", "docs/development/DEVELOPMENT_COMPLETION_REGISTER.md"]
)
def test_current_guides_use_session_implementation_not_retired_writers(path):
    body = (ROOT / path).read_text(encoding="utf-8")
    assert "current session model" in body
    assert "Luna" not in body
    assert "g2-coding" in body and "g2-qcheck" in body


def test_ros_historical_pass_cites_retained_test_log():
    records = load_completion_register()
    for record_id in ("F-06", "F-09"):
        assert records[record_id]["Local"] == "historical-pass"
        refs = records[record_id]["evidence_record"]["Source refs"]
        assert (
            "`external:munbon-plan-audit-20261031-111230/ros-roster-source.log`" in refs
        )


def test_register_sync_tracks_p07_closure_live_codeowners_and_two_stage_fallback():
    records = load_completion_register()
    assert records["P07"]["Source"] == "source-complete"
    assert "#3 -> #2 -> #1" in records["P07"]["Disposition"]
    assert "pending" not in records["P07"]["Disposition"].lower()
    assert "Step 0.3 hygiene three-run" not in records["P01"]["Next gate"]
    assert "require_code_owner_reviews: true" in records["O-PROT-1"]["Disposition"]
    assert "enforce_admins: false" in records["O-PROT-1"]["Disposition"]
    for open_id in ("O-SEC", "O-HIST", "O-CI", "O-PROT-1"):
        assert records[open_id]["Local"] == "pending"
        assert records[open_id]["Production"] == "unaccepted"
    body = REGISTER.read_text(encoding="utf-8")
    for token in (
        "superseded in sequencing",
        "v0.9-dark-pm2-hardened",
        "release/dark-pm2-hardened",
        "PR #223",
        "PR #224",
        "PR #225",
        "PR #226",
    ):
        assert token in body


def test_register_sync_tracks_p1_1_s4_p1_2a_p1_2b_and_p1_2c():
    records = load_completion_register()
    assert records["P01"]["Source"] == "source-complete"
    assert records["P01"]["Local"] == "local-gates-passed"
    assert records["S01"]["Source"] == "source-complete"
    assert records["S01"]["Local"] == "local-gates-passed"
    assert records["P07"]["Source"] == "source-complete"
    assert records["P07"]["Local"] == "local-gates-passed"
    assert records["LEGACY-SF"]["Source"] == "source-complete"
    assert records["LEGACY-SF"]["Local"] == "local-gates-passed"
    for open_id in ("O-SEC", "O-HIST", "O-CI", "O-PROT-1", "O-PROT-2"):
        assert records[open_id]["Local"] == "pending"
        assert records[open_id]["Production"] == "unaccepted"
    assert (
        records["LOCAL-RC-1"]["evidence_record"]["Candidate"]
        == f"backend={ACCEPTED_RC_BACKEND}; frontend={FRONTEND}"
    )
    body = REGISTER.read_text(encoding="utf-8")
    for token in (
        "2026-12-19",
        "PR #227",
        "d6e45c48",
        "PR #228",
        "dab16304",
        "PR #229",
        "23008b30",
        "PR #230",
        "080a0efa",
        "080a0efac42444750d225ed03dceec18e23576db",
        "P1-2A",
        "P1-2B",
        "P1-2C",
        "P1-3",
    ):
        assert token in body


def test_register_sync_tracks_phase_2_closeout_p1_3_p2_1_and_p2_2():
    records = load_completion_register()
    assert records["P01"]["Source"] == "source-complete"
    assert records["P01"]["Local"] == "local-gates-passed"
    assert records["P01"]["Runtime"] == "not-applicable"
    assert records["P01"]["Production"] == "not-applicable"
    for record_id in ("P02", "P02-D"):
        assert records[record_id]["Source"] == "source-complete"
        assert records[record_id]["Local"] == "local-gates-passed"
        assert records[record_id]["Runtime"] == "not-reverified"
        assert records[record_id]["Production"] == "unaccepted"
        assert "PR #233" in records[record_id]["Disposition"]
        assert "63c3a6de" in records[record_id]["Disposition"]
        assert "unauthorized" in records[record_id]["Disposition"].lower()
    for record_id in ("P03", "P04"):
        assert records[record_id]["Source"] == "source-complete"
        assert records[record_id]["Local"] == "local-gates-passed"
        assert records[record_id]["Runtime"] == "not-reverified"
        assert records[record_id]["Production"] == "unaccepted"
        assert "PR #234" in records[record_id]["Disposition"]
        assert "eca4a40f" in records[record_id]["Disposition"]
        assert "unauthorized" in records[record_id]["Disposition"].lower()
    assert "unauthorized" in records["P04"]["Next gate"].lower()
    assert "remains separately authorized" not in records["P04"]["Next gate"].lower()
    for open_id in ("O-SEC", "O-HIST", "O-CI", "O-PROT-1", "O-PROT-2"):
        assert records[open_id]["Local"] == "pending"
        assert records[open_id]["Production"] == "unaccepted"
    assert "PRs #224–#238" in records["O-CI"]["Disposition"]
    assert (
        records["LOCAL-RC-1"]["evidence_record"]["Candidate"]
        == f"backend={ACCEPTED_RC_BACKEND}; frontend={FRONTEND}"
    )
    assert records["P01"]["Evidence"] == "EV-P01"
    assert (
        records["P01"]["evidence_record"]["Origin"]
        == "main-plus-wave-b-reconciliation-sync"
    )
    assert records["P01"]["evidence_record"]["Candidate"].startswith(
        f"backend={WAVE_B_SYNC_BASE}"
    )
    assert records["P02"]["Evidence"] == "EV-SF"
    assert records["P02-D"]["Evidence"] == "EV-SF-PM2"
    for record_id in ("P02", "P02-D", "P06-S", "SEN-GATE", "SEN-ACK", "P06-L"):
        assert records[record_id]["evidence_record"]["Origin"] == "p3a-p06l-verified"
        assert records[record_id]["evidence_record"]["Candidate"].startswith(
            f"backend={ACCEPTED_RC_BACKEND}"
        )
    for record_id in ("P03", "P04"):
        assert records[record_id]["Evidence"] == "EV-NOTIFIER"
        assert records[record_id]["evidence_record"]["Origin"] == "p2-2-merged-main"
        assert records[record_id]["evidence_record"]["Candidate"].startswith(
            "backend=eca4a40f1b2e40ba8b5f8adb0bcb23352f61fa21"
        )
    for record_id in ("P06-S", "SEN-GATE", "SEN-ACK"):
        assert records[record_id]["Evidence"] == "EV-SENSOR"
    assert records["P06-L"]["Evidence"] == "EV-LAB"
    assert records["CP-SOURCE"]["Evidence"] == "EV-CP"
    assert "PR #231" in records["CP-SOURCE"]["Disposition"]
    assert records["CP-SOURCE"]["evidence_record"]["Origin"] == "retained-V2-audit"
    assert (
        records["CP-SOURCE"]["evidence_record"]["Candidate"]
        == "backend=2a53090c608331b282e331502ae1ec5851ae9c15"
    )
    body = REGISTER.read_text(encoding="utf-8")
    assert "approved future implementation contract" not in body
    for token in (
        "PR #231",
        "a6f095ef",
        "PR #232",
        "4e4f4f3f",
        "PR #233",
        "63c3a6de",
        "PR #234",
        "eca4a40f",
        "eca4a40f1b2e40ba8b5f8adb0bcb23352f61fa21",
        "P2-1",
        "P2-2",
        "v22.22.3",
        "release/dark-pm2-hardened",
        "v0.9-dark-pm2-hardened",
    ):
        assert token in body


def test_register_sync_tracks_phase_3a_p06l_and_fresh_local_rc_1():
    records = load_completion_register()
    for record_id in ("P02", "P02-D", "P06-L", "P06-S", "SEN-GATE", "SEN-ACK"):
        assert records[record_id]["Source"] == "source-complete"
        assert records[record_id]["Local"] == "local-gates-passed"
        assert records[record_id]["Runtime"] == "not-reverified"
        assert records[record_id]["Production"] == "unaccepted"
        refs = records[record_id]["evidence_record"]["Source refs"]
        assert "`external:p06-l-20261220-deb416af/`" in refs
        assert ACCEPTED_RC_BACKEND in records[record_id]["evidence_record"]["Candidate"]
    assert "344/344" in records["P02"]["Disposition"]
    assert "344/344" in records["P02"]["evidence_record"]["Candidate"]
    assert "336/336" not in records["P02"]["Disposition"]
    assert "336/336" not in records["P02"]["evidence_record"]["Candidate"]
    assert "12/12 PASS (4 targets x3)" in records["P06-L"]["evidence_record"]["Candidate"]
    assert "12/12 PASS x3" not in records["P06-L"]["evidence_record"]["Candidate"]
    assert records["LOCAL-RC-1"]["Source"] == "source-complete"
    assert records["LOCAL-RC-1"]["Local"] == "local-gates-passed"
    assert records["LOCAL-RC-1"]["Runtime"] == "local-rc-accepted"
    assert records["LOCAL-RC-1"]["Production"] == "unaccepted"
    assert "01MA9R2ADVS3SA9049DNTJ9Y0Q" in records["LOCAL-RC-1"]["Disposition"]
    assert (
        "1e7a06387b8e5860ac947cffac5f545c70ac675d40e69629f997c5ea0cac0fa6"
        in records["LOCAL-RC-1"]["Disposition"]
    )
    assert records["LOCAL-RC-1"]["evidence_record"]["Candidate"] == (
        f"backend={ACCEPTED_RC_BACKEND}; frontend={FRONTEND}"
    )
    for open_id in ("O-CI", "O-PROT-2", "O-SEC", "O-HIST", "O-PROT-1", "P08-final"):
        assert records[open_id]["Local"] == "pending"
        assert records[open_id]["Production"] == "unaccepted"
    assert "secret-scan.yml" in records["O-PROT-2"]["Disposition"]
    assert "paths:" in records["O-PROT-2"]["Disposition"]
    assert "app_id" in records["O-PROT-2"]["Next gate"]
    assert "frontend required checks" in records["O-PROT-2"]["Next gate"]
    body = REGISTER.read_text(encoding="utf-8")
    for token in (
        "2026-12-20",
        "PR #235",
        "254772b7",
        "PR #236",
        "ccf44bcc",
        "PR #237",
        "28164376",
        "PR #238",
        "deb416af",
        "v0.9.1-dark-pm2-hardened",
        "01MA9R2ADVS3SA9049DNTJ9Y0Q",
        "1e7a06387b8e5860ac947cffac5f545c70ac675d40e69629f997c5ea0cac0fa6",
        "p06-l-20261220-deb416af",
    ):
        assert token in body


class _Redacted:
    """Wrapper whose repr/str hide wrapped values from pytest tracebacks and showlocals."""

    __slots__ = ("_value",)

    def __init__(self, value: Any) -> None:
        self._value = value

    def unwrap(self) -> Any:
        return self._value

    def __repr__(self) -> str:
        return "<redacted>"

    def __str__(self) -> str:
        return "<redacted>"


_GATE3_PINNED_RC_SHA256 = (
    "1e7a06387b8e5860ac947cffac5f545c70ac675d40e69629f997c5ea0cac0fa6"
)


def _clean_git_env_for_planning() -> dict[str, str]:
    return {
        key: val
        for key, val in os.environ.items()
        if not key.startswith("GIT_")
    } | {
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
    }


def _c1_source_commit_present_for_planning(repo: Path, commit: str) -> bool:
    proc = subprocess.run(
        ["git", "-C", str(repo), "--no-lazy-fetch", "--no-replace-objects", "cat-file", "-t", commit],
        env=_clean_git_env_for_planning(),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0:
        if proc.stderr.strip():
            raise AssertionError("git cat-file emitted unexpected stderr")
        if proc.stdout.strip() != "commit":
            raise AssertionError("unexpected object type for pinned C1 source")
        return True
    err_lines = [ln.strip().lower() for ln in proc.stderr.splitlines() if ln.strip()]
    allowed_missing = {
        f"fatal: not a valid object name {commit.lower()}",
        "fatal: git cat-file: could not get object info",
    }
    if len(err_lines) == 1 and err_lines[0] in allowed_missing:
        return False
    raise AssertionError(f"git cat-file failed unexpectedly (rc={proc.returncode})")


def _load_c1_module_from_path(mod_name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        raise AssertionError(f"cannot load module spec for {path.name}")
    mod = importlib.util.module_from_spec(spec)
    prev = sys.modules.get(mod_name)
    sys.modules[mod_name] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        if prev is None:
            sys.modules.pop(mod_name, None)
        else:
            sys.modules[mod_name] = prev
        raise
    if prev is None:
        sys.modules.pop(mod_name, None)
    else:
        sys.modules[mod_name] = prev
    return mod


def _parse_manifest_retired_tokens(
    target: Path,
) -> tuple[str | None, _Redacted | None]:
    tree = ast.parse(target.read_text(encoding="utf-8"))
    found: dict[str, tuple[str, ...]] = {}
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id in {"S1B_ARCHIVE_HOLD_ROOT_FILES", "C1_RETIRED_DIRS"}
        ):
            value = ast.literal_eval(node.value)
            if (
                not isinstance(value, tuple)
                or not value
                or not all(isinstance(x, str) and x for x in value)
            ):
                return ("invalid manifest retired-token tuple", None)
            found[node.targets[0].id] = value
    if set(found) != {"S1B_ARCHIVE_HOLD_ROOT_FILES", "C1_RETIRED_DIRS"}:
        return ("missing expected retired-token constants in manifest", None)
    tokens: set[str] = set()
    for raw in (*found["S1B_ARCHIVE_HOLD_ROOT_FILES"], *found["C1_RETIRED_DIRS"]):
        tokens.add(unicodedata.normalize("NFC", raw).lower())
    return (None, _Redacted(tokens))


def _load_retired_c1_tokens_from_manifest(
    manifest_path: Path | None = None,
) -> _Redacted:
    __tracebackhide__ = True
    target = manifest_path or (ROOT / "tests/planning/test_repo_hygiene_manifest.py")
    err, tokens_box = _parse_manifest_retired_tokens(target)
    if err is not None or tokens_box is None:
        raise AssertionError(err or "failed to parse manifest retired tokens")
    tokens = tokens_box.unwrap()

    c1_mod = _load_c1_module_from_path(
        "_c1_inventory_register_guard", ROOT / "tools/dev/c1_inventory.py"
    )
    if c1_mod._SOURCE != W1_S4_C1_SOURCE:
        raise AssertionError("c1_inventory._SOURCE drift detected")
    tokens.add(unicodedata.normalize("NFC", Path(c1_mod._EXECUTABLE).name).lower())

    if _c1_source_commit_present_for_planning(ROOT, W1_S4_C1_SOURCE):
        snapshot = c1_mod._snapshot(ROOT, W1_S4_C1_SOURCE)
        if len(snapshot) != 59 or sum(entry.size for entry in snapshot.values()) != 25_657_354:
            raise AssertionError("pinned C1 snapshot count or byte mismatch")
        for rel_path, entry in snapshot.items():
            tokens.add(unicodedata.normalize("NFC", rel_path).lower())
            nested = rel_path.rsplit("/", 1)[-1]
            if nested:
                tokens.add(unicodedata.normalize("NFC", nested).lower())
            tokens.add(entry.oid.lower())

    return _Redacted(tuple(sorted(tokens)))


def _compute_sanitization_violation(
    text_box: _Redacted,
    *,
    label: str,
    retired_box: _Redacted,
    allow_at_count: int = 0,
    allowed_hex64: frozenset[str] = frozenset(),
) -> str | None:
    text_nfc = unicodedata.normalize("NFC", text_box.unwrap())
    email_re = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
    ipv4_re = re.compile(r"(?<![0-9.])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![0-9]|\.[0-9])")
    hex64_re = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{64}(?![0-9a-fA-F])")
    personal_path_re = re.compile(r"/(?:Users|home)/[^\s`'\"|]+")
    secret_prefixes = ("ya" + "29.", "AGE-" + "SECRET-KEY-")

    if email_re.search(text_nfc) is not None:
        return f"email literal found in {label}"
    if text_nfc.count("@") != allow_at_count:
        return f"unexpected at-sign count in {label}"
    if ipv4_re.search(text_nfc) is not None:
        return f"IPv4 literal found in {label}"
    disallowed_hex64 = sum(
        1 for match in hex64_re.finditer(text_nfc) if match.group(0).lower() not in allowed_hex64
    )
    if disallowed_hex64:
        return f"64-hex digest literal found in {label} ({disallowed_hex64})"
    if personal_path_re.search(text_nfc) is not None:
        return f"personal path literal found in {label}"
    if any(prefix.lower() in text_nfc.lower() for prefix in secret_prefixes):
        return f"credential prefix found in {label}"

    lowered = text_nfc.lower()
    leaked_count = sum(1 for token in retired_box.unwrap() if token in lowered)
    if leaked_count:
        return f"retired Track C1 token leaked into {label} ({leaked_count})"
    return None


def _assert_sanitized_gate3_text(
    text_box: _Redacted,
    *,
    label: str,
    retired_box: _Redacted,
    allow_at_count: int = 0,
    allowed_hex64: frozenset[str] = frozenset(),
) -> None:
    __tracebackhide__ = True
    violation = _compute_sanitization_violation(
        text_box,
        label=label,
        retired_box=retired_box,
        allow_at_count=allow_at_count,
        allowed_hex64=allowed_hex64,
    )
    if violation is not None:
        raise AssertionError(violation)


def _extract_markdown_section_redacted(body_box: _Redacted, heading: str) -> _Redacted:
    __tracebackhide__ = True
    marker = f"## {heading}\n"
    if body_box.unwrap().count(marker) != 1:
        raise AssertionError(f"missing or duplicate section: {heading}")
    section = body_box.unwrap().split(marker, 1)[1].split("\n## ", 1)[0]
    return _Redacted(section)


def _extract_phase3b_summary_paragraph(body_box: _Redacted) -> _Redacted:
    __tracebackhide__ = True
    match = re.search(
        r"^\*\*Phase 3B `W1-S4`[\s\S]*?(?=\n\n|\Z)",
        body_box.unwrap(),
        flags=re.MULTILINE,
    )
    if match is None:
        raise AssertionError("missing Phase 3B W1-S4 summary paragraph")
    return _Redacted(match.group(0))


def _scan_files_with_repo_scanner(paths: tuple[Path, ...]) -> int:
    __tracebackhide__ = True
    scanner = _load_c1_module_from_path(
        "_repo_secret_scanner_register_guard", ROOT / "tools/security/scan_tracked_secrets.py"
    )
    policy = scanner._load_policy(ROOT, "HEAD", object_id_length=40)
    total = 0
    for path in paths:
        rel = path.relative_to(ROOT).as_posix()
        findings = scanner._classify_blob(rel, path.read_bytes(), policy, frozenset())
        total += len(findings)
    return total


def test_gate3_sanitization_helper_blocks_leaks_without_echo(tmp_path: Path):
    canary_box = _Redacted(f"canary_{secrets.token_hex(4)}_caf\u00e9.csv")
    canary_nfd = _Redacted(unicodedata.normalize("NFD", canary_box.unwrap()))
    assert canary_nfd.unwrap() != canary_box.unwrap()
    retired_box = _Redacted((unicodedata.normalize("NFC", canary_box.unwrap()).lower(),))

    email_box = _Redacted(f"ops-{secrets.token_hex(4)}" + "@" + "example.invalid")
    at_box = _Redacted("@" + secrets.token_hex(4))
    ip_box = _Redacted(f"10.0.{secrets.randbelow(200) + 10}.{secrets.randbelow(200) + 10}")
    hex_box = _Redacted(secrets.token_hex(32))
    path_box = _Redacted("/Us" + f"ers/canary_{secrets.token_hex(4)}/private")
    age_box = _Redacted("AGE-" + "SECRET-KEY-" + secrets.token_hex(4))
    ya_box = _Redacted("ya" + "29.synthetic-canary-" + secrets.token_hex(4))

    for bad_box, pattern, sentinel_box in (
        (_Redacted(f"contact {email_box.unwrap()}"), "email literal", email_box),
        (_Redacted(f"see {at_box.unwrap()}"), "unexpected at-sign", at_box),
        (_Redacted(f"host {ip_box.unwrap()}"), "IPv4 literal", ip_box),
        (_Redacted(f"digest {hex_box.unwrap()}"), "64-hex digest", hex_box),
        (_Redacted(f"path {path_box.unwrap()}"), "personal path", path_box),
        (_Redacted(f"key {age_box.unwrap()}"), "credential prefix", age_box),
        (_Redacted(f"tok {ya_box.unwrap()}"), "credential prefix", ya_box),
        (_Redacted(f"leaked {canary_nfd.unwrap()}"), "retired Track C1 token", canary_nfd),
    ):
        with pytest.raises(AssertionError, match=pattern) as exc_info:
            _assert_sanitized_gate3_text(
                bad_box,
                label="unit-check",
                retired_box=retired_box,
            )
        rendered = str(exc_info.getrepr(style="long", showlocals=True))
        formatted = "".join(
            traceback.TracebackException.from_exception(
                exc_info.value, capture_locals=True
            ).format()
        )
        for leak_box in (canary_box, canary_nfd, sentinel_box):
            if leak_box.unwrap() in rendered or leak_box.unwrap() in formatted:
                raise AssertionError("sanitization failure echoed sensitive value")

    c1_mod = _load_c1_module_from_path(
        "_c1_inventory_script_canary", ROOT / "tools/dev/c1_inventory.py"
    )
    script_name_box = _Redacted(Path(c1_mod._EXECUTABLE).name)
    real_retired_box = _load_retired_c1_tokens_from_manifest()
    with pytest.raises(AssertionError, match="retired Track C1 token") as exc_script:
        _assert_sanitized_gate3_text(
            _Redacted(f"mentions {script_name_box.unwrap()}"),
            label="unit-script",
            retired_box=real_retired_box,
        )
    script_rendered = str(exc_script.getrepr(style="long", showlocals=True))
    script_formatted = "".join(
        traceback.TracebackException.from_exception(
            exc_script.value, capture_locals=True
        ).format()
    )
    if (
        script_name_box.unwrap() in script_rendered
        or script_name_box.unwrap() in script_formatted
    ):
        raise AssertionError("sanitization failure echoed script basename")

    wrapped = _Redacted(f"**Phase 3B `W1-S4` line 1\nwrapped line {canary_box.unwrap()}\n\nnext")
    with pytest.raises(AssertionError, match="retired Track C1 token"):
        _assert_sanitized_gate3_text(
            _extract_phase3b_summary_paragraph(wrapped),
            label="wrapped-summary",
            retired_box=retired_box,
        )

    bad_manifest = tmp_path / "bad_manifest.py"
    bad_manifest.write_text(
        f'S1B_ARCHIVE_HOLD_ROOT_FILES = ("{canary_box.unwrap()}", 123)\n'
        'C1_RETIRED_DIRS = ("d",)\n',
        encoding="utf-8",
    )
    with pytest.raises(AssertionError, match="invalid manifest retired-token tuple") as exc_man:
        _load_retired_c1_tokens_from_manifest(bad_manifest)
    man_rendered = str(exc_man.getrepr(style="long", showlocals=True))
    man_formatted = "".join(
        traceback.TracebackException.from_exception(
            exc_man.value, capture_locals=True
        ).format()
    )
    if canary_box.unwrap() in man_rendered or canary_box.unwrap() in man_formatted:
        raise AssertionError("manifest validator echoed canary value")


def test_register_sync_tracks_w1_s4_and_track_c1_closure():
    records = load_completion_register()
    validate_evidence_references(records)

    assert records["P01"]["Source"] == "source-complete"
    assert records["P01"]["Local"] == "local-gates-passed"
    assert records["P01"]["Runtime"] == "not-applicable"
    assert records["P01"]["Production"] == "not-applicable"
    assert records["P01"]["evidence_record"]["Date"] == "2027-01-02"
    assert (
        records["P01"]["evidence_record"]["Origin"]
        == "main-plus-wave-b-reconciliation-sync"
    )
    assert records["P01"]["evidence_record"]["Candidate"].startswith(
        f"backend={WAVE_B_SYNC_BASE}"
    )
    assert "three-run" in records["P01"]["Next gate"]
    assert "PRs `#224`–`#240`" in records["P01"]["Next gate"]
    assert "PRs #239–#240" in records["P01"]["evidence_record"]["Candidate"]

    for record_id in ("W1-S4c", "W1-S4d-2", "W1-S4e-C1"):
        assert records[record_id]["Source"] == "source-complete"
        assert records[record_id]["Local"] == "local-gates-passed"
        assert records[record_id]["Runtime"] == "not-reverified"
        assert records[record_id]["Production"] == "unaccepted"
        assert records[record_id]["Family"] == "source"

    assert records["W1-S4c"]["Evidence"] == "EV-W1-S4C"
    assert records["W1-S4c"]["evidence_record"]["Date"] == "2026-12-26"
    assert records["W1-S4c"]["evidence_record"]["Origin"] == "w1-s4c2-merged-main"
    assert records["W1-S4c"]["evidence_record"]["Candidate"].startswith(
        "backend=78841305faaa71f36f05e4785f5ec7098649dc89"
    )
    assert "no Bucket Lock" in records["W1-S4c"]["evidence_record"]["Candidate"]
    for token in (
        "PR #251",
        "30a6d255",
        "PR #252",
        "cf2deb52",
        "PR #253",
        "b5abbe0f",
        "PR #254",
        "78841305",
        "gs://munbon-backups-nonprod-db-29216315896",
        "unlocked `P30D`",
        "no Bucket Lock",
        "unaccepted",
    ):
        assert token in records["W1-S4c"]["Disposition"]
    assert "no Bucket Lock implied" in records["W1-S4c"]["Authorization"]

    assert records["W1-S4d-2"]["Evidence"] == "EV-W1-S4D"
    assert records["W1-S4d-2"]["evidence_record"]["Date"] == "2026-12-30"
    assert records["W1-S4d-2"]["evidence_record"]["Origin"] == "w1-s4d2-merged-main"
    assert records["W1-S4d-2"]["evidence_record"]["Candidate"].startswith(
        "backend=3d7b7b928a35b3efeb4788fef3e2ab06907ea134"
    )
    assert "no Bucket Lock" in records["W1-S4d-2"]["evidence_record"]["Candidate"]
    for token in (
        "PR #255",
        "8b771478",
        "PR #269",
        "3d7b7b92",
        "pyarrow 27.0.0",
        "gs://munbon-exports-nonprod-29216315896",
        "unlocked `P30D`",
        "no Bucket Lock",
        "separate Google Colab runtime check remain unaccepted",
    ):
        assert token in records["W1-S4d-2"]["Disposition"]
    assert "Google Colab runtime check remain separate" in records["W1-S4d-2"]["Next gate"]

    assert records["W1-S4e-C1"]["Owner"] == "Project owner (user)"
    assert records["W1-S4e-C1"]["Evidence"] == "EV-W1-S4E"
    assert records["W1-S4e-C1"]["evidence_record"]["Date"] == "2026-12-31"
    assert records["W1-S4e-C1"]["evidence_record"]["Origin"] == "w1-s4e-gate2-merged-main"
    assert records["W1-S4e-C1"]["evidence_record"]["Candidate"].startswith(
        f"backend={W1_S4_GATE2_BACKEND}"
    )
    assert "unlocked P30D, no Bucket Lock" in records["W1-S4e-C1"]["evidence_record"]["Candidate"]
    assert "Git history rewrite out of scope" in records["W1-S4e-C1"]["evidence_record"]["Candidate"]
    disp = records["W1-S4e-C1"]["Disposition"]
    for token in (
        "W1-S4a",
        "59-file inventory",
        "PR #250",
        "e29133f2",
        "W1-S4e-1",
        "PR #256",
        "9d0efe77",
        "W1-S4e-2",
        "PR #270",
        "430db69d",
        "qualification/w1-s4e2/",
        "PR #271",
        "dcf09690",
        "gs://munbon-c1-archive-nonprod-29216315896/releases/c1",
        "c1-arch-20261230-0001",
        "1798642084520043",
        "SEC-DISP-2026-12-30-APPROVED",
        "no Bucket Lock",
        "independent post-session 59/59 reconstruction",
        "offline vault backup pending at Gate 1 merge",
        "PR #272",
        "1c54b788",
        "`59` assets / `25,657,354` bytes removed from `HEAD`",
        "services/ros/scripts/README.md",
        "11 active services",
        "tests/planning/test_repo_hygiene_manifest.py",
        W1_S4_C1_SOURCE,
        "Git history rewrite explicitly **out of scope**",
    ):
        assert token in disp
    gate2_clause = disp.split("Gate 2 repo deletion", 1)[1]
    assert "2A` split-storage encrypted custody backup confirmed before deletion" in gate2_clause
    assert "split-storage encrypted custody backup" not in disp.split("Gate 2 repo deletion", 1)[0]

    next_gate = records["W1-S4e-C1"]["Next gate"]
    assert f"isolated checkout `dcf09690` (`{W1_S4_C1_SOURCE[:8]}` as immutable `--source`)" in next_gate
    assert "`c1_archive.py reconstruct` remains `HEAD`-independent" in next_gate
    assert "Bucket Lock, production archive, and Git history rewrite remain separate" in next_gate

    assert records["LOCAL-RC-1"]["Runtime"] == "local-rc-accepted"
    assert records["LOCAL-RC-1"]["evidence_record"]["Candidate"] == (
        f"backend={ACCEPTED_RC_BACKEND}; frontend={FRONTEND}"
    )
    for open_id in ("O-CI", "O-PROT-1", "O-PROT-2", "O-SEC", "O-HIST", "E1", "E2", "P08-final"):
        assert records[open_id]["Local"] == "pending"
        assert records[open_id]["Production"] == "unaccepted"
    for ros_id in ("F-06", "F-09"):
        assert records[ros_id]["Source"] == "source-partial"
        assert records[ros_id]["Local"] == "historical-pass"
        assert records[ros_id]["Production"] == "unaccepted"

    body_box = _Redacted(REGISTER.read_text(encoding="utf-8"))
    assert "Status snapshot: 2027-01-02, Asia/Bangkok." in body_box.unwrap()
    for token in ("PR #240", "cdb98505", "PR #269", "PR #270", "PR #271", "PR #272"):
        assert token in body_box.unwrap()

    summary_box = _extract_phase3b_summary_paragraph(body_box)
    assert (
        "does **not** alter `LOCAL-RC-1` (`deb416af`), unrelated Wave 2 `Post-W2` "
        "deferrals (`W2-S1g-SENSOR`, `W2-S2-PORT`)" in summary_box.unwrap()
    )
    assert "Bucket Lock (remains **disabled** across all non-prod buckets)" in summary_box.unwrap()

    retired_box = _load_retired_c1_tokens_from_manifest()
    _assert_sanitized_gate3_text(summary_box, label="Phase 3B W1-S4 summary paragraph", retired_box=retired_box)
    _assert_sanitized_gate3_text(
        _extract_markdown_section_redacted(body_box, "Scope and decisions"),
        label="Scope and decisions",
        retired_box=retired_box,
    )
    _assert_sanitized_gate3_text(
        _extract_markdown_section_redacted(body_box, "Identity and evidence rules"),
        label="Identity and evidence rules",
        retired_box=retired_box,
        allowed_hex64=frozenset({_GATE3_PINNED_RC_SHA256}),
    )
    _assert_sanitized_gate3_text(
        _extract_markdown_section_redacted(body_box, "Execution and release boundary"),
        label="Execution and release boundary",
        retired_box=retired_box,
    )
    _assert_sanitized_gate3_text(
        body_box,
        label="full DEVELOPMENT_COMPLETION_REGISTER.md",
        retired_box=retired_box,
        allow_at_count=3,
        allowed_hex64=frozenset({_GATE3_PINNED_RC_SHA256}),
    )

    for row_id in ("P01", "W1-S4c", "W1-S4d-2", "W1-S4e-C1"):
        row = records[row_id]
        ev = row["evidence_record"]
        row_box = _Redacted(
            " ".join(
                (
                    row["ID"],
                    row["Owner"],
                    row["Source"],
                    row["Local"],
                    row["Runtime"],
                    row["Production"],
                    row["Family"],
                    row["Disposition"],
                    row["Next gate"],
                    row["Authorization"],
                    row["Done criterion"],
                    ev["ID"],
                    ev["Date"],
                    ev["Source refs"],
                    ev["Origin"],
                    ev["Candidate"],
                    ev["Family"],
                )
            )
        )
        _assert_sanitized_gate3_text(row_box, label=f"register row {row_id}", retired_box=retired_box)

    w1_s4_log_path = (
        ROOT
        / "coding-logs/2026-12-24-08-45-00 Coding Log (phase-3b-w1-s4-backup-export-archive).md"
    )
    w1_s4_log_box = _Redacted(w1_s4_log_path.read_text(encoding="utf-8"))
    _assert_sanitized_gate3_text(
        _extract_markdown_section_redacted(w1_s4_log_box, "W1-S4e-5 · Gate 3 Register Sync · 2026-12-31"),
        label="W1-S4e-5 Coding Log section",
        retired_box=retired_box,
    )

    if _scan_files_with_repo_scanner((REGISTER, Path(__file__).resolve(), w1_s4_log_path)) != 0:
        raise AssertionError("repo secret scanner reported unexpected findings")


def _assert_sanitized_register_rows(
    body_box: _Redacted,
    row_ids: tuple[str, ...],
    *,
    retired_box: _Redacted,
) -> None:
    """Validate selected register rows without keeping unredacted dicts in raising frames."""
    __tracebackhide__ = True

    def _collect_row_boxes() -> tuple[str | None, list[tuple[str, _Redacted]] | None]:
        try:
            parsed = load_completion_register(body_box.unwrap())
            out: list[tuple[str, _Redacted]] = []
            for row_id in row_ids:
                row = parsed[row_id]
                ev = row["evidence_record"]
                out.append(
                    (
                        row_id,
                        _Redacted(
                            " ".join(
                                (
                                    row["ID"],
                                    row["Owner"],
                                    row["Source"],
                                    row["Local"],
                                    row["Runtime"],
                                    row["Production"],
                                    row["Family"],
                                    row["Disposition"],
                                    row["Next gate"],
                                    row["Authorization"],
                                    row["Done criterion"],
                                    ev["ID"],
                                    ev["Date"],
                                    ev["Source refs"],
                                    ev["Origin"],
                                    ev["Candidate"],
                                    ev["Family"],
                                )
                            )
                        ),
                    )
                )
        except KeyError:
            return ("missing expected register row", None)
        except ValueError:
            return ("malformed completion register table", None)
        return (None, out)

    err, row_boxes = _collect_row_boxes()
    if err is not None or row_boxes is None:
        raise AssertionError(err or "failed to parse completion register")
    for row_id, row_box in row_boxes:
        _assert_sanitized_gate3_text(row_box, label=f"register row {row_id}", retired_box=retired_box)


def test_register_sync_tracks_wave1_wave2_and_p3c_0_ci_aggregator():
    retired_box = _load_retired_c1_tokens_from_manifest()
    register_box = _Redacted(REGISTER.read_text(encoding="utf-8"))
    _assert_sanitized_register_rows(
        register_box,
        ("W1-S1", "W1-S2", "W1-S3", "W2-S1", "W2-S2", "O-PROT-2", "P01"),
        retired_box=retired_box,
    )

    p3c_log_path = (
        ROOT
        / "coding-logs/2026-12-31-16-20-00 Coding Log (phase-3c-polish-governance).md"
    )
    assert p3c_log_path.is_file()
    p3c_log_box = _Redacted(p3c_log_path.read_text(encoding="utf-8"))
    _assert_sanitized_gate3_text(
        p3c_log_box,
        label="Phase 3C Coding Log",
        retired_box=retired_box,
    )

    records = load_completion_register()
    validate_evidence_references(records)

    assert records["P01"]["Source"] == "source-complete"
    assert records["P01"]["Local"] == "local-gates-passed"
    assert records["P01"]["evidence_record"]["Date"] == "2027-01-02"
    assert (
        records["P01"]["evidence_record"]["Origin"]
        == "main-plus-wave-b-reconciliation-sync"
    )
    assert records["P01"]["evidence_record"]["Candidate"].startswith(
        f"backend={WAVE_B_SYNC_BASE}"
    )
    assert "three-run" in records["P01"]["Next gate"]
    assert "PRs `#224`–`#240`" in records["P01"]["Next gate"]
    assert "PRs #239–#240" in records["P01"]["evidence_record"]["Candidate"]

    expected_rows = {
        "W1-S1": (
            "EV-W1-S1",
            "e204ec60937a3a12af47fe91d0ce75b0761d49b9",
            ("PRs `#241`–`#243`", "e204ec60", "871c2381", "e53e6dfb"),
        ),
        "W1-S2": (
            "EV-W1-S2",
            "ca41eba41880549011c0757f209e0838283dd9bb",
            ("PRs `#244`–`#246`", "ca41eba4", "3db39ee3", "8a9729cf", "water-planning-core"),
        ),
        "W1-S3": (
            "EV-W1-S3",
            "37700d521f841693e420cc3416ab788293053f95",
            ("PRs `#247`–`#249`", "37700d52", "369cee83", "570ed30b", "scada-gate-control-web"),
        ),
        "W2-S1": (
            "EV-W2-S1",
            "38c9b24a4aa263b77d8b6efb17e07da94c6b862a",
            ("PRs `#257`–`#263`", "38c9b24a", "9e3bb2ce", "canal-control-api"),
        ),
        "W2-S2": (
            "EV-W2-S2",
            "7a8ce160084d1f0fc4c3b546d1cdbfe6a6686dcf",
            (
                "PRs `#264`–`#268`",
                "7a8ce160",
                "LOCAL-RC-2",
                "e2-medium",
                "~400.9 MiB",
                "`0` OOM",
                "`24/24`",
                "`5 <= 24`",
                "W2-S1g-SENSOR",
                "W2-S2-PORT",
            ),
        ),
    }

    for row_id, (ev_id, sha, tokens) in expected_rows.items():
        row = records[row_id]
        assert row["Source"] == "source-complete"
        assert row["Local"] == "local-gates-passed"
        assert row["Runtime"] == "not-reverified"
        assert row["Production"] == "unaccepted"
        assert row["Family"] == "source"
        assert row["Evidence"] == ev_id
        assert row["evidence_record"]["Candidate"].startswith(f"backend={sha}")
        for token in tokens:
            assert token in row["Disposition"], f"{row_id} missing {token!r}"

    assert "Post-W2" in records["W2-S2"]["Disposition"]
    assert "3C-0a" in records["W2-S2"]["Disposition"]

    assert records["O-PROT-2"]["Local"] == "pending"
    assert records["O-PROT-2"]["Production"] == "unaccepted"
    assert "secret-scan.yml" in records["O-PROT-2"]["Disposition"]
    assert "paths:" in records["O-PROT-2"]["Disposition"]
    assert "ci-required-gate.yml" in records["O-PROT-2"]["Disposition"]
    assert "app_id" in records["O-PROT-2"]["Next gate"]
    assert "frontend required checks" in records["O-PROT-2"]["Next gate"]
    assert "ci-required-gate.yml" in records["O-PROT-2"]["Next gate"]
    ev_gov_refs = records["O-PROT-2"]["evidence_record"]["Source refs"]
    assert "`repo:.github/workflows/ci-required-gate.yml`" in ev_gov_refs
    assert "`repo:tools/ci/detect_changed_suites.py`" in ev_gov_refs

    assert records["P08-draft"]["Source"] == "planned"
    assert records["P08-draft"]["Local"] == "pending"
    assert "PRs #224–#238" in records["O-CI"]["Disposition"]
    assert records["LOCAL-RC-1"]["Runtime"] == "local-rc-accepted"
    assert records["LOCAL-RC-1"]["evidence_record"]["Candidate"] == (
        f"backend={ACCEPTED_RC_BACKEND}; frontend={FRONTEND}"
    )

    if _scan_files_with_repo_scanner((REGISTER, Path(__file__).resolve(), p3c_log_path)) != 0:
        raise AssertionError("repo secret scanner reported unexpected findings")


def test_register_row_sanitization_never_echoes_in_captured_locals():
    sentinel_box = _Redacted(f"leak-{secrets.token_hex(4)}" + "@" + "example.invalid")
    register_box = _Redacted(
        REGISTER.read_text(encoding="utf-8").replace(
            "repo de-sprawl & hygiene",
            f"repo de-sprawl {sentinel_box.unwrap()} & hygiene",
            1,
        )
    )
    retired_box = _load_retired_c1_tokens_from_manifest()
    malformed_box = _Redacted(register_box.unwrap().replace("| W1-S1 |", "| W1-S1", 1))
    for bad_box, row_ids, pattern in (
        (register_box, ("W1-S1",), "email literal"),
        (register_box, ("W1-S1", "DOES-NOT-EXIST"), "missing expected register row"),
        (malformed_box, ("W1-S1",), "malformed completion register table"),
    ):
        with pytest.raises(AssertionError, match=pattern) as exc_info:
            _assert_sanitized_register_rows(bad_box, row_ids, retired_box=retired_box)
        rendered = str(exc_info.getrepr(style="long", showlocals=True))
        formatted = "".join(
            traceback.TracebackException.from_exception(
                exc_info.value, capture_locals=True
            ).format()
        )
        if sentinel_box.unwrap() in rendered or sentinel_box.unwrap() in formatted:
            raise AssertionError("register sanitization failure echoed sentinel via locals")


def _extract_wave_b_summary_paragraph(body_box: _Redacted) -> _Redacted:
    __tracebackhide__ = True
    match = re.search(
        r"^\*\*Phase 3C Wave B[\s\S]*?(?=\n\n|\Z)",
        body_box.unwrap(),
        flags=re.MULTILINE,
    )
    if match is None:
        raise AssertionError("missing Phase 3C Wave B summary paragraph")
    return _Redacted(match.group(0))


def _scan_blocked_findings_count(path: Path) -> int:
    __tracebackhide__ = True
    scanner = _load_c1_module_from_path(
        "_repo_secret_scanner_blocked_guard",
        ROOT / "tools/security/scan_tracked_secrets.py",
    )
    policy = scanner._load_policy(ROOT, "HEAD", object_id_length=40)
    rel = path.relative_to(ROOT).as_posix()
    findings = scanner._classify_blob(rel, path.read_bytes(), policy, frozenset())
    return sum(1 for item in findings if item.status == "blocked")


def _check_wave_b_p06h_contract(body_box: _Redacted) -> str | None:
    def _inspect() -> str | None:
        try:
            records = load_completion_register(body_box.unwrap())
            validate_evidence_references(records)
            row = records["P06-H"]
        except (KeyError, ValueError):
            return "P06-H register parse or evidence reference failure"
        if (
            row["Source"] != "source-complete"
            or row["Local"] != "local-gates-passed"
            or row["Runtime"] != "not-reverified"
            or row["Production"] != "unaccepted"
            or row["Family"] != "source"
            or row["Evidence"] != "EV-P06-H"
        ):
            return "P06-H status tuple mismatch"
        ev = row["evidence_record"]
        if (
            ev["Date"] != "2027-01-02"
            or ev["Origin"] != "p06-h-merged-main"
            or not ev["Candidate"].startswith(f"backend={WAVE_B_P06H_SHA} (")
        ):
            return "P06-H evidence metadata mismatch"
        disp = row["Disposition"]
        if "unblocked" in disp.lower():
            return "P06-H disposition falsely claims hosted CI unblocked"
        for token in (
            "`PR #279`",
            "`7e2236f1`",
            "`5f3b668c`",
            "service-quality-gates.yml",
            "ci-required-gate.yml",
            "`57/57` × 3,",
            "`165` planning",
            "`16` P06-L runner",
            "**hosted GitHub Actions execution remains `BLOCKED` on `O-CI`**",
        ):
            if token not in disp:
                return f"P06-H Disposition missing {token!r}"
        if "O-CI" not in row["Next gate"] or "nonempty steps" not in row["Next gate"]:
            return "P06-H Next gate missing O-CI nonempty-steps requirement"
        if "actual steps" not in row["Done criterion"]:
            return "P06-H Done criterion missing actual steps requirement"
        for ref in (
            "`repo:.github/workflows/service-quality-gates.yml`",
            "`repo:.github/workflows/ci-required-gate.yml`",
            "`repo:tools/ci/detect_changed_suites.py`",
            "`repo:tests/ci/test_workflow_contracts.py`",
            "`repo:tests/planning/test_ci_required_gate.py`",
            "`local:coding-logs/2026-12-31-22-30-00 Coding Log (p06-h-service-quality-gates).md`",
        ):
            if ref not in ev["Source refs"]:
                return f"P06-H Source refs missing {ref!r}"
        return None

    return _inspect()


def _check_wave_b_governance_contract(body_box: _Redacted) -> str | None:
    def _inspect() -> str | None:
        try:
            records = load_completion_register(body_box.unwrap())
            validate_evidence_references(records)
            for open_id in (
                "O-CI",
                "O-PROT-1",
                "O-PROT-2",
                "O-SEC",
                "O-HIST",
                "E1",
                "E2",
                "P08-final",
            ):
                if (
                    records[open_id]["Local"] != "pending"
                    or records[open_id]["Production"] != "unaccepted"
                ):
                    return f"open gate {open_id} changed state unexpectedly"
            if "`repo:.github/workflows/service-quality-gates.yml`" not in (
                records["O-PROT-2"]["evidence_record"]["Source refs"]
            ):
                return "EV-GOV missing service-quality-gates.yml reference"
            for token in ("service-quality-gates.yml", "`PR #279`", "`7e2236f1`"):
                if token not in records["O-PROT-2"]["Disposition"]:
                    return f"O-PROT-2 Disposition missing {token!r}"
            if (
                "ci-required-gate.yml" not in records["O-PROT-2"]["Next gate"]
                or "service-quality-gates.yml" not in records["O-PROT-2"]["Next gate"]
            ):
                return "O-PROT-2 Next gate missing workflow delegation"
            if "Wave B PRs `#277`–`#279`" not in records["O-CI"]["Disposition"]:
                return "O-CI Disposition missing Wave B PR range"
            if records["LOCAL-RC-1"]["Runtime"] != "local-rc-accepted" or (
                records["LOCAL-RC-1"]["evidence_record"]["Candidate"]
                != f"backend={ACCEPTED_RC_BACKEND}; frontend={FRONTEND}"
            ):
                return "LOCAL-RC-1 pin drifted"
            if (
                records["P08-draft"]["Source"] != "planned"
                or records["P08-draft"]["Local"] != "pending"
            ):
                return "P08-draft status drifted out of scope"

            summary = _extract_wave_b_summary_paragraph(body_box).unwrap()
        except (AssertionError, KeyError, ValueError):
            return "governance register parse or summary extraction failure"
        required_non_transfer = (
            "does **not** transfer `LOCAL-RC-1` (`deb416af` + `067b3e22`) "
            "or `LOCAL-RC-2` (`4377960a`, register source `7a8ce160`)"
        )
        if required_non_transfer not in summary:
            return "Wave B summary missing LOCAL-RC-1/LOCAL-RC-2 non-transfer clause"
        if "does **not** unblock live hosted `O-CI` execution" not in summary:
            return "Wave B summary missing O-CI non-unblocking clause"
        for token in (
            "`PR #274`",
            "`58ab9b9b`",
            "`PR #275`",
            "`6cc61daf`",
            "`PR #276`",
            "`27900e96`",
            "`PR #277`",
            "`46bbed46`",
            "`PR #278`",
            "`8da49750`",
            "`PR #279`",
            "`7e2236f1`",
            WAVE_B_SYNC_BASE,
        ):
            if token not in summary:
                return f"Wave B summary missing {token!r}"
        return None

    return _inspect()


def _check_wave_b_release_manifest_compat(body_box: _Redacted) -> str | None:
    def _inspect() -> str | None:
        rm = _load_c1_module_from_path(
            "_release_manifest_wave_b_compat", ROOT / "tools/dev/release_manifest.py"
        )
        head_sha = rm._resolve_head_commit(ROOT)
        tree = rm._CandidateTree(ROOT, head_sha)
        working_bytes = body_box.unwrap().encode("utf-8")
        orig_read_blob = tree.read_blob

        def _patched_read_blob(rel_path: str) -> bytes:
            if rel_path == rm.REGISTER_REL_PATH:
                return working_bytes
            return orig_read_blob(rel_path)

        tree.read_blob = _patched_read_blob  # type: ignore[method-assign]
        try:
            _, snapshot_date, joined, evidence = rm._parse_completion_register(tree)
        except Exception as exc:
            return f"release_manifest parser failed: {type(exc).__name__}"
        if snapshot_date != "2027-01-02":
            return "unexpected register snapshot date"
        if not ({"P06-H", "W3-S1a", "W3-S1b"} <= set(joined)):
            return "missing Wave B rows in release_manifest register parse"
        if not ({"EV-P06-H", "EV-W3-S1A", "EV-W3-S1B"} <= set(evidence)):
            return "missing Wave B evidence IDs in release_manifest register parse"
        return None

    return _inspect()


def test_wave_b_p06h_source_complete_and_hosted_ci_blocked():
    register_box = _Redacted(REGISTER.read_text(encoding="utf-8"))
    err = _check_wave_b_p06h_contract(register_box)
    if err is not None:
        raise AssertionError(err)

    unblocked_box = _Redacted(
        register_box.unwrap().replace("`BLOCKED` on `O-CI`", "`UNBLOCKED` on `O-CI`", 1)
    )
    assert _check_wave_b_p06h_contract(unblocked_box) is not None


@pytest.mark.parametrize(
    ("row_id", "ev_id", "ev_date", "ev_origin", "merge_sha", "disp_tokens", "required_refs"),
    [
        (
            "P06-H",
            "EV-P06-H",
            "2027-01-02",
            "p06-h-merged-main",
            WAVE_B_P06H_SHA,
            (
                "`PR #279`",
                "`7e2236f1`",
                "`5f3b668c`",
                "`57/57` × 3,",
                "`165` planning",
                "`16` P06-L runner",
                "test-only Option 1 waiver",
                "**hosted GitHub Actions execution remains `BLOCKED` on `O-CI`**",
            ),
            (
                "`repo:.github/workflows/service-quality-gates.yml`",
                "`repo:tests/ci/test_workflow_contracts.py`",
            ),
        ),
        (
            "W3-S1a",
            "EV-W3-S1A",
            "2027-01-01",
            "w3-s1a-merged-main",
            WAVE_B_W3_S1A_SHA,
            (
                "`PR #277`",
                "`46bbed46`",
                "`ee8b532e`",
                "`services/auth`",
                "`services/scada-gate-control`",
                "`services/scada-gate-control-web`",
                "`8/8` × 3,",
                "`14/14`",
                "OrbStack",
                "`LOCAL-RC-1` does not transfer",
            ),
            (
                "`repo:services/auth/Dockerfile`",
                "`repo:services/scada-gate-control/Dockerfile`",
                "`repo:services/scada-gate-control-web/Dockerfile`",
                "`repo:tests/dev/test_w3_s1a_canal_node_dockerfiles.py`",
                "`local:coding-logs/2026-12-31-22-30-00 Coding Log (w3-s1a-canal-node-dockerfiles).md`",
            ),
        ),
        (
            "W3-S1b",
            "EV-W3-S1B",
            "2027-01-01",
            "w3-s1b-merged-main",
            WAVE_B_W3_S1B_SHA,
            (
                "`PR #278`",
                "`8da49750`",
                "`747feb71`",
                "`services/sensor-data`",
                "`services/smartfarm-water-control`",
                "`services/daily-chart-notifier`",
                "`20/20` × 3,",
                "`14/14`",
                "OrbStack",
            ),
            (
                "`repo:services/sensor-data/Dockerfile`",
                "`repo:services/smartfarm-water-control/Dockerfile`",
                "`repo:services/daily-chart-notifier/Dockerfile`",
                "`repo:tests/dev/test_w3_s1b_iot_node_dockerfiles.py`",
                "`local:coding-logs/2026-12-31-22-30-00 Coding Log (w3-s1b-iot-node-dockerfiles).md`",
            ),
        ),
    ],
)
def test_wave_b_lane_provenance_and_local_gates(
    row_id: str,
    ev_id: str,
    ev_date: str,
    ev_origin: str,
    merge_sha: str,
    disp_tokens: tuple[str, ...],
    required_refs: tuple[str, ...],
):
    def _verify() -> str | None:
        try:
            records = load_completion_register()
            validate_evidence_references(records)
            row = records[row_id]
        except (KeyError, ValueError):
            return f"{row_id} register parse or lookup failure"
        if (
            row["Source"] != "source-complete"
            or row["Local"] != "local-gates-passed"
            or row["Runtime"] != "not-reverified"
            or row["Production"] != "unaccepted"
            or row["Family"] != "source"
            or row["Evidence"] != ev_id
        ):
            return f"{row_id} status tuple mismatch"
        ev = row["evidence_record"]
        if (
            ev["Date"] != ev_date
            or ev["Origin"] != ev_origin
            or not ev["Candidate"].startswith(f"backend={merge_sha} (")
        ):
            return f"{row_id} evidence identity mismatch"
        for token in disp_tokens:
            if token not in row["Disposition"]:
                return f"{row_id} Disposition missing {token!r}"
        for ref in required_refs:
            if ref not in ev["Source refs"]:
                return f"{row_id} Source refs missing {ref!r}"
        return None

    err = _verify()
    if err is not None:
        raise AssertionError(err)


def test_wave_b_w3_s1b_deferred_followups_tracked_open():
    def _verify() -> str | None:
        try:
            records = load_completion_register()
            row = records["W3-S1b"]
        except (KeyError, ValueError):
            return "W3-S1b register parse or lookup failure"
        disp = row["Disposition"]
        next_gate = row["Next gate"]
        cand = row["evidence_record"]["Candidate"]

        if "tracked open follow-ups:" not in disp:
            return "W3-S1b Disposition missing tracked open follow-ups label"
        if "W3-S1b-H1, W3-S1b-M2, W3-S1b-H3 open)" not in cand:
            return "EV-W3-S1B Candidate must explicitly mark H1, M2, H3 open"
        if "Address tracked open follow-ups" not in next_gate:
            return "W3-S1b Next gate missing open follow-ups clause"
        if "`W3-S1b-L2` service `CLAUDE.md` updates closed in this sync" not in next_gate:
            return "W3-S1b Next gate must explicitly mark W3-S1b-L2 closed"
        open_clause, closed_clause = next_gate.split("`W3-S1b-L2`", 1)
        if "closed" in open_clause.lower() or "closed" in disp.split("tracked open follow-ups:", 1)[1].lower():
            return "W3-S1b open follow-up clause must not mark open items closed"
        for followup_id in ("`W3-S1b-H1`", "`W3-S1b-M2`", "`W3-S1b-H3`"):
            if followup_id not in disp or followup_id not in open_clause:
                return f"W3-S1b missing open follow-up {followup_id}"
            if followup_id in closed_clause:
                return f"W3-S1b follow-up {followup_id} must not appear in closed clause"
        if "seccomp" not in disp.lower() or "swagger" not in disp.lower():
            return "W3-S1b follow-up descriptions missing seccomp/swagger context"
        if "P06-L" not in disp or "P06-L" not in next_gate:
            return "W3-S1b follow-up missing P06-L live DB boundary"
        return None

    err = _verify()
    if err is not None:
        raise AssertionError(err)


def test_wave_b_governance_and_non_transfer_boundaries():
    register_box = _Redacted(REGISTER.read_text(encoding="utf-8"))
    err = _check_wave_b_governance_contract(register_box)
    if err is not None:
        raise AssertionError(err)

    rc2_transfer_box = _Redacted(
        register_box.unwrap().replace(
            "does **not** transfer `LOCAL-RC-1` (`deb416af` + `067b3e22`) or `LOCAL-RC-2`",
            "transfers `LOCAL-RC-2`",
            1,
        )
    )
    assert _check_wave_b_governance_contract(rc2_transfer_box) is not None


@pytest.mark.parametrize(
    ("guide_rel", "dockerfile_rel", "required_tokens"),
    [
        (
            "services/scada-gate-control/CLAUDE.md",
            "services/scada-gate-control/Dockerfile",
            (
                "services/scada-gate-control/Dockerfile",
                "linux/amd64",
                "ALLOW_MACHINE_COMMANDS=false",
                "ALLOW_IN_MEMORY_AUDIT=false",
                "/health",
                "ecosystem.config.js",
            ),
        ),
        (
            "services/sensor-data/CLAUDE.md",
            "services/sensor-data/Dockerfile",
            (
                "services/sensor-data/Dockerfile",
                "multi-arch",
                "linux/amd64",
                "dist/cmd/server/main.js",
                "dist/cmd/consumer/main.js",
                "ENABLE_DUAL_WRITE=false",
            ),
        ),
        (
            "services/daily-chart-notifier/CLAUDE.md",
            "services/daily-chart-notifier/Dockerfile",
            (
                "services/daily-chart-notifier/Dockerfile",
                "multi-arch",
                "linux/amd64",
                "Chromium",
                "tini",
                "W3-S1b-H1",
                "ecosystem.config.js",
            ),
        ),
    ],
)
def test_wave_b_service_claude_md_dockerfile_notes_reconciled(
    guide_rel: str,
    dockerfile_rel: str,
    required_tokens: tuple[str, ...],
):
    assert (ROOT / dockerfile_rel).is_file()
    body = (ROOT / guide_rel).read_text(encoding="utf-8")
    assert "no dockerfile" not in body.lower(), f"stale 'no Dockerfile' note in {guide_rel}"
    for token in required_tokens:
        assert token in body, f"{guide_rel} missing {token!r}"


def test_wave_b_register_rows_and_coding_log_sanitized():
    retired_box = _load_retired_c1_tokens_from_manifest()
    register_box = _Redacted(REGISTER.read_text(encoding="utf-8"))
    _assert_sanitized_gate3_text(
        _extract_wave_b_summary_paragraph(register_box),
        label="Phase 3C Wave B summary paragraph",
        retired_box=retired_box,
    )
    _assert_sanitized_register_rows(
        register_box,
        ("P01", "P06-H", "W3-S1a", "W3-S1b", "O-PROT-2", "O-CI"),
        retired_box=retired_box,
    )

    wave_b_log_path = (
        ROOT
        / "coding-logs/2027-01-02-07-30-00 Coding Log (wave-b-reconciliation-sync).md"
    )
    assert wave_b_log_path.is_file()
    wave_b_log_box = _Redacted(wave_b_log_path.read_text(encoding="utf-8"))
    _assert_sanitized_gate3_text(
        wave_b_log_box,
        label="Wave B Reconciliation Coding Log",
        retired_box=retired_box,
    )

    scanned_paths = (
        REGISTER,
        Path(__file__).resolve(),
        ROOT / "services/scada-gate-control/CLAUDE.md",
        ROOT / "services/sensor-data/CLAUDE.md",
        ROOT / "services/daily-chart-notifier/CLAUDE.md",
        wave_b_log_path,
    )
    if _scan_files_with_repo_scanner(scanned_paths) != 0:
        raise AssertionError("repo secret scanner reported unexpected findings")

    local_artifacts_test = ROOT / "ops/control-plan-read-local/tests/test_local_artifacts.py"
    if _scan_blocked_findings_count(local_artifacts_test) != 0:
        raise AssertionError("test_local_artifacts.py has blocked secret-scanner findings")


def test_wave_b_register_compatible_with_release_manifest_parser():
    register_box = _Redacted(REGISTER.read_text(encoding="utf-8"))
    err = _check_wave_b_release_manifest_compat(register_box)
    if err is not None:
        raise AssertionError(err)


def test_wave_b_redacted_helpers_never_echo_canaries_in_captured_locals():
    sentinel_box = _Redacted(f"canary-{secrets.token_hex(4)}" + "@" + "example.invalid")
    register_box = _Redacted(REGISTER.read_text(encoding="utf-8"))
    p06h_broken = _Redacted(
        register_box.unwrap()
        .replace(
            "`PR #279` (`7e2236f1`",
            f"`PR #279` {sentinel_box.unwrap()} (`7e2236f1`",
            1,
        )
        .replace("`BLOCKED` on `O-CI`", "`UNBLOCKED` on `O-CI`", 1)
    )
    p06h_malformed = _Redacted(
        register_box.unwrap()
        .replace(
            "`PR #279` (`7e2236f1`",
            f"`PR #279` {sentinel_box.unwrap()} (`7e2236f1`",
            1,
        )
        .replace("`repo:.github/workflows/service-quality-gates.yml`", "`repo:nonexistent/file.yml`", 1)
    )
    gov_missing_summary = _Redacted(
        register_box.unwrap().replace(
            "**Phase 3C Wave B",
            f"**Removed Heading {sentinel_box.unwrap()}",
            1,
        )
    )
    compat_broken = _Redacted(
        register_box.unwrap().replace(
            "Status snapshot: 2027-01-02",
            f"Status snapshot: 2026-12-31 {sentinel_box.unwrap()}",
            1,
        )
    )
    for helper, bad_box in (
        (_check_wave_b_p06h_contract, p06h_broken),
        (_check_wave_b_p06h_contract, p06h_malformed),
        (_check_wave_b_governance_contract, gov_missing_summary),
        (_check_wave_b_release_manifest_compat, compat_broken),
    ):
        with pytest.raises(AssertionError) as exc_info:
            err = helper(bad_box)
            if err is not None:
                raise AssertionError(err)
        rendered = str(exc_info.getrepr(style="long", showlocals=True))
        formatted = "".join(
            traceback.TracebackException.from_exception(
                exc_info.value, capture_locals=True
            ).format()
        )
        if sentinel_box.unwrap() in rendered or sentinel_box.unwrap() in formatted:
            raise AssertionError("Wave B helper failure echoed canary via locals")
