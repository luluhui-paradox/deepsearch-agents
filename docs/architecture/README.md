# 当前系统架构索引

本目录只描述当前已经验收并实际生效的系统架构。历史方案、实施过程和旧设计保留在
[`docs/lifecycle/`](../lifecycle/README.md)，不在这里形成第二套“当前方案”。

## 文档列表

| 文档 | 内容 |
|---|---|
| [overview.md](./overview.md) | 系统边界、组件职责、主要请求链路和资源生命周期 |
| [agent-runtime.md](./agent-runtime.md) | Agent 注册表、单 Agent Graph、后台执行、事件流和会话历史 |
| [persistence.md](./persistence.md) | PostgreSQL、Checkpoint、Redis、公共历史表和游标语义 |
| [interfaces.md](./interfaces.md) | HTTP API、WebSocket 事件、ID 和配置契约 |

## 更新规则

1. 只有需求验收通过且仍然有效的行为才能同步到本目录。
2. 每篇文档列出“当前架构依据”的生命周期需求。
3. 被替代的设计不复制到本目录，只在相关页面链接新的权威说明。
4. 修改当前架构时，同时检查对应生命周期需求是否新增或更新。

## 当前架构依据

- [20261205-agent-event-monitoring](../lifecycle/20261205/agent-event-monitoring/task.md)
- [20261207-dao-redis-connection](../lifecycle/20261207/dao-redis-connection/task.md)
- [20261214-postgres-checkpointer](../lifecycle/20261214/postgres-checkpointer/task.md)
- [20261220-agent-graph-factory](../lifecycle/20261220/agent-graph-factory/task.md)
