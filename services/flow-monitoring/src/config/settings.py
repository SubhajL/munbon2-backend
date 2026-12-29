"""Flow Monitoring configuration with lazy standalone loading and hermetic monolith projection."""

from __future__ import annotations

from functools import lru_cache
from typing import Any, List, Mapping, Optional
from urllib.parse import parse_qsl, unquote, urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool, StrictInt, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from ..core.resources import default_model_release_path

_ALLOWED_ENVIRONMENTS = frozenset({"development", "staging", "production"})
_ALLOWED_LOG_LEVELS = frozenset({"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"})


def _has_ascii_control(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _unwrap_secret(value: object) -> str:
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    if isinstance(value, str):
        return value
    raise ValueError("secret/URL field must be a string or SecretStr")


def _validate_cors_origins_value(value: str) -> str:
    if _has_ascii_control(value):
        raise ValueError("cors_origins contains invalid control characters")
    origins = [item.strip() for item in value.split(",") if item.strip()]
    for origin in origins:
        if origin == "*" or origin.lower() == "null":
            raise ValueError("cors_origins must not contain wildcard '*' or 'null'")
    return ",".join(origins)


def _has_decoded_url_controls(parsed: Any) -> bool:
    for part in (parsed.username, parsed.password, parsed.hostname, parsed.path):
        if part is not None and _has_ascii_control(unquote(part)):
            return True
    for k, v in parse_qsl(parsed.query, keep_blank_values=True):
        if _has_ascii_control(k) or _has_ascii_control(v):
            return True
    return False


def _has_empty_port(stripped_url: str) -> bool:
    _, _, rest = stripped_url.partition("://")
    authority = rest.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    hostport = authority.rsplit("@", 1)[-1]
    return hostport.endswith(":")


def _validate_flow_redis_url(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("redis_url must be non-empty")
    if _has_ascii_control(value):
        raise ValueError("redis_url contains invalid control characters")
    if not value.strip():
        raise ValueError("redis_url must be non-empty")
    stripped = value.strip()
    try:
        parsed = urlsplit(stripped)
        port = parsed.port
    except ValueError:
        raise ValueError("redis_url is malformed") from None
    if parsed.fragment or "#" in stripped:
        raise ValueError("redis_url must not include a fragment")
    if _has_empty_port(stripped) or (port is not None and not (1 <= port <= 65535)):
        raise ValueError("redis_url port must be in 1..65535")
    if parsed.scheme not in ("redis", "rediss"):
        raise ValueError("redis_url must use redis:// or rediss://")
    if not parsed.hostname:
        raise ValueError("redis_url must include a host")
    if _has_decoded_url_controls(parsed):
        raise ValueError("redis_url contains invalid control characters")

    raw_path = parsed.path.lstrip("/")
    path_db: Optional[int] = None
    if raw_path:
        if raw_path != "3":
            raise ValueError("flow-monitoring redis_url must select logical database 3")
        path_db = 3

    query_db_vals = [
        val
        for key, val in parse_qsl(parsed.query, keep_blank_values=True)
        if key.lower() == "db"
    ]
    query_db: Optional[int] = None
    if query_db_vals:
        if len(query_db_vals) != 1 or query_db_vals[0] != "3":
            raise ValueError("redis_url query db parameter must uniquely equal 3")
        query_db = 3

    if path_db is None and query_db is None:
        raise ValueError("redis_url must select logical database 3 explicitly")
    return stripped


def _validate_pg_url_value(value: str, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be non-empty")
    if _has_ascii_control(value):
        raise ValueError(f"{label} contains invalid control characters")
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{label} must be non-empty")
    try:
        parsed = urlsplit(stripped)
        port = parsed.port
    except ValueError:
        raise ValueError(f"{label} is malformed") from None
    if parsed.fragment or "#" in stripped:
        raise ValueError(f"{label} must not include a fragment")
    if _has_empty_port(stripped) or (port is not None and not (1 <= port <= 65535)):
        raise ValueError(f"{label} port must be in 1..65535")
    if parsed.scheme not in ("postgres", "postgresql"):
        raise ValueError(f"{label} must use postgres:// or postgresql://")
    if not parsed.hostname or not parsed.path.lstrip("/"):
        raise ValueError(f"{label} must include host and database")
    if _has_decoded_url_controls(parsed):
        raise ValueError(f"{label} contains invalid control characters")
    return stripped


def _sanitize_validation_error(exc: ValidationError) -> str:
    parts: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(x) for x in err.get("loc", ())) or "config"
        err_type = str(err.get("type", "invalid"))
        parts.append(f"{loc}: {err_type}")
    return "Invalid flow-monitoring monolith configuration (" + "; ".join(parts) + ")"


class _MonolithFlowConfig(BaseModel):
    """Hermetic extra-forbidden input schema for CanalMonolithSettings.to_flow_config().

    Uses BaseModel (not BaseSettings) so ambient os.environ and .env files are NEVER read.
    """

    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)

    service_name: str
    environment: str
    log_level: str
    cors_origins: str
    postgres_url: str
    timescale_url: str
    redis_url: str
    pg_pool_max: StrictInt = Field(ge=1)
    ts_pool_max: StrictInt = Field(ge=1)
    gates_api_enabled: StrictBool
    flow_monitoring_internal_auth: SecretStr
    commandability_approval_path: Optional[str] = None

    @field_validator("service_name")
    @classmethod
    def _val_service_name(cls, value: str) -> str:
        if _has_ascii_control(value):
            raise ValueError("service_name contains invalid control characters")
        stripped = value.strip()
        if not stripped:
            raise ValueError("service_name must be non-empty")
        return stripped

    @field_validator("environment")
    @classmethod
    def _val_environment(cls, value: str) -> str:
        if _has_ascii_control(value):
            raise ValueError("environment contains invalid control characters")
        lowered = value.strip().lower()
        if lowered not in _ALLOWED_ENVIRONMENTS:
            raise ValueError("environment must be development, staging, or production")
        return lowered

    @field_validator("log_level")
    @classmethod
    def _val_log_level(cls, value: str) -> str:
        if _has_ascii_control(value):
            raise ValueError("log_level contains invalid control characters")
        upper = value.strip().upper()
        if upper not in _ALLOWED_LOG_LEVELS:
            raise ValueError("log_level is unsupported")
        return upper

    @field_validator("cors_origins")
    @classmethod
    def _val_cors(cls, value: str) -> str:
        return _validate_cors_origins_value(value)

    @field_validator("postgres_url")
    @classmethod
    def _val_pg(cls, value: str) -> str:
        return _validate_pg_url_value(value, "postgres_url")

    @field_validator("timescale_url")
    @classmethod
    def _val_ts(cls, value: str) -> str:
        return _validate_pg_url_value(value, "timescale_url")

    @field_validator("redis_url")
    @classmethod
    def _val_redis(cls, value: str) -> str:
        return _validate_flow_redis_url(value)

    @field_validator("flow_monitoring_internal_auth")
    @classmethod
    def _val_internal_auth(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if _has_ascii_control(raw) or not raw.strip():
            raise ValueError("flow_monitoring_internal_auth must be non-blank")
        return value

    @field_validator("commandability_approval_path")
    @classmethod
    def _val_approval_path(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        if _has_ascii_control(value):
            raise ValueError("commandability_approval_path contains invalid control characters")
        stripped = value.strip()
        return stripped or None


class Settings(BaseSettings):
    # Service Configuration
    service_name: str = Field(default="flow-monitoring", validation_alias="SERVICE_NAME")
    port: int = Field(default=3011, validation_alias="PORT")
    log_level: str = Field(default="INFO", validation_alias="LOG_LEVEL")
    environment: str = Field(default="development", validation_alias="ENVIRONMENT")
    # Wave 1.5 (Decision 2): the legacy /api/v1/gates/* dual-stack stays OFF unless
    # explicitly enabled; it is quarantined until the F-02 SCADA bridge replaces it.
    gates_api_enabled: bool = Field(default=False, validation_alias="GATES_API_ENABLED")

    # Database Connections
    timescale_url: str = Field(..., validation_alias="TIMESCALE_URL")
    postgres_url: str = Field(..., validation_alias="POSTGRES_URL")

    # Redis Configuration
    redis_url: str = Field(..., validation_alias="REDIS_URL")

    # Bounded pool configuration & DDL ownership (W2-S1d)
    pg_pool_min: int = Field(default=5, validation_alias="PG_POOL_MIN")
    pg_pool_max: int = Field(default=15, validation_alias="PG_POOL_MAX")
    ts_pool_min: int = Field(default=5, validation_alias="TS_POOL_MIN")
    ts_pool_max: int = Field(default=20, validation_alias="TS_POOL_MAX")
    run_startup_ddl: bool = Field(default=True, validation_alias="RUN_STARTUP_DDL")
    strict_timescale: bool = Field(default=False, validation_alias="STRICT_TIMESCALE")

    # Model Configuration
    hydraulic_model_release_path: Optional[str] = Field(
        default=None, validation_alias="HYDRAULIC_MODEL_RELEASE_PATH"
    )
    commandability_approval_path: Optional[str] = Field(
        default=None, validation_alias="HYDRAULIC_COMMANDABILITY_APPROVAL_PATH"
    )
    # PR 4.4b-1: the committed prediction-engine descriptor. When unset, runtime
    # resolves the packaged data/prediction-engine/prediction-engine-v1.json.
    prediction_engine_descriptor_path: Optional[str] = Field(
        default=None, validation_alias="PREDICTION_ENGINE_DESCRIPTOR_PATH"
    )
    # Identity rollout mode: accept-v1-write-v2 (default) | require-v2.
    prediction_identity_rollout_mode: str = Field(
        default="accept-v1-write-v2",
        validation_alias="PREDICTION_IDENTITY_ROLLOUT_MODE",
    )
    model_update_interval: int = Field(
        default=300, validation_alias="MODEL_UPDATE_INTERVAL"
    )
    anomaly_threshold: float = Field(default=3.0, validation_alias="ANOMALY_THRESHOLD")
    forecast_horizon: int = Field(default=24, validation_alias="FORECAST_HORIZON")

    # Performance Settings
    max_batch_size: int = Field(default=1000, validation_alias="MAX_BATCH_SIZE")
    batch_timeout_ms: int = Field(default=500, validation_alias="BATCH_TIMEOUT_MS")
    cache_ttl_seconds: int = Field(default=300, validation_alias="CACHE_TTL_SECONDS")

    # API Settings
    api_prefix: str = Field(default="/api/v1", validation_alias="API_PREFIX")
    cors_origins: str = Field(default="", validation_alias="CORS_ORIGINS")
    flow_monitoring_internal_auth: Optional[SecretStr] = Field(
        default=None,
        validation_alias="FLOW_MONITORING_INTERNAL_TOKEN",
    )

    model_config = SettingsConfigDict(
        env_file=".env",
        case_sensitive=False,
        extra="ignore",
        populate_by_name=True,
        protected_namespaces=("settings_",),
        hide_input_in_errors=True,
    )

    @field_validator("postgres_url", "timescale_url")
    @classmethod
    def _validate_standalone_pg_url(cls, value: str) -> str:
        if _has_ascii_control(value):
            raise ValueError("PostgreSQL URL contains invalid control characters")
        return value

    @field_validator("redis_url")
    @classmethod
    def _validate_standalone_redis_url(cls, value: str) -> str:
        if _has_ascii_control(value):
            raise ValueError("redis_url contains invalid control characters")
        return value

    @field_validator("flow_monitoring_internal_auth", mode="before")
    @classmethod
    def _normalize_internal_auth(cls, value: object) -> object:
        if value is None:
            return None
        if isinstance(value, SecretStr):
            raw = value.get_secret_value()
            if _has_ascii_control(raw):
                raise ValueError("flow_monitoring_internal_auth contains invalid control characters")
            return value if raw.strip() else None
        if isinstance(value, str):
            if _has_ascii_control(value):
                raise ValueError("flow_monitoring_internal_auth contains invalid control characters")
            stripped = value.strip()
            return stripped or None
        return value

    @field_validator("cors_origins")
    @classmethod
    def _validate_cors_origins(cls, value: str) -> str:
        return _validate_cors_origins_value(value)

    @property
    def cors_origins_list(self) -> List[str]:
        if not self.cors_origins:
            return []
        if isinstance(self.cors_origins, str):
            return [
                origin.strip()
                for origin in self.cors_origins.split(",")
                if origin.strip()
            ]
        return self.cors_origins

    def __repr__(self) -> str:
        return (
            f"Settings(service_name={self.service_name!r}, "
            f"port={self.port}, environment={self.environment!r}, "
            f"pg_pool_max={self.pg_pool_max}, ts_pool_max={self.ts_pool_max}, "
            f"gates_api_enabled={self.gates_api_enabled}, "
            f"run_startup_ddl={self.run_startup_ddl})"
        )

    def __str__(self) -> str:
        return self.__repr__()

    @classmethod
    def from_monolith_config(cls, config: Mapping[str, Any]) -> Settings:
        """Hermetically construct qualified Settings from the 12-key monolith projection.

        Never reads ``os.environ`` or ``.env`` files.
        """
        if not isinstance(config, Mapping):
            raise ValueError("monolith flow config must be a mapping")
        normalized = dict(config)
        for url_key in ("postgres_url", "timescale_url", "redis_url"):
            if url_key in normalized:
                try:
                    normalized[url_key] = _unwrap_secret(normalized[url_key])
                except ValueError:
                    raise ValueError(
                        f"Invalid flow-monitoring monolith configuration ({url_key}: invalid_type)"
                    ) from None

        sanitized_err: Optional[str] = None
        try:
            validated = _MonolithFlowConfig.model_validate(normalized)
        except ValidationError as exc:
            sanitized_err = _sanitize_validation_error(exc)
        if sanitized_err is not None:
            raise ValueError(sanitized_err) from None

        return cls.model_construct(
            _fields_set=set(cls.model_fields.keys()),
            service_name=validated.service_name,
            port=3011,
            log_level=validated.log_level,
            environment=validated.environment,
            gates_api_enabled=validated.gates_api_enabled,
            timescale_url=validated.timescale_url,
            postgres_url=validated.postgres_url,
            redis_url=validated.redis_url,
            pg_pool_min=1,
            pg_pool_max=validated.pg_pool_max,
            ts_pool_min=1,
            ts_pool_max=validated.ts_pool_max,
            run_startup_ddl=False,
            strict_timescale=True,
            hydraulic_model_release_path=str(default_model_release_path()),
            commandability_approval_path=validated.commandability_approval_path,
            prediction_engine_descriptor_path=None,
            prediction_identity_rollout_mode="accept-v1-write-v2",
            model_update_interval=300,
            anomaly_threshold=3.0,
            forecast_horizon=24,
            max_batch_size=1000,
            batch_timeout_ms=500,
            cache_ttl_seconds=300,
            api_prefix="/api/v1",
            cors_origins=validated.cors_origins,
            flow_monitoring_internal_auth=validated.flow_monitoring_internal_auth,
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Lazily construct and cache standalone process Settings."""
    return Settings()


def __getattr__(name: str) -> Any:
    if name == "settings":
        return get_settings()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["Settings", "get_settings"]
