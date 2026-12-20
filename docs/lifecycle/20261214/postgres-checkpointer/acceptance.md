# PostgreSQL Checkpointer 验收报告

## 1. 验收信息

| 字段 | 值 |
|---|---|
| task_id | `20261214-postgres-checkpointer` |
| 验收状态 | passed |
| 最新验收轮次 | Round 1（基础能力）；后续图组织部分被替代 |
| 验收日期 | 2026-12-14；2026-12-20 补充归档 |
| 对应任务 | [task.md](./task.md) |
| 对应设计 | [design.md](./design.md) |

## 2. 验收范围

本轮验收只确认 PostgreSQL checkpointer 的连接池、schema、初始化、生命周期和状态恢复。
原设计中关于 `create_session_graph()` 和会话根图路由的部分不被本次验收采纳为最终方案，
已由 [20261220-agent-graph-factory](../../20261220/agent-graph-factory/design.md) 替代。

## 3. 验收标准结果

| 验收标准 | 结果 | 证据 |
|---|---|---|
| `AC-01` AsyncPostgresSaver 与独立连接池 | 通过 | `PostgresCheckpointerManager` 及管理器单元测试 |
| `AC-02` schema 与搜索路径隔离 | 通过 | 启动 schema 校验、错误 schema 测试、live checkpointer 测试 |
| `AC-03` 配置和敏感信息 | 通过 | DSN 生成、非法 schema、连接池边界测试 |
| `AC-04` lifespan 与资源释放 | 通过 | 连接、关闭和启动失败清理测试；API lifespan 测试 |
| `AC-05` 重启后状态恢复 | 通过 | `test_live_checkpointer_persists_state_in_checkpoint_schema` |
| `AC-06` 自动化验证 | 通过 | PostgreSQL 单元及集成测试 |

## 4. 问题清单

### 阻塞问题

无遗留阻塞问题。

### 历史替代项

- 会话根图、Agent 子图 namespace 和 `agent_id` 图内路由方案未作为当前架构采用。
- 当前顶层图使用 `agent:<agent_id>:<session_id>` 组合 key，详见后续验收记录。

## 5. 自动化与人工验证

### 自动化测试

```bash
RUN_INTEGRATION_TESTS=1 .venv/bin/pytest tests/test_postgres_checkpointer.py -q
```

相关测试：

- `test_postgres_settings_builds_psycopg_dsn_without_masking_for_driver`
- `test_postgres_settings_reject_unsafe_checkpointer_schema`
- `test_postgres_settings_reject_invalid_checkpointer_pool_bounds`
- `test_checkpointer_manager_requires_initialization`
- `test_checkpointer_manager_connects_verifies_schema_and_closes`
- `test_checkpointer_manager_rejects_missing_schema`
- `test_checkpointer_manager_closes_pool_on_connect_failure`
- `test_live_checkpointer_persists_state_in_checkpoint_schema`

当前全量集成回归结果：`65 passed`。

### 前端或人工验证

无前端界面变更。

## 6. 验收结论

**通过（仅 checkpointer 基础能力）。** Checkpointer 状态持久化、schema 隔离和生命周期
符合任务目标。原设计中的会话根图方案已被后续需求替代，不再属于当前架构。

## 7. 验收轮次记录

### Round 1

- 日期：2026-12-14
- 状态：passed
- 结论：PostgreSQL checkpointer 基础能力验收通过。
- 补充说明：2026-12-20 新需求替代了图组织部分，并完成文档归档。
