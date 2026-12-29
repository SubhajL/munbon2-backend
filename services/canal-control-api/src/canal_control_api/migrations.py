"""Unified migration preflight, session-locked runner, and explicit Flow storage CLI.

Usage (zero implicit dotenv loading):
  python -m canal_control_api.migrations status
  python -m canal_control_api.migrations apply-all
  python -m canal_control_api.migrations verify-timescale
  python -m canal_control_api.migrations provision-timescale
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import asyncpg

from munbon_canal.bff.db.migration_runner import apply_migrations as bff_apply_migrations
from munbon_canal.bff.db.packaged_migrations import (
    get_packaged_migrations_dir,
    load_packaged_migration_manifest,
)
from munbon_canal.flow.core.readiness import (
    REQUIRED_BASELINE_MIGRATION_IDS as FLOW_BASELINE_IDS,
)
from munbon_canal.flow.migrations import migrate as flow_migrate
from munbon_canal.ros_gis.migrations import migrate as ros_gis_migrate
from munbon_canal.scheduler.core.readiness import (
    REQUIRED_BASELINE_MIGRATION_IDS as SCHEDULER_BASELINE_IDS,
)
from munbon_canal.scheduler.migrations import migrate as scheduler_migrate

from .settings import _has_ascii_control, validate_monolith_postgres_dsn

MIGRATION_DOMAIN_ORDER: tuple[str, ...] = ("ros_gis", "bff", "flow", "scheduler")
MONOLITH_MIGRATIONS_LOCK_ID = int.from_bytes(
    hashlib.sha256(b"canal_control_api.monolith_migrations").digest()[:8],
    "big",
    signed=True,
)
CLI_VERBS: tuple[str, ...] = (
    "status",
    "apply-all",
    "verify-timescale",
    "provision-timescale",
)


class MonolithMigrationError(RuntimeError):
    """Sanitized failure raised on inventory mismatch, drift, or invalid registry state."""


def _load_flow_pg_client_cls() -> Any:
    from munbon_canal.flow.db.postgres_client import PostgresClient

    return PostgresClient


def _load_flow_ts_client_cls() -> Any:
    from munbon_canal.flow.db.timescale_client import TimescaleClient

    return TimescaleClient


def _load_flow_metrics_factory() -> Any:
    from munbon_canal.flow.core.metrics import create_flow_metrics_registry

    return create_flow_metrics_registry


async def _run_ros_gis_migrations(conn: Any) -> dict[str, str]:
    return cast(dict[str, str], await ros_gis_migrate.apply_all_migrations(conn))


async def _run_bff_migrations(conn: Any, migrations_dir: Path) -> list[str]:
    return cast(list[str], await bff_apply_migrations(conn, migrations_dir))


async def _run_flow_migrations(conn: Any) -> list[tuple[str, str]]:
    return cast(list[tuple[str, str]], await flow_migrate.apply_all_migrations(conn))


async def _run_scheduler_migrations(conn: Any) -> list[tuple[str, str]]:
    return cast(list[tuple[str, str]], await scheduler_migrate.apply_all_migrations(conn))


def _expected_checksums_by_domain() -> dict[str, dict[str, str]]:
    try:
        ros_expected = dict(ros_gis_migrate.verify_migrations_inventory())
        bff_manifest = load_packaged_migration_manifest()
        bff_expected = {item.migration_id: item.sha256 for item in bff_manifest}

        flow_ids = flow_migrate.discover_migration_ids()
        if not FLOW_BASELINE_IDS.issubset(flow_ids):
            raise MonolithMigrationError("flow migration inventory missing baseline IDs")
        flow_expected = {mid: flow_migrate.migration_checksum(mid) for mid in flow_ids}

        sched_ids = scheduler_migrate.discover_migration_ids()
        if not SCHEDULER_BASELINE_IDS.issubset(sched_ids):
            raise MonolithMigrationError("scheduler migration inventory missing baseline IDs")
        sched_expected = {mid: scheduler_migrate.migration_checksum(mid) for mid in sched_ids}
    except MonolithMigrationError:
        raise
    except Exception:
        raise MonolithMigrationError("monolith migration inventory preflight failed") from None

    return {
        "ros_gis": ros_expected,
        "bff": bff_expected,
        "flow": flow_expected,
        "scheduler": sched_expected,
    }


def verify_monolith_migration_inventory() -> dict[str, tuple[str, ...]]:
    """Preflight all 4 domains' migration inventories and checksums before any DB I/O."""
    expected = _expected_checksums_by_domain()
    return {
        domain: tuple(expected[domain].keys())
        for domain in MIGRATION_DOMAIN_ORDER
    }


async def apply_all_monolith_migrations(conn: Any) -> dict[str, Any]:
    """Preflight, acquire session advisory lock, validate DB drift, and migrate 4 domains."""
    verify_monolith_migration_inventory()
    bff_dir = get_packaged_migrations_dir()
    await conn.execute("SELECT pg_advisory_lock($1)", MONOLITH_MIGRATIONS_LOCK_ID)
    body_failed = False
    try:
        # Validate all 4 domain DB registries read-only inside the lock before any DDL.
        await monolith_migration_status(conn)
        return {
            "ros_gis": await _run_ros_gis_migrations(conn),
            "bff": await _run_bff_migrations(conn, bff_dir),
            "flow": await _run_flow_migrations(conn),
            "scheduler": await _run_scheduler_migrations(conn),
        }
    except BaseException:
        body_failed = True
        raise
    finally:
        is_closed = getattr(conn, "is_closed", None)
        conn_closed = callable(is_closed) and bool(is_closed())
        if body_failed:
            if not conn_closed:
                try:
                    await conn.execute(
                        "SELECT pg_advisory_unlock($1)", MONOLITH_MIGRATIONS_LOCK_ID
                    )
                except (Exception, asyncio.CancelledError):
                    pass
        else:
            await conn.execute("SELECT pg_advisory_unlock($1)", MONOLITH_MIGRATIONS_LOCK_ID)


async def _read_domain_status_read_only(
    conn: Any,
    *,
    domain: str,
    schema: str,
    expected: dict[str, str],
    pattern: Any | None = None,
) -> list[dict[str, Any]]:
    table = f"{schema}.schema_migrations"
    reg = await conn.fetchval(f"SELECT to_regclass('{table}')")
    if reg is None:
        return []
    rows = await conn.fetch(
        f"SELECT migration_id, checksum, applied_at FROM {table} ORDER BY migration_id"
    )
    applied: dict[str, dict[str, Any]] = {}
    for row in rows:
        mid = str(row["migration_id"])
        if pattern is not None and not pattern.match(mid):
            raise MonolithMigrationError(
                f"{domain} migration registry contains malformed migration id"
            )
        applied[mid] = dict(row)

    unknown = set(applied) - set(expected)
    if unknown:
        raise MonolithMigrationError(
            f"{domain} migration registry contains unknown entries"
        )
    for mid, record in applied.items():
        if str(record["checksum"]) != expected[mid]:
            raise MonolithMigrationError(
                f"{domain} migration checksum drift detected for {mid}"
            )
    return [applied[mid] for mid in sorted(applied)]


async def monolith_migration_status(conn: Any) -> dict[str, list[dict[str, Any]]]:
    """Strictly read-only migration status & drift validation across all 4 domains."""
    expected = _expected_checksums_by_domain()
    specs: tuple[tuple[str, str, Any | None], ...] = (
        ("ros_gis", "ros_gis", ros_gis_migrate.MIGRATION_ID_PATTERN),
        ("bff", "water_planning", None),
        ("flow", "flow_monitoring", None),
        ("scheduler", "scheduler", None),
    )
    results: dict[str, list[dict[str, Any]]] = {}
    for domain, schema, pattern in specs:
        results[domain] = await _read_domain_status_read_only(
            conn,
            domain=domain,
            schema=schema,
            expected=expected[domain],
            pattern=pattern,
        )
    return results


_REQUIRED_HYPERTABLES: tuple[tuple[str, str], ...] = (
    ("flow_aggregates", "flow_aggregates_hypertable"),
    ("water_balance", "water_balance_hypertable"),
)
_SEARCH_PATH_HYPERTABLE_SQL = """
SELECT EXISTS(
    SELECT 1
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    JOIN timescaledb_information.hypertables h
      ON h.hypertable_schema = n.nspname AND h.hypertable_name = c.relname
    WHERE c.oid = to_regclass($1)
)
"""


async def _verify_search_path_hypertables(ts_client: Any, caps: dict[str, bool]) -> dict[str, bool]:
    pool = getattr(ts_client, "pool", None)
    if not caps.get("extension") or pool is None:
        return caps
    async with pool.acquire() as conn:
        for table_name, cap_key in _REQUIRED_HYPERTABLES:
            resolved = bool(await conn.fetchval(_SEARCH_PATH_HYPERTABLE_SQL, table_name))
            caps[cap_key] = bool(caps.get(cap_key, False)) and resolved
    return caps


async def verify_timescale_state(timescale_url: str) -> dict[str, bool]:
    """Read-only TimescaleDB capability probe with explicit kwargs (zero Flow.get_settings)."""
    validate_monolith_postgres_dsn(timescale_url, field_name="TIMESCALE_URL")
    ts_cls = _load_flow_ts_client_cls()
    metrics_factory = _load_flow_metrics_factory()
    client = ts_cls(
        timescale_url.strip(),
        min_size=1,
        max_size=1,
        run_startup_ddl=False,
        strict_timescale=True,
        metrics=metrics_factory(),
    )
    try:
        await client.connect()
        caps = dict(await client.verify_timescale_capabilities())
        return await _verify_search_path_hypertables(client, caps)
    finally:
        await client.disconnect()


async def provision_flow_storage(postgres_url: str, timescale_url: str) -> dict[str, Any]:
    """Explicit opt-in provisioning of Flow operational & TimescaleDB hypertable schemas."""
    validate_monolith_postgres_dsn(postgres_url, field_name="POSTGRES_URL")
    validate_monolith_postgres_dsn(timescale_url, field_name="TIMESCALE_URL")
    pg_cls = _load_flow_pg_client_cls()
    ts_cls = _load_flow_ts_client_cls()
    metrics_factory = _load_flow_metrics_factory()

    pg_client = pg_cls(
        postgres_url.strip(),
        min_size=1,
        max_size=1,
        run_startup_ddl=False,
        metrics=metrics_factory(),
    )
    ts_client = ts_cls(
        timescale_url.strip(),
        min_size=1,
        max_size=1,
        run_startup_ddl=False,
        strict_timescale=True,
        metrics=metrics_factory(),
    )
    try:
        await pg_client.connect()
        await pg_client.ensure_operational_schema()
    finally:
        await pg_client.disconnect()

    try:
        await ts_client.connect()
        await ts_client.ensure_timescale_schema(strict_timescale=True)
        caps = dict(await ts_client.verify_timescale_capabilities())
        caps = await _verify_search_path_hypertables(ts_client, caps)
    finally:
        await ts_client.disconnect()

    return {"operational_schema": "ok", "timescale": caps}


def _require_env_dsn(source: Mapping[str, str], key: str) -> str | None:
    raw = source.get(key)
    if raw is None or raw == "":
        return None
    if _has_ascii_control(raw):
        return raw
    if not raw.strip():
        return None
    return raw


async def _main(argv: list[str], environ: Mapping[str, str] | None = None) -> int:
    source: Mapping[str, str] = os.environ if environ is None else environ
    if len(argv) != 1 or argv[0] not in CLI_VERBS:
        print(f"usage: python -m canal_control_api.migrations {{{'|'.join(CLI_VERBS)}}}", file=sys.stderr)
        return 2
    verb = argv[0]

    try:
        if verb in ("status", "apply-all"):
            raw_pg = _require_env_dsn(source, "POSTGRES_URL")
            if raw_pg is None:
                print("POSTGRES_URL is not set", file=sys.stderr)
                return 2
            parsed_pg = validate_monolith_postgres_dsn(raw_pg, field_name="POSTGRES_URL")
            conn = await asyncpg.connect(**parsed_pg.asyncpg_connect_args())
            try:
                if verb == "status":
                    out = await monolith_migration_status(conn)
                    for domain in MIGRATION_DOMAIN_ORDER:
                        print(f"{domain}: {len(out[domain])} applied")
                    return 0
                out = await apply_all_monolith_migrations(conn)
                for domain in MIGRATION_DOMAIN_ORDER:
                    print(f"{domain}: processed")
                del out
                return 0
            finally:
                await conn.close()

        raw_ts = _require_env_dsn(source, "TIMESCALE_URL")
        if raw_ts is None:
            print("TIMESCALE_URL is not set", file=sys.stderr)
            return 2

        if verb == "verify-timescale":
            caps = await verify_timescale_state(raw_ts)
            for key, ok in sorted(caps.items()):
                print(f"{key}: {'ok' if ok else 'missing'}")
            return 0 if all(caps.values()) else 1

        raw_pg = _require_env_dsn(source, "POSTGRES_URL")
        if raw_pg is None:
            print("POSTGRES_URL is not set", file=sys.stderr)
            return 2
        result = await provision_flow_storage(raw_pg, raw_ts)
        print(f"operational_schema: {result['operational_schema']}")
        caps = result["timescale"]
        return 0 if all(caps.values()) else 1
    except (MonolithMigrationError, ValueError) as exc:
        print(f"migration error: {type(exc).__name__}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"migration infrastructure error: {type(exc).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main(sys.argv[1:])))


__all__ = [
    "CLI_VERBS",
    "MIGRATION_DOMAIN_ORDER",
    "MONOLITH_MIGRATIONS_LOCK_ID",
    "MonolithMigrationError",
    "_main",
    "apply_all_monolith_migrations",
    "monolith_migration_status",
    "provision_flow_storage",
    "verify_monolith_migration_inventory",
    "verify_timescale_state",
]
