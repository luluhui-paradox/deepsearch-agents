import asyncio
import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

import app.dao.repository.session_history as repository_module
from app.dao.model.session_history import SessionAgentCursor, SessionMessage
from app.dao.repository.session_history import SessionHistoryRepository
from app.infrastructure.postgres.manager import PostgresManager
from app.infrastructure.postgres.settings import PostgresSettings


class FakeScalarResult:
    def __init__(self, rows) -> None:
        self._rows = rows

    def all(self):
        return list(self._rows)


class FakeSession:
    def __init__(
        self,
        *,
        scalar_value: int | None = None,
        scalar_rows=None,
        cursor: SessionAgentCursor | None = None,
        next_sequence: int = 0,
        get_error: Exception | None = None,
        commit_error: Exception | None = None,
    ) -> None:
        self.scalar_value = scalar_value
        self.scalar_rows = scalar_rows or []
        self.cursor = cursor
        self.next_sequence = next_sequence
        self.get_error = get_error
        self.commit_error = commit_error
        self.executed: list = []
        self.added: list[object] = []
        self.committed = False
        self.rollback_called = False

    async def scalar(self, statement):
        return self.scalar_value

    async def scalars(self, statement):
        return FakeScalarResult(self.scalar_rows)

    async def execute(self, statement, params=None):
        self.executed.append((statement, params))

    def add(self, value) -> None:
        self.added.append(value)

    async def flush(self) -> None:
        for value in self.added:
            if isinstance(value, SessionMessage) and value.sequence is None:
                self.next_sequence += 1
                value.sequence = self.next_sequence
            if isinstance(value, SessionMessage) and value.created_at is None:
                value.created_at = datetime.now(UTC)

    async def get(self, _model, _identity):
        if self.get_error is not None:
            raise self.get_error
        return self.cursor

    async def commit(self) -> None:
        if self.commit_error is not None:
            raise self.commit_error
        self.committed = True

    async def rollback(self) -> None:
        self.rollback_called = True


def install_fake_session(monkeypatch, session: FakeSession) -> None:
    @asynccontextmanager
    async def fake_session_scope(_postgres):
        try:
            yield session
        except BaseException:
            await session.rollback()
            raise

    monkeypatch.setattr(
        repository_module,
        "session_scope",
        fake_session_scope,
    )


def test_session_history_tables_use_business_schema() -> None:
    assert SessionMessage.__table__.schema == "business"
    assert SessionAgentCursor.__table__.schema == "business"
    assert {column.name for column in SessionMessage.__table__.columns} >= {
        "sequence",
        "message_id",
        "session_id",
        "agent_id",
        "run_id",
        "role",
        "content",
        "created_at",
    }


def test_list_pending_messages_returns_records_after_cursor(monkeypatch) -> None:
    created_at = datetime.now(UTC)
    rows = [
        SessionMessage(
            sequence=5,
            message_id=uuid4(),
            session_id="session-a",
            agent_id="database",
            run_id=uuid4(),
            role="user",
            content="上一问",
            created_at=created_at,
        ),
        SessionMessage(
            sequence=6,
            message_id=uuid4(),
            session_id="session-a",
            agent_id="database",
            run_id=uuid4(),
            role="assistant",
            content="上一答",
            created_at=created_at,
        ),
    ]
    fake_session = FakeSession(scalar_value=4, scalar_rows=rows)
    install_fake_session(monkeypatch, fake_session)

    records = asyncio.run(
        SessionHistoryRepository(object()).list_pending_messages(
            "session-a",
            "research",
        )
    )

    assert [record.sequence for record in records] == [5, 6]
    assert [record.role for record in records] == ["user", "assistant"]
    assert [record.content for record in records] == ["上一问", "上一答"]


def test_record_turn_advances_cursor_only_to_consumed_messages(monkeypatch) -> None:
    fake_session = FakeSession(next_sequence=7)
    install_fake_session(monkeypatch, fake_session)
    repository = SessionHistoryRepository(object())
    run_id = uuid4()
    user_message_id = uuid4()
    assistant_message_id = uuid4()

    user_record, assistant_record = asyncio.run(
        repository.record_turn(
            session_id="session-a",
            agent_id="research",
            run_id=run_id,
            user_message_id=user_message_id,
            user_content="查询行业趋势",
            assistant_message_id=assistant_message_id,
            assistant_content="最终报告",
            consumed_through_sequence=6,
        )
    )

    assert user_record.sequence == 8
    assert assistant_record.sequence == 9
    assert user_record.role == "user"
    assert assistant_record.role == "assistant"
    assert fake_session.committed is True

    messages = [
        value for value in fake_session.added if isinstance(value, SessionMessage)
    ]
    cursors = [
        value for value in fake_session.added if isinstance(value, SessionAgentCursor)
    ]
    assert [message.role for message in messages] == ["user", "assistant"]
    assert len(cursors) == 1
    assert cursors[0].last_consumed_sequence == 6
    assert fake_session.executed
    assert fake_session.executed[0][1] == {"session_id": "session-a"}


def test_record_turn_does_not_consume_own_messages(monkeypatch) -> None:
    fake_session = FakeSession()
    install_fake_session(monkeypatch, fake_session)

    asyncio.run(
        SessionHistoryRepository(object()).record_turn(
            session_id="session-a",
            agent_id="research",
            run_id=uuid4(),
            user_message_id=uuid4(),
            user_content="问题",
            assistant_message_id=uuid4(),
            assistant_content="回答",
            consumed_through_sequence=0,
        )
    )

    cursors = [
        value for value in fake_session.added if isinstance(value, SessionAgentCursor)
    ]
    assert cursors == []
    assert fake_session.committed is True


def test_record_turn_updates_existing_cursor(monkeypatch) -> None:
    existing_cursor = SessionAgentCursor(
        session_id="session-a",
        agent_id="research",
        last_consumed_sequence=7,
    )
    fake_session = FakeSession(
        cursor=existing_cursor,
        next_sequence=7,
    )
    install_fake_session(monkeypatch, fake_session)

    asyncio.run(
        SessionHistoryRepository(object()).record_turn(
            session_id="session-a",
            agent_id="research",
            run_id=uuid4(),
            user_message_id=uuid4(),
            user_content="问题",
            assistant_message_id=uuid4(),
            assistant_content="回答",
            consumed_through_sequence=8,
        )
    )

    assert existing_cursor.last_consumed_sequence == 8


def test_record_turn_rolls_back_when_cursor_update_fails(monkeypatch) -> None:
    fake_session = FakeSession(get_error=RuntimeError("cursor read failed"))
    install_fake_session(monkeypatch, fake_session)

    with pytest.raises(RuntimeError, match="cursor read failed"):
        asyncio.run(
            SessionHistoryRepository(object()).record_turn(
                session_id="session-a",
                agent_id="research",
                run_id=uuid4(),
                user_message_id=uuid4(),
                user_content="问题",
                assistant_message_id=uuid4(),
                assistant_content="回答",
                consumed_through_sequence=4,
            )
        )

    assert fake_session.rollback_called is True
    assert fake_session.committed is False


@pytest.mark.integration
def test_live_session_history_repository_roundtrip() -> None:
    if os.getenv("RUN_INTEGRATION_TESTS") != "1":
        pytest.skip("Set RUN_INTEGRATION_TESTS=1 to run service integration tests")

    settings = PostgresSettings()
    session_id = f"history-{uuid4()}"

    async def run() -> None:
        postgres = PostgresManager(settings)
        await postgres.connect()
        try:
            repository = SessionHistoryRepository(postgres)
            await repository.ensure_schema()

            assert await repository.list_messages(session_id) == []

            first_run = uuid4()
            first_user_id = uuid4()
            first_assistant_id = uuid4()
            await repository.record_turn(
                session_id=session_id,
                agent_id="research",
                run_id=first_run,
                user_message_id=first_user_id,
                user_content="第一问",
                assistant_message_id=first_assistant_id,
                assistant_content="研究回答",
                consumed_through_sequence=0,
            )

            assert (
                await repository.list_pending_messages(
                    session_id,
                    "research",
                )
                == []
            )
            database_pending = await repository.list_pending_messages(
                session_id,
                "database",
            )
            assert [message.content for message in database_pending] == [
                "第一问",
                "研究回答",
            ]

            second_run = uuid4()
            await repository.record_turn(
                session_id=session_id,
                agent_id="database",
                run_id=second_run,
                user_message_id=uuid4(),
                user_content="第二问",
                assistant_message_id=uuid4(),
                assistant_content="数据库回答",
                consumed_through_sequence=database_pending[-1].sequence,
            )

            research_pending = await repository.list_pending_messages(
                session_id,
                "research",
            )
            assert [message.content for message in research_pending] == [
                "第二问",
                "数据库回答",
            ]
            all_messages = await repository.list_messages(session_id)
            assert [message.content for message in all_messages] == [
                "第一问",
                "研究回答",
                "第二问",
                "数据库回答",
            ]
            assert [message.role for message in all_messages] == [
                "user",
                "assistant",
                "user",
                "assistant",
            ]

            async with postgres.engine.connect() as connection:
                business_tables = set(
                    (
                        await connection.execute(
                            text(
                                "SELECT tablename FROM pg_tables "
                                "WHERE schemaname = 'business'"
                            )
                        )
                    ).scalars()
                )
                assert {
                    "session_messages",
                    "session_agent_cursors",
                }.issubset(business_tables)

                misplaced = (
                    await connection.execute(
                        text(
                            "SELECT count(*) FROM pg_tables "
                            "WHERE tablename IN ("
                            "'session_messages', 'session_agent_cursors'"
                            ") AND schemaname <> 'business'"
                        )
                    )
                ).scalar_one()
                assert misplaced == 0
        finally:
            await postgres.close()

    asyncio.run(run())


@pytest.mark.integration
def test_two_workers_do_not_skip_other_agent_messages() -> None:
    if os.getenv("RUN_INTEGRATION_TESTS") != "1":
        pytest.skip("Set RUN_INTEGRATION_TESTS=1 to run service integration tests")

    settings = PostgresSettings()
    session_id = f"concurrent-{uuid4().hex}"

    async def run() -> None:
        postgres_a = PostgresManager(settings)
        postgres_b = PostgresManager(settings)
        await postgres_a.connect()
        await postgres_b.connect()
        try:
            repository_a = SessionHistoryRepository(postgres_a)
            repository_b = SessionHistoryRepository(postgres_b)
            await repository_a.ensure_schema()

            b_committed = asyncio.Event()
            a_consumed_through: dict[str, int] = {}

            async def worker_a() -> None:
                pending = await repository_a.list_pending_messages(
                    session_id,
                    "research",
                )
                a_consumed_through["sequence"] = pending[-1].sequence if pending else 0
                await b_committed.wait()
                await repository_a.record_turn(
                    session_id=session_id,
                    agent_id="research",
                    run_id=uuid4(),
                    user_message_id=uuid4(),
                    user_content="A 的问题",
                    assistant_message_id=uuid4(),
                    assistant_content="research:A 的问题",
                    consumed_through_sequence=a_consumed_through["sequence"],
                )

            async def worker_b() -> None:
                await repository_b.record_turn(
                    session_id=session_id,
                    agent_id="database",
                    run_id=uuid4(),
                    user_message_id=uuid4(),
                    user_content="B 的问题",
                    assistant_message_id=uuid4(),
                    assistant_content="database:B 的问题",
                    consumed_through_sequence=0,
                )
                b_committed.set()

            await asyncio.gather(worker_a(), worker_b())

            all_messages = await repository_a.list_messages(session_id)
            assert [message.agent_id for message in all_messages] == [
                "database",
                "database",
                "research",
                "research",
            ]

            research_pending = await repository_a.list_pending_messages(
                session_id,
                "research",
            )
            assert [message.content for message in research_pending] == [
                "B 的问题",
                "database:B 的问题",
            ]
            database_pending = await repository_b.list_pending_messages(
                session_id,
                "database",
            )
            assert [message.content for message in database_pending] == [
                "A 的问题",
                "research:A 的问题",
            ]
        finally:
            await postgres_b.close()
            await postgres_a.close()

    asyncio.run(run())


@pytest.mark.integration
def test_live_record_turn_rolls_back_on_write_failure() -> None:
    if os.getenv("RUN_INTEGRATION_TESTS") != "1":
        pytest.skip("Set RUN_INTEGRATION_TESTS=1 to run service integration tests")

    settings = PostgresSettings()
    session_id = f"rollback-{uuid4().hex}"

    async def run() -> None:
        postgres = PostgresManager(settings)
        await postgres.connect()
        try:
            repository = SessionHistoryRepository(postgres)
            await repository.ensure_schema()
            duplicate_message_id = uuid4()

            with pytest.raises(IntegrityError):
                await repository.record_turn(
                    session_id=session_id,
                    agent_id="research",
                    run_id=uuid4(),
                    user_message_id=duplicate_message_id,
                    user_content="不应被提交的问题",
                    assistant_message_id=duplicate_message_id,
                    assistant_content="不应被提交的回答",
                    consumed_through_sequence=0,
                )

            assert await repository.list_messages(session_id) == []
            async with postgres.engine.connect() as connection:
                cursor_count = (
                    await connection.execute(
                        text(
                            "SELECT count(*) FROM business.session_agent_cursors "
                            "WHERE session_id = :session_id"
                        ),
                        {"session_id": session_id},
                    )
                ).scalar_one()
                assert cursor_count == 0
        finally:
            await postgres.close()

    asyncio.run(run())
