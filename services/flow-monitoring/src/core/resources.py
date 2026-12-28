"""cwd-independent three-layout resource resolution for munbon_canal.flow.

Supports standalone checkout (``src.*``), editable install (``_EDITABLE_PACKAGE_ROOT``),
and regular wheel install (flattened ``munbon_canal/flow/``) without falling back
across layouts or consulting the current working directory for package-owned files.
"""

from __future__ import annotations

from pathlib import Path
import sys
from typing import Literal

LayoutMode = Literal["editable", "wheel", "standalone"]

ALLOWED_CONFIG_JSONS: frozenset[str] = frozenset(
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

DEFAULT_MODEL_RELEASE_REL = Path("data") / "model-releases" / "engineering-prior-v5-v1.json"
DEFAULT_PREDICTION_ENGINE_DESCRIPTOR_REL = (
    Path("data") / "prediction-engine" / "prediction-engine-v1.json"
)


def _top_domain_module() -> object | None:
    if not __package__:
        return None
    top_name = __package__.rsplit(".", 1)[0]
    return sys.modules.get(top_name)


def flow_layout_mode() -> LayoutMode:
    """Return the active layout mode: ``editable``, ``wheel``, or ``standalone``."""
    top_mod = _top_domain_module()
    editable_root = getattr(top_mod, "_EDITABLE_PACKAGE_ROOT", None)
    if isinstance(editable_root, str) and editable_root:
        return "editable"
    here = Path(__file__).resolve()
    if here.parents[1].name != "src":
        return "wheel"
    return "standalone"


def flow_package_root() -> Path:
    """Return the active Python source root (``src/`` or installed ``munbon_canal/flow/``)."""
    top_mod = _top_domain_module()
    editable_src = getattr(top_mod, "_EDITABLE_SOURCE_DIR", None)
    if isinstance(editable_src, str) and editable_src:
        return Path(editable_src).resolve()
    return Path(__file__).resolve().parents[1]


def flow_data_root() -> Path:
    """Return the active root owning ``data/`` and ``requirements.txt``."""
    top_mod = _top_domain_module()
    editable_root = getattr(top_mod, "_EDITABLE_PACKAGE_ROOT", None)
    if isinstance(editable_root, str) and editable_root:
        return Path(editable_root).resolve()
    here = Path(__file__).resolve()
    if here.parents[1].name != "src":
        return here.parents[1]
    return here.parents[2]


def _assert_no_symlink_components(base: Path, target: Path, *, label: str) -> None:
    if base.is_symlink():
        raise ValueError(f"Symlinked package root is not allowed: {label}")
    rel = target.relative_to(base)
    current = base
    for part in rel.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"Symlinked resource is not allowed: {label}")


def _assert_contained_regular_file(
    base: Path, target: Path, *, label: str, must_exist: bool = True
) -> Path:
    resolved_base = base.resolve()
    try:
        _assert_no_symlink_components(base, target, label=label)
    except ValueError:
        raise ValueError(f"Resource escapes or symlinks outside package root: {label}") from None
    resolved_target = target.resolve()
    try:
        resolved_target.relative_to(resolved_base)
    except ValueError as exc:
        raise ValueError(f"Resource escapes package root: {label}") from exc
    if must_exist and not resolved_target.is_file():
        raise FileNotFoundError(f"Packaged resource not found: {label}")
    return resolved_target


def flow_config_path(filename: str) -> Path:
    """Return the validated absolute path for one of the 7 canonical config JSONs."""
    if (
        not isinstance(filename, str)
        or "/" in filename
        or "\\" in filename
        or ".." in filename
        or filename not in ALLOWED_CONFIG_JSONS
    ):
        raise ValueError(f"Config resource is not allowlisted: {filename!r}")
    pkg_root = flow_package_root()
    return _assert_contained_regular_file(
        pkg_root,
        pkg_root / "config" / filename,
        label=f"config/{filename}",
    )


def default_model_release_path() -> Path:
    """Return the packaged default engineering-prior model release path."""
    data_root = flow_data_root()
    return _assert_contained_regular_file(
        data_root,
        data_root / DEFAULT_MODEL_RELEASE_REL,
        label=DEFAULT_MODEL_RELEASE_REL.as_posix(),
    )


def default_prediction_engine_descriptor_path() -> Path:
    """Return the packaged prediction-engine descriptor path."""
    data_root = flow_data_root()
    return _assert_contained_regular_file(
        data_root,
        data_root / DEFAULT_PREDICTION_ENGINE_DESCRIPTOR_REL,
        label=DEFAULT_PREDICTION_ENGINE_DESCRIPTOR_REL.as_posix(),
    )


def resolve_configured_data_path(raw_path: str, *, must_exist: bool = True) -> Path:
    """Resolve an explicitly configured data path (relative paths anchor to ``flow_data_root``)."""
    candidate = Path(raw_path)
    if candidate.is_absolute():
        return candidate
    if ".." in candidate.parts:
        raise ValueError(f"Relative data path must not traverse upward: {raw_path!r}")
    return _assert_contained_regular_file(
        flow_data_root(),
        flow_data_root() / candidate,
        label=raw_path,
        must_exist=must_exist,
    )


__all__ = [
    "ALLOWED_CONFIG_JSONS",
    "DEFAULT_MODEL_RELEASE_REL",
    "DEFAULT_PREDICTION_ENGINE_DESCRIPTOR_REL",
    "LayoutMode",
    "default_model_release_path",
    "default_prediction_engine_descriptor_path",
    "flow_config_path",
    "flow_data_root",
    "flow_layout_mode",
    "flow_package_root",
    "resolve_configured_data_path",
]
