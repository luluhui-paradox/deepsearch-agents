# 接口与协议

## 1. 当前架构依据

- [20261205-agent-event-monitoring](../lifecycle/20261205/agent-event-monitoring/design.md)
- [20261220-agent-graph-factory](../lifecycle/20261220/agent-graph-factory/design.md)

## 2. ID 契约

### 2.1 `session_id` / `thread_id`

外部会话 ID 同时用于 WebSocket、上传目录、输出目录、任务取消和公共历史：

```text
^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$
```

`POST /api/task` 未传 `thread_id` 时由服务端生成 UUID。任务、上传、取消、历史查询
和后台执行入口使用同一校验逻辑。

### 2.2 `agent_id`

公开 Agent ID 使用：

```text
^[a-z][a-z0-9_-]{0,63}$
```

`agent_id` 必须同时存在于服务端 `AGENT_REGISTRY`，不能按请求值动态导入模块。
当前默认值为 `research`。

### 2.3 `checkpoint_thread_id`

LangGraph 内部 checkpoint 标识：

```text
agent:<agent_id>:<session_id>
```

外部 API 和 WebSocket 不暴露该内部标识。

## 3. HTTP 接口

| 方法与路径 | 作用 |
|---|---|
| `POST /api/task` | 校验 Agent 和会话 ID，登记后台任务并立即返回 `started` |
| `GET /api/sessions/{session_id}/messages` | 按 `sequence` 返回公共会话历史 |
| `POST /api/task/{thread_id}/cancel` | 取消指定会话的后台任务 |
| `POST /api/upload` | 将文件保存到 `updated/session_<thread_id>/` |
| `GET /api/files?path=...` | 查询 `app/output/` 下的文件 |
| `GET /api/download?path=...` | 下载 `app/output/` 下的文件 |
| `WS /ws/{thread_id}` | 接收 monitor 事件并处理 ping/pong 心跳 |

### 3.1 `POST /api/task`

请求体：

```json
{
  "query": "查询行业趋势",
  "thread_id": "550e8400-e29b-41d4-a716-446655440000",
  "agent_id": "research"
}
```

- `query` 必填；
- `thread_id` 可选，严格校验；
- `agent_id` 默认 `research`。

成功响应：

```json
{
  "status": "started",
  "thread_id": "550e8400-e29b-41d4-a716-446655440000"
}
```

未知 `agent_id` 返回 HTTP `400`，不会创建任务。

### 3.2 公共历史查询

`GET /api/sessions/{session_id}/messages` 返回：

```json
{
  "session_id": "session-id",
  "messages": [
    {
      "sequence": 1,
      "message_id": "uuid",
      "session_id": "session-id",
      "agent_id": "research",
      "run_id": "uuid",
      "role": "user",
      "content": "问题",
      "created_at": "2026-12-20T10:00:00+08:00"
    }
  ]
}
```

只返回公共 user/assistant 消息，不返回 checkpoint 或工具内部数据。

### 3.3 任务取消

`POST /api/task/{thread_id}/cancel`：

- 任务不存在或已完成：HTTP `404`；
- 成功取消：`status = cancelled`；
- 1 秒内未退出：`status = cancelling`。

## 4. WebSocket 事件协议

连接路径：

```text
/ws/{thread_id}
```

事件外壳保持：

```json
{
  "type": "monitor_event",
  "event": "tool_start",
  "message": "开始执行工具",
  "data": {},
  "timestamp": "2026-12-20T10:00:00+08:00"
}
```

当前事件：

| 事件 | 来源 | 说明 |
|---|---|---|
| `session_created` | 任务外层 | 会话工作目录已创建 |
| `assistant_call` | `task` 工具开始 | 开始调用内部子智能体 |
| `assistant_complete` | `task` 工具结束 | 子智能体调用完成 |
| `tool_start` | 普通工具开始 | 开始执行业务工具 |
| `tool_end` | 普通工具结束 | 工具完成、耗时和截断输出 |
| `tool_error` | 工具异常 | 失败工具、耗时和截断错误 |
| `progress` | 自定义事件 | 通用进度或自定义事件 |
| `task_result` | 图执行正常完成 | 最终回答、`agent_id` 和 `run_id` |
| `task_cancelled` | 后台任务取消 | 任务已取消 |
| `error` | 后台异常 | 不向客户端暴露内部堆栈或密钥 |

`data` 中的通用运行上下文可包含：

- `run_id`
- `parent_run_id`
- `parent_ids`
- `tool_call_id`
- `agent`

工具参数和输出经过敏感字段脱敏与长度截断；模型隐藏推理不会发送到前端。

## 5. 配置契约

PostgreSQL 公共配置：

- `POSTGRES_HOST`、`POSTGRES_PORT`、`POSTGRES_USER`
- `POSTGRES_PASSWORD`、`POSTGRES_DB`
- 业务连接池大小、超时和 `postgresql+asyncpg` DSN

Checkpointer 配置：

- `POSTGRES_CHECKPOINTER_SCHEMA`
- `POSTGRES_CHECKPOINTER_POOL_MIN_SIZE`
- `POSTGRES_CHECKPOINTER_POOL_MAX_SIZE`
- `POSTGRES_CHECKPOINTER_CONNECT_TIMEOUT`

Redis 配置：

- `REDIS_HOST`、`REDIS_PORT`、`REDIS_PASSWORD`
- `REDIS_DEFAULT_DB`
- 连接、读取超时和每 DB 最大连接数

配置在应用启动阶段校验；密码和完整 DSN 不出现在日志或错误响应中。
