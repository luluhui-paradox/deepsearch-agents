import asyncio
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage

import app.agent.main_agent as main_agent_module


class FakeManager:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, str, dict]] = []

    def publish(
        self,
        thread_id: str,
        event_type: str,
        message: str,
        data: dict | None = None,
    ) -> None:
        self.events.append((thread_id, event_type, message, data or {}))


class FakeSessionGraph:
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
                "agent_id": self.inputs[-1]["agent_id"],
                "messages": [
                    HumanMessage(content="查询行业趋势"),
                    AIMessage(content=self.final_answer),
                ],
            }
        )


def test_run_deep_agent_publishes_graph_events_and_one_final_result(
    monkeypatch,
    tmp_path,
) -> None:
    fake_manager = FakeManager()
    fake_graph = FakeSessionGraph("最终趋势报告")

    monkeypatch.setattr(main_agent_module, "manager", fake_manager)
    monkeypatch.setattr(main_agent_module, "project_root_path", tmp_path)

    asyncio.run(
        main_agent_module.run_deep_agent(
            "查询行业趋势",
            "test-thread",
            "research",
            fake_graph,
        )
    )

    event_types = [item[1] for item in fake_manager.events]
    assert event_types == [
        "session_created",
        "assistant_call",
        "assistant_complete",
        "task_result",
    ]
    assert all(item[0] == "test-thread" for item in fake_manager.events)
    assert fake_manager.events[-1][3]["result"] == "最终趋势报告"
    assert (tmp_path / "output" / "session_test-thread").is_dir()
    assert fake_graph.inputs[0]["agent_id"] == "research"
    assert fake_graph.inputs[0]["messages"][0]["role"] == "user"
    assert "查询行业趋势" in fake_graph.inputs[0]["messages"][0]["content"]
    assert fake_graph.configs == [{"configurable": {"thread_id": "test-thread"}}]


def test_run_deep_agent_publishes_cancellation(monkeypatch, tmp_path) -> None:
    fake_manager = FakeManager()
    fake_graph = FakeSessionGraph("", cancelled=True)

    monkeypatch.setattr(main_agent_module, "manager", fake_manager)
    monkeypatch.setattr(main_agent_module, "project_root_path", tmp_path)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            main_agent_module.run_deep_agent(
                "取消任务",
                "cancel-thread",
                "research",
                fake_graph,
            )
        )

    assert [item[1] for item in fake_manager.events] == [
        "session_created",
        "task_cancelled",
    ]
