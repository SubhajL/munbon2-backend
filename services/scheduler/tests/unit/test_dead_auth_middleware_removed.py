import importlib.util
from pathlib import Path


SERVICE_ROOT = Path(__file__).resolve().parents[2]


def test_dead_fail_open_auth_middleware_is_removed() -> None:
    assert importlib.util.find_spec("src.api.middleware.auth") is None
    assert importlib.util.find_spec("api") is None
    assert not (SERVICE_ROOT / "src" / "api" / "middleware" / "auth.py").exists()
