"""ROS-GIS domain settings with hermetic monolith adapter and zero import-time I/O."""

from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache
import ipaddress
import socket
from typing import Any, List, Optional
from urllib.parse import urlsplit

from pydantic import (
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict


_SELF_LOOP_HOSTS = frozenset({"ros-gis.internal"})
_SELF_LOOP_PORT = 3047

_MONOLITH_ALLOWED_KEYS = frozenset(
    {
        "service_name",
        "environment",
        "log_level",
        "cors_origins",
        "postgres_url",
        "requirement_source_postgres_url",
        "gis_database_url",
        "redis_url",
        "raw_pool_max",
        "sa_pool_max",
        "source_pool_max",
        "flow_monitoring_url",
        "scheduler_url",
        "scheduler_service_url",
        "ros_service_url",
        "gis_service_url",
        "weather_api_url",
        "flow_monitoring_internal_auth",
        "ros_legacy_sync_enabled",
        "daily_requirement_enabled",
        "daily_requirement_startup_catchup_enabled",
        "daily_requirement_schedule_enabled",
        "use_mock_server",
        "daily_requirement_manual_token",
    }
)


def _unwrap_secret(value: Any) -> Any:
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    return value


def _is_loopback_or_unspecified(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    ip: Optional[ipaddress.IPv4Address | ipaddress.IPv6Address] = None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        try:
            ip = ipaddress.IPv4Address(socket.inet_aton(host))
        except OSError:
            return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return bool(
        ip.is_loopback
        or ip.is_unspecified
        or (mapped is not None and (mapped.is_loopback or mapped.is_unspecified))
    )


def _canonicalize_sync_host(raw_host: str) -> str:
    # Normalize Unicode fullwidth/ideographic dot separators before IDNA encoding.
    normalized = (
        raw_host.replace("\u3002", ".")
        .replace("\uff0e", ".")
        .replace("\uff61", ".")
        .rstrip(".")
    )
    if ":" not in normalized:
        try:
            normalized = normalized.encode("idna").decode("ascii")
        except UnicodeError:
            raise ValueError("ROS_SERVICE_URL contains an invalid hostname") from None
    return normalized.lower().rstrip(".")


def validate_ros_legacy_sync_url(url: str) -> None:
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url):
        raise ValueError("ROS_SERVICE_URL contains invalid control characters")
    stripped = url.strip()
    if not stripped:
        raise ValueError(
            "ROS_SERVICE_URL must be set when ROS_LEGACY_SYNC_ENABLED=true"
        )
    parsed = urlsplit(stripped)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(
            "ROS_SERVICE_URL must be a valid http(s) URL when ROS_LEGACY_SYNC_ENABLED=true"
        )
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("ROS_SERVICE_URL must not contain embedded credentials")
    try:
        port = parsed.port
    except ValueError:
        raise ValueError("ROS_SERVICE_URL contains an invalid port") from None
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("ROS_SERVICE_URL port must be between 1 and 65535")
    host = _canonicalize_sync_host(parsed.hostname)
    if host in _SELF_LOOP_HOSTS:
        raise ValueError("ROS_SERVICE_URL must not target ros-gis.internal")
    if port == _SELF_LOOP_PORT and _is_loopback_or_unspecified(host):
        raise ValueError("ROS_SERVICE_URL must not target this service's own port 3047")


def _sanitize_validation_error(exc: ValidationError) -> str:
    parts: list[str] = []
    for err in exc.errors(include_url=False, include_input=False):
        loc = ".".join(str(p) for p in err.get("loc", ())) or "config"
        err_type = str(err.get("type", "invalid"))
        parts.append(f"{loc}: {err_type}")
    return "; ".join(parts) or "Invalid monolith ROS-GIS configuration"


_validate_ros_legacy_sync_url = validate_ros_legacy_sync_url


class _MonolithInitSettings(BaseSettings):
    """Init-only settings model forbidding ambient env/dotenv bleed-through."""

    model_config = SettingsConfigDict(
        env_file=None,
        extra="forbid",
        populate_by_name=True,
        case_sensitive=True,
    )

    service_name: str = "ros-gis-integration"
    environment: str = "production"
    log_level: str = "INFO"
    cors_origins: str = ""
    postgres_url: str
    requirement_source_postgres_url: Optional[str] = None
    gis_database_url: Optional[str] = None
    redis_url: str
    raw_pool_max: int = Field(default=3, ge=1)
    sa_pool_max: int = Field(default=2, ge=1)
    source_pool_max: int = Field(default=0, ge=0)
    flow_monitoring_url: str = ""
    scheduler_url: str = ""
    scheduler_service_url: str = ""
    ros_service_url: str = ""
    gis_service_url: str = ""
    weather_api_url: str = ""
    flow_monitoring_internal_auth: Optional[SecretStr] = None
    ros_legacy_sync_enabled: bool = False
    daily_requirement_enabled: bool = False
    daily_requirement_startup_catchup_enabled: bool = False
    daily_requirement_schedule_enabled: bool = False
    use_mock_server: bool = False
    daily_requirement_manual_auth: Optional[SecretStr] = Field(
        default=None,
        alias="daily_requirement_manual_token",
    )

    @field_validator("cors_origins")
    @classmethod
    def _validate_cors_origins(cls, value: str) -> str:
        origins = [item.strip() for item in value.split(",") if item.strip()]
        for origin in origins:
            if origin == "*" or origin.lower() == "null":
                raise ValueError("cors_origins must not contain wildcard '*' or 'null'")
        return ",".join(origins)

    @field_validator(
        "requirement_source_postgres_url", "gis_database_url", mode="before"
    )
    @classmethod
    def _normalize_optional_url(cls, value: object) -> object:
        unwrapped = _unwrap_secret(value)
        if isinstance(unwrapped, str) and not unwrapped.strip():
            return None
        return unwrapped

    @field_validator(
        "flow_monitoring_internal_auth", "daily_requirement_manual_auth", mode="before"
    )
    @classmethod
    def _normalize_secret_token(cls, value: object) -> object:
        if value is None:
            return None
        if isinstance(value, SecretStr):
            return value if value.get_secret_value().strip() else None
        if isinstance(value, str):
            stripped = value.strip()
            return SecretStr(stripped) if stripped else None
        return value

    @model_validator(mode="after")
    def _validate_monolith_invariants(self) -> _MonolithInitSettings:
        if not self.postgres_url.strip():
            raise ValueError("postgres_url must be non-empty")
        if not self.redis_url.strip():
            raise ValueError("redis_url must be non-empty")
        if self.daily_requirement_enabled:
            if not self.requirement_source_postgres_url:
                raise ValueError(
                    "requirement_source_postgres_url is required when daily_requirement_enabled=true"
                )
            if self.source_pool_max < 1:
                raise ValueError(
                    "source_pool_max must be >= 1 when daily_requirement_enabled=true"
                )
        return self

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        del settings_cls, env_settings, dotenv_settings, file_secret_settings
        return (init_settings,)


class Settings(BaseSettings):
    # Service Configuration
    service_name: str = "ros-gis-integration"
    port: int = 3022
    host: str = "0.0.0.0"
    environment: str = Field(default="development", env="ENVIRONMENT")
    log_level: str = Field(default="INFO", env="LOG_LEVEL")

    # API Configuration
    api_prefix: str = "/api/v1"
    cors_origins: str = Field(default="", env="CORS_ORIGINS")
    ros_legacy_sync_enabled: bool = Field(default=False, env="ROS_LEGACY_SYNC_ENABLED")
    flow_monitoring_internal_auth: Optional[SecretStr] = Field(
        default=None, validation_alias="FLOW_MONITORING_INTERNAL_TOKEN"
    )

    # Database Connections (standalone retains plain str compatibility)
    postgres_url: str = Field(
        default="postgresql://postgres:postgres@localhost:5434/munbon_dev",
        env="POSTGRES_URL",
    )
    requirement_source_postgres_url: Optional[str] = Field(
        default=None,
        env="REQUIREMENT_SOURCE_POSTGRES_URL",
    )
    gis_database_url: Optional[str] = Field(
        default=None,
        env="GIS_DATABASE_URL",
    )
    redis_url: str = Field(default="redis://localhost:6379/2", env="REDIS_URL")

    # Bounded Connection Pool Settings
    raw_pool_min: int = Field(default=1, ge=1)
    raw_pool_max: int = Field(default=20, ge=1)
    sa_pool_max: int = Field(default=5, ge=1)
    source_pool_min: int = Field(default=1, ge=1)
    source_pool_max: int = Field(default=5, ge=0)
    enable_dev_ddl: Optional[bool] = None

    # External Service URLs
    flow_monitoring_url: str = Field(
        default="http://localhost:3011", env="FLOW_MONITORING_URL"
    )
    scheduler_url: str = Field(default="http://localhost:3021", env="SCHEDULER_URL")
    ros_service_url: str = Field(
        default="http://localhost:3047", env="ROS_SERVICE_URL"
    )
    gis_service_url: str = Field(
        default="http://localhost:3007",
        env="GIS_SERVICE_URL",
    )
    weather_api_url: str = Field(
        default="https://api.weather.example.com", env="WEATHER_API_URL"
    )

    # Mock server for development
    use_mock_server: bool = Field(default=False, env="USE_MOCK_SERVER")
    mock_server_url: str = Field(default="http://localhost:3099", env="MOCK_SERVER_URL")

    # Spatial Configuration
    default_srid: int = 4326
    utm_zone: int = 48

    # Cache Configuration
    cache_ttl_seconds: int = 300
    demand_cache_ttl: int = 3600

    # Demand Aggregation Settings
    min_demand_m3: float = 100
    max_sections_per_gate: int = 10
    demand_advance_hours: int = 24

    # Canonical daily requirement publication
    daily_requirement_enabled: bool = Field(
        default=False,
        env="DAILY_REQUIREMENT_ENABLED",
    )
    daily_requirement_startup_catchup_enabled: bool = Field(
        default=False,
        env="DAILY_REQUIREMENT_STARTUP_CATCHUP_ENABLED",
    )
    daily_requirement_schedule_enabled: bool = Field(
        default=False,
        env="DAILY_REQUIREMENT_SCHEDULE_ENABLED",
    )
    daily_requirement_cron: str = Field(
        default="0 2 * * *",
        env="DAILY_REQUIREMENT_CRON",
    )
    daily_requirement_timezone: str = Field(
        default="Asia/Bangkok",
        env="DAILY_REQUIREMENT_TIMEZONE",
    )
    daily_requirement_horizon_days: int = Field(
        default=7,
        ge=1,
        le=31,
        env="DAILY_REQUIREMENT_HORIZON_DAYS",
    )
    daily_requirement_input_max_age_hours: int = Field(
        default=4320,
        ge=1,
        env="DAILY_REQUIREMENT_INPUT_MAX_AGE_HOURS",
    )
    daily_requirement_manual_token: Optional[SecretStr] = Field(
        default=None,
        env="DAILY_REQUIREMENT_MANUAL_TOKEN",
    )

    # Priority Weights
    crop_stage_weight: float = 0.4
    moisture_deficit_weight: float = 0.3
    economic_value_weight: float = 0.2
    stress_indicator_weight: float = 0.1

    # Flow Monitoring Network Configuration
    flow_monitoring_network_file: Optional[str] = Field(
        default=None,
        env="FLOW_MONITORING_NETWORK_FILE",
        description="Path to canal network JSON file",
    )

    # Demand Calculation Configuration
    demand_combination_strategy: str = Field(
        default="aquacrop_priority",
        env="DEMAND_COMBINATION_STRATEGY",
        description="Strategy for combining ROS and AquaCrop demands",
    )

    # Scheduler Service Configuration
    scheduler_service_url: str = Field(
        default="http://localhost:3021", env="SCHEDULER_SERVICE_URL"
    )

    @field_validator("flow_monitoring_internal_auth", mode="before")
    @classmethod
    def _normalize_internal_auth(cls, value: object) -> object:
        if value is None:
            return None
        if isinstance(value, SecretStr):
            return value if value.get_secret_value().strip() else None
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @field_validator("postgres_url", "redis_url", mode="before")
    @classmethod
    def _unwrap_required_url(cls, value: object) -> object:
        return _unwrap_secret(value)

    @field_validator(
        "requirement_source_postgres_url", "gis_database_url", mode="before"
    )
    @classmethod
    def _unwrap_optional_url(cls, value: object) -> object:
        unwrapped = _unwrap_secret(value)
        if isinstance(unwrapped, str) and not unwrapped.strip():
            return None
        return unwrapped

    @field_validator("cors_origins")
    @classmethod
    def _validate_cors_origins(cls, value: str) -> str:
        origins = [item.strip() for item in value.split(",") if item.strip()]
        for origin in origins:
            if origin == "*" or origin.lower() == "null":
                raise ValueError("cors_origins must not contain wildcard '*' or 'null'")
        return ",".join(origins)

    @model_validator(mode="after")
    def _validate_runtime_invariants(self) -> Settings:
        if self.daily_requirement_enabled and self.source_pool_max < 1:
            raise ValueError(
                "source_pool_max must be >= 1 when DAILY_REQUIREMENT_ENABLED=true"
            )
        if self.ros_legacy_sync_enabled:
            validate_ros_legacy_sync_url(self.ros_service_url)
        return self

    @property
    def effective_enable_dev_ddl(self) -> bool:
        if self.enable_dev_ddl is not None:
            return bool(self.enable_dev_ddl)
        return self.environment == "development"

    @property
    def cors_origins_list(self) -> List[str]:
        return [
            origin.strip() for origin in self.cors_origins.split(",") if origin.strip()
        ]

    @property
    def external_service_url(self) -> str:
        """Get appropriate service URL based on mock server setting"""
        return (
            self.mock_server_url if self.use_mock_server else self.flow_monitoring_url
        )

    def __repr__(self) -> str:
        return (
            f"Settings(service_name={self.service_name!r}, "
            f"environment={self.environment!r}, "
            f"raw_pool_max={self.raw_pool_max}, "
            f"sa_pool_max={self.sa_pool_max}, "
            f"source_pool_max={self.source_pool_max}, "
            f"daily_requirement_enabled={self.daily_requirement_enabled}, "
            f"ros_legacy_sync_enabled={self.ros_legacy_sync_enabled}, "
            f"enable_dev_ddl={self.effective_enable_dev_ddl})"
        )

    def __str__(self) -> str:
        return self.__repr__()

    @classmethod
    def from_monolith_config(cls, config: Mapping[str, Any]) -> Settings:
        """Construct hermetic monolith Settings with zero ambient env/dotenv bleed."""
        unknown = sorted(set(config.keys()) - _MONOLITH_ALLOWED_KEYS)
        if unknown:
            raise ValueError(
                f"Unexpected monolith ROS-GIS config keys: {unknown}"
            )
        normalized = dict(config)
        for url_key in (
            "postgres_url",
            "requirement_source_postgres_url",
            "gis_database_url",
            "redis_url",
        ):
            if url_key in normalized:
                normalized[url_key] = _unwrap_secret(normalized[url_key])

        sanitized_err: Optional[str] = None
        try:
            validated = _MonolithInitSettings(**normalized)
        except ValidationError as exc:
            sanitized_err = _sanitize_validation_error(exc)
        if sanitized_err is not None:
            raise ValueError(sanitized_err)
        if validated.ros_legacy_sync_enabled:
            validate_ros_legacy_sync_url(validated.ros_service_url)

        data = validated.model_dump(by_alias=True)
        # Preserve SecretStr objects intact for auth fields.
        for attr_name, target_key in (
            ("flow_monitoring_internal_auth", "flow_monitoring_internal_auth"),
            ("daily_requirement_manual_auth", "daily_requirement_manual_token"),
        ):
            data[target_key] = getattr(validated, attr_name)
        data["enable_dev_ddl"] = False
        return cls.model_construct(
            **{
                **cls._defaults_for_monolith(),
                **data,
            }
        )

    @classmethod
    def _defaults_for_monolith(cls) -> dict[str, Any]:
        return {
            "port": 3022,
            "host": "0.0.0.0",
            "api_prefix": "/api/v1",
            "raw_pool_min": 1,
            "source_pool_min": 1,
            "mock_server_url": "",
            "default_srid": 4326,
            "utm_zone": 48,
            "cache_ttl_seconds": 300,
            "demand_cache_ttl": 3600,
            "min_demand_m3": 100.0,
            "max_sections_per_gate": 10,
            "demand_advance_hours": 24,
            "daily_requirement_cron": "0 2 * * *",
            "daily_requirement_timezone": "Asia/Bangkok",
            "daily_requirement_horizon_days": 7,
            "daily_requirement_input_max_age_hours": 4320,
            "crop_stage_weight": 0.4,
            "moisture_deficit_weight": 0.3,
            "economic_value_weight": 0.2,
            "stress_indicator_weight": 0.1,
            "flow_monitoring_network_file": None,
            "demand_combination_strategy": "aquacrop_priority",
        }

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        populate_by_name=True,
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Lazily construct and cache standalone process Settings."""
    return Settings()


def __getattr__(name: str) -> Any:
    if name == "settings":
        return get_settings()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
