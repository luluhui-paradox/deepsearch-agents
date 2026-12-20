# 单 Agent Graph 验收报告

## 1. 验收信息

| 字段 | 值 |
|---|---|
| task_id | `20261220-agent-graph-factory` |
| 验收状态 | passed |
| 最新验收轮次 | Round 2 |
| 验收日期 | 2026-12-20 |
| 代码基线 | 当前工作区未提交实现 |
| 对应任务 | [task.md](./task.md) |
| 对应设计 | [design.md](./design.md) |

## 2. 验收范围

验收覆盖单 Agent 顶层图、后台任务调度、checkpoint 组合 key、公共会话历史、
Agent 私有上下文隔离、客户端 ID 校验、历史查询接口、前端恢复及自动化测试。

## 3. 验收标准结果

| 验收标准 | 结果 | 证据 |
|---|---|---|
| `AC-01` 删除根图并按 `agent_id` 建图 | 通过 | 生产代码已无 `create_session_graph()`、`SessionState`；只调用选中工厂 |
| `AC-02` HTTP 仅校验并提交后台任务 | 通过 | [server.py](../../../../app/api/server.py) 不在请求阶段构造图；未知 Agent 返回 `400` |
| `AC-03` 线程池构建不阻塞事件循环 | 通过 | `test_graph_construction_does_not_block_event_loop` |
| `AC-04` messages-only 输入和组合 checkpoint key | 通过 | `test_run_deep_agent_creates_graph_in_background_and_records_history` |
| `AC-05` 公共历史与私有状态分离 | 通过 | 本单元、行为及 PostgreSQL 集成测试 |
| `AC-06` 事务、回滚与并发游标 | 通过 | Repository 单元测试、两个 worker 并发测试、回滚集成测试 |
| `AC-07` 历史查询与前端恢复 | 通过 | API 测试、前端 `sessionHistory.test.ts`、前端构建 |
| `AC-08` `thread_id` 安全校验 | 通过 | 任务、上传、取消、历史查询及后台入口测试 |
| `AC-09` 异常、取消和持久化失败事件 | 通过 | 工厂失败、取消、公共历史提交失败测试 |
| `AC-10` 完整自动化验证 | 通过 | 后端 `65 passed`；前端 `5 passed`；构建通过 |

## 4. 问题清单

### 阻塞问题

无遗留阻塞问题。Round 1 的四个阻塞项均已在 Round 2 关闭。

### 非阻塞问题

- 跨进程运行同一 `session_id` 时，当前只在公共历史写入事务中使用 advisory lock，
  不提供覆盖整个任务生命周期的全局互斥；分布式任务调度不在本次范围。
- 多 worker 部署若共享同一会话工作目录，仍建议后续通过任务所有权或分布式锁避免
  文件产物竞争。

## 5. 自动化与人工验证

### 自动化测试

```bash
RUN_INTEGRATION_TESTS=1 .venv/bin/pytest -q
pnpm --dir frontend test
pnpm --dir frontend build
git diff --check
```

结果：

- 后端单元及 PostgreSQL/Redis 集成测试：`65 passed`
- 前端 Vitest：`5 passed`
- TypeScript 检查和 Vite 构建：通过
- `git diff --check`：通过
- 本次新增及修改 Python 文件 Ruff 检查：通过

### 前端或人工验证

前端可按 `run_id` 将公共消息恢复为问答轮次，历史轮次不展示伪造工具过程。

## 6. 验收结论

**通过。** 核心架构、公共历史、checkpoint 隔离、前端恢复和并发游标均符合任务及设计
要求；Round 1 阻塞项已全部修复并完成回归验证。

## 7. 验收轮次记录

### Round 1

- 日期：2026-12-20
- 状态：failed
- 初始测试结果：后端 `43 passed`；前端 `5 passed`；构建通过。
- 阻塞问题：
  1. 客户端 `thread_id` 未校验，存在路径穿越和路由不兼容风险。
  2. 多 worker 并发时游标可能推进到当前 Agent 自身高序号，从而跳过其他 Agent 消息。
  3. 旧 checkpointer 设计文档仍将会话根图描述为当前推荐方案。
  4. 未覆盖未选中工厂隔离、事件循环响应、嵌套 namespace、事务回滚和完整切换链路。

### Round 2

- 日期：2026-12-20
- 状态：passed
- 修正内容：
  1. 增加统一 `thread_id` 白名单校验，覆盖任务、上传、取消、历史查询和后台入口。
  2. 待消费查询排除当前 Agent 自身消息；游标只推进到本次实际读取的其他 Agent 消息。
  3. 清理旧设计文档中的冲突表述，并把当前有效架构同步到 `docs/architecture/`。
  4. 补齐工厂隔离、事件循环响应、嵌套 namespace、事务回滚、双连接并发游标和完整
     research → database → research 集成测试。
- 复验结果：后端 `65 passed`，前端 `5 passed`，前端构建通过。
