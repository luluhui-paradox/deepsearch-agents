import asyncio
import os
import threading
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Annotated, TypedDict
from uuid import UUID, uuid4

import pytest
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages

import app.agent.agent_runtime as agent_runtime_module
import app.agent.research_agent as research_agent_module
from app.agent.agent_runtime import UnknownAgentError
from app.dao.repository.session_history import (
    SessionHistoryMessage,
    SessionHistoryRepository,
)
from app.infrastructure.postgres.checkpointer import PostgresCheckpointerManager
from app.infrastructure.postgres.manager import PostgresManager
from app.infrastructure.postgres.settings import PostgresSettings


class FakeManager:
    def __init__(self, timeline: list[str] | None = None) -> None:
        self.events: list[tuple[str, str, str, dict]] = []
        self.timeline = timeline if timeline is not None else []

    def publish(
        self,
        thread_id: str,
        event_type: str,
        message: str,
        data: dict | None = None,
    ) -> None:
        self.events.append((thread_id, event_type, message, data or {}))
        self.timeline.append(f"event:{event_type}")


class FakeGraph:
    def __init__(self, final_answer: str, *, cancelled: bool = False) -> None:
        self.final_answer = final_answer
        self.cancelled = cancelled
        self.inputs: list[dict] = []
        self.configs: list[dict] = []

    async def astream_events(self, input_state, config, version):
        self.inputs.append(input_state)
        self.configs.append(config)
        assert version == "v2"

        if self.cancelled:
            raise asyncio.CancelledError

        yield {
            "event": "on_tool_start",
            "name": "task",
            "run_id": "task-run",
            "parent_ids": ["root-run"],
            "metadata": {"lc_agent_name": "主智能体"},
            "data": {
                "input": {
                    "subagent_type": "网络搜索助手",
                    "description": "查询行业趋势",
                }
            },
        }
        yield {
            "event": "on_tool_end",
            "name": "task",
            "run_id": "task-run",
            "parent_ids": ["root-run"],
            "metadata": {"lc_agent_name": "主智能体"},
            "data": {"output": "趋势查询结果"},
        }

    async def aget_state(self, config):
        assert config == self.configs[-1]
        return SimpleNamespace(
            values={
                "messages": [
                    *self.inputs[-1]["messages"],
                    AIMessage(content=self.final_answer),
                ]
            }
        )


class FakeSessionHistory:
    def __init__(
        self,
        pending: list[SessionHistoryMessage] | None = None,
        timeline: list[str] | None = None,
    ) -> None:
        self.pending = pending or []
        self.timeline = timeline if timeline is not None else []
        self.pending_calls: list[tuple[str, str]] = []
        self.records: list[dict] = []

    async def list_pending_messages(
        self,
        session_id: str,
        agent_id: str,
    ) -> list[SessionHistoryMessage]:
        self.pending_calls.append((session_id, agent_id))
        return list(self.pending)

    async def record_turn(self, **kwargs):
        self.timeline.append("history:record_turn")
        self.records.append(kwargs)
        return (), ()


def make_history_message(
    role: str,
    content: str,
    *,
    sequence: int = 1,
) -> SessionHistoryMessage:
    return SessionHistoryMessage(
        sequence=sequence,
        message_id=uuid4(),
        session_id="session-a",
        agent_id="research",
        run_id=uuid4(),
        role=role,
        content=content,
        created_at=datetime.now(UTC),
    )


def test_resolve_agent_factory_and_checkpoint_key() -> None:
    factory = object()
    registry = {"research": factory}

    assert agent_runtime_module.resolve_agent_factory(registry, "research") is factory
    with pytest.raises(UnknownAgentError, match="不支持的 Agent"):
        agent_runtime_module.resolve_agent_factory(registry, "unknown")
    with pytest.raises(UnknownAgentError, match="不支持的 Agent"):
        agent_runtime_module.resolve_agent_factory(registry, "Bad:ID")

    assert (
        agent_runtime_module.build_checkpoint_thread_id(
            "session-a",
            "research",
        )
        == "agent:research:session-a"
    )
    assert agent_runtime_module.build_checkpoint_thread_id(
        "session-a",
        "database",
    ) != agent_runtime_module.build_checkpoint_thread_id("session-a", "research")

    with pytest.raises(ValueError, match="thread_id"):
        agent_runtime_module.build_checkpoint_thread_id("", "research")
    with pytest.raises(ValueError, match="thread_id"):
        agent_runtime_module.build_checkpoint_thread_id("../escape", "research")
    with pytest.raises(ValueError, match="agent_id"):
        agent_runtime_module.build_checkpoint_thread_id("session-a", "invalid:id")


def test_create_research_agent_passes_shared_checkpointer(monkeypatch) -> None:
    checkpointer = InMemorySaver()
    sentinel = object()
    captured: dict = {}

    monkeypatch.setattr(
        research_agent_module,
        "_load_research_components",
        lambda: {
            "model": object(),
            "system_prompt": "research",
            "tools": [],
            "subagents": [],
        },
    )

    def fake_create_deep_agent(**kwargs):
        captured.update(kwargs)
        return sentinel

    monkeypatch.setattr(
        research_agent_module,
        "create_deep_agent",
        fake_create_deep_agent,
    )

    result = research_agent_module.create_research_agent(checkpointer)

    assert result is sentinel
    assert captured["checkpointer"] is checkpointer
    assert captured["name"] == "research"
    assert agent_runtime_module.AGENT_REGISTRY == {
        "research": research_agent_module.create_research_agent
    }


def test_run_deep_agent_creates_graph_in_background_and_records_history(
    monkeypatch,
    tmp_path,
) -> None:
    timeline: list[str] = []
    fake_manager = FakeManager(timeline)
    history_user = make_history_message("user", "上一问", sequence=1)
    history_assistant = make_history_message(
        "assistant",
        "上一答",
        sequence=2,
    )
    session_history = FakeSessionHistory(
        pending=[history_user, history_assistant],
        timeline=timeline,
    )
    fake_graph = FakeGraph("最终趋势报告")
    checkpointer = object()
    factory_calls: list[tuple[object, int]] = []

    def factory(shared_checkpointer):
        factory_calls.append((shared_checkpointer, threading.get_ident()))
        return fake_graph

    monkeypatch.setattr(agent_runtime_module, "manager", fake_manager)
    monkeypatch.setattr(agent_runtime_module, "project_root_path", tmp_path)
    caller_thread_id = threading.get_ident()

    asyncio.run(
        agent_runtime_module.run_deep_agent(
            "查询行业趋势",
            "test-thread",
            "research",
            factory,
            checkpointer,
            session_history,
        )
    )

    assert factory_calls[0][0] is checkpointer
    assert factory_calls[0][1] != caller_thread_id
    assert session_history.pending_calls == [("test-thread", "research")]

    input_state = fake_graph.inputs[0]
    assert list(input_state) == ["messages"]
    messages = input_state["messages"]
    assert len(messages) == 3
    assert messages[0].id == str(history_user.message_id)
    assert messages[0].content == "上一问"
    assert messages[1].id == str(history_assistant.message_id)
    assert messages[1].content == "上一答"
    assert "查询行业趋势" in messages[2].content
    assert "工作环境指令" in messages[2].content

    config = fake_graph.configs[0]
    assert config["configurable"] == {"thread_id": "agent:research:test-thread"}
    assert config["metadata"]["session_id"] == "test-thread"
    assert config["metadata"]["agent_id"] == "research"
    run_id = UUID(config["metadata"]["run_id"])

    assert len(session_history.records) == 1
    record = session_history.records[0]
    assert record["session_id"] == "test-thread"
    assert record["agent_id"] == "research"
    assert record["run_id"] == run_id
    assert record["user_content"] == "查询行业趋势"
    assert record["assistant_content"] == "最终趋势报告"
    assert record["user_message_id"] == UUID(messages[2].id)
    assert record["assistant_message_id"] != record["user_message_id"]
    assert record["consumed_through_sequence"] == history_assistant.sequence

    assert [event[1] for event in fake_manager.events] == [
        "session_created",
        "assistant_call",
        "assistant_complete",
        "task_result",
    ]
    assert timeline.index("history:record_turn") < timeline.index("event:task_result")
    result_data = fake_manager.events[-1][3]
    assert result_data == {
        "result": "最终趋势报告",
        "agent_id": "research",
        "run_id": str(run_id),
    }
    assert (tmp_path / "output" / "session_test-thread").is_dir()


def test_run_deep_agent_does_not_record_cancelled_or_failed_turns(
    monkeypatch,
    tmp_path,
) -> None:
    fake_manager = FakeManager()
    session_history = FakeSessionHistory()
    cancelled_graph = FakeGraph("", cancelled=True)

    monkeypatch.setattr(agent_runtime_module, "manager", fake_manager)
    monkeypatch.setattr(agent_runtime_module, "project_root_path", tmp_path)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            agent_runtime_module.run_deep_agent(
                "取消任务",
                "cancel-thread",
                "research",
                lambda _checkpointer: cancelled_graph,
                object(),
                session_history,
            )
        )

    assert [event[1] for event in fake_manager.events] == [
        "session_created",
        "task_cancelled",
    ]
    assert session_history.records == []

    fake_manager.events.clear()

    def broken_factory(_checkpointer):
        raise RuntimeError("factory failed")

    asyncio.run(
        agent_runtime_module.run_deep_agent(
            "失败任务",
            "error-thread",
            "research",
            broken_factory,
            object(),
            session_history,
        )
    )

    assert [event[1] for event in fake_manager.events] == [
        "session_created",
        "error",
    ]
    assert session_history.records == []


def test_run_deep_agent_rejects_unsafe_session_before_creating_paths(
    monkeypatch,
    tmp_path,
) -> None:
    fake_manager = FakeManager()
    session_history = FakeSessionHistory()
    monkeypatch.setattr(agent_runtime_module, "manager", fake_manager)
    monkeypatch.setattr(agent_runtime_module, "project_root_path", tmp_path)

    asyncio.run(
        agent_runtime_module.run_deep_agent(
            "危险路径",
            "../escape",
            "research",
            lambda _checkpointer: FakeGraph("never"),
            object(),
            session_history,
        )
    )

    assert [event[1] for event in fake_manager.events] == ["error"]
    assert not (tmp_path / "output").exists()
    assert not (tmp_path.parent / "escape").exists()
    assert session_history.records == []


def test_graph_construction_does_not_block_event_loop(
    monkeypatch,
    tmp_path,
) -> None:
    fake_manager = FakeManager()
    session_history = FakeSessionHistory()
    entered_at: list[float] = []
    entered = threading.Event()
    release = threading.Event()

    def blocking_factory(_checkpointer):
        entered_at.append(time.monotonic())
        entered.set()
        assert release.wait(timeout=2)
        return FakeGraph("后台构建完成")

    monkeypatch.setattr(agent_runtime_module, "manager", fake_manager)
    monkeypatch.setattr(agent_runtime_module, "project_root_path", tmp_path)

    async def run() -> None:
        task = asyncio.create_task(
            agent_runtime_module.run_deep_agent(
                "检查事件循环",
                "loop-responsive",
                "research",
                blocking_factory,
                object(),
                session_history,
            )
        )
        heartbeat_stop = asyncio.Event()
        heartbeat_ticks = 0

        async def heartbeat() -> None:
            nonlocal heartbeat_ticks
            while not heartbeat_stop.is_set():
                heartbeat_ticks += 1
                await asyncio.sleep(0.005)

        heartbeat_task = asyncio.create_task(heartbeat())
        try:
            while not entered.is_set():
                await asyncio.sleep(0.005)

            # The factory is blocked in a worker; the event loop must stay responsive.
            assert time.monotonic() - entered_at[0] < 0.5
            ticks_before = heartbeat_ticks
            await asyncio.sleep(0.03)
            assert heartbeat_ticks > ticks_before
            assert not release.is_set()
        finally:
            release.set()
            await asyncio.wait_for(task, timeout=1)
            heartbeat_stop.set()
            await heartbeat_task

    asyncio.run(run())
    assert session_history.records


def test_run_deep_agent_publishes_error_when_history_commit_fails(
    monkeypatch,
    tmp_path,
) -> None:
    class FailingHistory(FakeSessionHistory):
        async def record_turn(self, **_kwargs):
            raise RuntimeError("history commit failed")

    fake_manager = FakeManager()
    monkeypatch.setattr(agent_runtime_module, "manager", fake_manager)
    monkeypatch.setattr(agent_runtime_module, "project_root_path", tmp_path)

    asyncio.run(
        agent_runtime_module.run_deep_agent(
            "历史提交失败",
            "history-error",
            "research",
            lambda _checkpointer: FakeGraph("结果不会发布"),
            object(),
            FailingHistory(),
        )
    )

    event_types = [event[1] for event in fake_manager.events]
    assert event_types == [
        "session_created",
        "assistant_call",
        "assistant_complete",
        "error",
    ]
    assert "task_result" not in event_types


class AgentGraphState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]


def make_direct_agent_factory(tag: str, graphs: dict[str, object]):
    def factory(checkpointer):
        async def respond(state: AgentGraphState):
            query = str(state["messages"][-1].content).split("\n", 1)[0]
            return {"messages": [AIMessage(content=f"{tag}:{query}")]}

        graph = StateGraph(AgentGraphState)
        graph.add_node("respond", respond)
        graph.add_edge(START, "respond")
        graph.add_edge("respond", END)
        compiled = graph.compile(checkpointer=checkpointer)
        graphs[tag] = compiled
        return compiled

    return factory


class InMemorySessionHistory:
    def __init__(self) -> None:
        self.records: list[SessionHistoryMessage] = []
        self.cursors: dict[tuple[str, str], int] = {}
        self.pending_calls: list[tuple[str, str, list[str]]] = []

    async def list_pending_messages(
        self,
        session_id: str,
        agent_id: str,
    ) -> list[SessionHistoryMessage]:
        cursor = self.cursors.get((session_id, agent_id), 0)
        pending = [
            message
            for message in self.records
            if message.session_id == session_id
            and message.agent_id != agent_id
            and message.sequence > cursor
        ]
        self.pending_calls.append(
            (session_id, agent_id, [message.content for message in pending])
        )
        return pending

    async def record_turn(self, **kwargs):
        user_sequence = len(self.records) + 1
        user_message = SessionHistoryMessage(
            sequence=user_sequence,
            message_id=kwargs["user_message_id"],
            session_id=kwargs["session_id"],
            agent_id=kwargs["agent_id"],
            run_id=kwargs["run_id"],
            role="user",
            content=kwargs["user_content"],
            created_at=datetime.now(UTC),
        )
        assistant_message = SessionHistoryMessage(
            sequence=user_sequence + 1,
            message_id=kwargs["assistant_message_id"],
            session_id=kwargs["session_id"],
            agent_id=kwargs["agent_id"],
            run_id=kwargs["run_id"],
            role="assistant",
            content=kwargs["assistant_content"],
            created_at=datetime.now(UTC),
        )
        self.records.extend([user_message, assistant_message])
        consumed_through = kwargs.get("consumed_through_sequence", 0)
        cursor_key = (kwargs["session_id"], kwargs["agent_id"])
        if consumed_through > self.cursors.get(cursor_key, 0):
            self.cursors[cursor_key] = consumed_through
        return user_message, assistant_message


def test_direct_agents_isolate_private_context_and_share_public_history(
    monkeypatch,
    tmp_path,
) -> None:
    fake_manager = FakeManager()
    history = InMemorySessionHistory()
    checkpointer = InMemorySaver()
    graphs: dict[str, object] = {}
    factories = {
        "research": make_direct_agent_factory("research", graphs),
        "database": make_direct_agent_factory("database", graphs),
    }

    monkeypatch.setattr(agent_runtime_module, "manager", fake_manager)
    monkeypatch.setattr(agent_runtime_module, "project_root_path", tmp_path)

    async def run() -> None:
        await agent_runtime_module.run_deep_agent(
            "第一问",
            "session-a",
            "research",
            factories["research"],
            checkpointer,
            history,
        )
        await agent_runtime_module.run_deep_agent(
            "第二问",
            "session-a",
            "database",
            factories["database"],
            checkpointer,
            history,
        )
        await agent_runtime_module.run_deep_agent(
            "第三问",
            "session-a",
            "research",
            factories["research"],
            checkpointer,
            history,
        )

        assert history.pending_calls == [
            ("session-a", "research", []),
            ("session-a", "database", ["第一问", "research:第一问"]),
            ("session-a", "research", ["第二问", "database:第二问"]),
        ]

        research_state = await graphs["research"].aget_state(
            {
                "configurable": {
                    "thread_id": "agent:research:session-a",
                }
            }
        )
        database_state = await graphs["database"].aget_state(
            {
                "configurable": {
                    "thread_id": "agent:database:session-a",
                }
            }
        )

        research_contents = [
            message.content for message in research_state.values["messages"]
        ]
        database_contents = [
            message.content for message in database_state.values["messages"]
        ]
        assert research_contents[0].startswith("第一问")
        assert research_contents[1] == "research:第一问"
        assert research_contents[2:4] == ["第二问", "database:第二问"]
        assert research_contents[-1].startswith("research:第三问")
        assert database_contents[0:2] == ["第一问", "research:第一问"]
        assert database_contents[-1].startswith("database:第二问")

    asyncio.run(run())


def test_internal_subagent_generates_nested_namespace() -> None:
    checkpointer = InMemorySaver()

    async def child_respond(_state: AgentGraphState):
        return {"messages": [AIMessage(content="内部子智能体结果")]}

    child = StateGraph(AgentGraphState)
    child.add_node("child", child_respond)
    child.add_edge(START, "child")
    child.add_edge("child", END)

    parent = StateGraph(AgentGraphState)
    parent.add_node("internal_subagent", child.compile())
    parent.add_edge(START, "internal_subagent")
    parent.add_edge("internal_subagent", END)
    compiled = parent.compile(checkpointer=checkpointer)
    config = {
        "configurable": {
            "thread_id": agent_runtime_module.build_checkpoint_thread_id(
                "session-a",
                "research",
            )
        }
    }

    async def run() -> None:
        await compiled.ainvoke(
            {"messages": [HumanMessage(content="调用内部子智能体")]},
            config,
        )
        namespaces: set[str] = set()
        async for checkpoint in checkpointer.alist(config):
            namespaces.add(checkpoint.config["configurable"].get("checkpoint_ns", ""))

        assert "" in namespaces
        assert any(
            namespace.startswith("internal_subagent") for namespace in namespaces
        )

    asyncio.run(run())


@pytest.mark.integration
def test_live_research_database_research_chain(
    monkeypatch,
    tmp_path,
) -> None:
    if os.getenv("RUN_INTEGRATION_TESTS") != "1":
        pytest.skip("Set RUN_INTEGRATION_TESTS=1 to run service integration tests")

    settings = PostgresSettings()
    session_id = f"chain-{uuid4().hex}"
    fake_manager = FakeManager()
    graphs: dict[str, object] = {}
    factories = {
        "research": make_direct_agent_factory("research", graphs),
        "database": make_direct_agent_factory("database", graphs),
    }
    monkeypatch.setattr(agent_runtime_module, "manager", fake_manager)
    monkeypatch.setattr(agent_runtime_module, "project_root_path", tmp_path)

    async def run() -> None:
        postgres = PostgresManager(settings)
        checkpointer_manager = PostgresCheckpointerManager(settings)
        await postgres.connect()
        await checkpointer_manager.connect()
        try:
            history = SessionHistoryRepository(postgres)
            await history.ensure_schema()
            checkpointer = checkpointer_manager.get_checkpointer()

            await agent_runtime_module.run_deep_agent(
                "第一问",
                session_id,
                "research",
                factories["research"],
                checkpointer,
                history,
            )
            await agent_runtime_module.run_deep_agent(
                "第二问",
                session_id,
                "database",
                factories["database"],
                checkpointer,
                history,
            )
            await agent_runtime_module.run_deep_agent(
                "第三问",
                session_id,
                "research",
                factories["research"],
                checkpointer,
                history,
            )

            public_messages = await history.list_messages(session_id)
            assert [message.content for message in public_messages] == [
                "第一问",
                "research:第一问",
                "第二问",
                "database:第二问",
                "第三问",
                "research:第三问",
            ]
            assert (
                await history.list_pending_messages(
                    session_id,
                    "research",
                )
                == []
            )
            database_pending = await history.list_pending_messages(
                session_id,
                "database",
            )
            assert [message.content for message in database_pending] == [
                "第三问",
                "research:第三问",
            ]

            research_state = await graphs["research"].aget_state(
                {
                    "configurable": {
                        "thread_id": agent_runtime_module.build_checkpoint_thread_id(
                            session_id,
                            "research",
                        )
                    }
                }
            )
            database_state = await graphs["database"].aget_state(
                {
                    "configurable": {
                        "thread_id": agent_runtime_module.build_checkpoint_thread_id(
                            session_id,
                            "database",
                        )
                    }
                }
            )
            research_contents = [
                message.content for message in research_state.values["messages"]
            ]
            database_contents = [
                message.content for message in database_state.values["messages"]
            ]
            assert research_contents[0].startswith("第一问")
            assert research_contents[1:4] == [
                "research:第一问",
                "第二问",
                "database:第二问",
            ]
            assert research_contents[4].startswith("第三问")
            assert research_contents[5] == "research:第三问"
            assert database_contents[0:2] == [
                "第一问",
                "research:第一问",
            ]
            assert database_contents[2].startswith("第二问")
            assert database_contents[3] == "database:第二问"
        finally:
            await checkpointer_manager.close()
            await postgres.close()

    asyncio.run(run())
