"""Redis connection configuration."""

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class RedisSettings(BaseSettings):
    """Validated Redis settings loaded from REDIS_* variables."""

    model_config = SettingsConfigDict(
        env_prefix="REDIS_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    host: str = "localhost"
    port: int = Field(default=6379, ge=1, le=65535)
    password: SecretStr
    default_db: int = Field(default=0, ge=0, le=15)

    connect_timeout: float = Field(default=3, gt=0)
    socket_timeout: float = Field(default=3, gt=0)
    pool_max_connections_per_db: int = Field(default=5, ge=1)
    health_check_interval: int = Field(default=30, ge=0)
