# Agent 运行时架构

## 1. 当前架构依据

- [20261205-agent-event-monitoring](../lifecycle/20261205/agent-event-monitoring/design.md)
- [20261220-agent-graph-factory](../lifecycle/20261220/agent-graph-factory/design.md)

## 2. 注册表与图工厂

`AGENT_REGISTRY` 是服务端静态白名单，key 为公开 `agent_id`，value 为
`AgentFactory`。当前注册：

```text
research -> create_research_agent
```

`create_research_agent` 定义在 `app/agent/research_agent.py`，负责组装 research
顶层 Agent 的模型、提示词、工具和内部子智能体；`agent_runtime.py` 负责将工厂
注册到静态白名单，并在任务启动时调用工厂、编译图和执行任务。

工厂协议：

```text
AgentFactory = Callable[[BaseCheckpointSaver], CompiledStateGraph]
```

约束：

- 注册表只保存工厂引用，导入阶段不调用工厂。
- 每个任务只调用被选中的工厂一次。
- 工厂接收共享 checkpointer，但不能创建数据库连接池。
- 模型、提示词、工具和内部子智能体依赖在工厂调用时延迟导入。
- `agent_id` 必须匹配 `^[a-z][a-z0-9_-]{0,63}$` 且存在于注册表。

当前 `research` Agent 内部声明：

- 主模型和主提示词；
- 文件读取、Markdown 生成、Markdown 转 PDF 工具；
- 网络搜索和知识库两个内部子智能体。

这些内部子智能体属于 research Agent 的图结构，不进入顶层 `AGENT_REGISTRY`。

## 3. 单 Agent 顶层图

每个任务按当前 `agent_id` 创建一张独立的 `CompiledStateGraph`，不再创建包含全部
Agent 子图的会话根图，也不存在公共 `SessionState`。

内部子智能体仍由父图通过 `task` 工具调用。LangGraph 在同一个 checkpoint thread
下为其生成嵌套 namespace：

```text
checkpoint thread_id = agent:research:<session_id>
checkpoint_ns = ""
checkpoint_ns = <internal-subagent-namespace>
```

图构造通过短生命周期 `ThreadPoolExecutor` 执行，避免同步编译阻塞 FastAPI 事件循环。
图构造完成后，`astream_events()` 和 `aget_state()` 仍在主事件循环中异步执行，并使用
应用级共享 checkpointer。

## 4. 任务提交与取消

HTTP 请求只执行：

1. 校验 `agent_id` 和 `thread_id`。
2. 查找对应工厂。
3. 取消 `active_tasks` 中同一外部 `session_id` 的旧任务。
4. 创建 `run_deep_agent()` 后台协程并登记任务。
5. 立即返回 `started`。

工厂初始化、图编译、历史加载和执行异常都发生在后台，通过 monitor 推送。

同会话新任务抢占旧任务的规则由进程内 `active_tasks` 实现；跨进程调度不在当前范围。

## 5. ID 与状态隔离

外部会话和 LangGraph 持久化标识分离：

| 标识 | 用途 |
|---|---|
| `session_id` | WebSocket、上传目录、输出目录、`active_tasks` 和公共历史 |
| `checkpoint_thread_id` | LangGraph 和 PostgreSQL checkpointer 的真实 `thread_id` |

组合规则：

```text
checkpoint_thread_id = agent:<agent_id>:<session_id>
```

`session_id` 统一满足：

```text
^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$
```

该规则同时避免路径穿越和不同 Agent 顶层 `checkpoint_ns=""` 的状态污染。

## 6. 公共历史与私有上下文

产品语义为：

```text
会话公共历史共享，Agent 私有执行上下文隔离，文件工作区共享
```

| 数据 | 存储 | 作用域 |
|---|---|---|
| 用户原始问题和最终回答 | `business.session_messages` | `session_id` |
| 工具调用、ToolMessage、计划、摘要和图状态 | LangGraph checkpoint | `session_id + agent_id` |
| 运行过程事件 | monitor / WebSocket | 当前运行 |

后台任务执行前调用 `list_pending_messages(session_id, agent_id)`，只读取：

```text
agent_id != 当前 agent_id
AND sequence > 当前 Agent 游标
```

当前 Agent 自己的公共消息不从公共表重复注入，因为它已经存在于私有 checkpoint。
公共消息转换为带稳定 `message_id` 的 `HumanMessage` / `AIMessage`，与当前用户消息
一起作为 `messages` 输入。

任务成功后，在一个事务中：

1. 写入本轮 user 和 assistant 公共消息；
2. 将当前 Agent 游标推进到本轮执行前实际读取到的最后一条其他 Agent 消息；
3. 提交事务；
4. 发布 `task_result`。

任务取消、执行失败或公共历史提交失败时不发布成功结果；持久化失败会回滚并发布
`error`。

## 7. 会话工作区

- 输出目录：`app/output/session_<session_id>/`
- 上传暂存：`app/updated/session_<session_id>/`
- 执行前将上传文件复制到本次输出目录。
- 工作目录通过 ContextVar 提供给工具，避免并发任务共享全局路径。

两个 Agent 在同一会话中共享工作区文件，但私有图和工具上下文互不共享。

## 8. 事件流

执行阶段使用：

```text
compiled_agent.astream_events(input, config, version="v2")
  -> GraphEventNormalizer
  -> RunEventPublisher
  -> ConnectionManager
  -> WebSocket
```

归一化规则：

- `task` 工具开始/结束映射为 `assistant_call` / `assistant_complete`。
- 其他工具开始/结束/异常映射为 `tool_start` / `tool_end` / `tool_error`。
- 工具参数经敏感字段脱敏，长文本和输出预览截断。
- 事件携带 `run_id`、父链、可选 `tool_call_id` 和智能体标识。
- `session_created`、`task_result`、`task_cancelled` 和 `error` 由任务外层发布。
- `task_result` 只发布一次，包含最终回答、`agent_id` 和 `run_id`。

## 9. 无根图兼容策略

旧方案使用 `thread_id = session_id` 和根图/子图 namespace。当前方案直接使用
`agent:<agent_id>:<session_id>` 作为顶层图 `thread_id`。本次直接切换，不读取、
不迁移、不保留新旧两套图。
