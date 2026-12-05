from langchain_core.messages import AIMessage, HumanMessage

from app.api.agent_events import (
    GraphEventNormalizer,
    RunEventPublisher,
    extract_final_answer,
)


def tool_event(
    event: str,
    name: str,
    run_id: str,
    data: dict | None = None,
    parent_ids: list[str] | None = None,
) -> dict:
    return {
        "event": event,
        "name": name,
        "run_id": run_id,
        "parent_ids": parent_ids or [],
        "metadata": {"lc_agent_name": "主智能体"},
        "data": data or {},
    }


def test_task_start_and_end_map_to_assistant_events() -> None:
    normalizer = GraphEventNormalizer()

    started = normalizer.normalize(
        tool_event(
            "on_tool_start",
            "task",
            "task-run",
            {
                "input": {
                    "subagent_type": "数据库查询助手",
                    "description": "查询库存并返回结果",
                }
            },
            ["root-run"],
        )
    )
    completed = normalizer.normalize(
        tool_event(
            "on_tool_end",
            "task",
            "task-run",
            {"output": "库存查询结果"},
            ["root-run"],
        )
    )

    assert started is not None
    assert started.event == "assistant_call"
    assert started.data["assistant_name"] == "数据库查询助手"
    assert started.data["parent_run_id"] == "root-run"

    assert completed is not None
    assert completed.event == "assistant_complete"
    assert completed.data["assistant_name"] == "数据库查询助手"
    assert completed.data["duration_ms"] >= 0


def test_tool_end_uses_display_name_and_truncates_output() -> None:
    normalizer = GraphEventNormalizer()
    normalizer.normalize(
        tool_event(
            "on_tool_start",
            "internet_search",
            "search-run",
            {"input": {"query": "AI 电商趋势", "max_results": 5}},
        )
    )

    completed = normalizer.normalize(
        tool_event(
            "on_tool_end",
            "internet_search",
            "search-run",
            {"output": "x" * 1200},
        )
    )

    assert completed is not None
    assert completed.event == "tool_end"
    assert completed.data["tool_name"] == "网络搜索工具"
    assert "已截断" in completed.data["output_preview"]


def test_structured_tool_output_produces_json_preview() -> None:
    normalizer = GraphEventNormalizer()
    normalizer.normalize(
        tool_event(
            "on_tool_start",
            "internet_search",
            "structured-run",
            {"input": {"query": "AI 电商趋势"}},
        )
    )

    completed = normalizer.normalize(
        tool_event(
            "on_tool_end",
            "internet_search",
            "structured-run",
            {"output": {"results": [{"title": "示例报告"}]}},
        )
    )

    assert completed is not None
    assert '"results"' in completed.data["output_preview"]
    assert "示例报告" in completed.data["output_preview"]


def test_markdown_content_is_reduced_to_preview_metadata() -> None:
    normalizer = GraphEventNormalizer()
    content = "正文" * 500

    started = normalizer.normalize(
        tool_event(
            "on_tool_start",
            "generate_markdown",
            "markdown-run",
            {
                "input": {
                    "content": content,
                    "filename": "report",
                    "path": "",
                }
            },
        )
    )

    assert started is not None
    args = started.data["args"]
    assert "content" not in args
    assert args["content_length"] == len(content)
    assert len(args["content_preview"]) < len(content)


def test_tool_error_preserves_error_and_duration() -> None:
    normalizer = GraphEventNormalizer()
    normalizer.normalize(
        tool_event(
            "on_tool_start",
            "execute_sql_query",
            "sql-run",
            {"input": {"query": "SELECT * FROM drugs"}},
        )
    )

    failed = normalizer.normalize(
        tool_event(
            "on_tool_error",
            "execute_sql_query",
            "sql-run",
            {"error": RuntimeError("database unavailable")},
        )
    )

    assert failed is not None
    assert failed.event == "tool_error"
    assert failed.data["tool_name"] == "数据库 SQL 查询工具"
    assert "database unavailable" in failed.data["error"]
    assert failed.data["duration_ms"] >= 0


def test_extract_final_answer_skips_messages_with_tool_calls() -> None:
    messages = [
        HumanMessage(content="查询数据"),
        AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "task",
                    "args": {},
                    "id": "call-1",
                    "type": "tool_call",
                }
            ],
        ),
        AIMessage(content="最终研究报告"),
    ]

    assert extract_final_answer(messages) == "最终研究报告"


def test_run_event_publisher_binds_thread_id() -> None:
    class FakeTransport:
        def __init__(self) -> None:
            self.calls: list[tuple] = []

        def publish(self, thread_id, event_type, message, data=None) -> None:
            self.calls.append((thread_id, event_type, message, data))

    transport = FakeTransport()
    RunEventPublisher(transport, "thread-1").publish(
        "tool_start",
        "开始执行工具",
        {"tool_name": "测试工具"},
    )

    assert transport.calls == [
        ("thread-1", "tool_start", "开始执行工具", {"tool_name": "测试工具"})
    ]
