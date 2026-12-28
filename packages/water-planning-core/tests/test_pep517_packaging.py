"""PEP 517 / PEP 660 offline packaging tests for munbon-water-planning-core."""

from __future__ import annotations

import base64
import csv
import hashlib
import importlib.util
import io
from pathlib import Path
import subprocess
import sys
import tomllib
import zipfile


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PACKAGE_ROOT / "src"
BACKEND_PATH = PACKAGE_ROOT / "_build" / "pep517_backend.py"


def _load_backend():
    spec = importlib.util.spec_from_file_location("wpc_pep517_backend", BACKEND_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _verify_wheel_record(wheel_path: Path) -> dict[str, str]:
    with zipfile.ZipFile(wheel_path, "r") as zf:
        names = zf.namelist()
        assert names == sorted(names), "wheel ZIP members must be sorted deterministically"
        record_names = [n for n in names if n.endswith(".dist-info/RECORD")]
        assert len(record_names) == 1
        record_name = record_names[0]
        dist_info = record_name.rsplit("/", 1)[0]

        record_text = zf.read(record_name).decode("utf-8")
        rows = list(csv.reader(io.StringIO(record_text)))
        recorded = {row[0]: (row[1], row[2]) for row in rows}
        assert set(recorded) == set(names)
        assert recorded[record_name] == ("", "")

        for member in names:
            if member == record_name:
                continue
            payload = zf.read(member)
            expected_digest = (
                "sha256="
                + base64.urlsafe_b64encode(hashlib.sha256(payload).digest())
                .rstrip(b"=")
                .decode("ascii")
            )
            assert recorded[member] == (expected_digest, str(len(payload))), member

        return {
            "dist_info": dist_info,
            "metadata": zf.read(f"{dist_info}/METADATA").decode("utf-8"),
            "wheel": zf.read(f"{dist_info}/WHEEL").decode("utf-8"),
            "names": "\n".join(names),
        }


def test_pyproject_declares_offline_zero_dep_pep517_backend():
    pyproject = tomllib.loads((PACKAGE_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    build_system = pyproject["build-system"]
    assert build_system["requires"] == []
    assert build_system["build-backend"] == "pep517_backend"
    assert build_system["backend-path"] == ["_build"]

    project = pyproject["project"]
    assert project["name"] == "munbon-water-planning-core"
    assert project["version"] == "0.1.0"
    assert project["requires-python"] == ">=3.11"
    deps_joined = "\n".join(project["dependencies"]).lower()
    for dep in (
        "sqlalchemy",
        "fastapi",
        "httpx",
        "networkx",
        "pydantic",
        "redis",
        "structlog",
    ):
        assert dep in deps_joined
    assert "geoalchemy2" not in deps_joined
    assert "httpx>=0.25.1,<1" in project["dependencies"]
    assert "strawberry" not in deps_joined
    optional_deps = project.get("optional-dependencies", {})
    assert optional_deps.get("spatial") == ["GeoAlchemy2>=0.14.2,<1"]


def test_build_wheel_is_deterministic_and_excludes_strawberry(tmp_path: Path):
    backend = _load_backend()
    assert backend.get_requires_for_build_wheel() == []
    assert backend.get_requires_for_build_editable() == []

    out_a = tmp_path / "a"
    out_b = tmp_path / "b"
    out_a.mkdir()
    out_b.mkdir()

    wheel_a_name = backend.build_wheel(str(out_a))
    wheel_b_name = backend.build_wheel(str(out_b))
    assert wheel_a_name == wheel_b_name == "munbon_water_planning_core-0.1.0-py3-none-any.whl"

    wheel_a = out_a / wheel_a_name
    wheel_b = out_b / wheel_b_name
    assert hashlib.sha256(wheel_a.read_bytes()).hexdigest() == hashlib.sha256(
        wheel_b.read_bytes()
    ).hexdigest()

    info = _verify_wheel_record(wheel_a)
    metadata = info["metadata"]
    assert "Name: munbon-water-planning-core" in metadata
    assert "Version: 0.1.0" in metadata
    assert "Requires-Python: >=3.11" in metadata
    for dep in (
        "SQLAlchemy",
        "fastapi",
        "httpx",
        "networkx",
        "pydantic",
        "redis",
        "structlog",
    ):
        assert f"Requires-Dist: {dep}" in metadata
    assert "Provides-Extra: spatial" in metadata
    assert 'Requires-Dist: GeoAlchemy2>=0.14.2,<1 ; extra == "spatial"' in metadata
    assert "Requires-Dist: GeoAlchemy2>=0.14.2,<1\n" not in metadata
    assert "strawberry" not in metadata.lower()
    assert "Root-Is-Purelib: true" in info["wheel"]
    assert "Tag: py3-none-any" in info["wheel"]

    meta_dir = tmp_path / "meta"
    meta_dir.mkdir()
    dist_info_name = backend.prepare_metadata_for_build_wheel(str(meta_dir))
    assert dist_info_name == info["dist_info"]
    assert (meta_dir / dist_info_name / "METADATA").read_text(encoding="utf-8") == metadata


def test_build_editable_produces_valid_pep660_wheel(tmp_path: Path):
    backend = _load_backend()
    out_dir = tmp_path / "editable"
    out_dir.mkdir()

    wheel_name = backend.build_editable(str(out_dir))
    assert wheel_name == "munbon_water_planning_core-0.1.0-py3-none-any.whl"

    wheel_path = out_dir / wheel_name
    info = _verify_wheel_record(wheel_path)
    with zipfile.ZipFile(wheel_path, "r") as zf:
        pth_names = [n for n in zf.namelist() if n.endswith(".pth")]
        assert pth_names == ["munbon_water_planning_core.pth"]
        pth_content = zf.read(pth_names[0]).decode("utf-8")
        assert pth_content == f"{SRC_DIR.resolve().as_posix()}\n"
    assert "strawberry" not in info["metadata"].lower()


def test_offline_regular_and_editable_pip_install_without_setuptools_or_wheel(tmp_path: Path):
    for mode in ("regular", "editable"):
        venv_dir = tmp_path / f"venv-{mode}"
        subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], check=True)
        venv_pip = venv_dir / "bin" / "pip"
        venv_python = venv_dir / "bin" / "python"
        subprocess.run(
            [str(venv_pip), "uninstall", "-y", "setuptools", "wheel"],
            check=True,
            capture_output=True,
        )
        cmd = [
            str(venv_pip),
            "install",
            "--disable-pip-version-check",
            "--no-index",
            "--no-build-isolation",
            "--no-deps",
        ]
        if mode == "editable":
            cmd.append("-e")
        cmd.append(str(PACKAGE_ROOT))
        subprocess.run(cmd, check=True, capture_output=True)

        origin_out = subprocess.check_output(
            [
                str(venv_python),
                "-I",
                "-c",
                "import water_planning_core; print(water_planning_core.__file__)",
            ],
            cwd=tmp_path,
            text=True,
        ).strip()
        if mode == "editable":
            assert Path(origin_out).resolve() == (
                SRC_DIR / "water_planning_core" / "__init__.py"
            ).resolve()
        else:
            assert str(venv_dir.resolve()) in str(Path(origin_out).resolve())


def test_backend_rejects_symlinks_and_unsafe_version(tmp_path: Path, monkeypatch):
    import pytest

    backend = _load_backend()
    fake_pkg_root = tmp_path / "pkg"
    fake_src = fake_pkg_root / "src"
    fake_pkg = fake_src / "water_planning_core"
    fake_other = fake_src / "other_pkg"
    fake_pkg.mkdir(parents=True)
    fake_other.mkdir(parents=True)
    (fake_pkg / "__init__.py").write_text("", encoding="utf-8")
    outside = tmp_path / "outside.py"
    outside.write_text("X = 1\n", encoding="utf-8")
    other_file = fake_other / "extra.py"
    other_file.write_text("Y = 2\n", encoding="utf-8")

    monkeypatch.setattr(backend, "PACKAGE_ROOT", fake_pkg_root)
    monkeypatch.setattr(backend, "SRC_DIR", fake_src)

    # (a) symlink escaping src/
    link_out = fake_pkg / "escape_out.py"
    link_out.symlink_to(outside)
    with pytest.raises(ValueError, match="Symlinked file"):
        backend._collect_package_files()
    link_out.unlink()

    # (b) symlink escaping water_planning_core/ into sibling src/other_pkg/
    link_sib = fake_pkg / "escape_sib.py"
    link_sib.symlink_to(other_file)
    with pytest.raises(ValueError, match="Symlinked file"):
        backend._collect_package_files()
    link_sib.unlink()

    # (c) intra-package symlink
    link_intra = fake_pkg / "alias.py"
    link_intra.symlink_to(fake_pkg / "__init__.py")
    with pytest.raises(ValueError, match="Symlinked file"):
        backend._collect_package_files()
    link_intra.unlink()

    # (d) symlinked subdirectory
    link_dir = fake_pkg / "sub"
    link_dir.symlink_to(fake_other)
    with pytest.raises(ValueError, match="Symlinked directory"):
        backend._collect_package_files()
    link_dir.unlink()

    # (e) unsafe version string
    (fake_pkg_root / "pyproject.toml").write_text(
        '[project]\nname = "munbon-water-planning-core"\nversion = "../1.0"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="version"):
        backend._load_project_metadata()


def test_metadata_bytes_optional_dependencies_markers_and_validation():
    import pytest

    backend = _load_backend()
    rendered = backend._metadata_bytes(
        {
            "name": "munbon-water-planning-core",
            "version": "0.1.0",
            "dependencies": ["httpx>=0.25.1,<1"],
            "optional-dependencies": {
                "spatial": ["GeoAlchemy2>=0.14.2,<1"],
                "alt": ['foo>=1 ; python_version >= "3.11"'],
            },
        }
    ).decode("utf-8")
    assert "Provides-Extra: alt" in rendered
    assert "Provides-Extra: spatial" in rendered
    assert (
        'Requires-Dist: foo>=1 ; (python_version >= "3.11") and extra == "alt"'
        in rendered
    )
    assert 'Requires-Dist: GeoAlchemy2>=0.14.2,<1 ; extra == "spatial"' in rendered

    with pytest.raises(ValueError, match="extra"):
        backend._metadata_bytes(
            {
                "name": "munbon-water-planning-core",
                "version": "0.1.0",
                "optional-dependencies": {"bad extra\n": ["foo>=1"]},
            }
        )
    for bad_field in ("description", "requires-python"):
        with pytest.raises(ValueError, match="control"):
            backend._metadata_bytes(
                {
                    "name": "munbon-water-planning-core",
                    "version": "0.1.0",
                    bad_field: "ok\nInjected: 1",
                }
            )
    for bad_req in (
        "foo>=1 ; ",
        ' ; python_version >= "3.11"',
        'foo>=1 ; python_version >= "3.11" ; extra == "bad"',
    ):
        with pytest.raises(ValueError, match="Malformed optional-dependencies"):
            backend._metadata_bytes(
                {
                    "name": "munbon-water-planning-core",
                    "version": "0.1.0",
                    "optional-dependencies": {"spatial": [bad_req]},
                }
            )
    for bad_dep in ("foo>=1\n", "\tfoo>=1"):
        with pytest.raises(ValueError, match="control"):
            backend._metadata_bytes(
                {
                    "name": "munbon-water-planning-core",
                    "version": "0.1.0",
                    "dependencies": [bad_dep],
                }
            )
