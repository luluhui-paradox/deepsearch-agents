"""Research 顶层 DeepAgent 的组件组装与图工厂。"""

from __future__ import annotations

from typing import Any

from deepagents import create_deep_agent
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph

RESEARCH_AGENT_ID = "research"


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
        name=RESEARCH_AGENT_ID,
        **_load_research_components(),
    )
