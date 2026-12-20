# 按 agent_id 创建单 Agent Graph 需求

## 1. 文档信息

| 字段 | 值 |
|---|---|
| task_id | `20261220-agent-graph-factory` |
| 状态 | done |
| 负责人 | 工程实现 |
| 创建日期 | 2026-12-20 |
| 更新日期 | 2026-12-20 |
| 对应设计 | [design.md](./design.md) |
| 验收记录 | [acceptance.md](./acceptance.md) |
| 当前架构影响 | [agent-runtime.md](../../../architecture/agent-runtime.md)、[persistence.md](../../../architecture/persistence.md) |

## 2. 背景与问题

当前任务启动链路会遍历整个 `AGENT_REGISTRY`，调用每个工厂并把所有 Agent 子图挂到
同一个 `SessionState` 会话根图中。这会带来以下问题：

- 图编译成本随全部可选 Agent 数量增长。
- 任意 Agent 的依赖或配置错误可能影响其他 Agent。
- 所有顶层 Agent 被迫接受同一根状态结构。
- 每个任务多出根图节点和根图 checkpoint。
- 新增 Agent 会持续扩大任务启动时的横向耦合。

## 3. 目标

1. 任务启动时只查找并调用被选中的 `agent_id` 工厂。
2. 将选中的 Agent Graph 直接作为顶层图执行，删除会话根图和 `SessionState`。
3. 将外部 `session_id` 与内部 checkpoint `thread_id` 分离。
4. HTTP 请求只校验和提交后台任务，图构造和异常通过 monitor 传递。
5. 公共会话历史按 session 共享，Agent 私有执行上下文按 `(session, agent)` 隔离。
6. 为历史接口和前端页面提供可恢复的公共会话消息。

## 4. 非目标

- 不提供 Agent 目录管理接口或前端 Agent 选择器。
- 不迁移旧版会话根图 checkpoint。
- 第一版不缓存 `CompiledStateGraph`。
- 不实现分布式任务调度。

## 5. 范围与约束

- `agent_id` 使用服务端白名单和稳定字符约束，禁止动态导入任意模块。
- `thread_id` 使用安全字符白名单，任务、上传、取消、历史查询和后台执行统一校验。
- 公共历史只保存用户原始问题和 Agent 最终回答。
- 后台任务使用短生命周期数据库 session，不复用 HTTP 请求 session。
- 写入公共消息和推进 Agent 游标必须在同一事务内完成。
- 多 worker 写入使用 PostgreSQL advisory lock，并保证游标不跳过其他 Agent 消息。

## 6. 验收标准

- `AC-01`：删除生产代码中的 `create_session_graph()` 和 `SessionState`，任务只调用选中工厂。
- `AC-02`：`POST /api/task` 只校验并提交后台任务，不构造图；未知 Agent 返回 `400`。
- `AC-03`：Agent 图在线程池中构建，构建阻塞期间事件循环保持响应。
- `AC-04`：输入不包含路由字段；checkpoint 使用 `agent:<agent_id>:<session_id>`。
- `AC-05`：公共历史与私有 checkpoint 分离，跨 Agent 可共享最终问答但不共享私有过程。
- `AC-06`：公共历史写入、游标推进、事务回滚和并发游标语义正确。
- `AC-07`：提供历史查询接口，前端可加载并按轮展示历史。
- `AC-08`：客户端 `thread_id` 在全部相关入口拒绝路径穿越、斜杠和超长值。
- `AC-09`：工厂、执行、持久化和取消异常通过 monitor 正确发布，不写不完整公共历史。
- `AC-10`：单元、行为、PostgreSQL 集成和前端构建验证全部通过。

## 7. 依赖与风险

- 依赖 `20261214-postgres-checkpointer` 提供共享 `AsyncPostgresSaver`。
- 依赖 `20261207-dao-redis-connection` 提供业务 PostgreSQL 连接池。
- 需要验证 DeepAgent 内部子智能体仍能在组合 checkpoint key 下生成嵌套 namespace。
- 多进程部署仍不提供跨进程整个任务生命周期的全局会话互斥，该能力属于分布式调度范围。

## 8. 交付物

- Agent 工厂注册表和执行入口
- API 校验、后台调度和历史查询接口
- 公共历史 ORM、Repository、事务和 advisory lock
- 前端历史恢复
- 单元、行为、API 和 PostgreSQL 集成测试

## 9. 变更记录

| 日期 | 变更 | 原因 |
|---|---|---|
| 2026-12-20 | 需求提出并完成第一轮实现 | 用单 Agent 顶层图替代会话根图 |
| 2026-12-20 | Round 1 验收未通过 | 补充会话 ID 防护和并发游标语义 |
| 2026-12-20 | 完成修正并在 Round 2 验收通过 | 关闭全部阻塞问题 |
