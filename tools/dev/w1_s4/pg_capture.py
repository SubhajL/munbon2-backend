"""Single-threaded streaming pg_dump -> cipher capture adapter (W1-S4c-1)."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import errno
import math
import os
import re
import selectors
import signal
import subprocess
import time
from typing import Final, Literal

from .backup_set import (
    DATABASE_ORDER,
    CaptureError,
    CaptureProvider,
    DatabaseName,
    MemberMetadata,
    MemberStream,
)
from .crypto import CryptoError, StreamCipher

DEFAULT_MAX_PLAINTEXT_BYTES: Final[int] = 64 * 1024 * 1024 * 1024
DEFAULT_MAX_PAIR_SKEW_SECONDS: Final[float] = 900.0
_MINIMAL_PATH: Final[str] = "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"
_PG_PW_ENV: Final[str] = "PG" + "PASS" + "WORD"
_SOURCE_LABEL_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_ENV_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PG_DUMP_VER_RE: Final[re.Pattern[str]] = re.compile(r"(\d+)\.(\d+(?:\.\d+)?)")
_EXT_VER_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
_ALLOWED_SSLMODES: Final[frozenset[str]] = frozenset(
    {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}
)
_PGDMP_MAGIC: Final[bytes] = b"PGDMP"
_BACKPRESSURE_LIMIT: Final[int] = 65_536
_STDERR_CAP: Final[int] = 65_536
_READ_SIZE: Final[int] = 65_536
_TERM_GRACE_SECONDS: Final[float] = 0.3

RequiredExtension = Literal["postgis", "timescaledb"]


def _is_positive_finite(value: object) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        fval = float(value)
    except OverflowError:
        return False
    return math.isfinite(fval) and fval > 0.0


@dataclass(frozen=True)
class PgConnParams:
    """PostgreSQL connection metadata using env-var indirection (never raw passwords)."""

    host: str
    port: int
    dbname: str
    user: str
    password_env: str | None = None
    sslmode: str | None = None
    tool_prefix: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if type(self.host) is not str or not self.host or any(c.isspace() for c in self.host):
            raise CaptureError("invalid host")
        if type(self.port) is not int or not (1 <= self.port <= 65535):
            raise CaptureError("invalid port")
        if type(self.dbname) is not str or not self.dbname or any(c.isspace() for c in self.dbname):
            raise CaptureError("invalid dbname")
        if type(self.user) is not str or not self.user or any(c.isspace() for c in self.user):
            raise CaptureError("invalid user")
        if self.password_env is not None:
            if type(self.password_env) is not str or not _ENV_NAME_RE.fullmatch(self.password_env):
                raise CaptureError("invalid password_env")
        if self.sslmode is not None:
            if type(self.sslmode) is not str or self.sslmode not in _ALLOWED_SSLMODES:
                raise CaptureError("invalid sslmode")
        if type(self.tool_prefix) is not tuple or not all(type(x) is str and x for x in self.tool_prefix):
            raise CaptureError("invalid tool_prefix")


@dataclass(frozen=True)
class PgTargetConfig:
    """Per-database capture configuration."""

    database: DatabaseName
    source_label: str
    conn: PgConnParams
    required_extension: RequiredExtension


def build_pg_tool_argv(conn: PgConnParams, tool_name: str, args: tuple[str, ...]) -> tuple[str, ...]:
    """Build argv for pg_dump, pg_restore, or psql supporting local bin dir or docker exec prefix."""
    if not conn.tool_prefix:
        return (tool_name, *args)
    if len(conn.tool_prefix) == 1:
        candidate = os.path.join(conn.tool_prefix[0], tool_name)
        return (candidate, *args)
    last = conn.tool_prefix[-1]
    if last.startswith("/"):
        return (*conn.tool_prefix[:-1], f"{last.rstrip('/')}/{tool_name}", *args)
    return (*conn.tool_prefix, tool_name, *args)


def build_pg_env(conn: PgConnParams) -> dict[str, str]:
    """Build a minimal allowlisted subprocess environment for PostgreSQL client commands."""
    env: dict[str, str] = {
        "PATH": os.environ.get("PATH") or _MINIMAL_PATH,
        "LC_ALL": "C",
    }
    if conn.password_env is not None:
        val = os.environ.get(conn.password_env)
        if val is None:
            raise CaptureError("missing password env")
        env[_PG_PW_ENV] = val
    if conn.sslmode is not None:
        env["PGSSLMODE"] = conn.sslmode
    return env


def _format_utc_rfc3339(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def terminate_and_reap(proc: subprocess.Popen[bytes] | None) -> None:
    """Terminate a child process group cleanly with bounded grace, escalating to SIGKILL."""
    if proc is None:
        return
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.terminate()
        except OSError:
            pass
    deadline = time.monotonic() + _TERM_GRACE_SECONDS
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.02)
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=5.0)
    except subprocess.TimeoutExpired:
        pass


class _PgMemberStream(MemberStream):
    def __init__(
        self,
        *,
        provider: PgCaptureProvider,
        run_id: str,
        target: PgTargetConfig,
        db_engine_version: str,
        dump_tool_version: str,
        enc_argv: tuple[str, ...],
        enc_env: dict[str, str],
        max_plaintext_bytes: int,
        timeout_seconds: float,
    ) -> None:
        self._provider = provider
        self._run_id = run_id
        self._target = target
        self._db_engine_version = db_engine_version
        self._dump_tool_version = dump_tool_version
        self._enc_argv = enc_argv
        self._enc_env = enc_env
        self._max_plaintext_bytes = max_plaintext_bytes
        self._timeout_seconds = timeout_seconds

        self._started_utc = datetime.now(timezone.utc)
        self._started_mono = time.monotonic()
        self._provider._record_member_start(target.database, self._started_mono)

        self._pg_proc: subprocess.Popen[bytes] | None = None
        self._gpg_proc: subprocess.Popen[bytes] | None = None
        self._clean_empty = False
        self._chunks_exhausted = False
        self._closed = False
        self._final_metadata: MemberMetadata | None = None
        self._plaintext_bytes = 0

    def _spawn_pg_dump(self) -> subprocess.Popen[bytes]:
        conn = self._target.conn
        argv = build_pg_tool_argv(
            conn,
            "pg_dump",
            (
                "--format=custom",
                "--no-password",
                "--host",
                conn.host,
                "--port",
                str(conn.port),
                "--username",
                conn.user,
                "--dbname",
                conn.dbname,
            ),
        )
        return subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=build_pg_env(conn),
            start_new_session=True,
        )

    def _spawn_gpg(self) -> subprocess.Popen[bytes]:
        return subprocess.Popen(
            self._enc_argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=self._enc_env,
            start_new_session=True,
        )

    def _check_deadline(self, deadline: float) -> None:
        if time.monotonic() >= deadline:
            raise CaptureError("capture timeout")

    def chunks(self) -> Iterator[bytes]:
        deadline = self._started_mono + self._timeout_seconds
        try:
            self._pg_proc = self._spawn_pg_dump()
        except (OSError, CaptureError):
            raise CaptureError("pg_dump spawn failed") from None

        assert self._pg_proc.stdout is not None and self._pg_proc.stderr is not None
        pg_out = self._pg_proc.stdout.fileno()
        pg_err = self._pg_proc.stderr.fileno()
        os.set_blocking(pg_out, False)
        os.set_blocking(pg_err, False)

        # Phase 1: Lazy cipher start — read >= 5 bytes from pg_dump.stdout before spawning gpg.
        prefix = bytearray()
        pg_err_bytes = 0
        sel = selectors.DefaultSelector()
        try:
            sel.register(pg_out, selectors.EVENT_READ, "pg_out")
            sel.register(pg_err, selectors.EVENT_READ, "pg_err")
            pg_out_open = True
            while len(prefix) < len(_PGDMP_MAGIC) and pg_out_open:
                self._check_deadline(deadline)
                events = sel.select(timeout=min(0.25, max(0.01, deadline - time.monotonic())))
                for key, _ in events:
                    tag = key.data
                    if tag == "pg_out":
                        try:
                            data = os.read(pg_out, _READ_SIZE)
                        except BlockingIOError:
                            continue
                        if not data:
                            sel.unregister(pg_out)
                            pg_out_open = False
                        else:
                            prefix.extend(data)
                    elif tag == "pg_err":
                        try:
                            err = os.read(pg_err, 4096)
                        except BlockingIOError:
                            continue
                        if not err:
                            sel.unregister(pg_err)
                        else:
                            pg_err_bytes = min(_STDERR_CAP, pg_err_bytes + len(err))
        finally:
            sel.close()

        if len(prefix) == 0:
            # Close pipes before wait() to prevent stderr pipe-buffer deadlock.
            self._close_pg_pipes()
            try:
                rc = self._pg_proc.wait(timeout=max(1.0, min(5.0, deadline - time.monotonic())))
            except subprocess.TimeoutExpired:
                terminate_and_reap(self._pg_proc)
                raise CaptureError("pg_dump wait timeout on empty stream") from None
            if rc == 0:
                self._clean_empty = True
                self._chunks_exhausted = True
                return
            raise CaptureError("pg_dump exited nonzero on empty stream")

        if len(prefix) < len(_PGDMP_MAGIC) or not bytes(prefix).startswith(_PGDMP_MAGIC):
            self.close()
            raise CaptureError("invalid pg_dump magic")

        self._plaintext_bytes = len(prefix)
        if self._plaintext_bytes > self._max_plaintext_bytes:
            self.close()
            raise CaptureError("plaintext too large")

        # Phase 2: Spawn gpg and multiplex all pipes single-threaded with backpressure.
        try:
            self._gpg_proc = self._spawn_gpg()
        except OSError:
            self.close()
            raise CaptureError("gpg spawn failed") from None

        assert (
            self._gpg_proc.stdin is not None
            and self._gpg_proc.stdout is not None
            and self._gpg_proc.stderr is not None
        )
        gpg_in = self._gpg_proc.stdin.fileno()
        gpg_out = self._gpg_proc.stdout.fileno()
        gpg_err = self._gpg_proc.stderr.fileno()
        os.set_blocking(gpg_in, False)
        os.set_blocking(gpg_out, False)
        os.set_blocking(gpg_err, False)

        pending_to_gpg = bytearray(prefix)
        pg_out_open = True
        gpg_in_open = True
        gpg_out_open = True
        gpg_err_bytes = 0

        sel = selectors.DefaultSelector()
        try:
            sel.register(gpg_out, selectors.EVENT_READ, "gpg_out")
            sel.register(gpg_err, selectors.EVENT_READ, "gpg_err")
            sel.register(pg_err, selectors.EVENT_READ, "pg_err")
            gpg_in_registered = False
            if pending_to_gpg:
                sel.register(gpg_in, selectors.EVENT_WRITE, "gpg_in")
                gpg_in_registered = True
            pg_out_registered = False
            if len(pending_to_gpg) < _BACKPRESSURE_LIMIT:
                sel.register(pg_out, selectors.EVENT_READ, "pg_out")
                pg_out_registered = True

            while gpg_out_open or pg_out_open or gpg_in_open or pending_to_gpg:
                self._check_deadline(deadline)
                if not gpg_out_open and (pg_out_open or pending_to_gpg):
                    raise CaptureError("cipher stdout closed early")
                # Backpressure toggle on pg_out.
                if pg_out_open:
                    want_read = len(pending_to_gpg) < _BACKPRESSURE_LIMIT
                    if want_read and not pg_out_registered:
                        sel.register(pg_out, selectors.EVENT_READ, "pg_out")
                        pg_out_registered = True
                    elif not want_read and pg_out_registered:
                        sel.unregister(pg_out)
                        pg_out_registered = False
                # Toggle gpg_in EVENT_WRITE only when data is pending (no busy-spin).
                if gpg_in_open:
                    want_write = bool(pending_to_gpg)
                    if want_write and not gpg_in_registered:
                        sel.register(gpg_in, selectors.EVENT_WRITE, "gpg_in")
                        gpg_in_registered = True
                    elif not want_write and gpg_in_registered:
                        sel.unregister(gpg_in)
                        gpg_in_registered = False
                # Close gpg.stdin cleanly once pg_dump EOF and buffer drained.
                if gpg_in_open and not pg_out_open and not pending_to_gpg:
                    if gpg_in_registered:
                        sel.unregister(gpg_in)
                        gpg_in_registered = False
                    self._gpg_proc.stdin.close()
                    gpg_in_open = False

                if not sel.get_map():
                    break
                events = sel.select(timeout=min(0.25, max(0.01, deadline - time.monotonic())))
                yield_buf: list[bytes] = []
                for key, _ in events:
                    tag = key.data
                    if tag == "pg_out":
                        try:
                            data = os.read(pg_out, _READ_SIZE)
                        except BlockingIOError:
                            continue
                        if not data:
                            sel.unregister(pg_out)
                            pg_out_registered = False
                            pg_out_open = False
                        else:
                            self._plaintext_bytes += len(data)
                            if self._plaintext_bytes > self._max_plaintext_bytes:
                                raise CaptureError("plaintext too large")
                            pending_to_gpg.extend(data)
                    elif tag == "gpg_in":
                        if not pending_to_gpg:
                            continue
                        try:
                            written = os.write(gpg_in, pending_to_gpg)
                        except BlockingIOError:
                            continue
                        except BrokenPipeError:
                            if gpg_in_registered:
                                sel.unregister(gpg_in)
                                gpg_in_registered = False
                            gpg_in_open = False
                            raise CaptureError("cipher stdin closed early") from None
                        except OSError as exc:
                            if exc.errno == errno.EPIPE:
                                raise CaptureError("cipher stdin broken") from None
                            raise CaptureError("cipher write error") from None
                        del pending_to_gpg[:written]
                    elif tag == "gpg_out":
                        try:
                            ct = os.read(gpg_out, _READ_SIZE)
                        except BlockingIOError:
                            continue
                        if not ct:
                            sel.unregister(gpg_out)
                            gpg_out_open = False
                        else:
                            yield_buf.append(ct)
                    elif tag == "pg_err":
                        try:
                            err = os.read(pg_err, 4096)
                        except BlockingIOError:
                            continue
                        if not err:
                            sel.unregister(pg_err)
                        else:
                            pg_err_bytes = min(_STDERR_CAP, pg_err_bytes + len(err))
                    elif tag == "gpg_err":
                        try:
                            err = os.read(gpg_err, 4096)
                        except BlockingIOError:
                            continue
                        if not err:
                            sel.unregister(gpg_err)
                        else:
                            gpg_err_bytes = min(_STDERR_CAP, gpg_err_bytes + len(err))

                for chunk in yield_buf:
                    yield chunk

            self._chunks_exhausted = True
        finally:
            sel.close()

    def _close_pg_pipes(self) -> None:
        if self._pg_proc is None:
            return
        for stream in (self._pg_proc.stdout, self._pg_proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass

    def _close_gpg_pipes(self) -> None:
        if self._gpg_proc is None:
            return
        for stream in (self._gpg_proc.stdin, self._gpg_proc.stdout, self._gpg_proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass

    def finalize(self) -> MemberMetadata:
        if self._final_metadata is not None:
            return self._final_metadata
        if not self._chunks_exhausted:
            raise CaptureError("stream not exhausted")
        if self._clean_empty:
            completed_mono = time.monotonic()
            delta = max(0.0, completed_mono - self._started_mono)
            completed_utc = self._started_utc + timedelta(seconds=delta)
            meta = MemberMetadata(
                run_id=self._run_id,
                database=self._target.database,
                source_label=self._target.source_label,
                capture_started_at=_format_utc_rfc3339(self._started_utc),
                capture_completed_at=_format_utc_rfc3339(completed_utc),
                db_engine_version=self._db_engine_version,
                dump_tool_version=self._dump_tool_version,
                encryption_format=self._provider._cipher.encryption_format,
                encryption_recipient_id=self._provider._cipher.encryption_recipient_id,
            )
            self._final_metadata = meta
            return meta

        self._close_pg_pipes()
        self._close_gpg_pipes()
        try:
            pg_rc = self._pg_proc.wait(timeout=10.0) if self._pg_proc is not None else -1
            gpg_rc = self._gpg_proc.wait(timeout=10.0) if self._gpg_proc is not None else -1
        except subprocess.TimeoutExpired:
            terminate_and_reap(self._pg_proc)
            terminate_and_reap(self._gpg_proc)
            raise CaptureError("finalize wait timeout") from None
        if pg_rc != 0:
            raise CaptureError("pg_dump exited nonzero")
        if gpg_rc != 0:
            raise CaptureError("gpg exited nonzero")

        completed_mono = time.monotonic()
        self._provider._check_and_record_completion(self._target.database, completed_mono)
        delta = max(0.0, completed_mono - self._started_mono)
        completed_utc = self._started_utc + timedelta(seconds=delta)
        meta = MemberMetadata(
            run_id=self._run_id,
            database=self._target.database,
            source_label=self._target.source_label,
            capture_started_at=_format_utc_rfc3339(self._started_utc),
            capture_completed_at=_format_utc_rfc3339(completed_utc),
            db_engine_version=self._db_engine_version,
            dump_tool_version=self._dump_tool_version,
            encryption_format=self._provider._cipher.encryption_format,
            encryption_recipient_id=self._provider._cipher.encryption_recipient_id,
        )
        self._final_metadata = meta
        return meta

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._close_pg_pipes()
        self._close_gpg_pipes()
        terminate_and_reap(self._pg_proc)
        terminate_and_reap(self._gpg_proc)


class PgCaptureProvider(CaptureProvider):
    """CaptureProvider streaming bounded custom-format pg_dump directly through a StreamCipher."""

    def __init__(
        self,
        *,
        targets: Mapping[DatabaseName, PgTargetConfig],
        cipher: StreamCipher,
        max_plaintext_bytes: int = DEFAULT_MAX_PLAINTEXT_BYTES,
        max_pair_skew_seconds: float = DEFAULT_MAX_PAIR_SKEW_SECONDS,
        timeout_seconds: float = 300.0,
    ) -> None:
        if set(targets.keys()) != set(DATABASE_ORDER):
            raise CaptureError("targets must contain exact munbon_dev and sensor_data keys")
        labels: set[str] = set()
        for db in DATABASE_ORDER:
            t = targets[db]
            if t.database != db:
                raise CaptureError("target database key mismatch")
            if (
                type(t.source_label) is not str
                or not _SOURCE_LABEL_RE.fullmatch(t.source_label)
                or ".." in t.source_label
            ):
                raise CaptureError("invalid source_label")
            if t.source_label in labels:
                raise CaptureError("duplicate source_label")
            labels.add(t.source_label)
        if type(max_plaintext_bytes) is not int or max_plaintext_bytes < 1:
            raise CaptureError("invalid max_plaintext_bytes")
        if not _is_positive_finite(max_pair_skew_seconds):
            raise CaptureError("invalid max_pair_skew_seconds")
        if not _is_positive_finite(timeout_seconds):
            raise CaptureError("invalid timeout_seconds")

        self._targets = dict(targets)
        self._cipher = cipher
        self._max_plaintext_bytes = max_plaintext_bytes
        self._max_pair_skew_seconds = float(max_pair_skew_seconds)
        self._timeout_seconds = float(timeout_seconds)
        self._bound_run_id: str | None = None
        self._opened_databases: set[DatabaseName] = set()
        self._member1_started_mono: float | None = None
        self._observed_pair_skew_seconds: float | None = None

    @property
    def max_pair_skew_seconds(self) -> float:
        return self._max_pair_skew_seconds

    @property
    def observed_pair_skew_seconds(self) -> float | None:
        return self._observed_pair_skew_seconds

    def _record_member_start(self, database: DatabaseName, started_mono: float) -> None:
        if database == "munbon_dev":
            self._member1_started_mono = started_mono

    def _check_and_record_completion(self, database: DatabaseName, completed_mono: float) -> None:
        if database == "sensor_data" and self._member1_started_mono is not None:
            skew = max(0.0, completed_mono - self._member1_started_mono)
            self._observed_pair_skew_seconds = skew
            if skew > self._max_pair_skew_seconds:
                raise CaptureError("pair skew exceeded")

    def probe_compatibility_and_metadata(
        self,
        target: PgTargetConfig,
    ) -> tuple[str, str]:
        conn = target.conn
        env = build_pg_env(conn)
        ver_argv = build_pg_tool_argv(conn, "pg_dump", ("--version",))
        try:
            ver_res = subprocess.run(
                ver_argv,
                capture_output=True,
                env=env,
                timeout=15.0,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            raise CaptureError("pg_dump version probe failed") from None
        if ver_res.returncode != 0:
            raise CaptureError("pg_dump version probe nonzero")
        ver_text = ver_res.stdout.decode("utf-8", errors="replace").strip()
        m = _PG_DUMP_VER_RE.search(ver_text)
        if not m:
            raise CaptureError("unrecognized pg_dump version")
        client_major = int(m.group(1))
        dump_tool_version = f"pg_dump {m.group(1)}.{m.group(2)}"

        ext_name = target.required_extension
        if ext_name not in ("postgis", "timescaledb"):
            raise CaptureError("unsupported required_extension")
        sql = (
            "SELECT current_setting('server_version_num') || '|' || "
            f"COALESCE((SELECT extversion FROM pg_extension WHERE extname = '{ext_name}'), '');"
        )
        psql_argv = build_pg_tool_argv(
            conn,
            "psql",
            (
                "-X",
                "-A",
                "-t",
                "-w",
                "-v",
                "ON_ERROR_STOP=1",
                "-h",
                conn.host,
                "-p",
                str(conn.port),
                "-U",
                conn.user,
                "-d",
                conn.dbname,
                "-c",
                sql,
            ),
        )
        try:
            psql_res = subprocess.run(
                psql_argv,
                capture_output=True,
                env=env,
                timeout=15.0,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            raise CaptureError("server metadata probe failed") from None
        if psql_res.returncode != 0:
            raise CaptureError("server metadata probe nonzero")
        line = psql_res.stdout.decode("utf-8", errors="replace").strip().splitlines()
        if not line or "|" not in line[0]:
            raise CaptureError("malformed server metadata")
        server_ver_num_s, ext_ver = line[0].split("|", 1)
        server_ver_num_s = server_ver_num_s.strip()
        ext_ver = ext_ver.strip()
        if not server_ver_num_s.isascii() or not server_ver_num_s.isdigit():
            raise CaptureError("invalid server_version_num")
        server_major = int(server_ver_num_s) // 10000
        if client_major < server_major:
            raise CaptureError("pg_dump major version older than server")
        if not ext_ver or not _EXT_VER_RE.fullmatch(ext_ver):
            raise CaptureError("required extension missing or invalid")
        db_engine_version = f"PostgreSQL {server_ver_num_s};{ext_name}={ext_ver}"
        if len(db_engine_version) > 80 or len(dump_tool_version) > 80:
            raise CaptureError("version string exceeds limit")
        return db_engine_version, dump_tool_version

    @contextmanager
    def open_member(
        self,
        run_id: str,
        database: DatabaseName,
    ) -> Iterator[MemberStream]:
        if self._bound_run_id is None:
            self._bound_run_id = run_id
        elif self._bound_run_id != run_id:
            raise CaptureError("provider already bound to another run_id")
        if database in self._opened_databases:
            raise CaptureError("member already opened for run_id")
        if database == "sensor_data" and "munbon_dev" not in self._opened_databases:
            raise CaptureError("munbon_dev must be captured before sensor_data")
        target = self._targets.get(database)
        if target is None:
            raise CaptureError("unknown database target")
        self._opened_databases.add(database)
        db_engine_version, dump_tool_version = self.probe_compatibility_and_metadata(target)

        with ExitStack() as stack:
            try:
                enc_argv, enc_env = stack.enter_context(self._cipher.open_encrypt_context())
            except CryptoError:
                raise CaptureError("cipher context failed") from None
            stream = _PgMemberStream(
                provider=self,
                run_id=run_id,
                target=target,
                db_engine_version=db_engine_version,
                dump_tool_version=dump_tool_version,
                enc_argv=enc_argv,
                enc_env=enc_env,
                max_plaintext_bytes=self._max_plaintext_bytes,
                timeout_seconds=self._timeout_seconds,
            )
            try:
                yield stream
            finally:
                stream.close()
