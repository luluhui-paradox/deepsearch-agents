# 智能体事件监控改造方案

## 1. 背景与目标

当前事件监控由两部分实现：

- `main_agent.py` 解析 `astream()` 返回的节点状态，手工识别 `task` 工具调用和最终文本。
- 各业务工具直接调用 `monitor.report_tool()`，把工具名称和参数发送到前端。

这会导致业务工具依赖监控实现，新增工具容易漏埋点，也无法统一获得工具结束、异常、耗时和父子调用关系。

改造目标：

1. 工具只负责业务逻辑，不直接依赖 `monitor` 或 WebSocket。
2. 使用 LangGraph 的 `astream_events(version="v2")` 统一捕获模型、工具和子智能体事件。
3. 增加事件归一化层，把框架事件转换为稳定的前端协议。
4. 保留现有 WebSocket `monitor_event` 外壳，降低前端迁移成本。
5. 支持工具开始、结束、异常、耗时及子智能体父子关系。

非目标：不改变智能体路由和提示词；不暴露模型隐藏推理，只展示模型可见输出和执行轨迹；本期不引入持久化事件存储。

## 2. 目标架构

```text
main_agent.astream_events(version="v2")
        |
        v
GraphEventNormalizer
  过滤事件、识别 task、脱敏参数、截断输出
        |
        v
RunEventPublisher（绑定本次 thread_id）
        |
        v
ConnectionManager -> WebSocket -> React
```

建议新增 `app/api/agent_events.py`，负责事件归一化和安全序列化。`monitor.py` 最终只保留事件发布和 WebSocket 连接管理，不再包含业务工具埋点语义。

## 3. 统一事件协议

继续使用 `type: "monitor_event"`，在 `data` 中增加 `run_id`、`parent_run_id`、`tool_call_id`、`duration_ms` 等可选字段。已有前端可以忽略新增字段。

```json
{
  "type": "monitor_event",
  "event": "tool_start",
  "message": "开始执行网络搜索工具",
  "data": {
    "run_id": "tool-run-123",
    "parent_run_id": "agent-run-456",
    "tool_call_id": "call-789",
    "agent": "网络搜索助手",
    "tool_name": "网络搜索工具",
    "args": {
      "query": "2026 年 AI 电商趋势"
    }
  },
  "timestamp": "2026-12-05T10:30:00+08:00"
}
```

关键事件映射：

| 图事件 | 前端事件 | 说明 |
| --- | --- | --- |
| 流启动前 | `session_created` | 由 `run_deep_agent` 直接发布 |
| `on_tool_start`，名称不是 `task` | `tool_start` | 普通工具开始 |
| `on_tool_end`，名称不是 `task` | `tool_end` | 普通工具结束及输出预览 |
| `on_tool_error` | `tool_error` | 工具异常 |
| `on_tool_start`，名称为 `task` | `assistant_call` | 子智能体开始 |
| `on_tool_end`，名称为 `task` | `assistant_complete` | 子智能体结束，可选 |
| 模型可见文本流 | `llm_delta` | 可选的 token 级输出 |
| 整次图运行正常结束 | `task_result` | 只发布一次最终答案 |
| 取消或未捕获异常 | `task_cancelled` / `error` | 由外层执行器发布 |

不要把任意 `on_chain_*`、`on_prompt_*` 或内部 middleware 事件直接转发给前端。

## 4. 后端改造步骤

### 4.1 新增事件归一化层

在 `app/api/agent_events.py` 中实现：

- `ToolEventCatalog`：维护工具技术名到展示名、允许展示参数的映射。
- `GraphEventNormalizer`：只处理 `on_tool_start`、`on_tool_end`、`on_tool_error`、`on_chat_model_end` 和可选的 `on_chat_model_stream`。
- `safe_preview`：对 SQL、搜索结果、Markdown 内容等做长度限制。
- `serialize_value`：把 `BaseMessage`、`ToolMessage`、`Command` 等转换为 JSON 安全结构。
- `capture_final_answer`：记录最后一条有文本且没有 `tool_calls` 的模型消息。

建议至少配置以下展示映射：

```text
internet_search       -> 网络搜索工具
list_sql_tables       -> 数据库表名查询工具
get_table_data        -> 数据库表数据查询工具
execute_sql_query     -> 数据库 SQL 查询工具
get_assistant_list    -> RAGFlow 助手列表查询工具
create_ask_delete     -> RAGFlow 知识库查询工具
read_file_content     -> 文件内容读取工具
generate_markdown     -> Markdown 文档生成工具
convert_md_to_pdf     -> Markdown 转 PDF 工具
task                  -> 子智能体调度
```

`generate_markdown` 不得把完整正文发送到前端，只发送文件名、正文长度和短预览。SQL 查询可以展示，但应限制长度；工具输出默认只传摘要或前若干字符。

### 4.2 改造 `run_deep_agent`

将 `main_agent.astream()` 替换为 `main_agent.astream_events(..., version="v2")`，推荐流程：

```python
publisher = RunEventPublisher(manager, session_id)
publisher.emit("session_created", ...)

final_answer = ""
try:
    async for raw_event in main_agent.astream_events(
        input_data,
        config=config,
        version="v2",
    ):
        normalized = normalizer.normalize(raw_event)
        if normalized:
            publisher.emit(normalized.event, normalized.message, normalized.data)
        final_answer = normalizer.update_final_answer(raw_event, final_answer)

    publisher.emit("task_result", "任务执行完成", {"result": final_answer})
except asyncio.CancelledError:
    publisher.emit("task_cancelled", "任务已取消")
    raise
except Exception as exc:
    publisher.emit("error", f"执行主智能体发生异常：{exc}")
finally:
    reset_session_context(...)
```

`task_result` 必须在事件循环正常结束后发布，不能因为某次模型节点暂时没有工具调用就提前结束任务。

### 4.3 处理嵌套子智能体

`task` 工具会启动新的子智能体。子智能体产生的工具事件应继续进入同一事件流，并使用以下字段建立层级：

- `run_id`：当前事件的唯一运行标识。
- `parent_run_id`：直接父运行标识。
- `parent_ids`：完整父链，用于后续构建树形轨迹。
- `metadata.lc_agent_name`：可用时标记主智能体或子智能体。

对于 `task` 的 `on_tool_start`：

1. 从 `data.input` 读取 `subagent_type` 和 `description`。
2. 生成 `assistant_call`。
3. 将 `task` 的 `run_id` 作为后续子工具事件的祖先标识。

必须用真实的三类子智能体做集成验证，确认嵌套工具事件能够被父图的事件流捕获。若某版本无法传播嵌套事件，再对该子智能体使用 `get_stream_writer()` 发送 custom event，不能退回直接调用 WebSocket。

### 4.4 移除工具内埋点

以下调用应在迁移完成后删除：

- `app/tools/tavily_tool.py`
- `app/tools/db_tools.py`
- `app/tools/ragflow_tools.py`
- `app/tools/markdown_tools.py`
- `app/tools/pdf_tools.py`
- `app/tools/upload_file_read_tool.py`

验收时 `app/tools/` 中不应再出现 `from app.api.monitor import monitor`。`main_agent.py` 中不再手工识别 `task` 或发布 `task_result`。

## 5. 前端改造

优先保持现有组件结构，分两步实施。

第一步，兼容新事件：

- `types.ts` 增加 `tool_end`、`tool_error`、`assistant_complete`，以及可选事件元数据。
- `useDeepAgentSession.ts` 继续累积事件，`task_result` 仍负责结束运行。
- `ConversationThread.tsx` 以 `tool_start -> tool_end/tool_error` 展示一次工具调用的完整状态。
- 时间线使用 `run_id` 作为稳定 key，不再只依赖时间戳和数组下标。
- 工具统计只统计 `tool_start`，避免开始和结束重复计数。

第二步，增强交互：

- 展示工具耗时、成功/失败状态和输出摘要。
- 按 `parent_ids` 将子智能体工具归入对应助手分组。
- 可选地将 `llm_delta` 拼接到临时消息中，实现逐 token 显示。
- 模型隐藏推理不展示；如需展示“思考过程”，仅展示工具轨迹和模型明确返回的可见文本。

## 6. 分阶段迁移

1. 新增归一化器、发布器和单元测试，以 shadow 模式只记录日志。
2. 通过配置开关 `AGENT_EVENT_SOURCE=graph|legacy` 切换事件来源，同一时刻只发布一种，避免重复。
3. 在真实任务中对比事件数量、工具顺序、子智能体层级和最终答案。
4. 将默认来源切换为 `graph`，从工具中删除 `monitor.report_tool()`。
5. 前端增加结束、错误、耗时和层级展示，最后删除临时开关和兼容代码。

## 7. 测试与验收

单元测试：

- 每个原始图事件都能转换为预期的前端事件。
- `task` 正确映射为 `assistant_call`。
- 大文本、SQL、异常对象能安全序列化。
- 并行事件通过 `run_id` 和 `parent_ids` 保持正确归属。

集成测试：

- 网络搜索、数据库查询、RAGFlow 三条链路均产生开始、结束事件。
- 工具抛异常时产生 `tool_error`，且任务最终不会被错误标记为成功。
- 子智能体内部工具事件能够在父事件流中捕获。
- WebSocket 只向对应 `thread_id` 推送事件。
- 取消任务不会残留长时间运行状态。

前端验证：

- `pnpm --dir frontend build` 通过。
- 开始/结束事件不会重复计数。
- 任务完成前不会因为中间模型文本提前停止 loading。

最终验收标准：

- `app/tools/` 不再依赖 `monitor`。
- 工具开始、结束、异常均可由图事件自动生成。
- 子智能体的 `task` 调用和内部工具调用具有正确父子关系。
- 原有事件名称和 WebSocket 消息外壳保持兼容。
- 原始工具输出不会未经截断和脱敏直接发送到浏览器。

## 8. 当前实施状态

已完成：

- 新增 `app/api/agent_events.py`，实现图事件归一化、参数脱敏、输出截断和运行级事件发布。
- `run_deep_agent` 已切换到 `astream_events(version="v2")`，最终答案从线程状态读取并只发布一次。
- `monitor.py` 已收敛为 WebSocket 传输层，不再依赖全局 `thread_id` ContextVar。
- 六个业务工具已移除 `monitor` 依赖。
- 前端已支持 `tool_end`、`tool_error`、`assistant_complete`，并展示耗时、输出摘要和失败状态。
- 新增 `pytest` 回归测试，覆盖事件映射、脱敏、截断、最终答案、任务完成和取消。

待使用真实环境验证：

- 使用真实模型、Tavily、MySQL 和 RAGFlow 执行完整任务。
- 确认 `deepagents==0.7.44` 在真实模型链路中会将子智能体内部工具事件传播至父图事件流。
- 使用浏览器检查并行子智能体事件的展示效果和分组体验。
