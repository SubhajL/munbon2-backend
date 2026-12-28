import contextlib
from src.config.settings import Settings


def test_env_mapping_uppercase_keys_resolved(monkeypatch):
    with contextlib.ExitStack() as stack:
        stack.enter_context(monkeypatch.context())
        monkeypatch.setenv("TIMESCALE_URL", "postgresql://u:p@localhost:5432/sensor_data")
        monkeypatch.setenv("POSTGRES_URL", "postgresql://u:p@localhost:5432/postgres")
        monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/3")

        s = Settings()
        assert s.timescale_url.endswith("/sensor_data")
        assert s.postgres_url.endswith("/postgres")
        assert s.redis_url.startswith("redis://")
