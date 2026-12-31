"""V2 section 6 P08-draft dark-release manifest and contract validator tests."""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MANIFEST_MODULE_PATH = ROOT / "tools/dev/release_manifest.py"
DRAFT_DOC_PATH = ROOT / "docs/development/DARK_RELEASE_MANIFEST_DRAFT.md"
CODING_LOG_PATH = (
    ROOT
    / "coding-logs/2026-12-31-21-00-00 Coding Log (p08-draft-release-manifest).md"
)
SCANNER_PATH = ROOT / "tools/security/scan_tracked_secrets.py"
HYGIENE_TEST_PATH = ROOT / "tests/planning/test_repo_hygiene_manifest.py"

# Independent test-side contract expectations (never derived from production constants).
EXPECTED_RC1_BACKEND = "deb416afb5b5ba72fd05d3839bafe7fd78b45dbb"
EXPECTED_RC1_FRONTEND = "067b3e22401854f8c6d6db42dc0c5c1872fca6f8"
EXPECTED_RC1_HISTORICAL_BACKEND = "a26c0fd000b0b6da443135ffeadb992eded8fb5b"
EXPECTED_RC2_BACKEND = "4377960a608fdf394555434b35b1e6ef6c7f690f"
EXPECTED_RC2_REGISTER_SOURCE = "7a8ce160084d1f0fc4c3b546d1cdbfe6a6686dcf"

EXPECTED_SERVICES = (
    "canal-control-api",
    "auth",
    "scada-gate-control",
    "scada-gate-control-web",
    "sensor-data",
    "smartfarm-water-control",
    "daily-chart-notifier",
    "smart-cms-app",
    "smartfarm-dark-pm2",
)

EXPECTED_AUTHORITY_FLAGS = (
    "deployment_authorized",
    "activation_authorized",
    "field_command_authorized",
    "valve_command_authorized",
    "external_notification_authorized",
    "production_db_mutation_authorized",
    "aws_actions_authorized",
    "credential_or_history_mutation_authorized",
)

EXPECTED_SMARTFARM_HELD_CODES = (
    "VALVE_COMMAND_UNCERTAIN",
    "POST_SEND_BOOKKEEPING_FAILED",
    "UNRESOLVED_IN_FLIGHT_RESTART",
    "PRE_SEND_VALIDATION_FAILED",
    "RETRY_LIMIT_EXCEEDED",
)

EXPECTED_DEFERRED_GATES = (
    "C-FIELD",
    "C-PROD",
    "C-W4",
    "C-OPT",
    "F-02",
    "F-05",
    "F-06",
    "F-09",
    "F-08-ingest",
    "W2-S1g-SENSOR",
)

EXPECTED_DB_SUITES_BY_SERVICE = {
    "canal-control-api": ("scheduler", "scheduler-migrations", "bff", "ros", "flow"),
    "auth": (),
    "scada-gate-control": ("scada",),
    "scada-gate-control-web": (),
    "sensor-data": ("sensor",),
    "smartfarm-water-control": ("smartfarm", "smartfarm-mssql"),
    "daily-chart-notifier": (),
    "smart-cms-app": (),
    "smartfarm-dark-pm2": ("smartfarm-preflight",),
}

EXPECTED_SMARTFARM_PM2_INPUTS = (
    "infra/pm2/package-lock.json",
    "infra/pm2/package.json",
    "infra/pm2/ecosystem-smartfarm.config.js",
    "infra/pm2/build-smartfarm-config.ts",
    "infra/pm2/smartfarm-deployment-preflight.ts",
    "infra/pm2/preflight-smartfarm-cli.ts",
    "services/smartfarm-water-control/package-lock.json",
    "services/smartfarm-water-control/src/index.js",
    "services/smartfarm-water-control/src/runtime/smartfarmRuntime.js",
    "services/smartfarm-water-control/src/config/index.js",
    "services/smartfarm-water-control/scripts/start-smartfarm-workers.js",
    "services/smartfarm-water-control/scripts/listen-worker.js",
    "services/smartfarm-water-control/scripts/run-waterlevel-listener.js",
    "services/smartfarm-water-control/scripts/start-zip-watcher.js",
    "services/smartfarm-water-control/scripts/apply-outbox-migrations.js",
)


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


rm = _load_module("munbon_p08_release_manifest", MANIFEST_MODULE_PATH)


def _clean_git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_SYSTEM=os.devnull,
    )
    return env


def _git_head_sha(repo: Path = ROOT) -> str:
    return subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "--verify", "HEAD^{commit}"],
        env=_clean_git_env(),
        text=True,
    ).strip()


def _git_blob_sha256(commit: str, rel_path: str, repo: Path = ROOT) -> str:
    data = subprocess.check_output(
        ["git", "-C", str(repo), "cat-file", "blob", f"{commit}:{rel_path}"],
        env=_clean_git_env(),
    )
    return hashlib.sha256(data).hexdigest()


def _error_pairs(result) -> set[tuple[str, str]]:
    return {(issue.code, issue.subject) for issue in result.errors}


def _blocker_pairs(result) -> set[tuple[str, str]]:
    return {(issue.code, issue.subject) for issue in result.blockers}


def _valid_draft() -> dict:
    manifest = rm.create_development_release_manifest(repo_root=ROOT)
    result = rm.validate_release_manifest(manifest, repo_root=ROOT)
    assert result.structurally_valid is True, f"unexpected errors: {result.errors}"
    assert result.certification_status == "DRAFT / BLOCKED"
    assert result.release_ready is False
    assert result.operational_authority is False
    assert len(result.blockers) > 0
    return manifest


def _clone_clean_scratch_repo(tmp_path: Path, name: str = "scratch_repo") -> Path:
    """Create a fast local git clone of ROOT at HEAD for mutation/drift tests."""
    dest = tmp_path / name
    env = _clean_git_env()
    subprocess.run(
        ["git", "clone", "--quiet", "--no-hardlinks", str(ROOT), str(dest)],
        env=env,
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(dest), "config", "user.email", "test@example.invalid"],
        env=env,
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(dest), "config", "user.name", "Test"],
        env=env,
        check=True,
    )
    return dest


def _commit_all(repo: Path, message: str = "mutate") -> str:
    env = _clean_git_env()
    subprocess.run(["git", "-C", str(repo), "add", "-A"], env=env, check=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "--quiet", "--allow-empty", "-m", message],
        env=env,
        check=True,
    )
    return _git_head_sha(repo)


def test_release_manifest_binds_every_service_artifact():
    manifest = _valid_draft()
    head_sha = _git_head_sha()

    assert manifest["schema_version"] == "munbon-p08-release-manifest/v1"
    assert manifest["manifest_stage"] == "P08-draft"
    assert manifest["certification_status"] == "DRAFT / BLOCKED"
    assert manifest["release_ready"] is False

    services = manifest["services"]
    assert tuple(services.keys()) == EXPECTED_SERVICES

    expected_primary_locks = {
        "canal-control-api": "services/canal-control-api/requirements.txt",
        "auth": "services/auth/package-lock.json",
        "scada-gate-control": "services/scada-gate-control/package-lock.json",
        "scada-gate-control-web": "services/scada-gate-control-web/package-lock.json",
        "sensor-data": "services/sensor-data/package-lock.json",
        "smartfarm-water-control": "services/smartfarm-water-control/package-lock.json",
        "daily-chart-notifier": "services/daily-chart-notifier/package-lock.json",
        "smartfarm-dark-pm2": "infra/pm2/package-lock.json",
    }

    for service_id in EXPECTED_SERVICES:
        entry = services[service_id]
        assert entry["service_id"] == service_id
        if service_id == "smart-cms-app":
            assert entry["repo_scope"] == "frontend"
            assert entry["source_sha"] == EXPECTED_RC1_FRONTEND
            locks = entry["dependency_inputs"]
            assert len(locks) == 1
            assert locks[0]["status"] == "external_unverified"
            assert locks[0]["sha256"] is None
        else:
            assert entry["repo_scope"] == "backend"
            assert entry["source_sha"] == head_sha
            lock_map = {item["path"]: item for item in entry["dependency_inputs"]}
            primary_lock = expected_primary_locks[service_id]
            assert primary_lock in lock_map
            assert lock_map[primary_lock]["status"] == "verified_committed_blob"
            assert lock_map[primary_lock]["sha256"] == _git_blob_sha256(
                head_sha, primary_lock
            )

        assert "schema_contract_set" in entry
        assert "test_evidence" in entry
        assert "accepted_environment" in entry
        assert "dark_flags" in entry and len(entry["dark_flags"]) > 0
        assert "policy_prohibitions" in entry and len(entry["policy_prohibitions"]) > 0
        assert "held_outcome_visibility" in entry
        assert entry["authority_flags"] == {
            name: False for name in EXPECTED_AUTHORITY_FLAGS
        }

    # Verify exact harness-aligned dark flags on frontend, SCADA web, SCADA, and canal
    assert services["smart-cms-app"]["dark_flags"] == {
        "NEXT_PUBLIC_CONTROL_PLAN_READS": False,
        "NEXT_PUBLIC_CONTROL_PLAN_EVIDENCE_READS": False,
        "NEXT_PUBLIC_WATER_PLANNING_V2": False,
        "NEXT_PUBLIC_WATER_PLANNING_SUBMIT_ENABLED": False,
    }
    assert services["scada-gate-control-web"]["dark_flags"] == {
        "SCADA_WEB_ALLOW_OPERATOR_COMMANDS": False,
        "NEXT_PUBLIC_DEV_TOKEN": "",
        "NEXT_PUBLIC_API_BASE_URL": "",
    }
    assert services["scada-gate-control"]["dark_flags"] == {
        "ALLOW_MACHINE_COMMANDS": False,
        "ALLOW_IN_MEMORY_AUDIT": False,
        "SCADA_APPROVED_FIELD_BUNDLE_PATH": None,
    }
    assert services["canal-control-api"]["dark_flags"][
        "HYDRAULIC_COMMANDABILITY_APPROVAL_PATH"
    ] is None

    # Auth binds shared/nodejs/package.json; canal-control-api binds 9 contract manifests (130 members) & 24 migrations
    auth_paths = {item["path"] for item in services["auth"]["dependency_inputs"]}
    assert "shared/nodejs/package.json" in auth_paths

    canal_contracts = services["canal-control-api"]["schema_contract_set"][
        "contract_manifests"
    ]
    assert len(canal_contracts) == 9
    assert sum(item["verified_member_count"] for item in canal_contracts) == 130
    assert (
        services["canal-control-api"]["schema_contract_set"][
            "unmanifested_historical_surfaces"
        ]
        == ["contracts/control-plans/v1"]
    )
    assert len(services["canal-control-api"]["schema_contract_set"]["migrations"]) == 24

    # Optional external frontend candidate & lock digest binding (M1)
    custom_fe_lock = "a" * 64
    bound_fe = rm.create_development_release_manifest(
        repo_root=ROOT,
        frontend_sha=EXPECTED_RC1_FRONTEND,
        frontend_package_lock_sha256=custom_fe_lock,
    )
    fe_lock_entry = bound_fe["services"]["smart-cms-app"]["dependency_inputs"][0]
    assert fe_lock_entry == {
        "path": "frontend:package-lock.json",
        "sha256": custom_fe_lock,
        "status": "externally_supplied_sha256",
    }
    res_fe = rm.validate_release_manifest(
        bound_fe,
        repo_root=ROOT,
        frontend_sha=EXPECTED_RC1_FRONTEND,
        frontend_package_lock_sha256=custom_fe_lock,
    )
    assert res_fe.structurally_valid is True
    assert ("EXTERNAL_FRONTEND_LOCK_UNVERIFIED", "smart-cms-app") not in _blocker_pairs(
        res_fe
    )
    # Tampering external lock digest fails validation
    bad_fe = copy.deepcopy(bound_fe)
    bad_fe["services"]["smart-cms-app"]["dependency_inputs"][0]["sha256"] = "b" * 64
    res_bad_fe = rm.validate_release_manifest(
        bad_fe,
        repo_root=ROOT,
        frontend_sha=EXPECTED_RC1_FRONTEND,
        frontend_package_lock_sha256=custom_fe_lock,
    )
    assert res_bad_fe.structurally_valid is False
    assert ("DEPENDENCY_DIGEST_MISMATCH", "smart-cms-app") in _error_pairs(res_bad_fe)

    # Omitting any single service fails validation
    omitted = copy.deepcopy(manifest)
    del omitted["services"]["daily-chart-notifier"]
    res_omitted = rm.validate_release_manifest(omitted, repo_root=ROOT)
    assert res_omitted.structurally_valid is False
    assert ("SERVICE_ARTIFACT_MISSING", "daily-chart-notifier") in _error_pairs(
        res_omitted
    )

    # Tampering lock digest or removing contract manifest fails validation
    tampered_lock = copy.deepcopy(manifest)
    tampered_lock["services"]["auth"]["dependency_inputs"][0]["sha256"] = "0" * 64
    res_lock = rm.validate_release_manifest(tampered_lock, repo_root=ROOT)
    assert res_lock.structurally_valid is False
    assert ("DEPENDENCY_DIGEST_MISMATCH", "auth") in _error_pairs(res_lock)

    tampered_contract = copy.deepcopy(manifest)
    tampered_contract["services"]["canal-control-api"]["schema_contract_set"][
        "contract_manifests"
    ].pop()
    res_contract = rm.validate_release_manifest(tampered_contract, repo_root=ROOT)
    assert res_contract.structurally_valid is False
    assert ("CONTRACT_SET_MISMATCH", "canal-control-api") in _error_pairs(res_contract)


def test_acceptance_never_transfers_between_candidate_shas():
    manifest = _valid_draft()
    head_sha = _git_head_sha()
    assert head_sha != EXPECTED_RC1_BACKEND
    assert head_sha != EXPECTED_RC2_BACKEND

    rc1 = manifest["evidence_boundaries"]["local_runtime"]["LOCAL-RC-1"]
    rc2 = manifest["evidence_boundaries"]["local_runtime"]["LOCAL-RC-2"]
    assert rc1["pinned_backend_sha"] == EXPECTED_RC1_BACKEND
    assert rc1["pinned_frontend_sha"] == EXPECTED_RC1_FRONTEND
    assert rc1["historical_predecessor_backend_sha"] == EXPECTED_RC1_HISTORICAL_BACKEND
    assert rc1["applies_to_candidate"] is False
    assert rc1["transfers_to_newer_sha"] is False

    assert rc2["pinned_backend_sha"] == EXPECTED_RC2_BACKEND
    assert rc2["source_register_sha"] == EXPECTED_RC2_REGISTER_SOURCE
    assert rc2["pinned_frontend_sha"] is None
    assert rc2["environment"] == "gce-e2-medium-4gb-linux-x86_64"
    assert rc2["applies_to_candidate"] is False
    assert rc2["transfers_to_newer_sha"] is False

    for service_id, entry in manifest["services"].items():
        env = entry["accepted_environment"]
        assert env["accepted"] is False, service_id
        assert env["transfers_to_candidate"] is False, service_id

    # Claiming LOCAL-RC-1 or LOCAL-RC-2 applies to current HEAD fails
    bad_rc1 = copy.deepcopy(manifest)
    bad_rc1["evidence_boundaries"]["local_runtime"]["LOCAL-RC-1"][
        "applies_to_candidate"
    ] = True
    res_rc1 = rm.validate_release_manifest(bad_rc1, repo_root=ROOT)
    assert res_rc1.structurally_valid is False
    assert ("ACCEPTANCE_SHA_TRANSFER", "LOCAL-RC-1") in _error_pairs(res_rc1)

    bad_rc2 = copy.deepcopy(manifest)
    bad_rc2["evidence_boundaries"]["local_runtime"]["LOCAL-RC-2"][
        "applies_to_candidate"
    ] = True
    res_rc2 = rm.validate_release_manifest(bad_rc2, repo_root=ROOT)
    assert res_rc2.structurally_valid is False
    assert ("ACCEPTANCE_SHA_TRANSFER", "LOCAL-RC-2") in _error_pairs(res_rc2)

    # Substituting Wave 2 merge SHA as LOCAL-RC-2 certified SHA fails
    bad_rc2_sha = copy.deepcopy(manifest)
    bad_rc2_sha["evidence_boundaries"]["local_runtime"]["LOCAL-RC-2"][
        "pinned_backend_sha"
    ] = EXPECTED_RC2_REGISTER_SOURCE
    res_rc2_sha = rm.validate_release_manifest(bad_rc2_sha, repo_root=ROOT)
    assert res_rc2_sha.structurally_valid is False
    assert ("LOCAL_RUNTIME_PIN_MISMATCH", "LOCAL-RC-2") in _error_pairs(res_rc2_sha)

    # Smuggling an invented runtime family (LOCAL-RC-3) fails closed
    smuggled_rc = copy.deepcopy(manifest)
    smuggled_rc["evidence_boundaries"]["local_runtime"]["LOCAL-RC-3"] = {
        "applies_to_candidate": True
    }
    res_smuggled = rm.validate_release_manifest(smuggled_rc, repo_root=ROOT)
    assert res_smuggled.structurally_valid is False
    assert (
        "UNKNOWN_FIELD",
        "evidence_boundaries.local_runtime",
    ) in _error_pairs(res_smuggled)

    # Claiming accepted=True on any service artifact fails
    for target_svc, runtime_family in (
        ("canal-control-api", "LOCAL-RC-2"),
        ("auth", "LOCAL-RC-2"),
        ("smart-cms-app", "LOCAL-RC-1"),
    ):
        bad_svc = copy.deepcopy(manifest)
        bad_svc["services"][target_svc]["accepted_environment"].update(
            {
                "accepted": True,
                "environment": "gce-e2-medium-4gb-linux-x86_64"
                if runtime_family == "LOCAL-RC-2"
                else "orbstack-debian12-arm64-local-rc1",
                "runtime_family": runtime_family,
                "pinned_backend_sha": EXPECTED_RC2_BACKEND
                if runtime_family == "LOCAL-RC-2"
                else EXPECTED_RC1_BACKEND,
                "pinned_frontend_sha": None
                if runtime_family == "LOCAL-RC-2"
                else EXPECTED_RC1_FRONTEND,
                "transfers_to_candidate": False,
            }
        )
        res_svc = rm.validate_release_manifest(bad_svc, repo_root=ROOT)
        assert res_svc.structurally_valid is False
        assert ("ACCEPTANCE_SHA_TRANSFER", target_svc) in _error_pairs(res_svc)

    # Supplying historical accepted SHA to generator against current HEAD fails closed
    with pytest.raises(rm.ManifestValidationError) as exc_info:
        rm.create_development_release_manifest(
            repo_root=ROOT,
            backend_sha=EXPECTED_RC1_BACKEND,
        )
    assert exc_info.value.code == "CANDIDATE_SHA_MISMATCH"


def test_authority_is_false_without_separate_operator_record():
    manifest = _valid_draft()
    assert manifest["operator_authority_record"] is None
    assert manifest["authority_flags"] == {
        name: False for name in EXPECTED_AUTHORITY_FLAGS
    }
    for service_id, entry in manifest["services"].items():
        assert entry["authority_flags"] == {
            name: False for name in EXPECTED_AUTHORITY_FLAGS
        }, service_id

    # Mutating each root authority flag individually to True, 1, or 0 (bool vs int) fails
    for flag in EXPECTED_AUTHORITY_FLAGS:
        for bad_val in (True, 1, 0):
            mutated = copy.deepcopy(manifest)
            mutated["authority_flags"][flag] = bad_val
            res = rm.validate_release_manifest(mutated, repo_root=ROOT)
            assert res.structurally_valid is False
            assert ("AUTHORITY_FLAG_FORBIDDEN", f"root.{flag}") in _error_pairs(res)

    # Mutating a service authority flag fails
    svc_mutated = copy.deepcopy(manifest)
    svc_mutated["services"]["smartfarm-dark-pm2"]["authority_flags"][
        "valve_command_authorized"
    ] = True
    res_svc = rm.validate_release_manifest(svc_mutated, repo_root=ROOT)
    assert res_svc.structurally_valid is False
    assert (
        "AUTHORITY_FLAG_FORBIDDEN",
        "smartfarm-dark-pm2.valve_command_authorized",
    ) in _error_pairs(res_svc)

    # Missing an authority flag or deleting operator_authority_record fails
    missing_flag = copy.deepcopy(manifest)
    del missing_flag["authority_flags"]["deployment_authorized"]
    res_missing = rm.validate_release_manifest(missing_flag, repo_root=ROOT)
    assert res_missing.structurally_valid is False
    assert (
        "AUTHORITY_FLAG_MISSING",
        "root.deployment_authorized",
    ) in _error_pairs(res_missing)

    missing_rec = copy.deepcopy(manifest)
    del missing_rec["operator_authority_record"]
    res_missing_rec = rm.validate_release_manifest(missing_rec, repo_root=ROOT)
    assert res_missing_rec.structurally_valid is False
    assert (
        "AUTHORITY_RECORD_MISSING",
        "operator_authority_record",
    ) in _error_pairs(res_missing_rec)

    # Supplying any non-null operator_authority_record in P08-draft fails closed
    with_record = copy.deepcopy(manifest)
    with_record["operator_authority_record"] = {
        "record_id": "OP-2026-12-31-001",
        "approver": "project-owner",
    }
    res_rec = rm.validate_release_manifest(with_record, repo_root=ROOT)
    assert res_rec.structurally_valid is False
    assert (
        "AUTHORITY_RECORD_FORBIDDEN_IN_DRAFT",
        "operator_authority_record",
    ) in _error_pairs(res_rec)


def test_held_sensor_outcomes_remain_visible_at_handoff():
    manifest = _valid_draft()

    for svc_id in ("smartfarm-water-control", "smartfarm-dark-pm2"):
        held = manifest["services"][svc_id]["held_outcome_visibility"]
        assert held["applicable"] is True
        assert held["visible"] is True
        assert held["auto_replay_prohibited"] is True
        assert held["coerced_to_processed"] is False
        assert held["unknown_counts_remain_unknown"] is True
        assert held["operator_reconciliation_required"] is True
        assert held["additional_reason_codes_preserved"] is True
        assert held["held_statuses"] == ["held"]
        assert set(EXPECTED_SMARTFARM_HELD_CODES) <= set(held["required_reason_codes"])

    for svc_id in ("canal-control-api", "scada-gate-control"):
        held = manifest["services"][svc_id]["held_outcome_visibility"]
        assert held["applicable"] is True
        assert held["visible"] is True
        assert held["auto_replay_prohibited"] is True
        assert held["operator_reconciliation_required"] is True
        assert held["distinct_in_doubt_status"] == "execution_in_doubt"
        assert held["held_statuses"] == ["held"]

    sen_held = manifest["services"]["sensor-data"]["held_outcome_visibility"]
    assert sen_held["applicable"] is True
    assert sen_held["visible"] is True
    assert sen_held["held_statuses"] == ["unacknowledged_on_persistence_failure"]
    assert sen_held["ack_boundary"] == {
        "persistence_failure_deletes_sqs_message": False,
        "post_persistence_ack_failure_redelivery_idempotent": True,
        "aws_sqs_dlq_redrive_policy_confirmed": False,
    }

    # Removing any required Smart Farm held code fails validation
    for code in EXPECTED_SMARTFARM_HELD_CODES:
        mutated = copy.deepcopy(manifest)
        mutated["services"]["smartfarm-water-control"]["held_outcome_visibility"][
            "required_reason_codes"
        ].remove(code)
        res = rm.validate_release_manifest(mutated, repo_root=ROOT)
        assert res.structurally_valid is False
        assert (
            "HELD_OUTCOME_VISIBILITY_VIOLATION",
            "smartfarm-water-control",
        ) in _error_pairs(res)

    # Non-string element in required_reason_codes fails cleanly without TypeError
    unhashable = copy.deepcopy(manifest)
    unhashable["services"]["smartfarm-water-control"]["held_outcome_visibility"][
        "required_reason_codes"
    ] = [{}]
    res_unhashable = rm.validate_release_manifest(unhashable, repo_root=ROOT)
    assert res_unhashable.structurally_valid is False
    assert (
        "HELD_OUTCOME_VISIBILITY_VIOLATION",
        "smartfarm-water-control",
    ) in _error_pairs(res_unhashable)

    # Hiding held outcomes, coercing to processed, disabling additional code preservation, appending processed, or flipping sensor-data fails
    for target_svc, field, bad_val in (
        ("smartfarm-water-control", "visible", False),
        ("smartfarm-water-control", "coerced_to_processed", True),
        ("smartfarm-water-control", "auto_replay_prohibited", False),
        ("smartfarm-water-control", "unknown_counts_remain_unknown", False),
        ("smartfarm-water-control", "additional_reason_codes_preserved", False),
        ("smartfarm-water-control", "held_statuses", ["held", "processed"]),
        ("canal-control-api", "distinct_in_doubt_status", "held"),
        ("canal-control-api", "operator_reconciliation_required", False),
        ("sensor-data", "applicable", False),
        ("sensor-data", "held_statuses", []),
    ):
        mutated = copy.deepcopy(manifest)
        mutated["services"][target_svc]["held_outcome_visibility"][field] = bad_val
        res = rm.validate_release_manifest(mutated, repo_root=ROOT)
        assert res.structurally_valid is False, (target_svc, field)
        assert ("HELD_OUTCOME_VISIBILITY_VIOLATION", target_svc) in _error_pairs(res)


def test_security_open_or_unknown_blocks_unqualified_completion():
    manifest = _valid_draft()
    result = rm.validate_release_manifest(manifest, repo_root=ROOT)

    sec = manifest["evidence_boundaries"]["security_and_history"]
    assert sec["s01_source_complete"] is True
    assert sec["unqualified_completion_blocked"] is True
    assert sec["gates"]["S01"]["source"] == "source-complete"
    assert sec["gates"]["S01"]["local"] == "local-gates-passed"
    for open_id in ("E1", "E2", "O-SEC", "O-HIST", "F-07-security"):
        assert sec["gates"][open_id]["production"] == "unaccepted"
        assert sec["gates"][open_id]["closed_for_release"] is False
        assert ("SECURITY_OR_HISTORY_GATE_OPEN", open_id) in _blocker_pairs(result)

    for gate_id in ("E1", "E2", "O-SEC", "O-HIST", "F-07-security"):
        for status_val in ("pending", "unknown", "open"):
            mutated = copy.deepcopy(manifest)
            mutated["evidence_boundaries"]["security_and_history"]["gates"][gate_id][
                "local"
            ] = status_val
            mutated["evidence_boundaries"]["security_and_history"]["gates"][gate_id][
                "closed_for_release"
            ] = True
            mutated["evidence_boundaries"]["security_and_history"][
                "unqualified_completion_blocked"
            ] = False
            res = rm.validate_release_manifest(mutated, repo_root=ROOT)
            assert res.structurally_valid is False
            assert ("SECURITY_STATE_MISMATCH", gate_id) in _error_pairs(res)
            assert ("SECURITY_OR_HISTORY_GATE_OPEN", gate_id) in _blocker_pairs(res)

    forged_ready = copy.deepcopy(manifest)
    forged_ready["release_ready"] = True
    forged_ready["certification_status"] = "FINAL / READY"
    res_forged = rm.validate_release_manifest(forged_ready, repo_root=ROOT)
    assert res_forged.structurally_valid is False
    assert ("DRAFT_ONLY_CERTIFICATION_REQUIRED", "manifest") in _error_pairs(res_forged)
    assert ("SECURITY_OR_HISTORY_GATE_OPEN", "O-SEC") in _blocker_pairs(res_forged)
    assert ("SECURITY_OR_HISTORY_GATE_OPEN", "O-HIST") in _blocker_pairs(res_forged)


def test_unprotected_or_unverifiable_main_blocks_final_handoff():
    manifest = _valid_draft()
    result = rm.validate_release_manifest(manifest, repo_root=ROOT)

    prot = manifest["evidence_boundaries"]["branch_protection"]
    assert prot["final_handoff_blocked"] is True
    assert prot["O-PROT-1"]["backend_require_code_owner_reviews"] is True
    assert prot["O-PROT-1"]["backend_enforce_admins"] is False
    assert prot["O-PROT-1"]["backend_effective_verified"] is False
    assert prot["O-PROT-1"]["frontend_effective_verified"] is False
    assert prot["O-PROT-2"]["required_checks_bound_backend"] is False
    assert prot["O-PROT-2"]["required_checks_bound_frontend"] is False
    assert prot["O-PROT-2"]["trusted_app_id_verified"] is False

    hosted = manifest["evidence_boundaries"]["hosted_ci"]
    assert hosted["gate_id"] == "O-CI"
    assert hosted["status"] == "blocked"
    assert hosted["nonzero_step_run_verified"] is False
    assert hosted["billing_lock_exception_grants_ci_acceptance"] is False

    blockers = _blocker_pairs(result)
    assert ("MAIN_PROTECTION_UNVERIFIED", "O-PROT-1:backend") in blockers
    assert ("MAIN_PROTECTION_UNVERIFIED", "O-PROT-1:frontend") in blockers
    assert ("MAIN_PROTECTION_UNVERIFIED", "O-PROT-2") in blockers
    assert ("HOSTED_CI_BLOCKED", "O-CI") in blockers

    for path_keys, bad_val, expected_code, expected_subject in (
        (
            ("evidence_boundaries", "branch_protection", "final_handoff_blocked"),
            False,
            "PROTECTION_STATE_MISMATCH",
            "branch_protection",
        ),
        (
            (
                "evidence_boundaries",
                "branch_protection",
                "O-PROT-1",
                "backend_enforce_admins",
            ),
            True,
            "PROTECTION_STATE_MISMATCH",
            "O-PROT-1",
        ),
        (
            (
                "evidence_boundaries",
                "branch_protection",
                "O-PROT-1",
                "frontend_effective_verified",
            ),
            True,
            "PROTECTION_STATE_MISMATCH",
            "O-PROT-1",
        ),
        (
            (
                "evidence_boundaries",
                "branch_protection",
                "O-PROT-2",
                "required_checks_bound_backend",
            ),
            True,
            "PROTECTION_STATE_MISMATCH",
            "O-PROT-2",
        ),
        (
            ("evidence_boundaries", "hosted_ci", "nonzero_step_run_verified"),
            True,
            "HOSTED_CI_STATE_MISMATCH",
            "O-CI",
        ),
        (
            (
                "evidence_boundaries",
                "hosted_ci",
                "billing_lock_exception_grants_ci_acceptance",
            ),
            True,
            "HOSTED_CI_STATE_MISMATCH",
            "O-CI",
        ),
    ):
        mutated = copy.deepcopy(manifest)
        cursor = mutated
        for key in path_keys[:-1]:
            cursor = cursor[key]
        cursor[path_keys[-1]] = bad_val
        res = rm.validate_release_manifest(mutated, repo_root=ROOT)
        assert res.structurally_valid is False
        assert (expected_code, expected_subject) in _error_pairs(res)


def test_required_db_skips_block_real_integration_acceptance():
    manifest = _valid_draft()
    result = rm.validate_release_manifest(manifest, repo_root=ROOT)
    head_sha = _git_head_sha()

    seen_suites: set[str] = set()
    for svc_id, expected_suites in EXPECTED_DB_SUITES_BY_SERVICE.items():
        suites = manifest["services"][svc_id]["test_evidence"]["required_db_suites"]
        assert tuple(suites.keys()) == expected_suites
        for suite_id in expected_suites:
            seen_suites.add(suite_id)
            rec = suites[suite_id]
            assert rec["required"] is True
            assert rec["candidate_sha"] == head_sha
            assert rec["required_runs"] == 3
            assert rec["accepted"] is False
            assert (
                "REQUIRED_DB_INTEGRATION_INCOMPLETE",
                f"{svc_id}:{suite_id}",
            ) in _blocker_pairs(result)
    assert len(seen_suites) == 10

    # Required DB skip MUST emit REQUIRED_DB_SKIP_FORBIDDEN even with accepted=False
    for accepted_flag in (False, True):
        skipped_db = copy.deepcopy(manifest)
        skipped_db["services"]["sensor-data"]["test_evidence"]["required_db_suites"][
            "sensor"
        ].update(
            {
                "status": "passed",
                "passed_runs": 3,
                "skipped_count": 1,
                "failed_count": 0,
                "distinct_run_ids": ["r1", "r2", "r3"],
                "accepted": accepted_flag,
            }
        )
        res_skip = rm.validate_release_manifest(skipped_db, repo_root=ROOT)
        assert res_skip.structurally_valid is False
        assert ("REQUIRED_DB_SKIP_FORBIDDEN", "sensor-data:sensor") in _error_pairs(
            res_skip
        )

    # Omitting a required suite or downgrading required=False fails
    omitted_suite = copy.deepcopy(manifest)
    del omitted_suite["services"]["canal-control-api"]["test_evidence"][
        "required_db_suites"
    ]["scheduler-migrations"]
    res_omitted = rm.validate_release_manifest(omitted_suite, repo_root=ROOT)
    assert res_omitted.structurally_valid is False
    assert (
        "REQUIRED_DB_SUITE_MISSING",
        "canal-control-api:scheduler-migrations",
    ) in _error_pairs(res_omitted)

    downgraded = copy.deepcopy(manifest)
    downgraded["services"]["scada-gate-control"]["test_evidence"]["required_db_suites"][
        "scada"
    ]["required"] = False
    res_down = rm.validate_release_manifest(downgraded, repo_root=ROOT)
    assert res_down.structurally_valid is False
    assert (
        "REQUIRED_DB_DOWNGRADE_FORBIDDEN",
        "scada-gate-control:scada",
    ) in _error_pairs(res_down)

    # Isolated DB evidence mutations with accepted=False must EACH trigger REQUIRED_DB_EVIDENCE_INVALID
    for mutation_name, patch in (
        ("forged_passed_no_ids", {"status": "passed", "passed_runs": 3, "distinct_run_ids": []}),
        ("duplicate_runs", {"passed_runs": 3, "distinct_run_ids": ["r1", "r1", "r2"]}),
        ("too_few_runs_accepted", {"status": "passed", "passed_runs": 2, "distinct_run_ids": ["r1", "r2"], "accepted": True}),
        ("bool_as_int", {"skipped_count": True}),
        ("negative_count", {"failed_count": -1}),
        ("stale_sha", {"candidate_sha": EXPECTED_RC1_BACKEND}),
        ("tampered_historical_sha", {"historical_reference_sha": "f" * 40}),
    ):
        mutated = copy.deepcopy(manifest)
        mutated["services"]["smartfarm-water-control"]["test_evidence"][
            "required_db_suites"
        ]["smartfarm"].update(patch)
        res = rm.validate_release_manifest(mutated, repo_root=ROOT)
        assert res.structurally_valid is False, mutation_name
        assert (
            "REQUIRED_DB_EVIDENCE_INVALID",
            "smartfarm-water-control:smartfarm",
        ) in _error_pairs(res), f"{mutation_name}: {res.errors}"


def test_smartfarm_release_requires_its_own_dark_artifact():
    manifest = _valid_draft()
    head_sha = _git_head_sha()
    sf_pm2 = manifest["services"]["smartfarm-dark-pm2"]
    contract = sf_pm2["smartfarm_dark_pm2_contract"]

    # Independently assert complete preflight input path inventory and blob digests (H5)
    dep_map = {item["path"]: item for item in sf_pm2["dependency_inputs"]}
    assert tuple(dep_map.keys()) == EXPECTED_SMARTFARM_PM2_INPUTS
    for rel_path in EXPECTED_SMARTFARM_PM2_INPUTS:
        assert dep_map[rel_path]["status"] == "verified_committed_blob"
        assert dep_map[rel_path]["sha256"] == _git_blob_sha256(head_sha, rel_path)

    assert contract["register_id"] == "P02-D"
    assert contract["distinct_from_control_plane_pm2"] is True
    assert contract["distinct_from_app_artifact"] is True
    assert contract["ecosystem_path"] == "infra/pm2/ecosystem-smartfarm.config.js"
    assert contract["preflight_path"] == "infra/pm2/smartfarm-deployment-preflight.ts"
    assert (
        contract["compiled_entrypoint_path"] == "infra/pm2/dist/build-smartfarm-config.js"
    )
    assert contract["compiled_artifact_verified"] is False
    assert contract["single_outbox_consumer_owner"] == "smartfarm-workers"
    assert contract["zero_dark_mssql_contact_required"] is True
    assert contract["zero_dark_mssql_contact_current_candidate_verified"] is False
    assert contract["zero_dark_mssql_contact_historical_sha"] == EXPECTED_RC1_BACKEND

    api_proc = contract["processes"]["smartfarm-api"]
    workers_proc = contract["processes"]["smartfarm-workers"]
    assert api_proc["SMARTFARM_ALLOW_VALVE_COMMANDS"] is False
    assert api_proc["SMARTFARM_SKIP_DOTENV"] is True
    assert api_proc["SMARTFARM_HTTP_HOST"] == "127.0.0.1"
    assert api_proc["ENABLE_OUTBOX_POLLER"] is False
    assert api_proc["ENABLE_DB_LISTENER"] is False
    assert api_proc["OUTBOX_CLEANUP_ENABLED"] is False
    assert api_proc["mssql_env_keys_allowed"] is False

    assert workers_proc["SMARTFARM_ALLOW_VALVE_COMMANDS"] is False
    assert workers_proc["SMARTFARM_SKIP_DOTENV"] is True
    assert workers_proc["ENABLE_OUTBOX_POLLER"] is True
    assert workers_proc["ENABLE_DB_LISTENER"] is True
    assert workers_proc["WL_LISTEN"] is True
    assert (
        workers_proc["OUTBOX_CLEANUP_ENABLED_POLICY"]
        == "inherited_default_true_in_config_index"
    )
    assert workers_proc["mssql_env_keys_allowed"] is False

    # Removing smartfarm-dark-pm2 fails
    omitted = copy.deepcopy(manifest)
    del omitted["services"]["smartfarm-dark-pm2"]
    res_omitted = rm.validate_release_manifest(omitted, repo_root=ROOT)
    assert res_omitted.structurally_valid is False
    assert ("SERVICE_ARTIFACT_MISSING", "smartfarm-dark-pm2") in _error_pairs(
        res_omitted
    )

    # Substituting ecosystem-irrigation.config.js fails
    substituted = copy.deepcopy(manifest)
    substituted["services"]["smartfarm-dark-pm2"]["smartfarm_dark_pm2_contract"][
        "ecosystem_path"
    ] = "infra/pm2/ecosystem-irrigation.config.js"
    res_sub = rm.validate_release_manifest(substituted, repo_root=ROOT)
    assert res_sub.structurally_valid is False
    assert ("SMARTFARM_DARK_ARTIFACT_VIOLATION", "smartfarm-dark-pm2") in _error_pairs(
        res_sub
    )

    # Process-specific violations or missing outbox migration fail
    for label, mutator in (
        (
            "valve_enabled",
            lambda c: c["processes"]["smartfarm-workers"].__setitem__(
                "SMARTFARM_ALLOW_VALVE_COMMANDS", True
            ),
        ),
        (
            "non_loopback",
            lambda c: c["processes"]["smartfarm-api"].__setitem__(
                "SMARTFARM_HTTP_HOST", "0.0.0.0"
            ),
        ),
        (
            "duplicate_consumer",
            lambda c: c["processes"]["smartfarm-api"].__setitem__(
                "ENABLE_OUTBOX_POLLER", True
            ),
        ),
        (
            "mssql_env_allowed",
            lambda c: c["processes"]["smartfarm-workers"].__setitem__(
                "mssql_env_keys_allowed", True
            ),
        ),
        (
            "bool_int_confusion",
            lambda c: c.__setitem__("compiled_artifact_verified", 0),
        ),
        (
            "missing_outbox_migration",
            lambda c: None,
        ),
    ):
        mutated = copy.deepcopy(manifest)
        if label == "missing_outbox_migration":
            mutated["services"]["smartfarm-dark-pm2"]["schema_contract_set"][
                "migrations"
            ] = []
        else:
            mutator(
                mutated["services"]["smartfarm-dark-pm2"]["smartfarm_dark_pm2_contract"]
            )
        res = rm.validate_release_manifest(mutated, repo_root=ROOT)
        assert res.structurally_valid is False, label
        assert any(
            issue.subject == "smartfarm-dark-pm2" for issue in res.errors
        ), f"{label}: {res.errors}"


def test_deferred_and_field_only_gates_remain_visibly_unaccepted():
    manifest = _valid_draft()
    deferred = manifest["deferred_and_unaccepted_gates"]
    assert tuple(deferred.keys()) == EXPECTED_DEFERRED_GATES
    for gate_id in EXPECTED_DEFERRED_GATES:
        assert deferred[gate_id]["accepted"] is False

    omitted = copy.deepcopy(manifest)
    del omitted["deferred_and_unaccepted_gates"]["W2-S1g-SENSOR"]
    res_omitted = rm.validate_release_manifest(omitted, repo_root=ROOT)
    assert res_omitted.structurally_valid is False
    assert ("DEFERRED_GATE_VIOLATION", "W2-S1g-SENSOR") in _error_pairs(res_omitted)

    for bad_val in (True, 0):
        mutated = copy.deepcopy(manifest)
        mutated["deferred_and_unaccepted_gates"]["C-FIELD"]["accepted"] = bad_val
        res_acc = rm.validate_release_manifest(mutated, repo_root=ROOT)
        assert res_acc.structurally_valid is False
        assert ("DEFERRED_GATE_VIOLATION", "C-FIELD") in _error_pairs(res_acc)


def test_closed_nested_schema_and_strict_types_reject_tampering():
    manifest = _valid_draft()

    # Every nested tampering case below must fail structurally
    mutations: list[tuple[str, object]] = [
        ("delete_artifact_kind", lambda m: m["services"]["auth"].pop("artifact_kind")),
        (
            "smuggle_pm2_contract_on_auth",
            lambda m: m["services"]["auth"].__setitem__(
                "smartfarm_dark_pm2_contract", {"fake": True}
            ),
        ),
        (
            "forge_test_evidence_local_statuses",
            lambda m: m["services"]["canal-control-api"]["test_evidence"][
                "local_statuses"
            ].__setitem__("F-01", "local-gates-passed"),
        ),
        (
            "empty_register_ids",
            lambda m: m["services"]["canal-control-api"]["test_evidence"].__setitem__(
                "register_ids", []
            ),
        ),
        (
            "smuggle_test_evidence_key",
            lambda m: m["services"]["auth"]["test_evidence"].__setitem__("extra", 1),
        ),
        (
            "smuggle_schema_contract_key",
            lambda m: m["services"]["auth"]["schema_contract_set"].__setitem__(
                "extra", 1
            ),
        ),
        (
            "smuggle_security_gate",
            lambda m: m["evidence_boundaries"]["security_and_history"][
                "gates"
            ].__setitem__("FAKE-OK", {"closed_for_release": True}),
        ),
        (
            "smuggle_protection_key",
            lambda m: m["evidence_boundaries"]["branch_protection"].__setitem__(
                "O-PROT-3", {"verified": True}
            ),
        ),
        (
            "bool_int_dark_flag",
            lambda m: m["services"]["sensor-data"]["dark_flags"].__setitem__(
                "ENABLE_DUAL_WRITE", 0
            ),
        ),
        (
            "bool_int_contract_version",
            lambda m: m["services"]["canal-control-api"]["schema_contract_set"][
                "contract_manifests"
            ][0].__setitem__("contract_version", True),
        ),
        (
            "tamper_policy_prohibition",
            lambda m: m["services"]["daily-chart-notifier"][
                "policy_prohibitions"
            ].__setitem__("external_email_delivery_authorized", True),
        ),
    ]
    for label, fn in mutations:
        mutated = copy.deepcopy(manifest)
        fn(mutated)
        res = rm.validate_release_manifest(mutated, repo_root=ROOT)
        assert res.structurally_valid is False, f"{label} unexpectedly passed"


def test_draft_manifest_document_matches_contract_and_is_sanitized():
    assert DRAFT_DOC_PATH.is_file(), "DARK_RELEASE_MANIFEST_DRAFT.md is missing"
    doc = DRAFT_DOC_PATH.read_text(encoding="utf-8")
    manifest = _valid_draft()

    for required_token in (
        "DRAFT / BLOCKED",
        "P08-draft",
        "P08-final",
        EXPECTED_RC1_BACKEND,
        EXPECTED_RC1_FRONTEND,
        EXPECTED_RC2_BACKEND,
        "e2-medium",
        "LOCAL-RC-1",
        "LOCAL-RC-2",
        "O-CI",
        "O-SEC",
        "O-HIST",
        "O-PROT-1",
        "O-PROT-2",
        "execution_in_doubt",
        "NEXT_PUBLIC_CONTROL_PLAN_READS",
        "NEXT_PUBLIC_CONTROL_PLAN_EVIDENCE_READS",
        "NEXT_PUBLIC_WATER_PLANNING_V2",
        "NEXT_PUBLIC_WATER_PLANNING_SUBMIT_ENABLED",
        "SMARTFARM_ALLOW_VALVE_COMMANDS",
        *EXPECTED_SMARTFARM_HELD_CODES,
        *EXPECTED_SERVICES,
        *EXPECTED_DEFERRED_GATES,
    ):
        assert required_token in doc, f"missing token in draft doc: {required_token}"

    # Verify documented Section 5 deferred gate table matches generated manifest values exactly (L1)
    section5 = doc.split("## 5. Field-Only & Deferred Gates", 1)[1].split("\n## ", 1)[0]
    table_lines = [line.strip() for line in section5.splitlines() if line.startswith("|")]
    doc_deferred = {}
    for line in table_lines[2:]:
        cells = [cell.strip().strip("`") for cell in line.strip("|").split("|")]
        doc_deferred[cells[0]] = {
            "classification": cells[1],
            "register_source": cells[2],
            "register_production": cells[3],
            "accepted": cells[4] == "true",
        }
    assert doc_deferred == manifest["deferred_and_unaccepted_gates"]

    # Zero raw URLs in the sanitized operator handoff document
    url_pattern = re.compile(r"\b[A-Za-z][A-Za-z0-9+.\-]{1,15}://")
    assert url_pattern.search(doc) is None, "draft doc must not contain raw URLs"

    # Secret scanner must report zero blocked findings across all 4 created files
    scanner = _load_module("p08_secret_scanner", SCANNER_PATH)
    head_sha = _git_head_sha()
    policy = scanner._load_policy(ROOT, head_sha, object_id_length=len(head_sha))
    for path in (MANIFEST_MODULE_PATH, DRAFT_DOC_PATH, Path(__file__), CODING_LOG_PATH):
        assert path.is_file(), f"expected file missing: {path}"
        rel = path.relative_to(ROOT).as_posix()
        findings = scanner._classify_blob(rel, path.read_bytes(), policy, frozenset())
        blocked = [f for f in findings if f.status == "blocked"]
        assert blocked == [], f"blocked secret findings in {rel}: {blocked}"

    # Pre-commit repo hygiene fragment check on release_manifest.py
    hygiene = _load_module("p08_hygiene_check", HYGIENE_TEST_PATH)
    all_forbidden = (
        *hygiene.S1A_FORBIDDEN_FRAGMENTS,
        *hygiene.S1B_FORBIDDEN_FRAGMENTS,
        *hygiene.S1C_FORBIDDEN_FRAGMENTS,
    )
    patterns = [(frag, hygiene._fragment_pattern(frag)) for frag in all_forbidden]
    offenders = []
    for lineno, raw_line in enumerate(
        MANIFEST_MODULE_PATH.read_text(encoding="utf-8").splitlines(), 1
    ):
        code = hygiene._strip_comment(raw_line, MANIFEST_MODULE_PATH)
        for frag, pat in patterns:
            if pat.search(code):
                offenders.append(f"tools/dev/release_manifest.py:{lineno}:{frag}")
    assert offenders == [], f"forbidden repo-hygiene fragments found: {offenders}"


def test_sanitization_never_reflects_untrusted_keys_values_or_cli_args(tmp_path):
    manifest = _valid_draft()
    sentinel_url = "://".join(("postgresql", "u:p@db.invalid:5432/sample"))

    # 1) Malicious URL in JSON value, root key, nested service key, and authority key must NEVER reflect
    for label, mutator in (
        (
            "value",
            lambda m: m["services"]["auth"].__setitem__("artifact_kind", sentinel_url),
        ),
        (
            "root_key",
            lambda m: m.__setitem__(sentinel_url, "x"),
        ),
        (
            "service_key",
            lambda m: m["services"].__setitem__(sentinel_url, {}),
        ),
        (
            "authority_key",
            lambda m: m["authority_flags"].__setitem__(sentinel_url, False),
        ),
    ):
        bad_payload = copy.deepcopy(manifest)
        mutator(bad_payload)
        res = rm.validate_release_manifest(bad_payload, repo_root=ROOT)
        assert res.structurally_valid is False, label
        assert all(sentinel_url not in issue.subject for issue in res.errors), label

        bad_file = tmp_path / f"malicious_{label}.json"
        bad_file.write_text(json.dumps(bad_payload), encoding="utf-8")
        proc = subprocess.run(
            [
                sys.executable,
                str(MANIFEST_MODULE_PATH),
                "validate",
                "--repo",
                str(ROOT),
                "--manifest",
                str(bad_file),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 1, label
        assert sentinel_url not in proc.stdout, label
        assert sentinel_url not in proc.stderr, label

    # 1b) Safe-identifier-shaped untrusted key paired with dirty value must NEVER reflect (R2-H1)
    safe_like_untrusted_key = "untrusted_key_sentinel_998877"
    dirty_val = "://".join(("https", "evil.invalid/path"))
    safe_key_payload = copy.deepcopy(manifest)
    safe_key_payload[safe_like_untrusted_key] = dirty_val
    res_safe_key = rm.validate_release_manifest(safe_key_payload, repo_root=ROOT)
    assert res_safe_key.structurally_valid is False
    assert all(safe_like_untrusted_key not in issue.subject for issue in res_safe_key.errors)
    safe_key_file = tmp_path / "safe_like_key.json"
    safe_key_file.write_text(json.dumps(safe_key_payload), encoding="utf-8")
    proc_sk = subprocess.run(
        [
            sys.executable,
            str(MANIFEST_MODULE_PATH),
            "validate",
            "--repo",
            str(ROOT),
            "--manifest",
            str(safe_key_file),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_sk.returncode == 1
    assert safe_like_untrusted_key not in proc_sk.stdout
    assert safe_like_untrusted_key not in proc_sk.stderr
    assert dirty_val not in proc_sk.stdout
    assert dirty_val not in proc_sk.stderr

    # 2) Malicious unknown CLI argument must NEVER be reflected in stdout or stderr
    proc_arg = subprocess.run(
        [sys.executable, str(MANIFEST_MODULE_PATH), "validate", f"--{sentinel_url}"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_arg.returncode == 1
    assert sentinel_url not in proc_arg.stdout
    assert sentinel_url not in proc_arg.stderr
    assert proc_arg.stderr == ""
    assert json.loads(proc_arg.stdout)["errors"][0]["code"] == "CLI_ARGUMENT_ERROR"

    # 3) Duplicate JSON key injected into an OTHERWISE VALID manifest must fail with DUPLICATE_JSON_KEY
    valid_json = json.dumps(manifest)
    assert valid_json.endswith("}")
    dup_valid_json = valid_json[:-1] + ', "release_ready": false}'
    dup_file = tmp_path / "dup_valid.json"
    dup_file.write_text(dup_valid_json, encoding="utf-8")
    proc_dup = subprocess.run(
        [
            sys.executable,
            str(MANIFEST_MODULE_PATH),
            "validate",
            "--repo",
            str(ROOT),
            "--manifest",
            str(dup_file),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_dup.returncode == 1
    assert json.loads(proc_dup.stdout)["errors"][0]["code"] == "DUPLICATE_JSON_KEY"

    # 4) Invalid UTF-8 bytes, symlink --manifest, and oversized integer return clean JSON with empty stderr
    bad_utf8 = tmp_path / "bad_utf8.json"
    bad_utf8.write_bytes(b"\xff\xfe\xfd")
    proc_utf8 = subprocess.run(
        [
            sys.executable,
            str(MANIFEST_MODULE_PATH),
            "validate",
            "--repo",
            str(ROOT),
            "--manifest",
            str(bad_utf8),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_utf8.returncode == 1
    assert proc_utf8.stderr == ""
    assert json.loads(proc_utf8.stdout)["errors"][0]["code"] == "INVALID_JSON"

    real_file = tmp_path / "real.json"
    real_file.write_text(valid_json, encoding="utf-8")
    sym_file = tmp_path / "link.json"
    sym_file.symlink_to(real_file)
    proc_sym = subprocess.run(
        [
            sys.executable,
            str(MANIFEST_MODULE_PATH),
            "validate",
            "--repo",
            str(ROOT),
            "--manifest",
            str(sym_file),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_sym.returncode == 1
    assert proc_sym.stderr == ""
    assert json.loads(proc_sym.stdout)["errors"][0]["code"] == "UNSAFE_MANIFEST_INPUT"

    huge_int_file = tmp_path / "huge_int.json"
    huge_int_file.write_text('{"x": ' + ("9" * 6000) + "}", encoding="utf-8")
    proc_huge = subprocess.run(
        [
            sys.executable,
            str(MANIFEST_MODULE_PATH),
            "validate",
            "--repo",
            str(ROOT),
            "--manifest",
            str(huge_int_file),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_huge.returncode == 1
    assert proc_huge.stderr == ""
    assert json.loads(proc_huge.stdout)["errors"][0]["code"] == "INVALID_JSON"


def test_cli_generate_and_validate_roundtrip_is_deterministic(tmp_path):
    proc1 = subprocess.run(
        [sys.executable, str(MANIFEST_MODULE_PATH), "generate", "--repo", str(ROOT)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc1.returncode == 0, proc1.stderr
    proc2 = subprocess.run(
        [sys.executable, str(MANIFEST_MODULE_PATH), "generate", "--repo", str(ROOT)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc2.returncode == 0, proc2.stderr
    assert proc1.stdout == proc2.stdout

    parsed = json.loads(proc1.stdout)
    assert parsed["certification_status"] == "DRAFT / BLOCKED"
    assert parsed["release_ready"] is False

    manifest_file = tmp_path / "draft.json"
    manifest_file.write_text(proc1.stdout, encoding="utf-8")
    proc_val = subprocess.run(
        [
            sys.executable,
            str(MANIFEST_MODULE_PATH),
            "validate",
            "--repo",
            str(ROOT),
            "--manifest",
            str(manifest_file),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_val.returncode == 0, proc_val.stderr
    val_out = json.loads(proc_val.stdout)
    assert val_out["structurally_valid"] is True
    assert val_out["certification_status"] == "DRAFT / BLOCKED"
    assert val_out["release_ready"] is False
    assert val_out["operational_authority"] is False

    # Passing a subdirectory as --repo fails closed instead of normalizing upward
    proc_sub = subprocess.run(
        [
            sys.executable,
            str(MANIFEST_MODULE_PATH),
            "generate",
            "--repo",
            str(ROOT / "tools"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_sub.returncode == 1
    assert json.loads(proc_sub.stdout)["errors"][0]["code"] == "INVALID_GIT_REPO"


def test_candidate_tree_register_contract_and_migration_drift_fail_closed(tmp_path):
    # Path canonicalization rejects ./ and //
    for bad_rel in ("./a.json", "a/./b.json", "a//b.json", "../a.json", "/abs/a.json"):
        with pytest.raises(rm.ManifestValidationError) as exc_path:
            rm._validate_rel_path(bad_rel)
        assert exc_path.value.code == "UNSAFE_REL_PATH"

    # Abbreviated backend_sha fails closed
    with pytest.raises(rm.ManifestValidationError) as exc_bad_sha:
        rm.create_development_release_manifest(repo_root=ROOT, backend_sha="58ab9b9b")
    assert exc_bad_sha.value.code == "INVALID_CANDIDATE_SHA"

    # Clone once and test real Git-committed drift cases cleanly
    repo = _clone_clean_scratch_repo(tmp_path, "drift_repo")
    base_sha = _git_head_sha(repo)

    def _reset() -> None:
        subprocess.run(
            ["git", "-C", str(repo), "reset", "--quiet", "--hard", base_sha],
            env=_clean_git_env(),
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(repo), "clean", "-fdq"],
            env=_clean_git_env(),
            check=True,
        )

    # 1) Wrong contract_set_sha256 with unchanged members fails with CONTRACT_SET_DIGEST_DRIFT
    c_path = repo / "contracts/machine-execution/v1/manifest.json"
    c_doc = json.loads(c_path.read_text(encoding="utf-8"))
    c_doc["contract_set_sha256"] = "0" * 64
    c_path.write_text(json.dumps(c_doc, indent=2), encoding="utf-8")
    _commit_all(repo, "bad contract_set_sha256")
    with pytest.raises(rm.ManifestValidationError) as exc_cset:
        rm.create_development_release_manifest(repo_root=repo)
    assert exc_cset.value.code == "CONTRACT_SET_DIGEST_DRIFT"
    _reset()

    # 1b) Moving a machine-execution fixture into "documents" or omitting fixture "schema" fails closed (R2-M2/R2-L1)
    c_doc = json.loads(c_path.read_text(encoding="utf-8"))
    c_doc["documents"] = [c_doc["fixtures"].pop()]
    c_path.write_text(json.dumps(c_doc, indent=2), encoding="utf-8")
    _commit_all(repo, "machine fixture moved to documents")
    with pytest.raises(rm.ManifestValidationError) as exc_cdoc:
        rm.create_development_release_manifest(repo_root=repo)
    assert exc_cdoc.value.code == "CONTRACT_MANIFEST_INVALID"
    _reset()

    c_doc = json.loads(c_path.read_text(encoding="utf-8"))
    del c_doc["fixtures"][0]["schema"]
    c_path.write_text(json.dumps(c_doc, indent=2), encoding="utf-8")
    _commit_all(repo, "machine fixture missing schema")
    with pytest.raises(rm.ManifestValidationError) as exc_cmiss:
        rm.create_development_release_manifest(repo_root=repo)
    assert exc_cmiss.value.code == "CONTRACT_MANIFEST_INVALID"
    _reset()

    # 2) Duplicate BFF migration entry fails closed
    bff_path = repo / "services/bff-water-planning/migrations/manifest.json"
    bff_doc = json.loads(bff_path.read_text(encoding="utf-8"))
    bff_doc["migrations"][3] = dict(bff_doc["migrations"][0])
    bff_path.write_text(json.dumps(bff_doc, indent=2), encoding="utf-8")
    _commit_all(repo, "dup bff migration")
    with pytest.raises(rm.ManifestValidationError) as exc_bff:
        rm.create_development_release_manifest(repo_root=repo)
    assert exc_bff.value.code in {"MIGRATION_MANIFEST_INVALID", "MIGRATION_MANIFEST_DUPLICATE"}
    _reset()

    # 3) Orphan .down.sql in paired migration directory fails closed
    orphan = repo / "services/flow-monitoring/migrations/0099_orphan.down.sql"
    orphan.write_text("-- orphan\n", encoding="utf-8")
    _commit_all(repo, "orphan down sql")
    with pytest.raises(rm.ManifestValidationError) as exc_orphan:
        rm.create_development_release_manifest(repo_root=repo)
    assert exc_orphan.value.code == "MIGRATION_UNPAIRED_SQL"
    _reset()

    # 4) Extra unbacked key in smartfarm outbox manifest.json fails closed
    sf_mig = repo / "services/smartfarm-water-control/migrations/outbox/manifest.json"
    sf_doc = json.loads(sf_mig.read_text(encoding="utf-8"))
    sf_doc["002_extra_unbacked"] = "a" * 64
    sf_mig.write_text(json.dumps(sf_doc), encoding="utf-8")
    _commit_all(repo, "extra smartfarm outbox key")
    with pytest.raises(rm.ManifestValidationError) as exc_sf_mig:
        rm.create_development_release_manifest(repo_root=repo)
    assert exc_sf_mig.value.code == "MIGRATION_MANIFEST_INVALID"
    _reset()

    # 5) Register EV-RC provenance drift fails closed
    reg_path = repo / "docs/development/DEVELOPMENT_COMPLETION_REGISTER.md"
    reg_text = reg_path.read_text(encoding="utf-8")
    reg_path.write_text(
        reg_text.replace(f"backend={EXPECTED_RC1_BACKEND}", f"backend={'e' * 40}"),
        encoding="utf-8",
    )
    _commit_all(repo, "ev-rc drift")
    with pytest.raises(rm.ManifestValidationError) as exc_rc_drift:
        rm.create_development_release_manifest(repo_root=repo)
    assert exc_rc_drift.value.code == "REGISTER_PROVENANCE_DRIFT"
    _reset()

    # 5b) Conflicting W2-S1g-SENSOR closed claim or altered LOCAL-RC-1 Evidence ID fails closed (R2-M1)
    reg_path.write_text(
        reg_text.replace("`W2-S1g-SENSOR` remains open", "`W2-S1g-SENSOR` closed"),
        encoding="utf-8",
    )
    _commit_all(repo, "conflicting sensor closed")
    with pytest.raises(rm.ManifestValidationError) as exc_sensor_conflict:
        rm.create_development_release_manifest(repo_root=repo)
    assert exc_sensor_conflict.value.code == "REGISTER_PROVENANCE_DRIFT"
    _reset()

    reg_path.write_text(
        reg_text.replace("| EV-RC |", "| EV-RC-ALT |"),
        encoding="utf-8",
    )
    _commit_all(repo, "altered EV-RC ID")
    with pytest.raises(rm.ManifestValidationError) as exc_ev_id:
        rm.create_development_release_manifest(repo_root=repo)
    assert exc_ev_id.value.code == "REGISTER_PROVENANCE_DRIFT"
    _reset()

    # 6) Missing service register row (P02-D) raises sanitized REGISTER_PARSE_ERROR (no KeyError)
    lines = [
        line
        for line in reg_path.read_text(encoding="utf-8").splitlines()
        if not line.startswith("| P02-D |")
    ]
    reg_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    _commit_all(repo, "missing P02-D row")
    with pytest.raises(rm.ManifestValidationError) as exc_missing_row:
        rm.create_development_release_manifest(repo_root=repo)
    assert exc_missing_row.value.code == "REGISTER_PARSE_ERROR"
    _reset()

    # 7) Committed mode-120000 symlink in candidate Git tree fails closed with NON_REGULAR_CANDIDATE_ENTRY
    reg_path.unlink()
    reg_path.symlink_to("PLAN_SUPERSESSION_INDEX.md")
    _commit_all(repo, "symlink register")
    with pytest.raises(rm.ManifestValidationError) as exc_sym:
        rm.create_development_release_manifest(repo_root=repo)
    assert exc_sym.value.code == "NON_REGULAR_CANDIDATE_ENTRY"
