# 工程生命周期索引

`lifecycle/` 按需求保存软件工程实施过程。每个需求目录包含：

| 文件 | 职责 |
|---|---|
| `task.md` | 需求背景、目标、非目标、范围、约束和验收标准 |
| `design.md` | 该需求采用的实施设计、决策和替代关系 |
| `acceptance.md` | 验收轮次、测试证据、问题、结论和复验记录 |

目录命名：

```text
lifecycle/YYYYMMDD/<requirement-slug>/
```

日期表示需求创建日期，后续修订不改变目录名。新文档可从
[`_template/`](./_template) 复制。

## 需求索引

| task_id | 日期 | 需求 | 状态 | 当前架构影响 | 替代关系 |
|---|---|---|---|---|---|
| [20261205-agent-event-monitoring](./20261205/agent-event-monitoring/task.md) | 2026-12-05 | 智能体事件监控 | done | [agent-runtime](../architecture/agent-runtime.md)、[interfaces](../architecture/interfaces.md) | - |
| [20261207-dao-redis-connection](./20261207/dao-redis-connection/task.md) | 2026-12-07 | DAO 与 Redis 连接层 | done | [persistence](../architecture/persistence.md) | - |
| [20261214-postgres-checkpointer](./20261214/postgres-checkpointer/task.md) | 2026-12-14 | PostgreSQL Checkpointer | done | [persistence](../architecture/persistence.md) | 图组织章节被 20261220 需求替代 |
| [20261220-agent-graph-factory](./20261220/agent-graph-factory/task.md) | 2026-12-20 | 按 agent_id 创建单 Agent Graph | done | [agent-runtime](../architecture/agent-runtime.md)、[persistence](../architecture/persistence.md) | 替代 20261214 的会话根图方案 |

## 状态约定

- 需求状态：`draft`、`approved`、`in_progress`、`in_review`、`done`、`cancelled`
- 设计状态：`draft`、`approved`、`partially-superseded`、`superseded`
- 验收状态：`pending`、`failed`、`passed`

## 追溯规则

1. 需求验收标准使用 `AC-01`、`AC-02` 等稳定编号。
2. `design.md` 说明每个验收标准的设计落点。
3. `acceptance.md` 逐项记录验收结果和证据。
4. 设计被后续需求替代时，不删除历史文档，只增加替代链接和状态。
5. 只有验收通过且仍然有效的设计，才能同步到 `docs/architecture/`。
