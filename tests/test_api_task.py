import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import app.api.server as server_module


def make_request(*, agent_registry: dict, checkpointer: object):
    return SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                agent_registry=agent_registry,
                checkpointer=checkpointer,
            )
        )
    )


def test_task_request_defaults_to_research_agent() -> None:
    payload = server_module.TaskRequest(query="查询行业趋势")

    assert payload.agent_id == "research"
    assert payload.thread_id is None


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


def test_run_task_builds_session_graph_and_passes_selected_agent(
    monkeypatch,
) -> None:
    registry = {"research": object()}
    checkpointer = object()
    request = make_request(
        agent_registry=registry,
        checkpointer=checkpointer,
    )
    compiled_graph = object()
    captured: dict = {}

    def fake_create_session_graph(agent_registry, shared_checkpointer):
        captured["registry"] = agent_registry
        captured["checkpointer"] = shared_checkpointer
        return compiled_graph

    async def fake_run_deep_agent(query, thread_id, agent_id, graph):
        captured["run"] = (query, thread_id, agent_id, graph)

    monkeypatch.setattr(
        server_module,
        "create_session_graph",
        fake_create_session_graph,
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
        server_module.active_tasks.pop("thread-known", None)

        assert response == {
            "status": "started",
            "thread_id": "thread-known",
        }
        assert captured["registry"] is registry
        assert captured["checkpointer"] is checkpointer
        assert captured["run"] == (
            "查询行业趋势",
            "thread-known",
            "research",
            compiled_graph,
        )

    asyncio.run(run())


def test_lifespan_creates_and_closes_checkpointer_in_order(monkeypatch) -> None:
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

    monkeypatch.setattr(server_module, "PostgresManager", FakePostgres)
    monkeypatch.setattr(server_module, "RedisManager", FakeRedis)
    monkeypatch.setattr(
        server_module,
        "PostgresCheckpointerManager",
        FakeCheckpointerManager,
    )

    fake_app = SimpleNamespace(state=SimpleNamespace())

    async def run() -> None:
        async with server_module.lifespan(fake_app):
            assert events == [
                "postgres.connect",
                "redis.connect",
                "checkpointer.connect",
            ]
            assert fake_app.state.checkpointer is checkpointer
            assert fake_app.state.agent_registry is server_module.AGENT_REGISTRY

        assert events == [
            "postgres.connect",
            "redis.connect",
            "checkpointer.connect",
            "checkpointer.close",
            "redis.close",
            "postgres.close",
        ]

    asyncio.run(run())
