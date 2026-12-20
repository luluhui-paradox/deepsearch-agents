# 系统总体架构

## 1. 当前架构依据

- [20261205-agent-event-monitoring](../lifecycle/20261205/agent-event-monitoring/task.md)
- [20261207-dao-redis-connection](../lifecycle/20261207/dao-redis-connection/task.md)
- [20261214-postgres-checkpointer](../lifecycle/20261214/postgres-checkpointer/task.md)
- [20261220-agent-graph-factory](../lifecycle/20261220/agent-graph-factory/task.md)

## 2. 系统边界

项目由三个运行部分组成：

```text
React/Vite 前端
        |
        | HTTP API + WebSocket
        v
FastAPI 服务
  ├── Agent 执行运行时
  ├── 公共会话历史 Repository
  ├── PostgreSQL 业务连接池
  ├── Redis 分 DB 连接池
  └── PostgreSQL Checkpointer 连接池
        |
        v
PostgreSQL/pgvector + Redis + 外部模型/搜索/知识库服务
```

FastAPI 进程内不保存固定 `CompiledStateGraph`，只保存基础设施管理器、共享
checkpointer、Agent 工厂注册表和按外部会话 ID 登记的后台任务。

## 3. 组件职责

| 组件 | 主要职责 | 生命周期 |
|---|---|---|
| `app/api/server.py` | HTTP/WebSocket 入口、任务校验、取消和后台任务登记 | 应用级 |
| `app/agent/agent_runtime.py` | Agent 工厂注册表、后台图构建、任务执行和公共历史接入 | 应用级模块 |
| `app/agent/research_agent.py` | `research` 顶层 Agent 的组件组装与图工厂 | 应用级模块 |
| `app/api/agent_events.py` | LangGraph 事件归一化、脱敏、截断和发布 | 任务级 |
| `app/api/monitor.py` | 按外部 `thread_id` 管理 WebSocket 和发送事件 | 应用级 |
| `PostgresManager` | 业务 SQLAlchemy Engine、Session 工厂和连接池 | 应用级 |
| `SessionHistoryRepository` | 公共历史增量读取、事务写入和游标推进 | 应用级 |
| `RedisManager` | Redis 0–15 DB 的客户端和连接池 | 应用级 |
| `PostgresCheckpointerManager` | psycopg 连接池和共享 `AsyncPostgresSaver` | 应用级 |
| `CompiledStateGraph` | 当前任务选中 Agent 的顶层图 | 任务级 |

## 4. 主要任务链路

```text
POST /api/task
  -> 校验 thread_id 和 agent_id 白名单
  -> 取消同会话的旧后台任务
  -> 登记并启动 run_deep_agent() 后台协程
  -> 立即返回 started 和 thread_id

后台 run_deep_agent()
  -> 准备会话目录和上传文件
  -> 在线程池中按 agent_id 编译单张顶层 Agent 图
  -> 读取当前 Agent 尚未消费的其他 Agent 公共消息
  -> 以 messages 为输入执行 astream_events(version="v2")
  -> 事件经 GraphEventNormalizer 发布到 WebSocket
  -> 从图状态读取最终回答
  -> 在一个数据库事务中写入本轮公共消息并推进游标
  -> 发布 task_result；失败时发布 error
```

## 5. 资源生命周期

FastAPI 启动顺序：

```text
PostgreSQL 业务连接池 connect
  -> 公共历史 Repository 验证/创建表
  -> Redis 默认 DB connect
  -> Checkpointer schema 校验、连接池 connect、setup()
  -> 写入 app.state
```

FastAPI 关闭顺序：

```text
Checkpointer 连接池 close
  -> Redis 所有已创建客户端 close
  -> PostgreSQL 业务连接池 dispose
```

连接或初始化失败时快速失败，并按已创建资源逆序清理。应用启动阶段不构造任何具体
Agent 图。

## 6. 外部依赖

- PostgreSQL/pgvector：业务数据、向量数据和 LangGraph checkpoint。
- Redis：按逻辑 DB 划分的客户端与连接池；当前连接层不定义缓存策略。
- 外部模型服务：由 DeepAgent 主智能体使用。
- Tavily 和 RAGFlow：由 research Agent 内部子智能体按需调用。

## 7. 当前部署边界

- `active_tasks` 用于单进程内的同会话旧任务取消。
- 公共历史写入事务使用 PostgreSQL advisory lock 保证多 worker 写入顺序。
- 分布式任务调度、跨进程全任务互斥和 checkpoint 清理策略不在当前实现范围内。
