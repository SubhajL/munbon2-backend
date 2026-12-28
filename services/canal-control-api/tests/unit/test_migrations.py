"""T8: Unified migration preflight, advisory lock, read-only status & Timescale CLI tests (W2-S1f)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest


class _FakeConn:
    """In-memory asyncpg connection stub recording every SQL command."""

    def __init__(
        self,
        *,
        existing_schemas: set[str] | None = None,
        rows_by_schema: dict[str, list[dict[str, Any]]] | None = None,
    ) -> None:
        self.existing_schemas = set(existing_schemas or ())
        self.rows_by_schema = {k: list(v) for k, v in (rows_by_schema or {}).items()}
        self.executed: list[tuple[str, tuple[Any, ...]]] = []

    async def execute(self, sql: str, *args: Any) -> str:
        self.executed.append((sql, args))
        return "OK"

    async def fetchval(self, sql: str, *args: Any) -> Any:
        self.executed.append((sql, args))
        for schema in ("ros_gis", "water_planning", "flow_monitoring", "scheduler"):
            if f"to_regclass('{schema}.schema_migrations')" in sql:
                return f"{schema}.schema_migrations" if schema in self.existing_schemas else None
        return None

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        self.executed.append((sql, args))
        for schema in ("ros_gis", "water_planning", "flow_monitoring", "scheduler"):
            if f"FROM {schema}.schema_migrations" in sql:
                return list(self.rows_by_schema.get(schema, ()))
        return []


def _expected_applied_rows() -> dict[str, list[dict[str, Any]]]:
    from munbon_canal.bff.db.packaged_migrations import load_packaged_migration_manifest
    from munbon_canal.flow.migrations import migrate as flow_mig
    from munbon_canal.ros_gis.migrations import migrate as ros_mig
    from munbon_canal.scheduler.migrations import migrate as sched_mig

    return {
        "ros_gis": [
            {"migration_id": mid, "checksum": ros_mig.migration_checksum(mid), "applied_at": "t"}
            for mid in ros_mig.EXPECTED_MIGRATION_IDS
        ],
        "water_planning": [
            {"migration_id": m.migration_id, "checksum": m.sha256, "applied_at": "t"}
            for m in load_packaged_migration_manifest()
        ],
        "flow_monitoring": [
            {"migration_id": mid, "checksum": flow_mig.migration_checksum(mid), "applied_at": "t"}
            for mid in flow_mig.discover_migration_ids()
        ],
        "scheduler": [
            {"migration_id": mid, "checksum": sched_mig.migration_checksum(mid), "applied_at": "t"}
            for mid in sched_mig.discover_migration_ids()
        ],
    }


def test_verify_monolith_migration_inventory_counts_24_migrations():
    from canal_control_api.migrations import (
        MIGRATION_DOMAIN_ORDER,
        verify_monolith_migration_inventory,
    )

    assert MIGRATION_DOMAIN_ORDER == ("ros_gis", "bff", "flow", "scheduler")
    inventory = verify_monolith_migration_inventory()
    assert list(inventory.keys()) == ["ros_gis", "bff", "flow", "scheduler"]
    assert len(inventory["ros_gis"]) == 4
    assert len(inventory["bff"]) == 4
    assert len(inventory["flow"]) == 3
    assert len(inventory["scheduler"]) == 13
    assert sum(len(v) for v in inventory.values()) == 24


@pytest.mark.asyncio
async def test_apply_all_monolith_migrations_locks_orders_and_aborts_before_ddl(
    monkeypatch: pytest.MonkeyPatch,
):
    from canal_control_api import migrations as mono_mig

    order: list[str] = []

    async def _fake_ros(conn: Any) -> dict[str, str]:
        order.append("ros_gis")
        return {"0001_dataset_version_parent": "applied"}

    async def _fake_bff(conn: Any, mig_dir: Path) -> list[str]:
        assert mig_dir.is_dir()
        order.append("bff")
        return ["009_crop_registry"]

    async def _fake_flow(conn: Any) -> list[tuple[str, str]]:
        order.append("flow")
        return [("0001_prediction_persistence", "applied")]

    async def _fake_sched(conn: Any) -> list[tuple[str, str]]:
        order.append("scheduler")
        return [("0001_control_plan_drafts", "applied")]

    monkeypatch.setattr(mono_mig, "_run_ros_gis_migrations", _fake_ros)
    monkeypatch.setattr(mono_mig, "_run_bff_migrations", _fake_bff)
    monkeypatch.setattr(mono_mig, "_run_flow_migrations", _fake_flow)
    monkeypatch.setattr(mono_mig, "_run_scheduler_migrations", _fake_sched)

    conn = _FakeConn()
    results = await mono_mig.apply_all_monolith_migrations(conn)
    assert order == ["ros_gis", "bff", "flow", "scheduler"]
    assert list(results.keys()) == ["ros_gis", "bff", "flow", "scheduler"]
    assert conn.executed[0] == (
        "SELECT pg_advisory_lock($1)",
        (mono_mig.MONOLITH_MIGRATIONS_LOCK_ID,),
    )
    assert conn.executed[-1] == (
        "SELECT pg_advisory_unlock($1)",
        (mono_mig.MONOLITH_MIGRATIONS_LOCK_ID,),
    )

    # Preflight failure aborts BEFORE acquiring advisory lock or running any domain runner.
    order.clear()
    conn_bad = _FakeConn()

    def _bad_inventory() -> dict[str, tuple[str, ...]]:
        raise mono_mig.MonolithMigrationError("inventory mismatch")

    monkeypatch.setattr(mono_mig, "verify_monolith_migration_inventory", _bad_inventory)
    with pytest.raises(mono_mig.MonolithMigrationError, match="inventory mismatch"):
        await mono_mig.apply_all_monolith_migrations(conn_bad)
    assert conn_bad.executed == []
    assert order == []


@pytest.mark.asyncio
async def test_monolith_migration_status_is_strictly_read_only_and_detects_drift_all_4_domains():
    from canal_control_api.migrations import (
        MonolithMigrationError,
        monolith_migration_status,
    )

    # Empty DB: zero CREATE/INSERT/ALTER/DELETE DDL executed (incl. BFF water_planning schema).
    empty_conn = _FakeConn()
    status_empty = await monolith_migration_status(empty_conn)
    assert status_empty == {
        "ros_gis": [],
        "bff": [],
        "flow": [],
        "scheduler": [],
    }
    for sql, _ in empty_conn.executed:
        upper = sql.upper()
        for verb in ("CREATE ", "INSERT ", "ALTER ", "UPDATE ", "DELETE ", "DROP "):
            assert verb not in upper, f"read-only status executed mutating SQL: {sql}"

    # Complete clean DB matches all 4 domains.
    full_rows = _expected_applied_rows()
    full_conn = _FakeConn(
        existing_schemas={"ros_gis", "water_planning", "flow_monitoring", "scheduler"},
        rows_by_schema=full_rows,
    )
    status_full = await monolith_migration_status(full_conn)
    assert len(status_full["ros_gis"]) == 4
    assert len(status_full["bff"]) == 4
    assert len(status_full["flow"]) == 3
    assert len(status_full["scheduler"]) == 13

    # Checksum drift in EACH of the 4 domains raises MonolithMigrationError.
    for schema in ("ros_gis", "water_planning", "flow_monitoring", "scheduler"):
        drifted = _expected_applied_rows()
        drifted[schema][0]["checksum"] = "0" * 64
        drift_conn = _FakeConn(
            existing_schemas={"ros_gis", "water_planning", "flow_monitoring", "scheduler"},
            rows_by_schema=drifted,
        )
        with pytest.raises(MonolithMigrationError, match="drift"):
            await monolith_migration_status(drift_conn)

    # Unknown applied migration row in EACH of the 4 domains raises MonolithMigrationError.
    for schema in ("ros_gis", "water_planning", "flow_monitoring", "scheduler"):
        extra = _expected_applied_rows()
        extra[schema].append({"migration_id": "9999_unknown", "checksum": "a" * 64, "applied_at": "t"})
        extra_conn = _FakeConn(
            existing_schemas={"ros_gis", "water_planning", "flow_monitoring", "scheduler"},
            rows_by_schema=extra,
        )
        with pytest.raises(MonolithMigrationError):
            await monolith_migration_status(extra_conn)


@pytest.mark.asyncio
async def test_timescale_helpers_avoid_flow_get_settings_and_cli_exits_nonzero_on_missing_caps(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    import prometheus_client
    from canal_control_api import migrations as mono_mig

    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        "POSTGRES_URL=not-a-valid-dsn\nREDIS_URL=redis://poison:6379/9\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("POSTGRES_URL", raising=False)
    before_collectors = set(prometheus_client.REGISTRY._names_to_collectors.keys())

    calls: list[str] = []

    class _FakePgClient:
        def __init__(self, url: str, **kw: Any) -> None:
            assert kw["min_size"] == 1
            assert kw["max_size"] == 1
            assert kw["run_startup_ddl"] is False
            assert kw["metrics"] is not None
            calls.append("pg_init")

        async def connect(self) -> None:
            calls.append("pg_connect")

        async def ensure_operational_schema(self) -> None:
            calls.append("pg_schema")

        async def disconnect(self) -> None:
            calls.append("pg_disconnect")

    class _FakeTsClient:
        def __init__(self, url: str, **kw: Any) -> None:
            assert kw["min_size"] == 1
            assert kw["max_size"] == 1
            assert kw["run_startup_ddl"] is False
            assert kw["strict_timescale"] is True
            assert kw["metrics"] is not None
            calls.append("ts_init")

        async def connect(self) -> None:
            calls.append("ts_connect")

        async def ensure_timescale_schema(self, *, strict_timescale: bool = True) -> None:
            assert strict_timescale is True
            calls.append("ts_schema")

        async def verify_timescale_capabilities(self) -> dict[str, bool]:
            calls.append("ts_verify")
            return {
                "extension": True,
                "flow_aggregates_hypertable": False,
                "water_balance_hypertable": False,
            }

        async def disconnect(self) -> None:
            calls.append("ts_disconnect")

    monkeypatch.setattr(mono_mig, "_load_flow_pg_client_cls", lambda: _FakePgClient)
    monkeypatch.setattr(mono_mig, "_load_flow_ts_client_cls", lambda: _FakeTsClient)

    pg_url = "".join(("postgresql", "://", "u", ":", "test-pass", "@", "127.0.0.1:5432/db"))
    ts_url = "".join(("postgresql", "://", "u", ":", "test-pass", "@", "127.0.0.1:5433/ts"))

    caps = await mono_mig.verify_timescale_state(ts_url)
    assert caps["flow_aggregates_hypertable"] is False
    assert "ts_disconnect" in calls

    calls.clear()
    prov = await mono_mig.provision_flow_storage(pg_url, ts_url)
    assert prov["operational_schema"] == "ok"
    assert "pg_schema" in calls and "ts_schema" in calls
    assert "pg_disconnect" in calls and "ts_disconnect" in calls

    # Global Prometheus REGISTRY untouched.
    assert set(prometheus_client.REGISTRY._names_to_collectors.keys()) == before_collectors

    # CLI verify-timescale exits 1 when any capability is False.
    rc_verify = await mono_mig._main(["verify-timescale"], environ={"TIMESCALE_URL": ts_url})
    assert rc_verify == 1

    # CLI rejects missing DSN / unknown verb and never leaks credential canary.
    assert await mono_mig._main(["unknown-verb"], environ={}) == 2
    assert await mono_mig._main(["status"], environ={}) == 2

    canary = "CANARY_DSN_SECRET_9911"
    bad_dsn = "".join(("postgresql", "://", "u", ":", canary, "@", "host:badport/db"))
    rc_bad = await mono_mig._main(["status"], environ={"POSTGRES_URL": bad_dsn})
    assert rc_bad == 1
    captured = capsys.readouterr()
    assert canary not in captured.out
    assert canary not in captured.err


@pytest.mark.asyncio
async def test_migrations_r1_drift_preflight_unlock_masking_control_dsn_and_search_path(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    """R1 regressions: H1, F4, F5, F1, M7, F11."""
    from canal_control_api import migrations as mono_mig

    # H1: drift in late domain aborts BEFORE invoking any domain migration runner and unlocks.
    ran: list[str] = []

    async def _fail_if_called(conn: Any, *args: Any) -> Any:
        ran.append("called")
        return {}

    async def _drifted_status(conn: Any) -> dict[str, Any]:
        raise mono_mig.MonolithMigrationError("scheduler migration checksum drift detected")

    events: list[str] = []

    class _LockConn:
        async def execute(self, sql: str, *args: Any) -> str:
            events.append(sql)
            return "OK"

    monkeypatch.setattr(mono_mig, "monolith_migration_status", _drifted_status)
    monkeypatch.setattr(mono_mig, "_run_ros_gis_migrations", _fail_if_called)
    monkeypatch.setattr(mono_mig, "_run_bff_migrations", _fail_if_called)
    monkeypatch.setattr(mono_mig, "_run_flow_migrations", _fail_if_called)
    monkeypatch.setattr(mono_mig, "_run_scheduler_migrations", _fail_if_called)

    with pytest.raises(mono_mig.MonolithMigrationError, match="drift"):
        await mono_mig.apply_all_monolith_migrations(_LockConn())
    assert ran == []
    assert any("pg_advisory_lock" in e for e in events)
    assert any("pg_advisory_unlock" in e for e in events)

    # F4: unlock failure inside finally must NOT mask original migration exception.
    async def _ok_status(conn: Any) -> dict[str, list[dict[str, Any]]]:
        return {"ros_gis": [], "bff": [], "flow": [], "scheduler": []}

    async def _boom(conn: Any) -> dict[str, str]:
        raise RuntimeError("domain boom")

    class _DropOnUnlockConn:
        async def execute(self, sql: str, *args: Any) -> str:
            if "pg_advisory_unlock" in sql:
                raise OSError("connection lost")
            return "OK"

    monkeypatch.setattr(mono_mig, "monolith_migration_status", _ok_status)
    monkeypatch.setattr(mono_mig, "_run_ros_gis_migrations", _boom)
    with pytest.raises(RuntimeError, match="domain boom"):
        await mono_mig.apply_all_monolith_migrations(_DropOnUnlockConn())

    # F5: control-only DSN env vars exit 1 with ValueError (never "is not set" / exit 2).
    for ctrl in ("\t", "\r\n", "\x00"):
        rc_pg = await mono_mig._main(["status"], environ={"POSTGRES_URL": ctrl})
        assert rc_pg == 1
        err_pg = capsys.readouterr().err
        assert "is not set" not in err_pg
        assert "ValueError" in err_pg
        rc_ts = await mono_mig._main(["verify-timescale"], environ={"TIMESCALE_URL": ctrl})
        assert rc_ts == 1
        err_ts = capsys.readouterr().err
        assert "is not set" not in err_ts
        assert "ValueError" in err_ts

    # F1: mixed/uppercase sslmode rejected before connecting.
    ssl_bad = "".join(("postgresql", "://", "u", ":", "test-pass", "@", "127.0.0.1:5432/db?sslmode=REQUIRE"))
    assert await mono_mig._main(["status"], environ={"POSTGRES_URL": ssl_bad}) == 1
    with pytest.raises(ValueError, match="sslmode"):
        await mono_mig.verify_timescale_state(ssl_bad)

    # M7: _verify_search_path_hypertables clears capability when to_regclass does not resolve.
    class _PoolConn:
        async def fetchval(self, sql: str, table_name: str) -> bool:
            return table_name != "flow_aggregates"

    class _AcquireCM:
        async def __aenter__(self) -> _PoolConn:
            return _PoolConn()

        async def __aexit__(self, *exc: Any) -> bool:
            return False

    class _Pool:
        def acquire(self) -> _AcquireCM:
            return _AcquireCM()

    class _FakeTsWithPool:
        pool = _Pool()

    merged_caps = await mono_mig._verify_search_path_hypertables(
        _FakeTsWithPool(),
        {
            "extension": True,
            "flow_aggregates_hypertable": True,
            "water_balance_hypertable": True,
        },
    )
    assert merged_caps == {
        "extension": True,
        "flow_aggregates_hypertable": False,
        "water_balance_hypertable": True,
    }

    # F11: provision_flow_storage disconnects pg_client and never connects ts_client on pg failure.
    prov_calls: list[str] = []

    class _FailPg:
        def __init__(self, *a: Any, **kw: Any) -> None:
            pass

        async def connect(self) -> None:
            prov_calls.append("pg_connect")

        async def ensure_operational_schema(self) -> None:
            prov_calls.append("pg_schema_fail")
            raise RuntimeError("schema boom")

        async def disconnect(self) -> None:
            prov_calls.append("pg_disconnect")

    class _UnusedTs:
        def __init__(self, *a: Any, **kw: Any) -> None:
            pass

        async def connect(self) -> None:
            prov_calls.append("ts_connect")

        async def disconnect(self) -> None:
            prov_calls.append("ts_disconnect")

    monkeypatch.setattr(mono_mig, "_load_flow_pg_client_cls", lambda: _FailPg)
    monkeypatch.setattr(mono_mig, "_load_flow_ts_client_cls", lambda: _UnusedTs)
    pg_ok = "".join(("postgresql", "://", "u", ":", "test-pass", "@", "127.0.0.1:5432/db"))
    ts_ok = "".join(("postgresql", "://", "u", ":", "test-pass", "@", "127.0.0.1:5433/ts"))
    with pytest.raises(RuntimeError, match="schema boom"):
        await mono_mig.provision_flow_storage(pg_ok, ts_ok)
    assert prov_calls == ["pg_connect", "pg_schema_fail", "pg_disconnect"]

    # LOW-5: secondary CancelledError during pg_advisory_unlock must not mask migration error.
    import asyncio

    class _CancelOnUnlockConn:
        async def execute(self, sql: str, *args: Any) -> str:
            if "pg_advisory_unlock" in sql:
                raise asyncio.CancelledError()
            return "OK"

    monkeypatch.setattr(mono_mig, "monolith_migration_status", _ok_status)
    monkeypatch.setattr(mono_mig, "_run_ros_gis_migrations", _boom)
    with pytest.raises(RuntimeError, match="domain boom"):
        await mono_mig.apply_all_monolith_migrations(_CancelOnUnlockConn())
