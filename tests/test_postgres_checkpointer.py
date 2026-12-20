import asyncio
import os
from typing import Annotated, TypedDict
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from psycopg.rows import dict_row
from pydantic import ValidationError
from sqlalchemy import text

import app.infrastructure.postgres.checkpointer as checkpointer_module
from app.agent.agent_runtime import build_checkpoint_thread_id
from app.infrastructure.postgres.checkpointer import PostgresCheckpointerManager
from app.infrastructure.postgres.errors import PostgresCheckpointerError
from app.infrastructure.postgres.manager import PostgresManager
from app.infrastructure.postgres.settings import PostgresSettings


def make_settings(**overrides) -> PostgresSettings:
    values = {
        "_env_file": None,
        "host": "localhost",
        "port": 5433,
        "user": "test_user",
        "password": "test@password",
        "db": "test_db",
    }
    values.update(overrides)
    return PostgresSettings(**values)


def test_postgres_settings_builds_psycopg_dsn_without_masking_for_driver() -> None:
    settings = make_settings()

    assert settings.psycopg_dsn == (
        "postgresql://test_user:test%40password@localhost:5433/test_db"
    )
    assert "test@password" not in repr(settings)
    assert settings.checkpointer_schema == "checkpoint"
    assert settings.checkpointer_pool_min_size == 1
    assert settings.checkpointer_pool_max_size == 5


@pytest.mark.parametrize(
    "schema",
    ["checkpoint;drop", "checkpoint-schema", "Checkpoint", ""],
)
def test_postgres_settings_reject_unsafe_checkpointer_schema(schema: str) -> None:
    with pytest.raises(ValidationError):
        make_settings(checkpointer_schema=schema)


def test_postgres_settings_reject_invalid_checkpointer_pool_bounds() -> None:
    with pytest.raises(ValidationError):
        make_settings(
            checkpointer_pool_min_size=6,
            checkpointer_pool_max_size=5,
        )


class FakeConnection:
    def __init__(self, *, schema_exists: bool = True) -> None:
        self.queries: list[str] = []
        self.schema_exists = schema_exists

    async def execute(self, query, params=None) -> "FakeCursor":
        rendered = query.as_string(None) if hasattr(query, "as_string") else str(query)
        self.queries.append(rendered)
        return FakeCursor({"exists": 1} if self.schema_exists else None)


class FakeCursor:
    def __init__(self, row: dict | None) -> None:
        self.row = row

    async def fetchone(self) -> dict | None:
        return self.row


class FakeConnectionContext:
    def __init__(self, connection: FakeConnection) -> None:
        self.connection = connection

    async def __aenter__(self) -> FakeConnection:
        return self.connection

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        return False


class FakePool:
    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.connection_obj = FakeConnection()
        self.open_kwargs: dict | None = None
        self.close_calls = 0
        self.fail_open: Exception | None = None

    async def open(self, **kwargs) -> None:
        self.open_kwargs = kwargs
        if self.fail_open is not None:
            raise self.fail_open

    def connection(self) -> FakeConnectionContext:
        return FakeConnectionContext(self.connection_obj)

    async def close(self) -> None:
        self.close_calls += 1


class FakeSaver:
    def __init__(self, pool: FakePool) -> None:
        self.pool = pool
        self.setup_called = False
        self.fail_setup: Exception | None = None

    async def setup(self) -> None:
        if self.fail_setup is not None:
            raise self.fail_setup
        self.setup_called = True


def install_fake_checkpointer(monkeypatch) -> dict:
    created: dict = {}

    def fake_pool_factory(**kwargs):
        pool = FakePool(**kwargs)
        created["pool"] = pool
        return pool

    def fake_saver_factory(pool):
        saver = FakeSaver(pool)
        created["saver"] = saver
        return saver

    monkeypatch.setattr(
        checkpointer_module,
        "AsyncConnectionPool",
        fake_pool_factory,
    )
    monkeypatch.setattr(
        checkpointer_module,
        "AsyncPostgresSaver",
        fake_saver_factory,
    )
    return created


def test_checkpointer_manager_requires_initialization() -> None:
    manager = PostgresCheckpointerManager(make_settings())

    with pytest.raises(PostgresCheckpointerError, match="尚未初始化"):
        manager.get_checkpointer()


def test_checkpointer_manager_connects_verifies_schema_and_closes(
    monkeypatch,
) -> None:
    created = install_fake_checkpointer(monkeypatch)
    settings = make_settings()
    manager = PostgresCheckpointerManager(settings)

    asyncio.run(manager.connect())

    pool: FakePool = created["pool"]
    saver: FakeSaver = created["saver"]
    assert pool.kwargs["conninfo"] == settings.psycopg_dsn
    assert pool.kwargs["min_size"] == 1
    assert pool.kwargs["max_size"] == 5
    assert pool.kwargs["open"] is False
    assert pool.kwargs["kwargs"] == {
        "autocommit": True,
        "prepare_threshold": 0,
        "row_factory": dict_row,
    }
    assert pool.open_kwargs == {"wait": True, "timeout": 10.0}
    assert pool.connection_obj.queries == [
        "SELECT 1 AS exists FROM pg_namespace WHERE nspname = %s"
    ]
    assert saver.setup_called is True
    assert manager.get_checkpointer() is saver

    configured_connection = FakeConnection()
    asyncio.run(pool.kwargs["configure"](configured_connection))
    assert configured_connection.queries == ['SET search_path TO "checkpoint", public']

    asyncio.run(manager.close())
    assert pool.close_calls == 1
    assert manager.pool is None
    assert manager.checkpointer is None
    with pytest.raises(PostgresCheckpointerError, match="尚未初始化"):
        manager.get_checkpointer()


def test_checkpointer_manager_rejects_missing_schema(monkeypatch) -> None:
    created = install_fake_checkpointer(monkeypatch)
    manager = PostgresCheckpointerManager(make_settings())
    original_pool_factory = checkpointer_module.AsyncConnectionPool

    def fake_pool_factory(**kwargs):
        pool = original_pool_factory(**kwargs)
        pool.connection_obj = FakeConnection(schema_exists=False)
        return pool

    monkeypatch.setattr(
        checkpointer_module,
        "AsyncConnectionPool",
        fake_pool_factory,
    )

    with pytest.raises(
        PostgresCheckpointerError,
        match="checkpoint.*does not exist",
    ):
        asyncio.run(manager.connect())

    pool: FakePool = created["pool"]
    assert pool.close_calls == 1
    assert "saver" not in created
    assert manager.pool is None
    assert manager.checkpointer is None


@pytest.mark.parametrize("failure_stage", ["open", "setup"])
def test_checkpointer_manager_closes_pool_on_connect_failure(
    monkeypatch,
    failure_stage: str,
) -> None:
    created = install_fake_checkpointer(monkeypatch)
    settings = make_settings(password="super-secret-password")
    manager = PostgresCheckpointerManager(settings)

    original_pool_factory = checkpointer_module.AsyncConnectionPool
    original_saver_factory = checkpointer_module.AsyncPostgresSaver

    def fake_pool_factory(**kwargs):
        pool = original_pool_factory(**kwargs)
        if failure_stage == "open":
            pool.fail_open = RuntimeError(
                f"connection failed with {settings.password.get_secret_value()}"
            )
        return pool

    def fake_saver_factory(pool):
        saver = original_saver_factory(pool)
        if failure_stage == "setup":
            saver.fail_setup = RuntimeError(
                f"setup failed with {settings.password.get_secret_value()}"
            )
        return saver

    monkeypatch.setattr(
        checkpointer_module,
        "AsyncConnectionPool",
        fake_pool_factory,
    )
    monkeypatch.setattr(
        checkpointer_module,
        "AsyncPostgresSaver",
        fake_saver_factory,
    )

    with pytest.raises(PostgresCheckpointerError) as exc_info:
        asyncio.run(manager.connect())

    pool: FakePool = created["pool"]
    message = str(exc_info.value)
    assert pool.close_calls == 1
    assert manager.pool is None
    assert manager.checkpointer is None
    assert settings.host in message
    assert settings.db in message
    assert settings.password.get_secret_value() not in message


@pytest.mark.integration
def test_live_checkpointer_persists_state_in_checkpoint_schema() -> None:
    if os.getenv("RUN_INTEGRATION_TESTS") != "1":
        pytest.skip("Set RUN_INTEGRATION_TESTS=1 to run service integration tests")

    settings = PostgresSettings()
    session_id = f"integration-{uuid4()}"
    research_config = {
        "configurable": {
            "thread_id": build_checkpoint_thread_id(session_id, "research"),
        }
    }
    database_config = {
        "configurable": {
            "thread_id": build_checkpoint_thread_id(session_id, "database"),
        }
    }

    class IntegrationAgentState(TypedDict):
        messages: Annotated[list[AnyMessage], add_messages]

    def agent_factory(tag: str):
        def factory(checkpointer):
            async def respond(state: IntegrationAgentState):
                last_text = state["messages"][-1].content
                return {"messages": [AIMessage(content=f"{tag}:{last_text}")]}

            graph = StateGraph(IntegrationAgentState)
            graph.add_node("respond", respond)
            graph.add_edge(START, "respond")
            graph.add_edge("respond", END)
            return graph.compile(checkpointer=checkpointer)

        return factory

    registry = {
        "research": agent_factory("research"),
        "database": agent_factory("database"),
    }

    async def run() -> None:
        postgres = PostgresManager(settings)
        checkpointer_manager = PostgresCheckpointerManager(settings)
        await postgres.connect()
        await checkpointer_manager.connect()
        try:
            async with checkpointer_manager.pool.connection() as connection:
                cursor = await connection.execute("SHOW search_path")
                row = await cursor.fetchone()
                assert (
                    row["search_path"].split(",")[0].strip().strip('"')
                    == settings.checkpointer_schema
                )

            async with postgres.engine.connect() as connection:
                current_schema = (
                    await connection.execute(text("SELECT current_schema()"))
                ).scalar_one()
                assert current_schema != settings.checkpointer_schema

                tables = set(
                    (
                        await connection.execute(
                            text(
                                "SELECT tablename FROM pg_tables "
                                "WHERE schemaname = :schema"
                            ),
                            {"schema": settings.checkpointer_schema},
                        )
                    ).scalars()
                )
                assert {
                    "checkpoints",
                    "checkpoint_blobs",
                    "checkpoint_writes",
                    "checkpoint_migrations",
                }.issubset(tables)

                misplaced = (
                    await connection.execute(
                        text(
                            "SELECT count(*) FROM pg_tables "
                            "WHERE tablename IN ("
                            "'checkpoints', 'checkpoint_blobs', "
                            "'checkpoint_writes', 'checkpoint_migrations'"
                            ") AND schemaname <> :schema"
                        ),
                        {"schema": settings.checkpointer_schema},
                    )
                ).scalar_one()
                assert misplaced == 0

            checkpointer = checkpointer_manager.get_checkpointer()
            research_graph = registry["research"](checkpointer)
            database_graph = registry["database"](checkpointer)
            await research_graph.ainvoke(
                {"messages": [HumanMessage(content="persisted")]},
                research_config,
            )
            await database_graph.ainvoke(
                {"messages": [HumanMessage(content="switched")]},
                database_config,
            )
        finally:
            await checkpointer_manager.close()
            await postgres.close()

        reopened_postgres = PostgresManager(settings)
        reopened_checkpointer = PostgresCheckpointerManager(settings)
        await reopened_postgres.connect()
        await reopened_checkpointer.connect()
        try:
            reopened_checkpointer_instance = reopened_checkpointer.get_checkpointer()
            reopened_research = registry["research"](reopened_checkpointer_instance)
            reopened_database = registry["database"](reopened_checkpointer_instance)

            research_snapshot = await reopened_research.aget_state(research_config)
            database_snapshot = await reopened_database.aget_state(database_config)
            assert [
                message.content for message in research_snapshot.values["messages"]
            ] == ["persisted", "research:persisted"]
            assert [
                message.content for message in database_snapshot.values["messages"]
            ] == ["switched", "database:switched"]

            namespaces: set[str] = set()
            async for checkpoint in reopened_checkpointer_instance.alist(
                research_config
            ):
                namespaces.add(
                    checkpoint.config["configurable"].get("checkpoint_ns", "")
                )
            assert namespaces == {""}
        finally:
            await reopened_checkpointer.close()
            await reopened_postgres.close()

    asyncio.run(run())
