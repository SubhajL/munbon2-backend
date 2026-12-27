from __future__ import annotations

from functools import lru_cache
import ipaddress
import socket
from typing import Any, List, Mapping, Optional
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_BFF_SELF_LOOP_PORTS = frozenset({3002, 3022, 4002})
_BFF_INTERNAL_HOSTS = frozenset(
    {
        "ros-gis.internal",
        "bff.internal",
        "scheduler.internal",
        "flow.internal",
    }
)

_MONOLITH_ALLOWED_KEYS = frozenset(
    {
        "service_name",
        "environment",
        "log_level",
        "cors_origins",
        "postgres_url",
        "timescale_url",
        "gis_database_url",
        "redis_url",
        "db_pool_max_size",
        "sa_pool_max",
        "flow_monitoring_url",
        "scheduler_url",
        "ros_service_url",
        "ros_upstream_url",
        "gis_service_url",
        "weather_api_url",
        "weather_service_url",
        "awd_control_url",
        "sensor_data_url",
        "flow_monitoring_internal_auth",
        "bff_legacy_sync_enabled",
        "bff_daily_demand_scheduler_enabled",
        "planning_depth_writes_enabled",
        "use_mock_server",
    }
)


def _unwrap_secret(val: Any) -> Any:
    if isinstance(val, SecretStr):
        return val.get_secret_value()
    return val


def _has_control_chars(raw: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw)


def _is_loopback_or_unspecified(host: str) -> bool:
    normalized = host.strip().lower().rstrip(".").strip("[]")
    if normalized in ("localhost", "ip6-localhost", "ip6-loopback"):
        return True
    try:
        ip = ipaddress.ip_address(normalized)
        return ip.is_loopback or ip.is_unspecified
    except ValueError:
        pass
    try:
        packed = socket.inet_aton(normalized)
        ip4 = ipaddress.IPv4Address(packed)
        return ip4.is_loopback or ip4.is_unspecified
    except OSError:
        return False


def validate_bff_legacy_sync_url(raw_url: Any) -> str:
    """Validate an enabled legacy ROS sync target URL (fails closed on self-loops/bad URLs)."""
    if not isinstance(raw_url, str) or _has_control_chars(raw_url):
        raise ValueError("Legacy ROS sync URL is invalid")
    stripped = raw_url.strip()
    if not stripped:
        raise ValueError("Legacy ROS sync URL must be configured when sync is enabled")
    try:
        parsed = urlsplit(stripped)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Legacy ROS sync URL is malformed") from exc
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("Legacy ROS sync URL must be an absolute http(s) URL without userinfo")
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("Legacy ROS sync URL port is out of range")
    try:
        ascii_host = parsed.hostname.encode("idna").decode("ascii").lower().rstrip(".")
    except UnicodeError as exc:
        raise ValueError("Legacy ROS sync URL hostname is invalid") from exc
    if ascii_host in _BFF_INTERNAL_HOSTS:
        raise ValueError("Legacy ROS sync URL must not target internal monolith services")
    if _is_loopback_or_unspecified(ascii_host) and port in _BFF_SELF_LOOP_PORTS:
        raise ValueError("Legacy ROS sync URL must not target BFF self-loop ports")
    return stripped.rstrip("/")


def _sanitize_validation_error(exc: ValidationError) -> str:
    items: list[str] = []
    for err in exc.errors():
        loc = err.get("loc", ())
        first = str(loc[0]) if loc else "config"
        # Never echo arbitrary unknown key names (they could carry secrets).
        safe_field = first if first in _MONOLITH_ALLOWED_KEYS else "unknown_field"
        err_type = str(err.get("type", "invalid"))
        items.append(f"{safe_field}:{err_type}")
    return f"Invalid monolith BFF configuration ({', '.join(items)})"


def _validate_cors_origins_value(raw: str, environment: str) -> list[str]:
    origins = [origin.strip() for origin in raw.split(",") if origin.strip()]
    if not origins:
        raise ValueError("CORS_ORIGINS must include at least one explicit origin.")
    if any(origin.lower() == "null" for origin in origins):
        raise ValueError("CORS_ORIGINS cannot include 'null'.")
    if environment != "development" and "*" in origins:
        raise ValueError(
            "CORS wildcard (*) is not allowed outside development. "
            "Set CORS_ORIGINS to explicit domain list."
        )
    return origins


class _MonolithInitSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    service_name: str = "bff-water-planning"
    environment: str = "production"
    log_level: str = "INFO"
    cors_origins: str
    postgres_url: str
    timescale_url: str
    gis_database_url: Optional[str] = None
    redis_url: str
    db_pool_max_size: int = Field(ge=1)
    sa_pool_max: int = Field(ge=1)
    flow_monitoring_url: str
    scheduler_url: str
    ros_service_url: str
    ros_upstream_url: str = ""
    gis_service_url: str = ""
    weather_api_url: str = ""
    weather_service_url: str = ""
    awd_control_url: str = ""
    sensor_data_url: str = ""
    flow_monitoring_internal_auth: Optional[SecretStr] = None
    bff_legacy_sync_enabled: bool = False
    bff_daily_demand_scheduler_enabled: bool = False
    planning_depth_writes_enabled: str = "false"
    use_mock_server: bool = False

    @field_validator("planning_depth_writes_enabled")
    @classmethod
    def _validate_planning_writes(cls, v: str) -> str:
        if v not in ("true", "false"):
            raise ValueError("planning_depth_writes_enabled must be lowercase 'true' or 'false'")
        return v

    @field_validator("flow_monitoring_internal_auth", mode="before")
    @classmethod
    def _normalize_flow_auth(cls, v: Any) -> Any:
        if isinstance(v, str):
            stripped = v.strip()
            return stripped or None
        if isinstance(v, SecretStr) and not v.get_secret_value().strip():
            return None
        return v

    @field_validator(
        "postgres_url",
        "timescale_url",
        "gis_database_url",
        "redis_url",
        "flow_monitoring_url",
        "scheduler_url",
        "ros_service_url",
        "ros_upstream_url",
        "gis_service_url",
        "weather_api_url",
        "weather_service_url",
        "awd_control_url",
        "sensor_data_url",
    )
    @classmethod
    def _reject_url_control_chars(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        if _has_control_chars(v):
            raise ValueError("URL must not contain control characters")
        return v.strip()

    @field_validator("postgres_url", "timescale_url", "redis_url", "flow_monitoring_url", "scheduler_url", "ros_service_url")
    @classmethod
    def _require_non_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("required URL must not be empty")
        return v


class Settings(BaseSettings):
    # Service Configuration
    service_name: str = "bff-water-planning"
    port: int = 4002
    host: str = "0.0.0.0"
    environment: str = Field(default="development", env="ENVIRONMENT")
    log_level: str = Field(default="INFO", env="LOG_LEVEL")

    # API Configuration
    api_prefix: str = "/api/v1"
    cors_origins: str = Field(env="CORS_ORIGINS")

    # Database Connections
    postgres_url: str = Field(
        default="postgresql://postgres:postgres@localhost:5434/munbon_dev",
        env="POSTGRES_URL",
    )
    timescale_url: Optional[str] = Field(default=None, env="TIMESCALE_URL")
    gis_database_url: Optional[str] = Field(default=None, env="GIS_DATABASE_URL")
    redis_url: str = Field(
        default="redis://localhost:6379/2",
        env="REDIS_URL",
    )

    # External Service URLs
    flow_monitoring_url: str = Field(
        default="http://localhost:3014",
        env="FLOW_MONITORING_URL",
    )
    scheduler_url: str = Field(
        default="http://localhost:3021",
        env="SCHEDULER_URL",
    )
    planning_depth_writes_enabled: str = Field(
        default="false",
        env="PLANNING_DEPTH_WRITES_ENABLED",
    )
    planning_depth_write_limit: int = Field(
        default=10,
        gt=0,
        env="PLANNING_DEPTH_WRITE_LIMIT",
    )
    planning_depth_write_window_seconds: int = Field(
        default=300,
        gt=0,
        env="PLANNING_DEPTH_WRITE_WINDOW_SECONDS",
    )
    ros_service_url: str = Field(
        default="http://localhost:3047",
        env="ROS_SERVICE_URL",
    )
    ros_upstream_url: str = Field(
        default="",
        env="ROS_UPSTREAM_URL",
    )
    gis_service_url: str = Field(
        default="http://localhost:3007",
        env="GIS_SERVICE_URL",
    )
    weather_api_url: str = Field(
        default="https://api.weather.example.com",
        env="WEATHER_API_URL",
    )
    weather_service_url: str = Field(
        default="http://localhost:3006",
        env="WEATHER_SERVICE_URL",
    )
    awd_control_url: str = Field(
        default="http://localhost:3013",
        env="AWD_CONTROL_URL",
    )
    sensor_data_url: str = Field(
        default="http://localhost:3003",
        env="SENSOR_DATA_URL",
    )

    # Mock server for development
    use_mock_server: bool = Field(default=False, env="USE_MOCK_SERVER")
    mock_server_url: str = Field(
        default="http://localhost:3099",
        env="MOCK_SERVER_URL",
    )
    bff_legacy_sync_enabled: bool = Field(
        default=False,
        validation_alias="BFF_LEGACY_SYNC_ENABLED",
    )
    bff_daily_demand_scheduler_enabled: bool = Field(
        default=False,
        validation_alias="BFF_DAILY_DEMAND_SCHEDULER_ENABLED",
    )
    flow_monitoring_internal_auth: Optional[SecretStr] = Field(
        default=None,
        validation_alias="FLOW_MONITORING_INTERNAL_TOKEN",
    )

    @field_validator("flow_monitoring_internal_auth", mode="before")
    @classmethod
    def normalize_flow_internal_auth(cls, v):
        if isinstance(v, str) and not v.strip():
            return None
        return v

    # Spatial Configuration
    default_srid: int = 4326
    utm_zone: int = 48

    # Database Pool Configuration
    db_pool_min_size: int = Field(default=10, env="DB_POOL_MIN_SIZE")
    db_pool_max_size: int = Field(default=20, env="DB_POOL_MAX_SIZE")
    sa_pool_max: Optional[int] = Field(default=None, env="SA_POOL_MAX")
    db_pool_max_queries: int = Field(default=50000, env="DB_POOL_MAX_QUERIES")
    db_pool_max_inactive_connection_lifetime: int = Field(
        default=300, env="DB_POOL_MAX_INACTIVE_LIFETIME"
    )

    # Cache Configuration
    cache_ttl_seconds: int = 300
    demand_cache_ttl: int = 3600

    # Demand Aggregation Settings
    min_demand_m3: float = 100
    max_sections_per_gate: int = 10
    demand_advance_hours: int = 24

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

    # Readiness upstream-probe timeouts (PR 4.4a-2)
    upstream_probe_connect_timeout_seconds: float = Field(
        default=2.0, env="UPSTREAM_PROBE_CONNECT_TIMEOUT_SECONDS"
    )
    upstream_probe_read_timeout_seconds: float = Field(
        default=3.0, env="UPSTREAM_PROBE_READ_TIMEOUT_SECONDS"
    )
    upstream_probe_total_timeout_seconds: float = Field(
        default=5.0, env="UPSTREAM_PROBE_TOTAL_TIMEOUT_SECONDS"
    )

    @property
    def effective_legacy_ros_url(self) -> str:
        """Resolve legacy ROS sync destination without conflating internal ROS-GIS."""
        upstream = (self.ros_upstream_url or "").strip()
        if upstream:
            return upstream
        return (self.ros_service_url or "").strip()

    @property
    def cors_origins_list(self) -> List[str]:
        return _validate_cors_origins_value(self.cors_origins, self.environment)

    @property
    def external_service_url(self) -> str:
        return self.mock_server_url if self.use_mock_server else self.flow_monitoring_url

    def __repr__(self) -> str:
        return (
            f"Settings(service_name={self.service_name!r}, "
            f"environment={self.environment!r}, "
            f"db_pool_max_size={self.db_pool_max_size}, "
            f"sa_pool_max={self.sa_pool_max}, "
            f"bff_legacy_sync_enabled={self.bff_legacy_sync_enabled}, "
            f"bff_daily_demand_scheduler_enabled={self.bff_daily_demand_scheduler_enabled})"
        )

    def __str__(self) -> str:
        return self.__repr__()

    @classmethod
    def from_monolith_config(cls, config: Mapping[str, Any]) -> Settings:
        """Construct hermetic monolith Settings with zero ambient env/dotenv bleed."""
        raw_keys = set(config.keys())
        if raw_keys - _MONOLITH_ALLOWED_KEYS:
            raise ValueError("Invalid monolith BFF configuration (unexpected keys)")

        normalized = dict(config)
        for url_key in ("postgres_url", "timescale_url", "gis_database_url", "redis_url"):
            if url_key in normalized:
                normalized[url_key] = _unwrap_secret(normalized[url_key])

        sanitized_err: Optional[str] = None
        try:
            validated = _MonolithInitSettings(**normalized)
            _validate_cors_origins_value(validated.cors_origins, validated.environment)
            if validated.bff_legacy_sync_enabled:
                validate_bff_legacy_sync_url(validated.ros_upstream_url)
        except ValidationError as exc:
            sanitized_err = _sanitize_validation_error(exc)
        except ValueError as exc:
            sanitized_err = str(exc)
        if sanitized_err is not None:
            raise ValueError(sanitized_err) from None

        data = validated.model_dump()
        data["flow_monitoring_internal_auth"] = validated.flow_monitoring_internal_auth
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
            "planning_depth_write_limit": 10,
            "planning_depth_write_window_seconds": 300,
            "mock_server_url": "",
            "default_srid": 4326,
            "utm_zone": 48,
            "db_pool_min_size": 1,
            "db_pool_max_queries": 50000,
            "db_pool_max_inactive_connection_lifetime": 300,
            "cache_ttl_seconds": 300,
            "demand_cache_ttl": 3600,
            "min_demand_m3": 100.0,
            "max_sections_per_gate": 10,
            "demand_advance_hours": 24,
            "crop_stage_weight": 0.4,
            "moisture_deficit_weight": 0.3,
            "economic_value_weight": 0.2,
            "stress_indicator_weight": 0.1,
            "flow_monitoring_network_file": None,
            "demand_combination_strategy": "aquacrop_priority",
            "upstream_probe_connect_timeout_seconds": 2.0,
            "upstream_probe_read_timeout_seconds": 3.0,
            "upstream_probe_total_timeout_seconds": 5.0,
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


__all__ = ["Settings", "get_settings", "validate_bff_legacy_sync_url"]
