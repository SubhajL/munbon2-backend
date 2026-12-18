"""
DatabaseManager.connect_all ordering/failure contract and INFLUXDB_ENABLED
default-off gating:
- Default INFLUXDB_ENABLED=false skips InfluxDB connect/ping and connects
  Timescale, Postgres, and Redis cleanly without requiring INFLUXDB_* env vars.
- When INFLUXDB_ENABLED=true, InfluxDB connects and pings first; a failed ping
  aborts the sequence (no later store is touched) with the specific ping error.
Stub-based; no real connections.
"""
import pytest

from config.settings import Settings
from db.connections import DatabaseManager


class _Stub:
    def __init__(self):
        self.connected = False
        self.disconnected = False

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.disconnected = True

    async def ping(self):
        return True


class _StubFailPing(_Stub):
    async def ping(self):
        return False


@pytest.mark.asyncio
async def test_default_disabled_influx_skips_connect_and_connects_other_stores():
    dbm = DatabaseManager(influxdb_enabled=False)
    dbm.influxdb = _StubFailPing()
    dbm.timescale, dbm.postgres, dbm.redis = _Stub(), _Stub(), _Stub()

    await dbm.connect_all()

    assert not dbm.influxdb.connected
    assert dbm.timescale.connected
    assert dbm.postgres.connected
    assert dbm.redis.connected

    health = await dbm.check_health()
    assert "influxdb" not in health
    assert health == {"timescale": True, "postgres": True, "redis": True}

    await dbm.disconnect_all()
    assert not dbm.influxdb.disconnected
    assert dbm.timescale.disconnected
    assert dbm.postgres.disconnected
    assert dbm.redis.disconnected


@pytest.mark.asyncio
async def test_connect_all_connects_every_store_on_successful_ping_when_enabled():
    dbm = DatabaseManager(influxdb_enabled=True)
    dbm.influxdb, dbm.timescale = _Stub(), _Stub()
    dbm.postgres, dbm.redis = _Stub(), _Stub()

    await dbm.connect_all()

    assert dbm.influxdb.connected
    assert dbm.timescale.connected
    assert dbm.postgres.connected
    assert dbm.redis.connected

    health = await dbm.check_health()
    assert health["influxdb"] is True


@pytest.mark.asyncio
async def test_influx_ping_failure_aborts_before_other_stores_when_enabled():
    dbm = DatabaseManager(influxdb_enabled=True)
    dbm.influxdb = _StubFailPing()
    dbm.timescale, dbm.postgres, dbm.redis = _Stub(), _Stub(), _Stub()

    with pytest.raises(Exception, match="InfluxDB ping failed"):
        await dbm.connect_all()

    # Fail-fast: nothing after the failed ping may have been connected.
    assert not dbm.timescale.connected
    assert not dbm.postgres.connected
    assert not dbm.redis.connected


def test_settings_influxdb_is_optional_by_default_and_required_when_enabled(
    monkeypatch,
):
    monkeypatch.setenv(
        "TIMESCALE_URL",
        "postgresql://postgres:test-password@localhost:5432/sensor_data",
    )
    monkeypatch.setenv(
        "POSTGRES_URL",
        "postgresql://postgres:test-password@localhost:5432/postgres",
    )
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/3")
    for key in (
        "INFLUXDB_ENABLED",
        "INFLUXDB_URL",
        "INFLUXDB_TOKEN",
        "INFLUXDB_ORG",
        "INFLUXDB_BUCKET",
    ):
        monkeypatch.delenv(key, raising=False)

    disabled = Settings()
    assert disabled.influxdb_enabled is False
    assert disabled.influxdb_token is None

    monkeypatch.setenv("INFLUXDB_ENABLED", "true")
    with pytest.raises(ValueError, match="INFLUXDB_URL"):
        Settings()

    monkeypatch.setenv("INFLUXDB_URL", "http://localhost:8086")
    monkeypatch.setenv("INFLUXDB_TOKEN", "__REDACTED__")
    monkeypatch.setenv("INFLUXDB_ORG", "munbon")
    monkeypatch.setenv("INFLUXDB_BUCKET", "flow_monitoring")
    enabled = Settings()
    expected_auth = "__REDACTED__"
    actual_auth = enabled.influxdb_token
    assert enabled.influxdb_enabled is True
    assert actual_auth == expected_auth
