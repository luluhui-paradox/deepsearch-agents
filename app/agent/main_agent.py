"""
主智能体注册表、单 Agent 图创建与后台异步执行模块。

每个可选顶层 Agent 以稳定的 agent_id 注册到服务端白名单。任务启动时只创建被选中
Agent 的一张图，并将它直接作为顶层图执行；checkpoint 状态按
``session_id + agent_id`` 隔离。用户可见的会话公共历史由业务 Repository 持久化，
再按每个 Agent 的历史游标增量注入。
"""

from __future__ import annotations

import asyncio
import re
import shutil
import uuid
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from deepagents import create_deep_agent
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph

from app.api.agent_events import (
    GraphEventNormalizer,
    RunEventPublisher,
    extract_final_answer,
)
from app.api.context import reset_session_context, set_session_context
from app.api.monitor import manager
from app.dao.repository.session_history import (
    SessionHistoryMessage,
    SessionHistoryRepository,
)

DEFAULT_AGENT_ID = "research"
AGENT_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
AgentFactory = Callable[[BaseCheckpointSaver], CompiledStateGraph]
AgentRegistry = Mapping[str, AgentFactory]


class UnknownAgentError(ValueError):
    """Raised when a request selects an Agent outside the server allowlist."""


def _load_research_components() -> dict[str, Any]:
    """Import model, prompts, tools, and subagents only when a task starts."""
    from app.agent.llm import model
    from app.agent.prompts import main_agent_content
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
            network_search_agent,
            knowledge_base_agent,
        ],
    }


def create_research_agent(
    checkpointer: BaseCheckpointSaver,
) -> CompiledStateGraph:
    """Create only the research DeepAgent graph for one background task."""
    return create_deep_agent(
        checkpointer=checkpointer,
        name=DEFAULT_AGENT_ID,
        **_load_research_components(),
    )


AGENT_REGISTRY: dict[str, AgentFactory] = {
    DEFAULT_AGENT_ID: create_research_agent,
}


def resolve_agent_factory(
    registry: AgentRegistry,
    agent_id: str,
) -> AgentFactory:
    """Return the allowlisted factory for an agent_id."""
    factory = registry.get(agent_id)
    if factory is None or AGENT_ID_PATTERN.fullmatch(agent_id) is None:
        raise UnknownAgentError(f"不支持的 Agent: {agent_id!r}")
    return factory


def build_checkpoint_thread_id(session_id: str, agent_id: str) -> str:
    """Build a checkpoint key isolated by both session and top-level Agent."""
    validate_session_id(session_id)
    if AGENT_ID_PATTERN.fullmatch(agent_id) is None:
        raise ValueError(f"无效的 agent_id: {agent_id!r}")
    return f"agent:{agent_id}:{session_id}"


def validate_session_id(session_id: str) -> str:
    """Validate the external session ID before using it in paths or keys."""
    if SESSION_ID_PATTERN.fullmatch(session_id) is None:
        raise ValueError(
            "thread_id 只能包含字母、数字、下划线和连字符，"
            "必须以字母或数字开头且长度不超过 128"
        )
    return session_id


def _history_message_to_langchain(
    message: SessionHistoryMessage,
) -> BaseMessage:
    """Convert one public history record into a stable LangChain message."""
    message_id = str(message.message_id)
    if message.role == "user":
        return HumanMessage(content=message.content, id=message_id)
    if message.role == "assistant":
        return AIMessage(content=message.content, id=message_id)
    raise ValueError(f"不支持的会话消息角色: {message.role!r}")


async def _build_agent_graph(
    agent_factory: AgentFactory,
    checkpointer: BaseCheckpointSaver,
) -> CompiledStateGraph:
    """Build one Agent graph in a dedicated worker without blocking the event loop."""
    loop = asyncio.get_running_loop()
    executor = ThreadPoolExecutor(
        max_workers=1,
        thread_name_prefix="agent-graph",
    )
    try:
        return await loop.run_in_executor(
            executor,
            agent_factory,
            checkpointer,
        )
    finally:
        executor.shutdown(wait=True)


# 当前文件位于 app/agent/main_agent.py，parents[1] 即 app 目录
project_root_path = Path(__file__).parents[1].resolve()


async def _read_final_answer(
    config: dict[str, Any],
    compiled_agent: CompiledStateGraph,
) -> str:
    """Read the completed main-agent text from the saved Agent state."""
    snapshot = await compiled_agent.aget_state(config)
    values = snapshot.values if snapshot else {}
    messages = values.get("messages", []) if isinstance(values, dict) else []
    return extract_final_answer(messages)


async def run_deep_agent(
    task_query: str,
    session_id: str,
    agent_id: str,
    agent_factory: AgentFactory,
    checkpointer: BaseCheckpointSaver,
    session_history: SessionHistoryRepository,
) -> None:
    """
    在后台创建并执行一次单 Agent 图任务。

    HTTP 层只负责提交任务。本函数负责准备工作目录、在线程池中编译当前 Agent 的
    顶层图、加载尚未消费的公共会话历史、运行图、提交成功后的一轮公共历史，并把
    所有事件通过 monitor 推送给当前 session。
    """
    run_id = uuid.uuid4()
    user_message_id = uuid.uuid4()
    assistant_message_id = uuid.uuid4()
    publisher = RunEventPublisher(manager, session_id)
    session_dir_token = None

    print(f"[MainAgent] 开始执行会话，session_id={session_id}, agent_id={agent_id}")

    try:
        session_id = validate_session_id(session_id)

        # 每个会话独立使用 output/session_{session_id}，避免不同用户的产物互相覆盖
        session_dir = project_root_path / "output" / f"session_{session_id}"
        session_dir.mkdir(parents=True, exist_ok=True)

        # 前端和工具使用绝对路径；提示词里只给模型相对路径，降低模型误用系统绝对路径的概率
        session_dir_str = str(session_dir).replace("\\", "/")
        relative_session_dir_str = str(
            session_dir.relative_to(project_root_path)
        ).replace("\\", "/")

        # 上传文件先落在 updated/session_{session_id}，执行前复制到本次 output 工作目录
        updated_dir_path = project_root_path / "updated" / f"session_{session_id}"
        updated_info_prompt = ""
        if updated_dir_path.exists():
            files = [file.name for file in updated_dir_path.iterdir() if file.is_file()]
            if files:
                for filename in files:
                    shutil.copy2(
                        updated_dir_path / filename,
                        session_dir / filename,
                    )

                updated_info_prompt = (
                    "\n    [已上传文件] 已加载到工作目录:\n"
                    + "\n".join([f"    - {filename}" for filename in files])
                    + "\n    请优先使用工具（read_file_content）读取并参考这些文件。"
                )

        session_dir_token = set_session_context(session_dir_str)
        publisher.publish(
            "session_created",
            f"工作目录已创建: {session_dir_str}",
            {"path": session_dir_str},
        )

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

        checkpoint_thread_id = build_checkpoint_thread_id(
            session_id,
            agent_id,
        )
        config: dict[str, Any] = {
            "configurable": {
                "thread_id": checkpoint_thread_id,
            },
            "metadata": {
                "session_id": session_id,
                "agent_id": agent_id,
                "run_id": str(run_id),
            },
        }

        compiled_agent = await _build_agent_graph(
            agent_factory,
            checkpointer,
        )
        pending_history = await session_history.list_pending_messages(
            session_id,
            agent_id,
        )
        consumed_through_sequence = (
            pending_history[-1].sequence if pending_history else 0
        )
        history_messages = [
            _history_message_to_langchain(message) for message in pending_history
        ]
        current_user_message = HumanMessage(
            content=task_query + path_instruction,
            id=str(user_message_id),
        )

        normalizer = GraphEventNormalizer()
        async for raw_event in compiled_agent.astream_events(
            {
                "messages": [*history_messages, current_user_message],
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

        final_answer = await _read_final_answer(config, compiled_agent)
        if not final_answer:
            final_answer = "任务执行完成，但模型未返回文本结果。"

        await session_history.record_turn(
            session_id=session_id,
            agent_id=agent_id,
            run_id=run_id,
            user_message_id=user_message_id,
            user_content=task_query,
            assistant_message_id=assistant_message_id,
            assistant_content=final_answer,
            consumed_through_sequence=consumed_through_sequence,
        )

        print(f"主智能体执行结果，最终结果：{final_answer[:100]}")
        publisher.publish(
            "task_result",
            "任务执行完成",
            {
                "result": final_answer,
                "agent_id": agent_id,
                "run_id": str(run_id),
            },
        )

    except asyncio.CancelledError:
        publisher.publish("task_cancelled", "任务已取消")
        raise
    except Exception as exc:  # noqa: BLE001 - background task must report all failures
        print(f"[MainAgent] 执行失败: {exc!r}")
        publisher.publish(
            "error",
            f"执行主智能体发生异常：{type(exc).__name__}",
        )
    finally:
        if session_dir_token is not None:
            reset_session_context(session_dir_token)
