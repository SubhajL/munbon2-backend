#!/usr/bin/env python3
"""Send the ROS deployment body after the remote login shell is ready.

ROS_TRANSPORT_STARTUP_TIMEOUT (seconds, default 30) bounds connect,
authentication and remote login-profile time until the readiness marker
arrives.

Accepted limits:
- The remote login profile runs while the credential channel (fd 3) is open,
  and the readiness nonce is not authentication: a hostile remote profile is
  outside the threat model.
- Cleanup terminates only the direct ssh child; ssh's own descendants are
  ssh's responsibility.
"""

from __future__ import annotations

import math
import os
import secrets
import select
import shlex
import signal
import subprocess
import sys
import threading
import time

TIMEOUT_ENV = "ROS_TRANSPORT_STARTUP_TIMEOUT"
DEFAULT_STARTUP_TIMEOUT = 30.0
POLL_SECONDS = 0.1
FLUSH_SECONDS = 1.0
READ_SIZE = 65536
STDOUT_FD = 1
HANDLED_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
ALIAS_NAMES = (
    "EC2_DB_PASSWORD",
    "DB_PASSWORD",
    "ROS_TRANSPORT_PASSWORD",
    "ros_deploy_password",
    "ros_db_password",
    "ros_remote_body",
)


class _TransportFailure(Exception):
    pass


class _Interrupted(Exception):
    pass


class _Latch:
    received: int | None = None

    def __call__(self, signum, _frame) -> None:
        if self.received is None:
            self.received = signum

    def check(self) -> None:
        if self.received is not None:
            raise _Interrupted()


def _install_latch(latch: _Latch) -> dict:
    saved = {}
    if threading.current_thread() is not threading.main_thread():
        return saved
    for signum in HANDLED_SIGNALS:
        current = signal.getsignal(signum)
        if current is None or current == signal.SIG_IGN:
            continue
        saved[signum] = current
        signal.signal(signum, latch)
    return saved


def _receiver(nonce: str) -> str:
    program = (
        "set +ax; "
        "unset EC2_DB_PASSWORD DB_PASSWORD ROS_TRANSPORT_PASSWORD "
        "ros_deploy_password ros_db_password ros_remote_body || exit 1; "
        "printf '\\0ROS_READY:%s\\0' " + nonce + "; "
        "IFS= read -r -d '' ros_db_password <&3 && "
        "[[ -n $ros_db_password ]] && "
        "IFS= read -r -d '' ros_remote_body <&3 && "
        "[[ -n $ros_remote_body ]] || exit 1; "
        "exec 3<&- || exit 1; "
        'source /dev/stdin <<< "$ros_remote_body"'
    )
    return "exec 3<&0; exec bash -lc " + shlex.quote(program) + " </dev/null"


def _held_back(buffer: bytes, marker: bytes) -> int:
    keep = min(len(buffer), len(marker) - 1)
    while keep and not buffer.endswith(marker[:keep]):
        keep -= 1
    return keep


def _flush_best_effort(data: bytes) -> None:
    deadline = time.monotonic() + FLUSH_SECONDS
    while data:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        _, writable, _ = select.select([], [STDOUT_FD], [], remaining)
        if not writable:
            continue
        try:
            data = data[os.write(STDOUT_FD, data[: select.PIPE_BUF]) :]
        except OSError:
            return


def _read_chunk(stream) -> bytes | None:
    try:
        return os.read(stream.fileno(), READ_SIZE)
    except BlockingIOError:
        return None


def _write_frame_part(process, frame: bytes) -> bytes:
    try:
        count = os.write(process.stdin.fileno(), frame[: select.PIPE_BUF])
    except BlockingIOError:
        return frame
    except BrokenPipeError:
        return b""
    return frame[count:]


def _relay(process, marker: bytes, frame: bytes, timeout: float, latch: _Latch) -> None:
    deadline = time.monotonic() + timeout
    held = b""
    pending = b""
    ready = False
    stdout_eof = False
    stdin_open = True
    while stdin_open or pending or not stdout_eof:
        latch.check()
        wait = POLL_SECONDS
        if not ready:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _TransportFailure()
            wait = min(POLL_SECONDS, remaining)
        readers = [process.stdout] if not stdout_eof and not pending else []
        writers = [process.stdin] if ready and stdin_open else []
        if pending:
            writers.append(STDOUT_FD)
        readable, writable, _ = select.select(readers, writers, [], wait)
        if STDOUT_FD in writable:
            try:
                pending = pending[os.write(STDOUT_FD, pending[: select.PIPE_BUF]) :]
            except OSError:
                raise _TransportFailure() from None
        if process.stdin in writable:
            frame = _write_frame_part(process, frame)
            if not frame:
                process.stdin.close()
                stdin_open = False
        if process.stdout in readable:
            chunk = _read_chunk(process.stdout)
            if chunk is None:
                continue
            if not chunk:
                stdout_eof = True
                if not ready:
                    _flush_best_effort(pending + held)
                    raise _TransportFailure()
                continue
            if ready:
                pending = chunk
                continue
            buffer = held + chunk
            at = buffer.find(marker)
            if at >= 0:
                pending = buffer[:at] + buffer[at + len(marker) :]
                held = b""
                ready = True
            else:
                keep = _held_back(buffer, marker)
                pending = buffer[: len(buffer) - keep]
                held = buffer[len(buffer) - keep :]


def _reap(process) -> None:
    for stream in (process.stdin, process.stdout):
        if stream is not None and not stream.closed:
            try:
                stream.close()
            except OSError:
                pass
    if process.poll() is None:
        try:
            process.terminate()
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
            except ProcessLookupError:
                pass
    process.wait()


def _wait_for_exit(process, latch: _Latch) -> int:
    while True:
        latch.check()
        try:
            return process.wait(timeout=POLL_SECONDS)
        except subprocess.TimeoutExpired:
            continue


def _report_failure() -> None:
    try:
        print("ROS transport failed", file=sys.stderr)
    except Exception:
        pass


def _valid_inputs(credential, body, startup_timeout) -> bool:
    return (
        isinstance(credential, bytes)
        and bool(credential.strip())
        and b"\0" not in credential
        and isinstance(body, bytes)
        and bool(body)
        and b"\0" not in body
        and isinstance(startup_timeout, (int, float))
        and math.isfinite(startup_timeout)
        and startup_timeout > 0
    )


def _restore_handlers(saved: dict) -> bool:
    interrupted = False
    for signum in sorted(saved, key=lambda signum: signum == signal.SIGINT):
        try:
            signal.signal(signum, saved[signum])
        except KeyboardInterrupt:
            interrupted = True
    return interrupted


def _relay_session(
    ssh_key: str,
    destination: str,
    credential: bytes,
    body: bytes,
    startup_timeout: float,
    latch: _Latch,
    saved: dict,
) -> tuple[int, bool]:
    process = None
    code = None
    try:
        if not _valid_inputs(credential, body, startup_timeout):
            raise _TransportFailure()
        saved.update(_install_latch(latch))
        nonce = secrets.token_hex(16)
        marker = b"\0ROS_READY:" + nonce.encode("ascii") + b"\0"
        child_env = os.environ.copy()
        for name in ALIAS_NAMES:
            child_env.pop(name, None)
        process = subprocess.Popen(
            ["ssh", "-T", "-i", ssh_key, destination, _receiver(nonce)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            env=child_env,
            bufsize=0,
        )
        latch.check()
        os.set_blocking(process.stdout.fileno(), False)
        os.set_blocking(process.stdin.fileno(), False)
        _relay(
            process,
            marker,
            credential + b"\0" + body + b"\0",
            startup_timeout,
            latch,
        )
        code = _wait_for_exit(process, latch)
    except (
        OSError,
        ValueError,
        OverflowError,
        _TransportFailure,
        _Interrupted,
        KeyboardInterrupt,
    ):
        code = None
    finally:
        if process is not None:
            _reap(process)
    if code is None or latch.received is not None:
        _report_failure()
        return 1, True
    return (code if code >= 0 else 128 - code), False


def run_transport(
    ssh_key: str,
    destination: str,
    credential: bytes,
    body: bytes,
    *,
    startup_timeout: float = DEFAULT_STARTUP_TIMEOUT,
) -> int:
    """Relay a framed request to SSH after a bounded readiness handshake."""
    latch = _Latch()
    saved: dict = {}
    interrupted = False
    try:
        code, reported = _relay_session(
            ssh_key, destination, credential, body, startup_timeout, latch, saved
        )
    finally:
        try:
            interrupted = _restore_handlers(saved)
        except KeyboardInterrupt:
            interrupted = True
    if interrupted or latch.received is not None:
        if not reported:
            _report_failure()
        return 1
    return code


def _startup_timeout_from_env() -> float:
    value = os.environ.get(TIMEOUT_ENV)
    if value is None:
        return DEFAULT_STARTUP_TIMEOUT
    try:
        timeout = float(value)
    except ValueError:
        raise _TransportFailure() from None
    if not math.isfinite(timeout) or timeout <= 0:
        raise _TransportFailure()
    return timeout


def main() -> int:
    args = sys.argv[1:]
    try:
        if args == ["--check"]:
            if sys.version_info < (3, 8):
                raise _TransportFailure()
            _startup_timeout_from_env()
            return 0
        value = os.environ.pop("ROS_TRANSPORT_PASSWORD", "")
        if len(args) != 2:
            raise _TransportFailure()
        timeout = _startup_timeout_from_env()
        body = sys.stdin.buffer.read()
        return run_transport(
            args[0], args[1], os.fsencode(value), body, startup_timeout=timeout
        )
    except (
        OSError,
        ValueError,
        UnicodeError,
        _TransportFailure,
        _Interrupted,
        KeyboardInterrupt,
    ):
        _report_failure()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
