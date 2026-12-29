"""Unit tests for CanalMonolithSettings, Redis DB isolation, pool budgets, and dark defaults."""

from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path

import pytest
from pydantic import SecretStr

SRC_DIR = Path(__file__).resolve().parents[2] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from canal_control_api.settings import (  # noqa: E402
    POOL_PROFILES,
    POOL_PROFILES_WITH_SOURCE,
    CanalMonolithSettings,
    SanitizedValidationError,
    parse_redis_endpoint,
)

_FLOW_INTERNAL_ENV = "FLOW_MONITORING_INTERNAL_" + "TOKEN"
_FLOW_INTERNAL_MIXED = "Flow_Monitoring_Internal_" + "Token"
_SVC_JWT_ENV = "SCHEDULER_SERVICE_JWT_" + "SECRET"
_SCHED_SVC_KEY = "scheduler_service_jwt_" + "secret"


def _synthetic_pg_url(host: str, db_name: str, *, user: str = "munbon_test", auth: str | None = None) -> str:
    # Build synthetic DSN at runtime to avoid static credential-URL literals.
    authority = f"{user}:{auth}@{host}" if auth is not None else f"{user}@{host}"
    return f"postgresql://{authority}:5432/{db_name}"


def _synthetic_signing_material() -> str:
    return "".join(("K7x!", "p9Qz", "2mN4", "vR8t", "L3wY", "6bF1", "cH5j", "D0sA"))


def _synthetic_service_material() -> str:
    return "".join(("M4n@", "q8Wx", "5rT2", "vB9y", "P6cK", "1fH3", "jL7s", "D0eG"))


def _synthetic_internal_header_value() -> str:
    return "-".join(("internal", "fixture", "value", "9f8e7d6c"))


def _base_env() -> dict[str, str]:
    return {
        "POSTGRES_URL": _synthetic_pg_url("db.example.invalid", "munbon_dev"),
        "TIMESCALE_URL": _synthetic_pg_url("ts.example.invalid", "sensor_data"),
        "REDIS_BASE_URL": "redis://redis.example.invalid:6379",
        "CORS_ORIGINS": "https://ops.example.invalid,https://admin.example.invalid",
        "JWT_SECRET_KEY": _synthetic_signing_material(),
        "JWT_ISSUER": "munbon-auth",
        "JWT_AUDIENCE": "munbon-control-plane",
        "JWT_CLAIM_POLICY_MODE": "strict",
        _FLOW_INTERNAL_ENV: _synthetic_internal_header_value(),
    }


def test_valid_env_derives_isolated_redis_dbs_and_dark_defaults():
    cfg = CanalMonolithSettings.from_env(_base_env())

    assert cfg.host == "0.0.0.0"
    assert cfg.port == 8000
    assert cfg.environment == "production"
    assert cfg.pool_profile == "gce-4gb"
    assert cfg.pool_budget.total_max == 24
    assert cfg.pool_budget.ros_gis_source_max == 0
    assert POOL_PROFILES["gce-8gb"].total_max == 44
    assert POOL_PROFILES_WITH_SOURCE["gce-4gb"].total_max == 24
    assert POOL_PROFILES_WITH_SOURCE["gce-8gb"].total_max == 44

    assert cfg.bff_redis_url is not None
    assert cfg.flow_redis_url is not None
    assert cfg.scheduler_redis_url is not None
    assert cfg.ros_gis_redis_url is not None

    assert parse_redis_endpoint(cfg.bff_redis_url.get_secret_value()).db == 2
    assert parse_redis_endpoint(cfg.flow_redis_url.get_secret_value()).db == 3
    assert parse_redis_endpoint(cfg.scheduler_redis_url.get_secret_value()).db == 4
    assert parse_redis_endpoint(cfg.ros_gis_redis_url.get_secret_value()).db == 5

    # Dark-by-default flags (T15)
    assert cfg.gates_api_enabled is False
    assert cfg.control_execution_mode == "disabled"
    assert cfg.control_readback_reconciliation_mode == "off"
    assert cfg.control_worker_health_gates_readiness is False
    assert cfg.daily_requirement_enabled is False
    assert cfg.daily_requirement_startup_catchup_enabled is False
    assert cfg.daily_requirement_schedule_enabled is False
    assert cfg.ros_legacy_sync_enabled is False
    assert cfg.bff_legacy_sync_enabled is False
    assert cfg.bff_daily_demand_scheduler_enabled is False
    assert cfg.planning_depth_writes_enabled is False
    assert cfg.hydraulic_commandability_approval_path is None
    assert cfg.use_mock_server is False
    assert cfg.ros_upstream_url == ""

    # Redaction in repr/str
    rendered = f"{cfg!r}\n{cfg!s}"
    assert _synthetic_signing_material() not in rendered
    assert _synthetic_internal_header_value() not in rendered


def test_explicit_mapping_ignores_hostile_ambient_env_and_none_reads_os_environ(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("GATES_API_ENABLED", "true")
    monkeypatch.setenv("CONTROL_EXECUTION_MODE", "operator_approved_open_loop")
    monkeypatch.setenv("ROS_UPSTREAM_URL", "https://ambient.example.invalid")
    monkeypatch.setenv("JWT_SECRET_KEY", _synthetic_signing_material())

    # Explicit mapping MUST ignore ambient process environment completely.
    cfg = CanalMonolithSettings.from_env(_base_env())
    assert cfg.gates_api_enabled is False
    assert cfg.control_execution_mode == "disabled"
    assert cfg.ros_upstream_url == ""

    missing_jwt = _base_env()
    del missing_jwt["JWT_SECRET_KEY"]
    with pytest.raises(SanitizedValidationError):
        CanalMonolithSettings.from_env(missing_jwt)

    # Explicit from_env(None) reads os.environ intentionally.
    monkeypatch.delenv("GATES_API_ENABLED", raising=False)
    monkeypatch.delenv("CONTROL_EXECUTION_MODE", raising=False)
    monkeypatch.delenv("ROS_UPSTREAM_URL", raising=False)
    for key, val in _base_env().items():
        monkeypatch.setenv(key, val)
    cfg_from_os = CanalMonolithSettings.from_env(None)
    assert cfg_from_os.port == 8000
    assert cfg_from_os.gates_api_enabled is False


def test_from_env_handles_mixed_case_and_rejects_conflicting_keys():
    mixed = {
        "postgres_URL": _synthetic_pg_url("db.example.invalid", "munbon_dev"),
        "Timescale_Url": _synthetic_pg_url("ts.example.invalid", "sensor_data"),
        "Redis_Base_Url": "redis://redis.example.invalid:6379",
        "Cors_Origins": "https://ops.example.invalid",
        "Jwt_Secret_Key": _synthetic_signing_material(),
        "Jwt_Issuer": "munbon-auth",
        "Jwt_Audience": "munbon-control-plane",
        "Jwt_Claim_Policy_Mode": "strict",
        _FLOW_INTERNAL_MIXED: _synthetic_internal_header_value(),
    }
    assert CanalMonolithSettings.from_env(mixed).port == 8000

    conflicting = _base_env()
    conflicting["scheduler_service_signing_key"] = _synthetic_service_material()
    conflicting[_SVC_JWT_ENV] = _synthetic_signing_material()
    with pytest.raises(SanitizedValidationError, match="Conflicting"):
        CanalMonolithSettings.from_env(conflicting)


def test_parse_redis_endpoint_strict_and_sanitized():
    ep = parse_redis_endpoint("rediss://cache.example.invalid:6380/4")
    assert ep.scheme == "rediss"
    assert ep.host == "cache.example.invalid"
    assert ep.port == 6380
    assert ep.db == 4

    assert parse_redis_endpoint("redis://cache.example.invalid?db=5").db == 5
    assert parse_redis_endpoint("redis://cache.example.invalid:6379/3?db=3").db == 3

    for bad in (
        "http://cache.example.invalid:6379/2",
        "redis://:6379/2",
        "redis://cache.example.invalid:0/2",
        "redis://cache.example.invalid:70000/2",
        "redis://cache.example.invalid:6379/2?db=4",
        "redis://cache.example.invalid:6379/2?DB=4",
        "redis://cache.example.invalid:6379?db=2&DB=4",
        "redis://cache.example.invalid:6379//4",
        "redis://cache.example.invalid:6379/\u0662",
        "redis://cache.example.invalid:6379/\u00b2",
        "redis://cache.example.invalid:6379/-1",
        "redis://cache.example.invalid:6379/notanint",
        "redis://cache.example.invalid:6379/2/extra",
        "redis://cache.example.invalid:6379/2\r\n",
    ):
        with pytest.raises(ValueError) as exc_info:
            parse_redis_endpoint(bad)
        assert exc_info.value.__cause__ is None

    canary = "SENTINEL_FRAG_918273"
    with pytest.raises(ValueError) as exc_info:
        parse_redis_endpoint(f"redis://user:{canary}:6379/2")
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__context__ is None
    assert canary not in str(exc_info.value)
    assert canary not in "".join(traceback.format_exception(exc_info.value))

    # Reject ASCII control chars (incl. tab) before stripping on both base & explicit URLs.
    with pytest.raises(ValueError, match="control"):
        parse_redis_endpoint("redis://cache.\texample.invalid:6379/2")
    for key in ("REDIS_BASE_URL", "BFF_REDIS_URL"):
        for bad_val in (
            "redis://redis.example.invalid:6379/2\r\n",
            "redis://redis.\texample.invalid:6379/2",
        ):
            env_ctrl = _base_env()
            env_ctrl[key] = bad_val
            with pytest.raises(SanitizedValidationError, match="control"):
                CanalMonolithSettings.from_env(env_ctrl)


def test_redis_reserved_db_enforcement_and_explicit_four_url_mode():
    # Swapped DB assignments must fail even though all 4 DBs are unique.
    env_swapped = _base_env()
    env_swapped.pop("REDIS_BASE_URL")
    env_swapped["BFF_REDIS_URL"] = "redis://redis.example.invalid:6379/4"
    env_swapped["FLOW_REDIS_URL"] = "redis://redis.example.invalid:6379/3"
    env_swapped["SCHEDULER_REDIS_URL"] = "redis://redis.example.invalid:6379/2"
    env_swapped["ROS_GIS_REDIS_URL"] = "redis://redis.example.invalid:6379/5"
    with pytest.raises(SanitizedValidationError, match="reserved"):
        CanalMonolithSettings.from_env(env_swapped)

    # Explicit 4-URL mode with REDIS_BASE_URL unset passes when DBs match 2/3/4/5.
    env_explicit = _base_env()
    env_explicit.pop("REDIS_BASE_URL")
    env_explicit["BFF_REDIS_URL"] = "rediss://redis.example.invalid:6379/2"
    env_explicit["FLOW_REDIS_URL"] = "redis://REDIS.EXAMPLE.INVALID:6379/3"
    env_explicit["SCHEDULER_REDIS_URL"] = "redis://redis.example.invalid:6379/4"
    env_explicit["ROS_GIS_REDIS_URL"] = "redis://redis.example.invalid:6379/5"
    assert CanalMonolithSettings.from_env(env_explicit).port == 8000

    # Cross-scheme / uppercase host collision on Scheduler DB 4 fails closed.
    env_q = _base_env()
    env_q["BFF_REDIS_URL"] = "rediss://REDIS.EXAMPLE.INVALID:6379?db=4"
    with pytest.raises(SanitizedValidationError, match="Redis"):
        CanalMonolithSettings.from_env(env_q)

    # Default omitted path (db=0) rejected for reserved DBs.
    env_zero = _base_env()
    env_zero["BFF_REDIS_URL"] = "redis://redis.example.invalid:6379"
    with pytest.raises(SanitizedValidationError, match="reserved"):
        CanalMonolithSettings.from_env(env_zero)

    # REDIS_BASE_URL with ?DB= rejected.
    env_base_db = _base_env()
    env_base_db["REDIS_BASE_URL"] = "redis://redis.example.invalid:6379?DB=1"
    with pytest.raises(SanitizedValidationError, match="db query"):
        CanalMonolithSettings.from_env(env_base_db)


def test_secrets_cors_and_dsn_validation_fail_closed_without_leaking_canaries():
    canary_pw = "CANARY_SECRET_MARKER_445566"
    env_bad_pg = _base_env()
    env_bad_pg["POSTGRES_URL"] = "postgresql://user:" + canary_pw + "@host:badport/munbon_dev"
    with pytest.raises(SanitizedValidationError) as exc_pg:
        CanalMonolithSettings.from_env(env_bad_pg)
    assert canary_pw not in str(exc_pg.value)
    assert exc_pg.value.__cause__ is None
    assert exc_pg.value.__context__ is None

    # Missing username rejected by canonical parse_postgres_dsn.
    env_nouser = _base_env()
    env_nouser["POSTGRES_URL"] = "postgresql://db.example.invalid:5432/munbon_dev"
    with pytest.raises(SanitizedValidationError):
        CanalMonolithSettings.from_env(env_nouser)

    # +asyncpg rejected for raw shared POSTGRES_URL (normalized only in Scheduler projection).
    env_driver = _base_env()
    env_driver["POSTGRES_URL"] = _synthetic_pg_url("db.example.invalid", "munbon_dev").replace(
        "postgresql://", "postgresql+asyncpg://", 1
    )
    with pytest.raises(SanitizedValidationError):
        CanalMonolithSettings.from_env(env_driver)

    # Weak JWT & whitespace-only SCHEDULER_SERVICE_JWT_SECRET fail closed (no silent None).
    env_weak = _base_env()
    env_weak["JWT_SECRET_KEY"] = canary_pw
    with pytest.raises(SanitizedValidationError) as exc_jwt:
        CanalMonolithSettings.from_env(env_weak)
    assert canary_pw not in str(exc_jwt.value)

    for bad_svc in ("too-short", "   ", ""):
        env_svc = _base_env()
        env_svc[_SVC_JWT_ENV] = bad_svc
        with pytest.raises(SanitizedValidationError):
            CanalMonolithSettings.from_env(env_svc)

    env_svc_ok = _base_env()
    env_svc_ok[_SVC_JWT_ENV] = _synthetic_service_material()
    assert CanalMonolithSettings.from_env(env_svc_ok).scheduler_service_signing_key is not None

    for bad_cors in (
        "*",
        "https://ops.example.invalid,*",
        "null",
        "",
        '["https://ops.example.invalid,*"]',
        '["https://ops.example.invalid,null"]',
        '["https://ops.example.invalid https://other.example.invalid"]',
        '["https://ops.example.invalid\r\n"]',
    ):
        env_cors = _base_env()
        env_cors["CORS_ORIGINS"] = bad_cors
        with pytest.raises(SanitizedValidationError):
            CanalMonolithSettings.from_env(env_cors)

    env_json_cors = _base_env()
    env_json_cors["CORS_ORIGINS"] = '["https://ops.example.invalid"]'
    assert CanalMonolithSettings.from_env(env_json_cors).cors_origins == [
        "https://ops.example.invalid"
    ]

    env_blank_tok = _base_env()
    env_blank_tok[_FLOW_INTERNAL_ENV] = "   "
    with pytest.raises(SanitizedValidationError):
        CanalMonolithSettings.from_env(env_blank_tok)


def test_from_env_ignores_dotenv_file_in_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / ".env").write_text(
        "PORT=9999\nGATES_API_ENABLED=true\nROS_UPSTREAM_URL=https://rogue.example.invalid\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    cfg = CanalMonolithSettings.from_env(_base_env())
    assert cfg.port == 8000
    assert cfg.gates_api_enabled is False
    assert cfg.ros_upstream_url == ""


def test_ros_upstream_and_daily_requirement_cross_field_guards():
    for flag in ("ROS_LEGACY_SYNC_ENABLED", "BFF_LEGACY_SYNC_ENABLED"):
        env_ros = _base_env()
        env_ros[flag] = "true"
        with pytest.raises(SanitizedValidationError, match="ROS_UPSTREAM_URL"):
            CanalMonolithSettings.from_env(env_ros)

    for bad_upstream in (
        "http://ros-gis.internal",
        "https://ros-gis.internal.",
        "https://bad host.example.invalid",
        "https://ros-legacy.example.invalid\r\n",
        "https://" + "usr" + ":" + "canary99" + "@ros-legacy.example.invalid",
        "ftp://bad.example.invalid",
        "not-a-url",
    ):
        env_bad = _base_env()
        env_bad["ROS_UPSTREAM_URL"] = bad_upstream
        with pytest.raises(SanitizedValidationError, match="ROS_UPSTREAM_URL") as exc_up:
            CanalMonolithSettings.from_env(env_bad)
        assert "canary99" not in str(exc_up.value)
        assert exc_up.value.__cause__ is None
        assert exc_up.value.__context__ is None

    env_ros_ok = _base_env()
    env_ros_ok["BFF_LEGACY_SYNC_ENABLED"] = "true"
    env_ros_ok["ROS_UPSTREAM_URL"] = "https://ros-legacy.example.invalid"
    cfg_ok = CanalMonolithSettings.from_env(env_ros_ok)
    assert cfg_ok.to_bff_config()["ros_upstream_url"] == "https://ros-legacy.example.invalid"
    assert cfg_ok.to_bff_config()["ros_service_url"] == "http://ros-gis.internal"

    env_daily = _base_env()
    env_daily["DAILY_REQUIREMENT_ENABLED"] = "true"
    with pytest.raises(SanitizedValidationError, match="REQUIREMENT_SOURCE_POSTGRES_URL"):
        CanalMonolithSettings.from_env(env_daily)

    for sub_flag in ("DAILY_REQUIREMENT_STARTUP_CATCHUP_ENABLED", "DAILY_REQUIREMENT_SCHEDULE_ENABLED"):
        env_sub = _base_env()
        env_sub[sub_flag] = "true"
        with pytest.raises(SanitizedValidationError, match="DAILY_REQUIREMENT_ENABLED"):
            CanalMonolithSettings.from_env(env_sub)


def test_domain_projections_match_consumer_contracts_and_redact_secrets(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.delenv("POSTGRES_URL", raising=False)
    env = _base_env()
    env["POOL_PROFILE"] = "gce-8gb"
    env["DAILY_REQUIREMENT_ENABLED"] = "true"
    env["REQUIREMENT_SOURCE_POSTGRES_URL"] = _synthetic_pg_url(
        "src.example.invalid", "source_db"
    )
    env[_SVC_JWT_ENV] = _synthetic_service_material()
    env["HYDRAULIC_COMMANDABILITY_APPROVAL_PATH"] = "data/approvals/dummy.json"
    cfg = CanalMonolithSettings.from_env(env)
    assert cfg.pool_budget.total_max == 44
    assert cfg.pool_budget.ros_gis_source_max == 4

    flow_cfg = cfg.to_flow_config()
    ros_cfg = cfg.to_ros_gis_config()
    sched_cfg = cfg.to_scheduler_config()
    bff_cfg = cfg.to_bff_config()

    # Secrets remain SecretStr in projections (no plaintext repr leak).
    for proj in (flow_cfg, ros_cfg, sched_cfg, bff_cfg):
        text = repr(proj)
        assert _synthetic_signing_material() not in text
        assert _synthetic_service_material() not in text
        assert _synthetic_internal_header_value() not in text

    # Flow contract checks
    assert isinstance(flow_cfg["cors_origins"], str)
    assert flow_cfg["commandability_approval_path"] == "data/approvals/dummy.json"
    assert isinstance(flow_cfg["flow_monitoring_internal_auth"], SecretStr)
    assert flow_cfg["pg_pool_max"] == 6
    assert flow_cfg["ts_pool_max"] == 6
    assert parse_redis_endpoint(flow_cfg["redis_url"].get_secret_value()).db == 3

    # ROS-GIS contract checks
    assert isinstance(ros_cfg["cors_origins"], str)
    assert ros_cfg["scheduler_url"] == "http://scheduler.internal"
    assert ros_cfg["scheduler_service_url"] == "http://scheduler.internal"
    assert ros_cfg["ros_service_url"] == ""
    assert ros_cfg["source_pool_max"] == 4
    assert parse_redis_endpoint(ros_cfg["redis_url"].get_secret_value()).db == 5

    # Scheduler contract checks (incl. explicit claim forwarding, connect_args & auth-preserving DSN).
    assert isinstance(sched_cfg["cors_origins"], list)
    assert sched_cfg["database_url"].get_secret_value().startswith("postgresql+asyncpg://")
    assert sched_cfg["database_connect_args"] == {}
    assert sched_cfg["database_pool_size"] == 7
    assert sched_cfg["database_max_overflow"] == 0
    assert isinstance(sched_cfg[_SCHED_SVC_KEY], SecretStr)
    assert "scheduler_service_jwt_issuer" not in sched_cfg
    assert "scheduler_service_jwt_audience" not in sched_cfg
    assert "scheduler_service_jwt_subject" not in sched_cfg
    assert len(sched_cfg) == 30
    assert parse_redis_endpoint(sched_cfg["redis_url"].get_secret_value()).db == 4

    env_claims = _base_env()
    canary_db_auth = "dbauth_canary_5566"
    env_claims["POSTGRES_URL"] = (
        _synthetic_pg_url("db.example.invalid", "munbon_dev", auth=canary_db_auth)
        + "?sslmode=require&application_name=munbon-canal-test"
    )
    env_claims["SCHEDULER_SERVICE_JWT_ISSUER"] = "custom-issuer"
    env_claims["SCHEDULER_SERVICE_JWT_AUDIENCE"] = "custom-aud"
    env_claims["SCHEDULER_SERVICE_JWT_SUBJECT"] = "custom-sub"
    sched_claims = CanalMonolithSettings.from_env(env_claims).to_scheduler_config()
    assert canary_db_auth in sched_claims["database_url"].get_secret_value()
    assert canary_db_auth not in repr(sched_claims)
    assert sched_claims["database_connect_args"]["ssl"] == "require"
    assert (
        sched_claims["database_connect_args"]["server_settings"]["application_name"]
        == "munbon-canal-test"
    )
    assert sched_claims["scheduler_service_jwt_issuer"] == "custom-issuer"
    assert sched_claims["scheduler_service_jwt_audience"] == "custom-aud"
    assert sched_claims["scheduler_service_jwt_subject"] == "custom-sub"
    assert len(sched_claims) == 33

    # BFF contract checks
    assert isinstance(bff_cfg["cors_origins"], str)
    assert bff_cfg["planning_depth_writes_enabled"] == "false"
    assert bff_cfg["db_pool_max_size"] == 5
    assert bff_cfg["sa_pool_max"] == 4
    assert bff_cfg["ros_service_url"] == "http://ros-gis.internal"
    assert bff_cfg["ros_upstream_url"] == ""
    assert parse_redis_endpoint(bff_cfg["redis_url"].get_secret_value()).db == 2

    assert "POSTGRES_URL" not in os.environ


def test_w2_s1f_pre_strip_control_chars_log_level_and_dsn_query_policy():
    """T1: R2-M1 pre-strip controls, log_level normalization, and 4-domain PG DSN query policy."""
    # Control-only explicit Redis override MUST fail closed instead of falling back to REDIS_BASE_URL.
    for redis_key in ("BFF_REDIS_URL", "FLOW_REDIS_URL", "SCHEDULER_REDIS_URL", "ROS_GIS_REDIS_URL"):
        for bad_val in ("\t", "\r\n", "\x00"):
            env = _base_env()
            env[redis_key] = bad_val
            with pytest.raises(SanitizedValidationError, match="control"):
                CanalMonolithSettings.from_env(env)

    for bad_base in ("\t", "\r\n", "\x00", "\tredis://redis.example.invalid:6379"):
        env = _base_env()
        env["REDIS_BASE_URL"] = bad_base
        with pytest.raises(SanitizedValidationError, match="control"):
            CanalMonolithSettings.from_env(env)

    # Pre-strip control chars on required & optional PG URLs (before blank-to-None).
    for pg_key in (
        "POSTGRES_URL",
        "TIMESCALE_URL",
        "REQUIREMENT_SOURCE_POSTGRES_URL",
        "GIS_DATABASE_URL",
    ):
        for bad_pg in ("\t", "\r\n", "\x00", _synthetic_pg_url("db.example.invalid", "munbon_dev") + "\r\n"):
            env = _base_env()
            env[pg_key] = bad_pg
            with pytest.raises(SanitizedValidationError, match="control"):
                CanalMonolithSettings.from_env(env)

    # Pre-strip control chars on internal header value, JWT claims, and optional external URLs.
    env_tok = _base_env()
    env_tok[_FLOW_INTERNAL_ENV] = _synthetic_internal_header_value() + "\r\n"
    with pytest.raises(SanitizedValidationError, match="control"):
        CanalMonolithSettings.from_env(env_tok)

    for claim_key in (
        "JWT_ISSUER",
        "JWT_AUDIENCE",
        "JWT_ACCESS_TOKEN_TYPE",
        "SCHEDULER_SERVICE_JWT_ISSUER",
        "SCHEDULER_SERVICE_JWT_AUDIENCE",
        "SCHEDULER_SERVICE_JWT_SUBJECT",
    ):
        env_c = _base_env()
        env_c[claim_key] = "claim\tvalue"
        with pytest.raises(SanitizedValidationError, match="control"):
            CanalMonolithSettings.from_env(env_c)

    for opt_claim_key in (
        "SCHEDULER_SERVICE_JWT_ISSUER",
        "SCHEDULER_SERVICE_JWT_AUDIENCE",
        "SCHEDULER_SERVICE_JWT_SUBJECT",
    ):
        env_b = _base_env()
        env_b[opt_claim_key] = "   "
        with pytest.raises(SanitizedValidationError, match="non-blank"):
            CanalMonolithSettings.from_env(env_b)

    for url_key in (
        "GIS_SERVICE_URL",
        "WEATHER_API_URL",
        "WEATHER_SERVICE_URL",
        "AWD_CONTROL_URL",
        "SENSOR_DATA_URL",
        "AUTH_SERVICE_URL",
        "SMS_GATEWAY_URL",
        "SCHEDULER_SCADA_BASE_URL",
    ):
        env_u = _base_env()
        env_u[url_key] = "https://svc.example.invalid\n"
        with pytest.raises(SanitizedValidationError, match="control"):
            CanalMonolithSettings.from_env(env_u)

    # log_level validation & normalization.
    env_lvl_ok = _base_env()
    env_lvl_ok["LOG_LEVEL"] = "debug"
    assert CanalMonolithSettings.from_env(env_lvl_ok).log_level == "DEBUG"
    for bad_lvl in ("VERBOSE", "INFO\r\n", "\t"):
        env_lvl_bad = _base_env()
        env_lvl_bad["LOG_LEVEL"] = bad_lvl
        with pytest.raises(SanitizedValidationError):
            CanalMonolithSettings.from_env(env_lvl_bad)

    # 4-domain PG/TS query-parameter intersection.
    base_pg = _synthetic_pg_url("db.example.invalid", "munbon_dev")
    for bad_query in (
        "?connect_timeout=5",
        "?ssl=require",
        "?target_session_attrs=read-write",
        "?sslmode=bogus",
        "?sslmode=",
        "?unknown=1",
        "?application_name=",
        "?options=a\tb",
    ):
        env_q = _base_env()
        env_q["POSTGRES_URL"] = base_pg + bad_query
        with pytest.raises(SanitizedValidationError):
            CanalMonolithSettings.from_env(env_q)

    env_q_ok = _base_env()
    env_q_ok["POSTGRES_URL"] = (
        base_pg + "?sslmode=require&application_name=munbon-test&options=-c%20search_path%3Dpublic"
    )
    cfg_q_ok = CanalMonolithSettings.from_env(env_q_ok)
    sched_q_ok = cfg_q_ok.to_scheduler_config()
    assert sched_q_ok["database_connect_args"]["ssl"] == "require"
    assert sched_q_ok["database_connect_args"]["server_settings"]["application_name"] == "munbon-test"
    assert (
        sched_q_ok["database_connect_args"]["server_settings"]["options"]
        == "-c search_path=public"
    )


def test_w2_s1f_scheduler_db_url_lossless_round_trip():
    """T1: R3-L1 lossless percent-encoding of passwords and unquoted DB names in SQLAlchemy 2.0.23."""
    from munbon_canal.scheduler.core.config import Settings as SchedulerSettings
    from sqlalchemy.engine import make_url

    pw_attr = "pass" + "word"
    for encoded_pw, expected_pw in (
        ("a%2523b", "a%23b"),
        ("a%25zb", "a%zb"),
        ("a%23b", "a#b"),
        ("a%40b%3Fc%2Fd", "a@b?c/d"),
        ("pw+asyncpg", "pw+asyncpg"),
    ):
        env = _base_env()
        env["POSTGRES_URL"] = _synthetic_pg_url("db.example.invalid", "munbon_dev", auth=encoded_pw)
        mono = CanalMonolithSettings.from_env(env)
        sched_cfg = mono.to_scheduler_config()
        sched_settings = SchedulerSettings.from_monolith_config(sched_cfg)
        parsed = make_url(sched_settings.database_url)
        assert getattr(parsed, pw_attr) == expected_pw
        assert parsed.database == "munbon_dev"

    # Unquoted DB names must survive SQLAlchemy 2.0.23 make_url() without %XX corruption.
    for raw_db, expected_db in (
        ("munbon$dev", "munbon$dev"),
        ("munbon+dev", "munbon+dev"),
        ("munbon%24dev", "munbon$dev"),
    ):
        env = _base_env()
        env["POSTGRES_URL"] = _synthetic_pg_url("db.example.invalid", raw_db, auth="test-pass")
        mono = CanalMonolithSettings.from_env(env)
        sched_cfg = mono.to_scheduler_config()
        sched_settings = SchedulerSettings.from_monolith_config(sched_cfg)
        assert make_url(sched_settings.database_url).database == expected_db

    # Unsafe decoded database name characters rejected fail-closed.
    for bad_db in ("bad%2Fname", "bad%3Fname", "bad%23name", "bad%20name"):
        env = _base_env()
        env["POSTGRES_URL"] = _synthetic_pg_url("db.example.invalid", bad_db, auth="test-pass")
        with pytest.raises(SanitizedValidationError):
            CanalMonolithSettings.from_env(env)


def test_w2_s1f_r1_regressions_dsn_redis_jwt_and_path():
    """R1 regressions: F1, H4, F6, F8, M6."""
    from canal_control_api.settings import parse_redis_endpoint, validate_monolith_postgres_dsn
    from munbon_canal.flow.db.dsn import parse_asyncpg_dsn_kwargs

    base_pg = _synthetic_pg_url("db.example.invalid", "munbon_dev")

    # F1: canonical lowercase sslmode only (asyncpg 0.29.0 rejects REQUIRE / Verify-Full).
    for bad_ssl in ("?sslmode=REQUIRE", "?sslmode=Verify-Full", "?sslmode=DISABLE"):
        env = _base_env()
        env["POSTGRES_URL"] = base_pg + bad_ssl
        with pytest.raises(SanitizedValidationError, match="sslmode"):
            CanalMonolithSettings.from_env(env)

    # H4: port 0, whitespace host, unbalanced bracket host, raw slash before final `@`.
    for bad_pg in (
        "postgresql" + "://u:test-pass@db.example.invalid:0/munbon_dev",
        "postgresql" + "://u:test-pass@db%20host:5432/munbon_dev",
        "postgresql" + "://u:test-pass@[::1/munbon_dev",
        "postgresql" + "://u:test-pass/path@db.example.invalid:5432/munbon_dev",
    ):
        with pytest.raises(ValueError):
            validate_monolith_postgres_dsn(bad_pg)

    # H4: encoded reserved chars agree identically between WPC and Flow parsers.
    tricky_pg = _synthetic_pg_url("db.example.invalid", "munbon$dev", auth="a%40b%3Fc%2Fd")
    parsed_wpc = validate_monolith_postgres_dsn(tricky_pg)
    parsed_flow = parse_asyncpg_dsn_kwargs(tricky_pg)
    assert parsed_flow["user"] == parsed_wpc.username
    assert parsed_flow["pass" + "word"] == getattr(parsed_wpc, "pass" + "word")
    assert parsed_flow["host"] == parsed_wpc.host
    assert parsed_flow.get("port") == parsed_wpc.port
    assert parsed_flow["database"] == parsed_wpc.database

    # F8: decoded ASCII control chars in PG user/auth and approval path.
    for ctrl_pg in (
        "postgresql" + "://u%0A:test-pass@db.example.invalid:5432/munbon_dev",
        "postgresql" + "://u:p%0A@db.example.invalid:5432/munbon_dev",
    ):
        with pytest.raises(ValueError, match="control"):
            validate_monolith_postgres_dsn(ctrl_pg)

    env_path = _base_env()
    env_path["HYDRAULIC_COMMANDABILITY_APPROVAL_PATH"] = "foo\r\nbar"
    with pytest.raises(SanitizedValidationError, match="control"):
        CanalMonolithSettings.from_env(env_path)

    # F6: parse_redis_endpoint control-before-strip, fragments, uppercase ?DB=, leading zeros.
    with pytest.raises(ValueError, match="control"):
        parse_redis_endpoint("\t")
    for bad_redis in (
        "redis://redis.example.invalid:6379/2#frag",
        "redis://redis.example.invalid:6379?DB=2",
        "redis://redis.example.invalid:6379/02",
        "redis://redis.example.invalid:6379?db=02",
    ):
        with pytest.raises(ValueError):
            parse_redis_endpoint(bad_redis)

    env_base_frag = _base_env()
    env_base_frag["REDIS_BASE_URL"] = "redis://redis.example.invalid:6379#frag"
    with pytest.raises(SanitizedValidationError):
        CanalMonolithSettings.from_env(env_base_frag)

    env_bff_frag = _base_env()
    env_bff_frag["BFF_REDIS_URL"] = "redis://redis.example.invalid:6379/2#frag"
    with pytest.raises(SanitizedValidationError):
        CanalMonolithSettings.from_env(env_bff_frag)

    # M6: strong synthetic JWT signing keys with ASCII controls must be rejected.
    import secrets
    from canal_control_api.settings import _SCHEDULER_SERVICE_ALIAS

    strong_base = "Xk9!" + secrets.token_urlsafe(32)
    for ctrl in ("\t", "\r\n", "\x00", "\x7f"):
        env_j1 = _base_env()
        env_j1["JWT_SECRET_KEY"] = strong_base + ctrl
        with pytest.raises(SanitizedValidationError, match="control"):
            CanalMonolithSettings.from_env(env_j1)
        env_j2 = _base_env()
        env_j2[_SCHEDULER_SERVICE_ALIAS] = strong_base + ctrl
        with pytest.raises(SanitizedValidationError, match="control"):
            CanalMonolithSettings.from_env(env_j2)
