# DAO 与 Redis 连接层需求

## 1. 文档信息

| 字段 | 值 |
|---|---|
| task_id | `20261207-dao-redis-connection` |
| 状态 | done |
| 负责人 | 工程实现 |
| 创建日期 | 2026-12-07 |
| 更新日期 | 2026-12-20 |
| 对应设计 | [design.md](./design.md) |
| 验收记录 | [acceptance.md](./acceptance.md) |
| 当前架构影响 | [persistence.md](../../../architecture/persistence.md) |

## 2. 背景与问题

项目从 MySQL 迁移到 PostgreSQL/pgvector 和 Redis 后，需要一套统一、异步、可复用的
连接基础设施，明确连接池、Session/客户端生命周期、健康检查、配置校验和关闭顺序。

## 3. 目标

1. 提供 PostgreSQL/pgvector 异步连接池和短生命周期 Session。
2. 提供 Redis 分 DB 客户端和连接池。
3. 配置统一读取 `.env` 并在启动时校验。
4. 在 FastAPI lifespan 中创建、验证和释放连接资源。
5. 连接对象通过 `app.state` 和 FastAPI 依赖显式传递。

## 4. 非目标

- 不实现缓存策略、缓存键、TTL 或缓存回源。
- 不实现业务 Repository 和业务表模型。
- 不重写 Agent 工具。
- 本次不引入 Alembic。

## 5. 范围与约束

- 实施范围：配置、连接创建、Session/客户端获取、健康检查、生命周期释放。
- 技术约束：PostgreSQL 使用 SQLAlchemy Async + `asyncpg`；Redis 使用
  `redis.asyncio`。
- 安全约束：日志和 `repr()` 不泄露密码或完整 DSN。
- 连接约束：同一 Engine 复用连接池，Session 不跨越 LLM 调用或文件生成。

## 6. 验收标准

- `AC-01`：PostgreSQL 配置校验、DSN 生成和密码隐藏正确。
- `AC-02`：`PostgresManager` 提供 connect、close、ping 和 session。
- `AC-03`：Redis DB 范围校验、分 DB 客户端复用和释放正确。
- `AC-04`：`business`、`vector_store` schema 可访问，连接故障快速失败。
- `AC-05`：FastAPI lifespan 正确创建并在异常或关闭时释放连接。
- `AC-06`：单元测试和 PostgreSQL/Redis 集成测试覆盖连接行为。

## 7. 依赖与风险

- 依赖本地 Docker Compose 提供 PostgreSQL 和 Redis。
- 连接池容量需要随 worker 数量规划，避免超过 PostgreSQL `max_connections`。
- Redis 按 DB 创建连接池时需要注意总连接上限。

## 8. 交付物

- `app/infrastructure/postgres/`
- `app/infrastructure/redis/`
- FastAPI lifespan 和依赖获取函数
- `.env.example` 与依赖配置
- `tests/test_infrastructure_connections.py`

## 9. 变更记录

| 日期 | 变更 | 原因 |
|---|---|---|
| 2026-12-07 | 需求提出并完成实现 | 完成 MySQL 到 PostgreSQL/Redis 的基础设施迁移 |
| 2026-12-20 | 从原设计文档拆分任务与验收记录 | 建立生命周期文档结构 |
