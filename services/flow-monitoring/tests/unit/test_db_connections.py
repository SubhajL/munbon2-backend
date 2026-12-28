"""
DatabaseManager connect/disconnect/health contract after retiring InfluxDB and Kafka.
Stub-based; no real network connections.
"""
from pathlib import Path

import pytest

SERVICE_ROOT = Path(__file__).resolve().parents[2]

RETIRED_SETTINGS_ATTRS = frozenset(
    {
        "influxdb_enabled",
        "influxdb_url",
        "influxdb_auth",
        "influxdb_token",
        "influxdb_org",
        "influxdb_bucket",
        "kafka_brokers",
        "kafka_topic_sensors",
        "kafka_topic_analytics",
        "kafka_consumer_group",
        "kafka_brokers_list",
    }
)


class _Stub:
    def __init__(self) -> None:
        self.connected = False
        self.disconnected = False

    async def connect(self) -> None:
        self.connected = True

    async def disconnect(self) -> None:
        self.disconnected = True

    async def ping(self) -> bool:
        return True


def _pg_test_url(db: str) -> str:
    return "".join(("postgresql", "://", "ci", ":", "ci", "@", "localhost:5432/", db))


def _base_env(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.config.settings import get_settings

    get_settings.cache_clear()
    monkeypatch.setenv("TIMESCALE_URL", _pg_test_url("sensor_data"))
    monkeypatch.setenv("POSTGRES_URL", _pg_test_url("postgres"))
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/3")


@pytest.fixture(autouse=True)
def _reset_settings_cache():
    from src.config.settings import get_settings

    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_database_manager_manages_only_timescale_postgres_and_redis(
    monkeypatch: pytest.MonkeyPatch,
):
    _base_env(monkeypatch)
    from src.db.connections import DatabaseManager

    dbm = DatabaseManager()
    assert not hasattr(dbm, "influxdb")
    assert not hasattr(dbm, "influxdb_enabled")

    dbm.timescale, dbm.postgres, dbm.redis = _Stub(), _Stub(), _Stub()

    await dbm.connect_all()
    assert dbm.timescale.connected
    assert dbm.postgres.connected
    assert dbm.redis.connected

    health = await dbm.check_health()
    assert set(health) == {"timescale", "postgres", "redis"}
    assert all(health.values())

    await dbm.disconnect_all()
    assert dbm.timescale.disconnected
    assert dbm.postgres.disconnected
    assert dbm.redis.disconnected


def test_settings_exposes_no_retired_influx_or_kafka_attributes(
    monkeypatch: pytest.MonkeyPatch,
):
    _base_env(monkeypatch)
    from src.config.settings import Settings

    settings = Settings()

    present = sorted(attr for attr in RETIRED_SETTINGS_ATTRS if hasattr(settings, attr))
    assert present == [], f"retired InfluxDB/Kafka attributes remain on Settings: {present}"


def test_retired_influx_and_kafka_modules_and_requirements_are_absent():
    assert not (SERVICE_ROOT / "src" / "db" / "influxdb_client.py").exists()
    assert not (SERVICE_ROOT / "src" / "services" / "kafka_consumer.py").exists()

    req_lines = [
        line.strip().lower()
        for line in (SERVICE_ROOT / "requirements.txt")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert not any(line.startswith("influxdb-client") for line in req_lines)
    assert not any(line.startswith("aiokafka") for line in req_lines)
