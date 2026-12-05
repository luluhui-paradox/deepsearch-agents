"""Agent execution event normalization and publishing.

LangGraph exposes low-level callback events for models, tools, and nested
subagents. This module converts the events we care about into a small, stable
protocol for the WebSocket layer and the frontend.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from langchain_core.messages import BaseMessage

MAX_ARG_CHARS = 600
MAX_OUTPUT_CHARS = 800
MAX_PRIVATE_VALUE_CHARS = 800

TOOL_DISPLAY_NAMES = {
    "internet_search": "网络搜索工具",
    "list_sql_tables": "数据库表名查询工具",
    "get_table_data": "数据库表数据查询工具",
    "execute_sql_query": "数据库 SQL 查询工具",
    "get_assistant_list": "RAGFlow 助手列表查询工具",
    "create_ask_delete": "RAGFlow 知识库查询工具",
    "read_file_content": "文件内容读取工具",
    "generate_markdown": "Markdown 文档生成工具",
    "convert_md_to_pdf": "Markdown 转 PDF 工具",
    "write_todos": "任务计划更新",
    "ls": "文件列表查询",
    "read_file": "文件读取",
    "write_file": "文件写入",
    "edit_file": "文件编辑",
    "glob": "文件模式匹配",
    "grep": "文件内容搜索",
    "execute": "Shell 命令执行",
}

SENSITIVE_ARG_KEYS = {
    "api_key",
    "authorization",
    "content",
    "password",
    "secret",
    "token",
}


@dataclass(frozen=True)
class NormalizedEvent:
    """A frontend-facing event derived from one graph callback event."""

    event: str
    message: str
    data: dict[str, Any]


class EventTransport(Protocol):
    """Transport contract required by RunEventPublisher."""

    def publish(
        self,
        thread_id: str,
        event_type: str,
        message: str,
        data: dict[str, Any] | None = None,
    ) -> None: ...


def message_text(message: Any) -> str:
    """Extract text from LangChain messages or message-like dictionaries."""
    content = message.content if isinstance(message, BaseMessage) else message
    if isinstance(message, Mapping):
        content = message.get("content", "")

    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, Mapping) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "".join(parts)
    return str(content) if content is not None else ""


def safe_preview(value: Any, limit: int = MAX_ARG_CHARS) -> str:
    """Return a bounded text representation suitable for WebSocket delivery."""
    text = message_text(value).strip()
    if not text and not isinstance(value, BaseMessage):
        try:
            text = json.dumps(value, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            text = str(value)
    if len(text) <= limit:
        return text
    return f"{text[:limit]}... [已截断，共 {len(text)} 字符]"


def _safe_value(value: Any, *, depth: int = 0) -> Any:
    if depth > 3:
        return "[嵌套过深，已省略]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return safe_preview(value)
    if isinstance(value, BaseMessage):
        result: dict[str, Any] = {
            "type": value.type,
            "content": safe_preview(value),
        }
        tool_calls = getattr(value, "tool_calls", None)
        if tool_calls:
            result["tool_calls"] = _safe_value(tool_calls, depth=depth + 1)
        return result
    if isinstance(value, Mapping):
        sanitized: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= 20:
                sanitized["_truncated"] = True
                break
            text_key = str(key)
            if text_key.lower() in SENSITIVE_ARG_KEYS:
                sanitized[text_key] = f"[已隐藏，{len(message_text(item))} 字符]"
            else:
                sanitized[text_key] = _safe_value(item, depth=depth + 1)
        return sanitized
    if isinstance(value, (list, tuple, set)):
        items = list(value)
        result = [_safe_value(item, depth=depth + 1) for item in items[:20]]
        if len(items) > 20:
            result.append(f"[其余 {len(items) - 20} 项已省略]")
        return result
    if hasattr(value, "model_dump"):
        return _safe_value(value.model_dump(), depth=depth + 1)
    return safe_preview(value)


def _safe_tool_args(tool_name: str, args: Any) -> Any:
    if not isinstance(args, Mapping):
        return _safe_value(args)

    sanitized = _safe_value(args)
    if tool_name == "generate_markdown" and isinstance(sanitized, dict):
        content = args.get("content")
        sanitized.pop("content", None)
        sanitized["content_length"] = len(content) if isinstance(content, str) else 0
        sanitized["content_preview"] = safe_preview(content, 240)
    return sanitized


def _event_context(raw_event: Mapping[str, Any]) -> dict[str, Any]:
    metadata = raw_event.get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}
    data = raw_event.get("data")
    data = data if isinstance(data, Mapping) else {}
    parent_ids = raw_event.get("parent_ids")
    parent_ids = (
        [str(item) for item in parent_ids] if isinstance(parent_ids, list) else []
    )

    context: dict[str, Any] = {
        "run_id": str(raw_event.get("run_id") or ""),
        "parent_ids": parent_ids,
    }
    if parent_ids:
        context["parent_run_id"] = parent_ids[-1]

    tool_call_id = data.get("tool_call_id") or metadata.get("tool_call_id")
    if tool_call_id:
        context["tool_call_id"] = str(tool_call_id)

    agent_name = metadata.get("lc_agent_name")
    if agent_name:
        context["agent"] = str(agent_name)
    return context


class GraphEventNormalizer:
    """Convert supported LangGraph callback events into frontend events."""

    def __init__(self) -> None:
        self._tool_started_at: dict[str, float] = {}
        self._tool_state: dict[str, dict[str, str]] = {}

    def normalize(self, raw_event: Mapping[str, Any]) -> NormalizedEvent | None:
        event_name = str(raw_event.get("event") or "")
        if event_name == "on_tool_start":
            return self._normalize_tool_start(raw_event)
        if event_name == "on_tool_end":
            return self._normalize_tool_end(raw_event)
        if event_name == "on_tool_error":
            return self._normalize_tool_error(raw_event)
        if event_name == "on_custom_event":
            return self._normalize_custom_event(raw_event)
        return None

    def _normalize_tool_start(
        self,
        raw_event: Mapping[str, Any],
    ) -> NormalizedEvent:
        tool_name = str(raw_event.get("name") or "unknown_tool")
        data = raw_event.get("data")
        data = data if isinstance(data, Mapping) else {}
        raw_args = data.get("input")
        raw_args = raw_args if isinstance(raw_args, Mapping) else {"value": raw_args}
        run_id = str(raw_event.get("run_id") or "")
        context = _event_context(raw_event)

        self._tool_started_at[run_id] = time.monotonic()
        self._tool_state[run_id] = {
            "tool_name": tool_name,
            "display_name": TOOL_DISPLAY_NAMES.get(tool_name, tool_name),
        }

        if tool_name == "task":
            assistant_name = str(raw_args.get("subagent_type") or "子智能体")
            self._tool_state[run_id]["assistant_name"] = assistant_name
            return NormalizedEvent(
                event="assistant_call",
                message=f"正在调用助手: {assistant_name}",
                data={
                    **context,
                    "assistant_name": assistant_name,
                    "args": {
                        "description": safe_preview(
                            raw_args.get("description"),
                            MAX_PRIVATE_VALUE_CHARS,
                        )
                    },
                },
            )

        display_name = TOOL_DISPLAY_NAMES.get(tool_name, tool_name)
        return NormalizedEvent(
            event="tool_start",
            message=f"开始执行工具: {display_name}",
            data={
                **context,
                "tool_name": display_name,
                "args": _safe_tool_args(tool_name, raw_args),
            },
        )

    def _normalize_tool_end(self, raw_event: Mapping[str, Any]) -> NormalizedEvent:
        tool_name = str(raw_event.get("name") or "unknown_tool")
        run_id = str(raw_event.get("run_id") or "")
        state = self._tool_state.pop(run_id, None) or {}
        display_name = state.get("display_name") or TOOL_DISPLAY_NAMES.get(
            tool_name,
            tool_name,
        )
        duration_ms = self._duration_ms(run_id)
        data = raw_event.get("data")
        data = data if isinstance(data, Mapping) else {}
        output = safe_preview(data.get("output"), MAX_OUTPUT_CHARS)
        context = _event_context(raw_event)

        if tool_name == "task":
            assistant_name = state.get("assistant_name", "子智能体")
            return NormalizedEvent(
                event="assistant_complete",
                message=f"助手执行完成: {assistant_name}",
                data={
                    **context,
                    "assistant_name": assistant_name,
                    "duration_ms": duration_ms,
                    "output_preview": output,
                },
            )

        return NormalizedEvent(
            event="tool_end",
            message=f"工具执行完成: {display_name}",
            data={
                **context,
                "tool_name": display_name,
                "duration_ms": duration_ms,
                "output_preview": output,
            },
        )

    def _normalize_tool_error(
        self,
        raw_event: Mapping[str, Any],
    ) -> NormalizedEvent:
        tool_name = str(raw_event.get("name") or "unknown_tool")
        run_id = str(raw_event.get("run_id") or "")
        state = self._tool_state.pop(run_id, None) or {}
        display_name = state.get("display_name") or TOOL_DISPLAY_NAMES.get(
            tool_name,
            tool_name,
        )
        data = raw_event.get("data")
        data = data if isinstance(data, Mapping) else {}
        error = safe_preview(data.get("error"), MAX_OUTPUT_CHARS)
        duration_ms = self._duration_ms(run_id)
        context = _event_context(raw_event)

        return NormalizedEvent(
            event="tool_error",
            message=f"工具执行失败: {display_name}",
            data={
                **context,
                "tool_name": display_name,
                "duration_ms": duration_ms,
                "error": error,
            },
        )

    def _normalize_custom_event(
        self,
        raw_event: Mapping[str, Any],
    ) -> NormalizedEvent:
        custom_name = str(raw_event.get("name") or "progress")
        payload = raw_event.get("data")
        context = _event_context(raw_event)

        if isinstance(payload, Mapping) and payload.get("event"):
            event_name = str(payload["event"])
            message = str(payload.get("message") or custom_name)
            data = payload.get("data")
            data = data if isinstance(data, Mapping) else {}
            return NormalizedEvent(
                event=event_name,
                message=message,
                data={**context, **_safe_value(data)},
            )

        return NormalizedEvent(
            event="progress",
            message=f"执行进度: {custom_name}",
            data={**context, "payload": _safe_value(payload)},
        )

    def _duration_ms(self, run_id: str) -> int:
        started_at = self._tool_started_at.pop(run_id, None)
        if started_at is None:
            return 0
        return max(0, round((time.monotonic() - started_at) * 1000))


def extract_final_answer(messages: Iterable[Any]) -> str:
    """Return the last completed AI text message without pending tool calls."""
    for message in reversed(list(messages)):
        if isinstance(message, BaseMessage):
            message_type = message.type
            tool_calls = getattr(message, "tool_calls", None)
        elif isinstance(message, Mapping):
            message_type = message.get("type") or message.get("role")
            tool_calls = message.get("tool_calls")
        else:
            continue

        if message_type not in {"ai", "assistant"} or tool_calls:
            continue
        text = message_text(message).strip()
        if text:
            return text
    return ""


class RunEventPublisher:
    """Publish normalized events for one agent run and thread."""

    def __init__(self, transport: EventTransport, thread_id: str) -> None:
        self._transport = transport
        self._thread_id = thread_id

    def publish(
        self,
        event_type: str,
        message: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        self._transport.publish(
            thread_id=self._thread_id,
            event_type=event_type,
            message=message,
            data=data,
        )
