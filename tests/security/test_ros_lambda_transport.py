"""Acceptance tests for the ROS deployment transport and the Lambda env updater (S01 D1)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / "services/ros/ros_remote_transport.py"
DEPLOY = ROOT / "services/ros/deploy-direct-to-ec2.sh"
LAMBDA = ROOT / "services/sensor-data/deployments/aws-lambda/update-lambda-env-ec2.sh"
ROS_CONFIG_JS = ROOT / "services/ros/src/config/index.js"
ROS_CONFIG_TS = ROOT / "services/ros/src_typescript_backup/config/index.ts"
SETUP_DB = ROOT / "services/ros/scripts/setup-db.sh"

PROBE = "s01-syn-credential # ' \" \\ \t Ω\ns01-syn-second-line"
FRAGMENTS = ("s01-syn-credential", "s01-syn-second-line")
INHERITED = "s01-syn-inherited-alias"
KEYS_TEXT = "s01-syn-key-a,s01-syn-key-b"
KEY_FRAGMENTS = ("s01-syn-key-a", "s01-syn-key-b")
BODY = b"echo remote-body-ran\n"
FAILURE_LINE = b"ROS transport failed\n"
LAMBDA_SUFFIXES = (
    "waterLevelLatest",
    "waterLevelTimeseries",
    "waterLevelStatistics",
    "moistureLatest",
    "moistureTimeseries",
    "moistureStatistics",
    "aosLatest",
    "aosTimeseries",
    "aosStatistics",
    "corsOptions",
)

RECORD_PRELUDE = """#!{python} -I
import json, os, signal, sys
signal.signal(signal.SIGPIPE, signal.SIG_DFL)


def _record(**extra):
    hup = signal.getsignal(signal.SIGHUP)
    entry = dict(
        name=os.path.basename(sys.argv[0]),
        argv=sys.argv[1:],
        env=dict(os.environ),
        cwd=os.getcwd(),
        pid=os.getpid(),
        sighup="ignore" if hup == signal.SIG_IGN else "default",
        ignored=[
            name
            for name in ("INT", "TERM", "HUP")
            if signal.getsignal(getattr(signal, "SIG" + name)) == signal.SIG_IGN
        ],
    )
    entry.update(extra)
    with open(os.environ["S01_CAPTURE_LOG"], "a", encoding="utf-8") as log:
        log.write(json.dumps(entry) + "\\n")
"""

PASS_THROUGH = (
    RECORD_PRELUDE
    + """
_record()
os.execv({real!r}, [{real!r}] + sys.argv[1:])
"""
)

BASH_WRAPPER = (
    RECORD_PRELUDE
    + """
_record()
os.execv("/bin/bash", ["/bin/bash", "--noprofile", "--norc"] + sys.argv[1:])
"""
)

NO_OP = (
    RECORD_PRELUDE
    + """
_record()
"""
)

FAILING = (
    RECORD_PRELUDE
    + """
_record()
sys.exit(51)
"""
)

SCRIPTED_PEER = (
    RECORD_PRELUDE
    + """
import hashlib, re, time
_record()
nonce = re.findall(r"(?<![0-9a-f])[0-9a-f]{{32}}(?![0-9a-f])", sys.argv[-1])
marker = b"\\0ROS_READY:" + (nonce[0].encode("ascii") if nonce else b"missing") + b"\\0"
out = sys.stdout.buffer
for step in json.loads(os.environ["PEER_SCRIPT"]):
    op = step["op"]
    if op == "out":
        out.write(step["data"].encode("utf-8"))
        out.flush()
    elif op == "out_marker":
        out.write(step.get("prefix", "").encode("utf-8") + marker)
        out.flush()
    elif op == "marker_split":
        out.write(marker[:5])
        out.flush()
        out.write(marker[5:])
        out.flush()
    elif op == "flood":
        out.write(b"f" * step["n"])
        out.flush()
    elif op == "expect_frame":
        data = sys.stdin.buffer.read()
        _record(frame_ok=hashlib.sha256(data).hexdigest() == os.environ["PEER_FRAME_SHA256"])
    elif op == "signal_parent":
        os.kill(os.getppid(), getattr(signal, "SIG" + step["sig"]))
    elif op == "close_stdout":
        out.flush()
        os.close(1)
    elif op == "pause":
        while True:
            signal.pause()
    elif op == "exit":
        out.flush()
        os._exit(step["code"])
"""
)

REMOTE_SSH = (
    RECORD_PRELUDE
    + """
_record()
remote = dict(
    [
        ("HOME", os.environ["S01_REMOTE_HOME"]),
        ("PATH", os.environ["PATH"]),
        ("BASH_ENV", os.environ["S01_REMOTE_OUTER"]),
        ("S01_CAPTURE_LOG", os.environ["S01_CAPTURE_LOG"]),
    ]
)
os.chdir(remote["HOME"])
os.execve("/bin/bash", ["/bin/bash", "--noprofile", "--norc", "-c", sys.argv[-1]], remote)
"""
)

REMOTE_SCP = (
    RECORD_PRELUDE
    + """
import shutil
_record()
source, target = sys.argv[-2], sys.argv[-1]
relative = target.split(":", 1)[1].removeprefix("~/")
destination = os.path.join(os.environ["S01_REMOTE_HOME"], relative)
if not relative or relative.endswith("/"):
    destination = os.path.join(destination, os.path.basename(source))
shutil.copyfile(source, destination)
"""
)

FAKE_AWS = (
    RECORD_PRELUDE
    + """
import stat
args = sys.argv[1:]
location = args[args.index("--environment") + 1].removeprefix("file://")
file_mode = stat.S_IMODE(os.stat(location).st_mode)
dir_mode = stat.S_IMODE(os.stat(os.path.dirname(location)).st_mode)
with open(location, encoding="utf-8") as handle:
    variables = json.load(handle)["Variables"]
counter = os.environ["S01_AWS_COUNTER"]
calls = 1
if os.path.exists(counter):
    with open(counter, encoding="utf-8") as handle:
        calls = int(handle.read()) + 1
with open(counter, "w", encoding="utf-8") as handle:
    handle.write(str(calls))
_record(variables=variables, file_mode=file_mode, dir_mode=dir_mode, call=calls)
fail_on = os.environ.get("S01_AWS_FAIL_ON")
sys.exit(19 if fail_on and int(fail_on) == calls else 0)
"""
)

WINDOW_HARNESS = """
import importlib.util, os, signal, sys
signal.signal(signal.SIGINT, signal.default_int_handler)
spec = importlib.util.spec_from_file_location("ros_remote_transport", sys.argv[1])
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
case, pid_file = sys.argv[2], sys.argv[3]
real_popen = module.subprocess.Popen


class Wrapped(real_popen):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        with open(pid_file, "w", encoding="utf-8") as handle:
            handle.write(str(self.pid))
        if case == "during-popen":
            os.kill(os.getpid(), signal.SIGINT)

    def wait(self, timeout=None):
        code = super().wait(timeout)
        if case == "at-exit" and not Trap.exit_fired:
            Trap.exit_fired = True
            os.kill(os.getpid(), signal.SIGTERM)
        return code


class Trap:
    fired = False
    exit_fired = False
    restore_fired = False

    def write(self, text):
        if not Trap.fired:
            Trap.fired = True
            os.kill(os.getpid(), signal.SIGTERM)
        return len(text)

    def flush(self):
        return None


real_signal = signal.signal


def patched_signal(signum, handler):
    previous = real_signal(signum, handler)
    restoring_int = (
        case in ("during-restore", "fail-then-restore")
        and signum == signal.SIGINT
        and handler is signal.default_int_handler
    )
    restoring_term = (
        case == "int-during-term-restore"
        and signum == signal.SIGTERM
        and handler == signal.SIG_DFL
        and previous != signal.SIG_DFL
    )
    if (restoring_int or restoring_term) and not Trap.restore_fired:
        Trap.restore_fired = True
        os.kill(os.getpid(), signal.SIGINT)
    return previous


module.subprocess.Popen = Wrapped
signal.signal = patched_signal
if case == "during-report":
    sys.stderr = Trap()
try:
    code = module.run_transport("key", "operator@example.invalid", b"frame-value", b"body\\n", startup_timeout=30.0)
except BaseException as exc:
    sys.__stdout__.write("ESCAPED " + type(exc).__name__ + "\\n")
    sys.__stdout__.flush()
    os._exit(97)
signal.signal = real_signal
dispositions = [
    "default" if signal.getsignal(s) == signal.SIG_DFL else "other"
    for s in (signal.SIGTERM, signal.SIGHUP)
]
sys.__stdout__.write("RETURNED " + str(code) + "\\n")
sys.__stdout__.write("HANDLERS " + " ".join(dispositions) + "\\n")
sys.__stdout__.flush()
os._exit(0)
"""


def _write_exe(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def _real(name: str) -> str:
    found = shutil.which(name, path="/usr/bin:/bin:/usr/sbin:/sbin")
    if not found:
        pytest.fail(f"required system tool {name} is not installed")
    return found


class World:
    def __init__(self, root: Path):
        self.root = root
        self.fakes = root / "fakes"
        self.fakes.mkdir()
        self.capture = root / "capture.jsonl"
        self.capture.touch()

    def add(self, name: str, template: str, **values: str) -> None:
        _write_exe(self.fakes / name, template.format(python=sys.executable, **values))

    def pass_through(self, *names: str) -> None:
        for name in names:
            real = sys.executable if name == "python3" else _real(name)
            self.add(name, PASS_THROUGH, real=real)

    def no_op(self, *names: str) -> None:
        for name in names:
            self.add(name, NO_OP)

    def records(self) -> list[dict]:
        text = self.capture.read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines() if line]

    def base_env(self, *pairs: tuple[str, str]) -> dict[str, str]:
        return dict(
            [
                ("PATH", str(self.fakes)),
                ("HOME", str(self.root / "home")),
                ("S01_CAPTURE_LOG", str(self.capture)),
                ("LANG", "C"),
                *pairs,
            ]
        )


@pytest.fixture
def world(tmp_path):
    instance = World(tmp_path)
    (tmp_path / "home").mkdir()
    yield instance
    for record in instance.records():
        _kill_quietly(record.get("pid"))


def _kill_quietly(pid: int | None) -> None:
    if pid is None:
        return
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _wait_gone(pid: int, seconds: float = 3.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return not _alive(pid)


def _role(record: dict) -> str:
    name = record["name"]
    argv = record["argv"]
    if name == "python3":
        if "--check" in argv:
            return "python3 --check"
        if any(arg.endswith("ros_remote_transport.py") for arg in argv):
            return "python3 transport"
        if "-" in argv:
            return "python3 serializer"
        return "python3"
    if name in ("pm2", "npm") and argv:
        return f"{name} {argv[0]}"
    return name


def _leaks(
    records: list[dict], allowed: dict[tuple[str, str], str], fragments: tuple[str, ...]
) -> list[str]:
    problems = []
    for index, record in enumerate(records):
        role = _role(record)
        for key, value in record["env"].items():
            if any(fragment in value for fragment in fragments):
                expected = allowed.get((role, key))
                if expected is None or value != expected:
                    problems.append(f"#{index} {role} env {key}")
        for position, arg in enumerate(record["argv"]):
            if any(fragment in arg for fragment in fragments):
                problems.append(f"#{index} {role} argv[{position}]")
    return problems


def _contains_any(data: bytes, fragments: tuple[str, ...]) -> bool:
    return any(fragment.encode("utf-8") in data for fragment in fragments)


def _subsequence(needles: list[str], haystack: list[str]) -> bool:
    iterator = iter(haystack)
    return all(any(item == needle for item in iterator) for needle in needles)


def _frame_digest(secret_text: str, body: bytes) -> str:
    return hashlib.sha256(os.fsencode(secret_text) + b"\0" + body + b"\0").hexdigest()


def _peer_world(world: World, steps: list[dict]) -> dict[str, str]:
    world.add("ssh", SCRIPTED_PEER)
    return world.base_env(
        ("ROS_TRANSPORT_PASSWORD", PROBE),
        ("DB_PASSWORD", PROBE),
        ("EC2_DB_PASSWORD", PROBE),
        ("PEER_SCRIPT", json.dumps(steps)),
        ("PEER_FRAME_SHA256", _frame_digest(PROBE, BODY)),
    )


def _start_helper(env: dict[str, str], **kwargs) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-I", str(HELPER), "key", "operator@example.invalid"],
        stdin=subprocess.PIPE,
        env=env,
        **kwargs,
    )


def _peer_records(world: World) -> list[dict]:
    return [
        record
        for record in world.records()
        if record["name"] == "ssh" and "frame_ok" not in record
    ]


def _frame_ok(world: World) -> bool:
    return any(record.get("frame_ok") is True for record in world.records())


def _fill_pipe() -> tuple[int, int]:
    read_end, write_end = os.pipe()
    os.set_blocking(write_end, False)
    try:
        while True:
            os.write(write_end, b"z" * 4096)
    except BlockingIOError:
        pass
    os.set_blocking(write_end, True)
    return read_end, write_end


class TestHelperContract:
    def test_relays_preready_output_marker_free_and_post_output_in_order(self, world):
        prefix = "p" * 262144
        env = _peer_world(
            world,
            [
                {"op": "out", "data": prefix},
                {"op": "marker_split"},
                {"op": "expect_frame"},
                {"op": "out", "data": "post\n"},
                {"op": "exit", "code": 23},
            ],
        )
        process = _start_helper(env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        stdout, stderr = process.communicate(BODY, timeout=30)
        assert process.returncode == 23
        assert (stdout == prefix.encode() + b"post\n") is True
        assert _frame_ok(world) is True
        assert stderr == b""
        assert _leaks(_peer_records(world), {}, FRAGMENTS) == []

    def test_full_transport_runs_on_python_older_than_310(self, world):
        interpreter = "/usr/bin/python3"
        old = subprocess.run(
            [
                interpreter,
                "-I",
                "-c",
                "import sys; print(sys.version_info[:2] < (3, 10))",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        ).stdout.strip()
        if old != "True":
            pytest.fail(
                "/usr/bin/python3 must be older than 3.10 to prove the 3.8+ promise"
            )
        env = _peer_world(
            world,
            [
                {"op": "out_marker", "prefix": "LOGIN\n"},
                {"op": "expect_frame"},
                {"op": "out", "data": "post\n"},
                {"op": "exit", "code": 23},
            ],
        )
        process = subprocess.Popen(
            [interpreter, "-I", str(HELPER), "key", "operator@example.invalid"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        stdout, stderr = process.communicate(BODY, timeout=30)
        assert process.returncode == 23
        assert stdout == b"LOGIN\npost\n"
        assert _frame_ok(world) is True
        assert stderr == b""

    def test_startup_deadline_holds_when_stdout_drains_only_partially(self, world):
        env = _peer_world(world, [{"op": "flood", "n": 65536}, {"op": "pause"}])
        env["ROS_TRANSPORT_STARTUP_TIMEOUT"] = "1"
        read_end, write_end = _fill_pipe()
        os.read(read_end, 16384)
        try:
            process = _start_helper(env, stdout=write_end, stderr=subprocess.PIPE)
            process.stdin.write(BODY)
            process.stdin.close()
            try:
                process.wait(timeout=10)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
        finally:
            os.close(write_end)
            os.close(read_end)
        assert process.returncode == 1
        assert all(_wait_gone(record["pid"]) for record in _peer_records(world))

    def test_early_exit_flush_respects_a_stalled_stdout(self, world):
        env = _peer_world(
            world, [{"op": "out", "data": "\u0000ROS"}, {"op": "exit", "code": 1}]
        )
        read_end, write_end = _fill_pipe()
        try:
            process = _start_helper(env, stdout=write_end, stderr=subprocess.PIPE)
            process.stdin.write(BODY)
            process.stdin.close()
            try:
                process.wait(timeout=10)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
        finally:
            os.close(write_end)
            os.close(read_end)
        assert process.returncode == 1

    @pytest.mark.parametrize("value", ["", "   ", "\t\n"])
    def test_blank_credential_fails_before_ssh(self, world, value):
        env = _peer_world(world, [{"op": "pause"}])
        env["ROS_TRANSPORT_PASSWORD"] = value
        process = _start_helper(env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        _, stderr = process.communicate(BODY, timeout=15)
        assert process.returncode == 1
        assert stderr == FAILURE_LINE
        assert _peer_records(world) == []

    def test_startup_deadline_holds_when_stdout_is_never_drained(self, world):
        env = _peer_world(world, [{"op": "flood", "n": 262144}, {"op": "pause"}])
        env["ROS_TRANSPORT_STARTUP_TIMEOUT"] = "1"
        read_end, write_end = os.pipe()
        try:
            process = _start_helper(env, stdout=write_end, stderr=subprocess.PIPE)
            process.stdin.write(BODY)
            process.stdin.close()
            try:
                process.wait(timeout=15)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
        finally:
            os.close(write_end)
            os.close(read_end)
        assert process.returncode == 1
        assert all(_wait_gone(record["pid"]) for record in _peer_records(world))

    def test_signal_interrupts_a_stalled_stdout_after_readiness(self, world):
        env = _peer_world(
            world,
            [
                {"op": "out_marker", "prefix": "LOGIN\n"},
                {"op": "expect_frame"},
                {"op": "signal_parent", "sig": "TERM"},
                {"op": "pause"},
            ],
        )
        read_end, write_end = _fill_pipe()
        try:
            process = _start_helper(env, stdout=write_end, stderr=subprocess.PIPE)
            process.stdin.write(BODY)
            process.stdin.close()
            try:
                process.wait(timeout=10)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
        finally:
            os.close(write_end)
            os.close(read_end)
        assert process.returncode == 1
        assert _frame_ok(world) is True
        assert all(_wait_gone(record["pid"]) for record in _peer_records(world))

    def test_dev_null_stdout_is_supported(self, world):
        env = _peer_world(
            world,
            [
                {"op": "out_marker", "prefix": "LOGIN\n"},
                {"op": "expect_frame"},
                {"op": "out", "data": "post\n"},
                {"op": "exit", "code": 23},
            ],
        )
        with open(os.devnull, "wb") as sink:
            process = _start_helper(env, stdout=sink, stderr=subprocess.PIPE)
            process.communicate(BODY, timeout=30)
        assert process.returncode == 23
        assert _frame_ok(world) is True

    def test_broken_stdout_exits_one_with_only_the_failure_line(self, world):
        env = _peer_world(
            world,
            [
                {"op": "out_marker", "prefix": "x"},
                {"op": "expect_frame"},
                {"op": "out", "data": "post\n"},
                {"op": "exit", "code": 0},
            ],
        )
        read_end, write_end = os.pipe()
        os.close(read_end)
        try:
            process = _start_helper(env, stdout=write_end, stderr=subprocess.PIPE)
            _, stderr = process.communicate(BODY, timeout=30)
        finally:
            os.close(write_end)
        assert process.returncode == 1
        assert stderr == FAILURE_LINE
        assert all(_wait_gone(record["pid"]) for record in _peer_records(world))

    @pytest.mark.parametrize("sig", ["INT", "TERM", "HUP"])
    def test_inherited_ignored_signal_stays_ignored_for_helper_and_ssh(
        self, world, sig
    ):
        env = _peer_world(
            world,
            [
                {"op": "out_marker"},
                {"op": "expect_frame"},
                {"op": "signal_parent", "sig": sig},
                {"op": "out", "data": "post\n"},
                {"op": "exit", "code": 23},
            ],
        )
        process = _start_helper(
            env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            preexec_fn=lambda: signal.signal(
                getattr(signal, "SIG" + sig), signal.SIG_IGN
            ),
        )
        stdout, _ = process.communicate(BODY, timeout=30)
        assert process.returncode == 23
        assert stdout.endswith(b"post\n")
        assert [sig in record["ignored"] for record in _peer_records(world)] == [True]

    def test_termination_signal_reaps_ssh_and_reports_once(self, world):
        env = _peer_world(
            world,
            [
                {"op": "out_marker"},
                {"op": "expect_frame"},
                {"op": "signal_parent", "sig": "TERM"},
                {"op": "pause"},
            ],
        )
        process = _start_helper(env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            _, stderr = process.communicate(BODY, timeout=15)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        assert process.returncode == 1
        assert stderr == FAILURE_LINE
        assert all(_wait_gone(record["pid"]) for record in _peer_records(world))

    def test_termination_signal_after_remote_output_closes_still_reaps(self, world):
        env = _peer_world(
            world,
            [
                {"op": "out_marker"},
                {"op": "expect_frame"},
                {"op": "close_stdout"},
                {"op": "signal_parent", "sig": "TERM"},
                {"op": "pause"},
            ],
        )
        process = _start_helper(env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            _, stderr = process.communicate(BODY, timeout=15)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        assert process.returncode == 1
        assert stderr == FAILURE_LINE
        assert all(_wait_gone(record["pid"]) for record in _peer_records(world))

    def test_early_remote_exit_still_relays_diagnostics(self, world):
        env = _peer_world(
            world, [{"op": "out", "data": "diag\n"}, {"op": "exit", "code": 1}]
        )
        process = _start_helper(env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        stdout, stderr = process.communicate(BODY, timeout=30)
        assert process.returncode == 1
        assert stdout == b"diag\n"
        assert stderr == FAILURE_LINE

    @pytest.mark.parametrize("value", ["", "0", "-1", "nan", "inf", "1e309", "abc"])
    def test_invalid_startup_timeout_fails_before_ssh(self, world, value):
        env = _peer_world(world, [{"op": "pause"}])
        env["ROS_TRANSPORT_STARTUP_TIMEOUT"] = value
        process = _start_helper(env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        _, stderr = process.communicate(BODY, timeout=15)
        assert process.returncode == 1
        assert stderr == FAILURE_LINE
        assert _peer_records(world) == []

    def test_short_startup_timeout_override_is_honoured(self, world):
        env = _peer_world(world, [{"op": "pause"}])
        env["ROS_TRANSPORT_STARTUP_TIMEOUT"] = "0.5"
        process = _start_helper(env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            process.communicate(BODY, timeout=10)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        assert process.returncode == 1
        assert all(_wait_gone(record["pid"]) for record in _peer_records(world))

    @pytest.mark.parametrize(
        ("value", "expected"),
        [(None, 0), ("12.5", 0), ("", 1), ("0", 1), ("nan", 1), ("abc", 1)],
    )
    def test_check_mode_validates_timeout_without_reading_stdin(
        self, world, value, expected
    ):
        env = world.base_env()
        if value is not None:
            env["ROS_TRANSPORT_STARTUP_TIMEOUT"] = value
        result = subprocess.run(
            [sys.executable, "-I", str(HELPER), "--check"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            env=env,
            timeout=15,
        )
        assert result.returncode == expected
        assert result.stdout == b""

    def test_check_mode_runs_on_python_older_than_310(self, world):
        candidates = [
            path for path in ("/usr/bin/python3", sys.executable) if Path(path).exists()
        ]
        exercised_old = False
        for interpreter in candidates:
            version = subprocess.run(
                [
                    interpreter,
                    "-I",
                    "-c",
                    "import sys; print(sys.version_info[:2] < (3, 10))",
                ],
                capture_output=True,
                text=True,
                timeout=15,
            ).stdout.strip()
            result = subprocess.run(
                [interpreter, "-I", str(HELPER), "--check"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                env=world.base_env(),
                timeout=15,
            )
            assert (interpreter, result.returncode) == (interpreter, 0)
            exercised_old = exercised_old or version == "True"
        if not exercised_old:
            pytest.fail(
                "no Python older than 3.10 found at /usr/bin/python3; install one to prove the 3.8+ promise"
            )


class TestSignalWindows:
    @pytest.mark.parametrize(
        ("case", "failure_lines"),
        [
            ("during-popen", 1),
            ("during-report", 0),
            ("at-exit", 1),
            ("during-restore", 1),
            ("int-during-term-restore", 1),
            ("fail-then-restore", 1),
        ],
    )
    def test_signal_window_never_escapes_or_orphans_ssh(
        self, world, case, failure_lines
    ):
        steps = {
            "during-popen": [{"op": "pause"}],
            "during-report": [
                {"op": "out_marker"},
                {"op": "signal_parent", "sig": "INT"},
                {"op": "pause"},
            ],
            "at-exit": [
                {"op": "out_marker"},
                {"op": "expect_frame"},
                {"op": "exit", "code": 0},
            ],
            "during-restore": [
                {"op": "out_marker"},
                {"op": "expect_frame"},
                {"op": "exit", "code": 0},
            ],
            "int-during-term-restore": [
                {"op": "out_marker"},
                {"op": "expect_frame"},
                {"op": "exit", "code": 0},
            ],
            "fail-then-restore": [{"op": "exit", "code": 1}],
        }[case]
        env = _peer_world(world, steps)
        pid_file = world.root / "ssh.pid"
        stderr_file = world.root / "harness.stderr"
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-c",
                WINDOW_HARNESS,
                str(HELPER),
                case,
                str(pid_file),
            ],
            stdout=subprocess.PIPE,
            stderr=stderr_file.open("wb"),
            env=env,
            timeout=30,
        )
        ssh_pid = int(pid_file.read_text(encoding="utf-8"))
        reaped = _wait_gone(ssh_pid)
        if not reaped:
            _kill_quietly(ssh_pid)
        assert result.stdout == b"RETURNED 1\nHANDLERS default default\n"
        assert stderr_file.read_bytes().count(b"ROS transport failed") == failure_lines
        assert reaped is True


def _deploy_world(
    world: World, *, python_fake: str = "pass"
) -> tuple[Path, Path, dict[str, str]]:
    project = world.root / "work/project"
    project.mkdir(parents=True)
    for source in (DEPLOY, HELPER):
        shutil.copyfile(source, project / source.name)
        assert (project / source.name).read_bytes() == source.read_bytes()
    work = world.root / "work"
    (work / "src").mkdir()
    (work / "src/index.ts").write_text("export {};\n", encoding="utf-8")
    (work / "package.json").write_text('{"name": "ros-fixture"}\n', encoding="utf-8")
    (work / "tsconfig.json").write_text("{}\n", encoding="utf-8")
    (work / ".env.production").write_text("NODE_ENV=production\n", encoding="utf-8")
    remote_home = world.root / "remote-home"
    remote_home.mkdir()
    inner = world.root / "inner-profile.sh"
    inner.write_text(
        textwrap.dedent(
            f"""\
            unset BASH_ENV
            if IFS= read -r -n 1 -t 1 _probe; then exit 41; fi
            export DB_PASSWORD={INHERITED}
            set -ax
            echo LOGIN_INITIALIZED
            """
        ),
        encoding="utf-8",
    )
    outer = world.root / "outer-profile.sh"
    outer.write_text(
        f"BASH_ENV={inner}\nexport BASH_ENV\necho OUTER_READY\n", encoding="utf-8"
    )
    world.add("ssh", REMOTE_SSH)
    world.add("scp", REMOTE_SCP)
    world.add("bash", BASH_WRAPPER)
    if python_fake == "pass":
        world.pass_through("python3")
    else:
        world.add("python3", FAILING)
    world.pass_through("tar", "dirname", "mkdir", "cp", "cat", "grep", "rm")
    world.no_op("npm", "pm2", "curl", "jq", "sleep")
    env = world.base_env(
        ("S01_REMOTE_HOME", str(remote_home)),
        ("S01_REMOTE_OUTER", str(outer)),
        ("EC2_HOST", "example.invalid"),
        ("EC2_DB_PASSWORD", PROBE),
        ("DB_PASSWORD", PROBE),
        ("ROS_TRANSPORT_PASSWORD", "s01-syn-stale-value"),
        ("ros_deploy_password", "s01-syn-stale-value"),
    )
    return work, remote_home, env


def _run_deploy(
    work: Path, env: dict[str, str], script: str = "project/deploy-direct-to-ec2.sh"
) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["/bin/bash", "-ax", script],
        cwd=work,
        env=env,
        capture_output=True,
        timeout=120,
    )


class TestRosDeployWiring:
    def test_credential_reaches_only_the_transport_and_pm2_start(self, world):
        work, remote_home, env = _deploy_world(world)
        result = _run_deploy(work, env)
        records = world.records()
        roles = [_role(record) for record in records]
        assert result.returncode == 0
        assert b"LOGIN_INITIALIZED" in result.stdout
        streams = result.stdout + result.stderr
        assert _contains_any(streams, FRAGMENTS + (INHERITED,)) is False
        assert b"ROS_READY:" not in streams
        assert _subsequence(
            [
                "python3 --check",
                "tar",
                "scp",
                "scp",
                "python3 transport",
                "ssh",
                "bash",
                "pm2 stop",
                "pm2 delete",
                "pm2 start",
                "pm2 save",
            ],
            roles,
        )
        allowed = dict(
            [
                (("python3 transport", "ROS_TRANSPORT_PASSWORD"), PROBE),
                (("pm2 start", "DB_PASSWORD"), PROBE),
            ]
        )
        assert _leaks(records, allowed, FRAGMENTS + (INHERITED,)) == []
        assert sorted({_role(r) for r in records if "DB_PASSWORD" in r["env"]}) == [
            "pm2 start"
        ]
        assert [_role(r) for r in records if "EC2_DB_PASSWORD" in r["env"]] == []
        assert sorted(
            {_role(r) for r in records if "ROS_TRANSPORT_PASSWORD" in r["env"]}
        ) == ["python3 transport"]
        assert all(record["env"]["PATH"] == str(world.fakes) for record in records)
        first_remote_bash = roles.index("bash")
        remote_roles = set(roles[first_remote_bash:])
        assert {"mkdir", "tar", "cp", "cat"} <= remote_roles
        ecosystem = remote_home / "services/ros/ecosystem.config.js"
        assert _contains_any(ecosystem.read_bytes(), FRAGMENTS + (INHERITED,)) is False
        node = shutil.which("node")
        if node is None:
            pytest.fail("node is required to evaluate the generated PM2 ecosystem file")
        probe = subprocess.run(
            [
                node,
                "-e",
                "const c = require(process.argv[1]); console.log(Object.is(c.apps[0].env.DB_PASSWORD, process.env.DB_PASSWORD))",
                str(ecosystem),
            ],
            env=dict(
                [
                    ("DB_PASSWORD", "s01-syn-node-check"),
                    ("PATH", os.environ.get("PATH", "")),
                ]
            ),
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert probe.stdout.strip() == "true"

    @pytest.mark.parametrize(
        "case",
        [
            "host-unset",
            "host-blank",
            "credential-unset",
            "credential-blank",
            "credential-whitespace",
            "helper-missing",
            "python-broken",
            "timeout-invalid",
        ],
    )
    def test_missing_or_invalid_inputs_fail_before_any_transfer(self, world, case):
        work, _, env = _deploy_world(
            world, python_fake="fail" if case == "python-broken" else "pass"
        )
        if case == "host-unset":
            del env["EC2_HOST"]
        elif case == "host-blank":
            env["EC2_HOST"] = ""
        elif case == "credential-unset":
            del env["EC2_DB_PASSWORD"]
        elif case == "credential-blank":
            env["EC2_DB_PASSWORD"] = ""
        elif case == "credential-whitespace":
            env["EC2_DB_PASSWORD"] = "   "
        elif case == "helper-missing":
            (work / "project/ros_remote_transport.py").unlink()
        elif case == "timeout-invalid":
            env["ROS_TRANSPORT_STARTUP_TIMEOUT"] = "nan"
        result = _run_deploy(work, env)
        roles = {_role(record) for record in world.records()}
        assert result.returncode != 0
        assert roles.isdisjoint({"tar", "scp", "ssh", "python3 transport"})

    def test_cdpath_does_not_redirect_the_helper_lookup(self, world):
        work, _, env = _deploy_world(world)
        decoy = world.root / "decoy"
        (decoy / "project").mkdir(parents=True)
        env["CDPATH"] = str(decoy)
        result = _run_deploy(work, env)
        transport = [r for r in world.records() if _role(r) == "python3 transport"]
        expected = os.path.realpath(work / "project/ros_remote_transport.py")
        assert result.returncode == 0
        assert len(transport) == 1
        assert expected in transport[0]["argv"]


def _lambda_world(world: World) -> tuple[Path, Path, dict[str, str]]:
    script = world.root / LAMBDA.name
    shutil.copyfile(LAMBDA, script)
    assert script.read_bytes() == LAMBDA.read_bytes()
    run_dir = world.root / "run"
    run_dir.mkdir()
    world.add("aws", FAKE_AWS)
    world.pass_through("python3", "mktemp", "rm", "rmdir", "dirname")
    env = world.base_env(
        ("EC2_DB_PASSWORD", PROBE),
        ("DB_PASSWORD", PROBE),
        ("EXTERNAL_API_KEYS", KEYS_TEXT),
        ("EC2_HOST", "example.invalid"),
        ("TMPDIR", str(run_dir)),
        ("S01_AWS_COUNTER", str(world.root / "aws-calls")),
        ("lambda_db_password", "s01-syn-stale-value"),
        ("lambda_external_api_keys", "s01-syn-stale-value"),
    )
    return script, run_dir, env


def _run_lambda(script: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["/bin/bash", "-ax", str(script), "offline-stage"],
        env=env,
        capture_output=True,
        timeout=120,
    )


class TestLambdaUpdater:
    def test_serializes_required_inputs_once_and_updates_all_functions(self, world):
        script, run_dir, env = _lambda_world(world)
        result = _run_lambda(script, env)
        records = world.records()
        aws = [r for r in records if r["name"] == "aws"]
        expected_variables = dict(
            [
                ("DB_HOST", "example.invalid"),
                ("DB_PORT", "5432"),
                ("DB_NAME", "sensor_data"),
                ("DB_USER", "postgres"),
                ("DB_PASSWORD", PROBE),
                ("EXTERNAL_API_KEYS", KEYS_TEXT),
                ("STAGE", "offline-stage"),
            ]
        )
        names = [r["argv"][r["argv"].index("--function-name") + 1] for r in aws]
        assert result.returncode == 0
        assert names == [
            f"munbon-data-api-offline-stage-{suffix}" for suffix in LAMBDA_SUFFIXES
        ]
        assert all((r["variables"] == expected_variables) is True for r in aws)
        assert {(r["file_mode"], r["dir_mode"]) for r in aws} == {(0o600, 0o700)}
        allowed = dict(
            [
                (("python3 serializer", "EC2_DB_PASSWORD"), PROBE),
                (("python3 serializer", "EXTERNAL_API_KEYS"), KEYS_TEXT),
            ]
        )
        assert _leaks(records, allowed, FRAGMENTS + KEY_FRAGMENTS) == []
        assert (
            _contains_any(result.stdout + result.stderr, FRAGMENTS + KEY_FRAGMENTS)
            is False
        )
        assert list(run_dir.iterdir()) == []

    @pytest.mark.parametrize(
        ("name", "value"),
        [
            ("EC2_DB_PASSWORD", None),
            ("EC2_DB_PASSWORD", ""),
            ("EC2_DB_PASSWORD", "   "),
            ("EXTERNAL_API_KEYS", None),
            ("EXTERNAL_API_KEYS", ""),
            ("EXTERNAL_API_KEYS", " , "),
            ("EXTERNAL_API_KEYS", "s01-syn-key-a,,s01-syn-key-b"),
            ("EXTERNAL_API_KEYS", "s01-syn-key-a, s01-syn-key-b"),
            ("EC2_HOST", None),
            ("EC2_HOST", ""),
        ],
    )
    def test_missing_or_blank_inputs_fail_before_any_update(self, world, name, value):
        script, run_dir, env = _lambda_world(world)
        if value is None:
            del env[name]
        else:
            env[name] = value
        result = _run_lambda(script, env)
        assert result.returncode != 0
        assert [r for r in world.records() if r["name"] == "aws"] == []
        assert list(run_dir.iterdir()) == []

    @pytest.mark.parametrize(
        "profile",
        [
            "readonly DB_PASSWORD\n",
            "lambda_db_password=s01-syn-other-value\nreadonly lambda_db_password\n",
        ],
    )
    def test_aborts_when_a_credential_alias_cannot_be_unset(self, world, profile):
        script, _, env = _lambda_world(world)
        startup = world.root / "startup.sh"
        startup.write_text(profile, encoding="utf-8")
        env["BASH_ENV"] = str(startup)
        result = _run_lambda(script, env)
        roles = {_role(record) for record in world.records()}
        assert result.returncode != 0
        assert roles.isdisjoint({"aws", "python3 serializer"})

    def test_exits_nonzero_when_any_function_update_fails(self, world):
        script, _, env = _lambda_world(world)
        env["S01_AWS_FAIL_ON"] = "3"
        result = _run_lambda(script, env)
        aws = [r for r in world.records() if r["name"] == "aws"]
        assert result.returncode == 1
        assert len(aws) == len(LAMBDA_SUFFIXES)
        assert result.stdout.count("✅ Updated".encode()) == len(LAMBDA_SUFFIXES) - 1
        assert result.stdout.count("❌ Failed".encode()) == 1
        assert b"FAILED for 1 function" in result.stderr


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.fail("node is required for the ROS config tests")
    return node


def _stub_dotenv(root: Path) -> None:
    package = root / "node_modules/dotenv"
    package.mkdir(parents=True)
    (package / "index.js").write_text(
        "module.exports = { config() { return {}; } };\n", encoding="utf-8"
    )


CONFIG_PROBE = """
const loaded = require(process.argv[1]);
const config = loaded.config || loaded.default || loaded;
let outcome;
try {
  outcome = Object.is(config.database.password, process.env.DB_PASSWORD) ? 'MATCH' : 'MISMATCH';
} catch (error) {
  outcome = /DB_PASSWORD must be set/.test(String(error && error.message)) ? 'THREW' : 'OTHER';
}
console.log(outcome);
"""


def _transpile_ts(source: Path, target: Path) -> None:
    script = (
        "const ts = require(require.resolve('typescript', { paths: process.argv.slice(3) }));"
        "const fs = require('fs');"
        "const out = ts.transpileModule(fs.readFileSync(process.argv[1], 'utf8'),"
        " { compilerOptions: { module: ts.ModuleKind.CommonJS, esModuleInterop: true, target: ts.ScriptTarget.ES2019 } });"
        "fs.writeFileSync(process.argv[2], out.outputText);"
    )
    result = subprocess.run(
        [
            _node(),
            "-e",
            script,
            str(source),
            str(target),
            str(ROOT / "infra/pm2"),
            str(ROOT),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode != 0:
        pytest.fail("typescript is required: run `npm ci` in infra/pm2 to provide it")


@pytest.mark.parametrize("variant", ["compiled-js", "typescript-backup"])
@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, "THREW"), ("", "THREW"), ("   ", "THREW"), ("s01-syn-db-value", "MATCH")],
)
def test_ros_config_password_fails_closed_without_db_password(
    tmp_path, variant, value, expected
):
    _stub_dotenv(tmp_path)
    target = tmp_path / "src/config/index.js"
    target.parent.mkdir(parents=True)
    if variant == "compiled-js":
        shutil.copyfile(ROS_CONFIG_JS, target)
    else:
        _transpile_ts(ROS_CONFIG_TS, target)
    env = dict([("PATH", os.environ.get("PATH", ""))])
    if value is not None:
        env["DB_PASSWORD"] = value
    result = subprocess.run(
        [_node(), "-e", CONFIG_PROBE, str(target)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0
    assert result.stdout.strip() == expected


def test_ros_setup_db_requires_db_password(world):
    script = world.root / SETUP_DB.name
    shutil.copyfile(SETUP_DB, script)
    world.no_op("psql")
    world.pass_through("cut", "grep")
    result = subprocess.run(
        ["/bin/bash", str(script)],
        env=world.base_env(),
        capture_output=True,
        timeout=60,
    )
    assert result.returncode != 0
    assert [r for r in world.records() if r["name"] == "psql"] == []
    assert b"DB_PASSWORD" in result.stderr
