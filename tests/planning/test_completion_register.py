"""Offline documentation/ignore contracts for the approved P01 candidate."""

import ast
import copy
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
REGISTER = ROOT / "docs/development/DEVELOPMENT_COMPLETION_REGISTER.md"
INDEX = ROOT / "docs/development/PLAN_SUPERSESSION_INDEX.md"
BACKEND = "99a00692a3343c1207f0c6eb616beb780651b9e7"
ACCEPTED_BACKEND = "a26c0fd000b0b6da443135ffeadb992eded8fb5b"
ACCEPTED_RC_BACKEND = "deb416afb5b5ba72fd05d3839bafe7fd78b45dbb"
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
    assert records["P01"]["evidence_record"]["Origin"] == "main-plus-p3a-closeout"
    assert records["P01"]["evidence_record"]["Candidate"].startswith(
        f"backend={ACCEPTED_RC_BACKEND}"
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
