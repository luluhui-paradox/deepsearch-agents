"""PostgreSQL connection configuration."""

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class PostgresSettings(BaseSettings):
    """Validated PostgreSQL settings loaded from POSTGRES_* variables."""

    model_config = SettingsConfigDict(
        env_prefix="POSTGRES_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    host: str = "localhost"
    port: int = Field(default=5432, ge=1, le=65535)
    user: str
    password: SecretStr
    db: str = "deepsearch_db"

    pool_size: int = Field(default=5, ge=1)
    max_overflow: int = Field(default=10, ge=0)
    pool_timeout: int = Field(default=30, gt=0)
    pool_recycle: int = Field(default=1800, gt=0)
    connect_timeout: int = Field(default=5, gt=0)
    command_timeout: int = Field(default=30, gt=0)
    statement_timeout_ms: int = Field(default=30000, gt=0)
    echo: bool = False

    @property
    def dsn(self) -> URL:
        """Build an async SQLAlchemy URL without duplicating credentials in env."""
        return URL.create(
            drivername="postgresql+asyncpg",
            username=self.user,
            password=self.password.get_secret_value(),
            host=self.host,
            port=self.port,
            database=self.db,
        )

    @property
    def connect_args(self) -> dict[str, object]:
        """Driver and PostgreSQL session settings."""
        return {
            "timeout": self.connect_timeout,
            "command_timeout": self.command_timeout,
            "server_settings": {
                "application_name": "deepsearch-agents",
                "statement_timeout": str(self.statement_timeout_ms),
                "idle_in_transaction_session_timeout": "30000",
            },
        }
