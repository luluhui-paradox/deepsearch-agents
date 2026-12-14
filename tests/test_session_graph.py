import asyncio
from typing import Annotated, TypedDict

import pytest
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages

import app.agent.main_agent as main_agent_module


class AgentGraphState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]


def make_agent_factory(tag: str, captured: list | None = None):
    def factory(checkpointer):
        if captured is not None:
            captured.append(checkpointer)

        async def respond(state: AgentGraphState):
            last_text = state["messages"][-1].content
            return {"messages": [AIMessage(content=f"{tag}:{last_text}")]}

        graph = StateGraph(AgentGraphState)
        graph.add_node("respond", respond)
        graph.add_edge(START, "respond")
        graph.add_edge("respond", END)
        return graph.compile(checkpointer=checkpointer)

    return factory


def test_create_session_graph_uses_shared_checkpointer_and_isolates_agent_namespaces() -> (
    None
):
    captured_checkpointers: list = []
    checkpointer = InMemorySaver()
    registry = {
        "research": make_agent_factory("research", captured_checkpointers),
        "database": make_agent_factory("database", captured_checkpointers),
    }
    graph = main_agent_module.create_session_graph(registry, checkpointer)
    config = {"configurable": {"thread_id": "thread-switch"}}

    async def run() -> None:
        await graph.ainvoke(
            {
                "agent_id": "research",
                "messages": [HumanMessage(content="first")],
            },
            config,
        )
        await graph.ainvoke(
            {
                "agent_id": "database",
                "messages": [HumanMessage(content="second")],
            },
            config,
        )

        snapshot = await graph.aget_state(config)
        assert [message.content for message in snapshot.values["messages"]] == [
            "first",
            "research:first",
            "second",
            "database:second",
        ]

        namespaces: set[str] = set()
        async for checkpoint in checkpointer.alist(config):
            namespaces.add(checkpoint.config["configurable"].get("checkpoint_ns", ""))

        assert "" in namespaces
        assert any(name.startswith("agent_research") for name in namespaces)
        assert any(name.startswith("agent_database") for name in namespaces)

    asyncio.run(run())
    assert captured_checkpointers == [checkpointer, checkpointer]


def test_create_session_graph_isolates_threads() -> None:
    checkpointer = InMemorySaver()
    graph = main_agent_module.create_session_graph(
        {"research": make_agent_factory("research")},
        checkpointer,
    )

    async def run() -> None:
        await graph.ainvoke(
            {
                "agent_id": "research",
                "messages": [HumanMessage(content="thread-a")],
            },
            {"configurable": {"thread_id": "thread-a"}},
        )
        await graph.ainvoke(
            {
                "agent_id": "research",
                "messages": [HumanMessage(content="thread-b")],
            },
            {"configurable": {"thread_id": "thread-b"}},
        )

        snapshot_a = await graph.aget_state({"configurable": {"thread_id": "thread-a"}})
        snapshot_b = await graph.aget_state({"configurable": {"thread_id": "thread-b"}})

        assert [message.content for message in snapshot_a.values["messages"]] == [
            "thread-a",
            "research:thread-a",
        ]
        assert [message.content for message in snapshot_b.values["messages"]] == [
            "thread-b",
            "research:thread-b",
        ]

    asyncio.run(run())


def test_create_session_graph_rejects_unknown_agent_id() -> None:
    graph = main_agent_module.create_session_graph(
        {"research": make_agent_factory("research")},
        InMemorySaver(),
    )

    async def run() -> None:
        with pytest.raises(ValueError, match="不支持的 Agent"):
            await graph.ainvoke(
                {
                    "agent_id": "unknown",
                    "messages": [HumanMessage(content="hello")],
                },
                {"configurable": {"thread_id": "thread-unknown"}},
            )

    asyncio.run(run())


def test_create_session_graph_rejects_empty_registry() -> None:
    with pytest.raises(ValueError, match="不能为空"):
        main_agent_module.create_session_graph({}, InMemorySaver())


def test_create_research_agent_passes_shared_checkpointer(monkeypatch) -> None:
    checkpointer = InMemorySaver()
    sentinel = object()
    captured: dict = {}

    monkeypatch.setattr(
        main_agent_module,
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
        main_agent_module,
        "create_deep_agent",
        fake_create_deep_agent,
    )

    result = main_agent_module.create_research_agent(checkpointer)

    assert result is sentinel
    assert captured["checkpointer"] is checkpointer
    assert main_agent_module.AGENT_REGISTRY == {
        "research": main_agent_module.create_research_agent
    }
