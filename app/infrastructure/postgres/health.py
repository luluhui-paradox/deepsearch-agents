"""PostgreSQL health checks."""

from app.infrastructure.postgres.manager import PostgresManager


async def check_postgres(postgres: PostgresManager) -> bool:
    """Run a lightweight PostgreSQL readiness check."""
    return await postgres.ping()
