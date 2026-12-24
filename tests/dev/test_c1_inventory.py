"""Offline C1 acceptance. Real member data must never appear in diagnostics."""

import ast
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools/dev/c1_inventory.py"
DOC = ROOT / "docs/operations/C1_ARCHIVE_HOLD.md"
SOURCE = "37700d521f841693e420cc3416ab788293053f95"
TEMP = Path("/private/tmp" if sys.platform == "darwin" else "/tmp")
DIRS = ("csv_exports", "Smartfarm_20251013_V0.4_PM", "Waterlevel__update71025",
        "ridmb_parcelland_yieldgistda_vw__xx 2", "พิกัด_SV_F_อุปกรณ์วัดความชื้น_2025-10-13 V0.2_PM")
SCRIPT = "csv_exports/export_munbon_dev.sh"
NAME = "c1-manifest.json"
sys.path.insert(0, str(TOOL.parent))
import c1_inventory as c1  # noqa: E402
sys.path.pop(0)


def git(repo, *args, data=None):
    env = dict(PATH=os.defpath + ":/opt/homebrew/bin", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_CONFIG_NOSYSTEM="1", GIT_NO_LAZY_FETCH="1", GIT_OPTIONAL_LOCKS="0",
               GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    cmd = ["git", "--no-replace-objects", "--literal-pathspecs", "-c", "core.fsmonitor=false",
           "-c", "core.hooksPath=/dev/null", "-c", "user.name=Fixture",
           "-c", "user.email=fixture@example.invalid", *args]
    result = subprocess.run(cmd, cwd=repo, env=env, capture_output=True, input=data, timeout=30)
    if result.returncode:
        pytest.fail("independent Git oracle failed", pytrace=False)
    return result.stdout


def roots():
    tree = ast.parse(git(ROOT, "show", SOURCE + ":tests/planning/test_repo_hygiene_manifest.py"))
    return ast.literal_eval(next(node.value for node in tree.body if isinstance(node, ast.Assign)
                                 and getattr(node.targets[0], "id", "") == "S1B_ARCHIVE_HOLD_ROOT_FILES"))


def canonical(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()


def oracle(repo, source, names):
    records = git(repo, "ls-tree", "-rz", "--full-tree", source, "--", *names, *DIRS)
    rows = []
    for record in records.rstrip(b"\0").split(b"\0"):
        meta, path = record.split(b"\t", 1)
        mode, kind, oid = meta.decode().split()
        assert kind == "blob"
        blob = git(repo, "cat-file", "blob", oid)
        rows.append(dict(path=path.decode(), mode=mode, bytes=len(blob),
                         sha256=hashlib.sha256(blob).hexdigest()))
    return dict(schema="munbon.c1.local/v1", source_commit=source, hold=True,
                files=sorted(rows, key=lambda x: x["path"].encode()), file_count=len(rows),
                total_bytes=sum(row["bytes"] for row in rows))


def commit(repo):
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "fixture")
    return git(repo, "rev-parse", "HEAD").decode().strip()


@pytest.fixture
def sample(tmp_path, monkeypatch):
    repo = tmp_path.resolve() / "example"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    names = tuple(f"root {i}" for i in range(16))
    files = dict.fromkeys(names, b"abc")
    files.update({names[1]: b"", names[2]: b"one\r\ntwo\x00", names[3]: b"x" * 131073})
    files[SCRIPT] = b"not executable content"
    for directory, count in zip(DIRS, (34, 1, 1, 3, 3)):
        files.update({f"{directory}/ย่อย/row {i}": b"x" for i in range(count)})
    buckets = {}
    for bucket in ("", *DIRS):
        values = [v for k, v in files.items() if k.rpartition("/")[0].split("/")[0] == bucket]
        buckets[bucket] = (len(values), sum(map(len, values)))
    for name, data in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    (repo / SCRIPT).chmod(0o755)
    (repo / ".gitignore").write_text("ignored\n")
    source = commit(repo)
    (repo / "csv_exports_other").mkdir()
    (repo / "csv_exports_other/root 1").write_bytes(b"abc")
    (repo / "keeper").write_text("untouched")
    commit(repo)
    git(repo, "tag", "candidate", source)
    monkeypatch.setattr(c1, "_SOURCE", source)
    monkeypatch.setattr(c1, "_ROOTS", names)
    monkeypatch.setattr(c1, "_BUCKETS", buckets)
    return repo, source, files


@pytest.fixture
def private():
    directory = Path(tempfile.mkdtemp(dir=TEMP, prefix="munbon-c1."))
    # tempfile can include underscores. Use a strictly alphanumeric suffix.
    if "_" in directory.name:
        dest = directory.with_name("munbon-c1." + os.urandom(4).hex())
        dest.mkdir(mode=0o700)
        directory.rmdir()
        directory = dest
    try:
        yield directory
    finally:
        shutil.rmtree(directory)


def call(capsys, args, status, exit_code=0, **details):
    result = c1.main(args)
    output = capsys.readouterr()
    expected = dict(status=status, hold=True, **details)
    assert result == exit_code and output.err == ""
    assert output.out.count("\n") == 1 and output.out.endswith("\n")
    assert json.loads(output.out) == expected
    assert len(output.out.encode()) == len(canonical(expected))


def inventory(sample):
    repo, source, _ = sample
    return ["inventory", "--repo", str(repo), "--source", source]


def test_c1_source(sample, capsys):
    repo, source, files = sample
    head = git(repo, "rev-parse", "HEAD").decode().strip()
    assert c1.bind_source(repo, source) == (repo, source, head)
    for wrong in ("main", "candidate", head, source[:12], "0" * 40):
        call(capsys, inventory(sample)[:-1] + [wrong], "ERROR", 3, code="SOURCE_MISMATCH")
    for path in (repo / DIRS[0], repo / ".git", repo / "missing", Path(".")):
        call(capsys, ["inventory", "--repo", str(path), "--source", source],
             "ERROR", 3, code="SOURCE_MISMATCH")
    (repo / "root 0").write_bytes(b"xyz")
    commit(repo)
    call(capsys, inventory(sample), "ERROR", 3, code="INVENTORY_MISMATCH")


@pytest.mark.parametrize("mutation", ["remove", "extra", "link", "mode", "gitlink", "directory"])
def test_c1_selection(sample, capsys, mutation):
    repo, source, files = sample
    entries = c1.select_entries(*c1.bind_source(repo, source))
    assert len(entries) == len(files) == 59
    assert {(e.path, e.mode, e.size) for e in entries} == {
        (key, "100755" if key == SCRIPT else "100644", len(value)) for key, value in files.items()}
    call(capsys, inventory(sample), "INVENTORIED", files=59, bytes=sum(map(len, files.values())))
    path = repo / DIRS[1] / "ย่อย/row 0"
    if mutation == "remove":
        path.unlink()
    elif mutation == "extra":
        (path.parent / "extra").touch()
    elif mutation == "link":
        path.unlink()
        path.symlink_to("x")
    elif mutation == "mode":
        (repo / SCRIPT).chmod(0o644)
    elif mutation == "directory":
        shutil.rmtree(repo / DIRS[1])
        (repo / DIRS[1]).write_bytes(b"x")
    else:
        git(repo, "update-index", "--add", "--cacheinfo", "160000," + source + ",csv_exports/module")
        git(repo, "commit", "-qm", "gitlink")
    if mutation != "gitlink":
        commit(repo)
    call(capsys, inventory(sample), "ERROR", 3, code="INVENTORY_MISMATCH")


def test_c1_bytes(sample):
    repo, source, files = sample
    (repo / "root 0").write_bytes(b"staged")
    git(repo, "add", "root 0")
    (repo / "root 0").write_bytes(b"dirty")
    (repo / "ignored").write_bytes(b"ignored")
    expected = canonical(oracle(repo, source, tuple(k for k in files if "/" not in k)))
    entries = c1.select_entries(*c1.bind_source(repo, source))
    for _ in range(2):
        assert c1.encode_manifest(repo, source, entries) == expected


def test_c1_publish(private, monkeypatch):
    target = private / NAME
    write = os.write
    monkeypatch.setattr(os, "write", lambda fd, buf: write(fd, buf[:3]))
    c1.publish_private(private, b"complete bytes")
    assert target.read_bytes() == b"complete bytes"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    with pytest.raises(c1.Failure, match="EXISTS"):
        c1.publish_private(private, b"replacement")
    assert target.read_bytes() == b"complete bytes"
    target.unlink()
    target.symlink_to("absent")
    with pytest.raises(c1.Failure, match="EXISTS|UNSAFE_PATH"):
        c1.publish_private(private, b"replacement")
    assert target.is_symlink() and not (private / "absent").exists()
    target.unlink()
    for method in ("write", "fsync", "link"):
        def fail(*args, **kwargs):
            raise OSError(28, "synthetic failure")
        with monkeypatch.context() as m:
            m.setattr(os, method, fail)
            with pytest.raises(c1.Failure, match="IO_FAILURE"):
                c1.publish_private(private, b"payload")
        assert not list(private.iterdir())
    (private / "foreign").write_bytes(b"preserve")
    with pytest.raises(c1.Failure, match="UNSAFE_PATH"):
        c1.publish_private(private, b"payload")
    assert (private / "foreign").read_bytes() == b"preserve"


def test_c1_publish_concurrent(private):
    def publish(data):
        try:
            c1.publish_private(private, data)
            return data
        except c1.Failure as exc:
            assert str(exc) in {"EXISTS", "UNSAFE_PATH"}
            return None
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(publish, [b"alpha", b"beta"]))
    assert results.count(None) == 1
    assert list(private.iterdir()) == [private / NAME]
    assert (private / NAME).read_bytes() == next(x for x in results if x)


def test_c1_verify(private):
    path = private / NAME
    doc = dict(schema="v1", file_count=2, hold=True, files=[
        dict(mode="100644", path=x, sha256="a" * 64) for x in ("a", "b")])
    expected = canonical(doc)
    path.write_bytes(expected)
    path.chmod(0o600)
    c1.verify_private(path, expected)
    for before, after in [(b"v1", b"v2"), (b":2", b":3"), (b"true", b"false"),
                          (b"100644", b"100755"), (b'"a"', b'"c"'), (b"aaaa", b"bbbb"),
                          (b'{"file_count"', b'{"hold":true,"file_count"')]:
        altered = expected.replace(before, after, 1)
        assert altered != expected
        path.write_bytes(altered)
        with pytest.raises(c1.Failure, match="MANIFEST_MISMATCH"):
            c1.verify_private(path, expected)
        assert path.read_bytes() == altered
    for data in (expected + b" ", canonical(dict(doc, files=doc["files"][::-1]))):
        path.write_bytes(data)
        with pytest.raises(c1.Failure, match="MANIFEST_MISMATCH"):
            c1.verify_private(path, expected)
    for kind in ("large", "permissions", "fifo", "link", "hardlink", "missing"):
        path.unlink(missing_ok=True)
        if kind == "fifo":
            os.mkfifo(path, 0o600)
        elif kind == "link":
            path.symlink_to("missing")
        elif kind != "missing":
            path.write_bytes(b"x" * 65537 if kind == "large" else expected)
            path.chmod(0o644 if kind == "permissions" else 0o600)
            if kind == "hardlink":
                os.link(path, private / "other")
        with pytest.raises(c1.Failure, match="UNSAFE_PATH|IO_FAILURE"):
            c1.verify_private(path, expected)
        (private / "other").unlink(missing_ok=True)


def test_c1_process(sample, capsys, monkeypatch):
    repo, source, files = sample
    git(repo, "replace", source, "HEAD")
    for key in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_CONFIG_GLOBAL", "GIT_WORK_TREE",
                "GIT_EXEC_PATH", "GIT_OBJECT_DIRECTORY", "GIT_CONFIG_COUNT"):
        monkeypatch.setenv(key, "C1_CANARY")
    assert c1.git_bytes(repo, ["rev-parse", "HEAD"], 4096).strip() != source.encode()
    assert b"keeper" not in c1.git_bytes(repo, ["ls-tree", "-r", source], 10000)
    call(capsys, inventory(sample), "INVENTORIED", files=59, bytes=sum(map(len, files.values())))
    with pytest.raises(c1.Failure, match="GIT_FAILURE"):
        c1.git_bytes(repo, ["cat-file", "blob", "0" * 40], 1024)
    with pytest.raises(c1.Failure, match="GIT_FAILURE"):
        c1.git_bytes(repo, ["rev-parse", "HEAD"], 1)
    fake = repo / "fixture-git"
    monkeypatch.setattr(c1, "_GIT", str(fake))
    fake.write_text("#!/bin/sh\necho C1_CANARY >&2\nexit 7\n")
    fake.chmod(0o755)
    call(capsys, inventory(sample), "ERROR", 4, code="GIT_FAILURE")
    fake.write_text("#!/bin/sh\necho $$ > child.pid\nexec /bin/sleep 10\n")
    monkeypatch.setattr(c1, "_DEADLINE", 0.4)
    start = time.monotonic()
    call(capsys, inventory(sample), "ERROR", 4, code="GIT_FAILURE")
    assert time.monotonic() - start < 4
    with pytest.raises(ProcessLookupError):
        os.kill(int((repo / "child.pid").read_text()), 0)


def test_c1_process_options(sample, monkeypatch):
    real = subprocess.Popen
    seen = []

    def inspect(args, **options):
        assert isinstance(args, list) and not options.get("shell")
        env = options["env"]
        for key in ("GIT_NO_LAZY_FETCH", "GIT_NO_REPLACE_OBJECTS", "GIT_CONFIG_NOSYSTEM"):
            assert env[key] == "1"
        assert env["GIT_TERMINAL_PROMPT"] == env["GIT_OPTIONAL_LOCKS"] == "0"
        assert env["GIT_CONFIG_GLOBAL"] == os.devnull
        assert "core.fsmonitor=false" in args and "C1_CANARY" not in env
        seen.append(True)
        return real(args, **options)
    monkeypatch.setenv("C1_CANARY", "private")
    monkeypatch.setattr(subprocess, "Popen", inspect)
    c1.bind_source(*sample[:2])
    assert seen


def test_c1_cli(sample, private, capsys):
    repo, source, files = sample
    args = inventory(sample)
    target = private / NAME
    create = ["manifest", *args[1:], "--out-dir", str(private)]
    verify = ["verify", *args[1:], "--manifest", str(target)]
    for bad in ([], ["unknown"], args + ["--repo", str(repo)], args + ["--source", source],
                args + ["--out-dir", str(private)], args + ["--upload"], args[:-1],
                ["inventory", "--rep", str(repo), "--source", source], create[:-2], verify[:-2],
                create + create[-2:], verify + verify[-2:], args + ["C1_CANARY"]):
        call(capsys, bad, "ERROR", 2, code="USAGE")
    for path in (repo, private.parent, Path("relative"), private / "nested"):
        call(capsys, create[:-1] + [str(path)], "ERROR", 4, code="UNSAFE_PATH")
    private.chmod(0o750)
    call(capsys, create, "ERROR", 4, code="UNSAFE_PATH")
    private.chmod(0o700)
    assert not list(private.iterdir())
    count = dict(files=59, bytes=sum(map(len, files.values())))
    call(capsys, args, "INVENTORIED", **count)
    call(capsys, create, "MANIFEST_CREATED", **count)
    call(capsys, create, "ERROR", 4, code="EXISTS")
    call(capsys, verify, "LOCAL_VERIFIED", **count)
    target.write_bytes(target.read_bytes() + b"x")
    call(capsys, verify, "ERROR", 3, code="MANIFEST_MISMATCH")
    assert c1.main(["--help"]) == 0
    assert "usage" in capsys.readouterr().out.lower()
    proc = subprocess.run([sys.executable, "-I", "-B", "-c",
                           "import runpy,sys;runpy.run_path(sys.argv[1])", str(TOOL)],
                          capture_output=True, cwd=repo)
    assert proc.returncode == 0 and not proc.stdout and not proc.stderr
    assert not git(repo, "status", "--porcelain")


def test_c1_runbook(sample, private, capsys):
    assert DOC.is_file(), "operator runbook required"
    doc = DOC.read_text()
    assert SOURCE in doc and "deletion" in doc and "hold" in doc
    args = inventory(sample)
    for mode, suffix, status in [
        ("inventory", "", "INVENTORIED"), ("manifest", ' --out-dir "$OUT"', "MANIFEST_CREATED"),
        ("verify", ' --manifest "$OUT/c1-manifest.json"', "LOCAL_VERIFIED")
    ]:
        assert f'"$PY" -I -B "$TOOL" {mode} --repo "$ROOT" --source "$SRC"{suffix}' in doc
        extra = {"inventory": [], "manifest": ["--out-dir", str(private)],
                 "verify": ["--manifest", str(private / NAME)]}[mode]
        call(capsys, [mode, *args[1:], *extra], status, files=59, bytes=sum(map(len, sample[2].values())))
    assert not git(sample[0], "status", "--porcelain")


def _real_matches(path):
    before = git(ROOT, "status", "--porcelain", "-z")
    names = roots()
    expected = oracle(ROOT, SOURCE, names)
    if (len(names) != 16 or expected["file_count"] != 59 or expected["total_bytes"] != 25657354
            or any("V0.95" in row["path"] for row in expected["files"])):
        return False
    for mode, status, extra in [("inventory", "INVENTORIED", []),
                                ("verify", "LOCAL_VERIFIED", ["--manifest", str(path)])]:
        run = subprocess.run([sys.executable, "-I", "-B", str(TOOL), mode, "--repo", str(ROOT),
                              "--source", SOURCE, *extra], capture_output=True, timeout=120)
        if run.returncode or run.stderr or json.loads(run.stdout) != dict(
                status=status, files=59, bytes=25657354, hold=True):
            return False
    # Reuse only descriptor custody. Independently compare bounded bytes to the Git oracle.
    if path.name != NAME:
        return False
    with c1._private(path.parent) as (_, directory):
        fd = os.open(NAME, os.O_NOFOLLOW | os.O_RDONLY | os.O_NONBLOCK, dir_fd=directory)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1 or info.st_size > 65536):
                return False
            with os.fdopen(fd, "rb", closefd=False) as stream:
                if stream.read(65537) != canonical(expected):
                    return False
            if not os.path.samestat(info, os.stat(NAME, dir_fd=directory, follow_symlinks=False)):
                return False
        finally:
            os.close(fd)
    return git(ROOT, "status", "--porcelain", "-z") == before


def test_c1_runbook_real():
    if "C1_REAL_MANIFEST" not in os.environ:
        # Shallow checkouts exercise the synthetic sequence. Full history is a release gate.
        assert SOURCE in DOC.read_text()
        return
    try:
        matched = _real_matches(Path(os.environ["C1_REAL_MANIFEST"]))
    except (Exception, pytest.fail.Exception):
        matched = False
    if not matched:
        pytest.fail("private replay rejected", pytrace=False)


def test_c1_cli_original_path_spelling(sample, private, capsys):
    args = inventory(sample)
    call(capsys, ["inventory", "--repo", args[2] + "/.", "--source", args[4]],
         "ERROR", 3, code="SOURCE_MISMATCH")
    call(capsys, ["manifest", *args[1:], "--out-dir", str(private) + "/."],
         "ERROR", 4, code="UNSAFE_PATH")
    assert not list(private.iterdir())


def test_c1_process_malformed(sample, capsys, monkeypatch):
    real = c1.git_bytes

    def malformed(repo, args, limit):
        if args[0] == "ls-tree":
            return b"100644 blob " + b"0" * 40 + b" bad\tkeeper\0" + real(repo, args, limit)
        return real(repo, args, limit)

    monkeypatch.setattr(c1, "git_bytes", malformed)
    call(capsys, inventory(sample), "ERROR", 4, code="GIT_FAILURE")


def test_c1_process_truncated_blob(sample, monkeypatch):
    repo, source, files = sample
    entries = c1.select_entries(*c1.bind_source(repo, source))
    monkeypatch.setattr(c1, "git_bytes", lambda *args: b"")
    with pytest.raises(c1.Failure, match="INVENTORY_MISMATCH"):
        c1.encode_manifest(repo, source, entries)


def test_c1_verify_outside_link(private, tmp_path):
    other = tmp_path / "external"
    other.write_bytes(b"body")
    other.chmod(0o600)
    target = private / NAME
    os.link(other, target)
    with pytest.raises(c1.Failure, match="UNSAFE_PATH"):
        c1.verify_private(target, b"body")
    assert other.read_bytes() == b"body"


def test_c1_runbook_repo_provenance(sample, tmp_path):
    repo = sample[0]
    other = tmp_path.resolve() / "other"
    other.mkdir()
    git(other, "init", "-q")
    env = dict(PATH=os.defpath, GIT_DIR=str(other / ".git"), GIT_WORK_TREE=str(other))
    line, = [line for line in DOC.read_text().splitlines() if line.startswith("ROOT=")]
    assert line in {'ROOT="$(git rev-parse --show-toplevel)"', 'ROOT="$(pwd -P)"'}
    result = subprocess.run(["/bin/sh", "-c", line + '\nprintf %s "$ROOT"'], cwd=repo, env=env,
                            check=True, capture_output=True)
    assert result.stdout == os.fsencode(repo)


def test_c1_process_operational_failure(sample, capsys, monkeypatch):
    repo = sample[0]
    fake = repo / "broken-git"
    fake.write_text("#!/bin/sh\nexit 128\n")
    fake.chmod(0o755)
    with monkeypatch.context() as m:
        m.setattr(c1, "_GIT", str(fake))
        call(capsys, inventory(sample), "ERROR", 4, code="GIT_FAILURE")
    with monkeypatch.context() as m:
        m.setattr(c1, "_SOURCE", "0" * 40)
        call(capsys, inventory(sample)[:-1] + ["0" * 40], "ERROR", 3, code="SOURCE_MISMATCH")


def test_c1_process_bad_type(sample, capsys, monkeypatch):
    real = c1.git_bytes

    def broken(repo, args, limit):
        if args[:2] == ["cat-file", "-t"]:
            return b"unknown\n"
        return real(repo, args, limit)

    monkeypatch.setattr(c1, "git_bytes", broken)
    call(capsys, inventory(sample), "ERROR", 4, code="GIT_FAILURE")


@pytest.mark.parametrize("fault", ["count", "state", "fifo", "oversize", "malformed", "timeout", "valid"])
def test_c1_runbook_real_failure_redaction(private, tmp_path, fault):
    path = private / NAME
    if fault == "fifo":
        os.mkfifo(path, 0o600)
    else:
        path.write_bytes(b"x" * 65537 if fault == "oversize" else b"{}")
        path.chmod(0o600)
    # Run the actual release test under pytest rewriting with only synthetic data.
    probe = tmp_path / "test_probe.py"
    probe.write_text("""
import json
import os
import sys
import pytest
sys.path.insert(0, os.environ["SUITE_DIR"])
pytest.register_assert_rewrite("test_c1_inventory")
import test_c1_inventory as suite

def test_probe(monkeypatch):
    import types
    fault = os.environ["CASE"]
    marker = os.environ["MARKER"]
    state = iter([b"", marker.encode() if fault == "state" else b""])
    if fault == "timeout":
        def expired(*args):
            raise suite.subprocess.TimeoutExpired([marker], 30)
        monkeypatch.setattr(suite, "roots", expired)
        suite.test_c1_runbook_real()
        return
    monkeypatch.setattr(suite, "roots", lambda: (marker,) if fault == "count" else tuple(range(16)))
    monkeypatch.setattr(suite, "oracle", lambda *a: {
        "files": [{"path": marker}], "file_count": 17 if fault == "count" else 59,
        "total_bytes": 25657354})
    monkeypatch.setattr(suite, "git", lambda *a: next(state))
    monkeypatch.setattr(suite, "canonical", lambda *a: b"x" * 65537 if fault == "oversize" else b"{}")
    def run(cmd, **kwargs):
        status = "INVENTORIED" if cmd[4] == "inventory" else "LOCAL_VERIFIED"
        output = json.dumps(dict(status=status, files=59, bytes=25657354, hold=True)).encode()
        if fault == "malformed":
            output = marker.encode()
        return types.SimpleNamespace(returncode=0, stderr=b"", stdout=output)
    monkeypatch.setattr(suite, "subprocess", types.SimpleNamespace(run=run))
    suite.test_c1_runbook_real()
""")
    canary = "private-" + os.urandom(10).hex()
    result = subprocess.run([sys.executable, "-I", "-B", "-m", "pytest", "-vv",
                             str(probe) + "::test_probe"], cwd=tmp_path, timeout=12,
                            env=dict(PATH=os.defpath, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
                                     SUITE_DIR=str(Path(__file__).parent), C1_REAL_MANIFEST=str(path),
                                     CASE=fault, MARKER=canary),
                            capture_output=True)
    if fault == "valid":
        assert result.returncode == 0
        return
    assert result.returncode == 1
    report = result.stdout + result.stderr
    assert canary.encode() not in report
    assert b"private replay rejected" in report


def test_c1_publish_rejects_replaced_temp(private, monkeypatch):
    sync = os.fsync

    def replace(fd):
        sync(fd)
        temp, = private.iterdir()
        temp.unlink()
        temp.write_bytes(b"foreign")

    monkeypatch.setattr(os, "fsync", replace)
    with pytest.raises(c1.Failure, match="UNSAFE_PATH"):
        c1.publish_private(private, b"ours")
    assert not (private / NAME).exists()
    remaining, = private.iterdir()
    assert remaining.read_bytes() == b"foreign"


@pytest.mark.parametrize("mutation", ["link", "rebind", "chmod", "directory"])
def test_c1_verify_rejects_drift(private, monkeypatch, tmp_path, mutation):
    target = private / NAME
    target.write_bytes(b"good")
    target.chmod(0o600)
    saved = os.fstat
    changed = []
    original = target.stat()
    moved = private.with_name(private.name + "-moved")

    def drift(fd):
        info = saved(fd)
        if not changed and os.path.samestat(info, original):
            changed.append(True)
            if mutation == "link":
                os.link(target, tmp_path / "alias")
            elif mutation == "rebind":
                target.unlink()
                target.write_bytes(b"bad")
            elif mutation == "directory":
                private.rename(moved)
            else:
                target.chmod(0o644)
        return info

    monkeypatch.setattr(os, "fstat", drift)
    try:
        with pytest.raises(c1.Failure, match="UNSAFE_PATH"):
            c1.verify_private(target, b"good")
        assert changed
    finally:
        if moved.exists():
            moved.rename(private)


def test_c1_publish_io_classification(private, monkeypatch):
    def fail(fd):
        raise OSError(5, "synthetic")
    with monkeypatch.context() as m:
        m.setattr(os, "fstat", fail)
        with pytest.raises(c1.Failure, match="IO_FAILURE"):
            c1.publish_private(private, b"data")
    real = os.open

    def collide(path, flags, *args, **kwargs):
        if flags & os.O_EXCL:
            raise FileExistsError
        return real(path, flags, *args, **kwargs)
    monkeypatch.setattr(os, "open", collide)
    with pytest.raises(c1.Failure, match="IO_FAILURE"):
        c1.publish_private(private, b"data")
    assert not list(private.iterdir())


def test_c1_process_bad_header(sample, capsys, monkeypatch):
    real = c1.git_bytes

    def corrupt(repo, args, limit):
        data = real(repo, args, limit)
        return data.replace(b" blob ", b"\nblob ", 1) if args[0] == "ls-tree" else data

    monkeypatch.setattr(c1, "git_bytes", corrupt)
    call(capsys, inventory(sample), "ERROR", 4, code="GIT_FAILURE")


def test_c1_cli_broken_pipe():
    read, write = os.pipe()
    os.close(read)
    try:
        run = subprocess.run([sys.executable, "-I", "-B", str(TOOL), "--help"],
                             stdout=write, stderr=subprocess.PIPE, timeout=10)
    finally:
        os.close(write)
    assert run.returncode == 4 and run.stderr == b""


def test_c1_process_no_fetch_and_group(sample, monkeypatch):
    real = subprocess.Popen
    checks = []

    def inspect(args, **opts):
        checks.append("--no-lazy-fetch" in args and opts.get("start_new_session") is True)
        return real(args, **opts)

    monkeypatch.setattr(subprocess, "Popen", inspect)
    c1.bind_source(*sample[:2])
    assert checks and all(checks)


def test_c1_process_helper_timeout(sample, monkeypatch):
    repo = sample[0]
    helper = repo / "fixture-git"
    helper.write_text("""#!/bin/sh
(trap '' HUP; : > started; /bin/sleep 1; : > survived) &
wait
""")
    helper.chmod(0o755)
    monkeypatch.setattr(c1, "_GIT", str(helper))
    monkeypatch.setattr(c1, "_DEADLINE", 0.5)
    with pytest.raises(c1.Failure, match="GIT_FAILURE"):
        c1.git_bytes(repo, ["rev-parse", "HEAD"], 4096)
    time.sleep(1.1)
    assert (repo / "started").exists() and not (repo / "survived").exists()


def test_c1_publish_external_metadata(sample, capsys, private):
    repo = sample[0]
    # This worktree uses a separate metadata directory. A matching basename alone is unsafe.
    gitdir = repo / ".git"
    renamed = private / "metadata"
    gitdir.rename(renamed)
    gitdir.write_text(f"gitdir: {renamed}\n")
    call(capsys, ["manifest", *inventory(sample)[1:], "--out-dir", str(private)],
         "ERROR", 4, code="UNSAFE_PATH")


def test_c1_process_does_not_signal_reaped_group(sample, monkeypatch):
    events = []
    real_wait = subprocess.Popen.wait
    real_spawn = subprocess.Popen.__init__
    owned = set()

    def spawn(child, *args, **kwargs):
        real_spawn(child, *args, **kwargs)
        owned.add(child.pid)

    def wait(child, *args, **kwargs):
        status = real_wait(child, *args, **kwargs)
        if child.pid in owned:
            events.append("reaped")
        return status

    def signal_group(pid, sig):
        assert pid in owned
        events.append("signal")

    monkeypatch.setattr(subprocess.Popen, "__init__", spawn)
    monkeypatch.setattr(subprocess.Popen, "wait", wait)
    monkeypatch.setattr(os, "killpg", signal_group)
    with pytest.raises(c1.Failure, match="GIT_FAILURE"):
        c1.git_bytes(sample[0], ["cat-file", "blob", "0" * 40], 4096)
    assert "reaped" in events
    assert events.count("signal") == 1 and events[0] == "signal"


def test_c1_process_missing_head(sample, capsys):
    repo, source, _ = sample
    git(repo, "symbolic-ref", "HEAD", "refs/heads/unborn")
    assert git(repo, "cat-file", "-t", source) == b"commit\n"
    call(capsys, inventory(sample), "ERROR", 4, code="GIT_FAILURE")


def test_c1_cli_metadata_framing(sample, private, capsys):
    repo, source, files = sample
    renamed = repo.with_name("embedded\nnewline")
    repo.rename(renamed)
    common = ["--repo", str(renamed), "--source", source]
    counts = dict(files=59, bytes=sum(map(len, files.values())))
    call(capsys, ["inventory", *common], "INVENTORIED", **counts)
    call(capsys, ["manifest", *common, "--out-dir", str(private)], "MANIFEST_CREATED", **counts)
    call(capsys, ["verify", *common, "--manifest", str(private / NAME)], "LOCAL_VERIFIED", **counts)


@pytest.mark.parametrize("fault", ["resolve", "git-dir", "git-common-dir"])
def test_c1_cli_metadata_binding(sample, private, monkeypatch, capsys, fault):
    real_git = c1.git_bytes
    resolve = Path.resolve

    def metadata(repo, args, limit):
        if "--" + fault in args:
            return os.fsencode(private) + b"\n"
        return real_git(repo, args, limit)

    def reject(path, *args, **kwargs):
        if fault == "resolve" and path == sample[0] / ".git":
            raise RuntimeError("C1_CANARY")
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(c1, "git_bytes", metadata)
    monkeypatch.setattr(Path, "resolve", reject)
    call(capsys, ["manifest", *inventory(sample)[1:], "--out-dir", str(private)], "ERROR", 4,
         code="GIT_FAILURE" if fault == "resolve" else "UNSAFE_PATH")
    assert not list(private.iterdir())


@pytest.mark.parametrize("fault", ["denied", "busy", "readback"])
def test_c1_publish_operation_failure(private, monkeypatch, fault):
    link = os.link

    def publish(*args, **kwargs):
        if fault == "denied":
            raise PermissionError
        if fault == "busy":
            raise BlockingIOError
        link(*args, **kwargs)
        (private / NAME).write_bytes(b"other")

    monkeypatch.setattr(os, "link", publish)
    with pytest.raises(c1.Failure, match="^IO_FAILURE$"):
        c1.publish_private(private, b"first")
    if fault == "readback":
        assert (private / NAME).read_bytes() == b"other"
        with pytest.raises(c1.Failure, match="^MANIFEST_MISMATCH$"):
            c1.verify_private(private / NAME, b"first")
    else:
        assert not list(private.iterdir())


def test_c1_publish_existing_during_lock(private):
    import fcntl
    fd = os.open(private, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        target = private / NAME
        target.write_bytes(b"first")
        target.chmod(0o600)
        with pytest.raises(c1.Failure, match="^EXISTS$"):
            c1.publish_private(private, b"second")
        assert target.read_bytes() == b"first"
        with pytest.raises(c1.Failure, match="^UNSAFE_PATH$"):
            c1.verify_private(target, b"first")
    finally:
        os.close(fd)


def test_c1_runbook_trailing_newline(sample):
    sibling = sample[0]
    current = sibling.with_name(sibling.name + "\n")
    current.mkdir()
    git(current, "init", "-q")
    setup = DOC.read_text().split('SRC=' + SOURCE + '\n', 1)[1].split("TOOL=", 1)[0]
    assert setup.splitlines()[0] == 'ROOT="$(pwd -P)"'
    assert all(line == 'test "$ROOT" -ef . || exit 3' for line in setup.splitlines()[1:])
    for path, status in ((sibling, 0), (current, 3)):
        result = subprocess.run(["/bin/sh", "-c", setup + 'printf %s "$ROOT"'],
                                cwd=path, env={"PATH": os.defpath}, capture_output=True)
        assert result.returncode == status
        assert result.stdout == (os.fsencode(sibling) if status == 0 else b"")


@pytest.mark.parametrize("mode", ["--help", "inventory", "manifest"])
def test_c1_cli_absent_stdout(private, mode):
    args = [mode]
    if mode != "--help":
        args += ["--repo", str(ROOT), "--source", SOURCE]
    if mode == "manifest":
        args += ["--out-dir", str(private)]
    run = subprocess.run(["/bin/sh", "-c", 'exec "$@" 1>&-', "closed", sys.executable,
                          "-I", "-B", str(TOOL), *args], capture_output=True, timeout=30)
    assert (run.returncode, run.stdout, run.stderr) == (4, b"", b"")
    assert not list(private.iterdir())


def test_c1_process_wait_capabilities(sample, monkeypatch, capsys):
    import select

    args = inventory(sample)
    count = dict(files=59, bytes=sum(map(len, sample[2].values())))
    with monkeypatch.context() as m:
        m.delattr(os, "waitid", raising=False)
        if sys.platform == "darwin":
            call(capsys, args, "INVENTORIED", **count)
        m.delattr(select, "kqueue", raising=False)
        m.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("spawn without safe wait"))
        call(capsys, args, "ERROR", 4, code="GIT_FAILURE")


def test_c1_process_ignored_sigchld(sample):
    # Isolate the inherited disposition from pytest. No real Git or signals in the child.
    script = """
import os, runpy, signal, subprocess, sys
signal.signal(signal.SIGCHLD, signal.SIG_IGN)
def forbidden(*args, **kwargs):
    raise AssertionError("unsafe process operation")
subprocess.Popen = os.killpg = forbidden
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
    run = subprocess.run([sys.executable, "-I", "-B", "-c", script, str(TOOL),
                          "inventory", "--repo", str(sample[0]), "--source", SOURCE],
                         capture_output=True, timeout=10)
    assert run.returncode == 4 and not run.stderr
    assert json.loads(run.stdout) == dict(status="ERROR", code="GIT_FAILURE", hold=True)


def test_c1_process_exit_before_registration(sample, monkeypatch):
    # Wait until the process has already exited before observing the first EOF.
    read = os.read

    def delayed(fd, size):
        block = read(fd, size)
        if not block:
            time.sleep(0.04)
        return block
    monkeypatch.setattr(os, "read", delayed)
    if sys.platform == "darwin":
        monkeypatch.delattr(os, "waitid", raising=False)
    assert c1.git_bytes(sample[0], ["rev-parse", "--show-toplevel"], 4096) == (
        os.fsencode(sample[0]) + b"\n")
    with pytest.raises(c1.Failure, match="^GIT_FAILURE$"):
        c1.git_bytes(sample[0], ["cat-file", "blob", "0" * 40], 4096)


@pytest.mark.parametrize("fault", ["unreadable", "before-open", "after-open", "restat", "valid-denied", "read"])
def test_c1_verify_lookup_classification(private, monkeypatch, fault):
    target = private / NAME
    target.write_bytes(b"original")
    target.chmod(0 if fault == "unreadable" else 0o600)
    original = target.stat()
    real_open = os.open
    real_stat = os.stat
    opened = False
    checks = 0

    def intercept_open(name, flags, *args, **kwargs):
        nonlocal opened
        if name == NAME:
            if fault in ("unreadable", "valid-denied"):
                raise PermissionError(13, "synthetic")
            if fault == "before-open":
                raise FileNotFoundError(2, "synthetic")
            opened = True
        return real_open(name, flags, *args, **kwargs)

    def intercept_stat(name, *args, **kwargs):
        nonlocal checks
        if name == NAME and opened:
            checks += 1
            if (fault == "after-open" and checks == 1) or (fault == "restat" and checks == 2):
                raise FileNotFoundError(2, "synthetic")
        return real_stat(name, *args, **kwargs)

    def read_error(*args, **kwargs):
        raise OSError(5, "synthetic")

    with monkeypatch.context() as m:
        m.setattr(os, "open", intercept_open)
        m.setattr(os, "stat", intercept_stat)
        if fault == "read":
            m.setattr(os, "fdopen", read_error)
        category = "IO_FAILURE" if fault in {"valid-denied", "read"} else "UNSAFE_PATH"
        with pytest.raises(c1.Failure, match="^" + category + "$"):
            c1.verify_private(target, b"original")
    assert os.path.samestat(original, target.stat())
    assert target.stat().st_mode == original.st_mode
    target.chmod(0o600)
    assert target.read_bytes() == b"original"


@pytest.mark.parametrize(
    "fault",
    [
        "named-missing",
        "open-missing",
        "open-error-missing",
        "after-open-missing",
        "restat-missing",
        "open-eloop",
        "valid-denied",
    ],
)
def test_c1_publish_readback_faults(private, monkeypatch, fault):
    import errno

    real_link = os.link
    real_listdir = os.listdir
    real_open = os.open
    real_stat = os.stat
    linked = False
    in_verify = False
    opened = False
    open_failed = False
    verify_stats = 0
    post_open_stats = 0

    def intercept_link(*args, **kwargs):
        nonlocal linked
        result = real_link(*args, **kwargs)
        linked = True
        return result

    def intercept_listdir(*args, **kwargs):
        nonlocal in_verify
        result = real_listdir(*args, **kwargs)
        if linked:
            in_verify = True
        return result

    def intercept_open(name, flags, *args, **kwargs):
        nonlocal opened, open_failed
        if in_verify and name == NAME and not (flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)):
            if fault == "open-missing":
                raise FileNotFoundError(2, "synthetic")
            if fault == "open-eloop":
                raise OSError(errno.ELOOP, "synthetic")
            if fault in ("valid-denied", "open-error-missing"):
                open_failed = True
                raise PermissionError(13, "synthetic")
            opened = True
        return real_open(name, flags, *args, **kwargs)

    def intercept_stat(name, *args, **kwargs):
        nonlocal verify_stats, post_open_stats
        if in_verify and name == NAME:
            verify_stats += 1
            if fault == "named-missing" and not opened and verify_stats == 1:
                raise FileNotFoundError(2, "synthetic")
            if fault == "open-error-missing" and open_failed:
                raise FileNotFoundError(2, "synthetic")
            if opened:
                post_open_stats += 1
                if (fault == "after-open-missing" and post_open_stats == 1) or (
                    fault == "restat-missing" and post_open_stats == 2
                ):
                    raise FileNotFoundError(2, "synthetic")
        return real_stat(name, *args, **kwargs)

    category = "UNSAFE_PATH" if fault == "open-eloop" else "IO_FAILURE"
    with monkeypatch.context() as m:
        m.setattr(os, "link", intercept_link)
        m.setattr(os, "listdir", intercept_listdir)
        m.setattr(os, "open", intercept_open)
        m.setattr(os, "stat", intercept_stat)
        with pytest.raises(c1.Failure, match="^" + category + "$"):
            c1.publish_private(private, b"first")
    assert linked and in_verify
    assert list(private.iterdir()) == [private / NAME]
    assert (private / NAME).read_bytes() == b"first"


def test_c1_process_kqueue_esrch_registration(sample, monkeypatch):
    import errno
    import select
    import signal
    from types import SimpleNamespace

    repo = sample[0]
    kq_filter_proc = getattr(select, "KQ_FILTER_PROC", -5)
    kq_ev_add = getattr(select, "KQ_EV_ADD", 1)
    kq_ev_oneshot = getattr(select, "KQ_EV_ONESHOT", 16)
    kq_note_exit = getattr(select, "KQ_NOTE_EXIT", 0x80000000)
    kq_ev_error = getattr(select, "KQ_EV_ERROR", 0x4000)
    monkeypatch.delattr(os, "waitid", raising=False)
    monkeypatch.setattr(c1, "_MAC", True)
    for name, value in (
        ("KQ_FILTER_PROC", kq_filter_proc),
        ("KQ_EV_ADD", kq_ev_add),
        ("KQ_EV_ONESHOT", kq_ev_oneshot),
        ("KQ_NOTE_EXIT", kq_note_exit),
        ("KQ_EV_ERROR", kq_ev_error),
    ):
        monkeypatch.setattr(select, name, value, raising=False)

    events = []
    watches = []
    closed = 0
    mode = ["esrch-event"]
    owned = set()
    real_spawn = subprocess.Popen.__init__
    real_wait = subprocess.Popen.wait
    real_killpg = os.killpg

    def spawn(child, *args, **kwargs):
        real_spawn(child, *args, **kwargs)
        owned.add(child.pid)

    def wait(child, *args, **kwargs):
        status = real_wait(child, *args, **kwargs)
        if child.pid in owned:
            events.append("reaped")
        return status

    def signal_group(pid, sig):
        if pid in owned:
            assert sig == signal.SIGKILL
            events.append("signal")
        return real_killpg(pid, sig)

    def fake_close():
        nonlocal closed
        closed += 1

    def fake_control(changelist, maxevents, timeout=None):
        watch, = changelist
        assert watch.filter == kq_filter_proc
        assert watch.flags == (kq_ev_add | kq_ev_oneshot)
        assert watch.fflags == kq_note_exit
        assert maxevents == 1
        assert timeout is not None and 0 < timeout <= c1._DEADLINE
        watches.append(watch.ident)
        if mode[0] == "lookup-error":
            raise ProcessLookupError
        err = errno.ESRCH if mode[0] == "esrch-event" else errno.EINVAL
        return [SimpleNamespace(ident=watch.ident, flags=kq_ev_error, fflags=0, data=err)]

    def assert_signal_before_reap():
        assert "reaped" in events and events.count("signal") == 1 and events[0] == "signal"
        events.clear()

    monkeypatch.setattr(subprocess.Popen, "__init__", spawn)
    monkeypatch.setattr(subprocess.Popen, "wait", wait)
    monkeypatch.setattr(os, "killpg", signal_group)
    monkeypatch.setattr(c1.selectors, "DefaultSelector", c1.selectors.PollSelector)
    monkeypatch.setattr(select, "kevent", lambda ident, **kw: SimpleNamespace(ident=ident, **kw), raising=False)
    monkeypatch.setattr(select, "kqueue", lambda: SimpleNamespace(control=fake_control, close=fake_close), raising=False)

    assert c1.git_bytes(repo, ["rev-parse", "--show-toplevel"], 4096) == os.fsencode(repo) + b"\n"
    assert_signal_before_reap()
    with pytest.raises(c1.Failure, match="^GIT_FAILURE$"):
        c1.git_bytes(repo, ["cat-file", "blob", "0" * 40], 4096)
    assert_signal_before_reap()
    with monkeypatch.context() as m:
        m.setattr(c1, "_SOURCE", "0" * 40)
        with pytest.raises(c1.Failure, match="^SOURCE_MISMATCH$"):
            c1.git_bytes(repo, ["rev-parse", "--verify", "--quiet", "0" * 40 + "^{commit}"], 4096)
    assert_signal_before_reap()

    mode[0] = "lookup-error"
    assert c1.git_bytes(repo, ["rev-parse", "--show-toplevel"], 4096) == os.fsencode(repo) + b"\n"
    assert_signal_before_reap()
    with pytest.raises(c1.Failure, match="^GIT_FAILURE$"):
        c1.git_bytes(repo, ["cat-file", "blob", "0" * 40], 4096)
    assert_signal_before_reap()

    mode[0] = "other-error"
    with pytest.raises(c1.Failure, match="^GIT_FAILURE$"):
        c1.git_bytes(repo, ["rev-parse", "--show-toplevel"], 4096)
    assert_signal_before_reap()
    assert len(watches) == 6
    assert closed == 6
