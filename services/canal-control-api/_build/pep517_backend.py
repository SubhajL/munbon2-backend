"""Hardened stdlib-only PEP 517 and PEP 660 build backend.

Produces deterministic pure-Python wheels and editable ``.pth`` wheels without
requiring setuptools, wheel, or network access. Supports an allowlisted
``[tool.munbon_packaging]`` table so domain packages can opt in to shipping
non-Python configuration/SQL resources verified independently of ``cwd``.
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
SRC_DIR = PACKAGE_ROOT / "src"
FIXED_ZIP_DATE = (1980, 1, 1, 0, 0, 0)
EXCLUDED_FILENAMES = frozenset({".DS_Store"})
EXCLUDED_SUFFIXES = frozenset({".pyc", ".pyo"})
_ALLOWED_PACKAGING_KEYS = frozenset({"package_name", "extra_data"})
_SAFE_DIST_NAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$")
_SAFE_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+!-]*$")
_SAFE_PACKAGE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")


def _normalize_dist_name(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name).lower()


def _reject_crlf(value: str, label: str) -> str:
    if "\r" in value or "\n" in value:
        raise ValueError(f"{label} must not contain newline characters")
    return value


def _assert_no_symlink_components(base: Path, target: Path, *, label: str) -> None:
    """Reject symlinks on every path component from ``base`` (inclusive) through ``target``."""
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


def _load_packaging_config() -> tuple[str, tuple[str, ...]]:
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
        raise ValueError("[tool.munbon_packaging].package_name must be a valid Python package name")
    raw_extra = pkg_cfg.get("extra_data", [])
    if not isinstance(raw_extra, list) or not all(
        isinstance(item, str) and item.strip() for item in raw_extra
    ):
        raise ValueError("[tool.munbon_packaging].extra_data must be a list of non-empty strings")
    extra_data: list[str] = []
    seen: set[str] = set()
    for item in raw_extra:
        _reject_crlf(item, "extra_data entry")
        if "\\" in item or "\x00" in item:
            raise ValueError(f"Unsafe extra_data path: {item!r}")
        rel = Path(item)
        if rel.is_absolute() or ".." in rel.parts or not rel.parts:
            raise ValueError(f"Unsafe extra_data path: {item!r}")
        normalized = rel.as_posix()
        if normalized in seen:
            raise ValueError(f"Duplicate extra_data path: {normalized!r}")
        seen.add(normalized)
        extra_data.append(normalized)
    return pkg_name, tuple(extra_data)


def _metadata_bytes(project: dict[str, Any]) -> bytes:
    name = _reject_crlf(str(project["name"]), "[project].name")
    version = _reject_crlf(str(project["version"]), "[project].version")
    lines = [
        "Metadata-Version: 2.1",
        f"Name: {name}",
        f"Version: {version}",
    ]
    summary = project.get("description")
    if isinstance(summary, str):
        _reject_crlf(summary, "[project].description")
        if summary.strip():
            lines.append(f"Summary: {summary.strip()}")
    requires_python = project.get("requires-python")
    if isinstance(requires_python, str):
        _reject_crlf(requires_python, "[project].requires-python")
        if requires_python.strip():
            lines.append(f"Requires-Python: {requires_python.strip()}")
    dependencies = project.get("dependencies", [])
    if not isinstance(dependencies, list):
        raise ValueError("[project].dependencies must be a list")
    for dep in dependencies:
        if not isinstance(dep, str) or not dep.strip():
            raise ValueError("Each dependency must be a non-empty string")
        _reject_crlf(dep, "dependency")
        lines.append(f"Requires-Dist: {dep.strip()}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _wheel_bytes() -> bytes:
    return (
        "Wheel-Version: 1.0\n"
        "Generator: pep517_backend\n"
        "Root-Is-Purelib: true\n"
        "Tag: py3-none-any\n"
    ).encode("utf-8")


def _dist_info_dir(project: dict[str, Any]) -> str:
    norm = _normalize_dist_name(str(project["name"]))
    return f"{norm}-{project['version']}.dist-info"


def _wheel_filename(project: dict[str, Any]) -> str:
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


def _write_deterministic_wheel(
    wheel_path: Path, entries: dict[str, bytes], record_path: str
) -> None:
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


def _insert_member(entries: dict[str, bytes], member: str, payload: bytes) -> None:
    if member in entries:
        raise ValueError(f"Duplicate archive member collision: {member!r}")
    entries[member] = payload


def _collect_tree(root_dir: Path, base_dir: Path, member_prefix: str = "") -> dict[str, bytes]:
    _assert_no_symlink_components(PACKAGE_ROOT, root_dir, label=str(root_dir))
    if not root_dir.is_dir():
        raise FileNotFoundError(f"Expected directory not found: {root_dir}")
    resolved_base = base_dir.resolve()
    entries: dict[str, bytes] = {}
    for root, dirnames, filenames in os.walk(root_dir, followlinks=False):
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
                resolved_file.relative_to(resolved_base)
            except ValueError as exc:
                raise ValueError(f"File escapes package root: {file_path}") from exc
            rel = file_path.relative_to(base_dir)
            if any(part in ("..", "") for part in rel.parts):
                raise ValueError(f"Unsafe archive member path: {rel}")
            member = f"{member_prefix}{rel.as_posix()}"
            member.encode("utf-8")
            _insert_member(entries, member, file_path.read_bytes())
    return entries


def _collect_package_files() -> dict[str, bytes]:
    pkg_name, extra_data = _load_packaging_config()
    _assert_no_symlink_components(PACKAGE_ROOT, SRC_DIR, label="src")
    pkg_parts = pkg_name.split(".")
    pkg_rel = Path(*pkg_parts)
    pkg_dir = SRC_DIR / pkg_rel
    _assert_no_symlink_components(PACKAGE_ROOT, pkg_dir, label=pkg_name)
    if not pkg_dir.is_dir():
        raise FileNotFoundError(f"Expected package directory not found: {pkg_dir}")

    entries: dict[str, bytes] = {}
    # Collect parent __init__.py files when dotted package uses regular parent packages.
    for depth in range(1, len(pkg_parts)):
        parent_init = SRC_DIR / Path(*pkg_parts[:depth]) / "__init__.py"
        if parent_init.is_symlink():
            raise ValueError(f"Symlinked file is not allowed: {parent_init}")
        if parent_init.is_file():
            member = parent_init.relative_to(SRC_DIR).as_posix()
            _insert_member(entries, member, parent_init.read_bytes())

    for member, payload in _collect_tree(pkg_dir, SRC_DIR).items():
        _insert_member(entries, member, payload)

    resolved_root = PACKAGE_ROOT.resolve()
    for rel_posix in extra_data:
        target = PACKAGE_ROOT / rel_posix
        _assert_no_symlink_components(PACKAGE_ROOT, target, label=rel_posix)
        if not target.exists():
            raise FileNotFoundError(f"Allowlisted extra_data path missing: {target}")
        resolved_target = target.resolve()
        try:
            resolved_target.relative_to(resolved_root)
        except ValueError as exc:
            raise ValueError(f"extra_data escapes package root: {target}") from exc
        if target.is_dir():
            for member, payload in _collect_tree(
                target, PACKAGE_ROOT, f"{pkg_rel.as_posix()}/"
            ).items():
                _insert_member(entries, member, payload)
        elif target.is_file():
            if target.name in EXCLUDED_FILENAMES or target.suffix in EXCLUDED_SUFFIXES:
                continue
            member = f"{pkg_rel.as_posix()}/{rel_posix}"
            member.encode("utf-8")
            _insert_member(entries, member, target.read_bytes())
        else:
            raise ValueError(f"Non-regular extra_data entry is not allowed: {target}")
    return entries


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
    # Support both PEP 517 prepared .dist-info dir and parent directory forms.
    meta_dir = meta_base if meta_base.name == dist_info else meta_base / dist_info
    _assert_no_symlink_components(meta_base, meta_dir, label="metadata_directory")
    if not meta_dir.is_dir():
        raise FileNotFoundError(f"Prepared dist-info directory not found: {meta_dir}")
    resolved_meta_dir = meta_dir.resolve()
    payloads: list[bytes] = []
    for filename in ("METADATA", "WHEEL"):
        entry_path = meta_dir / filename
        if entry_path.is_symlink():
            raise ValueError(f"Symlinked prepared metadata file is not allowed: {filename}")
        if not entry_path.is_file():
            raise FileNotFoundError(f"Prepared metadata file missing: {filename}")
        try:
            entry_path.resolve().relative_to(resolved_meta_dir)
        except ValueError as exc:
            raise ValueError(f"Prepared metadata file escapes metadata_directory: {filename}") from exc
        payloads.append(entry_path.read_bytes())
    return payloads[0], payloads[1]


def _write_dist_info(metadata_directory: str, project: dict[str, Any]) -> str:
    dist_info = _dist_info_dir(project)
    out_dir = Path(metadata_directory) / dist_info
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "METADATA").write_bytes(_metadata_bytes(project))
    (out_dir / "WHEEL").write_bytes(_wheel_bytes())
    return dist_info


def get_requires_for_build_wheel(config_settings: dict[str, Any] | None = None) -> list[str]:
    del config_settings
    return []


def get_requires_for_build_editable(config_settings: dict[str, Any] | None = None) -> list[str]:
    del config_settings
    return []


def prepare_metadata_for_build_wheel(
    metadata_directory: str, config_settings: dict[str, Any] | None = None
) -> str:
    del config_settings
    project = _load_project_metadata()
    return _write_dist_info(metadata_directory, project)


def prepare_metadata_for_build_editable(
    metadata_directory: str, config_settings: dict[str, Any] | None = None
) -> str:
    del config_settings
    project = _load_project_metadata()
    return _write_dist_info(metadata_directory, project)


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
        Path(wheel_directory) / wheel_name,
        entries,
        f"{dist_info}/RECORD",
    )
    return wheel_name


def build_editable(
    wheel_directory: str,
    config_settings: dict[str, Any] | None = None,
    metadata_directory: str | None = None,
) -> str:
    del config_settings
    project = _load_project_metadata()
    # Run the same full preflight validation as build_wheel so editable builds fail identically.
    _collect_package_files()
    dist_info = _dist_info_dir(project)
    wheel_name = _wheel_filename(project)
    norm_name = _normalize_dist_name(str(project["name"]))
    src_posix = SRC_DIR.resolve().as_posix()
    _reject_crlf(src_posix, "Source directory path")
    meta_bytes, wheel_bytes = _resolve_dist_info_payloads(project, metadata_directory)
    entries: dict[str, bytes] = {
        f"{norm_name}.pth": f"{src_posix}\n".encode("utf-8"),
        f"{dist_info}/METADATA": meta_bytes,
        f"{dist_info}/WHEEL": wheel_bytes,
    }
    _write_deterministic_wheel(
        Path(wheel_directory) / wheel_name,
        entries,
        f"{dist_info}/RECORD",
    )
    return wheel_name
