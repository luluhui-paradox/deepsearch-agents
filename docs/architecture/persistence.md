# 数据与持久化架构

## 1. 当前架构依据

- [20261207-dao-redis-connection](../lifecycle/20261207/dao-redis-connection/design.md)
- [20261214-postgres-checkpointer](../lifecycle/20261214/postgres-checkpointer/design.md)
- [20261220-agent-graph-factory](../lifecycle/20261220/agent-graph-factory/design.md)

## 2. PostgreSQL schema 布局

应用使用同一个 `deepsearch_db`，逻辑上分为：

```text
deepsearch_db
├── business       公共会话历史、游标和业务表
├── vector_store   向量数据
├── checkpoint     LangGraph checkpoint
└── public         扩展和通用对象
```

业务代码显式指定 schema。`checkpoint` schema 只供 checkpointer 使用，不保存公共
会话历史。

## 3. 两套 PostgreSQL 连接池

项目使用两个用途不同的连接池：

| 连接池 | 驱动 | 用途 |
|---|---|---|
| `PostgresManager` | SQLAlchemy Async + `asyncpg` | Repository 和业务查询 |
| `PostgresCheckpointerManager` | psycopg + `psycopg_pool` | LangGraph checkpoint |

两者不能互相替代：

- SQLAlchemy Engine 不能直接作为 LangGraph checkpointer。
- LangGraph `AsyncPostgresSaver` 需要 psycopg 连接池。
- 两个池的容量、`search_path` 和关闭方式不同。

`PostgresManager` 行为：

- 应用启动时创建 Engine 并执行 `SELECT 1` 验证连接。
- 每个请求或后台操作使用短生命周期 `AsyncSession`。
- `session_scope()` 异常时回滚并关闭 session。
- Session 不跨越 LLM 调用、网络搜索或文件生成。
- 应用关闭时 `engine.dispose()` 释放连接池。

`PostgresCheckpointerManager` 行为：

- 创建 psycopg `AsyncConnectionPool`。
- 每条连接通过 `configure` 设置
  `search_path = <checkpointer_schema>, public`。
- 启动时验证 schema 存在。
- 创建共享 `AsyncPostgresSaver` 并执行 `setup()` 迁移。
- 初始化失败时关闭已创建资源并阻止启动。
- 应用关闭时关闭连接池。

## 4. Redis

`RedisManager` 为每个逻辑 DB 维护独立客户端和连接池：

- 允许 DB 范围为 0–15，默认使用配置的 `REDIS_DEFAULT_DB`。
- 客户端按需创建，并用 `asyncio.Lock` 避免并发重复创建。
- 创建客户端时执行一次 `PING`，失败抛出 `RedisConnectionError`。
- 启动时验证默认 DB。
- 关闭时关闭所有已创建的 DB 客户端。
- 不在共享连接池上动态执行 `SELECT` 切换 DB。

当前 Redis 只提供连接和客户端管理，不定义缓存键、TTL 或缓存策略。

## 5. 公共会话历史

公共历史表位于 `business` schema。

### 5.1 `business.session_messages`

| 字段 | 说明 |
|---|---|
| `sequence` | 自增主键，同一 session 内的稳定顺序 |
| `message_id` | 稳定 UUID，用于注入 LangGraph 消息 ID |
| `session_id` | 外部会话 ID |
| `agent_id` | 产生该消息的 Agent |
| `run_id` | 一次后台任务 |
| `role` | 仅允许 `user` 或 `assistant` |
| `content` | 用户原始问题或最终回答文本 |
| `created_at` | 创建时间 |

索引：

```text
(session_id, sequence)
```

公共历史不保存：

- SystemMessage；
- AIMessage 的 `tool_calls`；
- ToolMessage 和工具原始返回；
- 子智能体内部消息；
- todo、计划、摘要或 checkpoint 状态。

### 5.2 `business.session_agent_cursors`

主键为 `(session_id, agent_id)`，保存当前 Agent 已消费到的其他 Agent 公共消息序号。

## 6. 读取、写入与并发语义

待消费查询：

```text
session_id = 当前会话
AND agent_id != 当前 Agent
AND sequence > last_consumed_sequence
```

任务执行成功后，`record_turn()` 在一个事务中完成：

1. 获取按 `session_id` 计算的 PostgreSQL 事务级 advisory lock。
2. 写入当前轮 user 和 assistant 消息。
3. 将当前 Agent 游标更新到本任务执行前实际读取到的其他 Agent 消息序号。
4. 提交事务。

游标不推进到当前 Agent 自己的回答序号，因此并发 worker 在任务执行期间写入的其他
Agent 消息不会因为高序号而被跳过。

失败行为：

- 消息写入或游标更新任一步失败，事务整体回滚。
- 事务失败时任务发布 `error`，不发布 `task_result`。
- 取消或失败的任务不写入不完整轮次。

## 7. 启动与关闭

应用启动：

```text
PostgreSQL connect
  -> business 公共历史表检查/初始化
  -> Redis connect
  -> Checkpointer connect + setup
```

应用关闭：

```text
Checkpointer close
  -> Redis close
  -> PostgreSQL dispose
```

数据库初始化脚本 `docker/postgres/01-init.sql` 负责创建 `business`、`vector_store`
和 `checkpoint` schema，以及公共历史表；checkpointer 表由
`AsyncPostgresSaver.setup()` 管理。

## 8. 容量与安全

- 单进程连接容量由业务连接池与 checkpointer 连接池共同计算，不能超过数据库
  `max_connections`。
- 数据库和 Redis 密码不写入日志，DSN 在输出中保持掩码。
- Redis 不同 DB 使用独立连接池，避免连接复用导致 DB 状态污染。
- 当前不自动清理 checkpoint，后续需要单独设计归档和保留期限。
