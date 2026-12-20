import asyncio
import os
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import text

from app.api.dependencies import (
    get_agent_registry,
    get_checkpointer,
    get_postgres_manager,
    get_redis_manager,
    get_session_history,
)
from app.infrastructure.postgres.manager import PostgresManager, session_scope
from app.infrastructure.postgres.settings import PostgresSettings
from app.infrastructure.redis.errors import RedisConfigError
from app.infrastructure.redis.manager import RedisManager
from app.infrastructure.redis.settings import RedisSettings


def make_postgres_settings() -> PostgresSettings:
    return PostgresSettings(
        _env_file=None,
        host="localhost",
        port=5433,
        user="test_user",
        password="test_password",
        db="test_db",
    )


def test_postgres_settings_builds_masked_async_dsn() -> None:
    settings = make_postgres_settings()

    masked_dsn = settings.dsn.render_as_string(hide_password=True)

    assert masked_dsn.startswith("postgresql+asyncpg://")
    assert "test_user" in masked_dsn
    assert "test_db" in masked_dsn
    assert "test_password" not in masked_dsn
    assert "test_password" not in repr(settings)


def test_postgres_settings_reject_invalid_port() -> None:
    with pytest.raises(ValidationError):
        PostgresSettings(
            _env_file=None,
            host="localhost",
            port=70000,
            user="test_user",
            password="test_password",
            db="test_db",
        )


def test_redis_settings_fix_db_range() -> None:
    with pytest.raises(ValidationError):
        RedisSettings(
            _env_file=None,
            password="test_password",
            default_db=16,
        )


def test_redis_manager_rejects_db_outside_fixed_range() -> None:
    redis = RedisManager(
        RedisSettings(
            _env_file=None,
            password="test_password",
            default_db=0,
        )
    )

    async def run() -> None:
        with pytest.raises(RedisConfigError):
            await redis.get_client(db=16)

    asyncio.run(run())


def test_redis_manager_reuses_one_client_per_db() -> None:
    redis = RedisManager(
        RedisSettings(
            _env_file=None,
            password="test_password",
            default_db=0,
        )
    )

    class FakeRedis:
        closed = False

        async def ping(self) -> bool:
            return True

        async def aclose(self) -> None:
            self.closed = True

    async def run() -> None:
        await redis.get_client(db=3)
        third_client = await redis.get_client(db=3)
        seventh_client = await redis.get_client(db=7)

        assert third_client is redis._clients[3]
        assert seventh_client is redis._clients[7]
        assert third_client is not seventh_client

        await redis.close()
        assert third_client.closed is True
        assert seventh_client.closed is True

    redis._create_client = lambda db: FakeRedis()  # type: ignore[method-assign]
    asyncio.run(run())


def test_dependencies_read_managers_from_app_state() -> None:
    postgres = object()
    redis = object()
    checkpointer = object()
    agent_registry = {"research": object()}
    session_history = object()
    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                postgres=postgres,
                redis=redis,
                checkpointer=checkpointer,
                agent_registry=agent_registry,
                session_history=session_history,
            )
        )
    )

    assert get_postgres_manager(request) is postgres
    assert get_redis_manager(request) is redis
    assert get_checkpointer(request) is checkpointer
    assert get_agent_registry(request) is agent_registry
    assert get_session_history(request) is session_history


@pytest.mark.integration
def test_live_postgres_and_redis_connections() -> None:
    if os.getenv("RUN_INTEGRATION_TESTS") != "1":
        pytest.skip("Set RUN_INTEGRATION_TESTS=1 to run service integration tests")

    async def run() -> None:
        postgres = PostgresManager(PostgresSettings())
        redis = RedisManager(RedisSettings())
        try:
            await postgres.connect()
            assert await postgres.ping()

            async with session_scope(postgres) as session:
                assert (await session.execute(text("SELECT 1"))).scalar_one() == 1
                schemas = set(
                    (
                        await session.execute(
                            text(
                                "SELECT schema_name "
                                "FROM information_schema.schemata "
                                "WHERE schema_name IN "
                                "('business', 'vector_store')"
                            )
                        )
                    ).scalars()
                )
                assert schemas == {"business", "vector_store"}

            assert await redis.ping(db=0)
            assert await redis.ping(db=15)
        finally:
            await redis.close()
            await postgres.close()

    asyncio.run(run())


@pytest.mark.integration
def test_live_postgres_select_1() -> None:
    """Connect to the configured PostgreSQL instance and execute SELECT 1."""
    if os.getenv("RUN_INTEGRATION_TESTS") != "1":
        pytest.skip("Set RUN_INTEGRATION_TESTS=1 to run service integration tests")

    async def run() -> None:
        postgres = PostgresManager(PostgresSettings())
        try:
            await postgres.connect()
            async with session_scope(postgres) as session:
                result = await session.execute(text("SELECT 1 AS connection_ok"))
                assert result.scalar_one() == 1
        finally:
            await postgres.close()

    asyncio.run(run())
