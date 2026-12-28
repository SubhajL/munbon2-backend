"""Offline PEP 517/660 packaging (T02) and native runtime dependency qualification (T17)."""

from __future__ import annotations

import email.parser
import importlib.util
import io
import os
import subprocess
import sys
import venv
import zipfile
from pathlib import Path

import pytest

SERVICE_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = SERVICE_ROOT.parents[1]
CORE_ROOT = REPO_ROOT / "packages" / "water-planning-core"
BACKEND_PATH = SERVICE_ROOT / "_build" / "pep517_backend.py"


def _load_backend():
    assert BACKEND_PATH.is_file(), f"missing PEP 517 backend: {BACKEND_PATH}"
    spec = importlib.util.spec_from_file_location("canal_pep517_backend", BACKEND_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_build_wheel_is_deterministic_and_installs_offline(tmp_path: Path):
    backend = _load_backend()
    w1_dir = tmp_path / "w1"
    w2_dir = tmp_path / "w2"
    meta_dir = tmp_path / "meta"
    w1_dir.mkdir()
    w2_dir.mkdir()
    meta_dir.mkdir()

    dist_info = backend.prepare_metadata_for_build_wheel(str(meta_dir))
    name1 = backend.build_wheel(str(w1_dir), metadata_directory=str(meta_dir))
    name2 = backend.build_wheel(str(w2_dir))
    assert name1 == name2 == "munbon_canal_control_api-0.1.0-py3-none-any.whl"
    assert (w1_dir / name1).read_bytes() == (w2_dir / name2).read_bytes()

    # Distinguishable sentinel in prepared metadata proves both parent & .dist-info forms are honored.
    dist_info_dir = meta_dir / dist_info
    meta_file = dist_info_dir / "METADATA"
    sentinel_meta = meta_file.read_text(encoding="utf-8") + "X-Prepared-Sentinel: ok\n"
    meta_file.write_text(sentinel_meta, encoding="utf-8")
    for label, passed_dir, builder in (
        ("wheel-parent", meta_dir, backend.build_wheel),
        ("wheel-distinfo", dist_info_dir, backend.build_wheel),
        ("editable-parent", meta_dir, backend.build_editable),
        ("editable-distinfo", dist_info_dir, backend.build_editable),
    ):
        out_sub = tmp_path / label
        out_sub.mkdir()
        built = builder(str(out_sub), metadata_directory=str(passed_dir))
        with zipfile.ZipFile(out_sub / built) as zf:
            assert "X-Prepared-Sentinel: ok" in zf.read(f"{dist_info}/METADATA").decode("utf-8")

    # Missing WHEEL inside prepared metadata fails closed (no silent regeneration).
    partial_dir = tmp_path / "partial_meta"
    (partial_dir / dist_info).mkdir(parents=True)
    (partial_dir / dist_info / "METADATA").write_text(sentinel_meta, encoding="utf-8")
    with pytest.raises(FileNotFoundError, match="WHEEL"):
        backend.build_wheel(str(w1_dir), metadata_directory=str(partial_dir))

    # Symlinked metadata_directory and symlinked METADATA file fail closed.
    sym_meta_dir = tmp_path / "sym_meta_dir"
    sym_meta_dir.symlink_to(meta_dir)
    with pytest.raises(ValueError, match="Symlink"):
        backend.build_wheel(str(w1_dir), metadata_directory=str(sym_meta_dir))
    sym_meta_file_dir = tmp_path / "sym_meta_file"
    (sym_meta_file_dir / dist_info).mkdir(parents=True)
    (sym_meta_file_dir / dist_info / "METADATA").symlink_to(meta_file)
    (sym_meta_file_dir / dist_info / "WHEEL").write_bytes(
        (dist_info_dir / "WHEEL").read_bytes()
    )
    with pytest.raises(ValueError, match="Symlink"):
        backend.build_editable(str(w1_dir), metadata_directory=str(sym_meta_file_dir))

    with zipfile.ZipFile(w1_dir / name1) as zf:
        raw_meta = zf.read(f"{dist_info}/METADATA").decode("utf-8")
    parsed_meta = email.parser.Parser().parsestr(raw_meta)
    assert parsed_meta["Name"] == "munbon-canal-control-api"
    assert parsed_meta["Version"] == "0.1.0"
    assert len(parsed_meta.get_all("Requires-Dist", [])) >= 25

    iso_venv = tmp_path / "iso-venv"
    venv.EnvBuilder(with_pip=True, system_site_packages=False).create(iso_venv)
    py = iso_venv / "bin" / "python"

    for pkg in (CORE_ROOT, SERVICE_ROOT):
        proc = subprocess.run(
            [str(py), "-m", "pip", "install", "--no-index", "--no-build-isolation", "--no-deps", str(pkg)],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, f"install failed for {pkg}:\n{proc.stdout}\n{proc.stderr}"

    probe_empty = subprocess.run(
        [
            str(py),
            "-I",
            "-c",
            (
                "import importlib.metadata, canal_control_api\n"
                "assert importlib.metadata.version('munbon-water-planning-core') == '0.1.0'\n"
                "assert importlib.metadata.version('munbon-canal-control-api') == '0.1.0'\n"
                "assert canal_control_api.__version__ == '0.1.0'\n"
            ),
        ],
        cwd=tmp_path,
        env={"PATH": os.environ.get("PATH", "")},
        capture_output=True,
        text=True,
    )
    assert probe_empty.returncode == 0, (
        f"isolated empty-venv check failed:\n{probe_empty.stdout}\n{probe_empty.stderr}"
    )

    probe_full = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            (
                "import water_planning_core, water_planning_core.core.secrets, "
                "canal_control_api, canal_control_api.settings\n"
                "from water_planning_core.core import logging as wpc_logging\n"
                "assert wpc_logging._configured_state is None\n"
            ),
        ],
        cwd=tmp_path,
        env={"PATH": os.environ.get("PATH", "")},
        capture_output=True,
        text=True,
    )
    assert probe_full.returncode == 0, (
        f"isolated full-venv import failed:\n{probe_full.stdout}\n{probe_full.stderr}"
    )


def test_editable_wheel_installs_offline_and_imports_isolated(tmp_path: Path):
    backend = _load_backend()
    ed_dir = tmp_path / "ed"
    ed_dir.mkdir()
    name = backend.build_editable(str(ed_dir))
    assert name == "munbon_canal_control_api-0.1.0-py3-none-any.whl"

    iso_venv = tmp_path / "ed-venv"
    venv.EnvBuilder(with_pip=True, system_site_packages=False).create(iso_venv)
    py = iso_venv / "bin" / "python"

    for pkg in (CORE_ROOT, SERVICE_ROOT):
        proc = subprocess.run(
            [str(py), "-m", "pip", "install", "--no-index", "--no-build-isolation", "--no-deps", "-e", str(pkg)],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, f"editable install failed for {pkg}:\n{proc.stdout}\n{proc.stderr}"

    probe = subprocess.run(
        [
            str(py),
            "-I",
            "-c",
            (
                "from pathlib import Path\n"
                "import canal_control_api\n"
                f"expected = Path({str(SERVICE_ROOT / 'src')!r}).resolve()\n"
                "actual = Path(canal_control_api.__file__).resolve().parents[1]\n"
                "assert actual == expected, (actual, expected)\n"
            ),
        ],
        cwd=tmp_path,
        env={"PATH": os.environ.get("PATH", "")},
        capture_output=True,
        text=True,
    )
    assert probe.returncode == 0, f"isolated editable import failed:\n{probe.stdout}\n{probe.stderr}"


def test_backend_extra_data_dotted_pkg_and_symlink_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    backend = _load_backend()
    pkg_root = tmp_path / "pkg"
    parent_dir = pkg_root / "src" / "demo_ns"
    sub_dir = parent_dir / "sub"
    sub_dir.mkdir(parents=True)
    (parent_dir / "__init__.py").write_text("# parent\n", encoding="utf-8")
    (sub_dir / "__init__.py").write_text("# sub\n", encoding="utf-8")
    (pkg_root / "data").mkdir()
    (pkg_root / "data" / "cfg.json").write_text('{"ok": true}\n', encoding="utf-8")
    (pkg_root / "data" / ".DS_Store").write_text("noise", encoding="utf-8")
    (pkg_root / "pyproject.toml").write_text(
        '[project]\nname = "demo-ns-sub"\nversion = "0.1.0"\n'
        '[tool.munbon_packaging]\npackage_name = "demo_ns.sub"\n'
        'extra_data = ["data/cfg.json", "data/.DS_Store"]\n',
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    monkeypatch.setattr(backend, "PACKAGE_ROOT", pkg_root)
    monkeypatch.setattr(backend, "SRC_DIR", pkg_root / "src")

    whl_name = backend.build_wheel(str(out_dir))
    with zipfile.ZipFile(out_dir / whl_name) as zf:
        names = set(zf.namelist())
    assert "demo_ns/__init__.py" in names
    assert "demo_ns/sub/__init__.py" in names
    assert "demo_ns/sub/data/cfg.json" in names
    assert "demo_ns/sub/data/.DS_Store" not in names

    # Collision with src/ must fail closed.
    (sub_dir / "data").mkdir()
    (sub_dir / "data" / "cfg.json").write_text("FROM_SRC", encoding="utf-8")
    with pytest.raises(ValueError, match="collision"):
        backend.build_wheel(str(out_dir))
    (sub_dir / "data" / "cfg.json").unlink()
    (sub_dir / "data").rmdir()

    # Unknown packaging key, duplicate extra_data, traversal, missing path, CR/LF metadata.
    for bad_toml, match in (
        ('[project]\nname = "d"\nversion = "0.1.0"\n[tool.munbon_packaging]\npackage_name = "demo_ns.sub"\nextra_dat = []\n', "Unknown"),
        ('[project]\nname = "d"\nversion = "0.1.0"\n[tool.munbon_packaging]\npackage_name = "demo_ns.sub"\nextra_data = ["data/cfg.json", "data/cfg.json"]\n', "Duplicate"),
        ('[project]\nname = "d"\nversion = "0.1.0"\n[tool.munbon_packaging]\npackage_name = "demo_ns.sub"\nextra_data = ["../escape"]\n', "Unsafe"),
        ('[project]\nname = "d"\nversion = "0.1.0"\n[tool.munbon_packaging]\npackage_name = "demo_ns.sub"\nextra_data = ["data/missing.json"]\n', "missing"),
        ('[project]\nname = "d"\nversion = "0.1.0"\ndescription = "bad\\nInjected: yes"\n[tool.munbon_packaging]\npackage_name = "demo_ns.sub"\n', "newline"),
        ('[project]\nname = "d"\nversion = "0.1.0"\ndescription = "trailing\\n"\n[tool.munbon_packaging]\npackage_name = "demo_ns.sub"\n', "newline"),
        ('[project]\nname = "d"\nversion = "0.1.0"\nrequires-python = ">=3.11\\r\\n"\n[tool.munbon_packaging]\npackage_name = "demo_ns.sub"\n', "newline"),
        ('[project]\nname = "d"\nversion = "0.1.0"\ndependencies = ["httpx>=0.26\\n"]\n[tool.munbon_packaging]\npackage_name = "demo_ns.sub"\n', "newline"),
    ):
        (pkg_root / "pyproject.toml").write_text(bad_toml, encoding="utf-8")
        with pytest.raises((ValueError, FileNotFoundError), match=match):
            backend.build_wheel(str(out_dir))
        with pytest.raises((ValueError, FileNotFoundError), match=match):
            backend.build_editable(str(out_dir))


def test_backend_rejects_symlinks_in_src_ancestors_and_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    backend = _load_backend()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")

    # Symlinked file inside package (both wheel and editable).
    fake_root = tmp_path / "pkg"
    src_pkg = fake_root / "src" / "demo_pkg"
    src_pkg.mkdir(parents=True)
    (src_pkg / "__init__.py").write_text("", encoding="utf-8")
    (src_pkg / "link.txt").symlink_to(outside / "secret.txt")
    (fake_root / "pyproject.toml").write_text(
        '[project]\nname = "demo-pkg"\nversion = "0.1.0"\n'
        '[tool.munbon_packaging]\npackage_name = "demo_pkg"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(backend, "PACKAGE_ROOT", fake_root)
    monkeypatch.setattr(backend, "SRC_DIR", fake_root / "src")
    with pytest.raises(ValueError, match="Symlink"):
        backend.build_wheel(str(tmp_path))
    with pytest.raises(ValueError, match="Symlink"):
        backend.build_editable(str(tmp_path))

    # Symlinked src/ root itself.
    sym_root = tmp_path / "sym_pkg"
    sym_root.mkdir()
    (sym_root / "src").symlink_to(outside)
    (sym_root / "pyproject.toml").write_text(
        '[project]\nname = "demo-pkg"\nversion = "0.1.0"\n'
        '[tool.munbon_packaging]\npackage_name = "demo_pkg"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(backend, "PACKAGE_ROOT", sym_root)
    monkeypatch.setattr(backend, "SRC_DIR", sym_root / "src")
    with pytest.raises(ValueError, match="Symlink"):
        backend.build_wheel(str(tmp_path))
    with pytest.raises(ValueError, match="Symlink"):
        backend.build_editable(str(tmp_path))


def test_native_runtime_solvers_numerics_pdf_graphql_and_websockets():
    # T17: genuine execution in the converged Python 3.11 monolith environment.
    import numpy as np
    import pandas as pd
    import pulp
    import scipy.optimize
    import strawberry
    import websockets
    from google.protobuf.duration_pb2 import Duration
    from ortools.constraint_solver import pywrapcp, routing_enums_pb2, routing_parameters_pb2
    from PIL import Image
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    assert websockets.__version__.startswith("12.")
    assert callable(websockets.connect)
    assert issubclass(websockets.ConnectionClosed, Exception)

    # NumPy / SciPy / pandas
    arr = np.array([1.0, 2.0, 3.0])
    df = pd.DataFrame({"flow": arr})
    assert float(df["flow"].sum()) == 6.0
    root = scipy.optimize.brentq(lambda x: x * x - 4.0, 0.0, 5.0)
    assert abs(root - 2.0) < 1e-6

    # PuLP CBC solve
    prob = pulp.LpProblem("t17_cbc", pulp.LpMaximize)
    x = pulp.LpVariable("x", lowBound=0, upBound=10)
    prob += x
    status = prob.solve(pulp.PULP_CBC_CMD(msg=False))
    assert pulp.LpStatus[status] == "Optimal"
    assert abs(float(pulp.value(x)) - 10.0) < 1e-6

    # OR-Tools routing solve with GUIDED_LOCAL_SEARCH + protobuf duration round-trip
    manager = pywrapcp.RoutingIndexManager(3, 1, 0)
    routing = pywrapcp.RoutingModel(manager)
    distances = [[0, 2, 5], [2, 0, 1], [5, 1, 0]]
    cb_idx = routing.RegisterTransitCallback(
        lambda i, j: distances[manager.IndexToNode(i)][manager.IndexToNode(j)]
    )
    routing.SetArcCostEvaluatorOfAllVehicles(cb_idx)
    params = pywrapcp.DefaultRoutingSearchParameters()
    params.first_solution_strategy = routing_enums_pb2.FirstSolutionStrategy.PATH_CHEAPEST_ARC
    params.local_search_metaheuristic = (
        routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
    )
    params.time_limit.seconds = 1
    raw_params = params.SerializeToString()
    roundtrip = routing_parameters_pb2.RoutingSearchParameters()
    roundtrip.ParseFromString(raw_params)
    assert roundtrip.time_limit.seconds == 1
    dur = Duration(seconds=5)
    assert dur.ToSeconds() == 5
    sol = routing.SolveWithParameters(roundtrip)
    assert sol is not None
    assert sol.ObjectiveValue() == 8

    # ReportLab + Pillow PDF bytes
    img = Image.new("RGB", (8, 8), color=(0, 128, 255))
    img_buf = io.BytesIO()
    img.save(img_buf, format="PNG")
    img_buf.seek(0)
    pdf_buf = io.BytesIO()
    c = canvas.Canvas(pdf_buf)
    c.drawString(72, 720, "Munbon T17")
    c.drawImage(ImageReader(img_buf), 72, 650, width=16, height=16)
    c.save()
    assert pdf_buf.getvalue().startswith(b"%PDF-")

    # Strawberry GraphQL schema construction
    @strawberry.type
    class Query:
        @strawberry.field
        def ping(self) -> str:
            return "pong"

    schema = strawberry.Schema(query=Query)
    result = schema.execute_sync("{ ping }")
    assert result.errors is None
    assert result.data == {"ping": "pong"}


def test_w2_s1f_lazy_main_import_and_pyproject_domain_deps(tmp_path: Path):
    """T9: Empty-env import of canal_control_api.main has zero side effects and wheel declares 4 domain deps."""
    import tomllib

    pyproject = tomllib.loads((SERVICE_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    deps = pyproject["project"]["dependencies"]
    for pkg in (
        "munbon-canal-ros-gis>=0.1.0",
        "munbon-canal-bff>=0.1.0",
        "munbon-canal-flow>=0.1.0",
        "munbon-canal-scheduler>=0.1.0",
    ):
        assert pkg in deps, f"missing dependency {pkg!r} in pyproject.toml"

    # Build wheel and verify METADATA carries all 4 domain deps.
    backend = _load_backend()
    out_dir = tmp_path / "whl_s1f"
    out_dir.mkdir()
    whl_name = backend.build_wheel(str(out_dir))
    with zipfile.ZipFile(out_dir / whl_name) as zf:
        raw_meta = zf.read("munbon_canal_control_api-0.1.0.dist-info/METADATA").decode("utf-8")
    parsed_meta = email.parser.Parser().parsestr(raw_meta)
    req_dist = set(parsed_meta.get_all("Requires-Dist", []))
    for pkg in (
        "munbon-canal-ros-gis>=0.1.0",
        "munbon-canal-bff>=0.1.0",
        "munbon-canal-flow>=0.1.0",
        "munbon-canal-scheduler>=0.1.0",
    ):
        assert pkg in req_dist

    # Empty-env isolated import of canal_control_api.main must have zero logging/env/Prometheus side effects.
    poison_cwd = tmp_path / "poison_cwd"
    poison_cwd.mkdir()
    (poison_cwd / ".env").write_text("POSTGRES_URL=bad\nENVIRONMENT=development\n", encoding="utf-8")
    probe = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            (
                "import logging, prometheus_client\n"
                "before = set(prometheus_client.REGISTRY._names_to_collectors.keys())\n"
                "import canal_control_api, canal_control_api.main as m\n"
                "from water_planning_core.core import logging as wpc_logging\n"
                "assert 'app' not in m.__all__\n"
                "assert wpc_logging._configured_state is None\n"
                "assert logging.getLogger().handlers == []\n"
                "after = set(prometheus_client.REGISTRY._names_to_collectors.keys())\n"
                "assert after == before, after - before\n"
                "ns = {}\n"
                "exec('from canal_control_api.main import *', ns)\n"
                "assert 'app' not in ns\n"
                "assert 'create_runtime_app' in ns\n"
            ),
        ],
        cwd=poison_cwd,
        env={"PATH": os.environ.get("PATH", "")},
        capture_output=True,
        text=True,
    )
    assert probe.returncode == 0, f"lazy main import failed:\n{probe.stdout}\n{probe.stderr}"


def test_ci_empty_env_probe_clears_environment():
    """L1: CI empty-env lazy import check must use `env -i` with resolved python."""
    workflow = (
        REPO_ROOT / ".github/workflows/control-plane-hardening-tests.yml"
    ).read_text(encoding="utf-8")
    assert 'PY="$(command -v python)"' in workflow
    assert 'env -i PATH="$(dirname "$PY"):/usr/bin:/bin" "$PY" -I -c' in workflow
    assert "assert 'POSTGRES_URL' not in os.environ" in workflow

