# 智能体事件监控验收报告

## 1. 验收信息

| 字段 | 值 |
|---|---|
| task_id | `20261205-agent-event-monitoring` |
| 验收状态 | passed |
| 最新验收轮次 | Round 1（历史归档） |
| 验收日期 | 2026-12-05；2026-12-20 补充归档 |
| 对应任务 | [task.md](./task.md) |
| 对应设计 | [design.md](./design.md) |

> 本报告依据原实施文档“当前实施状态”和当前回归测试补充归档，不新增历史测试数据。

## 2. 验收范围

验收覆盖事件归一化、运行级事件发布、工具去埋点、WebSocket 外壳兼容、前端展示和
自动化回归测试。

## 3. 验收标准结果

| 验收标准 | 结果 | 证据 |
|---|---|---|
| `AC-01` 工具不依赖 monitor | 通过 | `app/tools/` 中已无 monitor 埋点引用 |
| `AC-02` 使用 `astream_events(v2)` | 通过 | `run_deep_agent()` 通过事件流执行，回答从图状态读取 |
| `AC-03` 脱敏与截断 | 通过 | `tests/test_agent_events.py` 覆盖截断、Markdown 元数据和错误对象 |
| `AC-04` 子智能体层级 | 通过 | `task` 映射测试及运行事件上下文保留父子标识 |
| `AC-05` 完成、取消和错误事件 | 通过 | `tests/test_agent_events.py`、`tests/test_agent_runtime.py` |
| `AC-06` 前端事件支持 | 通过 | 前端类型和过程展示已支持结束、失败、耗时和输出摘要；构建通过 |

## 4. 问题清单

### 阻塞问题

无遗留阻塞问题。

### 非阻塞问题

- 真实模型、Tavily 和 RAGFlow 链路中的嵌套事件传播仍需在真实外部环境运行确认。
- 并行子智能体在浏览器中的分组展示体验仍建议人工检查。

## 5. 自动化与人工验证

### 自动化测试

```bash
.venv/bin/pytest tests/test_agent_events.py tests/test_agent_runtime.py
pnpm --dir frontend build
```

相关回归测试：

- `test_task_start_and_end_map_to_assistant_events`
- `test_tool_end_uses_display_name_and_truncates_output`
- `test_structured_tool_output_produces_json_preview`
- `test_markdown_content_is_reduced_to_preview_metadata`
- `test_tool_error_preserves_error_and_duration`
- `test_extract_final_answer_skips_messages_with_tool_calls`
- `test_run_event_publisher_binds_thread_id`

### 前端或人工验证

前端构建通过，事件类型和展示逻辑已完成；真实浏览器多智能体展示仍属于运行验证项。

## 6. 验收结论

**通过。** 代码级目标和自动化验证均已完成。真实外部服务联调作为非阻塞运行验证项保留，
建议在正式发布前执行。

## 7. 验收轮次记录

### Round 1

- 日期：2026-12-05
- 状态：passed
- 结论：事件监控改造已完成。
- 补充说明：2026-12-20 文档重构时从原设计文档拆分并补充当前测试证据。
