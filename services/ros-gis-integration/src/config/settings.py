from typing import List, Optional
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field, SecretStr, field_validator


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

    # Database Connections
    postgres_url: str = Field(
        default="postgresql://postgres:postgres@localhost:5434/munbon_dev",
        env="POSTGRES_URL",
    )
    requirement_source_postgres_url: Optional[str] = Field(
        default=None,
        env="REQUIREMENT_SOURCE_POSTGRES_URL",
    )
    redis_url: str = Field(default="redis://localhost:6379/2", env="REDIS_URL")

    # External Service URLs
    flow_monitoring_url: str = Field(
        default="http://localhost:3011", env="FLOW_MONITORING_URL"
    )
    scheduler_url: str = Field(default="http://localhost:3021", env="SCHEDULER_URL")
    ros_service_url: str = Field(
        default="http://localhost:3047", env="ROS_SERVICE_URL"  # Correct ROS port
    )
    gis_service_url: str = Field(
        default="http://localhost:3007",  # GIS service correct port
        env="GIS_SERVICE_URL",
    )
    weather_api_url: str = Field(
        default="https://api.weather.example.com", env="WEATHER_API_URL"
    )

    # Mock server for development
    use_mock_server: bool = Field(default=False, env="USE_MOCK_SERVER")
    mock_server_url: str = Field(default="http://localhost:3099", env="MOCK_SERVER_URL")

    # Spatial Configuration
    default_srid: int = 4326  # WGS84
    utm_zone: int = 48  # Thailand UTM Zone

    # Cache Configuration
    cache_ttl_seconds: int = 300  # 5 minutes
    demand_cache_ttl: int = 3600  # 1 hour

    # Demand Aggregation Settings
    min_demand_m3: float = 100  # Minimum demand to process
    max_sections_per_gate: int = 10  # Maximum sections sharing a gate
    demand_advance_hours: int = 24  # Submit demands 24hrs in advance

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

    @field_validator("cors_origins")
    @classmethod
    def _validate_cors_origins(cls, value: str) -> str:
        origins = [item.strip() for item in value.split(",") if item.strip()]
        for origin in origins:
            if origin == "*" or origin.lower() == "null":
                raise ValueError("cors_origins must not contain wildcard '*' or 'null'")
        return ",".join(origins)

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

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", case_sensitive=False, extra="ignore"
    )


settings = Settings()
