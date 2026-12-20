# PostgreSQL Checkpointer 设计（评审稿）

| 字段 | 值 |
|---|---|
| task_id | `20261214-postgres-checkpointer` |
| 设计状态 | partially-superseded |
| 对应任务 | [task.md](./task.md) |
| 验收记录 | [acceptance.md](./acceptance.md) |
| 当前架构 | [persistence.md](../../../architecture/persistence.md)、[agent-runtime.md](../../../architecture/agent-runtime.md) |

> **历史设计说明**
>
> 本文中第 12、15、16、17、18、19、22、23 节关于
> `create_session_graph()`、会话根图、Agent 子图路由和 `agent_id` 图内路由的
> 内容，已被
> [单 Agent Graph 设计](../../20261220/agent-graph-factory/design.md)
> 替代并完成实施。
>
> 当前实现为：每个任务按 `agent_id` 在后台只编译一张顶层 Agent 图，直接使用
> `agent:<agent_id>:<session_id>` checkpoint key；公共会话历史由业务表持久化，
> Agent 私有状态由 checkpointer 隔离，不再创建包含全部 Agent 的会话根图。
> PostgreSQL checkpointer 的连接池、schema、生命周期和依赖章节仍然有效。

## 1. 文档状态

- 状态：checkpointer 基础方案已通过验收；会话根图相关章节已由后续需求替代
- 目标：将 DeepAgent 的 `InMemorySaver` 替换为 PostgreSQL checkpointer
- 核心方案：共享 checkpointer，按前端 `agent_id` 创建本次任务的 Agent
- 不在本次范围：checkpoint 归档、业务表 DAO、Redis 缓存策略

## 2. 核心结论

> **已被替代：** 下方涉及 `create_session_graph()` 和 `agent_id` 图内路由的推荐
> 结构不再采用。当前任务在 HTTP 层快速提交，后台只编译选中的单 Agent 图。完整
> 流程见
> [单 Agent Graph 设计](../../20261220/agent-graph-factory/design.md)。

不要求在整个 FastAPI 生命周期中创建唯一的 `CompiledStateGraph`。

需要应用级生命周期管理的是：

- PostgreSQL 业务连接池
- Redis 连接管理器
- PostgreSQL Checkpointer 连接池
- `AsyncPostgresSaver`
- Agent 工厂注册表

不需要应用级生命周期管理的是：

- 某个固定 `CompiledStateGraph`
- 按 `session_id` 缓存的 Agent

推荐结构：

```text
FastAPI lifespan
  -> 创建 PostgresManager
  -> 创建 RedisManager
  -> 创建 PostgresCheckpointerManager
  -> AsyncPostgresSaver.setup()
  -> 保存 checkpointer 和 Agent 工厂注册表到 app.state

POST /api/task
  -> 读取 agent_id、thread_id
  -> 从 Agent 工厂注册表创建 Agent 子图
  -> 组装会话根图并编译 CompiledStateGraph
  -> 使用 agent_id 路由到对应 Agent 子图
  -> run_deep_agent(..., agent_id, compiled_session_graph)

FastAPI shutdown
  -> 关闭 checkpointer 连接池
  -> 关闭 Redis
  -> 关闭业务 PostgreSQL 连接池
```

`CompiledStateGraph` 不保存会话状态。会话状态由 `AsyncPostgresSaver` 按
`thread_id` 持久化。Agent 子图状态使用 LangGraph 生成的子图 namespace 隔离。

## 3. 当前实现与问题

当前主智能体在模块导入阶段创建：

```python
main_agent = create_deep_agent(
    model=model,
    system_prompt=main_agent_content["system_prompt"],
    tools=[...],
    checkpointer=InMemorySaver(),
    subagents=[...],
)
```

当前问题：

1. `InMemorySaver` 只保存在进程内存中，应用重启后 checkpoint 会丢失。
2. 当前错误导入为：

   ```python
   from langgraph.checkpoint.memory import InMemorySaver, PostgresSaver
   ```

   `PostgresSaver` 不属于 `langgraph.checkpoint.memory`。
3. 项目尚未安装 `langgraph-checkpoint-postgres` 和 `psycopg[binary,pool]` 依赖。
4. 模块级固定 Agent 无法支持前端按会话选择 Agent。
5. `run_deep_agent()` 和 `_read_final_answer()` 直接引用模块级 `main_agent`，
   无法切换本次任务选择的 Agent。
6. PostgreSQL checkpointer 不能和 Agent 一样按普通模块导入创建。它需要连接池、
   启动验证、表初始化和关闭逻辑。

## 4. 生命周期边界

| 对象 | 生命周期 | 原因 |
|---|---|---|
| `PostgresManager` | 应用级 | 复用业务数据库连接池 |
| `RedisManager` | 应用级 | 复用 Redis 分 DB 连接池 |
| `AsyncPostgresSaver` | 应用级 | 多任务共享，状态按 `thread_id` 隔离 |
| psycopg checkpoint pool | 应用级 | 连接池创建和关闭成本高 |
| Agent 工厂注册表 | 应用级 | 只保存 Agent 定义，不保存会话状态 |
| `CompiledStateGraph` | 任务级或 Agent 类型级 | 图结构可重建，状态保存在 checkpointer |
| `thread_id` | 会话级 | 区分不同会话的持久化状态 |

## 5. 使用 AsyncPostgresSaver

当前 Agent 使用异步接口：

```python
await compiled_agent.astream_events(...)
await compiled_agent.aget_state(...)
```

因此使用异步 Saver：

```python
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
```

不使用同步 Saver：

```python
from langgraph.checkpoint.postgres import PostgresSaver
```

同步 Saver 适合同步 graph。本项目使用 FastAPI、异步 Agent 和后台 `asyncio.Task`，
使用 `AsyncPostgresSaver` 可以避免额外线程池和事件循环阻塞。

## 6. Checkpointer 与业务数据库连接池

术语说明：

- `psycopg` 是 Python 的 PostgreSQL 数据库驱动，负责发送 SQL 和接收查询结果。
- `psycopg_pool` 是 psycopg 官方配套的连接池实现。
- `psycopg[binary,pool]` 表示安装 psycopg、预编译二进制依赖和连接池附加包。
- `psycopg` 不是 ORM，也不是数据库本身。

LangGraph Postgres Saver 使用 psycopg 3 API，因此需要 `psycopg` 驱动和
`psycopg_pool.AsyncConnectionPool`。

项目会有两套 PostgreSQL 连接池：

```text
PostgresManager
  -> SQLAlchemy Async + asyncpg
  -> Repository / 业务数据查询

PostgresCheckpointerManager
  -> psycopg + psycopg_pool
  -> LangGraph checkpoint
```

两者连接同一个 `deepsearch_db`，但不能共用 Engine：

- SQLAlchemy Engine 不能直接作为 LangGraph checkpointer
- LangGraph Postgres Saver 需要 psycopg 驱动和 psycopg_pool 连接池
- 两个连接池的容量、用途和关闭方式不同

## 7. Checkpoint 表位置

checkpoint 表使用独立的 `checkpoint` schema，不放在 `business`、`vector_store`
或 `public`：

```text
deepsearch_db
├── business         业务表
├── vector_store     向量表
├── checkpoint       LangGraph checkpoint
│   ├── checkpoints
│   ├── checkpoint_blobs
│   ├── checkpoint_writes
│   └── checkpoint_migrations
└── public           扩展和通用对象
```

初始化阶段先创建 schema：

```sql
CREATE SCHEMA IF NOT EXISTS checkpoint AUTHORIZATION deep_agent;
```

`AUTHORIZATION` 使用应用数据库角色；如果角色名调整，需要同步修改初始化脚本。

这些表由 `AsyncPostgresSaver.setup()` 创建和迁移，不手工维护。

`AsyncPostgresSaver.setup()` 内部使用不带 schema 前缀的表名，例如
`checkpoints` 和 `checkpoint_migrations`。因此 checkpointer 连接必须使用：

```sql
SET search_path TO checkpoint, public;
```

不能在全局数据库或全局角色上修改 `search_path`，否则可能影响业务查询中未显式指定
schema 的语句。`search_path` 只配置在 checkpointer 的连接池连接上。

checkpoint 表不属于业务模型，不放入 `business` 或 `vector_store`。

## 8. 依赖设计

新增依赖：

```text
langgraph-checkpoint-postgres
psycopg[binary,pool]
```

当前版本上下文：

```text
langgraph==1.2.25
langgraph-checkpoint==4.3.2
```

具体版本使用 `uv` 解析并写入：

```text
pyproject.toml
uv.lock
```

安装后验证：

```python
import psycopg
import psycopg_pool
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
```

## 9. Checkpointer 目录与职责

在现有 infrastructure 架构中增加：

```text
app/infrastructure/postgres/
├── __init__.py
├── errors.py
├── health.py
├── manager.py
├── settings.py
└── checkpointer.py
```

`checkpointer.py` 提供：

```python
class PostgresCheckpointerManager:
    async def connect(self) -> None: ...
    async def close(self) -> None: ...
    def get_checkpointer(self) -> AsyncPostgresSaver: ...
```

职责：

- 创建 `psycopg_pool.AsyncConnectionPool`
- 验证 checkpoint 数据库连接
- 创建 `AsyncPostgresSaver`
- 启动时执行 `setup()`
- 关闭时释放连接池

## 10. Checkpointer 配置

建议增加：

```env
POSTGRES_CHECKPOINTER_SCHEMA=checkpoint
POSTGRES_CHECKPOINTER_POOL_MIN_SIZE=1
POSTGRES_CHECKPOINTER_POOL_MAX_SIZE=5
POSTGRES_CHECKPOINTER_CONNECT_TIMEOUT=10
```

复用现有连接信息：

```env
POSTGRES_HOST=localhost
POSTGRES_PORT=5433
POSTGRES_USER=deep_agent
POSTGRES_PASSWORD=deep_agent
POSTGRES_DB=deepsearch_db
```

SQLAlchemy 使用：

```text
postgresql+asyncpg://...
```

psycopg 使用：

```text
postgresql://...
```

建议在 `PostgresSettings` 增加：

```python
@property
def psycopg_dsn(self) -> str:
    return self.dsn.set(drivername="postgresql").render_as_string(
        hide_password=False,
    )
```

该连接串包含密码，只能传给连接池构造器，不能写入日志。

`POSTGRES_CHECKPOINTER_SCHEMA` 必须是受控的 PostgreSQL 标识符，默认值为
`checkpoint`。生产环境建议在配置层校验格式，并使用 `psycopg.sql.Identifier`
拼接，避免把环境变量直接拼进 SQL。

应用数据库角色需要拥有该 schema 的 `USAGE` 和 `CREATE` 权限。checkpoint 表创建后，
运行期需要表级读写权限。

## 11. Checkpointer Manager 实现草案

```python
from psycopg import AsyncConnection, sql
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver


class PostgresCheckpointerManager:
    def __init__(self, settings: PostgresSettings) -> None:
        self.settings = settings
        self.pool = None
        self.checkpointer = None

    async def connect(self) -> None:
        self.pool = AsyncConnectionPool(
            conninfo=self.settings.psycopg_dsn,
            min_size=self.settings.checkpointer_pool_min_size,
            max_size=self.settings.checkpointer_pool_max_size,
            open=False,
            kwargs={
                "autocommit": True,
                "prepare_threshold": 0,
                "row_factory": dict_row,
            },
            configure=self._configure_connection,
        )

        await self.pool.open(
            wait=True,
            timeout=self.settings.checkpointer_connect_timeout,
        )

        self.checkpointer = AsyncPostgresSaver(self.pool)
        await self.checkpointer.setup()

    async def _configure_connection(
        self,
        connection: AsyncConnection,
    ) -> None:
        await connection.execute(
            sql.SQL("SET search_path TO {}, public").format(
                sql.Identifier(self.settings.checkpointer_schema)
            )
        )

    async def close(self) -> None:
        if self.pool is not None:
            await self.pool.close()
            self.pool = None
            self.checkpointer = None

    def get_checkpointer(self) -> AsyncPostgresSaver:
        if self.checkpointer is None:
            raise RuntimeError("Checkpointer 尚未初始化")
        return self.checkpointer
```

失败行为：

- 配置错误：阻止应用启动。
- 连接或鉴权失败：关闭已创建资源并阻止启动。
- `setup()` 失败：关闭连接池并阻止启动。
- 不自动降级到 `InMemorySaver`，避免生产环境误以为 checkpoint 已持久化。
- 每条新连接都通过 `configure` 设置 `search_path=checkpoint,public`。
- 连接池必须使用 `row_factory=dict_row`，否则 `setup()` 迁移无法按列名读取版本。

## 12. Agent 子图工厂注册表

> **已被替代：** 工厂不再返回用于会话根图的 Agent 子图。当前实现中，工厂直接返回
> 本次任务要执行的顶层 Agent 图，不遍历或编译其他 Agent。详见
> [单 Agent Graph 设计](../../20261220/agent-graph-factory/design.md)
> 第 5 至 8 节。

前端允许选择 Agent，因此建议使用服务端白名单注册表：

```python
AgentFactory = Callable[[BaseCheckpointSaver], CompiledStateGraph]

AGENT_REGISTRY: dict[str, AgentFactory] = {
    "research": create_research_agent,
    "database": create_database_agent,
}
```

示例：

```python
def create_research_agent(checkpointer):
    return create_deep_agent(
        model=research_model,
        system_prompt=research_prompt,
        tools=[...],
        checkpointer=checkpointer,
        subagents=[...],
    )
```

约束：

- 前端只能提交固定白名单中的 `agent_id`。
- 禁止根据任意模块名、类名或路径动态导入 Agent。
- 工厂接收共享 checkpointer。
- 工厂返回可加入会话根图的 Agent 子图。
- Agent 子图按任务或 Agent 类型创建。
- 不在 Agent 工厂中重新创建 PostgreSQL 连接池。

测试可使用：

```python
create_research_agent(InMemorySaver())
```

生产使用：

```python
create_research_agent(checkpointer_manager.get_checkpointer())
```

Agent 工厂的返回值不会直接作为 API 的顶层图执行，而是作为 `create_session_graph()`
的节点加入会话根图。

## 13. FastAPI lifespan

生命周期中创建基础设施和 Agent 工厂注册表，不创建固定 Agent：

```python
postgres = PostgresManager(PostgresSettings())
redis = RedisManager(RedisSettings())
checkpointer_manager = PostgresCheckpointerManager(postgres.settings)

await postgres.connect()
await redis.connect()
await checkpointer_manager.connect()

app.state.postgres = postgres
app.state.redis = redis
app.state.checkpointer_manager = checkpointer_manager
app.state.checkpointer = checkpointer_manager.get_checkpointer()
app.state.agent_registry = AGENT_REGISTRY
```

关闭：

```python
await checkpointer_manager.close()
await redis.close()
await postgres.close()
```

`app.state.checkpointer` 是应用级共享资源；`app.state.agent_registry` 只保存工厂，
不保存某个具体会话的图实例。

## 14. app.state 与 Depends

可以在 lifespan 中创建 Saver，再通过 `Depends` 获取：

```python
def get_checkpointer(request: Request) -> AsyncPostgresSaver:
    return request.app.state.checkpointer


def get_agent_registry(request: Request):
    return request.app.state.agent_registry
```

这不是请求级资源。`Depends` 只是从 `app.state` 中取出应用级对象。

不建议使用请求级 `yield` 创建 Saver：

```python
async def get_checkpointer():
    async with AsyncPostgresSaver.from_conn_string(dsn) as checkpointer:
        yield checkpointer
```

原因是 `/api/task` 使用 `asyncio.create_task()` 启动后台任务。HTTP 请求结束后，
后台 Agent 可能仍在运行；如果 Saver 随请求关闭，checkpoint 写入会失败。

## 15. 前端请求与 Agent 选择

> **已被替代：** 当前 `run_task()` 不调用 `create_session_graph()`，只校验
> `agent_id` 和 `thread_id` 后提交后台任务。`thread_id` 必须满足安全字符白名单。
> 详见新设计第 6 节。

请求模型建议增加：

```python
class TaskRequest(BaseModel):
    query: str
    thread_id: str | None = None
    agent_id: str = "research"
```

任务入口：

```python
async def run_task(
    payload: TaskRequest,
    request: Request,
):
    if payload.agent_id not in request.app.state.agent_registry:
        raise HTTPException(status_code=400, detail="不支持的 Agent")

    thread_id = payload.thread_id or str(uuid.uuid4())
    compiled_session_graph = create_session_graph(
        request.app.state.agent_registry,
        request.app.state.checkpointer,
    )

    task = asyncio.create_task(
        run_deep_agent(
            payload.query,
            thread_id,
            payload.agent_id,
            compiled_session_graph,
        )
    )
```

`CompiledStateGraph` 是包含全部 Agent 子图的会话根图。它不需要绑定某个具体会话，
`agent_id` 通过输入状态完成路由。

## 16. run_deep_agent 调整

> **已被替代：** 当前 `run_deep_agent()` 接收 Agent 工厂、共享 checkpointer 和
> 公共历史 Repository，在后台线程中创建当前 Agent 的单张顶层图。输入不再包含
> `agent_id` 路由字段。详见新设计第 6 节。

```python
async def run_deep_agent(
    task_query: str,
    session_id: str,
    agent_id: str,
    compiled_session_graph,
):
    async for event in compiled_session_graph.astream_events(
        {
            "agent_id": agent_id,
            "messages": [{"role": "user", "content": task_query}],
        },
        config={
            "configurable": {
                "thread_id": session_id,
            }
        },
        version="v2",
    ):
        ...
```

读取最终状态：

```python
async def _read_final_answer(
    config: dict,
    compiled_session_graph,
) -> str:
    snapshot = await compiled_session_graph.aget_state(config)
    ...
```

使用：

```python
config = {
    "configurable": {
        "thread_id": session_id,
    }
}
```

不能继续通过模块级 `main_agent` 隐式读取 Agent。

## 17. thread_id 与 Agent 状态隔离

> **已被替代：** 当前不再使用“会话根图 + 全部 Agent 子图”。每个顶层 Agent 使用
> `agent:<agent_id>:<session_id>` 作为独立 checkpoint key，公共消息通过业务表
> 和 Agent 游标共享。详见新设计第 8、9 节。

本项目采用方案 2：

```text
一个前端会话 = 一个随机 UUID thread_id
一个会话内切换 Agent = 使用同一个 thread_id
不同 Agent 的 checkpoint 状态 = 使用不同子图 namespace 隔离
```

### 17.1 不能直接在顶层 config 写 checkpoint_ns

当前 LangGraph 版本会在非嵌套顶层图启动时清空外部传入的 `checkpoint_ns`。
因此下面这种写法不能形成稳定的 Agent 隔离：

```python
config = {
    "configurable": {
        "thread_id": session_id,
        "checkpoint_ns": f"agent:{agent_id}",
    }
}
```

两个独立顶层 Agent 使用同一个 `thread_id` 时，最终仍会写入相同的顶层 namespace：

```text
thread_id = 同一个 UUID
checkpoint_ns = ""
```

所以不能依赖“不同 Agent 工厂会自动生成不同的顶层 checkpoint_ns”。

### 17.2 使用会话根图 + Agent 子图（已废弃）

方案 2 的落地方式是一个会话根图，根据前端选择路由到对应 Agent 子图：

```text
session_root_graph
  -> research_agent 子图
  -> database_agent 子图
  -> 其他 Agent 子图
```

示意结构：

```python
from langgraph.graph import END, START, StateGraph


def create_session_graph(
    agent_registry,
    checkpointer,
):
    root = StateGraph(SessionState)

    for agent_id, factory in agent_registry.items():
        root.add_node(
            f"agent_{agent_id}",
            factory(checkpointer),
        )

    root.add_conditional_edges(
        START,
        lambda state: f"agent_{state['agent_id']}",
        {
            f"agent_{agent_id}": f"agent_{agent_id}"
            for agent_id in agent_registry
        },
    )

    for agent_id in agent_registry:
        root.add_edge(f"agent_{agent_id}", END)

    return root.compile(checkpointer=checkpointer)
```

同一个 `thread_id` 下，LangGraph 会自动形成类似下面的 checkpoint namespace：

```text
thread_id = session-uuid
checkpoint_ns = ""
checkpoint_ns = agent_research:<task-id>
checkpoint_ns = agent_database:<task-id>
```

顶层会话状态和 Agent 子图状态分开保存。切换 Agent 时只改变路由目标，不改变会话 UUID。

### 17.3 根状态要求

会话根图需要一个所有可选 Agent 都能接受的最小公共状态：

```python
from typing import Literal, TypedDict


class SessionState(TypedDict):
    agent_id: Literal["research", "database"]
    messages: list
```

各 Agent 子图可以选择忽略部分公共字段，但根状态字段和消息结构必须兼容。

如果某个 Agent 需要不同的根状态结构，应在子图入口和出口增加转换节点，不能直接
让不兼容的 state 混用。

### 17.4 切换 Agent 的行为（已废弃）

当 `thread_id` 不变、`agent_id` 改变时：

1. 根图从同一个 `thread_id` 加载会话状态。
2. 条件路由进入新的 Agent 子图。
3. 新 Agent 使用自己的子图 namespace 保存执行 checkpoint。
4. 前端不需要创建新的会话 UUID。
5. 后端不需要保留旧的 Agent 实例。

如果产品要求 Agent 之间共享对话内容，应把共享消息放在根状态中；如果只需要隔离执行
过程，则让各 Agent 子图自行维护状态。

### 17.5 使用独立顶层图时的替代方式（已采用并扩展）

> 当前实现采用该思路并增加了公共会话历史与增量游标；实际 key 格式和完整流程以
> [单 Agent Graph 设计](../../20261220/agent-graph-factory/design.md)
> 第 8、9 节为准。

如果不使用“根图 + 子图”，而是坚持为每个 Agent 单独编译顶层图，那么当前版本需要
使用不同的 LangGraph thread key，例如：

```python
checkpoint_thread_id = f"{session_id}:{agent_id}"
```

这种方式仍然只创建一个前端会话，但每个 Agent 在 checkpointer 中使用不同的
`thread_id`，从而达到状态隔离。该方式不如根图方案直观，因此只作为备选。

## 18. Agent 图缓存策略

> **已被替代：** 第一版不缓存图实例；每个后台任务只创建选中 Agent 的单张图。
> 如后续实测单图构造仍耗时，再按 `agent_id + 图配置版本` 缓存，不按
> `session_id` 缓存。详见新设计第 12 节。

第一版建议每个任务创建会话根图：

```python
compiled_session_graph = create_session_graph(
    agent_registry,
    checkpointer,
)
```

优点：

- 逻辑简单
- 不依赖进程内会话状态
- 多 worker 行为一致
- `agent_id` 在运行输入中决定路由，不固定图实例
- Agent 工厂可以使用最新的前端选择

如果实测图创建开销较大，可以缓存一个包含全部 Agent 子图的会话根图：

```python
app.state.compiled_session_graph: CompiledStateGraph
```

只有以下内容变化时才需要重新创建：

```text
Agent 注册表 + 影响图结构的配置版本
```

不要按 `session_id` 缓存图。会话隔离由 `thread_id` 和 checkpointer 负责；
Agent 区分由根图路由和子图 namespace 负责。

## 19. 执行流程

> **已被替代：** 当前执行流程为：HTTP 校验并提交后台任务 → 后台线程池按
> `agent_id` 创建单张 Agent 图 → 加载其他 Agent 尚未消费的公共历史 → 执行 →
> 事务写入公共历史并推进游标 → monitor 推送结果。详见新设计第 6、9 节。

```text
POST /api/task
  -> 校验 agent_id
  -> 获取或生成 thread_id
  -> 从 agent_registry 创建 Agent 子图
  -> 组装并编译会话根图
  -> 创建后台 run_deep_agent 任务
  -> 根图根据输入 agent_id 路由到 Agent 子图
  -> graph.astream_events 使用 config.thread_id
  -> AsyncPostgresSaver 写入 checkpoint
  -> graph.aget_state 读取最终状态
  -> WebSocket 推送结果
```

同一个会话根图可以服务多个 `thread_id`。不同 thread 的会话状态通过 checkpointer
隔离；同一 thread 下不同 Agent 通过子图 namespace 隔离。

## 20. 连接容量

单进程 PostgreSQL 连接数：

```text
业务 asyncpg 连接池：
  pool_size 5 + max_overflow 10 = 15

Checkpoint psycopg_pool 连接池：
  min_size 1 + 可扩展到 max_size 5

单进程上限：
  15 + 5 = 20
```

如果启动 4 个 Uvicorn worker：

```text
4 * 20 = 80 个连接
```

需要满足：

```text
所有应用连接 + 运维预留 <= PostgreSQL max_connections
```

Agent 图按任务创建不会直接增加数据库连接数。数据库连接数由共享连接池控制。

## 21. Checkpoint 数据增长

`AsyncPostgresSaver.setup()` 会创建 LangGraph 所需表。

需要关注：

- 每个 graph step 都可能生成 checkpoint
- 大量 `thread_id` 会持续增长
- checkpoint 中可能包含用户输入、工具参数和模型消息
- 后续需要设计保留期限、删除和归档策略

第一版不自动删除 checkpoint，避免会话状态意外丢失。

## 22. 测试方案

> **说明：** 本节中关于会话根图路由和子图 namespace 的用例已不再适用；当前测试
> 覆盖单 Agent 后台构造、组合 checkpoint key、公共历史游标、并发一致性和历史
> 查询接口。详见新设计第 15 节。

### 22.1 单元测试

- Agent 注册表拒绝未知 `agent_id`
- Agent 工厂接收 checkpointer 并可构造 Agent 子图
- 会话根图可以根据 `agent_id` 路由到对应子图
- Checkpointer Manager 未初始化时 `get_checkpointer()` 失败
- 图缓存不会按 `session_id` 生成不同图实例
- 配置和连接串不泄露密码

### 22.2 集成测试

- `AsyncPostgresSaver.setup()` 在 `checkpoint` schema 创建 checkpoint 表
- checkpoint 表不会落到 `public`、`business` 或 `vector_store`
- checkpointer 连接的 `search_path` 不影响业务查询连接
- 相同 `thread_id` 在两次 graph 调用之间保留状态
- 不同 `thread_id` 状态隔离
- 相同 `thread_id` 下切换 `agent_id` 时，不同 Agent 子图 namespace 相互隔离
- 顶层 `checkpoint_ns=""` 不承担 Agent 隔离，隔离由子图 namespace 完成
- 应用重启后可以读取已有 checkpoint
- FastAPI lifespan 正常创建和关闭 checkpointer 连接池

```bash
RUN_INTEGRATION_TESTS=1 .venv/bin/pytest -q
```

## 23. 实施顺序

> **已替代：** 第 8 至 10 步中的 `create_session_graph()` 方案未采用。实际实施顺序
> 以
> [单 Agent Graph 设计](../../20261220/agent-graph-factory/design.md)
> 第 16 节为准。

1. 增加 `langgraph-checkpoint-postgres` 和 `psycopg[binary,pool]`。
2. 扩展 `PostgresSettings`，生成 psycopg 连接串。
3. 实现 `PostgresCheckpointerManager`。
4. 将 `main_agent.py` 改为多个 Agent 子图工厂。
5. 增加服务端 `AGENT_REGISTRY`。
6. 在 FastAPI lifespan 中创建共享 checkpointer，不创建固定 Agent。
7. 给任务请求增加 `agent_id`。
8. 实现 `create_session_graph()`，按注册表注册 Agent 子图并配置条件路由。
9. 按任务创建会话根图，输入 `agent_id` 路由到对应 Agent 子图。
10. 修改 `run_deep_agent()` 和 `_read_final_answer()` 接收当前会话根图。
11. 增加 `get_checkpointer()`、`get_agent_registry()` 依赖。
12. 补充 checkpoint 持久化、Agent 切换和子图 namespace 测试。

## 24. 待评审决策

> **说明：** 与图组织方式相关的决策已由新设计确定；本节仅保留 checkpointer
> 基础决策的历史记录。

1. 是否接受额外引入 psycopg 和独立的 psycopg_pool checkpoint 连接池。
2. checkpoint schema 名称是否固定为 `checkpoint`。
3. Checkpoint 连接池是否采用 `min_size=1`、`max_size=5`。
4. 启动时是否自动执行 `setup()`，还是提供独立迁移命令。
5. 是否保留 `InMemorySaver` 作为测试专用模式。
6. 会话根图默认按任务创建，还是按 Agent 注册表版本缓存。
7. checkpoint 数据是否需要第一版就设计保留期限。
