"""FastAPI dependencies for application-scoped infrastructure managers."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import TYPE_CHECKING

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.postgres.manager import PostgresManager, session_scope
from app.infrastructure.redis.manager import RedisManager

if TYPE_CHECKING:
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    from app.agent.agent_runtime import AgentFactory
    from app.dao.repository.session_history import SessionHistoryRepository


def get_postgres_manager(request: Request) -> PostgresManager:
    """Return the PostgreSQL manager created during application startup."""
    return request.app.state.postgres


def get_redis_manager(request: Request) -> RedisManager:
    """Return the Redis manager created during application startup."""
    return request.app.state.redis


def get_checkpointer(request: Request) -> AsyncPostgresSaver:
    """Return the shared LangGraph checkpointer created during startup."""
    return request.app.state.checkpointer


def get_agent_registry(request: Request) -> dict[str, AgentFactory]:
    """Return the server-side allowlist of selectable Agent factories."""
    return request.app.state.agent_registry


def get_session_history(request: Request) -> SessionHistoryRepository:
    """Return the application-wide public session history repository."""
    return request.app.state.session_history


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Provide a short-lived database session for one request."""
    async with session_scope(get_postgres_manager(request)) as session:
        yield session
