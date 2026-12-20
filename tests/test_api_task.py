import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

import app.api.server as server_module
from app.dao.repository.session_history import SessionHistoryMessage


def make_request(
    *,
    agent_registry: dict,
    checkpointer: object,
    session_history: object | None = None,
):
    return SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                agent_registry=agent_registry,
                checkpointer=checkpointer,
                session_history=session_history or object(),
            )
        )
    )


def test_task_request_defaults_to_research_agent() -> None:
    payload = server_module.TaskRequest(query="查询行业趋势")

    assert payload.agent_id == "research"
    assert payload.thread_id is None


@pytest.mark.parametrize(
    "thread_id",
    ["../escape", "abc/def", "abc\\def", "a b", "..", "x" * 129],
)
def test_task_request_rejects_unsafe_thread_id(thread_id: str) -> None:
    with pytest.raises(ValidationError):
        server_module.TaskRequest(query="查询", thread_id=thread_id)


@pytest.mark.parametrize(
    "thread_id",
    [
        "550e8400-e29b-41d4-a716-446655440000",
        "manual-1730000000000-ab12cd",
        "session_A-1",
    ],
)
def test_task_request_accepts_safe_thread_id(thread_id: str) -> None:
    payload = server_module.TaskRequest(query="查询", thread_id=thread_id)

    assert payload.thread_id == thread_id


def test_run_task_rejects_unknown_agent() -> None:
    request = make_request(agent_registry={"research": object()}, checkpointer=object())

    async def run() -> None:
        with pytest.raises(HTTPException) as exc_info:
            await server_module.run_task(
                server_module.TaskRequest(
                    query="查询",
                    thread_id="thread-unknown",
                    agent_id="unknown",
                ),
                request,
            )

        assert exc_info.value.status_code == 400
        assert exc_info.value.detail == "不支持的 Agent"
        assert "thread-unknown" not in server_module.active_tasks

    asyncio.run(run())


def test_run_task_only_compiles_selected_factory_and_skips_broken_agent(
    monkeypatch,
) -> None:
    called = {"research": 0, "broken": 0}

    def research_factory(_checkpointer):
        called["research"] += 1
        return object()

    def broken_factory(_checkpointer):
        called["broken"] += 1
        raise AssertionError("unselected factory must not be called")

    registry = {
        "research": research_factory,
        "broken": broken_factory,
    }
    request = make_request(agent_registry=registry, checkpointer=object())

    async def fake_run_deep_agent(
        _query,
        _thread_id,
        _agent_id,
        agent_factory,
        shared_checkpointer,
        _history,
    ):
        agent_factory(shared_checkpointer)

    monkeypatch.setattr(
        server_module,
        "run_deep_agent",
        fake_run_deep_agent,
    )

    async def run() -> None:
        await server_module.run_task(
            server_module.TaskRequest(
                query="只选择 research",
                thread_id="thread-selected",
            ),
            request,
        )
        task = server_module.active_tasks["thread-selected"]
        await task

    asyncio.run(run())
    server_module.active_tasks.pop("thread-selected", None)
    assert called == {"research": 1, "broken": 0}


def test_run_task_submits_background_task_without_creating_graph(
    monkeypatch,
) -> None:
    def factory(_checkpointer):
        raise AssertionError("HTTP request must not compile the Agent graph")

    registry = {"research": factory}
    checkpointer = object()
    session_history = object()
    request = make_request(
        agent_registry=registry,
        checkpointer=checkpointer,
        session_history=session_history,
    )
    captured: dict = {}

    async def fake_run_deep_agent(
        query,
        thread_id,
        agent_id,
        agent_factory,
        shared_checkpointer,
        history,
    ):
        captured["run"] = (
            query,
            thread_id,
            agent_id,
            agent_factory,
            shared_checkpointer,
            history,
        )

    monkeypatch.setattr(
        server_module,
        "run_deep_agent",
        fake_run_deep_agent,
    )

    async def run() -> None:
        response = await server_module.run_task(
            server_module.TaskRequest(
                query="查询行业趋势",
                thread_id="thread-known",
            ),
            request,
        )
        task = server_module.active_tasks["thread-known"]
        await task

        assert response == {
            "status": "started",
            "thread_id": "thread-known",
        }
        assert captured["run"] == (
            "查询行业趋势",
            "thread-known",
            "research",
            factory,
            checkpointer,
            session_history,
        )

    asyncio.run(run())
    assert "thread-known" not in server_module.active_tasks


def test_run_task_cancels_previous_task_for_same_session(monkeypatch) -> None:
    request = make_request(agent_registry={"research": object()}, checkpointer=object())
    started = asyncio.Event()

    async def old_run() -> None:
        started.set()
        await asyncio.Event().wait()

    async def fake_run_deep_agent(*_args):
        return None

    monkeypatch.setattr(
        server_module,
        "run_deep_agent",
        fake_run_deep_agent,
    )

    async def run() -> None:
        old_task = asyncio.create_task(old_run())
        await started.wait()
        server_module.active_tasks["thread-replace"] = old_task

        await server_module.run_task(
            server_module.TaskRequest(
                query="新任务",
                thread_id="thread-replace",
            ),
            request,
        )
        await asyncio.sleep(0)

        assert old_task.cancelled()
        new_task = server_module.active_tasks.get("thread-replace")
        if new_task is not None:
            await new_task

    asyncio.run(run())


def test_list_session_messages_returns_public_history() -> None:
    message_id = uuid4()
    run_id = uuid4()
    created_at = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)
    record = SessionHistoryMessage(
        sequence=1,
        message_id=message_id,
        session_id="thread-history",
        agent_id="research",
        run_id=run_id,
        role="user",
        content="查询行业趋势",
        created_at=created_at,
    )

    class FakeHistory:
        async def list_messages(self, session_id: str):
            assert session_id == "thread-history"
            return [record]

    request = make_request(
        agent_registry={},
        checkpointer=object(),
        session_history=FakeHistory(),
    )

    response = asyncio.run(
        server_module.list_session_messages("thread-history", request)
    )

    assert response.session_id == "thread-history"
    assert len(response.messages) == 1
    item = response.messages[0]
    assert item.sequence == 1
    assert item.message_id == message_id
    assert item.agent_id == "research"
    assert item.role == "user"
    assert item.content == "查询行业趋势"


def test_upload_rejects_unsafe_thread_id() -> None:
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(
            server_module.upload_files(
                files=[],
                thread_id="../escape",
            )
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "无效的 thread_id"


@pytest.mark.parametrize("thread_id", ["../escape", "abc/def"])
def test_session_routes_reject_unsafe_thread_id(thread_id: str) -> None:
    request = make_request(agent_registry={}, checkpointer=object())

    with pytest.raises(HTTPException) as history_error:
        asyncio.run(server_module.list_session_messages(thread_id, request))
    assert history_error.value.status_code == 400

    with pytest.raises(HTTPException) as cancel_error:
        asyncio.run(server_module.cancel_task(thread_id))
    assert cancel_error.value.status_code == 400


def test_lifespan_creates_history_repository_and_closes_resources(
    monkeypatch,
) -> None:
    events: list[str] = []
    checkpointer = object()
    settings = SimpleNamespace(
        host="localhost",
        port=5433,
        db="deepsearch_db",
        checkpointer_schema="checkpoint",
    )

    class FakePostgres:
        def __init__(self, _settings):
            self.settings = settings

        async def connect(self) -> None:
            events.append("postgres.connect")

        async def close(self) -> None:
            events.append("postgres.close")

    class FakeRedis:
        def __init__(self, _settings):
            pass

        async def connect(self) -> None:
            events.append("redis.connect")

        async def close(self) -> None:
            events.append("redis.close")

    class FakeCheckpointerManager:
        def __init__(self, _settings):
            pass

        async def connect(self) -> None:
            events.append("checkpointer.connect")

        async def close(self) -> None:
            events.append("checkpointer.close")

        def get_checkpointer(self):
            return checkpointer

    class FakeSessionHistoryRepository:
        def __init__(self, postgres):
            self.postgres = postgres

        async def ensure_schema(self) -> None:
            events.append("session_history.ensure_schema")

    monkeypatch.setattr(server_module, "PostgresSettings", lambda: settings)
    monkeypatch.setattr(server_module, "RedisSettings", lambda: settings)
    monkeypatch.setattr(server_module, "PostgresManager", FakePostgres)
    monkeypatch.setattr(server_module, "RedisManager", FakeRedis)
    monkeypatch.setattr(
        server_module,
        "PostgresCheckpointerManager",
        FakeCheckpointerManager,
    )
    monkeypatch.setattr(
        server_module,
        "SessionHistoryRepository",
        FakeSessionHistoryRepository,
    )

    fake_app = SimpleNamespace(state=SimpleNamespace())

    async def run() -> None:
        async with server_module.lifespan(fake_app):
            assert events == [
                "postgres.connect",
                "session_history.ensure_schema",
                "redis.connect",
                "checkpointer.connect",
            ]
            assert fake_app.state.checkpointer is checkpointer
            assert fake_app.state.agent_registry is server_module.AGENT_REGISTRY
            assert isinstance(
                fake_app.state.session_history,
                FakeSessionHistoryRepository,
            )

        assert events == [
            "postgres.connect",
            "session_history.ensure_schema",
            "redis.connect",
            "checkpointer.connect",
            "checkpointer.close",
            "redis.close",
            "postgres.close",
        ]

    asyncio.run(run())
