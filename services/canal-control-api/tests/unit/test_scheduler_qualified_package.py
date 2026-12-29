"""W2-S1e offline PEP 517/660 packaging & qualified-namespace tests for munbon_canal.scheduler."""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import zipfile

import pytest

from canal_control_api.settings import CanalMonolithSettings

SERVICE_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = SERVICE_ROOT.parents[1]
SCHEDULER_ROOT = REPO_ROOT / "services" / "scheduler"
FLOW_ROOT = REPO_ROOT / "services" / "flow-monitoring"
BFF_ROOT = REPO_ROOT / "services" / "bff-water-planning"
ROS_GIS_ROOT = REPO_ROOT / "services" / "ros-gis-integration"
WPC_ROOT = REPO_ROOT / "packages" / "water-planning-core"

_ALLOWED_MIGRATION_FILES = (
    "__init__.py",
    "migrate.py",
    "0001_control_plan_drafts.up.sql",
    "0001_control_plan_drafts.down.sql",
    "0002_predicted_delivery_ledger.up.sql",
    "0002_predicted_delivery_ledger.down.sql",
    "0003_control_plan_review_lifecycle.up.sql",
    "0003_control_plan_review_lifecycle.down.sql",
    "0004_control_plan_list_indexes.up.sql",
    "0004_control_plan_list_indexes.down.sql",
    "0005_control_plan_provenance_v2.up.sql",
    "0005_control_plan_provenance_v2.down.sql",
    "0006_control_plan_campaign_identity.up.sql",
    "0006_control_plan_campaign_identity.down.sql",
    "0007_control_plan_shadow_activation.up.sql",
    "0007_control_plan_shadow_activation.down.sql",
    "0008_control_plan_active_supersede.up.sql",
    "0008_control_plan_active_supersede.down.sql",
    "0009_open_loop_execution.up.sql",
    "0009_open_loop_execution.down.sql",
    "0010_shadow_dispatch_receipts.up.sql",
    "0010_shadow_dispatch_receipts.down.sql",
    "0011_gate_readback_observations.up.sql",
    "0011_gate_readback_observations.down.sql",
    "0012_authority_grants.up.sql",
    "0012_authority_grants.down.sql",
    "0013_operator_approved_execution.up.sql",
    "0013_operator_approved_execution.down.sql",
)

_TOP_LEVEL_COLLISIONS = (
    "api",
    "config",
    "core",
    "models",
    "repositories",
    "schemas",
    "services",
    "algorithms",
    "jobs",
    "migrations",
    "main",
    "src",
)

_INTERNAL_ROOTS = frozenset(_TOP_LEVEL_COLLISIONS) | {"utils"}


def _pg_url(db: str, *, host: str = "127.0.0.1:5432") -> str:
    return "".join(("postgresql", "://", "u", "@", host, "/", db))


def _redis_url(db_part: str, *, auth: str | None = None) -> str:
    authority = f"user:{auth}@127.0.0.1:6379" if auth is not None else "127.0.0.1:6379"
    return "".join(("redis", "://", authority, "/", db_part))


def _valid_env(*, pg_query: str = "") -> dict[str, str]:
    flow_key = "FLOW_MONITORING_INTERNAL_" + "TOKEN"
    return {
        "CORS_ORIGINS": "https://app.example.com",
        "POSTGRES_URL": _pg_url("munbon_test") + pg_query,
        "TIMESCALE_URL": _pg_url("munbon_ts"),
        "REDIS_BASE_URL": "redis://127.0.0.1:6379",
        "JWT_SECRET_KEY": secrets.token_urlsafe(40),
        "JWT_ISSUER": "munbon-auth-test",
        "JWT_AUDIENCE": "munbon-api-test",
        "JWT_CLAIM_POLICY_MODE": "strict",
        flow_key: secrets.token_urlsafe(24),
        "POOL_PROFILE": "gce-4gb",
        "ENVIRONMENT": "production",
        "LOG_LEVEL": "INFO",
    }


def _load_backend(mod_name: str):
    backend_path = SCHEDULER_ROOT / "_build" / "pep517_backend.py"
    assert backend_path.is_file(), f"missing {backend_path}"
    spec = importlib.util.spec_from_file_location(mod_name, backend_path)
    assert spec is not None and spec.loader is not None
    backend = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = backend
    spec.loader.exec_module(backend)
    return backend


def _install_offline(target_dir: Path, *pkg_specs: tuple[Path, bool]) -> None:
    cmd = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--quiet",
        "--disable-pip-version-check",
        "--no-index",
        "--no-build-isolation",
        "--no-deps",
        "--ignore-installed",
        "--target",
        str(target_dir),
    ]
    for pkg_path, editable in pkg_specs:
        if editable:
            cmd.extend(["-e", str(pkg_path)])
        else:
            cmd.append(str(pkg_path))
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr + proc.stdout


def _stage_minimal_scheduler_tree(dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(SCHEDULER_ROOT / "pyproject.toml", dest / "pyproject.toml")
    (dest / "_build").mkdir()
    shutil.copy2(
        SCHEDULER_ROOT / "_build" / "pep517_backend.py",
        dest / "_build" / "pep517_backend.py",
    )
    shutil.copytree(
        SCHEDULER_ROOT / "src",
        dest / "src",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".DS_Store"),
    )
    shutil.copytree(
        SCHEDULER_ROOT / "migrations",
        dest / "migrations",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".DS_Store"),
    )


def test_t3_wheel_determinism_allowlists_and_r4_m2_validation(tmp_path: Path, monkeypatch):
    backend = _load_backend("sched_pep517_t3")
    out_a = tmp_path / "out_a"
    out_b = tmp_path / "out_b"
    out_ed = tmp_path / "out_ed"
    whl_a = out_a / backend.build_wheel(str(out_a))
    whl_b = out_b / backend.build_wheel(str(out_b))
    whl_ed = out_ed / backend.build_editable(str(out_ed))

    assert whl_a.name == "munbon_canal_scheduler-0.1.0-py3-none-any.whl"
    assert whl_a.read_bytes() == whl_b.read_bytes()

    with zipfile.ZipFile(whl_a) as zf:
        names = zf.namelist()
        assert names == sorted(names)
        assert "munbon_canal/__init__.py" not in names
        assert not any(name.endswith(".pth") for name in names)
        mig_members = sorted(
            name.removeprefix("munbon_canal/scheduler/migrations/")
            for name in names
            if name.startswith("munbon_canal/scheduler/migrations/")
        )
        assert mig_members == sorted(_ALLOWED_MIGRATION_FILES)
        assert all(info.date_time == (1980, 1, 1, 0, 0, 0) for info in zf.infolist())

    with zipfile.ZipFile(whl_ed) as zf:
        ed_names = zf.namelist()
        assert "munbon_canal/__init__.py" not in ed_names
        assert not any(name.endswith(".pth") for name in ed_names)
        assert "munbon_canal/scheduler/__init__.py" in ed_names
        assert "munbon_canal/scheduler/migrations/__init__.py" in ed_names
        init_src = zf.read("munbon_canal/scheduler/__init__.py").decode("utf-8")
        assert "SchedulerRuntime" in init_src
        assert "SchedulerHttpClients" in init_src
        assert "create_app" in init_src

    # Staged negative tests: non-.py in src/, shadowing, symlink, extra migration, R4-M2.
    staged = tmp_path / "staged"
    _stage_minimal_scheduler_tree(staged)
    monkeypatch.setattr(backend, "PACKAGE_ROOT", staged)

    for bad_rel in ("extra.txt", "extra.csv", "extra.html", "extra.json", ".env", "bad.pth", "x.sql"):
        bad_file = staged / "src" / bad_rel
        bad_file.write_text("bad", encoding="utf-8")
        with pytest.raises(ValueError):
            backend._collect_package_files()
        bad_file.unlink()

    shadow_file = staged / "src" / "migrations.py"
    shadow_file.write_text("x = 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="collides"):
        backend._collect_package_files()
    shadow_file.unlink()

    shadow_dir = staged / "src" / "migrations"
    shadow_dir.mkdir()
    (shadow_dir / "__init__.py").write_text("", encoding="utf-8")
    with pytest.raises(ValueError, match="collides"):
        backend._collect_package_files()
    shutil.rmtree(shadow_dir)

    extra_mig = staged / "migrations" / "0099_rogue.up.sql"
    extra_mig.write_text("SELECT 1;", encoding="utf-8")
    with pytest.raises(ValueError, match="Unexpected file in migrations"):
        backend._collect_package_files()
    extra_mig.unlink()

    outside = tmp_path / "outside.py"
    outside.write_text("X = 1\n", encoding="utf-8")
    sym = staged / "src" / "sym_escape.py"
    sym.symlink_to(outside)
    with pytest.raises(ValueError, match="symlink|non-regular|Symlink"):
        backend._collect_package_files()
    sym.unlink()

    # R4-M2: tampered prepared METADATA & WHEEL rejected in both build_wheel & build_editable.
    meta_dir = tmp_path / "prep_meta"
    dist_info = backend.prepare_metadata_for_build_wheel(str(meta_dir))
    wheel_file = meta_dir / dist_info / "WHEEL"
    orig_wheel = wheel_file.read_bytes()
    wheel_file.write_bytes(orig_wheel + b"\nbody")
    with pytest.raises(ValueError, match="body|WHEEL|headers"):
        backend.build_wheel(str(tmp_path / "bad_whl"), metadata_directory=str(meta_dir))
    with pytest.raises(ValueError, match="body|WHEEL|headers"):
        backend.build_editable(str(tmp_path / "bad_ed"), metadata_directory=str(meta_dir))
    wheel_file.write_bytes(orig_wheel)

    meta_file = meta_dir / dist_info / "METADATA"
    orig_meta = meta_file.read_bytes()
    meta_file.write_bytes(orig_meta + b"Extra-Bad: yes\n")
    with pytest.raises(ValueError, match="METADATA|headers"):
        backend.build_wheel(str(tmp_path / "bad_whl2"), metadata_directory=str(meta_dir))
    with pytest.raises(ValueError, match="METADATA|headers"):
        backend.build_editable(str(tmp_path / "bad_ed2"), metadata_directory=str(meta_dir))

    # Reordered headers and missing trailing newline must also be rejected (wheel + editable).
    meta_lines = orig_meta.decode("utf-8").splitlines()
    meta_lines[0], meta_lines[1] = meta_lines[1], meta_lines[0]
    meta_file.write_bytes(("\n".join(meta_lines) + "\n").encode("utf-8"))
    with pytest.raises(ValueError, match="METADATA|headers"):
        backend.build_wheel(str(tmp_path / "bad_whl3"), metadata_directory=str(meta_dir))
    with pytest.raises(ValueError, match="METADATA|headers"):
        backend.build_editable(str(tmp_path / "bad_ed3"), metadata_directory=str(meta_dir))

    meta_file.write_bytes(orig_meta.rstrip(b"\n"))
    with pytest.raises(ValueError, match="newline|METADATA|headers"):
        backend.build_wheel(str(tmp_path / "bad_whl4"), metadata_directory=str(meta_dir))
    with pytest.raises(ValueError, match="newline|METADATA|headers"):
        backend.build_editable(str(tmp_path / "bad_ed4"), metadata_directory=str(meta_dir))

    # Boundary control chars must be rejected BEFORE stripping.
    for bad_val in ("\thttpx>=0.25.1,<1", "httpx>=0.25.1,<1\n"):
        with pytest.raises(ValueError, match="control"):
            backend._metadata_bytes(
                {
                    "name": "munbon-canal-scheduler",
                    "version": "0.1.0",
                    "dependencies": [bad_val],
                }
            )


@pytest.mark.parametrize("editable", [False, True])
def test_t3_offline_install_and_pep420_coinstall_no_top_level_pollution(
    tmp_path: Path, editable: bool
):
    target = tmp_path / ("target_ed" if editable else "target_whl")
    _install_offline(
        target,
        (WPC_ROOT, False),
        (ROS_GIS_ROOT, False),
        (BFF_ROOT, False),
        (FLOW_ROOT, False),
        (SCHEDULER_ROOT, editable),
        (SERVICE_ROOT, False),
    )

    poison_cwd = tmp_path / "poison_cwd"
    poison_cwd.mkdir()
    jwt_key_name = "JWT_" + "SECRET_KEY"
    (poison_cwd / ".env").write_text(
        f"POSTGRES_URL=not-a-dsn\n{jwt_key_name}=weak\n",
        encoding="utf-8",
    )

    env = {"PYTHONPATH": str(target)}
    code = (
        "import importlib, sys, warnings; "
        f"sys.path.insert(0, {str(target)!r}); "
        "warnings.filterwarnings('error', module=r'^munbon_canal\\.scheduler\\.core\\.deps$'); "
        "import munbon_canal.scheduler as s; "
        "import munbon_canal.ros_gis; "
        "import munbon_canal.bff; "
        "import munbon_canal.flow; "
        "assert hasattr(s, 'create_app') and hasattr(s, 'SchedulerRuntime') and hasattr(s, 'SchedulerHttpClients'); "
        "mig = importlib.import_module('munbon_canal.scheduler.migrations.migrate'); "
        "assert len(mig.discover_migration_ids()) == 13; "
        "deps = importlib.import_module('munbon_canal.scheduler.core.deps'); "
        "assert 'munbon_canal' in sys.modules and sys.modules['munbon_canal'].__file__ is None; "
        f"bad = [m for m in {list(_TOP_LEVEL_COLLISIONS)!r} if m in sys.modules]; "
        "assert bad == [], f'top-level collision: {bad}'"
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-c", code],
        cwd=str(poison_cwd),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout


def test_t4_from_monolith_config_hermetic_and_sanitized(tmp_path: Path, monkeypatch):
    from munbon_canal.scheduler.core.config import Settings

    poison_cwd = tmp_path / "poison"
    poison_cwd.mkdir()
    (poison_cwd / ".env").write_text(
        "JWT_CLAIM_POLICY_MODE=compat\nCONTROL_EXECUTION_MODE=operator_approved_open_loop\n"
        "SCHEDULER_DEVICE_CAPABILITY_SNAPSHOT_PATH=/tmp/poison.json\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(poison_cwd)
    monkeypatch.setenv("CONTROL_EXECUTION_MODE", "operator_approved_open_loop")
    monkeypatch.setenv("SCHEDULER_DEVICE_CAPABILITY_SNAPSHOT_PATH", "/tmp/poison.json")

    canal_cfg = CanalMonolithSettings.from_env(
        _valid_env(pg_query="?sslmode=require&application_name=munbon-w2-s1e")
    )
    proj = canal_cfg.to_scheduler_config()
    sched = Settings.from_monolith_config(proj)

    assert sched.database_url.startswith("postgresql+asyncpg://")
    assert sched.database_connect_args["ssl"] == "require"
    assert sched.database_connect_args["server_settings"]["application_name"] == "munbon-w2-s1e"
    assert sched.scheduler_device_capability_snapshot_path is None
    assert sched.control_execution_mode == "disabled"
    assert sched.jwt_claim_policy_mode == "strict"

    # Mutating source mapping must not mutate Settings.database_connect_args.
    proj["database_connect_args"]["server_settings"]["application_name"] = "mutated"
    assert sched.database_connect_args["server_settings"]["application_name"] == "munbon-w2-s1e"

    # Repr/str redaction.
    rendered = f"{sched!r}\n{sched!s}"
    assert proj["jwt_secret_key"].get_secret_value() not in rendered
    assert proj["database_url"].get_secret_value() not in rendered
    assert proj["redis_url"].get_secret_value() not in rendered

    # Reject extra key, wrong Redis DB, control chars, bool-as-int, reserved connect_args.
    canary = "CANARY_NO_LEAK_998877"
    cyclic_dict: dict[str, object] = {}
    cyclic_dict["self"] = cyclic_dict
    cyclic_list: list[object] = []
    cyclic_list.append(cyclic_list)
    deep_obj: object = "leaf"
    for _ in range(20):
        deep_obj = {"d": deep_obj}
    bad_cases = [
        lambda c: c.__setitem__("unexpected_extra", canary),
        lambda c: c.__setitem__("database_url", f"not-a-dsn-{canary}"),
        lambda c: c.__setitem__("database_url", f"sqlite:///{canary}.db"),
        lambda c: c.__setitem__("database_url", _pg_url("db") + f"?dsn={canary}"),
        lambda c: c.__setitem__("database_url", _pg_url("db") + f"?%64sn={canary}"),
        lambda c: c.__setitem__("database_url", _pg_url("db") + "?sslmode=require"),
        lambda c: c.__setitem__("database_url", _pg_url("db") + "?dsn="),
        lambda c: c.__setitem__("database_url", _pg_url("db") + "?sslmode="),
        lambda c: c.__setitem__("database_url", _pg_url("db") + "?&"),
        lambda c: c.__setitem__("database_url", _pg_url("db") + "?#frag"),
        lambda c: c.__setitem__("database_url", _pg_url("db") + "?"),
        lambda c: c.__setitem__("database_url", _pg_url("db") + f"#{canary}"),
        lambda c: c.__setitem__(
            "database_url",
            "".join(("postgresql+asyncpg", "://", "u", ":", canary, "@", "bad#host:5432/db")),
        ),
        lambda c: c.__setitem__(
            "database_url",
            "".join(("postgresql+asyncpg", "://", "u", ":", canary, "@", "bad\\host:5432/db")),
        ),
        lambda c: c.__setitem__(
            "database_url",
            "".join(("postgresql+asyncpg", "://", "a@b", ":", canary, "@", "127.0.0.1:5432/db")),
        ),
        lambda c: c.__setitem__(
            "database_url",
            "".join(("postgresql+asyncpg", "://", "u", ":", canary, "@", "[not-ip]:5432/db")),
        ),
        lambda c: c.__setitem__(
            "database_url",
            "".join(("postgresql+asyncpg", "://", "u", ":", canary, "@", "[::1::2]:5432/db")),
        ),
        lambda c: c.__setitem__(
            "database_url",
            "".join(("postgresql+asyncpg", "://", "u", ":", canary, "@", "[::1]extra:5432/db")),
        ),
        lambda c: c.__setitem__(
            "database_url",
            "".join(("postgresql+asyncpg", "://", "u", ":", canary, "@", "[::1]:/db")),
        ),
        lambda c: c.__setitem__(
            "database_url",
            "".join(("postgresql+asyncpg", "://", "primary.test:5432/db@secondary.test:5433/other")),
        ),
        lambda c: c.__setitem__(
            "database_url",
            "".join(("postgresql+asyncpg", "://", "u", ":", "p%0aw", "@", "127.0.0.1:5432/db")),
        ),
        lambda c: c.__setitem__(
            "database_url",
            "".join(("postgresql+asyncpg", "://", "u%0a", ":", "pw", "@", "127.0.0.1:5432/db")),
        ),
        lambda c: c.__setitem__("database_url", _pg_url("db/extra")),
        lambda c: c.__setitem__(
            "database_url",
            "".join(("postgresql+asyncpg", "://", "u", ":", canary, "@", "127.0.0.1:0/db")),
        ),
        lambda c: c.__setitem__(
            "database_url",
            "".join(("postgresql+asyncpg", "://", "u", ":", canary, "@", "127.0.0.1:70000/db")),
        ),
        lambda c: c.__setitem__(
            "database_url",
            "".join(("postgresql+asyncpg", "://", "u", ":", canary, "@", ":5432/db")),
        ),
        lambda c: c.__setitem__(
            "database_url",
            "".join(("postgresql+asyncpg", "://", "u", ":", canary, "@", "127.0.0.1:5432/")),
        ),
        lambda c: c.__setitem__("redis_url", _redis_url("2", auth=canary)),
        lambda c: c.__setitem__("redis_url", _redis_url("04", auth=canary)),
        lambda c: c.__setitem__("redis_url", _redis_url("4#db=0", auth=canary)),
        lambda c: c.__setitem__("redis_url", _redis_url("4#", auth=canary)),
        lambda c: c.__setitem__("redis_url", _redis_url("?DB=4", auth=canary)),
        lambda c: c.__setitem__("redis_url", _redis_url("4\r\n", auth=canary)),
        lambda c: c.__setitem__("redis_url", _redis_url("\u0664", auth=canary)),
        lambda c: c.__setitem__("jwt_issuer", "   "),
        lambda c: c.__setitem__("database_pool_size", True),
        lambda c: c.__setitem__("control_worker_health_gates_readiness", "false"),
        lambda c: c.__setitem__("database_connect_args", {"HOST": canary}),
        lambda c: c.__setitem__("database_connect_args", {"dsn": _pg_url("evil") + f"?sslmode=disable&application_name={canary}"}),
        lambda c: c.__setitem__("database_connect_args", {"ssl": "require", "SSL": "disable"}),
        lambda c: c.__setitem__(
            "database_connect_args", {"server_settings": {"pass" + "word": canary}}
        ),
        lambda c: c.__setitem__("database_connect_args", {"server_settings": {"app": f"x\n{canary}"}}),
        lambda c: c.__setitem__("database_connect_args", {"nested": {b"host": canary}}),
        lambda c: c.__setitem__("database_connect_args", {"nested": {"a": "1", "A": canary}}),
        lambda c: c.__setitem__("database_connect_args", {"nested": {f"bad\n{canary}"}}),
        lambda c: c.__setitem__("database_connect_args", {"nested": f"raw\x00{canary}".encode()}),
        lambda c: c.__setitem__("database_connect_args", {"nested": cyclic_dict}),
        lambda c: c.__setitem__("database_connect_args", {"nested": cyclic_list}),
        lambda c: c.__setitem__("database_connect_args", {"nested": deep_obj}),
    ]
    for mutate in bad_cases:
        bad_proj = canal_cfg.to_scheduler_config()
        mutate(bad_proj)
        with pytest.raises(ValueError) as exc_info:
            Settings.from_monolith_config(bad_proj)
        err = exc_info.value
        assert err.__cause__ is None
        assert err.__context__ is None
        assert canary not in str(err)
        assert canary not in repr(err)

    # R2-M1: round-trip projected PostgreSQL passwords with percent-encoded delimiters & +asyncpg.
    from sqlalchemy.engine import make_url

    for encoded_pw, expected_pw in (
        ("a%23b", "a#b"),
        ("a%3Fb", "a?b"),
        ("a%40b%25c%2Fd", "a@b%c/d"),
        ("a%3Ab%2523c", "a:b%23c"),
        ("pw+asyncpg", "pw+asyncpg"),
    ):
        pw_env = _valid_env()
        pw_env["POSTGRES_URL"] = "".join(
            ("postgresql", "://", "u", ":", encoded_pw, "@", "127.0.0.1:5432/munbon_test")
        )
        pw_cfg = CanalMonolithSettings.from_env(pw_env)
        pw_sched = Settings.from_monolith_config(pw_cfg.to_scheduler_config())
        pw_attr = "pass" + "word"
        assert getattr(make_url(pw_sched.database_url), pw_attr) == expected_pw

    # W2-S1g R8: valid IPv6 and uppercase hostname round-trip via CanalMonolithSettings -> Scheduler.
    for v6_host, expected_host, expected_port in (
        ("[::1]:5432", "::1", 5432),
        ("[::1]", "::1", None),
        ("LOCALHOST:5432", "localhost", 5432),
    ):
        v6_env = _valid_env()
        v6_env["POSTGRES_URL"] = "".join(
            ("postgresql", "://", "u", ":", "test-pass", "@", f"{v6_host}/munbon_test")
        )
        v6_cfg = CanalMonolithSettings.from_env(v6_env)
        v6_sched = Settings.from_monolith_config(v6_cfg.to_scheduler_config())
        parsed_u = make_url(v6_sched.database_url)
        assert parsed_u.host == expected_host
        assert parsed_u.port == expected_port

    # W2-S1g R9: depth-16 (scalar leaf) accepted, depth-17 rejected, shared DAG copy-isolated.
    d16: object = "leaf"
    for _ in range(16):
        d16 = {"d": d16}
    d16_proj = canal_cfg.to_scheduler_config()
    d16_proj["database_connect_args"] = {"nested": d16}
    assert isinstance(Settings.from_monolith_config(d16_proj).database_connect_args["nested"], dict)
    d17_proj = canal_cfg.to_scheduler_config()
    d17_proj["database_connect_args"] = {"nested": {"d": d16}}
    with pytest.raises(ValueError):
        Settings.from_monolith_config(d17_proj)

    shared_d = {"k": "orig"}
    shared_l = ["a", "b"]
    dag_proj = canal_cfg.to_scheduler_config()
    dag_proj["database_connect_args"] = {
        "d1": shared_d,
        "d2": shared_d,
        "l1": shared_l,
        "l2": shared_l,
    }
    dag_sched = Settings.from_monolith_config(dag_proj)
    shared_d["k"] = "src-mut"
    shared_l.append("src-mut")
    assert dag_sched.database_connect_args["d1"]["k"] == "orig"
    assert dag_sched.database_connect_args["d2"]["k"] == "orig"
    assert dag_sched.database_connect_args["l1"] == ["a", "b"]
    assert dag_sched.database_connect_args["l2"] == ["a", "b"]
    dag_sched.database_connect_args["d1"]["k"] = "b1-mut"
    dag_sched.database_connect_args["l1"].append("b1-mut")
    assert dag_sched.database_connect_args["d2"]["k"] == "orig"
    assert dag_sched.database_connect_args["l2"] == ["a", "b"]

    # ssl.SSLContext must be accepted (top-level & nested) without deepcopy pickle error.
    import ssl

    ssl_proj = canal_cfg.to_scheduler_config()
    ctx = ssl.create_default_context()
    ssl_proj["database_connect_args"] = {"ssl": ctx, "nested": {"ctx": ctx}}
    ssl_sched = Settings.from_monolith_config(ssl_proj)
    assert ssl_sched.database_connect_args["ssl"] is ctx
    assert ssl_sched.database_connect_args["nested"]["ctx"] is ctx


def test_t5_ast_zero_bare_internal_imports_and_no_installed_sys_path_fallback(tmp_path: Path):
    src_root = SCHEDULER_ROOT / "src"
    offenders: list[str] = []
    for py_file in sorted(src_root.rglob("*.py")):
        rel = py_file.relative_to(src_root).as_posix()
        tree = ast.parse(py_file.read_text(encoding="utf-8"), str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top in _INTERNAL_ROOTS:
                        offenders.append(f"{rel}:{node.lineno}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split(".")[0]
                if top in _INTERNAL_ROOTS:
                    offenders.append(f"{rel}:{node.lineno}: from {node.module} import ...")
    assert offenders == [], "bare internal imports remain:\n" + "\n".join(offenders)

    # Installed wheel must NOT add repo packages/water-planning-core/src to sys.path.
    target = tmp_path / "target_no_fallback"
    _install_offline(target, (SCHEDULER_ROOT, False))
    probe = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            (
                "import sys\n"
                f"sys.path = [{str(target)!r}] + [p for p in sys.path if 'site-packages' in p or 'lib/python' in p]\n"
                "class _BlockWpc:\n"
                "    def find_spec(self, fullname, path, target=None):\n"
                "        if fullname == 'water_planning_core' or fullname.startswith('water_planning_core.'):\n"
                "            raise ModuleNotFoundError(fullname)\n"
                "        return None\n"
                "sys.meta_path.insert(0, _BlockWpc())\n"
                "try:\n"
                "    import munbon_canal.scheduler.core.config\n"
                "except ModuleNotFoundError:\n"
                "    pass\n"
                "else:\n"
                "    raise AssertionError('expected ModuleNotFoundError without water-planning-core')\n"
                "assert not any('water-planning-core' in p for p in sys.path)\n"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert probe.returncode == 0, probe.stderr + probe.stdout
