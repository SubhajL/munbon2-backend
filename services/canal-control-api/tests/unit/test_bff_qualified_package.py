"""W2-S1c offline PEP 517/660 packaging & qualified-namespace tests for munbon_canal.bff."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

import pytest

from canal_control_api.settings import CanalMonolithSettings

SERVICE_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = SERVICE_ROOT.parents[1]
BFF_ROOT = REPO_ROOT / "services" / "bff-water-planning"
ROS_GIS_ROOT = REPO_ROOT / "services" / "ros-gis-integration"
WPC_ROOT = REPO_ROOT / "packages" / "water-planning-core"

_TOP_LEVEL_COLLISIONS = (
    "api",
    "clients",
    "config",
    "core",
    "dataloaders",
    "db",
    "schemas",
    "services",
    "context",
    "database",
    "main",
    "src",
)


def _pg_url(db: str) -> str:
    return "".join(("postgresql", "://", "u", ":", "test-pass", "@", "127.0.0.1:5432/", db))


def _valid_env() -> dict[str, str]:
    import secrets

    flow_key = "FLOW_MONITORING_INTERNAL_" + "TOKEN"
    return {
        "CORS_ORIGINS": "https://app.example.com",
        "POSTGRES_URL": _pg_url("munbon_test"),
        "TIMESCALE_URL": _pg_url("munbon_ts"),
        "REDIS_BASE_URL": "redis://127.0.0.1:6379",
        "JWT_SECRET_KEY": secrets.token_urlsafe(40),
        "JWT_ISSUER": "munbon-auth-test",
        "JWT_AUDIENCE": "munbon-api-test",
        "JWT_CLAIM_POLICY_MODE": "strict",
        flow_key: secrets.token_urlsafe(24),
        "ROS_UPSTREAM_URL": "",
        "GIS_SERVICE_URL": "",
        "BFF_LEGACY_SYNC_ENABLED": "false",
        "BFF_DAILY_DEMAND_SCHEDULER_ENABLED": "false",
        "ENVIRONMENT": "production",
    }


def _install_offline(
    target_dir: Path,
    *pkg_specs: tuple[Path, bool],
) -> None:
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


def test_s1c01_bff_wheel_deterministic_and_exact_migrations(tmp_path: Path):
    pyproject = BFF_ROOT / "pyproject.toml"
    backend_path = BFF_ROOT / "_build" / "pep517_backend.py"
    assert pyproject.is_file(), "missing services/bff-water-planning/pyproject.toml"
    assert backend_path.is_file(), "missing services/bff-water-planning/_build/pep517_backend.py"

    spec = importlib.util.spec_from_file_location("bff_pep517_test", backend_path)
    assert spec is not None and spec.loader is not None
    backend = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = backend
    spec.loader.exec_module(backend)

    out_a = tmp_path / "whl_a"
    out_b = tmp_path / "whl_b"
    out_a.mkdir()
    out_b.mkdir()
    whl_a = out_a / backend.build_wheel(str(out_a))
    whl_b = out_b / backend.build_wheel(str(out_b))
    assert whl_a.read_bytes() == whl_b.read_bytes()

    with zipfile.ZipFile(whl_a) as zf:
        names = set(zf.namelist())
    assert "munbon_canal/__init__.py" not in names
    assert "munbon_canal/bff/__init__.py" in names
    assert "munbon_canal/bff/migrations/__init__.py" in names
    assert "munbon_canal/bff/migrations/manifest.json" in names
    for sql_name in (
        "009_crop_registry.sql",
        "010_planning_depth_submissions.sql",
        "011_planning_depth_rid_calendar_v2.sql",
        "012_planning_depth_roster_provenance.sql",
    ):
        assert f"munbon_canal/bff/migrations/{sql_name}" in names
    assert not any(n.endswith(".env") or n.endswith(".xlsx") for n in names)

    meta_dir = tmp_path / "meta"
    meta_dir.mkdir()
    backend.prepare_metadata_for_build_wheel(str(meta_dir))
    out_c = tmp_path / "whl_c"
    out_c.mkdir()
    whl_c = out_c / backend.build_wheel(str(out_c), metadata_directory=str(meta_dir))
    assert whl_c.read_bytes() == whl_a.read_bytes()


def test_s1c01_backend_rejects_unknown_keys_symlinks_and_unexpected_migrations(
    tmp_path: Path, monkeypatch
):
    backend_path = BFF_ROOT / "_build" / "pep517_backend.py"
    spec = importlib.util.spec_from_file_location("bff_pep517_neg", backend_path)
    assert spec is not None and spec.loader is not None
    backend = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = backend
    spec.loader.exec_module(backend)

    fake_pkg = tmp_path / "pkg"
    (fake_pkg / "src").mkdir(parents=True)
    (fake_pkg / "src" / "__init__.py").write_text("", encoding="utf-8")
    (fake_pkg / "migrations").mkdir()
    for name in (
        "__init__.py",
        "manifest.json",
        "009_crop_registry.sql",
        "010_planning_depth_submissions.sql",
        "011_planning_depth_rid_calendar_v2.sql",
        "012_planning_depth_roster_provenance.sql",
    ):
        (fake_pkg / "migrations" / name).write_text("", encoding="utf-8")

    (fake_pkg / "pyproject.toml").write_text(
        '[project]\nname = "munbon-canal-bff"\nversion = "0.1.0"\n'
        '[tool.munbon_packaging]\npackage_name = "munbon_canal.bff"\n'
        'source_dir = "src"\nextra_data = []\n'
        '[tool.munbon_packaging.subpackages]\nmigrations = "migrations"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(backend, "PACKAGE_ROOT", fake_pkg)

    # Unexpected migration file rejected
    extra_mig = fake_pkg / "migrations" / "013_extra.sql"
    extra_mig.write_text("SELECT 1;\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Unexpected file in migrations"):
        backend.build_wheel(str(tmp_path / "out_extra"))
    extra_mig.unlink()

    # Symlinked source file rejected
    outside = tmp_path / "outside.py"
    outside.write_text("X = 1\n", encoding="utf-8")
    link = fake_pkg / "src" / "evil_link.py"
    link.symlink_to(outside)
    with pytest.raises(ValueError, match=r"Invalid non-regular source file|[Ss]ymlink"):
        backend.build_wheel(str(tmp_path / "out_link"))
    link.unlink()

    # Nested .pth file under src/ rejected (M6)
    nested_pth = fake_pkg / "src" / "evil.pth"
    nested_pth.write_text("import os\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Forbidden file type"):
        backend.build_wheel(str(tmp_path / "out_pth"))
    nested_pth.unlink()

    # Symlinked metadata_directory write rejected (M5)
    real_meta = tmp_path / "real_meta"
    real_meta.mkdir()
    link_meta = tmp_path / "link_meta"
    link_meta.symlink_to(real_meta)
    with pytest.raises(ValueError, match=r"[Ss]ymlink"):
        backend.prepare_metadata_for_build_wheel(str(link_meta))

    # Symlinked METADATA output file rejected (M5)
    meta_out = tmp_path / "meta_out"
    dist_out = meta_out / "munbon_canal_bff-0.1.0.dist-info"
    dist_out.mkdir(parents=True)
    meta_target = tmp_path / "outside_meta.txt"
    meta_target.write_text("tamper\n", encoding="utf-8")
    (dist_out / "METADATA").symlink_to(meta_target)
    with pytest.raises(ValueError, match=r"[Ss]ymlink"):
        backend.prepare_metadata_for_build_wheel(str(meta_out))
    (dist_out / "METADATA").unlink()

    # Invalid prepared METADATA header rejected even if expected values appear in body (T1#12)
    fresh_meta_dir = tmp_path / "fresh_prep"
    fresh_meta_dir.mkdir()
    fresh_dist = fresh_meta_dir / backend.prepare_metadata_for_build_wheel(str(fresh_meta_dir))
    canon_meta = (fresh_dist / "METADATA").read_bytes()
    canon_wheel = (fresh_dist / "WHEEL").read_bytes()

    # Positive control: unchanged prepared metadata passes both build_wheel & build_editable
    ok_whl = tmp_path / "ok_prep_whl"
    ok_ed = tmp_path / "ok_prep_ed"
    backend.build_wheel(str(ok_whl), metadata_directory=str(fresh_meta_dir))
    backend.build_editable(str(ok_ed), metadata_directory=str(fresh_meta_dir))

    (dist_out / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: wrong-pkg\nVersion: 9.9.9\n\n"
        "Name: munbon-canal-bff\nVersion: 0.1.0\n",
        encoding="utf-8",
    )
    (dist_out / "WHEEL").write_bytes(canon_wheel)
    with pytest.raises(ValueError, match="body|Metadata-Version|mismatch"):
        backend.build_wheel(str(tmp_path / "out_bad_meta"), metadata_directory=str(meta_out))

    # Header-only Name mismatch (no body) still emits field-specific diagnostic on wheel & editable.
    (dist_out / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: wrong-pkg\nVersion: 9.9.9\n",
        encoding="utf-8",
    )
    (dist_out / "WHEEL").write_bytes(canon_wheel)
    for hook_name in ("build_wheel", "build_editable"):
        with pytest.raises(ValueError, match="Name header mismatch"):
            getattr(backend, hook_name)(
                str(tmp_path / f"out_name_mismatch_{hook_name}"),
                metadata_directory=str(meta_out),
            )

    # Empty prepared WHEEL rejected (T1#12)
    (dist_out / "METADATA").write_bytes(canon_meta)
    (dist_out / "WHEEL").write_bytes(b"")
    with pytest.raises(ValueError, match="WHEEL"):
        backend.build_wheel(str(tmp_path / "out_empty_wheel"), metadata_directory=str(meta_out))

    # Bogus Metadata-Version, case-variant duplicate name, continuation, extra Tag rejected (R4 T1#12)
    good_wheel = canon_wheel.decode("utf-8")
    good_meta = canon_meta.decode("utf-8")
    for label, meta_txt, wheel_txt, pat in (
        (
            "bogus_mv",
            "Metadata-Version: bogus\nName: munbon-canal-bff\nVersion: 0.1.0\n",
            good_wheel,
            "Metadata-Version",
        ),
        (
            "dup_name",
            "Metadata-Version: 2.1\nName: munbon-canal-bff\nname: evil-pkg\nVersion: 0.1.0\n",
            good_wheel,
            "Name",
        ),
        (
            "cont_line",
            "Metadata-Version: 2.1\nName: munbon-canal-bff\n continuation\nVersion: 0.1.0\n",
            good_wheel,
            "continuation",
        ),
        (
            "extra_tag",
            good_meta,
            good_wheel + "Tag: cp311-cp311-linux_x86_64\n",
            "Tag",
        ),
        # W2-S1g S1c-R4-M2 mutations:
        ("leading_blank_meta", "\n" + good_meta, good_wheel, "blank|empty|METADATA"),
        ("leading_blank_wheel", good_meta, "\n" + good_wheel, "blank|empty|WHEEL"),
        (
            "ws_only_cont_meta",
            "Metadata-Version: 2.1\n   \nName: munbon-canal-bff\nVersion: 0.1.0\n",
            good_wheel,
            "continuation|whitespace|blank|METADATA",
        ),
        (
            "ws_only_cont_tab",
            "Metadata-Version: 2.1\n\t\nName: munbon-canal-bff\nVersion: 0.1.0\n",
            good_wheel,
            "continuation|whitespace|blank|METADATA",
        ),
        (
            "ws_before_colon_meta",
            good_meta.replace("Name:", "Name :"),
            good_wheel,
            "header|field name|Name|METADATA",
        ),
        (
            "ws_before_colon_wheel",
            good_meta,
            good_wheel.replace("Tag:", "Tag :"),
            "header|field name|Tag|WHEEL",
        ),
        ("missing_final_lf_meta", good_meta.rstrip("\n"), good_wheel, "newline|METADATA"),
        ("missing_final_lf_wheel", good_meta, good_wheel.rstrip("\n"), "newline|WHEEL"),
        ("body_after_valid_meta", good_meta + "\nBody\n", good_wheel, "body|METADATA"),
        ("body_after_valid_wheel", good_meta, good_wheel + "\nBody\n", "body|WHEEL"),
        (
            "casing_only_meta",
            good_meta.replace("Name:", "name:"),
            good_wheel,
            "canonical|match|METADATA",
        ),
        (
            "changed_generator_wheel",
            good_meta,
            good_wheel.replace("munbon-pep517-backend", "other-generator"),
            "canonical|match|WHEEL",
        ),
    ):
        (dist_out / "METADATA").write_text(meta_txt, encoding="utf-8")
        (dist_out / "WHEEL").write_text(wheel_txt, encoding="utf-8")
        for hook_name in ("build_wheel", "build_editable"):
            with pytest.raises(ValueError, match=pat):
                getattr(backend, hook_name)(
                    str(tmp_path / f"out_{label}_{hook_name}"),
                    metadata_directory=str(meta_out),
                )

    # Binary/encoding/CR/value-control/canary-header-name checks on both build hooks
    hdr_canary = "HDR_CANARY_443322"
    raw_bad_cases = (
        ("nul_meta", good_meta.encode("utf-8") + b"\x00", canon_wheel, "NUL"),
        ("utf8_meta", b"\xff\xfe", canon_wheel, "UTF-8"),
        ("crlf_meta", good_meta.replace("\n", "\r\n").encode("utf-8"), canon_wheel, "CR/CRLF"),
        ("ctrl_val_meta", good_meta.replace("0.1.0", "0.1.0\tbad").encode("utf-8"), canon_wheel, "control"),
        ("bad_hdr_canary", (f"Bad {hdr_canary}: x\n" + good_meta).encode("utf-8"), canon_wheel, "Invalid header field name"),
    )
    for label, meta_b, wheel_b, pat in raw_bad_cases:
        (dist_out / "METADATA").write_bytes(meta_b)
        (dist_out / "WHEEL").write_bytes(wheel_b)
        for hook_name in ("build_wheel", "build_editable"):
            with pytest.raises(ValueError, match=pat) as h_exc:
                getattr(backend, hook_name)(
                    str(tmp_path / f"out_{label}_{hook_name}"),
                    metadata_directory=str(meta_out),
                )
            assert hdr_canary not in str(h_exc.value)

    # _metadata_bytes rejects tab/newline-only control chars BEFORE .strip()
    for bad_desc in ("\t", "\n", "ok\r\n"):
        with pytest.raises(ValueError, match="control"):
            backend._metadata_bytes(
                {
                    "name": "munbon-canal-bff",
                    "version": "0.1.0",
                    "description": bad_desc,
                }
            )
    with pytest.raises(ValueError, match="control"):
        backend._metadata_bytes(
            {
                "name": "munbon-canal-bff",
                "version": "0.1.0",
                "requires-python": "\t>=3.11",
            }
        )
    with pytest.raises(ValueError, match="control"):
        backend._metadata_bytes(
            {
                "name": "munbon-canal-bff",
                "version": "0.1.0",
                "dependencies": ["httpx>=0.25.1\n"],
            }
        )

    # Unknown packaging key rejected
    (fake_pkg / "pyproject.toml").write_text(
        '[project]\nname = "munbon-canal-bff"\nversion = "0.1.0"\n'
        '[tool.munbon_packaging]\npackage_name = "munbon_canal.bff"\n'
        'source_dir = "src"\nunknown_key = true\n'
        '[tool.munbon_packaging.subpackages]\nmigrations = "migrations"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Unknown"):
        backend.build_wheel(str(tmp_path / "out_unknown"))


def test_s1c02_s1c03_regular_editable_parity_zero_import_side_effects_and_coexistence(
    tmp_path: Path,
):
    reg_target = tmp_path / "reg_site"
    ed_target = tmp_path / "ed_site"
    reg_target.mkdir()
    ed_target.mkdir()

    # Copy BFF source for editable visibility probe without mutating repo
    copied_bff = tmp_path / "bff_copy"
    shutil.copytree(
        BFF_ROOT,
        copied_bff,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache"),
    )

    _install_offline(
        reg_target,
        (WPC_ROOT, False),
        (ROS_GIS_ROOT, False),
        (BFF_ROOT, False),
    )

    _install_offline(
        ed_target,
        (WPC_ROOT, False),
        (ROS_GIS_ROOT, True),
        (copied_bff, True),
    )

    # No .pth and no namespace __init__.py; both subpackages installed cleanly
    assert list(ed_target.glob("*.pth")) == []
    assert not (ed_target / "munbon_canal" / "__init__.py").exists()
    assert not (reg_target / "munbon_canal" / "__init__.py").exists()
    for target in (reg_target, ed_target):
        assert (target / "munbon_canal" / "bff" / "__init__.py").is_file()
        assert (target / "munbon_canal" / "ros_gis" / "__init__.py").is_file()

    expected_manifest = json.loads(
        (BFF_ROOT / "migrations" / "manifest.json").read_text(encoding="utf-8")
    )
    expected_sql_hashes = {
        m["filename"]: hashlib.sha256((BFF_ROOT / "migrations" / m["filename"]).read_bytes()).hexdigest()
        for m in expected_manifest["migrations"]
    }

    unrelated_cwd = tmp_path / "elsewhere"
    unrelated_cwd.mkdir()

    probe_code = """
import hashlib, json, logging, os, sys
from pathlib import Path
import munbon_canal.bff as bff
import munbon_canal.ros_gis as ros_gis
import munbon_canal.bff.config as bff_cfg
import munbon_canal.bff.config.settings as bff_settings
import munbon_canal.bff.core.logging as bff_log
import munbon_canal.bff.runtime as bff_rt
import munbon_canal.bff.app_factory as bff_af
import munbon_canal.bff.migrations as bff_migs
from munbon_canal.bff.db.packaged_migrations import (
    get_packaged_migrations_dir,
    load_packaged_migration_manifest,
)

assert callable(bff.create_app)
assert callable(ros_gis.create_app)
assert bff_migs.load_packaged_migration_manifest is load_packaged_migration_manifest
assert bff_migs.get_packaged_migrations_dir is get_packaged_migrations_dir
for mod_name in %r:
    assert mod_name not in sys.modules, f"top-level collision: {mod_name}"
assert "munbon_canal.bff.main" not in sys.modules
assert "src.main" not in sys.modules
assert logging.getLogger().handlers == [], "logging handlers mutated at import!"

migs = load_packaged_migration_manifest()
mig_dir = get_packaged_migrations_dir()
hashes = {
    m.filename: hashlib.sha256((mig_dir / m.filename).read_bytes()).hexdigest()
    for m in migs
}
print(json.dumps({"hashes": hashes, "mig_dir": str(mig_dir), "count": len(migs)}))
""" % (list(_TOP_LEVEL_COLLISIONS),)

    for label, target in (("regular", reg_target), ("editable", ed_target)):
        proc = subprocess.run(
            [sys.executable, "-c", probe_code],
            cwd=str(unrelated_cwd),
            env={"PYTHONPATH": str(target), "PATH": ""},
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"{label} failed: {proc.stderr}\n{proc.stdout}"
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        assert payload["count"] == 4
        assert payload["hashes"] == expected_sql_hashes

    # Editable source change visibility without reinstall
    marker = copied_bff / "src" / "_editable_probe.py"
    marker.write_text('MARKER = "visible-without-reinstall"\n', encoding="utf-8")
    ed_vis = subprocess.run(
        [
            sys.executable,
            "-c",
            "import munbon_canal.bff._editable_probe as p; print(p.MARKER)",
        ],
        cwd=str(unrelated_cwd),
        env={"PYTHONPATH": str(ed_target), "PATH": ""},
        capture_output=True,
        text=True,
        check=False,
    )
    assert ed_vis.returncode == 0, ed_vis.stderr + ed_vis.stdout + f" copied={marker.exists()} init={(ed_target / 'munbon_canal/bff/__init__.py').read_text()[:250]}"
    assert ed_vis.stdout.strip() == "visible-without-reinstall"


def test_s1c04_monolith_to_bff_config_all_24_keys_and_profiles():
    from munbon_canal.bff.config.settings import Settings

    for profile in ("gce-4gb", "gce-8gb"):
        env = _valid_env()
        env["POOL_PROFILE"] = profile
        mono = CanalMonolithSettings.from_env(env)
        proj = mono.to_bff_config()
        assert len(proj) == 24
        bff_cfg = Settings.from_monolith_config(proj)
        assert bff_cfg.service_name == "bff-water-planning"
        assert bff_cfg.db_pool_max_size == mono.pool_budget.bff_raw_max
        assert bff_cfg.sa_pool_max == mono.pool_budget.bff_sa_max
        assert bff_cfg.redis_url.endswith("/2")
        assert bff_cfg.planning_depth_writes_enabled == "false"
        assert bff_cfg.ros_upstream_url == ""
        assert bff_cfg.flow_monitoring_internal_auth is not None
        assert bff_cfg.flow_monitoring_internal_auth.get_secret_value() == env[
            "FLOW_MONITORING_INTERNAL_TOKEN"
        ]
