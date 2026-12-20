# PostgreSQL Checkpointer 需求

## 1. 文档信息

| 字段 | 值 |
|---|---|
| task_id | `20261214-postgres-checkpointer` |
| 状态 | done |
| 负责人 | 工程实现 |
| 创建日期 | 2026-12-14 |
| 更新日期 | 2026-12-20 |
| 对应设计 | [design.md](./design.md) |
| 验收记录 | [acceptance.md](./acceptance.md) |
| 当前架构影响 | [persistence.md](../../../architecture/persistence.md) |

## 2. 背景与问题

原 Agent 使用模块级 `InMemorySaver`，应用重启会丢失 checkpoint，也无法在 FastAPI
多任务环境下安全共享持久化状态。Checkpointer 需要独立连接池、初始化迁移和关闭生命周期。

## 3. 目标

1. 使用 `AsyncPostgresSaver` 替换生产环境的 `InMemorySaver`。
2. 使用独立 psycopg 连接池，不与业务 SQLAlchemy Engine 混用。
3. 在 `checkpoint` schema 中由 `setup()` 创建和迁移 checkpoint 表。
4. 在 FastAPI lifespan 中创建、验证、共享并关闭 checkpointer。
5. 配置继承 PostgreSQL 连接信息，并保持 schema、密码和搜索路径隔离。

## 4. 非目标

- 不实现 checkpoint 归档、保留期限或清理任务。
- 不实现业务表 DAO、公共历史 Repository 或 Redis 缓存策略。
- 图组织和 Agent 切换方式由后续 `20261220-agent-graph-factory` 需求确定。

## 5. 范围与约束

- 实施范围：checkpointer 配置、连接池、schema、生命周期和当前状态读取。
- 技术约束：使用 `AsyncPostgresSaver`、`psycopg_pool.AsyncConnectionPool`。
- 隔离约束：checkpointer 连接只设置自身的 `search_path`，不修改业务连接。
- 失败策略：连接或 `setup()` 失败阻止启动，不静默降级到内存 saver。

## 6. 验收标准

- `AC-01`：实现独立的 `PostgresCheckpointerManager` 和 `AsyncPostgresSaver`。
- `AC-02`：checkpoint 表只位于 `checkpoint` schema，业务连接不受 `search_path` 影响。
- `AC-03`：配置校验 schema、连接池边界，日志不泄露密码。
- `AC-04`：lifespan 正确初始化、共享并在关闭或失败时释放连接池。
- `AC-05`：应用重启后，同一 checkpoint key 能恢复图状态。
- `AC-06`：单元测试和 PostgreSQL 集成测试通过。

## 7. 依赖与风险

- 依赖 `20261207-dao-redis-connection` 提供的 PostgreSQL 基础配置。
- 需要为业务池和 checkpointer 池共同规划连接容量。
- 当前版本不在运行时清理 checkpoint，需要后续设计保留策略。

## 8. 交付物

- `app/infrastructure/postgres/checkpointer.py`
- `PostgresSettings` 的 checkpointer 配置
- FastAPI lifespan 与 `get_checkpointer()` 依赖
- `tests/test_postgres_checkpointer.py`

## 9. 变更记录

| 日期 | 变更 | 原因 |
|---|---|---|
| 2026-12-14 | 需求提出并完成实现 | 使用 PostgreSQL 持久化 LangGraph checkpoint |
| 2026-12-20 | 图组织相关设计与验收被新需求替代 | 单 Agent Graph 不再使用会话根图 |
| 2026-12-20 | 从原设计文档拆分任务与验收记录 | 建立生命周期文档结构 |
