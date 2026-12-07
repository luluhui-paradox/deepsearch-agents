"""FastAPI dependencies for application-scoped infrastructure managers."""

from collections.abc import AsyncIterator

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.postgres.manager import PostgresManager, session_scope
from app.infrastructure.redis.manager import RedisManager


def get_postgres_manager(request: Request) -> PostgresManager:
    """Return the PostgreSQL manager created during application startup."""
    return request.app.state.postgres


def get_redis_manager(request: Request) -> RedisManager:
    """Return the Redis manager created during application startup."""
    return request.app.state.redis


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Provide a short-lived database session for one request."""
    async with session_scope(get_postgres_manager(request)) as session:
        yield session
