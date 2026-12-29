"""
Tracked schema migrations for flow_monitoring (PR 4.1: prediction persistence).

    python migrations/migrate.py apply     0001_prediction_persistence
    python migrations/migrate.py rollback  0001_prediction_persistence
    python migrations/migrate.py apply-all   # every pending pair, in order
    python migrations/migrate.py status

Each migration is a pair of tracked SQL files (<id>.up.sql / <id>.down.sql) applied
in ONE transaction and recorded in flow_monitoring.schema_migrations with a content
checksum over BOTH directions: re-applying an identical pair is a no-op, an edited
already-applied pair refuses apply and rollback (checksum drift), and any infra failure
aborts the whole transaction — never a half-applied schema. Connection comes from
POSTGRES_URL; there is no default host (the leaked-credential history makes silent
defaults a hazard).
"""
import asyncio
import hashlib
import os
import ssl
import sys
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

MIGRATIONS_DIR = Path(__file__).resolve().parent
MIGRATIONS_LOCK_ID = int.from_bytes(
    hashlib.sha256(b"flow_monitoring.schema_migrations").digest()[:8],
    "big",
    signed=True,
)
MIGRATIONS_SCHEMA_DDL = "CREATE SCHEMA IF NOT EXISTS flow_monitoring"

MIGRATIONS_REGISTRY_DDL = (
    "CREATE TABLE IF NOT EXISTS flow_monitoring.schema_migrations ("
    "migration_id TEXT PRIMARY KEY, "
    "checksum TEXT NOT NULL, "
    "applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
)


CLI_VERBS = ("apply", "rollback", "status", "apply-all")


class MigrationError(RuntimeError):
    """The migration cannot proceed safely (unknown id, drift, wrong state)."""


def checksum_of(sql_text: str) -> str:
    return hashlib.sha256(sql_text.encode("utf-8")).hexdigest()


def _read_sql(migration_id: str, direction: str) -> str:
    path = MIGRATIONS_DIR / f"{migration_id}.{direction}.sql"
    if not path.is_file():
        raise MigrationError(
            f"unknown migration {migration_id!r} ({path.name} missing)"
        )
    return path.read_text(encoding="utf-8")


def migration_checksum(migration_id: str) -> str:
    up_sql = _read_sql(migration_id, "up")
    down_sql = _read_sql(migration_id, "down")
    return checksum_of(f"up\0{up_sql}\0down\0{down_sql}")


def discover_migration_ids() -> list[str]:
    """Every migration id in MIGRATIONS_DIR that has BOTH an up and a down file,
    in lexical (id) order — the order they must apply in.

    A half-pair (an up without its down, or vice versa) is a packaging error that
    could silently skip a rollback path, so it fails closed rather than guessing.
    """
    ups = {p.name[: -len(".up.sql")] for p in MIGRATIONS_DIR.glob("*.up.sql")}
    downs = {p.name[: -len(".down.sql")] for p in MIGRATIONS_DIR.glob("*.down.sql")}
    only_up = ups - downs
    only_down = downs - ups
    if only_up or only_down:
        raise MigrationError(
            "incomplete migration pairs: "
            f"up-only={sorted(only_up)} down-only={sorted(only_down)}"
        )
    return sorted(ups)


_ALLOWED_QUERY_KEYS = frozenset(
    {
        "sslmode",
        "sslrootcert",
        "sslcert",
        "sslkey",
        "application_name",
        "connect_timeout",
        "options",
    }
)
_SUPPORTED_SSLMODES = frozenset(
    {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}
)


def _has_ascii_control(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _single_query_param(params: dict[str, list[str]], key: str) -> str:
    values = params[key]
    if len(values) != 1 or not values[0]:
        raise MigrationError(
            "POSTGRES_URL query parameter must be single-valued and non-empty"
        )
    return values[0]


def postgres_connection_kwargs(url: str) -> dict:
    import math

    if not isinstance(url, str):
        raise MigrationError("POSTGRES_URL must be a non-empty string")
    if _has_ascii_control(url):
        raise MigrationError("POSTGRES_URL contains invalid control characters")
    stripped = url.strip()
    if not stripped:
        raise MigrationError("POSTGRES_URL must be a non-empty string")
    try:
        parsed = urlsplit(stripped)
        port = parsed.port
    except ValueError:
        raise MigrationError("Malformed POSTGRES_URL") from None
    if parsed.fragment or "#" in stripped:
        raise MigrationError("POSTGRES_URL must not include a fragment")
    _, _, rest = stripped.partition("://")
    authority = rest.split("/", 1)[0]
    hostport = authority.rsplit("@", 1)[-1]
    if hostport.endswith(":"):
        raise MigrationError("POSTGRES_URL port must be in 1..65535")
    if port is not None and not (1 <= port <= 65535):
        raise MigrationError("POSTGRES_URL port must be in 1..65535")
    if parsed.scheme not in ("postgres", "postgresql"):
        raise MigrationError("POSTGRES_URL must use postgres:// or postgresql://")
    database = unquote(parsed.path.lstrip("/"))
    if not parsed.username or not parsed.hostname or not database:
        raise MigrationError("POSTGRES_URL must include user, host, and database")
    decoded_user = unquote(parsed.username)
    decoded_pw = unquote(parsed.password) if parsed.password is not None else None
    if (
        _has_ascii_control(decoded_user)
        or (decoded_pw is not None and _has_ascii_control(decoded_pw))
        or _has_ascii_control(parsed.hostname)
        or _has_ascii_control(unquote(parsed.hostname))
        or _has_ascii_control(database)
    ):
        raise MigrationError("POSTGRES_URL contains invalid control characters")
    result: dict = {
        "user": decoded_user,
        "password": unquote(parsed.password) if parsed.password is not None else None,
        "host": parsed.hostname,
        "database": database,
    }
    if port is not None:
        result["port"] = port

    params = parse_qs(parsed.query, keep_blank_values=True)
    for key, vals in params.items():
        if _has_ascii_control(key) or any(_has_ascii_control(v) for v in vals):
            raise MigrationError("POSTGRES_URL query parameter contains invalid control characters")
    if set(params.keys()) - _ALLOWED_QUERY_KEYS:
        raise MigrationError("Unsupported POSTGRES_URL query parameter")

    has_cert_params = any(k in params for k in ("sslrootcert", "sslcert", "sslkey"))
    if "sslmode" in params:
        sslmode = _single_query_param(params, "sslmode").lower()
        if sslmode not in _SUPPORTED_SSLMODES:
            raise MigrationError("Unsupported POSTGRES_URL sslmode")
        if sslmode in ("disable", "allow", "prefer", "require"):
            if has_cert_params:
                raise MigrationError(
                    "SSL certificate parameters require sslmode verify-ca or verify-full"
                )
            result["ssl"] = sslmode
        else:
            rootcert = (
                _single_query_param(params, "sslrootcert")
                if "sslrootcert" in params
                else None
            )
            certfile = (
                _single_query_param(params, "sslcert") if "sslcert" in params else None
            )
            keyfile = (
                _single_query_param(params, "sslkey") if "sslkey" in params else None
            )
            if bool(certfile) != bool(keyfile):
                raise MigrationError("sslcert and sslkey must both be provided together")
            try:
                ctx = ssl.create_default_context(cafile=rootcert)
                ctx.check_hostname = sslmode == "verify-full"
                if certfile and keyfile:
                    ctx.load_cert_chain(certfile=certfile, keyfile=keyfile)
            except (OSError, ssl.SSLError, ValueError):
                raise MigrationError("Invalid POSTGRES_URL SSL configuration") from None
            result["ssl"] = ctx
    elif has_cert_params:
        raise MigrationError("SSL certificate parameters require explicit sslmode")

    server_settings: dict[str, str] = {}
    if "application_name" in params:
        server_settings["application_name"] = _single_query_param(
            params, "application_name"
        )
    if "options" in params:
        server_settings["options"] = _single_query_param(params, "options")
    if server_settings:
        result["server_settings"] = server_settings

    if "connect_timeout" in params:
        raw_timeout = _single_query_param(params, "connect_timeout")
        try:
            timeout_val = float(raw_timeout)
        except ValueError:
            raise MigrationError("POSTGRES_URL connect_timeout must be numeric") from None
        if not math.isfinite(timeout_val) or timeout_val <= 0:
            raise MigrationError("POSTGRES_URL connect_timeout must be finite and positive")
        result["timeout"] = timeout_val

    return result


async def _registry_exists(conn) -> bool:
    return (
        await conn.fetchval(
            "SELECT to_regclass('flow_monitoring.schema_migrations')"
        )
        is not None
    )


async def apply_migration(conn, migration_id: str) -> str:
    up_sql = _read_sql(migration_id, "up")
    digest = migration_checksum(migration_id)
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock($1)", MIGRATIONS_LOCK_ID)
        await conn.execute(MIGRATIONS_SCHEMA_DDL)
        await conn.execute(MIGRATIONS_REGISTRY_DDL)
        row = await conn.fetchrow(
            "SELECT checksum "
            "FROM flow_monitoring.schema_migrations "
            "WHERE migration_id = $1",
            migration_id,
        )
        if row is not None:
            if row["checksum"] == digest:
                return "already-applied"
            raise MigrationError(
                f"checksum drift for {migration_id!r}: the applied migration does "
                "not match the tracked file — write a NEW migration, never edit an "
                "applied one"
            )
        await conn.execute(up_sql)
        await conn.execute(
            "INSERT INTO flow_monitoring.schema_migrations "
            "(migration_id, checksum) VALUES ($1, $2)",
            migration_id,
            digest,
        )
        return "applied"


async def apply_all_migrations(conn) -> list[tuple[str, str]]:
    """Apply every not-yet-applied migration pair, in lexical order, under the
    SAME per-migration advisory-lock + checksum rules as `apply_migration`.

    Idempotent: an already-applied pair returns "already-applied" and runs no
    DDL. A checksum drift raises (never edit an applied pair) BEFORE any later
    pair is touched, so start.sh aborts rather than boot a half-migrated schema.
    """
    results: list[tuple[str, str]] = []
    for migration_id in discover_migration_ids():
        results.append((migration_id, await apply_migration(conn, migration_id)))
    return results


async def rollback_migration(conn, migration_id: str) -> str:
    down_sql = _read_sql(migration_id, "down")
    digest = migration_checksum(migration_id)
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock($1)", MIGRATIONS_LOCK_ID)
        if not await _registry_exists(conn):
            raise MigrationError(
                f"{migration_id!r} is not applied — nothing to roll back"
            )
        row = await conn.fetchrow(
            "SELECT checksum "
            "FROM flow_monitoring.schema_migrations "
            "WHERE migration_id = $1",
            migration_id,
        )
        if row is None:
            raise MigrationError(
                f"{migration_id!r} is not applied — nothing to roll back"
            )
        if row["checksum"] != digest:
            raise MigrationError(
                f"checksum drift for {migration_id!r}: rollback SQL no longer "
                "matches the applied migration — restore the tracked pair before "
                "rolling back"
            )
        await conn.execute(down_sql)
        await conn.execute(
            "DELETE FROM flow_monitoring.schema_migrations WHERE migration_id = $1",
            migration_id,
        )
        return "rolled-back"


async def migration_status(conn) -> list[dict]:
    if not await _registry_exists(conn):
        return []
    rows = await conn.fetch(
        "SELECT migration_id, checksum, applied_at "
        "FROM flow_monitoring.schema_migrations "
        "ORDER BY applied_at"
    )
    return [dict(row) for row in rows]


async def _main(argv: list[str]) -> int:
    import asyncpg
    from dotenv import load_dotenv

    if len(argv) < 1 or argv[0] not in CLI_VERBS:
        print(__doc__)
        return 2
    load_dotenv(MIGRATIONS_DIR.parent / ".env")
    url = os.environ.get("POSTGRES_URL")
    if not url:
        print(
            "POSTGRES_URL is not set — refusing to guess a database",
            file=sys.stderr,
        )
        return 2
    conn = await asyncpg.connect(**postgres_connection_kwargs(url))
    try:
        if argv[0] == "status":
            for entry in await migration_status(conn):
                print(
                    f"{entry['migration_id']}  {entry['applied_at']}  "
                    f"{entry['checksum'][:12]}"
                )
            return 0
        if argv[0] == "apply-all":
            for migration_id, outcome in await apply_all_migrations(conn):
                print(f"{migration_id}  {outcome}")
            return 0
        if len(argv) != 2:
            print(f"{argv[0]} needs exactly one migration id", file=sys.stderr)
            return 2
        action = apply_migration if argv[0] == "apply" else rollback_migration
        print(await action(conn, argv[1]))
        return 0
    finally:
        await conn.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main(sys.argv[1:])))
