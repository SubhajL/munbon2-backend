import importlib

import pytest
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient
from pydantic import ValidationError

from src.core.config import Settings
from tests.unit.test_config import _seed_required_env


def _seed_base_env(monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_required_env(monkeypatch)
    monkeypatch.setenv(
        "POSTGRES_URL", "postgresql://postgres:postgres@localhost:5432/postgres"
    )
    monkeypatch.delenv("CORS_ORIGINS", raising=False)
    monkeypatch.delenv("ALLOWED_ORIGINS", raising=False)


def test_cors_origins_parses_pm2_csv_string(monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_base_env(monkeypatch)
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:3000, http://localhost:3001")

    s = Settings(_env_file=None)
    assert s.cors_origins == ["http://localhost:3000", "http://localhost:3001"]
    assert s.allowed_origins == s.cors_origins


def test_cors_origins_parses_json_list_string(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_env(monkeypatch)
    monkeypatch.setenv("CORS_ORIGINS", '["https://a.example", "https://b.example"]')

    s = Settings(_env_file=None)
    assert s.cors_origins == ["https://a.example", "https://b.example"]


def test_allowed_origins_alias_fallback_and_precedence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_env(monkeypatch)
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://legacy.example")

    s_legacy = Settings(_env_file=None)
    assert s_legacy.cors_origins == ["https://legacy.example"]
    assert s_legacy.allowed_origins == ["https://legacy.example"]

    monkeypatch.setenv("CORS_ORIGINS", "https://canonical.example")
    s_both = Settings(_env_file=None)
    assert s_both.cors_origins == ["https://canonical.example"]


def test_cors_origins_defaults_to_empty_list_when_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_env(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "production")

    s = Settings(_env_file=None)
    assert s.cors_origins == []
    assert s.allowed_origins == []


@pytest.mark.parametrize("env_name", ["CORS_ORIGINS", "ALLOWED_ORIGINS"])
@pytest.mark.parametrize("environment", ["development", "production"])
@pytest.mark.parametrize(
    "raw_value",
    ["*", "https://a.example, *", '["*"]', '["https://a.example", "*"]'],
)
def test_cors_origins_rejects_wildcard_unconditionally(
    monkeypatch: pytest.MonkeyPatch,
    env_name: str,
    environment: str,
    raw_value: str,
) -> None:
    _seed_base_env(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", environment)
    monkeypatch.setenv(env_name, raw_value)

    with pytest.raises(ValidationError, match="cors_origins|Wildcard|\\*"):
        Settings(_env_file=None)


def test_cors_origins_kwargs_precedence_and_allowed_origins_kwarg(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    _seed_base_env(monkeypatch)
    dotenv_file = tmp_path / ".env"
    dotenv_file.write_text("CORS_ORIGINS=https://dotenv.example\n", encoding="utf-8")
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    (secrets_dir / "CORS_ORIGINS").write_text(
        "https://secret.example\n", encoding="utf-8"
    )
    monkeypatch.delenv("ALLOWED_ORIGINS", raising=False)
    s_file_only = Settings(_env_file=None, _secrets_dir=str(secrets_dir))
    assert s_file_only.cors_origins == ["https://secret.example"]

    s_dotenv_vs_file = Settings(
        _env_file=str(dotenv_file), _secrets_dir=str(secrets_dir)
    )
    assert s_dotenv_vs_file.cors_origins == ["https://dotenv.example"]

    monkeypatch.setenv("ALLOWED_ORIGINS", "https://os-allowed.example")
    s_env_vs_file = Settings(_env_file=None, _secrets_dir=str(secrets_dir))
    # With OS ALLOWED_ORIGINS set, Env still beats FileSecret
    assert s_env_vs_file.cors_origins == ["https://os-allowed.example"]

    monkeypatch.setenv("ALLOWED_ORIGINS", "https://os-allowed.example")
    s_env = Settings(_env_file=str(dotenv_file))
    assert s_env.cors_origins == ["https://os-allowed.example"]

    s_kw = Settings(
        _env_file=str(dotenv_file),
        _secrets_dir=str(secrets_dir),
        cors_origins=["https://kw.example"],
    )
    assert s_kw.cors_origins == ["https://kw.example"]

    s_legacy_kw = Settings(
        _env_file=str(dotenv_file),
        _secrets_dir=str(secrets_dir),
        allowed_origins="https://legacy-kw.example",
    )
    assert s_legacy_kw.cors_origins == ["https://legacy-kw.example"]
    assert s_legacy_kw.allowed_origins == ["https://legacy-kw.example"]

    with pytest.raises(ValidationError, match="cors_origins|Wildcard|\\*"):
        Settings(_env_file=None, allowed_origins=["*"])


@pytest.mark.parametrize("raw_value", ["", "   "])
def test_cors_origins_empty_or_whitespace_returns_empty_list(
    monkeypatch: pytest.MonkeyPatch, raw_value: str
) -> None:
    _seed_base_env(monkeypatch)
    monkeypatch.setenv("CORS_ORIGINS", raw_value)
    assert Settings(_env_file=None).cors_origins == []


@pytest.mark.parametrize(
    "raw_value", ["[invalid", '{"a": 1}', "null", '["null"]', "https://a.example, null"]
)
def test_cors_origins_rejects_malformed_json_and_null_origin(
    monkeypatch: pytest.MonkeyPatch, raw_value: str
) -> None:
    _seed_base_env(monkeypatch)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, cors_origins=raw_value)
    if raw_value != "null":
        monkeypatch.setenv("CORS_ORIGINS", raw_value)
        with pytest.raises(ValidationError):
            Settings(_env_file=None)
    else:
        monkeypatch.setenv("CORS_ORIGINS", "null")
        assert Settings(_env_file=None).cors_origins == []


def test_main_cors_middleware_uses_settings_cors_origins_not_wildcard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_env(monkeypatch)
    main_module = importlib.import_module("src.main")

    cors_middlewares = [
        m for m in main_module.app.user_middleware if m.cls is CORSMiddleware
    ]
    assert len(cors_middlewares) == 1
    middleware_opts = (
        getattr(cors_middlewares[0], "kwargs", None) or cors_middlewares[0].options
    )
    allow_origins = middleware_opts.get("allow_origins")
    assert allow_origins == main_module.settings.cors_origins
    assert "*" not in allow_origins
    assert middleware_opts.get("allow_credentials") is True

    client = TestClient(main_module.app)
    resp = client.options(
        "/health",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert "access-control-allow-origin" not in {k.lower() for k in resp.headers.keys()}

    import os
    import subprocess
    import sys
    from pathlib import Path

    service_root = Path(__file__).resolve().parents[2]
    env = dict(os.environ)
    env["CORS_ORIGINS"] = "https://allowed.example"
    env["PYTHONPATH"] = str(service_root / "src")
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import main; from fastapi.testclient import TestClient; "
                "c = TestClient(main.app); "
                "ok = c.options('/health', headers={'Origin': 'https://allowed.example', 'Access-Control-Request-Method': 'GET'}); "
                "bad = c.options('/health', headers={'Origin': 'https://evil.example', 'Access-Control-Request-Method': 'GET'}); "
                "assert ok.headers.get('access-control-allow-origin') == 'https://allowed.example'; "
                "assert ok.headers.get('access-control-allow-credentials') == 'true'; "
                "assert 'access-control-allow-origin' not in {k.lower() for k in bad.headers.keys()}"
            ),
        ],
        cwd=str(service_root),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert probe.returncode == 0, probe.stderr or probe.stdout
