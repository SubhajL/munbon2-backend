"""Offline inventory of the pinned C1 hold. Never interpret held content."""

from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager, ExitStack
from dataclasses import dataclass
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import select
import selectors
import signal
import stat
import subprocess
import sys
import time

_SOURCE = "37700d521f841693e420cc3416ab788293053f95"
_ROOTS = (
    "1816803.jpg",
    "Book1.xlsx",
    "Functional Requirements and Techinal Specifications for AI-based Automatic Control of Munbon Irrigation Project 2025-05-21 V0.1 SL.docx",
    "Munbon_API_Postman_Collection.json",
    "RTU Name and Location Phase 1 and 2 2025-08-11 V0.2 SL.xlsx",
    "SCADA Section Detailed Information 2023-12-06 V0.5 SL (3).xlsx",
    "SCADA Section Detailed Information 2024-01-15 V0.9 SL.xlsx",
    "SW Only PCA RID LNR1(25M) 2025-07-13 V0.5 SL.xlsx",
    "Water_Gate_Controller_V_1_2 (1).ipynb",
    "aos_weather_data_2024-07-04_to_2024-10-31.xlsx",
    "irrigation network.png",
    "ros_excel_structure.json",
    "royal_gazette_architecture.pptx",
    "royal_gazette_architecture.py",
    "water_gate_controller_v_1_2.py",
    "คบ.มูลบน_ROS_ฤดูฝน(2568).xlsm",
)
_BUCKETS = {
    "": (16, 10723820),
    "csv_exports": (35, 14917253),
    "Smartfarm_20251013_V0.4_PM": (1, 3978),
    "Waterlevel__update71025": (1, 3244),
    "ridmb_parcelland_yieldgistda_vw__xx 2": (3, 238),
    "พิกัด_SV_F_อุปกรณ์วัดความชื้น_2025-10-13 V0.2_PM": (3, 8821),
}
_EXECUTABLE = "csv_exports/export_munbon_dev.sh"
_MAC = sys.platform == "darwin"
_TEMP = Path("/private/tmp" if _MAC else "/tmp")
_GIT = "git"
_DEADLINE = 20
_NAME = "c1-manifest.json"
_DIRECTORY = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
_OID = re.compile(rb"[a-f0-9]{40}")
_USAGE = ("Usage: c1_inventory.py inventory|manifest|verify --repo ABS --source FULL "
          "[--out-dir ABS (manifest) | --manifest ABS (verify)]")
_STATUSES = {"inventory": "INVENTORIED", "manifest": "MANIFEST_CREATED", "verify": "LOCAL_VERIFIED"}


class Failure(Exception):
    """Only stable categories cross the CLI boundary."""


@dataclass(frozen=True)
class Entry:
    path: str
    mode: str
    oid: str
    size: int


def _wait_strategy() -> str:
    if signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL:
        raise Failure("GIT_FAILURE")
    if callable(getattr(os, "waitid", None)) and all(
        hasattr(os, key) for key in ("P_PID", "WEXITED", "WNOWAIT", "WNOHANG", "CLD_EXITED")
    ):
        return "waitid"
    if (_MAC and callable(getattr(select, "kqueue", None))
            and callable(getattr(select, "kevent", None)) and all(
                hasattr(select, key) for key in ("KQ_FILTER_PROC", "KQ_EV_ADD", "KQ_EV_ONESHOT",
                                                 "KQ_NOTE_EXIT", "KQ_EV_ERROR")
            )):
        return "kqueue"
    raise Failure("GIT_FAILURE")


def _observe_exit(pid: int, deadline: float, strategy: str) -> bool:
    """Keep the leader waitable. Return True only for a known successful exit."""
    if strategy == "waitid":
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Failure("GIT_FAILURE")
            event = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT | os.WNOHANG)
            if event is not None and event.si_pid == pid:
                return event.si_code == os.CLD_EXITED and event.si_status == 0
            time.sleep(min(0.001, remaining))

    # Darwin Python 3.11 lacks waitid. NOTE_EXIT does not supply the exit code.
    # An already exited child can disappear from the event table before registration.
    with closing(select.kqueue()) as queue:
        watch = select.kevent(pid, filter=select.KQ_FILTER_PROC,
                              flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                              fflags=select.KQ_NOTE_EXIT)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise Failure("GIT_FAILURE")
        try:
            events = queue.control([watch], 1, remaining)
        except ProcessLookupError:
            return False
        if not events or events[0].ident != pid:
            raise Failure("GIT_FAILURE")
        event = events[0]
        if event.flags & select.KQ_EV_ERROR:
            if event.data != errno.ESRCH:
                raise Failure("GIT_FAILURE")
        elif not event.fflags & select.KQ_NOTE_EXIT:
            raise Failure("GIT_FAILURE")
        return False


def _stop_group(pid: int, exited: bool) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except PermissionError:
        # Darwin can return EPERM for a group containing only an exited leader.
        if not (_MAC and exited):
            if not exited:
                os.kill(pid, signal.SIGKILL)
            raise


def git_bytes(repo: Path, args: Sequence[str], limit: int) -> bytes:
    strategy = _wait_strategy()
    env = {
        "PATH": ("/opt/homebrew/bin:/usr/local/bin:" if _MAC else "") + "/usr/bin:/bin",
        "LC_ALL": "C", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1", "GIT_PAGER": "cat",
        "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "GIT_ALLOW_PROTOCOL": "",
    }
    command = [_GIT, "--no-lazy-fetch", "--no-pager", "-c", "core.fsmonitor=false", *args]
    deadline = time.monotonic() + _DEADLINE
    output = bytearray()
    try:
        with selectors.DefaultSelector() as selector, subprocess.Popen(
            command, cwd=repo, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0, start_new_session=True,
        ) as child:
            try:
                selector.register(child.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not selector.select(remaining):
                        raise Failure("GIT_FAILURE")
                    chunk = os.read(child.stdout.fileno(), min(65536, limit + 1 - len(output)))
                    if not chunk:
                        break
                    output.extend(chunk)
                    if len(output) > limit:
                        raise Failure("GIT_FAILURE")
                success = _observe_exit(child.pid, deadline, strategy)
            except ChildProcessError as exc:
                # Never signal a PID whose wait ownership was lost.
                raise Failure("GIT_FAILURE") from exc
            except BaseException:
                _stop_group(child.pid, exited=False)
                raise
            else:
                # Clean up possible helpers before the leader can be reaped.
                if not success:
                    _stop_group(child.pid, exited=True)
            finally:
                status = child.wait()
            if status == 1 and list(args) == ["rev-parse", "--verify", "--quiet", _SOURCE + "^{commit}"]:
                raise Failure("SOURCE_MISMATCH")
            if status:
                raise Failure("GIT_FAILURE")
    except (OSError, subprocess.SubprocessError) as exc:
        raise Failure("GIT_FAILURE") from exc
    return bytes(output)


def bind_source(repo: Path, source: str) -> tuple[Path, str, str]:
    try:
        if source != _SOURCE or not repo.is_absolute() or not repo.is_dir() or repo.resolve() != repo:
            raise Failure("SOURCE_MISMATCH")
    except (OSError, RuntimeError, ValueError) as exc:
        raise Failure("SOURCE_MISMATCH") from exc
    if not (repo / ".git").exists():
        raise Failure("SOURCE_MISMATCH")
    root = git_bytes(repo, ["rev-parse", "--show-toplevel"], 4096)
    if not root.endswith(b"\n") or not root.startswith(b"/"):
        raise Failure("GIT_FAILURE")
    if root != os.fsencode(repo) + b"\n":
        raise Failure("SOURCE_MISMATCH")
    probe = ["rev-parse", "--verify", "--quiet"]
    if git_bytes(repo, [*probe, source + "^{commit}"], 4096) != source.encode() + b"\n":
        raise Failure("GIT_FAILURE")
    kind = git_bytes(repo, ["cat-file", "-t", source], 4096)
    if kind in {b"tag\n", b"blob\n", b"tree\n"}:
        raise Failure("SOURCE_MISMATCH")
    if kind != b"commit\n":
        raise Failure("GIT_FAILURE")
    head = git_bytes(repo, [*probe, "HEAD^{commit}"], 4096)
    if not head.endswith(b"\n") or not _OID.fullmatch(head[:-1]):
        raise Failure("GIT_FAILURE")
    return repo, source, head[:-1].decode("ascii")


def _snapshot(repo: Path, oid: str) -> dict[str, Entry]:
    raw = git_bytes(repo, ["ls-tree", "-r", "-l", "-z", "--full-tree", oid], 8 << 20)
    if raw and not raw.endswith(b"\0"):
        raise Failure("GIT_FAILURE")
    entries = {}
    totals = dict.fromkeys(_BUCKETS, (0, 0))
    for record in raw[:-1].split(b"\0") if raw else ():
        header, sep, name = record.partition(b"\t")
        fields = header.split(b" ", 3)
        if not sep or not name or len(fields) != 4 or not _OID.fullmatch(fields[2]):
            raise Failure("GIT_FAILURE")
        mode, kind, obj, size = fields
        size = size.lstrip(b" ")
        if kind == b"blob" and mode in {b"100644", b"100755", b"120000"}:
            if not size.isdigit() or len(size) > 12:
                raise Failure("GIT_FAILURE")
        elif (kind, mode, size) != (b"commit", b"160000", b"-"):
            raise Failure("GIT_FAILURE")
        path = name.decode("utf-8", "surrogateescape")
        top, slash, _ = path.partition("/")
        if top in _ROOTS:
            bucket = ""
            if slash:
                raise Failure("INVENTORY_MISMATCH")
        elif top and top in _BUCKETS:
            bucket = top
            if not slash:
                raise Failure("INVENTORY_MISMATCH")
        else:
            continue
        required = b"100755" if path == _EXECUTABLE else b"100644"
        if (kind != b"blob" or mode != required or path in entries or "\\" in path
                or any(part in {"", ".", "..", ".git"} for part in path.split("/"))
                or not path.isprintable()):
            raise Failure("INVENTORY_MISMATCH")
        entry = Entry(path, mode.decode(), obj.decode(), int(size))
        entries[path] = entry
        count, length = totals[bucket]
        totals[bucket] = count + 1, length + entry.size
    if totals != _BUCKETS or _EXECUTABLE not in entries or not set(_ROOTS) <= entries.keys():
        raise Failure("INVENTORY_MISMATCH")
    return entries


def select_entries(repo: Path, source: str, head: str) -> tuple[Entry, ...]:
    pinned = _snapshot(repo, source)
    if pinned != _snapshot(repo, head):
        raise Failure("INVENTORY_MISMATCH")
    return tuple(pinned[path] for path in sorted(pinned, key=str.encode))


def _json(value: dict) -> bytes:
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


def encode_manifest(repo: Path, source: str, entries: tuple[Entry, ...]) -> bytes:
    files = []
    for entry in entries:
        blob = git_bytes(repo, ["cat-file", "blob", entry.oid], 16 << 20)
        if len(blob) != entry.size:
            raise Failure("INVENTORY_MISMATCH")
        files.append(dict(path=entry.path, mode=entry.mode, bytes=entry.size,
                          sha256=hashlib.sha256(blob).hexdigest()))
    return _json(dict(schema="munbon.c1.local/v1", source_commit=source, hold=True,
                      file_count=len(files), total_bytes=sum(e.size for e in entries), files=files))


def _check_directory(parent: int, fd: int, name: str) -> None:
    info = os.fstat(fd)
    try:
        current = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError as exc:
        raise Failure("UNSAFE_PATH") from exc
    if (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700
            or not os.path.samestat(info, current)):
        raise Failure("UNSAFE_PATH")


@contextmanager
def _private(directory: Path, *, publishing: bool = False) -> Iterator[tuple[int, int]]:
    if directory.parent != _TEMP or not re.fullmatch(r"munbon-c1\.[A-Za-z0-9]{8}", directory.name):
        raise Failure("UNSAFE_PATH")
    with ExitStack() as stack:
        try:
            parent = os.open(_TEMP, _DIRECTORY)
            stack.callback(os.close, parent)
            fd = os.open(directory.name, _DIRECTORY, dir_fd=parent)
            stack.callback(os.close, fd)
            _check_directory(parent, fd, directory.name)
            for ancestor in directory.parents:
                if os.path.lexists(ancestor / ".git") or (
                    (ancestor / "HEAD").is_file() and (ancestor / "objects").is_dir()
                ):
                    raise Failure("UNSAFE_PATH")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                if publishing and _NAME in os.listdir(fd):
                    raise Failure("EXISTS") from exc
                raise Failure("UNSAFE_PATH") from exc
        except (FileNotFoundError, NotADirectoryError, PermissionError) as exc:
            raise Failure("UNSAFE_PATH") from exc
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise Failure("UNSAFE_PATH") from exc
            raise Failure("IO_FAILURE") from exc
        try:
            yield parent, fd
            _check_directory(parent, fd, directory.name)
        except OSError as exc:
            raise Failure("IO_FAILURE") from exc


def _named_file(fd: int, name: str, *, missing: str = "UNSAFE_PATH") -> os.stat_result:
    try:
        return os.stat(name, dir_fd=fd, follow_symlinks=False)
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise Failure(missing) from exc


def _require_private_file(info: os.stat_result, links: int) -> None:
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != links or info.st_size > 65536):
        raise Failure("UNSAFE_PATH")


def _check_file(fd: int, name: str, file: int, links: int, *, missing: str = "UNSAFE_PATH") -> os.stat_result:
    info = os.fstat(file)
    _require_private_file(info, links)
    if not os.path.samestat(info, _named_file(fd, name, missing=missing)):
        raise Failure("UNSAFE_PATH")
    return info


def publish_private(directory: Path, payload: bytes) -> None:
    with _private(directory, publishing=True) as (parent, fd):
        names = os.listdir(fd)
        if _NAME in names:
            raise Failure("EXISTS")
        if names:
            raise Failure("UNSAFE_PATH")
        temp = ".part-" + secrets.token_hex(16)
        out = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        try:
            os.fchmod(out, 0o600)
            remaining = memoryview(payload)
            while remaining:
                written = os.write(out, remaining)
                if written <= 0:
                    raise Failure("IO_FAILURE")
                remaining = remaining[written:]
            os.fsync(out)
            _check_directory(parent, fd, directory.name)
            if _check_file(fd, temp, out, 1).st_size != len(payload):
                raise Failure("IO_FAILURE")
            try:
                os.link(temp, _NAME, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            except FileExistsError as exc:
                raise Failure("EXISTS") from exc
            _check_file(fd, _NAME, out, 2)
        finally:
            try:
                current = os.stat(temp, dir_fd=fd, follow_symlinks=False)
                if not os.path.samestat(current, os.fstat(out)):
                    raise Failure("UNSAFE_PATH")
                os.unlink(temp, dir_fd=fd)
            finally:
                os.close(out)
        _verify_at(fd, payload, mismatch="IO_FAILURE", missing="IO_FAILURE")


def _verify_at(
    fd: int, expected: bytes, *, mismatch: str = "MANIFEST_MISMATCH", missing: str = "UNSAFE_PATH"
) -> None:
    if os.listdir(fd) != [_NAME]:
        raise Failure("UNSAFE_PATH")
    named = _named_file(fd, _NAME, missing=missing)
    _require_private_file(named, 1)
    try:
        file = os.open(_NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise Failure("UNSAFE_PATH") from exc
        if isinstance(exc, (FileNotFoundError, NotADirectoryError)):
            raise Failure(missing) from exc
        current = _named_file(fd, _NAME, missing=missing)
        _require_private_file(current, 1)
        if not os.path.samestat(named, current):
            raise Failure("UNSAFE_PATH") from exc
        raise
    try:
        before = _check_file(fd, _NAME, file, 1, missing=missing)
        if not os.path.samestat(named, before):
            raise Failure("UNSAFE_PATH")
        with os.fdopen(file, "rb", closefd=False) as stream:
            contents = stream.read(65537)
        after = _check_file(fd, _NAME, file, 1, missing=missing)
        if (before.st_ctime_ns, before.st_mtime_ns) != (after.st_ctime_ns, after.st_mtime_ns):
            raise Failure("UNSAFE_PATH")
        if contents != expected:
            raise Failure(mismatch)
    finally:
        os.close(file)


def verify_private(path: Path, expected: bytes) -> None:
    if path.name != _NAME:
        raise Failure("UNSAFE_PATH")
    with _private(path.parent) as (_, fd):
        _verify_at(fd, expected)


def _options(argv: Sequence[str]) -> tuple[str, dict[str, str]]:
    if not argv or argv[0] not in _STATUSES or len(argv) % 2 != 1:
        raise Failure("USAGE")
    mode = argv[0]
    required = {"--repo", "--source"}
    if mode != "inventory":
        required.add("--out-dir" if mode == "manifest" else "--manifest")
    options = dict(zip(argv[1::2], argv[2::2]))
    if (options.keys() != required or len(options) * 2 + 1 != len(argv)
            or any(not value or value.startswith("-") for value in options.values())):
        raise Failure("USAGE")
    for key, value in options.items():
        if key != "--source" and str(Path(value)) != value:
            raise Failure("SOURCE_MISMATCH" if key == "--repo" else "UNSAFE_PATH")
    return mode, options


def _emit(message: str, rc: int) -> int:
    try:
        print(message, flush=True)
        return rc
    except (OSError, ValueError):
        # Prevent interpreter shutdown from retrying a failed buffered flush.
        sys.stdout = None
        return 4


def main(argv: Sequence[str]) -> int:
    if sys.stdout is None:
        return 4
    if list(argv) in (["--help"], ["-h"]):
        return _emit(_USAGE, 0)
    try:
        mode, options = _options(argv)
        repo, source, head = bind_source(Path(options["--repo"]), options["--source"])
        entries = select_entries(repo, source, head)
        if mode != "inventory":
            directory = (Path(options["--out-dir"]) if mode == "manifest"
                         else Path(options["--manifest"]).parent)
            if directory.is_relative_to(repo):
                raise Failure("UNSAFE_PATH")
            for option in ("--git-dir", "--git-common-dir"):
                raw = git_bytes(repo, ["rev-parse", "--path-format=absolute", option], 4096)
                if not raw.startswith(b"/") or not raw.endswith(b"\n") or b"\0" in raw:
                    raise Failure("GIT_FAILURE")
                try:
                    metadata = Path(os.fsdecode(raw[:-1])).resolve(strict=True)
                except (RuntimeError, OSError, ValueError) as exc:
                    raise Failure("GIT_FAILURE") from exc
                if directory.is_relative_to(metadata):
                    raise Failure("UNSAFE_PATH")
            payload = encode_manifest(repo, source, entries)
            if mode == "manifest":
                publish_private(Path(options["--out-dir"]), payload)
            else:
                verify_private(Path(options["--manifest"]), payload)
        result = dict(status=_STATUSES[mode], files=len(entries), bytes=sum(e.size for e in entries), hold=True)
        rc = 0
    except (Failure, OSError, ValueError) as exc:
        code = str(exc) if isinstance(exc, Failure) else "IO_FAILURE"
        result = dict(status="ERROR", code=code, hold=True)
        rc = 2 if code == "USAGE" else 3 if code.endswith("_MISMATCH") else 4
    return _emit(_json(result).decode().rstrip("\n"), rc)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
