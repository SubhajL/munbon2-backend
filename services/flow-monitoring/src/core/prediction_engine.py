"""Content-addressed identity of the running prediction ENGINE (PR 4.4b-1).

The engine descriptor pins the exact bytes of the prediction closure — the
ordered manifest of source files whose behaviour defines a prediction run —
into one deterministic, reproducible fingerprint. It is derived from file
bytes ALONE: no git state, branch, timestamp, or dirty-checkout ever enters
it, so a clean rebuild of the same tree yields a byte-identical descriptor.

The descriptor rides into a model snapshot (schema v3), so an engine change
changes the snapshot id and therefore the identity-v2 prediction run id: a
prediction produced by different engine bytes can never collide with one
produced by these bytes. Canonicalization is the SAME `content_hash` /
`canonical_json_bytes` used by the snapshot and run identity — never a second
copy.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import stat
from typing import Callable, Literal, Mapping

from .demand_contract import content_hash
from .prediction_repository import canonical_json_bytes
from .resources import flow_data_root, flow_layout_mode, flow_package_root

__all__ = [
    "DescriptorVerificationResult",
    "PredictionEngineError",
    "PREDICTION_ENGINE_ID",
    "PREDICTION_ENGINE_SCHEMA_VERSION",
    "PREDICTION_ENGINE_SEMANTIC_CONTRACT_VERSION",
    "PREDICTION_ENGINE_MANIFEST",
    "PREDICTION_ENGINE_MANIFEST_PREFIX",
    "PREDICTION_ENGINE_DESCRIPTOR_FIELDS",
    "build_prediction_engine_descriptor",
    "build_prediction_engine_descriptor_from_package",
    "descriptor_from_build_digest",
    "load_prediction_engine_descriptor",
    "validate_prediction_engine_descriptor",
    "verify_prediction_engine_descriptor",
    "engine_identity_fields",
]

PREDICTION_ENGINE_ID = "munbon.flow-monitoring.network-transient"
PREDICTION_ENGINE_SCHEMA_VERSION = 1
PREDICTION_ENGINE_SEMANTIC_CONTRACT_VERSION = 1

# The EXACT prediction-behaviour closure, relative to the service root, in a
# FIXED sorted order. Any edit to one of these files re-fingerprints the
# engine; nothing outside it is part of the pinned identity.
PREDICTION_ENGINE_MANIFEST: tuple[str, ...] = tuple(
    sorted(
        (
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
    )
)

# Domain separation so this digest can never be confused with another sha256
# over JSON (run identity, artifact bytes, model release).
PREDICTION_ENGINE_MANIFEST_PREFIX = b"flow-monitoring:prediction-engine-manifest:v1\n"

# The four content-addressed fields; content_hash is computed OVER these.
PREDICTION_ENGINE_DESCRIPTOR_FIELDS = (
    "schema_version",
    "engine_id",
    "semantic_contract_version",
    "build_digest",
)
_DESCRIPTOR_KEYS = frozenset(PREDICTION_ENGINE_DESCRIPTOR_FIELDS) | {"content_hash"}
_SHA256_HEX = tuple("0123456789abcdef")


class PredictionEngineError(ValueError):
    """The prediction engine descriptor is missing, malformed, or drifted."""

    def __init__(self, message: str, *, reason: str | None = None) -> None:
        super().__init__(message)
        self.reason = reason


def _open_regular_file_bytes(file_path: Path) -> bytes:
    """Safely read a regular non-symlink file without blocking on FIFOs/devices."""
    pre = os.lstat(file_path)
    if stat.S_ISLNK(pre.st_mode) or not stat.S_ISREG(pre.st_mode):
        raise OSError("target is not a regular file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(file_path, flags)
    try:
        post = os.fstat(fd)
        if not stat.S_ISREG(post.st_mode):
            raise OSError("opened target is not a regular file")
        if (post.st_dev, post.st_ino) != (pre.st_dev, pre.st_ino):
            raise OSError("target changed during open")
        chunks: list[bytes] = []
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _read_manifest_file_bytes(root: Path, file_path: Path) -> bytes:
    """Read a manifest file below ``root``, rejecting any intermediate symlink component."""
    resolved_root = Path(root).resolve()
    try:
        rel = file_path.relative_to(Path(root))
    except ValueError:
        try:
            rel = file_path.relative_to(resolved_root)
        except ValueError:
            raise PredictionEngineError("manifest_unreadable", reason="manifest_unreadable") from None
    parts = rel.parts
    if not parts or ".." in parts:
        raise PredictionEngineError("manifest_unreadable", reason="manifest_unreadable")

    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    use_dir_fd = hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW")
    current = resolved_root
    for part in parts[:-1]:
        current = current / part
        st = os.lstat(current)
        if stat.S_ISLNK(st.st_mode):
            raise PredictionEngineError("manifest_symlink", reason="manifest_symlink")
        if not stat.S_ISDIR(st.st_mode):
            raise PredictionEngineError("manifest_unreadable", reason="manifest_unreadable")
    leaf = current / parts[-1]
    leaf_st = os.lstat(leaf)
    if stat.S_ISLNK(leaf_st.st_mode):
        raise PredictionEngineError("manifest_symlink", reason="manifest_symlink")
    if not stat.S_ISREG(leaf_st.st_mode):
        raise PredictionEngineError("manifest_unreadable", reason="manifest_unreadable")

    if not use_dir_fd:
        leaf.resolve().relative_to(resolved_root)
        return _open_regular_file_bytes(leaf)

    # Traverse below trusted resolved_root with dir_fd + O_NOFOLLOW to defeat component races.
    dir_fd = os.open(resolved_root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        for part in parts[:-1]:
            try:
                next_fd = os.open(part, dir_flags, dir_fd=dir_fd)
            except OSError as exc:
                import errno

                if exc.errno == errno.ELOOP:
                    raise PredictionEngineError("manifest_symlink", reason="manifest_symlink") from None
                raise
            old_fd = dir_fd
            dir_fd = next_fd
            os.close(old_fd)
        file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        try:
            file_fd = os.open(parts[-1], file_flags, dir_fd=dir_fd)
        except OSError as exc:
            import errno

            if exc.errno == errno.ELOOP:
                raise PredictionEngineError("manifest_symlink", reason="manifest_symlink") from None
            raise
        try:
            post = os.fstat(file_fd)
            if not stat.S_ISREG(post.st_mode):
                raise PredictionEngineError("manifest_unreadable", reason="manifest_unreadable")
            if (post.st_dev, post.st_ino) != (leaf_st.st_dev, leaf_st.st_ino):
                raise PredictionEngineError("manifest_unreadable", reason="manifest_unreadable")
            chunks: list[bytes] = []
            while True:
                chunk = os.read(file_fd, 65536)
                if not chunk:
                    break
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            os.close(file_fd)
    finally:
        os.close(dir_fd)


def _is_sha256_hex(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in _SHA256_HEX for character in value)
    )


def descriptor_from_build_digest(
    build_digest: str,
    *,
    engine_id: str = PREDICTION_ENGINE_ID,
    semantic_contract_version: int = PREDICTION_ENGINE_SEMANTIC_CONTRACT_VERSION,
) -> dict:
    """Assemble a descriptor from an already-computed build digest.

    The ONE place a descriptor's content_hash is computed, so a fabricated
    descriptor (tests) and a real one are hashed identically."""
    if not _is_sha256_hex(build_digest):
        raise PredictionEngineError("build_digest must be a 64-char sha256 hex")
    fields = {
        "schema_version": PREDICTION_ENGINE_SCHEMA_VERSION,
        "engine_id": engine_id,
        "semantic_contract_version": semantic_contract_version,
        "build_digest": build_digest,
    }
    return {**fields, "content_hash": content_hash(fields)}


def _fingerprint_manifest(
    root: Path,
    path_resolver: Callable[[Path, str], Path],
) -> dict:
    """Shared deterministic manifest fingerprinter parameterized by layout mapper."""
    ordered: list[list[str]] = []
    root_path = Path(root)
    for relative_path in PREDICTION_ENGINE_MANIFEST:
        file_path = path_resolver(root_path, relative_path)
        try:
            data = _read_manifest_file_bytes(root_path, file_path)
        except PredictionEngineError:
            raise
        except (OSError, ValueError):
            raise PredictionEngineError("manifest_unreadable", reason="manifest_unreadable") from None
        ordered.append([relative_path, hashlib.sha256(data).hexdigest()])
    build_digest = hashlib.sha256(
        PREDICTION_ENGINE_MANIFEST_PREFIX + canonical_json_bytes(ordered)
    ).hexdigest()
    return descriptor_from_build_digest(build_digest)


def build_prediction_engine_descriptor(source_root: Path) -> dict:
    """Fingerprint the prediction closure from file bytes at ``source_root``.

    Reads every manifest file in the fixed sorted order, hashes each, then
    hashes the ordered ``(relative_path, file_sha256)`` list under a
    domain-separated prefix. Reproducible from bytes alone."""
    return _fingerprint_manifest(Path(source_root), lambda r, rel: r / rel)


def build_prediction_engine_descriptor_from_package(package_root: Path) -> dict:
    """Fingerprint the prediction closure from an installed wheel layout.

    Maps ``requirements.txt`` to ``package_root / "requirements.txt"`` and
    ``src/<rest>`` to ``package_root / "<rest>"`` while hashing under the
    exact same logical manifest names and domain separator as source builds.
    """

    def _pkg_resolve(root: Path, rel: str) -> Path:
        if rel == "requirements.txt":
            return root / rel
        if rel.startswith("src/"):
            return root / rel[4:]
        raise PredictionEngineError(f"unexpected manifest entry: {rel!r}")

    return _fingerprint_manifest(Path(package_root), _pkg_resolve)


VerificationStatus = Literal["ok", "missing", "malformed", "unreadable", "drifted"]


@dataclass(frozen=True)
class DescriptorVerificationResult:
    status: VerificationStatus
    descriptor: dict | None
    reason: str | None = None


def verify_prediction_engine_descriptor(
    descriptor_path: Path,
    *,
    builder: Callable[[Path], dict] | None = None,
    root: Path | None = None,
) -> DescriptorVerificationResult:
    """Load and verify a descriptor against live bytes for the active layout."""
    path = Path(descriptor_path)
    try:
        raw_bytes = _open_regular_file_bytes(path)
    except FileNotFoundError:
        return DescriptorVerificationResult(
            status="missing",
            descriptor=None,
            reason="descriptor_missing",
        )
    except OSError:
        return DescriptorVerificationResult(
            status="unreadable",
            descriptor=None,
            reason="descriptor_unreadable",
        )
    try:
        raw_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return DescriptorVerificationResult(
            status="malformed",
            descriptor=None,
            reason="descriptor_invalid_utf8",
        )
    try:
        parsed = json.loads(raw_text)
    except ValueError:
        return DescriptorVerificationResult(
            status="malformed",
            descriptor=None,
            reason="descriptor_invalid_json",
        )
    try:
        validate_prediction_engine_descriptor(parsed)
    except PredictionEngineError:
        return DescriptorVerificationResult(
            status="malformed",
            descriptor=None,
            reason="descriptor_schema_invalid",
        )
    descriptor = parsed

    try:
        if builder is not None:
            active_root = root if root is not None else flow_data_root()
            rebuilt = builder(active_root)
        elif root is not None:
            rebuilt = build_prediction_engine_descriptor(root)
        elif flow_layout_mode() == "wheel":
            rebuilt = build_prediction_engine_descriptor_from_package(flow_package_root())
        else:
            rebuilt = build_prediction_engine_descriptor(flow_data_root())
    except (PredictionEngineError, OSError) as exc:
        reason = (
            "manifest_symlink"
            if isinstance(exc, PredictionEngineError) and exc.reason == "manifest_symlink"
            else "manifest_unreadable"
        )
        return DescriptorVerificationResult(
            status="unreadable",
            descriptor=None,
            reason=reason,
        )

    if rebuilt.get("content_hash") != descriptor.get("content_hash"):
        return DescriptorVerificationResult(
            status="drifted",
            descriptor=None,
            reason="descriptor_content_hash_drift",
        )
    return DescriptorVerificationResult(status="ok", descriptor=descriptor, reason=None)


def validate_prediction_engine_descriptor(descriptor: Mapping) -> None:
    """Fail closed unless ``descriptor`` has the EXACT shape and its content_hash
    re-derives from its own fields (drift → raise)."""
    if not isinstance(descriptor, Mapping):
        raise PredictionEngineError("engine descriptor must be a mapping")
    keys = set(descriptor)
    if keys != _DESCRIPTOR_KEYS:
        raise PredictionEngineError(
            f"engine descriptor keys must be exactly {sorted(_DESCRIPTOR_KEYS)}"
        )
    schema_version = descriptor["schema_version"]
    if (
        type(schema_version) is not int
        or schema_version != PREDICTION_ENGINE_SCHEMA_VERSION
    ):
        raise PredictionEngineError(
            f"engine descriptor schema_version must be "
            f"{PREDICTION_ENGINE_SCHEMA_VERSION}"
        )
    engine_id = descriptor["engine_id"]
    if not isinstance(engine_id, str) or not engine_id.strip():
        raise PredictionEngineError("engine_id must be a non-blank string")
    semantic_contract_version = descriptor["semantic_contract_version"]
    if type(semantic_contract_version) is not int:
        raise PredictionEngineError("semantic_contract_version must be an int")
    if not _is_sha256_hex(descriptor["build_digest"]):
        raise PredictionEngineError("build_digest must be a 64-char sha256 hex")
    if not _is_sha256_hex(descriptor["content_hash"]):
        raise PredictionEngineError("content_hash must be a 64-char sha256 hex")
    recomputed = content_hash(
        {field: descriptor[field] for field in PREDICTION_ENGINE_DESCRIPTOR_FIELDS}
    )
    if recomputed != descriptor["content_hash"]:
        raise PredictionEngineError(
            "engine descriptor content_hash does not match its fields (drift)"
        )


def load_prediction_engine_descriptor(path: Path) -> dict:
    """Load, validate, and return the committed descriptor. Missing/malformed/
    drifted all fail closed as PredictionEngineError."""
    file_path = Path(path)
    try:
        raw_bytes = _open_regular_file_bytes(file_path)
        raw = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        raise PredictionEngineError("engine descriptor is not valid UTF-8") from None
    except OSError:
        raise PredictionEngineError("engine descriptor is not readable") from None
    try:
        descriptor = json.loads(raw)
    except ValueError:
        raise PredictionEngineError("engine descriptor is not valid JSON") from None
    validate_prediction_engine_descriptor(descriptor)
    return descriptor


def engine_identity_fields(descriptor: Mapping) -> dict:
    """The four identity columns a v2 prediction run persists, from a validated
    descriptor. Validates first so a malformed descriptor never leaks."""
    validate_prediction_engine_descriptor(descriptor)
    return {
        "engine_id": descriptor["engine_id"],
        "semantic_contract_version": descriptor["semantic_contract_version"],
        "build_digest": descriptor["build_digest"],
        "engine_descriptor_content_hash": descriptor["content_hash"],
    }
