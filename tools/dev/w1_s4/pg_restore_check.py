"""Single-pass staged ciphertext verification and isolated PostGIS/TimescaleDB restore (W1-S4c-1)."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
import hashlib
import os
from pathlib import Path
import re
import secrets
import selectors
import stat
import subprocess
import time
from typing import Final

from .backup_set import (
    DATABASE_ORDER,
    DEFAULT_MAX_MEMBER_BYTES,
    BackupProtocolError,
    CreatedObject,
    DatabaseName,
    ObjectStore,
    ReceiptVerifier,
    StoredObjectStream,
    VerifiedMember,
    read_pair,
    receipt_object_key,
    validate_run_id,
)
from .crypto import CryptoError, GpgStreamCipher
from .pg_capture import (
    PgConnParams,
    RequiredExtension,
    _is_positive_finite,
    build_pg_env,
    build_pg_tool_argv,
    terminate_and_reap,
)

_DISPOSABLE_DB_RE: Final[re.Pattern[str]] = re.compile(r"^w1_s4c_restore_[a-z0-9_]{3,48}$")
_IDENT_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
_PROTECTED_DBS: Final[frozenset[str]] = frozenset(
    {"postgres", "template0", "template1", "munbon_dev", "sensor_data", "sensor_management"}
)
_LOOPBACK_HOSTS: Final[frozenset[str]] = frozenset({"127.0.0.1", "::1"})
_EXT_BY_DATABASE: Final[dict[DatabaseName, RequiredExtension]] = {
    "munbon_dev": "postgis",
    "sensor_data": "timescaledb",
}
_EXT_IN_VERSION_RE: Final[re.Pattern[str]] = re.compile(
    r"^PostgreSQL [0-9]+;(postgis|timescaledb)=([A-Za-z0-9][A-Za-z0-9._-]{0,31})$"
)
_STATUS_CAP: Final[int] = 65_536
_STDERR_CAP: Final[int] = 65_536


class RestoreErrorCode(str, Enum):
    INVALID_TARGET = "INVALID_TARGET"
    UNSAFE_TARGET = "UNSAFE_TARGET"
    UNSAFE_STAGING = "UNSAFE_STAGING"
    PROTOCOL_FAILED = "PROTOCOL_FAILED"
    STAGING_FAILED = "STAGING_FAILED"
    STAGING_VERIFY_FAILED = "STAGING_VERIFY_FAILED"
    EXTENSION_MISMATCH = "EXTENSION_MISMATCH"
    DECRYPT_FAILED = "DECRYPT_FAILED"
    RESTORE_FAILED = "RESTORE_FAILED"
    POST_HOOK_FAILED = "POST_HOOK_FAILED"
    VERIFICATION_FAILED = "VERIFICATION_FAILED"


class RestoreCheckError(Exception):
    """Closed, redacted restore-check failure carrying only a RestoreErrorCode."""

    def __init__(self, code: RestoreErrorCode) -> None:
        self.code = code
        super().__init__(code.value)


@dataclass(frozen=True)
class RestoreTargetConfig:
    """Isolated disposable PostgreSQL target configuration."""

    database: DatabaseName
    conn: PgConnParams
    required_extension: RequiredExtension
    maintenance_dbname: str = "postgres"
    verification_queries: tuple[str, ...] = ()
    simulate_post_hook_failure: bool = False


@dataclass(frozen=True)
class RestoredDatabaseEvidence:
    """Redacted per-database restore drill evidence."""

    database: DatabaseName
    generation: str
    ciphertext_bytes: int
    ciphertext_sha256: str
    restore_duration_ms: int
    extension_version: str
    table_count: int
    verification_passed: bool


@dataclass(frozen=True)
class RestoreCheckResult:
    """Redacted paired restore-check evidence."""

    run_id: str
    store_id: str
    receipt_generation: str
    receipt_sha256: str
    total_duration_ms: int
    members: tuple[RestoredDatabaseEvidence, RestoredDatabaseEvidence]


@dataclass
class _StagedEntry:
    name: str
    fd: int
    bytes_written: int = 0
    finalized: bool = False


class _TeeStoredObjectStream(StoredObjectStream):
    def __init__(
        self,
        *,
        owner: StagingReadStore,
        inner: StoredObjectStream,
        entry: _StagedEntry,
        max_member_bytes: int,
    ) -> None:
        self._owner = owner
        self._inner = inner
        self._entry = entry
        self._max_member_bytes = max_member_bytes

    @property
    def key(self) -> str:
        return self._inner.key

    @property
    def generation(self) -> str:
        return self._inner.generation

    @property
    def size_bytes(self) -> int | None:
        return self._inner.size_bytes

    def chunks(self) -> Iterator[bytes]:
        for chunk in self._inner.chunks():
            if type(chunk) is not bytes:
                self._owner.last_staging_error = RestoreErrorCode.STAGING_FAILED
                raise RestoreCheckError(RestoreErrorCode.STAGING_FAILED)
            self._entry.bytes_written += len(chunk)
            if self._entry.bytes_written > self._max_member_bytes:
                self._owner.last_staging_error = RestoreErrorCode.STAGING_FAILED
                raise RestoreCheckError(RestoreErrorCode.STAGING_FAILED)
            view = memoryview(chunk)
            try:
                while view:
                    written = os.write(self._entry.fd, view)
                    if written <= 0:
                        self._owner.last_staging_error = RestoreErrorCode.STAGING_FAILED
                        raise RestoreCheckError(RestoreErrorCode.STAGING_FAILED)
                    view = view[written:]
            except OSError:
                self._owner.last_staging_error = RestoreErrorCode.STAGING_FAILED
                raise RestoreCheckError(RestoreErrorCode.STAGING_FAILED) from None
            yield chunk
        self._entry.finalized = True


class StagingReadStore(ObjectStore):
    """Read-only ObjectStore decorator that tees member streams into descriptor-pinned 0600 files."""

    def __init__(
        self,
        inner: ObjectStore,
        *,
        run_id: str,
        stage_dir_fd: int,
        max_member_bytes: int = DEFAULT_MAX_MEMBER_BYTES,
    ) -> None:
        self._inner = inner
        self._run_id = run_id
        self._receipt_key = receipt_object_key(run_id)
        self._stage_dir_fd = stage_dir_fd
        self._max_member_bytes = max_member_bytes
        self._entries: dict[str, _StagedEntry] = {}
        self.last_staging_error: RestoreErrorCode | None = None

    @property
    def store_id(self) -> str:
        return self._inner.store_id

    def create_object(self, key: str, chunks: Iterable[bytes]) -> CreatedObject:
        self.last_staging_error = RestoreErrorCode.STAGING_FAILED
        raise RestoreCheckError(RestoreErrorCode.STAGING_FAILED)

    def _unlink_entry(self, key: str) -> None:
        entry = self._entries.pop(key, None)
        if entry is None:
            return
        try:
            os.close(entry.fd)
        except OSError:
            pass
        try:
            os.unlink(entry.name, dir_fd=self._stage_dir_fd)
        except OSError:
            pass

    @contextmanager
    def read_object(
        self,
        key: str,
        *,
        expected_generation: str | None = None,
    ) -> Iterator[StoredObjectStream]:
        if key == self._receipt_key:
            with self._inner.read_object(key, expected_generation=expected_generation) as stream:
                yield stream
            return
        if expected_generation is None:
            self.last_staging_error = RestoreErrorCode.STAGING_FAILED
            raise RestoreCheckError(RestoreErrorCode.STAGING_FAILED)
        if key in self._entries:
            self._unlink_entry(key)
        name = f".member-{secrets.token_hex(12)}.enc"
        flags = os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(name, flags, 0o600, dir_fd=self._stage_dir_fd)
        except OSError:
            self.last_staging_error = RestoreErrorCode.STAGING_FAILED
            raise RestoreCheckError(RestoreErrorCode.STAGING_FAILED) from None
        entry = _StagedEntry(name=name, fd=fd)
        self._entries[key] = entry
        ok = False
        try:
            with self._inner.read_object(key, expected_generation=expected_generation) as stream:
                yield _TeeStoredObjectStream(
                    owner=self,
                    inner=stream,
                    entry=entry,
                    max_member_bytes=self._max_member_bytes,
                )
            if not entry.finalized:
                self.last_staging_error = RestoreErrorCode.STAGING_FAILED
                raise RestoreCheckError(RestoreErrorCode.STAGING_FAILED)
            try:
                os.fsync(entry.fd)
            except OSError:
                self.last_staging_error = RestoreErrorCode.STAGING_FAILED
                raise RestoreCheckError(RestoreErrorCode.STAGING_FAILED) from None
            ok = True
        finally:
            if not ok:
                self._unlink_entry(key)

    def verify_and_rewind_member(self, member: VerifiedMember) -> int:
        entry = self._entries.get(member.object_key)
        if entry is None or not entry.finalized:
            raise RestoreCheckError(RestoreErrorCode.STAGING_VERIFY_FAILED)
        try:
            info = os.fstat(entry.fd)
            named = os.stat(entry.name, dir_fd=self._stage_dir_fd, follow_symlinks=False)
        except OSError:
            raise RestoreCheckError(RestoreErrorCode.STAGING_VERIFY_FAILED) from None
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
            or not os.path.samestat(info, named)
            or info.st_size != member.ciphertext_bytes
        ):
            raise RestoreCheckError(RestoreErrorCode.STAGING_VERIFY_FAILED)
        try:
            os.lseek(entry.fd, 0, os.SEEK_SET)
            hasher = hashlib.sha256()
            total = 0
            while True:
                buf = os.read(entry.fd, 65_536)
                if not buf:
                    break
                total += len(buf)
                hasher.update(buf)
            if total != member.ciphertext_bytes or hasher.hexdigest() != member.ciphertext_sha256:
                raise RestoreCheckError(RestoreErrorCode.STAGING_VERIFY_FAILED)
            os.lseek(entry.fd, 0, os.SEEK_SET)
            return entry.fd
        except RestoreCheckError:
            raise
        except OSError:
            raise RestoreCheckError(RestoreErrorCode.STAGING_VERIFY_FAILED) from None

    def close_all(self) -> None:
        for key in list(self._entries.keys()):
            self._unlink_entry(key)


def _run_psql(
    conn: PgConnParams,
    sql: str,
    *,
    dbname: str | None = None,
    timeout_seconds: float = 30.0,
) -> subprocess.CompletedProcess[bytes]:
    target_db = dbname if dbname is not None else conn.dbname
    argv = build_pg_tool_argv(
        conn,
        "psql",
        (
            "-X",
            "-v",
            "ON_ERROR_STOP=1",
            "-A",
            "-t",
            "-w",
            "-h",
            conn.host,
            "-p",
            str(conn.port),
            "-U",
            conn.user,
            "-d",
            target_db,
            "-c",
            sql,
        ),
    )
    try:
        return subprocess.run(
            argv,
            capture_output=True,
            env=build_pg_env(conn),
            timeout=timeout_seconds,
            check=False,
        )
    except Exception:
        raise RestoreCheckError(RestoreErrorCode.RESTORE_FAILED) from None


def _validate_disposable_target(target: RestoreTargetConfig, *, timeout_seconds: float) -> None:
    conn = target.conn
    if conn.host not in _LOOPBACK_HOSTS:
        raise RestoreCheckError(RestoreErrorCode.UNSAFE_TARGET)
    if conn.dbname in _PROTECTED_DBS or not _DISPOSABLE_DB_RE.fullmatch(conn.dbname):
        raise RestoreCheckError(RestoreErrorCode.UNSAFE_TARGET)
    if (
        type(target.maintenance_dbname) is not str
        or not _IDENT_RE.fullmatch(target.maintenance_dbname)
        or target.maintenance_dbname == conn.dbname
    ):
        raise RestoreCheckError(RestoreErrorCode.UNSAFE_TARGET)
    if target.required_extension != _EXT_BY_DATABASE.get(target.database):
        raise RestoreCheckError(RestoreErrorCode.INVALID_TARGET)
    sql = (
        "SELECT "
        "(SELECT COUNT(*) FROM pg_namespace WHERE nspname <> 'public' AND nspname NOT LIKE 'pg_%' AND nspname <> 'information_schema') || '|' || "
        "(SELECT COUNT(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        " WHERE n.nspname NOT LIKE 'pg_%' AND n.nspname <> 'information_schema' AND c.relkind IN ('r','p','v','m','S','f')) || '|' || "
        "(SELECT COUNT(*) FROM pg_extension WHERE extname <> 'plpgsql');"
    )
    res = _run_psql(conn, sql, timeout_seconds=min(30.0, timeout_seconds))
    if res.returncode != 0:
        raise RestoreCheckError(RestoreErrorCode.UNSAFE_TARGET)
    lines = res.stdout.decode("utf-8", errors="replace").strip().splitlines()
    if not lines:
        raise RestoreCheckError(RestoreErrorCode.UNSAFE_TARGET)
    parts = lines[0].split("|")
    if len(parts) != 3 or any(p.strip() != "0" for p in parts):
        raise RestoreCheckError(RestoreErrorCode.UNSAFE_TARGET)


def _extract_extension_version(member: VerifiedMember, required_ext: RequiredExtension) -> str:
    m = _EXT_IN_VERSION_RE.fullmatch(member.db_engine_version)
    if not m or m.group(1) != required_ext:
        raise RestoreCheckError(RestoreErrorCode.EXTENSION_MISMATCH)
    return m.group(2)


def _drop_tainted_db(target: RestoreTargetConfig) -> None:
    if (
        not _DISPOSABLE_DB_RE.fullmatch(target.conn.dbname)
        or target.conn.host not in _LOOPBACK_HOSTS
        or target.maintenance_dbname == target.conn.dbname
    ):
        return
    try:
        _run_psql(
            target.conn,
            f"DROP DATABASE IF EXISTS {target.conn.dbname} WITH (FORCE);",
            dbname=target.maintenance_dbname,
            timeout_seconds=30.0,
        )
    except Exception:
        pass


def _open_verified_staging_dir(staging_parent: Path) -> tuple[int, str, int]:
    """Pin staging_parent via dir_fd and create an exclusive 0700 child directory relative to it."""
    if not staging_parent.is_absolute():
        raise RestoreCheckError(RestoreErrorCode.UNSAFE_STAGING)
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    try:
        parent_fd = os.open(staging_parent, dir_flags)
    except OSError:
        raise RestoreCheckError(RestoreErrorCode.UNSAFE_STAGING) from None
    try:
        parent_st = os.fstat(parent_fd)
        if (
            not stat.S_ISDIR(parent_st.st_mode)
            or parent_st.st_uid != os.geteuid()
            or stat.S_IMODE(parent_st.st_mode) != 0o700
        ):
            raise RestoreCheckError(RestoreErrorCode.UNSAFE_STAGING)
        dir_name = f"w1s4c-stage-{secrets.token_hex(8)}"
        os.mkdir(dir_name, 0o700, dir_fd=parent_fd)
        try:
            fd = os.open(dir_name, dir_flags, dir_fd=parent_fd)
        except OSError:
            try:
                os.rmdir(dir_name, dir_fd=parent_fd)
            except OSError:
                pass
            raise RestoreCheckError(RestoreErrorCode.UNSAFE_STAGING) from None
        st = os.fstat(fd)
        named = os.stat(dir_name, dir_fd=parent_fd, follow_symlinks=False)
        if (
            not stat.S_ISDIR(st.st_mode)
            or st.st_uid != os.geteuid()
            or stat.S_IMODE(st.st_mode) != 0o700
            or not os.path.samestat(st, named)
        ):
            os.close(fd)
            try:
                os.rmdir(dir_name, dir_fd=parent_fd)
            except OSError:
                pass
            raise RestoreCheckError(RestoreErrorCode.UNSAFE_STAGING)
        return parent_fd, dir_name, fd
    except RestoreCheckError:
        os.close(parent_fd)
        raise
    except OSError:
        os.close(parent_fd)
        raise RestoreCheckError(RestoreErrorCode.UNSAFE_STAGING) from None


def _run_gpg_to_pg_restore_pipe(
    *,
    staged_fd: int,
    expected_recipient_id: str,
    target: RestoreTargetConfig,
    cipher: GpgStreamCipher,
    recovery_homedir_source: Path,
    timeout_seconds: float,
) -> None:
    status_r, status_w = os.pipe()
    status_buf = bytearray()
    try:
        with cipher.open_decrypt_context(recovery_homedir_source, status_fd=status_w) as (dec_argv, dec_env, _):
            gpg_proc: subprocess.Popen[bytes] | None = None
            rst_proc: subprocess.Popen[bytes] | None = None
            try:
                conn = target.conn
                rst_flags = [
                    "--format=custom",
                    "--no-owner",
                    "--no-privileges",
                    "--exit-on-error",
                    "--no-password",
                    "--host",
                    conn.host,
                    "--port",
                    str(conn.port),
                    "--username",
                    conn.user,
                    "--dbname",
                    conn.dbname,
                ]
                if target.database == "munbon_dev":
                    rst_flags.append("--single-transaction")
                else:
                    rst_flags.append("--jobs=1")
                rst_argv = build_pg_tool_argv(conn, "pg_restore", tuple(rst_flags))
                gpg_proc = subprocess.Popen(
                    dec_argv,
                    stdin=staged_fd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=dec_env,
                    pass_fds=(status_w,),
                    start_new_session=True,
                )
                os.close(status_w)
                status_w = -1
                assert gpg_proc.stdout is not None and gpg_proc.stderr is not None
                # Direct OS pipe: gpg.stdout -> pg_restore.stdin (zero plaintext on Python heap).
                rst_proc = subprocess.Popen(
                    rst_argv,
                    stdin=gpg_proc.stdout,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    env=build_pg_env(conn),
                    start_new_session=True,
                )
                gpg_proc.stdout.close()
                assert rst_proc.stderr is not None

                os.set_blocking(status_r, False)
                gpg_err_fd = gpg_proc.stderr.fileno()
                rst_err_fd = rst_proc.stderr.fileno()
                os.set_blocking(gpg_err_fd, False)
                os.set_blocking(rst_err_fd, False)

                sel = selectors.DefaultSelector()
                gpg_err_bytes = 0
                rst_err_bytes = 0
                deadline = time.monotonic() + timeout_seconds
                try:
                    sel.register(status_r, selectors.EVENT_READ, "status")
                    sel.register(gpg_err_fd, selectors.EVENT_READ, "gpg_err")
                    sel.register(rst_err_fd, selectors.EVENT_READ, "rst_err")
                    while sel.get_map():
                        if time.monotonic() >= deadline:
                            raise RestoreCheckError(RestoreErrorCode.RESTORE_FAILED)
                        for key, _ in sel.select(timeout=min(0.25, max(0.01, deadline - time.monotonic()))):
                            tag = key.data
                            try:
                                data = os.read(key.fd, 4096)
                            except BlockingIOError:
                                continue
                            if not data:
                                sel.unregister(key.fd)
                            elif tag == "status":
                                if len(status_buf) + len(data) > _STATUS_CAP:
                                    raise RestoreCheckError(RestoreErrorCode.DECRYPT_FAILED)
                                status_buf.extend(data)
                            elif tag == "gpg_err":
                                gpg_err_bytes = min(_STDERR_CAP, gpg_err_bytes + len(data))
                            elif tag == "rst_err":
                                rst_err_bytes = min(_STDERR_CAP, rst_err_bytes + len(data))
                finally:
                    sel.close()

                gpg_rc = gpg_proc.wait(timeout=10.0)
                rst_rc = rst_proc.wait(timeout=10.0)
                if gpg_rc != 0:
                    raise RestoreCheckError(RestoreErrorCode.DECRYPT_FAILED)
                try:
                    GpgStreamCipher.verify_decrypt_status(
                        bytes(status_buf),
                        expected_recipient_id=expected_recipient_id,
                    )
                except CryptoError:
                    raise RestoreCheckError(RestoreErrorCode.DECRYPT_FAILED) from None
                if rst_rc != 0:
                    raise RestoreCheckError(RestoreErrorCode.RESTORE_FAILED)
            finally:
                # Reap child processes strictly BEFORE open_decrypt_context tears down GNUPGHOME.
                if gpg_proc is not None and gpg_proc.stdout is not None and not gpg_proc.stdout.closed:
                    try:
                        gpg_proc.stdout.close()
                    except OSError:
                        pass
                if gpg_proc is not None and gpg_proc.stderr is not None and not gpg_proc.stderr.closed:
                    try:
                        gpg_proc.stderr.close()
                    except OSError:
                        pass
                if rst_proc is not None and rst_proc.stderr is not None and not rst_proc.stderr.closed:
                    try:
                        rst_proc.stderr.close()
                    except OSError:
                        pass
                terminate_and_reap(gpg_proc)
                terminate_and_reap(rst_proc)
    except RestoreCheckError:
        raise
    except CryptoError:
        raise RestoreCheckError(RestoreErrorCode.DECRYPT_FAILED) from None
    except Exception:
        raise RestoreCheckError(RestoreErrorCode.RESTORE_FAILED) from None
    finally:
        if status_w >= 0:
            try:
                os.close(status_w)
            except OSError:
                pass
        try:
            os.close(status_r)
        except OSError:
            pass


def verify_and_restore_pair(
    run_id: str,
    store: ObjectStore,
    *,
    verifier: ReceiptVerifier,
    cipher: GpgStreamCipher,
    recovery_homedir_source: Path,
    targets: Mapping[DatabaseName, RestoreTargetConfig],
    staging_parent: Path,
    expected_receipt_generation: str | None = None,
    max_member_bytes: int = DEFAULT_MAX_MEMBER_BYTES,
    timeout_seconds: float = 300.0,
) -> RestoreCheckResult:
    """Authenticate receipt, stage+verify ciphertext once, then decrypt and restore into isolated targets."""
    if not _is_positive_finite(timeout_seconds):
        raise RestoreCheckError(RestoreErrorCode.INVALID_TARGET)
    timeout_f = float(timeout_seconds)
    try:
        validated_run_id = validate_run_id(run_id)
    except BackupProtocolError:
        raise RestoreCheckError(RestoreErrorCode.PROTOCOL_FAILED) from None
    if set(targets.keys()) != set(DATABASE_ORDER):
        raise RestoreCheckError(RestoreErrorCode.INVALID_TARGET)
    seen_dbs: set[str] = set()
    for db in DATABASE_ORDER:
        t = targets[db]
        if t.database != db:
            raise RestoreCheckError(RestoreErrorCode.INVALID_TARGET)
        if t.conn.dbname in seen_dbs:
            raise RestoreCheckError(RestoreErrorCode.UNSAFE_TARGET)
        seen_dbs.add(t.conn.dbname)
        _validate_disposable_target(t, timeout_seconds=timeout_f)

    total_start = time.monotonic()
    parent_fd, stage_dir_name, stage_dir_fd = _open_verified_staging_dir(staging_parent)
    staging_store: StagingReadStore | None = None
    try:
        staging_store = StagingReadStore(
            store,
            run_id=validated_run_id,
            stage_dir_fd=stage_dir_fd,
            max_member_bytes=max_member_bytes,
        )
        try:
            verified = read_pair(
                validated_run_id,
                staging_store,
                verifier=verifier,
                expected_receipt_generation=expected_receipt_generation,
                max_member_bytes=max_member_bytes,
            )
        except BackupProtocolError:
            if staging_store.last_staging_error is not None:
                raise RestoreCheckError(staging_store.last_staging_error) from None
            raise RestoreCheckError(RestoreErrorCode.PROTOCOL_FAILED) from None

        # Pin receipt encryption format and recipient to configured cipher before decrypting.
        for member in verified.members:
            if (
                member.encryption_format != cipher.encryption_format
                or member.encryption_recipient_id != cipher.encryption_recipient_id
            ):
                raise RestoreCheckError(RestoreErrorCode.DECRYPT_FAILED)

        # Pre-decrypt verification gate: verify & rewind BOTH staged fds before spawning gpg or pg_restore.
        staged_fds: dict[DatabaseName, int] = {}
        for member in verified.members:
            staged_fds[member.database] = staging_store.verify_and_rewind_member(member)

        evidences: list[RestoredDatabaseEvidence] = []
        for member in verified.members:
            target = targets[member.database]
            ext_ver = _extract_extension_version(member, target.required_extension)
            db_start = time.monotonic()
            try:
                ext_avail = _run_psql(
                    target.conn,
                    (
                        f"SELECT version FROM pg_available_extension_versions WHERE name = '{target.required_extension}' "
                        f"UNION SELECT default_version FROM pg_available_extensions WHERE name = '{target.required_extension}';"
                    ),
                    timeout_seconds=min(30.0, timeout_f),
                )
                avail_versions = {
                    ln.strip() for ln in ext_avail.stdout.decode("utf-8", errors="replace").splitlines() if ln.strip()
                }
                if ext_avail.returncode != 0 or ext_ver not in avail_versions:
                    raise RestoreCheckError(RestoreErrorCode.EXTENSION_MISMATCH)
                ext_create = _run_psql(
                    target.conn,
                    f"CREATE EXTENSION {target.required_extension} VERSION '{ext_ver}';",
                    timeout_seconds=min(30.0, timeout_f),
                )
                if ext_create.returncode != 0:
                    raise RestoreCheckError(RestoreErrorCode.EXTENSION_MISMATCH)

                if target.database == "sensor_data":
                    pre = _run_psql(target.conn, "SELECT timescaledb_pre_restore();", timeout_seconds=30.0)
                    if pre.returncode != 0:
                        raise RestoreCheckError(RestoreErrorCode.RESTORE_FAILED)

                _run_gpg_to_pg_restore_pipe(
                    staged_fd=staged_fds[member.database],
                    expected_recipient_id=cipher.encryption_recipient_id,
                    target=target,
                    cipher=cipher,
                    recovery_homedir_source=recovery_homedir_source,
                    timeout_seconds=timeout_f,
                )

                if target.database == "sensor_data":
                    if target.simulate_post_hook_failure:
                        raise RestoreCheckError(RestoreErrorCode.POST_HOOK_FAILED)
                    post = _run_psql(target.conn, "SELECT timescaledb_post_restore();", timeout_seconds=30.0)
                    if post.returncode != 0:
                        raise RestoreCheckError(RestoreErrorCode.POST_HOOK_FAILED)
                    chk_rst = _run_psql(
                        target.conn,
                        "SELECT COALESCE(current_setting('timescaledb.restoring', true), 'off');",
                        timeout_seconds=15.0,
                    )
                    if chk_rst.returncode != 0 or chk_rst.stdout.decode("utf-8", errors="replace").strip() != "off":
                        raise RestoreCheckError(RestoreErrorCode.POST_HOOK_FAILED)

                tbl_res = _run_psql(
                    target.conn,
                    "SELECT COUNT(*) FROM pg_tables WHERE schemaname NOT IN ('pg_catalog', 'information_schema');",
                    timeout_seconds=15.0,
                )
                if tbl_res.returncode != 0:
                    raise RestoreCheckError(RestoreErrorCode.VERIFICATION_FAILED)
                tbl_s = tbl_res.stdout.decode("utf-8", errors="replace").strip()
                if not (tbl_s.isascii() and tbl_s.isdigit()) or int(tbl_s) < 1:
                    raise RestoreCheckError(RestoreErrorCode.VERIFICATION_FAILED)
                table_count = int(tbl_s)

                for q in target.verification_queries:
                    qr = _run_psql(target.conn, q, timeout_seconds=15.0)
                    if qr.returncode != 0:
                        raise RestoreCheckError(RestoreErrorCode.VERIFICATION_FAILED)
                    try:
                        q_out = qr.stdout.decode("utf-8", errors="strict")
                    except UnicodeDecodeError:
                        raise RestoreCheckError(RestoreErrorCode.VERIFICATION_FAILED) from None
                    q_lines = [ln.strip() for ln in q_out.splitlines() if ln.strip()]
                    if not q_lines or any(ln.lower() in {"f", "false", "0"} for ln in q_lines):
                        raise RestoreCheckError(RestoreErrorCode.VERIFICATION_FAILED)

                evidences.append(
                    RestoredDatabaseEvidence(
                        database=member.database,
                        generation=member.generation,
                        ciphertext_bytes=member.ciphertext_bytes,
                        ciphertext_sha256=member.ciphertext_sha256,
                        restore_duration_ms=int((time.monotonic() - db_start) * 1000),
                        extension_version=ext_ver,
                        table_count=table_count,
                        verification_passed=True,
                    )
                )
            except BaseException:
                _drop_tainted_db(target)
                raise

        return RestoreCheckResult(
            run_id=verified.run_id,
            store_id=verified.store_id,
            receipt_generation=verified.receipt_generation,
            receipt_sha256=verified.receipt_sha256,
            total_duration_ms=int((time.monotonic() - total_start) * 1000),
            members=(evidences[0], evidences[1]),
        )
    finally:
        if staging_store is not None:
            staging_store.close_all()
        can_rmdir = False
        try:
            for residual in os.listdir(stage_dir_fd):
                try:
                    os.unlink(residual, dir_fd=stage_dir_fd)
                except OSError:
                    pass
            cur_st = os.fstat(stage_dir_fd)
            named_st = os.stat(stage_dir_name, dir_fd=parent_fd, follow_symlinks=False)
            can_rmdir = os.path.samestat(cur_st, named_st)
        except OSError:
            can_rmdir = False
        try:
            os.close(stage_dir_fd)
        except OSError:
            pass
        if can_rmdir:
            try:
                os.rmdir(stage_dir_name, dir_fd=parent_fd)
            except OSError:
                pass
        try:
            os.close(parent_fd)
        except OSError:
            pass
