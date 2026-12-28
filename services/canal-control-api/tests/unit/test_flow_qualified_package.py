"""W2-S1d offline PEP 517/660 packaging & qualified-namespace tests for munbon_canal.flow."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import zipfile

import pytest

from canal_control_api.settings import CanalMonolithSettings

SERVICE_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = SERVICE_ROOT.parents[1]
FLOW_ROOT = REPO_ROOT / "services" / "flow-monitoring"
BFF_ROOT = REPO_ROOT / "services" / "bff-water-planning"
ROS_GIS_ROOT = REPO_ROOT / "services" / "ros-gis-integration"
WPC_ROOT = REPO_ROOT / "packages" / "water-planning-core"

_ALLOWED_CONFIG_JSONS = (
    "canal_geometry.json",
    "gate_calibrations.json",
    "gate_configuration.json",
    "geometry_coverage.json",
    "network.json",
    "routing_topology.json",
    "zone_topology.json",
)

_ALLOWED_MIGRATION_FILES = (
    "__init__.py",
    "migrate.py",
    "0001_prediction_persistence.up.sql",
    "0001_prediction_persistence.down.sql",
    "0002_prediction_engine_identity_v2.up.sql",
    "0002_prediction_engine_identity_v2.down.sql",
    "0003_demand_contract_tables.up.sql",
    "0003_demand_contract_tables.down.sql",
)

_ALLOWED_EXTRA_DATA = (
    "data/model-releases/engineering-prior-v5-v1.json",
    "data/prediction-engine/prediction-engine-v1.json",
    "requirements.txt",
)

_MANIFEST_12 = (
    "requirements.txt",
    "src/api/control.py",
    "src/core/branch_split.py",
    "src/core/fulfillment.py",
    "src/core/model_snapshot.py",
    "src/core/muskingum_cunge.py",
    "src/core/network_topology.py",
    "src/core/network_transient.py",
    "src/core/reach_response.py",
    "src/core/routing_topology.py",
    "src/schemas/control.py",
    "src/services/control_prediction_service.py",
)

_TOP_LEVEL_COLLISIONS = (
    "api",
    "config",
    "controllers",
    "core",
    "db",
    "schemas",
    "services",
    "utils",
    "migrations",
    "main",
    "src",
    "gate_hydraulics",
    "hydraulic_solver",
    "path_based_hydraulic_solver",
    "water_gate_controller_enhanced",
    "water_gate_controller_fixed",
    "water_gate_controller_integrated",
)


def _pg_url(db: str, *, host: str = "127.0.0.1:5432", pw: str = "test-pass") -> str:
    return "".join(("postgresql", "://", "u", ":", pw, "@", host, "/", db))


def _valid_env(*, pool_profile: str = "gce-4gb", daily_enabled: bool = False) -> dict[str, str]:
    flow_key = "FLOW_MONITORING_INTERNAL_" + "TOKEN"
    env = {
        "CORS_ORIGINS": "https://app.example.com",
        "POSTGRES_URL": _pg_url("munbon_test"),
        "TIMESCALE_URL": _pg_url("munbon_ts"),
        "REDIS_BASE_URL": "redis://127.0.0.1:6379",
        "JWT_SECRET_KEY": secrets.token_urlsafe(40),
        "JWT_ISSUER": "munbon-auth-test",
        "JWT_AUDIENCE": "munbon-api-test",
        "JWT_CLAIM_POLICY_MODE": "strict",
        flow_key: secrets.token_urlsafe(24),
        "POOL_PROFILE": pool_profile,
        "DAILY_REQUIREMENT_ENABLED": "true" if daily_enabled else "false",
        "ROS_UPSTREAM_URL": "",
        "GIS_SERVICE_URL": "",
        "ENVIRONMENT": "production",
        "LOG_LEVEL": "INFO",
    }
    if daily_enabled:
        env["REQUIREMENT_SOURCE_POSTGRES_URL"] = _pg_url("munbon_req_source")
    return env


def _load_backend(mod_name: str):
    backend_path = FLOW_ROOT / "_build" / "pep517_backend.py"
    assert backend_path.is_file(), f"missing {backend_path}"
    spec = importlib.util.spec_from_file_location(mod_name, backend_path)
    assert spec is not None and spec.loader is not None
    backend = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = backend
    spec.loader.exec_module(backend)
    return backend


def _install_offline(target_dir: Path, *pkg_specs: tuple[Path, bool]) -> None:
    cmd = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--quiet",
        "--disable-pip-version-check",
        "--no-index",
        "--no-build-isolation",
        "--no-deps",
        "--ignore-installed",
        "--target",
        str(target_dir),
    ]
    for pkg_path, editable in pkg_specs:
        if editable:
            cmd.extend(["-e", str(pkg_path)])
        else:
            cmd.append(str(pkg_path))
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr + proc.stdout


def _stage_minimal_flow_tree(dest: Path) -> None:
    """M6: stage ONLY explicitly allowlisted package inputs into a disposable dir."""
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(FLOW_ROOT / "pyproject.toml", dest / "pyproject.toml")
    shutil.copy2(FLOW_ROOT / "requirements.txt", dest / "requirements.txt")
    (dest / "_build").mkdir()
    shutil.copy2(
        FLOW_ROOT / "_build" / "pep517_backend.py",
        dest / "_build" / "pep517_backend.py",
    )
    (dest / "migrations").mkdir()
    for name in _ALLOWED_MIGRATION_FILES:
        shutil.copy2(FLOW_ROOT / "migrations" / name, dest / "migrations" / name)
    for rel in (
        "data/model-releases/engineering-prior-v5-v1.json",
        "data/prediction-engine/prediction-engine-v1.json",
    ):
        dst = dest / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(FLOW_ROOT / rel, dst)
    src_root = FLOW_ROOT / "src"
    for p in src_root.rglob("*"):
        if "__pycache__" in p.parts or p.is_dir():
            continue
        if p.suffix in {".py", ".json"}:
            rel = p.relative_to(src_root)
            if rel.suffix == ".json" and (
                rel.parent != Path("config") or rel.name not in _ALLOWED_CONFIG_JSONS
            ):
                continue
            dst = dest / "src" / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)


def _seed_minimal_fake_pkg(fake_pkg: Path) -> None:
    (fake_pkg / "src" / "config").mkdir(parents=True)
    (fake_pkg / "src" / "__init__.py").write_text("", encoding="utf-8")
    for cfg in _ALLOWED_CONFIG_JSONS:
        (fake_pkg / "src" / "config" / cfg).write_text("{}\n", encoding="utf-8")
    (fake_pkg / "migrations").mkdir()
    for name in _ALLOWED_MIGRATION_FILES:
        (fake_pkg / "migrations" / name).write_text("", encoding="utf-8")
    for rel in _ALLOWED_EXTRA_DATA:
        dst = fake_pkg / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text("{}\n" if rel.endswith(".json") else "fastapi==0.109.0\n", encoding="utf-8")
    (fake_pkg / "pyproject.toml").write_text(
        '[project]\nname = "munbon-canal-flow"\nversion = "0.1.0"\n'
        'dependencies = ["fastapi>=0.109.0,<1", "pydantic>=2.5.3,<3"]\n'
        '[tool.munbon_packaging]\npackage_name = "munbon_canal.flow"\n'
        'source_dir = "src"\n'
        'extra_data = [\n'
        '    "data/model-releases/engineering-prior-v5-v1.json",\n'
        '    "data/prediction-engine/prediction-engine-v1.json",\n'
        '    "requirements.txt",\n'
        ']\n'
        '[tool.munbon_packaging.subpackages]\nmigrations = "migrations"\n',
        encoding="utf-8",
    )


def test_s1d01_flow_wheel_deterministic_and_exact_inventory(tmp_path: Path):
    pyproject = FLOW_ROOT / "pyproject.toml"
    assert pyproject.is_file(), "missing services/flow-monitoring/pyproject.toml"
    backend = _load_backend("flow_pep517_det")

    out_a = tmp_path / "whl_a"
    out_b = tmp_path / "whl_b"
    out_a.mkdir()
    out_b.mkdir()
    whl_a = out_a / backend.build_wheel(str(out_a))
    whl_b = out_b / backend.build_wheel(str(out_b))
    assert whl_a.name == "munbon_canal_flow-0.1.0-py3-none-any.whl"
    assert whl_a.read_bytes() == whl_b.read_bytes()

    with zipfile.ZipFile(whl_a) as zf:
        names = set(zf.namelist())

    # No PEP 420 parent __init__.py and no .pth files anywhere
    assert "munbon_canal/__init__.py" not in names
    assert not any(n.endswith(".pth") for n in names)
    assert "munbon_canal/flow/__init__.py" in names

    # Exact config JSON allowlist
    cfg_prefix = "munbon_canal/flow/config/"
    actual_cfgs = {
        n[len(cfg_prefix) :]
        for n in names
        if n.startswith(cfg_prefix) and n.endswith(".json")
    }
    assert actual_cfgs == set(_ALLOWED_CONFIG_JSONS)

    # Exact migrations allowlist
    mig_prefix = "munbon_canal/flow/migrations/"
    actual_migs = {n[len(mig_prefix) :] for n in names if n.startswith(mig_prefix)}
    assert actual_migs == set(_ALLOWED_MIGRATION_FILES)

    # Exact extra_data allowlist
    for rel in _ALLOWED_EXTRA_DATA:
        assert f"munbon_canal/flow/{rel}" in names
    data_prefix = "munbon_canal/flow/data/"
    actual_data = {n[len(data_prefix) :] for n in names if n.startswith(data_prefix)}
    assert actual_data == {
        "model-releases/engineering-prior-v5-v1.json",
        "prediction-engine/prediction-engine-v1.json",
    }

    # No legacy HTML/CSV/text artifacts from src/, no .env, no .xlsx
    flow_members = [n for n in names if n.startswith("munbon_canal/flow/")]
    for member in flow_members:
        lower = member.lower()
        assert not lower.endswith((".html", ".csv", ".xlsx", ".xls", ".env"))
        if lower.endswith(".txt"):
            assert member == "munbon_canal/flow/requirements.txt"

    # Both prepare_metadata hooks produce identical wheels (parent and .dist-info forms)
    for hook_name in ("prepare_metadata_for_build_wheel", "prepare_metadata_for_build_editable"):
        meta_dir = tmp_path / f"meta_{hook_name}"
        meta_dir.mkdir()
        dist_info = getattr(backend, hook_name)(str(meta_dir))
        for form_label, passed_dir in (("parent", meta_dir), ("distinfo", meta_dir / dist_info)):
            out_dir = tmp_path / f"out_{hook_name}_{form_label}"
            out_dir.mkdir()
            built = out_dir / backend.build_wheel(
                str(out_dir), metadata_directory=str(passed_dir)
            )
            assert built.read_bytes() == whl_a.read_bytes()

    # Editable wheel must use __path__ shims and emit zero .pth files
    edit_dir = tmp_path / "editable_out"
    edit_dir.mkdir()
    edit_whl = edit_dir / backend.build_editable(str(edit_dir))
    with zipfile.ZipFile(edit_whl) as zf:
        edit_names = set(zf.namelist())
        init_src = zf.read("munbon_canal/flow/__init__.py").decode("utf-8")
    assert "munbon_canal/__init__.py" not in edit_names
    assert not any(n.endswith(".pth") for n in edit_names)
    assert "_EDITABLE_PACKAGE_ROOT" in init_src
    assert "__path__" in init_src


def test_s1d01_backend_r4_m2_and_positive_allowlists(tmp_path: Path, monkeypatch):
    backend = _load_backend("flow_pep517_neg")
    fake_pkg = tmp_path / "pkg"
    _seed_minimal_fake_pkg(fake_pkg)
    monkeypatch.setattr(backend, "PACKAGE_ROOT", fake_pkg)

    # Extra unknown packaging key rejected
    orig_pyproject = (fake_pkg / "pyproject.toml").read_text(encoding="utf-8")
    (fake_pkg / "pyproject.toml").write_text(
        orig_pyproject.replace('source_dir = "src"', 'source_dir = "src"\nunknown = true'),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Unknown"):
        backend.build_wheel(str(tmp_path / "out_unknown"))
    (fake_pkg / "pyproject.toml").write_text(orig_pyproject, encoding="utf-8")

    # Unexpected migration rejected
    extra_mig = fake_pkg / "migrations" / "0004_extra.sql"
    extra_mig.write_text("SELECT 1;\n", encoding="utf-8")
    with pytest.raises(ValueError, match="migrations"):
        backend.build_wheel(str(tmp_path / "out_extra_mig"))
    extra_mig.unlink()

    # Unexpected JSON in src/config rejected
    extra_cfg = fake_pkg / "src" / "config" / "evil.json"
    extra_cfg.write_text("{}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="config|Unexpected|JSON|allow"):
        backend.build_wheel(str(tmp_path / "out_extra_cfg"))
    extra_cfg.unlink()

    # Unexpected non-Python file in src/ (e.g., .sql or .pth or .env) rejected
    for bad_rel in ("src/secret.env", "src/evil.pth", "src/leak.sql", "src/book.xlsx"):
        bad = fake_pkg / bad_rel
        bad.write_text("x\n", encoding="utf-8")
        with pytest.raises(ValueError):
            backend.build_wheel(str(tmp_path / f"out_{bad.name}"))
        bad.unlink()

    # Symlinked source file rejected
    outside = tmp_path / "outside.py"
    outside.write_text("X = 1\n", encoding="utf-8")
    link = fake_pkg / "src" / "sym.py"
    link.symlink_to(outside)
    with pytest.raises(ValueError, match=r"[Ss]ymlink|non-regular"):
        backend.build_wheel(str(tmp_path / "out_sym"))
    link.unlink()

    # Legacy HTML/CSV/TXT artifacts in src/ are skipped, not shipped
    (fake_pkg / "src" / "legacy.html").write_text("<html></html>\n", encoding="utf-8")
    (fake_pkg / "src" / "legacy.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (fake_pkg / "src" / "legacy.txt").write_text("tree\n", encoding="utf-8")
    clean_out = tmp_path / "out_skip_legacy"
    clean_out.mkdir()
    clean_whl = clean_out / backend.build_wheel(str(clean_out))
    with zipfile.ZipFile(clean_whl) as zf:
        znames = set(zf.namelist())
    assert "munbon_canal/flow/legacy.html" not in znames
    assert "munbon_canal/flow/legacy.csv" not in znames
    assert "munbon_canal/flow/legacy.txt" not in znames

    # Full R4-M2 strict metadata validation across BOTH METADATA & WHEEL and BOTH hooks
    meta_out = tmp_path / "meta_r4m2"
    dist_out = meta_out / "munbon_canal_flow-0.1.0.dist-info"
    dist_out.mkdir(parents=True)
    good_meta = (
        "Metadata-Version: 2.1\n"
        "Name: munbon-canal-flow\n"
        "Version: 0.1.0\n"
        "Requires-Dist: fastapi>=0.109.0,<1\n"
        "Requires-Dist: pydantic>=2.5.3,<3\n"
    )
    good_wheel = (
        "Wheel-Version: 1.0\n"
        "Generator: munbon-pep517-backend\n"
        "Root-Is-Purelib: true\n"
        "Tag: py3-none-any\n"
    )

    bad_metadata_cases = [
        ("leading_lf", "\n" + good_meta, good_wheel),
        ("ws_only_line_space", "Metadata-Version: 2.1\n   \nName: munbon-canal-flow\nVersion: 0.1.0\n", good_wheel),
        ("ws_only_line_tab", "Metadata-Version: 2.1\n\t\nName: munbon-canal-flow\nVersion: 0.1.0\n", good_wheel),
        ("space_before_colon", "Metadata-Version: 2.1\nName : munbon-canal-flow\nVersion: 0.1.0\n", good_wheel),
        ("tab_before_colon", "Metadata-Version: 2.1\nName\t: munbon-canal-flow\nVersion: 0.1.0\n", good_wheel),
        ("leading_ws_header", " Metadata-Version: 2.1\nName: munbon-canal-flow\nVersion: 0.1.0\n", good_wheel),
        ("invalid_field_char", "Metadata-Version: 2.1\nName: munbon-canal-flow\nBad Field: x\nVersion: 0.1.0\n", good_wheel),
        ("empty_field_name", "Metadata-Version: 2.1\n: val\nName: munbon-canal-flow\nVersion: 0.1.0\n", good_wheel),
        ("crlf_meta", good_meta.replace("\n", "\r\n"), good_wheel),
        ("dup_name_case", good_meta + "name: other\n", good_wheel),
        ("identity_in_body_only", "Metadata-Version: 2.1\n\nName: munbon-canal-flow\nVersion: 0.1.0\n", good_wheel),
        ("dep_mismatch", "Metadata-Version: 2.1\nName: munbon-canal-flow\nVersion: 0.1.0\nRequires-Dist: evil==1.0\n", good_wheel),
        ("wheel_leading_lf", good_meta, "\n" + good_wheel),
        ("wheel_space_before_colon", good_meta, "Wheel-Version : 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"),
        ("wheel_ws_only_line", good_meta, "Wheel-Version: 1.0\n \nRoot-Is-Purelib: true\nTag: py3-none-any\n"),
        ("wheel_dup_tag", good_meta, good_wheel + "tag: cp311-linux\n"),
        ("wheel_crlf", good_meta, good_wheel.replace("\n", "\r\n")),
        ("meta_extra_header", good_meta + "Home-Page: https://evil.example\n", good_wheel),
        ("meta_spoof_requires_python", good_meta + "Requires-Python: >=2.7\n", good_wheel),
        ("wheel_spoof_generator", good_meta, good_wheel.replace("munbon-pep517-backend", "evil")),
        ("wheel_body_tag", good_meta, good_wheel + "\nTag: cp311-linux\n"),
    ]

    for label, meta_txt, wheel_txt in bad_metadata_cases:
        (dist_out / "METADATA").write_bytes(meta_txt.encode("utf-8"))
        (dist_out / "WHEEL").write_bytes(wheel_txt.encode("utf-8"))
        for hook_name in ("build_wheel", "build_editable"):
            out_sub = tmp_path / f"r4m2_{label}_{hook_name}"
            with pytest.raises(ValueError, match=r".+"):
                getattr(backend, hook_name)(str(out_sub), metadata_directory=str(meta_out))

    # Bad UTF-8 rejected in both hooks
    (dist_out / "METADATA").write_bytes(b"\xff\xfe\x00")
    (dist_out / "WHEEL").write_bytes(good_wheel.encode("utf-8"))
    for hook_name in ("build_wheel", "build_editable"):
        with pytest.raises((ValueError, UnicodeDecodeError)):
            getattr(backend, hook_name)(
                str(tmp_path / f"bad_utf8_{hook_name}"), metadata_directory=str(meta_out)
            )

    # Shadowing top-level module stem (src/migrations.py) rejected
    shadow_mig = fake_pkg / "src" / "migrations.py"
    shadow_mig.write_text("X = 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="collides"):
        backend.build_wheel(str(tmp_path / "out_shadow_mig"))
    shadow_mig.unlink()

    # Valid repeated Requires-Dist preserved identically
    (dist_out / "METADATA").write_bytes(good_meta.encode("utf-8"))
    (dist_out / "WHEEL").write_bytes(good_wheel.encode("utf-8"))
    ok_out = tmp_path / "r4m2_ok"
    ok_out.mkdir()
    ok_whl = ok_out / backend.build_wheel(str(ok_out), metadata_directory=str(meta_out))
    with zipfile.ZipFile(ok_whl) as zf:
        assert zf.read("munbon_canal_flow-0.1.0.dist-info/METADATA") == good_meta.encode("utf-8")


def test_s1d02_regular_and_editable_parity_coexistence_and_descriptor_tamper(tmp_path: Path):
    assert (FLOW_ROOT / "pyproject.toml").is_file(), "missing flow pyproject.toml"
    reg_target = tmp_path / "site_reg"
    edit_target = tmp_path / "site_edit"
    staged_flow = tmp_path / "staged_flow"
    _stage_minimal_flow_tree(staged_flow)

    _install_offline(
        reg_target,
        (WPC_ROOT, False),
        (ROS_GIS_ROOT, False),
        (BFF_ROOT, False),
        (FLOW_ROOT, False),
        (SERVICE_ROOT, False),
    )
    _install_offline(
        edit_target,
        (WPC_ROOT, False),
        (ROS_GIS_ROOT, False),
        (BFF_ROOT, False),
        (staged_flow, True),
        (SERVICE_ROOT, False),
    )

    foreign_cwd = tmp_path / "foreign_cwd"
    foreign_cwd.mkdir()
    (foreign_cwd / ".env").write_text(
        f"POSTGRES_URL={_pg_url('bad', host='127.0.0.1:1')}\n"
        "GATES_API_ENABLED=true\n",
        encoding="utf-8",
    )

    probe = f"""
import json, sys
from pathlib import Path
sys.path.insert(0, {str(tmp_path / 'site_placeholder')!r})
import prometheus_client
import munbon_canal.ros_gis
import munbon_canal.bff
import munbon_canal.flow
import water_planning_core
import canal_control_api
from munbon_canal.flow import FlowRuntime, create_app
from munbon_canal.flow.core import resources, prediction_engine
from munbon_canal.flow.migrations import migrate

# Zero top-level pollution
for bad in {list(_TOP_LEVEL_COLLISIONS)!r}:
    assert bad not in sys.modules, f"top-level collision: {{bad}}"

# Zero Flow collectors registered on global REGISTRY at import time (H2)
metric_names = [m.name for m in prometheus_client.REGISTRY.collect()]
assert not any(n.startswith("flow_monitoring_") for n in metric_names), metric_names

# All 7 config JSONs, model release, descriptor, and migrations resolve from foreign cwd
for fname in {list(_ALLOWED_CONFIG_JSONS)!r}:
    p = resources.flow_config_path(fname)
    assert p.is_file(), f"missing {{fname}}"
rel_p = resources.default_model_release_path()
assert rel_p.is_file(), f"missing model release: {{rel_p}}"
desc_p = resources.default_prediction_engine_descriptor_path()
assert desc_p.is_file(), f"missing descriptor: {{desc_p}}"
assert migrate.discover_migration_ids() == [
    "0001_prediction_persistence",
    "0002_prediction_engine_identity_v2",
    "0003_demand_contract_tables",
]

# Verify live descriptor matches packaged descriptor identically
result = prediction_engine.verify_prediction_engine_descriptor(desc_p)
assert result.status == "ok", result
assert result.descriptor is not None
print(json.dumps({{
    "layout": resources.flow_layout_mode(),
    "build_digest": result.descriptor["build_digest"],
    "content_hash": result.descriptor["content_hash"],
}}))
"""
    results = {}
    for label, target in (("reg", reg_target), ("edit", edit_target)):
        code = probe.replace(str(tmp_path / "site_placeholder"), str(target))
        proc = subprocess.run(
            [sys.executable, "-I", "-c", code],
            cwd=foreign_cwd,
            env={"PATH": os.environ.get("PATH", "")},
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"{label} failed:\n{proc.stdout}\n{proc.stderr}"
        results[label] = json.loads(proc.stdout.strip())

    assert results["reg"]["layout"] == "wheel"
    assert results["edit"]["layout"] == "editable"
    assert results["reg"]["build_digest"] == results["edit"]["build_digest"]
    assert results["reg"]["content_hash"] == results["edit"]["content_hash"]

    committed = json.loads(
        (FLOW_ROOT / "data" / "prediction-engine" / "prediction-engine-v1.json").read_text(
            encoding="utf-8"
        )
    )
    assert results["reg"]["build_digest"] == committed["build_digest"]
    assert results["reg"]["content_hash"] == committed["content_hash"]

    # Tamper 1 byte in EACH of the 12 physical manifest inputs in disposable editable copy
    for rel in _MANIFEST_12:
        target_file = staged_flow / rel
        orig_bytes = target_file.read_bytes()
        try:
            target_file.write_bytes(orig_bytes + b"\n")
            tamper_code = f"""
import sys
sys.path.insert(0, {str(edit_target)!r})
from munbon_canal.flow.core import resources, prediction_engine
res = prediction_engine.verify_prediction_engine_descriptor(
    resources.default_prediction_engine_descriptor_path()
)
assert res.status == "drifted", res
assert res.descriptor is None, res
"""
            proc = subprocess.run(
                [sys.executable, "-I", "-c", tamper_code],
                cwd=foreign_cwd,
                env={"PATH": os.environ.get("PATH", "")},
                capture_output=True,
                text=True,
                check=False,
            )
            assert proc.returncode == 0, f"tamper {rel} failed:\n{proc.stdout}\n{proc.stderr}"
        finally:
            target_file.write_bytes(orig_bytes)


def test_s1d03_monolith_to_flow_config_hermetic_and_all_profiles(tmp_path: Path, monkeypatch):
    from munbon_canal.flow import create_app
    from munbon_canal.flow.config.settings import Settings as FlowSettings

    # Poison ambient env vars + decoy .env in cwd (C1)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        "GATES_API_ENABLED=true\n"
        "API_PREFIX=/evil\n"
        "PREDICTION_IDENTITY_ROLLOUT_MODE=require-v2\n"
        "RUN_STARTUP_DDL=true\n"
        "HYDRAULIC_COMMANDABILITY_APPROVAL_PATH=/tmp/evil.json\n",
        encoding="utf-8",
    )
    poison = {
        "GATES_API_ENABLED": "true",
        "API_PREFIX": "/poison",
        "PREDICTION_IDENTITY_ROLLOUT_MODE": "require-v2",
        "PREDICTION_ENGINE_DESCRIPTOR_PATH": "/tmp/poison-desc.json",
        "HYDRAULIC_MODEL_RELEASE_PATH": "/tmp/poison-rel.json",
        "HYDRAULIC_COMMANDABILITY_APPROVAL_PATH": "/tmp/poison-approval.json",
        "RUN_STARTUP_DDL": "true",
        "PG_POOL_MIN": "9",
        "PG_POOL_MAX": "99",
        "TS_POOL_MIN": "9",
        "TS_POOL_MAX": "99",
        "REDIS_URL": "redis://127.0.0.1:6379/0",
    }
    for k, v in poison.items():
        monkeypatch.setenv(k, v)

    expected_profiles = [
        ("gce-4gb", False, 4, 3),
        ("gce-4gb", True, 4, 3),
        ("gce-8gb", False, 7, 6),
        ("gce-8gb", True, 6, 6),
    ]
    for profile, daily_enabled, exp_pg, exp_ts in expected_profiles:
        env = _valid_env(pool_profile=profile, daily_enabled=daily_enabled)
        mono = CanalMonolithSettings.from_env(env)
        flow_cfg = mono.to_flow_config()
        assert len(flow_cfg) == 12
        settings = FlowSettings.from_monolith_config(flow_cfg)
        assert settings.pg_pool_min == 1
        assert settings.pg_pool_max == exp_pg
        assert settings.ts_pool_min == 1
        assert settings.ts_pool_max == exp_ts
        assert settings.run_startup_ddl is False
        assert settings.strict_timescale is True
        assert settings.gates_api_enabled is False
        assert settings.commandability_approval_path is None
        assert settings.api_prefix == "/api/v1"
        assert settings.prediction_identity_rollout_mode == "accept-v1-write-v2"
        assert settings.redis_url.endswith("/3")
        assert settings.hydraulic_model_release_path is not None
        assert settings.hydraulic_model_release_path.endswith("engineering-prior-v5-v1.json")

        # Secret canary must not appear in repr/str
        tok = flow_cfg["flow_monitoring_internal_auth"].get_secret_value()
        assert tok not in repr(settings)
        assert tok not in str(settings)
        assert "test-pass" not in repr(settings)
        assert "test-pass" not in str(settings)

        app = create_app(settings)
        assert app.state.isolated_runtime is True

    # Negative validation checks: extra key, wrong Redis DB, bool-as-int, secret leak
    base_cfg = CanalMonolithSettings.from_env(_valid_env()).to_flow_config()
    with pytest.raises(ValueError):
        FlowSettings.from_monolith_config({**base_cfg, "unexpected_key": "x"})
    with pytest.raises(ValueError):
        FlowSettings.from_monolith_config(
            {**base_cfg, "redis_url": "redis://127.0.0.1:6379/4"}
        )
    with pytest.raises(ValueError):
        FlowSettings.from_monolith_config({**base_cfg, "pg_pool_max": True})
    secret_canary = "SUPER-SECRET-TOKEN-CANARY-999"
    with pytest.raises(ValueError) as exc_info:
        FlowSettings.from_monolith_config(
            {
                **base_cfg,
                "postgres_url": _pg_url("db", host="10.1.2.3:5432", pw=secret_canary),
                "pg_pool_max": 0,
            }
        )
    assert secret_canary not in str(exc_info.value)
