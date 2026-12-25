"""Redacted backup and restore-check coordinator and operator CLI (W1-S4c-1)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
import json
import math
import os
from pathlib import Path
import re
import secrets
import stat
import sys
from typing import Any, Final

from .backup_set import (
    DATABASE_ORDER,
    DEFAULT_MAX_MEMBER_BYTES,
    BackupProtocolError,
    CaptureError,
    ReceiptSigner,
    StoreError,
    capture_pair,
    validate_run_id,
)
from .crypto import (
    ED25519_SIGNING_ALGORITHM,
    CryptoError,
    GpgStreamCipher,
    OpenSSLEd25519Signer,
    OpenSSLEd25519Verifier,
)
from .gcp_auth import (
    DEFAULT_IMPERSONATION_LIFETIME_SECONDS,
    DEFAULT_METADATA_BASE_URL,
    GceMetadataTokenProvider,
    GcloudImpersonatedTokenProvider,
)
from .gcs_store import GcsObjectStore, GcsStoreConfig, StaticTokenProvider, TokenProvider
from .pg_capture import PgCaptureProvider, PgConnParams, PgTargetConfig, RequiredExtension
from .pg_restore_check import RestoreCheckError, RestoreTargetConfig, verify_and_restore_pair

_MAX_CONFIG_BYTES: Final[int] = 262_144
_ENV_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SECRET_KEY_MARKERS: Final[tuple[str, ...]] = (
    "pass" + "word",
    "pass" + "wd",
    "pass" + "phrase",
    "tok" + "en",
    "sec" + "ret",
    "api_key",
    "api-key",
    "apikey",
    "access_key",
    "access-key",
    "private_key",
    "private-key",
)
_ALLOWED_INDIRECTION_KEYS: Final[frozenset[str]] = frozenset(
    {
        "pass" + "word_env",
        "tok" + "en_env",
        "private_key_path",
        "public_key_path",
        "recipient_pubkey_path",
    }
)
_EXT_BY_DATABASE: Final[dict[str, RequiredExtension]] = {
    "munbon_dev": "postgis",
    "sensor_data": "timescaledb",
}
_GCS_ALLOWED_KEYS: Final[frozenset[str]] = frozenset(
    {
        "bucket",
        "prefix",
        "api_base_url",
        "allow_insecure_loopback_http",
        "upload_chunk_bytes",
        "timeout_seconds",
        "tok" + "en_env",
        "auth",
        "expected_kms_key_prefix",
        "require_object_retention",
        "min_retention_seconds",
    }
)
_AUTH_ENV_KEYS: Final[frozenset[str]] = frozenset({"mode", "tok" + "en_env"})
_AUTH_GCE_KEYS: Final[frozenset[str]] = frozenset(
    {
        "mode",
        "service_account",
        "metadata_base_url",
        "allow_loopback_http",
        "timeout_seconds",
        "refresh_skew_seconds",
    }
)
_AUTH_IMPERSONATION_KEYS: Final[frozenset[str]] = frozenset(
    {
        "mode",
        "service_account_email",
        "lifetime_seconds",
        "timeout_seconds",
        "refresh_skew_seconds",
    }
)
_BACKUP_ROOT_KEYS: Final[frozenset[str]] = frozenset({"gcs", "gpg", "signer", "targets"})
_RESTORE_ROOT_KEYS: Final[frozenset[str]] = frozenset({"gcs", "gpg", "verifier", "targets", "staging_parent"})
_BACKUP_GPG_KEYS: Final[frozenset[str]] = frozenset({"recipient_pubkey_path", "expected_recipient_id"})
_RESTORE_GPG_KEYS: Final[frozenset[str]] = frozenset(
    {"recipient_pubkey_path", "expected_recipient_id", "recovery_homedir_source"}
)
_SIGNER_KEYS: Final[frozenset[str]] = frozenset({"key_id", "private_key_path"})
_VERIFIER_KEYS: Final[frozenset[str]] = frozenset({"allowed_keys"})
_ALLOWED_KEY_ENTRY_KEYS: Final[frozenset[str]] = frozenset({"key_id", "public_key_path"})
_BACKUP_TARGET_KEYS: Final[frozenset[str]] = frozenset(
    {"source_label", "host", "port", "dbname", "user", "pass" + "word_env", "sslmode", "tool_prefix", "required_extension"}
)
_RESTORE_TARGET_KEYS: Final[frozenset[str]] = frozenset(
    {"host", "port", "dbname", "user", "pass" + "word_env", "sslmode", "tool_prefix", "required_extension", "maintenance_dbname"}
)


class JobErrorCode(str, Enum):
    USAGE = "USAGE"
    INVALID_CONFIG = "INVALID_CONFIG"
    PROTOCOL_FAILED = "PROTOCOL_FAILED"
    CRYPTO_FAILED = "CRYPTO_FAILED"
    RESTORE_FAILED = "RESTORE_FAILED"
    STORE_FAILED = "STORE_FAILED"
    IO_FAILED = "IO_FAILED"


class BackupJobError(Exception):
    """Closed, redacted coordinator error carrying only a JobErrorCode."""

    def __init__(self, code: JobErrorCode) -> None:
        self.code = code
        super().__init__(code.value)


@dataclass(frozen=True)
class BackupJobResult:
    """Redacted result returned by run_backup_job."""

    run_id: str
    store_id: str
    receipt_key: str
    receipt_generation: str
    receipt_bytes: int
    receipt_sha256: str
    pair_skew_seconds: float
    member_generations: tuple[str, str]
    member_bytes: tuple[int, int]
    member_sha256s: tuple[str, str]


def allocate_run_id(now: datetime | None = None) -> str:
    """Allocate an opaque ASCII run_id matching backup_set.validate_run_id."""
    ts = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return validate_run_id(f"run-{ts}-{secrets.token_hex(8)}")


def run_backup_job(
    *,
    capture: PgCaptureProvider,
    store: GcsObjectStore,
    signer: ReceiptSigner,
    run_id: str | None = None,
    max_member_bytes: int = DEFAULT_MAX_MEMBER_BYTES,
) -> BackupJobResult:
    """Run paired encrypted backup capture and receipt publication."""
    rid = allocate_run_id() if run_id is None else validate_run_id(run_id)
    try:
        published = capture_pair(
            rid,
            capture,
            store,
            signer=signer,
            max_member_bytes=max_member_bytes,
        )
    except BackupProtocolError:
        raise
    except CryptoError:
        raise BackupJobError(JobErrorCode.CRYPTO_FAILED) from None
    except StoreError:
        raise BackupJobError(JobErrorCode.STORE_FAILED) from None
    skew = capture.observed_pair_skew_seconds or 0.0
    m0, m1 = published.members
    return BackupJobResult(
        run_id=published.run_id,
        store_id=published.store_id,
        receipt_key=published.receipt_key,
        receipt_generation=published.receipt_generation,
        receipt_bytes=published.receipt_bytes,
        receipt_sha256=published.receipt_sha256,
        pair_skew_seconds=skew,
        member_generations=(m0.generation, m1.generation),
        member_bytes=(m0.ciphertext_bytes, m1.ciphertext_bytes),
        member_sha256s=(m0.ciphertext_sha256, m1.ciphertext_sha256),
    )


def _reject_inline_secrets(node: Any) -> None:
    if type(node) is dict:
        for k, v in node.items():
            if type(k) is str:
                kl = k.lower()
                if kl not in _ALLOWED_INDIRECTION_KEYS and any(m in kl for m in _SECRET_KEY_MARKERS):
                    raise BackupJobError(JobErrorCode.INVALID_CONFIG)
            _reject_inline_secrets(v)
    elif type(node) is list:
        for item in node:
            _reject_inline_secrets(item)


def _require_dict(val: Any, *, allowed_keys: frozenset[str]) -> dict[str, Any]:
    if type(val) is not dict or not set(val.keys()) <= allowed_keys:
        raise BackupJobError(JobErrorCode.INVALID_CONFIG)
    return val


def _require_str(d: dict[str, Any], key: str, *, allow_empty: bool = False) -> str:
    if key not in d or type(d[key]) is not str:
        raise BackupJobError(JobErrorCode.INVALID_CONFIG)
    val: str = d[key]
    if not allow_empty and not val:
        raise BackupJobError(JobErrorCode.INVALID_CONFIG)
    return val


def _opt_str(d: dict[str, Any], key: str, default: str) -> str:
    if key not in d:
        return default
    if type(d[key]) is not str:
        raise BackupJobError(JobErrorCode.INVALID_CONFIG)
    return str(d[key])


def _opt_bool(d: dict[str, Any], key: str, default: bool) -> bool:
    if key not in d:
        return default
    if type(d[key]) is not bool:
        raise BackupJobError(JobErrorCode.INVALID_CONFIG)
    return bool(d[key])


def _require_int(d: dict[str, Any], key: str) -> int:
    if key not in d or type(d[key]) is not int:
        raise BackupJobError(JobErrorCode.INVALID_CONFIG)
    return int(d[key])


def _opt_int(d: dict[str, Any], key: str, default: int) -> int:
    if key not in d:
        return default
    if type(d[key]) is not int:
        raise BackupJobError(JobErrorCode.INVALID_CONFIG)
    return int(d[key])


def _opt_nullable_str(d: dict[str, Any], key: str) -> str | None:
    if key not in d or d[key] is None:
        return None
    val = d[key]
    if type(val) is not str or not val:
        raise BackupJobError(JobErrorCode.INVALID_CONFIG)
    return val


def _opt_nullable_int(d: dict[str, Any], key: str) -> int | None:
    if key not in d or d[key] is None:
        return None
    val = d[key]
    if type(val) is not int:
        raise BackupJobError(JobErrorCode.INVALID_CONFIG)
    return int(val)


def _opt_pos_float(d: dict[str, Any], key: str, default: float) -> float:
    if key not in d:
        return default
    val = d[key]
    if not isinstance(val, (int, float)) or isinstance(val, bool):
        raise BackupJobError(JobErrorCode.INVALID_CONFIG)
    try:
        fval = float(val)
    except OverflowError:
        raise BackupJobError(JobErrorCode.INVALID_CONFIG) from None
    if not math.isfinite(fval) or fval <= 0.0:
        raise BackupJobError(JobErrorCode.INVALID_CONFIG)
    return fval


def _opt_nonneg_float(d: dict[str, Any], key: str, default: float) -> float:
    if key not in d:
        return default
    val = d[key]
    if not isinstance(val, (int, float)) or isinstance(val, bool):
        raise BackupJobError(JobErrorCode.INVALID_CONFIG)
    try:
        fval = float(val)
    except OverflowError:
        raise BackupJobError(JobErrorCode.INVALID_CONFIG) from None
    if not math.isfinite(fval) or fval < 0.0:
        raise BackupJobError(JobErrorCode.INVALID_CONFIG)
    return fval


def _no_duplicate_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise BackupJobError(JobErrorCode.INVALID_CONFIG)
        out[k] = v
    return out


def _reject_constant(val: str) -> Any:
    raise BackupJobError(JobErrorCode.INVALID_CONFIG)


def _load_config(path_str: str) -> dict[str, Any]:
    path = Path(path_str)
    if not path.is_absolute():
        raise BackupJobError(JobErrorCode.INVALID_CONFIG)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        raise BackupJobError(JobErrorCode.INVALID_CONFIG) from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size < 1 or st.st_size > _MAX_CONFIG_BYTES:
            raise BackupJobError(JobErrorCode.INVALID_CONFIG)
        chunks: list[bytes] = []
        total = 0
        while True:
            buf = os.read(fd, 8192)
            if not buf:
                break
            total += len(buf)
            if total > _MAX_CONFIG_BYTES:
                raise BackupJobError(JobErrorCode.INVALID_CONFIG)
            chunks.append(buf)
        raw = json.loads(
            b"".join(chunks).decode("utf-8", errors="strict"),
            object_pairs_hook=_no_duplicate_pairs,
            parse_constant=_reject_constant,
        )
    except BackupJobError:
        raise
    except Exception:
        raise BackupJobError(JobErrorCode.INVALID_CONFIG) from None
    finally:
        os.close(fd)
    if type(raw) is not dict:
        raise BackupJobError(JobErrorCode.INVALID_CONFIG)
    _reject_inline_secrets(raw)
    return raw


def _build_token_provider(gcs: dict[str, Any]) -> TokenProvider:
    tok_key = "tok" + "en_env"
    has_env = tok_key in gcs
    has_auth = "auth" in gcs
    if has_env == has_auth:
        raise BackupJobError(JobErrorCode.INVALID_CONFIG)
    if has_env:
        tok_env = _require_str(gcs, tok_key)
        if not _ENV_NAME_RE.fullmatch(tok_env):
            raise BackupJobError(JobErrorCode.INVALID_CONFIG)
        tok_val = os.environ.get(tok_env)
        if not tok_val:
            raise BackupJobError(JobErrorCode.INVALID_CONFIG)
        return StaticTokenProvider(tok_val)

    auth_raw = gcs.get("auth")
    if type(auth_raw) is not dict:
        raise BackupJobError(JobErrorCode.INVALID_CONFIG)
    mode = _require_str(auth_raw, "mode")
    if mode == "env":
        auth_cfg = _require_dict(auth_raw, allowed_keys=_AUTH_ENV_KEYS)
        tok_env = _require_str(auth_cfg, tok_key)
        if not _ENV_NAME_RE.fullmatch(tok_env):
            raise BackupJobError(JobErrorCode.INVALID_CONFIG)
        tok_val = os.environ.get(tok_env)
        if not tok_val:
            raise BackupJobError(JobErrorCode.INVALID_CONFIG)
        return StaticTokenProvider(tok_val)
    if mode == "gce_metadata":
        auth_cfg = _require_dict(auth_raw, allowed_keys=_AUTH_GCE_KEYS)
        try:
            return GceMetadataTokenProvider(
                service_account=_opt_str(auth_cfg, "service_account", "default"),
                metadata_base_url=_opt_str(auth_cfg, "metadata_base_url", DEFAULT_METADATA_BASE_URL),
                allow_loopback_http=_opt_bool(auth_cfg, "allow_loopback_http", False),
                timeout_seconds=_opt_pos_float(auth_cfg, "timeout_seconds", 5.0),
                refresh_skew_seconds=_opt_nonneg_float(auth_cfg, "refresh_skew_seconds", 60.0),
            )
        except Exception:
            raise BackupJobError(JobErrorCode.INVALID_CONFIG) from None
    if mode == "gcloud_impersonation":
        auth_cfg = _require_dict(auth_raw, allowed_keys=_AUTH_IMPERSONATION_KEYS)
        try:
            return GcloudImpersonatedTokenProvider(
                service_account_email=_require_str(auth_cfg, "service_account_email"),
                lifetime_seconds=_opt_int(auth_cfg, "lifetime_seconds", DEFAULT_IMPERSONATION_LIFETIME_SECONDS),
                timeout_seconds=_opt_pos_float(auth_cfg, "timeout_seconds", 20.0),
                refresh_skew_seconds=_opt_nonneg_float(auth_cfg, "refresh_skew_seconds", 60.0),
            )
        except Exception:
            raise BackupJobError(JobErrorCode.INVALID_CONFIG) from None
    raise BackupJobError(JobErrorCode.INVALID_CONFIG)


def _build_store(cfg: dict[str, Any]) -> GcsObjectStore:
    gcs = _require_dict(cfg.get("gcs"), allowed_keys=_GCS_ALLOWED_KEYS)
    provider = _build_token_provider(gcs)
    try:
        scfg = GcsStoreConfig(
            bucket=_require_str(gcs, "bucket"),
            prefix=_opt_str(gcs, "prefix", ""),
            api_base_url=_opt_str(gcs, "api_base_url", "https://storage.googleapis.com"),
            allow_insecure_loopback_http=_opt_bool(gcs, "allow_insecure_loopback_http", False),
            upload_chunk_bytes=_opt_int(gcs, "upload_chunk_bytes", 262_144),
            timeout_seconds=_opt_pos_float(gcs, "timeout_seconds", 30.0),
            expected_kms_key_prefix=_opt_nullable_str(gcs, "expected_kms_key_prefix"),
            require_object_retention=_opt_bool(gcs, "require_object_retention", False),
            min_retention_seconds=_opt_nullable_int(gcs, "min_retention_seconds"),
        )
        return GcsObjectStore(scfg, token_provider=provider)
    except BackupJobError:
        raise
    except Exception:
        raise BackupJobError(JobErrorCode.INVALID_CONFIG) from None


def _build_conn(raw: dict[str, Any]) -> PgConnParams:
    pw_key = "pass" + "word_env"
    pw_env: str | None = None
    if pw_key in raw and raw[pw_key] is not None:
        pw_env = _require_str(raw, pw_key)
        if not _ENV_NAME_RE.fullmatch(pw_env):
            raise BackupJobError(JobErrorCode.INVALID_CONFIG)
    sslmode: str | None = None
    if "sslmode" in raw and raw["sslmode"] is not None:
        sslmode = _require_str(raw, "sslmode")
    prefix_raw = raw.get("tool_prefix", [])
    if type(prefix_raw) is not list or not all(type(x) is str and x for x in prefix_raw):
        raise BackupJobError(JobErrorCode.INVALID_CONFIG)
    try:
        return PgConnParams(
            host=_require_str(raw, "host"),
            port=_require_int(raw, "port"),
            dbname=_require_str(raw, "dbname"),
            user=_require_str(raw, "user"),
            password_env=pw_env,
            sslmode=sslmode,
            tool_prefix=tuple(prefix_raw),
        )
    except CaptureError:
        raise BackupJobError(JobErrorCode.INVALID_CONFIG) from None


def _require_ext(raw: dict[str, Any], db: str) -> RequiredExtension:
    ext = _require_str(raw, "required_extension")
    expected = _EXT_BY_DATABASE.get(db)
    if expected is None or ext != expected:
        raise BackupJobError(JobErrorCode.INVALID_CONFIG)
    return expected


def _emit(obj: dict[str, Any], code: int) -> int:
    sys.stdout.write(json.dumps(obj, sort_keys=True, separators=(",", ":")) + "\n")
    sys.stdout.flush()
    return code


def main(argv: Sequence[str]) -> int:
    """CLI entry point for backup and restore-check modes."""
    try:
        if not argv or argv[0] not in ("backup", "restore-check"):
            return _emit({"status": "ERROR", "code": JobErrorCode.USAGE.value}, 2)
        mode = argv[0]
        if (len(argv) - 1) % 2 != 0:
            return _emit({"status": "ERROR", "code": JobErrorCode.USAGE.value}, 2)
        opts: dict[str, str] = {}
        for i in range(1, len(argv), 2):
            k, v = argv[i], argv[i + 1]
            if k in opts or not k.startswith("--") or not v:
                return _emit({"status": "ERROR", "code": JobErrorCode.USAGE.value}, 2)
            opts[k] = v

        if mode == "backup":
            if set(opts.keys()) != {"--config"}:
                return _emit({"status": "ERROR", "code": JobErrorCode.USAGE.value}, 2)
            cfg = _require_dict(_load_config(opts["--config"]), allowed_keys=_BACKUP_ROOT_KEYS)
            store = _build_store(cfg)
            gpg_cfg = _require_dict(cfg.get("gpg"), allowed_keys=_BACKUP_GPG_KEYS)
            signer_cfg = _require_dict(cfg.get("signer"), allowed_keys=_SIGNER_KEYS)
            targets_cfg = _require_dict(cfg.get("targets"), allowed_keys=frozenset(DATABASE_ORDER))
            if set(targets_cfg.keys()) != set(DATABASE_ORDER):
                raise BackupJobError(JobErrorCode.INVALID_CONFIG)
            cipher = GpgStreamCipher(
                recipient_pubkey_path=Path(_require_str(gpg_cfg, "recipient_pubkey_path")),
                expected_recipient_id=_require_str(gpg_cfg, "expected_recipient_id"),
            )
            signer = OpenSSLEd25519Signer(
                key_id=_require_str(signer_cfg, "key_id"),
                private_key_path=Path(_require_str(signer_cfg, "private_key_path")),
            )
            targets: dict[Any, PgTargetConfig] = {}
            for db in DATABASE_ORDER:
                raw_t = _require_dict(targets_cfg.get(db), allowed_keys=_BACKUP_TARGET_KEYS)
                targets[db] = PgTargetConfig(
                    database=db,
                    source_label=_require_str(raw_t, "source_label"),
                    conn=_build_conn(raw_t),
                    required_extension=_require_ext(raw_t, db),
                )
            try:
                capture = PgCaptureProvider(targets=targets, cipher=cipher)
            except CaptureError:
                raise BackupJobError(JobErrorCode.INVALID_CONFIG) from None
            res = run_backup_job(capture=capture, store=store, signer=signer)
            return _emit(
                {
                    "status": "BACKUP_PUBLISHED",
                    "run_id": res.run_id,
                    "receipt_generation": res.receipt_generation,
                    "receipt_sha256": res.receipt_sha256,
                },
                0,
            )

        if not {"--config", "--run-id"} <= set(opts.keys()) or not set(opts.keys()) <= {
            "--config",
            "--run-id",
            "--expected-receipt-generation",
        }:
            return _emit({"status": "ERROR", "code": JobErrorCode.USAGE.value}, 2)
        cfg = _require_dict(_load_config(opts["--config"]), allowed_keys=_RESTORE_ROOT_KEYS)
        store = _build_store(cfg)
        gpg_cfg = _require_dict(cfg.get("gpg"), allowed_keys=_RESTORE_GPG_KEYS)
        ver_cfg = _require_dict(cfg.get("verifier"), allowed_keys=_VERIFIER_KEYS)
        targets_cfg = _require_dict(cfg.get("targets"), allowed_keys=frozenset(DATABASE_ORDER))
        if set(targets_cfg.keys()) != set(DATABASE_ORDER):
            raise BackupJobError(JobErrorCode.INVALID_CONFIG)
        allowed_raw = ver_cfg.get("allowed_keys")
        if type(allowed_raw) is not list or not allowed_raw:
            raise BackupJobError(JobErrorCode.INVALID_CONFIG)
        allowed: dict[tuple[str, str], Path] = {}
        for item in allowed_raw:
            entry = _require_dict(item, allowed_keys=_ALLOWED_KEY_ENTRY_KEYS)
            key_id = _require_str(entry, "key_id")
            pair = (ED25519_SIGNING_ALGORITHM, key_id)
            if pair in allowed:
                raise BackupJobError(JobErrorCode.INVALID_CONFIG)
            allowed[pair] = Path(_require_str(entry, "public_key_path"))
        cipher = GpgStreamCipher(
            recipient_pubkey_path=Path(_require_str(gpg_cfg, "recipient_pubkey_path")),
            expected_recipient_id=_require_str(gpg_cfg, "expected_recipient_id"),
        )
        verifier = OpenSSLEd25519Verifier(allowed)
        rtargets: dict[Any, RestoreTargetConfig] = {}
        for db in DATABASE_ORDER:
            raw_t = _require_dict(targets_cfg.get(db), allowed_keys=_RESTORE_TARGET_KEYS)
            rtargets[db] = RestoreTargetConfig(
                database=db,
                conn=_build_conn(raw_t),
                required_extension=_require_ext(raw_t, db),
                maintenance_dbname=_opt_str(raw_t, "maintenance_dbname", "postgres"),
            )
        rst = verify_and_restore_pair(
            opts["--run-id"],
            store,
            verifier=verifier,
            cipher=cipher,
            recovery_homedir_source=Path(_require_str(gpg_cfg, "recovery_homedir_source")),
            targets=rtargets,
            staging_parent=Path(_require_str(cfg, "staging_parent")),
            expected_receipt_generation=opts.get("--expected-receipt-generation"),
        )
        return _emit(
            {
                "status": "RESTORE_VERIFIED",
                "run_id": rst.run_id,
                "receipt_generation": rst.receipt_generation,
                "total_duration_ms": rst.total_duration_ms,
            },
            0,
        )
    except BackupJobError as exc:
        rc = 2 if exc.code in {JobErrorCode.USAGE, JobErrorCode.INVALID_CONFIG} else 4
        return _emit({"status": "ERROR", "code": exc.code.value}, rc)
    except BackupProtocolError as exc:
        return _emit({"status": "ERROR", "code": exc.code.value}, 3)
    except RestoreCheckError as exc:
        return _emit({"status": "ERROR", "code": exc.code.value}, 3)
    except CryptoError as exc:
        return _emit({"status": "ERROR", "code": exc.code.value}, 3)
    except StoreError:
        return _emit({"status": "ERROR", "code": JobErrorCode.STORE_FAILED.value}, 4)
    except (KeyError, TypeError, ValueError, CaptureError):
        return _emit({"status": "ERROR", "code": JobErrorCode.INVALID_CONFIG.value}, 2)
    except Exception:
        return _emit({"status": "ERROR", "code": JobErrorCode.IO_FAILED.value}, 4)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
