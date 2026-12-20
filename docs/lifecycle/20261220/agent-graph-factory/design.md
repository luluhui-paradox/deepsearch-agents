# 按 agent_id 创建单 Agent Graph 设计（评审稿）

| 字段 | 值 |
|---|---|
| task_id | `20261220-agent-graph-factory` |
| 设计状态 | approved |
| 对应任务 | [task.md](./task.md) |
| 验收记录 | [acceptance.md](./acceptance.md) |
| 当前架构 | [agent-runtime.md](../../../architecture/agent-runtime.md)、[persistence.md](../../../architecture/persistence.md) |

## 1. 文档状态

- 设计状态：已评审并通过复验
- 日期：2026-12-20
- 目标：取消包含全部可选 Agent 的会话根图，改为在任务启动时按 `agent_id`
  只创建并编译对应的 Agent Graph
- 不在本次范围：Agent 目录管理接口、前端 Agent 选择器、旧 checkpoint 数据迁移、
  图实例缓存、分布式任务调度

本文替代
[PostgreSQL Checkpointer 设计](../../20261214/postgres-checkpointer/design.md)
中关于“会话根图 + 全部 Agent 子图”的决策，包括第 12、15、16、17、18、19、23
节中的相关实现方式。
PostgreSQL checkpointer 的连接池、schema、生命周期和依赖设计继续沿用原文档。

## 2. 背景与问题

当前实现中：

1. `AGENT_REGISTRY` 保存 `agent_id -> AgentFactory`。
2. `create_session_graph()` 会遍历整个注册表。
3. 遍历过程中，每个工厂都会被调用并返回一张已经编译的 Agent 子图。
4. 所有 Agent 子图都会作为节点加入同一个 `SessionState` 根图。
5. 每次 `POST /api/task` 都会重新执行上述完整过程。

这会带来几个问题：

- 编译成本按“项目中全部可选 Agent 数量”增长，而不是按“本次选择的 Agent”增长。
- 任意一个 Agent 的依赖、构造错误或配置问题，都可能影响其他 Agent 的任务启动。
- 为了挂载所有子图，根图需要维护所有 Agent 都必须兼容的公共状态
  `SessionState`，限制了不同 Agent 使用各自状态结构的能力。
- 每个任务都会多出根图节点和根图 checkpoint，增加图结构与持久化开销。
- 新增一个顶层 Agent 会扩大每次任务创建的图，存在明显的横向耦合。

目标结构应当改为：

```text
AGENT_REGISTRY
  ├── "research" -> create_research_agent
  ├── "database" -> create_database_agent
  └── "knowledge" -> create_knowledge_agent

POST /api/task(agent_id="research")
  -> 只查找 "research" 对应的工厂
  -> 只调用 create_research_agent(shared_checkpointer)
  -> 得到一张独立的 CompiledStateGraph
  -> 直接作为本次任务的顶层图执行
```

## 3. 核心结论

1. 删除任务执行链路中的 `create_session_graph()` 和 `SessionState`。
2. `agent_id` 是服务端白名单中的稳定标识，注册表以 `agent_id` 为 key。
   客户端传入的 `thread_id` 必须通过安全字符白名单校验，禁止路径穿越和带 `/`
   的会话 ID。
3. 每个任务只按选中的 `agent_id` 创建一张顶层 Agent 图，编译范围不包含其他可选
   Agent。
4. 该图直接接收 `checkpointer` 并作为顶层图执行，不再作为会话根图的子图。
5. 应用级仍只保留共享 checkpointer 和 Agent 工厂注册表，不保留固定图实例。
6. 对外仍使用原来的 `session_id`（即前端 `thread_id`）完成 WebSocket、上传文件、
   输出目录和任务取消；内部 checkpoint 使用
   `build_checkpoint_thread_id(session_id, agent_id)` 生成的组合键。
7. DeepAgent 内部的搜索、知识库等子智能体仍由当前顶层 Agent 自己声明和编译，
   它们属于该 Agent 的内部结构，不进入顶层 `AGENT_REGISTRY`。

其中第 6 点是必须项：直接把不同的 CompiledStateGraph 绑定到同一个 LangGraph
`thread_id`，会让它们共用顶层 `checkpoint_ns=""`，导致不同 Agent 的消息状态
互相污染，详见第 8 节。

结合评审确认，执行模型进一步明确为：

8. HTTP 请求只校验并提交任务；Agent Graph 的创建、执行和异常事件全部交给后台
   任务完成，并通过 monitor 推送事件。
9. 会话公共历史按 `session_id` 共享并持久化；Agent 私有执行上下文按
   `(session_id, agent_id)` 隔离。切换 Agent 时可以读取同一会话的公共历史，
   但不会继承其他 Agent 的工具调用、内部消息或私有 checkpoint。
10. 本方案直接切换，不兼容旧 checkpoint 结构，也不实现历史数据迁移。

## 4. 概念边界

文档中的几个对象需要明确区分：

| 概念 | 含义 | 是否由 `/api/task` 选择 |
|---|---|---|
| 可选顶层 Agent | 用户可选择、拥有公开 `agent_id` 的 Agent | 是 |
| Agent 工厂 | 接收 checkpointer，返回一张 CompiledStateGraph 的函数 | 否 |
| Agent Graph | 某次任务按工厂创建出的顶层 CompiledStateGraph | 否 |
| 内部子智能体 | DeepAgent 通过 `task` 工具调用的搜索、知识库等子图 | 否 |
| `session_id` | 前端会话 ID，用于 WebSocket、文件目录、取消任务 | 前端传入或服务端生成 |
| `checkpoint_thread_id` | LangGraph checkpointer 的实际 `thread_id` | 服务端生成 |
| Checkpointer | 应用级共享的 `AsyncPostgresSaver` | 否 |
| 公共会话历史 | 一个 `session_id` 下用户可见的 user/assistant 消息，可跨 Agent 共享 | 否 |
| Agent 私有上下文 | 每个 Agent 自己的工具调用、内部消息、摘要和 checkpoint | 否 |

例如，“研究 Agent”是一个可选顶层 Agent，它有公开的 `agent_id="research"`。
它内部可能包含“网络搜索助手”和“RAGFlow 助手”，这两个助手不是用户可选的顶层
Agent，不需要出现在 `AGENT_REGISTRY` 中。

## 5. agent_id 与 Agent 注册表

### 5.1 agent_id 约束

`agent_id` 是后端接口契约的一部分，不使用展示名称作为 ID。

建议约束：

- 只允许小写 ASCII 字母、数字、下划线和连字符；
- 建议正则：`^[a-z][a-z0-9_-]{0,63}$`；
- ID 一旦对外发布，不因提示词或展示名称调整而改变；
- 前端只能提交注册表白名单中的 ID，服务端禁止按任意模块名或路径动态导入。

示例：

```text
research
database
knowledge
```

### 5.2 工厂与注册表

保留当前简单的工厂协议：

```python
from collections.abc import Callable, Mapping

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph

AgentFactory = Callable[[BaseCheckpointSaver], CompiledStateGraph]
AgentRegistry = Mapping[str, AgentFactory]
```

最小化注册实现：

```python
DEFAULT_AGENT_ID = "research"


def create_research_agent(
    checkpointer: BaseCheckpointSaver,
) -> CompiledStateGraph:
    """只加载并编译 research Agent 所需的组件。"""
    from app.agent.agents.research import build_agent_components

    return create_deep_agent(
        checkpointer=checkpointer,
        name="research",
        **build_agent_components(),
    )


AGENT_REGISTRY: dict[str, AgentFactory] = {
    "research": create_research_agent,
}
```

约束：

- 注册表的 key 就是唯一的公开 `agent_id`。
- 工厂只构造该 Agent 自己的图和内部子智能体。
- 工厂接收共享 checkpointer，但不能创建 PostgreSQL 连接池。
- 模型、提示词、工具和内部子智能体依赖应延迟到该工厂被调用时再导入。
- 注册表本身只保存轻量工厂引用，不在导入阶段调用任何工厂。
- 可选增加 `AgentDefinition` 数据类保存展示名称、描述等元数据，但本次不需要为了
  这些信息引入复杂插件机制。

如果后续有多个 Agent，建议按以下职责拆分：

```text
app/agent/
├── main_agent.py          # 注册表、checkpoint key、执行入口
├── registry.py            # 可选：AgentFactory 类型与查找辅助
└── agents/
    ├── research.py        # research 的模型、提示词、工具和内部子图
    └── database.py        # database 的模型、提示词、工具和内部子图
```

拆分时仍要保持静态白名单。不要根据 HTTP 请求中的 `agent_id` 拼接模块路径后
调用 `importlib.import_module()`。

## 6. 任务启动流程

### 6.1 run_task 目标实现

HTTP 接口只完成白名单校验、会话抢占和后台任务登记。Agent 工厂调用、图编译、
历史加载和执行都在后台任务中进行，状态和错误统一通过 monitor 推送。

```python
async def run_task(payload: TaskRequest, request: Request):
    registry = get_agent_registry(request)
    # 只做注册表校验，不在这里构造图。
    agent_factory = resolve_agent_factory(registry, payload.agent_id)

    checkpointer = get_checkpointer(request)
    thread_id = payload.thread_id or str(uuid.uuid4())

    old_task = active_tasks.get(thread_id)
    if old_task and not old_task.done():
        old_task.cancel()

    task = asyncio.create_task(
        run_deep_agent(
            payload.query,
            thread_id,
            payload.agent_id,
            agent_factory,
            checkpointer,
        )
    )
    active_tasks[thread_id] = task
    task.add_done_callback(
        lambda finished_task: _forget_task(thread_id, finished_task)
    )

    return {"status": "started", "thread_id": thread_id}
```

查找函数集中处理未知 ID：

```python
class UnknownAgentError(ValueError):
    pass


def resolve_agent_factory(
    registry: AgentRegistry,
    agent_id: str,
) -> AgentFactory:
    factory = registry.get(agent_id)
    if factory is None:
        raise UnknownAgentError(f"不支持的 Agent: {agent_id!r}")
    return factory
```

HTTP 层把 `UnknownAgentError` 转成 `400`，不要静默回退到默认 Agent。
`TaskRequest.agent_id` 可以暂时保留默认值 `"research"`，以兼容尚未发送
`agent_id` 的前端客户端。该项已经评审确认保留。

执行顺序为：

1. 校验 `agent_id`。
2. 取消同 `session_id` 正在执行的旧任务。
3. 登记并启动新的后台任务，立即返回 `started`。
4. 后台任务创建选中 Agent 的图并执行。

如果新任务的工厂初始化或图编译失败，由后台任务通过 monitor 发布 `error` 事件，
而不是向已经返回的 HTTP 请求补发响应。同一会话采用“新任务抢占旧任务”的规则。

### 6.2 后台创建图和事件循环

后台任务并不是天然不阻塞事件循环。`create_deep_agent()` 和中间件构造是同步
Python 调用，如果在协程里直接执行，仍会阻塞其他 HTTP 请求和 WebSocket 消息。

推荐在后台任务中通过受控线程池构造图。实现中使用短生命周期的
`ThreadPoolExecutor`，避免复用默认 executor 带来的跨事件循环关闭问题：

```python
async def _build_agent_graph(agent_factory, checkpointer):
    loop = asyncio.get_running_loop()
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="agent-graph") as executor:
        return await loop.run_in_executor(executor, agent_factory, checkpointer)
```

约束：

- 工厂只做同步的图组装，不在构造阶段发起异步数据库/网络 I/O；
- `AsyncPostgresSaver` 只被赋给编译后的图，构造完成后仍在主事件循环中异步调用；
- 需要并发启动多个不同 Agent 的测试，确认模型、工具和中间件构造可在线程池中执行；
- 如果某个第三方组件不支持跨线程构造，则给它使用专用单线程 executor，或改为在
  应用启动/Agent 工厂层预先生成无会话状态的轻量组件。

这样图构造被隔离在工作线程中，HTTP 请求只承担注册表查找和任务登记，符合“任务
统一交由后台执行，通过 monitor 传递事件”的约束。

### 6.3 执行端调用变化

`run_deep_agent()` 接收工厂和 checkpointer，在后台完成图构造后直接执行该顶层
Agent。输入不再包含 `agent_id` 路由字段，只包含消息：

```python
compiled_agent = await _build_agent_graph(agent_factory, checkpointer)

checkpoint_thread_id = build_checkpoint_thread_id(session_id, agent_id)
execution_config = {
    "configurable": {
        "thread_id": checkpoint_thread_id,
    },
    "metadata": {
        "session_id": session_id,
        "agent_id": agent_id,
    },
}

public_history = await session_history.load_unread(
    session_id=session_id,
    agent_id=agent_id,
)
input_messages = [
    *public_history,  # 已转换为带稳定 message_id 的 LangChain 消息
    {"role": "user", "content": task_query + path_instruction},
]

async for raw_event in compiled_agent.astream_events(
    {
        "messages": input_messages,
    },
    config=execution_config,
    version="v2",
):
    ...
```

`_read_final_answer()` 仍然调用 `compiled_agent.aget_state(execution_config)`，
从同一张 Agent 图的最新状态中读取 `messages`，逻辑不需要重写。

提交顺序必须是：读取最终回答 → 事务写入公共历史并推进游标 → 发布
`task_result`。如果公共历史提交失败，则发布 `error`，不能把本轮当作成功结果。
具体读写和游标规则见第 9 节。

注意以下差异：

- 输入中不再需要 `agent_id` 字段；
- 不再需要 `SessionState`；
- 图构造和运行异常都由后台任务转换为 monitor 事件；
- `RunEventPublisher` 和 WebSocket 仍然使用原始 `session_id`，前端连接协议不变；
- `output/session_{session_id}` 和 `updated/session_{session_id}` 目录保持不变。

## 7. 为什么不能只把小图创建方式改掉

当前会话根图会生成两级 namespace，例如：

```text
checkpoint thread_id = session-uuid
checkpoint_ns = ""
checkpoint_ns = agent_research:<task-id>
```

改为一张独立顶层 Agent 图后，该 Agent 会直接使用：

```text
checkpoint thread_id = <checkpoint_thread_id>
checkpoint_ns = ""
```

如果两张独立顶层图仍然使用同一个 `thread_id=session-uuid`，它们会读写同一个
`checkpoint_ns=""`。先运行的 Agent 写入的消息，会被后运行的另一个 Agent 读取，
产生跨 Agent 状态污染。

当前 LangGraph 版本不会保留调用方在顶层 config 中传入的 `checkpoint_ns`。
下面这种做法不能作为隔离方案：

```python
config = {
    "configurable": {
        "thread_id": session_id,
        "checkpoint_ns": f"agent:{agent_id}",
    }
}
```

顶层图的 `checkpoint_ns` 最终仍为 `""`。因此，独立顶层图必须使用不同的
LangGraph `thread_id` 实现隔离。

## 8. Checkpoint 标识设计

### 8.1 两层 ID

将“外部会话标识”和“LangGraph 持久化标识”分离：

| 标识 | 用途 |
|---|---|
| `session_id` | WebSocket、上传文件、输出目录、`active_tasks`、日志 |
| `checkpoint_thread_id` | LangGraph / `AsyncPostgresSaver` 的 `thread_id` |

推荐生成方式：

```python
def build_checkpoint_thread_id(session_id: str, agent_id: str) -> str:
    """构造不会在不同顶层 Agent 之间复用的 checkpoint thread_id。"""
    validate_session_id(session_id)
    return f"agent:{agent_id}:{session_id}"
```

该规则依赖第 5.1 节对 `agent_id` 的字符约束，`agent_id` 中不能包含冒号。
`session_id` 由 `validate_session_id()` 统一校验为
`^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$`，因此不会包含冒号、斜杠、点号或空格，
也不会被用作可逃逸目录结构的路径片段。HTTP 任务、上传、历史查询、取消接口和
后台执行入口均使用同一校验逻辑。

### 8.2 同一会话内的行为

假设原会话 ID 为 `session-A`：

| 操作 | checkpoint thread_id | 公共会话历史 | Agent 私有上下文 |
|---|---|---|---|
| 第一次选择 research | `agent:research:session-A` | 读取当前全部公共历史 | 创建 research 私有上下文 |
| 再次选择 research | `agent:research:session-A` | 增量读取新增公共历史 | 续接 research 私有上下文 |
| 切换到 database | `agent:database:session-A` | 读取 session 全部公共历史 | 创建 database 私有上下文 |
| 再切回 research | `agent:research:session-A` | 增量读取 database 产生的新公共消息 | 续接此前 research 私有上下文 |

因此：

- 同一 Agent 可以跨多轮任务保持自己的工具调用、内部消息、计划和摘要；
- 同一会话切换 Agent 后，新 Agent 可以看到之前 Agent 的用户问题和最终回答；
- 其他 Agent 内部产生的新消息、工具调用、推理中间态和 checkpoint 不会共享给
  当前 Agent；
- 工作区文件仍位于同一个 `session_id` 对应的目录，文件成果可以共享；
- WebSocket 仍向同一个 `session_id` 推送事件，前端不需要更改连接通道。

评审确认后的产品语义是：

**会话公共历史共享，Agent 私有执行上下文隔离，文件工作区共享。**

“共享会话历史”只包含用户可见的 user/assistant 消息，不代表共享完整的 LangGraph
state。不能让多个顶层图复用同一个 checkpoint thread key 来代替这一层设计。

### 8.3 内部子智能体的持久化

顶层 Agent 内部的 DeepAgent 子智能体仍由其父图调用，LangGraph 会在当前
`checkpoint_thread_id` 下自动生成嵌套 namespace，例如：

```text
checkpoint thread_id = agent:research:session-A
checkpoint_ns = ""
checkpoint_ns = <task-call-namespace>
```

不需要给内部子智能体单独创建顶层 `thread_id`，也不需要修改 DeepAgent 的
checkpointer 传递方式。每个子智能体只继承父图运行时上下文和共享 checkpointer。

### 8.4 为什么不再使用 session 根图

新的顶层 Agent 已经是最小执行单元，不再需要额外根节点承担以下职责：

- 路由 `agent_id`：由 `run_task()` 的白名单查找完成；
- 合并公共状态：各 Agent 直接使用自己的 DeepAgent 状态；
- 隔离 Agent namespace：由 `checkpoint_thread_id` 完成；
- 隔离会话：由 `session_id` 进入组合键完成。

去掉会话根图后，一次执行还会少一层根图 checkpoint，数据库写入量也随之下降。

## 9. 会话公共历史与 Agent 私有上下文

### 9.1 数据边界

为同时满足“Agent 上下文隔离”和“会话历史共享”，必须把两类数据明确拆开：

| 数据 | 存储 | 作用域 | 内容 |
|---|---|---|---|
| 公共会话历史 | 业务 PostgreSQL 表 | `session_id` | 用户问题、Agent 最终回答 |
| Agent 私有上下文 | LangGraph checkpointer | `session_id + agent_id` | 工具调用、ToolMessage、内部推理消息、计划、摘要 |
| 运行过程事件 | monitor / WebSocket | 当前运行 | 工具开始/结束、子智能体调用、错误 |

公共会话历史不等同于 DeepAgent 的完整 `messages`。

不允许进入公共历史的内容：

- SystemMessage；
- 内部 AIMessage 的 tool_calls；
- ToolMessage 及工具原始返回值；
- 子智能体内部消息；
- 中间计划、todo、摘要和中断恢复数据。

### 9.2 为什么使用业务表，不直接读 checkpointer

LangGraph checkpoint 是图执行快照，不是业务会话数据的查询模型：

- checkpoint 使用序列化 blob 和内部 namespace，不适合作为前端历史 API 的稳定数据结构；
- DeepAgent 的 checkpoint 中包含工具调用和内部消息，不能直接暴露为公共历史；
- 公共历史需要按 `session_id` 排序、分页、保留和审计，属于业务数据；
- 业务表与 checkpoint schema 分离，后续可以独立制定保存期限。

因此公共历史写入业务 PostgreSQL 的 `business` schema，不写入 `checkpoint`
schema。

建议的业务表最小结构：

```sql
CREATE TABLE business.session_messages (
    sequence BIGSERIAL PRIMARY KEY,
    message_id UUID NOT NULL UNIQUE,
    session_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    run_id UUID NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX session_messages_session_seq_idx
    ON business.session_messages (session_id, sequence);

CREATE TABLE business.session_agent_cursors (
    session_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    last_consumed_sequence BIGINT NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (session_id, agent_id)
);
```

说明：

- `agent_id` 记录这条公共消息由哪个 Agent 产生，便于前端展示来源；
- `run_id` 关联一次后台任务；
- `content` 只保存用户输入和最终回答文本；
- `session_agent_cursors` 记录每个 Agent 已经读取到哪个其他 Agent 的公共消息序号。

当前项目还没有业务 DAO，实施时应增加独立 Repository 层，而不是把 SQL 写进
Agent 工厂。后台任务不能复用 FastAPI 请求的 `AsyncSession`，应通过
`PostgresManager` 为读写操作创建短生命周期 session。

### 9.3 增量读取与游标规则

假设 `session-A` 中先使用 research，再切换 database，最后切回 research：

1. **research 第一次执行**
   - 游标不存在，按 `last_consumed_sequence=0` 处理；
   - 读取该 session 全部公共历史（此时为空）；
   - 加上本次用户问题，构造 research 图输入；
   - 执行成功后，在同一事务中写入本轮“用户问题 + 最终回答”；
   - 本轮没有读取其他 Agent 的消息，因此不推进 research 游标。

2. **切换到 database**
   - database 游标不存在，读取该 session 全部公共历史；
   - 看到 research 的用户问题和最终回答，但看不到 research 的工具调用、内部消息
     和私有 checkpoint；
   - 记录本轮读取到的最后一条其他 Agent 消息序号；
   - database 成功后写入自己的公共消息，并把 database 游标推进到该序号。

3. **切回 research**
   - research 的私有 checkpoint 保留它此前的工具上下文；
   - 公共历史只读取 `sequence > research 游标` 的消息，即 database 期间新增的
     公共消息；
   - 加上新的用户问题，交给 research 执行。

待消费历史查询始终排除当前 Agent 自己产生的公共消息：

```text
list_pending_messages:
  agent_id != 当前 agent_id
  AND sequence > last_consumed_sequence
```

因此游标只表示“当前 Agent 已读取到哪一条其他 Agent 的公共消息”，不能推进到
本轮刚写入的自己回答的序号。即使多个 worker 并发执行同一 session：

1. research 读取游标后开始长时间执行；
2. database 在另一个 worker 完成并写入 sequence 1、2；
3. research 完成并写入 sequence 3、4；
4. research 的游标仍只包含执行前实际读取过的其他 Agent 序号，不会推进到 4；
5. research 下一次会正常读取 database 的 1、2，不会跳过。

采用增量游标的原因：

- 如果每次把全部公共历史重新传入 Agent，会与已有 checkpoint 重复；
- DeepAgent 可能对旧消息做过摘要或压缩，重复注入会破坏摘要结果并让上下文再次膨胀；
- 增量读取可以保留每个 Agent 已有的私有执行上下文，同时补齐其他 Agent 新增的
  公共事实。

一个新 Agent 第一次进入某个已有 session 时，其游标不存在，因此需要读取完整
公共历史。后续若公共历史超过模型上下文预算，可在不改变公共历史表的前提下，为
首次进入的 Agent 生成会话摘要或只注入最近若干轮，并记录摘要覆盖到的 sequence。

建议约束：

- 当前用户问题只先传入本轮 Agent，任务成功后再与最终回答一起写入公共历史；
- 任务取消或失败时，默认不写入不完整的公共历史；
- 写入两条公共消息和推进当前 Agent 游标必须在同一个数据库事务内完成；
- 游标只推进到本次执行前实际读取到的最后一条其他 Agent 消息；
- 当前 Agent 自己的公共消息由私有 checkpoint 持有，不从公共表重复注入；
- 写入或游标更新失败时，本次任务发布 `error`，不能发布 `task_result` 假装成功；
- 多进程部署时，写入事务仍对 `session_id` 使用 PostgreSQL advisory lock 保证
  消息顺序；游标语义保证并发任务不会跳过其他 Agent 已写入的公共消息。

### 9.4 前端读取共享历史

当前前端把 `turns` 只保存在 React 状态中，页面刷新后会丢失，服务端也没有历史
查询接口。为真正实现“一个 session 的会话历史跨 Agent 可见”，建议增加：

```text
GET /api/sessions/{session_id}/messages
```

返回按 `sequence` 排序的公共消息列表。前端在进入已有 session 时加载一次；收到
`task_result` 后把新一轮内容加入页面。该接口只读取公共会话历史，不暴露
checkpoint 和内部工具消息。

`POST /api/task`、`/ws/{session_id}` 和 `task_result` 的现有结构可以保持兼容。
`task_result.data` 可补充 `agent_id` 与 `run_id`，用于标识本轮由哪个 Agent 完成。

## 10. 生命周期与资源归属

| 对象 | 生命周期 | 说明 |
|---|---|---|
| `PostgresManager` | 应用级 | 业务连接池 |
| `RedisManager` | 应用级 | Redis 连接池 |
| `PostgresCheckpointerManager` | 应用级 | checkpointer 连接池 |
| `AsyncPostgresSaver` | 应用级 | 所有任务共享，状态按 checkpoint key 隔离 |
| `AGENT_REGISTRY` | 应用级 | 只保存工厂，不保存图或会话 |
| `CompiledStateGraph` | 任务级 | 每次任务按当前 `agent_id` 创建 |
| `active_tasks` | 会话级 | 仍以外部 `session_id` 为 key |
| 公共历史 Repository | 应用级 | 基于业务 PostgreSQL 连接池，每次操作使用短 session |

FastAPI `lifespan` 不需要创建任何固定 Agent，也不需要提前验证所有 Agent 能否
编译。这样某个 Agent 的依赖问题不会阻止整个应用启动，只有选择该 Agent 时才会
暴露初始化错误。

## 11. 并发、取消与错误处理

### 11.1 同会话并发

继续使用当前规则：同一个外部 `session_id` 同时只允许一个活跃任务。

即使不同 Agent 使用不同的 checkpoint key，它们仍会写同一个会话工作目录
`output/session_{session_id}`，因此不能只依靠 checkpoint 隔离来允许同会话并发。

### 11.2 未知 agent_id

- API 层返回 `400`，detail 保持“不支持的 Agent”；
- 不创建任务，不修改 `active_tasks`；
- 不回退到 `DEFAULT_AGENT_ID`，避免用户请求错误 Agent 却得到看似正常的结果。

### 11.3 工厂初始化失败

如果所选 Agent 的导入、模型配置或图编译失败：

- 不在 API 层暴露内部堆栈或密钥；
- 由于编译在后台任务中执行，统一通过 monitor 发布 `error` 事件；
- 清理任务登记，不推进公共历史游标，也不写入本轮公共消息。

其他 Agent 的工厂不应被调用，也不应受到影响。

### 11.4 运行中异常

`cancelled`、`error`、`task_result` 等 monitor 事件协议保持兼容；`run_deep_agent()`
内部改为先创建单 Agent 图并加载共享历史，再执行并在成功后提交公共历史。

## 12. 性能影响

设项目中共有 `N` 个可选顶层 Agent：

```text
原方案：一次任务调用 N 个工厂，主图包含 N 个 Agent 子图
新方案：一次任务调用 1 个工厂，主图只包含被选 Agent 及其内部子智能体
```

主要收益：

- 图构造和编译成本从 `O(N)` 降为 `O(1)`（相对于顶层 Agent 数量）；
- 新 Agent 的依赖不会进入其他 Agent 的图构建过程；
- 只导入当前 Agent 的模型、工具和内部子智能体模块；
- 少一层会话根图节点和根图 checkpoint；
- 单 Agent 出现配置问题时不会影响其他 Agent 的任务。

### 12.1 关于“按 agent_id 缓存”的说明

“按 `agent_id` 缓存”缓存的是该 Agent 的**图模板对象**
（`CompiledStateGraph`），不是消息历史、会话状态或模型上下文。

被缓存的是：

- 已编译的图节点和边；
- middleware 栈和工具定义；
- Agent 的主模型绑定；
- 该 Agent 内部已经编译好的子智能体图。

不会被缓存的是：

- 某个 `session_id` 的公共会话历史；
- `AsyncPostgresSaver` 中按 checkpoint key 保存的会话状态；
- Agent 的模型对话内容、工具结果或摘要；
- 会话游标和当前任务输入。

`CompiledStateGraph` 本身不保存某次会话的数据，执行时通过 config 中的
`checkpoint_thread_id` 从共享 checkpointer 读写状态。因此复用同一张图实例不会
让不同会话或 Agent 串数据，但缓存必须按 Agent 类型而不是按会话建立：

```text
错误：按 session_id 缓存图
正确：按 agent_id + 图配置版本 缓存 CompiledStateGraph
```

第一版仍建议每次后台任务重新创建选中的图：

- 后台执行后，图构造不再影响 `POST /api/task` 的响应延迟；
- 不会引入缓存失效和提示词/工具热更新问题；
- 每个任务使用全新的图实例，排查问题更直接。

如果后续性能数据表明单张图构造本身占用明显任务时间，再增加缓存。上线缓存时
需要满足：

- 只按 `agent_id + 图配置版本` 缓存，绝不按 `session_id` 缓存；
- 缓存实例共享应用级 checkpointer，会话与 Agent 隔离仍由 checkpoint key 完成；
- 设置容量上限，避免不断增加 Agent 类型造成内存增长；
- 增加显式失效方法，在模型/提示词/工具/子智能体变更后重建。

即使增加该缓存，也不会重新引入“每次任务把全部 Agent 编译一遍”的问题。

## 13. 旧 Checkpoint 兼容性

当前方案使用：

```text
thread_id = session-uuid
checkpoint_ns = ""                      # 会话根图
checkpoint_ns = agent_research:<...>    # Agent 子图
```

新方案使用：

```text
thread_id = agent:research:session-uuid
checkpoint_ns = ""                      # research 顶层图
```

因此，新代码不会自动读取旧方案下 `session-uuid` 的根图和子图 checkpoint。
评审已确认当前没有历史包袱，因此本次直接切换 checkpoint key 结构：

- 不读取旧根图 checkpoint；
- 不保留新旧两套图；
- 不实现旧 checkpoint 迁移；
- 升级后创建的会话使用新结构，旧数据可在后续清理任务中删除。

输出目录和上传文件不属于 checkpoint，仍按原 `session_id` 定位，不受该切换影响。

## 14. 文件级修改清单

### 14.1 `app/agent/main_agent.py`

- 删除 `SessionState`。
- 删除 `create_session_graph()`。
- 保留 `AgentFactory`、`AGENT_REGISTRY`、`DEFAULT_AGENT_ID`。
- 增加 `resolve_agent_factory()`、`validate_session_id()` 和
  `build_checkpoint_thread_id()`。
- 保持每个 Agent 工厂按需加载自己的组件。
- 修改 `run_deep_agent()`：
  - 接收当前 `agent_factory` 和共享 checkpointer；
  - 在后台线程池中创建选中 Agent 的 `CompiledStateGraph`；
  - 加载该 Agent 尚未消费的公共会话历史；
  - 输入只传 `messages`，不再传 `agent_id` 路由字段；
  - checkpoint config 使用组合后的 `checkpoint_thread_id`；
  - 成功后写入公共历史并推进游标；
  - 编译、运行和持久化异常统一通过 monitor 发布；
  - WebSocket 发布继续使用外部 `session_id`。
- `_read_final_answer()` 使用同一份 checkpoint config 读取最终状态。

### 14.2 `app/api/server.py`

- 移除 `create_session_graph` 导入和调用。
- 使用 `resolve_agent_factory(registry, payload.agent_id)` 校验并选择工厂。
- `run_task()` 不构造图，只登记后台任务并立即返回。
- 保持 `TaskRequest`、响应结构和 `active_tasks` 的 key 不变。
- 增加 `GET /api/sessions/{session_id}/messages` 公共历史查询接口。

### 14.3 公共会话历史模块

新增：

- `business.session_messages` 和 `business.session_agent_cursors` 的数据表迁移；
- 公共历史 Repository，负责增量读取、事务写入和游标推进；
- 将公开消息转换为 LangChain `HumanMessage`/`AIMessage` 的适配逻辑；
- 多进程写入时按 `session_id` 使用的 PostgreSQL advisory lock。

注意：后台任务必须通过 `PostgresManager` 自行打开短生命周期 session，不能把
HTTP 请求的 `AsyncSession` 传入 `asyncio.create_task()`。

### 14.4 测试

- 删除或改写 `tests/test_session_graph.py` 中围绕根图路由的测试。
- 更新 `tests/test_api_task.py`：验证 HTTP 层只校验并提交后台任务。
- 更新 `tests/test_agent_runtime.py`：验证输入不再含 `agent_id`，但
  checkpointer config 使用组合 key，并覆盖后台创建图和错误事件。
- 更新 `tests/test_postgres_checkpointer.py` 集成测试，使用直接 Agent 图
  验证持久化和隔离。
- 为公共历史 Repository、增量游标和历史查询接口增加测试。

## 15. 测试与验收方案

### 15.1 单元测试

1. 注册表可以按 `agent_id` 返回对应工厂。
2. 未知 `agent_id` 返回 `400`，且不会创建后台任务。
3. `run_task()` 返回 `started` 前不构造图；后台任务只调用选中的工厂一次。
4. 在注册表中放入一个“被调用即抛异常”的其他 Agent 工厂，选择 `research`
   时任务仍能正常启动。
5. 所选工厂抛异常时，通过 monitor 发布 `error`，不写公共历史、不推进游标。
6. 仓库中不再存在 `create_session_graph` 和 `SessionState` 的生产代码引用。
7. `run_deep_agent()` 传给图的输入只有 `messages`，不包含 `agent_id`。
8. `run_deep_agent()` 的 checkpointer config 中，`thread_id` 为组合 key，
   而 WebSocket 事件仍使用外部 `session_id`。
9. `build_checkpoint_thread_id()` 对相同输入稳定，不同 Agent 或不同会话生成不同 key。
10. 图工厂在线程池中执行，构造期间主事件循环仍可处理 WebSocket 与其他请求。
11. 公共历史只包含 user/assistant 消息，不包含 ToolMessage、tool_calls 或
    system 消息。
12. 客户端 `thread_id` 拒绝路径穿越、斜杠和超长值；上传、历史查询与取消接口
    使用同一白名单校验。
13. 公共历史写入或游标更新失败时事务回滚，发布 `error` 而不发布 `task_result`。

### 15.2 行为测试

使用 `InMemorySaver` 和两个轻量 Agent 图：

1. 同一 `session_id`、同一 `agent_id` 连续执行两次，第二次能读取第一次状态。
2. 同一 `session_id` 切换到另一个 `agent_id`，新 Agent 能读到上一 Agent 的公共
   用户问题和最终回答。
3. 新 Agent 看不到上一 Agent 的工具调用、ToolMessage、中间计划和私有 checkpoint。
4. 再切回第一个 Agent，能读取它自己的私有上下文以及期间新增的公共消息，且不会
   重复注入已经消费过的公共消息。
5. 不同 `session_id` 执行同一 Agent，私有状态和公共历史均互相隔离。
6. 内部子图仍在组合后的 `checkpoint_thread_id` 下生成嵌套 namespace。

### 15.3 PostgreSQL 集成测试

在 `RUN_INTEGRATION_TESTS=1` 时验证：

- 应用重启后，同一组合 key 仍能恢复所选 Agent 的状态；
- 同一会话切换 Agent 后，数据库中的顶层 checkpoint 使用不同的 `thread_id`；
- 每个顶层 Agent 图自己的 `checkpoint_ns` 为 `""`；
- 顶层图仍位于 PostgreSQL 的 `checkpoint` schema；
- 不同的 `(session_id, agent_id)` 组合不会生成相同的 checkpoint `thread_id`。
- 公共会话消息只写入 `business` schema，不写入 `checkpoint` schema；
- research → database → research 的切换过程中，游标和公共消息顺序正确；
- 写入两条公共消息与更新游标在同一事务中，任一步失败时整体回滚；
- 历史查询接口只返回公共消息，不返回工具调用和 checkpoint 内部数据。
- 两个独立数据库连接复现“A 读取后、B 完成、A 提交”的交错，A 下一次仍能读取
  B 写入的公共消息，不会被 A 自己的高序号消息跳过。

### 15.4 性能验收

构造多个仅用于计数的测试工厂：

- 选择任意一个 `agent_id` 时，只发生一次工厂调用；
- 不选择的 Agent 不导入模块、不构造模型、不编译子图；
- 顶层 Agent 数量从 1 增加到 10 时，HTTP 提交阶段只增加“注册表查找”的固定
  成本，后台图编译成本不随顶层 Agent 总数增长；
- `POST /api/task` 的响应时间不随图构造耗时增加；
- 后台图构造期间，WebSocket 心跳和其他 HTTP 请求保持可响应。

## 16. 实施顺序

1. 增加 `build_checkpoint_thread_id()` 并在测试中锁定格式与隔离行为。
2. 增加 `resolve_agent_factory()`，统一未知 ID 处理。
3. 增加公共会话历史表、Repository、增量游标和事务写入。
4. 保留 `AgentFactory` 与 `AGENT_REGISTRY`，确认每个工厂只依赖自己的组件。
5. 改造 `run_task()` 为只校验和提交后台任务。
6. 改造 `run_deep_agent()`：后台创建单 Agent 图、增量加载公共历史、执行并通过
   monitor 推送事件、成功后提交公共历史。
7. 删除 `SessionState` 和 `create_session_graph()`。
8. 增加 `GET /api/sessions/{session_id}/messages`，让前端可恢复共享会话历史。
9. 更新单元测试、PostgreSQL 集成测试、API 测试和前端历史加载逻辑。
10. 清理文档中仍将 `create_session_graph()` 描述为最终方案的内容。
11. 运行：

   ```bash
   uv run pytest
   pnpm --dir frontend build
   ```

   公共历史接口是向后兼容的新增接口，前端构建用于确认类型和页面改造无误。

## 17. 评审结论

| 序号 | 评审意见 | 结论与落点 |
|---|---|---|
| 1 | Agent 上下文隔离，但同一 session 的会话历史共享 | 已确认。采用“公共消息表 + Agent 私有 checkpoint + 增量游标”，见第 9 节 |
| 2 | 没有历史包袱，可以直接改造 | 已确认。不迁移旧 checkpoint，见第 13 节 |
| 3 | 暂时保留 `TaskRequest.agent_id` 默认值 | 已确认。第一版继续默认 `"research"`，见第 6.1 节 |
| 4 | 智能体任务统一后台执行，通过 monitor 传递事件 | 已确认。HTTP 只校验提交，图构造、执行和异常都转入后台，见第 6 节 |
| 5 | 询问“按 `agent_id` 缓存”缓存了什么 | 已确认。缓存对象是 `CompiledStateGraph` 图模板，不是会话数据；第一版不缓存，后续按需增加，见第 12.1 节 |

