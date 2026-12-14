"""Application-wide LangGraph PostgreSQL checkpointer lifecycle."""

from __future__ import annotations

import asyncio

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection, sql
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.infrastructure.postgres.errors import PostgresCheckpointerError
from app.infrastructure.postgres.settings import PostgresSettings


class PostgresCheckpointerManager:
    """Own the psycopg pool and shared ``AsyncPostgresSaver`` instance."""

    def __init__(self, settings: PostgresSettings) -> None:
        self.settings = settings
        self.pool: AsyncConnectionPool | None = None
        self.checkpointer: AsyncPostgresSaver | None = None

    async def connect(self) -> None:
        """Open the checkpoint pool, verify its schema, and run migrations."""
        if self.pool is not None and self.checkpointer is not None:
            return

        pool = AsyncConnectionPool(
            conninfo=self.settings.psycopg_dsn,
            min_size=self.settings.checkpointer_pool_min_size,
            max_size=self.settings.checkpointer_pool_max_size,
            open=False,
            kwargs={
                "autocommit": True,
                "prepare_threshold": 0,
                "row_factory": dict_row,
            },
            configure=self._configure_connection,
            name="langgraph-checkpointer",
        )
        self.pool = pool

        try:
            await pool.open(
                wait=True,
                timeout=self.settings.checkpointer_connect_timeout,
            )
            await self._verify_schema()
            checkpointer = AsyncPostgresSaver(pool)
            await checkpointer.setup()
            self.checkpointer = checkpointer
        except PostgresCheckpointerError:
            await self.close()
            raise
        except BaseException as exc:
            await self.close()
            if isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt, SystemExit)):
                raise
            raise PostgresCheckpointerError(
                "PostgreSQL checkpointer initialization failed: "
                f"{self.settings.host}:{self.settings.port}/{self.settings.db}"
            ) from exc

    async def close(self) -> None:
        """Close the checkpoint pool and clear associated references."""
        pool = self.pool
        self.pool = None
        self.checkpointer = None
        if pool is not None:
            await pool.close()

    def get_checkpointer(self) -> AsyncPostgresSaver:
        """Return the initialized shared checkpointer."""
        if self.checkpointer is None:
            raise PostgresCheckpointerError("Checkpointer 尚未初始化")
        return self.checkpointer

    async def _verify_schema(self) -> None:
        if self.pool is None:
            raise PostgresCheckpointerError("Checkpointer 连接池尚未初始化")

        async with self.pool.connection() as connection:
            cursor = await connection.execute(
                "SELECT 1 AS exists FROM pg_namespace WHERE nspname = %s",
                (self.settings.checkpointer_schema,),
            )
            if await cursor.fetchone() is None:
                raise PostgresCheckpointerError(
                    "PostgreSQL checkpointer schema "
                    f'"{self.settings.checkpointer_schema}" does not exist; '
                    "run the database initialization SQL before startup"
                )

    async def _configure_connection(self, connection: AsyncConnection) -> None:
        """Pin each pooled connection to the dedicated checkpoint schema."""
        await connection.execute(
            sql.SQL("SET search_path TO {}, public").format(
                sql.Identifier(self.settings.checkpointer_schema)
            )
        )
