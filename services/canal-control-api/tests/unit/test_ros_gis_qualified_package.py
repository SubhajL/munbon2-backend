"""W2-S1b offline PEP 517/660 packaging & qualified-namespace tests for munbon_canal.ros_gis."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

from fastapi.testclient import TestClient
import httpx
import pytest

from canal_control_api.settings import CanalMonolithSettings

SERVICE_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = SERVICE_ROOT.parents[1]
ROS_GIS_ROOT = REPO_ROOT / "services" / "ros-gis-integration"
WPC_ROOT = REPO_ROOT / "packages" / "water-planning-core"

_TOP_LEVEL_COLLISIONS = (
    "api",
    "clients",
    "config",
    "core",
    "db",
    "schemas",
    "services",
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
        "ROS_LEGACY_SYNC_ENABLED": "false",
        "DAILY_REQUIREMENT_ENABLED": "false",
        "ENVIRONMENT": "production",
    }


def _install_offline(target_dir: Path, pkg_path: Path, *, editable: bool = False) -> None:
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
        "--target",
        str(target_dir),
    ]
    if editable:
        cmd.extend(["-e", str(pkg_path)])
    else:
        cmd.append(str(pkg_path))
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr + proc.stdout


def test_t12_ros_gis_wheel_is_deterministic_and_free_of_namespace_init(tmp_path: Path):
    pyproject = ROS_GIS_ROOT / "pyproject.toml"
    backend_path = ROS_GIS_ROOT / "_build" / "pep517_backend.py"
    assert pyproject.is_file(), "missing services/ros-gis-integration/pyproject.toml"
    assert backend_path.is_file(), "missing services/ros-gis-integration/_build/pep517_backend.py"

    spec = importlib.util.spec_from_file_location("ros_gis_pep517_test", backend_path)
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
    assert "munbon_canal/ros_gis/__init__.py" in names
    assert "munbon_canal/ros_gis/data/requirement_sources.json" in names
    assert "munbon_canal/ros_gis/migrations/migrate.py" in names
    assert "munbon_canal/ros_gis/migrations/0001_dataset_version_parent.up.sql" in names
    assert "munbon_canal/ros_gis/migrations/0004_dataset_version_identity_immutable.down.sql" in names
    assert not any(n.endswith(".env") or n.endswith(".xlsx") for n in names)

    # Prepared-metadata equivalence
    meta_dir = tmp_path / "meta"
    meta_dir.mkdir()
    backend.prepare_metadata_for_build_wheel(str(meta_dir))
    out_c = tmp_path / "whl_c"
    out_c.mkdir()
    whl_c = out_c / backend.build_wheel(str(out_c), metadata_directory=str(meta_dir))
    assert whl_c.read_bytes() == whl_a.read_bytes()


def test_t12_backend_rejects_unknown_keys_symlinks_and_unexpected_migrations(
    tmp_path: Path, monkeypatch
):
    backend_path = ROS_GIS_ROOT / "_build" / "pep517_backend.py"
    spec = importlib.util.spec_from_file_location("ros_gis_pep517_neg", backend_path)
    assert spec is not None and spec.loader is not None
    backend = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = backend
    spec.loader.exec_module(backend)

    fake_pkg = tmp_path / "pkg"
    (fake_pkg / "src" / "sub").mkdir(parents=True)
    (fake_pkg / "src" / "__init__.py").write_text("", encoding="utf-8")
    (fake_pkg / "migrations").mkdir()
    (fake_pkg / "data").mkdir()
    (fake_pkg / "data" / "requirement_sources.json").write_text("{}", encoding="utf-8")
    for fname in sorted(backend._ALLOWED_MIGRATION_FILES):
        (fake_pkg / "migrations" / fname).write_text("", encoding="utf-8")
    monkeypatch.setattr(backend, "PACKAGE_ROOT", fake_pkg)

    # Unknown [tool.munbon_packaging] key rejected
    (fake_pkg / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n'
        '[tool.munbon_packaging]\npackage_name = "munbon_canal.ros_gis"\n'
        'bogus_key = true\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Unknown"):
        backend._collect_package_files()

    # Valid config, then unexpected migration file rejected
    (fake_pkg / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n'
        '[tool.munbon_packaging]\npackage_name = "munbon_canal.ros_gis"\n'
        'source_dir = "src"\nextra_data = ["data/requirement_sources.json"]\n'
        '[tool.munbon_packaging.subpackages]\nmigrations = "migrations"\n',
        encoding="utf-8",
    )
    extra_sql = fake_pkg / "migrations" / "9999_rogue.up.sql"
    extra_sql.write_text("SELECT 1;", encoding="utf-8")
    with pytest.raises(ValueError, match="Unexpected file"):
        backend._collect_package_files()
    extra_sql.unlink()

    # Nested symlink rejected
    outside = tmp_path / "outside.py"
    outside.write_text("X = 1\n", encoding="utf-8")
    sym = fake_pkg / "src" / "sub" / "link.py"
    sym.symlink_to(outside)
    with pytest.raises(ValueError, match="non-regular|symlink|Symlink"):
        backend._collect_package_files()
    sym.unlink()

    # .env.local forbidden
    env_local = fake_pkg / "src" / ".env.local"
    env_local.write_text("FOO=bar\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Forbidden file type"):
        backend._collect_package_files()
    env_local.unlink()

    # src/migrations shadow rejected by final inventory check
    shadow_dir = fake_pkg / "src" / "migrations"
    shadow_dir.mkdir()
    (shadow_dir / "9999_shadow.up.sql").write_text("SELECT 1;", encoding="utf-8")
    with pytest.raises(ValueError, match="migrations inventory|collision"):
        backend._collect_package_files()
    shutil.rmtree(shadow_dir)

    # Omitted migrations subpackage mapping rejected
    (fake_pkg / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n'
        '[tool.munbon_packaging]\npackage_name = "munbon_canal.ros_gis"\n'
        'source_dir = "src"\nextra_data = ["data/requirement_sources.json"]\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="subpackages must equal"):
        backend._collect_package_files()

    # M4: alternate package_name, alternate source_dir, and extra subpackage rejected
    for label, toml_text, match_re in (
        (
            "alt_pkg",
            '[project]\nname = "demo"\nversion = "0.1.0"\n'
            '[tool.munbon_packaging]\npackage_name = "munbon_canal.other"\n'
            'source_dir = "src"\nextra_data = ["data/requirement_sources.json"]\n'
            '[tool.munbon_packaging.subpackages]\nmigrations = "migrations"\n',
            "package_name must equal",
        ),
        (
            "alt_src",
            '[project]\nname = "demo"\nversion = "0.1.0"\n'
            '[tool.munbon_packaging]\npackage_name = "munbon_canal.ros_gis"\n'
            'source_dir = "src/sub"\nextra_data = ["data/requirement_sources.json"]\n'
            '[tool.munbon_packaging.subpackages]\nmigrations = "migrations"\n',
            "source_dir must equal",
        ),
        (
            "extra_subpkg",
            '[project]\nname = "demo"\nversion = "0.1.0"\n'
            '[tool.munbon_packaging]\npackage_name = "munbon_canal.ros_gis"\n'
            'source_dir = "src"\nextra_data = ["data/requirement_sources.json"]\n'
            '[tool.munbon_packaging.subpackages]\nmigrations = "migrations"\nother = "migrations"\n',
            "subpackages must equal",
        ),
    ):
        (fake_pkg / "pyproject.toml").write_text(toml_text, encoding="utf-8")
        with pytest.raises(ValueError, match=match_re):
            backend.build_wheel(str(tmp_path / f"out_w_{label}"))
        with pytest.raises(ValueError, match=match_re):
            backend.build_editable(str(tmp_path / f"out_e_{label}"))


@pytest.mark.parametrize("editable", [False, True])
def test_t13_isolated_import_exports_resources_and_zero_collisions(
    tmp_path: Path, editable: bool
):
    target = tmp_path / ("site_editable" if editable else "site_wheel")
    target.mkdir()
    foreign_cwd = tmp_path / "foreign_cwd"
    (foreign_cwd / "data").mkdir(parents=True)
    (foreign_cwd / "data" / "requirement_sources.json").write_text(
        '{"decoy": true}', encoding="utf-8"
    )

    _install_offline(target, WPC_ROOT, editable=False)
    _install_offline(target, ROS_GIS_ROOT, editable=editable)

    if editable:
        pth_files = list(target.glob("*ros_gis*.pth"))
        assert pth_files == [], f"editable install must not emit .pth exposing src/: {pth_files}"

    code = (
        "import logging, sys\n"
        f"sys.path.insert(0, {str(target)!r})\n"
        "from munbon_canal.ros_gis import create_app, RosGisRuntime, RosGisHttpClients\n"
        "import munbon_canal.ros_gis.app_factory as af\n"
        "import munbon_canal.ros_gis.migrations.migrate as mig\n"
        "from munbon_canal.ros_gis.services.requirement_source_loader import "
        "load_requirement_source_manifest\n"
        "assert create_app is af.create_app\n"
        "assert RosGisRuntime is af.RosGisRuntime\n"
        "assert RosGisHttpClients is af.RosGisHttpClients\n"
        "assert logging.getLogger().handlers == []\n"
        f"collisions = set({list(_TOP_LEVEL_COLLISIONS)!r}) & set(sys.modules)\n"
        "assert not collisions, f'top-level collisions: {collisions}'\n"
        "m = load_requirement_source_manifest()\n"
        "assert m['project_key'] == 'mun-bon' and len(m['crosswalk']) == 41\n"
        "inv = mig.verify_migrations_inventory()\n"
        "assert list(inv.keys()) == list(mig.EXPECTED_MIGRATION_IDS)\n"
        f"if {editable!r}:\n"
        f"    assert af.__file__.startswith({str(ROS_GIS_ROOT / 'src')!r}), af.__file__\n"
        "print('OK')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-c", code],
        cwd=foreign_cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert proc.stdout.strip() == "OK"


def test_t14_monolith_settings_to_ros_gis_app_on_strawberry_0322(tmp_path: Path):
    target = tmp_path / "site_host"
    target.mkdir()
    _install_offline(target, ROS_GIS_ROOT, editable=False)
    sys.path.insert(0, str(target))
    try:
        from munbon_canal.ros_gis import RosGisHttpClients, create_app
        from munbon_canal.ros_gis.config.settings import Settings

        from importlib.metadata import version as _pkg_version
        assert _pkg_version("strawberry-graphql").startswith("0.322.")
        monolith = CanalMonolithSettings.from_env(_valid_env())
        ros_cfg = Settings.from_monolith_config(monolith.to_ros_gis_config())
        assert ros_cfg.ros_service_url == ""
        assert ros_cfg.effective_enable_dev_ddl is False

        sched_client = httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(
                    200,
                    json={"subject": "op-1", "effective_roles": ["field_team", "operator"]},
                )
            )
        )
        app = create_app(ros_cfg, http_clients=RosGisHttpClients(scheduler=sched_client))
        try:
            client = TestClient(app)
            assert client.get("/health").status_code == 200
            r = client.post(
                "/graphql",
                headers={"Authorization": "Bearer ok"},
                json={"query": "{ __typename }"},
            )
            assert r.status_code == 200
            assert r.json()["data"]["__typename"] == "Query"
            assert r.headers.get("cache-control") == "no-store"
            assert client.get(
                "/graphql",
                headers={"Authorization": "Bearer ok", "Accept": "text/html"},
            ).status_code == 404
            r_mut = client.post(
                "/graphql",
                headers={"Authorization": "Bearer ok"},
                json={"query": 'mutation { recalculatePriorities(week: "2026-W30") }'},
            )
            assert r_mut.status_code == 200
            assert "Insufficient permissions" in r_mut.json()["errors"][0]["message"]
        finally:
            import asyncio
            asyncio.run(sched_client.aclose())
    finally:
        if str(target) in sys.path:
            sys.path.remove(str(target))
        for k in list(sys.modules):
            if k == "munbon_canal" or k.startswith("munbon_canal."):
                del sys.modules[k]
        shutil.rmtree(target, ignore_errors=True)


def test_t13_editable_install_reflects_live_source_edits_in_isolated_copy(tmp_path: Path):
    pkg_copy = tmp_path / "ros_gis_copy"
    shutil.copytree(
        ROS_GIS_ROOT,
        pkg_copy,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache", "tests"),
    )
    target = tmp_path / "site_live_ed"
    target.mkdir()
    _install_offline(target, WPC_ROOT, editable=False)
    _install_offline(target, pkg_copy, editable=True)

    probe = pkg_copy / "src" / "_editable_probe.py"
    probe.write_text("MARKER = 'v1'\n", encoding="utf-8")
    code = (
        "import importlib, sys\n"
        "sys.dont_write_bytecode = True\n"
        f"sys.path.insert(0, {str(target)!r})\n"
        "import munbon_canal.ros_gis._editable_probe as p\n"
        "assert p.MARKER == 'v1'\n"
        f"open({str(probe)!r}, 'w', encoding='utf-8').write(\"MARKER = 'v2_updated'\\n\")\n"
        "importlib.invalidate_caches()\n"
        "importlib.reload(p)\n"
        "assert p.MARKER == 'v2_updated'\n"
        "print('OK')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-c", code],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert proc.stdout.strip() == "OK"
