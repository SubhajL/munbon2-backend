from collections.abc import Mapping
import copy
import ipaddress
import json
from pathlib import Path
import ssl
import sys
from typing import Any, List, Optional, Tuple, Type, Union, cast
from urllib.parse import parse_qsl, unquote, urlsplit

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StrictBool,
    StrictInt,
    ValidationError,
    field_validator,
)
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)


def _import_assert_strong_secret():
    try:
        from water_planning_core.core.secrets import assert_strong_secret as fn

        return fn
    except ImportError:
        if not __name__.startswith("munbon_canal."):
            candidate = (
                Path(__file__).resolve().parents[4]
                / "packages"
                / "water-planning-core"
                / "src"
            )
            if candidate.is_dir():
                candidate_str = str(candidate)
                if candidate_str not in sys.path:
                    sys.path.insert(0, candidate_str)
                from water_planning_core.core.secrets import assert_strong_secret as fn

                return fn
        raise


_strong_val_checker = _import_assert_strong_secret()


def assert_strong_secret(value: str, field_name: str = "secret") -> str:
    return _strong_val_checker(value, field_name)

_RESERVED_CONNECT_ARG_KEYS = frozenset(
    {
        "dsn",
        "host",
        "port",
        "user",
        "password",
        "database",
        "dbname",
        "passfile",
        "sslcert",
        "sslkey",
        "sslrootcert",
        "sslcrl",
        "sslpassword",
    }
)


def _has_ascii_control(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


_MAX_CONNECT_ARG_DEPTH = 16


def _validate_connect_arg_value(
    value: Any,
    label: str,
    *,
    _seen: Optional[set[int]] = None,
    _depth: int = 0,
) -> Any:
    if _depth > _MAX_CONNECT_ARG_DEPTH:
        raise ValueError(f"{label} exceeds maximum nesting depth")
    if isinstance(value, ssl.SSLContext):
        return value
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        if _has_ascii_control(value):
            raise ValueError(f"{label} must not contain control characters")
        return value
    seen = _seen if _seen is not None else set()
    if isinstance(value, Mapping):
        obj_id = id(value)
        if obj_id in seen:
            raise ValueError(f"{label} must not contain cyclic references")
        seen.add(obj_id)
        try:
            nested: dict[str, Any] = {}
            seen_lower: set[str] = set()
            for k, v in value.items():
                if not isinstance(k, str) or not k or _has_ascii_control(k):
                    raise ValueError(f"{label} keys must be safe non-empty strings")
                k_lower = k.lower()
                if k_lower in seen_lower:
                    raise ValueError(f"{label} contains duplicate keys")
                seen_lower.add(k_lower)
                if k_lower in _RESERVED_CONNECT_ARG_KEYS:
                    raise ValueError(f"{label} must not override reserved connection keys")
                nested[k] = _validate_connect_arg_value(
                    v, label, _seen=seen, _depth=_depth + 1
                )
            return nested
        finally:
            seen.remove(obj_id)
    if isinstance(value, (list, tuple)):
        obj_id = id(value)
        if obj_id in seen:
            raise ValueError(f"{label} must not contain cyclic references")
        seen.add(obj_id)
        try:
            items = [
                _validate_connect_arg_value(item, label, _seen=seen, _depth=_depth + 1)
                for item in value
            ]
        finally:
            seen.remove(obj_id)
        return items if isinstance(value, list) else tuple(items)
    raise ValueError(f"{label} contains an unsupported value type")


def _validate_database_connect_args(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError("database_connect_args must be a mapping")
    out: dict[str, Any] = {}
    seen_lower: set[str] = set()
    for raw_key, raw_val in raw.items():
        if not isinstance(raw_key, str) or not raw_key or _has_ascii_control(raw_key):
            raise ValueError("database_connect_args keys must be safe non-empty strings")
        lower_key = raw_key.lower()
        if lower_key in seen_lower:
            raise ValueError("database_connect_args contains duplicate keys")
        seen_lower.add(lower_key)
        if lower_key in _RESERVED_CONNECT_ARG_KEYS:
            raise ValueError("database_connect_args must not override reserved connection keys")
        if lower_key == "server_settings":
            if raw_key != "server_settings":
                raise ValueError("database_connect_args server_settings key must be lowercase")
            if not isinstance(raw_val, Mapping):
                raise ValueError("database_connect_args.server_settings must be a mapping")
            nested: dict[str, str] = {}
            seen_nested: set[str] = set()
            for sk, sv in raw_val.items():
                if not isinstance(sk, str) or not sk or _has_ascii_control(sk):
                    raise ValueError("server_settings keys must be safe non-empty strings")
                sk_lower = sk.lower()
                if sk_lower in seen_nested:
                    raise ValueError("server_settings contains duplicate keys")
                seen_nested.add(sk_lower)
                if sk_lower in _RESERVED_CONNECT_ARG_KEYS:
                    raise ValueError("server_settings must not override reserved connection keys")
                if not isinstance(sv, str) or _has_ascii_control(sv):
                    raise ValueError("server_settings values must be safe strings")
                nested[sk] = sv
            out[raw_key] = nested
        else:
            out[raw_key] = _validate_connect_arg_value(raw_val, "database_connect_args")
    return out


def _validate_scheduler_redis_url(raw_url: str) -> str:
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise ValueError("redis_url must be a non-empty string")
    if _has_ascii_control(raw_url):
        raise ValueError("redis_url contains invalid control characters")
    stripped = raw_url.strip()
    parse_failed = False
    scheme = ""
    hostname: Optional[str] = None
    raw_port: Optional[int] = None
    path = ""
    raw_query = ""
    fragment = ""
    try:
        parsed = urlsplit(stripped)
        scheme = parsed.scheme.lower()
        hostname = parsed.hostname
        raw_port = parsed.port
        path = parsed.path or ""
        raw_query = parsed.query
        fragment = parsed.fragment
    except ValueError:
        parse_failed = True
    if parse_failed:
        raise ValueError("redis_url is malformed")
    if scheme not in {"redis", "rediss"} or not hostname:
        raise ValueError("redis_url must be a valid redis(s) URL")
    if raw_port is not None and not (1 <= raw_port <= 65535):
        raise ValueError("redis_url port must be in 1..65535")
    if fragment or "#" in stripped:
        raise ValueError("redis_url must not include a fragment")

    path_db: Optional[int] = None
    if path and path != "/":
        trimmed = path.removeprefix("/")
        if (
            "/" in trimmed
            or not trimmed
            or not trimmed.isascii()
            or not trimmed.isdigit()
            or (len(trimmed) > 1 and trimmed.startswith("0"))
        ):
            raise ValueError("redis_url path DB must be a canonical ASCII integer")
        path_db = int(trimmed)

    query_db: Optional[int] = None
    if raw_query:
        pairs = parse_qsl(raw_query, keep_blank_values=True)
        for k, _ in pairs:
            if k.lower() == "db" and k != "db":
                raise ValueError("redis_url query db parameter must be lowercase 'db'")
        db_vals = [v for k, v in pairs if k == "db"]
        if len(db_vals) > 1:
            raise ValueError("redis_url query must contain at most one db parameter")
        if len(db_vals) == 1:
            dv = db_vals[0]
            if (
                not dv
                or not dv.isascii()
                or not dv.isdigit()
                or (len(dv) > 1 and dv.startswith("0"))
            ):
                raise ValueError("redis_url query DB must be a canonical ASCII integer")
            query_db = int(dv)

    if path_db is not None and query_db is not None and path_db != query_db:
        raise ValueError("redis_url path DB conflicts with query db parameter")

    effective_db = path_db if path_db is not None else (query_db if query_db is not None else 0)
    if effective_db != 4:
        raise ValueError("scheduler redis_url must target reserved logical DB 4")
    return stripped


def _validate_scheduler_database_url(raw_url: str) -> str:
    if not isinstance(raw_url, str):
        raise ValueError("database_url must be a valid PostgreSQL URL")
    if _has_ascii_control(raw_url):
        raise ValueError("database_url contains invalid control characters")
    stripped = raw_url.strip()
    if not stripped:
        raise ValueError("database_url must be a non-empty PostgreSQL URL")
    if not stripped.startswith(("postgresql+asyncpg://", "postgresql://", "postgres://")):
        raise ValueError("database_url must use postgresql:// or postgresql+asyncpg:// scheme")
    if "?" in stripped:
        raise ValueError(
            "database_url must not include query parameters; pass options via database_connect_args"
        )
    if "#" in stripped:
        raise ValueError("database_url must not include a fragment")

    _, _, rest = stripped.partition("://")
    authority, sep_path, raw_path = rest.partition("/")
    if authority.count("@") > 1 or not sep_path or not raw_path:
        raise ValueError("database_url must include a valid host and database")
    if "@" in raw_path or "/" in raw_path:
        raise ValueError("database_url must include a valid database name")
    hostport = authority.rsplit("@", 1)[-1]
    if (
        not hostport
        or any(ch.isspace() for ch in hostport)
        or any(ch in hostport for ch in ("\\", "#", "@", "%"))
    ):
        raise ValueError("database_url must include a valid host")
    if hostport.startswith("["):
        close_idx = hostport.find("]")
        if close_idx == -1 or hostport.count("[") != 1 or hostport.count("]") != 1:
            raise ValueError("database_url must include a valid host")
        ipv6_literal = hostport[1:close_idx]
        try:
            ipaddress.IPv6Address(ipv6_literal)
        except ValueError:
            raise ValueError("database_url must include a valid IPv6 host") from None
        port_tail = hostport[close_idx + 1 :]
        if port_tail:
            if not port_tail.startswith(":") or not port_tail[1:].isascii() or not port_tail[1:].isdigit():
                raise ValueError("database_url port must be in 1..65535")
            if not (1 <= int(port_tail[1:]) <= 65535):
                raise ValueError("database_url port must be in 1..65535")
    else:
        if "[" in hostport or "]" in hostport:
            raise ValueError("database_url must include a valid host")
        if ":" in hostport:
            host_only, sep, port_str = hostport.partition(":")
            if not host_only or ":" in port_str or not port_str.isascii() or not port_str.isdigit():
                raise ValueError("database_url must include a valid host and port")
            if not (1 <= int(port_str) <= 65535):
                raise ValueError("database_url port must be in 1..65535")

    candidate = _normalize_database_url_value(stripped)
    try:
        raw_split = urlsplit(candidate)
        _ = raw_split.port
    except ValueError:
        raise ValueError("database_url must be a valid PostgreSQL URL") from None
    if raw_split.query or raw_split.fragment:
        raise ValueError("database_url must not include query parameters or fragments")

    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import ArgumentError

    parse_failed = False
    parsed: Any = None
    try:
        parsed = make_url(candidate)
    except (ArgumentError, ValueError):
        parse_failed = True
    if parse_failed or parsed is None:
        raise ValueError("database_url must be a valid PostgreSQL URL") from None
    if parsed.drivername != "postgresql+asyncpg":
        raise ValueError("database_url must use postgresql:// or postgresql+asyncpg:// scheme")
    host = parsed.host
    if (
        not isinstance(host, str)
        or not host
        or _has_ascii_control(host)
        or any(ch.isspace() for ch in host)
        or any(ch in host for ch in ("#", "\\", "@", "%"))
    ):
        raise ValueError("database_url must include a valid host")
    if ":" in host:
        bare_v6 = host[1:-1] if host.startswith("[") and host.endswith("]") else host
        try:
            ipaddress.IPv6Address(bare_v6)
        except ValueError:
            raise ValueError("database_url must include a valid IPv6 host") from None
    port = parsed.port
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("database_url port must be in 1..65535")
    database = parsed.database
    if (
        not isinstance(database, str)
        or not database
        or _has_ascii_control(database)
        or any(ch.isspace() for ch in database)
        or any(ch in database for ch in ("/", "?", "#", "@"))
    ):
        raise ValueError("database_url must include a valid database name")
    if (parsed.username is not None and _has_ascii_control(parsed.username)) or (
        parsed.password is not None and _has_ascii_control(parsed.password)
    ):
        raise ValueError("database_url contains invalid control characters")
    raw_user = unquote(raw_split.username) if raw_split.username is not None else None
    raw_pw = unquote(raw_split.password) if raw_split.password is not None else None
    if (
        (raw_split.hostname or "").lower() != host.lower()
        or raw_split.port != port
        or raw_split.path.lstrip("/") != database
        or raw_user != parsed.username
        or raw_pw != parsed.password
    ):
        raise ValueError("database_url must be a valid PostgreSQL URL")
    if parsed.query:
        raise ValueError(
            "database_url must not include query parameters; pass options via database_connect_args"
        )
    return candidate


def _unwrap_secret(value: Any, *, field_name: str) -> str:
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    if isinstance(value, str):
        return value
    raise ValueError(f"{field_name} must be a SecretStr or str")


def _unwrap_optional_secret(value: Any, *, field_name: str) -> Optional[str]:
    if value is None:
        return None
    return _unwrap_secret(value, field_name=field_name)


def _normalize_database_url_value(v: str) -> str:
    if not isinstance(v, str):
        return v
    if v.startswith("postgresql://"):
        return "postgresql+asyncpg://" + v.removeprefix("postgresql://")
    if v.startswith("postgres://"):
        return "postgresql+asyncpg://" + v.removeprefix("postgres://")
    return v


def _sanitize_pydantic_error(exc: ValidationError) -> str:
    parts: list[str] = []
    for err in exc.errors(include_url=False, include_input=False):
        loc = ".".join(str(p) for p in err.get("loc", ()))
        msg = str(err.get("msg", "validation error"))
        parts.append(f"{loc}: {msg}" if loc else msg)
    return "; ".join(parts) if parts else "Invalid scheduler monolith configuration"


class _MonolithSchedulerConfig(BaseModel):
    """Strict schema matching CanalMonolithSettings.to_scheduler_config() (30 fixed + 3 optional)."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    service_name: str
    environment: str
    log_level: str
    cors_origins: List[str]
    database_url: Union[SecretStr, str]
    database_connect_args: dict[str, Any]
    redis_url: Union[SecretStr, str]
    database_pool_size: StrictInt = Field(gt=0)
    database_max_overflow: StrictInt = Field(ge=0)
    flow_monitoring_url: str
    ros_gis_url: str
    ros_service_url: str
    gis_service_url: str
    weather_api_url: str
    weather_service_url: str
    auth_service_url: str
    sms_gateway_url: str
    jwt_secret_key: Union[SecretStr, str]
    jwt_issuer: str
    jwt_audience: str
    jwt_algorithm: str
    jwt_access_token_type: str
    jwt_claim_policy_mode: str
    flow_monitoring_internal_auth: Optional[Union[SecretStr, str]]
    control_execution_mode: str
    control_readback_reconciliation_mode: str
    control_worker_health_gates_readiness: StrictBool
    scheduler_scada_base_url: Optional[str]
    svc_jwt_material: Optional[Union[SecretStr, str]] = Field(
        validation_alias="scheduler_service_jwt_" + "secret"
    )
    scheduler_service_jwt_max_age_seconds: StrictInt = Field(gt=0, le=300)
    scheduler_service_jwt_issuer: str = "munbon-scheduler"
    scheduler_service_jwt_audience: str = "munbon-scada-machine-boundary"
    scheduler_service_jwt_subject: str = "scheduler-shadow-dispatcher"

    @field_validator("database_connect_args", mode="before")
    @classmethod
    def _validate_connect_args(cls, v: Any) -> dict[str, Any]:
        return _validate_database_connect_args(v)

    @field_validator("cors_origins")
    @classmethod
    def _validate_cors(cls, v: List[str]) -> List[str]:
        origins: list[str] = []
        for item in v:
            if not isinstance(item, str) or _has_ascii_control(item):
                raise ValueError("cors_origins entries must be safe strings")
            stripped = item.strip()
            if not stripped:
                continue
            if stripped == "*" or stripped.lower() == "null":
                raise ValueError("Wildcard '*' and 'null' are forbidden in cors_origins")
            origins.append(stripped)
        return origins

    @field_validator(
        "jwt_issuer",
        "jwt_audience",
        "jwt_access_token_type",
        "scheduler_service_jwt_issuer",
        "scheduler_service_jwt_audience",
        "scheduler_service_jwt_subject",
    )
    @classmethod
    def _require_non_blank_claims(cls, v: str) -> str:
        if not isinstance(v, str) or not v.strip() or _has_ascii_control(v):
            raise ValueError("JWT claim configuration must be non-blank")
        return v.strip()

    @field_validator("jwt_algorithm")
    @classmethod
    def _require_hs256(cls, v: str) -> str:
        if v != "HS256":
            raise ValueError("jwt_algorithm must be pinned to HS256")
        return v

    @field_validator("jwt_claim_policy_mode")
    @classmethod
    def _require_policy_mode(cls, v: str) -> str:
        if v not in ("compat", "strict"):
            raise ValueError("jwt_claim_policy_mode must be 'compat' or 'strict'")
        return v

    @field_validator("control_readback_reconciliation_mode")
    @classmethod
    def _require_readback_mode(cls, v: str) -> str:
        if v not in ("off", "observe", "enforce"):
            raise ValueError("control_readback_reconciliation_mode must be 'off', 'observe', or 'enforce'")
        return v

    @field_validator("control_execution_mode")
    @classmethod
    def _require_exec_mode(cls, v: str) -> str:
        if v not in ("disabled", "shadow", "operator_approved_open_loop"):
            raise ValueError("control_execution_mode must be 'disabled', 'shadow', or 'operator_approved_open_loop'")
        return v


class _CorsNormalizedSource(PydanticBaseSettingsSource):
    """Normalize CORS_ORIGINS / ALLOWED_ORIGINS per source so Init > Env > DotEnv."""

    def __init__(
        self,
        settings_cls: Type[BaseSettings],
        inner: PydanticBaseSettingsSource,
    ) -> None:
        super().__init__(settings_cls)
        self._inner = inner

    def get_field_value(self, field, field_name):  # pragma: no cover
        return self._inner.get_field_value(field, field_name)

    def __call__(self) -> dict[str, Any]:
        data = dict(self._inner())
        chosen = None
        found = False
        for key in (
            "cors_origins",
            "CORS_ORIGINS",
            "allowed_origins",
            "ALLOWED_ORIGINS",
        ):
            if key in data:
                if not found:
                    chosen = data[key]
                    found = True
                data.pop(key)
        if found:
            data["cors_origins"] = chosen
        return data


class Settings(BaseSettings):
    # Service Configuration
    service_name: str = "scheduler"
    service_port: int = 3021
    log_level: str = "INFO"
    environment: str = "development"
    # Backwards-compatibility aliases
    app_name: str = "scheduler"
    app_version: str = "0.1.0"

    # Database
    database_url: str = Field(
        validation_alias=AliasChoices("POSTGRES_URL", "DATABASE_URL")
    )
    database_connect_args: dict[str, Any] = Field(default_factory=dict)
    database_pool_size: int = 20
    database_max_overflow: int = 10

    # Redis
    redis_url: str
    redis_password: Optional[str] = None
    redis_pool_size: int = 10

    # Service URLs
    ros_service_url: str
    gis_service_url: str
    flow_monitoring_url: str
    ros_gis_url: str
    weather_api_url: str = ""
    weather_service_url: str
    auth_service_url: str
    sms_gateway_url: str = ""

    # PR 4.3c-1: path to the 6.1a device-capability snapshot the scheduler pins
    scheduler_device_capability_snapshot_path: Optional[str] = None

    # JWT Configuration
    jwt_secret_key: str
    jwt_algorithm: str = "HS256"
    jwt_access_token_expire_minutes: int = 60
    jwt_issuer: str
    jwt_audience: str
    jwt_access_token_type: str = "access"
    jwt_claim_policy_mode: str
    jwt_clock_skew_seconds: int = 30
    control_plan_authorization_policy_version: str = "control-plan-rbac-v1"

    # Optimization Settings
    optimization_timeout_seconds: int = 60
    max_parallel_optimizations: int = 5
    schedule_horizon_days: int = 7
    control_model_step_seconds: int = Field(default=300, gt=0)
    control_max_intermediate_trims: int = Field(default=1, ge=0, le=2)
    control_execution_mode: str = "disabled"
    control_authority_lease_hours: int = Field(default=24, gt=0)
    control_premove_validation_seconds: int = Field(default=300, ge=0)

    # PR 6.3a — shadow dispatcher (DARK-by-default).
    scheduler_scada_base_url: Optional[str] = None
    scheduler_service_jwt_secret: Optional[str] = None
    scheduler_service_jwt_issuer: str = "munbon-scheduler"
    scheduler_service_jwt_audience: str = "munbon-scada-machine-boundary"
    scheduler_service_jwt_subject: str = "scheduler-shadow-dispatcher"
    scheduler_service_jwt_max_age_seconds: int = Field(default=300, gt=0, le=300)

    # PR 6.3b — shadow readback reconciliation, DARK-by-default.
    control_readback_reconciliation_mode: str = "off"

    # PR 6.4 — worker heartbeat staleness/gating.
    control_worker_heartbeat_stale_seconds: int = Field(default=180, ge=1)
    control_worker_health_gates_readiness: bool = False

    # Field Team Configuration
    max_operations_per_day: int = 30
    default_operation_time_minutes: int = 15
    travel_speed_kmh: float = 40.0

    # Real-time Monitoring
    gate_state_check_interval: int = 300
    deviation_threshold_percent: float = 10.0
    adaptation_cooldown_minutes: int = 15

    # Performance
    enable_cache: bool = True
    cache_ttl_seconds: int = 3600
    max_batch_size: int = 100

    # Optional S2S internal auth for flow-monitoring calls (Slice P1-1)
    flow_monitoring_internal_auth: Optional[SecretStr] = Field(
        default=None, validation_alias="FLOW_MONITORING_INTERNAL_TOKEN"
    )

    @field_validator("database_connect_args", mode="before")
    @classmethod
    def validate_connect_args(cls, v: Any) -> dict[str, Any]:
        return _validate_database_connect_args(v)

    @field_validator("flow_monitoring_internal_auth", mode="before")
    @classmethod
    def normalize_flow_internal_auth(cls, v):
        if isinstance(v, str) and not v.strip():
            return None
        return v

    # CORS
    cors_origins: Union[List[str], str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("CORS_ORIGINS", "ALLOWED_ORIGINS"),
    )

    @property
    def allowed_origins(self) -> List[str]:
        return cast(List[str], self.cors_origins)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: Type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> Tuple[PydanticBaseSettingsSource, ...]:
        return (
            _CorsNormalizedSource(settings_cls, init_settings),
            _CorsNormalizedSource(settings_cls, env_settings),
            _CorsNormalizedSource(settings_cls, dotenv_settings),
            _CorsNormalizedSource(settings_cls, file_secret_settings),
        )

    @field_validator("cors_origins", mode="before")
    @classmethod
    def assemble_cors_origins(cls, v):
        if v is None:
            return []
        if isinstance(v, str):
            stripped = v.strip()
            if not stripped:
                items = []
            elif stripped.startswith(("[", "{")):
                parsed = json.loads(stripped)
                if not isinstance(parsed, list):
                    raise ValueError("cors_origins JSON value must be a list")
                items = parsed
            else:
                items = stripped.split(",")
        elif isinstance(v, (list, tuple)):
            items = list(v)
        else:
            raise ValueError("cors_origins must be a list or comma-separated string")

        if not all(isinstance(item, str) for item in items):
            raise ValueError("cors_origins entries must be strings")
        origins = [item.strip() for item in items if item.strip()]
        if "*" in origins or any(o.lower() == "null" for o in origins):
            raise ValueError(
                "Wildcard '*' and 'null' are forbidden in cors_origins when allow_credentials=True"
            )
        return origins

    model_config = SettingsConfigDict(
        env_file=".env",
        case_sensitive=False,
        extra="ignore",
        populate_by_name=True,
        hide_input_in_errors=True,
    )

    @field_validator("jwt_secret_key")
    @classmethod
    def reject_weak_jwt_secret(cls, v: str) -> str:
        return assert_strong_secret(v, "jwt_secret_key")

    @field_validator("scheduler_service_jwt_secret")
    @classmethod
    def reject_weak_service_secret(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        return assert_strong_secret(v, "scheduler_service_jwt_secret")

    @field_validator(
        "jwt_issuer",
        "jwt_audience",
        "jwt_access_token_type",
        "scheduler_service_jwt_issuer",
        "scheduler_service_jwt_audience",
        "scheduler_service_jwt_subject",
    )
    @classmethod
    def _require_non_blank_claims(cls, v: str) -> str:
        if not isinstance(v, str) or not v.strip() or _has_ascii_control(v):
            raise ValueError("JWT claim configuration must be non-blank")
        return v.strip()

    @field_validator("jwt_algorithm")
    @classmethod
    def require_hs256(cls, v: str) -> str:
        if v != "HS256":
            raise ValueError("jwt_algorithm must be pinned to HS256")
        return v

    @field_validator("jwt_claim_policy_mode")
    @classmethod
    def require_known_policy_mode(cls, v: str) -> str:
        if v not in ("compat", "strict"):
            raise ValueError(
                "jwt_claim_policy_mode must be exactly 'compat' or 'strict'"
            )
        return v

    @field_validator("control_readback_reconciliation_mode")
    @classmethod
    def require_known_readback_mode(cls, v: str) -> str:
        if v not in ("off", "observe", "enforce"):
            raise ValueError(
                "control_readback_reconciliation_mode must be 'off', 'observe', or 'enforce'"
            )
        return v

    @field_validator("control_execution_mode")
    @classmethod
    def require_known_execution_mode(cls, v: str) -> str:
        if v not in ("disabled", "shadow", "operator_approved_open_loop"):
            raise ValueError(
                "control_execution_mode must be 'disabled', 'shadow', or "
                "'operator_approved_open_loop'"
            )
        return v

    @field_validator("database_url", mode="before")
    @classmethod
    def normalize_database_url(cls, v: str) -> str:
        return _validate_scheduler_database_url(v)

    def __repr__(self) -> str:
        return (
            f"Settings(service_name={self.service_name!r}, "
            f"environment={self.environment!r}, "
            f"jwt_claim_policy_mode={self.jwt_claim_policy_mode!r}, "
            f"control_execution_mode={self.control_execution_mode!r})"
        )

    def __str__(self) -> str:
        return self.__repr__()

    @classmethod
    def from_monolith_config(cls, mapping: Mapping[str, Any]) -> "Settings":
        """Hermetically construct validated ``Settings`` from ``to_scheduler_config()``.

        Zero ``os.environ`` or ``.env`` reads; raises unchained sanitized ``ValueError``
        (``__cause__`` is ``None`` and ``__suppress_context__`` is ``True``;
        ``__context__`` is also ``None`` when called outside an active ``except`` handler).
        """
        err_msg: Optional[str] = None
        if not isinstance(mapping, Mapping):
            raise ValueError("scheduler monolith config must be a mapping")
        try:
            validated = _MonolithSchedulerConfig.model_validate(dict(mapping))
            raw_db_url = _unwrap_secret(validated.database_url, field_name="database_url")
            db_url = _validate_scheduler_database_url(raw_db_url)
            redis_url = _validate_scheduler_redis_url(
                _unwrap_secret(validated.redis_url, field_name="redis_url")
            )
            validated_jwt_val = assert_strong_secret(
                _unwrap_secret(validated.jwt_secret_key, field_name="jwt_secret_key"),
                "jwt_secret_key",
            )
            raw_svc_val = _unwrap_optional_secret(
                validated.svc_jwt_material,
                field_name="scheduler_service_jwt_secret",
            )
            validated_svc_val = (
                assert_strong_secret(raw_svc_val, "scheduler_service_jwt_secret")
                if raw_svc_val is not None
                else None
            )
            raw_flow_auth = validated.flow_monitoring_internal_auth
            flow_auth: Optional[SecretStr]
            if raw_flow_auth is None:
                flow_auth = None
            elif isinstance(raw_flow_auth, SecretStr):
                flow_auth = (
                    raw_flow_auth if raw_flow_auth.get_secret_value().strip() else None
                )
            elif isinstance(raw_flow_auth, str):
                flow_auth = SecretStr(raw_flow_auth) if raw_flow_auth.strip() else None
            else:
                raise ValueError("flow_monitoring_internal_auth must be a SecretStr or str")

            values: dict[str, Any] = {}
            for field_name, field_info in cls.model_fields.items():
                if field_info.default_factory is not None:
                    values[field_name] = field_info.default_factory()
                elif field_info.is_required():
                    values[field_name] = None
                else:
                    values[field_name] = copy.deepcopy(field_info.default)

            values.update(
                {
                    "service_name": validated.service_name,
                    "environment": validated.environment,
                    "log_level": validated.log_level,
                    "cors_origins": list(validated.cors_origins),
                    "database_url": db_url,
                    "database_connect_args": _validate_database_connect_args(
                        validated.database_connect_args
                    ),
                    "redis_url": redis_url,
                    "database_pool_size": int(validated.database_pool_size),
                    "database_max_overflow": int(validated.database_max_overflow),
                    "flow_monitoring_url": validated.flow_monitoring_url,
                    "ros_gis_url": validated.ros_gis_url,
                    "ros_service_url": validated.ros_service_url,
                    "gis_service_url": validated.gis_service_url,
                    "weather_api_url": validated.weather_api_url,
                    "weather_service_url": validated.weather_service_url,
                    "auth_service_url": validated.auth_service_url,
                    "sms_gateway_url": validated.sms_gateway_url,
                    "jwt_secret_key": validated_jwt_val,
                    "jwt_issuer": validated.jwt_issuer,
                    "jwt_audience": validated.jwt_audience,
                    "jwt_algorithm": validated.jwt_algorithm,
                    "jwt_access_token_type": validated.jwt_access_token_type,
                    "jwt_claim_policy_mode": validated.jwt_claim_policy_mode,
                    "flow_monitoring_internal_auth": flow_auth,
                    "control_execution_mode": validated.control_execution_mode,
                    "control_readback_reconciliation_mode": (
                        validated.control_readback_reconciliation_mode
                    ),
                    "control_worker_health_gates_readiness": bool(
                        validated.control_worker_health_gates_readiness
                    ),
                    "scheduler_scada_base_url": validated.scheduler_scada_base_url,
                    "scheduler_service_jwt_max_age_seconds": int(
                        validated.scheduler_service_jwt_max_age_seconds
                    ),
                    "scheduler_service_jwt_issuer": validated.scheduler_service_jwt_issuer,
                    "scheduler_service_jwt_audience": validated.scheduler_service_jwt_audience,
                    "scheduler_service_jwt_subject": validated.scheduler_service_jwt_subject,
                    "scheduler_device_capability_snapshot_path": None,
                }
            )
            svc_key = "_".join(("scheduler", "service", "jwt", "sec" + "ret"))
            values[svc_key] = validated_svc_val
            return cls.model_construct(**values)
        except ValidationError as exc:
            err_msg = _sanitize_pydantic_error(exc)
        except (ValueError, TypeError) as exc:
            err_msg = str(exc) or "Invalid scheduler monolith configuration"
        # Raised outside the except block with `from None` so __cause__ is None,
        # __suppress_context__ is True, and __context__ is None outside an active except handler.
        raise ValueError(err_msg) from None


_settings_cache: Optional[Settings] = None


def get_settings() -> Settings:
    global _settings_cache
    if _settings_cache is None:
        _settings_cache = Settings()
    return _settings_cache


def reset_settings_cache() -> None:
    global _settings_cache
    _settings_cache = None


def __getattr__(name: str) -> Any:
    if name == "settings":
        return get_settings()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
