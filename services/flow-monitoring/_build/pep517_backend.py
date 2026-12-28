"""Hardened stdlib-only PEP 517 and PEP 660 build backend for munbon_canal.flow.

Produces deterministic pure-Python regular wheels and ``__path__``-based editable
wheels without setuptools, wheel, or network access.
- Preserves PEP 420 implicit namespace ``munbon_canal`` (never emits ``munbon_canal/__init__.py``).
- Editable wheels never emit a ``.pth`` exposing ``src/`` onto ``sys.path``.
- Enforces positive allowlists for config JSONs, migrations, and extra_data.
- Enforces strict R4-M2 prepared metadata header validation on both METADATA
  and WHEEL across both ``build_wheel`` and ``build_editable``.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import os
import re
import tempfile
import tomllib
import zipfile
from pathlib import Path
from typing import Any

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
FIXED_ZIP_DATE = (1980, 1, 1, 0, 0, 0)
EXCLUDED_FILENAMES = frozenset({".DS_Store"})
EXCLUDED_SUFFIXES = frozenset({".pyc", ".pyo"})
_SKIPPED_LEGACY_SRC_SUFFIXES = frozenset({".html", ".csv", ".txt"})
_ALLOWED_PACKAGING_KEYS = frozenset(
    {"package_name", "source_dir", "subpackages", "extra_data"}
)
_SAFE_DIST_NAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$")
_SAFE_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+!-]*$")
_SAFE_PACKAGE_NAME_RE = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$"
)
_SAFE_SUBPKG_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_HEADER_FIELD_NAME_RE = re.compile(r"^[A-Za-z0-9-]+$")

_ALLOWED_CONFIG_JSONS = frozenset(
    {
        "canal_geometry.json",
        "gate_calibrations.json",
        "gate_configuration.json",
        "geometry_coverage.json",
        "network.json",
        "routing_topology.json",
        "zone_topology.json",
    }
)

_ALLOWED_MIGRATION_FILES = frozenset(
    {
        "__init__.py",
        "migrate.py",
        "0001_prediction_persistence.up.sql",
        "0001_prediction_persistence.down.sql",
        "0002_prediction_engine_identity_v2.up.sql",
        "0002_prediction_engine_identity_v2.down.sql",
        "0003_demand_contract_tables.up.sql",
        "0003_demand_contract_tables.down.sql",
    }
)

_ALLOWED_EXTRA_DATA = (
    "data/model-releases/engineering-prior-v5-v1.json",
    "data/prediction-engine/prediction-engine-v1.json",
    "requirements.txt",
)

_EXPECTED_PACKAGE_NAME = "munbon_canal.flow"
_EXPECTED_SOURCE_DIR = "src"
_EXPECTED_SUBPACKAGES = {"migrations": "migrations"}


def _normalize_dist_name(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name).lower()


def _reject_crlf(value: str, label: str) -> str:
    if "\r" in value or "\n" in value or "\x00" in value:
        raise ValueError(f"{label} must not contain control characters")
    return value


def _validate_rel_posix(raw: str, label: str) -> str:
    _reject_crlf(raw, label)
    if "\\" in raw or not raw.strip():
        raise ValueError(f"Unsafe {label}: {raw!r}")
    rel = Path(raw)
    if rel.is_absolute() or ".." in rel.parts or not rel.parts:
        raise ValueError(f"Unsafe {label}: {raw!r}")
    return rel.as_posix()


def _assert_no_symlink_components(base: Path, target: Path, *, label: str) -> None:
    if base.is_symlink():
        raise ValueError(f"Symlinked directory is not allowed: {label}")
    rel = target.relative_to(base)
    current = base
    for part in rel.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"Symlinked path component is not allowed: {label}")


def _load_pyproject() -> dict[str, Any]:
    pyproject_path = PACKAGE_ROOT / "pyproject.toml"
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("pyproject.toml must parse to a table")
    return data


def _load_project_metadata() -> dict[str, Any]:
    data = _load_pyproject()
    project = data.get("project")
    if not isinstance(project, dict):
        raise ValueError("pyproject.toml missing [project] table")
    name = project.get("name")
    version = project.get("version")
    if not isinstance(name, str) or not _SAFE_DIST_NAME_RE.fullmatch(name):
        raise ValueError("[project].name must be a valid distribution name")
    if (
        not isinstance(version, str)
        or ".." in version
        or not _SAFE_VERSION_RE.fullmatch(version)
    ):
        raise ValueError("[project].version must be a valid safe version string")
    return project


def _load_packaging_config() -> tuple[str, str, dict[str, str], tuple[str, ...]]:
    data = _load_pyproject()
    tool = data.get("tool", {})
    if not isinstance(tool, dict):
        raise ValueError("[tool] must be a table")
    pkg_cfg = tool.get("munbon_packaging", {})
    if not isinstance(pkg_cfg, dict):
        raise ValueError("[tool.munbon_packaging] must be a table")
    unknown_keys = set(pkg_cfg.keys()) - _ALLOWED_PACKAGING_KEYS
    if unknown_keys:
        raise ValueError(
            f"Unknown [tool.munbon_packaging] keys: {sorted(unknown_keys)}"
        )
    pkg_name = pkg_cfg.get("package_name")
    if not isinstance(pkg_name, str) or not _SAFE_PACKAGE_NAME_RE.fullmatch(pkg_name):
        raise ValueError(
            "[tool.munbon_packaging].package_name must be a valid Python package name"
        )
    raw_source_dir = pkg_cfg.get("source_dir", "src")
    if not isinstance(raw_source_dir, str):
        raise ValueError("[tool.munbon_packaging].source_dir must be a string")
    source_dir = _validate_rel_posix(raw_source_dir, "source_dir")

    raw_subpkgs = pkg_cfg.get("subpackages", {})
    if not isinstance(raw_subpkgs, dict):
        raise ValueError("[tool.munbon_packaging].subpackages must be a table")
    subpackages: dict[str, str] = {}
    for sub_name, sub_dir in raw_subpkgs.items():
        if not isinstance(sub_name, str) or not _SAFE_SUBPKG_RE.fullmatch(sub_name):
            raise ValueError(f"Invalid subpackage name: {sub_name!r}")
        if not isinstance(sub_dir, str):
            raise ValueError(f"Invalid subpackage dir for {sub_name!r}")
        subpackages[sub_name] = _validate_rel_posix(sub_dir, f"subpackages.{sub_name}")

    raw_extra = pkg_cfg.get("extra_data", [])
    if not isinstance(raw_extra, list) or not all(
        isinstance(item, str) for item in raw_extra
    ):
        raise ValueError("[tool.munbon_packaging].extra_data must be a list of strings")
    extra_data: list[str] = []
    seen: set[str] = set()
    for item in raw_extra:
        normalized = _validate_rel_posix(item, "extra_data entry")
        if normalized in seen:
            raise ValueError(f"Duplicate extra_data path: {normalized!r}")
        seen.add(normalized)
        extra_data.append(normalized)
    return pkg_name, source_dir, subpackages, tuple(extra_data)


def _expected_dependencies(project: dict[str, Any]) -> list[str]:
    deps = project.get("dependencies", [])
    if not isinstance(deps, list):
        return []
    return [
        _reject_crlf(dep.strip(), "dependency")
        for dep in deps
        if isinstance(dep, str) and dep.strip()
    ]


def _metadata_bytes(project: dict[str, Any]) -> bytes:
    name = _reject_crlf(str(project["name"]), "[project].name")
    version = _reject_crlf(str(project["version"]), "[project].version")
    lines = [
        "Metadata-Version: 2.1",
        f"Name: {name}",
        f"Version: {version}",
    ]
    summary = project.get("description")
    if isinstance(summary, str) and summary.strip():
        lines.append(f"Summary: {_reject_crlf(summary.strip(), '[project].description')}")
    requires_python = project.get("requires-python")
    if isinstance(requires_python, str) and requires_python.strip():
        lines.append(
            f"Requires-Python: {_reject_crlf(requires_python.strip(), '[project].requires-python')}"
        )
    for dep in _expected_dependencies(project):
        lines.append(f"Requires-Dist: {dep}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _wheel_bytes() -> bytes:
    return (
        "Wheel-Version: 1.0\n"
        "Generator: munbon-pep517-backend\n"
        "Root-Is-Purelib: true\n"
        "Tag: py3-none-any\n"
    ).encode("utf-8")


def _dist_info_dir(project: dict[str, Any]) -> str:
    norm = _normalize_dist_name(str(project["name"]))
    version = str(project["version"])
    return f"{norm}-{version}.dist-info"


def _wheel_filename(project: dict[str, Any]) -> str:
    norm = _normalize_dist_name(str(project["name"]))
    version = str(project["version"])
    return f"{norm}-{version}-py3-none-any.whl"


def _namespace_init_members(pkg_name: str) -> frozenset[str]:
    parts = pkg_name.split(".")
    return frozenset(
        "/".join(parts[:idx]) + "/__init__.py" for idx in range(1, len(parts))
    )


def _insert_member(
    entries: dict[str, bytes],
    member: str,
    payload: bytes,
    forbidden_ns_inits: frozenset[str],
) -> None:
    if member in entries:
        raise ValueError(f"Duplicate wheel member collision: {member!r}")
    lowered = member.lower()
    for existing in entries:
        if existing.lower() == lowered:
            raise ValueError(f"Case-insensitive wheel member collision: {member!r}")
    if member in forbidden_ns_inits:
        raise ValueError(f"Namespace parent __init__.py is forbidden: {member!r}")
    entries[member] = payload


def _record_bytes(entries: dict[str, bytes], record_path: str) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    for member in sorted(entries):
        data = entries[member]
        digest = (
            base64.urlsafe_b64encode(hashlib.sha256(data).digest())
            .rstrip(b"=")
            .decode("ascii")
        )
        writer.writerow([member, f"sha256={digest}", str(len(data))])
    writer.writerow([record_path, "", ""])
    return buf.getvalue().encode("utf-8")


def _write_deterministic_wheel(
    dest_path: Path, entries: dict[str, bytes], record_path: str
) -> None:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    record_data = _record_bytes(entries, record_path)
    fd, tmp_name = tempfile.mkstemp(dir=dest_path.parent, suffix=".whl.tmp")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for member in sorted(entries):
                info = zipfile.ZipInfo(member, date_time=FIXED_ZIP_DATE)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                zf.writestr(info, entries[member])
            rec_info = zipfile.ZipInfo(record_path, date_time=FIXED_ZIP_DATE)
            rec_info.compress_type = zipfile.ZIP_DEFLATED
            rec_info.external_attr = 0o644 << 16
            zf.writestr(rec_info, record_data)
        tmp_path.replace(dest_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _collect_package_files() -> dict[str, bytes]:
    pkg_name, source_dir_rel, subpackages, extra_data = _load_packaging_config()
    if pkg_name != _EXPECTED_PACKAGE_NAME:
        raise ValueError(
            f"[tool.munbon_packaging].package_name must equal {_EXPECTED_PACKAGE_NAME!r}"
        )
    if source_dir_rel != _EXPECTED_SOURCE_DIR:
        raise ValueError(
            f"[tool.munbon_packaging].source_dir must equal {_EXPECTED_SOURCE_DIR!r}"
        )
    if subpackages != _EXPECTED_SUBPACKAGES:
        raise ValueError(
            f"[tool.munbon_packaging].subpackages must equal {_EXPECTED_SUBPACKAGES!r}"
        )
    if tuple(extra_data) != _ALLOWED_EXTRA_DATA:
        raise ValueError(
            f"[tool.munbon_packaging].extra_data must equal {list(_ALLOWED_EXTRA_DATA)!r}"
        )

    pkg_prefix = "/".join(pkg_name.split("."))
    forbidden_ns_inits = _namespace_init_members(pkg_name)
    resolved_root = PACKAGE_ROOT.resolve()
    src_dir = PACKAGE_ROOT / source_dir_rel
    _assert_no_symlink_components(PACKAGE_ROOT, src_dir, label=source_dir_rel)
    if not src_dir.is_dir():
        raise FileNotFoundError(f"Package source_dir not found: {src_dir}")

    entries: dict[str, bytes] = {}
    for root, dirs, files in os.walk(src_dir, followlinks=False):
        root_path = Path(root)
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for d in dirs:
            dp = root_path / d
            if dp.is_symlink():
                raise ValueError(
                    f"Symlinked directory in source tree: {dp.relative_to(PACKAGE_ROOT)}"
                )
        for fname in sorted(files):
            if fname in EXCLUDED_FILENAMES or Path(fname).suffix in EXCLUDED_SUFFIXES:
                continue
            fp = root_path / fname
            if fp.is_symlink() or not fp.is_file():
                raise ValueError(
                    f"Invalid non-regular source file: {fp.relative_to(PACKAGE_ROOT)}"
                )
            fp.resolve().relative_to(resolved_root)
            rel_posix = _validate_rel_posix(
                fp.relative_to(src_dir).as_posix(), "source file"
            )
            rel_path = Path(rel_posix)
            suffix_lower = rel_path.suffix.lower()
            if (
                fname == ".env"
                or fname.startswith(".env.")
                or suffix_lower in {".xlsx", ".xls", ".pth", ".sql"}
            ):
                raise ValueError(f"Forbidden file type in source tree: {rel_posix!r}")
            # Skip legacy non-Python visualization/CSV/diagram artifacts under src/.
            if suffix_lower in _SKIPPED_LEGACY_SRC_SUFFIXES:
                continue
            # Positive allowlist: Python sources or the exact 7 src/config/*.json files.
            if suffix_lower == ".json":
                if (
                    rel_path.parent != Path("config")
                    or rel_path.name not in _ALLOWED_CONFIG_JSONS
                ):
                    raise ValueError(f"Unexpected JSON file in source tree: {rel_posix!r}")
            elif suffix_lower != ".py":
                raise ValueError(f"Unexpected non-Python file in source tree: {rel_posix!r}")
            # Prevent source subpackages AND top-level module stems colliding with mapped subpackages.
            if rel_path.parts[0] in subpackages or (
                len(rel_path.parts) == 1
                and suffix_lower == ".py"
                and rel_path.stem in subpackages
            ):
                raise ValueError(
                    f"Source path collides with mapped subpackage: {rel_posix!r}"
                )
            member = f"{pkg_prefix}/{rel_posix}"
            _insert_member(entries, member, fp.read_bytes(), forbidden_ns_inits)

    for sub_name, sub_dir_rel in sorted(subpackages.items()):
        sub_dir = PACKAGE_ROOT / sub_dir_rel
        _assert_no_symlink_components(PACKAGE_ROOT, sub_dir, label=sub_dir_rel)
        if not sub_dir.is_dir():
            raise FileNotFoundError(f"Subpackage dir not found: {sub_dir}")
        for entry in sorted(sub_dir.iterdir()):
            if entry.name == "__pycache__" or entry.name in EXCLUDED_FILENAMES:
                continue
            if entry.suffix in EXCLUDED_SUFFIXES:
                continue
            if entry.is_symlink() or not entry.is_file():
                raise ValueError(
                    f"Invalid non-regular subpackage entry: {entry.relative_to(PACKAGE_ROOT)}"
                )
            entry.resolve().relative_to(resolved_root)
            if sub_name == "migrations" and entry.name not in _ALLOWED_MIGRATION_FILES:
                raise ValueError(
                    f"Unexpected file in migrations subpackage: {entry.name!r}"
                )
            member = f"{pkg_prefix}/{sub_name}/{entry.name}"
            _insert_member(entries, member, entry.read_bytes(), forbidden_ns_inits)

    for rel_posix in extra_data:
        target = PACKAGE_ROOT / rel_posix
        _assert_no_symlink_components(PACKAGE_ROOT, target, label=rel_posix)
        if not target.exists():
            raise FileNotFoundError(f"extra_data entry not found: {rel_posix}")
        if not target.is_file():
            raise ValueError(f"Non-regular extra_data entry is not allowed: {rel_posix}")
        target.resolve().relative_to(resolved_root)
        member = f"{pkg_prefix}/{rel_posix}"
        _insert_member(entries, member, target.read_bytes(), forbidden_ns_inits)

    # Post-collection exact inventory checks across ALL collection paths (M1).
    cfg_prefix = f"{pkg_prefix}/config/"
    actual_cfgs = {
        m[len(cfg_prefix) :]
        for m in entries
        if m.startswith(cfg_prefix) and m.endswith(".json")
    }
    if actual_cfgs != _ALLOWED_CONFIG_JSONS:
        missing = sorted(_ALLOWED_CONFIG_JSONS - actual_cfgs)
        extra = sorted(actual_cfgs - _ALLOWED_CONFIG_JSONS)
        raise ValueError(f"Invalid final config inventory (missing={missing}, extra={extra})")

    mig_prefix = f"{pkg_prefix}/migrations/"
    actual_migs = {m[len(mig_prefix) :] for m in entries if m.startswith(mig_prefix)}
    if actual_migs != _ALLOWED_MIGRATION_FILES:
        missing = sorted(_ALLOWED_MIGRATION_FILES - actual_migs)
        extra = sorted(actual_migs - _ALLOWED_MIGRATION_FILES)
        raise ValueError(
            f"Invalid final migrations inventory (missing={missing}, extra={extra})"
        )

    data_prefix = f"{pkg_prefix}/data/"
    actual_data = {m[len(data_prefix) :] for m in entries if m.startswith(data_prefix)}
    expected_data = {
        "model-releases/engineering-prior-v5-v1.json",
        "prediction-engine/prediction-engine-v1.json",
    }
    if actual_data != expected_data:
        raise ValueError(f"Invalid final data inventory: {sorted(actual_data)}")

    if f"{pkg_prefix}/__init__.py" not in entries:
        raise ValueError("Missing required package root __init__.py")

    if f"{pkg_prefix}/requirements.txt" not in entries:
        raise ValueError("Missing packaged requirements.txt")

    return entries


def _parse_strict_headers(raw: bytes, filename: str) -> dict[str, list[str]]:
    """Strict R4-M2 metadata header parser for prepared METADATA and WHEEL files."""
    if b"\x00" in raw:
        raise ValueError(f"Prepared metadata file contains NUL byte: {filename}")
    try:
        decoded = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"Prepared metadata file is not valid UTF-8: {filename}") from exc
    if "\r" in decoded:
        raise ValueError(f"Prepared metadata file contains CR/CRLF: {filename}")
    if not decoded or decoded.startswith("\n"):
        raise ValueError(
            f"Prepared metadata file must not be empty or start with a blank line: {filename}"
        )
    if "\n\n" in decoded:
        raise ValueError(
            f"Prepared metadata file must not include a body section: {filename}"
        )
    header_block = decoded.rstrip("\n")
    if not header_block:
        raise ValueError(f"Prepared metadata file has empty header block: {filename}")

    headers: dict[str, list[str]] = {}
    for line in header_block.split("\n"):
        if not line or not line.strip():
            raise ValueError(
                f"Empty or whitespace-only line is not allowed in prepared {filename} headers"
            )
        if line[0].isspace():
            raise ValueError(
                f"Header continuation line is not allowed in prepared {filename}"
            )
        if ":" not in line:
            raise ValueError(f"Malformed header line in prepared {filename}")
        key, val = line.split(":", 1)
        if not key or not _HEADER_FIELD_NAME_RE.fullmatch(key):
            raise ValueError(
                f"Invalid header field name in prepared {filename}: {key!r}"
            )
        headers.setdefault(key.lower(), []).append(val.strip())
    return headers


def _resolve_dist_info_payloads(
    project: dict[str, Any], metadata_directory: str | None
) -> tuple[bytes, bytes]:
    if metadata_directory is None:
        return _metadata_bytes(project), _wheel_bytes()
    dist_info = _dist_info_dir(project)
    meta_base = Path(metadata_directory)
    if meta_base.is_symlink():
        raise ValueError("Symlinked metadata_directory is not allowed")
    if not meta_base.is_dir():
        raise FileNotFoundError(f"Prepared metadata_directory not found: {meta_base}")
    meta_dir = meta_base if meta_base.name == dist_info else meta_base / dist_info
    _assert_no_symlink_components(meta_base, meta_dir, label="metadata_directory")
    if not meta_dir.is_dir():
        raise FileNotFoundError(f"Prepared dist-info directory not found: {meta_dir}")
    resolved_meta_dir = meta_dir.resolve()
    payloads: list[bytes] = []
    for filename in ("METADATA", "WHEEL"):
        entry_path = meta_dir / filename
        if entry_path.is_symlink():
            raise ValueError(
                f"Symlinked prepared metadata file is not allowed: {filename}"
            )
        if not entry_path.is_file():
            raise FileNotFoundError(f"Prepared metadata file missing: {filename}")
        entry_path.resolve().relative_to(resolved_meta_dir)
        raw = entry_path.read_bytes()
        headers = _parse_strict_headers(raw, filename)
        if filename == "METADATA":
            expected_headers = _parse_strict_headers(_metadata_bytes(project), "METADATA")
            if headers != expected_headers:
                raise ValueError(
                    "Prepared METADATA headers must match pyproject.toml exactly"
                )
        elif filename == "WHEEL":
            expected_wheel_headers = _parse_strict_headers(_wheel_bytes(), "WHEEL")
            if headers != expected_wheel_headers:
                raise ValueError(
                    "Prepared WHEEL headers must match backend wheel metadata exactly"
                )
        payloads.append(raw)
    return payloads[0], payloads[1]


def _write_dist_info(metadata_directory: str, project: dict[str, Any]) -> str:
    meta_base = Path(metadata_directory)
    if meta_base.is_symlink():
        raise ValueError("Symlinked metadata_directory is not allowed")
    meta_base.mkdir(parents=True, exist_ok=True)
    if not meta_base.is_dir():
        raise ValueError("metadata_directory must be a directory")
    resolved_base = meta_base.resolve()
    dist_info = _dist_info_dir(project)
    out_dir = meta_base / dist_info
    if out_dir.is_symlink():
        raise ValueError("Symlinked dist-info output directory is not allowed")
    out_dir.mkdir(parents=True, exist_ok=True)
    out_dir.resolve().relative_to(resolved_base)
    for filename, data in (
        ("METADATA", _metadata_bytes(project)),
        ("WHEEL", _wheel_bytes()),
    ):
        dest = out_dir / filename
        if dest.is_symlink():
            raise ValueError(f"Symlinked metadata output file is not allowed: {filename}")
        fd, tmp_name = tempfile.mkstemp(dir=out_dir, suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            if dest.is_symlink():
                raise ValueError(
                    f"Symlinked metadata output file is not allowed: {filename}"
                )
            os.replace(tmp_name, dest)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise
    return dist_info


def get_requires_for_build_wheel(
    config_settings: dict[str, Any] | None = None,
) -> list[str]:
    del config_settings
    return []


def get_requires_for_build_editable(
    config_settings: dict[str, Any] | None = None,
) -> list[str]:
    del config_settings
    return []


def prepare_metadata_for_build_wheel(
    metadata_directory: str, config_settings: dict[str, Any] | None = None
) -> str:
    del config_settings
    return _write_dist_info(metadata_directory, _load_project_metadata())


def prepare_metadata_for_build_editable(
    metadata_directory: str, config_settings: dict[str, Any] | None = None
) -> str:
    del config_settings
    return _write_dist_info(metadata_directory, _load_project_metadata())


def build_wheel(
    wheel_directory: str,
    config_settings: dict[str, Any] | None = None,
    metadata_directory: str | None = None,
) -> str:
    del config_settings
    project = _load_project_metadata()
    dist_info = _dist_info_dir(project)
    wheel_name = _wheel_filename(project)
    entries = _collect_package_files()
    meta_bytes, wheel_bytes = _resolve_dist_info_payloads(project, metadata_directory)
    entries[f"{dist_info}/METADATA"] = meta_bytes
    entries[f"{dist_info}/WHEEL"] = wheel_bytes
    _write_deterministic_wheel(
        Path(wheel_directory) / wheel_name, entries, f"{dist_info}/RECORD"
    )
    return wheel_name


def _render_editable_root_init(src_posix: str, pkg_root_posix: str) -> bytes:
    src_lit = repr(src_posix)
    root_lit = repr(pkg_root_posix)
    body = (
        '"""Editable namespace redirect for munbon_canal.flow (no .pth on sys.path)."""\n'
        "from __future__ import annotations\n\n"
        "import os\n\n"
        f"_EDITABLE_SOURCE_DIR = {src_lit}\n"
        f"_EDITABLE_PACKAGE_ROOT = {root_lit}\n"
        "__path__ = [_EDITABLE_SOURCE_DIR, os.path.dirname(__file__)]\n"
        '__all__ = ["FlowRuntime", "create_app"]\n\n\n'
        "def __getattr__(name: str):\n"
        '    if name == "create_app":\n'
        "        from .app_factory import create_app\n"
        "        return create_app\n"
        '    if name == "FlowRuntime":\n'
        "        from .runtime import FlowRuntime\n"
        "        return FlowRuntime\n"
        '    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")\n'
    )
    return body.encode("utf-8")


def _render_editable_subpkg_init(sub_posix: str) -> bytes:
    sub_lit = repr(sub_posix)
    body = (
        '"""Editable subpackage redirect (no .pth on sys.path)."""\n'
        f"__path__ = [{sub_lit}]\n"
    )
    return body.encode("utf-8")


def build_editable(
    wheel_directory: str,
    config_settings: dict[str, Any] | None = None,
    metadata_directory: str | None = None,
) -> str:
    del config_settings
    project = _load_project_metadata()
    _collect_package_files()
    pkg_name, source_dir_rel, subpackages, _extra = _load_packaging_config()
    pkg_prefix = "/".join(pkg_name.split("."))
    src_posix = (PACKAGE_ROOT / source_dir_rel).resolve().as_posix()
    root_posix = PACKAGE_ROOT.resolve().as_posix()
    _reject_crlf(src_posix, "Source directory path")
    _reject_crlf(root_posix, "Package root path")

    dist_info = _dist_info_dir(project)
    wheel_name = _wheel_filename(project)
    meta_bytes, wheel_bytes = _resolve_dist_info_payloads(project, metadata_directory)
    forbidden_ns_inits = _namespace_init_members(pkg_name)
    entries: dict[str, bytes] = {}
    _insert_member(
        entries,
        f"{pkg_prefix}/__init__.py",
        _render_editable_root_init(src_posix, root_posix),
        forbidden_ns_inits,
    )
    for sub_name, sub_dir_rel in sorted(subpackages.items()):
        sub_posix = (PACKAGE_ROOT / sub_dir_rel).resolve().as_posix()
        _reject_crlf(sub_posix, f"Subpackage path {sub_name}")
        _insert_member(
            entries,
            f"{pkg_prefix}/{sub_name}/__init__.py",
            _render_editable_subpkg_init(sub_posix),
            forbidden_ns_inits,
        )
    entries[f"{dist_info}/METADATA"] = meta_bytes
    entries[f"{dist_info}/WHEEL"] = wheel_bytes
    _write_deterministic_wheel(
        Path(wheel_directory) / wheel_name, entries, f"{dist_info}/RECORD"
    )
    return wheel_name
