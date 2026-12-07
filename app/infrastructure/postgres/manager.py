"""PostgreSQL engine, session factory, and lifecycle management."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.infrastructure.postgres.errors import PostgresConnectionError
from app.infrastructure.postgres.settings import PostgresSettings


class PostgresManager:
    """Own the application-wide PostgreSQL engine and session factory."""

    def __init__(self, settings: PostgresSettings) -> None:
        self.settings = settings
        self.engine: AsyncEngine = create_async_engine(
            settings.dsn,
            pool_size=settings.pool_size,
            max_overflow=settings.max_overflow,
            pool_timeout=settings.pool_timeout,
            pool_recycle=settings.pool_recycle,
            pool_pre_ping=True,
            echo=settings.echo,
            connect_args=settings.connect_args,
        )
        self.session_factory = async_sessionmaker(
            bind=self.engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )

    async def connect(self) -> None:
        """Verify that PostgreSQL is reachable before serving requests."""
        try:
            await self._check_connection()
        except Exception as exc:
            await self.close()
            raise PostgresConnectionError(
                "PostgreSQL connection failed: "
                f"{self.settings.host}:{self.settings.port}/{self.settings.db}"
            ) from exc

    async def close(self) -> None:
        """Dispose the connection pool."""
        await self.engine.dispose()

    async def ping(self) -> bool:
        """Return whether a simple query can be executed."""
        try:
            await self._check_connection()
        except Exception:  # noqa: BLE001 - readiness must not leak driver errors
            return False
        return True

    def session(self) -> AsyncSession:
        """Create a new request-scoped session."""
        return self.session_factory()

    async def _check_connection(self) -> None:
        async with self.engine.connect() as connection:
            await connection.execute(text("SELECT 1"))


@asynccontextmanager
async def session_scope(
    postgres: PostgresManager,
) -> AsyncIterator[AsyncSession]:
    """Provide a short-lived session and roll back on failure."""
    async with postgres.session() as session:
        try:
            yield session
        except BaseException:
            await session.rollback()
            raise
