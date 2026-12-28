"""Hardened stdlib-only PEP 517 and PEP 660 build backend.

Produces deterministic pure-Python wheels and editable `.pth` wheels without
requiring setuptools, wheel, or network access.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import os
from pathlib import Path
import re
import tempfile
import tomllib
import zipfile


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PACKAGE_ROOT / "src"
PACKAGE_NAME = "water_planning_core"
FIXED_ZIP_DATE = (1980, 1, 1, 0, 0, 0)
EXCLUDED_FILENAMES = frozenset({".DS_Store"})
EXCLUDED_SUFFIXES = frozenset({".pyc", ".pyo"})
_SAFE_DIST_NAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$")
_SAFE_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+!-]*$")
_SAFE_EXTRA_NAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$")


def _reject_ctrl(value: str, label: str) -> str:
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise ValueError(f"{label} must not contain control characters")
    return value


def _normalize_dist_name(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name).lower()


def _load_project_metadata() -> dict[str, object]:
    pyproject_path = PACKAGE_ROOT / "pyproject.toml"
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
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


def _metadata_bytes(project: dict[str, object]) -> bytes:
    name = _reject_ctrl(str(project["name"]), "[project].name")
    version = _reject_ctrl(str(project["version"]), "[project].version")
    lines = [
        "Metadata-Version: 2.1",
        f"Name: {name}",
        f"Version: {version}",
    ]
    summary = project.get("description")
    if isinstance(summary, str):
        summary_clean = _reject_ctrl(summary, "[project].description").strip()
        if summary_clean:
            lines.append(f"Summary: {summary_clean}")
    requires_python = project.get("requires-python")
    if isinstance(requires_python, str):
        req_py_clean = _reject_ctrl(requires_python, "[project].requires-python").strip()
        if req_py_clean:
            lines.append(f"Requires-Python: {req_py_clean}")
    dependencies = project.get("dependencies", [])
    if not isinstance(dependencies, list):
        raise ValueError("[project].dependencies must be a list")
    for dep in dependencies:
        if not isinstance(dep, str):
            raise ValueError("Each dependency must be a non-empty string")
        dep_clean = _reject_ctrl(dep, "dependency").strip()
        if not dep_clean:
            raise ValueError("Each dependency must be a non-empty string")
        lines.append(f"Requires-Dist: {dep_clean}")
    optional_deps = project.get("optional-dependencies", {})
    if not isinstance(optional_deps, dict):
        raise ValueError("[project.optional-dependencies] must be a table")
    for extra in sorted(optional_deps.keys()):
        if not isinstance(extra, str) or not _SAFE_EXTRA_NAME_RE.fullmatch(extra):
            raise ValueError(f"Invalid optional-dependencies extra name: {extra!r}")
        _reject_ctrl(extra, "extra")
        req_list = optional_deps[extra]
        if not isinstance(req_list, list):
            raise ValueError(f"optional-dependencies.{extra} must be a list")
        lines.append(f"Provides-Extra: {extra}")
        for raw_req in req_list:
            if not isinstance(raw_req, str):
                raise ValueError(f"Each dependency in extra {extra!r} must be a non-empty string")
            req = _reject_ctrl(raw_req, f"optional-dependencies.{extra}").strip()
            if not req:
                raise ValueError(f"Each dependency in extra {extra!r} must be a non-empty string")
            if ";" in req:
                if req.count(";") > 1:
                    raise ValueError(
                        f"Malformed optional-dependencies marker in extra {extra!r}"
                    )
                spec, marker = req.split(";", 1)
                if not spec.strip() or not marker.strip():
                    raise ValueError(
                        f"Malformed optional-dependencies marker in extra {extra!r}"
                    )
                lines.append(
                    f'Requires-Dist: {spec.strip()} ; ({marker.strip()}) and extra == "{extra}"'
                )
            else:
                lines.append(f'Requires-Dist: {req} ; extra == "{extra}"')
    return ("\n".join(lines) + "\n").encode("utf-8")


def _wheel_bytes() -> bytes:
    return (
        "Wheel-Version: 1.0\n"
        "Generator: pep517_backend\n"
        "Root-Is-Purelib: true\n"
        "Tag: py3-none-any\n"
    ).encode("utf-8")


def _dist_info_dir(project: dict[str, object]) -> str:
    norm = _normalize_dist_name(str(project["name"]))
    return f"{norm}-{project['version']}.dist-info"


def _wheel_filename(project: dict[str, object]) -> str:
    norm = _normalize_dist_name(str(project["name"]))
    return f"{norm}-{project['version']}-py3-none-any.whl"


def _record_bytes(entries: dict[str, bytes], record_path: str) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    for member in sorted((*entries.keys(), record_path)):
        if member == record_path:
            writer.writerow([member, "", ""])
            continue
        payload = entries[member]
        digest = (
            "sha256="
            + base64.urlsafe_b64encode(hashlib.sha256(payload).digest())
            .rstrip(b"=")
            .decode("ascii")
        )
        writer.writerow([member, digest, str(len(payload))])
    return buf.getvalue().encode("utf-8")


def _write_deterministic_wheel(wheel_path: Path, entries: dict[str, bytes], record_path: str) -> None:
    all_entries = dict(entries)
    all_entries[record_path] = _record_bytes(entries, record_path)
    fd, tmp_name = tempfile.mkstemp(
        dir=wheel_path.parent,
        prefix=f".{wheel_path.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        os.close(fd)
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for member in sorted(all_entries.keys()):
                info = zipfile.ZipInfo(filename=member, date_time=FIXED_ZIP_DATE)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.create_system = 3
                info.external_attr = 0o644 << 16
                zf.writestr(info, all_entries[member])
        os.replace(tmp_path, wheel_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _collect_package_files() -> dict[str, bytes]:
    pkg_dir = SRC_DIR / PACKAGE_NAME
    if pkg_dir.is_symlink():
        raise ValueError(f"Package directory must not be a symlink: {pkg_dir}")
    if not pkg_dir.is_dir():
        raise FileNotFoundError(f"Expected package directory not found: {pkg_dir}")
    resolved_pkg = pkg_dir.resolve()
    entries: dict[str, bytes] = {}
    for root, dirnames, filenames in os.walk(pkg_dir, followlinks=False):
        root_path = Path(root)
        for dirname in sorted(dirnames):
            dir_path = root_path / dirname
            if dir_path.is_symlink():
                raise ValueError(f"Symlinked directory is not allowed: {dir_path}")
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        for filename in sorted(filenames):
            if filename in EXCLUDED_FILENAMES or Path(filename).suffix in EXCLUDED_SUFFIXES:
                continue
            file_path = root_path / filename
            if file_path.is_symlink():
                raise ValueError(f"Symlinked file is not allowed: {file_path}")
            if not file_path.is_file():
                raise ValueError(f"Non-regular file is not allowed: {file_path}")
            resolved_file = file_path.resolve()
            try:
                resolved_file.relative_to(resolved_pkg)
            except ValueError as exc:
                raise ValueError(f"File escapes package directory: {file_path}") from exc
            rel = file_path.relative_to(SRC_DIR)
            if any(part in ("..", "") for part in rel.parts):
                raise ValueError(f"Unsafe archive member path: {rel}")
            member = rel.as_posix()
            member.encode("utf-8")
            entries[member] = file_path.read_bytes()
    return entries


def _write_dist_info(metadata_directory: str, project: dict[str, object]) -> str:
    dist_info = _dist_info_dir(project)
    out_dir = Path(metadata_directory) / dist_info
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "METADATA").write_bytes(_metadata_bytes(project))
    (out_dir / "WHEEL").write_bytes(_wheel_bytes())
    return dist_info


def get_requires_for_build_wheel(
    config_settings: dict[str, object] | None = None,
) -> list[str]:
    del config_settings
    return []


def get_requires_for_build_editable(
    config_settings: dict[str, object] | None = None,
) -> list[str]:
    del config_settings
    return []


def prepare_metadata_for_build_wheel(
    metadata_directory: str,
    config_settings: dict[str, object] | None = None,
) -> str:
    del config_settings
    project = _load_project_metadata()
    return _write_dist_info(metadata_directory, project)


def prepare_metadata_for_build_editable(
    metadata_directory: str,
    config_settings: dict[str, object] | None = None,
) -> str:
    del config_settings
    project = _load_project_metadata()
    return _write_dist_info(metadata_directory, project)


def build_wheel(
    wheel_directory: str,
    config_settings: dict[str, object] | None = None,
    metadata_directory: str | None = None,
) -> str:
    del config_settings, metadata_directory
    project = _load_project_metadata()
    dist_info = _dist_info_dir(project)
    wheel_name = _wheel_filename(project)
    entries = _collect_package_files()
    entries[f"{dist_info}/METADATA"] = _metadata_bytes(project)
    entries[f"{dist_info}/WHEEL"] = _wheel_bytes()
    _write_deterministic_wheel(
        Path(wheel_directory) / wheel_name,
        entries,
        f"{dist_info}/RECORD",
    )
    return wheel_name


def build_editable(
    wheel_directory: str,
    config_settings: dict[str, object] | None = None,
    metadata_directory: str | None = None,
) -> str:
    del config_settings, metadata_directory
    project = _load_project_metadata()
    dist_info = _dist_info_dir(project)
    wheel_name = _wheel_filename(project)
    norm_name = _normalize_dist_name(str(project["name"]))
    src_posix = SRC_DIR.resolve().as_posix()
    if "\n" in src_posix or "\r" in src_posix:
        raise ValueError("Source directory path cannot contain newline characters")
    entries: dict[str, bytes] = {
        f"{norm_name}.pth": f"{src_posix}\n".encode("utf-8"),
        f"{dist_info}/METADATA": _metadata_bytes(project),
        f"{dist_info}/WHEEL": _wheel_bytes(),
    }
    _write_deterministic_wheel(
        Path(wheel_directory) / wheel_name,
        entries,
        f"{dist_info}/RECORD",
    )
    return wheel_name
