"""
主智能体组装、会话根图与异步执行模块

负责把模型、主提示词、文件类工具和三个专家子智能体封装为 Agent 子图工厂，
并按前端传入的 agent_id 组装会话根图。checkpoint 状态由应用级共享的
PostgreSQL checkpointer 按 thread_id 持久化，模块中不再保存固定 Agent 实例。
"""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Annotated, Any, TypedDict

from deepagents import create_deep_agent
from langchain_core.messages import AnyMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.graph.state import CompiledStateGraph

from app.api.agent_events import (
    GraphEventNormalizer,
    RunEventPublisher,
    extract_final_answer,
)
from app.api.context import reset_session_context, set_session_context
from app.api.monitor import manager

DEFAULT_AGENT_ID = "research"
AgentFactory = Callable[[BaseCheckpointSaver], CompiledStateGraph]


class SessionState(TypedDict):
    """Minimal shared state accepted by every selectable top-level Agent."""

    agent_id: str
    messages: Annotated[list[AnyMessage], add_messages]


def _load_research_components() -> dict[str, Any]:
    """Import model, prompts, tools, and subagents only when a task starts."""
    from app.agent.llm import model
    from app.agent.prompts import main_agent_content
    from app.agent.subagents.database_query_agent import database_query_agent
    from app.agent.subagents.knowledge_base_agent import knowledge_base_agent
    from app.agent.subagents.network_search_agent import network_search_agent
    from app.tools.markdown_tools import generate_markdown
    from app.tools.pdf_tools import convert_md_to_pdf
    from app.tools.upload_file_read_tool import read_file_content

    return {
        "model": model,
        "system_prompt": main_agent_content["system_prompt"],
        "tools": [generate_markdown, convert_md_to_pdf, read_file_content],
        "subagents": [
            database_query_agent,
            network_search_agent,
            knowledge_base_agent,
        ],
    }


def create_research_agent(
    checkpointer: BaseCheckpointSaver,
) -> CompiledStateGraph:
    """Create the existing main DeepAgent as a selectable session subgraph."""
    return create_deep_agent(
        checkpointer=checkpointer,
        **_load_research_components(),
    )


AGENT_REGISTRY: dict[str, AgentFactory] = {
    DEFAULT_AGENT_ID: create_research_agent,
}


def create_session_graph(
    agent_registry: Mapping[str, AgentFactory],
    checkpointer: BaseCheckpointSaver,
) -> CompiledStateGraph:
    """Build a session root graph that routes to one Agent subgraph."""
    if not agent_registry:
        raise ValueError("Agent 注册表不能为空")

    agent_nodes = {agent_id: f"agent_{agent_id}" for agent_id in agent_registry}
    root = StateGraph(SessionState)

    for agent_id, factory in agent_registry.items():
        root.add_node(agent_nodes[agent_id], factory(checkpointer))

    async def route_session(state: SessionState) -> str:
        agent_id = state.get("agent_id")
        node_name = agent_nodes.get(agent_id or "")
        if node_name is None:
            raise ValueError(f"不支持的 Agent: {agent_id!r}")
        return node_name

    root.add_conditional_edges(
        START,
        route_session,
        {node_name: node_name for node_name in agent_nodes.values()},
    )
    for node_name in agent_nodes.values():
        root.add_edge(node_name, END)

    return root.compile(checkpointer=checkpointer)


# 当前文件位于 app/agent/main_agent.py，parents[1] 即 app 目录
project_root_path = Path(__file__).parents[1].resolve()


async def _read_final_answer(
    config: dict,
    compiled_session_graph: CompiledStateGraph,
) -> str:
    """Read the completed main-agent text from the saved thread state."""
    snapshot = await compiled_session_graph.aget_state(config)
    values = snapshot.values if snapshot else {}
    messages = values.get("messages", []) if isinstance(values, dict) else []
    return extract_final_answer(messages)


async def run_deep_agent(
    task_query: str,
    session_id: str,
    agent_id: str,
    compiled_session_graph: CompiledStateGraph,
) -> None:
    """
    异步流式执行会话根图

    API 层会为每次任务传入用户问题、会话 ID、选择的主 Agent 和编译后的会话根图。
    本函数负责准备会话目录、复制上传文件、写入 ContextVar，并在流式执行过程中
    把关键事件上报给前端。
    :param task_query: 前端提交的原始任务问题
    :param session_id: 当前任务 ID，同时用于 thread_id、输出目录和 WebSocket 推送
    :param agent_id: 前端选择的顶层 Agent 标识
    :param compiled_session_graph: 已绑定共享 checkpointer 的会话根图
    """
    print(f"[MainAgent] 开始执行会话，session_id={session_id}, agent_id={agent_id}")

    # 每个会话独立使用 output/session_{session_id}，避免不同用户的产物互相覆盖
    session_dir = project_root_path / "output" / f"session_{session_id}"
    session_dir.mkdir(parents=True, exist_ok=True)

    # 前端和工具使用绝对路径；提示词里只给模型相对路径，降低模型误用系统绝对路径的概率
    session_dir_str = str(session_dir).replace("\\", "/")
    relative_session_dir_str = str(session_dir.relative_to(project_root_path)).replace(
        "\\", "/"
    )

    # 上传文件先落在 updated/session_{session_id}，执行前复制到本次 output 工作目录
    # 这样读文件工具和生成文件工具都只需要围绕同一个 session_dir 工作
    updated_dir_path = project_root_path / "updated" / f"session_{session_id}"
    updated_info_prompt = ""
    if updated_dir_path.exists():
        files = [f.name for f in updated_dir_path.iterdir() if f.is_file()]
        if files:
            for filename in files:
                # copy2 会保留上传文件的修改时间、权限等元数据，便于后续排查文件来源
                shutil.copy2(updated_dir_path / filename, session_dir / filename)

            # 把上传文件列表注入用户消息，提醒模型先调用 read_file_content 获取附件内容
            updated_info_prompt = (
                "\n    [已上传文件] 已加载到工作目录:\n"
                + "\n".join([f"    - {f}" for f in files])
                + "\n    请优先使用工具（read_file_content）读取并参考这些文件。"
            )

    # ContextVar 让深层工具无需显式传参，也能拿到当前会话目录。
    session_dir_token = set_session_context(session_dir_str)

    normalizer = GraphEventNormalizer()
    publisher = RunEventPublisher(manager, session_id)
    publisher.publish(
        "session_created",
        f"工作目录已创建: {session_dir_str}",
        {"path": session_dir_str},
    )

    # checkpointer 依赖 thread_id 区分会话记忆；同一 session_id 会复用同一条执行上下文
    config = {"configurable": {"thread_id": session_id}}

    # 工作环境指令是运行时动态补充的，约束模型只在当前会话目录读写文件
    path_instruction = f"""
    【工作环境指令】
    工作目录: {relative_session_dir_str}
    {updated_info_prompt}

    规则：
    1. 新生成文件必须保存到工作目录：'{relative_session_dir_str}/filename'
    2. 读取已上传的文件时，请直接将文件名（例如：'开篇.txt'）作为 filename 参数传入（read_file_content）读取工具，不要带上任何目录前缀。
    3. 使用相对路径，禁止使用绝对路径
    4. 若存在上传文件，请先分析内容
    """

    try:
        # astream_events 同时暴露主智能体和嵌套子智能体的模型、工具生命周期。
        async for raw_event in compiled_session_graph.astream_events(
            {
                "agent_id": agent_id,
                "messages": [
                    {"role": "user", "content": task_query + path_instruction}
                ],
            },
            config=config,
            version="v2",
        ):
            normalized_event = normalizer.normalize(raw_event)
            if normalized_event:
                publisher.publish(
                    normalized_event.event,
                    normalized_event.message,
                    normalized_event.data,
                )

        final_answer = await _read_final_answer(config, compiled_session_graph)
        if not final_answer:
            final_answer = "任务执行完成，但模型未返回文本结果。"

        print(f"主智能体执行结果，最终结果：{final_answer[:100]}")
        publisher.publish(
            "task_result",
            "任务执行完成",
            {"result": final_answer},
        )

    except asyncio.CancelledError:
        publisher.publish("task_cancelled", "任务已取消")
        raise
    except Exception as e:  # noqa: BLE001 - background task must report all failures
        publisher.publish("error", f"执行主智能体发生异常：{e!s}")
    finally:
        # 任务结束后恢复 ContextVar，避免后续请求复用到本次会话目录。
        reset_session_context(session_dir_token)
